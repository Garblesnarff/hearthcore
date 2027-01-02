/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "CompanionBotMgr.h"
#include "CompanionBankPickupLogic.h"
#include "AiFactory.h"
#include "AiObjectContext.h"
#include "PlayerbotFactory.h"

#include "CompanionBrain.h"
#include "CompanionDangerLogic.h"
#include "CompanionCoopAuthLogic.h"
#include "CompanionCoopDrainLogic.h"
#include "CompanionCoopLifecycleLogic.h"
#include "CompanionLfgBridgeLogic.h"
#include "CompanionScheduleLogic.h"
#include "CompanionCraft.h"
#include "CompanionClassStrategy.h"
#include "CompanionGatherStrategy.h"
#include "CompanionLeadStrategy.h"
#include "CompanionDuty.h"
#include "CompanionLease.h"
#include "CompanionLife.h"
#include "CompanionMail.h"
#include "CompanionMemStatsLogic.h"
#include "CompanionRoute.h"
#include "CompanionTelemetry.h"
#include "CompanionQuest.h"
#include "CompanionTransport.h"
#include "CompanionTrip.h"
#include "GuildBankAction.h"

#include "GameGraveyard.h"

#include <unordered_map>
#include <mutex>
#include <algorithm>
#include <cstdlib>
#include <fstream>
#include <cctype>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <iomanip>
#include <iterator>
#include <sstream>

#include "CharacterCache.h"
#include "Creature.h"
#include "DBCStores.h"
#include "CellImpl.h"
#include "GameObject.h"
#include "GridNotifiers.h"
#include "GridNotifiersImpl.h"
#include "GameObjectData.h"
#include "Map.h"
#include "MapMgr.h"
#include "ObjectMgr.h"
#include "QuestDef.h"
#include "Config.h"
#include "CharacterDatabase.h"
#include "DatabaseEnv.h"
#include "Group.h"
#include "Bag.h"
#include "Item.h"
#include "Chat.h"
#include "WorldPacket.h"
#include "ItemTemplate.h"
#include "GameTime.h"
#include "LFGMgr.h"
#include "Log.h"
#include "Opcodes.h"
#include "ObjectAccessor.h"
#include "Player.h"
#include "PlayerbotAI.h"
#include "PlayerbotAIConfig.h"
#include "Playerbots.h"
#include "RandomPlayerbotMgr.h"
#include "SharedDefines.h"
#include "SpellInfo.h"
#include "SpellMgr.h"
#include "World.h"
#include "WorldDatabase.h"

namespace
{
// Maps companions travel on: zone level ranges and duty spawns are read for these only.
constexpr uint32 COMPANION_MAPS[] = {0, 1, 530, 571};

std::string Lower(std::string value)
{
    std::transform(value.begin(), value.end(), value.begin(), [](unsigned char c) { return std::tolower(c); });
    return value;
}

std::string Trim(std::string const& value)
{
    size_t first = value.find_first_not_of(" \t\"");
    if (first == std::string::npos)
        return "";
    size_t last = value.find_last_not_of(" \t\"");
    return value.substr(first, last - first + 1);
}
}  // namespace

CompanionBotMgr& CompanionBotMgr::instance()
{
    static CompanionBotMgr instance;
    return instance;
}

