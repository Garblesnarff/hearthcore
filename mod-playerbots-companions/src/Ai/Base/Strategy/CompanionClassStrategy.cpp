/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "CompanionClassStrategy.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <initializer_list>
#include <mutex>
#include <set>
#include <string>
#include <unordered_map>
#include <vector>

#include "Action.h"
#include "AiObjectContext.h"
#include "CharmInfo.h"
#include "CompanionBotMgr.h"
#include "CompanionBrain.h"
#include "CompanionCoopCorpseLogic.h"
#include "CompanionDuty.h"
#include "CompanionElixirLogic.h"
#include "CompanionLeadStrategy.h"
#include "CompanionPullReadinessLogic.h"
#include "Config.h"
#include "Creature.h"
#include "CreatureAI.h"
#include "DBCStores.h"
#include "Group.h"
#include "Log.h"
#include "Map.h"
#include "MovementActions.h"
#include "ObjectMgr.h"
#include "Pet.h"
#include "PlayerbotAI.h"
#include "Spell.h"
#include "SpellInfo.h"
#include "PlayerbotAIConfig.h"
#include "Playerbots.h"
#include "SpellAuraEffects.h"
#include "SpellAuras.h"
#include "SpellMgr.h"
#include "Timer.h"
#include "Trigger.h"
#include "UseItemAction.h"

namespace
{
constexpr uint32 CONFIG_REFRESH_MS = 10000;      // config values are re-read at most this often
constexpr float HEAL_RANGE = 35.0f;              // Flash of Light and Gift of the Naaru reach
constexpr float BLESSING_RANGE = 28.0f;          // small blessings reach 30 yards
constexpr float OPENER_RANGE = 30.0f;            // the rogue opens on a tank target inside this range
constexpr uint32 OPENER_GIVE_UP_MS = 8000;       // the opener hands over to the stock rotation after this long
constexpr uint32 OIL_RETRY_MS = 20000;           // an oil is applied at most this often
constexpr uint32 FOOD_RETRY_MS = 120000;         // food is eaten at most this often (Well Fed lasts far longer)
constexpr uint32 MIN_MANA_PCT_FOR_BUFFS = 15;    // blessings need this much mana
constexpr float BURST_RADIUS = 12.0f;            // units this close to the rogue count for Blade Flurry
constexpr uint32 BURST_MIN_UNITS = 2;
constexpr float DEFAULT_HEAL_BELOW_PCT = 40.0f;
constexpr float DEFAULT_BACKUP_HEAL_BELOW_PCT = 65.0f;
constexpr float DEFAULT_GIFT_BELOW_PCT = 70.0f;
constexpr uint32 DEFAULT_OWNER_MIN_MANA_PCT = 10;
constexpr uint32 DEFAULT_BLESSING_RECAST_MS = 60000;
constexpr uint32 DEFAULT_READY_WAIT_SECONDS = 20;
constexpr float DEFAULT_MEND_PET_BELOW_PCT = 50.0f;
constexpr float MELEE_BEHIND_OFFSET = 0.5f;
// Stock "companion assist" runs at 55.0f; the rogue opener must beat it.
constexpr float OPENER_RELEVANCE = 58.0f;

// Defaults of the per-companion lists (the same text is in conf/playerbots.conf.dist).
constexpr char const* DEFAULT_ALDRIC_BLESSINGS = "Brannoc:kings,Kelda:kings,Kelda.pet:kings,Wren:kings,Aldric:wisdom,Wonky:wisdom";
constexpr char const* DEFAULT_ALDRIC_CONSUMABLES = "Minor Mana Oil:1,Smoked Sagefish:5";

// Items with a switch AiPlayerbot.Companion.Class.<Item>.Enabled are read through ItemEnabled().

struct CachedOption
{
    uint32 atMs = 0;
    std::string value;
};
std::mutex gOptionMutex;
std::unordered_map<std::string, CachedOption> gOptions;

std::string Lower(std::string text)
{
    std::transform(text.begin(), text.end(), text.begin(), [](unsigned char c) { return std::tolower(c); });
    return text;
}

std::string Trim(std::string const& text)
{
    size_t first = text.find_first_not_of(" \t\r\n");
    if (first == std::string::npos)
        return "";
    size_t last = text.find_last_not_of(" \t\r\n");
    return text.substr(first, last - first + 1);
}

std::vector<std::string> SplitList(std::string const& text, char separator)
{
    std::vector<std::string> parts;
    size_t at = 0;
    while (at <= text.size())
    {
        size_t next = text.find(separator, at);
        std::string part = Trim(text.substr(at, next == std::string::npos ? std::string::npos : next - at));
        if (!part.empty())
            parts.push_back(part);
        if (next == std::string::npos)
            break;
        at = next + 1;
    }
    return parts;
}

// Config values cached for CONFIG_REFRESH_MS: triggers call these every tick.
std::string RawOption(std::string const& key, std::string const& fallback)
{
    uint32 now = getMSTime();
    std::lock_guard<std::mutex> lock(gOptionMutex);
    auto it = gOptions.find(key);
    if (it != gOptions.end() && getMSTimeDiff(it->second.atMs, now) < CONFIG_REFRESH_MS)
        return it->second.value;
    CachedOption entry;
    entry.atMs = now;
    entry.value = sConfigMgr->GetOption<std::string>(key, fallback);
    gOptions[key] = entry;
    return entry.value;
}

bool BoolOption(std::string const& key, bool fallback)
{
    std::string value = Lower(Trim(RawOption(key, fallback ? "1" : "0")));
    return !(value.empty() || value == "0" || value == "false" || value == "no" || value == "off");
}

float FloatOption(std::string const& key, float fallback)
{
    std::string value = RawOption(key, std::to_string(fallback));
    try
    {
        return std::stof(value);
    }
    catch (...)
    {
        return fallback;
    }
}

bool SpellNameIs(SpellInfo const* info, char const* name)
{
    return info && info->SpellName[0] && Lower(info->SpellName[0]) == Lower(name);
}

bool IsCompanionBot(Player* bot) { return bot && sCompanionBotMgr.IsCompanion(bot); }

bool InInstance(Player* bot)
{
    Map* map = bot ? bot->GetMap() : nullptr;
    return map && (map->IsDungeon() || map->IsRaid());
}

// The companion's own name decides which per-companion default list applies (Aldric only).
std::string PerCompanionOption(Player* bot, char const* key, char const* aldricDefault)
{
    std::string name = bot->GetName();
    char const* fallback = Lower(name) == "aldric" ? aldricDefault : "";
    return RawOption("AiPlayerbot.Companion." + name + "." + key, fallback);
}

// --- Revenge glyph ---------------------------------------------------------------------------------------------

// The buff of the equipped Glyph of Revenge: the spell its proc effect triggers. Proof (DBC): GlyphProperties 501 is
// spell 58364 "Glyph of Revenge", aura 42 (proc trigger spell) with TriggerSpell 58363, whose aura 108
// (SPELLMOD_COST) is -101%: the next Heroic Strike costs no rage. Read at run time from the equipped glyph.
uint32 RevengeGlyphBuff(Player* bot)
{
    for (uint8 slot = 0; slot < MAX_GLYPH_SLOT_INDEX; ++slot)
    {
        uint32 glyphId = bot->GetGlyph(slot);
        if (!glyphId)
            continue;
        GlyphPropertiesEntry const* glyph = sGlyphPropertiesStore.LookupEntry(glyphId);
        if (!glyph)
            continue;
        SpellInfo const* info = sSpellMgr->GetSpellInfo(glyph->SpellId);
        if (!SpellNameIs(info, "Glyph of Revenge"))
            continue;
        for (SpellEffectInfo const& effect : info->Effects)
            if (effect.TriggerSpell)
                return effect.TriggerSpell;
    }
    return 0;
}

// --- Paladin heals, Gift of the Naaru, blessings ---------------------------------------------------------------

// The healer (owner when grouped with owner, or an alive same-map healer bot in Phase II coop mode) is online,
// alive, grouped with the bot on the same map, and has sufficient mana. Uses map-local ObjectAccessor::GetPlayer
// so cross-map-thread Player* dereferences never occur (P0-5!).
bool HealerCovers(Player* bot)
{
    Group* group = bot->GetGroup();
    if (!group)
        return false;
    Player* healer = nullptr;
    if (!sCompanionBotMgr.IsGroupedWithOwner(bot) && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot))
    {
        for (Group::MemberSlot const& slot : group->GetMemberSlots())
        {
            if (slot.guid == bot->GetGUID())
                continue;
            Player* member = ObjectAccessor::GetPlayer(*bot, slot.guid);
            if (member && member->IsInWorld() && member->IsAlive() && PlayerbotAI::IsHeal(member))
            {
                healer = member;
                break;
            }
        }
    }
    else
    {
        healer = sCompanionBotMgr.FindOwnerOnlineFor(bot);
    }
    if (!healer || !healer->IsAlive() || healer->GetMapId() != bot->GetMapId() || healer->GetGroup() != group)
        return false;
    uint32 maxMana = healer->GetMaxPower(POWER_MANA);
    if (!maxMana)
        return false;
    uint32 minPct = static_cast<uint32>(FloatOption("AiPlayerbot.Companion.Class.PaladinHeal.OwnerMinManaPct",
                                                    static_cast<float>(DEFAULT_OWNER_MIN_MANA_PCT)));
    return healer->GetPower(POWER_MANA) * 100 / maxMana >= minPct;
}

// The lowest-health group member under the heal threshold: 40% while the healer covers, 65% when it does not.
Player* HealTarget(Player* bot)
{
    float below = HealerCovers(bot)
                      ? FloatOption("AiPlayerbot.Companion.Class.PaladinHeal.BelowPct", DEFAULT_HEAL_BELOW_PCT)
                      : FloatOption("AiPlayerbot.Companion.Class.PaladinHeal.BackupBelowPct",
                                    DEFAULT_BACKUP_HEAL_BELOW_PCT);
    Player* best = nullptr;
    float bestPct = 101.0f;
    auto consider = [&](Player* member) {
        if (!member || !member->IsAlive() || member->GetMapId() != bot->GetMapId())
            return;
        if (member != bot && (bot->GetDistance(member) > HEAL_RANGE || !bot->IsWithinLOSInMap(member)))
            return;
        float pct = member->GetHealthPct();
        if (pct < below && pct < bestPct)
        {
            best = member;
            bestPct = pct;
        }
    };
    Group* group = bot->GetGroup();
    if (!group)
        consider(bot);
    else
        for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
            consider(itr->GetSource());
    return best;
}

// A group member under GiftBelowPct that is a tank (Brannoc), without our Gift already on it.
Player* GiftTarget(PlayerbotAI* botAI, Player* bot)
{
    Group* group = bot->GetGroup();
    if (!group || !botAI->HasSpell("gift of the naaru"))
        return nullptr;
    float below = FloatOption("AiPlayerbot.Companion.Class.GiftOfTheNaaru.BelowPct", DEFAULT_GIFT_BELOW_PCT);
    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* member = itr->GetSource();
        if (!member || member == bot || !member->IsAlive() || member->GetMapId() != bot->GetMapId() ||
            !PlayerbotAI::IsTank(member))
            continue;
        if (member->GetHealthPct() >= below || bot->GetDistance(member) > HEAL_RANGE ||
            !bot->IsWithinLOSInMap(member))
            continue;
        if (botAI->GetAura("gift of the naaru", member, true))
            continue;
        return member;
    }
    return nullptr;
}

// Blessing target tokens: a player name, "<name>.pet", "self", "owner" or "tank".
Unit* ResolveBlessingTarget(Player* bot, std::string const& token)
{
    if (token == "self" || token == Lower(bot->GetName()))
        return bot;
    if (token == "owner")
        return sCompanionBotMgr.FindOwnerOnlineFor(bot);

    bool wantPet = false;
    std::string name = token;
    if (name.size() > 4 && name.compare(name.size() - 4, 4, ".pet") == 0)
    {
        wantPet = true;
        name = name.substr(0, name.size() - 4);
    }

    Group* group = bot->GetGroup();
    if (!group)
        return nullptr;
    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* member = itr->GetSource();
        if (!member)
            continue;
        bool match = name == "tank" ? (member != bot && PlayerbotAI::IsTank(member)) : Lower(member->GetName()) == name;
        if (!match)
            continue;
        return wantPet ? static_cast<Unit*>(member->GetPet()) : static_cast<Unit*>(member);
    }
    return nullptr;
}

