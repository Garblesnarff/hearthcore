/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "CompanionTrip.h"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <list>
#include <mutex>
#include <string>
#include <unordered_map>

#include "CellImpl.h"
#include "CompanionBotMgr.h"
#include "CompanionLease.h"
#include "CompanionQuest.h"
#include "CompanionTripAvoidLogic.h"
#include "Config.h"
#include "Creature.h"
#include "DBCStores.h"
#include "GridNotifiers.h"
#include "GridNotifiersImpl.h"
#include "Group.h"
#include "Log.h"
#include "LootMgr.h"
#include "Map.h"
#include "ObjectAccessor.h"
#include "ObjectMgr.h"
#include "PathGenerator.h"
#include "Player.h"
#include "PlayerbotAI.h"
#include "PlayerbotAIConfig.h"
#include "Playerbots.h"
#include "QuestDef.h"
#include "SpellAuraDefines.h"
#include "SpellAuraEffects.h"
#include "SpellAuras.h"
#include "SpellInfo.h"
#include "Timer.h"

namespace
{
constexpr uint32 CONFIG_REFRESH_MS = 10000;
constexpr uint32 DAZE_SPELL = 1604;             // "Dazed": Unit::DealMeleeDamage daze roll
constexpr uint32 CAUSE_WINDOW_MS = 1000;        // dismount cause: last hit / last hostile aura within 1 s
constexpr uint32 HIT_WINDOW_MS = 3000;          // "still hitting": dealt damage within 3 s (or in melee range)
constexpr uint32 QUEST_VERDICT_MS = 2000;       // an attacker's quest-mob verdict (quest-log scan) is reused this long
constexpr uint32 ASSIST_LOG_MS = 10000;         // assist refusal log, per companion
constexpr float AVOID_MOVE_YARDS = 5.0f;        // stuck: this much real movement ...
constexpr uint32 AVOID_STUCK_MS = 4000;         // ... within this time
constexpr uint8 AVOID_NONE = 0;
constexpr uint8 AVOID_RIDING = 1;
constexpr uint8 AVOID_FOUGHT = 2;               // latched until out of combat

struct Switches
{
    uint32 atMs = 0;
    bool loaded = false;
    bool peace = true;
    bool approach = true;
    bool questLoot = false;
    bool combatDismount = true;
    float questYards = 30.0f;
    bool avoid = true;
    float avoidMinHealthPct = 50.0f;
    uint32 avoidCaughtSeconds = 10;
    uint32 avoidMaxAttackers = 3;
    uint32 avoidMaxLevelAbove = 4;
    float avoidHubStopYards = 60.0f;
    float avoidPlayerStopYards = 45.0f;
    bool avoidStopOnElite = true;
    bool noAssist = true;
    bool dismountLog = true;
};

std::mutex gSwitchMutex;
Switches gSwitches;

Switches ReadSwitches()
{
    uint32 const now = getMSTime();
    std::lock_guard<std::mutex> lock(gSwitchMutex);
    if (!gSwitches.loaded || getMSTimeDiff(gSwitches.atMs, now) >= CONFIG_REFRESH_MS)
    {
        gSwitches.peace = sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.TripPeace.Enabled", true, false);
        gSwitches.questYards = sConfigMgr->GetOption<float>("AiPlayerbot.Companion.TripPeace.QuestYards", 30.0f, false);
        gSwitches.questLoot = sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.TripPeace.QuestLoot", false, false);
        gSwitches.approach = sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.DutyApproach.Enabled", true, false);
        gSwitches.combatDismount =
            sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.CombatDismount.Enabled", true, false);
        gSwitches.avoid = sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.TripAvoid.Enabled", true, false);
        gSwitches.avoidMinHealthPct =
            sConfigMgr->GetOption<float>("AiPlayerbot.Companion.TripAvoid.MinHealthPct", 50.0f, false);
        gSwitches.avoidCaughtSeconds =
            sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.TripAvoid.CaughtSeconds", 10, false);
        gSwitches.avoidMaxAttackers =
            sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.TripAvoid.MaxAttackers", 3, false);
        gSwitches.avoidMaxLevelAbove =
            sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.TripAvoid.MaxLevelAbove", 4, false);
        gSwitches.avoidHubStopYards =
            sConfigMgr->GetOption<float>("AiPlayerbot.Companion.TripAvoid.HubStopYards", 60.0f, false);
        gSwitches.avoidPlayerStopYards =
            sConfigMgr->GetOption<float>("AiPlayerbot.Companion.TripAvoid.PlayerStopYards", 45.0f, false);
        gSwitches.avoidStopOnElite =
            sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.TripAvoid.StopOnElite", true, false);
        gSwitches.noAssist = sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.TripAvoid.NoAssist", true, false);
        gSwitches.dismountLog = sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.DismountLog", true, false);
        gSwitches.atMs = now;
        gSwitches.loaded = true;
    }
    return gSwitches;
}

// Per companion: the trip-combat state of the current fight plus the last hits and hostile aura (dismount cause).
struct TripLogState
{
    ObjectGuid lastTarget;
    uint32 lastMountBlockMs = 0;
    uint32 lastAssistLogMs = 0;
    uint32 fightStartMs = 0;   // 0 = no fight tracked
    bool fightMounted = false;
    uint32 fightDismounts = 0;
    // Trip combat avoidance (ride-through) for the current fight.
    uint8 avoid = AVOID_NONE;
    uint32 avoidStartMs = 0;
    uint32 avoidMoveMs = 0;    // last time the companion had moved AVOID_MOVE_YARDS from (avoidX, avoidY)
    float avoidX = 0.0f;
    float avoidY = 0.0f;
    uint32 proximityScanMs = 0;
    bool cachedNearHub = false;
    bool cachedNearPlayer = false;
    CompanionTripAvoid::HitterTracker hitters;
    // One-shot-from-full death telemetry (Issue #79)
    bool oneShotFromFull = false;
    uint32 oneShotMs = 0;
    uint32 oneShotAttacker = 0;
    uint32 oneShotDamage = 0;
    // Dismount cause: the last damage taken and the last hostile (negative) aura applied to the companion.
    uint32 lastHitMs = 0;
    uint32 lastHitEntry = 0;
    uint32 lastAuraMs = 0;
    uint32 lastAuraSpell = 0;
    bool lastAuraHostile = false;
};
std::mutex gLogMutex;
std::unordered_map<uint32, TripLogState> gLogStates;

// Depth of CompanionTrip::SelfDismount scopes on this thread: a mount removal inside one is logged by the scope.
thread_local uint32 gSelfDismountDepth = 0;

bool IsCompanionBot(Player* bot)
{
    PlayerbotAI* botAI = bot ? GET_PLAYERBOT_AI(bot) : nullptr;
    return botAI && botAI->IsCompanion();
}

bool IsOurSide(Player* bot, PlayerbotAI* botAI, Unit* victim)
{
    if (!victim)
        return false;
    if (victim == bot)
        return true;
    if (victim->GetOwnerGUID() == bot->GetGUID())
        return true;   // our pet
    if (Player* master = botAI->GetMaster())
        if (victim == master || victim->GetOwnerGUID() == master->GetGUID())
            return true;
    if (Group* group = bot->GetGroup())
    {
        if (Player* player = victim->ToPlayer())
            return group->IsMember(player->GetGUID());
        if (Unit* owner = victim->GetOwner())
            if (Player* ownerPlayer = owner->ToPlayer())
                return group->IsMember(ownerPlayer->GetGUID());
    }
    return false;
}

// An incomplete kill objective of a quest in the log, for this creature entry.
bool QuestKillNeeded(Player* bot, uint32 entry)
{
    for (auto const& [questId, status] : bot->getQuestStatusMap())
    {
        if (status.Status != QUEST_STATUS_INCOMPLETE)
            continue;
        Quest const* quest = sObjectMgr->GetQuestTemplate(questId);
        if (!quest || quest->GetQuestLevel() > static_cast<int32>(bot->GetLevel()) + 5)
            continue;
        for (int j = 0; j < QUEST_OBJECTIVES_COUNT; ++j)
        {
            int32 const required = quest->RequiredNpcOrGo[j];
            if (required > 0 && uint32(required) == entry && quest->RequiredNpcOrGoCount[j] &&
                status.CreatureOrGOCount[j] < quest->RequiredNpcOrGoCount[j])
                return true;
        }
    }
    return false;
}

// "quest": an incomplete kill objective of a quest in the log; "quest-loot": the creature drops an item a quest in
// the log still needs. Same rules as GrindTargetValue::needForQuest, split by kind.
char const* QuestReason(Player* bot, Unit* unit)
{
    Creature* creature = unit->ToCreature();
    if (!creature)
        return nullptr;
    if (QuestKillNeeded(bot, creature->GetEntry()))
        return "quest";
    if (!ReadSwitches().questLoot)
        return nullptr;
    if (CreatureTemplate const* data = creature->GetCreatureTemplate())
        if (data->lootid && LootTemplates_Creature.HaveQuestLootForPlayer(data->lootid, bot))
            return "quest-loot";
    return nullptr;
}

// Trip avoidance: a mob that is a quest mob of this companion (kill objective, or a loot item a quest still needs),
// whatever the TripPeace.QuestLoot switch says. The companion fights those.
bool IsQuestMob(Player* bot, Unit* unit)
{
    Creature* creature = unit->ToCreature();
    if (!creature)
        return false;
    if (QuestKillNeeded(bot, creature->GetEntry()))
        return true;
    if (CreatureTemplate const* data = creature->GetCreatureTemplate())
        if (data->lootid && LootTemplates_Creature.HaveQuestLootForPlayer(data->lootid, bot))
            return true;
    return false;
}

bool InAttackers(PlayerbotAI* botAI, Unit* unit)
{
    GuidVector const attackers = botAI->GetAiObjectContext()->GetValue<GuidVector>("attackers")->Get();
    for (ObjectGuid const& guid : attackers)
        if (guid == unit->GetGUID())
            return true;
    return false;
}

bool AreaIsTownOrSanctuary(uint32 areaOrZoneId)
{
    if (!areaOrZoneId)
        return false;
    AreaTableEntry const* area = sAreaTableStore.LookupEntry(areaOrZoneId);
    return area && (area->flags & (AREA_FLAG_CAPITAL | AREA_FLAG_SANCTUARY)) != 0;
}

// Local-cell scan (map thread only) checking BOTH friendly town/hub NPCs (guards, innkeepers, flight masters,
// quest givers — catches riding THROUGH towns like Sentinel Hill or Crossroads!) AND real human players
// (never triggering false positives from random playerbots or other companions).
void ScanNearbyHubAndPlayers(Player* bot, bool hasQuestTrip, CompanionQuest::Trip const& trip, bool hasDutyOrCraftTrip,
                             CompanionLease::Info const& leaseInfo, float hubStopYards, float playerStopYards,
                             bool& outNearHub, bool& outNearPlayer)
{
    outNearHub = false;
    outNearPlayer = false;
    if (!bot)
        return;
    if (bot->HasPlayerFlag(PLAYER_FLAGS_RESTING) || AreaIsTownOrSanctuary(bot->GetAreaId()) ||
        AreaIsTownOrSanctuary(bot->GetZoneId()))
    {
        outNearHub = true;
    }
    if (!outNearHub && hubStopYards > 0.0f)
    {
        if (hasQuestTrip &&
            (trip.kind == CompanionQuest::TripKind::Hub || trip.kind == CompanionQuest::TripKind::TurnIn ||
             trip.kind == CompanionQuest::TripKind::Mount) &&
            bot->GetMapId() == trip.mapId && bot->GetDistance(trip.x, trip.y, trip.z) <= hubStopYards)
            outNearHub = true;
        else if (hasDutyOrCraftTrip && leaseInfo.active && !leaseInfo.dest.key.empty() &&
                 (leaseInfo.owner.rfind("duty:", 0) == 0 || leaseInfo.owner.rfind("craft:", 0) == 0) &&
                 bot->GetMapId() == leaseInfo.dest.mapId &&
                 bot->GetDistance(leaseInfo.dest.x, leaseInfo.dest.y, leaseInfo.dest.z) <= hubStopYards)
            outNearHub = true;
    }

    float const scanRange = std::max(outNearHub ? 0.0f : hubStopYards, playerStopYards);
    if (scanRange <= 0.0f || !bot->FindMap())
        return;

    std::list<Unit*> nearby;
    Acore::AnyUnitInObjectRangeCheck check(bot, scanRange);
    Acore::UnitListSearcher<Acore::AnyUnitInObjectRangeCheck> searcher(bot, nearby, check);
    Cell::VisitObjects(bot, searcher, scanRange);

    for (Unit* u : nearby)
    {
        if (!u || u == bot || !u->IsInWorld() || !u->IsAlive() || !bot->InSamePhase(u))
            continue;
        if (!outNearPlayer && playerStopYards > 0.0f)
        {
            if (Player* other = u->ToPlayer())
            {
                if (!GET_PLAYERBOT_AI(other) && !other->IsGameMaster() && !other->IsInFlight() && other->IsVisible() &&
                    bot->GetDistance(other) <= playerStopYards)
                {
                    outNearPlayer = true;
                }
            }
        }
        if (!outNearHub && hubStopYards > 0.0f)
        {
            if (Creature* c = u->ToCreature())
            {
                if (!c->IsHostileTo(bot) && bot->GetDistance(c) <= hubStopYards &&
                    (c->IsGuard() ||
                     c->HasNpcFlag(UNIT_NPC_FLAG_INNKEEPER | UNIT_NPC_FLAG_FLIGHTMASTER | UNIT_NPC_FLAG_QUESTGIVER)))
                {
                    outNearHub = true;
                }
            }
        }
        if (outNearHub && outNearPlayer)
            break;
    }
}

// Prints one dismount line. Logged when the companion holds a trip lease or is in combat.
void LogDismount(Player* bot, char const* cause, uint32 spell, uint32 attacker, char const* via)
{
    if (!CompanionTrip::DismountLogEnabled())
        return;
    uint32 const low = bot->GetGUID().GetCounter();
    CompanionLease::Info const lease = CompanionLease::Current(low);
    bool const inCombat = bot->IsInCombat();
    if (!lease.active && !inCombat)
        return;
    std::string const viaText = via ? std::string(" via=") + via : std::string();
    LOG_INFO("playerbots", "Companion {}: dismount cause={} spell={} attacker={} lease={} inCombat={}{}",
             bot->GetName(), cause, spell, attacker, lease.active ? lease.owner : "none", inCombat ? 1 : 0, viaText);
}
}  // namespace