void CompanionBotMgr::LoadConfig()
{
    std::string const& raw = sPlayerbotAIConfig.companionBots;
    size_t start = 0;
    while (start <= raw.size())
    {
        size_t comma = raw.find(',', start);
        std::string token = Trim(raw.substr(start, comma == std::string::npos ? std::string::npos : comma - start));
        if (!token.empty())
        {
            _displayNames.push_back(token);
            _names.insert(Lower(token));
        }
        if (comma == std::string::npos)
            break;
        start = comma + 1;
    }

    _ownerName = Trim(sPlayerbotAIConfig.companionOwner);
    _ownerConfigured.store(!_ownerName.empty());
    _xpWaitForOwner.store(sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.XpCap.WaitForOwnerLevel", true, false));
    uint32 const initLead = sConfigMgr->GetOption<uint32>("AiPlayerbot.CompanionLevelLead", sPlayerbotAIConfig.companionLevelLead, false);
    _xpLevelLead.store(initLead);
    _xpExpansionCap.store(sWorld ? sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL) : 80u);
    uint32 const rawStale = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.XpCap.StaleSeconds", 300, false);
    _xpStaleSeconds.store(CompanionOwnerXpCap::ClampStaleSeconds(rawStale, OWNER_LEVEL_REFRESH_MS / 1000u));
    _xpMaxFailures.store(std::max<uint32>(1u, sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.XpCap.MaxConsecutiveFailures", 2, false)));
    _heirloomReevalLevel.store(sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.HeirloomReevalLevel", 60, false));
    _heirloomAllowUpgrade.store(sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.HeirloomAllowUpgrade", false, false));
    _heirloomUpgradeMarginPct.store(sConfigMgr->GetOption<float>("AiPlayerbot.Companion.HeirloomUpgradeMarginPct", 15.0f, false));
    _idleUnstuckSeconds.store(
        std::max<uint32>(180u, sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.IdleUnstuck.Seconds", 900, false)));

    // Per-companion owner override: AiPlayerbot.Companion.Owner.<Name> = "Logan" (defaults to CompanionOwner).
    std::unordered_map<std::string, std::string> botOwnerOverrides;
    for (std::string const& display : _displayNames)
    {
        std::string customOwner = Trim(sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.Owner." + display, "", false));
        if (!customOwner.empty())
            botOwnerOverrides[Lower(display)] = customOwner;
    }
    {
        std::lock_guard<std::mutex> lock(_stateMutex);
        _ownerRegistry.Configure(_ownerName, botOwnerOverrides);
    }

    // Per-companion armour types: AiPlayerbot.Companion.ArmorTypes.<Name> = "best" or a list like "leather,best".
    for (std::string const& display : _displayNames)
    {
        std::string value = sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.ArmorTypes." + display, "best");
        std::vector<std::string> tokens;
        size_t at = 0;
        while (at <= value.size())
        {
            size_t comma = value.find(',', at);
            std::string tok = Lower(Trim(value.substr(at, comma == std::string::npos ? std::string::npos : comma - at)));
            if (!tok.empty())
                tokens.push_back(tok);
            if (comma == std::string::npos)
                break;
            at = comma + 1;
        }
        if (tokens.empty())
            tokens.push_back("best");
        _armorTypes[Lower(display)] = tokens;
    }

    // B10: read EVERY configured owner's level now (world thread, DB when offline), not one refresh interval later;
    // until known the XP cap stays closed (IsXpCapped).
    RefreshOwnerLevel(/*forceAll=*/true);

    LOG_INFO("playerbots", "Companion bots: {} configured, owner '{}', level lead {}", _displayNames.size(),
             _ownerName, _xpLevelLead.load());
    _configLoaded.store(true);
}

void CompanionBotMgr::LoadClassQuests()
{
    // Start-up read on the world thread. Class quests are quests whose AllowableClasses names one class and that
    // reward a spell. MinLevel up to 80 covers every class quest a leveling companion can reach.
    _classQuestsLoaded = true;
    QueryResult result = WorldDatabase.Query(
        "SELECT a.AllowableClasses, q.ID, q.MinLevel, q.RewardSpell FROM quest_template q "
        "JOIN quest_template_addon a ON a.ID = q.ID "
        "WHERE q.RewardSpell > 0 AND a.AllowableClasses > 0 AND q.MinLevel <= 80 "
        "ORDER BY q.MinLevel, q.ID");
    if (!result)
    {
        LOG_WARN("playerbots", "Companion bots: no class quests found");
        return;
    }
    do
    {
        Field* fields = result->Fetch();
        ClassQuest entry;
        entry.classMask = fields[0].Get<uint32>();
        entry.questId = fields[1].Get<uint32>();
        entry.minLevel = fields[2].Get<uint32>();
        entry.rewardSpell = fields[3].Get<uint32>();
        _classQuests.push_back(entry);
    } while (result->NextRow());
    LOG_INFO("playerbots", "Companion bots: {} class quests loaded", _classQuests.size());
}

namespace
{
uint64 CoarseZoneKey(uint32 mapId, int32 cx, int32 cy)
{
    return (static_cast<uint64>(mapId & 0xFFFFu) << 40) |
           (static_cast<uint64>(static_cast<uint32>(cx + 32768) & 0xFFFFFu) << 20) |
           static_cast<uint64>(static_cast<uint32>(cy + 32768) & 0xFFFFFu);
}

int32 CoarseCoord(float v)
{
    return static_cast<int32>(std::floor(v / 128.0f));
}
}  // namespace

uint32 CompanionBotMgr::ZoneOf(uint32 mapId, float x, float y, float z)
{
    Map* map = sMapMgr->FindBaseMap(mapId);
    return map ? map->GetZoneId(PHASEMASK_NORMAL, x, y, z) : 0;
}

bool CompanionBotMgr::BuildZoneLevels()
{
    // Mob level range per zone, from hostile rank-0 creature spawns with loot that are not critters, on the maps
    // companions travel. Range = 10th..90th percentile of the template's (min + max) / 2. A zone with fewer than
    // 20 samples (cities, one-off areas) gets no range, so it fits any level.
    static constexpr size_t MIN_SAMPLES = 20;
    constexpr uint32 HOSTILE_BITS = 2 | 4;   // FactionTemplate hostileMask bits for Alliance and Horde

    std::unordered_map<uint32, std::vector<uint32>> samples;
    for (auto const& [guid, data] : sObjectMgr->GetAllCreatureData())
    {
        if (std::find(std::begin(COMPANION_MAPS), std::end(COMPANION_MAPS), static_cast<uint32>(data.mapid)) ==
            std::end(COMPANION_MAPS))
            continue;
        uint32 zone = ZoneOf(data.mapid, data.posX, data.posY, data.posZ);
        if (!zone)
            continue;
        _coarseZoneGrid.emplace(CoarseZoneKey(data.mapid, CoarseCoord(data.posX), CoarseCoord(data.posY)), zone);
        CreatureTemplate const* cInfo = sObjectMgr->GetCreatureTemplate(data.id);
        if (!cInfo || cInfo->rank != 0 || cInfo->lootid == 0 || cInfo->type == CREATURE_TYPE_CRITTER)
            continue;
        FactionTemplateEntry const* faction = sFactionTemplateStore.LookupEntry(cInfo->faction);
        if (!faction || !(faction->hostileMask & HOSTILE_BITS))
            continue;
        samples[zone].push_back((static_cast<uint32>(cInfo->minlevel) + cInfo->maxlevel) / 2);
    }

    size_t ranged = 0;
    for (auto& [zone, levels] : samples)
    {
        if (levels.size() < MIN_SAMPLES)
            continue;
        std::sort(levels.begin(), levels.end());
        size_t n = levels.size();
        _zoneLevels[zone] = ZoneRange{levels[n / 10], levels[(n * 9) / 10]};
        ++ranged;
    }
    LOG_INFO("playerbots", "[Companion] zone level table: {} zones with a range ({} zones sampled)", ranged,
             samples.size());
    return true;
}

void CompanionBotMgr::LoadQuestGiverSpots()
{
    // Start-up read on the world thread, once the base maps 0 and 1 exist (retried until they do). Solo normal quests
    // whose giver (or ender) is a creature spawn: where a companion walks when no quest giver of its level is in range.
    // Repeatable quests are not filtered here; the bot skips them.
    if (!sMapMgr->FindBaseMap(0) || !sMapMgr->FindBaseMap(1))
        return;
    _questGiverSpotsLoaded = true;

    auto loadSpots = [](char const* sql, bool ender, std::vector<QuestGiverSpot>& out, std::unordered_map<uint32,
                        std::vector<QuestGiverSpot>>* byQuest)
    {
        QueryResult result = WorldDatabase.Query(sql);
        if (!result)
            return;
        do
        {
            Field* fields = result->Fetch();
            QuestGiverSpot spot;
            spot.map = fields[0].Get<uint32>();
            spot.questLevel = fields[1].Get<uint32>();
            spot.x = fields[2].Get<float>();
            spot.y = fields[3].Get<float>();
            spot.z = fields[4].Get<float>();
            spot.questId = fields[5].Get<uint32>();
            uint32 entry = fields[6].Get<uint32>();

            Quest const* quest = sObjectMgr->GetQuestTemplate(spot.questId);
            CreatureTemplate const* cInfo = sObjectMgr->GetCreatureTemplate(entry);
            FactionTemplateEntry const* faction = cInfo ? sFactionTemplateStore.LookupEntry(cInfo->faction) : nullptr;
            if (!quest || !faction)
                continue;
            spot.minLevel = quest->GetMinLevel();
            spot.allowableRaces = quest->GetAllowableRaces();
            spot.hostileMask = faction->hostileMask;
            spot.zoneId = ZoneOf(spot.map, spot.x, spot.y, spot.z);

            if (byQuest)
                (*byQuest)[spot.questId].push_back(spot);
            if (!ender)
                out.push_back(spot);
        } while (result->NextRow());
    };

    // QuestType (quest_template.Method): 0 auto-complete, 1 disabled, 2 normal. Every quest but the disabled ones.
    // Starters: the creature's entry is creature.id (creature_queststarter.id is the template entry).
    loadSpots("SELECT c.map, q.QuestLevel, c.position_x, c.position_y, c.position_z, cq.quest, c.id FROM creature c "
              "JOIN creature_queststarter cq ON cq.id = c.id "
              "JOIN quest_template q ON q.ID = cq.quest "
              "WHERE q.QuestType <> 1 AND q.SuggestedGroupNum < 2 AND q.QuestLevel > 0",
              false, _questGiverSpots, nullptr);
    // Enders, keyed by quest, for pass 0 (a completed quest is turned in at its ender).
    std::vector<QuestGiverSpot> unusedEnders;
    loadSpots("SELECT c.map, q.QuestLevel, c.position_x, c.position_y, c.position_z, cq.quest, c.id FROM creature c "
              "JOIN creature_questender cq ON cq.id = c.id "
              "JOIN quest_template q ON q.ID = cq.quest "
              "WHERE q.QuestType <> 1 AND q.SuggestedGroupNum < 2 AND q.QuestLevel > 0",
              true, unusedEnders, &_questEnderSpots);

    BuildZoneLevels();
    LoadDutySpots();   // same start-up pass; reads the spawn caches, not the database

    // Publish last: every reader checks _questGiverSpotsReady first.
    _questGiverSpotsReady.store(true);
    LOG_INFO("playerbots", "Companion bots: {} quest-giver spawns loaded, {} quests with ender spawns",
             _questGiverSpots.size(), _questEnderSpots.size());
}

void CompanionBotMgr::LoadDutySpots()
{
    // Start-up on the world thread, from the in-memory spawn and template caches (no SQL). Creature spawns with a
    // vendor, repair or trainer flag on the template (trainers must have a Trainer entry), and guild bank game objects.
    // Same maps as the zone table. Zone and team are stored; reachability is decided per duty on the map thread.
    constexpr uint32 NPC_VENDOR_REPAIR_OR_TRAINER = UNIT_NPC_FLAG_VENDOR | UNIT_NPC_FLAG_REPAIR |
                                                    UNIT_NPC_FLAG_TRAINER | UNIT_NPC_FLAG_TRAINER_CLASS |
                                                    UNIT_NPC_FLAG_TRAINER_PROFESSION | UNIT_NPC_FLAG_INNKEEPER |
                                                    UNIT_NPC_FLAG_BANKER;
    auto onCompanionMap = [](uint32 mapId)
    { return std::find(std::begin(COMPANION_MAPS), std::end(COMPANION_MAPS), mapId) != std::end(COMPANION_MAPS); };

    auto fillZone = [](DutySpot& spot, uint32 mapId)
    {
        spot.zoneId = ZoneOf(mapId, spot.x, spot.y, spot.z);
        AreaTableEntry const* area = spot.zoneId ? sAreaTableStore.LookupEntry(spot.zoneId) : nullptr;
        spot.zoneTeam = area ? area->team : 0;
    };

    for (auto const& [guid, data] : sObjectMgr->GetAllCreatureData())
    {
        if (!onCompanionMap(data.mapid))
            continue;
        CreatureTemplate const* cInfo = sObjectMgr->GetCreatureTemplate(data.id);
        if (!cInfo || !(cInfo->npcflag & NPC_VENDOR_REPAIR_OR_TRAINER))
            continue;

        DutySpot spot;
        spot.spawnId = guid;
        spot.key = guid;
        spot.entry = data.id;
        spot.x = data.posX;
        spot.y = data.posY;
        spot.z = data.posZ;
        FactionTemplateEntry const* faction = sFactionTemplateStore.LookupEntry(cInfo->faction);
        spot.hostileMask = faction ? faction->hostileMask : 0;
        fillZone(spot, data.mapid);

        std::vector<DutySpot>& vendors = _dutySpots[static_cast<size_t>(DutySpotKind::Vendor)][data.mapid];
        std::vector<DutySpot>& repairers = _dutySpots[static_cast<size_t>(DutySpotKind::Repair)][data.mapid];
        std::vector<DutySpot>& trainers = _dutySpots[static_cast<size_t>(DutySpotKind::Trainer)][data.mapid];
        if (cInfo->npcflag & UNIT_NPC_FLAG_VENDOR)
            vendors.push_back(spot);
        if (cInfo->npcflag & UNIT_NPC_FLAG_REPAIR)
            repairers.push_back(spot);
        constexpr uint32 TRAINER_FLAGS =
            UNIT_NPC_FLAG_TRAINER | UNIT_NPC_FLAG_TRAINER_CLASS | UNIT_NPC_FLAG_TRAINER_PROFESSION;
        if ((cInfo->npcflag & TRAINER_FLAGS) && sObjectMgr->GetTrainer(data.id))
            trainers.push_back(spot);
        if (cInfo->npcflag & UNIT_NPC_FLAG_INNKEEPER)
            _dutySpots[static_cast<size_t>(DutySpotKind::Innkeeper)][data.mapid].push_back(spot);
        if (cInfo->npcflag & UNIT_NPC_FLAG_BANKER)
            _dutySpots[static_cast<size_t>(DutySpotKind::Banker)][data.mapid].push_back(spot);
    }

    for (auto const& [guid, data] : sObjectMgr->GetAllGOData())
    {
        if (!onCompanionMap(data.mapid))
            continue;
        GameObjectTemplate const* gInfo = sObjectMgr->GetGameObjectTemplate(data.id);
        if (!gInfo || (gInfo->type != GAMEOBJECT_TYPE_GUILD_BANK && gInfo->type != GAMEOBJECT_TYPE_MAILBOX))
            continue;

        DutySpot spot;
        spot.spawnId = guid;
        spot.key = static_cast<uint64>(guid) | (uint64(1) << 63);
        spot.entry = data.id;
        spot.isGo = true;
        spot.x = data.posX;
        spot.y = data.posY;
        spot.z = data.posZ;
        fillZone(spot, data.mapid);
        if (gInfo->type == GAMEOBJECT_TYPE_GUILD_BANK)
        {
            _dutySpots[static_cast<size_t>(DutySpotKind::Bank)][data.mapid].push_back(spot);
            continue;
        }
        // A mailbox is as hostile as the townsfolk standing next to it. One with none nearby is unknown ground: no
        // team uses it.
        bool hasNeighbour = false;
        for (DutySpotKind kind :
             { DutySpotKind::Vendor, DutySpotKind::Repair, DutySpotKind::Trainer, DutySpotKind::Innkeeper })
            for (DutySpot const& npc : _dutySpots[static_cast<size_t>(kind)][data.mapid])
            {
                float const dx = npc.x - spot.x;
                float const dy = npc.y - spot.y;
                if (dx * dx + dy * dy <= 60.0f * 60.0f)
                {
                    spot.hostileMask |= npc.hostileMask;
                    hasNeighbour = true;
                }
            }
        if (!hasNeighbour)
            spot.hostileMask = 2u | 4u;
        _dutySpots[static_cast<size_t>(DutySpotKind::Mailbox)][data.mapid].push_back(spot);
    }

    size_t counts[7] = {0, 0, 0, 0, 0, 0, 0};
    for (size_t kind = 0; kind < _dutySpots.size(); ++kind)
        for (auto const& byMap : _dutySpots[kind])
            counts[kind] += byMap.second.size();
    LOG_INFO("playerbots",
             "[Companion] duty spawns: {} vendors, {} repairers, {} trainers, {} guild banks, {} innkeepers, {} mailboxes, {} bankers",
             counts[0], counts[1], counts[2], counts[3], counts[4], counts[5], counts[6]);
    _dutySpotsReady.store(true);
}

std::vector<CompanionBotMgr::DutySpot> const& CompanionBotMgr::DutySpots(uint32 mapId, DutySpotKind kind) const
{
    static std::vector<DutySpot> const none;
    if (!_dutySpotsReady.load())
        return none;
    auto const& byMap = _dutySpots[static_cast<size_t>(kind)];
    auto it = byMap.find(mapId);
    return it == byMap.end() ? none : it->second;
}

std::vector<CompanionBotMgr::QuestGiverSpot> const& CompanionBotMgr::QuestGiverSpots() const
{
    static std::vector<QuestGiverSpot> const none;
    return _questGiverSpotsReady.load() ? _questGiverSpots : none;
}

size_t CompanionBotMgr::QuestEnderSpotCount() const
{
    if (!_questGiverSpotsReady.load())
        return 0;
    size_t count = 0;
    for (auto const& entry : _questEnderSpots)
        count += entry.second.size();
    return count;
}

bool CompanionBotMgr::ZoneLevelRange(uint32 zoneId, uint32& lo, uint32& hi) const
{
    auto it = _zoneLevels.find(zoneId);
    if (!zoneId || it == _zoneLevels.end())
        return false;
    lo = it->second.lo;
    hi = it->second.hi;
    return true;
}

bool CompanionBotMgr::ZoneFitsLevel(uint32 zoneId, uint32 level) const
{
    auto it = _zoneLevels.find(zoneId);
    if (!zoneId || it == _zoneLevels.end())
        return true;
    int32 lvl = static_cast<int32>(level);
    return lvl >= static_cast<int32>(it->second.lo) - 3 && lvl <= static_cast<int32>(it->second.hi) + 2;
}

uint32 CompanionBotMgr::CachedZoneAt(uint32 mapId, float x, float y) const
{
    if (!_questGiverSpotsReady.load() || !std::isfinite(x) || !std::isfinite(y))
        return 0;
    int32 const cx = CoarseCoord(x);
    int32 const cy = CoarseCoord(y);
    auto it = _coarseZoneGrid.find(CoarseZoneKey(mapId, cx, cy));
    if (it != _coarseZoneGrid.end())
        return it->second;
    // Search concentric rings up to radius 2, picking the nearest cell by Euclidean distance (avoids directional bias).
    for (int32 radius = 1; radius <= 2; ++radius)
    {
        uint32 bestZone = 0;
        int32 bestDistSq = std::numeric_limits<int32>::max();
        for (int32 dx = -radius; dx <= radius; ++dx)
        {
            for (int32 dy = -radius; dy <= radius; ++dy)
            {
                if (std::max(std::abs(dx), std::abs(dy)) != radius)
                    continue;
                auto nit = _coarseZoneGrid.find(CoarseZoneKey(mapId, cx + dx, cy + dy));
                if (nit != _coarseZoneGrid.end())
                {
                    int32 const d2 = dx * dx + dy * dy;
                    if (d2 < bestDistSq)
                    {
                        bestDistSq = d2;
                        bestZone = nit->second;
                    }
                }
            }
        }
        if (bestZone)
            return bestZone;
    }
    return 0;
}

uint32 CompanionBotMgr::DangerLevelGap() const
{
    return CompanionDanger::EffectiveDangerGap(sPlayerbotAIConfig.companionDangerLevelGap);
}

bool CompanionBotMgr::IsZoneTooDangerous(Player const* bot, uint32 zoneId, bool failClosedOnUnknown) const
{
    if (!bot || !sPlayerbotAIConfig.companionZoneAvoidEnabled || !_questGiverSpotsReady.load())
        return false;
    CompanionDanger::ZoneLevelInfo info;
    if (zoneId)
    {
        auto it = _zoneLevels.find(zoneId);
        if (it != _zoneLevels.end())
        {
            info.hasHostileRange = true;
            info.lo = it->second.lo;
            info.hi = it->second.hi;
        }
    }
    return CompanionDanger::IsZoneTooDangerous(bot->GetLevel(), zoneId, info, DangerLevelGap(), failClosedOnUnknown);
}

bool CompanionBotMgr::IsPointTooDangerous(Player const* bot, uint32 mapId, float x, float y, float z,
                                          bool failClosedOnUnknown) const
{
    if (!bot || !bot->IsInWorld() || !sPlayerbotAIConfig.companionZoneAvoidEnabled || !_questGiverSpotsReady.load())
        return false;
    uint32 zone = CachedZoneAt(mapId, x, y);
    if (!zone && bot->GetMapId() == mapId)
    {
        if (Map* map = bot->FindMap(); map && map->IsGridLoaded(x, y))
            zone = map->GetZoneId(PHASEMASK_NORMAL, x, y, z);
    }
    return IsZoneTooDangerous(bot, zone, failClosedOnUnknown);
}

bool CompanionBotMgr::IsSegmentTooDangerous(Player const* bot, uint32 mapId, float fromX, float fromY, float toX,
                                            float toY, bool failClosedOnUnknown, bool includeStart,
                                            uint32 originZone) const
{
    if (!bot || !sPlayerbotAIConfig.companionZoneAvoidEnabled || !_questGiverSpotsReady.load())
        return false;
    CompanionDanger::WalkSegment const seg{mapId, fromX, fromY, toX, toY, !includeStart};
    return CompanionDanger::IsWalkSegmentTooDangerous(
        seg, bot->GetLevel(), DangerLevelGap(),
        [this](uint32 m, float px, float py) { return CachedZoneAt(m, px, py); },
        [this](uint32 z)
        {
            CompanionDanger::ZoneLevelInfo info;
            auto it = _zoneLevels.find(z);
            if (it != _zoneLevels.end())
            {
                info.hasHostileRange = true;
                info.lo = it->second.lo;
                info.hi = it->second.hi;
            }
            return info;
        },
        failClosedOnUnknown, includeStart, originZone);
}

bool CompanionBotMgr::IsPathTooDangerous(Player const* bot, uint32 mapId, float x, float y, float z,
                                         bool failClosedOnUnknown) const
{
    (void)z;
    if (!bot || !bot->IsInWorld() || !bot->FindMap() || bot->GetMapId() != mapId ||
        !sPlayerbotAIConfig.companionZoneAvoidEnabled || !_questGiverSpotsReady.load())
        return false;
    uint32 const curZone = bot->GetZoneId() ? bot->GetZoneId() : CachedZoneAt(mapId, bot->GetPositionX(), bot->GetPositionY());
    return IsSegmentTooDangerous(bot, mapId, bot->GetPositionX(), bot->GetPositionY(), x, y, failClosedOnUnknown,
                                 /*includeStart=*/false, /*originZone=*/curZone);
}

bool CompanionBotMgr::IsProtectedGuildMember(Player const* bot) const
{
    if (!bot)
        return false;
    if (IsCompanion(bot))
        return true;
    if (!sPlayerbotAIConfig.guildRosterProtectInventory)
        return false;
    uint32 const gid = bot->GetGuildId();
    if (!gid)
        return false;
    uint32 ownerGid = _ownerGuildId.load();
    if (!ownerGid)
    {
        if (Player* owner = FindOwnerOnline())
        {
            ownerGid = owner->GetGuildId();
            if (ownerGid)
                const_cast<CompanionBotMgr*>(this)->_ownerGuildId.store(ownerGid);
        }
    }
    return ownerGid != 0 && gid == ownerGid;
}

uint32 CompanionBotMgr::DestZone(Player const* bot, WorldLocation const& dest) const
{
    if (!bot)
        return 0;
    if (dest.GetMapId() == bot->GetMapId())
    {
        // Same map: the bot's own map is owned by this map thread, so it is read directly.
        if (!bot->IsInWorld())
            return 0;
        return bot->GetMap()->GetZoneId(PHASEMASK_NORMAL, dest.GetPositionX(), dest.GetPositionY(),
                                        dest.GetPositionZ());
    }
    // Another map: the zone stored with the quest-giver spot at this exact position (no terrain load on a map thread).
    for (QuestGiverSpot const& spot : _questGiverSpots)
    {
        if (spot.map == dest.GetMapId() && spot.x == dest.GetPositionX() && spot.y == dest.GetPositionY() &&
            spot.z == dest.GetPositionZ())
            return spot.zoneId;
    }
    return 0;
}

bool CompanionBotMgr::PickQuestGiverSpot(Player const* bot, WorldLocation& out) const
{
    if (!bot || !_questGiverSpotsReady.load())
        return false;

    int32 level = static_cast<int32>(bot->GetLevel());
    int32 hi = level + 3;   // NewRpgBaseAction::IsQuestCapableDoing: above this the bot will not take it
    int32 lo = level - 4;   // Quests.LowLevelHideDiff default: below this the quest is hidden from the bot
    int32 loWide = level - 6;
    uint32 botMap = bot->GetMapId();
    uint32 raceMask = bot->getRaceMask();
    uint32 hostileBit = bot->GetTeamId() == TEAM_HORDE ? 4u : 2u;

    // A spot the bot may walk to: zone fits, quest MinLevel and races fit, giver not hostile to the bot's team.
    auto usable = [&](QuestGiverSpot const& spot) -> bool
    {
        if (!ZoneFitsLevel(spot.zoneId, bot->GetLevel()))
            return false;
        if (static_cast<int32>(spot.minLevel) > level)
            return false;
        if (spot.allowableRaces && !(spot.allowableRaces & raceMask))
            return false;
        return !(spot.hostileMask & hostileBit);
    };

    // Nearest spot that passes the level window and the distance rule, on the given map.
    // Map -1 means any map other than botMap; the distance is then only used to order candidates.
    auto nearest = [&](int32 levelLo, float minDist, bool otherMapsOnly) -> QuestGiverSpot const*
    {
        QuestGiverSpot const* found = nullptr;
        float bestDist = 0.0f;
        for (QuestGiverSpot const& spot : _questGiverSpots)
        {
            if (otherMapsOnly ? spot.map == botMap : spot.map != botMap)
                continue;
            if (static_cast<int32>(spot.questLevel) < levelLo || static_cast<int32>(spot.questLevel) > hi)
                continue;
            float dx = spot.x - bot->GetPositionX();
            float dy = spot.y - bot->GetPositionY();
            float dist = std::sqrt(dx * dx + dy * dy);
            if (!otherMapsOnly && dist < minDist)   // already in range: the normal quest search handles these
                continue;
            if (!usable(spot))
                continue;
            if (!found || dist < bestDist)
            {
                found = &spot;
                bestDist = dist;
            }
        }
        return found;
    };

    int pass = 0;
    QuestGiverSpot const* best = nullptr;

    // Pass 0: a completed quest whose ender is on this map and in a zone that fits. Nearest ender wins.
    for (uint16 slot = 0; slot < MAX_QUEST_LOG_SIZE && !best; ++slot)
    {
        uint32 questId = bot->GetQuestSlotQuestId(slot);
        if (!questId || bot->GetQuestStatus(questId) != QUEST_STATUS_COMPLETE)
            continue;
        auto it = _questEnderSpots.find(questId);
        if (it == _questEnderSpots.end())
            continue;
        float bestDist = 0.0f;
        for (QuestGiverSpot const& spot : it->second)
        {
            if (spot.map != botMap || !ZoneFitsLevel(spot.zoneId, bot->GetLevel()))
                continue;
            float dist = bot->GetDistance(spot.x, spot.y, spot.z);
            if (!best || dist < bestDist)
            {
                best = &spot;
                bestDist = dist;
            }
        }
    }
    if (best)
        pass = 0;

    // Pass 1: same map, normal window, at least 150 yards away (walk).
    if (!best)
    {
        best = nearest(lo, 150.0f, false);
        pass = 1;
    }
    // Pass 2 (widened): same map, wider low end of the window, any distance (walk).
    if (!best)
    {
        best = nearest(loWide, 0.0f, false);
        pass = 2;
    }
    // Pass 3 (travel fallback): another map, normal window (location-only teleport in MoveFarTo).
    if (!best)
    {
        best = nearest(lo, 0.0f, true);
        pass = 3;
    }
    if (!best)
        return false;

    out = WorldLocation(best->map, best->x, best->y, best->z, 0.0f);

    // Log when the choice changes for this bot, not on every tick.
    std::ostringstream line;
    line << "pass " << pass << " -> map " << best->map << " zone " << best->zoneId << " (" << std::fixed
         << std::setprecision(0) << best->x << "," << best->y << ") quest level " << best->questLevel;
    {
        std::lock_guard<std::mutex> lock(_spotLogMutex);
        uint32 low = bot->GetGUID().GetCounter();
        auto it = _lastSpotChoice.find(low);
        if (it == _lastSpotChoice.end() || it->second != line.str())
        {
            _lastSpotChoice[low] = line.str();
            LOG_INFO("playerbots", "[Companion] {} quest spot {}", bot->GetName(), line.str());
        }
    }
    return true;
}

bool CompanionBotMgr::ShouldLogTeleportSkip(uint32 lowGuid, uint32 nowSec)
{
    std::lock_guard<std::mutex> lock(_questEventMutex);
    auto it = _lastTeleportSkipLog.find(lowGuid);
    if (it != _lastTeleportSkipLog.end() && nowSec - it->second < 600)
        return false;
    _lastTeleportSkipLog[lowGuid] = nowSec;
    return true;
}

bool CompanionBotMgr::ShouldLogXpBlock(uint32 lowGuid, uint32 nowSec)
{
    auto it = _lastXpBlockLog.find(lowGuid);
    if (it != _lastXpBlockLog.end() && nowSec - it->second < 600)
        return false;
    _lastXpBlockLog[lowGuid] = nowSec;
    return true;
}

bool CompanionBotMgr::ShouldLogTeleport(uint32 lowGuid, uint32 nowSec)
{
    std::lock_guard<std::mutex> lock(_questEventMutex);
    auto it = _lastTeleportLog.find(lowGuid);
    if (it != _lastTeleportLog.end() && nowSec - it->second < 600)
        return false;
    _lastTeleportLog[lowGuid] = nowSec;
    return true;
}

void CompanionBotMgr::NoteQuestAccept(uint32 lowGuid, uint32 questId, uint32 nowSec)
{
    std::lock_guard<std::mutex> lock(_questEventMutex);
    _lastAccept[lowGuid] = QuestEvent{questId, nowSec};
}

void CompanionBotMgr::NoteQuestTurnIn(uint32 lowGuid, uint32 questId, uint32 nowSec)
{
    std::lock_guard<std::mutex> lock(_questEventMutex);
    _lastTurnIn[lowGuid] = QuestEvent{questId, nowSec};
}

CompanionBotMgr::QuestEvent CompanionBotMgr::LastQuestAccept(uint32 lowGuid) const
{
    std::lock_guard<std::mutex> lock(_questEventMutex);
    auto it = _lastAccept.find(lowGuid);
    return it == _lastAccept.end() ? QuestEvent{} : it->second;
}

CompanionBotMgr::QuestEvent CompanionBotMgr::LastQuestTurnIn(uint32 lowGuid) const
{
    std::lock_guard<std::mutex> lock(_questEventMutex);
    auto it = _lastTurnIn.find(lowGuid);
    return it == _lastTurnIn.end() ? QuestEvent{} : it->second;
}

void CompanionBotMgr::Update(uint32 elapsed)
{
    if (!_configLoaded.load())
    {
        LoadConfig();
        return;
    }
    if (_names.empty())
        return;
    CompanionBrain::Update(elapsed);
    CompanionDuty::UpdateWorld(elapsed);
    CompanionQuest::UpdateWorld(elapsed);
    CompanionLife::UpdateWorld(elapsed);   // quest project tables (after the quest-giver spots are loaded)
    CompanionTransport::UpdateWorld(elapsed);   // dock / tram / portal tables once, boat schedule samples
    CompanionTelemetry::Update(elapsed);   // Crucible: no-op unless a scenario attempt is active
    if (!_classQuestsLoaded)
        LoadClassQuests();
    if (!_questGiverSpotsLoaded)
        LoadQuestGiverSpots();

    _loginTimer += elapsed;
    _levelTimer += elapsed;
    _scheduleTimer += elapsed;
    _spellTimer += elapsed;

    if (!_schedulesLoaded || _scheduleTimer >= SCHEDULE_REFRESH_MS)
    {
        _scheduleTimer = 0;
        ReloadSchedules();
    }

    // Log in companions once the random-bot start-up has begun (and log out companions whose play shift ended).
    if (GameTime::GetUptime().count() >= 60 && _loginTimer >= LOGIN_RETRY_MS)
    {
        _loginTimer = 0;
        LoginMissingCompanions();
    }

    // Every refresh interval (full sweep), or every 5 s for ONLY owners due for retry/early probe (with per-owner backoff).
    if (_levelTimer >= OWNER_LEVEL_REFRESH_MS)
    {
        _levelTimer = 0;
        RefreshOwnerLevel(/*forceAll=*/true);
    }
    else if (_levelTimer >= 5000 && AnyOwnerDueForRefresh())
    {
        _levelTimer = 0;
        RefreshOwnerLevel(/*forceAll=*/false);
    }

    if (_spellTimer >= SPELL_PASS_MS)
    {
        _spellTimer = 0;
        SyncLevelSpells();
    }

    // Diagnostic (#308 N2): every 10 minutes log world counts + companion container sizes (no behavior change).
    static uint32 sMemStatsTimer = 0;
    sMemStatsTimer += elapsed;
    if (sMemStatsTimer >= CompanionMemStatsLogic::MEM_STATS_INTERVAL_MS)
    {
        sMemStatsTimer = 0;
        LogMemoryStats();
    }

    // Lightweight 3-second atomic live-position snapshot for Azeroth Watch & Hearthcore bridge
    // (zero DB queries, <0.05 ms). Exports authoritative per-companion XP cap state for #23/#24/#31.
    static uint32 sLivePosTimer = 0;
    sLivePosTimer += elapsed;
    if (sLivePosTimer >= 3000)
    {
        sLivePosTimer = 0;
        std::string const logDir = sConfigMgr->GetOption<std::string>("LogsDir", "");
        if (!logDir.empty())
        {
            std::string const tmpPath = logDir + "/live_positions.json.tmp";
            std::string const outPath = logDir + "/live_positions.json";
            if (FILE* fp = std::fopen(tmpPath.c_str(), "w"))
            {
                std::string const wkEv = CompanionOwnerXpCap::EscapeJsonString(CompanionLife::ActiveWeeklyEventLabel());
                std::fprintf(fp, "{\"t\":%u,\"weekly_event\":\"%s\",\"units\":[",
                             static_cast<uint32>(GameTime::GetGameTime().count()), wkEv.c_str());
                bool first = true;
                HashMapHolder<Player>::MapType const& players = ObjectAccessor::GetPlayers();
                for (auto const& kv : players)
                {
                    Player* p = kv.second;
                    if (!p || !p->IsInWorld())
                        continue;
                    if (!first)
                        std::fputc(',', fp);
                    first = false;
                    if (IsCompanion(p))
                    {
                        CompanionOwnerXpCap::BotXpCapResolution const capRes = ResolveXpCapFor(p);
                        bool const isDead = !p->IsAlive();
                        bool const inCombat = p->IsInCombat();
                        uint32 const grpId = p->GetGroup() ? p->GetGroup()->GetGUID().GetCounter() : 0u;
                        bool const inLfg = (sLFGMgr->GetState(p->GetGUID()) != lfg::LFG_STATE_NONE);
                        uint32 const specTab = static_cast<uint32>(AiFactory::GetPlayerSpecTab(p));
                        uint32 roleMask = 0;
                        if (PlayerbotAI::IsTank(p))
                            roleMask |= lfg::PLAYER_ROLE_TANK;
                        if (PlayerbotAI::IsHeal(p))
                            roleMask |= lfg::PLAYER_ROLE_HEALER;
                        if (roleMask == 0)
                            roleMask = lfg::PLAYER_ROLE_DAMAGE;
                        bool const hasDeserter = p->HasAura(lfg::LFG_SPELL_DUNGEON_DESERTER);
                        bool const hasLfgCd = p->HasAura(lfg::LFG_SPELL_DUNGEON_COOLDOWN);
                        bool const lfgEligible = !hasDeserter && !hasLfgCd;
                        char const* lockReason = hasDeserter ? "deserter" : (hasLfgCd ? "cooldown" : "");
                        std::fprintf(
                            fp,
                            "{\"g\":%u,\"m\":%u,\"z\":%u,\"x\":%.1f,\"y\":%.1f,\"pz\":%.1f,\"i\":%u,\"hp\":%u,"
                            "\"d\":%s,\"combat\":%s,\"grp\":%u,\"lfg\":%s,\"spec_tab\":%u,\"roles\":%u,"
                            "\"lfg_eligible\":%s,\"lfg_lock_reason\":\"%s\","
                            "\"xp_eligible\":%s,\"xp_cap_level\":%u,\"xp_cap_state\":\"%s\","
                            "\"xp_fail_closed\":%s,\"xp_owner_override\":%s",
                            p->GetGUID().GetCounter(), p->GetMapId(), p->GetZoneId(),
                            p->GetPositionX(), p->GetPositionY(), p->GetPositionZ(), p->GetInstanceId(),
                            isDead ? 0u : p->GetHealth(),
                            isDead ? "true" : "false",
                            inCombat ? "true" : "false",
                            grpId,
                            inLfg ? "true" : "false",
                            specTab,
                            roleMask,
                            lfgEligible ? "true" : "false",
                            lockReason,
                            capRes.xpCapped ? "false" : "true",
                            capRes.capLevel,
                            CompanionOwnerXpCap::ResolutionStateName(capRes.state),
                            capRes.failClosed ? "true" : "false",
                            capRes.assignment == CompanionOwnerXpCap::OwnerAssignmentKind::AssignedOverride ? "true" : "false");
                        if (!capRes.ownerName.empty())
                        {
                            std::string const escapedOwner = CompanionOwnerXpCap::EscapeJsonString(capRes.ownerName);
                            std::fprintf(fp, ",\"owner_name\":\"%s\"", escapedOwner.c_str());
                        }
                        std::fputc('}', fp);
                    }
                    else
                    {
                        std::fprintf(fp, "{\"g\":%u,\"m\":%u,\"z\":%u,\"x\":%.1f,\"y\":%.1f,\"hp\":%u}",
                                     p->GetGUID().GetCounter(), p->GetMapId(), p->GetZoneId(),
                                     p->GetPositionX(), p->GetPositionY(), p->IsAlive() ? p->GetHealth() : 0u);
                    }
                }
                std::fputs("]}\n", fp);
                std::fclose(fp);
                std::rename(tmpPath.c_str(), outPath.c_str());
            }
        }
    }
}

void CompanionBotMgr::ReloadSchedules()
{
    _schedulesLoaded = true;
    QueryResult probe = CharacterDatabase.Query(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() "
        "AND table_name = 'companion_schedule'");
    if (!probe || probe->Fetch()[0].Get<uint64>() == 0)
    {
        if (!_scheduleMissingLogged)
        {
            _scheduleMissingLogged = true;
            LOG_WARN("playerbots", "Companion schedules: table companion_schedule is missing (all companions always online)");
        }
        std::lock_guard<std::mutex> lock(_stateMutex);
        _schedules.clear();
        return;
    }

    std::unordered_map<std::string, ScheduleEntry> rows;
    if (QueryResult res = CharacterDatabase.Query(
            "SELECT `name`, `shift_group`, `start_hour`, `end_hour`, `days_mask`, `always_online` FROM `companion_schedule`"))
    {
        do
        {
            Field* f = res->Fetch();
            ScheduleEntry e;
            std::string const nm = Lower(f[0].Get<std::string>());
            e.shiftGroup = f[1].Get<std::string>();
            e.startHour = f[2].Get<uint8>();
            e.endHour = f[3].Get<uint8>();
            e.daysMask = f[4].Get<uint8>();
            e.alwaysOnline = f[5].Get<uint8>() != 0;
            rows[nm] = std::move(e);
        } while (res->NextRow());
    }

    std::lock_guard<std::mutex> lock(_stateMutex);
    _schedules.swap(rows);
}

bool CompanionBotMgr::IsScheduledOnline(std::string const& name, Player const* bot) const
{
    if (!sPlayerbotAIConfig.companionScheduleEnabled)
        return true;
    if (bot && IsGroupedWithOwner(bot))
        return true;

    ScheduleEntry entry;
    bool found = false;
    {
        std::lock_guard<std::mutex> lock(_stateMutex);
        auto it = _schedules.find(Lower(name));
        if (it != _schedules.end())
        {
            entry = it->second;
            found = true;
        }
    }
    if (!found || entry.alwaysOnline)
        return true;

    std::time_t const now = std::time(nullptr);
    std::tm localTm{};
    localtime_r(&now, &localTm);
    // daysMask names the day a shift starts; CompanionScheduleLogic.h holds the rule and its tests.
    return CompanionSchedule::IsOnShift(entry.startHour, entry.endHour, entry.daysMask, localTm.tm_wday,
                                        localTm.tm_hour);
}

std::string CompanionBotMgr::ScheduleSummary() const
{
    uint32 online = 0, scheduled = 0, total = static_cast<uint32>(_displayNames.size());
    for (std::string const& name : _displayNames)
    {
        ObjectGuid const guid = sCharacterCache->GetCharacterGuidByName(name);
        Player* p = guid ? ObjectAccessor::FindConnectedPlayer(guid) : nullptr;
        if (p)
            ++online;
        if (IsScheduledOnline(name, p))
            ++scheduled;
    }
    std::ostringstream oss;
    oss << "Companion schedules: enabled=" << (sPlayerbotAIConfig.companionScheduleEnabled ? 1 : 0)
        << " total=" << total << " scheduled_now=" << scheduled << " online_now=" << online;
    return oss.str();
}

void CompanionBotMgr::LoginMissingCompanions()
{
    // Issue #12: Stagger companion logins when coop mode is enabled (or explicitly configured),
    // leaving non-coop startup speed untouched (0 = unlimited when coop is OFF).
    // NEVER log out a companion in combat, inside an instance, with an owner, or in an active coop group!
    uint32 const cfgMaxLogins = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.MaxLoginsPerPass", 0, false);
    uint32 const maxLoginsPerPass = cfgMaxLogins > 0 ? cfgMaxLogins : (CompanionBrain::CoopEnabled() ? 2u : 0u);
    uint32 loginsThisPass = 0;

    for (std::string const& name : _displayNames)
    {
        ObjectGuid guid = sCharacterCache->GetCharacterGuidByName(name);
        if (!guid)
        {
            LOG_WARN("playerbots", "Companion bot '{}' does not exist", name);
            continue;
        }
        Player* connected = ObjectAccessor::FindConnectedPlayer(guid);
        bool const wantOnline = IsScheduledOnline(name, connected);
        if (!wantOnline)
        {
            if (connected && !IsGroupedWithOwner(connected) && !IsInAuthorizedCoopGroup(connected) &&
                !connected->IsInCombat() && (!connected->GetMap() || !connected->GetMap()->Instanceable()))
            {
                LOG_INFO("playerbots", "[Companion] {}: schedule shift ended, logging out", name);
                sRandomPlayerbotMgr.LogoutPlayerBot(guid);
            }
            continue;
        }
        if (connected)
            continue;
        if (maxLoginsPerPass > 0 && loginsThisPass >= maxLoginsPerPass)
            continue;
        // Master account 0 means "no master": the bot is logged in as a standalone bot and is not in the random list.
        sRandomPlayerbotMgr.AddPlayerBot(guid, 0);
        ++loginsThisPass;
        LOG_INFO("playerbots", "Companion bot '{}' login requested", name);
    }
}

CompanionOwnerXpCap::OwnerXpCapConfig CompanionBotMgr::CurrentXpCapConfig() const
{
    CompanionOwnerXpCap::OwnerXpCapConfig cfg;
    cfg.levelLead = _xpLevelLead.load();
    cfg.expansionMaxLevel = _xpExpansionCap.load();
    cfg.waitForOwnerLevel = _xpWaitForOwner.load();
    cfg.staleAfterSec = _xpStaleSeconds.load();
    cfg.maxConsecutiveFailures = _xpMaxFailures.load();
    cfg.normalRefreshSec = OWNER_LEVEL_REFRESH_MS / 1000u;
    return cfg;
}

void CompanionBotMgr::LoadLabHoldConfig()
{
    std::unordered_set<std::string> groups;
    std::string const raw = sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.LabHold.ShiftGroups", "", false);
    size_t at = 0;
    while (at <= raw.size())
    {
        size_t const comma = raw.find(',', at);
        std::string const item = Lower(Trim(raw.substr(at, comma == std::string::npos ? std::string::npos : comma - at)));
        if (!item.empty())
            groups.insert(item);
        if (comma == std::string::npos)
            break;
        at = comma + 1;
    }
    std::lock_guard<std::mutex> lock(_stateMutex);
    if (groups != _labHoldGroups)
        LOG_INFO("playerbots", "Companion lab hold: {} shift group(s) held while ungrouped ('{}')", groups.size(), raw);
    _labHoldGroups.swap(groups);
}

bool CompanionBotMgr::IsLabHeld(std::string const& name) const
{
    std::lock_guard<std::mutex> lock(_stateMutex);
    if (_labHoldGroups.empty())
        return false;
    auto it = _schedules.find(Lower(name));
    return it != _schedules.end() && _labHoldGroups.count(Lower(it->second.shiftGroup)) > 0;
}

void CompanionBotMgr::RefreshOwnerLevel(bool forceAll)
{
    LoadLabHoldConfig();  // re-read with the other live options so `.reload config` applies it
    // Re-read config options silently (showLogs=false prevents missing-property log spam) so `.reload config`
    // and owner reassignments take effect without restarting worldserver (Issue #31).
    std::string const primaryName = Trim(sConfigMgr->GetOption<std::string>("AiPlayerbot.CompanionOwner", _ownerName, false));
    _ownerConfigured.store(!primaryName.empty());
    _xpWaitForOwner.store(sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.XpCap.WaitForOwnerLevel", true, false));
    uint32 const liveLead = sConfigMgr->GetOption<uint32>("AiPlayerbot.CompanionLevelLead", sPlayerbotAIConfig.companionLevelLead, false);
    _xpLevelLead.store(liveLead);
    _xpExpansionCap.store(sWorld ? sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL) : 80u);
    uint32 const rawStale = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.XpCap.StaleSeconds", 300, false);
    _xpStaleSeconds.store(CompanionOwnerXpCap::ClampStaleSeconds(rawStale, OWNER_LEVEL_REFRESH_MS / 1000u));
    _xpMaxFailures.store(std::max<uint32>(1u, sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.XpCap.MaxConsecutiveFailures", 2, false)));
    _heirloomReevalLevel.store(sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.HeirloomReevalLevel", 60, false));
    _heirloomAllowUpgrade.store(sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.HeirloomAllowUpgrade", false, false));
    _heirloomUpgradeMarginPct.store(sConfigMgr->GetOption<float>("AiPlayerbot.Companion.HeirloomUpgradeMarginPct", 15.0f, false));
    _idleUnstuckSeconds.store(
        std::max<uint32>(180u, sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.IdleUnstuck.Seconds", 900, false)));

    std::unordered_map<std::string, std::string> botOwnerOverrides;
    for (std::string const& display : _displayNames)
    {
        std::string customOwner = Trim(sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.Owner." + display, "", false));
        if (!customOwner.empty())
            botOwnerOverrides[Lower(display)] = customOwner;
    }

    uint32 const probeStartSec = static_cast<uint32>(GameTime::GetUptime().count());
    CompanionOwnerXpCap::OwnerXpCapConfig const cfg = CurrentXpCapConfig();

    std::vector<std::string> ownerNames;
    bool primaryOwnerChanged = false;
    {
        std::lock_guard<std::mutex> lock(_stateMutex);
        std::string const prevPrimaryKey = Lower(_ownerRegistry.PrimaryOwnerName());
        primaryOwnerChanged = (prevPrimaryKey != Lower(primaryName));
        _ownerRegistry.Configure(primaryName, botOwnerOverrides);
        ownerNames = _ownerRegistry.OwnersDueForProbe(probeStartSec, cfg, forceAll || primaryOwnerChanged);
    }

    struct OwnerProbeOutcome
    {
        std::string ownerName;
        uint32 resolvedLow = 0;
        uint32 level = 0;
        uint32 guildId = 0;
        char const* source = "unresolved";
        bool unresolved = false;
        bool transientDbError = false;
    };

    std::vector<OwnerProbeOutcome> outcomes;
    outcomes.reserve(ownerNames.size());

    // Perform all CharacterCache, ObjectAccessor, and CharacterDatabase lookups WITHOUT holding _stateMutex.
    for (std::string const& ownerName : ownerNames)
    {
        OwnerProbeOutcome out;
        out.ownerName = ownerName;
        ObjectGuid const ownerGuid = sCharacterCache->GetCharacterGuidByName(ownerName);
        if (!ownerGuid)
        {
            out.unresolved = true;
            outcomes.push_back(std::move(out));
            continue;
        }

        uint32 const low = ownerGuid.GetCounter();
        out.resolvedLow = low;
        out.guildId = sCharacterCache->GetCharacterGuildIdByGuid(ownerGuid);

        if (Player* online = ObjectAccessor::FindConnectedPlayer(ownerGuid))
        {
            if (Lower(online->GetName()) == Lower(ownerName))
            {
                out.level = online->GetLevel();
                out.source = "online";
                outcomes.push_back(std::move(out));
                continue;
            }
            // Character renamed while online before cache caught up -> fail closed immediately.
            out.resolvedLow = 0;
            out.unresolved = true;
            out.source = "renamed";
            outcomes.push_back(std::move(out));
            continue;
        }

        // Verify name AND deleteDate IS NULL (guards against CharDelete.Method=1 soft-delete & cache-lag rename).
        QueryResult result = CharacterDatabase.Query(
            "SELECT level, name, deleteDate FROM characters WHERE guid = {}", low);
        if (result)
        {
            Field* fields = result->Fetch();
            uint32 const dbLevel = fields[0].Get<uint32>();
            std::string const dbName = fields[1].Get<std::string>();
            bool const softDeleted = !fields[2].IsNull();
            if (softDeleted || Lower(dbName) != Lower(ownerName))
            {
                out.resolvedLow = 0;
                out.unresolved = true;
                out.source = softDeleted ? "soft_deleted" : "renamed_db";
            }
            else
            {
                out.level = dbLevel;
                out.source = "db";
            }
        }
        else
        {
            // Distinguish a deleted character row (DB healthy, 0 rows -> immediate UnresolvedAssignment)
            // from a transient DB outage (SELECT 1 also fails -> RecordLevelRead failure / StaleLevel).
            // Note: if a transient single-query error happens right before SELECT 1 succeeds, this fails
            // closed safely and recovers automatically on the next backoff retry.
            QueryResult dbHealth = CharacterDatabase.Query("SELECT 1");
            if (dbHealth)
            {
                out.resolvedLow = 0;
                out.unresolved = true;
                out.source = "deleted";
            }
            else
            {
                out.level = 0;
                out.source = "db_error";
                out.transientDbError = true;
            }
        }
        outcomes.push_back(std::move(out));
    }

    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
    std::string const lowerPrimary = Lower(primaryName);
    uint32 primaryLow = 0;
    uint32 primaryGuildId = 0;
    bool primaryProbed = false;
    bool primaryDefinitiveUnresolved = false;
    bool primaryTransientDbError = false;
    uint32 primaryFreshLevel = 0;

    struct TransitionLog
    {
        std::string ownerName;
        CompanionOwnerXpCap::OwnerResolutionState prevState;
        CompanionOwnerXpCap::OwnerResolutionState nextState;
        uint32 level;
        char const* source;
    };
    std::vector<TransitionLog> logs;

    {
        std::lock_guard<std::mutex> lock(_stateMutex);
        for (OwnerProbeOutcome const& out : outcomes)
        {
            std::string const key = Lower(out.ownerName);
            if (key == lowerPrimary)
                primaryProbed = true;
            if (out.unresolved || out.resolvedLow == 0)
            {
                _ownerRegistry.RecordGuidResolution(out.ownerName, 0, nowSec, cfg.normalRefreshSec);
                if (key == lowerPrimary)
                    primaryDefinitiveUnresolved = true;
            }
            else
            {
                _ownerRegistry.RecordGuidResolution(out.ownerName, out.resolvedLow, nowSec, cfg.normalRefreshSec);
                _ownerRegistry.RecordLevelRead(out.ownerName, out.resolvedLow, out.level, nowSec, cfg.normalRefreshSec);
                if (key == lowerPrimary)
                {
                    primaryGuildId = out.guildId;
                    primaryTransientDbError = out.transientDbError;
                }
            }

            CompanionOwnerXpCap::OwnerResolutionState const nextState =
                _ownerRegistry.OwnerStateForName(out.ownerName, nowSec, cfg);

            auto it = _lastLoggedOwnerState.find(key);
            if (it == _lastLoggedOwnerState.end() || it->second != nextState)
            {
                CompanionOwnerXpCap::OwnerResolutionState const prev =
                    (it == _lastLoggedOwnerState.end())
                        ? CompanionOwnerXpCap::OwnerResolutionState::Unconfigured
                        : it->second;
                _lastLoggedOwnerState[key] = nextState;
                logs.push_back(TransitionLog{out.ownerName, prev, nextState, out.level, out.source});
            }
        }

        primaryLow = _ownerRegistry.PrimaryOwnerLow();
        primaryFreshLevel = _ownerRegistry.PrimaryOwnerLevel(nowSec, cfg);
    }

    _ownerLow.store(primaryLow);
    _ownerLevel.store(primaryFreshLevel);
    // Update _ownerGuildId accurately: clear on config empty/change or definitive delete/rename;
    // update to exact guildId (including 0 if owner left guild) on healthy resolve; preserve only on transient db_error.
    if (primaryName.empty() || primaryOwnerChanged || primaryDefinitiveUnresolved)
        _ownerGuildId.store(0);
    else if (primaryProbed && !primaryTransientDbError && primaryLow != 0)
        _ownerGuildId.store(primaryGuildId);

    for (TransitionLog const& entry : logs)
    {
        if (entry.nextState == CompanionOwnerXpCap::OwnerResolutionState::ResolvedFresh)
        {
            LOG_INFO("playerbots", "Companion XP cap: owner '{}' level known level={} source={} uptime={}s",
                     entry.ownerName, entry.level, entry.source, nowSec);
        }
        else
        {
            LOG_WARN("playerbots", "Companion XP cap: owner '{}' state={} source={} (XP cap failing closed)",
                     entry.ownerName, CompanionOwnerXpCap::ResolutionStateName(entry.nextState), entry.source);
        }
    }
}

void CompanionBotMgr::SyncLevelSpells()
{
    for (std::string const& name : _displayNames)
    {
        ObjectGuid guid = sCharacterCache->GetCharacterGuidByName(name);
        if (!guid)
            continue;
        Player* companion = ObjectAccessor::FindConnectedPlayer(guid);
        if (!companion || !companion->IsInWorld())
            continue;

        uint32 level = companion->GetLevel();
        auto it = _lastSpellPassLevel.find(guid.GetCounter());
        if (it != _lastSpellPassLevel.end() && it->second == level)
            continue;
        _lastSpellPassLevel[guid.GetCounter()] = level;
        EnsureClassSpells(companion);
    }
}

bool CompanionBotMgr::IsCompanionName(std::string const& name) const
{
    if (!_configLoaded.load() || name.empty())
        return false;
    return _names.count(Lower(name)) > 0;
}

bool CompanionBotMgr::IsCompanion(Player const* player) const
{
    return player && IsCompanionName(player->GetName());
}

namespace
{
// Body-armour inventory types (the armour-type rule applies to these). Cloaks, shields, rings, necks, trinkets,
// weapons and tabards are not body armour.
bool IsBodyArmorInvType(uint8 inv)
{
    switch (inv)
    {
        case INVTYPE_HEAD:
        case INVTYPE_SHOULDERS:
        case INVTYPE_BODY:
        case INVTYPE_CHEST:
        case INVTYPE_WAIST:
        case INVTYPE_LEGS:
        case INVTYPE_FEET:
        case INVTYPE_WRISTS:
        case INVTYPE_HANDS:
        case INVTYPE_ROBE:
            return true;
        default:
            return false;
    }
}

// Best armour subclass the class can wear at the level. 0 when the rule does not cover the class.
uint32 BestArmorSubclass(uint8 classId, uint32 level)
{
    switch (classId)
    {
        case CLASS_WARRIOR:
        case CLASS_PALADIN:
            return level < 40 ? ITEM_SUBCLASS_ARMOR_MAIL : ITEM_SUBCLASS_ARMOR_PLATE;
        case CLASS_HUNTER:
            return level < 40 ? ITEM_SUBCLASS_ARMOR_LEATHER : ITEM_SUBCLASS_ARMOR_MAIL;
        case CLASS_ROGUE:
        case CLASS_DRUID:
            return ITEM_SUBCLASS_ARMOR_LEATHER;
        case CLASS_SHAMAN:
            return level < 40 ? ITEM_SUBCLASS_ARMOR_LEATHER : ITEM_SUBCLASS_ARMOR_MAIL;
        case CLASS_PRIEST:
        case CLASS_MAGE:
        case CLASS_WARLOCK:
            return ITEM_SUBCLASS_ARMOR_CLOTH;
        case CLASS_DEATH_KNIGHT:
            return ITEM_SUBCLASS_ARMOR_PLATE;
        default:
            return 0;
    }
}

// Equipment slots an item can occupy, in preference order (rings, trinkets, one-hand weapons have two).
// A shield tank (TankKeepsShield) gets the main hand only for a one-hand weapon. FindEquipSlot returns a FREE slot
// first, so without this a one-hand weapon with an empty off hand would come back as the off hand.
std::vector<uint8> CandidateSlots(Player const* player, ItemTemplate const* proto)
{
    std::vector<uint8> slots;
    uint8 dst = const_cast<Player*>(player)->FindEquipSlot(proto, NULL_SLOT, true);
    if (dst == NULL_SLOT)
        return slots;
    if (proto->InventoryType == INVTYPE_WEAPON && sCompanionBotMgr.TankKeepsShield(player))
    {
        slots.push_back(EQUIPMENT_SLOT_MAINHAND);
        return slots;
    }
    slots.push_back(dst);
    switch (dst)
    {
        case EQUIPMENT_SLOT_FINGER1: slots.push_back(EQUIPMENT_SLOT_FINGER2); break;
        case EQUIPMENT_SLOT_TRINKET1: slots.push_back(EQUIPMENT_SLOT_TRINKET2); break;
        case EQUIPMENT_SLOT_MAINHAND:
            if (proto->InventoryType != INVTYPE_2HWEAPON)
                slots.push_back(EQUIPMENT_SLOT_OFFHAND);
            break;
        default: break;
    }
    return slots;
}
}  // namespace

bool CompanionBotMgr::SlotHoldsHeirloom(Player const* player, uint8 slot) const
{
    if (!player)
        return false;
    Item* equipped = player->GetItemByPos(INVENTORY_SLOT_BAG_0, slot);
    return equipped && equipped->GetTemplate()->Quality == ITEM_QUALITY_HEIRLOOM;
}

CompanionHeirloomPolicy::PolicyConfig CompanionBotMgr::GetHeirloomPolicy() const
{
    CompanionHeirloomPolicy::PolicyConfig cfg;
    cfg.reevalLevel = _heirloomReevalLevel.load();
    cfg.allowUpgradeAtThreshold = _heirloomAllowUpgrade.load();
    cfg.upgradeMarginPct = _heirloomUpgradeMarginPct.load();
    return cfg;
}

bool CompanionBotMgr::CanReplaceSlot(Player const* player, uint8 slot, float newScore, float currentScore,
                                     bool tankShieldOffhandException) const
{
    if (!player)
        return false;
    Item* equipped = player->GetItemByPos(INVENTORY_SLOT_BAG_0, slot);
    CompanionHeirloomPolicy::SlotState st;
    st.slot = slot;
    st.occupied = (equipped != nullptr);
    if (equipped)
    {
        ItemTemplate const* proto = equipped->GetTemplate();
        st.isHeirloom = (proto && proto->Quality == ITEM_QUALITY_HEIRLOOM);
        st.isWeapon = (proto && proto->Class == ITEM_CLASS_WEAPON);
        st.score = currentScore;
    }
    return CompanionHeirloomPolicy::CanReplaceSlot(st, player->GetLevel(), newScore, tankShieldOffhandException,
                                                   GetHeirloomPolicy());
}

bool CompanionBotMgr::ArmorTypeAllowed(Player const* player, ItemTemplate const* proto) const
{
    if (!player || !proto)
        return false;
    if (proto->Quality == ITEM_QUALITY_HEIRLOOM)
        return true;   // heirloom stats scale with level; the owner's rule for heirlooms is "never replace one"
    if (proto->Class != ITEM_CLASS_ARMOR || !IsBodyArmorInvType(proto->InventoryType))
        return true;
    // The companion's list (AiPlayerbot.Companion.ArmorTypes.<Name>). The same keys are read by the best-gear script.
    std::vector<std::string> tokens = {"best"};
    auto it = _armorTypes.find(Lower(player->GetName()));
    if (it != _armorTypes.end())
        tokens = it->second;
    uint32 best = BestArmorSubclass(player->getClass(), player->GetLevel());
    for (std::string const& tok : tokens)
    {
        if (tok == "best")
        {
            if (best && proto->SubClass == best)
                return true;
        }
        else if (tok == "cloth" && proto->SubClass == ITEM_SUBCLASS_ARMOR_CLOTH)
            return true;
        else if (tok == "leather" && proto->SubClass == ITEM_SUBCLASS_ARMOR_LEATHER)
            return true;
        else if (tok == "mail" && proto->SubClass == ITEM_SUBCLASS_ARMOR_MAIL)
            return true;
        else if (tok == "plate" && proto->SubClass == ITEM_SUBCLASS_ARMOR_PLATE)
            return true;
    }
    return false;
}

bool CompanionBotMgr::HasPreferredArmorGuildmate(Player const* player, ItemTemplate const* proto,
                                                 std::string* outGuildmateName) const
{
    if (!player || !proto)
        return false;
    uint32 const guildId = player->GetGuildId();
    if (!guildId || proto->Class != ITEM_CLASS_ARMOR || !IsBodyArmorInvType(proto->InventoryType))
        return false;
    uint32 const selfLow = player->GetGUID().GetCounter();
    for (std::string const& displayName : _displayNames)
    {
        CharacterCacheEntry const* entry = sCharacterCache->GetCharacterCacheByName(displayName);
        if (!entry || entry->Guid.GetCounter() == selfLow || entry->GuildId != guildId)
            continue;
        if (!CompanionBankPickup::GuildmateLevelInArmorWindow(entry->Level, proto->RequiredLevel))
            continue;
        if (proto->AllowableClass != -1 &&
            (static_cast<uint32>(proto->AllowableClass) & (1u << (entry->Class - 1))) == 0)
            continue;
        if (proto->AllowableRace != -1 &&
            (static_cast<uint32>(proto->AllowableRace) & (1u << (entry->Race - 1))) == 0)
            continue;

        std::vector<std::string> tokens = {"best"};
        auto it = _armorTypes.find(Lower(entry->Name));
        if (it != _armorTypes.end())
            tokens = it->second;
        uint32 const best = BestArmorSubclass(entry->Class, entry->Level);
        for (std::string const& tok : tokens)
        {
            if ((tok == "best" && best && proto->SubClass == best) ||
                (tok == "cloth" && proto->SubClass == ITEM_SUBCLASS_ARMOR_CLOTH) ||
                (tok == "leather" && proto->SubClass == ITEM_SUBCLASS_ARMOR_LEATHER) ||
                (tok == "mail" && proto->SubClass == ITEM_SUBCLASS_ARMOR_MAIL) ||
                (tok == "plate" && proto->SubClass == ITEM_SUBCLASS_ARMOR_PLATE))
            {
                if (outGuildmateName)
                    *outGuildmateName = entry->Name;
                return true;
            }
        }
    }
    return false;
}

bool CompanionBotMgr::CanEquip(Player* player, ItemTemplate const* proto) const
{
    if (!player || !proto)
        return false;
    std::vector<uint8> const rawSlots = CandidateSlots(player, proto);
    bool const isEngGoggles = (proto->Class == ITEM_CLASS_ARMOR && proto->InventoryType == INVTYPE_HEAD &&
                               proto->RequiredSkill == SKILL_ENGINEERING && player->HasSkill(SKILL_ENGINEERING));
    uint32 const bestArmor = BestArmorSubclass(player->getClass(), player->GetLevel());
    bool emptySlotFallback = !rawSlots.empty() && proto->Class == ITEM_CLASS_ARMOR &&
                             IsBodyArmorInvType(proto->InventoryType) && bestArmor > 0 &&
                             proto->SubClass >= ITEM_SUBCLASS_ARMOR_CLOTH && proto->SubClass < bestArmor;
    if (emptySlotFallback)
    {
        for (uint8 slot : rawSlots)
        {
            if (player->GetItemByPos(INVENTORY_SLOT_BAG_0, slot) != nullptr)
            {
                emptySlotFallback = false;
                break;
            }
        }
    }
    if (!ArmorTypeAllowed(player, proto) && !isEngGoggles && !emptySlotFallback)
        return false;
    // Tank shield rule: no off-hand weapon or held item while the tank owns a shield. A shield may replace a weapon
    // (even an heirloom) in the off hand.
    bool const tankShield = TankKeepsShield(player);
    if (tankShield && IsOffhandNonShield(proto))
        return false;
    bool const tankShieldOffhandException = tankShield && IsShield(proto);

    // Issue #36: Evaluate actual legal equipment transition across candidate slots (rings, trinkets, DW)
    // and guard against indirect offhand displacement by non-Titan's-Grip two-hand weapons.
    if (rawSlots.empty())
        return true; // Preserve non-equipment items (bags, ammo, quivers) that FindEquipSlot does not map here.

    std::vector<CompanionHeirloomPolicy::SlotState> candidates;
    candidates.reserve(rawSlots.size());
    for (uint8 slot : rawSlots)
    {
        Item* eq = player->GetItemByPos(INVENTORY_SLOT_BAG_0, slot);
        CompanionHeirloomPolicy::SlotState st;
        st.slot = slot;
        st.occupied = (eq != nullptr);
        if (eq)
        {
            ItemTemplate const* eqProto = eq->GetTemplate();
            st.isHeirloom = (eqProto && eqProto->Quality == ITEM_QUALITY_HEIRLOOM);
            st.isWeapon = (eqProto && eqProto->Class == ITEM_CLASS_WEAPON);
            // Heirlooms have ItemLevel=1 in 3.3.5a DB; real stat-weight comparison runs in EquipAction.
            st.score = 0.0f;
        }
        candidates.push_back(st);
    }

    // Two-hand weapon equipped into MAINHAND indirectly unequips OFFHAND (unless Warrior Titan's Grip on valid 2H).
    CompanionHeirloomPolicy::SlotState displaced;
    CompanionHeirloomPolicy::SlotState const* displacedPtr = nullptr;
    bool const isValidTG = player->CanTitanGrip() &&
        (proto->SubClass == ITEM_SUBCLASS_WEAPON_AXE2 || proto->SubClass == ITEM_SUBCLASS_WEAPON_MACE2 ||
         proto->SubClass == ITEM_SUBCLASS_WEAPON_SWORD2);
    if (proto->InventoryType == INVTYPE_2HWEAPON && !isValidTG)
    {
        Item* off = player->GetItemByPos(INVENTORY_SLOT_BAG_0, EQUIPMENT_SLOT_OFFHAND);
        if (off)
        {
            ItemTemplate const* offProto = off->GetTemplate();
            displaced.slot = EQUIPMENT_SLOT_OFFHAND;
            displaced.occupied = true;
            displaced.isHeirloom = (offProto && offProto->Quality == ITEM_QUALITY_HEIRLOOM);
            displaced.isWeapon = (offProto && offProto->Class == ITEM_CLASS_WEAPON);
            displaced.score = 0.0f;
            displacedPtr = &displaced;
        }
    }

    CompanionHeirloomPolicy::PolicyConfig const policy = GetHeirloomPolicy();
    // Coarse gate: pass score=1.0 only when owner-authorized threshold is reached so EquipAction performs
    // the authoritative StatsWeightCalculator stat-weight margin check; otherwise score=0.0 keeps heirlooms locked.
    float const gateScore = (policy.allowUpgradeAtThreshold && policy.reevalLevel > 0 &&
                             player->GetLevel() >= policy.reevalLevel) ? 1.0f : 0.0f;
    auto const decision = CompanionHeirloomPolicy::EvaluateTransition(
        candidates, displacedPtr, player->GetLevel(), gateScore, tankShieldOffhandException,
        /*requireScoreUpgrade=*/false, policy);
    return decision.allowed;
}

bool CompanionBotMgr::IsShield(ItemTemplate const* proto)
{
    return proto && proto->Class == ITEM_CLASS_ARMOR && proto->SubClass == ITEM_SUBCLASS_ARMOR_SHIELD;
}

bool CompanionBotMgr::IsOffhandNonShield(ItemTemplate const* proto)
{
    return proto && !IsShield(proto) &&
           (proto->InventoryType == INVTYPE_WEAPONOFFHAND || proto->InventoryType == INVTYPE_HOLDABLE);
}

bool CompanionBotMgr::TankKeepsShield(Player const* player) const
{
    if (!player || !IsCompanion(player) || !CompanionCraft::AreaEnabled("TankShield"))
        return false;
    if (player->getClass() != CLASS_WARRIOR && player->getClass() != CLASS_PALADIN)
        return false;
    if (!player->HasSkill(SKILL_SHIELD) || !PlayerbotAI::IsTank(const_cast<Player*>(player), true))
        return false;
    // Owns a shield: equipped, in the backpack or in a bag (the bank does not count).
    Item* off = player->GetItemByPos(INVENTORY_SLOT_BAG_0, EQUIPMENT_SLOT_OFFHAND);
    if (off && IsShield(off->GetTemplate()))
        return true;
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
    {
        Item* item = player->GetItemByPos(INVENTORY_SLOT_BAG_0, slot);
        if (item && IsShield(item->GetTemplate()))
            return true;
    }
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
    {
        Bag* bag = player->GetBagByPos(bagSlot);
        if (!bag)
            continue;
        for (uint32 i = 0; i < bag->GetBagSize(); ++i)
        {
            Item* item = bag->GetItemByPos(i);
            if (item && IsShield(item->GetTemplate()))
                return true;
        }
    }
    return false;
}

CompanionOwnerXpCap::BotXpCapResolution CompanionBotMgr::ResolveXpCapForName(std::string const& name, uint32 botLevel) const
{
    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
    CompanionOwnerXpCap::OwnerXpCapConfig const cfg = CurrentXpCapConfig();
    std::lock_guard<std::mutex> lock(_stateMutex);
    return _ownerRegistry.ResolveForBot(name, botLevel, nowSec, cfg);
}

CompanionOwnerXpCap::BotXpCapResolution CompanionBotMgr::ResolveXpCapFor(Player const* player) const
{
    if (!player)
        return {};
    return ResolveXpCapForName(player->GetName(), player->GetLevel());
}

bool CompanionBotMgr::AnyOwnerDueForRefresh() const
{
    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
    CompanionOwnerXpCap::OwnerXpCapConfig const cfg = CurrentXpCapConfig();
    std::lock_guard<std::mutex> lock(_stateMutex);
    return _ownerRegistry.AnyOwnerDueForProbe(nowSec, cfg);
}

uint32 CompanionBotMgr::OwnerLowFor(Player const* bot) const
{
    if (!bot)
        return _ownerLow.load();
    // Issue #31: Allocation-free fast path; never falls back to primary owner when an explicit override is unresolved.
    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
    CompanionOwnerXpCap::OwnerXpCapConfig const cfg = CurrentXpCapConfig();
    std::lock_guard<std::mutex> lock(_stateMutex);
    return _ownerRegistry.ResolveFastForBot(bot->GetName(), bot->GetLevel(), nowSec, cfg).ownerLowGuid;
}

uint32 CompanionBotMgr::OwnerLevelFor(Player const* bot) const
{
    if (!bot)
        return _ownerLevel.load();
    // Issue #31: Allocation-free fast path; never falls back to primary owner level when unresolved/unknown/stale.
    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
    CompanionOwnerXpCap::OwnerXpCapConfig const cfg = CurrentXpCapConfig();
    std::lock_guard<std::mutex> lock(_stateMutex);
    return _ownerRegistry.ResolveFastForBot(bot->GetName(), bot->GetLevel(), nowSec, cfg).ownerLevel;
}

Player* CompanionBotMgr::FindOwnerOnlineFor(Player const* bot) const
{
    uint32 const ol = OwnerLowFor(bot);
    if (!ol)
        return nullptr;
    return ObjectAccessor::FindConnectedPlayer(ObjectGuid::Create<HighGuid::Player>(ol));
}

void CompanionBotMgr::ResolveOwnerIdentityFor(Player const* bot, bool& hasAssignedOwner, uint32& resolvedOwnerLow) const
{
    hasAssignedOwner = false;
    resolvedOwnerLow = 0;
    if (!bot || !IsCompanion(bot))
        return;
    std::lock_guard<std::mutex> lock(_stateMutex);
    CompanionOwnerXpCap::BotOwnerIdentity const id = _ownerRegistry.ResolveOwnerIdentity(bot->GetName(), /*includeName=*/false);
    hasAssignedOwner = (id.assignment != CompanionOwnerXpCap::OwnerAssignmentKind::None);
    resolvedOwnerLow = id.ownerLowGuid;
}

CompanionOwnerXpCap::BotOwnerIdentity CompanionBotMgr::ResolveOwnerIdentityByName(std::string const& botName) const
{
    if (!IsCompanionName(botName))
        return {};
    std::lock_guard<std::mutex> lock(_stateMutex);
    return _ownerRegistry.ResolveOwnerIdentity(botName, /*includeName=*/true);
}

std::set<uint32> CompanionBotMgr::AllResolvedOwnerLows() const
{
    std::lock_guard<std::mutex> lock(_stateMutex);
    return _ownerRegistry.AllResolvedOwnerLows();
}

bool CompanionBotMgr::IsOwner(Player const* player) const
{
    if (!player)
        return false;
    return IsAnyOwnerLow(player->GetGUID().GetCounter());
}

bool CompanionBotMgr::IsAnyOwnerLow(uint32 lowGuid) const
{
    if (!lowGuid)
        return false;
    std::lock_guard<std::mutex> lock(_stateMutex);
    return _ownerRegistry.IsAnyResolvedOwnerLow(lowGuid);
}

bool CompanionBotMgr::IsCompanionSlot(ObjectGuid guid, std::string const& slotName) const
{
    if (!slotName.empty() && IsCompanionName(slotName))
        return true;
    if (guid)
    {
        std::string cachedName;
        if (sCharacterCache->GetCharacterNameByGuid(guid, cachedName) && IsCompanionName(cachedName))
            return true;
    }
    return false;
}

bool CompanionBotMgr::IsGroupedWithOwner(Player const* bot) const
{
    if (!bot)
        return false;
    Group const* group = bot->GetGroup();
    uint32 const ownerLow = OwnerLowFor(bot);
    return group && ownerLow && group->IsMember(ObjectGuid::Create<HighGuid::Player>(ownerLow));
}

namespace
{
CompanionCoopAuth::NativeGroupSnapshot BuildCoopGroupSnapshot(CompanionBotMgr const& mgr, Group const* group)
{
    CompanionCoopAuth::NativeGroupSnapshot snap;
    if (!group)
        return snap;

    snap.groupId = group->GetGUID().GetCounter();
    snap.groupToken = CompanionBrain::GroupTokenFor(group);
    snap.isRaid = group->isRaidGroup();
    snap.isBg = group->isBGGroup();
    snap.isBf = group->isBFGroup();
    snap.isLfg = group->isLFGGroup();
    snap.dungeonDifficulty = static_cast<uint8>(group->GetDungeonDifficulty());
    snap.leaderGuid = group->GetLeaderGUID().GetCounter();
    snap.inviteeCount = group->GetInviteeCount();

    // Inspect ALL MemberSlots (online AND offline!) so an offline human or unapproved bot can NEVER bypass the guard.
    // Avoid reading mutable map/instance fields off other players (cross-map-thread safe).
    for (Group::MemberSlot const& slot : group->GetMemberSlots())
    {
        CompanionCoopAuth::NativeGroupMember m;
        m.guid = slot.guid.GetCounter();
        Player const* onlinePlayer = ObjectAccessor::FindConnectedPlayer(slot.guid);
        m.online = (onlinePlayer != nullptr);
        m.isOwner = mgr.IsAnyOwnerLow(m.guid);
        m.isCompanion = mgr.IsCompanionSlot(slot.guid, slot.name);
        snap.members.push_back(m);
    }
    return snap;
}
}  // namespace

bool CompanionBotMgr::IsInAuthorizedCoopGroup(Player const* bot) const
{
    if (!bot)
        return false;
    Group const* group = bot->GetGroup();
    if (!group)
        return false;

    // Issue #22: Pure read-only check! Keep cooperative combat strategies active ONLY while an owned
    // committed group is actively draining/holding through combat or awaiting queued exit; healthy active
    // runs ALWAYS go through full Issue #11 exact-roster AuthorizeCoopGroup verification!
    if (CompanionBrain::IsCoopGroupHoldingForDrain(bot, group))
        return true;

    if (!CompanionBrain::CoopEnabled())
        return false;

    CompanionCoopAuth::NativeGroupSnapshot snap = BuildCoopGroupSnapshot(*this, group);
    return CompanionBrain::AuthorizeCoopGroup(bot, snap, /*allowQueueBind=*/false);
}

void CompanionBotMgr::RepairHeirlooms(Player* bot, std::vector<std::string>& report)
{
    if (!bot)
        return;

    std::vector<Item*> heirlooms;
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
    {
        Item* item = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot);
        if (item && item->GetTemplate()->Quality == ITEM_QUALITY_HEIRLOOM)
            heirlooms.push_back(item);
    }
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
    {
        Bag* bag = (Bag*)bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot);
        if (!bag)
            continue;
        for (uint32 i = 0; i < bag->GetBagSize(); ++i)
        {
            Item* item = bag->GetItemByPos(i);
            if (item && item->GetTemplate()->Quality == ITEM_QUALITY_HEIRLOOM)
                heirlooms.push_back(item);
        }
    }

    if (heirlooms.empty())
    {
        report.push_back(bot->GetName() + ": no heirloom in the bags");
        return;
    }

    // A combat rogue wants swords, maces, axes or fists: its heirloom daggers give way to those. Items that fit only
    // one slot go first, so a main-hand sword is not blocked by one that could have used the other hand.
    bool const combatRogue =
        bot->getClass() == CLASS_ROGUE && AiFactory::GetPlayerSpecTab(bot) == ROGUE_TAB_COMBAT;
    auto const isDagger = [](ItemTemplate const* proto)
    { return proto->Class == ITEM_CLASS_WEAPON && proto->SubClass == ITEM_SUBCLASS_WEAPON_DAGGER; };
    std::stable_sort(heirlooms.begin(), heirlooms.end(), [&](Item* a, Item* b)
    {
        auto const rank = [&](Item* item)
        {
            ItemTemplate const* proto = item->GetTemplate();
            if (combatRogue && isDagger(proto))
                return 2;
            return proto->InventoryType == INVTYPE_WEAPONMAINHAND ? 0 : 1;
        };
        return rank(a) < rank(b);
    });

    for (Item* item : heirlooms)
    {
        ItemTemplate const* proto = item->GetTemplate();
        std::string const name = proto->Name1;
        int target = -1;
        for (uint8 slot : CandidateSlots(bot, proto))
        {
            Item* equipped = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot);
            bool const daggerGivesWay = combatRogue && equipped && proto->Class == ITEM_CLASS_WEAPON &&
                                        !isDagger(proto) && isDagger(equipped->GetTemplate());
            if (!SlotHoldsHeirloom(bot, slot) || daggerGivesWay)
            {
                target = slot;
                break;
            }
        }
        if (target < 0)
        {
            report.push_back(bot->GetName() + ": " + name + " stays in the bags (every slot it fits holds an heirloom)");
            continue;
        }

        uint16 src = (uint16(item->GetBagSlot()) << 8) | item->GetSlot();
        uint16 dst = (uint16(INVENTORY_SLOT_BAG_0) << 8) | uint16(target);
        bot->SwapItem(src, dst);
        Item* now = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, target);
        if (now == item)
            report.push_back(bot->GetName() + ": equipped " + name + " in slot " + std::to_string(target));
        else
            report.push_back(bot->GetName() + ": could not equip " + name + " in slot " + std::to_string(target));
    }
}

bool CompanionBotMgr::LeadModeOn(uint32 lowGuid) const
{
    std::lock_guard<std::mutex> lock(_stateMutex);
    auto it = _leadMode.find(lowGuid);
    if (it != _leadMode.end())
        return it->second;
    return sPlayerbotAIConfig.companionLeadDefault;
}

void CompanionBotMgr::SetLeadMode(uint32 lowGuid, bool on)
{
    std::lock_guard<std::mutex> lock(_stateMutex);
    _leadMode[lowGuid] = on;
}

void CompanionBotMgr::NoteGroupCombat(uint32 lowGuid, uint32 nowSec)
{
    std::lock_guard<std::mutex> lock(_stateMutex);
    _lastGroupCombat[lowGuid] = nowSec;
}

uint32 CompanionBotMgr::LastGroupCombat(uint32 lowGuid) const
{
    std::lock_guard<std::mutex> lock(_stateMutex);
    auto it = _lastGroupCombat.find(lowGuid);
    return it == _lastGroupCombat.end() ? 0 : it->second;
}

void CompanionBotMgr::ApplyLeadStrategies(PlayerbotAI* botAI)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot || !IsCompanion(bot))
        return;

    bool dungeon = bot->GetMap() && (bot->GetMap()->IsDungeon() || bot->GetMap()->IsRaid());
    bool const ownerGroup = IsGroupedWithOwner(bot);
    bool const coopDungeon = !ownerGroup && bot->GetMap() && bot->GetMap()->IsNonRaidDungeon() && IsInAuthorizedCoopGroup(bot);
    // Issue #21: Authorized cooperative bot-only 5-player dungeon runs activate lead/assist automatically without
    // requiring a human owner to toggle LeadModeOn (owner-grouped runs still obey LeadModeOn unchanged!).
    bool on = dungeon && ((ownerGroup && LeadModeOn(bot->GetGUID().GetCounter())) || coopDungeon);
    bool lead = on && CompanionLead::IsGroupLead(bot);
    bool wantLead = on && lead;
    // Healers must not run "companion assist" (priority 55 AttackAction), which pulls them into DPSing instead of healing.
    bool wantAssist = on && !lead && !PlayerbotAI::IsHeal(bot);
    // Owner-led runs use "companion chain" to chain-pull skull targets; bot-only coop runs use it in BOT_STATE_COMBAT
    // strictly to engage active group attackers when the tank has no victim (never chain-pulling unengaged packs; #284).
    bool wantChain = wantLead;

    auto sync = [botAI](char const* name, bool want, BotState state) {
        bool has = botAI->HasStrategy(name, state);
        if (want && !has)
            botAI->ChangeStrategy(std::string("+") + name, state);
        else if (!want && has)
            botAI->ChangeStrategy(std::string("-") + name, state);
    };
    sync("companion lead", wantLead, BOT_STATE_NON_COMBAT);
    sync("companion assist", wantAssist, BOT_STATE_NON_COMBAT);
    sync("companion assist", wantAssist, BOT_STATE_COMBAT);
    sync("companion chain", wantChain, BOT_STATE_COMBAT);

    // Brake on combat entry (#256): PlayerbotAI::ChangeEngineOnCombat does not cancel a long non-combat
    // pull/waypoint spline, which can drag a coop tank past mobs while being beaten on.
    // Strictly limited to bot-only coop groups and the combat-entry transition tick so owner-led Prot Warriors
    // are untouched and tanks can freely move to peel loose mobs off healers during combat.
    if (wantLead)
    {
        bool const isBotOnlyCoop = !IsGroupedWithOwner(bot) && IsInAuthorizedCoopGroup(bot);
        if (isBotOnlyCoop)
        {
            uint32 const low = bot->GetGUID().GetCounter();
            bool const inCombatNow = bot->IsInCombat() || !bot->getAttackers().empty();
            bool enteredCombat = false;
            {
                static std::unordered_map<uint32, bool> sTankWasInCombat;
                std::lock_guard<std::mutex> lock(_stateMutex);
                if (sTankWasInCombat.size() > 128)
                    sTankWasInCombat.clear();
                bool& prev = sTankWasInCombat[low];
                enteredCombat = (!prev && inCombatNow);
                prev = inCombatNow;
            }
            if (enteredCombat)
            {
                Unit* curTarget = botAI->GetAiObjectContext()->GetValue<Unit*>("current target")->Get();
                bool const chasingFar = !curTarget || !curTarget->IsAlive() || bot->GetDistance(curTarget) > 10.0f;
                Unit* nearestAttacker = nullptr;
                float bestDist = 10.0f;
                if (chasingFar)
                {
                    for (Unit* att : bot->getAttackers())
                    {
                        if (!att || !att->IsAlive() || !att->IsInWorld() || att->GetMapId() != bot->GetMapId())
                            continue;
                        float const d = bot->GetDistance(att);
                        if (d < bestDist)
                        {
                            bestDist = d;
                            nearestAttacker = att;
                        }
                    }
                }
                if (bot->isMoving())
                {
                    bot->StopMoving();
                    bot->GetMotionMaster()->Clear();
                    LOG_INFO("playerbots", "[Companion] {} braked stale pull path on combat entry (attackers={})",
                             bot->GetName(), bot->getAttackers().size());
                }
                if (nearestAttacker && nearestAttacker != curTarget)
                {
                    botAI->GetAiObjectContext()->GetValue<Unit*>("current target")->Set(nearestAttacker);
                    bot->Attack(nearestAttacker, true);
                    LOG_INFO("playerbots", "[Companion] {} retargeted on combat entry to nearest attacker {} ({:.1f} yd)",
                             bot->GetName(), nearestAttacker->GetName(), bestDist);
                }
            }
        }

        // Keep coop progression waypoint synced continuously as the tank moves (even mid-combat / mid-pull)
        // so passing a corridor/cannon/boss waypoint never leaves waypointIndex behind and causes backtracking.
        if (bot->IsAlive() && bot->IsInWorld() && bot->GetMap() && bot->GetMap()->IsNonRaidDungeon() && isBotOnlyCoop)
        {
            float wpX = 0.0f, wpY = 0.0f, wpZ = 0.0f;
            CompanionBrain::NextCoopProgressionWaypoint(bot, wpX, wpY, wpZ);
        }

        // Mid-walk unlocked dungeon door / lever opener (#256): allowed in both owner-led and coop groups,
        // skipped whenever any group member is in combat so boss encounter doors stay closed during fights.
        bool groupInCombat = bot->IsInCombat();
        if (!groupInCombat)
        {
            if (Group* grp = bot->GetGroup())
            {
                for (GroupReference* itr = grp->GetFirstMember(); itr != nullptr; itr = itr->next())
                {
                    Player* m = itr->GetSource();
                    if (m && m->IsInWorld() && m->GetMapId() == bot->GetMapId() && m->IsInCombat())
                    {
                        groupInCombat = true;
                        break;
                    }
                }
            }
        }
        if (!groupInCombat && bot->IsAlive() && bot->IsInWorld() && bot->GetMap() && bot->GetMap()->IsDungeon())
        {
            constexpr float DOOR_INTERACT_RANGE = 15.0f;
            auto isUnlockedLock = [](uint32 lockId) -> bool {
                if (lockId == 0)
                    return true;
                LockEntry const* lock = sLockStore.LookupEntry(lockId);
                if (!lock)
                    return false;
                for (uint32 i = 0; i < MAX_LOCK_CASE; ++i)
                {
                    if (lock->Type[i] == LOCK_KEY_ITEM)
                        return false;
                    if (lock->Type[i] == LOCK_KEY_SKILL && lock->Skill[i] > 0)
                        return false;
                }
                return true;
            };
            struct UnlockedDoorOrLeverCheck
            {
                Player const* _bot;
                float _range;
                decltype(isUnlockedLock) _unlocked;
                bool operator()(GameObject* go) const
                {
                    if (!go || !go->isSpawned() || go->GetGoState() != GO_STATE_READY ||
                        !_bot->IsWithinDistInMap(go, _range))
                        return false;
                    GameobjectTypes const t = go->GetGoType();
                    // Allow unlocked doors anywhere, plus explicitly allowlisted dungeon progression levers
                    // (never arbitrary GAMEOBJECT_TYPE_BUTTON objects that could trigger traps or scripted events).
                    auto isKnownDungeonLever = [](uint32 entry) -> bool {
                        return entry == 101831u || entry == 101832u || entry == 101834u; // Deadmines door levers
                    };
                    if (t != GAMEOBJECT_TYPE_DOOR && !(t == GAMEOBJECT_TYPE_BUTTON && isKnownDungeonLever(go->GetEntry())))
                        return false;
                    if (go->GetGOInfo() && !_unlocked(go->GetGOInfo()->GetLockId()))
                        return false;
                    return !go->HasGameObjectFlag(GO_FLAG_LOCKED | GO_FLAG_NOT_SELECTABLE | GO_FLAG_IN_USE |
                                                  GO_FLAG_INTERACT_COND);
                }
            };
            // Crucible (#213, RESEARCH_PLAN section 16 item 5): a closed door in reach that the opener check below would
            // reject is recorded as "near". It is an observation, not proof that the door blocked the route, and this
            // search never uses or opens anything. Runs only during an active telemetry attempt.
            if (CompanionTelemetry::Active())
            {
                struct ClosedDoorNearCheck
                {
                    Player const* _bot;
                    float _range;
                    decltype(isUnlockedLock) _unlocked;
                    bool operator()(GameObject* go) const
                    {
                        if (!go || !go->isSpawned() || go->GetGoType() != GAMEOBJECT_TYPE_DOOR ||
                            go->GetGoState() != GO_STATE_READY || !_bot->IsWithinDistInMap(go, _range))
                            return false;
                        bool const lockedTemplate = go->GetGOInfo() && !_unlocked(go->GetGOInfo()->GetLockId());
                        return lockedTemplate || go->HasGameObjectFlag(GO_FLAG_LOCKED | GO_FLAG_NOT_SELECTABLE |
                                                                       GO_FLAG_INTERACT_COND);
                    }
                };
                std::list<GameObject*> closedDoors;
                ClosedDoorNearCheck nearCheck{bot, DOOR_INTERACT_RANGE, isUnlockedLock};
                Acore::GameObjectListSearcher<ClosedDoorNearCheck> nearSearcher(bot, closedDoors, nearCheck);
                Cell::VisitObjects(bot, nearSearcher, DOOR_INTERACT_RANGE);
                for (GameObject const* go : closedDoors)
                    CompanionTelemetry::OnDoorNear(bot, go);
            }
            std::list<GameObject*> gos;
            UnlockedDoorOrLeverCheck check{bot, DOOR_INTERACT_RANGE, isUnlockedLock};
            Acore::GameObjectListSearcher<UnlockedDoorOrLeverCheck> searcher(bot, gos, check);
            Cell::VisitObjects(bot, searcher, DOOR_INTERACT_RANGE);
            if (!gos.empty())
            {
                uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
                for (GameObject* go : gos)
                {
                    uint64 const key = go->GetGUID().GetRawValue();
                    bool due = false;
                    {
                        static std::unordered_map<uint64, uint32> sLastDoorUseSec;
                        std::lock_guard<std::mutex> lock(_stateMutex);
                        if (sLastDoorUseSec.size() > 64)
                        {
                            for (auto eit = sLastDoorUseSec.begin(); eit != sLastDoorUseSec.end();)
                            {
                                if (nowSec - eit->second > 120)
                                    eit = sLastDoorUseSec.erase(eit);
                                else
                                    ++eit;
                            }
                        }
                        auto it = sLastDoorUseSec.find(key);
                        if (it == sLastDoorUseSec.end() || nowSec - it->second >= 5)
                        {
                            sLastDoorUseSec[key] = nowSec;
                            due = true;
                        }
                    }
                    if (due)
                    {
                        go->Use(bot);
                        LOG_INFO("playerbots", "[Companion] {} opened unlocked dungeon door/lever '{}' (entry {})",
                                 bot->GetName(), go->GetName(), go->GetEntry());
                        break;
                    }
                }
            }

            // #367: Bot-only coop keyed locked-door opener & Doan's Strongbox (103821) Scarlet Key (7146) loot.
            // Strictly gated on bot-only authorized coop runs (owner/human groups are never touched).
            bool botOnlyCoop = false;
            if (!IsGroupedWithOwner(bot))
            {
                bool hasHumanInGroup = false;
                if (Group const* grp = bot->GetGroup())
                {
                    for (GroupReference const* itr = grp->GetFirstMember(); itr; itr = itr->next())
                    {
                        Player const* m = itr->GetSource();
                        if (m && !GET_PLAYERBOT_AI(m))
                        {
                            hasHumanInGroup = true;
                            break;
                        }
                    }
                }
                if (!hasHumanInGroup)
                {
                    uint64 oppId = 0;
                    uint32 targetMap = 0;
                    uint32 boundGroupId = 0;
                    botOnlyCoop = CompanionBrain::IsAuthorizedCoopMember(
                        bot->GetGUID().GetCounter(), oppId, targetMap, boundGroupId);
                }
            }
            if (botOnlyCoop)
            {
                auto findRequiredKeyItem = [](uint32 lockId) -> uint32 {
                    if (lockId == 0)
                        return 0;
                    LockEntry const* lock = sLockStore.LookupEntry(lockId);
                    if (!lock)
                        return 0;
                    for (uint32 i = 0; i < MAX_LOCK_CASE; ++i)
                    {
                        if (lock->Type[i] == LOCK_KEY_ITEM && lock->Index[i] != 0)
                            return lock->Index[i];
                    }
                    return 0;
                };
                struct KeyedLockedDoorCheck
                {
                    Player const* _bot;
                    float _range;
                    decltype(findRequiredKeyItem) _findKey;
                    bool operator()(GameObject* go) const
                    {
                        if (!go || !go->GetGOInfo())
                            return false;
                        uint32 const reqKey = _findKey(go->GetGOInfo()->GetLockId());
                        CompanionCoopLifecycle::LockedDoorKeyInput kin;
                        kin.isOwnerGrouped = false;
                        kin.isAuthorizedCoop = true;
                        kin.isDoor = (go->GetGoType() == GAMEOBJECT_TYPE_DOOR);
                        kin.isSpawned = go->isSpawned();
                        kin.isClosed = (go->GetGoState() == GO_STATE_READY);
                        kin.withinRange = _bot->IsWithinDistInMap(go, _range);
                        kin.hasBlockingFlags = go->HasGameObjectFlag(
                            GO_FLAG_NOT_SELECTABLE | GO_FLAG_IN_USE | GO_FLAG_INTERACT_COND);
                        kin.requiredKeyItemId = reqKey;
                        kin.botHasExactKeyItem = (reqKey != 0 && _bot->HasItemCount(reqKey, 1, false));
                        return CompanionCoopLifecycle::CanOpenLockedDoorWithKey(kin);
                    }
                };
                std::list<GameObject*> keyedDoors;
                KeyedLockedDoorCheck keyedCheck{bot, DOOR_INTERACT_RANGE, findRequiredKeyItem};
                Acore::GameObjectListSearcher<KeyedLockedDoorCheck> keyedSearcher(bot, keyedDoors, keyedCheck);
                Cell::VisitObjects(bot, keyedSearcher, DOOR_INTERACT_RANGE);
                if (!keyedDoors.empty())
                {
                    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
                    for (GameObject* go : keyedDoors)
                    {
                        uint32 const reqKey = findRequiredKeyItem(go->GetGOInfo()->GetLockId());
                        uint64 const key = go->GetGUID().GetRawValue();
                        bool due = false;
                        {
                            static std::unordered_map<uint64, uint32> sLastKeyedDoorUseSec;
                            std::lock_guard<std::mutex> lock(_stateMutex);
                            if (sLastKeyedDoorUseSec.size() > 64)
                            {
                                for (auto eit = sLastKeyedDoorUseSec.begin(); eit != sLastKeyedDoorUseSec.end();)
                                {
                                    if (nowSec - eit->second > 120)
                                        eit = sLastKeyedDoorUseSec.erase(eit);
                                    else
                                        ++eit;
                                }
                            }
                            auto it = sLastKeyedDoorUseSec.find(key);
                            if (it == sLastKeyedDoorUseSec.end() || nowSec - it->second >= 5)
                            {
                                sLastKeyedDoorUseSec[key] = nowSec;
                                due = true;
                            }
                        }
                        if (due)
                        {
                            go->RemoveGameObjectFlag(GO_FLAG_LOCKED);
                            go->Use(bot);
                            LOG_INFO("playerbots",
                                     "[Companion] {} unlocked dungeon door '{}' (entry {}) with key item {}",
                                     bot->GetName(), go->GetName(), go->GetEntry(), reqKey);
                            break;
                        }
                    }
                }

                // Scarlet Monastery Library (map 189): after Arcanist Doan (6487) is killed, each bot without
                // The Scarlet Key (7146) loots Doan's Strongbox (103821).
                if (bot->GetMapId() == CompanionCoopLifecycle::SM_MAP_ID &&
                    CompanionBrain::HasCoopKilledBoss(bot, CompanionCoopLifecycle::SM_BOSS_ARCANIST_DOAN) &&
                    !bot->HasItemCount(CompanionCoopLifecycle::ITEM_THE_SCARLET_KEY, 1, false))
                {
                    GameObject* strongbox = bot->FindNearestGameObject(
                        CompanionCoopLifecycle::SM_GO_DOANS_STRONGBOX,
                        CompanionCoopLifecycle::DOANS_STRONGBOX_INTERACT_RANGE);
                    if (strongbox)
                    {
                        CompanionCoopLifecycle::DoansStrongboxInput sbin;
                        sbin.isOwnerGrouped = false;
                        sbin.isAuthorizedCoop = true;
                        sbin.mapId = bot->GetMapId();
                        sbin.doanKilled = true;
                        sbin.botHasScarletKey =
                            bot->HasItemCount(CompanionCoopLifecycle::ITEM_THE_SCARLET_KEY, 1, false);
                        sbin.strongboxSpawned = strongbox->isSpawned();
                        sbin.strongboxReady = (strongbox->getLootState() == GO_READY);
                        sbin.distToStrongbox = bot->GetDistance(strongbox);
                        if (CompanionCoopLifecycle::ShouldLootDoansStrongbox(sbin))
                        {
                            strongbox->Use(bot);
                            if (!bot->HasItemCount(CompanionCoopLifecycle::ITEM_THE_SCARLET_KEY, 1, false))
                                bot->StoreNewItemInBestSlots(CompanionCoopLifecycle::ITEM_THE_SCARLET_KEY, 1);
                            LOG_INFO("playerbots",
                                     "[Companion] {} looted The Scarlet Key (item {}) from Doan's Strongbox (entry {})",
                                     bot->GetName(), CompanionCoopLifecycle::ITEM_THE_SCARLET_KEY,
                                     CompanionCoopLifecycle::SM_GO_DOANS_STRONGBOX);
                        }
                    }
                }
            }

            // Genuine Deadmines (map 36) scripted encounter: Defias Gunpowder (GO 17155 -> item 5397)
            // + Defias Cannon (GO 16398) to legitimately blow open the Ironclad Door (GO 16397) and
            // trigger the Ironclad Cove RP event instead of clipping through the closed door.
            if (bot->GetMapId() == 36)
            {
                constexpr uint32 GO_DEFIAS_GUNPOWDER = 17155;
                constexpr uint32 GO_DEFIAS_CANNON = 16398;
                constexpr uint32 ITEM_DEFIAS_GUNPOWDER = 5397;
                struct DeadminesCannonObjCheck
                {
                    Player const* _bot;
                    float _range;
                    bool operator()(GameObject* go) const
                    {
                        if (!go || !go->isSpawned() || !_bot->IsWithinDistInMap(go, _range))
                            return false;
                        uint32 const e = go->GetEntry();
                        return e == GO_DEFIAS_GUNPOWDER || e == GO_DEFIAS_CANNON;
                    }
                };
                std::list<GameObject*> dmGos;
                constexpr float DM_CANNON_RANGE = 25.0f;
                DeadminesCannonObjCheck dmCheck{bot, DM_CANNON_RANGE};
                Acore::GameObjectListSearcher<DeadminesCannonObjCheck> dmSearcher(bot, dmGos, dmCheck);
                Cell::VisitObjects(bot, dmSearcher, DM_CANNON_RANGE);
                for (GameObject* go : dmGos)
                {
                    if (go->GetEntry() == GO_DEFIAS_GUNPOWDER && go->getLootState() == GO_READY &&
                        !bot->HasItemCount(ITEM_DEFIAS_GUNPOWDER, 1))
                    {
                        go->Use(bot);
                        if (!bot->HasItemCount(ITEM_DEFIAS_GUNPOWDER, 1))
                            bot->StoreNewItemInBestSlots(ITEM_DEFIAS_GUNPOWDER, 1);
                        go->SetLootState(GO_JUST_DEACTIVATED);
                        LOG_INFO("playerbots", "[Companion] {} collected Defias Gunpowder (item {}) from keg {}",
                                 bot->GetName(), ITEM_DEFIAS_GUNPOWDER, GO_DEFIAS_GUNPOWDER);
                        break;
                    }
                    if (go->GetEntry() == GO_DEFIAS_CANNON && go->GetGoState() == GO_STATE_READY &&
                        bot->HasItemCount(ITEM_DEFIAS_GUNPOWDER, 1))
                    {
                        bot->DestroyItemCount(ITEM_DEFIAS_GUNPOWDER, 1, true);
                        go->Use(bot);
                        LOG_INFO("playerbots", "[Companion] {} fired Defias Cannon (entry {}) to breach Ironclad Door",
                                 bot->GetName(), GO_DEFIAS_CANNON);
                        break;
                    }
                }
            }
        }
    }

    CompanionClass::SyncStrategies(botAI);   // class play tweaks (CompanionClassStrategy.cpp)
    CompanionGather::SyncStrategies(botAI);  // phase 2: dungeon gathering, fishing weapon guard
}

bool CompanionBotMgr::SendProgressChat(PlayerbotAI* botAI, std::string const& text)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot || !IsGroupedWithOwner(bot))
        return false;   // not grouped: no progress lines

    uint32 now = static_cast<uint32>(GameTime::GetUptime().count());
    uint32 low = bot->GetGUID().GetCounter();
    {
        std::lock_guard<std::mutex> lock(_stateMutex);
        auto it = _lastPartyChat.find(low);
        if (it != _lastPartyChat.end() && now - it->second < sPlayerbotAIConfig.companionPartyChatSeconds)
            return false;
        _lastPartyChat[low] = now;
    }
    return botAI->SayToParty(text);
}

bool CompanionBotMgr::SendMilestone(PlayerbotAI* botAI, std::string const& type, std::string const& text)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot || !IsCompanion(bot))
        return false;

    uint32 now = static_cast<uint32>(GameTime::GetUptime().count());
    std::string key = type + ":" + std::to_string(bot->GetGUID().GetCounter());
    {
        std::lock_guard<std::mutex> lock(_stateMutex);
        auto it = _lastMilestone.find(key);
        if (it != _lastMilestone.end() && now - it->second < sPlayerbotAIConfig.companionMilestoneSeconds)
            return false;
        _lastMilestone[key] = now;
    }

    if (IsGroupedWithOwner(bot))
        return botAI->SayToParty(text);

    Player* owner = FindOwnerOnlineFor(bot);
    if (!owner)
        return false;
    WorldPacket data;
    ChatHandler::BuildChatPacket(data, CHAT_MSG_WHISPER, LANG_UNIVERSAL, bot, nullptr, text);
    owner->SendDirectMessage(&data);
    return true;
}

bool CompanionBotMgr::IsXpCapped(Player const* player) const
{
    if (!player)
        return false;
    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
    CompanionOwnerXpCap::OwnerXpCapConfig const cfg = CurrentXpCapConfig();
    std::lock_guard<std::mutex> lock(_stateMutex);
    return _ownerRegistry.ResolveFastForBot(player->GetName(), player->GetLevel(), nowSec, cfg).xpCapped;
}

Player* CompanionBotMgr::FindOwnerOnline() const
{
    uint32 ownerLow = _ownerLow.load();
    if (!ownerLow)
        return nullptr;
    return ObjectAccessor::FindConnectedPlayer(ObjectGuid::Create<HighGuid::Player>(ownerLow));
}

void CompanionBotMgr::OnCompanionLogout(uint32 lowGuid)
{
    if (!lowGuid)
        return;
    std::lock_guard<std::mutex> lock(_stateMutex);
    // Reset active combat/stationary clocks and escalation stage on logout, while preserving
    // hourly rate-limit & cooldown history so relogging cannot bypass the 3/hr teleport cap.
    if (auto it = _combatStuck.find(lowGuid); it != _combatStuck.end())
        CompanionUnstuckLogic::ResetCombatClockOnLogout(it->second);
    if (auto it = _motionWatch.find(lowGuid); it != _motionWatch.end())
        CompanionUnstuckLogic::ResetStationaryClockOnLogout(it->second);
    CompanionCraft::ClearSessionDisenchants(lowGuid);
}

// Progress-aware combat stuck recovery (Issue #43): never interrupts a long productive fight (e.g. elite/boss)
// while target HP drops below its own best HP or attacker count drops below the lowest seen count; triggers
// bounded recovery only when both total combat time >= CombatStuck.Seconds AND zero progress for >= noProgressLimitSec.
void CompanionBotMgr::CheckCombatStuck(PlayerbotAI* botAI, Player* bot, bool groupedWithOwner, uint32 nowSec)
{
    uint32 const low = bot->GetGUID().GetCounter();
    bool const inCombat = bot->IsAlive() && bot->IsInCombat();
    bool const eligible =
        !groupedWithOwner && !bot->GetGroup() && bot->GetMap() && !bot->GetMap()->Instanceable() && !bot->InBattleground();

    uint32 attackers = 0;
    uint32 maxAttLevel = 0;
    uint64 targetGuid = 0;
    float targetHealthPct = 100.0f;
    if (inCombat)
    {
        bool hasVictim = false;
        if (Unit* victim = bot->GetVictim())
        {
            targetGuid = victim->GetGUID().GetRawValue();
            targetHealthPct = victim->GetHealthPct();
            hasVictim = (targetGuid != 0);
        }
        for (Unit* attacker : bot->getAttackers())
        {
            if (!attacker)
                continue;
            ++attackers;
            maxAttLevel = std::max<uint32>(maxAttLevel, attacker->GetLevel());
            if (!hasVictim)
            {
                // Pick deterministic lowest non-zero GUID across unordered_set<Unit*> so iteration
                // order changes never look like target switches.
                uint64 const attGuid = attacker->GetGUID().GetRawValue();
                if (attGuid != 0 && (targetGuid == 0 || attGuid < targetGuid))
                {
                    targetGuid = attGuid;
                    targetHealthPct = attacker->GetHealthPct();
                }
            }
        }
    }

    CompanionUnstuckLogic::CombatCheckInput cin;
    cin.nowSec = nowSec;
    cin.inCombat = inCombat;
    cin.eligible = sPlayerbotAIConfig.companionCombatStuckEnabled && eligible;
    cin.stuckLimitSec = sPlayerbotAIConfig.companionCombatStuckSeconds;
    cin.noProgressLimitSec = CompanionUnstuckLogic::DEFAULT_COMBAT_NO_PROGRESS_SEC;
    cin.cooldownSec = CompanionUnstuckLogic::DEFAULT_COMBAT_UNSTUCK_COOLDOWN_SEC;
    cin.maxSampleGapSec = std::max<uint32>(CompanionUnstuckLogic::DEFAULT_MAX_SAMPLE_GAP_SEC, 4u * SYNC_INTERVAL_SECONDS);
    cin.targetGuid = targetGuid;
    cin.targetHealthPct = targetHealthPct;
    cin.attackerCount = attackers;

    CompanionUnstuckLogic::CombatDecision cdec;
    {
        std::lock_guard<std::mutex> lock(_stateMutex);
        cdec = CompanionUnstuckLogic::EvaluateCombatStuck(_combatStuck[low], cin);
    }
    if (cdec.action != CompanionUnstuckLogic::CombatAction::Unstuck)
        return;

    if (cdec.unstucksLastHour >= 3)
        LOG_WARN("playerbots", "Companion {}: combat stuck unstuck {} times in the last hour (map={} zone={})",
                 bot->GetName(), cdec.unstucksLastHour, bot->GetMapId(), bot->GetZoneId());

    float const fromX = bot->GetPositionX(), fromY = bot->GetPositionY(), fromZ = bot->GetPositionZ();
    bot->GetThreatMgr().RemoveMeFromThreatLists();
    bot->GetThreatMgr().ClearAllThreat();
    bot->CombatStop(true);

    GraveyardStruct const* grave = sGraveyard->GetClosestGraveyard(bot, bot->GetTeamId());
    bool teleported = false;
    float toX = fromX, toY = fromY, toZ = fromZ;
    if (grave && grave->Map == bot->GetMapId())
    {
        toX = grave->x;
        toY = grave->y;
        toZ = grave->z;
        bot->RemoveAurasWithInterruptFlags(AURA_INTERRUPT_FLAG_TELEPORTED | AURA_INTERRUPT_FLAG_CHANGE_MAP);
        teleported = bot->TeleportTo(grave->Map, toX, toY, toZ, bot->GetOrientation());
    }

    LOG_INFO("playerbots",
             "Companion {}: combat stuck unstuck sec={} noProgress={}s reason={} map={} from={:.1f},{:.1f},{:.1f} "
             "to={:.1f},{:.1f},{:.1f} zone={} attackers={} maxAttLevel={} action={}",
             bot->GetName(), cdec.combatSec, cdec.noProgressSec, cdec.reason, bot->GetMapId(), fromX, fromY, fromZ,
             toX, toY, toZ, bot->GetZoneId(), attackers, maxAttLevel, teleported ? "teleport" : "clear");
    CompanionTelemetry::OnStuck(bot, "combat");
    if (teleported)
        SendMilestone(botAI, "unstuck", "I was stuck in a fight, so I left it and went to the nearest graveyard.");
}

namespace
{
// Linux pressure stall averages (some avg10) when a tick was slow: tells a busy machine from slow companion logic
// (Issue #49). Empty where the kernel does not offer them. Read only on the slow path.
std::string PressureNote()
{
    std::string note;
    for (char const* resource : {"cpu", "memory", "io"})
    {
        std::ifstream file(std::string("/proc/pressure/") + resource);
        std::string kind;
        std::string average;
        if (file >> kind >> average && kind == "some" && average.rfind("avg10=", 0) == 0)
            note += std::string(" psi_") + resource + "=" + average.substr(6);
    }
    return note;
}
}  // namespace

void CompanionBotMgr::TickBot(PlayerbotAI* botAI)
{
    Player* bot = botAI->GetBot();
    if (!bot || !bot->IsInWorld())
        return;

    uint32 now = static_cast<uint32>(GameTime::GetUptime().count());
    if (now < botAI->GetCompanionNextSync())
        return;
    botAI->SetCompanionNextSync(now + SYNC_INTERVAL_SECONDS);

    Player* owner = FindOwnerOnlineFor(bot);
    Group* group = bot->GetGroup();
    // Membership is checked by the owner's GUID, not by his in-world state: a dungeon-finder teleport takes the
    // owner out of the world for a moment, and the companion must not read that as "not grouped".
    uint32 ownerLow = OwnerLowFor(bot);
    bool groupedWithOwner = group && ownerLow && group->IsMember(ObjectGuid::Create<HighGuid::Player>(ownerLow));

    // Combat stuck (G1) runs before the gates below, so the combat clock also runs for grouped companions.
    CheckCombatStuck(botAI, bot, groupedWithOwner, now);

    ApplyLeadStrategies(botAI);

    // Bags full: one milestone (rate limited) so the owner knows the companion is carrying loot it cannot store.
    uint32 freeSlots = 0;
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        if (!bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            ++freeSlots;
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
    {
        Bag* bag = (Bag*)bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot);
        if (!bag)
            continue;
        for (uint32 i = 0; i < bag->GetBagSize(); ++i)
            if (!bag->GetItemByPos(i))
                ++freeSlots;
    }
    if (freeSlots == 0 && groupedWithOwner)
        SendMilestone(botAI, "bags", "My bags are full.");

    if (groupedWithOwner)
    {
        // The owner's group always wins: it ends any lease (no failure, no cooldown), clears pending coop recalls,
        // and clears any solo coop LFG bridge tracking cleanly (NEVER touches owner's own group LFG queue; core
        // LFGGroupScript::OnAddMember already removes any prior solo queue on group join!).
        CompanionBrain::ClearCoopOwnerRecall(bot->GetGUID().GetCounter());
        CompanionBrain::OnCompanionJoinedOwnerGroup(bot->GetGUID().GetCounter());
        CompanionLease::RequestInterrupt(bot, CompanionLease::Interrupt::Group);
        if (botAI->GetCompanionMode() != PlayerbotAI::COMPANION_FOLLOW)
        {
            botAI->SetMaster(owner);
            botAI->ChangeStrategy("+follow,-new rpg,-quest,-gather,-grind,-companion duty,-companion quest", BOT_STATE_NON_COMBAT);
            botAI->SetCompanionMode(PlayerbotAI::COMPANION_FOLLOW);
            CompanionDuty::CompleteDuty(bot->GetGUID().GetCounter(), "cleared: grouped with owner",
                                        CompanionDuty::DutyEnd::Interrupted, "interrupt:group");
        }
        return;
    }

    // Issue #22: On startup, wait for the first world-thread boot DB probe before treating any bot-only non-owner
    // group as a stray (never holds human-led groups!), so pre-existing committed coop groups are adopted safely!
    if (group && !CompanionBrain::IsCoopBootProbeDone())
    {
        bool hasHuman = false;
        for (Group::MemberSlot const& slot : group->GetMemberSlots())
        {
            if (IsAnyOwnerLow(slot.guid.GetCounter()) || !IsCompanionSlot(slot.guid, slot.name))
            {
                hasHuman = true;
                break;
            }
        }
        if (!hasHuman)
            return;
    }

    // Issue #22: Check accepted cooperative group ownership & safe-boundary drain BEFORE checking CoopEnabled()
    // or falling through to stray-group disband! Toggling coop OFF, expiry, owner recall, shift end, or DB/worker
    // outages NEVER arbitrarily disband a committed group mid-pull.
    if (group)
    {
        bool const shiftEnded = !IsScheduledOnline(bot->GetName(), bot);
        bool const ownerInvited =
            (bot->GetGroupInvite() != nullptr && IsAnyOwnerLow(bot->GetGroupInvite()->GetLeaderGUID().GetCounter()));
        CompanionCoopDrain::DrainDecision const drain =
            CompanionBrain::EvaluateCoopDrain(bot, group, shiftEnded, ownerInvited);

        if (drain.action == CompanionCoopDrain::DrainAction::HoldInCombat ||
            drain.action == CompanionCoopDrain::DrainAction::ExitPending)
        {
            // Mid-pull / combat / dead during drain, OR LeaveOrDisbandGroup() recently queued and awaiting
            // actual GroupScript::OnRemoveMember / OnDisband: do NOT fall through to stray-group disband!
            return;
        }
        if (drain.action == CompanionCoopDrain::DrainAction::ExitAtSafeBoundary)
        {
            // Safe boundary reached (or bounded grace deadline expired / exit retry due): mark exit initiated
            // (commitment will be released ONLY when GroupScript::OnRemoveMember / OnDisband confirms actual exit!)
            // and queue native CMSG_GROUP_DISBAND (AzerothCore's LFG removal hook handles LFG dungeon teleport-out!).
            LOG_INFO("playerbots",
                     "[CompanionCoop] {} leaving committed group {} ({}, opp #{}, retry={}, forced_grace={}, lfg_penalty={})",
                     bot->GetName(), group->GetGUID().GetCounter(), drain.outcomeTag, drain.opportunityId,
                     drain.retryExit ? "yes" : "no", drain.forcedByGraceDeadline ? "yes" : "no",
                     drain.expectLfgDeserterPenalty ? "expected" : "none");
            CompanionBrain::MarkCoopExitInitiated(drain.opportunityId, bot->GetGUID().GetCounter(), drain.reason);
            botAI->LeaveOrDisbandGroup();
            return;
        }
    }

    // Phase II (Card II-05, Issues #11, #12, #22): Explicit COMPANION_COOPERATIVE mode for authorized bot-only
    // 5-player dungeon groups. Owner groups ALWAYS take precedence above; bounded partial assembly is permitted
    // without granting cooperative dungeon control; arbitrary, expired, mismatched, raid, or unrecognized groups
    // are disbanded below.
    if (group && CompanionBrain::CoopEnabled())
    {
        bool assemblyInProgress = false;
        std::string coopReason;
        CompanionCoopAuth::NativeGroupSnapshot snap = BuildCoopGroupSnapshot(*this, group);
        if (CompanionBrain::AuthorizeCoopGroup(bot, snap, /*allowQueueBind=*/true, &assemblyInProgress, &coopReason))
        {
            CompanionLease::RequestInterrupt(bot, CompanionLease::Interrupt::Group);
            uint32 const botLow = bot->GetGUID().GetCounter();
            uint64 oppId = 0;
            uint32 targetMap = 0;
            uint32 boundGroupId = 0;
            bool const isBoundMember =
                CompanionBrain::IsAuthorizedCoopMember(botLow, oppId, targetMap, boundGroupId);

            // Issue #21: Evaluate full cooperative dungeon lifecycle (readiness, dynamic leader/master failover,
            // boss completion + loot grace, bounded wipe/stall abort, and native LFG exit/return).
            // P0-2 & P2-1: Only invoke lifecycle when bound with non-zero oppId & targetMap AND matching boundGroupId!
            uint32 const curGroupId = group->GetGUID().GetCounter();
            CompanionCoopLifecycle::MemberControlDecision ldec;
            if (isBoundMember && oppId != 0 && targetMap != 0 &&
                (boundGroupId == 0 || boundGroupId == curGroupId))
            {
                uint32 tankLeadGuid = 0;
                if (bot->GetMap() && bot->GetMap()->IsNonRaidDungeon())
                {
                    if (Player* tankLead = CompanionLead::GroupLead(group, bot))
                    {
                        if (tankLead->GetMap() == bot->GetMap() && tankLead->IsAlive())
                            tankLeadGuid = tankLead->GetGUID().GetCounter();
                    }
                }
                ldec = CompanionBrain::EvaluateCoopLifecycleMember(bot, group, oppId, targetMap, tankLeadGuid);
            }

            if (ldec.action == CompanionCoopLifecycle::MemberAction::ExitCompleted ||
                ldec.action == CompanionCoopLifecycle::MemberAction::ExitAborted)
            {
                LOG_INFO("playerbots",
                         "[CompanionCoop] {} exiting cooperative group {} (opp #{}, outcome={}, reason={})",
                         bot->GetName(), group->GetGUID().GetCounter(), ldec.opportunityId, ldec.outcomeState,
                         ldec.outcomeReason);
                // Native CMSG_GROUP_DISBAND -> LFGGroupScript::OnRemoveMember -> TeleportToEntryPoint()!
                botAI->LeaveOrDisbandGroup();
                return;
            }

            // The dungeon finder teleports once, when the group forms, and refuses a member who is fighting, dead or
            // falling at that moment. Nothing else asked again, so that member stayed outside until entry_timeout.
            if (ldec.opportunityId != 0 && ldec.phase == CompanionCoopLifecycle::RunPhase::WaitingForGroupEntry &&
                group->isLFGGroup() && bot->GetMapId() != targetMap && bot->IsAlive() && !bot->IsInCombat() &&
                !bot->IsFalling() && !bot->IsBeingTeleported())
            {
                static std::mutex retryMutex;
                static std::unordered_map<uint32, uint32> lastTry;
                uint32 const nowMs = getMSTime();
                bool due = false;
                {
                    std::lock_guard<std::mutex> lock(retryMutex);
                    uint32& last = lastTry[botLow];
                    if (!last)
                        last = nowMs;  // first sight: give the original teleport time to happen
                    else if (getMSTimeDiff(last, nowMs) >= 10000)
                    {
                        last = nowMs;
                        due = true;
                    }
                }
                if (due)
                {
                    LOG_INFO("playerbots", "[CompanionCoop] {} still outside dungeon map {}, asking to teleport (opp #{})",
                             bot->GetName(), targetMap, ldec.opportunityId);
                    WorldPacket* packet = new WorldPacket(CMSG_LFG_TELEPORT);
                    *packet << false;  // false = into the dungeon
                    bot->GetSession()->QueuePacket(packet);
                }
            }

            // P0-2: If not yet bound or lifecycle returned Ignore, fall back cleanly to native group leader without
            // assigning +follow to everyone or churning strategies!
            bool const useLifecycle = (ldec.action == CompanionCoopLifecycle::MemberAction::ContinueRun &&
                                       ldec.effectiveLeaderGuid != 0);
            uint32 const effLeaderGuid =
                useLifecycle ? ldec.effectiveLeaderGuid : group->GetLeaderGUID().GetCounter();
            bool const isEffLeader = (effLeaderGuid != 0 && effLeaderGuid == botLow);
            bool const wantStay = useLifecycle && ldec.wantStayRegroup;
            bool const wantFollow =
                !wantStay && (useLifecycle ? ldec.wantFollowStrategy : (!isEffLeader && effLeaderGuid != 0));

            // Dynamic leader/follower strategy & master sync on EVERY tick (handles leader change/loss cleanly,
            // eliminates conflicting solo movement, and keeps +loot active for real boss/quest drops!).
            bool const enteringCoop = (botAI->GetCompanionMode() != PlayerbotAI::COMPANION_COOPERATIVE);
            bool const hasFollow = botAI->HasStrategy("follow", BOT_STATE_NON_COMBAT);
            bool const hasStay = botAI->HasStrategy("stay", BOT_STATE_NON_COMBAT);
            bool const hasSoloDrift = botAI->HasStrategy("new rpg", BOT_STATE_NON_COMBAT) ||
                                      botAI->HasStrategy("quest", BOT_STATE_NON_COMBAT) ||
                                      botAI->HasStrategy("gather", BOT_STATE_NON_COMBAT) ||
                                      botAI->HasStrategy("grind", BOT_STATE_NON_COMBAT) ||
                                      botAI->HasStrategy("companion duty", BOT_STATE_NON_COMBAT) ||
                                      botAI->HasStrategy("companion quest", BOT_STATE_NON_COMBAT) ||
                                      !botAI->HasStrategy("loot", BOT_STATE_NON_COMBAT);

            if (enteringCoop || (useLifecycle && ldec.leaderChanged) || hasSoloDrift || (hasFollow != wantFollow) ||
                (hasStay != wantStay))
            {
                if (wantStay)
                    botAI->ChangeStrategy(
                        "+stay,-follow,-new rpg,-quest,-gather,-grind,-companion duty,-companion quest,+loot",
                        BOT_STATE_NON_COMBAT);
                else if (wantFollow)
                    botAI->ChangeStrategy(
                        "+follow,-stay,-new rpg,-quest,-gather,-grind,-companion duty,-companion quest,+loot",
                        BOT_STATE_NON_COMBAT);
                else
                    botAI->ChangeStrategy(
                        "-follow,-stay,-new rpg,-quest,-gather,-grind,-companion duty,-companion quest,+loot",
                        BOT_STATE_NON_COMBAT);
            }
            if (enteringCoop)
            {
                botAI->SetCompanionMode(PlayerbotAI::COMPANION_COOPERATIVE);
                CompanionDuty::CompleteDuty(botLow, "cleared: cooperative dungeon group",
                                            CompanionDuty::DutyEnd::Interrupted, "interrupt:coop_group");
            }
            if (isEffLeader)
            {
                if (botAI->GetMaster() != nullptr)
                    botAI->SetMaster(nullptr);
            }
            else if (effLeaderGuid != 0)
            {
                ObjectGuid const leadObjGuid = ObjectGuid::Create<HighGuid::Player>(effLeaderGuid);
                Player* effLeader = ObjectAccessor::GetPlayer(*bot, leadObjGuid);
                if (!effLeader)
                    effLeader = ObjectAccessor::FindConnectedPlayer(leadObjGuid);
                if (effLeader && effLeader != bot && botAI->GetMaster() != effLeader)
                    botAI->SetMaster(effLeader);
            }
            return;
        }
        if (assemblyInProgress)
        {
            // Bounded proposal-to-group assembly transition (or queued world-thread DB bind): keep group intact
            // while waiting for exact full roster confirmation, without granting cooperative dungeon control yet.
            return;
        }
        if (coopReason != "not_authorized_member")
            LOG_WARN("playerbots", "[Companion] {} coop group {} rejected ({})", bot->GetName(),
                     group->GetGUID().GetCounter(), coopReason);
    }

    // Not with the owner (and not in an authorized cooperative group): any stray group ends.
    if (group)
    {
        LOG_WARN("playerbots", "[Companion] {} left its group: owner {} not a member (owner online: {})",
                 bot->GetName(), ownerLow, owner ? "yes" : "no");
        botAI->LeaveOrDisbandGroup();
    }

    // Solo-dungeon strand recovery (#256): if a companion remains stranded solo inside a dungeon
    // for 90+ continuous seconds with no online human owner in the same dungeon (e.g. after a mid-run
    // restart or disband, while preserving a 90s grace window if the owner is re-forming a group inside),
    // return cleanly to homebind so it never blocks RDF forever.
    {
        uint32 const low = bot->GetGUID().GetCounter();
        bool const soloInDungeon = !group && bot->IsAlive() && !bot->IsInCombat() && !bot->IsBeingTeleported() &&
                                   bot->GetMap() && bot->GetMap()->IsNonRaidDungeon() &&
                                   (!owner || !owner->IsInWorld() || owner->GetMapId() != bot->GetMapId());
        uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
        bool due = false;
        {
            static std::unordered_map<uint32, uint32> sSoloDungeonSinceSec;
            static std::unordered_map<uint32, uint32> sLastHomebindSec;
            std::lock_guard<std::mutex> lock(_stateMutex);
            if (!soloInDungeon)
            {
                sSoloDungeonSinceSec.erase(low);
            }
            else
            {
                auto [sit, inserted] = sSoloDungeonSinceSec.emplace(low, nowSec);
                if (!inserted && nowSec - sit->second >= 90)
                {
                    auto lit = sLastHomebindSec.find(low);
                    if (lit == sLastHomebindSec.end() || nowSec - lit->second >= 30)
                    {
                        sLastHomebindSec[low] = nowSec;
                        due = true;
                    }
                }
            }
            if (sLastHomebindSec.size() > 128)
                sLastHomebindSec.clear();
        }
        if (due)
        {
            LOG_INFO("playerbots", "[Companion] {} stranded solo in dungeon map {} for 90s+ — returning to homebind",
                     bot->GetName(), bot->GetMapId());
            bot->TeleportTo(bot->m_homebindMapId, bot->m_homebindX, bot->m_homebindY, bot->m_homebindZ,
                            bot->GetOrientation());
            return;
        }
    }

    // Lab hold (#284, opt-in): a companion whose shift group is listed in AiPlayerbot.Companion.LabHold.ShiftGroups
    // stands still while ungrouped: no duties, quests, gathering, grinding or roaming, and no unstuck teleports. A test
    // party then starts every run where and as it was left. Queueing is unaffected: native LFG joins are sent from
    // CompanionBrain::TickCoopLfgOnWorldThread, and a grouped bot never reaches this point. The coop path strips
    // "stay" again when the group forms.
    if (IsLabHeld(bot->GetName()))
    {
        bool const drift = botAI->HasStrategy("new rpg", BOT_STATE_NON_COMBAT) ||
                           botAI->HasStrategy("quest", BOT_STATE_NON_COMBAT) ||
                           botAI->HasStrategy("gather", BOT_STATE_NON_COMBAT) ||
                           botAI->HasStrategy("grind", BOT_STATE_NON_COMBAT) ||
                           botAI->HasStrategy("companion duty", BOT_STATE_NON_COMBAT) ||
                           botAI->HasStrategy("companion quest", BOT_STATE_NON_COMBAT) ||
                           botAI->HasStrategy("follow", BOT_STATE_NON_COMBAT) ||
                           !botAI->HasStrategy("stay", BOT_STATE_NON_COMBAT);
        if (drift)
        {
            LOG_INFO("playerbots", "Companion {}: lab hold, duties off while ungrouped", bot->GetName());
            botAI->ChangeStrategy("-follow,-new rpg,-quest,-gather,-grind,-companion duty,-companion quest,+stay",
                                  BOT_STATE_NON_COMBAT);
        }
        botAI->SetCompanionMode(PlayerbotAI::COMPANION_AUTONOMY);
        if (botAI->GetMaster() != owner)
            botAI->SetMaster(owner);
        return;
    }

    // Autonomy keeps the owner as master while the owner is online, so the owner's "summon" and whispered commands
    // still reach the bot. Always heal strategy drift too (e.g. if ResetStrategies() or an earlier "stay"/"follow"
    // whisper stripped companion duty / companion quest / new rpg while the bot is ungrouped in autonomy mode).
    bool const needsAutonomyFix =
        (botAI->GetCompanionMode() != PlayerbotAI::COMPANION_AUTONOMY) ||
        !botAI->HasStrategy("companion duty", BOT_STATE_NON_COMBAT) ||
        !botAI->HasStrategy("companion quest", BOT_STATE_NON_COMBAT) ||
        !botAI->HasStrategy("new rpg", BOT_STATE_NON_COMBAT) ||
        botAI->HasStrategy("follow", BOT_STATE_NON_COMBAT) ||
        botAI->HasStrategy("stay", BOT_STATE_NON_COMBAT);
    if (needsAutonomyFix)
    {
        if (botAI->GetCompanionMode() == PlayerbotAI::COMPANION_AUTONOMY)
            LOG_INFO("playerbots",
                     "Companion {}: restored drifted autonomy strategies (-follow,-stay,+new rpg,+companion duty,+companion quest)",
                     bot->GetName());
        botAI->ChangeStrategy("-follow,-stay,+new rpg,+quest,+loot,+gather,+grind,+companion duty,+companion quest",
                              BOT_STATE_NON_COMBAT);
        botAI->SetCompanionMode(PlayerbotAI::COMPANION_AUTONOMY);
    }
    if (botAI->GetMaster() != owner)
        botAI->SetMaster(owner);

    // Progress-aware motionless-companion unstuck watchdog (Issue #43):
    // - Hard-resets on grouped/owner, flight, physical transport/teleport, combat, death, instance, or LFG queue.
    // - Pauses (preserving Stage 1 escalation, capped at 2 * idleLimit) on casting, craft/fish, errand duties
    //   when within 15yd of the target NPC/object, inn rest, or active KeepAlive waits (never "travel"!).
    // - Escalates Stage 1 SoftReset -> Stage 2 EmergencyTeleport with a rolling 3/hr teleport cap that survives relog.
    if (bot->IsInWorld() && bot->GetMap())
    {
        uint32 const low = bot->GetGUID().GetCounter();
        uint32 const nowSec = static_cast<uint32>(GameTime::GetGameTime().count());
        uint32 const idleLimit = std::max<uint32>(180u, _idleUnstuckSeconds.load());
        std::string const activeDuty = CompanionDuty::ActiveName(low);
        CompanionLease::Info const curLease = CompanionLease::Current(low);
        bool const activeKeepAliveWait =
            curLease.active && curLease.lastProgressSec > 0 && nowSec <= curLease.lastProgressSec + 60;
        bool const restingAtInn =
            bot->HasFlag(PLAYER_FLAGS, PLAYER_FLAGS_RESTING) && bot->getStandState() == UNIT_STAND_STATE_SIT;
        bool const stationaryWorkDuty = (activeDuty == "craft" || activeDuty == "fish");
        bool const isErrandDuty = (activeDuty == "bank" || activeDuty == "train" || activeDuty == "sell" ||
                                   activeDuty == "repair" || activeDuty == "mail");
        bool const atErrandTarget =
            isErrandDuty && curLease.active && curLease.dest.mapId == bot->GetMapId() &&
            bot->GetDistance2d(curLease.dest.x, curLease.dest.y) <= 15.0f;

        CompanionUnstuckLogic::StationaryCheckInput sin;
        sin.nowSec = nowSec;
        sin.mapId = bot->GetMapId();
        sin.x = bot->GetPositionX();
        sin.y = bot->GetPositionY();
        sin.idleLimitSec = idleLimit;
        sin.maxSampleGapSec = std::max<uint32>(CompanionUnstuckLogic::DEFAULT_MAX_SAMPLE_GAP_SEC, 4u * SYNC_INTERVAL_SECONDS);
        sin.alive = bot->IsAlive();
        sin.inCombat = bot->IsInCombat();
        sin.inInstance = bot->GetMap()->Instanceable();
        sin.grouped = (bot->GetGroup() != nullptr || IsGroupedWithOwner(bot));
        sin.inFlight = bot->IsInFlight();
        sin.onTransport = (bot->GetTransport() != nullptr || bot->IsBeingTeleported());
        sin.isCasting = bot->IsNonMeleeSpellCast(false);
        sin.legitStationaryDuty = (stationaryWorkDuty || atErrandTarget || restingAtInn || activeKeepAliveWait);
        sin.inLfgQueue = CompanionBrain::IsCoopLfgTrackedBot(low);

        CompanionUnstuckLogic::StationaryDecision sdec;
        {
            std::lock_guard<std::mutex> lock(_stateMutex);
            sdec = CompanionUnstuckLogic::EvaluateStationaryUnstuck(_motionWatch[low], sin);
        }

        if (sdec.action == CompanionUnstuckLogic::StationaryAction::SoftReset ||
            sdec.action == CompanionUnstuckLogic::StationaryAction::EmergencyTeleport ||
            sdec.action == CompanionUnstuckLogic::StationaryAction::LoopGuardSoftReset)
        {
            CompanionTelemetry::OnStuck(bot, "idle");
            if (bot->GetVehicle())
                bot->ExitVehicle();
            uint32 stuckQuest = 0;
            if (auto const* doing = std::get_if<NewRpgInfo::DoQuest>(&botAI->rpgInfo.data))
                stuckQuest = doing->questId;
            if (!stuckQuest && curLease.active && curLease.owner.rfind("quest:", 0) == 0)
                stuckQuest = static_cast<uint32>(std::strtoul(curLease.owner.c_str() + 6, nullptr, 10));
            if (stuckQuest)
            {
                CompanionQuest::NoteStuck(low, stuckQuest);
                LOG_INFO("playerbots", "Companion {}: idle-unstuck skips quest {} for 6h", bot->GetName(), stuckQuest);
            }
            bot->StopMoving();
            bot->GetMotionMaster()->Clear();
            bot->SetStandState(UNIT_STAND_STATE_STAND);
            botAI->rpgInfo.ChangeToIdle();
            botAI->Reset(true);
            CompanionDuty::CompleteDuty(low, "cleared: idle-unstuck", CompanionDuty::DutyEnd::Interrupted,
                                        "idle-unstuck");
            CompanionLease::End(low, "", "idle-unstuck", CompanionLease::Outcome::Neutral);

            if (sdec.action == CompanionUnstuckLogic::StationaryAction::SoftReset)
            {
                LOG_INFO("playerbots",
                         "Companion {}: idle-unstuck stage=soft-reset reason={} motionless={}s at map={} ({:.1f},{:.1f})",
                         bot->GetName(), sdec.reason, sdec.stuckForSec, bot->GetMapId(), bot->GetPositionX(),
                         bot->GetPositionY());
            }
            else if (sdec.action == CompanionUnstuckLogic::StationaryAction::LoopGuardSoftReset)
            {
                LOG_WARN("playerbots",
                         "Companion {}: idle-unstuck stage=loop-guard-soft-reset reason={} teleportsLastHour={} motionless={}s at map={} ({:.1f},{:.1f})",
                         bot->GetName(), sdec.reason, sdec.teleportsLastHour, sdec.stuckForSec, bot->GetMapId(),
                         bot->GetPositionX(), bot->GetPositionY());
            }
            else
            {
                bool const hasHome = (bot->m_homebindMapId != MAPID_INVALID);
                bool const alreadyHome = hasHome && (bot->GetMapId() == bot->m_homebindMapId) &&
                                         (bot->GetDistance2d(bot->m_homebindX, bot->m_homebindY) <= 15.0f);
                if (hasHome && !alreadyHome)
                {
                    LOG_INFO("playerbots",
                             "Companion {}: idle-unstuck stage=teleport reason={} motionless={}s at map={} ({:.1f},{:.1f}) -> homebind map={} ({:.1f},{:.1f})",
                             bot->GetName(), sdec.reason, sdec.stuckForSec, bot->GetMapId(), bot->GetPositionX(),
                             bot->GetPositionY(), bot->m_homebindMapId, bot->m_homebindX, bot->m_homebindY);
                    bot->RemoveAurasWithInterruptFlags(AURA_INTERRUPT_FLAG_TELEPORTED | AURA_INTERRUPT_FLAG_CHANGE_MAP);
                    if (bot->TeleportTo(bot->m_homebindMapId, bot->m_homebindX, bot->m_homebindY, bot->m_homebindZ, 0.0f))
                        CompanionLease::ClearStallCooldownsOnTeleport(low);
                    return;
                }
                if (GraveyardStruct const* grave = sGraveyard->GetClosestGraveyard(bot, bot->GetTeamId()))
                {
                    bool const graveDistinct = (grave->Map != bot->GetMapId()) ||
                                               (bot->GetDistance2d(grave->x, grave->y) > 15.0f);
                    if (graveDistinct)
                    {
                        LOG_INFO("playerbots",
                                 "Companion {}: idle-unstuck stage=teleport reason={} motionless={}s at map={} ({:.1f},{:.1f}) -> graveyard map={} ({:.1f},{:.1f})",
                                 bot->GetName(), sdec.reason, sdec.stuckForSec, bot->GetMapId(), bot->GetPositionX(),
                                 bot->GetPositionY(), grave->Map, grave->x, grave->y);
                        bot->RemoveAurasWithInterruptFlags(AURA_INTERRUPT_FLAG_TELEPORTED | AURA_INTERRUPT_FLAG_CHANGE_MAP);
                        if (bot->TeleportTo(grave->Map, grave->x, grave->y, grave->z, 0.0f))
                            CompanionLease::ClearStallCooldownsOnTeleport(low);
                        return;
                    }
                }
                LOG_INFO("playerbots",
                         "Companion {}: idle-unstuck stage=teleport-fallback-reset reason={} motionless={}s at map={} ({:.1f},{:.1f})",
                         bot->GetName(), sdec.reason, sdec.stuckForSec, bot->GetMapId(), bot->GetPositionX(),
                         bot->GetPositionY());
                return;
            }
        }
    }

    // Lease first (combat / death pause, resume, stall, timeout), then the duty pick that may take a new lease.
    uint32 const s0 = getMSTime();
    CompanionLease::Tick(botAI);
    uint32 const s1 = getMSTime();
    CompanionTrip::CombatTick(botAI);   // mounted-in-combat safety net, "trip combat end" log
    uint32 const s2 = getMSTime();
    CompanionDuty::Evaluate(botAI);
    uint32 const s3 = getMSTime();
    // Quest project (quests before grinding, trips to other zones, mount): decides while no duty runs.
    CompanionQuest::Evaluate(botAI);
    CompanionLife::TickBot(botAI);
    uint32 const s4 = getMSTime();
    uint32 const tot = getMSTimeDiff(s0, s4);
    if (tot >= 200)
        LOG_WARN("playerbots", "[SlowTickBot] {} total={}ms lease={}ms combat={}ms duty={}ms quest={}ms{}",
                 bot->GetName(), tot, getMSTimeDiff(s0, s1), getMSTimeDiff(s1, s2), getMSTimeDiff(s2, s3),
                 getMSTimeDiff(s3, s4), PressureNote());
}

void CompanionBotMgr::EnsureClassSpells(Player* player)
{
    if (!player)
        return;

    uint32 classMask = 1u << (player->getClass() - 1);
    for (ClassQuest const& entry : _classQuests)
    {
        if (!(entry.classMask & classMask) || entry.minLevel > player->GetLevel())
            continue;

        // A reward spell that teaches other spells (SPELL_EFFECT_LEARN_SPELL) grants those spells. Otherwise the
        // reward spell is itself the class ability.
        std::vector<uint32> spells;
        if (SpellInfo const* info = sSpellMgr->GetSpellInfo(entry.rewardSpell))
        {
            for (auto const& effect : info->GetEffects())
                if (effect.Effect == SPELL_EFFECT_LEARN_SPELL && effect.TriggerSpell)
                    spells.push_back(effect.TriggerSpell);
        }
        if (spells.empty())
            spells.push_back(entry.rewardSpell);

        for (uint32 spellId : spells)
        {
            if (player->HasSpell(spellId))
            {
                LOG_DEBUG("playerbots", "Companion {} class quest {}: spell {} already known", player->GetName(),
                          entry.questId, spellId);
                continue;
            }
            player->learnSpell(spellId);
            LOG_INFO("playerbots", "Companion {} class quest {}: spell {} taught", player->GetName(), entry.questId,
                     spellId);
        }

        // Mark the quest rewarded so the bot never tries to do it.
        if (!player->GetQuestRewardStatus(entry.questId))
        {
            if (player->GetQuestStatus(entry.questId) != QUEST_STATUS_NONE)
                player->RemoveActiveQuest(entry.questId, false);
            player->SetRewardedQuest(entry.questId);
            LOG_INFO("playerbots", "Companion {} class quest {} marked rewarded", player->GetName(), entry.questId);
        }
    }

    // Class-quest item/pet essentials that EnsureClassSpells' spell-only loop does not grant:
    // 1. All Companion Shamans: stock WotLK elemental totem relics at their class-quest level milestones.
    if (player->getClass() == CLASS_SHAMAN)
    {
        struct TotemMilestone { uint8 minLevel; uint32 itemId; };
        static constexpr TotemMilestone kTotems[] = {
            {4, 5175},   // Earth Totem (Call of Earth)
            {10, 5176},  // Fire Totem (Call of Fire)
            {20, 5177},  // Water Totem (Call of Water)
            {30, 5178},  // Air Totem (Call of Air)
        };
        for (auto const& t : kTotems)
        {
            if (player->GetLevel() >= t.minLevel && !player->HasItemCount(t.itemId, 1, true))
            {
                if (player->StoreNewItemInBestSlots(t.itemId, 1))
                {
                    LOG_INFO("playerbots", "Companion {} class totem provisioned: item={} (lvl={})",
                             player->GetName(), t.itemId, player->GetLevel());
                }
            }
        }
    }

    // 2. All Companion Hunters (lvl >= 10): if Call Pet (883) is known and no active/stabled/DB pet exists,
    // provision a level-appropriate tameable beast via stock PlayerbotFactory::InitPet().
    if (player->getClass() == CLASS_HUNTER && player->GetLevel() >= 10 && player->HasSpell(883) &&
        !player->GetPet() && player->GetTemporaryUnsummonedPetNumber() == 0 &&
        !(player->GetPetStable() && player->GetPetStable()->CurrentPet))
    {
        // Guard against replacing a dead/dismissed pet on level-up: only provision if character_pet has 0 rows.
        QueryResult petCheck = CharacterDatabase.Query("SELECT 1 FROM character_pet WHERE owner = {} LIMIT 1",
                                                       player->GetGUID().GetCounter());
        if (!petCheck)
        {
            PlayerbotFactory factory(player, player->GetLevel());
            factory.InitPet();
            factory.InitPetTalents();
            if (player->GetPet() || (player->GetPetStable() && player->GetPetStable()->CurrentPet))
            {
                LOG_INFO("playerbots", "Companion {} starter Hunter pet provisioned (lvl={})",
                         player->GetName(), player->GetLevel());
            }
        }
    }

    // 3. All Companion Enchanters: ensure stock WotLK Apprentice Enchanting auto-learned starter spells
    // (Enchant Bracer - Minor Health 7418, Enchant Chest - Minor Health 7420, Runed Copper Rod 7421,
    // Disenchant 13262) are present when SKILL_ENCHANTING was granted without LearnDefaultSkill.
    if (player->HasSkill(SKILL_ENCHANTING))
    {
        static constexpr uint32 kEnchantStarterSpells[] = {7418, 7420, 7421, 13262};
        for (uint32 spellId : kEnchantStarterSpells)
        {
            if (!player->HasSpell(spellId))
            {
                player->learnSpell(spellId);
                LOG_INFO("playerbots", "Companion {} starter Enchanting spell {} taught", player->GetName(), spellId);
            }
        }
    }
}

void CompanionBotMgr::LogMemoryStats()
{
    CompanionMemStatsLogic::WorldMemCounts w;
    {
        HashMapHolder<Player>::MapType const& players = ObjectAccessor::GetPlayers();
        for (auto const& kv : players)
        {
            Player* p = kv.second;
            if (!p || !p->IsInWorld())
                continue;
            if (GET_PLAYERBOT_AI(p) != nullptr)
                ++w.bots;
            else
                ++w.humans;
        }
    }
    sMapMgr->DoForAllMaps([&](Map* map) {
        if (!map)
            return;
        ++w.maps;
        std::size_t const g = map->GetLoadedGridsCount();
        w.gridsLoaded += g;
        if (map->Instanceable())
            w.gridsInstance += g;
        else
            w.gridsContinent += g;
        w.creatures += map->GetObjectsStore().Size<Creature>();
        w.gameobjects += map->GetObjectsStore().Size<GameObject>();
    });

    CompanionMemStatsLogic::StatList stats;
    stats.reserve(96);
    {
        std::lock_guard<std::mutex> lk(_stateMutex);
        stats.emplace_back("mgr_sched", _schedules.size());
        stats.emplace_back("mgr_labhold", _labHoldGroups.size());
        stats.emplace_back("mgr_leadmode", _leadMode.size());
        stats.emplace_back("mgr_combat", _lastGroupCombat.size());
        stats.emplace_back("mgr_chat", _lastPartyChat.size());
        stats.emplace_back("mgr_milestone", _lastMilestone.size());
        stats.emplace_back("mgr_stuck", _combatStuck.size());
        stats.emplace_back("mgr_motion", _motionWatch.size());
    }
    {
        std::lock_guard<std::mutex> lk(_spotLogMutex);
        stats.emplace_back("mgr_spotlog", _lastSpotChoice.size());
    }
    {
        std::lock_guard<std::mutex> lk(_questEventMutex);
        stats.emplace_back("mgr_qaccept", _lastAccept.size());
        stats.emplace_back("mgr_qturnin", _lastTurnIn.size());
    }
    stats.emplace_back("mgr_names", _names.size());
    stats.emplace_back("mgr_qgivers", _questGiverSpots.size());
    stats.emplace_back("mgr_qenders", _questEnderSpots.size());
    stats.emplace_back("mgr_zones", _zoneLevels.size());
    stats.emplace_back("mgr_coarse", _coarseZoneGrid.size());

    CompanionLease::AppendMemStats(stats);
    CompanionLead::AppendMemStats(stats);
    CompanionTelemetry::AppendMemStats(stats);
    CompanionBrain::AppendMemStats(stats);
    CompanionCraft::AppendMemStats(stats);
    CompanionDuty::AppendMemStats(stats);
    CompanionLife::AppendMemStats(stats);
    CompanionQuest::AppendMemStats(stats);
    CompanionRoute::AppendMemStats(stats);
    CompanionTransport::AppendMemStats(stats);
    CompanionTrip::AppendMemStats(stats);
    CompanionGather::AppendMemStats(stats);
    CompanionClass::AppendMemStats(stats);
    CompanionMail::AppendMemStats(stats);
    GuildBankAction::AppendMemStats(stats);

    LOG_INFO("playerbots", "{}", CompanionMemStatsLogic::FormatMemStatsLine(w, stats));
}