struct BlessingWork
{
    Unit* target = nullptr;
    std::string spell;
};

// Returns true if unit already has `spell` (or its Greater Blessing counterpart) from ANY caster
// with remaining duration > recastMs (or permanent). Uses checkIsOwner=false so two Paladins never
// overwrite each other's blessings in a loop.
bool HasFreshBlessingFromAnyone(PlayerbotAI* botAI, Unit* unit, std::string const& spell, int32 recastMs)
{
    auto isFresh = [recastMs](Aura* aura) {
        return aura && (aura->GetDuration() < 0 || aura->GetDuration() > recastMs);
    };
    if (isFresh(botAI->GetAura(spell, unit, false)))
        return true;
    if (isFresh(botAI->GetAura("greater " + spell, unit, false)))
        return true;
    return false;
}

// Default group blessing fallback (Rob's rule): target with mana -> Blessing of Wisdom, else Blessing of Kings
// (falling back to Might if Kings is not known). Used for random Paladin bots in dungeons and for any companion
// group member not explicitly listed in a per-companion Blessings config.
BlessingWork FindDefaultGroupBlessingWork(PlayerbotAI* botAI, Player* bot, int32 recastMs, std::set<Unit*>& seen)
{
    BlessingWork work;
    Group* group = bot->GetGroup();
    if (!group)
        return work;
    bool const knowsWisdom = botAI->HasSpell("blessing of wisdom");
    bool const knowsKings = botAI->HasSpell("blessing of kings");
    bool const knowsMight = botAI->HasSpell("blessing of might");
    if (!knowsWisdom && !knowsKings && !knowsMight)
        return work;

    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* member = itr->GetSource();
        if (!member || !member->IsAlive() || !member->IsInWorld() || !seen.insert(member).second)
            continue;
        if (member->GetMapId() != bot->GetMapId() || member->GetInstanceId() != bot->GetInstanceId() ||
            bot->GetDistance(member) > BLESSING_RANGE || !bot->IsWithinLOSInMap(member))
            continue;
        bool const hasMana = (member->GetMaxPower(POWER_MANA) > 0);
        char const* const spell =
            CompanionPullReadinessLogic::SelectDefaultPaladinBlessing(hasMana, knowsWisdom, knowsKings, knowsMight);
        if (!spell || !*spell)
            continue;
        if (HasFreshBlessingFromAnyone(botAI, member, spell, recastMs))
            continue;
        if (!botAI->CanCastSpell(spell, member))
            continue;
        work.target = member;
        work.spell = spell;
        return work;
    }
    return work;
}

// First entry of the list whose target lacks the blessing (from anyone, incl. Greater Blessing) or has under
// BlessingRecastMs left. One blessing per target: the first list entry for a target wins. Unlisted group members
// (and random Paladin bots in dungeons) fall back to the default rule: Wisdom for mana users, Kings (or Might)
// for non-mana users.
BlessingWork FindBlessingWork(PlayerbotAI* botAI, Player* bot)
{
    BlessingWork work;
    uint32 maxMana = bot->GetMaxPower(POWER_MANA);
    if (maxMana && bot->GetPower(POWER_MANA) * 100 / maxMana < MIN_MANA_PCT_FOR_BUFFS)
        return work;

    int32 recastMs = static_cast<int32>(FloatOption("AiPlayerbot.Companion.Class.Blessings.RecastBelowMs",
                                                    static_cast<float>(DEFAULT_BLESSING_RECAST_MS)));
    std::set<Unit*> seen;
    if (IsCompanionBot(bot))
    {
        std::string list = PerCompanionOption(bot, "Blessings", DEFAULT_ALDRIC_BLESSINGS);
        for (std::string const& entry : SplitList(list, ','))
        {
            size_t colon = entry.find(':');
            if (colon == std::string::npos)
                continue;
            std::string targetToken = Lower(Trim(entry.substr(0, colon)));
            std::string blessing = Lower(Trim(entry.substr(colon + 1)));
            if (targetToken.empty() || blessing.empty())
                continue;
            Unit* unit = ResolveBlessingTarget(bot, targetToken);
            if (!unit || !unit->IsAlive() || seen.count(unit))
                continue;
            std::string spell = "blessing of " + blessing;
            if (!botAI->HasSpell(spell))
                continue;   // only blessings he knows
            if (unit->GetMapId() != bot->GetMapId() || bot->GetDistance(unit) > BLESSING_RANGE ||
                !bot->IsWithinLOSInMap(unit))
                continue;
            if (HasFreshBlessingFromAnyone(botAI, unit, spell, recastMs))
            {
                seen.insert(unit);
                continue;
            }
            if (!botAI->CanCastSpell(spell, unit))
                continue;
            seen.insert(unit);
            work.target = unit;
            work.spell = spell;
            return work;
        }
    }
    return FindDefaultGroupBlessingWork(botAI, bot, recastMs, seen);
}

// --- Consumables -----------------------------------------------------------------------------------------------

struct ConsumableEntry
{
    uint32 itemId = 0;
    uint32 count = 0;
    bool autoPick = false;   // chosen by AddAutoConsumables: only the wanted count stays in the bags
};

// Consumable item ids by lower-case name, built once from the item templates.
uint32 ConsumableIdByName(std::string const& lowerName)
{
    static std::once_flag built;
    static std::unordered_map<std::string, uint32> byName;
    std::call_once(built, [] {
        ItemTemplateContainer const* store = sObjectMgr->GetItemTemplateStore();
        if (!store)
            return;
        for (auto const& pair : *store)
            if (pair.second.Class == ITEM_CLASS_CONSUMABLE)
                byName[Lower(pair.second.Name1)] = pair.first;
    });
    auto it = byName.find(lowerName);
    return it == byName.end() ? 0 : it->second;
}

// What a companion's buffs should come from. Hunters count as agility users and also take mana oil.
std::uint8_t ElixirRoles(Player* bot)
{
    using CompanionElixir::R;
    using CompanionElixir::Role;
    if (PlayerbotAI::IsTank(bot, true))
        return R(Role::Tank);
    if (PlayerbotAI::IsHeal(bot, true))
        return R(Role::Healer);
    switch (bot->getClass())
    {
        case CLASS_ROGUE:
        case CLASS_HUNTER:
            return R(Role::Agility);
        case CLASS_WARRIOR:
        case CLASS_DEATH_KNIGHT:
        case CLASS_PALADIN:
            return R(Role::Strength);
        case CLASS_MAGE:
        case CLASS_WARLOCK:
        case CLASS_PRIEST:
            return R(Role::Caster);
        case CLASS_SHAMAN:
        case CLASS_DRUID:
            return PlayerbotAI::IsCaster(bot, true) ? R(Role::Caster) : R(Role::Agility);
        default:
            return 0;
    }
}

// The buffs a companion picks for itself from the guild bank (AiPlayerbot.Companion.Class.Consumables.Auto).
void AddAutoConsumables(Player* bot, std::vector<ConsumableEntry>& entries)
{
    if (!sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.Class.Consumables.Auto", true, false))
        return;
    std::uint8_t const roles = ElixirRoles(bot);
    uint32 const guildId = bot->GetGuildId();
    auto carried = [bot](uint32 item) { return bot->HasItemCount(item, 1); };
    auto banked = [guildId](uint32 item) { return guildId && CompanionDuty::BankStock(guildId, item) > 0; };
    for (CompanionElixir::Slot slot :
         { CompanionElixir::Slot::Battle, CompanionElixir::Slot::Guardian, CompanionElixir::Slot::Weapon })
    {
        std::uint8_t slotRoles = roles;
        if (slot == CompanionElixir::Slot::Weapon)
        {
            // Shamans imbue their own weapons. Hunters and paladins use mana but want mana oil, not wizard oil.
            if (bot->getClass() == CLASS_SHAMAN || !bot->GetMaxPower(POWER_MANA))
                continue;
            if (bot->getClass() == CLASS_HUNTER || bot->getClass() == CLASS_PALADIN)
                slotRoles = CompanionElixir::R(CompanionElixir::Role::Healer);
        }
        uint32 const item = CompanionElixir::Pick(slot, slotRoles, bot->GetLevel(), carried, banked);
        if (!item)
            continue;
        bool const listed = std::any_of(entries.begin(), entries.end(),
                                        [item](ConsumableEntry const& e) { return e.itemId == item; });
        if (!listed)
            entries.push_back({item, CompanionElixir::WantedCount(slot), true});
    }
}

// "Minor Mana Oil:1,Smoked Sagefish:5" -> item ids and wanted counts. Unknown names are skipped.
std::vector<ConsumableEntry> ParseConsumables(Player* bot)
{
    std::vector<ConsumableEntry> entries;
    std::string list = PerCompanionOption(bot, "Consumables", DEFAULT_ALDRIC_CONSUMABLES);
    for (std::string const& part : SplitList(list, ','))
    {
        std::string name = part;
        uint32 count = 1;
        size_t colon = part.rfind(':');
        if (colon != std::string::npos)
        {
            name = Trim(part.substr(0, colon));
            try
            {
                count = static_cast<uint32>(std::stoul(Trim(part.substr(colon + 1))));
            }
            catch (...)
            {
                count = 1;
            }
        }
        uint32 id = ConsumableIdByName(Lower(name));
        if (id)
            entries.push_back({id, count});
    }
    AddAutoConsumables(bot, entries);
    return entries;
}

bool IsFoodTemplate(ItemTemplate const* proto)
{
    return proto && proto->Class == ITEM_CLASS_CONSUMABLE && proto->SubClass == ITEM_SUBCLASS_FOOD;
}

// A weapon enchant item (oil, stone): one of its spells has the temporary item enchant effect.
bool IsWeaponEnchantTemplate(ItemTemplate const* proto)
{
    if (!proto || proto->Class != ITEM_CLASS_CONSUMABLE)
        return false;
    for (uint8 i = 0; i < MAX_ITEM_PROTO_SPELLS; ++i)
    {
        SpellInfo const* info = proto->Spells[i].SpellId ? sSpellMgr->GetSpellInfo(proto->Spells[i].SpellId) : nullptr;
        if (!info)
            continue;
        for (SpellEffectInfo const& effect : info->Effects)
            if (effect.Effect == SPELL_EFFECT_ENCHANT_ITEM_TEMPORARY)
                return true;
    }
    return false;
}

bool IsEating(Player* bot)
{
    return bot->getStandState() == UNIT_STAND_STATE_SIT && bot->HasAuraType(SPELL_AURA_MOD_REGEN);
}

struct UseTimes
{
    uint32 oilMs = 0;
    uint32 foodMs = 0;
};
std::mutex gUseMutex;
std::unordered_map<uint32, UseTimes> gUseTimes;   // low guid -> last oil and food use

bool RecentlyUsed(Player* bot, bool food, uint32 retryMs)
{
    std::lock_guard<std::mutex> lock(gUseMutex);
    auto it = gUseTimes.find(bot->GetGUID().GetCounter());
    if (it == gUseTimes.end())
        return false;
    uint32 last = food ? it->second.foodMs : it->second.oilMs;
    return last && getMSTimeDiff(last, getMSTime()) < retryMs;
}

void NoteUsed(Player* bot, bool food)
{
    std::lock_guard<std::mutex> lock(gUseMutex);
    UseTimes& times = gUseTimes[bot->GetGUID().GetCounter()];
    (food ? times.foodMs : times.oilMs) = getMSTime();
}

// Food to eat now: listed, in the bags, no Well Fed (or Brain Food) buff, not eating, not eaten recently.
Item* FoodToEat(PlayerbotAI* botAI, Player* bot)
{
    if (bot->IsInCombat() || IsEating(bot) || RecentlyUsed(bot, true, FOOD_RETRY_MS) ||
        botAI->HasAura("well fed", bot) || botAI->HasAura("brain food", bot))
        return nullptr;
    for (ConsumableEntry const& entry : ParseConsumables(bot))
    {
        ItemTemplate const* proto = sObjectMgr->GetItemTemplate(entry.itemId);
        if (!IsFoodTemplate(proto) || proto->RequiredLevel > bot->GetLevel())
            continue;
        if (Item* item = bot->GetItemByEntry(entry.itemId))
            return item;
    }
    return nullptr;
}

constexpr uint32 ELIXIR_RETRY_MS = 300000;   // a refused elixir is not retried at once
std::unordered_map<uint64, uint32> gElixirMs;   // (low guid << 8 | slot) -> last drink, under gUseMutex

// An elixir to drink now: chosen above, in the bags, and no elixir of its slot already on the bot.
Item* ElixirToDrink(Player* bot, uint64* keyOut)
{
    if (bot->IsInCombat() || bot->IsMounted() || bot->IsInFlight())
        return nullptr;
    // Not while running an errand in town (crafting, fishing, banking): the buff would be wasted there.
    if (!bot->GetGroup() && !CompanionDuty::ActiveName(bot->GetGUID().GetCounter()).empty())
        return nullptr;
    for (ConsumableEntry const& entry : ParseConsumables(bot))
    {
        for (CompanionElixir::Entry const& elixir : CompanionElixir::ENTRIES)
        {
            if (elixir.item != entry.itemId || !elixir.spell || bot->GetLevel() < elixir.level)
                continue;
            bool buffed = false;
            for (CompanionElixir::Entry const& other : CompanionElixir::ENTRIES)
                if (other.slot == elixir.slot && other.spell && bot->HasAura(other.spell))
                    buffed = true;
            Item* item = buffed ? nullptr : bot->GetItemByEntry(entry.itemId);
            if (!item)
                continue;
            uint64 const key = (uint64(bot->GetGUID().GetCounter()) << 8) | uint8(elixir.slot);
            std::lock_guard<std::mutex> lock(gUseMutex);
            auto it = gElixirMs.find(key);
            if (it != gElixirMs.end() && getMSTimeDiff(it->second, getMSTime()) < ELIXIR_RETRY_MS)
                continue;
            if (keyOut)
                *keyOut = key;
            return item;
        }
    }
    return nullptr;
}

// Oil to apply now: the listed weapon enchant in the bags with the highest required level the bot can use, only
// when the main hand has no temporary enchant.
Item* OilToApply(Player* bot, Item** weaponOut)
{
    if (bot->IsInCombat() || RecentlyUsed(bot, false, OIL_RETRY_MS))
        return nullptr;
    Item* weapon = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, EQUIPMENT_SLOT_MAINHAND);
    if (!weapon || weapon->GetEnchantmentId(TEMP_ENCHANTMENT_SLOT) != 0)
        return nullptr;
    Item* best = nullptr;
    uint32 bestLevel = 0;
    for (ConsumableEntry const& entry : ParseConsumables(bot))
    {
        ItemTemplate const* proto = sObjectMgr->GetItemTemplate(entry.itemId);
        if (!IsWeaponEnchantTemplate(proto) || proto->RequiredLevel > bot->GetLevel())
            continue;
        Item* item = bot->GetItemByEntry(entry.itemId);
        if (item && (!best || proto->RequiredLevel >= bestLevel))
        {
            best = item;
            bestLevel = proto->RequiredLevel;
        }
    }
    if (best && weaponOut)
        *weaponOut = weapon;
    return best;
}