bool CompanionTrip::PeaceEnabled() { return ReadSwitches().peace; }

float CompanionTrip::PeaceQuestYards() { return ReadSwitches().questYards; }

bool CompanionTrip::ApproachEnabled() { return ReadSwitches().approach; }

bool CompanionTrip::CombatDismountEnabled() { return ReadSwitches().combatDismount; }

bool CompanionTrip::AvoidEnabled() { return ReadSwitches().avoid; }

bool CompanionTrip::IsQuestObjectiveMob(Player* bot, Unit* unit) { return bot && unit && IsQuestMob(bot, unit); }

bool CompanionTrip::NoAssistEnabled() { return ReadSwitches().noAssist; }

bool CompanionTrip::DismountLogEnabled() { return ReadSwitches().dismountLog; }

bool CompanionTrip::Avoiding(uint32 lowGuid)
{
    std::lock_guard<std::mutex> lock(gLogMutex);
    auto it = gLogStates.find(lowGuid);
    return it != gLogStates.end() && it->second.avoid == AVOID_RIDING;
}

bool CompanionTrip::AvoidActive(PlayerbotAI* botAI)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot || !botAI->IsCompanion())
        return false;
    uint32 const low = bot->GetGUID().GetCounter();
    uint32 const now = getMSTime();

    TripLogState st;
    {
        std::lock_guard<std::mutex> lock(gLogMutex);
        auto it = gLogStates.find(low);
        if (it != gLogStates.end())
            st = it->second;
    }

    // Out of combat (or dead): a running ride-through ends here, and the hitters of the fight are forgotten.
    if (!bot->IsInCombat() || !bot->IsAlive())
    {
        {
            std::lock_guard<std::mutex> lock(gLogMutex);
            auto it = gLogStates.find(low);
            if (it != gLogStates.end())
            {
                it->second.avoid = AVOID_NONE;
                it->second.hitters.Clear();
                it->second.oneShotFromFull = false;
            }
        }
        bool const alive = bot->IsAlive();
        bool const recentOneShot = !alive && st.oneShotFromFull && getMSTimeDiff(st.oneShotMs, now) <= 5000;
        if (st.avoid == AVOID_RIDING)
        {
            CompanionLease::Info const lease = CompanionLease::Current(low);
            char const* endReason = alive ? "out-of-combat" : CompanionTripAvoid::ClassifyDeathReason(recentOneShot);
            uint32 const durSec = getMSTimeDiff(st.avoidStartMs, now) / 1000;
            if (recentOneShot)
                LOG_INFO("playerbots",
                         "Companion {}: trip combat avoid end result=died reason=one-shot attacker={} dmg={} dur={} lease={}",
                         bot->GetName(), st.oneShotAttacker, st.oneShotDamage, durSec,
                         lease.active ? lease.owner : "none");
            else
                LOG_INFO("playerbots", "Companion {}: trip combat avoid end result={} reason={} dur={} lease={}",
                         bot->GetName(), alive ? "escaped" : "died", endReason, durSec,
                         lease.active ? lease.owner : "none");
        }
        else if (recentOneShot)
        {
            CompanionLease::Info const lease = CompanionLease::Current(low);
            if (lease.active)
                LOG_INFO("playerbots",
                         "Companion {}: trip combat death reason=one-shot attacker={} dmg={} lease={}",
                         bot->GetName(), st.oneShotAttacker, st.oneShotDamage, lease.owner);
        }
        return false;
    }
    if (st.avoid == AVOID_FOUGHT)
        return false;   // latched: this fight is fought

    Switches const sw = ReadSwitches();
    char const* why = nullptr;
    bool silent = false;   // not a travel-lease situation at all: no avoid log line
    CompanionQuest::Trip trip;
    std::string leaseOwner;
    CompanionLease::Info leaseInfo;
    bool const hasQuestTrip = CompanionQuest::ActiveTrip(low, trip) && CompanionLease::Holds(low, trip.owner);
    bool hasDutyOrCraftTrip = false;
    if (hasQuestTrip)
    {
        leaseOwner = trip.owner;
    }
    else if (sPlayerbotAIConfig.companionTripAvoidDutyAndCraft && CompanionLease::Enabled())
    {
        leaseInfo = CompanionLease::Current(low);
        if (leaseInfo.active && (leaseInfo.owner.rfind("duty:", 0) == 0 || leaseInfo.owner.rfind("craft:", 0) == 0 ||
                                 leaseInfo.owner == "fish" || leaseInfo.owner.rfind("gather:", 0) == 0))
        {
            hasDutyOrCraftTrip = true;
            leaseOwner = leaseInfo.owner;
        }
    }
    if (!sw.avoid || !CompanionLease::Enabled() || bot->InBattleground() || bot->InArena() ||
        (!hasQuestTrip && !hasDutyOrCraftTrip))
    {
        why = "trip-ended";
        silent = st.avoid == AVOID_NONE;
    }
    else if (bot->IsInFlight() || (hasQuestTrip && trip.phase == CompanionQuest::Phase::Flying))
    {
        why = "flight";
        silent = st.avoid == AVOID_NONE;
    }

    // Cheap O(1) short-circuit checks FIRST (before any quest-log scan or cell scan!).
    if (!why && !bot->IsMounted())
        why = "dismounted";
    else if (!why && bot->GetHealthPct() < sw.avoidMinHealthPct)
        why = "health";

    // Stuck check: never stand still in combat. AVOID_MOVE_YARDS of real movement within AVOID_STUCK_MS while riding.
    bool stuck = false;
    if (st.avoid == AVOID_RIDING)
    {
        float const dx = bot->GetPositionX() - st.avoidX;
        float const dy = bot->GetPositionY() - st.avoidY;
        if (dx * dx + dy * dy >= AVOID_MOVE_YARDS * AVOID_MOVE_YARDS)
        {
            st.avoidX = bot->GetPositionX();
            st.avoidY = bot->GetPositionY();
            st.avoidMoveMs = now;
        }
        else if (getMSTimeDiff(st.avoidMoveMs, now) >= AVOID_STUCK_MS)
            stuck = true;
    }

    CompanionTripAvoid::AvoidConfig cfg;
    cfg.minHealthPct = sw.avoidMinHealthPct;
    cfg.caughtSeconds = sw.avoidCaughtSeconds;
    cfg.hitWindowMs = HIT_WINDOW_MS;
    cfg.maxAttackers = sw.avoidMaxAttackers;
    cfg.maxLevelAbove = sw.avoidMaxLevelAbove;
    cfg.hubStopYards = sw.avoidHubStopYards;
    cfg.playerStopYards = sw.avoidPlayerStopYards;
    cfg.stopOnElite = sw.avoidStopOnElite;

    CompanionTripAvoid::RideThroughInput in;
    in.mounted = bot->IsMounted();
    in.alreadyRiding = (st.avoid == AVOID_RIDING);
    in.stuck = stuck;
    in.healthPct = bot->GetHealthPct();
    in.botLevel = bot->GetLevel();
    in.nowMs = now;

    uint32 attackers = 0;
    Unit* first = nullptr;
    bool quickStopHit = false;
    for (Unit* attacker : bot->getAttackers())
    {
        if (!attacker || !attacker->IsAlive())
            continue;
        ++attackers;
        if (!first)
            first = attacker;
        uint64 const rawGuid = attacker->GetGUID().GetRawValue();
        CompanionTripAvoid::HitterEntry& hitter = st.hitters.Record(rawGuid, now, false, HIT_WINDOW_MS);
        CompanionTripAvoid::PursuerInfo pi;
        pi.guid = rawGuid;
        pi.level = attacker->GetLevel();
        if (Creature const* c = attacker->ToCreature())
            pi.rank = c->GetCreatureTemplate() ? c->GetCreatureTemplate()->rank : 0;
        pi.inMeleeRange = attacker->IsWithinMeleeRange(bot);
        if ((cfg.maxAttackers > 0 && attackers > cfg.maxAttackers) ||
            (cfg.stopOnElite && CompanionTripAvoid::IsEliteOrBossRank(pi.rank)) ||
            (cfg.maxLevelAbove > 0 && pi.level > in.botLevel + cfg.maxLevelAbove))
            quickStopHit = true;
        // Only run quest-log scan when still potentially riding (skip if dismounted/low-hp/elite/high-level/overflow).
        if (!why && !quickStopHit)
        {
            if (!hitter.questCheckMs || getMSTimeDiff(hitter.questCheckMs, now) >= QUEST_VERDICT_MS)
            {
                hitter.questMob = IsQuestMob(bot, attacker);
                hitter.questCheckMs = now;
            }
            pi.isQuestMob = hitter.questMob;
        }
        in.pursuers.push_back(pi);
    }

    if (!why)
    {
        // Only run the 1s-cached local cell scan for towns/NPCs/humans if cheap checks all passed.
        if (!quickStopHit && !in.pursuers.empty())
        {
            if (!st.proximityScanMs || getMSTimeDiff(st.proximityScanMs, now) >= 1000)
            {
                ScanNearbyHubAndPlayers(bot, hasQuestTrip, trip, hasDutyOrCraftTrip, leaseInfo, cfg.hubStopYards,
                                        cfg.playerStopYards, st.cachedNearHub, st.cachedNearPlayer);
                st.proximityScanMs = now;
            }
            in.nearHubOrTown = st.cachedNearHub;
            in.nearOtherPlayer = st.cachedNearPlayer;
        }
        why = CompanionTripAvoid::EvaluateRideThrough(cfg, in, st.hitters);
    }

    uint8 const before = st.avoid;
    {
        std::lock_guard<std::mutex> lock(gLogMutex);
        TripLogState& cur = gLogStates[low];
        if (why)
            cur.avoid = AVOID_FOUGHT;
        else if (before == AVOID_NONE)
        {
            cur.avoid = AVOID_RIDING;
            cur.avoidStartMs = now;
            cur.avoidMoveMs = now;
            cur.avoidX = bot->GetPositionX();
            cur.avoidY = bot->GetPositionY();
        }
        else
        {
            cur.avoidMoveMs = st.avoidMoveMs;
            cur.avoidX = st.avoidX;
            cur.avoidY = st.avoidY;
        }
        cur.proximityScanMs = st.proximityScanMs;
        cur.cachedNearHub = st.cachedNearHub;
        cur.cachedNearPlayer = st.cachedNearPlayer;
        for (auto const& [guid, seen] : st.hitters.Entries())
            if (seen.questCheckMs == now || !cur.hitters.Find(guid))
                cur.hitters.MergeQuestVerdict(seen, now, HIT_WINDOW_MS);
    }

    if (!why && before == AVOID_NONE)
        LOG_INFO("playerbots", "Companion {}: trip combat avoid start attackers={} hp={:.0f} target={} lease={}",
                 bot->GetName(), attackers, bot->GetHealthPct(), first ? first->GetEntry() : 0, leaseOwner);
    else if (why && before == AVOID_RIDING)
    {
        LOG_INFO("playerbots", "Companion {}: trip combat avoid end result=fought reason={} dur={} lease={}",
                 bot->GetName(), why, getMSTimeDiff(st.avoidStartMs, now) / 1000,
                 leaseOwner.empty() ? "none" : leaseOwner);
        // Fight now: dismount at once instead of waiting for an Attack that passes its checks or the 10-s tick.
        if (first && bot->IsMounted())
            DismountForCombat(botAI, first, "avoid-fallback");
    }
    else if (why && !silent)
        LOG_INFO("playerbots",
                 "Companion {}: trip combat avoid skip reason={} attackers={} hp={:.0f} mounted={} lease={}",
                 bot->GetName(), why, attackers, bot->GetHealthPct(), bot->IsMounted() ? 1 : 0, leaseOwner);
    return !why;
}

