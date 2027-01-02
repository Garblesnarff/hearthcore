/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "CompanionLeadStrategy.h"
#include "CompanionTelemetry.h"
#include "CompanionPullLogic.h"
#include "CompanionPullReadinessLogic.h"
#include "CompanionTankPullLogic.h"
#include "CompanionClassStrategy.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <limits>
#include <list>
#include <mutex>
#include <set>
#include <sstream>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include "AttackAction.h"
#include "AttackersValue.h"
#include "CellImpl.h"
#include "CompanionBotMgr.h"
#include "CompanionBrain.h"
#include "CompanionCoopLifecycleLogic.h"
#include "CompanionCoopReturnLogic.h"
#include "CompanionDuty.h"
#include "CompanionGatherStrategy.h"
#include "Creature.h"
#include "EncounterHelpers.h"
#include "Event.h"
#include "GameObject.h"
#include "GossipDef.h"
#include "Group.h"
#include "LFG.h"
#include "GameTime.h"
#include "GridNotifiers.h"
#include "GridNotifiersImpl.h"
#include "Log.h"
#include "Map.h"
#include "MovementActions.h"
#include "Multiplier.h"
#include "ObjectAccessor.h"
#include "PathGenerator.h"
#include "Spell.h"
#include "SpellAuraEffects.h"
#include "SpellInfo.h"
#include "ThreatManager.h"
#include "Timer.h"
#include "WorldSession.h"
#include "PlayerbotAI.h"
#include "PlayerbotAIConfig.h"
#include "Playerbots.h"
#include "Trigger.h"
#include "AiObjectContext.h"
#include "Action.h"

namespace
{
// Drinking detection by aura type rather than a fixed spell ID list (issue #86): matches any seated
// mana-regeneration drink aura (including food+drink refreshments and all Classic/TBC/WotLK ranks).
bool IsDrinking(Unit* unit)
{
    if (!unit)
        return false;
    for (AuraType type : {SPELL_AURA_MOD_POWER_REGEN, SPELL_AURA_OBS_MOD_POWER})
    {
        for (AuraEffect const* eff : unit->GetAuraEffectsByType(type))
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

// Exact instance match (Issue #39): compares Map* AND (mapId, instanceId) so two copies of the
// same dungeon map never match or cross-dereference across map threads.
bool SameExactInstance(Player const* a, WorldObject const* b)
{
    if (!a || !b || !a->IsInWorld() || !b->IsInWorld())
        return false;
    if (a->GetMap() != b->GetMap())
        return false;
    return CompanionPullReadinessLogic::IsSameInstance(a->GetMapId(), a->GetInstanceId(), b->GetMapId(),
                                                       b->GetInstanceId());
}

// A hostile, unengaged creature the tank may pull: not a critter, not fleeing or evading.
bool IsPullable(Player* bot, Unit* unit)
{
    if (!unit || !unit->IsAlive() || !SameExactInstance(bot, unit))
        return false;
    if (!unit->IsCreature() || unit->IsInCombat())
        return false;
    Creature* creature = unit->ToCreature();
    if (!creature || creature->IsCritter() || creature->IsInEvadeMode() || unit->HasUnitState(UNIT_STATE_FLEEING))
        return false;
    if (!bot->IsHostileTo(unit))
        return false;
    return AttackersValue::IsPossibleTarget(unit, bot);
}

// Engaged with the group: in combat with ANY group member in the exact same instance, the owner included.
// Uses map-local ObjectAccessor::GetPlayer so cross-instance Player* dereferences never occur (Issue #39).
bool EngagedWithGroup(Unit* unit, Group* group)
{
    if (!unit || !group || !unit->IsInWorld())
        return false;
    for (Group::MemberSlot const& slot : group->GetMemberSlots())
    {
        Player* member = ObjectAccessor::GetPlayer(*unit, slot.guid);
        if (member && member->IsInWorld() && member->GetMap() == unit->GetMap() && unit->IsEngagedBy(member))
            return true;
    }
    return false;
}

std::mutex gUnreachableMutex;
CompanionPull::Unreachable gUnreachable;   // pull targets each tank could not get to (issue #78)
CompanionPull::Wipes gWipes;               // per instance (issue #76), guarded by gStateMutex

bool PullBlocked(Player* bot, Unit* unit)
{
    std::lock_guard<std::mutex> lock(gUnreachableMutex);
    return gUnreachable.Blocked(bot->GetGUID().GetCounter(), unit->GetGUID().GetRawValue(), getMSTime());
}

// Forward-declared helper to rate-limit coop_water_pull_drop logs across SkullHasPath, PickPullTarget, and FindFarPull.
void LogCoopWaterPullDrop(Player* bot, Unit* target, float absDz, char const* where);

// The skull gets the path test the far pull uses: in sight, or reachable by a path.
// #324 D9: In bot-only coop dungeons, also enforce water/elevation and incomplete cross-level path rejection.
bool SkullHasPath(Player* bot, Unit* unit)
{
    bool const ownerGrouped = sCompanionBotMgr.IsGroupedWithOwner(bot);
    bool const authCoop = !ownerGrouped && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
    float const dz = unit->GetPositionZ() - bot->GetPositionZ();
    if (CompanionPullReadinessLogic::ShouldAbortPullInWater(ownerGrouped, authCoop, bot->IsInWater(), dz))
    {
        LogCoopWaterPullDrop(bot, unit, std::fabs(dz), "skull");
        return false;
    }
    bool const crossLevelCoop =
        authCoop && std::fabs(dz) > CompanionPullReadinessLogic::MAX_GATHER_LEVEL_DELTA_Z;
    if (!crossLevelCoop && bot->IsWithinLOSInMap(unit))
        return true;
    PathGenerator path(bot);
    path.CalculatePath(unit->GetPositionX(), unit->GetPositionY(), unit->GetPositionZ());
    uint32 const pt = path.GetPathType();
    return !CompanionPullReadinessLogic::ShouldRejectFarPullPath(ownerGrouped, authCoop, (pt & PATHFIND_NOPATH) != 0,
                                                                 (pt & PATHFIND_INCOMPLETE) != 0, dz);
}

// Skull target within range. For assist, the unit must be engaged with the group (see EngagedWithGroup). For the
// pull, it must be pullable (not yet engaged).
Unit* SkullUnit(PlayerbotAI* botAI, bool engaged)
{
    Player* bot = botAI->GetBot();
    Group* group = bot->GetGroup();
    if (!group)
        return nullptr;
    ObjectGuid guid = group->GetTargetIcon(CompanionLead::SKULL_ICON);
    if (guid.IsEmpty())
        return nullptr;
    Unit* unit = botAI->GetUnit(guid);
    if (!unit || !unit->IsAlive() || !SameExactInstance(bot, unit))
        return nullptr;
    if (bot->GetDistance(unit) > sPlayerbotAIConfig.companionLeadSkullRange || !bot->IsHostileTo(unit))
        return nullptr;
    if (engaged)
        return EngagedWithGroup(unit, group) ? unit : nullptr;
    return IsPullable(bot, unit) ? unit : nullptr;
}

// Lead mode applies in a dungeon/raid grouped with the owner (when LeadModeOn), OR automatically in a 5-player
// non-raid dungeon when in an authorized Phase II cooperative group (Issue #21: no human required to whisper "lead on").
bool LeadActive(Player* bot)
{
    if (!bot->GetMap() || !(bot->GetMap()->IsDungeon() || bot->GetMap()->IsRaid()))
        return false;
    CompanionBotMgr& mgr = sCompanionBotMgr;
    if (!mgr.IsCompanion(bot))
        return false;
    if (mgr.IsGroupedWithOwner(bot))
        return mgr.LeadModeOn(bot->GetGUID().GetCounter());
    return bot->GetMap()->IsNonRaidDungeon() && mgr.IsInAuthorizedCoopGroup(bot);
}

// Per-companion state written from map threads: gStateMutex covers per-bot/kill-order tables below.
// gLeadMutex is kept strictly separate from gStateMutex so GroupLead/IsGroupLead can never self-deadlock.
std::mutex gStateMutex;
std::mutex gLeadMutex;
std::unordered_map<uint32, ObjectGuid> gGroupLead;   // group low guid -> elected lead tank guid
std::unordered_map<uint32, std::unordered_set<uint32>> gKnownGroupHealers;  // group low guid -> known healer low guids (Issue #35)
uint32 gLastLeadPruneMs = 0;

std::unordered_map<uint32, uint32> gPreTankLogAt;  // member low guid -> uptime sec of last coop_pre_tank_block log
std::unordered_map<uint32, uint32> gBearShiftLogAt;  // tank low guid -> uptime sec of last coop_bear_form_shift log
std::unordered_map<uint32, uint32> gDzNoPathLogAt;  // tank low guid -> uptime sec of last coop_dz_nopath_drop log
std::unordered_map<std::string, uint32> gWaterDropLogAt;  // "<low>:<where>" -> uptime sec of last coop_water_pull_drop
std::unordered_map<uint32, CompanionPullReadinessLogic::CoopWaterRecoveryState>
    gCoopWaterRecovery;  // tank low guid -> D9 bounded water recovery

void LogCoopWaterPullDrop(Player* bot, Unit* target, float absDz, char const* where)
{
    if (!bot || !target)
        return;
    std::string const key = std::to_string(bot->GetGUID().GetCounter()) + ":" + (where ? where : "?");
    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
    bool shouldLog = false;
    {
        std::lock_guard<std::mutex> lk(gStateMutex);
        auto it = gWaterDropLogAt.find(key);
        if (it == gWaterDropLogAt.end() || nowSec - it->second >= 10)
        {
            gWaterDropLogAt[key] = nowSec;
            shouldLog = true;
        }
    }
    if (shouldLog)
        LOG_INFO("playerbots", "[Companion] {} branch=coop_water_pull_drop where={} target={} entry={} dz={:.1f}",
                 bot->GetName(), where ? where : "?", target->GetName(), target->GetEntry(), absDz);
}
std::unordered_map<uint32, CompanionPullReadinessLogic::CoopHealerGateState>
    gCoopHealerGate;  // tank low guid -> D2 pull gate state
// #336 N2 (D9b): tank low guid -> (attacker raw guid -> block-until ms) for 120 s unreachable attacker suppression
std::unordered_map<uint32, std::unordered_map<uint64, uint32>> gCoopEngageBlockedUntil;
std::unordered_map<uint32, uint32> gCoopEngageNoLosLogAt;  // tank low guid -> uptime sec of last no_los_path log

bool GroupInCombat(Group* group, Player const* reference = nullptr)
{
    if (!group)
        return false;
    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* member = itr->GetSource();
        if (!member || !member->IsInWorld())
            continue;
        if (reference && !SameExactInstance(reference, member))
            continue;
        if (member->IsInCombat())
            return true;
    }
    return false;
}

// Convenience wrapper inside this translation unit: returns the elected lead ONLY when alive (so callers like
// MeleeFollowTarget and AssistTarget never follow or assist a corpse).
Player* FindCompanionTank(Group* group, Player const* reference = nullptr)
{
    Player* lead = CompanionLead::GroupLead(group, reference);
    return (lead && lead->IsAlive()) ? lead : nullptr;
}

// Unified actual healer selection (Issue #35 + consolidated #77):
// Selects the nearest ALIVE healer in the EXACT same instance (excluding tank itself, lowest GUID tie-break).
// Never falls back to a non-healer owner. Uses gKnownGroupHealers so a healer who released to an outside
// graveyard, disconnected, or zoned out is still recognized as a healer slot (zero off-map dereference!).
Player* FindGroupHealer(Player* tank, Group* group, bool* outHasAnyHealerSlot = nullptr)
{
    if (outHasAnyHealerSlot)
        *outHasAnyHealerSlot = false;
    if (!group || !tank || !tank->IsInWorld())
        return nullptr;

    uint32 const gid = group->GetGUID().GetCounter();
    std::unordered_set<uint32> currentMemberGuids;
    std::unordered_set<uint32> observedHealers;
    Player* best = nullptr;
    float bestDist = 1e9f;
    uint32 bestGuid = UINT32_MAX;

    for (Group::MemberSlot const& slot : group->GetMemberSlots())
    {
        uint32 const low = slot.guid.GetCounter();
        currentMemberGuids.insert(low);
        if (slot.guid == tank->GetGUID())
            continue;
        if ((slot.roles & lfg::PLAYER_ROLE_HEALER) != 0)
            observedHealers.insert(low);
        Player* member = ObjectAccessor::GetPlayer(*tank, slot.guid);
        if (!member || !SameExactInstance(tank, member))
            continue;
        if (!PlayerbotAI::IsHeal(member))
            continue;
        observedHealers.insert(low);
        if (!member->IsAlive() || member->IsBeingTeleported())
            continue;
        float const dist = tank->GetDistance(member);
        if (!best || dist < bestDist - 0.01f || (dist <= bestDist + 0.01f && low < bestGuid))
        {
            best = member;
            bestDist = dist;
            bestGuid = low;
        }
    }

    bool anyKnownHealer = !observedHealers.empty();
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        auto& known = gKnownGroupHealers[gid];
        for (uint32 h : observedHealers)
            known.insert(h);
        for (auto it = known.begin(); it != known.end();)
        {
            if (currentMemberGuids.count(*it) == 0)
                it = known.erase(it);
            else
                ++it;
        }
        if (!known.empty())
            anyKnownHealer = true;
    }
    if (outHasAnyHealerSlot)
        *outHasAnyHealerSlot = anyKnownHealer;
    return best;
}

// Lead v2 (2b): breakable crowd control that DPS must not break (stuns like HoJ/Kidney Shot are NOT excluded).
bool IsCrowdControlled(Unit* unit)
{
    return unit && (unit->IsPolymorphed() || unit->HasBreakableByDamageCrowdControlAura());
}

// Lead v2 + Issue #35/#77: bounded healer tether state per companion tank (before a new pull only).
struct HealerTetherState
{
    uint32 waitingSinceMs = 0;
    bool announced = false;
    bool watchdogLogged = false;
    uint32 overrideSetMs = 0;
    ObjectGuid regroupHealerGuid;
};
std::unordered_map<uint32, HealerTetherState> gHealerTether; // tank low guid -> tether state

// Builds the complete party roster snapshot for exact-instance readiness checks (Issue #39).
// Iterates every actual Group::MemberSlot and resolves strictly via map-local ObjectAccessor::GetPlayer
// so disconnected, transferring, or other-instance members are never silently skipped or cross-dereferenced.
bool CoopMemberReturnStatus(Player* member);

std::vector<CompanionPullReadinessLogic::RosterMember> BuildRosterSnapshot(Player* bot, Group* group, bool coopGroup,
                                                                           std::vector<Unit*>* outEngaged = nullptr)
{
    std::vector<CompanionPullReadinessLogic::RosterMember> roster;
    if (!bot || !group || !bot->IsInWorld())
        return roster;

    CompanionBotMgr& mgr = sCompanionBotMgr;
    for (Group::MemberSlot const& slot : group->GetMemberSlots())
    {
        CompanionPullReadinessLogic::RosterMember rm;
        rm.lowGuid = slot.guid.GetCounter();
        rm.name = slot.name;
        rm.isSelf = (slot.guid == bot->GetGUID());
        rm.isHealer = (slot.roles & lfg::PLAYER_ROLE_HEALER) != 0;
        rm.isTank = (slot.roles & lfg::PLAYER_ROLE_TANK) != 0;

        Player* member = ObjectAccessor::GetPlayer(*bot, slot.guid);
        if (!member || !SameExactInstance(bot, member))
        {
            rm.inSameInstance = false;
            rm.connected = (ObjectAccessor::FindConnectedPlayer(slot.guid) != nullptr);
            roster.push_back(std::move(rm));
            continue;
        }

        rm.connected = true;
        rm.inSameInstance = true;
        rm.transferring = member->IsBeingTeleported();
        rm.alive = member->IsAlive();
        rm.inCombat = member->IsInCombat();
        rm.isAfk = member->isAFK();
        rm.isDrinking = IsDrinking(member);
        rm.isGathering = CompanionGather::IsGathering(rm.lowGuid);
        rm.isHealer = PlayerbotAI::IsHeal(member);
        rm.isTank = PlayerbotAI::IsTank(member);
        rm.isOwner = !coopGroup && mgr.IsOwner(member);
        rm.healthPct = member->GetHealthPct();
        rm.maxMana = member->GetMaxPower(POWER_MANA);
        rm.manaPct = rm.maxMana > 0 ? (member->GetPower(POWER_MANA) * 100 / rm.maxMana) : 100u;
        rm.distance = rm.isSelf ? 0.0f : bot->GetDistance(member);
        if (coopGroup && !rm.isSelf)
            rm.isReturning = CoopMemberReturnStatus(member);   // #355 C: bot-only coop only
        rm.deltaZ = rm.isSelf ? 0.0f : std::fabs(bot->GetPositionZ() - member->GetPositionZ());
        rm.inLos = rm.isSelf ? true : bot->IsWithinLOSInMap(member);

        if (outEngaged && !rm.transferring)
        {
            for (Unit* attacker : member->getAttackers())
                if (attacker && std::find(outEngaged->begin(), outEngaged->end(), attacker) == outEngaged->end())
                    outEngaged->push_back(attacker);
        }
        roster.push_back(std::move(rm));
    }
    return roster;
}

// Ready check before a pull (Issue #39): uses the unified complete-roster & exact-instance policy.
bool ReadyToPull(PlayerbotAI* botAI, bool withRange)
{
    Player* bot = botAI->GetBot();
    Group* group = bot->GetGroup();
    CompanionBotMgr& mgr = sCompanionBotMgr;
    if (!group || !LeadActive(bot))
        return false;

    bool const coopGroup = !mgr.IsGroupedWithOwner(bot) && mgr.IsInAuthorizedCoopGroup(bot);
    if (coopGroup && !CompanionBrain::IsCoopGroupReadyForPull(group))
    {
        // Diagnostic (#256): surface silent lifecycle_not_ready blocks (throttled 15s per companion).
        static std::unordered_map<uint32, uint32> lastLifecycleGateLogSec;
        uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
        uint32 const botLow = bot->GetGUID().GetCounter();
        bool logIt = false;
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            auto it = lastLifecycleGateLogSec.find(botLow);
            if (it == lastLifecycleGateLogSec.end() || nowSec - it->second >= 15)
            {
                lastLifecycleGateLogSec[botLow] = nowSec;
                logIt = true;
            }
        }
        if (logIt)
            LOG_INFO("playerbots",
                     "[Companion] {} ready gate: reason=lifecycle_not_ready coop=true lifecycleReady=false",
                     bot->GetName());
        return false;
    }

    uint32 const now = static_cast<uint32>(GameTime::GetUptime().count());
    uint32 const low = bot->GetGUID().GetCounter();
    bool wipePausing = false;
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        wipePausing = gWipes.Pausing(bot->GetInstanceId(), now);
    }

    auto roster = BuildRosterSnapshot(bot, group, coopGroup);
    for (auto const& rm : roster)
    {
        if (rm.inSameInstance && rm.inCombat)
        {
            mgr.NoteGroupCombat(low, now);
            std::lock_guard<std::mutex> lock(gStateMutex);
            auto it = gHealerTether.find(low);
            if (it != gHealerTether.end())
                it->second.overrideSetMs = 0;
            break;
        }
    }

    Player* tetherHealer =
        sPlayerbotAIConfig.companionLeadHealerTetherEnabled ? FindGroupHealer(bot, group) : nullptr;
    uint32 const lastFight = mgr.LastGroupCombat(low);
    CompanionPullReadinessLogic::RosterReadinessPolicy pol;
    pol.isChainPull = false;
    pol.requireInRange = withRange;
    pol.skipHealerInRange = sPlayerbotAIConfig.companionLeadHealerTetherEnabled;
    pol.tetherHealerGuid = (tetherHealer && SameExactInstance(bot, tetherHealer))
                               ? tetherHealer->GetGUID().GetCounter()
                               : 0u;
    pol.isCoopGroup = coopGroup;
    pol.wipePausing = wipePausing;
    pol.consumableBlock = false;   // checked lazily only after roster is ready so its 20s timer isn't burned early
    pol.pauseElapsed = !(lastFight && now - lastFight < sPlayerbotAIConfig.companionLeadPauseSeconds);
    pol.minMemberHealthPct = static_cast<float>(sPlayerbotAIConfig.companionLeadMinMemberHealthPct);
    pol.groupRangeYards = sPlayerbotAIConfig.companionLeadGroupRange;
    pol.minHealerManaPct = sPlayerbotAIConfig.companionLeadMinHealerManaPct;

    auto const rosterDecision = CompanionPullReadinessLogic::EvaluateRosterReadiness(roster, pol);
    if (!rosterDecision.ready)
    {
        // Diagnostic (ready gate): one line per companion every 15 s showing which readiness check failed.
        static std::unordered_map<uint32, uint32> lastGateLogSec;
        uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
        bool logIt = false;
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            auto it = lastGateLogSec.find(low);
            if (it == lastGateLogSec.end() || nowSec - it->second >= 15)
            {
                lastGateLogSec[low] = nowSec;
                logIt = true;
            }
        }
        if (logIt)
        {
            bool const lifecycleReady = coopGroup && CompanionBrain::IsCoopGroupReadyForPull(group);
            LOG_INFO("playerbots",
                     "[Companion] {} ready gate: reason={} coop={} lifecycleReady={} wipePausing={} pauseElapsed={}",
                     bot->GetName(), rosterDecision.reason, coopGroup, lifecycleReady, wipePausing, pol.pauseElapsed);
        }
        return false;
    }
    if (CompanionClass::BlockPullForConsumables(botAI))
        return false;
    return true;
}

// --- Far pulls (step 3) -------------------------------------------------------------------------------------------

constexpr float PACK_RADIUS = 15.0f;        // a path passing this close to another pullable unit goes through a pack
constexpr uint32 FAR_RECHECK_MS = 2000;     // the far search runs at most this often per companion
constexpr size_t FAR_PATH_CHECKS = 6;       // reachable pullable units that get compared by path length
constexpr size_t FAR_CANDIDATE_SCAN = 24;   // max straight-line candidates scanned (skips PATHFIND_NOPATH across cliffs/floors)

struct FarCache
{
    uint32 atMs = 0;
    bool found = false;
    ObjectGuid guid;
};

// Per-companion state tables guarded by gStateMutex (declared above ReadyToPull).
std::unordered_map<uint32, FarCache> gFarCache;        // low guid -> last far search
std::unordered_map<uint32, uint32> gWaitLog;           // low guid -> seconds of the last "waiting for group" line
// Issue #284 diagnostic: which branch of the lead pull action last ran for this tank, when, and which members the
// far-walk check waived as "ahead". Printed on the "lead decision" line; logging only, never read by a decision.
struct LeadBranchNote
{
    char const* kind = "none";
    uint32 atSec = 0;
    std::string waived;
};
std::unordered_map<uint32, LeadBranchNote> gLeadBranch;
std::unordered_map<uint32, ObjectGuid> gLastAttack;    // low guid -> last attack target (empty = follow tank)
std::unordered_map<uint32, CompanionCoopLifecycle::CoopParkDeathTracker> gParkDeathTrackers;  // #284 tank low guid -> member deaths while tank alive & out of combat
struct MemberDeathStamp { uint32 atSec = 0; uint32 instanceId = 0; };
std::unordered_map<uint32, MemberDeathStamp> gMemberDiedAt;      // #284 member low guid -> last coop dungeon death (gates route rejoin to 180s)
std::unordered_map<uint32, uint32> gRejoinStartedAt;             // #284 member low guid -> uptime sec rejoin started (kReturnTimeoutSec cap, 480 s)
std::unordered_map<uint32, std::size_t> gRejoinHighWaterWp;      // #355 member low guid -> monotonic highest rejoin waypoint index

// #355 C: a bot-only member is returning while its rejoin is active and not timed out (the same timers as
// FindCoopRejoinWaypointForFollower; the rejoin itself logs start / arrived / timeout).
bool CoopMemberReturnStatus(Player* member)
{
    if (!member || !member->IsAlive() || sCompanionBotMgr.IsGroupedWithOwner(member) ||
        !sCompanionBotMgr.IsInAuthorizedCoopGroup(member))
        return false;
    uint32 const low = member->GetGUID().GetCounter();
    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
    std::lock_guard<std::mutex> lock(gStateMutex);
    auto dit = gMemberDiedAt.find(low);
    if (dit == gMemberDiedAt.end() || dit->second.instanceId != member->GetInstanceId() || nowSec < dit->second.atSec)
        return false;
    // The hold exists only for a started rejoin. Once started, it is capped by kReturnTimeoutSec, not by the
    // death-to-rejoin window (that window only decides whether a rejoin may start).
    auto sit = gRejoinStartedAt.find(low);
    if (sit == gRejoinStartedAt.end())
        return false;
    return !CompanionCoopReturn::ReturnTimedOut(sit->second, nowSec);
}
std::unordered_map<uint32, ObjectGuid> gNotYetSaid;    // low guid -> skull already refused with "Not yet."
std::unordered_map<uint32, ObjectGuid> gChainLogged;   // low guid -> skull already logged as a chain pull
std::unordered_map<uint32, ObjectGuid> gChainPulled;   // low guid -> unit the chain pull opened on