// --- Pet and diamond -------------------------------------------------------------------------------------------

std::mutex gPetMutex;
std::set<uint32> gDiamondActive;   // low guids of hunters whose pet is currently sent at the diamond unit
std::set<uint32> gCoopPassivePets; // low guids of bot-only coop pet owners whose pet is held passive pre-pull (#308 N7)

bool InBotOnlyCoopDungeon(Player* player)
{
    return player && player->GetGroup() && player->GetMap() && player->GetMap()->IsDungeon() &&
           !sCompanionBotMgr.IsGroupedWithOwner(player) && sCompanionBotMgr.IsInAuthorizedCoopGroup(player);
}

bool WantCoopPetPassive(Player* player)
{
    if (!InBotOnlyCoopDungeon(player))
        return false;
    Group* group = player->GetGroup();
    Player* tank = CompanionLead::GroupLead(group, player);
    bool const tankSame = (tank && tank->IsAlive() && tank->IsInWorld() && tank->GetMap() == player->GetMap() &&
                           tank->GetInstanceId() == player->GetInstanceId());
    bool groupInCombat = false;
    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* m = itr->GetSource();
        if (m && m->IsInWorld() && m->GetMap() == player->GetMap() && m->GetInstanceId() == player->GetInstanceId() &&
            m->IsInCombat())
        {
            groupInCombat = true;
            break;
        }
    }
    CompanionPullReadinessLogic::CoopPetHoldInput in;
    in.isGroupedWithOwner = false;
    in.inAuthorizedCoopGroup = true;
    in.inDungeon = true;
    in.tankAliveSameInstance = tankSame;
    in.tankInCombat = tankSame && tank->IsInCombat();
    in.tankHasAggro = tankSame && (!tank->getAttackers().empty() ||
                                   (tank->GetVictim() && tank->GetVictim()->IsAlive() && tank->GetVictim()->IsInCombat()));
    in.groupInCombat = groupInCombat;
    return CompanionPullReadinessLogic::ShouldCoopPetHoldPassive(in);
}

bool PetHasAutocast(Pet* pet, uint32 spellId)
{
    return std::find(pet->m_autospells.begin(), pet->m_autospells.end(), spellId) != pet->m_autospells.end();
}

// Sends the pet at the unit, like PetAttackAction does.
void PetAttackUnit(Pet* pet, Unit* target)
{
    CharmInfo* charmInfo = pet->GetCharmInfo();
    if (!charmInfo || !pet->ToCreature() || !pet->ToCreature()->AI())
        return;
    pet->ClearUnitState(UNIT_STATE_FOLLOW);
    pet->AttackStop();
    pet->SetTarget(target->GetGUID());
    charmInfo->SetIsCommandAttack(true);
    charmInfo->SetIsAtStay(false);
    charmInfo->SetIsFollowing(false);
    charmInfo->SetIsCommandFollow(false);
    charmInfo->SetIsReturning(false);
    pet->ToCreature()->AI()->AttackStart(target);
}

// The pet gives up the diamond unit: back on the hunter's own target, or to her side.
void PetReturn(Pet* pet, Player* bot)
{
    Unit* mine = bot->GetVictim();
    if (mine && mine->IsAlive())
    {
        PetAttackUnit(pet, mine);
        return;
    }
    CharmInfo* charmInfo = pet->GetCharmInfo();
    pet->AttackStop();
    if (charmInfo)
    {
        charmInfo->SetIsCommandAttack(false);
        charmInfo->SetIsReturning(true);
    }
}

// Growl autocast: off in dungeons and raids unless the diamond unit lives; on elsewhere. True when it differs now.
bool GrowlMismatch(Pet* pet, bool wantGrowl)
{
    for (auto const& pair : pet->m_spells)
    {
        if (pair.second.state == PETSPELL_REMOVED)
            continue;
        SpellInfo const* info = sSpellMgr->GetSpellInfo(pair.first);
        if (SpellNameIs(info, "Growl") && info->IsAutocastable() && PetHasAutocast(pet, pair.first) != wantGrowl)
            return true;
    }
    return false;
}

// The pet's Furious Howl (any rank it knows), or 0.
uint32 FuriousHowlId(Pet* pet)
{
    for (auto const& pair : pet->m_spells)
    {
        if (pair.second.state == PETSPELL_REMOVED)
            continue;
        if (SpellNameIs(sSpellMgr->GetSpellInfo(pair.first), "Furious Howl"))
            return pair.first;
    }
    return 0;
}

bool DiamondWanted()
{
    return CompanionClass::ItemEnabled("DiamondTank");
}

bool WantGrowl(PlayerbotAI* botAI, Player* bot)
{
    return !InInstance(bot) || (DiamondWanted() && CompanionClass::DiamondUnit(botAI) != nullptr);
}

// --- Rogue -----------------------------------------------------------------------------------------------------

// A hostile unit that the group has engaged: the lead assist target, else a tank member's victim.
Unit* EngagedGroupTarget(PlayerbotAI* botAI, Player* bot)
{
    if (Unit* assist = CompanionLead::AssistTarget(botAI))
        return assist;
    Group* group = bot->GetGroup();
    if (!group)
        return nullptr;
    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* member = itr->GetSource();
        if (!member || member == bot || !member->IsAlive() || !PlayerbotAI::IsTank(member))
            continue;
        Unit* victim = member->GetVictim();
        if (victim && victim->IsAlive() && victim->IsCreature() && bot->IsHostileTo(victim) &&
            bot->GetDistance(victim) <= OPENER_RANGE && member->IsInCombat())
            return victim;
    }
    return nullptr;
}

std::mutex gOpenerMutex;
std::unordered_map<uint32, uint32> gOpenerStart;   // low guid -> ms of the first opener tick on this fight

// Units fighting the group close to the rogue.
uint32 NearbyAttackers(PlayerbotAI* botAI, Player* bot)
{
    uint32 count = 0;
    GuidVector attackers = botAI->GetAiObjectContext()->GetValue<GuidVector>("attackers")->Get();
    for (ObjectGuid guid : attackers)
    {
        Unit* unit = botAI->GetUnit(guid);
        if (unit && unit->IsAlive() && bot->GetDistance(unit) <= BURST_RADIUS)
            ++count;
    }
    return count;
}

// --- Triggers --------------------------------------------------------------------------------------------------

// Common guard: a living companion with the master switch on. Check() holds the item rule.
class ClassTrigger : public Trigger
{
public:
    ClassTrigger(PlayerbotAI* botAI, std::string const& name, int32 checkIntervalMs = 1)
        : Trigger(botAI, name, checkIntervalMs)
    {
    }

    bool IsActive() override
    {
        Player* player = botAI->GetBot();
        if (!player || !player->IsAlive() || !IsCompanionBot(player) || !CompanionClass::MasterEnabled())
            return false;
        return Check(player);
    }

protected:
    virtual bool Check(Player* player) = 0;
};

class FreeHeroicStrikeTrigger : public ClassTrigger
{
public:
    FreeHeroicStrikeTrigger(PlayerbotAI* botAI) : ClassTrigger(botAI, "companion free heroic strike") {}

protected:
    bool Check(Player* player) override
    {
        if (player->getClass() != CLASS_WARRIOR || !CompanionClass::ItemEnabled("RevengeGlyph"))
            return false;
        uint32 buff = RevengeGlyphBuff(player);
        if (!buff || !player->HasAura(buff))
            return false;
        Unit* victim = player->GetVictim();
        return victim && victim->IsAlive() && player->IsWithinMeleeRange(victim);
    }
};

// --- Companion Resto Druid healing rotation (Rejuv <= 90%, Regrowth <= 65%, Healing Touch <= 45% / fallback) ---

struct RestoDruidHealWork
{
    Player* target = nullptr;
    char const* spell = "";
};