bool CompanionTrip::AssistRefused(PlayerbotAI* botAI, Unit* target)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot || !target || !botAI->IsCompanion() || !NoAssistEnabled() || !AvoidEnabled())
        return false;
    Unit* victimOfTarget = target->GetVictim();
    Player* victim = victimOfTarget ? victimOfTarget->ToPlayer() : nullptr;
    if (!victim || victim == bot || !IsCompanionBot(victim) || !Avoiding(victim->GetGUID().GetCounter()))
        return false;
    uint32 const now = getMSTime();
    {
        std::lock_guard<std::mutex> lock(gLogMutex);
        TripLogState& st = gLogStates[bot->GetGUID().GetCounter()];
        if (st.lastAssistLogMs && getMSTimeDiff(st.lastAssistLogMs, now) < ASSIST_LOG_MS)
            return true;
        st.lastAssistLogMs = now;
    }
    LOG_INFO("playerbots", "Companion {}: trip combat assist refused target={} victim={}", bot->GetName(),
             target->GetEntry(), victim->GetName());
    return true;
}

bool CompanionTrip::PeaceActive(PlayerbotAI* botAI)
{
    if (!botAI || !botAI->IsCompanion() || !PeaceEnabled() || !CompanionLease::Enabled())
        return false;
    Player* bot = botAI->GetBot();
    if (!bot || bot->InBattleground() || bot->InArena())
        return false;
    // Active is enough: a paused lease (combat) keeps the gate, attackers stay allowed.
    return CompanionLease::Current(bot->GetGUID().GetCounter()).active;
}