// Lead v2: per-DPS target persistence state.
struct PersistState
{
    ObjectGuid lockedGuid;
    uint32 unreachableSinceMs = 0;
    float minDistSeen = 0.0f;
    ObjectGuid lastSwitchedSkull;
};
std::unordered_map<uint32, PersistState> gPersist;          // DPS low guid -> target persistence state
std::unordered_map<ObjectGuid, uint32> gTankAttackStart;    // mob guid -> getMSTime when tank first attacked it

// --- Kill Order v1 (AiPlayerbot.Companion.Lead.KillOrder, default 0 until owner tests) ---------------------------
constexpr uint8 ORDER_ICONS[3] = {CompanionLead::SKULL_ICON, CompanionLead::CROSS_ICON, CompanionLead::CIRCLE_ICON};

struct MobOrderInfo
{
    uint32 firstHitMs = 0;
    bool sawHeal = false;
    bool sawCast = false;
    bool sawFlee = false;
    bool sawLowHp = false;
};

struct KillOrderState
{
    bool active = false;
    uint32 packId = 0;
    uint32 pullStartMs = 0;
    bool initialDone = false;
    uint32 nonDeathMoves = 0;   // mark moves without a death or new mob (capped <= 2 per pack)
    std::unordered_map<ObjectGuid, MobOrderInfo> mobs;
    std::set<ObjectGuid> lastAlive;
    std::vector<ObjectGuid> order;
    std::array<ObjectGuid, 8> botPlacedIcon = {};
    std::array<ObjectGuid, 8> ownerLockedIcon = {};
};

std::unordered_map<uint32, KillOrderState> gKillOrders;   // group low guid -> kill order state
uint32 gNextPackId = 1;

// Single mark-placement helper for lead mode (issue #86): keeps group target icons and botPlacedIcon ownership
// records in sync everywhere the lead sets or clears a raid icon. Both pull-time and UpdateKillOrder mark
// writes run on the single elected lead bot's update thread.
void SetLeadIcon(Group* group, Player* lead, uint8 icon, ObjectGuid targetGuid, KillOrderState* localState = nullptr)
{
    if (!group || !lead || icon >= 8)
        return;
    if (group->GetTargetIcon(icon) != targetGuid)
        group->SetTargetIcon(icon, lead->GetGUID(), targetGuid);
    if (localState)
    {
        localState->botPlacedIcon[icon] = targetGuid;
        return;
    }
    // Recorded with kill order off too: the pull moves only a skull the lead itself placed.
    uint32 const gid = group->GetGUID().GetCounter();
    std::lock_guard<std::mutex> lock(gStateMutex);
    gKillOrders[gid].botPlacedIcon[icon] = targetGuid;
}

bool LeadPlacedIcon(Group* group, uint8 icon, ObjectGuid targetGuid)
{
    if (!group || icon >= 8)
        return false;
    std::lock_guard<std::mutex> lock(gStateMutex);
    auto it = gKillOrders.find(group->GetGUID().GetCounter());
    return it != gKillOrders.end() && it->second.botPlacedIcon[icon] == targetGuid;
}

bool IsCastingHeal(Unit* unit)
{
    for (CurrentSpellTypes t : {CURRENT_GENERIC_SPELL, CURRENT_CHANNELED_SPELL})
    {
        Spell* sp = unit->GetCurrentSpell(t);
        SpellInfo const* info = sp ? sp->GetSpellInfo() : nullptr;
        if (!info)
            continue;
        for (uint8 i = 0; i < MAX_SPELL_EFFECTS; ++i)
        {
            uint32 const eff = info->Effects[i].Effect;
            if (eff == SPELL_EFFECT_HEAL || eff == SPELL_EFFECT_HEAL_PCT || eff == SPELL_EFFECT_HEAL_MAX_HEALTH ||
                eff == SPELL_EFFECT_HEAL_MECHANICAL)
                return true;
            if (eff == SPELL_EFFECT_APPLY_AURA && info->Effects[i].ApplyAuraName == SPELL_AURA_PERIODIC_HEAL)
                return true;
        }
    }
    return false;
}

bool IsCastingAnySpell(Unit* unit)
{
    return unit->GetCurrentSpell(CURRENT_GENERIC_SPELL) != nullptr ||
           unit->GetCurrentSpell(CURRENT_CHANNELED_SPELL) != nullptr;
}

char const* OrderIconName(uint8 icon)
{
    if (icon == CompanionLead::SKULL_ICON)
        return "Skull";
    if (icon == CompanionLead::CROSS_ICON)
        return "X";
    if (icon == CompanionLead::CIRCLE_ICON)
        return "Circle";
    return "?";
}

void NoteTankAttack(Unit* target)
{
    if (!target)
        return;
    uint32 const now = getMSTime();
    ObjectGuid const guid = target->GetGUID();
    std::lock_guard<std::mutex> lock(gStateMutex);
    if (gTankAttackStart.size() > 32)
    {
        for (auto it = gTankAttackStart.begin(); it != gTankAttackStart.end();)
        {
            if (getMSTimeDiff(it->second, now) > 60000)
                it = gTankAttackStart.erase(it);
            else
                ++it;
        }
    }
    if (gTankAttackStart.find(guid) == gTankAttackStart.end())
        gTankAttackStart[guid] = now;
}

// Lead v2 (2c): true when unit is engaged with the group AND (has threat on tank, targets a group member, or
// TankEngageSeconds have elapsed since the tank started attacking it). Never true for an unengaged mob.
bool TankEngagedForDps(Player* tank, Unit* unit, Group* group, uint32 nowMs)
{
    if (!unit || !group || !unit->IsAlive())
        return false;
    bool const engagedGroup = EngagedWithGroup(unit, group);
    if (!engagedGroup && !unit->IsInCombat())
        return false;
    if (tank)
    {
        if (unit->GetThreatMgr().GetThreat(tank) > 0.0f || unit->GetVictim() == tank)
            return true;
    }
    if (Unit* mobVictim = unit->GetVictim())
        if (group->IsMember(mobVictim->GetGUID()))
            return true;
    uint32 startMs = 0;
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        auto it = gTankAttackStart.find(unit->GetGUID());
        if (it != gTankAttackStart.end())
            startMs = it->second;
    }
    uint32 const engageMs = sPlayerbotAIConfig.companionLeadTankEngageSeconds * IN_MILLISECONDS;
    if (startMs != 0 && unit->IsInCombat() && getMSTimeDiff(startMs, nowMs) >= engageMs)
        return true;
    return false;
}

// Lead v2 + Issue #35/#77: bounded healer tether check before a NEW pull only.
// Returns true when pull is allowed; when blocked past regroupAfterMs, populates outRegroupTarget
// so the tank actively moves back toward the healer instead of waiting in place forever.
bool CheckHealerTetherForNewPull(PlayerbotAI* botAI, Group* group, Player** outRegroupTarget = nullptr)
{
    if (outRegroupTarget)
        *outRegroupTarget = nullptr;
    Player* bot = botAI->GetBot();
    uint32 const low = bot->GetGUID().GetCounter();
    if (!sPlayerbotAIConfig.companionLeadHealerTetherEnabled)
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        gHealerTether.erase(low);
        return true;
    }
    uint32 const now = getMSTime();

    bool const engagedSkull = (SkullUnit(botAI, true) != nullptr);
    bool hasAnyHealerSlot = false;
    Player* healer = FindGroupHealer(bot, group, &hasAnyHealerSlot);
    bool const healerAliveInInstance = healer && healer->IsAlive() && SameExactInstance(bot, healer);
    float const maxRange = sPlayerbotAIConfig.companionLeadHealerTetherRange;
    float const dist = healerAliveInInstance ? bot->GetDistance(healer) : 999.0f;
    bool const inLos = healerAliveInInstance && bot->IsWithinLOSInMap(healer);
    uint32 const healerMaxMana = healerAliveInInstance ? healer->GetMaxPower(POWER_MANA) : 0u;
    uint32 const healerManaPct =
        healerMaxMana > 0 ? (healer->GetPower(POWER_MANA) * 100 / healerMaxMana) : 100u;
    // Hard safety policy: never allow owner override if healer is dead/absent or completely OOM (0% mana).
    bool const healerSafeForOverride = healerAliveInInstance && !(healerMaxMana > 0 && healerManaPct == 0);

    uint32 const waitMs = sPlayerbotAIConfig.companionLeadHealerTetherWaitSeconds * IN_MILLISECONDS;
    uint32 const regroupMs = waitMs + CompanionPullReadinessLogic::DEFAULT_TETHER_REGROUP_EXTRA_MS;
    bool firstWait = false;
    CompanionPullReadinessLogic::TetherDecision tdec;
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        HealerTetherState& st = gHealerTether[low];
        bool const overrideActive = (st.overrideSetMs != 0 && getMSTimeDiff(st.overrideSetMs, now) < 15000);
        if (!overrideActive)
            st.overrideSetMs = 0;

        uint32 const waitedMs = st.waitingSinceMs != 0 ? getMSTimeDiff(st.waitingSinceMs, now) : 0u;
        CompanionPullReadinessLogic::TetherInput tin;
        tin.hasAnyHealerSlot = hasAnyHealerSlot;
        tin.healerAliveInInstance = healerAliveInInstance;
        tin.healerInRangeAndLos = healerAliveInInstance && dist <= maxRange && inLos;
        tin.healerSafeForOwnerOverride = healerSafeForOverride;
        tin.ownerOverrideActive = overrideActive;
        tin.engagedSkull = engagedSkull;
        tin.waitedMs = waitedMs;
        tin.waitAnnounceMs = waitMs;
        tin.regroupAfterMs = regroupMs;
        tin.stallWatchdogMs = CompanionPullReadinessLogic::DEFAULT_TETHER_WATCHDOG_MS;
        tin.alreadyAnnounced = st.announced;
        tin.watchdogLogged = st.watchdogLogged;

        tdec = CompanionPullReadinessLogic::EvaluateHealerTether(tin);
        if (tdec.allowPull)
        {
            st.waitingSinceMs = 0;
            st.announced = false;
            st.watchdogLogged = false;
            st.regroupHealerGuid.Clear();
            return true;
        }

        if (st.waitingSinceMs == 0)
        {
            st.waitingSinceMs = now;
            st.announced = false;
            st.watchdogLogged = false;
            firstWait = true;
        }
        if (tdec.shouldAnnounce)
            st.announced = true;
        if (tdec.shouldLogWatchdog)
            st.watchdogLogged = true;
        if (tdec.shouldRegroup && healerAliveInInstance)
            st.regroupHealerGuid = healer->GetGUID();
        else
            st.regroupHealerGuid.Clear();
    }

    if (tdec.shouldRegroup && healerAliveInInstance && outRegroupTarget)
        *outRegroupTarget = healer;

    char const* healerName = healer ? healer->GetName().c_str() : "none";
    if (firstWait)
        LOG_INFO("playerbots", "[Companion] {} healer tether wait: reason={} healer={} dist={:.1f} los={}",
                 bot->GetName(), tdec.reason, healerName, dist, inLos ? 1 : 0);
    if (tdec.shouldAnnounce)
    {
        botAI->SayToParty("Waiting for heals.");
        LOG_INFO("playerbots", "[Companion] {} healer tether: Waiting for heals. (reason={} healer={} dist={:.1f} los={})",
                 bot->GetName(), tdec.reason, healerName, dist, inLos ? 1 : 0);
    }
    if (tdec.shouldLogWatchdog)
    {
        LOG_WARN("playerbots",
                 "[Companion] {} healer tether stall watchdog: reason={} healer={} dist={:.1f} los={} regroup={}",
                 bot->GetName(), tdec.reason, healerName, dist, inLos ? 1 : 0, healerAliveInInstance ? 1 : 0);
    }
    // Refusing the pull is not enough: the pull trigger goes quiet, so a walk already under way would carry the tank
    // on and away from the healer. Stop it here, unless it is on its way back to the healer or already fighting.
    if (!tdec.shouldRegroup && !bot->IsInCombat() && bot->isMoving())
        bot->StopMoving();
    return false;
}

constexpr uint32 CHAIN_RECHECK_MS = 1000;   // the chain check (owner mana, health, engaged count) is cached this long

struct ChainCache
{
    uint32 atMs = 0;
    bool valid = false;
    std::string reason;   // empty when the chain pull is allowed
    uint32 engaged = 0;
    uint32 manaPct = 0;
};
std::unordered_map<uint32, ChainCache> gChainCache;

// Walking distance: the walk from the bot to the unit along the path, in yards.
float PathLength(Player* bot, Movement::PointsArray const& points)
{
    float len = 0.0f;
    float px = bot->GetPositionX();
    float py = bot->GetPositionY();
    for (auto const& point : points)
    {
        float dx = point.x - px;
        float dy = point.y - py;
        len += std::sqrt(dx * dx + dy * dy);
        px = point.x;
        py = point.y;
    }
    return len;
}

// The other pullable unit that a path point passes within PACK_RADIUS of, if any. One substitution, no recursion.
// Requires same-floor Z proximity (<= 6 yd) and LOS from the tank so mobs on other floors or behind walls are skipped.
Unit* PackOnPath(Player* bot, Movement::PointsArray const& points, std::vector<Unit*> const& pullables, Unit* target)
{
    for (auto const& point : points)
    {
        for (Unit* other : pullables)
        {
            if (other == target)
                continue;
            float dx = other->GetPositionX() - point.x;
            float dy = other->GetPositionY() - point.y;
            float dz = std::fabs(other->GetPositionZ() - point.z);
            if (dz <= 6.0f && std::sqrt(dx * dx + dy * dy) < PACK_RADIUS &&
                (!bot || bot->IsWithinLOSInMap(other)))
                return other;
        }
    }
    return nullptr;
}

// Owner rule: Prot Warriors keep their master pull behaviour unchanged in owner-led groups unless opted in,
// while bot-only coop groups enable enhanced pull selection, pre-pull Shout, and ranged opener (#367 D).
bool TankPullEnhanced(Player* bot)
{
    if (!bot)
        return false;
    bool const isWarrior = (bot->getClass() == CLASS_WARRIOR);
    bool const warriorEnhancedCfg =
        sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.TankPull.WarriorEnhanced", false, false);
    bool const groupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(bot);
    bool const inAuthCoop = !groupedWithOwner && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
    return CompanionPullReadinessLogic::ShouldUseEnhancedTankPull(
        isWarrior, warriorEnhancedCfg, groupedWithOwner, inAuthCoop);
}

// In an owner-led run the tank does not open on a boss or a far higher mob without a mark.
bool SkipUnmarked(Player* bot, Unit* unit)
{
    if (!sCompanionBotMgr.IsGroupedWithOwner(bot))
        return false;   // bot-only runs have to take bosses
    Creature* creature = unit->ToCreature();
    return creature && CompanionPull::LeaveForOwner(creature->IsDungeonBoss() || creature->isWorldBoss(),
                                                    creature->GetLevel(), bot->GetLevel());
}

// Pullable units within the search range, ranked by path distance (the 6 nearest in straight line get a path check).
Unit* FindFarPull(PlayerbotAI* botAI)
{
    Player* bot = botAI->GetBot();
    float range = sPlayerbotAIConfig.companionLeadSearchRange;

    std::list<Unit*> units;
    Acore::AnyUnitInObjectRangeCheck check(bot, range);
    Acore::UnitListSearcher<Acore::AnyUnitInObjectRangeCheck> searcher(bot, units, check);
    Cell::VisitObjects(bot, searcher, range);

    std::vector<Unit*> pullables;
    for (Unit* unit : units)
        if (IsPullable(bot, unit) && !PullBlocked(bot, unit))
            pullables.push_back(unit);
    float const botZ = bot->GetPositionZ();
    bool const ownerGrouped = sCompanionBotMgr.IsGroupedWithOwner(bot);
    bool const authCoop = !ownerGrouped && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
    bool const botInWater = bot->IsInWater();
    float wpX = 0.0f, wpY = 0.0f, wpZ = 0.0f;
    bool const hasWp = authCoop && CompanionBrain::PeekCoopProgressionWaypoint(bot, wpX, wpY, wpZ);
    float const botToWp = hasWp ? bot->GetDistance(wpX, wpY, wpZ) : 0.0f;
    auto farScore = [bot, botZ, hasWp, wpX, wpY, wpZ, botToWp](Unit* u) -> float {
        float const d = bot->GetDistance(u);
        float s = CompanionPullReadinessLogic::FarPullSortScore(d, std::fabs(u->GetPositionZ() - botZ));
        if (hasWp)
            s += CompanionTankPullLogic::WaypointProgressPenalty(d, botToWp, u->GetDistance(wpX, wpY, wpZ),
                                                                 u->GetPositionZ(), wpZ);
        return s;
    };
    std::sort(pullables.begin(), pullables.end(), [&farScore](Unit* a, Unit* b) {
        return farScore(a) < farScore(b);
    });

    Unit* best = nullptr;
    float bestScore = std::numeric_limits<float>::max();
    float limit = range * 1.5f;
    size_t scanLimit = std::min(FAR_CANDIDATE_SCAN, pullables.size());
    size_t reachableChecked = 0;
    for (size_t i = 0; i < scanLimit && reachableChecked < FAR_PATH_CHECKS; ++i)
    {
        Unit* candidate = pullables[i];
        if (bot->GetDistance(candidate) > limit)
            continue;
        float const candDz = candidate->GetPositionZ() - botZ;
        if (CompanionPullReadinessLogic::ShouldAbortPullInWater(ownerGrouped, authCoop, botInWater, candDz))
        {
            LogCoopWaterPullDrop(bot, candidate, std::fabs(candDz), "far");
            continue;
        }
        PathGenerator path(bot);
        path.CalculatePath(candidate->GetPositionX(), candidate->GetPositionY(), candidate->GetPositionZ());
        uint32 const pathType = path.GetPathType();
        if (CompanionPullReadinessLogic::ShouldRejectFarPullPath(ownerGrouped, authCoop,
                                                                 (pathType & PATHFIND_NOPATH) != 0,
                                                                 (pathType & PATHFIND_INCOMPLETE) != 0, candDz))
        {
            if (authCoop && (pathType & PATHFIND_INCOMPLETE) != 0 && !(pathType & PATHFIND_NOPATH))
            {
                uint32 const low = bot->GetGUID().GetCounter();
                uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
                bool shouldLog = false;
                {
                    std::lock_guard<std::mutex> lk(gStateMutex);
                    auto it = gDzNoPathLogAt.find(low);
                    if (it == gDzNoPathLogAt.end() || nowSec - it->second >= 10)
                    {
                        gDzNoPathLogAt[low] = nowSec;
                        shouldLog = true;
                    }
                }
                if (shouldLog)
                    LOG_INFO("playerbots",
                             "[Companion] {} branch=coop_dz_nopath_drop target={} entry={} pathType={} dz={:.1f} "
                             "inWater={}",
                             bot->GetName(), candidate->GetName(), candidate->GetEntry(), pathType, std::fabs(candDz),
                             botInWater ? 1 : 0);
            }
            // #356: a bot-only tank that just rejected this target for its path must not pick it again next tick.
            // Block it for the usual set-aside window, so the other pullables (and the skull) are chosen instead.
            if (authCoop)
            {
                bool newlyBlocked = false;
                {
                    std::lock_guard<std::mutex> lock(gUnreachableMutex);
                    newlyBlocked = gUnreachable.Block(bot->GetGUID().GetCounter(), candidate->GetGUID().GetRawValue(),
                                                      getMSTime());
                }
                if (newlyBlocked)
                    LOG_INFO("playerbots",
                             "[Companion] {} coop_nopath_block target={} entry={} pathType={} dz={:.1f} for {} s",
                             bot->GetName(), candidate->GetName(), candidate->GetEntry(), pathType, std::fabs(candDz),
                             CompanionPull::BLOCK_MS / 1000);
            }
            continue;
        }
        Movement::PointsArray const& points = path.GetPath();
        float len = PathLength(bot, points);
        if (len > limit)
            continue;
        ++reachableChecked;
        Unit* target = candidate;
        if (Unit* pack = PackOnPath(nullptr, points, pullables, candidate))
            target = pack;   // never walk through a pack: the nearer pack is pulled first (Z-checked, no LOS so around-corner packs still substitute)
        if (SkipUnmarked(bot, target))
            continue;
        float candScore = CompanionPullReadinessLogic::FarPullSortScore(len, std::fabs(target->GetPositionZ() - botZ));
        if (hasWp)
            candScore += CompanionTankPullLogic::WaypointProgressPenalty(
                len, botToWp, target->GetDistance(wpX, wpY, wpZ), target->GetPositionZ(), wpZ);
        if (!best || candScore < bestScore)
        {
            best = target;
            bestScore = candScore;
        }
    }
    return best;
}

// Cached far search: one real search per FAR_RECHECK_MS per companion, negative results included.
Unit* FarPull(PlayerbotAI* botAI)
{
    Player* bot = botAI->GetBot();
    uint32 low = bot->GetGUID().GetCounter();
    uint32 now = getMSTime();
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        auto it = gFarCache.find(low);
        if (it != gFarCache.end() && getMSTimeDiff(it->second.atMs, now) < FAR_RECHECK_MS)
        {
            if (!it->second.found)
                return nullptr;
            Unit* cached = botAI->GetUnit(it->second.guid);
            if (IsPullable(bot, cached))
                return cached;
            it->second.found = false;   // dead or engaged since the search: nothing until the next search
            return nullptr;
        }
    }

    Unit* found = FindFarPull(botAI);
    std::lock_guard<std::mutex> lock(gStateMutex);
    FarCache& cache = gFarCache[low];
    cache.atMs = now;
    cache.found = found != nullptr;
    cache.guid = found ? found->GetGUID() : ObjectGuid();
    return found;
}

void NoteLeadBranch(Player* bot, char const* kind, std::string waived = std::string())
{
    if (!bot)
        return;
    std::lock_guard<std::mutex> lock(gStateMutex);
    LeadBranchNote& n = gLeadBranch[bot->GetGUID().GetCounter()];
    n.kind = kind;
    n.atSec = static_cast<uint32>(GameTime::GetUptime().count());
    n.waived = std::move(waived);
}

// True when any party member slot is absent from the exact instance, transferring, or more than GroupRange
// from the bot (the tank waits for the group before a far pull; Issue #39). `waivedAhead` (diagnostic, #284) gets the
// names of members skipped because they are ahead toward the target.
bool GroupMemberBehind(Player* bot, Unit const* target = nullptr, std::string* waivedAhead = nullptr)
{
    Group* group = bot ? bot->GetGroup() : nullptr;
    if (!group || !bot->IsInWorld())
        return false;
    float const groupRange = sPlayerbotAIConfig.companionLeadGroupRange;
    float const tankDistToTarget = target ? bot->GetDistance(target) : -1.0f;
    for (Group::MemberSlot const& slot : group->GetMemberSlots())
    {
        if (slot.guid == bot->GetGUID())
            continue;
        Player* member = ObjectAccessor::GetPlayer(*bot, slot.guid);
        if (!member || !SameExactInstance(bot, member) || member->IsBeingTeleported())
            return true;
        float const dist = bot->GetDistance(member);
        float const dz = std::fabs(bot->GetPositionZ() - member->GetPositionZ());
        bool const inLos = bot->IsWithinLOSInMap(member);
        bool const isHealer = PlayerbotAI::IsHeal(member);
        bool const isOwner = sCompanionBotMgr.IsOwner(member);
        if (CompanionPullReadinessLogic::IsGatherRangeWaived(
                CompanionGather::IsGathering(slot.guid.GetCounter()), isHealer, isOwner, dist, dz, inLos, groupRange))
            continue;
        if (target && CompanionPullReadinessLogic::IsMemberAheadTowardTarget(
                          isHealer, isOwner, member->IsAlive(), member->GetDistance(target), tankDistToTarget))
        {
            if (waivedAhead && dist > groupRange)   // only a waiver that changed the answer is worth reporting
            {
                if (!waivedAhead->empty())
                    *waivedAhead += "+";
                *waivedAhead += member->GetName() + Acore::StringFormat(":{:.0f}", dist);
            }
            continue;
        }
        if (dist > groupRange)
            return true;
    }
    return false;
}

// --- Chain pulls (tank, in combat) --------------------------------------------------------------------------------