RestoDruidHealWork FindRestoDruidHealWork(PlayerbotAI* botAI, Player* bot)
{
    RestoDruidHealWork best;
    if (!bot || !botAI || bot->getClass() != CLASS_DRUID || !PlayerbotAI::IsHeal(bot) || !bot->IsAlive() ||
        bot->IsMounted() || bot->IsNonMeleeSpellCast(false))
        return best;
    // Do not break Travel/Aquatic/Bear/Cat form unexpectedly; heal only in caster or Tree of Life form.
    ShapeshiftForm const form = bot->GetShapeshiftForm();
    if (form != FORM_NONE && form != FORM_TREE)
        return best;
    Group* group = bot->GetGroup();
    if (!group)
        return best;

    float const rejuvBelow = FloatOption("AiPlayerbot.Companion.Class.DruidHeal.RejuvBelowPct",
                                         CompanionPullReadinessLogic::RESTO_DRUID_REJUV_BELOW_PCT);
    float const regrowthBelow = FloatOption("AiPlayerbot.Companion.Class.DruidHeal.RegrowthBelowPct",
                                            CompanionPullReadinessLogic::RESTO_DRUID_REGROWTH_BELOW_PCT);
    float const emergencyBelow = FloatOption("AiPlayerbot.Companion.Class.DruidHeal.EmergencyBelowPct",
                                             CompanionPullReadinessLogic::RESTO_DRUID_EMERGENCY_BELOW_PCT);
    bool const ownerCovers = sCompanionBotMgr.IsGroupedWithOwner(bot) && HealerCovers(bot);
    float const maxHpFilter = ownerCovers ? emergencyBelow : rejuvBelow;
    uint32 const maxMana = bot->GetMaxPower(POWER_MANA);
    float const manaPct = maxMana > 0 ? (static_cast<float>(bot->GetPower(POWER_MANA)) * 100.0f / maxMana) : 100.0f;
    bool const inCombat = bot->IsInCombat();
    bool const hasNs = (botAI->GetAura("nature's swiftness", bot, true) != nullptr);

    float bestScore = 1e9f;
    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* member = itr->GetSource();
        if (!member || !member->IsAlive() || !member->IsInWorld() || member->GetMapId() != bot->GetMapId() ||
            member->GetInstanceId() != bot->GetInstanceId())
            continue;
        // Cheap HP filter FIRST before distance / LOS raycast.
        float const hpPct = member->GetHealthPct();
        if (hpPct > maxHpFilter)
            continue;
        if (bot->GetDistance(member) > 40.0f || !bot->IsWithinLOSInMap(member))
            continue;

        CompanionPullReadinessLogic::RestoDruidHealInput in;
        in.healthPct = hpPct;
        in.healerManaPct = manaPct;
        in.inCombat = inCombat;
        in.ownerHealerCovers = ownerCovers;
        in.hasRejuv = (botAI->GetAura("rejuvenation", member, true) != nullptr);
        in.hasRegrowth = (botAI->GetAura("regrowth", member, true) != nullptr);
        in.canRejuv = botAI->CanCastSpell("rejuvenation", member);
        in.canRegrowth = botAI->CanCastSpell("regrowth", member);
        in.canHealingTouch = botAI->CanCastSpell("healing touch", member);
        in.canSwiftmend = botAI->CanCastSpell("swiftmend", member);
        in.hasNaturesSwiftnessAura = hasNs;
        in.isTank = PlayerbotAI::IsTank(member);
        in.rejuvBelowPct = rejuvBelow;
        in.regrowthBelowPct = regrowthBelow;
        in.emergencyBelowPct = emergencyBelow;

        CompanionPullReadinessLogic::RestoDruidHealSpell const chosen =
            CompanionPullReadinessLogic::SelectRestoDruidHeal(in);
        if (chosen == CompanionPullReadinessLogic::RestoDruidHealSpell::None)
            continue;
        float const score = CompanionPullReadinessLogic::RestoDruidTargetUrgencyScore(hpPct, in.isTank);
        if (score < bestScore)
        {
            bestScore = score;
            best.target = member;
            best.spell = CompanionPullReadinessLogic::RestoDruidHealSpellName(chosen);
        }
    }
    return best;
}

class PaladinHealTrigger : public ClassTrigger
{
public:
    PaladinHealTrigger(PlayerbotAI* botAI) : ClassTrigger(botAI, "companion paladin heal") {}

protected:
    bool Check(Player* player) override
    {
        if (player->getClass() == CLASS_DRUID && PlayerbotAI::IsHeal(player))
            return CompanionClass::ItemEnabled("DruidHeal") && FindRestoDruidHealWork(botAI, player).target != nullptr;
        return player->getClass() == CLASS_PALADIN && CompanionClass::ItemEnabled("PaladinHeal") &&
               HealTarget(player) != nullptr;
    }
};

class GiftTrigger : public ClassTrigger
{
public:
    GiftTrigger(PlayerbotAI* botAI) : ClassTrigger(botAI, "companion gift of the naaru", 1000) {}

protected:
    bool Check(Player* player) override
    {
        if (!CompanionClass::ItemEnabled("GiftOfTheNaaru"))
            return false;
        Player* target = GiftTarget(botAI, player);
        return target && botAI->CanCastSpell("gift of the naaru", target);
    }
};

class BlessingTrigger : public ClassTrigger
{
public:
    BlessingTrigger(PlayerbotAI* botAI) : ClassTrigger(botAI, "companion blessing needed", 2000) {}

protected:
    bool Check(Player* player) override
    {
        if (player->getClass() != CLASS_PALADIN || !CompanionClass::ItemEnabled("Blessings") ||
            player->IsInCombat() || player->IsMounted())
            return false;
        return FindBlessingWork(botAI, player).target != nullptr;
    }
};

class ConsumableTrigger : public ClassTrigger
{
public:
    ConsumableTrigger(PlayerbotAI* botAI) : ClassTrigger(botAI, "companion consumable needed", 2000) {}

protected:
    bool Check(Player* player) override
    {
        if (!CompanionClass::ItemEnabled("Consumables") || player->IsInCombat() || player->IsMounted())
            return false;
        return FoodToEat(botAI, player) != nullptr || OilToApply(player, nullptr) != nullptr ||
               ElixirToDrink(player, nullptr) != nullptr;
    }
};

class PetControlTrigger : public ClassTrigger
{
public:
    PetControlTrigger(PlayerbotAI* botAI) : ClassTrigger(botAI, "companion pet control", 500) {}

protected:
    bool Check(Player* player) override
    {
        uint8 const cls = player->getClass();
        if (cls != CLASS_HUNTER && cls != CLASS_WARLOCK)
            return false;
        Pet* pet = player->GetPet();
        if (!pet || !pet->IsAlive())
            return false;
        // #308 N7: bot-only coop pre-pull pet passive discipline (Hunter & Warlock).
        // Restore ONLY what this module tracked in gCoopPassivePets (never overrides owner/raid passive).
        bool const inCoopDungeon = InBotOnlyCoopDungeon(player);
        bool const wantPassive = inCoopDungeon && WantCoopPetPassive(player);
        bool const petIsPassive = (pet->GetReactState() == REACT_PASSIVE);
        bool coopTracked = false;
        {
            std::lock_guard<std::mutex> lock(gPetMutex);
            coopTracked = gCoopPassivePets.count(player->GetGUID().GetCounter()) > 0;
        }
        if (wantPassive && (!petIsPassive || pet->GetVictim() != nullptr || !coopTracked))
            return true;
        if (CompanionPullReadinessLogic::ShouldRestoreTrackedCoopPetDefensive(coopTracked, wantPassive))
            return true;
        if (cls != CLASS_HUNTER)
            return false;
        bool growl = CompanionClass::ItemEnabled("PetGrowl");
        if (growl && GrowlMismatch(pet, WantGrowl(botAI, player)))
            return true;
        if (!DiamondWanted())
            return false;
        bool tracked;
        {
            std::lock_guard<std::mutex> lock(gPetMutex);
            tracked = gDiamondActive.count(player->GetGUID().GetCounter()) > 0;
        }
        Unit* diamond = CompanionClass::DiamondUnit(botAI);
        if (diamond && player->IsInCombat())
            return pet->GetVictim() != diamond;
        return tracked && !diamond;
    }
};

class FuriousHowlTrigger : public ClassTrigger
{
public:
    FuriousHowlTrigger(PlayerbotAI* botAI) : ClassTrigger(botAI, "companion furious howl", 1000) {}

protected:
    bool Check(Player* player) override
    {
        if (player->getClass() != CLASS_HUNTER || !player->IsInCombat() || !CompanionClass::ItemEnabled("FuriousHowl"))
            return false;
        Pet* pet = player->GetPet();
        if (!pet || !pet->IsAlive() || pet->IsNonMeleeSpellCast(false))
            return false;
        uint32 spellId = FuriousHowlId(pet);
        return spellId && !pet->HasSpellCooldown(spellId);
    }
};

class RogueStealthUpTrigger : public ClassTrigger
{
public:
    RogueStealthUpTrigger(PlayerbotAI* botAI) : ClassTrigger(botAI, "companion rogue stealth up", 2000) {}

protected:
    bool Check(Player* player) override
    {
        if (player->getClass() != CLASS_ROGUE || !CompanionClass::ItemEnabled("RogueOpener") || !InInstance(player) ||
            !player->GetGroup() || player->IsInCombat() || player->IsMounted() ||
            player->HasAuraType(SPELL_AURA_MOD_STEALTH))
            return false;
        return botAI->HasSpell("stealth") && botAI->CanCastSpell("stealth", player);
    }
};

class RogueOpenerTrigger : public ClassTrigger
{
public:
    RogueOpenerTrigger(PlayerbotAI* botAI) : ClassTrigger(botAI, "companion rogue opener") {}

protected:
    bool Check(Player* player) override
    {
        if (player->getClass() != CLASS_ROGUE || !CompanionClass::ItemEnabled("RogueOpener") || !InInstance(player) ||
            player->IsInCombat() || !player->HasAuraType(SPELL_AURA_MOD_STEALTH))
        {
            std::lock_guard<std::mutex> lock(gOpenerMutex);
            gOpenerStart.erase(player->GetGUID().GetCounter());
            return false;
        }
        return EngagedGroupTarget(botAI, player) != nullptr;
    }
};

class RogueFinisherTrigger : public ClassTrigger
{
public:
    RogueFinisherTrigger(PlayerbotAI* botAI) : ClassTrigger(botAI, "companion rogue finisher") {}

protected:
    bool Check(Player* player) override
    {
        if (player->getClass() != CLASS_ROGUE || !CompanionClass::ItemEnabled("RogueRotation"))
            return false;
        return AI_VALUE2(uint8, "combo", "current target") >= 5;
    }
};

// Blade Flurry and Adrenaline Rush: only when trained, not already on, and two or more units fight next to the rogue.
class RogueBurstTrigger : public ClassTrigger
{
public:
    RogueBurstTrigger(PlayerbotAI* botAI, std::string const& triggerName, char const* spellName)
        : ClassTrigger(botAI, triggerName, 1000), _spellName(spellName)
    {
    }

protected:
    bool Check(Player* player) override
    {
        if (player->getClass() != CLASS_ROGUE || !player->IsInCombat() || !CompanionClass::ItemEnabled("RogueBurst") ||
            !botAI->HasSpell(_spellName) || botAI->HasAura(_spellName, player))
            return false;
        return NearbyAttackers(botAI, player) >= BURST_MIN_UNITS && botAI->CanCastSpell(_spellName, player);
    }

private:
    std::string _spellName;
};

// --- Actions ---------------------------------------------------------------------------------------------------

class PaladinHealAction : public Action
{
public:
    PaladinHealAction(PlayerbotAI* botAI) : Action(botAI, "companion paladin heal") {}

    bool Execute(Event /*event*/) override
    {
        if (bot->getClass() == CLASS_DRUID && PlayerbotAI::IsHeal(bot))
        {
            RestoDruidHealWork const work = FindRestoDruidHealWork(botAI, bot);
            if (!work.target || !work.spell || !*work.spell || !botAI->CanCastSpell(work.spell, work.target))
                return false;
            bool const cast = botAI->CastSpell(work.spell, work.target);
            if (cast)
                LOG_INFO("playerbots", "Companion {}: resto_druid_heal target={} hp={} spell='{}'", bot->GetName(),
                         work.target->GetName(), static_cast<uint32>(work.target->GetHealthPct()), work.spell);
            return cast;
        }
        Player* target = HealTarget(bot);
        if (!target || !botAI->CanCastSpell("flash of light", target))
            return false;
        bool cast = botAI->CastSpell("flash of light", target);
        if (cast)
            LOG_INFO("playerbots", "Companion {}: heal target={} hp={} healer_covers={}", bot->GetName(),
                     target->GetName(), static_cast<uint32>(target->GetHealthPct()), HealerCovers(bot) ? 1 : 0);
        return cast;
    }
};

class GiftAction : public Action
{
public:
    GiftAction(PlayerbotAI* botAI) : Action(botAI, "companion gift of the naaru") {}

    bool Execute(Event /*event*/) override
    {
        Player* target = GiftTarget(botAI, bot);
        if (!target || !botAI->CanCastSpell("gift of the naaru", target))
            return false;
        bool cast = botAI->CastSpell("gift of the naaru", target);
        if (cast)
            LOG_INFO("playerbots", "Companion {}: gift target={} hp={}", bot->GetName(), target->GetName(),
                     static_cast<uint32>(target->GetHealthPct()));
        return cast;
    }
};

class BlessAction : public Action
{
public:
    BlessAction(PlayerbotAI* botAI) : Action(botAI, "companion bless") {}

    bool Execute(Event /*event*/) override
    {
        BlessingWork work = FindBlessingWork(botAI, bot);
        if (!work.target || !botAI->CanCastSpell(work.spell, work.target))
            return false;
        bool cast = botAI->CastSpell(work.spell, work.target);
        if (cast)
            LOG_INFO("playerbots", "Companion {}: bless target={} spell='{}'", bot->GetName(), work.target->GetName(),
                     work.spell);
        return cast;
    }
};

class UseConsumableAction : public UseItemAction
{
public:
    UseConsumableAction(PlayerbotAI* botAI) : UseItemAction(botAI, "companion use consumable") {}