char const* CompanionTrip::PeaceReason(PlayerbotAI* botAI, Unit* unit)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot || !unit)
        return nullptr;
    if (IsOurSide(bot, botAI, unit->GetVictim()) || InAttackers(botAI, unit))
        return "attacked";
    if (bot->GetDistance(unit) > PeaceQuestYards())
        return nullptr;
    return QuestReason(bot, unit);
}

void CompanionTrip::NoteAttack(PlayerbotAI* botAI, Unit* target, char const* via)
{
    if (!botAI || !target || !botAI->IsCompanion() || !PeaceEnabled())
        return;
    Player* bot = botAI->GetBot();
    if (!bot)
        return;
    uint32 const low = bot->GetGUID().GetCounter();
    CompanionLease::Info const lease = CompanionLease::Current(low);
    if (!lease.active)
        return;
    {
        std::lock_guard<std::mutex> lock(gLogMutex);
        TripLogState& st = gLogStates[low];
        if (!st.fightStartMs)
        {
            st.fightStartMs = getMSTime();
            st.fightMounted = bot->IsMounted();
            st.fightDismounts = 0;
        }
        if (st.lastTarget == target->GetGUID())
            return;
        st.lastTarget = target->GetGUID();
    }
    char const* reason = PeaceReason(botAI, target);
    LOG_INFO("playerbots",
             "Companion {}: trip combat start target={} name=\"{}\" reason={} via={} lease={} dist={:.1f} mounted={}",
             bot->GetName(), target->GetEntry(), target->GetName(), reason ? reason : "other", via ? via : "?",
             lease.owner, bot->GetDistance(target), bot->IsMounted() ? 1 : 0);
}