// The chain check: uses the same unified complete-roster & exact-instance policy as ReadyToPull (Issue #39/#35).
ChainCache CachedChainCheck(PlayerbotAI* botAI)
{
    Player* bot = botAI->GetBot();
    uint32 low = bot->GetGUID().GetCounter();
    uint32 now = getMSTime();
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        auto it = gChainCache.find(low);
        if (it != gChainCache.end() && it->second.valid && getMSTimeDiff(it->second.atMs, now) < CHAIN_RECHECK_MS)
            return it->second;
    }

    ChainCache result;
    result.atMs = now;
    result.valid = true;
    Group* group = bot->GetGroup();
    CompanionBotMgr& mgr = sCompanionBotMgr;
    if (!group)
    {
        result.reason = "not in a group";
    }
    else
    {
        bool const coopGroup = !mgr.IsGroupedWithOwner(bot) && mgr.IsInAuthorizedCoopGroup(bot);
        uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
        bool wipePausing = false;
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            wipePausing = gWipes.Pausing(bot->GetInstanceId(), nowSec);
        }

        std::vector<Unit*> engaged;
        auto roster = BuildRosterSnapshot(bot, group, coopGroup, &engaged);
        result.engaged = static_cast<uint32>(engaged.size());

        CompanionPullReadinessLogic::RosterReadinessPolicy pol;
        pol.isChainPull = true;
        pol.requireInRange = false;
        pol.isCoopGroup = coopGroup;
        pol.wipePausing = wipePausing;
        pol.minMemberHealthPct = static_cast<float>(sPlayerbotAIConfig.companionChainMinMemberHealthPct);
        pol.minHealerManaPct = sPlayerbotAIConfig.companionChainMinHealerManaPct;
        pol.maxEngagedForChain = sPlayerbotAIConfig.companionChainMaxEngaged;
        pol.engagedCount = result.engaged;

        auto eval = CompanionPullReadinessLogic::EvaluateRosterReadiness(roster, pol);
        result.manaPct = eval.healerManaPct;
        if (!eval.ready)
            result.reason = eval.reason;
    }

    std::lock_guard<std::mutex> lock(gStateMutex);
    gChainCache[low] = result;
    return result;
}

// After a chain pull: the unit the tank opened on, while it is engaged with the tank and the anchor
// (actual healer if present, else owner) is over 10 yards away in the exact same instance.
Unit* ChainReturnUnit(PlayerbotAI* botAI)
{
    Player* bot = botAI->GetBot();
    uint32 low = bot->GetGUID().GetCounter();
    ObjectGuid guid;
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        auto it = gChainPulled.find(low);
        if (it == gChainPulled.end())
            return nullptr;
        guid = it->second;
    }
    Unit* unit = botAI->GetUnit(guid);
    if (!unit || !unit->IsAlive() || !SameExactInstance(bot, unit) || !unit->IsEngagedBy(bot))
        return nullptr;
    CompanionBotMgr& mgr = sCompanionBotMgr;
    bool const coopGroup = !mgr.IsGroupedWithOwner(bot) && mgr.IsInAuthorizedCoopGroup(bot);
    Player* anchor = nullptr;
    if (coopGroup)
    {
        anchor = FindGroupHealer(bot, bot->GetGroup());
    }
    else if (Player* onlineOwner = mgr.FindOwnerOnlineFor(bot))
    {
        anchor = ObjectAccessor::GetPlayer(*bot, onlineOwner->GetGUID());
    }
    if (!anchor || !SameExactInstance(bot, anchor) || bot->GetDistance(anchor) <= 10.0f)
        return nullptr;
    return unit;
}

// Logs a refusal once per skull target.
void RefuseOnce(PlayerbotAI* botAI, Unit* skull, std::string const& reason)
{
    Player* bot = botAI->GetBot();
    uint32 low = bot->GetGUID().GetCounter();
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        auto it = gNotYetSaid.find(low);
        if (it != gNotYetSaid.end() && it->second == skull->GetGUID())
            return;
        gNotYetSaid[low] = skull->GetGUID();
    }
    botAI->SayToParty("Not yet.");
    LOG_INFO("playerbots", "[Companion] {} refused chain pull {}: {}", bot->GetName(), skull->GetName(), reason);
}
}  // namespace

namespace CompanionLead
{
Player* GroupLead(Group* group, Player const* reference)
{
    if (!group)
        return nullptr;

    // Group-level eligibility (independent of caller's map so an out-of-instance member can never evict the active
    // dungeon lead from gGroupLead). LeadActive already requires dungeon/raid map, LeadModeOn, and authorized group;
    // IsCompanion is kept explicitly here as defense-in-depth.
    CompanionBotMgr& mgr = sCompanionBotMgr;
    auto eligible = [group, &mgr](Player* p) -> bool {
        return p && p->IsInWorld() && p->GetGroup() == group && mgr.IsCompanion(p) && LeadActive(p) &&
               PlayerbotAI::IsTank(p);
    };

    Map* const refMap = (reference && reference->IsInWorld()) ? reference->GetMap() : nullptr;
    auto matchRefMap = [refMap](Player* p) -> Player* {
        if (!p)
            return nullptr;
        return (!refMap || p->GetMap() == refMap) ? p : nullptr;
    };

    uint32 const gid = group->GetGUID().GetCounter();
    ObjectGuid cached;
    {
        std::lock_guard<std::mutex> lock(gLeadMutex);
        auto it = gGroupLead.find(gid);
        if (it != gGroupLead.end())
            cached = it->second;
    }

    Player* cur = !cached.IsEmpty() ? ObjectAccessor::FindConnectedPlayer(cached) : nullptr;
    bool const valid = eligible(cur);
    // Stability policy (issue #83): keep the current lead while alive OR while the group is in combat so lead
    // never flips mid-fight on a tank death and bounces back on resurrection.
    if (valid && (cur->IsAlive() || GroupInCombat(group)))
        return matchRefMap(cur);

    // Deterministic re-election out of combat (or when no valid lead exists): alive eligible tank with lowest GUID.
    Player* best = nullptr;
    uint32 bestLow = UINT32_MAX;
    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* member = itr->GetSource();
        if (!member || !member->IsAlive() || !eligible(member))
            continue;
        uint32 const low = member->GetGUID().GetCounter();
        if (!best || low < bestLow)
        {
            best = member;
            bestLow = low;
        }
    }

    // If no alive eligible tank exists (e.g. solo tank died out of combat) and the cached lead is still valid in
    // the group, retain it to avoid strategy churn and repeated "lead elected" log spam while resurrecting.
    if (!best && valid)
        return matchRefMap(cur);

    ObjectGuid const elected = best ? best->GetGUID() : ObjectGuid::Empty;
    uint32 const nowMs = getMSTime();
    std::vector<std::pair<uint32, ObjectGuid>> pruneSnapshot;
    {
        std::lock_guard<std::mutex> lock(gLeadMutex);
        if (elected.IsEmpty())
            gGroupLead.erase(gid);
        else
            gGroupLead[gid] = elected;
        if (gGroupLead.size() > 64 && getMSTimeDiff(gLastLeadPruneMs, nowMs) >= 60000)
        {
            gLastLeadPruneMs = nowMs;
            pruneSnapshot.assign(gGroupLead.begin(), gGroupLead.end());
        }
    }
    if (!pruneSnapshot.empty())
    {
        std::vector<std::pair<uint32, ObjectGuid>> staleEntries;
        for (auto const& [k, v] : pruneSnapshot)
        {
            if (k == gid)
                continue;
            Player* p = ObjectAccessor::FindConnectedPlayer(v);
            if (!p || !p->GetGroup() || p->GetGroup()->GetGUID().GetCounter() != k)
                staleEntries.emplace_back(k, v);
        }
        if (!staleEntries.empty())
        {
            std::lock_guard<std::mutex> lock(gLeadMutex);
            for (auto const& [k, v] : staleEntries)
                if (auto it = gGroupLead.find(k); it != gGroupLead.end() && it->second == v)
                    gGroupLead.erase(it);
        }
    }
    if (best && elected != cached)
        LOG_INFO("playerbots", "[Companion] group={} lead elected -> {}[{}]", gid, best->GetName(), bestLow);
    return matchRefMap(best);
}

bool IsGroupLead(Player* bot)
{
    if (!bot || !bot->GetGroup() || !LeadActive(bot))
        return false;
    return bot == GroupLead(bot->GetGroup(), bot);
}

bool GroupHasActiveFight(Group* group)
{
    if (!group)
        return false;
    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* member = itr->GetSource();
        if (!member || !member->IsInWorld())
            continue;
        for (Unit* attacker : member->getAttackers())
            if (attacker && attacker->IsAlive() && attacker->IsInWorld() && attacker->IsCreature())
                return true;
    }
    return false;
}

Player* MeleeFollowTarget(PlayerbotAI* botAI)
{
    if (!sPlayerbotAIConfig.companionLeadMeleeFollowTank || !botAI)
        return nullptr;
    Player* bot = botAI->GetBot();
    if (!bot || !LeadActive(bot) || IsGroupLead(bot) || PlayerbotAI::IsHeal(bot) ||
        !PlayerbotAI::IsMelee(bot))
        return nullptr;
    Player* tank = FindCompanionTank(bot->GetGroup(), bot);
    if (!tank || tank == bot || tank->GetMapId() != bot->GetMapId())
        return nullptr;
    return tank;
}

Player* HealerFollowTarget(PlayerbotAI* botAI)
{
    if (!botAI)
        return nullptr;
    Player* bot = botAI->GetBot();
    if (!bot || !LeadActive(bot) || IsGroupLead(bot) || !PlayerbotAI::IsHeal(bot))
        return nullptr;
    Player* tank = FindCompanionTank(bot->GetGroup(), bot);
    if (!tank || tank == bot || tank->GetMapId() != bot->GetMapId())
        return nullptr;
    return tank;
}

void NoteDeath(Player* victim)
{
    CompanionTelemetry::OnBotDeath(victim);   // Crucible: before the dungeon filter, a death anywhere counts
    if (!victim || !victim->GetMap() || !victim->GetMap()->IsDungeon())
        return;
    Group* group = victim->GetGroup();
    if (!group)
        return;
    // #284 (a,b): In bot-only coop dungeons, mark member death time (for bounded 180s graveyard-return route rejoin)
    // and record non-tank deaths against the lead tank when the tank is alive and out of combat.
    if (!sCompanionBotMgr.IsGroupedWithOwner(victim) && sCompanionBotMgr.IsInAuthorizedCoopGroup(victim))
    {
        uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
        uint32 const instId = victim->GetInstanceId();
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            gMemberDiedAt[victim->GetGUID().GetCounter()] = {nowSec, instId};
            gRejoinStartedAt.erase(victim->GetGUID().GetCounter());
            gRejoinHighWaterWp.erase(victim->GetGUID().GetCounter());
        }
        if (Player* tank = GroupLead(group, victim);
            tank && tank != victim && tank->IsAlive() && !tank->IsInCombat() && SameExactInstance(victim, tank))
        {
            float safeX = 0.0f, safeY = 0.0f, safeZ = 0.0f;
            std::size_t segIdx = 0;
            if (CompanionBrain::SelectCoopPreviousSafeWaypoint(tank, safeX, safeY, safeZ, &segIdx))
            {
                uint32 const tankLow = tank->GetGUID().GetCounter();
                bool triggered = false;
                uint32 deaths = 0;
                {
                    std::lock_guard<std::mutex> lock(gStateMutex);
                    auto& tracker = gParkDeathTrackers[tankLow];
                    triggered = tracker.RecordMemberDeath(tank->GetPositionX(), tank->GetPositionY(),
                                                          tank->GetPositionZ(), nowSec, segIdx, safeX, safeY, safeZ,
                                                          instId);
                    deaths = tracker.deathsAtSpot;
                }
                if (triggered)
                    LOG_INFO("playerbots",
                             "[Companion] {} retreat_regroup armed after {} member deaths while tank out of combat at ({:.1f},{:.1f},{:.1f}) -> safe wp ({:.1f},{:.1f},{:.1f})",
                             tank->GetName(), deaths, tank->GetPositionX(), tank->GetPositionY(), tank->GetPositionZ(),
                             safeX, safeY, safeZ);
            }
        }
    }
    // Map-local lookups only; a released ghost is on another map and so counts as dead.
    for (Group::MemberSlot const& slot : group->GetMemberSlots())
    {
        if (slot.guid == victim->GetGUID())
            continue;
        Player* member = ObjectAccessor::GetPlayer(*victim, slot.guid);
        if (member && member->IsInWorld() && member->IsAlive())
            return;
    }
    uint32 const now = static_cast<uint32>(GameTime::GetUptime().count());
    std::lock_guard<std::mutex> lock(gStateMutex);
    if (gWipes.Note(victim->GetInstanceId(), now))
        LOG_INFO("playerbots", "[Companion] wipe in instance {} (last death: {})", victim->GetInstanceId(),
                 victim->GetName());
}

void NoteBossKill(Player* killer, Creature* killed)
{
    if (!killer || !killed || !(killed->IsDungeonBoss() || killed->isWorldBoss()))
        return;
    CompanionTelemetry::OnBossKilled(killer, killed);
    std::lock_guard<std::mutex> lock(gStateMutex);
    gWipes.Reset(killed->GetInstanceId());
}

bool NotifyOwnerPullCommand(PlayerbotAI* botAI, Player* requester)
{
    // The owner saying pull clears a wipe halt.
    if (botAI && botAI->GetBot() && (!requester || sCompanionBotMgr.IsOwner(requester)))
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        gWipes.Reset(botAI->GetBot()->GetInstanceId());
    }
    if (!botAI || !sPlayerbotAIConfig.companionLeadHealerTetherEnabled)
        return false;
    Player* bot = botAI->GetBot();
    if (!bot || !LeadActive(bot) || !IsGroupLead(bot))
        return false;
    if (requester && !sCompanionBotMgr.IsOwner(requester))
        return false;

    uint32 const low = bot->GetGUID().GetCounter();
    uint32 const now = getMSTime();
    bool wasWaiting = false;
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        HealerTetherState& st = gHealerTether[low];
        wasWaiting = (st.waitingSinceMs != 0);
        st.waitingSinceMs = 0;
        st.announced = false;
        st.overrideSetMs = now ? now : 1;
    }
    if (wasWaiting)
        LOG_INFO("playerbots", "[Companion] {} healer tether overridden by owner pull command", bot->GetName());
    return wasWaiting;
}

Unit* PickPullTarget(PlayerbotAI* botAI, bool* far)
{
    if (far)
        *far = false;
    Player* bot = botAI->GetBot();
    if (!bot || !IsGroupLead(bot) || !ReadyToPull(botAI, false))
        return nullptr;
    {
        bool halted = false;
        bool announce = false;
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            uint32 const uptime = static_cast<uint32>(GameTime::GetUptime().count());
            // Only an owner-led run waits for the owner: a bot-only run has its own retry limit.
            halted = sCompanionBotMgr.IsGroupedWithOwner(bot) && gWipes.Halted(bot->GetInstanceId(), uptime);
            announce = halted && gWipes.Announce(bot->GetInstanceId(), uptime);
        }
        if (announce)
            botAI->SayToParty("We keep wiping. I'll wait: say pull when you want me to go again.");
        if (halted)
            return nullptr;
    }

    Unit* chosen = nullptr;
    bool chosenFar = false;

    // Steps 1 and 2 need the group within GroupRange of the tank.
    bool const readyToPull = ReadyToPull(botAI, true);
    CompanionTelemetry::OnPullReadiness(bot, readyToPull);   // Crucible: edge-only
    if (readyToPull)
    {
        // 1. Skull, anywhere within SkullRange.
        if (Unit* skull = SkullUnit(botAI, false))
            if (!PullBlocked(bot, skull) && SkullHasPath(bot, skull))
                chosen = skull;

        // 2. Nearest pullable unit in line of sight within PullRange, in front of the tank.
        // Non-warrior tanks (and opted-in warriors) use FarPullSortScore (same-floor Z penalty) + cached PackOnPath
        // so tanks pull top-of-ramp packs instead of diving past them toward a lower-floor mob.
        bool const enhanced = TankPullEnhanced(bot);
        Unit* normalBest = nullptr;
        float normalBestDist = sPlayerbotAIConfig.companionLeadPullRange;
        float normalBestScore = std::numeric_limits<float>::max();
        float const botZ = bot->GetPositionZ();
        std::vector<Unit*> normalPullables;
        if (!chosen)
        {
            GuidVector possible = botAI->GetAiObjectContext()->GetValue<GuidVector>("possible targets")->Get();
            for (ObjectGuid guid : possible)
            {
                Unit* unit = botAI->GetUnit(guid);
                if (!IsPullable(bot, unit) || PullBlocked(bot, unit))
                    continue;
                normalPullables.push_back(unit);
                float const dist = bot->GetDistance(unit);
                if (dist > sPlayerbotAIConfig.companionLeadPullRange)
                    continue;
                bool const nearOwnerGrouped = sCompanionBotMgr.IsGroupedWithOwner(bot);
                bool const nearAuthCoop = !nearOwnerGrouped && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
                if (CompanionPullReadinessLogic::ShouldAbortPullInWater(nearOwnerGrouped, nearAuthCoop,
                                                                        bot->IsInWater(), unit->GetPositionZ() - botZ))
                {
                    LogCoopWaterPullDrop(bot, unit, std::fabs(unit->GetPositionZ() - botZ), "near");
                    NoteLeadBranch(bot, "water_dz_skip");
                    continue;
                }
                if (CompanionPullReadinessLogic::ShouldDeferNearPullForElevation(
                        nearOwnerGrouped, unit->GetPositionZ() - botZ))
                {
                    NoteLeadBranch(bot, "dz_skip");
                    static std::mutex dzLogMutex;
                    static std::unordered_map<uint32, uint32> dzLogAt;
                    uint32 const low = bot->GetGUID().GetCounter();
                    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
                    bool shouldLog = false;
                    {
                        std::lock_guard<std::mutex> lk(dzLogMutex);
                        auto it = dzLogAt.find(low);
                        if (it == dzLogAt.end() || nowSec - it->second >= 10)
                        {
                            dzLogAt[low] = nowSec;
                            shouldLog = true;
                        }
                    }
                    if (shouldLog)
                        LOG_INFO("playerbots", "[Companion] {} branch=dz_skip target={} dz={:.1f}", bot->GetName(),
                                 unit->GetName(), std::fabs(unit->GetPositionZ() - botZ));
                    continue;
                }
                if (!bot->HasInArc(static_cast<float>(M_PI) * 2.0f / 3.0f, unit) ||
                    !bot->IsWithinLOSInMap(unit) || SkipUnmarked(bot, unit))
                    continue;
                float const score =
                    enhanced ? CompanionPullReadinessLogic::FarPullSortScore(dist, std::fabs(unit->GetPositionZ() - botZ))
                             : dist;
                if (score < normalBestScore)
                {
                    normalBest = unit;
                    normalBestDist = dist;
                    normalBestScore = score;
                }
            }
            // Never walk past a closer pack to pull a deeper mob (cached 1.5 s per tank/target to avoid per-tick pathing).
            if (enhanced && normalBest && normalBestDist > PACK_RADIUS)
            {
                struct NormalPathCache { ObjectGuid target; ObjectGuid pack; uint32 atMs = 0; };
                static std::unordered_map<uint32, NormalPathCache> normalPathCache;
                uint32 const low = bot->GetGUID().GetCounter();
                uint32 const nowMs = getMSTime();
                ObjectGuid cachedPack;
                bool hit = false;
                {
                    std::lock_guard<std::mutex> lock(gStateMutex);
                    auto it = normalPathCache.find(low);
                    if (it != normalPathCache.end() && it->second.target == normalBest->GetGUID() &&
                        getMSTimeDiff(it->second.atMs, nowMs) < 1500u)
                    {
                        cachedPack = it->second.pack;
                        hit = true;
                    }
                }
                Unit* pack = nullptr;
                if (hit)
                {
                    if (!cachedPack.IsEmpty())
                        pack = botAI->GetUnit(cachedPack);
                }
                else
                {
                    PathGenerator path(bot);
                    path.CalculatePath(normalBest->GetPositionX(), normalBest->GetPositionY(), normalBest->GetPositionZ());
                    if (!(path.GetPathType() & PATHFIND_NOPATH))
                        pack = PackOnPath(bot, path.GetPath(), normalPullables, normalBest);
                    std::lock_guard<std::mutex> lock(gStateMutex);
                    normalPathCache[low] = {normalBest->GetGUID(), pack ? pack->GetGUID() : ObjectGuid::Empty, nowMs};
                }
                if (pack && std::find(normalPullables.begin(), normalPullables.end(), pack) != normalPullables.end() &&
                    !SkipUnmarked(bot, pack))
                {
                    normalBest = pack;
                    normalBestDist = bot->GetDistance(pack);
                }
            }
        }

        // 2b. Bounded gathering-node guard detour (Issue #38):
        // Only pull a gathering-node guard when it is genuinely on-route (in LOS, in front arc, same dungeon level,
        // strict non-shortcut navmesh path within cap, passes SkipUnmarked, respects owner proximity & healer cohesion,
        // and does not sidetrack past a significantly closer normal progression target).
        if (!chosen)
        {
            if (Unit* guard = CompanionGather::PriorityPull(botAI))
            {
                CompanionPullReadinessLogic::GatherDetourInput gin;
                gin.guardPullable = IsPullable(bot, guard);
                gin.guardBlocked = PullBlocked(bot, guard);
                gin.skipUnmarked = SkipUnmarked(bot, guard);
                gin.guardDirectDist = bot->GetDistance(guard);
                gin.guardDeltaZ = std::fabs(bot->GetPositionZ() - guard->GetPositionZ());
                gin.guardInLos = bot->IsWithinLOSInMap(guard);
                gin.guardInArc = bot->HasInArc(static_cast<float>(M_PI) * 2.0f / 3.0f, guard);
                gin.maxDetourPathYards = std::min<float>(sPlayerbotAIConfig.companionLeadPullRange, 35.0f);
                gin.hasNormalPull = (normalBest != nullptr);
                gin.normalPullDist = normalBestDist;
                gin.ownerLed = sCompanionBotMgr.IsGroupedWithOwner(bot);
                if (!gin.ownerLed)
                {
                    gin.ownerNearGuard = true;
                }
                else
                {
                    Player* owner = sCompanionBotMgr.FindOwnerOnlineFor(bot);
                    gin.ownerNearGuard = owner && SameExactInstance(bot, owner) &&
                                         owner->GetDistance(guard) <= sPlayerbotAIConfig.companionLeadGroupRange;
                }
                bool hasAnyHealerSlot = false;
                Player* healer = FindGroupHealer(bot, bot->GetGroup(), &hasAnyHealerSlot);
                if (!hasAnyHealerSlot)
                {
                    gin.healerReadyForDetour = true;
                }
                else
                {
                    float const tetherRange = sPlayerbotAIConfig.companionLeadHealerTetherRange > 0.0f
                                                  ? sPlayerbotAIConfig.companionLeadHealerTetherRange
                                                  : 40.0f;
                    gin.healerReadyForDetour =
                        (healer != nullptr) && healer->IsAlive() && SameExactInstance(bot, healer) &&
                        !CompanionGather::IsGathering(healer->GetGUID().GetCounter()) &&
                        bot->GetDistance(healer) <= tetherRange && bot->IsWithinLOSInMap(healer);
                }
                if (gin.guardPullable && !gin.guardBlocked && !gin.skipUnmarked &&
                    gin.guardInLos && gin.guardInArc &&
                    gin.guardDeltaZ <= CompanionPullReadinessLogic::MAX_GATHER_LEVEL_DELTA_Z &&
                    gin.guardDirectDist <= gin.maxDetourPathYards && gin.healerReadyForDetour &&
                    (!gin.ownerLed || gin.ownerNearGuard))
                {
                    PathGenerator path(bot);
                    path.CalculatePath(guard->GetPositionX(), guard->GetPositionY(), guard->GetPositionZ());
                    auto const pt = path.GetPathType();
                    auto const& pts = path.GetPath();
                    constexpr uint32 INVALID_PATH_MASK =
                        PATHFIND_NOPATH | PATHFIND_SHORTCUT | PATHFIND_INCOMPLETE | PATHFIND_NOT_USING_PATH;
                    if (!(pt & INVALID_PATH_MASK) && pts.size() >= 2 &&
                        guard->GetExactDist(pts.back().x, pts.back().y, pts.back().z) <= 3.0f)
                    {
                        gin.hasValidPath = true;
                        gin.guardPathDist = PathLength(bot, pts);
                    }
                }
                auto const gdec = CompanionPullReadinessLogic::EvaluateGatherDetourPull(gin);
                if (gdec.allowGuardPull)
                {
                    chosen = guard;
                    LOG_DEBUG("playerbots",
                              "Companion {}: gather-detour pull guard={} dist={:.1f} path={:.1f} normalDist={:.1f} reason={}",
                              bot->GetName(), guard->GetEntry(), gin.guardDirectDist, gin.guardPathDist,
                              gin.hasNormalPull ? gin.normalPullDist : -1.0f, gdec.reason);
                }
            }
        }

        if (!chosen)
            chosen = normalBest;
    }

    // 3. Far pull by path distance. The caller waits for the group and walks to it before pulling.
    if (!chosen)
    {
        chosen = FarPull(botAI);
        chosenFar = (chosen != nullptr);
    }

    if (!chosen)
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        auto it = gHealerTether.find(bot->GetGUID().GetCounter());
        if (it != gHealerTether.end())
        {
            it->second.waitingSinceMs = 0;
            it->second.announced = false;
            it->second.watchdogLogged = false;
            it->second.regroupHealerGuid.Clear();
        }
        return nullptr;
    }

    // Lead v2 (3a): before initiating a NEW pull, require healer within range and LOS (soft 8s tether).
    if (!CheckHealerTetherForNewPull(botAI, bot->GetGroup()))
        return nullptr;

    if (far)
        *far = chosenFar;
    return chosen;
}