    // UseItemAction::isPossible counts items named like the action; this action picks its own items.
    bool isPossible() override { return true; }

    bool Execute(Event /*event*/) override
    {
        if (bot->IsInCombat())
            return false;
        if (Item* food = FoodToEat(botAI, bot))
        {
            std::string name = food->GetTemplate()->Name1;
            // UseItem sets the next check delay for the length of the meal.
            if (UseItem(food, ObjectGuid::Empty, nullptr))
            {
                NoteUsed(bot, true);
                LOG_INFO("playerbots", "Companion {}: consumable use item='{}' kind=food", bot->GetName(), name);
                return true;
            }
        }
        uint64 elixirKey = 0;
        if (Item* elixir = ElixirToDrink(bot, &elixirKey))
        {
            std::string name = elixir->GetTemplate()->Name1;
            {
                std::lock_guard<std::mutex> lock(gUseMutex);
                gElixirMs[elixirKey] = getMSTime();
            }
            if (UseItem(elixir, ObjectGuid::Empty, nullptr))
            {
                LOG_INFO("playerbots", "Companion {}: consumable use item='{}' kind=elixir", bot->GetName(), name);
                return true;
            }
        }
        Item* weapon = nullptr;
        if (Item* oil = OilToApply(bot, &weapon))
        {
            std::string name = oil->GetTemplate()->Name1;
            if (UseItem(oil, ObjectGuid::Empty, weapon))
            {
                NoteUsed(bot, false);
                LOG_INFO("playerbots", "Companion {}: consumable use item='{}' kind=weapon", bot->GetName(), name);
                return true;
            }
        }
        return false;
    }
};

class PetControlAction : public Action
{
public:
    PetControlAction(PlayerbotAI* botAI) : Action(botAI, "companion pet control") {}

    bool Execute(Event /*event*/) override
    {
        Pet* pet = bot->GetPet();
        if (!pet || !pet->IsAlive())
            return false;
        bool acted = false;
        uint32 low = bot->GetGUID().GetCounter();

        // #308 N7: bot-only coop pre-pull pet passive discipline (Hunter & Warlock).
        // Restore ONLY what this module tracked in gCoopPassivePets.
        bool const inCoopDungeon = InBotOnlyCoopDungeon(bot);
        bool const wantPassive = inCoopDungeon && WantCoopPetPassive(bot);
        bool const petIsPassive = (pet->GetReactState() == REACT_PASSIVE);
        bool coopTracked = false;
        {
            std::lock_guard<std::mutex> lock(gPetMutex);
            coopTracked = gCoopPassivePets.count(low) > 0;
        }
        if (wantPassive)
        {
            if (!petIsPassive)
            {
                pet->SetReactState(REACT_PASSIVE);
                acted = true;
            }
            if (pet->GetVictim() != nullptr)
            {
                pet->AttackStop();
                if (CharmInfo* ci = pet->GetCharmInfo())
                {
                    ci->SetIsCommandAttack(false);
                    ci->SetIsFollowing(true);
                    ci->SetIsReturning(true);
                }
                acted = true;
            }
            if (!coopTracked)
            {
                {
                    std::lock_guard<std::mutex> lock(gPetMutex);
                    gCoopPassivePets.insert(low);
                }
                LOG_INFO("playerbots", "[Companion] {} coop pet passive (tank pre-pull)", bot->GetName());
                acted = true;
            }
        }
        else if (CompanionPullReadinessLogic::ShouldRestoreTrackedCoopPetDefensive(coopTracked, wantPassive))
        {
            if (petIsPassive)
                pet->SetReactState(REACT_DEFENSIVE);
            {
                std::lock_guard<std::mutex> lock(gPetMutex);
                gCoopPassivePets.erase(low);
            }
            LOG_INFO("playerbots", "[Companion] {} coop pet defensive ({})", bot->GetName(),
                     inCoopDungeon ? "tank engaged" : "outside coop dungeon");
            acted = true;
        }
        if (bot->getClass() != CLASS_HUNTER)
            return acted;

        // Growl autocast, and Furious Howl autocast stays on.
        bool changeGrowl = CompanionClass::ItemEnabled("PetGrowl");
        bool wantGrowl = changeGrowl && WantGrowl(botAI, bot);
        for (auto const& pair : pet->m_spells)
        {
            if (pair.second.state == PETSPELL_REMOVED)
                continue;
            SpellInfo const* info = sSpellMgr->GetSpellInfo(pair.first);
            if (!info || !info->IsAutocastable())
                continue;
            if (changeGrowl && SpellNameIs(info, "Growl") && PetHasAutocast(pet, pair.first) != wantGrowl)
            {
                pet->ToggleAutocast(info, wantGrowl);
                acted = true;
                LOG_INFO("playerbots", "Companion {}: pet growl={} instance={}", bot->GetName(), wantGrowl ? "on" : "off",
                         InInstance(bot) ? 1 : 0);
            }
            else if (CompanionClass::ItemEnabled("FuriousHowl") && SpellNameIs(info, "Furious Howl") &&
                     !PetHasAutocast(pet, pair.first))
            {
                pet->ToggleAutocast(info, true);
                acted = true;
            }
        }

        // Diamond: the pet holds the off-tank target while it lives; the hunter keeps her own target.
        if (DiamondWanted())
        {
            Unit* diamond = CompanionClass::DiamondUnit(botAI);
            bool tracked;
            {
                std::lock_guard<std::mutex> lock(gPetMutex);
                tracked = gDiamondActive.count(low) > 0;
            }
            if (diamond && bot->IsInCombat())
            {
                if (pet->GetVictim() != diamond)
                {
                    PetAttackUnit(pet, diamond);
                    acted = true;
                }
                if (!tracked)
                {
                    std::lock_guard<std::mutex> lock(gPetMutex);
                    gDiamondActive.insert(low);
                    LOG_INFO("playerbots", "Companion {}: pet diamond target={} growl=on", bot->GetName(),
                             diamond->GetName());
                }
            }
            else if (tracked && !diamond)
            {
                {
                    std::lock_guard<std::mutex> lock(gPetMutex);
                    gDiamondActive.erase(low);
                }
                PetReturn(pet, bot);
                acted = true;
                LOG_INFO("playerbots", "Companion {}: pet diamond over growl={}", bot->GetName(),
                         InInstance(bot) ? "off" : "on");
            }
        }
        return acted;
    }
};

class FuriousHowlAction : public Action
{
public:
    FuriousHowlAction(PlayerbotAI* botAI) : Action(botAI, "companion furious howl") {}

    bool Execute(Event /*event*/) override
    {
        Pet* pet = bot->GetPet();
        if (!pet || !pet->IsAlive() || pet->IsNonMeleeSpellCast(false))
            return false;
        uint32 spellId = FuriousHowlId(pet);
        if (!spellId || pet->HasSpellCooldown(spellId))
            return false;
        pet->CastSpell(pet, spellId, false);
        LOG_INFO("playerbots", "Companion {}: pet furious howl spell={}", bot->GetName(), spellId);
        return true;
    }
};

// --- #336 N10: Bot-only coop Resto Shaman heal priority + Tremor Totem + coop_heal telemetry ---
std::mutex gCoopHealLogMutex;
std::unordered_map<uint32, uint32> gCoopHealCastLogAt;
std::unordered_map<uint32, uint32> gCoopHealFailLogAt;

class CoopShamanHealTrigger : public ClassTrigger
{
public:
    CoopShamanHealTrigger(PlayerbotAI* botAI, std::string const& name, bool criticalOnly)
        : ClassTrigger(botAI, name), _criticalOnly(criticalOnly) {}

protected:
    bool Check(Player* player) override
    {
        if (!player || !player->IsAlive() || player->getClass() != CLASS_SHAMAN || !PlayerbotAI::IsHeal(player))
            return false;
        bool const isGroupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(player);
        bool const inAuthorizedCoop = sCompanionBotMgr.IsInAuthorizedCoopGroup(player);
        if (isGroupedWithOwner || !inAuthorizedCoop)
            return false;
        Unit* target = botAI->GetAiObjectContext()->GetValue<Unit*>("party member to heal")->Get();
        if (!target || !target->IsAlive())
            return false;
        float const hp = target->GetHealthPct();
        bool const partyCrit = (hp <= sPlayerbotAIConfig.criticalHealth);
        bool const partyLow = (hp <= sPlayerbotAIConfig.lowHealth);
        if (_criticalOnly && !partyCrit)
            return false;
        if (!_criticalOnly && !partyLow)
            return false;
        return CompanionPullReadinessLogic::EvaluateCoopShamanHealPriority(
                   isGroupedWithOwner, inAuthorizedCoop, true, partyCrit, partyLow)
            .overrideActive;
    }

private:
    bool _criticalOnly;
};

class CoopShamanHealAction : public Action
{
public:
    CoopShamanHealAction(PlayerbotAI* botAI, std::string const& name) : Action(botAI, name) {}

    bool Execute(Event /*event*/) override
    {
        if (!bot || !bot->IsAlive() || bot->getClass() != CLASS_SHAMAN || !PlayerbotAI::IsHeal(bot))
            return false;
        if (sCompanionBotMgr.IsGroupedWithOwner(bot) || !sCompanionBotMgr.IsInAuthorizedCoopGroup(bot))
            return false;

        Unit* target = botAI->GetAiObjectContext()->GetValue<Unit*>("party member to heal")->Get();
        if (!target || !target->IsAlive())
            return false;

        auto logCoopHeal = [&](char const* spellName, bool isCast, char const* reason) {
            uint32 const nowMs = getMSTime();
            uint32 const low = bot->GetGUID().GetCounter();
            bool shouldLog = false;
            {
                std::lock_guard<std::mutex> lk(gCoopHealLogMutex);
                auto& logMap = isCast ? gCoopHealCastLogAt : gCoopHealFailLogAt;
                uint32& last = logMap[low];
                if (last == 0 || getMSTimeDiff(last, nowMs) >= 3000u)
                {
                    last = nowMs;
                    shouldLog = true;
                }
            }
            if (shouldLog)
                LOG_INFO("playerbots",
                         "[Companion] {} coop_heal spell={} target={} targetHp={:.0f} mana={} result={} reason={}",
                         bot->GetName(), spellName, target->GetName(), target->GetHealthPct(),
                         bot->GetPower(POWER_MANA), isCast ? "cast" : "fail", reason);
        };

        // Match stock RestoShamanStrategy spell order: riptide -> healing wave -> lesser healing wave.
        static constexpr char const* kHealSpells[] = { "riptide", "healing wave", "lesser healing wave" };
        char const* firstKnown = "none";
        for (char const* spell : kHealSpells)
        {
            if (botAI->HasSpell(spell))
            {
                firstKnown = spell;
                break;
            }
        }
        if (std::string(firstKnown) == "none")
        {
            logCoopHeal("none", false, "no_spell");
            return false;
        }
        if (bot->IsNonMeleeSpellCast(false))
        {
            logCoopHeal(firstKnown, false, "casting");
            return false;
        }
        if (bot->GetDistance(target) > 40.0f)
        {
            logCoopHeal(firstKnown, false, "range");
            return false;
        }
        if (!bot->IsWithinLOSInMap(target))
        {
            logCoopHeal(firstKnown, false, "los");
            return false;
        }

        char const* failReason = "can_cast_false";
        for (char const* spell : kHealSpells)
        {
            uint32 const spellId = AI_VALUE2(uint32, "spell id", spell);
            if (!spellId)
                continue;
            bool const isInstant = (std::string(spell) == "riptide");
            if (!isInstant && bot->isMoving())
            {
                bot->StopMoving();
                if (bot->isMoving())
                {
                    failReason = "moving";
                    continue;
                }
            }
            if (bot->HasSpellCooldown(spellId))
            {
                failReason = "cooldown";
                continue;
            }
            if (SpellInfo const* sInfo = sSpellMgr->GetSpellInfo(spellId))
            {
                if (sInfo->PowerType == POWER_MANA &&
                    static_cast<uint32>(sInfo->CalcPowerCost(bot, sInfo->GetSchoolMask())) > bot->GetPower(POWER_MANA))
                {
                    failReason = "mana";
                    continue;
                }
                if (bot->GetGlobalCooldownMgr().HasGlobalCooldown(sInfo))
                {
                    failReason = "gcd";
                    continue;
                }
            }
            if (!botAI->CanCastSpell(spell, target))
            {
                failReason = "can_cast_false";
                continue;
            }
            if (botAI->CastSpell(spell, target))
            {
                logCoopHeal(spell, true, "none");
                return true;
            }
            failReason = "cast_failed";
        }
        logCoopHeal(firstKnown, false, failReason);
        return false;
    }
};