CompanionTrip::SelfDismount::SelfDismount(Player* bot, char const* via, uint32 attackerEntry)
    : _bot(bot), _via(via), _attacker(attackerEntry), _wasMounted(bot && bot->IsMounted())
{
    if (_wasMounted)
    {
        auto const& effects = bot->GetAuraEffectsByType(SPELL_AURA_MOUNTED);
        if (!effects.empty())
            _spell = effects.front()->GetId();
    }
    ++gSelfDismountDepth;
}

CompanionTrip::SelfDismount::~SelfDismount()
{
    --gSelfDismountDepth;
    if (_wasMounted && _bot && !_bot->IsMounted() && IsCompanionBot(_bot))
        LogDismount(_bot, "self", _spell, _attacker, _via);
}

bool CompanionTrip::DismountForCombat(PlayerbotAI* botAI, Unit* target, char const* via)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot || !botAI->IsCompanion() || !CombatDismountEnabled() || !bot->IsMounted())
        return false;
    // Never off a taxi, a vehicle or a flying mount in the air.
    if (bot->IsInFlight() || bot->HasUnitState(UNIT_STATE_IN_FLIGHT) || bot->GetVehicle() || bot->IsFlying())
        return false;
    if (bot->isMoving())
        bot->StopMoving();
    {
        SelfDismount scope(bot, via, target ? target->GetEntry() : 0);
        bot->RemoveAurasByType(SPELL_AURA_MOUNTED);   // the aura handler dismounts (and brings a hunter pet back)
    }
    uint32 const low = bot->GetGUID().GetCounter();
    {
        std::lock_guard<std::mutex> lock(gLogMutex);
        ++gLogStates[low].fightDismounts;
    }
    CompanionLease::Info const lease = CompanionLease::Current(low);
    LOG_INFO("playerbots", "Companion {}: trip combat dismount via={} target={} dist={:.1f} lease={}",
             bot->GetName(), via ? via : "?", target ? target->GetEntry() : 0,
             target ? bot->GetDistance(target) : 0.0f, lease.active ? lease.owner : "none");
    return true;
}