Unit* AssistTarget(PlayerbotAI* botAI, std::string* reason)
{
    if (reason)
        reason->clear();
    Player* bot = botAI->GetBot();
    if (!bot || !LeadActive(bot) || IsGroupLead(bot) || PlayerbotAI::IsHeal(bot))
        return nullptr;

    Group* group = bot->GetGroup();
    if (!group)
        return nullptr;

    // #308 N7: In bot-only coop dungeons, non-tank DPS hold behind the tank until the tank has combat/aggro
    // (or the group is already in combat / a mob is attacking this member). LeadActive guarantees authorized coop
    // when !IsGroupedWithOwner. Zero effect on owner-led groups.
    if (!sCompanionBotMgr.IsGroupedWithOwner(bot) && bot->GetMap() && bot->GetMap()->IsDungeon())
    {
        Player* tank = FindCompanionTank(group, bot);
        bool const tankSame = (tank && tank != bot && SameExactInstance(bot, tank));
        CompanionPullReadinessLogic::CoopPrePullHoldInput preIn;
        preIn.isGroupedWithOwner = false;
        preIn.inAuthorizedCoopGroup = true;
        preIn.inDungeon = true;
        preIn.isTank = false;
        preIn.isHealer = false;
        preIn.tankAliveSameInstance = tankSame;
        preIn.tankInCombat = tankSame && tank->IsInCombat();
        preIn.tankHasAggro =
            tankSame && (!tank->getAttackers().empty() ||
                         (tank->GetVictim() && tank->GetVictim()->IsAlive() && tank->GetVictim()->IsInCombat()));
        preIn.memberAttacked = !bot->getAttackers().empty();
        preIn.groupInCombat = GroupInCombat(group, bot);
        if (CompanionPullReadinessLogic::ShouldCoopMemberHoldPrePull(preIn))
        {
            uint32 const low = bot->GetGUID().GetCounter();
            uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
            bool shouldLog = false;
            {
                std::lock_guard<std::mutex> lk(gStateMutex);
                auto it = gPreTankLogAt.find(low);
                if (it == gPreTankLogAt.end() || nowSec - it->second >= 10)
                {
                    gPreTankLogAt[low] = nowSec;
                    shouldLog = true;
                }
            }
            if (shouldLog)
            {
                Unit* pullTarget = (tankSame && tank->GetVictim() && tank->GetVictim()->IsAlive())
                                       ? tank->GetVictim()
                                       : SkullUnit(botAI, true);
                if (!pullTarget)
                    pullTarget = bot->GetVictim();
                uint32 const targetEntry = (pullTarget && pullTarget->IsCreature()) ? pullTarget->GetEntry() : 0u;
                float const tankDist = tankSame ? bot->GetDistance(tank) : -1.0f;
                LOG_INFO("playerbots", "[Companion] coop_pre_tank_block member={} target={} tankDist={:.1f}",
                         bot->GetName(), targetEntry, tankDist);
            }
            if (reason)
                *reason = "coop_prepull_hold";
            return nullptr;
        }
    }

    auto usable = [bot, botAI](Unit* unit) {
        return unit && unit->IsAlive() && unit->IsInWorld() && unit->GetMapId() == bot->GetMapId() &&
               unit->IsCreature() && bot->IsHostileTo(unit) &&
               bot->GetDistance(unit) <= sPlayerbotAIConfig.companionLeadSkullRange &&
               !CompanionClass::IsOffTankUnit(botAI, unit);   // the hunter's pet holds the diamond unit
    };

    // Lead v1 fallback when TargetPersistence switch is disabled.
    if (!sPlayerbotAIConfig.companionLeadTargetPersistence)
    {
        if (Unit* skull = SkullUnit(botAI, true))
        {
            if (reason)
                *reason = "skull";
            return skull;
        }
        if (Player* tank = FindCompanionTank(group, bot))
        {
            Unit* victim = tank->GetVictim();
            if (usable(victim))
            {
                if (reason)
                    *reason = "tank_target";
                return victim;
            }
        }
        Unit* nearest = nullptr;
        float nearestDist = 0.0f;
        for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
        {
            Player* member = itr->GetSource();
            if (!member)
                continue;
            for (Unit* attacker : member->getAttackers())
            {
                if (!usable(attacker))
                    continue;
                float dist = bot->GetDistance(attacker);
                if (!nearest || dist < nearestDist)
                {
                    nearest = attacker;
                    nearestDist = dist;
                }
            }
        }
        if (nearest && reason)
            *reason = "nearest_attacker";
        return nearest;
    }

    // Lead v2 (2a-2d): Target persistence for companion DPS in lead mode.
    uint32 const low = bot->GetGUID().GetCounter();
    uint32 const now = getMSTime();
    Player* tank = FindCompanionTank(group, bot);
    if (tank && tank->GetVictim() && tank->GetVictim()->IsCreature() && tank->IsHostileTo(tank->GetVictim()))
        NoteTankAttack(tank->GetVictim());

    PersistState st;
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        st = gPersist[low];
    }

    Unit* cur = !st.lockedGuid.IsEmpty() ? botAI->GetUnit(st.lockedGuid) : nullptr;
    if (!cur && st.lockedGuid.IsEmpty())
    {
        if (Unit* v = bot->GetVictim(); usable(v) && EngagedWithGroup(v, group) && !IsCrowdControlled(v))
        {
            cur = v;
            st.lockedGuid = v->GetGUID();
        }
    }

    // Evaluate whether the current locked target is still valid to keep (alive, engaged, not CC'd, reachable).
    std::string dropReason;
    bool curValid = false;
    if (cur)
    {
        if (!cur->IsAlive() || !cur->IsInWorld() || cur->GetMapId() != bot->GetMapId())
            dropReason = "target_died";
        else if (IsCrowdControlled(cur))
            dropReason = "target_cc";
        else if (!usable(cur) || !EngagedWithGroup(cur, group))
            dropReason = "target_lost";
        else
        {
            float const reachDist =
                PlayerbotAI::IsRanged(bot) ? sPlayerbotAIConfig.spellDistance : (sPlayerbotAIConfig.meleeDistance + 5.0f);
            float const dist = bot->GetDistance(cur);
            bool const inReach = dist <= reachDist && bot->IsWithinLOSInMap(cur);
            if (inReach)
            {
                st.unreachableSinceMs = 0;
                st.minDistSeen = dist;
                curValid = true;
            }
            else
            {
                if (st.unreachableSinceMs == 0 || dist < st.minDistSeen - 2.0f)
                {
                    st.unreachableSinceMs = now;
                    st.minDistSeen = dist;
                }
                uint32 const oorMs = sPlayerbotAIConfig.companionLeadOutOfReachSeconds * IN_MILLISECONDS;
                if (getMSTimeDiff(st.unreachableSinceMs, now) > oorMs)
                    dropReason = "out_of_reach";
                else
                    curValid = true;
            }
        }
    }
    else if (!st.lockedGuid.IsEmpty())
    {
        dropReason = "target_died";
    }
    else
    {
        dropReason = "new_engage";
    }

    // Check skull: only usable when IN COMBAT with group and Brannoc has threat / engaged it (2b & 2c).
    ObjectGuid const skullGuid = group->GetTargetIcon(SKULL_ICON);
    Unit* engagedSkull = nullptr;
    if (!skullGuid.IsEmpty())
    {
        Unit* su = botAI->GetUnit(skullGuid);
        if (usable(su) && !IsCrowdControlled(su) && TankEngagedForDps(tank, su, group, now))
            engagedSkull = su;
    }

    // 2b: A NEW skull on a mob IN COMBAT with the group switches the DPS onto it.
    if (curValid && engagedSkull && engagedSkull->GetGUID() != cur->GetGUID() &&
        engagedSkull->GetGUID() != st.lastSwitchedSkull)
    {
        st.lockedGuid = engagedSkull->GetGUID();
        st.lastSwitchedSkull = engagedSkull->GetGUID();
        st.unreachableSinceMs = 0;
        st.minDistSeen = bot->GetDistance(engagedSkull);
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            gPersist[low] = st;
        }
        if (reason)
            *reason = "skull_moved";
        return engagedSkull;
    }

    // 2a: Keep current target while alive, engaged with group, not CC'd, and reachable.
    if (curValid)
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        gPersist[low] = st;
        if (reason)
            *reason = "persist";
        return cur;
    }

    // 2d: No valid current target -> (1) engaged skull, (2) Brannoc's engaged victim, (3) null -> upstream choice.
    st.lockedGuid = ObjectGuid();
    st.unreachableSinceMs = 0;
    st.minDistSeen = 0.0f;

    if (engagedSkull)
    {
        st.lockedGuid = engagedSkull->GetGUID();
        st.lastSwitchedSkull = engagedSkull->GetGUID();
        st.minDistSeen = bot->GetDistance(engagedSkull);
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            gPersist[low] = st;
        }
        if (reason)
            *reason = (dropReason == "new_engage") ? "skull" : (dropReason + ":skull");
        return engagedSkull;
    }

    // Kill Order v1 (point 5): with no current target, take the lowest (highest-priority) engaged mark (X, then Circle).
    if (sPlayerbotAIConfig.companionLeadKillOrder)
    {
        for (uint8 icon : {CROSS_ICON, CIRCLE_ICON})
        {
            ObjectGuid const markGuid = group->GetTargetIcon(icon);
            if (markGuid.IsEmpty())
                continue;
            Unit* mu = botAI->GetUnit(markGuid);
            if (!usable(mu) || IsCrowdControlled(mu) || !TankEngagedForDps(tank, mu, group, now))
                continue;
            st.lockedGuid = mu->GetGUID();
            st.minDistSeen = bot->GetDistance(mu);
            {
                std::lock_guard<std::mutex> lock(gStateMutex);
                gPersist[low] = st;
            }
            std::string const tag = (icon == CROSS_ICON) ? "cross" : "circle";
            if (reason)
                *reason = (dropReason == "new_engage") ? tag : (dropReason + ":" + tag);
            return mu;
        }
    }

    if (tank)
    {
        Unit* victim = tank->GetVictim();
        if (usable(victim) && !IsCrowdControlled(victim) && TankEngagedForDps(tank, victim, group, now))
        {
            st.lockedGuid = victim->GetGUID();
            st.minDistSeen = bot->GetDistance(victim);
            {
                std::lock_guard<std::mutex> lock(gStateMutex);
                gPersist[low] = st;
            }
            if (reason)
                *reason = (dropReason == "new_engage") ? "tank_target" : (dropReason + ":tank_target");
            return victim;
        }
    }

    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        gPersist[low] = st;
    }
    if (reason)
        *reason = GroupHasActiveFight(group) ? (dropReason + ":upstream") : "combat_end";
    return nullptr;
}

Unit* LeadDpsTarget(PlayerbotAI* botAI, bool* handled)
{
    if (handled)
        *handled = false;
    if (!botAI || !sPlayerbotAIConfig.companionLeadTargetPersistence)
        return nullptr;
    Player* bot = botAI->GetBot();
    if (!bot || !LeadActive(bot) || IsGroupLead(bot) || PlayerbotAI::IsHeal(bot))
        return nullptr;
    if (handled)
        *handled = true;
    std::string reason;
    Unit* target = AssistTarget(botAI, &reason);
    if (target)
        NoteAttackTarget(botAI, target, reason);
    return target;
}

void LockFallbackTarget(PlayerbotAI* botAI, Unit* target)
{
    if (!botAI || !target || !sPlayerbotAIConfig.companionLeadTargetPersistence)
        return;
    Player* bot = botAI->GetBot();
    if (!bot || !LeadActive(bot) || IsGroupLead(bot) || PlayerbotAI::IsHeal(bot))
        return;
    if (CompanionClass::IsOffTankUnit(botAI, target) || IsCrowdControlled(target))
        return;
    uint32 const low = bot->GetGUID().GetCounter();
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        PersistState& st = gPersist[low];
        if (st.lockedGuid != target->GetGUID())
        {
            st.lockedGuid = target->GetGUID();
            st.unreachableSinceMs = 0;
            st.minDistSeen = bot->GetDistance(target);
        }
    }
    NoteAttackTarget(botAI, target, "upstream");
}

bool IconHeldUnengaged(PlayerbotAI* botAI, ObjectGuid guid)
{
    Player* bot = botAI->GetBot();
    if (!bot || guid.IsEmpty() || !LeadActive(bot) || IsGroupLead(bot))
        return false;
    Group* group = bot->GetGroup();
    if (!group)
        return false;
    Unit* unit = botAI->GetUnit(guid);
    if (!unit || !unit->IsAlive())
        return false;
    if (sPlayerbotAIConfig.companionLeadTargetPersistence)
        return !TankEngagedForDps(FindCompanionTank(group, bot), unit, group, getMSTime());
    return !EngagedWithGroup(unit, group);
}

bool SkullHeldUnengaged(PlayerbotAI* botAI)
{
    Player* bot = botAI->GetBot();
    Group* group = bot ? bot->GetGroup() : nullptr;
    if (!group)
        return false;
    if (!IconHeldUnengaged(botAI, group->GetTargetIcon(SKULL_ICON)))
        return false;
    // Lead v2 (2c): if the current pack is still fighting, do NOT block DPS from finishing it.
    if (sPlayerbotAIConfig.companionLeadTargetPersistence && GroupHasActiveFight(group))
        return false;
    return true;
}

Unit* ChainTarget(PlayerbotAI* botAI, std::string* refusal)
{
    if (refusal)
        refusal->clear();
    Player* bot = botAI->GetBot();
    if (!bot || !sPlayerbotAIConfig.companionChainEnabled || !bot->IsInCombat() || !LeadActive(bot) ||
        !IsGroupLead(bot))
        return nullptr;
    Unit* skull = SkullUnit(botAI, false);
    if (!skull)
        return nullptr;
    ChainCache check = CachedChainCheck(botAI);
    if (refusal)
        *refusal = check.reason;
    return skull;
}

void NoteAttackTarget(PlayerbotAI* botAI, Unit* target, std::string const& reason)
{
    Player* bot = botAI->GetBot();
    if (!bot || !LeadActive(bot) || IsGroupLead(bot))
        return;
    uint32 low = bot->GetGUID().GetCounter();
    ObjectGuid guid = target ? target->GetGUID() : ObjectGuid();
    ObjectGuid previous;
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        auto it = gLastAttack.find(low);
        previous = it == gLastAttack.end() ? ObjectGuid() : it->second;
        if (previous == guid)
            return;
        gLastAttack[low] = guid;
    }
    if (!sPlayerbotAIConfig.companionLeadLogTargetChanges)
        return;
    // Old state: follow tank, or attack <name>[<lowguid>] while the previous unit is still known.
    std::string before = "follow tank";
    if (!previous.IsEmpty())
    {
        Unit* old = botAI->GetUnit(previous);
        before = std::string("attack ") + (old ? old->GetName() : "unknown") + "[" +
                 std::to_string(previous.GetCounter()) + "]";
    }
    std::string after = target ? (std::string("attack ") + target->GetName() + "[" +
                                  std::to_string(guid.GetCounter()) + "]")
                               : std::string("follow tank");
    Player* tank = FindCompanionTank(bot->GetGroup(), bot);
    float const tankDist = (tank && tank->GetMapId() == bot->GetMapId()) ? bot->GetDistance(tank) : -1.0f;
    std::string const why = reason.empty() ? (target ? "other" : "combat_end") : reason;
    LOG_INFO("playerbots", "[Companion] {} lead: {} -> {} reason={} tankDist={:.1f}", bot->GetName(), before, after,
             why, tankDist);
}

void ClearKillOrderIfIdle(PlayerbotAI* botAI)
{
    if (!botAI || !sPlayerbotAIConfig.companionLeadKillOrder)
        return;
    Player* bot = botAI->GetBot();
    Group* group = bot ? bot->GetGroup() : nullptr;
    if (!group || GroupHasActiveFight(group))
        return;
    uint32 const gid = group->GetGUID().GetCounter();
    std::lock_guard<std::mutex> lock(gStateMutex);
    auto it = gKillOrders.find(gid);
    if (it != gKillOrders.end() && it->second.active)
    {
        it->second.active = false;
        it->second.initialDone = false;
        it->second.nonDeathMoves = 0;
        it->second.mobs.clear();
        it->second.lastAlive.clear();
        it->second.order.clear();
        it->second.botPlacedIcon.fill(ObjectGuid::Empty);
        it->second.ownerLockedIcon.fill(ObjectGuid::Empty);
    }
}

void UpdateKillOrder(PlayerbotAI* botAI)
{
    if (!botAI || !sPlayerbotAIConfig.companionLeadKillOrder)
        return;
    Player* tank = botAI->GetBot();
    if (!tank || !LeadActive(tank) || !tank->IsAlive() || !IsGroupLead(tank))
        return;
    Group* group = tank->GetGroup();
    if (!group)
        return;

    uint32 const gid = group->GetGUID().GetCounter();
    uint32 const now = getMSTime();

    // Collect all live hostile creatures currently engaged with any group member, excluding Diamond & CC'd mobs.
    ObjectGuid const diamondGuid = group->GetTargetIcon(CompanionClass::DIAMOND_ICON);
    std::vector<Unit*> engaged;
    std::set<ObjectGuid> engagedSet;
    auto consider = [&](Unit* u)
    {
        if (!u || !u->IsAlive() || !u->IsInWorld() || u->GetMapId() != tank->GetMapId() || !u->IsCreature())
            return;
        if (!tank->IsHostileTo(u) || tank->GetDistance(u) > sPlayerbotAIConfig.companionLeadSkullRange)
            return;
        if (u->GetGUID() == diamondGuid || CompanionClass::IsOffTankUnit(botAI, u) || IsCrowdControlled(u))
            return;
        if (engagedSet.insert(u->GetGUID()).second)
            engaged.push_back(u);
    };
    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* member = itr->GetSource();
        if (!member || !member->IsInWorld() || member->GetMapId() != tank->GetMapId())
            continue;
        for (Unit* attacker : member->getAttackers())
            consider(attacker);
    }
    if (Unit* tv = tank->GetVictim())
        if (EngagedWithGroup(tv, group))
            consider(tv);

    if (engaged.empty())
    {
        ClearKillOrderIfIdle(botAI);
        return;
    }

    std::array<ObjectGuid, 8> curIcons = {};
    for (uint8 i = 0; i < curIcons.size(); ++i)
        curIcons[i] = group->GetTargetIcon(i);

    KillOrderState st;
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        KillOrderState& live = gKillOrders[gid];
        if (!live.active)
        {
            // Keep only pull-time marks placed by the lead that still match what the group currently displays
            // (issue #86); stale records from cancelled pulls or previous packs are dropped.
            std::array<ObjectGuid, 8> carried = {};
            for (uint8 i = 0; i < carried.size(); ++i)
                if (!live.botPlacedIcon[i].IsEmpty() && curIcons[i] == live.botPlacedIcon[i])
                    carried[i] = live.botPlacedIcon[i];
            live = KillOrderState();
            live.botPlacedIcon = carried;
            live.active = true;
            live.packId = gNextPackId++;
            live.pullStartMs = now;
        }
        st = live;
    }

    // Track per-mob first tank hit time and sticky priority events (heal, cast, flee, low HP).
    bool allHaveThreat = true;
    bool newHeal = false;
    bool newCast = false;
    bool newFlee = false;
    bool newLowHp = false;
    bool newMob = false;
    bool mobDied = false;
    uint32 hitOrderSeq = 0;

    for (ObjectGuid const& prev : st.lastAlive)
        if (!engagedSet.count(prev))
            mobDied = true;

    for (Unit* u : engaged)
    {
        ObjectGuid const ug = u->GetGUID();
        if (st.initialDone && !st.lastAlive.count(ug))
            newMob = true;
        MobOrderInfo& mi = st.mobs[ug];
        bool const hasThreat = u->GetThreatMgr().GetThreat(tank) > 0.0f || tank->GetVictim() == u;
        if (hasThreat && mi.firstHitMs == 0)
            mi.firstHitMs = now + (hitOrderSeq++);
        if (!hasThreat)
            allHaveThreat = false;

        if (!mi.sawHeal && IsCastingHeal(u))
        {
            mi.sawHeal = true;
            newHeal = true;
        }
        if (!mi.sawCast && IsCastingAnySpell(u))
        {
            mi.sawCast = true;
            newCast = true;
        }
        if (!mi.sawFlee && u->HasUnitState(UNIT_STATE_FLEEING))
        {
            mi.sawFlee = true;
            newFlee = true;
        }
        if (!mi.sawLowHp && u->GetHealthPct() < 30.0f)
        {
            mi.sawLowHp = true;
            newLowHp = true;
        }
    }

    // Detect owner hand-placed marks (point 6): if a mark holds a live mob we didn't place there, lock it for the pack.
    bool ownerChanged = false;
    for (uint8 icon : ORDER_ICONS)
    {
        ObjectGuid const cur = group->GetTargetIcon(icon);
        if (!st.ownerLockedIcon[icon].IsEmpty())
        {
            Unit* lockedU = botAI->GetUnit(st.ownerLockedIcon[icon]);
            if (cur != st.ownerLockedIcon[icon] || !lockedU || !lockedU->IsAlive())
                st.ownerLockedIcon[icon] = ObjectGuid::Empty;
        }
        if (!cur.IsEmpty() && cur != st.botPlacedIcon[icon])
        {
            Unit* cu = botAI->GetUnit(cur);
            if (cu && cu->IsAlive() && st.ownerLockedIcon[icon] != cur)
            {
                st.ownerLockedIcon[icon] = cur;
                ownerChanged = true;
            }
        }
    }

    // Wait until initial threat on pack (all mobs hit once, or >= 2s after pull).
    if (!st.initialDone)
    {
        if (!allHaveThreat && getMSTimeDiff(st.pullStartMs, now) < 2000)
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            gKillOrders[gid] = st;
            return;
        }
    }

    std::string reason;
    bool const structuralChange = !st.initialDone || mobDied || newMob || ownerChanged;
    if (!st.initialDone)
        reason = "initial";
    else if (mobDied)
        reason = "mob_died";
    else if (newMob)
        reason = "new_mob";
    else if (ownerChanged)
        reason = "owner_mark";
    else if (newHeal)
        reason = "mob_heal";
    else if (newFlee)
        reason = "mob_flee";
    else if (newCast)
        reason = "mob_cast";
    else if (newLowHp)
        reason = "mob_lowhp";

    if (reason.empty())
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        gKillOrders[gid] = st;
        return;
    }

    // Anti-bounce cap (TEST rule): without a death, new mob, or owner mark, never move marks more than 2 times per pack.
    if (!structuralChange && st.nonDeathMoves >= 2)
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        gKillOrders[gid] = st;
        return;
    }

    // Score each engaged mob (higher = earlier). Ties: mob Brannoc hit first.
    struct ScoredMob
    {
        Unit* unit = nullptr;
        int32 score = 0;
        uint32 firstHitMs = UINT32_MAX;
        std::string tags;
    };
    std::vector<ScoredMob> scored;
    scored.reserve(engaged.size());
    for (Unit* u : engaged)
    {
        MobOrderInfo const& mi = st.mobs[u->GetGUID()];
        ScoredMob sm;
        sm.unit = u;
        sm.firstHitMs = mi.firstHitMs ? mi.firstHitMs : UINT32_MAX;
        auto addTag = [&sm](char const* t)
        {
            if (!sm.tags.empty())
                sm.tags += "+";
            sm.tags += t;
        };
        if (mi.sawHeal)
        {
            sm.score += 50;
            addTag("heal");
        }
        if (mi.sawFlee || u->HasUnitState(UNIT_STATE_FLEEING))
        {
            sm.score += 40;
            addTag("flee");
        }
        if (mi.sawCast)
        {
            sm.score += 30;
            addTag("cast");
        }
        if (u->GetHealthPct() < 30.0f)
        {
            sm.score += 20;
            addTag("lowhp");
        }
        if (Creature* cr = u->ToCreature(); cr && cr->isElite())
        {
            sm.score += 10;
            addTag("elite");
        }
        if (sm.tags.empty())
            sm.tags = "base";
        scored.push_back(std::move(sm));
    }

    std::sort(scored.begin(), scored.end(), [](ScoredMob const& a, ScoredMob const& b)
    {
        if (a.score != b.score)
            return a.score > b.score;
        if (a.firstHitMs != b.firstHitMs)
            return a.firstHitMs < b.firstHitMs;
        return a.unit->GetGUID().GetCounter() < b.unit->GetGUID().GetCounter();
    });

    // Build target icon assignments respecting owner-locked icons.
    std::set<ObjectGuid> assignedMobs;
    std::array<ObjectGuid, 8> wantIcon = {};
    for (uint8 icon : ORDER_ICONS)
    {
        if (!st.ownerLockedIcon[icon].IsEmpty())
        {
            wantIcon[icon] = st.ownerLockedIcon[icon];
            assignedMobs.insert(st.ownerLockedIcon[icon]);
        }
    }
    size_t idx = 0;
    for (uint8 icon : ORDER_ICONS)
    {
        if (!wantIcon[icon].IsEmpty())
            continue;
        while (idx < scored.size() && assignedMobs.count(scored[idx].unit->GetGUID()))
            ++idx;
        if (idx < scored.size())
        {
            wantIcon[icon] = scored[idx].unit->GetGUID();
            assignedMobs.insert(wantIcon[icon]);
            ++idx;
        }
    }

    // Check if any mark actually changes.
    bool marksChanged = false;
    for (uint8 icon : ORDER_ICONS)
        if (group->GetTargetIcon(icon) != wantIcon[icon])
            marksChanged = true;

    if (!st.initialDone || marksChanged)
    {
        if (st.initialDone && !structuralChange && marksChanged)
            ++st.nonDeathMoves;
        for (uint8 icon : ORDER_ICONS)
        {
            if (!st.ownerLockedIcon[icon].IsEmpty())
                continue;
            SetLeadIcon(group, tank, icon, wantIcon[icon], &st);
        }

        std::ostringstream oss;
        bool first = true;
        for (uint8 icon : ORDER_ICONS)
        {
            ObjectGuid const mg = wantIcon[icon];
            if (mg.IsEmpty())
                continue;
            if (!first)
                oss << ", ";
            first = false;
            Unit* mu = botAI->GetUnit(mg);
            int32 sc = 0;
            std::string tags = st.ownerLockedIcon[icon] == mg ? "owner" : "base";
            for (ScoredMob const& sm : scored)
                if (sm.unit->GetGUID() == mg)
                {
                    sc = sm.score;
                    if (st.ownerLockedIcon[icon] != mg)
                        tags = sm.tags;
                    break;
                }
            oss << OrderIconName(icon) << ":" << (mu ? mu->GetName() : "unknown") << "[" << mg.GetCounter() << "]="
                << sc << "(" << tags << ")";
        }
        LOG_INFO("playerbots", "[Companion] {} killorder pack={} reason={} moves={} engaged={} order=[{}]",
                 tank->GetName(), st.packId, reason, st.nonDeathMoves, engaged.size(), oss.str());
    }

    st.initialDone = true;
    st.lastAlive = engagedSet;
    st.order.clear();
    for (ScoredMob const& sm : scored)
        st.order.push_back(sm.unit->GetGUID());

    std::lock_guard<std::mutex> lock(gStateMutex);
    gKillOrders[gid] = st;
}