class CoopTremorTotemTrigger : public ClassTrigger
{
public:
    CoopTremorTotemTrigger(PlayerbotAI* botAI) : ClassTrigger(botAI, "companion coop tremor totem") {}

protected:
    bool Check(Player* player) override
    {
        if (!player || !player->IsAlive() || player->getClass() != CLASS_SHAMAN || !player->IsInCombat())
            return false;
        if (!botAI->HasSpell("tremor totem"))
            return false;
        bool const isGroupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(player);
        bool const inAuthorizedCoop = sCompanionBotMgr.IsInAuthorizedCoopGroup(player);
        if (isGroupedWithOwner || !inAuthorizedCoop)
            return false;
        Group* group = player->GetGroup();
        if (!group)
            return false;
        bool anyFeared = false;
        for (GroupReference* ref = group->GetFirstMember(); ref; ref = ref->next())
        {
            Player* m = ref->GetSource();
            if (m && m->IsInWorld() && m->IsAlive() && m->GetMapId() == player->GetMapId() &&
                m->HasAuraType(SPELL_AURA_MOD_FEAR))
            {
                anyFeared = true;
                break;
            }
        }
        bool const hasTremorUp = AI_VALUE2(bool, "has totem", "tremor totem");
        bool const spellReady = botAI->CanCastSpell("tremor totem", player);
        return CompanionPullReadinessLogic::ShouldCastCoopTremorTotem(
            isGroupedWithOwner, inAuthorizedCoop, true, true, hasTremorUp, spellReady, anyFeared);
    }
};

class CoopTremorTotemAction : public Action
{
public:
    CoopTremorTotemAction(PlayerbotAI* botAI) : Action(botAI, "companion coop tremor totem") {}

    bool Execute(Event /*event*/) override
    {
        if (!bot || !bot->IsAlive() || bot->getClass() != CLASS_SHAMAN)
            return false;
        if (sCompanionBotMgr.IsGroupedWithOwner(bot) || !sCompanionBotMgr.IsInAuthorizedCoopGroup(bot))
            return false;
        bool const ok = botAI->CastSpell("tremor totem", bot);
        LOG_INFO("playerbots", "[Companion] {} coop_tremor_totem result={}", bot->GetName(), ok ? "cast" : "fail");
        return ok;
    }
};

class RogueStealthUpAction : public Action
{
public:
    RogueStealthUpAction(PlayerbotAI* botAI) : Action(botAI, "companion rogue stealth up") {}

    bool Execute(Event /*event*/) override
    {
        if (!botAI->CanCastSpell("stealth", bot))
            return false;
        return botAI->CastSpell("stealth", bot);
    }
};

// Stealthed in a dungeon, the tank has engaged a unit: walk behind it and open with Garrote (known), else Cheap
// Shot, else Sinister Strike. After OPENER_GIVE_UP_MS the stock rotation takes over.
class RogueOpenerAction : public MovementAction
{
public:
    RogueOpenerAction(PlayerbotAI* botAI) : MovementAction(botAI, "companion rogue opener") {}

    bool Execute(Event /*event*/) override
    {
        Unit* target = EngagedGroupTarget(botAI, bot);
        if (!target)
            return false;

        uint32 low = bot->GetGUID().GetCounter();
        uint32 now = getMSTime();
        {
            std::lock_guard<std::mutex> lock(gOpenerMutex);
            auto it = gOpenerStart.find(low);
            if (it == gOpenerStart.end())
                gOpenerStart[low] = now;
            else if (getMSTimeDiff(it->second, now) > OPENER_GIVE_UP_MS)
                return false;
        }

        context->GetValue<Unit*>("current target")->Set(target);

        bool behind = !target->HasInArc(static_cast<float>(M_PI), bot);
        if (!behind || !bot->IsWithinMeleeRange(target))
        {
            float x = 0.0f;
            float y = 0.0f;
            float z = 0.0f;
            float angle = Position::NormalizeOrientation(target->GetOrientation() + static_cast<float>(M_PI));
            target->GetNearPoint(bot, x, y, z, 0.0f, MELEE_BEHIND_OFFSET, angle);
            MoveTo(bot->GetMapId(), x, y, z);
            return true;   // hold the opener until in position
        }

        char const* spell = botAI->HasSpell("garrote")
                                ? "garrote"
                                : (botAI->HasSpell("cheap shot") ? "cheap shot" : "sinister strike");
        if (botAI->CanCastSpell(spell, target) && botAI->CastSpell(spell, target))
            LOG_INFO("playerbots", "Companion {}: opener spell='{}' target={}", bot->GetName(), spell, target->GetName());
        return true;   // out of energy: wait for it
    }
};
std::mutex gPaladinBlessingOverlayMutex;
std::unordered_map<uint32, CompanionPullReadinessLogic::PaladinBlessingOverlayState> gPaladinBlessingOverlay;

void ApplyPaladinBlessingOverlay(PlayerbotAI* botAI, Player* bot, bool wantActive, bool manageCompanionNc)
{
    if (!botAI || !bot)
        return;
    uint32 const lowGuid = bot->GetGUID().GetCounter();
    CompanionPullReadinessLogic::PaladinBlessingOverlayDiff diff;
    {
        std::lock_guard<std::mutex> lk(gPaladinBlessingOverlayMutex);
        auto it = gPaladinBlessingOverlay.find(lowGuid);
        if (!wantActive && it == gPaladinBlessingOverlay.end())
            return;
        auto& state = (it != gPaladinBlessingOverlay.end()) ? it->second : gPaladinBlessingOverlay[lowGuid];
        diff = CompanionPullReadinessLogic::StepPaladinBlessingOverlay(
            state, wantActive, manageCompanionNc,
            [botAI](char const* name) { return botAI->HasStrategy(name, BOT_STATE_NON_COMBAT); });
        if (it != gPaladinBlessingOverlay.end() && !state.active)
            gPaladinBlessingOverlay.erase(it);
    }
    for (std::string const& s : diff.remove)
        botAI->ChangeStrategy("-" + s, BOT_STATE_NON_COMBAT);
    for (std::string const& s : diff.add)
        botAI->ChangeStrategy("+" + s, BOT_STATE_NON_COMBAT);
}
}  // namespace

// --- Public API ------------------------------------------------------------------------------------------------

namespace CompanionClass
{
// #360 Phase 2a: one line per cast start for the bot-only coop healer. Called from PlayerScript::OnPlayerSpellCast,
// which the core fires in Spell::cast() before TakePower(), so manaAtStart is the mana before the cost. Every cast is
// seen (instant casts too), not only the casts made inside the heal action. Logging only.
void OnCoopHealerCastStart(Player* healer, Spell* spell)
{
    // Hot path: runs for every cast by every player and bot. Cheapest checks first.
    if (!healer || !spell)
        return;
    uint8 const cls = healer->getClass();
    if (cls != CLASS_PRIEST && cls != CLASS_PALADIN && cls != CLASS_SHAMAN && cls != CLASS_DRUID)
        return;
    if (!GET_PLAYERBOT_AI(healer) || !PlayerbotAI::IsHeal(healer) || !sCompanionBotMgr.IsCompanion(healer))
        return;
    if (sCompanionBotMgr.IsGroupedWithOwner(healer) || !sCompanionBotMgr.IsInAuthorizedCoopGroup(healer))
        return;
    SpellInfo const* info = spell->GetSpellInfo();
    if (!info)
        return;
    Unit* target = spell->m_targets.GetUnitTarget();   // SpellCastTargets; Spell has no GetUnitTarget in this core
    LOG_INFO("playerbots",
             "[CompanionCoop] {} coop_cast spell={} id={} manaAtStart={} cost={} target={} targetHp={:.0f} inCombat={}",
             healer->GetName(), info->SpellName[0], info->Id, healer->GetPower(POWER_MANA),
             static_cast<uint32>(info->CalcPowerCost(healer, info->GetSchoolMask())),
             target ? target->GetName() : "none", target ? target->GetHealthPct() : 0.0f,
             healer->IsInCombat() ? 1 : 0);
}

bool MasterEnabled() { return BoolOption("AiPlayerbot.Companion.Class.Enabled", true); }

bool ItemEnabled(char const* item)
{
    return MasterEnabled() && BoolOption(std::string("AiPlayerbot.Companion.Class.") + item + ".Enabled", true);
}

float MendPetBelowPct()
{
    return FloatOption("AiPlayerbot.Companion.Class.MendPet.BelowPct", DEFAULT_MEND_PET_BELOW_PCT);
}

void SyncStrategies(PlayerbotAI* botAI)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!IsCompanionBot(bot))
        return;

    bool on = MasterEnabled();
    auto sync = [botAI](char const* name, bool want, BotState state) {
        bool has = botAI->HasStrategy(name, state);
        if (want && !has)
            botAI->ChangeStrategy(std::string("+") + name, state);
        else if (!want && has)
            botAI->ChangeStrategy(std::string("-") + name, state);
    };
    sync("companion class nc", on, BOT_STATE_NON_COMBAT);
    sync("companion class cb", on, BOT_STATE_COMBAT);

    // #360: In bot-only coop, a companion Druid whose accepted role in the opportunity is "tank" gets the same
    // combat set that AiFactory gives a bear tank (it gives the cat DPS set to a Feral Druid who knows Cat Form and
    // lacks Rank 3 Thick Hide). The earlier flags come back when the coop party ends. Owner-led groups are untouched.
    if (bot->getClass() == CLASS_DRUID)
    {
        struct TankFlag
        {
            char const* name;
            bool want;
        };
        // Off first: "cat"/"bear" and "dps assist"/"tank assist" exclude each other.
        static constexpr TankFlag TANK_FLAGS[] = {
            {"cat", false}, {"dps assist", false}, {"aoe", false}, {"cc", false},
            {"bear", true}, {"tank assist", true}, {"pull", true}, {"pull back", true},
        };
        static std::mutex gDruidTankOverlayMutex;
        static std::unordered_map<uint32, std::vector<bool>> gDruidTankOverlay;   // flags before the overlay

        uint32 const lowGuid = bot->GetGUID().GetCounter();
        bool const groupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(bot);
        bool const inAuthCoop = !groupedWithOwner && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
        bool const acceptedTank = inAuthCoop && CompanionBrain::IsAcceptedCoopRole(lowGuid, "tank");

        std::vector<bool> saved;
        {
            std::lock_guard<std::mutex> lk(gDruidTankOverlayMutex);
            auto it = gDruidTankOverlay.find(lowGuid);
            if (it != gDruidTankOverlay.end())
                saved = it->second;
        }

        auto const act = CompanionPullReadinessLogic::DecideCoopDruidTankStrategy(
            true, groupedWithOwner, inAuthCoop, acceptedTank, !saved.empty());
        if (act == CompanionPullReadinessLogic::CoopDruidTankStrategyAction::ApplyBearTank)
        {
            if (saved.empty())
            {
                for (TankFlag const& f : TANK_FLAGS)
                    saved.push_back(botAI->HasStrategy(f.name, BOT_STATE_COMBAT));
                std::lock_guard<std::mutex> lk(gDruidTankOverlayMutex);
                gDruidTankOverlay[lowGuid] = saved;
            }
            for (TankFlag const& f : TANK_FLAGS)
                sync(f.name, f.want, BOT_STATE_COMBAT);
        }
        else if (act == CompanionPullReadinessLogic::CoopDruidTankStrategyAction::RestorePrevious)
        {
            // Remove what was off before, then add what was on (the pairs above exclude each other).
            for (bool const want : {false, true})
                for (std::size_t i = 0; i < saved.size(); ++i)
                    if (saved[i] == want)
                        sync(TANK_FLAGS[i].name, want, BOT_STATE_COMBAT);
            std::lock_guard<std::mutex> lk(gDruidTankOverlayMutex);
            gDruidTankOverlay.erase(lowGuid);
        }
        return;
    }

    // In dungeons/raids with a group, Warlock companions use Imp (Blood Pact + Fire Shield) instead of Voidwalker;
    // after leaving a group dungeon/raid, restore Voidwalker and remove Imp (without clobbering Felguard/etc. or Lv 1-9).
    if (bot->getClass() == CLASS_WARLOCK)
    {
        bool const inGroupDungeon =
            bot->GetMap() && (bot->GetMap()->IsDungeon() || bot->GetMap()->IsRaid()) && bot->GetGroup();
        if (inGroupDungeon)
        {
            sync("voidwalker", false, BOT_STATE_NON_COMBAT);
            sync("imp", true, BOT_STATE_NON_COMBAT);
        }
        else if (bot->HasSpell(697) && botAI->HasStrategy("imp", BOT_STATE_NON_COMBAT))
        {
            sync("imp", false, BOT_STATE_NON_COMBAT);
            sync("voidwalker", true, BOT_STATE_NON_COMBAT);
        }
        return;
    }

    if (bot->getClass() != CLASS_PALADIN)
        return;
    // Retribution Aura always on: the stock "baoe" strategy has the aura trigger in both states.
    if (ItemEnabled("RetributionAura"))
    {
        sync("baoe", true, BOT_STATE_NON_COMBAT);
        sync("baoe", true, BOT_STATE_COMBAT);
    }
    // Companion/default blessings replace stock party blessings while active; restore exact disabled
    // strategies when Blessings is turned off or a non-listed companion leaves group.
    // If a random Paladin was recruited as a companion while its random-bot overlay was active,
    // clear addedCompanionNc so exit never strips "companion class nc" from a companion.
    {
        std::lock_guard<std::mutex> lk(gPaladinBlessingOverlayMutex);
        auto it = gPaladinBlessingOverlay.find(bot->GetGUID().GetCounter());
        if (it != gPaladinBlessingOverlay.end() && it->second.addedCompanionNc)
            it->second.addedCompanionNc = false;
    }
    bool const wantOverlay =
        on && ItemEnabled("Blessings") &&
        (bot->GetGroup() != nullptr || !PerCompanionOption(bot, "Blessings", DEFAULT_ALDRIC_BLESSINGS).empty());
    ApplyPaladinBlessingOverlay(botAI, bot, wantOverlay, false);
}

