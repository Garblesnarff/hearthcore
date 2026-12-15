/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "GuildBankAction.h"

#include <map>
#include "AiObjectContext.h"
#include "Bag.h"
#include "CompanionBankPickupLogic.h"
#include "CompanionBotMgr.h"
#include "CompanionBrain.h"
#include "CompanionEvalContextLogic.h"
#include "CompanionClassStrategy.h"
#include "CompanionDuty.h"
#include "CompanionLife.h"
#include "Config.h"
#include "EquipAction.h"
#include "GameObject.h"
#include "GameTime.h"
#include "GuildMgr.h"
#include "Item.h"
#include "ItemTemplate.h"
#include "ItemUsageValue.h"
#include "Log.h"
#include "ObjectAccessor.h"
#include "ObjectMgr.h"
#include "PlayerbotAI.h"
#include "PlayerbotAIConfig.h"
#include "PlayerbotOperation.h"
#include "PlayerbotWorldThreadProcessor.h"
#include "Spell.h"
#include "SpellInfo.h"
#include "SpellMgr.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <memory>
#include <mutex>
#include <set>
#include <unordered_map>
#include <unordered_set>

static_assert(CompanionBankPickup::CLASS_CONTAINER == ITEM_CLASS_CONTAINER, "CLASS_CONTAINER mismatch");
static_assert(CompanionBankPickup::CLASS_WEAPON == ITEM_CLASS_WEAPON, "CLASS_WEAPON mismatch");
static_assert(CompanionBankPickup::CLASS_ARMOR == ITEM_CLASS_ARMOR, "CLASS_ARMOR mismatch");
static_assert(CompanionBankPickup::CLASS_RECIPE == ITEM_CLASS_RECIPE, "CLASS_RECIPE mismatch");
static_assert(CompanionBankPickup::CLASS_PROJECTILE == ITEM_CLASS_PROJECTILE, "CLASS_PROJECTILE mismatch");
static_assert(CompanionBankPickup::SUBCLASS_GENERAL_BAG == ITEM_SUBCLASS_CONTAINER, "SUBCLASS_GENERAL_BAG mismatch");
static_assert(CompanionBankPickup::QUALITY_UNCOMMON == ITEM_QUALITY_UNCOMMON, "QUALITY_UNCOMMON mismatch");

namespace
{
std::mutex gGuildBankLockMapMutex;
std::unordered_map<uint32, std::unique_ptr<std::recursive_mutex>> gGuildBankLocks;

// Serializes companion guild-bank mutations per guild across map threads (prevents races/duplication when
// MapUpdate.Threads > 1). Uses recursive_mutex so RunCompanionBankDuty can call WithdrawForCompanion / RunPickup /
// OrganizeCompanionBank under the same per-guild lock cleanly.
std::recursive_mutex& GuildBankMutexFor(uint32 guildId)
{
    std::lock_guard<std::mutex> lock(gGuildBankLockMapMutex);
    auto& ptr = gGuildBankLocks[guildId];
    if (!ptr)
        ptr = std::make_unique<std::recursive_mutex>();
    return *ptr;
}

std::mutex gOrganizeMutex;
std::unordered_map<uint32, uint32> gLastOrganizeSec;   // guildId -> last auto-organize unix sec
constexpr uint32 ORGANIZE_COOLDOWN_SEC = 1800;         // auto-organize at most once per 30 min per guild
constexpr uint32 MAX_PURGE_PER_VISIT = 8;              // leave daily withdraw slots for crafting withdrawals
std::mutex gPickupMutex;
std::unordered_map<uint32, uint32> gLastPickupSec;     // bot low guid -> last pickup attempt, game seconds
std::unordered_map<uint32, uint32> gNothingSinceSec;   // bot low guid -> last scan that found nothing
std::unordered_map<uint32, uint32> gHasPickupUntilSec; // bot low guid -> cached positive scan expiry
std::unordered_map<uint32, uint32> gLastLearnSec;      // bot low guid -> last recipe use
std::unordered_map<uint64, uint8> gRecipeFailCount;    // (botGuid << 32 | itemId) -> failed learn attempts
std::unordered_set<uint32> gHandledOrderItems;         // item guids already worn this run
std::unordered_map<uint32, uint8> gGlyphAttempts;      // item guid -> casts tried
std::unordered_map<uint64, uint32> gRefusalLogSec;     // (botGuid << 32 | itemId) -> last armor-precedence refusal log sec
constexpr uint8 MAX_GLYPH_ATTEMPTS = 3;
constexpr uint32 RESCAN_SECONDS = 120;                 // duty evaluations must not rescan the bank every time
constexpr uint32 POSITIVE_CACHE_SECONDS = 30;
constexpr uint32 LEARN_RETRY_SECONDS = 60;
constexpr uint8 MAX_RECIPE_LEARN_ATTEMPTS = 3;

uint32 LearnSpellOf(ItemTemplate const* proto)
{
    if (!proto)
        return 0;
    uint32 fallback = 0;
    for (auto const& spell : proto->Spells)
    {
        if (spell.SpellTrigger == ITEM_SPELLTRIGGER_LEARN_SPELL_ID && spell.SpellId > 0)
        {
            uint32 const sid = static_cast<uint32>(spell.SpellId);
            if (SpellInfo const* info = sSpellMgr->GetSpellInfo(sid))
            {
                for (uint8 i = 0; i < MAX_SPELL_EFFECTS; ++i)
                {
                    if (info->Effects[i].Effect == SPELL_EFFECT_LEARN_SPELL && info->Effects[i].TriggerSpell > 0)
                        return info->Effects[i].TriggerSpell;
                }
            }
            return sid;
        }
        if (spell.SpellTrigger == ITEM_SPELLTRIGGER_ON_USE && spell.SpellId > 0 && !fallback)
        {
            uint32 const sid = static_cast<uint32>(spell.SpellId);
            if (SpellInfo const* info = sSpellMgr->GetSpellInfo(sid))
            {
                for (uint8 i = 0; i < MAX_SPELL_EFFECTS; ++i)
                {
                    if (info->Effects[i].Effect == SPELL_EFFECT_LEARN_SPELL && info->Effects[i].TriggerSpell > 0)
                        fallback = info->Effects[i].TriggerSpell;
                }
            }
        }
    }
    return fallback;
}

bool IsGeneralBag(Bag const* bag)
{
    return bag && bag->GetTemplate() && bag->GetTemplate()->Class == ITEM_CLASS_CONTAINER &&
           bag->GetTemplate()->SubClass == ITEM_SUBCLASS_CONTAINER;
}

bool HasEmptyBagSlot(Player* bot)
{
    for (uint8 slot = INVENTORY_SLOT_BAG_START; slot < INVENTORY_SLOT_BAG_END; ++slot)
        if (!bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            return true;
    return false;
}

// The equipped general bag with the fewest slots, if it has fewer than size; NULL_SLOT otherwise.
uint8 SmallerBagSlot(Player* bot, uint32 size)
{
    uint8 result = NULL_SLOT;
    uint32 smallest = size;
    for (uint8 slot = INVENTORY_SLOT_BAG_START; slot < INVENTORY_SLOT_BAG_END; ++slot)
    {
        Bag* bag = static_cast<Bag*>(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot));
        if (IsGeneralBag(bag) && bag->GetBagSize() < smallest)
        {
            smallest = bag->GetBagSize();
            result = slot;
        }
    }
    return result;
}

// A free backpack or general-bag slot, never one inside excludeBag.
bool FindFreeSlot(Player* bot, uint8& outBag, uint8& outSlot, uint8 excludeBag = NULL_SLOT)
{
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        if (!bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
        {
            outBag = INVENTORY_SLOT_BAG_0;
            outSlot = slot;
            return true;
        }
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
    {
        Bag* bag = static_cast<Bag*>(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot));
        if (bagSlot == excludeBag || !IsGeneralBag(bag))
            continue;
        for (uint32 i = 0; i < bag->GetBagSize(); ++i)
            if (!bag->GetItemByPos(static_cast<uint8>(i)))
            {
                outBag = bagSlot;
                outSlot = static_cast<uint8>(i);
                return true;
            }
    }
    return false;
}

uint32 CountFreeGeneralSlots(Player* bot, uint8 excludeBag = NULL_SLOT)
{
    uint32 freeCount = 0;
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        if (!bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            ++freeCount;
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
    {
        Bag* bag = static_cast<Bag*>(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot));
        if (bagSlot == excludeBag || !IsGeneralBag(bag))
            continue;
        for (uint32 i = 0; i < bag->GetBagSize(); ++i)
            if (!bag->GetItemByPos(static_cast<uint8>(i)))
                ++freeCount;
    }
    return freeCount;
}

bool IsLearnableRecipe(Player* bot, ItemTemplate const* proto)
{
    if (!proto || proto->Class != ITEM_CLASS_RECIPE)
        return false;
    uint32 const taught = LearnSpellOf(proto);
    // CanUseItem enforces profession, skill rank, required spell and level.
    return taught && !bot->HasSpell(taught) && bot->BotCanUseItem(proto) == EQUIP_ERR_OK;
}

template <typename Pred>
uint32 CountCarried(Player* bot, Pred pred)
{
    uint32 total = 0;
    auto add = [&](Item* item)
    {
        if (item && item->GetTemplate() && pred(item->GetTemplate()))
            total += item->GetCount();
    };
    for (uint8 slot = EQUIPMENT_SLOT_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        add(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot));
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
        if (Bag* bag = bot->GetBagByPos(bagSlot))
            for (uint32 i = 0; i < bag->GetBagSize(); ++i)
                add(bag->GetItemByPos(static_cast<uint8>(i)));
    return total;
}

CompanionBankPickup::Potion PotionKindOf(ItemTemplate const* proto)
{
    if (!proto || proto->Class != ITEM_CLASS_CONSUMABLE || proto->SubClass != ITEM_SUBCLASS_POTION)
        return CompanionBankPickup::Potion::None;
    for (uint8 j = 0; j < MAX_ITEM_PROTO_SPELLS; ++j)
    {
        SpellInfo const* info = proto->Spells[j].SpellId > 0 ? sSpellMgr->GetSpellInfo(proto->Spells[j].SpellId)
                                                             : nullptr;
        if (!info)
            continue;
        for (uint8 i = 0; i < MAX_SPELL_EFFECTS; ++i)
        {
            if (info->Effects[i].Effect == SPELL_EFFECT_HEAL)
                return CompanionBankPickup::Potion::Healing;
            if (info->Effects[i].Effect == SPELL_EFFECT_ENERGIZE && info->Effects[i].MiscValue == POWER_MANA)
                return CompanionBankPickup::Potion::Mana;
        }
    }
    return CompanionBankPickup::Potion::None;
}

bool IsFishingPole(ItemTemplate const* proto)
{
    return proto && proto->Class == ITEM_CLASS_WEAPON && proto->SubClass == ITEM_SUBCLASS_WEAPON_FISHING_POLE;
}

bool IsToolItem(ItemTemplate const* proto)
{
    return proto && (proto->TotemCategory != 0 || IsFishingPole(proto));
}

// The projectile subclass the equipped ranged weapon fires; 0 for anyone but a hunter with a bow, crossbow or gun.
uint32 HunterAmmoSubclass(Player* bot)
{
    if (bot->getClass() != CLASS_HUNTER)
        return 0;
    Item* ranged = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, EQUIPMENT_SLOT_RANGED);
    if (!ranged || !ranged->GetTemplate())
        return 0;
    switch (ranged->GetTemplate()->SubClass)
    {
        case ITEM_SUBCLASS_WEAPON_BOW:
        case ITEM_SUBCLASS_WEAPON_CROSSBOW:
            return ITEM_SUBCLASS_ARROW;
        case ITEM_SUBCLASS_WEAPON_GUN:
            return ITEM_SUBCLASS_BULLET;
        default:
            return 0;
    }
}