bool SetLeadFromOwner(PlayerbotAI* botAI, Player* from, bool on)
{
    Player* bot = botAI->GetBot();
    CompanionBotMgr& mgr = sCompanionBotMgr;
    if (!bot || !from || !mgr.IsOwner(from) || !mgr.IsCompanion(bot))
        return false;

    mgr.SetLeadMode(bot->GetGUID().GetCounter(), on);
    mgr.ApplyLeadStrategies(botAI);
    // Grouped: the tank answers in party chat (one line for the party). Not grouped: the owner whispered this
    // companion, so it answers by whisper.
    std::string const reply = on ? "Lead mode on." : "Lead mode off.";
    if (mgr.IsGroupedWithOwner(bot))
    {
        // Deterministic single party reply independent of chat-event delivery order or lead-on/off state:
        // only the lowest-GUID in-world companion tank in the group announces the toggle.
        Group* group = bot->GetGroup();
        Player* speaker = nullptr;
        uint32 bestLow = UINT32_MAX;
        if (group)
        {
            for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
            {
                Player* member = itr->GetSource();
                if (!member || !member->IsInWorld() || !mgr.IsCompanion(member) || !mgr.IsGroupedWithOwner(member) ||
                    !PlayerbotAI::IsTank(member))
                    continue;
                uint32 const low = member->GetGUID().GetCounter();
                if (!speaker || low < bestLow)
                {
                    speaker = member;
                    bestLow = low;
                }
            }
        }
        if (bot == speaker)
            botAI->SayToParty(reply);
    }
    else
        CompanionDuty::ReplyToOwner(botAI, {reply});
    return true;
}
}  // namespace CompanionLead

// --- Triggers and actions -------------------------------------------------------------------------------------------

namespace
{
// #284: Per-tank coop_engage hold & tick-cache state (bot-only coop groups).
struct CoopHoldState
{
    ObjectGuid attackerGuid;
    ObjectGuid victimGuid;
    uint32 holdStartMs = 0;
    bool holding = false;
    uint32 evalAtMs = 0;
    ObjectGuid cachedEngageGuid;
    bool onlyUnreachableCombat = false;
    uint32 unreachableEntry = 0;
    uint64 unreachableGuidRaw = 0;
    float unreachableX = 0.0f;
    float unreachableY = 0.0f;
    float unreachableZ = 0.0f;
    std::unordered_map<uint64, uint32> noLosStartMs;
};
std::mutex gCoopStateMutex;
std::unordered_map<uint32, CoopHoldState> gCoopHoldStates;
// Separate per-instance cycle map (#336 N2 / D9b): survives ClearCoopHoldState (engages/deaths); reset only on instance change or logout.
std::unordered_map<uint32, CompanionPullReadinessLogic::UnreachableCycleState> gCoopUnreachableCycleStates;

void ClearCoopHoldState(uint32 tankLow)
{
    std::lock_guard<std::mutex> lk(gCoopStateMutex);
    gCoopHoldStates.erase(tankLow);
    auto cit = gCoopUnreachableCycleStates.find(tankLow);
    if (cit != gCoopUnreachableCycleStates.end())
        cit->second.PauseTick();
}

// Issue #284: Bot-only coop lead tank helper. When the tank has no living victim (including when stuck in the
// non-combat engine while another group member is already in combat), return the nearest living hostile creature
// attacking any same-instance group member (or their guardian pet). Zero effect on owner-led groups.
Unit* CoopGroupAttacker(PlayerbotAI* botAI, bool* outMoveToWaypoint)
{
    if (outMoveToWaypoint)
        *outMoveToWaypoint = false;
    if (!botAI)
        return nullptr;
    Player* bot = botAI->GetBot();
    if (!bot)
        return nullptr;
    if (sCompanionBotMgr.IsGroupedWithOwner(bot) || !sCompanionBotMgr.IsInAuthorizedCoopGroup(bot))
        return nullptr;
    uint32 const tankLow = bot->GetGUID().GetCounter();
    if (!bot->IsAlive() || !bot->GetGroup() || !CompanionLead::IsGroupLead(bot))
    {
        ClearCoopHoldState(tankLow);
        return nullptr;
    }
    uint32 const nowMs = getMSTime();
    bool const inDungeon = (bot->GetMap() && bot->GetMap()->IsDungeon());

    auto isEngageBlocked = [&](Unit* candidate) -> bool {
        if (!candidate)
            return true;
        uint64 const raw = candidate->GetGUID().GetRawValue();
        std::lock_guard<std::mutex> lk(gStateMutex);
        auto tit = gCoopEngageBlockedUntil.find(tankLow);
        if (tit == gCoopEngageBlockedUntil.end())
            return false;
        auto& mp = tit->second;
        for (auto it = mp.begin(); it != mp.end();)
        {
            if (!CompanionPullReadinessLogic::IsCoopEngageBlockActive(nowMs, it->second))
                it = mp.erase(it);
            else
                ++it;
        }
        return mp.find(raw) != mp.end();
    };
    auto clearEngageBlock = [&](Unit* candidate) {
        if (!candidate)
            return;
        uint64 const raw = candidate->GetGUID().GetRawValue();
        std::lock_guard<std::mutex> lk(gStateMutex);
        auto tit = gCoopEngageBlockedUntil.find(tankLow);
        if (tit != gCoopEngageBlockedUntil.end())
            tit->second.erase(raw);
    };
    auto hasCompletePathFrom = [](Unit* from, Unit* to) -> bool {
        PathGenerator p(from);
        if (!p.CalculatePath(to->GetPositionX(), to->GetPositionY(), to->GetPositionZ(), false))
            return false;
        return !(p.GetPathType() &
                 (PATHFIND_NOPATH | PATHFIND_SHORTCUT | PATHFIND_INCOMPLETE | PATHFIND_NOT_USING_PATH));
    };

    if (Unit* curVictim = bot->GetVictim(); curVictim && curVictim->IsAlive() && curVictim->IsInWorld())
    {
        if (inDungeon && isEngageBlocked(curVictim))
            bot->AttackStop();
        else
        {
            ClearCoopHoldState(tankLow);
            return nullptr;
        }
    }

    // Cache per bot per tick (150 ms) so the 5 callers per tick do not rebuild navmesh paths 5x.
    // Preserves onlyUnreachableCombat flag across the cache.
    {
        std::lock_guard<std::mutex> lk(gCoopStateMutex);
        auto it = gCoopHoldStates.find(tankLow);
        if (it != gCoopHoldStates.end() && getMSTimeDiff(it->second.evalAtMs, nowMs) < 150u)
        {
            if (it->second.cachedEngageGuid.IsEmpty())
            {
                if (outMoveToWaypoint && it->second.onlyUnreachableCombat)
                    *outMoveToWaypoint = true;
                return nullptr;
            }
            Unit* cached = ObjectAccessor::GetUnit(*bot, it->second.cachedEngageGuid);
            if (cached && cached->IsAlive() && cached->IsInWorld() && cached->GetMap() == bot->GetMap() &&
                cached->GetInstanceId() == bot->GetInstanceId())
                return cached;
        }
    }

    Group* group = bot->GetGroup();
    // #336 N2 (D9b): Check whether an attacker is actively hitting or reachable by ANY group member.
    // If so, it is NEVER unreachable and clears any 120 s block immediately (never retreat from a member being hit).
    auto isActiveOnAnyMember = [&](Unit* candidate) -> bool {
        for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
        {
            Player* member = itr->GetSource();
            if (!member || !member->IsAlive() || !member->IsInWorld() || !SameExactInstance(bot, member))
                continue;
            bool const inLos = member->IsWithinLOSInMap(candidate);
            bool const withinMelee = (member->GetDistance(candidate) <= CompanionPullReadinessLogic::COOP_ENGAGE_MEMBER_MELEE_YARDS) && inLos;
            bool const isTarget = (member->GetVictim() == candidate) || (candidate->GetVictim() == member && inLos);
            bool const hasLosPath = inLos && hasCompletePathFrom(member, candidate);
            if (CompanionPullReadinessLogic::IsAttackerReachableForAnyMember(withinMelee, hasLosPath, isTarget))
                return true;
        }
        return false;
    };

    // Collect ALL distinct combat attackers across all same-instance members & pets so "only unreachable"
    // is strictly enforced (a blocked/unreachable nearer mob never hides a farther reachable attacker).
    std::vector<Unit*> allAttackers;
    std::set<uint64> seenAttackers;
    auto collect = [&](Unit* candidate) {
        if (!candidate || !candidate->IsAlive() || !candidate->IsInWorld() || !candidate->IsCreature())
            return;
        if (candidate->GetMap() != bot->GetMap() || candidate->GetInstanceId() != bot->GetInstanceId())
            return;
        if (!bot->IsValidAttackTarget(candidate))
            return;
        if (seenAttackers.insert(candidate->GetGUID().GetRawValue()).second)
            allAttackers.push_back(candidate);
    };
    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* member = itr->GetSource();
        if (!member || !member->IsInWorld() || !SameExactInstance(bot, member))
            continue;
        for (Unit* attacker : member->getAttackers())
            collect(attacker);
        if (ObjectGuid petGuid = member->GetPetGUID(); !petGuid.IsEmpty())
        {
            if (Unit* pet = ObjectAccessor::GetUnit(*bot, petGuid); pet && pet->IsInWorld())
            {
                for (Unit* attacker : pet->getAttackers())
                    collect(attacker);
            }
        }
    }

    Unit* bestReachable = nullptr;
    float bestReachableDist = 80.0f;
    Unit* bestUnreachable = nullptr;
    float bestUnreachableDist = 80.0f;
    bool sawBlockedAttacker = false;
    uint32 blockedEntry = 0;
    uint64 blockedGuidRaw = 0;
    float blockedX = 0.0f, blockedY = 0.0f, blockedZ = 0.0f;

    for (Unit* candidate : allAttackers)
    {
        float const d = bot->GetDistance(candidate);
        if (d >= 80.0f)
            continue;
        bool blocked = inDungeon && isEngageBlocked(candidate);
        bool const tankInLos = bot->IsWithinLOSInMap(candidate);
        if (blocked)
        {
            // Re-check: if the mob walked into melee / LOS+path of any member or is targeting/being fought, clear block!
            if (tankInLos || isActiveOnAnyMember(candidate))
            {
                clearEngageBlock(candidate);
                blocked = false;
            }
            else
            {
                if (!sawBlockedAttacker)
                {
                    sawBlockedAttacker = true;
                    blockedEntry = candidate->GetEntry();
                    blockedGuidRaw = candidate->GetGUID().GetRawValue();
                    blockedX = candidate->GetPositionX();
                    blockedY = candidate->GetPositionY();
                    blockedZ = candidate->GetPositionZ();
                }
                continue;
            }
        }
        bool const reachable = !inDungeon || tankInLos || hasCompletePathFrom(bot, candidate) || isActiveOnAnyMember(candidate);
        if (reachable)
        {
            // Erase any stale per-attacker no-LOS timer so a later unreachable phase starts fresh at 0 s.
            {
                std::lock_guard<std::mutex> lk(gCoopStateMutex);
                auto it = gCoopHoldStates.find(tankLow);
                if (it != gCoopHoldStates.end())
                    it->second.noLosStartMs.erase(candidate->GetGUID().GetRawValue());
            }
            if (d < bestReachableDist)
            {
                bestReachableDist = d;
                bestReachable = candidate;
            }
        }
        else if (d < bestUnreachableDist)
        {
            bestUnreachableDist = d;
            bestUnreachable = candidate;
        }
    }

    uint32 const curInstId = bot->GetInstanceId();

    Unit* best = bestReachable ? bestReachable : bestUnreachable;
    float bestDist = bestReachable ? bestReachableDist : bestUnreachableDist;
    bool const hasAnyReachableAttacker = (bestReachable != nullptr);

    if (!best)
    {
        std::lock_guard<std::mutex> lk(gCoopStateMutex);
        auto& st = gCoopHoldStates[tankLow];
        auto& cyc = gCoopUnreachableCycleStates[tankLow];
        cyc.ResetIfInstanceChanged(curInstId);
        st.holding = false;
        st.attackerGuid.Clear();
        st.victimGuid.Clear();
        st.holdStartMs = 0;
        st.evalAtMs = nowMs;
        st.cachedEngageGuid.Clear();
        if (inDungeon && sawBlockedAttacker)
        {
            cyc.AccumulateTick(nowMs);
            st.onlyUnreachableCombat = true;
            st.unreachableEntry = blockedEntry;
            st.unreachableGuidRaw = blockedGuidRaw;
            st.unreachableX = blockedX;
            st.unreachableY = blockedY;
            st.unreachableZ = blockedZ;
            if (outMoveToWaypoint)
                *outMoveToWaypoint = true;
        }
        else
        {
            st.onlyUnreachableCombat = false;
            cyc.PauseTick();
            st.unreachableEntry = 0;
            st.unreachableGuidRaw = 0;
            st.noLosStartMs.clear();
        }
        return nullptr;
    }

    Unit* victim = best->GetVictim();
    Player* victimPlayer = victim ? victim->ToPlayer() : nullptr;
    Player* healer = FindGroupHealer(bot, group);

    uint64 const bestRaw = best->GetGUID().GetRawValue();
    uint32 heldForMs = 0;
    {
        std::lock_guard<std::mutex> lk(gCoopStateMutex);
        auto const& st = gCoopHoldStates[tankLow];
        if (st.holding && st.attackerGuid == best->GetGUID() && st.holdStartMs > 0)
            heldForMs = getMSTimeDiff(st.holdStartMs, nowMs);
    }

    CompanionPullReadinessLogic::CoopEngageInput in;
    in.isGroupedWithOwner = false;
    in.inAuthorizedCoopGroup = true;
    in.attackerDist = bestDist;
    in.attackerInLos = bot->IsWithinLOSInMap(best);
    in.hasCompletePath = true;
    in.attackerBlocked = inDungeon && isEngageBlocked(best);
    in.hasHealer = (healer != nullptr);
    in.healerDist = healer ? bot->GetDistance(healer) : 0.0f;
    in.heldForMs = heldForMs;
    in.victimIsHealer = (victimPlayer && PlayerbotAI::IsHeal(victimPlayer));
    in.victimHealthPct = victimPlayer ? victimPlayer->GetHealthPct() : 100.0f;

    // #336 N2 (D9b): in dungeon maps, when attacker is out of LOS, require a complete walkable path before engaging
    // (prevents 18-minute through-the-floor attack loops like Deadmines ship ramp Goblin Shipbuilder).
    PathGenerator path(bot);
    bool pathBuilt = false;
    bool pathComplete = false;
    if (inDungeon && !in.attackerInLos)
    {
        pathBuilt = path.CalculatePath(best->GetPositionX(), best->GetPositionY(), best->GetPositionZ(), false);
        pathComplete = pathBuilt && !(path.GetPathType() &
                                      (PATHFIND_NOPATH | PATHFIND_SHORTCUT | PATHFIND_INCOMPLETE | PATHFIND_NOT_USING_PATH));
        in.hasCompletePath = pathComplete;
        if (!pathComplete)
        {
            // Per-attacker 20 s unreachable timer (does not reset when nearest attacker flips).
            std::lock_guard<std::mutex> lk(gCoopStateMutex);
            auto& st = gCoopHoldStates[tankLow];
            auto it = st.noLosStartMs.find(bestRaw);
            if (it == st.noLosStartMs.end())
                st.noLosStartMs[bestRaw] = nowMs;
            else
                in.heldForMs = getMSTimeDiff(it->second, nowMs);
        }
    }

    // Never start coop_engage while the tank's path to the attacker passes within aggro range of a
    // non-combat pack (PackOnPath, same check as FindFarPull). Run whenever engaging is otherwise eligible.
    bool const wouldEngageWithoutPack = CompanionPullReadinessLogic::EvaluateCoopEngage(in).allowEngage;
    if (wouldEngageWithoutPack)
    {
        std::vector<Unit*> nonCombatPullables;
        GuidVector possible = botAI->GetAiObjectContext()->GetValue<GuidVector>("possible targets")->Get();
        for (ObjectGuid guid : possible)
        {
            Unit* other = botAI->GetUnit(guid);
            if (!other || other == best || other->IsInCombat())
                continue;
            if (IsPullable(bot, other))
                nonCombatPullables.push_back(other);
        }
        if (!nonCombatPullables.empty())
        {
            if (!pathBuilt)
            {
                pathBuilt =
                    path.CalculatePath(best->GetPositionX(), best->GetPositionY(), best->GetPositionZ(), false);
                pathComplete = pathBuilt &&
                               !(path.GetPathType() &
                                 (PATHFIND_NOPATH | PATHFIND_SHORTCUT | PATHFIND_INCOMPLETE | PATHFIND_NOT_USING_PATH));
            }
            if (pathComplete)
                in.hasPackOnPath = (PackOnPath(bot, path.GetPath(), nonCombatPullables, best) != nullptr);
        }
    }

    auto const dec = CompanionPullReadinessLogic::EvaluateCoopEngage(in);
    if (dec.markUnreachable)
    {
        {
            std::lock_guard<std::mutex> lk(gStateMutex);
            gCoopEngageBlockedUntil[tankLow][bestRaw] =
                nowMs + CompanionPullReadinessLogic::COOP_ENGAGE_UNREACHABLE_BLOCK_MS;
        }
        LOG_INFO("playerbots",
                 "[Companion] {} coop_engage_unreachable_drop target={} entry={} dist={:.1f} dz={:.1f} heldMs={} "
                 "blockSec={}",
                 bot->GetName(), best->GetName(), best->GetEntry(), bestDist,
                 std::fabs(best->GetPositionZ() - bot->GetPositionZ()), in.heldForMs,
                 CompanionPullReadinessLogic::COOP_ENGAGE_UNREACHABLE_BLOCK_MS / 1000);
    }
    else if (dec.shouldMoveToWaypoint)
    {
        uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
        bool shouldLogNoLos = false;
        {
            std::lock_guard<std::mutex> lk(gStateMutex);
            auto it = gCoopEngageNoLosLogAt.find(tankLow);
            if (it == gCoopEngageNoLosLogAt.end() || nowSec - it->second >= 10)
            {
                gCoopEngageNoLosLogAt[tankLow] = nowSec;
                shouldLogNoLos = true;
            }
        }
        if (shouldLogNoLos)
            LOG_INFO("playerbots",
                     "[Companion] {} coop_engage_no_los_path target={} entry={} dist={:.1f} dz={:.1f} heldMs={}",
                     bot->GetName(), best->GetName(), best->GetEntry(), bestDist,
                     std::fabs(best->GetPositionZ() - bot->GetPositionZ()), in.heldForMs);
    }
    // Retreat ONLY when EVERY attacker is unreachable (no reachable attacker exists) AND the 20 s
    // unreachable threshold has been reached (dec.markUnreachable / dec.shouldMoveToWaypoint).
    bool const isUnreachableCase = inDungeon && !hasAnyReachableAttacker && dec.shouldMoveToWaypoint;
    if (outMoveToWaypoint && isUnreachableCase)
        *outMoveToWaypoint = true;
    {
        std::lock_guard<std::mutex> lk(gCoopStateMutex);
        auto& st = gCoopHoldStates[tankLow];
        auto& cyc = gCoopUnreachableCycleStates[tankLow];
        cyc.ResetIfInstanceChanged(curInstId);
        st.evalAtMs = nowMs;
        if (dec.allowEngage)
        {
            st.holding = false;
            st.attackerGuid.Clear();
            st.victimGuid.Clear();
            st.holdStartMs = 0;
            st.cachedEngageGuid = best->GetGUID();
            st.onlyUnreachableCombat = false;
            cyc.PauseTick();
            st.unreachableEntry = 0;
            st.unreachableGuidRaw = 0;
            st.noLosStartMs.erase(bestRaw);
        }
        else
        {
            if (!st.holding || st.attackerGuid != best->GetGUID())
                st.holdStartMs = nowMs;
            st.holding = true;
            st.attackerGuid = best->GetGUID();
            st.victimGuid = victimPlayer ? victimPlayer->GetGUID() : ObjectGuid::Empty;
            st.cachedEngageGuid.Clear();
            if (dec.markUnreachable)
                cyc.RecordBlock(bestRaw);
            if (isUnreachableCase)
            {
                cyc.AccumulateTick(nowMs);
                st.onlyUnreachableCombat = true;
                st.unreachableEntry = best->GetEntry();
                st.unreachableGuidRaw = bestRaw;
                st.unreachableX = best->GetPositionX();
                st.unreachableY = best->GetPositionY();
                st.unreachableZ = best->GetPositionZ();
                if (dec.markUnreachable)
                    st.noLosStartMs.erase(bestRaw);
            }
            else
            {
                st.onlyUnreachableCombat = false;
                cyc.PauseTick();
                st.unreachableEntry = 0;
                st.unreachableGuidRaw = 0;
            }
        }
    }

    NoteLeadBranch(bot, dec.branch);
    {
        static std::mutex coopLogMutex;
        static std::unordered_map<uint32, uint32> coopLogAt;
        uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
        bool shouldLog = false;
        {
            std::lock_guard<std::mutex> lk(coopLogMutex);
            auto it = coopLogAt.find(tankLow);
            if (it == coopLogAt.end() || nowSec - it->second >= 5)
            {
                coopLogAt[tankLow] = nowSec;
                shouldLog = true;
            }
        }
        if (shouldLog)
        {
            if (dec.allowEngage)
                LOG_INFO("playerbots", "[Companion] {} branch=coop_engage dist={:.1f} healerDist={:.1f} los={} reason={}",
                         bot->GetName(), in.attackerDist, in.healerDist, in.attackerInLos ? 1 : 0, dec.reason);
            else
                LOG_INFO("playerbots", "[Companion] {} branch=coop_hold_far dist={:.1f} healerDist={:.1f} los={} reason={}",
                         bot->GetName(), in.attackerDist, in.healerDist, in.attackerInLos ? 1 : 0, dec.reason);
        }
    }
    return dec.allowEngage ? best : nullptr;
}

Unit* CoopGroupAttacker(PlayerbotAI* botAI)
{
    return CoopGroupAttacker(botAI, nullptr);
}

// #336 N2 (D9b): True when a bot-only coop dungeon group is in combat ONLY with unreachable/blocked
// attackers so the lead trigger fires and walks back to the previous safe waypoint (or aborts at 45 s total / 3rd block).
bool CoopHasOnlyUnreachableCombat(PlayerbotAI* botAI, uint32* outElapsedMs = nullptr, uint32* outEntry = nullptr,
                                  float* outX = nullptr, float* outY = nullptr, float* outZ = nullptr,
                                  uint32* outBlockCount = nullptr)
{
    if (!botAI)
        return false;
    Player* bot = botAI->GetBot();
    if (!bot || sCompanionBotMgr.IsGroupedWithOwner(bot) || !sCompanionBotMgr.IsInAuthorizedCoopGroup(bot))
        return false;
    if (!bot->GetMap() || !bot->GetMap()->IsDungeon())
        return false;
    bool onlyUnreachable = false;
    if (CoopGroupAttacker(botAI, &onlyUnreachable) != nullptr || !onlyUnreachable)
        return false;
    uint32 const tankLow = bot->GetGUID().GetCounter();
    std::lock_guard<std::mutex> lk(gCoopStateMutex);
    auto it = gCoopHoldStates.find(tankLow);
    if (it == gCoopHoldStates.end() || !it->second.onlyUnreachableCombat)
        return false;
    auto cit = gCoopUnreachableCycleStates.find(tankLow);
    if (outElapsedMs)
        *outElapsedMs = (cit != gCoopUnreachableCycleStates.end()) ? cit->second.totalUnreachableCombatMs : 0u;
    if (outEntry)
        *outEntry = it->second.unreachableEntry;
    if (outX)
        *outX = it->second.unreachableX;
    if (outY)
        *outY = it->second.unreachableY;
    if (outZ)
        *outZ = it->second.unreachableZ;
    if (outBlockCount)
        *outBlockCount =
            (cit != gCoopUnreachableCycleStates.end()) ? cit->second.BlockCount(it->second.unreachableGuidRaw) : 0u;
    return true;
}