bool IsKeepItem(Player* bot, uint32 itemId)
{
    if (!bot || !itemId || !ItemEnabled("Consumables"))
        return false;
    for (ConsumableEntry const& entry : ParseConsumables(bot))
        if (entry.itemId == itemId)   // a crafter's surplus of a self-chosen buff still goes to the bank
            return !entry.autoPick || bot->GetItemCount(itemId) <= entry.count;
    return false;
}

std::vector<std::pair<uint32, uint32>> WantedConsumables(Player* bot)
{
    std::vector<std::pair<uint32, uint32>> wanted;
    if (!bot || !ItemEnabled("Consumables"))
        return wanted;
    for (ConsumableEntry const& entry : ParseConsumables(bot))
        wanted.emplace_back(entry.itemId, entry.count);
    return wanted;
}

bool BlockPullForConsumables(PlayerbotAI* tankAI)
{
    static std::mutex waitMutex;
    static std::unordered_map<uint32, uint32> waitStart;   // tank low guid -> ms the wait began

    Player* tank = tankAI ? tankAI->GetBot() : nullptr;
    if (!tank || !tank->GetGroup())
        return false;
    uint32 low = tank->GetGUID().GetCounter();

    bool needs = false;
    if (ItemEnabled("Consumables"))
    {
        for (GroupReference* itr = tank->GetGroup()->GetFirstMember(); itr != nullptr; itr = itr->next())
        {
            Player* member = itr->GetSource();
            if (!member || member == tank || !member->IsAlive() || member->IsInCombat() ||
                member->GetMapId() != tank->GetMapId() || !IsCompanionBot(member))
                continue;
            PlayerbotAI* memberAI = GET_PLAYERBOT_AI(member);
            if (memberAI && (IsEating(member) || FoodToEat(memberAI, member)))
                needs = true;
        }
    }

    std::lock_guard<std::mutex> lock(waitMutex);
    if (!needs)
    {
        waitStart.erase(low);
        return false;
    }
    uint32 now = getMSTime();
    auto it = waitStart.find(low);
    if (it == waitStart.end())
    {
        waitStart[low] = now;
        return true;
    }
    uint32 waitMs = static_cast<uint32>(FloatOption("AiPlayerbot.Companion.Class.Consumables.ReadyWaitSeconds",
                                                    static_cast<float>(DEFAULT_READY_WAIT_SECONDS)) *
                                        1000.0f);
    return getMSTimeDiff(it->second, now) < waitMs;
}

Unit* DiamondUnit(PlayerbotAI* botAI)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot || bot->getClass() != CLASS_HUNTER || !IsCompanionBot(bot) || !bot->GetPet())
        return nullptr;
    Group* group = bot->GetGroup();
    if (!group)
        return nullptr;
    // Read like the skull (CompanionLead SkullUnit): the group's raid icon slot holds the unit's guid.
    ObjectGuid guid = group->GetTargetIcon(DIAMOND_ICON);
    if (guid.IsEmpty())
        return nullptr;
    Unit* unit = botAI->GetUnit(guid);
    if (!unit || !unit->IsAlive() || !unit->IsInWorld() || unit->GetMapId() != bot->GetMapId() ||
        !bot->IsHostileTo(unit) || bot->GetDistance(unit) > sPlayerbotAIConfig.sightDistance)
        return nullptr;
    return unit;
}

bool IsOffTankUnit(PlayerbotAI* botAI, Unit* unit)
{
    return unit && ItemEnabled("DiamondTank") && DiamondUnit(botAI) == unit;
}
}  // namespace CompanionClass

namespace
{
std::mutex gCoopRezApproachLogMutex;
std::unordered_map<uint32, uint32> gCoopRezApproachLogAt;

uint32 CoopRezSpellFor(Player* healer)
{
    if (!healer)
        return 0;
    static constexpr uint32 kSpells[] = {2006u, 2008u, 7328u, 50769u};   // Resurrection, Ancestral Spirit, Redemption, Revive
    for (uint32 id : kSpells)
        if (healer->HasSpell(id))
            return id;
    return 0;
}

bool IsCoopHealerDrinking(Player* healer)
{
    if (!healer)
        return false;
    for (AuraType type : {SPELL_AURA_MOD_POWER_REGEN, SPELL_AURA_OBS_MOD_POWER})
    {
        for (AuraEffect const* eff : healer->GetAuraEffectsByType(type))
        {
            if (!eff)
                continue;
            SpellInfo const* info = eff->GetSpellInfo();
            if (eff->GetMiscValue() == POWER_MANA && info &&
                (info->AuraInterruptFlags & AURA_INTERRUPT_FLAG_NOT_SEATED))
                return true;
        }
    }
    return false;
}

// #355: Find nearest dead non-ghost party member in the same dungeon instance that this bot-only
// coop healer needs to walk toward (out of LOS or > 25 yd) before casting rez.
Player* FindCoopRezApproachTarget(Player* healer)
{
    if (!healer || !healer->IsAlive() || !healer->GetMap() || !healer->GetMap()->IsNonRaidDungeon())
        return nullptr;
    Group* group = healer->GetGroup();
    if (!group)
        return nullptr;
    bool const groupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(healer);
    bool const inAuthCoop = sCompanionBotMgr.IsInAuthorizedCoopGroup(healer);
    if (groupedWithOwner || !inAuthCoop)
        return nullptr;
    uint32 const rezSpell = CoopRezSpellFor(healer);
    if (rezSpell == 0)
        return nullptr;

    bool groupInCombat = healer->IsInCombat();
    Player* best = nullptr;
    float bestDist = CompanionCoopCorpse::kCoopRezApproachMaxDistYd + 1.0f;
    uint32 const mapId = healer->GetMapId();
    uint32 const instId = healer->GetInstanceId();

    std::vector<Player*> deadCandidates;
    for (Group::MemberSlot const& slot : group->GetMemberSlots())
    {
        if (slot.guid == healer->GetGUID())
            continue;
        Player* m = ObjectAccessor::GetPlayer(*healer, slot.guid);
        if (!m || !m->IsInWorld() || m->GetMapId() != mapId || m->GetInstanceId() != instId)
            continue;
        if (m->IsAlive())
        {
            if (m->IsInCombat())
                groupInCombat = true;
        }
        else if (!m->HasPlayerFlag(PLAYER_FLAGS_GHOST))
        {
            deadCandidates.push_back(m);
        }
    }
    if (groupInCombat || deadCandidates.empty())
        return nullptr;

    bool const drinking = IsCoopHealerDrinking(healer);
    bool const onCd = healer->HasSpellCooldown(rezSpell);
    for (Player* m : deadCandidates)
    {
        float const dist = healer->GetDistance(m);
        CompanionCoopCorpse::CoopRezApproachInput in;
        in.groupedWithOwner = groupedWithOwner;
        in.inAuthorizedCoopGroup = inAuthCoop;
        in.inDungeon = true;
        in.healerAlive = true;
        in.healerInCombat = healer->IsInCombat();
        in.healerDrinking = drinking;
        in.hasRezSpell = true;
        in.rezOnCooldown = onCd;
        in.groupInCombat = groupInCombat;
        in.targetDeadCorpseSameInstance = true;
        in.distToTargetYd = dist;
        in.targetInLineOfSight = healer->IsWithinLOSInMap(m);
        if (CompanionCoopCorpse::ShouldWalkToCoopRezTarget(in) && dist < bestDist)
        {
            best = m;
            bestDist = dist;
        }
    }
    return best;
}

class CoopRezApproachTrigger : public Trigger
{
public:
    CoopRezApproachTrigger(PlayerbotAI* botAI) : Trigger(botAI, "companion coop rez approach") {}
    bool IsActive() override { return FindCoopRezApproachTarget(botAI->GetBot()) != nullptr; }
};

class CoopRezApproachAction : public MovementAction
{
public:
    CoopRezApproachAction(PlayerbotAI* botAI) : MovementAction(botAI, "companion coop rez approach") {}

    bool Execute(Event /*event*/) override
    {
        Player* healer = botAI->GetBot();
        Player* target = FindCoopRezApproachTarget(healer);
        if (!target)
            return false;
        uint32 const low = healer->GetGUID().GetCounter();
        uint32 const nowMs = getMSTime();
        bool shouldLog = false;
        {
            std::lock_guard<std::mutex> lk(gCoopRezApproachLogMutex);
            uint32& last = gCoopRezApproachLogAt[low];
            if (CompanionCoopCorpse::RezLogDue(last, nowMs))
            {
                last = nowMs == 0u ? 1u : nowMs;
                shouldLog = true;
            }
        }
        if (shouldLog)
            LOG_INFO("playerbots",
                     "[CompanionCoop] {} coop_rez_approach target={} dist={:.1f} los={}",
                     healer->GetName(), target->GetName(), healer->GetDistance(target),
                     healer->IsWithinLOSInMap(target) ? 1 : 0);
        return MoveTo(target->GetMapId(), target->GetPositionX(), target->GetPositionY(), target->GetPositionZ());
    }

    bool isUseful() override { return FindCoopRezApproachTarget(botAI->GetBot()) != nullptr; }
};
}  // namespace

// --- Strategies ------------------------------------------------------------------------------------------------

void CompanionClassNonCombatStrategy::InitTriggers(std::vector<TriggerNode*>& triggers)
{
    Player* bot = botAI->GetBot();
    if (!bot)
        return;

    // Any companion: listed consumables (weapon oil, food) when the buff is missing.
    triggers.push_back(new TriggerNode(
        "companion consumable needed", { NextAction("companion use consumable", ACTION_NORMAL + 4.0f) }));

    switch (bot->getClass())
    {
        case CLASS_PRIEST:
        case CLASS_SHAMAN:
            triggers.push_back(new TriggerNode(
                "companion coop rez approach", { NextAction("companion coop rez approach", ACTION_HIGH + 2.0f) }));
            break;
        case CLASS_DRUID:
            // Register unconditionally (Check/Execute re-test PlayerbotAI::IsHeal dynamically so respecs/init order work).
            triggers.push_back(new TriggerNode(
                "companion paladin heal", { NextAction("companion paladin heal", ACTION_CRITICAL_HEAL) }));
            triggers.push_back(new TriggerNode(
                "companion coop rez approach", { NextAction("companion coop rez approach", ACTION_HIGH + 2.0f) }));
            break;
        case CLASS_PALADIN:
            triggers.push_back(new TriggerNode(
                "companion paladin heal", { NextAction("companion paladin heal", ACTION_CRITICAL_HEAL) }));
            triggers.push_back(new TriggerNode(
                "companion gift of the naaru", { NextAction("companion gift of the naaru", ACTION_CRITICAL_HEAL - 1.0f) }));
            triggers.push_back(new TriggerNode(
                "companion blessing needed", { NextAction("companion bless", ACTION_NORMAL + 3.0f) }));
            triggers.push_back(new TriggerNode(
                "companion coop rez approach", { NextAction("companion coop rez approach", ACTION_HIGH + 2.0f) }));
            break;
        case CLASS_HUNTER:
            triggers.push_back(new TriggerNode(
                "companion pet control", { NextAction("companion pet control", ACTION_NORMAL + 6.0f) }));
            break;
        case CLASS_ROGUE:
            triggers.push_back(new TriggerNode(
                "companion rogue stealth up", { NextAction("companion rogue stealth up", ACTION_HIGH) }));
            triggers.push_back(new TriggerNode(
                "companion rogue opener", { NextAction("companion rogue opener", OPENER_RELEVANCE) }));
            break;
        default:
            break;
    }
}