void CompanionTrip::NoteDamage(Unit* attacker, Unit* victim, uint32 damage)
{
    if (!attacker || !victim || attacker == victim)
        return;
    Player* bot = victim->ToPlayer();
    if (!bot || !IsCompanionBot(bot))
        return;
    uint32 const now = getMSTime();
    bool const oneShot = CompanionTripAvoid::IsOneShotFromFull(bot->GetHealthPct(), bot->GetHealth(), damage);
    std::lock_guard<std::mutex> lock(gLogMutex);
    TripLogState& st = gLogStates[bot->GetGUID().GetCounter()];
    st.hitters.Record(attacker->GetGUID().GetRawValue(), now, true, HIT_WINDOW_MS);
    st.lastHitMs = now;
    st.lastHitEntry = attacker->GetEntry();
    st.oneShotFromFull = oneShot;
    if (oneShot)
    {
        st.oneShotMs = now;
        st.oneShotAttacker = attacker->GetEntry();
        st.oneShotDamage = damage;
    }
}

void CompanionTrip::NoteAuraApplied(Unit* unit, Aura const* aura)
{
    Player* bot = unit ? unit->ToPlayer() : nullptr;
    if (!bot || !aura || !aura->GetSpellInfo() || aura->GetSpellInfo()->IsPositive() || !IsCompanionBot(bot))
        return;
    ObjectGuid const caster = aura->GetCasterGUID();
    uint32 const now = getMSTime();
    std::lock_guard<std::mutex> lock(gLogMutex);
    TripLogState& st = gLogStates[bot->GetGUID().GetCounter()];
    st.lastAuraMs = now;
    st.lastAuraSpell = aura->GetSpellInfo()->Id;
    st.lastAuraHostile = !caster.IsEmpty() && caster != bot->GetGUID();
}