// #284: Bounded reversed tether — non-healer coop DPS moves toward the holding lead tank (stopping at 12 yd)
// ONLY when the tank is actively in coop_hold_far for an attacker targeting this member and has no threat on it.
// Zero effect on owner-led groups.
Player* FindCoopTankForAttackedMember(Player* bot)
{
    if (!bot || !bot->IsAlive() || !bot->GetGroup())
        return nullptr;
    if (sCompanionBotMgr.IsGroupedWithOwner(bot) || !sCompanionBotMgr.IsInAuthorizedCoopGroup(bot))
        return nullptr;
    Player* tank = CompanionLead::GroupLead(bot->GetGroup(), bot);
    bool const tankAliveSame = (tank && tank != bot && tank->IsAlive() && SameExactInstance(bot, tank));
    if (!tankAliveSame)
        return nullptr;

    // Verify tank is actively holding in coop_hold_far (fresh within COOP_HOLD_FRESH_MS) for an attacker
    // that is still alive and targeting this member, and the tank has no threat on that attacker yet.
    bool holdingForMe = false;
    ObjectGuid heldAttackerGuid;
    uint32 const nowMs = getMSTime();
    {
        std::lock_guard<std::mutex> lk(gCoopStateMutex);
        auto it = gCoopHoldStates.find(tank->GetGUID().GetCounter());
        if (it != gCoopHoldStates.end() && it->second.holding && it->second.victimGuid == bot->GetGUID() &&
            getMSTimeDiff(it->second.evalAtMs, nowMs) <= CompanionPullReadinessLogic::COOP_HOLD_FRESH_MS)
        {
            holdingForMe = true;
            heldAttackerGuid = it->second.attackerGuid;
        }
    }
    if (!holdingForMe)
        return nullptr;

    Unit* att = ObjectAccessor::GetUnit(*bot, heldAttackerGuid);
    if (!att || !att->IsAlive() || !att->IsInWorld() || !SameExactInstance(bot, att) || att->GetVictim() != bot)
        return nullptr;
    bool const tankHasThreat = (att->GetThreatMgr().GetThreat(tank) > 0.0f);

    CompanionPullReadinessLogic::CoopMemberMoveInput in;
    in.isGroupedWithOwner = false;
    in.inAuthorizedCoopGroup = true;
    in.isTank = CompanionLead::IsGroupLead(bot);
    in.isHealer = PlayerbotAI::IsHeal(bot);
    in.isRanged = PlayerbotAI::IsRanged(bot);
    in.tankHoldingForThisMember = holdingForMe;
    in.tankHasThreatOnAttacker = tankHasThreat;
    in.memberCcBlocked = bot->HasUnitState(UNIT_STATE_ROOT | UNIT_STATE_STUNNED | UNIT_STATE_FLEEING | UNIT_STATE_CONFUSED);
    in.memberCasting = bot->IsNonMeleeSpellCast(false);
    in.tankAliveSameInstance = tankAliveSame;
    in.distToTank = bot->GetDistance(tank);
    in.tankInLos = bot->IsWithinLOSInMap(tank);

    if (!CompanionPullReadinessLogic::ShouldAttackedMemberMoveToTank(in))
        return nullptr;
    return tank;
}

// #284 (b): When 2+ non-tank members died while the bot-only coop tank was alive & out of combat at one spot,
// retreat to the fixed safe route waypoint recorded when armed (90s expiry, max 2/segment, 4/run). Zero effect on owner-led groups.
bool TankNeedsSafeRetreat(Player* bot, float& outX, float& outY, float& outZ)
{
    if (!bot || !bot->IsAlive() || bot->IsInCombat() || !bot->GetGroup() || !CompanionLead::IsGroupLead(bot))
        return false;
    if (sCompanionBotMgr.IsGroupedWithOwner(bot) || !sCompanionBotMgr.IsInAuthorizedCoopGroup(bot))
        return false;
    uint32 const low = bot->GetGUID().GetCounter();
    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
    uint32 const instId = bot->GetInstanceId();
    bool timedOut = false;
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        auto it = gParkDeathTrackers.find(low);
        if (it == gParkDeathTrackers.end())
            return false;
        it->second.ResetIfNewRun(instId);
        if (!it->second.IsRetreatActive(nowSec, &timedOut))
        {
            if (!timedOut)
                return false;
        }
        else
        {
            outX = it->second.retreatX;
            outY = it->second.retreatY;
            outZ = it->second.retreatZ;
        }
    }
    if (timedOut)
    {
        std::string away;
        for (GroupReference* itr = bot->GetGroup()->GetFirstMember(); itr != nullptr; itr = itr->next())
        {
            Player* m = itr->GetSource();
            if (!m || m == bot || !m->IsAlive() || !SameExactInstance(bot, m))
                continue;
            if (bot->GetDistance(m) > 25.0f)
            {
                if (!away.empty())
                    away += ",";
                away += m->GetName();
            }
        }
        LOG_INFO("playerbots", "[Companion] {} branch=retreat_timeout away={}", bot->GetName(),
                 away.empty() ? "none" : away);
        return false;
    }
    if (bot->GetDistance(outX, outY, outZ) <= 12.0f)
    {
        bool allNear = true;
        for (GroupReference* itr = bot->GetGroup()->GetFirstMember(); itr != nullptr; itr = itr->next())
        {
            Player* m = itr->GetSource();
            if (!m || m == bot || !m->IsAlive() || !SameExactInstance(bot, m))
                continue;
            if (bot->GetDistance(m) > 25.0f)
            {
                allNear = false;
                break;
            }
        }
        if (allNear)
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            gParkDeathTrackers[low].ClearRetreat();
            return false;
        }
    }
    return true;
}

// #284 (a): Graveyard-return follower rejoins tank along route waypoints ONLY if the member died/revived
// within the last 180 s in the same instance (bounded to 120 s active rejoin, ends at <= 25 yd from tank).
// Zero effect on owner-led groups.
bool FindCoopRejoinWaypointForFollower(Player* bot, float& outX, float& outY, float& outZ, std::size_t* outWpIdx = nullptr)
{
    if (!bot || !bot->IsAlive() || bot->IsInCombat() || !bot->GetGroup() || CompanionLead::IsGroupLead(bot) ||
        PlayerbotAI::IsHeal(bot))
        return false;
    if (sCompanionBotMgr.IsGroupedWithOwner(bot) || !sCompanionBotMgr.IsInAuthorizedCoopGroup(bot))
        return false;
    uint32 const low = bot->GetGUID().GetCounter();
    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
    uint32 const instId = bot->GetInstanceId();
    bool rejoinTimedOut = false;
    bool rejoinStarted = false;
    uint32 rejoinStartedAtSec = 0;
    std::size_t minWpIdx = 0;
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        auto dit = gMemberDiedAt.find(low);
        if (dit == gMemberDiedAt.end() || dit->second.instanceId != instId || nowSec < dit->second.atSec)
            return false;
        auto sit = gRejoinStartedAt.find(low);
        if (sit == gRejoinStartedAt.end())
        {
            // The death-to-rejoin window only decides whether a rejoin may START; a started rejoin is capped by
            // kReturnTimeoutSec (480 s, below the 600 s run-stall timer) and logs coop_return_timeout.
            if ((nowSec - dit->second.atSec) > CompanionCoopReturn::kReturnWindowSec)
                return false;
            gRejoinStartedAt[low] = nowSec;
            gRejoinHighWaterWp[low] = 0;
            rejoinStarted = true;
            rejoinStartedAtSec = nowSec;
        }
        else if (CompanionCoopReturn::ReturnTimedOut(sit->second, nowSec))
        {
            rejoinStartedAtSec = sit->second;   // captured before the erase below, so the log can use it
            gMemberDiedAt.erase(low);
            gRejoinStartedAt.erase(low);
            gRejoinHighWaterWp.erase(low);
            rejoinTimedOut = true;
        }
        else
        {
            auto wit = gRejoinHighWaterWp.find(low);
            if (wit != gRejoinHighWaterWp.end())
                minWpIdx = wit->second;
        }
    }
    // #355 C logs: one line per transition, at the place that starts or ends the rejoin.
    Player* const tankForLog = CompanionLead::GroupLead(bot->GetGroup(), bot);
    float const distForLog = tankForLog && tankForLog != bot ? bot->GetDistance(tankForLog) : -1.0f;
    if (rejoinStarted)
        LOG_INFO("playerbots", "[CompanionCoop] coop_return start member={} dist={:.1f} sec=0", bot->GetName(), distForLog);
    if (rejoinTimedOut)
    {
        LOG_INFO("playerbots", "[CompanionCoop] coop_return_timeout member={} dist={:.1f} sec={}", bot->GetName(),
                 distForLog, nowSec - rejoinStartedAtSec);
        LOG_INFO("playerbots", "[Companion] {} branch=rejoin_timeout", bot->GetName());
        return false;
    }
    Player* tank = tankForLog;
    if (!tank || tank == bot || !tank->IsAlive() || !SameExactInstance(bot, tank))
        return false;
    std::size_t chosenWpIdx = 0;
    if (!CompanionBrain::SelectCoopRejoinWaypoint(bot, tank, outX, outY, outZ, &chosenWpIdx, minWpIdx))
    {
        std::uint32_t sec = 0;
        bool const arrived = distForLog >= 0.0f && CompanionCoopReturn::ReturnArrived(distForLog);
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            auto sit = gRejoinStartedAt.find(low);
            if (sit != gRejoinStartedAt.end() && nowSec >= sit->second)
                sec = nowSec - sit->second;
            gMemberDiedAt.erase(low);
            gRejoinStartedAt.erase(low);
            gRejoinHighWaterWp.erase(low);
        }
        if (arrived)
            LOG_INFO("playerbots", "[CompanionCoop] coop_return arrived member={} dist={:.1f} sec={}", bot->GetName(),
                     distForLog, sec);
        else
            LOG_INFO("playerbots", "[CompanionCoop] coop_return ended member={} dist={:.1f} sec={} reason=no_waypoint",
                     bot->GetName(), distForLog, sec);
        return false;
    }
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        std::size_t& hw = gRejoinHighWaterWp[low];
        if (chosenWpIdx > hw)
            hw = chosenWpIdx;
    }
    if (outWpIdx)
        *outWpIdx = chosenWpIdx;
    return true;
}

class CompanionLeadReadyTrigger : public Trigger
{
public:
    CompanionLeadReadyTrigger(PlayerbotAI* botAI) : Trigger(botAI, "companion lead ready") {}
    bool IsActive() override
    {
        CompanionLead::ClearKillOrderIfIdle(botAI);
        if (CoopGroupAttacker(botAI) != nullptr || CoopHasOnlyUnreachableCombat(botAI))
            return true;
        Player* bot = botAI->GetBot();
        float rx = 0.0f, ry = 0.0f, rz = 0.0f;
        if (TankNeedsSafeRetreat(bot, rx, ry, rz))
            return true;
        Unit* const pullTarget = CompanionLead::PickPullTarget(botAI);
        LogLeadDecision(bot, pullTarget);
        if (pullTarget != nullptr)
            return true;
        // Issue #21: In authorized cooperative bot-only dungeon runs, advance along verified dungeon progression
        // waypoints when no pullable mob is within FindFarPull range (zero effect on owner-led groups!).
        if (bot && !sCompanionBotMgr.IsGroupedWithOwner(bot) && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot) &&
            CompanionLead::IsGroupLead(bot) && ReadyToPull(botAI, false))
        {
            float wpX = 0.0f, wpY = 0.0f, wpZ = 0.0f;
            return CompanionBrain::PeekCoopProgressionWaypoint(bot, wpX, wpY, wpZ);
        }
        return false;
    }

private:
    // Diagnostic (#228): in a coop dungeon, one line per companion every 15 s with every input of this trigger.
    void LogLeadDecision(Player* bot, Unit* pullTarget)
    {
        if (!bot || !bot->GetMap() || !bot->GetMap()->IsDungeon() || !sCompanionBotMgr.IsInAuthorizedCoopGroup(bot))
            return;
        static std::unordered_map<uint32, uint32> lastLogSec;
        uint32 const low = bot->GetGUID().GetCounter();
        uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            auto it = lastLogSec.find(low);
            if (it != lastLogSec.end() && nowSec - it->second < 15)
                return;
            lastLogSec[low] = nowSec;
        }
        bool const ownerGrouped = sCompanionBotMgr.IsGroupedWithOwner(bot);
        bool const lead = CompanionLead::IsGroupLead(bot);
        float wpX = 0.0f, wpY = 0.0f, wpZ = 0.0f;
        bool const peek = CompanionBrain::PeekCoopProgressionWaypoint(bot, wpX, wpY, wpZ);
        LeadBranchNote branch;
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            auto it = gLeadBranch.find(low);
            if (it != gLeadBranch.end())
                branch = it->second;
        }
        LOG_INFO("playerbots",
                 "[Companion] {} lead decision: target={} targetDist={:.1f} lead={} ownerGrouped={} peek={} "
                 "wp=({:.1f},{:.1f},{:.1f}) pos=({:.1f},{:.1f},{:.1f}) combat={} engine={} form={} branch={}@{}s "
                 "waived={}",
                 bot->GetName(), pullTarget ? pullTarget->GetName() : std::string("none"),
                 pullTarget ? bot->GetDistance(pullTarget) : 0.0f, lead, ownerGrouped, peek, wpX, wpY, wpZ,
                 bot->GetPositionX(), bot->GetPositionY(), bot->GetPositionZ(), bot->IsInCombat(),
                 botAI->GetState() == BOT_STATE_COMBAT ? "combat" : botAI->GetState() == BOT_STATE_NON_COMBAT ? "noncombat" : "dead", static_cast<uint32>(bot->GetShapeshiftForm()), branch.kind,
                 branch.atSec ? nowSec - branch.atSec : 0, branch.waived.empty() ? std::string("-") : branch.waived);
    }
};

class CompanionAssistReadyTrigger : public Trigger
{
public:
    CompanionAssistReadyTrigger(PlayerbotAI* botAI) : Trigger(botAI, "companion assist ready") {}
    bool IsActive() override
    {
        if (FindCoopTankForAttackedMember(botAI->GetBot()) != nullptr)
            return true;
        float wx = 0.0f, wy = 0.0f, wz = 0.0f;
        if (FindCoopRejoinWaypointForFollower(botAI->GetBot(), wx, wy, wz))
            return true;
        std::string reason;
        Unit* target = CompanionLead::AssistTarget(botAI, &reason);
        // Only clear last-attack log to "follow tank" when the group fight actually ended (not on upstream fallback).
        if (target || !CompanionLead::GroupHasActiveFight(botAI->GetBot()->GetGroup()))
            CompanionLead::NoteAttackTarget(botAI, target, reason);
        return target != nullptr;
    }
};

class CompanionChainReadyTrigger : public Trigger
{
public:
    CompanionChainReadyTrigger(PlayerbotAI* botAI) : Trigger(botAI, "companion chain ready") {}
    bool IsActive() override
    {
        CompanionLead::UpdateKillOrder(botAI);
        Player* bot = botAI->GetBot();
        if (bot && !sCompanionBotMgr.IsGroupedWithOwner(bot))
            return CoopGroupAttacker(botAI) != nullptr || CoopHasOnlyUnreachableCombat(botAI);
        std::string refusal;
        Unit* skull = CompanionLead::ChainTarget(botAI, &refusal);
        return (skull && refusal.empty()) || ChainReturnUnit(botAI) != nullptr;
    }
};

// Pull: walk to the target, open with a Charge or a throw inside range, otherwise melee. Marks the skull when no
// skull is set. A far target (path distance beyond PullRange) is walked to first: the tank waits while a group
// member is more than GroupRange behind, and marks nothing until the target is inside PullRange.
// No skull, or one on a unit that is dead, gone, out of reach, or neither pullable nor being fought by the group.
bool SkullNeedsReplacing(PlayerbotAI* botAI, Group* group)
{
    ObjectGuid const guid = group->GetTargetIcon(CompanionLead::SKULL_ICON);
    if (guid.IsEmpty())
        return true;
    Player* bot = botAI->GetBot();
    Unit* unit = botAI->GetUnit(guid);
    if (!unit || !unit->IsAlive() || !unit->IsInWorld() || unit->GetMapId() != bot->GetMapId())
        return true;
    if (EngagedWithGroup(unit, group))
        return false;
    // A living target marked by somebody else (the owner) stays marked; only the lead's own skull is moved on.
    if (!LeadPlacedIcon(group, CompanionLead::SKULL_ICON, guid))
        return false;
    bool const coopDropSkull =
        !sCompanionBotMgr.IsGroupedWithOwner(bot) && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot) && !SkullHasPath(bot, unit);
    return !IsPullable(bot, unit) || PullBlocked(bot, unit) || coopDropSkull;
}

class CompanionLeadPullAction : public AttackAction
{
public:
    CompanionLeadPullAction(PlayerbotAI* botAI) : AttackAction(botAI, "companion lead pull") {}