void CompanionClassCombatStrategy::InitTriggers(std::vector<TriggerNode*>& triggers)
{
    Player* bot = botAI->GetBot();
    if (!bot)
        return;

    switch (bot->getClass())
    {
        case CLASS_WARRIOR:
            // Above the tank rotation (shield slam, devastate, thunder clap at ACTION_HIGH + 1 and + 2).
            triggers.push_back(new TriggerNode(
                "companion free heroic strike", { NextAction("heroic strike", ACTION_HIGH + 10.0f) }));
            break;
        case CLASS_DRUID:
            // Register unconditionally (Check/Execute re-test PlayerbotAI::IsHeal dynamically so respecs/init order work).
            triggers.push_back(new TriggerNode(
                "companion paladin heal", { NextAction("companion paladin heal", ACTION_CRITICAL_HEAL) }));
            break;
        case CLASS_PALADIN:
            triggers.push_back(new TriggerNode(
                "companion paladin heal", { NextAction("companion paladin heal", ACTION_CRITICAL_HEAL) }));
            triggers.push_back(new TriggerNode(
                "companion gift of the naaru", { NextAction("companion gift of the naaru", ACTION_CRITICAL_HEAL - 1.0f) }));
            break;
        case CLASS_SHAMAN:
            // #336 N10: Bot-only coop Resto Shaman heal priority above flee (39) & stoneclaw totem (40),
            // keeping stock thresholds and leaving cleanse spirit (52) untouched; plus bot-only Tremor Totem on fear.
            triggers.push_back(new TriggerNode(
                "companion coop tremor totem", { NextAction("companion coop tremor totem", ACTION_DISPEL + 5.0f) }));
            triggers.push_back(new TriggerNode(
                "companion coop shaman critical heal",
                { NextAction("companion coop shaman critical heal",
                             CompanionPullReadinessLogic::SHAMAN_COOP_CRITICAL_HEAL_PRIO) }));
            triggers.push_back(new TriggerNode(
                "companion coop shaman low heal",
                { NextAction("companion coop shaman low heal",
                             CompanionPullReadinessLogic::SHAMAN_COOP_LOW_HEAL_PRIO) }));
            break;
        case CLASS_HUNTER:
            triggers.push_back(new TriggerNode(
                "companion pet control", { NextAction("companion pet control", ACTION_HIGH + 6.0f) }));
            triggers.push_back(new TriggerNode(
                "companion furious howl", { NextAction("companion furious howl", ACTION_HIGH + 5.0f) }));
            break;
        case CLASS_ROGUE:
            // Eviscerate at 5 points, above the stock Rupture (ACTION_HIGH + 1).
            triggers.push_back(new TriggerNode(
                "companion rogue finisher", { NextAction("eviscerate", ACTION_HIGH + 1.5f) }));
            triggers.push_back(new TriggerNode(
                "companion blade flurry", { NextAction("blade flurry", ACTION_HIGH + 4.0f) }));
            triggers.push_back(new TriggerNode(
                "companion adrenaline rush", { NextAction("adrenaline rush", ACTION_HIGH + 2.0f) }));
            break;
        default:
            break;
    }
}

namespace
{
// #360: Suppresses non-emergency damage/armor totems (55.0f in stock TotemsShamanStrategy) for bot-only
// coop Resto Shamans whenever manaPct < 40% or a party member is at/below lowHealth, so totems never
// preempt heals (42/41) or burn mana while OOM. Leaves Tremor/Mana Tide/Mana Spring/Healing Stream/Cleanse
// and all owner-led groups untouched.
class CoopShamanTotemManaMultiplier : public Multiplier
{
public:
    CoopShamanTotemManaMultiplier(PlayerbotAI* botAI) : Multiplier(botAI, "companion coop shaman totem mana") {}

    float GetValue(Action* action) override
    {
        if (!action || !botAI)
            return 1.0f;
        Player* bot = botAI->GetBot();
        if (!bot || !bot->IsAlive() || bot->getClass() != CLASS_SHAMAN || !PlayerbotAI::IsHeal(bot))
            return 1.0f;

        std::string const& name = action->getName();
        if (name != "searing totem" && name != "stoneskin totem" && name != "flametongue totem" &&
            name != "magma totem" && name != "strength of earth totem")
            return 1.0f;

        bool const isGroupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(bot);
        bool const inAuthorizedCoop = sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
        if (isGroupedWithOwner || !inAuthorizedCoop)
            return 1.0f;

        uint32 const maxMana = bot->GetMaxPower(POWER_MANA);
        float const manaPct = maxMana > 0 ? (static_cast<float>(bot->GetPower(POWER_MANA)) * 100.0f / maxMana) : 100.0f;
        Unit* target = botAI->GetAiObjectContext()->GetValue<Unit*>("party member to heal")->Get();
        bool const partyNeedsHeal = (target && target->IsAlive() && target->GetHealthPct() <= sPlayerbotAIConfig.lowHealth);

        return CompanionPullReadinessLogic::ShouldSuppressCoopShamanTotem(
                   isGroupedWithOwner, inAuthorizedCoop, true, manaPct, partyNeedsHeal)
                   ? 0.0f
                   : 1.0f;
    }
};
}  // namespace

void CompanionClassCombatStrategy::InitMultipliers(std::vector<Multiplier*>& multipliers)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (bot && bot->getClass() == CLASS_SHAMAN)
        multipliers.push_back(new CoopShamanTotemManaMultiplier(botAI));
}

// --- Factories -------------------------------------------------------------------------------------------------

Trigger* CreateCompanionClassTrigger(PlayerbotAI* botAI, std::string const& name)
{
    if (name == "companion free heroic strike")
        return new FreeHeroicStrikeTrigger(botAI);
    if (name == "companion paladin heal")
        return new PaladinHealTrigger(botAI);
    if (name == "companion gift of the naaru")
        return new GiftTrigger(botAI);
    if (name == "companion blessing needed")
        return new BlessingTrigger(botAI);
    if (name == "companion consumable needed")
        return new ConsumableTrigger(botAI);
    if (name == "companion pet control")
        return new PetControlTrigger(botAI);
    if (name == "companion furious howl")
        return new FuriousHowlTrigger(botAI);
    if (name == "companion rogue stealth up")
        return new RogueStealthUpTrigger(botAI);
    if (name == "companion rogue opener")
        return new RogueOpenerTrigger(botAI);
    if (name == "companion rogue finisher")
        return new RogueFinisherTrigger(botAI);
    if (name == "companion blade flurry")
        return new RogueBurstTrigger(botAI, name, "blade flurry");
    if (name == "companion adrenaline rush")
        return new RogueBurstTrigger(botAI, name, "adrenaline rush");
    if (name == "companion coop shaman critical heal")
        return new CoopShamanHealTrigger(botAI, name, true);
    if (name == "companion coop shaman low heal")
        return new CoopShamanHealTrigger(botAI, name, false);
    if (name == "companion coop tremor totem")
        return new CoopTremorTotemTrigger(botAI);
    if (name == "companion coop rez approach")
        return new CoopRezApproachTrigger(botAI);
    return nullptr;
}

Action* CreateCompanionClassAction(PlayerbotAI* botAI, std::string const& name)
{
    if (name == "companion paladin heal")
        return new PaladinHealAction(botAI);
    if (name == "companion gift of the naaru")
        return new GiftAction(botAI);
    if (name == "companion bless")
        return new BlessAction(botAI);
    if (name == "companion use consumable")
        return new UseConsumableAction(botAI);
    if (name == "companion pet control")
        return new PetControlAction(botAI);
    if (name == "companion furious howl")
        return new FuriousHowlAction(botAI);
    if (name == "companion rogue stealth up")
        return new RogueStealthUpAction(botAI);
    if (name == "companion rogue opener")
        return new RogueOpenerAction(botAI);
    if (name == "companion coop shaman critical heal" || name == "companion coop shaman low heal")
        return new CoopShamanHealAction(botAI, name);
    if (name == "companion coop tremor totem")
        return new CoopTremorTotemAction(botAI);
    if (name == "companion coop rez approach")
        return new CoopRezApproachAction(botAI);
    return nullptr;
}

namespace CompanionClass
{
void AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out)
{
    std::size_t opts = 0, use = 0, elixir = 0, diamond = 0, coopPet = 0, opener = 0;
    {
        std::lock_guard<std::mutex> lk(gOptionMutex);
        opts = gOptions.size();
    }
    {
        std::lock_guard<std::mutex> lk(gUseMutex);
        use = gUseTimes.size();
        elixir = gElixirMs.size();
    }
    {
        std::lock_guard<std::mutex> lk(gPetMutex);
        diamond = gDiamondActive.size();
        coopPet = gCoopPassivePets.size();
    }
    {
        std::lock_guard<std::mutex> lk(gOpenerMutex);
        opener = gOpenerStart.size();
    }
    out.emplace_back("cls_opts", opts);
    out.emplace_back("cls_use", use);
    out.emplace_back("cls_elixir", elixir);
    out.emplace_back("cls_diamond", diamond);
    out.emplace_back("cls_coop_pet", coopPet);
    out.emplace_back("cls_opener", opener);
}

void OnLogin(Player* player)
{
    if (!player || !sCompanionBotMgr.IsCompanion(player))
        return;
    Pet* pet = player->GetPet();
    bool const petIsPassive = (pet && pet->GetReactState() == REACT_PASSIVE);
    bool const loginMapIsDungeon = (player->GetMap() && player->GetMap()->IsDungeon());
    bool const isGroupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(player);
    if (CompanionPullReadinessLogic::ShouldRestoreCoopPetOnLoginCrash(true, petIsPassive, loginMapIsDungeon,
                                                                      isGroupedWithOwner))
    {
        pet->SetReactState(REACT_DEFENSIVE);
        LOG_INFO("playerbots", "[Companion] {} coop pet defensive (login crash recovery in dungeon)", player->GetName());
    }
}

void OnLogout(Player* player)
{
    if (!player)
        return;
    uint32 const lowGuid = player->GetGUID().GetCounter();
    ClearCoopReleaseLogOnLogout(lowGuid);
    bool wasCoopTracked = false;
    {
        std::lock_guard<std::mutex> lk(gPetMutex);
        wasCoopTracked = (gCoopPassivePets.erase(lowGuid) > 0);
        gDiamondActive.erase(lowGuid);
    }
    {
        std::lock_guard<std::mutex> lk(gPaladinBlessingOverlayMutex);
        gPaladinBlessingOverlay.erase(lowGuid);
    }
    {
        std::lock_guard<std::mutex> lk(gCoopHealLogMutex);
        gCoopHealCastLogAt.erase(lowGuid);
        gCoopHealFailLogAt.erase(lowGuid);
    }
    {
        std::lock_guard<std::mutex> lk(gCoopRezApproachLogMutex);
        gCoopRezApproachLogAt.erase(lowGuid);
    }
    if (wasCoopTracked)
    {
        if (Pet* pet = player->GetPet())
        {
            if (pet->GetReactState() == REACT_PASSIVE)
            {
                pet->SetReactState(REACT_DEFENSIVE);
                LOG_INFO("playerbots", "[Companion] {} coop pet defensive (logout before save)", player->GetName());
            }
        }
    }
}
}  // namespace CompanionClass