uint32 TaxKeepGold() { return sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Bank.TaxKeepGold", 65, false); }

// Guild money is shared state, so the deposit runs on the world thread.
class CompanionTaxOperation : public PlayerbotOperation
{
public:
    CompanionTaxOperation(ObjectGuid bot) : _bot(bot) {}

    bool Execute() override
    {
        Player* bot = ObjectAccessor::FindPlayer(_bot);
        Guild* guild = bot && bot->GetGuildId() ? sGuildMgr->GetGuildById(bot->GetGuildId()) : nullptr;
        if (!guild)
            return false;
        uint32 const due = CompanionBankPickup::TaxDue(bot->GetMoney(), TaxKeepGold());
        if (!due)
            return true;
        uint32 const before = bot->GetMoney();
        guild->HandleMemberDepositMoney(bot->GetSession(), due);
        uint32 const paid = before > bot->GetMoney() ? before - bot->GetMoney() : 0;
        if (paid)
        {
            CompanionDuty::RecordLedger(bot->GetGUID().GetCounter(), "tax", 0, paid, -1, "guild tax (copper)");
            LOG_INFO("playerbots", "[Companion] {} paid guild tax {} copper (keeps {} gold)", bot->GetName(), paid,
                     TaxKeepGold());
        }
        return paid > 0;
    }

    ObjectGuid GetBotGuid() const override { return _bot; }
    std::string GetName() const override { return "CompanionTax"; }
    bool IsValid() const override { return ObjectAccessor::FindPlayer(_bot) != nullptr; }

private:
    ObjectGuid _bot;
};

bool HasPersonalBankSpace(Player* bot)
{
    for (uint8 slot = BANK_SLOT_ITEM_START; slot < BANK_SLOT_ITEM_END; ++slot)
        if (!bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            return true;
    for (uint8 bagSlot = BANK_SLOT_BAG_START; bagSlot < BANK_SLOT_BAG_END; ++bagSlot)
        if (Bag* bag = bot->GetBagByPos(bagSlot))
            if (bag->GetFreeSlots())
                return true;
    return false;
}

bool PickupEnabled()
{
    return sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.Bank.Pickup", true, false);
}

bool PickupRareBoEEnabled()
{
    return sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.Bank.PickupRareBoE", false, false);
}
}  // namespace

bool GuildBankAction::Execute(Event event)
{
    std::string const text = event.getParam();
    if (text.empty())
        return false;

    if (!bot->GetGuildId() || (GetMaster() && GetMaster()->GetGuildId() != bot->GetGuildId()))
    {
        botAI->TellMaster("I'm not in your guild!");
        return false;
    }

    GuidVector gos = *botAI->GetAiObjectContext()->GetValue<GuidVector>("nearest game objects");
    for (GuidVector::iterator i = gos.begin(); i != gos.end(); ++i)
    {
        GameObject* go = botAI->GetGameObject(*i);
        if (!go || !bot->GetGameObjectIfCanInteractWith(go->GetGUID(), GAMEOBJECT_TYPE_GUILD_BANK))
            continue;

        return Execute(text, go);
    }

    botAI->TellMaster("Cannot find the guild bank nearby");
    return false;
}

bool GuildBankAction::Execute(std::string const text, GameObject* bank)
{
    bool result = true;

    std::vector<Item*> found = parseItems(text);
    if (found.empty())
        return false;

    for (std::vector<Item*>::iterator i = found.begin(); i != found.end(); i++)
    {
        Item* item = *i;
        if (item)
            result &= MoveFromCharToBank(item, bank);
    }

    return result;
}

bool GuildBankAction::MoveFromCharToBank(Item* item, GameObject* /*bank*/)
{
    uint32 playerSlot = item->GetSlot();
    uint32 playerBag = item->GetBagSlot();

    std::ostringstream out;

    Guild* guild = sGuildMgr->GetGuildById(bot->GetGuildId());
    // guild->SwapItems(bot, 0, playerSlot, 0, INVENTORY_SLOT_BAG_0, 0);

    // check source pos rights (item moved to bank)
    if (!guild->MemberHasTabRights(bot->GetGUID(), 0, GUILD_BANK_RIGHT_DEPOSIT_ITEM))
        out << "I can't put " << chat->FormatItem(item->GetTemplate())
            << " to guild bank. I have no rights to put items in the first guild bank tab";
    else
    {
        out << chat->FormatItem(item->GetTemplate()) << " put to guild bank";
        guild->SwapItemsWithInventory(bot, false, 0, 255, playerBag, playerSlot, 0);
    }

    botAI->TellMaster(out);

    return true;
}

bool GuildBankAction::RunCompanionBankDuty(GameObject* bank)
{
    uint32 const guildId = bot->GetGuildId();
    Guild* guild = guildId ? sGuildMgr->GetGuildById(guildId) : nullptr;
    if (!bank || !guild)
        return false;
    std::lock_guard<std::recursive_mutex> guildLock(GuildBankMutexFor(guildId));

    // Snapshot first: it lists the purchased tabs and the bank slots that hold items before this visit's moves.
    std::vector<CompanionDuty::BankTabUsage> tabs;
    std::vector<CompanionDuty::BankSlot> slots;
    if (!CompanionDuty::BankSnapshot(guildId, tabs, slots) || tabs.empty())
        return false;

    // Tabs this bot may deposit to (tabs with a free slot first, then ascending) and may withdraw from. A full tab is
    // tried last, so a full tab 0 never blocks the deposit.
    std::vector<uint8> depositTabs;
    std::set<uint8> viewTabs;
    std::vector<uint8> fullTabs;
    for (CompanionDuty::BankTabUsage const& tab : tabs)
    {
        if (guild->MemberHasTabRights(bot->GetGUID(), tab.tab, GUILD_BANK_RIGHT_DEPOSIT_ITEM))
        {
            if (tab.used < static_cast<uint32>(GUILD_BANK_MAX_SLOTS))
                depositTabs.push_back(tab.tab);
            else
                fullTabs.push_back(tab.tab);
        }
        if (guild->MemberHasTabRights(bot->GetGUID(), tab.tab, GUILD_BANK_RIGHT_VIEW_TAB))
            viewTabs.insert(tab.tab);
    }
    depositTabs.insert(depositTabs.end(), fullTabs.begin(), fullTabs.end());
    // Stock limit within this visit: the snapshot count plus what this visit deposited.
    std::map<uint32, uint64> stock;
    for (CompanionDuty::BankSlot const& bankSlot : slots)
        stock[bankSlot.entry] += bankSlot.count;

    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());

    // Deposit: BANK-class items from the backpack and the bags. Each item goes to the first deposit tab that takes it;
    // a full tab leaves the item in the bags and the next tab is tried.
    std::vector<Item*> bagItems;
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        if (Item* item = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            bagItems.push_back(item);
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
    {
        Bag* bag = static_cast<Bag*>(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot));
        if (!bag)
            continue;
        for (uint32 i = 0; i < bag->GetBagSize(); ++i)
            if (Item* item = bag->GetItemByPos(i))
                bagItems.push_back(item);
    }

    // Entries deposited in this visit are never withdrawn in it (no same-visit ping-pong).
    std::set<uint32> deposited;
    auto invCtx = CompanionBrain::BuildInventoryEvalContext(bot);
    for (Item* item : bagItems)
    {
        if (!invCtx.valid)
            invCtx = CompanionBrain::BuildInventoryEvalContext(bot);
        if (CompanionBrain::ClassifyItem(botAI, item, &invCtx) != CompanionBrain::ItemClass::BANK)
            continue;

        // Read everything before the move: the item object is gone after it.
        uint32 count = item->GetCount();
        uint32 entry = item->GetEntry();
        std::string name = item->GetTemplate() ? item->GetTemplate()->Name1 : "item";
        uint8 bagSlot = item->GetBagSlot();
        uint8 slot = item->GetSlot();
        uint64 limit = static_cast<uint64>(CompanionBrain::BankMaxStacks()) *
                       std::max<uint32>(1, item->GetTemplate() ? item->GetTemplate()->GetMaxStackSize() : 1);
        uint32 reqMin = 0;
        if (CompanionBrain::IsRequestedMat(entry, &reqMin) && reqMin > limit)
            limit = reqMin;
        if (item->GetTemplate() && item->GetTemplate()->Class == ITEM_CLASS_RECIPE)
            limit = 1;
        else if (CompanionBrain::IsSingleStackEnhancement(item->GetTemplate()))
            limit = std::max<uint32>(1, item->GetTemplate()->GetMaxStackSize());
        uint32 const pendingOrderNeed =
            (!item->IsSoulBound() && CompanionLife::IsGuildBankTransferable(item->GetTemplate()))
                ? CompanionLife::PendingDeliveryQty(bot->GetGUID().GetCounter(), entry)
                : 0;
        bool const pendingOrderDelivery = pendingOrderNeed > 0;
        if (!pendingOrderDelivery && stock[entry] >= limit)
            continue;   // the bank holds enough of it: the sell duty takes it at the next evaluation

        // Try preferred tab (Tab 0 = mats/gems/requested, Tab 1 = consumables/recipes/gear) first, then fallbacks.
        // For claimed guild work-order deliveries (Issue #27), restrict to tabs the requester can view & withdraw
        // from, and always split the deposit stack to the exact pending order remainder so the bot's own kept
        // consumables in the same stack are never stripped into the guild bank.
        uint8 const prefTab =
            CompanionBrain::PreferredBankTab(item->GetTemplate(), static_cast<uint8>(tabs.size()));
        std::vector<uint8> orderedTabs;
        orderedTabs.reserve(depositTabs.size());
        for (uint8 tab : depositTabs)
        {
            if (pendingOrderDelivery &&
                !CompanionLife::RequesterCanAccessBankTab(guild, bot->GetGUID().GetCounter(), entry, tab))
                continue;
            if (tab == prefTab)
                orderedTabs.push_back(tab);
        }
        for (uint8 tab : depositTabs)
        {
            if (pendingOrderDelivery &&
                !CompanionLife::RequesterCanAccessBankTab(guild, bot->GetGUID().GetCounter(), entry, tab))
                continue;
            if (tab != prefTab)
                orderedTabs.push_back(tab);
        }
        if (pendingOrderDelivery && orderedTabs.empty())
        {
            LOG_WARN("playerbots",
                     "[Companion] {} skipped work-order deposit for {} x{}: no guild bank tab accessible to requester",
                     bot->GetName(), name, count);
            continue;
        }

        uint32 const splitAmt = (pendingOrderDelivery && count > pendingOrderNeed) ? pendingOrderNeed : 0;
        uint8 takenTab = TAB_UNDEFINED;
        uint32 movedCount = 0;
        for (uint8 tab : orderedTabs)
        {
            uint32 const beforeEntryCount = bot->GetItemCount(entry, false);
            guild->SwapItemsWithInventory(bot, false, tab, NULL_SLOT, bagSlot, slot, splitAmt);
            uint32 const afterEntryCount = bot->GetItemCount(entry, false);
            if (beforeEntryCount > afterEntryCount)
            {
                movedCount = beforeEntryCount - afterEntryCount;
                takenTab = tab;
                break;
            }
        }

        if (takenTab != TAB_UNDEFINED && movedCount > 0)
        {
            // Deposit moved items out of bags; invalidate cached inventory context for subsequent items (Issue #45).
            invCtx.Invalidate();
            deposited.insert(entry);
            stock[entry] += movedCount;
            LOG_INFO("playerbots", "[Companion] {} deposited {} x{} in guild bank tab {} (time {})", bot->GetName(),
                     name, movedCount, static_cast<uint32>(takenTab), now);
            CompanionDuty::RecordLedger(bot->GetGUID().GetCounter(), "deposit", entry, movedCount, takenTab,
                                        "bank duty");
            if (pendingOrderDelivery)
            {
                static std::atomic<uint64> sDepositCallbackSeq{1};
                uint64 const cbId = sDepositCallbackSeq.fetch_add(1, std::memory_order_relaxed);
                // SwapItemsWithInventory is atomic into takenTab; movedCount is the verified bag->tab delta.
                CompanionLife::OnBankDepositVerified(bot, entry, movedCount, movedCount, takenTab, cbId);
            }
        }
        else
            LOG_WARN("playerbots", "[Companion] {} could not deposit {} x{} in any guild bank tab", bot->GetName(),
                     name, count);
    }

    if (botAI->IsCompanion() && CompanionBankPickup::TaxDue(bot->GetMoney(), TaxKeepGold()))
        PlayerbotWorldThreadProcessor::instance().QueueOperation(
            std::make_unique<CompanionTaxOperation>(bot->GetGUID()));

    // Withdraw: trade goods this bot's professions use, capped at WithdrawCap stacks of each item in the bags. Any tab
    // the bot may view; never an entry deposited in this visit.
    uint64 const capStacks = CompanionBrain::WithdrawCapStacks();
    for (CompanionDuty::BankSlot const& bankSlot : slots)
    {
        if (!viewTabs.count(bankSlot.tab) || deposited.count(bankSlot.entry))
            continue;

        ItemUsage usage =
            botAI->GetAiObjectContext()->GetValue<ItemUsage>("item usage", std::to_string(bankSlot.entry))->Get();
        if (usage != ITEM_USAGE_SKILL)
            continue;

        ItemTemplate const* proto = sObjectMgr->GetItemTemplate(bankSlot.entry);
        if (!proto || proto->Class != ITEM_CLASS_TRADE_GOODS)
            continue;

        uint64 const room = static_cast<uint64>(proto->GetMaxStackSize()) * capStacks;
        uint32 const have = bot->GetItemCount(bankSlot.entry, false);
        if (have >= room)
            continue;
        // Protect guild-bank stock reserved for other requesters' delivered/partial work orders (Issue #27).
        uint32 const reservedForOthers =
            CompanionLife::ReservedBankQty(bankSlot.entry, bot->GetGUID().GetCounter());
        uint64 const availStock = stock[bankSlot.entry] > reservedForOthers
                                      ? (stock[bankSlot.entry] - reservedForOthers)
                                      : 0;
        if (availStock == 0)
            continue;
        uint32 const take = static_cast<uint32>(std::min<uint64>({bankSlot.count, room - have, availStock}));
        if (!take)
            continue;

        uint8 freeSlot = NULL_SLOT;
        for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        {
            if (!bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            {
                freeSlot = slot;
                break;
            }
        }
        if (freeSlot == NULL_SLOT)
            break;   // backpack full

        // A split when the bank stack is bigger than the room left (splitedAmount 0 moves the whole stack).
        guild->SwapItemsWithInventory(bot, true, bankSlot.tab, bankSlot.slot, INVENTORY_SLOT_BAG_0, freeSlot,
                                      take < bankSlot.count ? take : 0);

        uint32 const after = bot->GetItemCount(bankSlot.entry, false);
        uint32 const got = after > have ? after - have : 0;
        if (got)
        {
            stock[bankSlot.entry] = stock[bankSlot.entry] > got ? (stock[bankSlot.entry] - got) : 0;
            LOG_INFO("playerbots", "[Companion] {} withdrew item {} x{} from guild bank tab {} (time {})",
                     bot->GetName(), bankSlot.entry, got, static_cast<uint32>(bankSlot.tab), now);
            CompanionDuty::RecordLedger(bot->GetGUID().GetCounter(), "withdraw", bankSlot.entry, got, bankSlot.tab,
                                        "bank duty");
        }
        else
            LOG_WARN("playerbots", "[Companion] {} withdraw of item {} from guild bank tab {} slot {} moved nothing",
                     bot->GetName(), bankSlot.entry, static_cast<uint32>(bankSlot.tab),
                     static_cast<uint32>(bankSlot.slot));
    }

    // Class play consumables (CompanionClass::WantedConsumables, e.g. Minor Mana Oil, Smoked Sagefish): topped up to
    // the listed count when the bank has them BEFORE general bank pickup so class consumables get daily slot priority.
    for (auto const& [entry, wantedRaw] : CompanionClass::WantedConsumables(bot))
    {
        ItemTemplate const* wProto = sObjectMgr->GetItemTemplate(entry);
        uint32 const wanted =
            CompanionBrain::IsSingleStackEnhancement(wProto) ? std::min<uint32>(wantedRaw, 5u) : wantedRaw;
        uint32 const have = bot->GetItemCount(entry, false);
        if (have < wanted && !deposited.count(entry))
            WithdrawForCompanion(entry, wanted - have, "consumables");
    }

    // Pick up recipes, bags, gear upgrades and supplies, strictly from tabs the bot can both view AND deposit back
    // into (safe rollback if a slot changed). This uses the visit's snapshot: an invalidated one is only rebuilt on the
    // next world tick. RunPickup re-checks every slot it moves.
    std::set<uint8> pickupTabs;
    for (uint8 tab : depositTabs)
        if (viewTabs.count(tab))
            pickupTabs.insert(tab);
    RunPickup(slots, pickupTabs, deposited);

    // Auto-organize guild bank (merge split stacks, sort Tab 0 mats vs Tab 1 consumables/recipes/gear, and pull
    // non-whitelisted clutter into free bag slots so the bot vendors it on its next sell visit).
    if (sPlayerbotAIConfig.companionBankAutoOrganize &&
        CompanionBankPickup::IsClearer(
            sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.Bank.Clearer", "", false), bot->GetName()))
        OrganizeCompanionBank(false);

    // The bank changed: the snapshot is stale until the next refresh.
    CompanionDuty::InvalidateBank(guildId);
    return true;
}

bool GuildBankAction::OrganizeDue(uint32 guildId)
{
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::lock_guard<std::mutex> lock(gOrganizeMutex);
    auto it = gLastOrganizeSec.find(guildId);
    return it == gLastOrganizeSec.end() || now - it->second >= ORGANIZE_COOLDOWN_SEC;
}

bool GuildBankAction::OrganizeCompanionBank(bool force, uint32* outPurged, uint32* outMerged, uint32* outSorted)
{
    if (outPurged)
        *outPurged = 0;
    if (outMerged)
        *outMerged = 0;
    if (outSorted)
        *outSorted = 0;

    uint32 const guildId = bot ? bot->GetGuildId() : 0;
    Guild* guild = guildId ? sGuildMgr->GetGuildById(guildId) : nullptr;
    if (!guild)
        return false;
    std::lock_guard<std::recursive_mutex> guildLock(GuildBankMutexFor(guildId));

    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    if (!force)
    {
        std::lock_guard<std::mutex> lock(gOrganizeMutex);
        auto it = gLastOrganizeSec.find(guildId);
        if (it != gLastOrganizeSec.end() && now - it->second < ORGANIZE_COOLDOWN_SEC)
            return false;
        gLastOrganizeSec[guildId] = now;
    }

    std::vector<CompanionDuty::BankTabUsage> tabs;
    std::vector<CompanionDuty::BankSlot> slots;
    if (!CompanionDuty::BankSnapshot(guildId, tabs, slots) || tabs.empty())
        return false;

    uint8 const tabCount = static_cast<uint8>(tabs.size());
    struct Cell
    {
        uint32 entry = 0;
        uint32 count = 0;
    };
    std::vector<std::array<Cell, GUILD_BANK_MAX_SLOTS>> grid(tabCount);
    std::vector<bool> canView(tabCount, false);
    std::vector<bool> canDeposit(tabCount, false);
    for (CompanionDuty::BankTabUsage const& t : tabs)
    {
        if (t.tab >= tabCount)
            continue;
        canView[t.tab] = guild->MemberHasTabRights(bot->GetGUID(), t.tab, GUILD_BANK_RIGHT_VIEW_TAB);
        canDeposit[t.tab] = guild->MemberHasTabRights(bot->GetGUID(), t.tab, GUILD_BANK_RIGHT_DEPOSIT_ITEM);
    }
    for (CompanionDuty::BankSlot const& s : slots)
    {
        if (s.tab < tabCount && s.slot < GUILD_BANK_MAX_SLOTS)
            grid[s.tab][s.slot] = {s.entry, s.count};
    }

    auto findFreeBagSlot = [this](uint8& outBag, uint8& outSlot) -> bool
    {
        for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
            if (!bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            {
                outBag = INVENTORY_SLOT_BAG_0;
                outSlot = slot;
                return true;
            }
        for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
        {
            Bag* bag = static_cast<Bag*>(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot));
            if (!bag)
                continue;
            for (uint32 i = 0; i < bag->GetBagSize(); ++i)
                if (!bag->GetItemByPos(static_cast<uint8>(i)))
                {
                    outBag = bagSlot;
                    outSlot = static_cast<uint8>(i);
                    return true;
                }
        }
        return false;
    };

    uint32 purged = 0;
    uint32 merged = 0;
    uint32 sorted = 0;

    // 1. Purge non-whitelisted clutter (and duplicate recipes / excess stacks over limit) into free bag slots so the
    // bot sells them to a vendor on its next SELL duty.
    std::map<uint32, uint64> keptStock;
    uint32 const maxPurge = force ? 24 : MAX_PURGE_PER_VISIT;
    for (uint8 tab = 0; tab < tabCount && purged < maxPurge; ++tab)
    {
        if (!canView[tab])
            continue;
        for (uint8 slot = 0; slot < GUILD_BANK_MAX_SLOTS && purged < maxPurge; ++slot)
        {
            Cell& cell = grid[tab][slot];
            if (!cell.entry)
                continue;
            ItemTemplate const* proto = sObjectMgr->GetItemTemplate(cell.entry);
            if (!proto)
                continue;

            uint32 const reservedQty = CompanionLife::ReservedBankQty(cell.entry, 0);
            if (CompanionBankPickup::NeverPurge(proto->Class, proto->Quality, IsToolItem(proto)))
                continue;

            bool unwanted = !CompanionBrain::IsBankWantedItem(proto);
            if (reservedQty > 0 && keptStock[cell.entry] < reservedQty)
            {
                // Keep reserved guild work-order stock intact so auto-organize never purges/vendors it (Issue #27).
                unwanted = false;
                keptStock[cell.entry] += cell.count;
            }
            else if (!unwanted)
            {
                uint32 reqMin = 0;
                bool const requested = CompanionBrain::IsRequestedMat(cell.entry, &reqMin);
                uint64 limit = static_cast<uint64>(CompanionBrain::BankMaxStacks()) *
                               std::max<uint32>(1, proto->GetMaxStackSize());
                if (proto->Class == ITEM_CLASS_RECIPE)
                    limit = 1;
                else if (CompanionBrain::IsSingleStackEnhancement(proto))
                    limit = std::max<uint32>(1, proto->GetMaxStackSize());
                if (requested && reqMin > limit)
                    limit = reqMin;
                limit += reservedQty;
                if (keptStock[cell.entry] >= limit)
                    unwanted = true;
                else
                    keptStock[cell.entry] += cell.count;
            }
            if (!unwanted)
                continue;
            // Surplus is stored, never sold: only crafting supplies leave the guild bank, and only while the clearer's
            // own bank has room for them.
            if (!CompanionBrain::WouldStash(proto) || !HasPersonalBankSpace(bot))
                continue;
            if (bot->GetFreeInventorySpace() <= 2)
                break;

            uint8 toBag = NULL_BAG;
            uint8 toSlot = NULL_SLOT;
            if (!findFreeBagSlot(toBag, toSlot))
                break;

            uint32 const haveBefore = bot->GetItemCount(cell.entry, false);
            guild->SwapItemsWithInventory(bot, true, tab, slot, toBag, toSlot, 0);
            uint32 const haveAfter = bot->GetItemCount(cell.entry, false);
            if (haveAfter > haveBefore)
            {
                uint32 const movedCount = haveAfter - haveBefore;
                LOG_INFO("playerbots",
                         "[Companion] {} bank organize: pulled surplus {} x{} from tab {} slot {} for storage",
                         bot->GetName(), proto->Name1, movedCount, static_cast<uint32>(tab), static_cast<uint32>(slot));
                CompanionDuty::RecordLedger(bot->GetGUID().GetCounter(), "withdraw", cell.entry, movedCount, tab,
                                            "organize-store");
                cell.entry = 0;
                cell.count = 0;
                ++purged;
            }
        }
    }

    // 2. Consolidate partial stacks of the same item across all tabs (requires view+deposit rights).
    for (uint8 srcTab = 0; srcTab < tabCount; ++srcTab)
    {
        if (!canView[srcTab] || !canDeposit[srcTab])
            continue;
        for (uint8 srcSlot = 0; srcSlot < GUILD_BANK_MAX_SLOTS; ++srcSlot)
        {
            Cell& src = grid[srcTab][srcSlot];
            if (!src.entry)
                continue;
            ItemTemplate const* proto = sObjectMgr->GetItemTemplate(src.entry);
            uint32 const maxStack = proto ? std::max<uint32>(1, proto->GetMaxStackSize()) : 1;
            if (maxStack <= 1 || src.count >= maxStack)
                continue;

            // Find an earlier/preferred partial stack of the same item to merge into (never move reserved work-order
            // stock across tabs so it stays in the requester-accessible delivery tab, Issue #27).
            bool const reservedItem = CompanionLife::ReservedBankQty(src.entry, 0) > 0;
            for (uint8 dstTab = 0; dstTab < tabCount && src.count > 0; ++dstTab)
            {
                if (!canView[dstTab] || !canDeposit[dstTab] || (reservedItem && dstTab != srcTab))
                    continue;
                for (uint8 dstSlot = 0; dstSlot < GUILD_BANK_MAX_SLOTS && src.count > 0; ++dstSlot)
                {
                    if (dstTab == srcTab && dstSlot == srcSlot)
                        continue;
                    Cell& dst = grid[dstTab][dstSlot];
                    if (dst.entry != src.entry || dst.count >= maxStack)
                        continue;
                    uint32 const space = maxStack - dst.count;
                    uint32 const moveAmt = std::min(space, src.count);
                    guild->SwapItems(bot, srcTab, srcSlot, dstTab, dstSlot, moveAmt < src.count ? moveAmt : 0);
                    dst.count += moveAmt;
                    src.count -= moveAmt;
                    if (src.count == 0)
                        src.entry = 0;
                    ++merged;
                }
            }
        }
    }

    // 3. Sort items into preferred tabs (Tab 0 = profession mats/gems/requested, Tab 1 = consumables/recipes/gear).
    if (tabCount >= 2)
    {
        auto findEmptySlot = [&](uint8 tab) -> uint8
        {
            for (uint8 s = 0; s < GUILD_BANK_MAX_SLOTS; ++s)
                if (grid[tab][s].entry == 0)
                    return s;
            return NULL_SLOT;
        };

        for (uint8 srcTab = 0; srcTab < tabCount; ++srcTab)
        {
            if (!canView[srcTab] || !canDeposit[srcTab])
                continue;
            for (uint8 srcSlot = 0; srcSlot < GUILD_BANK_MAX_SLOTS; ++srcSlot)
            {
                Cell& src = grid[srcTab][srcSlot];
                if (!src.entry || CompanionLife::ReservedBankQty(src.entry, 0) > 0)
                    continue;
                ItemTemplate const* proto = sObjectMgr->GetItemTemplate(src.entry);
                uint8 const wantTab = CompanionBrain::PreferredBankTab(proto, tabCount);
                if (wantTab == srcTab || wantTab >= tabCount || !canDeposit[wantTab])
                    continue;
                uint8 const dstSlot = findEmptySlot(wantTab);
                if (dstSlot == NULL_SLOT)
                    continue;
                guild->SwapItems(bot, srcTab, srcSlot, wantTab, dstSlot, 0);
                grid[wantTab][dstSlot] = src;
                src = {0, 0};
                ++sorted;
            }
        }
    }

    if (purged || merged || sorted)
    {
        CompanionDuty::InvalidateBank(guildId);
        LOG_INFO("playerbots", "[Companion] {} bank organize summary: purged={} merged={} sorted={}", bot->GetName(),
                 purged, merged, sorted);
    }
    if (outPurged)
        *outPurged = purged;
    if (outMerged)
        *outMerged = merged;
    if (outSorted)
        *outSorted = sorted;
    return (purged + merged + sorted) > 0;
}

uint32 GuildBankAction::WithdrawForCompanion(uint32 entry, uint32 count, char const* note)
{
    uint32 const guildId = bot->GetGuildId();
    Guild* guild = guildId ? sGuildMgr->GetGuildById(guildId) : nullptr;
    if (!guild || !entry || !count)
        return 0;
    std::lock_guard<std::recursive_mutex> guildLock(GuildBankMutexFor(guildId));
    std::vector<CompanionDuty::BankTabUsage> tabs;
    std::vector<CompanionDuty::BankSlot> slots;
    if (!CompanionDuty::BankSnapshot(guildId, tabs, slots))
        return 0;
    if (uint32 const reserved = CompanionLife::ReservedBankQty(entry, bot->GetGUID().GetCounter()))
    {
        uint32 const stock = static_cast<uint32>(CompanionDuty::BankStock(guildId, entry));
        count = std::min(count, stock > reserved ? stock - reserved : 0u);
    }

    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    uint32 moved = 0;
    for (CompanionDuty::BankSlot const& bankSlot : slots)
    {
        if (moved >= count)
            break;
        if (bankSlot.entry != entry ||
            !guild->MemberHasTabRights(bot->GetGUID(), bankSlot.tab, GUILD_BANK_RIGHT_VIEW_TAB))
            continue;

        // A free slot in the backpack or a bag.
        uint8 toBag = NULL_BAG;
        uint8 toSlot = NULL_SLOT;
        for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END && toSlot == NULL_SLOT; ++slot)
            if (!bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            {
                toBag = INVENTORY_SLOT_BAG_0;
                toSlot = slot;
            }
        for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END && toSlot == NULL_SLOT;
             ++bagSlot)
        {
            Bag* bag = static_cast<Bag*>(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot));
            if (!bag)
                continue;
            for (uint32 i = 0; i < bag->GetBagSize() && toSlot == NULL_SLOT; ++i)
                if (!bag->GetItemByPos(static_cast<uint8>(i)))
                {
                    toBag = bagSlot;
                    toSlot = static_cast<uint8>(i);
                }
        }
        if (toSlot == NULL_SLOT)
            break;   // bags full

        uint32 const take = std::min(count - moved, bankSlot.count);
        uint32 const have = bot->GetItemCount(entry, false);
        guild->SwapItemsWithInventory(bot, true, bankSlot.tab, bankSlot.slot, toBag, toSlot,
                                      take < bankSlot.count ? take : 0);
        uint32 const after = bot->GetItemCount(entry, false);
        uint32 const got = after > have ? after - have : 0;
        if (!got)
        {
            LOG_WARN("playerbots", "[Companion] {} withdraw of item {} from guild bank tab {} slot {} moved nothing",
                     bot->GetName(), entry, static_cast<uint32>(bankSlot.tab), static_cast<uint32>(bankSlot.slot));
            continue;
        }
        moved += got;
        LOG_INFO("playerbots", "[Companion] {} withdrew item {} x{} from guild bank tab {} (time {}) for {}",
                 bot->GetName(), entry, got, static_cast<uint32>(bankSlot.tab), now, note);
        CompanionDuty::RecordLedger(bot->GetGUID().GetCounter(), "withdraw", entry, got, bankSlot.tab, note);
    }
    return moved;   // the caller invalidates the bank snapshot after its last move
}

namespace
{
bool ReservedForOthers(Player* bot, uint32 entry)
{
    uint32 const reserved = CompanionLife::ReservedBankQty(entry, bot->GetGUID().GetCounter());
    return reserved && bot->GetGuildId() &&
           static_cast<uint64>(CompanionDuty::BankStock(bot->GetGuildId(), entry)) <= reserved;
}
}  // namespace

uint8 GuildBankAction::PickupKind(CompanionDuty::BankSlot const& bankSlot)
{
    ItemTemplate const* proto = sObjectMgr->GetItemTemplate(bankSlot.entry);
    if (!proto)
        return static_cast<uint8>(CompanionBankPickup::Kind::None);

    CompanionBankPickup::Candidate c;
    c.itemClass = proto->Class;
    c.subClass = proto->SubClass;
    // Cheap class filter first: most bank slots are materials.
    bool const gear = proto->Class == ITEM_CLASS_WEAPON || proto->Class == ITEM_CLASS_ARMOR;
    c.potion = PotionKindOf(proto);
    bool const tool = IsToolItem(proto);
    if (!gear && !tool && c.potion == CompanionBankPickup::Potion::None && proto->Class != ITEM_CLASS_RECIPE &&
        proto->Class != ITEM_CLASS_CONTAINER && proto->Class != ITEM_CLASS_PROJECTILE &&
        proto->Class != ITEM_CLASS_GLYPH)
        return static_cast<uint8>(CompanionBankPickup::Kind::None);
    c.canUse = bot->BotCanUseItem(proto) == EQUIP_ERR_OK;
    if (!c.canUse)
        return static_cast<uint8>(CompanionBankPickup::Kind::None);
    // Whatever the kind, stock set aside for other companions is left for them.
    if (ReservedForOthers(bot, proto->ItemId))
        return static_cast<uint8>(CompanionBankPickup::Kind::None);

    if (tool)
    {
        std::string const qualifier = std::to_string(proto->ItemId);
        // "item usage" says SKILL when one of the bot's professions needs the tool.
        if (botAI->GetAiObjectContext()->GetValue<ItemUsage>("item usage", qualifier)->Get() == ITEM_USAGE_SKILL)
        {
            c.isTool = true;
            c.carried = IsFishingPole(proto) ? CountCarried(bot, IsFishingPole)
                                             : (bot->HasItemTotemCategory(proto->TotemCategory) ? 1 : 0);
            return static_cast<uint8>(CompanionBankPickup::Decide(c));
        }
        if (!gear)
            return static_cast<uint8>(CompanionBankPickup::Kind::None);
    }
    if (c.potion != CompanionBankPickup::Potion::None)
    {
        c.usesMana = bot->GetMaxPower(POWER_MANA) > 0;
        c.carried = CountCarried(bot, [&](ItemTemplate const* held) { return PotionKindOf(held) == c.potion; });
        return static_cast<uint8>(CompanionBankPickup::Decide(c));
    }
    if (proto->Class == ITEM_CLASS_PROJECTILE)
    {
        uint32 const subclass = HunterAmmoSubclass(bot);
        c.ammoFits = subclass && proto->SubClass == subclass;
        if (c.ammoFits)
            c.carried = CountCarried(bot, [&](ItemTemplate const* held)
                { return held->Class == ITEM_CLASS_PROJECTILE && held->SubClass == subclass; });
        return static_cast<uint8>(CompanionBankPickup::Decide(c));
    }
    uint32 const low = bot->GetGUID().GetCounter();
    bool const assigned = CompanionLife::GearForRequester(low, proto->ItemId);
    // Several bags of one entry are normal; one recipe or one piece of gear is enough.
    c.alreadyHolds = proto->Class != ITEM_CLASS_CONTAINER && bot->HasItemCount(bankSlot.entry, 1);
    if (c.alreadyHolds)
        return static_cast<uint8>(CompanionBankPickup::Kind::None);

    if (proto->Class == ITEM_CLASS_GLYPH)
    {
        c.isGlyph = true;
        // Only a glyph set aside for this companion, and not while another glyph waits in its bags.
        c.glyphFits = assigned && CompanionBrain::GlyphSlotFor(bot, proto) >= 0 &&
                      !CountCarried(bot, [&](ItemTemplate const* held)
                          { return held->Class == ITEM_CLASS_GLYPH && held->SubClass == bot->getClass(); });
    }
    else if (proto->Class == ITEM_CLASS_RECIPE)
    {
        uint32 const taught = LearnSpellOf(proto);
        c.teachesSpell = taught != 0;
        c.knowsSpell = taught && bot->HasSpell(taught);
    }
    else if (proto->Class == ITEM_CLASS_CONTAINER)
    {
        c.emptyBagSlot = HasEmptyBagSlot(bot);
        c.biggerBag = SmallerBagSlot(bot, proto->ContainerSlots) != NULL_SLOT;
    }
    else
    {
        // Protect guild BoE rare/epic items from irreversible binding unless explicitly opted in.
        if (proto->Bonding == BIND_WHEN_EQUIPPED && proto->Quality >= ITEM_QUALITY_RARE && !assigned &&
            !PickupRareBoEEnabled())
            return static_cast<uint8>(CompanionBankPickup::Kind::None);
        std::string const qualifier =
            std::to_string(proto->ItemId) + "," + std::to_string(bankSlot.randomProperty);
        ItemUsage const usage = botAI->GetAiObjectContext()->GetValue<ItemUsage>("item usage", qualifier)->Get();
        c.isUpgrade = assigned || usage == ITEM_USAGE_EQUIP || usage == ITEM_USAGE_REPLACE;
        c.equipAllowed = sCompanionBotMgr.CanEquip(bot, proto);
        bool const isEngGoggles =
            (proto->Class == ITEM_CLASS_ARMOR && proto->InventoryType == INVTYPE_HEAD &&
             proto->RequiredSkill == SKILL_ENGINEERING && bot->HasSkill(SKILL_ENGINEERING));
        c.isArmorFallback = !assigned && c.equipAllowed && !isEngGoggles && !sCompanionBotMgr.ArmorTypeAllowed(bot, proto);
        if (c.isArmorFallback)
        {
            std::string preferredMate;
            c.preferredGuildmateCanUse = sCompanionBotMgr.HasPreferredArmorGuildmate(bot, proto, &preferredMate);
            if (c.preferredGuildmateCanUse && c.isUpgrade && c.canUse && !c.alreadyHolds)
            {
                uint64 const key = (static_cast<uint64>(bot->GetGUID().GetCounter()) << 32) | proto->ItemId;
                uint32 const nowSec = static_cast<uint32>(GameTime::GetGameTime().count());
                bool shouldLog = false;
                {
                    std::lock_guard<std::mutex> lock(gPickupMutex);
                    if (gRefusalLogSec.size() > 64)
                    {
                        for (auto pit = gRefusalLogSec.begin(); pit != gRefusalLogSec.end();)
                        {
                            if (nowSec >= pit->second && nowSec - pit->second >= CompanionBankPickup::RETRY_SECONDS)
                                pit = gRefusalLogSec.erase(pit);
                            else
                                ++pit;
                        }
                    }
                    auto it = gRefusalLogSec.find(key);
                    if (it == gRefusalLogSec.end() || nowSec - it->second >= CompanionBankPickup::RETRY_SECONDS)
                    {
                        gRefusalLogSec[key] = nowSec;
                        shouldLog = true;
                    }
                }
                if (shouldLog)
                {
                    LOG_INFO("playerbots", "[Companion] {} bank pickup refused: {} reserved for {} (armor precedence)",
                             bot->GetName(), proto->Name1, preferredMate);
                }
            }
        }
    }
    return static_cast<uint8>(CompanionBankPickup::Decide(c));
}

bool GuildBankAction::HasPickup()
{
    uint32 const guildId = bot->GetGuildId();
    Guild* guild = guildId ? sGuildMgr->GetGuildById(guildId) : nullptr;
    uint8 freeBag = NULL_BAG;
    uint8 freeSlot = NULL_SLOT;
    if (!guild || !PickupEnabled() || !FindFreeSlot(bot, freeBag, freeSlot))
        return false;

    uint32 const low = bot->GetGUID().GetCounter();
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    {
        std::lock_guard<std::mutex> lock(gPickupMutex);
        auto it = gLastPickupSec.find(low);
        if (it != gLastPickupSec.end() && now - it->second < CompanionBankPickup::RETRY_SECONDS)
            return false;
        auto none = gNothingSinceSec.find(low);
        if (none != gNothingSinceSec.end() && now - none->second < RESCAN_SECONDS)
            return false;
        auto hit = gHasPickupUntilSec.find(low);
        if (hit != gHasPickupUntilSec.end() && now < hit->second)
            return true;
    }

    std::vector<CompanionDuty::BankTabUsage> tabs;
    std::vector<CompanionDuty::BankSlot> slots;
    if (!CompanionDuty::BankSnapshot(guildId, tabs, slots))
        return false;
    for (CompanionDuty::BankSlot const& bankSlot : slots)
    {
        if (guild->MemberHasTabRights(bot->GetGUID(), bankSlot.tab, GUILD_BANK_RIGHT_VIEW_TAB) &&
            guild->MemberHasTabRights(bot->GetGUID(), bankSlot.tab, GUILD_BANK_RIGHT_DEPOSIT_ITEM) &&
            PickupKind(bankSlot) != static_cast<uint8>(CompanionBankPickup::Kind::None))
        {
            std::lock_guard<std::mutex> lock(gPickupMutex);
            gHasPickupUntilSec[low] = now + POSITIVE_CACHE_SECONDS;
            return true;
        }
    }
    std::lock_guard<std::mutex> lock(gPickupMutex);
    gHasPickupUntilSec.erase(low);
    gNothingSinceSec[low] = now;
    return false;
}

bool GuildBankAction::UseCarriedOrders(std::vector<Item*> const& carried)
{
    uint32 const low = bot->GetGUID().GetCounter();
    for (Item* item : carried)
    {
        ItemTemplate const* proto = item->GetTemplate();
        if (proto->Class == ITEM_CLASS_GLYPH)
        {
            int32 const slot = CompanionBrain::GlyphSlotFor(bot, proto);
            if (slot < 0 || bot->CanUseItem(item) != EQUIP_ERR_OK)
                continue;
            {
                std::lock_guard<std::mutex> lock(gPickupMutex);
                uint8& attempts = gGlyphAttempts[item->GetGUID().GetCounter()];
                if (attempts >= MAX_GLYPH_ATTEMPTS)
                    continue;
                ++attempts;
            }
            SpellCastTargets targets;
            targets.SetUnitTarget(bot);
            LOG_INFO("playerbots", "[Companion] {} using glyph {} in slot {}", bot->GetName(), proto->ItemId, slot);
            bot->CastItemUseSpell(item, targets, 1, static_cast<uint32>(slot));
            return true;   // the item is consumed by the cast
        }
        if (proto->InventoryType == INVTYPE_NON_EQUIP || !CompanionLife::GearForRequester(low, proto->ItemId))
            continue;
        {
            std::lock_guard<std::mutex> lock(gPickupMutex);
            if (gHandledOrderItems.count(item->GetGUID().GetCounter()))
                continue;   // worn once already: a later, better item may have replaced it
        }
        uint32 const entry = proto->ItemId;
        uint32 const guid = item->GetGUID().GetCounter();
        if (CompanionBrain::WearNow(bot, item))
        {
            std::lock_guard<std::mutex> lock(gPickupMutex);
            gHandledOrderItems.insert(guid);
            LOG_INFO("playerbots", "[Companion] {} put on ordered gear {}", bot->GetName(), entry);
            return false;   // the swap moved bag items; the caller reads them again
        }
    }
    return false;
}

void GuildBankAction::LearnCarriedRecipe()
{
    if (!PickupEnabled() || !bot->IsAlive() || bot->IsInCombat() || bot->IsMounted() || bot->isMoving() ||
        bot->IsInFlight() || bot->GetVehicle() || bot->IsNonMeleeSpellCast(false))
        return;

    std::vector<Item*> carried;
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        if (Item* item = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            carried.push_back(item);
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
        if (Bag* bag = static_cast<Bag*>(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot)))
            for (uint32 i = 0; i < bag->GetBagSize(); ++i)
                if (Item* item = bag->GetItemByPos(static_cast<uint8>(i)))
                    carried.push_back(item);

    if (UseCarriedOrders(carried))
        return;   // a glyph cast is under way
    carried.clear();   // an equip may have moved items: read the bags again
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        if (Item* item = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            carried.push_back(item);
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
        if (Bag* bag = static_cast<Bag*>(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot)))
            for (uint32 i = 0; i < bag->GetBagSize(); ++i)
                if (Item* item = bag->GetItemByPos(static_cast<uint8>(i)))
                    carried.push_back(item);

    uint32 const low = bot->GetGUID().GetCounter();
    for (Item* item : carried)
    {
        ItemTemplate const* proto = item->GetTemplate();
        if (!IsLearnableRecipe(bot, proto) || bot->CanUseItem(item) != EQUIP_ERR_OK)
            continue;

        uint64 const failKey = (static_cast<uint64>(low) << 32) | static_cast<uint64>(proto->ItemId);
        uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
        {
            std::lock_guard<std::mutex> lock(gPickupMutex);
            if (gRecipeFailCount[failKey] >= MAX_RECIPE_LEARN_ATTEMPTS)
                continue;
            uint32& last = gLastLearnSec[low];
            if (last && now - last < LEARN_RETRY_SECONDS)
                return;
            last = now;
        }
        // The stock item-use path: checks, teaches and consumes the recipe.
        uint32 const taught = LearnSpellOf(proto);
        SpellCastTargets targets;
        targets.SetUnitTarget(bot);
        LOG_INFO("playerbots", "[Companion] {} using recipe {}", bot->GetName(), proto->ItemId);
        bot->CastItemUseSpell(item, targets, 1, 0);
        if (taught && bot->HasSpell(taught))
        {
            std::lock_guard<std::mutex> lock(gPickupMutex);
            gRecipeFailCount.erase(failKey);
        }
        else
        {
            std::lock_guard<std::mutex> lock(gPickupMutex);
            ++gRecipeFailCount[failKey];
        }
        return;
    }
}

void GuildBankAction::RunPickup(std::vector<CompanionDuty::BankSlot> const& slots, std::set<uint8> const& viewTabs,
                                std::set<uint32> const& deposited)
{
    uint32 const guildId = bot->GetGuildId();
    Guild* guild = guildId ? sGuildMgr->GetGuildById(guildId) : nullptr;
    if (!guild || !PickupEnabled())
        return;
    std::lock_guard<std::recursive_mutex> guildLock(GuildBankMutexFor(guildId));

    uint32 const low = bot->GetGUID().GetCounter();
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    {
        std::lock_guard<std::mutex> lock(gPickupMutex);
        gLastPickupSec[low] = now;
        gHasPickupUntilSec.erase(low);
    }

    std::unordered_map<uint32, uint32> takenThisVisit;   // the snapshot does not change during the visit
    uint32 recipes = 0;
    uint32 bags = 0;
    uint32 gear = 0;
    uint32 potions = 0;
    uint32 ammo = 0;
    uint32 tools = 0;
    // Highest item level first, so a limited need (potions, ammunition) is filled with the best the bank holds.
    auto const itemLevel = [](CompanionDuty::BankSlot const& slot)
    {
        ItemTemplate const* proto = sObjectMgr->GetItemTemplate(slot.entry);
        return proto ? proto->ItemLevel : 0u;
    };
    std::vector<CompanionDuty::BankSlot> ordered = slots;
    std::stable_sort(ordered.begin(), ordered.end(),
                     [&](CompanionDuty::BankSlot const& a, CompanionDuty::BankSlot const& b)
                     { return itemLevel(a) > itemLevel(b); });
    for (CompanionDuty::BankSlot const& bankSlot : ordered)
    {
        if (!viewTabs.count(bankSlot.tab) || deposited.count(bankSlot.entry))
            continue;
        // Judged against the bot as it is now, so an earlier pickup in this visit counts.
        auto const kind = static_cast<CompanionBankPickup::Kind>(PickupKind(bankSlot));
        if (kind == CompanionBankPickup::Kind::None ||
            (kind == CompanionBankPickup::Kind::Recipe && recipes >= CompanionBankPickup::MAX_RECIPES_PER_VISIT) ||
            (kind == CompanionBankPickup::Kind::Bag && bags >= CompanionBankPickup::MAX_BAGS_PER_VISIT) ||
            (kind == CompanionBankPickup::Kind::Gear && gear >= CompanionBankPickup::MAX_GEAR_PER_VISIT) ||
            (kind == CompanionBankPickup::Kind::Potion && potions >= CompanionBankPickup::MAX_POTIONS_PER_VISIT) ||
            (kind == CompanionBankPickup::Kind::Ammo && ammo >= CompanionBankPickup::MAX_AMMO_PER_VISIT) ||
            (kind == CompanionBankPickup::Kind::Tool && tools >= CompanionBankPickup::MAX_TOOLS_PER_VISIT))
            continue;

        ItemTemplate const* slotProto = sObjectMgr->GetItemTemplate(bankSlot.entry);
        if (!slotProto)
            continue;
        uint32 carried = 0;
        if (kind == CompanionBankPickup::Kind::Potion)
            carried = CountCarried(bot, [&](ItemTemplate const* held)
                { return PotionKindOf(held) == PotionKindOf(slotProto); });
        else if (kind == CompanionBankPickup::Kind::Ammo)
            carried = CountCarried(bot, [&](ItemTemplate const* held)
                { return held->Class == ITEM_CLASS_PROJECTILE && held->SubClass == slotProto->SubClass; });
        uint32 take = CompanionBankPickup::TakeCount(kind, carried, bankSlot.count);
        // Never more than what is left after other companions' reservations.
        if (uint32 const reserved = CompanionLife::ReservedBankQty(bankSlot.entry, low))
        {
            uint32 const stock = static_cast<uint32>(CompanionDuty::BankStock(bot->GetGuildId(), bankSlot.entry));
            uint32 const held = reserved + takenThisVisit[bankSlot.entry];
            take = std::min(take, stock > held ? stock - held : 0u);
        }
        if (!take)
            continue;

        // Require >= 2 free general slots for gear so equipping 2H over MH+OH never leaves unequipped guild gear loose.
        if (kind == CompanionBankPickup::Kind::Gear && CountFreeGeneralSlots(bot) < 2)
            continue;

        // With no empty bag slot, a bag replaces the smallest one; it must not be withdrawn into that bag.
        uint8 replaceSlot = NULL_SLOT;
        if (kind == CompanionBankPickup::Kind::Bag && !HasEmptyBagSlot(bot))
        {
            ItemTemplate const* bagProto = sObjectMgr->GetItemTemplate(bankSlot.entry);
            replaceSlot = bagProto ? SmallerBagSlot(bot, bagProto->ContainerSlots) : NULL_SLOT;
        }

        uint8 toBag = NULL_BAG;
        uint8 toSlot = NULL_SLOT;
        if (!FindFreeSlot(bot, toBag, toSlot, replaceSlot))
        {
            if (replaceSlot != NULL_SLOT)
                continue;   // no room outside the bag to be replaced
            return;         // bags full
        }

        // This exact bank slot, only what is needed. A refused move (rank daily limit, or a slot this visit already
        // changed) leaves the free slot empty.
        guild->SwapItemsWithInventory(bot, true, bankSlot.tab, bankSlot.slot, toBag, toSlot,
                                      take < bankSlot.count ? take : 0);
        Item* item = bot->GetItemByPos(toBag, toSlot);
        if (!item)
            continue;
        if (item->GetEntry() != bankSlot.entry)
        {
            uint32 const wrongEntry = item->GetEntry();
            // The bank slot changed after the snapshot: put it straight back so no vendor rule ever sees it.
            guild->SwapItemsWithInventory(bot, false, bankSlot.tab, bankSlot.slot, toBag, toSlot, 0);
            bool const returned = (bot->GetItemByPos(toBag, toSlot) == nullptr);
            CompanionDuty::RecordLedger(low, returned ? "return" : "mismatch", wrongEntry, 1, bankSlot.tab,
                                        "bank pickup slot changed");
            LOG_WARN("playerbots", "[Companion] {} bank pickup: slot changed (got {}), return to tab {} {}",
                     bot->GetName(), wrongEntry, static_cast<uint32>(bankSlot.tab),
                     returned ? "succeeded" : "FAILED");
            continue;
        }
        takenThisVisit[bankSlot.entry] += item->GetCount();
        CompanionDuty::RecordLedger(low, "withdraw", bankSlot.entry, item->GetCount(), bankSlot.tab, "bank pickup");

        if (kind == CompanionBankPickup::Kind::Recipe)
        {
            ++recipes;   // learned from the bags by LearnCarriedRecipe
        }
        else if (kind == CompanionBankPickup::Kind::Potion || kind == CompanionBankPickup::Kind::Tool ||
                 kind == CompanionBankPickup::Kind::Ammo)
        {
            LOG_INFO("playerbots", "[Companion] {} bank pickup: {} {} x{}", bot->GetName(),
                     kind == CompanionBankPickup::Kind::Potion ? "potion"
                     : kind == CompanionBankPickup::Kind::Tool ? "tool" : "ammo",
                     bankSlot.entry, item->GetCount());
            kind == CompanionBankPickup::Kind::Potion ? ++potions
            : kind == CompanionBankPickup::Kind::Tool ? ++tools : ++ammo;
            if (kind == CompanionBankPickup::Kind::Ammo && carried == 0)
                EquipAction(botAI).EquipItems({bankSlot.entry});
        }
        else if (kind == CompanionBankPickup::Kind::Bag)
        {
            bool equipped = false;
            if (replaceSlot != NULL_SLOT)
            {
                // The core moves the old bag's contents into the new, empty one and leaves the old bag here.
                bot->SwapItem((toBag << 8) | toSlot, (INVENTORY_SLOT_BAG_0 << 8) | replaceSlot);
                Item* nowEquipped = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, replaceSlot);
                equipped = (nowEquipped && nowEquipped->GetEntry() == bankSlot.entry);
            }
            else
            {
                EquipAction(botAI).EquipItems({bankSlot.entry});
                Item* remaining = bot->GetItemByPos(toBag, toSlot);
                equipped = (!remaining || remaining->GetEntry() != bankSlot.entry);
            }
            if (equipped)
            {
                ++bags;
                LOG_INFO("playerbots", "[Companion] {} bank pickup: bag {}", bot->GetName(), bankSlot.entry);
            }
            else
            {
                guild->SwapItemsWithInventory(bot, false, bankSlot.tab, bankSlot.slot, toBag, toSlot, 0);
                LOG_WARN("playerbots", "[Companion] {} bank pickup: bag {} failed to equip, returned to tab {}",
                         bot->GetName(), bankSlot.entry, static_cast<uint32>(bankSlot.tab));
            }
        }
        else if (kind == CompanionBankPickup::Kind::Glyph)
        {
            LOG_INFO("playerbots", "[Companion] {} bank pickup: glyph {}", bot->GetName(), bankSlot.entry);
        }
        else
        {
            EquipAction(botAI).EquipItems({bankSlot.entry});
            Item* remaining = bot->GetItemByPos(toBag, toSlot);
            bool const equipped = (!remaining || remaining->GetEntry() != bankSlot.entry);
            if (equipped)
            {
                ++gear;
                LOG_INFO("playerbots", "[Companion] {} bank pickup: gear {}", bot->GetName(), bankSlot.entry);
            }
            else
            {
                guild->SwapItemsWithInventory(bot, false, bankSlot.tab, bankSlot.slot, toBag, toSlot, 0);
                LOG_WARN("playerbots", "[Companion] {} bank pickup: gear {} failed to equip, returned to tab {}",
                         bot->GetName(), bankSlot.entry, static_cast<uint32>(bankSlot.tab));
            }
        }
    }
}