    bool Execute(Event /*event*/) override
    {
        Player* bot = botAI->GetBot();
        // #332 small: tick water-recovery state on every lead tick when in combat or out of water
        // so short (<10 s) fights or dry ticks immediately reset the water timers.
        if (bot && (bot->IsInCombat() || !bot->IsInWater()))
        {
            CompanionPullReadinessLogic::CoopWaterRecoveryInput win;
            win.isGroupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(bot);
            win.inAuthorizedCoopGroup = !win.isGroupedWithOwner && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
            win.inDungeon = (bot->GetMap() && bot->GetMap()->IsDungeon());
            win.inCombat = bot->IsInCombat();
            win.inHold = false;
            win.botInWater = bot->IsInWater();
            win.instanceId = bot->GetInstanceId();
            win.nowMs = getMSTime();
            std::lock_guard<std::mutex> lk(gStateMutex);
            auto it = gCoopWaterRecovery.find(bot->GetGUID().GetCounter());
            if (it != gCoopWaterRecovery.end())
                CompanionPullReadinessLogic::UpdateCoopWaterRecovery(it->second, win);
        }
        // #324 D11: Bot-only coop Druid lead tank shifts into Bear / Dire Bear Form before ANY
        // coop_engage, pull, far_walk, or waypoint advance so it never body-pulls in caster form.
        // Zero effect on owner-led groups; falls through if cast fails (OOM/GCD) so it never stalls.
        if (bot)
        {
            bool const ownerGrouped = sCompanionBotMgr.IsGroupedWithOwner(bot);
            bool const authCoop = !ownerGrouped && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
            bool const inDungeon = (bot->GetMap() && bot->GetMap()->IsDungeon());
            bool const isDruid = (bot->getClass() == CLASS_DRUID);
            bool const inBear =
                isDruid && (bot->GetShapeshiftForm() == FORM_BEAR || bot->GetShapeshiftForm() == FORM_DIREBEAR);
            bool const isDrinking = IsDrinking(bot);
            bool const isEating =
                (bot->getStandState() == UNIT_STAND_STATE_SIT && bot->HasAuraType(SPELL_AURA_MOD_REGEN));
            bool const isCasting = bot->IsNonMeleeSpellCast(false);
            if (CompanionPullReadinessLogic::ShouldCoopDruidShiftBearBeforeLead(
                    ownerGrouped, authCoop, inDungeon, isDruid, inBear, bot->IsAlive(), bot->IsMounted(), isDrinking,
                    isEating, isCasting))
            {
                bool const shifted =
                    (botAI->CanCastSpell("dire bear form", bot) && botAI->CastSpell("dire bear form", bot)) ||
                    (botAI->CanCastSpell("bear form", bot) && botAI->CastSpell("bear form", bot));
                if (shifted)
                {
                    uint32 const low = bot->GetGUID().GetCounter();
                    uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
                    bool shouldLog = false;
                    {
                        std::lock_guard<std::mutex> lk(gStateMutex);
                        auto it = gBearShiftLogAt.find(low);
                        if (it == gBearShiftLogAt.end() || nowSec - it->second >= 10)
                        {
                            gBearShiftLogAt[low] = nowSec;
                            shouldLog = true;
                        }
                    }
                    if (shouldLog)
                        LOG_INFO("playerbots", "[Companion] {} coop_bear_form_shift before_lead combat={}",
                                 bot->GetName(), bot->IsInCombat() ? 1 : 0);
                    return true;
                }
            }
        }
        // #330 small: erase D2 healer-gate state on combat start even when there is no pull target.
        if (bot && bot->IsInCombat())
        {
            bool wasHolding = false;
            {
                std::lock_guard<std::mutex> lk(gStateMutex);
                auto it = gCoopHealerGate.find(bot->GetGUID().GetCounter());
                if (it != gCoopHealerGate.end())
                {
                    wasHolding = it->second.wasHolding;
                    gCoopHealerGate.erase(it);
                }
            }
            if (wasHolding)
                LOG_INFO("playerbots",
                         "[Companion] {} coop_pull_healer_gate phase=release reason=combat_start healerDist=-1.0 "
                         "los=0 waitedMs=0",
                         bot->GetName());
        }
        // Issue #284 + #336 N2 (D9b): If a bot-only coop group member is already under attack while the tank is still
        // in non-combat, engage if reachable; if combat is ONLY with unreachable/blocked attackers (no LOS and no
        // complete path, e.g. through ship deck), retreat BACK to the previous safe waypoint so distance makes the
        // mob evade and reset by normal game rules (bounded at 45 s -> named abort coop_unreachable_combat).
        if (Unit* attacker = CoopGroupAttacker(botAI))
        {
            NoteLeadBranch(bot, "coop_engage");
            context->GetValue<Unit*>("current target")->Set(attacker);
            NoteTankAttack(attacker);
            return Attack(attacker);
        }
        if (bot)
        {
            uint32 elapsedMs = 0, uEntry = 0, blockCnt = 0;
            float ux = 0.0f, uy = 0.0f, uz = 0.0f;
            if (CoopHasOnlyUnreachableCombat(botAI, &elapsedMs, &uEntry, &ux, &uy, &uz, &blockCnt))
            {
                bool const ownerGrouped = sCompanionBotMgr.IsGroupedWithOwner(bot);
                bool const authCoop = !ownerGrouped && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
                bool const inDungeon = (bot->GetMap() && bot->GetMap()->IsDungeon());
                auto const udec = CompanionPullReadinessLogic::EvaluateCoopUnreachableCombat(
                    ownerGrouped, authCoop, inDungeon, true, elapsedMs,
                    CompanionPullReadinessLogic::COOP_UNREACHABLE_COMBAT_ABORT_MS, blockCnt);
                if (udec.abortRun)
                {
                    bool logOnce = false;
                    {
                        std::lock_guard<std::mutex> lk(gCoopStateMutex);
                        auto& cyc = gCoopUnreachableCycleStates[bot->GetGUID().GetCounter()];
                        if (!cyc.abortLogged)
                        {
                            cyc.abortLogged = true;
                            logOnce = true;
                        }
                    }
                    if (logOnce)
                        LOG_INFO("playerbots",
                                 "[Companion] {} coop_unreachable_combat entry={} pos=({:.1f},{:.1f},{:.1f}) elapsedMs={}",
                                 bot->GetName(), uEntry, ux, uy, uz, elapsedMs);
                    CompanionBrain::AbortCoopRun(bot, "coop_unreachable_combat");
                    return false;
                }
                if (udec.retreatToSafeWaypoint)
                {
                    float wpX = 0.0f, wpY = 0.0f, wpZ = 0.0f;
                    if (CompanionBrain::SelectCoopPreviousSafeWaypoint(bot, wpX, wpY, wpZ))
                    {
                        bool const moved = MoveTo(bot->GetMapId(), wpX, wpY, wpZ);
                        NoteLeadBranch(bot, "coop_unreachable_retreat");
                        LogWaypoint(bot, wpX, wpY, wpZ, moved);
                        return moved;
                    }
                }
            }
        }
        float rx = 0.0f, ry = 0.0f, rz = 0.0f;
        if (TankNeedsSafeRetreat(bot, rx, ry, rz))
        {
            NoteLeadBranch(bot, "retreat_regroup");
            return MoveTo(bot->GetMapId(), rx, ry, rz);
        }
        bool far = false;
        Unit* target = CompanionLead::PickPullTarget(botAI, &far);
        if (!target)
        {
            // Issue #35/#77: If healer tether requested regrouping back toward a lagging/out-of-LOS healer,
            // actively move toward the healer (even within 8 yd when blocked by doorway/pillar LOS)
            // instead of waiting in place forever. Re-checks membership, range, and LOS before moving.
            if (bot && bot->GetGroup() && CompanionLead::IsGroupLead(bot))
            {
                ObjectGuid regroupGuid;
                {
                    std::lock_guard<std::mutex> lock(gStateMutex);
                    auto it = gHealerTether.find(bot->GetGUID().GetCounter());
                    if (it != gHealerTether.end())
                        regroupGuid = it->second.regroupHealerGuid;
                }
                if (!regroupGuid.IsEmpty() && bot->GetGroup()->IsMember(regroupGuid))
                {
                    Player* regroupHealer = ObjectAccessor::GetPlayer(*bot, regroupGuid);
                    float const tetherRange = sPlayerbotAIConfig.companionLeadHealerTetherRange;
                    bool const needsRegroup =
                        regroupHealer && regroupHealer->IsAlive() && SameExactInstance(bot, regroupHealer) &&
                        (!bot->IsWithinLOSInMap(regroupHealer) || bot->GetDistance(regroupHealer) > tetherRange);
                    if (needsRegroup)
                    {
                        NoteLeadBranch(bot, "healer_regroup");
                        return MoveTo(bot->GetMapId(), regroupHealer->GetPositionX(), regroupHealer->GetPositionY(),
                                      regroupHealer->GetPositionZ());
                    }
                    std::lock_guard<std::mutex> lock(gStateMutex);
                    gHealerTether[bot->GetGUID().GetCounter()].regroupHealerGuid.Clear();
                }
            }
            // Issue #21: Cooperative bot-only in-instance traversal along verified wing waypoints when no pullable
            // pack is within FindFarPull range (holds for followers & healer tether; zero effect on owner-led runs!).
            if (bot && !sCompanionBotMgr.IsGroupedWithOwner(bot) && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot) &&
                CompanionLead::IsGroupLead(bot) && ReadyToPull(botAI, false))
            {
                // #367: Shadowfang Keep (map 33) courtyard door progression (bot-only coop runs; owner groups untouched).
                // After Rethilgore (3914) dies, walk to the freed prisoner (Ashcrombe 3850 / Adamant 3849), send the
                // normal player gossip hello + option 0, wait for the NPC to walk to Courtyard Door (18895) and open
                // it, and then continue. Abort cleanly with sfk_courtyard_door_timeout if not open within 3 minutes.
                if (bot->GetMapId() == CompanionCoopLifecycle::SFK_MAP_ID && bot->GetGroup() &&
                    CompanionBrain::HasCoopKilledBoss(bot, CompanionCoopLifecycle::SFK_BOSS_RETHILGORE))
                {
                    static std::unordered_map<uint32, CompanionCoopLifecycle::SfkCourtyardDoorState> sSfkDoorStates;
                    uint32 const doorKey = bot->GetInstanceId();   // one state per instance, kept until the run is over
                    uint32 const nowSec = static_cast<uint32>(GameTime::GetGameTime().count());
                    GameObject* courtyardDoor = bot->FindNearestGameObject(CompanionCoopLifecycle::SFK_COURTYARD_DOOR, 120.0f);
                    bool const doorOpen = (courtyardDoor && courtyardDoor->GetGoState() == GO_STATE_ACTIVE);

                    uint32 const primaryNpc = (bot->GetTeamId() == TEAM_ALLIANCE)
                                                  ? CompanionCoopLifecycle::SFK_PRISONER_ASHCROMBE
                                                  : CompanionCoopLifecycle::SFK_PRISONER_ADAMANT;
                    uint32 const fallbackNpc = (primaryNpc == CompanionCoopLifecycle::SFK_PRISONER_ASHCROMBE)
                                                   ? CompanionCoopLifecycle::SFK_PRISONER_ADAMANT
                                                   : CompanionCoopLifecycle::SFK_PRISONER_ASHCROMBE;
                    Creature* prisoner = bot->FindNearestCreature(primaryNpc, 80.0f, true);
                    if (!prisoner)
                        prisoner = bot->FindNearestCreature(fallbackNpc, 80.0f, true);

                    CompanionCoopLifecycle::SfkCourtyardDoorInput sin;
                    sin.isOwnerGrouped = false;
                    sin.isAuthorizedCoop = true;
                    sin.mapId = bot->GetMapId();
                    sin.rethilgoreKilled = true;
                    sin.doorOpen = doorOpen;
                    sin.prisonerFound = (prisoner != nullptr);
                    sin.distToPrisoner = prisoner ? bot->GetDistance(prisoner) : 999.0f;
                    sin.nowSec = nowSec;
                    sin.doorFound = (courtyardDoor != nullptr);

                    CompanionCoopLifecycle::SfkDoorAction doorAct = CompanionCoopLifecycle::SfkDoorAction::None;
                    uint32 waitElapsed = 0;
                    bool logTimeout = false;
                    {
                        std::lock_guard<std::mutex> lk(gCoopStateMutex);
                        if (sSfkDoorStates.size() > 64 && !sSfkDoorStates.count(doorKey))
                            sSfkDoorStates.clear();
                        auto& st = sSfkDoorStates[doorKey];
                        doorAct = CompanionCoopLifecycle::EvaluateSfkCourtyardDoor(sin, st);
                        if (st.waitStartedAt > 0 && nowSec >= st.waitStartedAt)
                            waitElapsed = nowSec - st.waitStartedAt;
                        if (doorAct == CompanionCoopLifecycle::SfkDoorAction::TimeoutAbort && !st.timeoutLogged)
                        {
                            st.timeoutLogged = true;
                            logTimeout = true;
                        }
                    }

                    if (doorAct == CompanionCoopLifecycle::SfkDoorAction::MoveToPrisoner && prisoner)
                    {
                        NoteLeadBranch(bot, "sfk_prisoner_move");
                        return MoveTo(bot->GetMapId(), prisoner->GetPositionX(), prisoner->GetPositionY(),
                                      prisoner->GetPositionZ());
                    }
                    if (doorAct == CompanionCoopLifecycle::SfkDoorAction::TalkToPrisoner && prisoner)
                    {
                        NoteLeadBranch(bot, "sfk_prisoner_gossip");
                        if (Creature* talkNpc = bot->GetNPCIfCanInteractWith(prisoner->GetGUID(), UNIT_NPC_FLAG_GOSSIP))
                        {
                            WorldPacket hello(CMSG_GOSSIP_HELLO, 8);
                            hello << talkNpc->GetGUID();
                            bot->GetSession()->HandleGossipHelloOpcode(hello);
                            bot->SetFacingToObject(talkNpc);
                            if (bot->PlayerTalkClass)
                            {
                                GossipMenu& menu = bot->PlayerTalkClass->GetGossipMenu();
                                if (menu.GetItem(0))
                                {
                                    WorldPacket sel(CMSG_GOSSIP_SELECT_OPTION, 8 + 4 + 4 + 1);
                                    sel << talkNpc->GetGUID() << menu.GetMenuId() << uint32(0) << std::string();
                                    bot->GetSession()->HandleGossipSelectOptionOpcode(sel);
                                    bot->TalkedToCreature(talkNpc->GetEntry(), talkNpc->GetGUID());
                                    {
                                        std::lock_guard<std::mutex> lk(gCoopStateMutex);
                                        auto& st = sSfkDoorStates[doorKey];
                                        st.gossipSent = true;
                                        st.gossipSentAt = nowSec;
                                    }
                                    LOG_INFO("playerbots",
                                             "[CompanionCoop] {} talked to SFK prisoner {} (entry={} menu={}) to unlock courtyard door",
                                             bot->GetName(), talkNpc->GetName(), talkNpc->GetEntry(), menu.GetMenuId());
                                }
                            }
                        }
                        return true;
                    }
                    if (doorAct == CompanionCoopLifecycle::SfkDoorAction::WaitForDoor)
                    {
                        NoteLeadBranch(bot, "sfk_door_wait");
                        return true;
                    }
                    if (doorAct == CompanionCoopLifecycle::SfkDoorAction::TimeoutAbort)
                    {
                        if (logTimeout)
                            LOG_INFO("playerbots", "[CompanionCoop] {} sfk_courtyard_door_timeout elapsed={}s",
                                     bot->GetName(), waitElapsed);
                        {
                            std::lock_guard<std::mutex> lk(gCoopStateMutex);
                            sSfkDoorStates.erase(doorKey);
                        }
                        CompanionBrain::AbortCoopRun(bot, "sfk_courtyard_door_timeout");
                        return false;
                    }
                }

                bool const behindHold = GroupMemberBehind(bot);
                Player* regroupHealer = nullptr;
                bool const tetherHold = !behindHold && !CheckHealerTetherForNewPull(botAI, bot->GetGroup(), &regroupHealer);
                if (behindHold || tetherHold)
                {
                    // #284: If the tank re-entered at the dungeon entrance while alive party members are ahead
                    // along the cleared progression route, walk forward to rejoin them instead of freezing at
                    // the entrance and dragging the whole party backward through the instance.
                    bool anyHostileNearTank = bot->IsInCombat();
                    if (!anyHostileNearTank)
                    {
                        GuidVector possible = botAI->GetAiObjectContext()->GetValue<GuidVector>("possible targets")->Get();
                        for (ObjectGuid g : possible)
                        {
                            Unit* u = botAI->GetUnit(g);
                            if (u && IsPullable(bot, u) && bot->GetDistance(u) <= 25.0f)
                            {
                                anyHostileNearTank = true;
                                break;
                            }
                        }
                    }
                    float rX = 0.0f, rY = 0.0f, rZ = 0.0f;
                    if (!anyHostileNearTank && CompanionBrain::NextCoopProgressionWaypoint(bot, rX, rY, rZ))
                    {
                        float const tankDistToWp = bot->GetExactDist(rX, rY, rZ);
                        float minMemberDist = tankDistToWp;
                        if (Group* grp = bot->GetGroup())
                        {
                            for (GroupReference* itr = grp->GetFirstMember(); itr; itr = itr->next())
                            {
                                Player* m = itr->GetSource();
                                if (!m || m == bot || !m->IsInWorld() || !m->IsAlive() ||
                                    m->GetMapId() != bot->GetMapId() || m->GetInstanceId() != bot->GetInstanceId())
                                    continue;
                                minMemberDist = std::min(minMemberDist, m->GetExactDist(rX, rY, rZ));
                            }
                        }
                        if (CompanionPullReadinessLogic::ShouldRejoinPartyAhead(
                                tankDistToWp, minMemberDist, anyHostileNearTank))
                        {
                            bool const moved = MoveTo(bot->GetMapId(), rX, rY, rZ);
                            NoteLeadBranch(bot, "rejoin_waypoint");
                            LogWaypoint(bot, rX, rY, rZ, moved);
                            return moved;
                        }
                    }
                    // #324 D9: Bypass hold_behind / hold_tether ONLY when a bot-only coop tank is actually in water
                    // (never bypass holds on dry ramps like Ship Ramp 9.2 or Foundry Ramp 16.7).
                    bool const d9OwnerGrouped = sCompanionBotMgr.IsGroupedWithOwner(bot);
                    bool const d9AuthCoop = !d9OwnerGrouped && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
                    bool const bypassHoldForWater = CompanionPullReadinessLogic::ShouldBypassHoldForWater(
                        d9OwnerGrouped, d9AuthCoop, bot->IsInWater());
                    if (!bypassHoldForWater)
                    {
                        {
                            CompanionPullReadinessLogic::CoopWaterRecoveryInput win;
                            win.isGroupedWithOwner = d9OwnerGrouped;
                            win.inAuthorizedCoopGroup = d9AuthCoop;
                            win.inDungeon = (bot->GetMap() && bot->GetMap()->IsDungeon());
                            win.inCombat = bot->IsInCombat();
                            win.inHold = true;
                            win.botInWater = bot->IsInWater();
                            win.instanceId = bot->GetInstanceId();
                            win.nowMs = getMSTime();
                            std::lock_guard<std::mutex> lk(gStateMutex);
                            auto it = gCoopWaterRecovery.find(bot->GetGUID().GetCounter());
                            if (it != gCoopWaterRecovery.end())
                                CompanionPullReadinessLogic::UpdateCoopWaterRecovery(it->second, win);
                        }
                        if (behindHold)
                        {
                            NoteLeadBranch(bot, "hold_behind");
                            LogWaitingOnce(bot);
                            return true;
                        }
                        float const tetherRange = sPlayerbotAIConfig.companionLeadHealerTetherRange;
                        if (regroupHealer &&
                            (!bot->IsWithinLOSInMap(regroupHealer) || bot->GetDistance(regroupHealer) > tetherRange))
                        {
                            NoteLeadBranch(bot, "healer_regroup");
                            return MoveTo(bot->GetMapId(), regroupHealer->GetPositionX(), regroupHealer->GetPositionY(),
                                          regroupHealer->GetPositionZ());
                        }
                        NoteLeadBranch(bot, "hold_tether");
                        return true;
                    }
                }
                float wpX = 0.0f, wpY = 0.0f, wpZ = 0.0f;
                if (CompanionBrain::NextCoopProgressionWaypoint(bot, wpX, wpY, wpZ))
                {
                    bool const wpOwnerGrouped = sCompanionBotMgr.IsGroupedWithOwner(bot);
                    bool const wpAuthCoop = !wpOwnerGrouped && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
                    bool const wpInWater = bot->IsInWater();
                    if (wpAuthCoop && bot->GetMap() && bot->GetMap()->IsDungeon())
                    {
                        CompanionPullReadinessLogic::CoopWaterRecoveryInput win;
                        win.isGroupedWithOwner = wpOwnerGrouped;
                        win.inAuthorizedCoopGroup = wpAuthCoop;
                        win.inDungeon = true;
                        win.inCombat = bot->IsInCombat();
                        win.inHold = false;
                        win.botInWater = wpInWater;
                        win.instanceId = bot->GetInstanceId();
                        win.nowMs = getMSTime();
                        win.wpX = wpX;
                        win.wpY = wpY;
                        win.wpZ = wpZ;
                        win.wpDist = bot->GetExactDist(wpX, wpY, wpZ);
                        CompanionPullReadinessLogic::CoopWaterRecoveryResult wres;
                        {
                            std::lock_guard<std::mutex> lk(gStateMutex);
                            wres = CompanionPullReadinessLogic::UpdateCoopWaterRecovery(
                                gCoopWaterRecovery[bot->GetGUID().GetCounter()], win);
                        }
                        if (wres.shouldAbort)
                        {
                            LOG_INFO("playerbots",
                                     "[Companion] {} coop_tank_stuck_water pos=({:.1f},{:.1f},{:.1f}) inWater={} "
                                     "inWaterMs={} noWpProgressMs={}",
                                     bot->GetName(), bot->GetPositionX(), bot->GetPositionY(), bot->GetPositionZ(),
                                     wpInWater ? 1 : 0, wres.inWaterMs, wres.noWpProgressMs);
                            CompanionBrain::AbortCoopRun(bot, "coop_tank_stuck_water");
                            return false;
                        }
                    }
                    bool const moved = MoveTo(bot->GetMapId(), wpX, wpY, wpZ);
                    NoteLeadBranch(bot, "waypoint");
                    LogWaypoint(bot, wpX, wpY, wpZ, moved);
                    return moved;
                }
            }
            return false;
        }

        float pullRange = sPlayerbotAIConfig.companionLeadPullRange;
        std::string waivedAhead;
        if (far && GroupMemberBehind(bot, target, &waivedAhead))
        {
            NoteLeadBranch(bot, "hold_behind_far");
            LogWaitingOnce(bot);
            return true;   // hold position while the group catches up
        }

        // #324 D2: Bot-only coop healer-distance pull gate — evaluated BEFORE far_walk / dz_walk / near_pull
        // (and before gUnreachable so waiting for the healer never marks the target unreachable).
        // Pure state machine in CompanionPullReadinessLogic::StepCoopHealerPullGate keeps holdStartMs across
        // target changes so alternating targets never stall indefinitely. Zero effect on owner-led groups.
        bool const authCoop = !sCompanionBotMgr.IsGroupedWithOwner(bot) && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
        if (authCoop && bot->GetMap() && bot->GetMap()->IsDungeon())
        {
            uint32 const tankLow = bot->GetGUID().GetCounter();
            uint32 const nowMs = getMSTime();
            uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
            Group* group = bot->GetGroup();
            bool hasHealer = false;
            Player* healer = group ? FindGroupHealer(bot, group, &hasHealer) : nullptr;
            bool const healerAliveSame = (healer && healer->IsAlive() && SameExactInstance(bot, healer));

            CompanionPullReadinessLogic::CoopHealerGateStepInput sin;
            sin.isGroupedWithOwner = false;
            sin.inAuthorizedCoopGroup = authCoop;
            sin.inDungeon = true;
            sin.inCombat = bot->IsInCombat();
            sin.hasHealer = hasHealer;
            sin.healerAliveSameInstance = healerAliveSame;
            sin.healerDist = healerAliveSame ? bot->GetDistance(healer) : 999.0f;
            sin.healerInLos = healerAliveSame && bot->IsWithinLOSInMap(healer);
            sin.instanceId = bot->GetInstanceId();
            sin.targetGuid = target->GetGUID().GetRawValue();
            sin.nowMs = nowMs;

            CompanionPullReadinessLogic::CoopHealerGateStepResult sres;
            bool shouldLog = false;
            {
                std::lock_guard<std::mutex> lk(gStateMutex);
                auto& st = gCoopHealerGate[tankLow];
                sres = CompanionPullReadinessLogic::StepCoopHealerPullGate(st, sin);
                if (!sres.allowPull)
                {
                    if (st.lastHoldLogSec == 0 || nowSec - st.lastHoldLogSec >= 10)
                    {
                        st.lastHoldLogSec = nowSec;
                        shouldLog = true;
                    }
                }
                else if (sres.recordedTargetRelease)
                {
                    if (st.lastTimeoutLogSec == 0 || nowSec - st.lastTimeoutLogSec >= 10)
                    {
                        st.lastTimeoutLogSec = nowSec;
                        shouldLog = true;
                    }
                }
                else if (sres.transitionToRelease)
                {
                    shouldLog = true;
                }
            }
            if (!sres.allowPull)
            {
                if (shouldLog)
                    LOG_INFO("playerbots",
                             "[Companion] {} coop_pull_healer_gate phase=hold reason={} healerDist={:.1f} los={} "
                             "waitedMs={}",
                             bot->GetName(), sres.reason, sin.healerDist, sin.healerInLos ? 1 : 0, sres.waitedMs);
                NoteLeadBranch(bot, "coop_healer_hold", waivedAhead);
                return true;
            }
            if (shouldLog)
                LOG_INFO("playerbots",
                         "[Companion] {} coop_pull_healer_gate phase=release reason={} healerDist={:.1f} los={} "
                         "waitedMs={}",
                         bot->GetName(), sres.reason, sin.healerDist, sin.healerInLos ? 1 : 0, sres.waitedMs);
        }

        // No ground gained for too long: set this target aside, so the next tick picks another (issue #78).
        bool stalled = false;
        {
            std::lock_guard<std::mutex> lock(gUnreachableMutex);
            stalled = gUnreachable.Note(bot->GetGUID().GetCounter(), target->GetGUID().GetRawValue(),
                                        bot->GetDistance(target), getMSTime());
        }
        if (stalled)
        {
            NoteLeadBranch(bot, "set_aside");
            // Note() is true once per block, so this is said once.
            botAI->SayToParty("I cannot reach " + std::string(target->GetName()) + ", skipping it.");
            CompanionTelemetry::OnNavFailure(bot, "pull_unreachable", target);
            LOG_INFO("playerbots", "[Companion] {} pull target {} unreachable, set aside for {} s", bot->GetName(),
                     target->GetName(), CompanionPull::BLOCK_MS / 1000);
            return false;
        }
        if (far && bot->GetDistance(target) > pullRange)
        {
            NoteLeadBranch(bot, "far_walk", waivedAhead);   // waived: members skipped as "ahead" (#220), name:yd
            return ReachCombatTo(target, pullRange - 5.0f);
        }
        // #284: Bot-only elevation walk: MoveTo follows Detour navmesh down the ramp instead of ReachCombatTo's
        // 3D distance check; out-of-LOS targets continue to the #291 approach path.
        if (CompanionPullReadinessLogic::ShouldWalkDownToElevation(
                sCompanionBotMgr.IsGroupedWithOwner(bot), far, bot->IsWithinLOSInMap(target),
                target->GetPositionZ() - bot->GetPositionZ()))
        {
            NoteLeadBranch(bot, "dz_walk", waivedAhead);
            return MoveTo(bot->GetMapId(), target->GetPositionX(), target->GetPositionY(), target->GetPositionZ());
        }

        NoteLeadBranch(bot, far ? "far_pull" : "near_pull", waivedAhead);

        if (Group* group = bot->GetGroup())
        {
            if (SkullNeedsReplacing(botAI, group))
                SetLeadIcon(group, bot, CompanionLead::SKULL_ICON, target->GetGUID());
        }
        context->GetValue<Unit*>("current target")->Set(target);
        NoteTankAttack(target);
        CompanionTelemetry::OnTankPull(bot, target, false);   // Crucible: one event per target, kind "normal"

        // Pre-pull self-buff maintenance for ALL tank classes (Druid Thorns/MotW, Paladin RF/Aura/Seal/Blessing,
        // Warrior Shout, DK Frost Presence/Horn/Bone Shield) so companion lead pull (55.0f) never starves them.
        // Per-(tank, spell) 10s attempt cooldown prevents any aura-name/shapeshift mismatch from stalling pulls.
        static std::mutex pullOpenerMutex;
        static std::unordered_map<std::string, uint32> lastBuffAttemptMs;
        static std::unordered_map<uint32, CompanionTankPullLogic::RangedPullAttemptState> rangedPullAttempts;
        uint32 const tankLow = bot->GetGUID().GetCounter();
        uint32 const nowMs = getMSTime();

        bool const enhanced = TankPullEnhanced(bot);
        if (enhanced && !bot->IsInCombat())
        {
            bool const inBearForm = bot->getClass() == CLASS_DRUID &&
                                    (bot->GetShapeshiftForm() == FORM_BEAR || bot->GetShapeshiftForm() == FORM_DIREBEAR);
            for (auto const& slot : CompanionTankPullLogic::TankPrePullSelfBuffs(bot->getClass()))
            {
                bool covered = false;
                for (char const* const* a = slot.coveredBy; a && *a; ++a)
                {
                    if (botAI->HasAura(*a, bot))
                    {
                        covered = true;
                        break;
                    }
                }
                if (covered)
                    continue;
                uint32 const spellId = AI_VALUE2(uint32, "spell id", slot.castSpell);
                if (!spellId)
                    continue;
                std::string const buffKey = std::to_string(tankLow) + ":" + slot.castSpell;
                {
                    std::lock_guard<std::mutex> lock(pullOpenerMutex);
                    auto it = lastBuffAttemptMs.find(buffKey);
                    if (!CompanionTankPullLogic::CanAttemptPrePullBuff(it != lastBuffAttemptMs.end() ? it->second : 0,
                                                                       it != lastBuffAttemptMs.end(), nowMs))
                        continue;
                }
                auto recordBuff = [&](char const* spell) {
                    {
                        std::lock_guard<std::mutex> lock(pullOpenerMutex);
                        lastBuffAttemptMs[buffKey] = nowMs;
                    }
                    LOG_INFO("playerbots", "[Companion] {} tank pull: kind=self_buff spell={} target={} dist={:.1f} form={}",
                             bot->GetName(), spell, target->GetName(), bot->GetDistance(target),
                             static_cast<uint32>(bot->GetShapeshiftForm()));
                };
                if (inBearForm && !botAI->CanCastSpell(slot.castSpell, bot))
                {
                    // Druid self-buffs (Thorns, Mark of the Wild) require caster form out of combat.
                    // #333 Fix 1 (bot-only coop ONLY — owner-led keeps exact master behaviour):
                    // skip strip while GCD is active, record 10s attempt cooldown BEFORE stripping,
                    // and shift back to Bear after casting.
                    bool const coopOnly =
                        !sCompanionBotMgr.IsGroupedWithOwner(bot) && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
                    if (coopOnly)
                    {
                        SpellInfo const* buffInfo = sSpellMgr->GetSpellInfo(spellId);
                        if (buffInfo && bot->GetGlobalCooldownMgr().HasGlobalCooldown(buffInfo))
                            continue;
                    }
                    if (bot->GetPower(POWER_MANA) >= bot->GetMaxPower(POWER_MANA) / 4)
                    {
                        if (coopOnly)
                        {
                            std::lock_guard<std::mutex> lock(pullOpenerMutex);
                            lastBuffAttemptMs[buffKey] = nowMs;
                        }
                        bot->RemoveAurasByType(SPELL_AURA_MOD_SHAPESHIFT);
                        if (botAI->CanCastSpell(slot.castSpell, bot) && botAI->CastSpell(slot.castSpell, bot))
                        {
                            recordBuff(slot.castSpell);
                            if (coopOnly)
                            {
                                if (botAI->CanCastSpell("dire bear form", bot))
                                    botAI->CastSpell("dire bear form", bot);
                                else if (botAI->CanCastSpell("bear form", bot))
                                    botAI->CastSpell("bear form", bot);
                            }
                            return true;
                        }
                    }
                    continue;
                }
                if (botAI->CanCastSpell(slot.castSpell, bot) && botAI->CastSpell(slot.castSpell, bot))
                {
                    recordBuff(slot.castSpell);
                    return true;
                }
            }
        }