void CompanionTrip::NoteMountRemoved(Unit* unit, AuraRemoveMode removeMode)
{
    Player* bot = unit ? unit->ToPlayer() : nullptr;
    if (!bot || gSelfDismountDepth || !DismountLogEnabled() || !IsCompanionBot(bot))
        return;
    // Causes from the removal mode first: cancel, expiry and death are not an attack on the mount.
    if (removeMode == AURA_REMOVE_BY_CANCEL || removeMode == AURA_REMOVE_BY_EXPIRE ||
        removeMode == AURA_REMOVE_BY_DEATH)
    {
        LogDismount(bot, "other", 0, 0, nullptr);
        return;
    }
    uint32 const now = getMSTime();
    TripLogState st;
    {
        std::lock_guard<std::mutex> lock(gLogMutex);
        auto it = gLogStates.find(bot->GetGUID().GetCounter());
        if (it != gLogStates.end())
            st = it->second;
    }
    bool const recentAura = st.lastAuraMs && getMSTimeDiff(st.lastAuraMs, now) <= CAUSE_WINDOW_MS;
    bool const recentHit = st.lastHitMs && getMSTimeDiff(st.lastHitMs, now) <= CAUSE_WINDOW_MS;
    if (removeMode == AURA_REMOVE_BY_ENEMY_SPELL)
        LogDismount(bot, "spell", recentAura ? st.lastAuraSpell : 0, 0, nullptr);
    else if (recentAura && st.lastAuraSpell == DAZE_SPELL)
        LogDismount(bot, "daze", DAZE_SPELL, recentHit ? st.lastHitEntry : 0, nullptr);
    else if (recentAura && st.lastAuraHostile)
        LogDismount(bot, "spell", st.lastAuraSpell, recentHit ? st.lastHitEntry : 0, nullptr);
    else if (recentHit)
        LogDismount(bot, "damage", 0, st.lastHitEntry, nullptr);
    else
        LogDismount(bot, "other", 0, 0, nullptr);
}