void GuildBankAction::AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out)
{
    std::size_t locks = 0, org = 0, pickup = 0, nothing = 0, hasPickup = 0;
    std::size_t learn = 0, recipeFail = 0, handled = 0, glyphs = 0, refusal = 0;
    {
        std::lock_guard<std::mutex> lk(gGuildBankLockMapMutex);
        locks = gGuildBankLocks.size();
    }
    {
        std::lock_guard<std::mutex> lk(gOrganizeMutex);
        org = gLastOrganizeSec.size();
    }
    {
        std::lock_guard<std::mutex> lk(gPickupMutex);
        pickup = gLastPickupSec.size();
        nothing = gNothingSinceSec.size();
        hasPickup = gHasPickupUntilSec.size();
        learn = gLastLearnSec.size();
        recipeFail = gRecipeFailCount.size();
        handled = gHandledOrderItems.size();
        glyphs = gGlyphAttempts.size();
        refusal = gRefusalLogSec.size();
    }
    out.emplace_back("gb_locks", locks);
    out.emplace_back("gb_org", org);
    out.emplace_back("gb_pickup", pickup);
    out.emplace_back("gb_nothing", nothing);
    out.emplace_back("gb_has_pickup", hasPickup);
    out.emplace_back("gb_learn", learn);
    out.emplace_back("gb_recipe_fail", recipeFail);
    out.emplace_back("gb_handled_orders", handled);
    out.emplace_back("gb_glyph_att", glyphs);
    out.emplace_back("gb_refusal_log", refusal);
}