        float dist = bot->GetDistance(target);
        uint64 const targetRawGuid = target->GetGUID().GetRawValue();
        bool rangedAllowed = true;
        bool logFallback = false;
        {
            std::lock_guard<std::mutex> lock(pullOpenerMutex);
            auto& st = rangedPullAttempts[tankLow];
            rangedAllowed = CompanionTankPullLogic::CanAttemptRangedPull(st, targetRawGuid, nowMs);
            if (!rangedAllowed && !st.fallbackLogged)
            {
                st.fallbackLogged = true;
                logFallback = true;
            }
        }
        if (logFallback)
        {
            LOG_INFO("playerbots",
                     "[Companion] {} tank pull: kind=ranged_cap_melee_fallback target={} dist={:.1f} form={}",
                     bot->GetName(), target->GetName(), dist, static_cast<uint32>(bot->GetShapeshiftForm()));
        }

        // Druid tank with Faerie Fire (Feral): shift back into Bear/Dire Bear Form BEFORE walking toward a pack
        // (e.g. right after casting pre-pull Mark of the Wild / Thorns) so they never approach or body-pull in caster form.
        bool const inBearFormNow = bot->getClass() == CLASS_DRUID &&
                                   (bot->GetShapeshiftForm() == FORM_BEAR || bot->GetShapeshiftForm() == FORM_DIREBEAR);
        bool const knowsFff =
            bot->getClass() == CLASS_DRUID && AI_VALUE2(uint32, "spell id", "faerie fire (feral)") != 0;
        if (!bot->IsInCombat() && knowsFff && !inBearFormNow)
        {
            if ((botAI->CanCastSpell("dire bear form", bot) && botAI->CastSpell("dire bear form", bot)) ||
                (botAI->CanCastSpell("bear form", bot) && botAI->CastSpell("bear form", bot)))
                return true;
        }

        if (enhanced && rangedAllowed && dist > CompanionTankPullLogic::MAX_RANGED_PULL_DIST &&
            CompanionTankPullLogic::ShouldApproachToRangedPull(bot->getClass(), dist))
            return ReachCombatTo(target, 24.0f);   // step into ranged pull range (30 yd) without body-pulling room

        // General all-class tank pull opener (Druid FFF/Moonfire/FF, Paladin AS/HoR/Exorcism, DK IT/DG/DC,
        // Warrior Throw/Shoot when crowded else Charge if WarriorEnhanced is enabled).
        if (enhanced && rangedAllowed && !bot->IsInCombat() && bot->IsWithinLOSInMap(target))
        {
            uint32 nearbyHostiles = 0;
            GuidVector possible = botAI->GetAiObjectContext()->GetValue<GuidVector>("possible targets")->Get();
            for (ObjectGuid guid : possible)
            {
                Unit* u = botAI->GetUnit(guid);
                if (u && u != target && IsPullable(bot, u) &&
                    target->GetDistance(u) <= CompanionTankPullLogic::CROWDED_PACK_RADIUS)
                    ++nearbyHostiles;
            }
            bool const inBearForm = bot->getClass() == CLASS_DRUID &&
                                    (bot->GetShapeshiftForm() == FORM_BEAR || bot->GetShapeshiftForm() == FORM_DIREBEAR);
            auto recordOpener = [&](char const* spell) {
                uint32 attempt = 0;
                {
                    std::lock_guard<std::mutex> lock(pullOpenerMutex);
                    attempt = CompanionTankPullLogic::RecordRangedPullAttempt(rangedPullAttempts[tankLow],
                                                                              targetRawGuid, nowMs);
                }
                LOG_INFO("playerbots",
                         "[Companion] {} tank pull: kind=opener spell={} target={} dist={:.1f} attempt={} form={}",
                         bot->GetName(), spell, target->GetName(), dist, attempt,
                         static_cast<uint32>(bot->GetShapeshiftForm()));   // form before the cast (ShapeshiftForm)
            };
            for (auto const& opener :
                 CompanionTankPullLogic::TankPullOpeners(bot->getClass(), dist, nearbyHostiles, inBearForm, knowsFff))
            {
                uint32 const spellId = AI_VALUE2(uint32, "spell id", opener.spellName);
                if (!spellId)
                    continue;
                if (opener.requiresBattleStance && bot->HasAura(71) && botAI->CanCastSpell("battle stance", bot))
                {
                    if (botAI->CastSpell("battle stance", bot))
                        return true;
                    continue;
                }
                if (inBearForm && !botAI->CanCastSpell(opener.spellName, target))
                {
                    // Moonfire / Faerie Fire pull from caster form; Bear strategy shifts right back on combat.
                    if (bot->GetPower(POWER_MANA) >= bot->GetMaxPower(POWER_MANA) / 4)
                    {
                        bot->RemoveAurasByType(SPELL_AURA_MOD_SHAPESHIFT);
                        bot->SetFacingToObject(target);
                        if (botAI->CanCastSpell(opener.spellName, target) && botAI->CastSpell(opener.spellName, target))
                        {
                            recordOpener(opener.spellName);
                            return true;
                        }
                    }
                    continue;
                }
                bot->SetFacingToObject(target);
                if (botAI->CanCastSpell(opener.spellName, target) && botAI->CastSpell(opener.spellName, target))
                {
                    recordOpener(opener.spellName);
                    return true;
                }
            }
        }
        if (!bot->IsWithinLOSInMap(target))
            return ReachCombatTo(target, dist > 18.0f ? 18.0f : sPlayerbotAIConfig.meleeDistance);
        if (dist > 25.0f)
            return ReachCombatTo(target, 20.0f);
        if (!enhanced)
        {
            if (dist >= 8.0f && bot->HasAura(71) && botAI->CanCastSpell("battle stance", bot))
                return botAI->CastSpell("battle stance", bot);
            if (dist >= 8.0f && botAI->CanCastSpell("charge", target))
                return botAI->CastSpell("charge", target);
        }
        return Attack(target);
    }
    bool isUseful() override
    {
        if (CoopGroupAttacker(botAI) != nullptr)
            return true;
        if (CompanionLead::PickPullTarget(botAI) != nullptr)
            return true;
        Player* bot = botAI->GetBot();
        if (bot && !sCompanionBotMgr.IsGroupedWithOwner(bot) && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot) &&
            CompanionLead::IsGroupLead(bot) && ReadyToPull(botAI, false))
        {
            float wpX = 0.0f, wpY = 0.0f, wpZ = 0.0f;
            return CompanionBrain::PeekCoopProgressionWaypoint(bot, wpX, wpY, wpZ);
        }
        return false;
    }

private:
    // One line every 15 s: shows whether the tank can actually start moving to the next dungeon waypoint.
    void LogWaypoint(Player* bot, float x, float y, float z, bool moved)
    {
        static std::mutex logMutex;
        static std::unordered_map<uint32, uint32> lastMs;
        uint32 const nowMs = getMSTime();
        {
            std::lock_guard<std::mutex> lock(logMutex);
            uint32& last = lastMs[bot->GetGUID().GetCounter()];
            if (last && getMSTimeDiff(last, nowMs) < 15000)
                return;
            last = nowMs;
        }
        PathGenerator path(bot);
        path.CalculatePath(x, y, z);
        LOG_INFO("playerbots",
                 "[Companion] {} waypoint ({:.0f},{:.0f},{:.0f}) dist={:.0f} moveStarted={} pathType={} z={:.1f} "
                 "inWater={}",
                 bot->GetName(), x, y, z, bot->GetDistance(x, y, z), moved, uint32(path.GetPathType()),
                 bot->GetPositionZ(), bot->IsInWater() ? 1 : 0);
        if (CompanionTelemetry::Active())
        {
            // Reuses the path built for the log line above; no extra pathfinding for telemetry.
            Movement::PointsArray const& pts = path.GetPath();
            float len = 0.0f;
            for (size_t i = 1; i < pts.size(); ++i)
                len += (pts[i] - pts[i - 1]).length();
            CompanionTelemetry::OnLegPath(bot, x, y, z, uint32(path.GetPathType()), len);
        }
    }

    void LogWaitingOnce(Player* bot)
    {
        uint32 low = bot->GetGUID().GetCounter();
        uint32 now = static_cast<uint32>(GameTime::GetUptime().count());
        std::lock_guard<std::mutex> lock(gStateMutex);
        auto it = gWaitLog.find(low);
        if (it != gWaitLog.end() && now - it->second < 10)
            return;
        gWaitLog[low] = now;
        LOG_INFO("playerbots", "[Companion] {} waiting for group", bot->GetName());
    }
};

// Damage dealer: attacks the persisted lead target (or skull / tank's engaged victim).
class CompanionAssistAction : public AttackAction
{
public:
    CompanionAssistAction(PlayerbotAI* botAI) : AttackAction(botAI, "companion assist") {}

    bool Execute(Event /*event*/) override
    {
        if (Player* tank = FindCoopTankForAttackedMember(botAI->GetBot()))
            return MoveTo(tank, CompanionPullReadinessLogic::COOP_MEMBER_STOP_YARDS);
        float wx = 0.0f, wy = 0.0f, wz = 0.0f;
        std::size_t wpIdx = 0;
        if (FindCoopRejoinWaypointForFollower(botAI->GetBot(), wx, wy, wz, &wpIdx))
        {
            Player* bot = botAI->GetBot();
            static std::mutex rejoinLogMutex;
            static std::unordered_map<uint32, uint32> rejoinLogAt;
            uint32 const low = bot->GetGUID().GetCounter();
            uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
            bool shouldLog = false;
            {
                std::lock_guard<std::mutex> lk(rejoinLogMutex);
                auto it = rejoinLogAt.find(low);
                if (it == rejoinLogAt.end() || nowSec - it->second >= 10)
                {
                    rejoinLogAt[low] = nowSec;
                    shouldLog = true;
                }
            }
            if (shouldLog)
                LOG_INFO("playerbots", "[Companion] {} branch=rejoin_route wp={}", bot->GetName(), wpIdx);
            return MoveTo(bot->GetMapId(), wx, wy, wz);
        }
        std::string reason;
        Unit* target = CompanionLead::AssistTarget(botAI, &reason);
        if (!target)
            return false;
        CompanionLead::NoteAttackTarget(botAI, target, reason);
        context->GetValue<Unit*>("current target")->Set(target);
        return Attack(target);
    }
    bool isUseful() override
    {
        if (FindCoopTankForAttackedMember(botAI->GetBot()) != nullptr)
            return true;
        float wx = 0.0f, wy = 0.0f, wz = 0.0f;
        if (FindCoopRejoinWaypointForFollower(botAI->GetBot(), wx, wy, wz))
            return true;
        Unit* target = CompanionLead::AssistTarget(botAI);
        return target && botAI->GetBot()->GetVictim() != target;
    }
};

// Tank, in combat: pulls the skull target while the chain check passes, and walks back to the owner while the pulled
// unit fights the tank. A refused chain pull says "Not yet." once per skull target.
class CompanionChainPullAction : public AttackAction
{
public:
    CompanionChainPullAction(PlayerbotAI* botAI) : AttackAction(botAI, "companion chain pull") {}

    bool Execute(Event /*event*/) override
    {
        Player* bot = botAI->GetBot();
        // Issue #284: Bot-only coop runs NEVER chain-pull unengaged skull targets; in BOT_STATE_COMBAT they
        // only pick up an active attacker of the group when the tank has no living victim.
        if (bot && !sCompanionBotMgr.IsGroupedWithOwner(bot))
        {
            bool onlyUnreachableCombat = false;
            if (Unit* attacker = CoopGroupAttacker(botAI, &onlyUnreachableCombat))
            {
                context->GetValue<Unit*>("current target")->Set(attacker);
                NoteTankAttack(attacker);
                return Attack(attacker);
            }
            if (onlyUnreachableCombat)
            {
                uint32 elapsedMs = 0, uEntry = 0, blockCnt = 0;
                float ux = 0.0f, uy = 0.0f, uz = 0.0f;
                if (CoopHasOnlyUnreachableCombat(botAI, &elapsedMs, &uEntry, &ux, &uy, &uz, &blockCnt))
                {
                    bool const ownerGrouped = sCompanionBotMgr.IsGroupedWithOwner(bot);
                    bool const authCoop = !ownerGrouped && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
                    bool const inDungeon = (bot->GetMap() && bot->GetMap()->IsDungeon());
                    auto const udec = CompanionPullReadinessLogic::EvaluateCoopUnreachableCombat(
                        ownerGrouped, authCoop, inDungeon, true, elapsedMs,
                        CompanionPullReadinessLogic::COOP_UNREACHABLE_COMBAT_ABORT_MS, blockCnt);
                    if (udec.abortRun)
                    {
                        bool logOnce = false;
                        {
                            std::lock_guard<std::mutex> lk(gCoopStateMutex);
                            auto& cyc = gCoopUnreachableCycleStates[bot->GetGUID().GetCounter()];
                            if (!cyc.abortLogged)
                            {
                                cyc.abortLogged = true;
                                logOnce = true;
                            }
                        }
                        if (logOnce)
                            LOG_INFO("playerbots",
                                     "[Companion] {} coop_unreachable_combat entry={} pos=({:.1f},{:.1f},{:.1f}) elapsedMs={}",
                                     bot->GetName(), uEntry, ux, uy, uz, elapsedMs);
                        CompanionBrain::AbortCoopRun(bot, "coop_unreachable_combat");
                        return false;
                    }
                    if (udec.retreatToSafeWaypoint)
                    {
                        float wpX = 0.0f, wpY = 0.0f, wpZ = 0.0f;
                        if (CompanionBrain::SelectCoopPreviousSafeWaypoint(bot, wpX, wpY, wpZ))
                        {
                            bool const moved = MoveTo(bot->GetMapId(), wpX, wpY, wpZ);
                            NoteLeadBranch(bot, "coop_unreachable_retreat");
                            return moved;
                        }
                    }
                }
            }
            return false;
        }
        std::string refusal;
        Unit* skull = CompanionLead::ChainTarget(botAI, &refusal);
        if (skull && !refusal.empty())
        {
            RefuseOnce(botAI, skull, refusal);
            return false;
        }
        if (!skull)
        {
            Unit* returning = ChainReturnUnit(botAI);
            bool const coopGroup = !sCompanionBotMgr.IsGroupedWithOwner(bot) && sCompanionBotMgr.IsInAuthorizedCoopGroup(bot);
            Player* anchor = coopGroup ? FindGroupHealer(bot, bot->GetGroup()) : sCompanionBotMgr.FindOwnerOnlineFor(bot);
            return returning && anchor && MoveTo(anchor, 8.0f);
        }

        uint32 low = bot->GetGUID().GetCounter();
        ChainCache check = CachedChainCheck(botAI);
        {
            std::lock_guard<std::mutex> lock(gStateMutex);
            auto it = gChainLogged.find(low);
            if (it == gChainLogged.end() || it->second != skull->GetGUID())
            {
                gChainLogged[low] = skull->GetGUID();
                LOG_INFO("playerbots", "[Companion] {} chain pull {} (engaged {}, owner mana {}%)", bot->GetName(),
                         skull->GetName(), check.engaged, check.manaPct);
            }
            gChainPulled[low] = skull->GetGUID();
        }

        float dist = bot->GetDistance(skull);
        if (dist > 25.0f)
            return ReachCombatTo(skull, 20.0f);
        context->GetValue<Unit*>("current target")->Set(skull);
        NoteTankAttack(skull);
        CompanionTelemetry::OnTankPull(bot, skull, true);   // Crucible: kind "chain"; no-op unless a run is active
        return Attack(skull);
    }

    bool isUseful() override
    {
        Player* bot = botAI->GetBot();
        if (bot && !sCompanionBotMgr.IsGroupedWithOwner(bot))
            return CoopGroupAttacker(botAI) != nullptr || CoopHasOnlyUnreachableCombat(botAI);
        std::string refusal;
        Unit* skull = CompanionLead::ChainTarget(botAI, &refusal);
        if (skull)
            return refusal.empty();
        return ChainReturnUnit(botAI) != nullptr;
    }
};

class CompanionLeadOnAction : public Action
{
public:
    CompanionLeadOnAction(PlayerbotAI* botAI) : Action(botAI, "companion lead on") {}
    bool Execute(Event event) override
    {
        Player* from = event.getOwner() ? event.getOwner() : botAI->GetMaster();
        return CompanionLead::SetLeadFromOwner(botAI, from, true);
    }
};

class CompanionLeadOffAction : public Action
{
public:
    CompanionLeadOffAction(PlayerbotAI* botAI) : Action(botAI, "companion lead off") {}
    bool Execute(Event event) override
    {
        Player* from = event.getOwner() ? event.getOwner() : botAI->GetMaster();
        return CompanionLead::SetLeadFromOwner(botAI, from, false);
    }
};

// Non-lead tank in lead mode (issue #83): suppresses upstream tank-assist targeting and taunt wars against the
// group's elected lead tank. Still permits single-target peels on mobs actively hitting a non-tank party member
// (or explicit off-tank Diamond targets), and unlocks fully if the lead tank dies mid-fight.
class CompanionOffTankAssistMultiplier : public Multiplier
{
public:
    CompanionOffTankAssistMultiplier(PlayerbotAI* botAI) : Multiplier(botAI, "companion off-tank assist") {}

    float GetValue(Action* action) override
    {
        if (!action || !botAI)
            return 1.0f;
        Player* bot = botAI->GetBot();
        if (!bot || !LeadActive(bot) || !PlayerbotAI::IsTank(bot))
            return 1.0f;
        // Raid encounters rely on encounter-specific tank swaps via taunt; only suppress dungeon taunt-wars.
        if (bot->GetMap() && bot->GetMap()->IsRaid())
            return 1.0f;

        std::string const& name = action->getName();
        bool const isTankAssist = (name == "tank assist");
        bool const isAoeTaunt = (name == "challenging shout" || name == "challenging roar");
        bool const isTaunt = isAoeTaunt || EncounterHelpers::IsTauntAction(bot, action) ||
                             name == "taunt on snare target" || name == "heroic throw taunt" ||
                             name == "mocking blow";
        if (!isTankAssist && !isTaunt)
            return 1.0f;

        Group* group = bot->GetGroup();
        Player* lead = CompanionLead::GroupLead(group, bot);
        if (!lead || lead == bot || !lead->IsAlive())
            return 1.0f;   // we are the lead, or lead tank is down: unlock tank assist & taunts immediately

        if (isTankAssist)
            return 0.0f;

        if (isAoeTaunt)
            return 0.0f;   // never AoE-taunt the pack off a live lead tank

        Unit* target = action->GetTarget();
        if (!target)
            target = botAI->GetAiObjectContext()->GetValue<Unit*>("current target")->Get();
        if (!target)
            return 0.0f;

        // Friendly-targeted taunts (e.g. Righteous Defense): never peel off the lead tank.
        if (bot->IsFriendlyTo(target))
            return (target == lead || target == bot) ? 0.0f : 1.0f;

        // Already targeting us: no need to waste a taunt.
        if (target->GetVictim() == bot)
            return 0.0f;

        // Explicit off-tank mark (Diamond) may always be taunted off the lead after a pull.
        if (CompanionClass::IsOffTankUnit(botAI, target))
            return 1.0f;

        // Hostile-targeted taunts: never taunt the lead's current victim or a mob already targeting the lead.
        if (target == lead->GetVictim() || target->GetVictim() == lead)
            return 0.0f;

        // Allow peeling a loose mob actively hitting a non-tank party member.
        if (Unit* mobVictim = target->GetVictim();
            mobVictim && mobVictim->IsPlayer() && mobVictim != lead && mobVictim != bot && group &&
            group->IsMember(mobVictim->GetGUID()))
            return 1.0f;

        return 0.0f;
    }
};
}  // namespace

// Exposed for the context registries (StrategyContext.h, ActionContext.h, TriggerContext.h).
Trigger* CreateCompanionLeadReadyTrigger(PlayerbotAI* botAI) { return new CompanionLeadReadyTrigger(botAI); }
Trigger* CreateCompanionAssistReadyTrigger(PlayerbotAI* botAI) { return new CompanionAssistReadyTrigger(botAI); }
Trigger* CreateCompanionChainReadyTrigger(PlayerbotAI* botAI) { return new CompanionChainReadyTrigger(botAI); }
Action* CreateCompanionLeadPullAction(PlayerbotAI* botAI) { return new CompanionLeadPullAction(botAI); }
Action* CreateCompanionAssistAction(PlayerbotAI* botAI) { return new CompanionAssistAction(botAI); }
Action* CreateCompanionChainPullAction(PlayerbotAI* botAI) { return new CompanionChainPullAction(botAI); }
Action* CreateCompanionLeadOnAction(PlayerbotAI* botAI) { return new CompanionLeadOnAction(botAI); }
Action* CreateCompanionLeadOffAction(PlayerbotAI* botAI) { return new CompanionLeadOffAction(botAI); }

void CompanionLeadStrategy::InitTriggers(std::vector<TriggerNode*>& triggers)
{
    triggers.push_back(new TriggerNode("companion lead ready", { NextAction("companion lead pull", 55.0f) }));
}

void CompanionAssistStrategy::InitTriggers(std::vector<TriggerNode*>& triggers)
{
    triggers.push_back(new TriggerNode("companion assist ready", { NextAction("companion assist", 55.0f) }));
}

void CompanionAssistStrategy::InitMultipliers(std::vector<Multiplier*>& multipliers)
{
    multipliers.push_back(new CompanionOffTankAssistMultiplier(botAI));
}

void CompanionChainStrategy::InitTriggers(std::vector<TriggerNode*>& triggers)
{
    // Above the tank's normal combat actions (ACTION_HIGH), below taunt and other interrupts (ACTION_INTERRUPT).
    triggers.push_back(
        new TriggerNode("companion chain ready", { NextAction("companion chain pull", ACTION_HIGH + 5.0f) }));
}

namespace CompanionLead
{
void AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out)
{
    std::size_t unreachBlk = 0, unreachApp = 0;
    {
        std::lock_guard<std::mutex> lock(gUnreachableMutex);
        unreachBlk = gUnreachable.BlockedSize();
        unreachApp = gUnreachable.ApproachSize();
    }
    std::size_t groupLead = 0;
    {
        std::lock_guard<std::mutex> lock(gLeadMutex);
        groupLead = gGroupLead.size();
    }
    std::size_t wipes = 0, healers = 0, tether = 0, farCache = 0, waitLog = 0, branch = 0;
    std::size_t lastAtk = 0, persist = 0, tankAtk = 0, killOrders = 0, chainCache = 0;
    {
        std::lock_guard<std::mutex> lock(gStateMutex);
        wipes = gWipes.Size();
        healers = gKnownGroupHealers.size();
        tether = gHealerTether.size();
        farCache = gFarCache.size();
        waitLog = gWaitLog.size();
        branch = gLeadBranch.size();
        lastAtk = gLastAttack.size();
        persist = gPersist.size();
        tankAtk = gTankAttackStart.size();
        killOrders = gKillOrders.size();
        chainCache = gChainCache.size();
    }
    std::size_t coopHold = 0;
    {
        std::lock_guard<std::mutex> lock(gCoopStateMutex);
        coopHold = gCoopHoldStates.size();
    }
    out.emplace_back("lead_unreach_blk", unreachBlk);
    out.emplace_back("lead_unreach_app", unreachApp);
    out.emplace_back("lead_wipes", wipes);
    out.emplace_back("lead_groups", groupLead);
    out.emplace_back("lead_healers", healers);
    out.emplace_back("lead_tether", tether);
    out.emplace_back("lead_farcache", farCache);
    out.emplace_back("lead_waitlog", waitLog);
    out.emplace_back("lead_branch", branch);
    out.emplace_back("lead_lastatk", lastAtk);
    out.emplace_back("lead_persist", persist);
    out.emplace_back("lead_tank_atk", tankAtk);
    out.emplace_back("lead_killorders", killOrders);
    out.emplace_back("lead_chaincache", chainCache);
    out.emplace_back("lead_coop_hold", coopHold);
}

void OnLogout(uint32 lowGuid)
{
    std::lock_guard<std::mutex> lock(gStateMutex);
    gMemberDiedAt.erase(lowGuid);       // #355 C return timers
    gRejoinStartedAt.erase(lowGuid);
    gRejoinHighWaterWp.erase(lowGuid);
    gPreTankLogAt.erase(lowGuid);
    gBearShiftLogAt.erase(lowGuid);
    gDzNoPathLogAt.erase(lowGuid);
    std::string const prefix = std::to_string(lowGuid) + ":";
    for (auto it = gWaterDropLogAt.begin(); it != gWaterDropLogAt.end();)
    {
        if (it->first.compare(0, prefix.size(), prefix) == 0)
            it = gWaterDropLogAt.erase(it);
        else
            ++it;
    }
    gCoopWaterRecovery.erase(lowGuid);
    gCoopHealerGate.erase(lowGuid);
    gCoopEngageBlockedUntil.erase(lowGuid);
    gCoopEngageNoLosLogAt.erase(lowGuid);
    {
        std::lock_guard<std::mutex> coopLock(gCoopStateMutex);
        gCoopHoldStates.erase(lowGuid);
        gCoopUnreachableCycleStates.erase(lowGuid);
    }
}
}  // namespace CompanionLead