void CompanionTrip::CombatTick(PlayerbotAI* botAI)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot || !botAI->IsCompanion())
        return;
    uint32 const low = bot->GetGUID().GetCounter();
    // Ride-through (TripAvoid): ends a run once out of combat; while it runs, no safety-net dismount.
    if (AvoidActive(botAI))
        return;
    if (bot->IsInCombat())
    {
        // Safety net: attacked while mounted and no attack action dismounted us (e.g. no attack target picked).
        if (bot->IsMounted() && bot->IsAlive() && !bot->getAttackers().empty())
        {
            Unit* attacker = *bot->getAttackers().begin();
            DismountForCombat(botAI, attacker, "tick");
        }
        return;
    }
    uint32 startMs = 0;
    bool mounted = false;
    uint32 dismounts = 0;
    {
        std::lock_guard<std::mutex> lock(gLogMutex);
        auto it = gLogStates.find(low);
        if (it == gLogStates.end() || !it->second.fightStartMs)
            return;
        startMs = it->second.fightStartMs;
        mounted = it->second.fightMounted;
        dismounts = it->second.fightDismounts;
        it->second.fightStartMs = 0;
        it->second.fightDismounts = 0;
        it->second.lastTarget = ObjectGuid::Empty;
    }
    CompanionLease::Info const lease = CompanionLease::Current(low);
    LOG_INFO("playerbots", "Companion {}: trip combat end dur={} mounted={} dismounts={} lease={}", bot->GetName(),
             getMSTimeDiff(startMs, getMSTime()) / 1000, mounted ? 1 : 0, dismounts,
             lease.active ? lease.owner : "none");
}

float CompanionTrip::MountHostileRange(PlayerbotAI* botAI) { return PeaceActive(botAI) ? 10.0f : 25.0f; }

void CompanionTrip::NoteMount(PlayerbotAI* botAI, uint32 spell, float leg)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot)
        return;
    CompanionLease::Info const lease = CompanionLease::Current(bot->GetGUID().GetCounter());
    LOG_INFO("playerbots", "Companion {}: trip mount spell={} leg={:.0f} lease={}", bot->GetName(), spell, leg,
             lease.active ? lease.owner : "none");
}

void CompanionTrip::NoteMountBlocked(PlayerbotAI* botAI, float range)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot)
        return;
    uint32 const low = bot->GetGUID().GetCounter();
    uint32 const now = getMSTime();
    {
        std::lock_guard<std::mutex> lock(gLogMutex);
        TripLogState& st = gLogStates[low];
        if (st.lastMountBlockMs && getMSTimeDiff(st.lastMountBlockMs, now) < 60000)
            return;
        st.lastMountBlockMs = now;
    }
    CompanionLease::Info const lease = CompanionLease::Current(low);
    LOG_INFO("playerbots", "Companion {}: trip mount blocked reason=hostile-near range={:.0f} lease={}",
             bot->GetName(), range, lease.active ? lease.owner : "none");
}

void CompanionTrip::ApproachPoint(Player* bot, WorldObject* target, float& x, float& y, float& z)
{
    x = target->GetPositionX();
    y = target->GetPositionY();
    z = target->GetPositionZ();
    if (!bot)
        return;
    float const o = target->GetOrientation();
    float px = x + std::cos(o) * 1.5f;
    float py = y + std::sin(o) * 1.5f;
    float pz = z;
    bot->UpdateAllowedPositionZ(px, py, pz);
    if (std::fabs(pz - z) > 1.5f)
        return;
    if (!target->IsWithinLOS(px, py, pz + 1.0f))
        return;
    x = px;
    y = py;
    z = pz;
}

bool CompanionTrip::CheckApproach(Player* bot, WorldObject* target, float x, float y, float z, float& gap,
                                  uint32& pathType)
{
    PathGenerator path(bot);
    path.CalculatePath(x, y, z, false);
    pathType = path.GetPathType();
    G3D::Vector3 const& end = path.GetActualEndPosition();
    gap = target->GetExactDist(end.x, end.y, end.z);
    if (pathType == PATHFIND_BLANK || (pathType & PATHFIND_NOPATH))
        return false;
    if (pathType & PATHFIND_NOT_USING_PATH)
        return true;   // no mmaps here: nothing to judge
    if (gap <= INTERACTION_DISTANCE)
        return true;
    // Incomplete or truncated: still fine while the path end gets 5 yd closer to the target than the bot is
    // (as MoveFarTo judges it); a dead end at a wall or under the floor does not.
    return gap + 5.0f < bot->GetExactDist(target);
}

void CompanionTrip::AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out)
{
    std::size_t logs = 0;
    {
        std::lock_guard<std::mutex> lk(gLogMutex);
        logs = gLogStates.size();
    }
    out.emplace_back("trip_logs", logs);
}
