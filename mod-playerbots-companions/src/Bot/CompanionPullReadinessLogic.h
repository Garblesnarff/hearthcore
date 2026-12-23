/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_PULL_READINESS_LOGIC_H
#define PLAYERBOTS_COMPANION_PULL_READINESS_LOGIC_H

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>

#include "CompanionCoopReturnLogic.h"
#include <string>
#include <unordered_map>
#include <vector>

// Pure C++17 complete party roster & exact-instance pull readiness contract (Issue #39, shared with #35).
// Zero AzerothCore dependencies so CompanionLeadStrategy.cpp and standalone native unit tests execute
// the exact same roster, instance, disconnect, transfer, and healer-readiness rules.
namespace CompanionPullReadinessLogic
{
inline bool IsSameInstance(std::uint32_t mapA, std::uint32_t instanceA, std::uint32_t mapB, std::uint32_t instanceB)
{
    return mapA == mapB && instanceA == instanceB;
}

struct RosterMember
{
    std::uint32_t lowGuid = 0;
    std::string name;
    bool isTank = false;
    bool isHealer = false;
    bool isOwner = false;
    bool isSelf = false;
    bool connected = false;
    bool inSameInstance = false;   // true ONLY when resolved on the exact same Map* (mapId + instanceId)
    bool transferring = false;     // true when IsBeingTeleported()
    bool alive = false;
    bool inCombat = false;
    bool isAfk = false;
    bool isDrinking = false;
    bool isGathering = false;
    bool isReturning = false;      // #355 C: bot-only member released and walking back (coop only)
    float healthPct = 100.0f;
    std::uint32_t maxMana = 0;
    std::uint32_t manaPct = 100;
    float distance = 0.0f;
    float deltaZ = 0.0f;
    bool inLos = false;
};

static constexpr float MAX_GATHER_LEVEL_DELTA_Z = 8.0f;

// #284: Bot-only elevation pull guards (never alter owner-led / Brannoc pulls).
inline bool ShouldDeferNearPullForElevation(bool isGroupedWithOwner, float deltaZ)
{
    return !isGroupedWithOwner && std::fabs(deltaZ) > MAX_GATHER_LEVEL_DELTA_Z;
}

// #284: When a bot-only far-pull target is in LOS but on another floor (|dz| > 8 yd, e.g. Deadmines
// Foundry floor below walkway), walk down via navmesh MoveTo instead of sniping over the railing.
// Out-of-LOS targets fall through to the #291 approach path.
inline bool ShouldWalkDownToElevation(bool isGroupedWithOwner, bool far, bool inLos, float deltaZ)
{
    return !isGroupedWithOwner && far && inLos && std::fabs(deltaZ) > MAX_GATHER_LEVEL_DELTA_Z;
}

// #324 D9: Reject unreachable cross-level far-pull targets whose Detour path is incomplete
// (e.g. tank in Deadmines cove water z=-15 targeting Goblin Shipbuilder on upper deck z=28,
// where PathGenerator returns PATHFIND_INCOMPLETE stopping at the hull wall instead of NOPATH).
// Zero effect on owner-led groups.
inline constexpr float COOP_WATER_PULL_MAX_DELTA_Z = 6.0f;

inline bool ShouldRejectFarPullPath(bool isGroupedWithOwner, bool inAuthorizedCoopGroup, bool pathNoPath,
                                    bool pathIncomplete, float deltaZ,
                                    float maxIncompleteDeltaZ = MAX_GATHER_LEVEL_DELTA_Z)
{
    if (pathNoPath)
        return true;
    if (isGroupedWithOwner || !inAuthorizedCoopGroup)
        return false;
    return pathIncomplete && std::fabs(deltaZ) > maxIncompleteDeltaZ;
}

// #324 D9: When a bot-only coop tank ends up in water (e.g. fell off Deadmines ship ramp),
// drop pull targets on elevated decks/ledges (|dz| > 6 yd) so PickPullTarget returns nullptr
// and the tank navigates back to the route waypoint instead of oscillating in water.
inline bool ShouldAbortPullInWater(bool isGroupedWithOwner, bool inAuthorizedCoopGroup, bool botInWater,
                                   float targetDeltaZ, float maxWaterDeltaZ = COOP_WATER_PULL_MAX_DELTA_Z)
{
    if (isGroupedWithOwner || !inAuthorizedCoopGroup || !botInWater)
        return false;
    return std::fabs(targetDeltaZ) > maxWaterDeltaZ;
}

// #324 D9: Skip hold_behind / hold_tether before NextCoopProgressionWaypoint ONLY when a bot-only
// coop tank is actually in water (never bypass holds on dry ramps like Ship Ramp 9.2 or Foundry 16.7).
inline bool ShouldBypassHoldForWater(bool isGroupedWithOwner, bool inAuthorizedCoopGroup, bool botInWater)
{
    return !isGroupedWithOwner && inAuthorizedCoopGroup && botInWater;
}

// #324 D9: Pure timer/progress state machine for bounded water-stuck recovery.
// Armed ONLY while the tank is in water. Resets both timers on combat, hold, leaving water,
// instance change, or any >10 s gap between ticks so fights/holds never cause a false abort.
// Aborts when:
//   (a) in water >= 30 s AND no >= 3 yd gain toward waypoint for >= 15 s, OR
//   (b) hard cap: in water >= 90 s regardless of progress.
inline constexpr std::uint32_t COOP_WATER_STUCK_MIN_MS = 30000;
inline constexpr std::uint32_t COOP_WATER_NOPROGRESS_MS = 15000;
inline constexpr std::uint32_t COOP_WATER_HARD_CAP_MS = 90000;
inline constexpr std::uint32_t COOP_WATER_TICK_GAP_RESET_MS = 10000;
inline constexpr float COOP_WATER_PROGRESS_YARDS = 3.0f;

struct CoopWaterRecoveryState
{
    std::uint32_t instanceId = 0;
    std::uint32_t lastSeenMs = 0;
    std::uint32_t inWaterSinceMs = 0;
    std::uint32_t wpNoProgressSinceMs = 0;
    float bestWpDist = 1e9f;
    float lastWpX = 0.0f;
    float lastWpY = 0.0f;
    float lastWpZ = 0.0f;
    bool aborted = false;
};

struct CoopWaterRecoveryInput
{
    bool isGroupedWithOwner = false;
    bool inAuthorizedCoopGroup = false;
    bool inDungeon = false;
    bool inCombat = false;
    bool inHold = false;
    bool botInWater = false;
    std::uint32_t instanceId = 0;
    std::uint32_t nowMs = 0;
    float wpX = 0.0f;
    float wpY = 0.0f;
    float wpZ = 0.0f;
    float wpDist = 0.0f;
};

struct CoopWaterRecoveryResult
{
    bool shouldAbort = false;
    std::uint32_t inWaterMs = 0;
    std::uint32_t noWpProgressMs = 0;
};

inline CoopWaterRecoveryResult UpdateCoopWaterRecovery(CoopWaterRecoveryState& st, CoopWaterRecoveryInput const& in)
{
    CoopWaterRecoveryResult res;
    if (st.instanceId != in.instanceId)
    {
        st = CoopWaterRecoveryState{};
        st.instanceId = in.instanceId;
    }
    if (in.isGroupedWithOwner || !in.inAuthorizedCoopGroup || !in.inDungeon)
    {
        st.inWaterSinceMs = 0;
        st.wpNoProgressSinceMs = 0;
        st.lastSeenMs = 0;
        return res;
    }
    bool const tickGap =
        (st.lastSeenMs != 0 && static_cast<std::uint32_t>(in.nowMs - st.lastSeenMs) > COOP_WATER_TICK_GAP_RESET_MS);
    if (in.inCombat || in.inHold || !in.botInWater || tickGap)
    {
        st.inWaterSinceMs = 0;
        st.wpNoProgressSinceMs = 0;
        st.bestWpDist = 1e9f;
        st.lastSeenMs = (in.inCombat || in.inHold) ? 0 : in.nowMs;
        if (!in.botInWater || in.inCombat || in.inHold)
            return res;
    }
    st.lastSeenMs = in.nowMs;
    if (st.inWaterSinceMs == 0)
        st.inWaterSinceMs = in.nowMs;
    res.inWaterMs = static_cast<std::uint32_t>(in.nowMs - st.inWaterSinceMs);

    bool const sameWp = (std::fabs(st.lastWpX - in.wpX) < 1.0f && std::fabs(st.lastWpY - in.wpY) < 1.0f &&
                         std::fabs(st.lastWpZ - in.wpZ) < 1.0f);
    if (!sameWp || st.wpNoProgressSinceMs == 0 || (in.wpDist + COOP_WATER_PROGRESS_YARDS) < st.bestWpDist)
    {
        st.lastWpX = in.wpX;
        st.lastWpY = in.wpY;
        st.lastWpZ = in.wpZ;
        st.bestWpDist = in.wpDist;
        st.wpNoProgressSinceMs = in.nowMs;
    }
    res.noWpProgressMs = static_cast<std::uint32_t>(in.nowMs - st.wpNoProgressSinceMs);

    bool const stuckNoProgress =
        (res.inWaterMs >= COOP_WATER_STUCK_MIN_MS && res.noWpProgressMs >= COOP_WATER_NOPROGRESS_MS);
    bool const hitHardCap = (res.inWaterMs >= COOP_WATER_HARD_CAP_MS);
    if (!st.aborted && (stuckNoProgress || hitHardCap))
    {
        st.aborted = true;
        res.shouldAbort = true;
    }
    return res;
}

// #284: Solo-revived tank at dungeon entrance rejoins alive party ahead along cleared route
// only when no pullable hostile is adjacent to the tank.
inline bool ShouldRejoinPartyAhead(float tankDistToWp, float minMemberDistToWp, bool anyHostileNearTank)
{
    return !anyHostileNearTank && tankDistToWp > 25.0f && (minMemberDistToWp + 20.0f) < tankDistToWp;
}

// #284: Bot-only coop_engage distance, LOS, healer-proximity, PackOnPath, and bounded hold guard.
// Prevents a coop tank from charging 20-50 yd through unpulled packs with the healer out of LOS,
// while bounding coop_hold_far to 6 s (or immediate override when healer/low-HP victim is attacked
// and no pack is on the path). Zero effect on owner-led groups.
inline constexpr float COOP_ENGAGE_CLOSE_YARDS = 20.0f;
inline constexpr float COOP_ENGAGE_MID_YARDS = 30.0f;
inline constexpr float COOP_ENGAGE_HEALER_MAX_YARDS = 25.0f;
inline constexpr float COOP_ENGAGE_OVERRIDE_MAX_YARDS = 60.0f;
inline constexpr float COOP_MEMBER_RUN_MAX_YARDS = 45.0f;
inline constexpr float COOP_MEMBER_STOP_YARDS = 12.0f;
inline constexpr std::uint32_t COOP_HOLD_TIMEOUT_MS = 6000u;
inline constexpr std::uint32_t COOP_HOLD_FRESH_MS = 500u;
inline constexpr float COOP_HOLD_EMERGENCY_HP_PCT = 40.0f;
inline constexpr std::uint32_t COOP_ENGAGE_UNREACHABLE_MS = 20000u;        // #336 N2 (D9b): 20 s no-LOS/no-path -> unreachable
inline constexpr std::uint32_t COOP_ENGAGE_UNREACHABLE_BLOCK_MS = 120000u; // #336 N2 (D9b): 120 s block on unreachable attacker

struct CoopEngageInput
{
    bool isGroupedWithOwner = false;
    bool inAuthorizedCoopGroup = false;
    float attackerDist = 0.0f;
    bool attackerInLos = false;
    bool hasCompletePath = true;  // #336 N2 (D9b): default true for callers that don't run PathGenerator
    bool attackerBlocked = false; // #336 N2 (D9b): true while in 120 s unreachable block
    bool hasHealer = false;
    float healerDist = 0.0f;
    bool hasPackOnPath = false;
    std::uint32_t heldForMs = 0;
    bool victimIsHealer = false;
    float victimHealthPct = 100.0f;
};

struct CoopEngageDecision
{
    bool allowEngage = false;
    char const* branch = "coop_hold_far";
    char const* reason = "out_of_range";
    bool shouldMoveToWaypoint = false;
    bool markUnreachable = false;
};

inline CoopEngageDecision EvaluateCoopEngage(CoopEngageInput const& in)
{
    if (in.isGroupedWithOwner || !in.inAuthorizedCoopGroup)
        return {false, "none", "not_coop", false, false};
    if (in.attackerBlocked)
        return {false, "coop_hold_far", "attacker_unreachable_blocked", false, false};
    // #336 N2 (D9b): never engage an attacker through a floor/wall (no LOS AND no complete path).
    // Move to the route waypoint and let the attacker come; after 20 s mark unreachable for 120 s.
    if (!in.attackerInLos && !in.hasCompletePath)
    {
        if (in.heldForMs >= COOP_ENGAGE_UNREACHABLE_MS)
            return {false, "coop_engage_unreachable", "no_los_no_path_timeout", true, true};
        return {false, "coop_engage_no_los_path", "no_los_no_path", false, false};
    }
    // Never charge through an unengaged pack on the path — even on hold timeout or emergency.
    if (in.hasPackOnPath)
        return {false, "coop_hold_far", "pack_on_path", false, false};
    if (in.attackerDist <= COOP_ENGAGE_CLOSE_YARDS)
        return {true, "coop_engage", "within_20yd", false, false};
    if (in.attackerDist > COOP_ENGAGE_OVERRIDE_MAX_YARDS)
        return {false, "coop_hold_far", "too_far", false, false};
    if (in.victimIsHealer)
        return {true, "coop_engage", "victim_healer", false, false};
    if (in.victimHealthPct < COOP_HOLD_EMERGENCY_HP_PCT)
        return {true, "coop_engage", "victim_low_hp", false, false};
    if (in.heldForMs >= COOP_HOLD_TIMEOUT_MS)
        return {true, "coop_engage", "hold_timeout", false, false};
    bool const healerNear = !in.hasHealer || in.healerDist <= COOP_ENGAGE_HEALER_MAX_YARDS;
    if (in.attackerDist <= COOP_ENGAGE_MID_YARDS && in.attackerInLos && healerNear)
        return {true, "coop_engage", "within_30yd_los_healer", false, false};
    if (in.attackerDist <= COOP_ENGAGE_MID_YARDS && !in.attackerInLos)
        return {false, "coop_hold_far", "no_los", false, false};
    if (in.attackerDist <= COOP_ENGAGE_MID_YARDS && !healerNear)
        return {false, "coop_hold_far", "healer_too_far", false, false};
    return {false, "coop_hold_far", "too_far", false, false};
}

// #336 N2 (D9b): An attacker that is within melee range of any member, has LOS + a walkable path
// to any member, or is a member's active combat target is NEVER unreachable (and clears any block).
inline constexpr float COOP_ENGAGE_MEMBER_MELEE_YARDS = 8.0f;

inline bool IsAttackerReachableForAnyMember(bool withinMeleeOfAnyMember,
                                            bool hasLosAndPathToAnyMember,
                                            bool isAnyMemberCurrentTarget)
{
    return withinMeleeOfAnyMember || hasLosAndPathToAnyMember || isAnyMemberCurrentTarget;
}

// #336 N2 (D9b): When a bot-only coop dungeon group is in combat ONLY with unreachable/blocked attackers
// (no LOS and no complete path for >=20 s, or suppressed in the 120 s block, and NOT hitting any member),
// retreat back to the previous safe waypoint so distance makes the mob evade and reset by normal game rules.
// Bound at 45 s -> named abort.
inline constexpr std::uint32_t COOP_UNREACHABLE_COMBAT_ABORT_MS = 45000;
inline constexpr std::uint32_t COOP_UNREACHABLE_MAX_BLOCKS_PER_GUID = 3;

struct CoopUnreachableCombatDecision
{
    bool retreatToSafeWaypoint = false;
    bool abortRun = false;
};

inline CoopUnreachableCombatDecision EvaluateCoopUnreachableCombat(
    bool isGroupedWithOwner,
    bool inAuthorizedCoopGroup,
    bool inDungeon,
    bool onlyUnreachableCombat,
    std::uint32_t totalElapsedMs,
    std::uint32_t abortMs = COOP_UNREACHABLE_COMBAT_ABORT_MS,
    std::uint32_t sameAttackerBlocks = 0,
    std::uint32_t maxBlocks = COOP_UNREACHABLE_MAX_BLOCKS_PER_GUID)
{
    if (isGroupedWithOwner || !inAuthorizedCoopGroup || !inDungeon || !onlyUnreachableCombat)
        return {false, false};
    if (totalElapsedMs >= abortMs || sameAttackerBlocks >= maxBlocks)
        return {false, true};
    return {true, false};
}

inline bool IsCoopEngageBlockActive(std::uint32_t nowMs, std::uint32_t blockedUntilMs)
{
    return static_cast<std::int32_t>(blockedUntilMs - nowMs) > 0;
}

// Per-instance unreachable-combat cycle tracker (#336 N2 / D9b). Lives outside transient hold state so
// engaging a reachable mob (or clearing hold state) never resets the cumulative 45 s / 3-block abort cap.
// Reset ONLY on instance change or bot logout.
struct UnreachableCycleState
{
    std::uint32_t instanceId = 0;
    std::uint32_t totalUnreachableCombatMs = 0;
    std::uint32_t lastUnreachableTickMs = 0;
    bool abortLogged = false;
    std::unordered_map<std::uint64_t, std::uint32_t> blockCountByGuid;

    void ResetIfInstanceChanged(std::uint32_t curInstId)
    {
        if (instanceId != curInstId)
        {
            instanceId = curInstId;
            totalUnreachableCombatMs = 0;
            lastUnreachableTickMs = 0;
            abortLogged = false;
            blockCountByGuid.clear();
        }
    }

    void AccumulateTick(std::uint32_t nowMs, std::uint32_t maxDeltaMs = 5000u)
    {
        if (lastUnreachableTickMs != 0)
        {
            std::uint32_t const delta = nowMs - lastUnreachableTickMs;
            if (delta <= maxDeltaMs)
                totalUnreachableCombatMs += delta;
        }
        lastUnreachableTickMs = nowMs;
    }

    void PauseTick() { lastUnreachableTickMs = 0; }

    void RecordBlock(std::uint64_t guidRaw) { ++blockCountByGuid[guidRaw]; }

    std::uint32_t BlockCount(std::uint64_t guidRaw) const
    {
        auto it = blockCountByGuid.find(guidRaw);
        return (it != blockCountByGuid.end()) ? it->second : 0u;
    }
};

// #284: Bounded reversed tether — non-healer coop DPS moves to the holding tank (stopping at 12 yd)
// ONLY when the tank is actively holding in coop_hold_far for an attacker whose victim is this member,
// the tank has no threat on that mob, the member is not CC'd/casting, and distance is 20..45 yd.
// Ranged members within 30 yd with LOS to the tank stay and fight. Zero effect on owner-led groups.
struct CoopMemberMoveInput
{
    bool isGroupedWithOwner = false;
    bool inAuthorizedCoopGroup = false;
    bool isTank = false;
    bool isHealer = false;
    bool isRanged = false;
    bool tankHoldingForThisMember = false;
    bool tankHasThreatOnAttacker = false;
    bool memberCcBlocked = false;    // rooted, feared, stunned, or confused
    bool memberCasting = false;
    bool tankAliveSameInstance = false;
    float distToTank = 0.0f;
    bool tankInLos = false;
};

inline bool ShouldAttackedMemberMoveToTank(CoopMemberMoveInput const& in)
{
    if (in.isGroupedWithOwner || !in.inAuthorizedCoopGroup || in.isTank || in.isHealer)
        return false;
    if (!in.tankHoldingForThisMember || in.tankHasThreatOnAttacker || !in.tankAliveSameInstance)
        return false;
    if (in.memberCcBlocked || in.memberCasting)
        return false;
    if (in.distToTank <= COOP_ENGAGE_CLOSE_YARDS || in.distToTank > COOP_MEMBER_RUN_MAX_YARDS)
        return false;
    if (in.isRanged && in.distToTank <= COOP_ENGAGE_MID_YARDS && in.tankInLos)
        return false;
    return true;
}

// #284 / #308 N7: Bot-only coop pre-pull pet discipline — keep hunter/warlock pets on REACT_PASSIVE while the
// lead tank is out-of-combat walking to a pull (preventing hallway/side-pack body-pulls), and restore
// REACT_DEFENSIVE as soon as the tank engages or the group enters combat. Zero effect on owner-led groups.
struct CoopPetHoldInput
{
    bool isGroupedWithOwner = false;
    bool inAuthorizedCoopGroup = false;
    bool inDungeon = false;
    bool tankAliveSameInstance = false;
    bool tankInCombat = false;
    bool tankHasAggro = false;
    bool groupInCombat = false;
};

inline bool ShouldCoopPetHoldPassive(CoopPetHoldInput const& in)
{
    if (in.isGroupedWithOwner || !in.inAuthorizedCoopGroup || !in.inDungeon)
        return false;
    if (!in.tankAliveSameInstance)
        return false;
    return !in.tankInCombat && !in.tankHasAggro && !in.groupInCombat;
}

// Restore only what this module set (#326 re-review):
// 1. In-memory tracked restore: restore REACT_DEFENSIVE ONLY when this module tracked the pet in
//    gCoopPassivePets and the pre-pull hold no longer applies (tank engaged, left dungeon, group
//    became owner-led, or coop off). Never overrides owner-ordered passive or raid passive.
inline bool ShouldRestoreTrackedCoopPetDefensive(bool coopTracked, bool wantCoopPassive)
{
    return coopTracked && !wantCoopPassive;
}

// 2. Crash-while-passive recovery (one-shot at login only): if the server crashed while a
//    companion's pet was saved as REACT_PASSIVE in a bot-only dungeon, restore on login only
//    when the login map is a dungeon and the bot is NOT grouped with its owner.
inline bool ShouldRestoreCoopPetOnLoginCrash(bool isCompanion, bool petIsPassive, bool loginMapIsDungeon,
                                             bool isGroupedWithOwner)
{
    return isCompanion && petIsPassive && loginMapIsDungeon && !isGroupedWithOwner;
}

// #324 D11: In bot-only coop dungeons, a Druid lead tank must shift into Bear / Dire Bear Form
// before any pull, coop_engage, far_walk, or waypoint advance so it never body-pulls or enters
// combat in caster form (form=0 was 34.4% of Build C lead decisions, incl. Wipe 3).
// Zero effect on owner-led groups.
inline bool ShouldCoopDruidShiftBearBeforeLead(bool isGroupedWithOwner, bool inAuthorizedCoopGroup, bool inDungeon,
                                               bool isDruid, bool inBearForm, bool isAlive, bool isMounted,
                                               bool isDrinking, bool isEating, bool isCasting)
{
    if (isGroupedWithOwner || !inAuthorizedCoopGroup || !inDungeon)
        return false;
    if (!isDruid || inBearForm || !isAlive || isMounted || isDrinking || isEating || isCasting)
        return false;
    return true;
}

// #324 D2: Bot-only coop dungeon healer-distance pull gate.
// Before initiating near_pull / far_pull in a bot-only coop dungeon, require the living healer
// to be within 30 yd and in LOS. Holds in place (no tank walk-back) for up to 15 s (or 60 s if
// healer is dead/absent/other instance), then releases for that target for 30 s so runs cannot
// stall or oscillate. Zero effect on owner-led groups.
inline constexpr float COOP_PULL_HEALER_MAX_YARDS = 30.0f;
inline constexpr std::uint32_t COOP_PULL_HEALER_WAIT_TIMEOUT_MS = 15000;
inline constexpr std::uint32_t COOP_PULL_HEALER_UNAVAIL_TIMEOUT_MS = 60000;
inline constexpr std::uint32_t COOP_PULL_HEALER_RELEASE_TTL_MS = 120000;

struct CoopHealerPullGateInput
{
    bool isGroupedWithOwner = false;
    bool inAuthorizedCoopGroup = false;
    bool inDungeon = false;
    bool hasHealer = false;
    bool healerAliveSameInstance = false;
    float healerDist = 0.0f;
    bool healerInLos = false;
    bool releasedSameTarget = false;
    std::uint32_t waitedMs = 0;
    float maxHealerYards = COOP_PULL_HEALER_MAX_YARDS;
    std::uint32_t timeoutMs = COOP_PULL_HEALER_WAIT_TIMEOUT_MS;
    std::uint32_t unavailableTimeoutMs = COOP_PULL_HEALER_UNAVAIL_TIMEOUT_MS;
};

struct CoopHealerPullGateDecision
{
    bool allowPull = true;
    bool recordTargetRelease = false;
    char const* reason = "ready";
};

inline CoopHealerPullGateDecision EvaluateCoopHealerPullGate(CoopHealerPullGateInput const& in)
{
    if (in.isGroupedWithOwner || !in.inAuthorizedCoopGroup || !in.inDungeon)
        return {true, false, "not_coop"};
    if (!in.hasHealer)
        return {true, false, "no_healer"};
    if (in.releasedSameTarget)
        return {true, false, "target_released"};
    if (!in.healerAliveSameInstance)
    {
        if (in.waitedMs >= in.unavailableTimeoutMs)
            return {true, true, "healer_unavailable_timeout"};
        return {false, false, "healer_unavailable"};
    }
    if (in.healerDist <= in.maxHealerYards && in.healerInLos)
        return {true, false, "healer_ready"};
    if (in.waitedMs >= in.timeoutMs)
        return {true, true, "wait_timeout"};
    char const* const reason = (in.healerDist > in.maxHealerYards) ? "healer_too_far" : "healer_no_los";
    return {false, false, reason};
}

// #330 3rd-review pure state machine: keeps holdStartMs across target changes so alternating
// targets while the healer is far NEVER stall the tank indefinitely. Releases at 15 s (or 60 s
// if healer unavailable) whatever the current target, recording the 120 s release for it.
struct CoopHealerGateState
{
    std::uint32_t instanceId = 0;
    std::uint32_t holdStartMs = 0;  // NOT reset on target change; reset only on allow/combat/instance change
    std::uint64_t targetGuid = 0;
    std::uint64_t releasedTargetGuid = 0;
    std::uint32_t releasedAtMs = 0;
    std::uint32_t lastHoldLogSec = 0;
    std::uint32_t lastTimeoutLogSec = 0;
    bool wasHolding = false;
};

struct CoopHealerGateStepInput
{
    bool isGroupedWithOwner = false;
    bool inAuthorizedCoopGroup = false;
    bool inDungeon = false;
    bool inCombat = false;
    bool hasHealer = false;
    bool healerAliveSameInstance = false;
    float healerDist = 0.0f;
    bool healerInLos = false;
    std::uint32_t instanceId = 0;
    std::uint64_t targetGuid = 0;
    std::uint32_t nowMs = 0;
};

struct CoopHealerGateStepResult
{
    bool allowPull = true;
    bool transitionToRelease = false;
    bool recordedTargetRelease = false;
    std::uint32_t waitedMs = 0;
    char const* reason = "ready";
};

inline CoopHealerGateStepResult StepCoopHealerPullGate(CoopHealerGateState& st, CoopHealerGateStepInput const& in)
{
    CoopHealerGateStepResult res;
    if (in.inCombat)
    {
        bool const wasHolding = st.wasHolding;
        st = CoopHealerGateState{};
        st.instanceId = in.instanceId;
        res.allowPull = true;
        res.transitionToRelease = wasHolding;
        res.reason = "combat_start";
        return res;
    }
    if (st.instanceId != in.instanceId)
    {
        st = CoopHealerGateState{};
        st.instanceId = in.instanceId;
    }
    st.targetGuid = in.targetGuid;

    bool releasedSameTarget = false;
    if (st.releasedTargetGuid == in.targetGuid && st.releasedAtMs != 0 &&
        static_cast<std::uint32_t>(in.nowMs - st.releasedAtMs) < COOP_PULL_HEALER_RELEASE_TTL_MS)
    {
        releasedSameTarget = true;
    }
    else if (st.releasedTargetGuid != 0 && st.releasedAtMs != 0 &&
             static_cast<std::uint32_t>(in.nowMs - st.releasedAtMs) >= COOP_PULL_HEALER_RELEASE_TTL_MS)
    {
        st.releasedTargetGuid = 0;
        st.releasedAtMs = 0;
    }

    std::uint32_t const waitedMs =
        (st.holdStartMs != 0) ? static_cast<std::uint32_t>(in.nowMs - st.holdStartMs) : 0u;
    CoopHealerPullGateInput gin;
    gin.isGroupedWithOwner = in.isGroupedWithOwner;
    gin.inAuthorizedCoopGroup = in.inAuthorizedCoopGroup;
    gin.inDungeon = in.inDungeon;
    gin.hasHealer = in.hasHealer;
    gin.healerAliveSameInstance = in.healerAliveSameInstance;
    gin.healerDist = in.healerDist;
    gin.healerInLos = in.healerInLos;
    gin.releasedSameTarget = releasedSameTarget;
    gin.waitedMs = waitedMs;

    CoopHealerPullGateDecision const gdec = EvaluateCoopHealerPullGate(gin);
    res.allowPull = gdec.allowPull;
    res.waitedMs = waitedMs;
    res.reason = gdec.reason;
    if (!gdec.allowPull)
    {
        if (st.holdStartMs == 0)
            st.holdStartMs = in.nowMs;
        st.wasHolding = true;
        return res;
    }
    bool const wasHolding = st.wasHolding;
    st.holdStartMs = 0;
    st.wasHolding = false;
    if (gdec.recordTargetRelease)
    {
        st.releasedTargetGuid = in.targetGuid;
        st.releasedAtMs = in.nowMs;
        res.recordedTargetRelease = true;
        res.transitionToRelease = true;
    }
    else if (wasHolding)
    {
        res.transitionToRelease = true;
    }
    return res;
}

// Default Paladin blessing rule (Rob's rule for random Paladin bots & companions without an explicit entry):
// if the target has a mana bar, give Blessing of Wisdom (fallback Kings -> Might); otherwise give Blessing of Kings
// (fallback Might if Kings is not trained yet).
inline char const* SelectDefaultPaladinBlessing(bool targetHasMana, bool knowsWisdom, bool knowsKings, bool knowsMight)
{
    if (targetHasMana)
    {
        if (knowsWisdom)
            return "blessing of wisdom";
        if (knowsKings)
            return "blessing of kings";
        if (knowsMight)
            return "blessing of might";
        return "";
    }
    if (knowsKings)
        return "blessing of kings";
    if (knowsMight)
        return "blessing of might";
    return "";
}

// #324: Companion Resto Druid healing rotation (Rejuv <= 90%, Regrowth <= 65%, Healing Touch <= 45% or
// when Regrowth HoT is already active and target stays <= 65%, Swiftmend/NS when available).
// Mana gates: below 40% mana skip > 65% HP; out of combat below 60% mana skip HoT top-offs so healer drinks.
// Owner-led: when owner healer covers the group, tighten to emergency-only (<= emergencyBelowPct).
// Zero effect on non-Resto druids (Feral tank / Balance / Cat).
inline constexpr float RESTO_DRUID_REJUV_BELOW_PCT = 90.0f;
inline constexpr float RESTO_DRUID_REGROWTH_BELOW_PCT = 65.0f;
inline constexpr float RESTO_DRUID_EMERGENCY_BELOW_PCT = 45.0f;
inline constexpr float RESTO_DRUID_LOW_MANA_COMBAT_PCT = 40.0f;
inline constexpr float RESTO_DRUID_LOW_MANA_OOC_PCT = 60.0f;

enum class RestoDruidHealSpell : std::uint8_t
{
    None = 0,
    Rejuvenation = 1,
    Regrowth = 2,
    HealingTouch = 3,
    Swiftmend = 4,
};

struct RestoDruidHealInput
{
    float healthPct = 100.0f;
    float healerManaPct = 100.0f;
    bool inCombat = true;
    bool ownerHealerCovers = false;
    bool hasRejuv = false;
    bool hasRegrowth = false;
    bool canRejuv = false;
    bool canRegrowth = false;
    bool canHealingTouch = false;
    bool canSwiftmend = false;
    bool hasNaturesSwiftnessAura = false;
    bool isTank = false;
    float rejuvBelowPct = RESTO_DRUID_REJUV_BELOW_PCT;
    float regrowthBelowPct = RESTO_DRUID_REGROWTH_BELOW_PCT;
    float emergencyBelowPct = RESTO_DRUID_EMERGENCY_BELOW_PCT;
};

inline RestoDruidHealSpell SelectRestoDruidHeal(RestoDruidHealInput const& in)
{
    float const maxHp = in.ownerHealerCovers ? in.emergencyBelowPct : in.rejuvBelowPct;
    if (in.healthPct > maxHp)
        return RestoDruidHealSpell::None;
    if (in.hasNaturesSwiftnessAura && in.healthPct <= in.regrowthBelowPct && in.canHealingTouch)
        return RestoDruidHealSpell::HealingTouch;
    if (in.healthPct <= in.emergencyBelowPct)
    {
        if (in.canSwiftmend && (in.hasRejuv || in.hasRegrowth))
            return RestoDruidHealSpell::Swiftmend;
        if (in.canHealingTouch)
            return RestoDruidHealSpell::HealingTouch;
        if (in.canRegrowth)
            return RestoDruidHealSpell::Regrowth;
        if (!in.hasRejuv && in.canRejuv)
            return RestoDruidHealSpell::Rejuvenation;
        return RestoDruidHealSpell::None;
    }
    if (in.healthPct <= in.regrowthBelowPct)
    {
        if (!in.hasRegrowth && in.canRegrowth)
            return RestoDruidHealSpell::Regrowth;
        if (in.canHealingTouch)
            return RestoDruidHealSpell::HealingTouch;
        if (!in.hasRejuv && in.canRejuv)
            return RestoDruidHealSpell::Rejuvenation;
        return RestoDruidHealSpell::None;
    }
    // Above regrowthBelowPct (65..90%): HoT top-off gated on healer mana so we don't OOM or block drinking.
    if (in.healerManaPct < RESTO_DRUID_LOW_MANA_COMBAT_PCT)
        return RestoDruidHealSpell::None;
    if (!in.inCombat && in.healerManaPct < RESTO_DRUID_LOW_MANA_OOC_PCT)
        return RestoDruidHealSpell::None;
    if (!in.hasRejuv && in.canRejuv)
        return RestoDruidHealSpell::Rejuvenation;
    return RestoDruidHealSpell::None;
}

inline char const* RestoDruidHealSpellName(RestoDruidHealSpell s)
{
    switch (s)
    {
        case RestoDruidHealSpell::Rejuvenation:
            return "rejuvenation";
        case RestoDruidHealSpell::Regrowth:
            return "regrowth";
        case RestoDruidHealSpell::HealingTouch:
            return "healing touch";
        case RestoDruidHealSpell::Swiftmend:
            return "swiftmend";
        case RestoDruidHealSpell::None:
        default:
            return "";
    }
}

// Lower score = higher healing priority. Tank gets a 10-point urgency bonus so tank HoTs/heals land first.
inline float RestoDruidTargetUrgencyScore(float healthPct, bool isTank)
{
    return healthPct - (isTank ? 10.0f : 0.0f);
}

// #284 / #308 N7: Bot-only coop pre-pull member hold — non-tank, non-healer members must not engage targets
// before the lead tank has entered combat / established aggro (unless a mob is already attacking this member
// or any group member is already in combat). Zero effect on owner-led groups.
struct CoopPrePullHoldInput
{
    bool isGroupedWithOwner = false;
    bool inAuthorizedCoopGroup = false;
    bool inDungeon = false;
    bool isTank = false;
    bool isHealer = false;
    bool tankAliveSameInstance = false;
    bool tankInCombat = false;
    bool tankHasAggro = false;
    bool memberAttacked = false;
    bool groupInCombat = false;
};

inline bool ShouldCoopMemberHoldPrePull(CoopPrePullHoldInput const& in)
{
    if (in.isGroupedWithOwner || !in.inAuthorizedCoopGroup || !in.inDungeon || in.isTank || in.isHealer)
        return false;
    if (!in.tankAliveSameInstance || in.memberAttacked || in.groupInCombat)
        return false;
    return !in.tankInCombat && !in.tankHasAggro;
}

inline float GatherWaiverRange(float groupRangeYards)
{
    return std::max<float>(groupRangeYards * 1.5f, 50.0f);
}

// Single source of truth for bounded gatherer range waivers (Issue #38):
// - NEVER waives an actual healer or owner even while gathering.
// - Bounds non-healer gatherers by horizontal/3D distance, vertical deltaZ (prevents multi-level
//   dungeon stranding such as Gnomeregan ledges), and line-of-sight.
// - Note: CompanionGatherStrategy enforces a 25s per-node timeout + 8s IsGathering expiry so a
//   waiting tank can never stall indefinitely.
inline bool IsGatherRangeWaived(bool isGathering, bool isHealer, bool isOwner, float distance, float deltaZ,
                                bool inLos, float groupRangeYards)
{
    if (!isGathering || isHealer || isOwner)
        return false;
    if (!inLos || std::fabs(deltaZ) > MAX_GATHER_LEVEL_DELTA_Z)
        return false;
    return distance <= GatherWaiverRange(groupRangeYards);
}

struct RosterReadinessPolicy
{
    bool isChainPull = false;
    bool requireInRange = false;
    bool skipHealerInRange = false;   // true when soft healer tether governs healer range/LOS separately
    std::uint32_t tetherHealerGuid = 0;
    bool isCoopGroup = false;
    bool wipePausing = false;
    bool consumableBlock = false;
    bool pauseElapsed = true;
    float minMemberHealthPct = 70.0f;
    float groupRangeYards = 40.0f;
    std::uint32_t minHealerManaPct = 40;
    std::uint32_t maxEngagedForChain = 2;
    std::uint32_t engagedCount = 0;
};

struct RosterReadinessResult
{
    bool ready = false;
    std::string reason;
    std::uint32_t totalSlots = 0;
    std::uint32_t presentInInstance = 0;
    std::uint32_t absentGuid = 0;
    std::uint32_t selectedHealerGuid = 0;
    std::uint32_t healerManaPct = 100;
    bool hasAnyHealerSlot = false;
};

// Selects the best actual healer from the roster: alive + same instance + nearest (lowest GUID tie-break).
// Returns index into `roster`, or -1 if no alive same-instance healer exists.
inline int SelectNearestAliveHealerIndex(std::vector<RosterMember> const& roster)
{
    int bestIdx = -1;
    float bestDist = std::numeric_limits<float>::max();
    std::uint32_t bestGuid = std::numeric_limits<std::uint32_t>::max();
    for (std::size_t i = 0; i < roster.size(); ++i)
    {
        RosterMember const& m = roster[i];
        if (!m.isHealer || !m.inSameInstance || !m.alive || m.transferring)
            continue;
        if (bestIdx < 0 || m.distance < bestDist - 0.01f ||
            (m.distance <= bestDist + 0.01f && m.lowGuid < bestGuid))
        {
            bestIdx = static_cast<int>(i);
            bestDist = m.distance;
            bestGuid = m.lowGuid;
        }
    }
    return bestIdx;
}

// Unified native readiness policy for BOTH initial pulls and chain pulls (Issue #39).
// Validates every actual slot in `roster` (distinguishing an intentionally short party where all
// slots are present from a party with a disconnected, transferring, or wrong-instance member).
inline RosterReadinessResult EvaluateRosterReadiness(std::vector<RosterMember> const& roster,
                                                     RosterReadinessPolicy const& pol)
{
    RosterReadinessResult out;
    out.totalSlots = static_cast<std::uint32_t>(roster.size());
    if (roster.empty())
    {
        out.reason = "empty_roster";
        return out;
    }
    if (pol.wipePausing)
    {
        out.reason = "wipe_pause";
        return out;
    }

    int const bestHealerIdx = SelectNearestAliveHealerIndex(roster);
    if (bestHealerIdx >= 0)
    {
        out.selectedHealerGuid = roster[static_cast<std::size_t>(bestHealerIdx)].lowGuid;
        out.healerManaPct = roster[static_cast<std::size_t>(bestHealerIdx)].manaPct;
    }

    std::string firstFailure;
    std::uint32_t firstAbsentGuid = 0;
    bool sawOwnerInInstance = false;
    bool ownerAfk = false;
    bool ownerDrinking = false;
    bool ownerLowMana = false;
    bool anyHealerDrinking = false;
    bool anyHealerLowMana = false;

    for (std::size_t i = 0; i < roster.size(); ++i)
    {
        RosterMember const& m = roster[i];
        if (m.isHealer)
            out.hasAnyHealerSlot = true;

        if (!m.inSameInstance)
        {
            if (firstFailure.empty())
            {
                if (!m.connected)
                    firstFailure = m.isHealer ? "healer_disconnected" : "member_disconnected";
                else
                    firstFailure = m.isHealer ? "healer_wrong_instance" : "member_wrong_instance";
                firstAbsentGuid = m.lowGuid;
            }
            continue;
        }
        ++out.presentInInstance;

        if (m.transferring)
        {
            if (firstFailure.empty())
            {
                firstFailure = "member_transferring";
                firstAbsentGuid = m.lowGuid;
            }
            continue;
        }

        if (!m.alive)
        {
            if (firstFailure.empty())
                firstFailure = m.isHealer ? "healer_dead" : "member_dead";
            continue;
        }

        // #355 C: the party holds (no new pulls) while a bot-only member walks back alone. Coop only.
        if (!m.isSelf && CompanionCoopReturn::ReturnHoldActive(pol.isCoopGroup, m.isReturning, m.distance))
        {
            if (firstFailure.empty())
                firstFailure = "member_returning";
        }

        if (!pol.isChainPull && m.inCombat)
        {
            if (firstFailure.empty())
                firstFailure = "member_in_combat";
        }

        if (m.healthPct < pol.minMemberHealthPct)
        {
            if (firstFailure.empty())
                firstFailure = "member_low_health";
        }

        bool const isTetherHealer =
            pol.tetherHealerGuid != 0 ? (m.lowGuid == pol.tetherHealerGuid)
                                      : (bestHealerIdx >= 0 && static_cast<int>(i) == bestHealerIdx);
        bool const gatherRangeWaived = IsGatherRangeWaived(
            m.isGathering, m.isHealer, m.isOwner, m.distance, m.deltaZ, m.inLos, pol.groupRangeYards);
        // Never allow skipHealerInRange to bypass a gathering healer who wandered past groupRange.
        bool const skipForTether = pol.skipHealerInRange && isTetherHealer && !m.isGathering;
        if (pol.requireInRange && !m.isSelf && !gatherRangeWaived && !skipForTether &&
            m.distance > pol.groupRangeYards)
        {
            if (firstFailure.empty())
                firstFailure = m.isGathering ? "gatherer_stranded" : "member_out_of_range";
        }

        if (m.isHealer)
        {
            if (m.isDrinking)
                anyHealerDrinking = true;
            if (m.maxMana > 0 && m.manaPct < pol.minHealerManaPct)
                anyHealerLowMana = true;
        }

        if (m.isOwner && !pol.isCoopGroup)
        {
            sawOwnerInInstance = true;
            if (m.isAfk)
                ownerAfk = true;
            if (m.isDrinking)
                ownerDrinking = true;
            if (m.maxMana > 0 && m.manaPct < pol.minHealerManaPct)
                ownerLowMana = true;
        }
    }

    if (!firstFailure.empty())
    {
        out.reason = firstFailure;
        out.absentGuid = firstAbsentGuid;
        return out;
    }

    if (out.presentInInstance < out.totalSlots)
    {
        out.reason = "member_absent";
        return out;
    }

    if (!pol.isCoopGroup && !sawOwnerInInstance)
    {
        out.reason = "owner_absent";
        return out;
    }

    if (!pol.isCoopGroup && ownerAfk)
    {
        out.reason = "owner_afk";
        return out;
    }

    if (!pol.isChainPull && !pol.isCoopGroup && ownerDrinking)
    {
        out.reason = "owner_drinking";
        return out;
    }

    if (!pol.isCoopGroup && ownerLowMana)
    {
        out.reason = "owner_low_mana";
        return out;
    }

    if (!pol.isChainPull && pol.consumableBlock)
    {
        out.reason = "consumable_block";
        return out;
    }

    // Healer readiness: coop groups require a healer; any party with healer slot(s) checks all healers.
    if (pol.isCoopGroup && !out.hasAnyHealerSlot)
    {
        out.reason = "healer_unavailable";
        return out;
    }
    if (out.hasAnyHealerSlot)
    {
        if (bestHealerIdx < 0)
        {
            out.reason = "healer_unavailable";
            return out;
        }
        if (anyHealerDrinking && !pol.isChainPull)
        {
            out.reason = "healer_drinking";
            return out;
        }
        if (anyHealerLowMana)
        {
            out.reason = "healer_low_mana";
            return out;
        }
    }

    if (pol.isChainPull)
    {
        if (pol.engagedCount > pol.maxEngagedForChain)
        {
            out.reason = "too_many_engaged";
            return out;
        }
    }
    else
    {
        if (!pol.pauseElapsed)
        {
            out.reason = "post_combat_pause";
            return out;
        }
    }

    out.ready = true;
    return out;
}

// ---------------------------------------------------------------------------
// Bounded Healer Tether Recovery & Stall Watchdog (Issue #35 + consolidated #77)
// ---------------------------------------------------------------------------
inline constexpr std::uint32_t DEFAULT_TETHER_REGROUP_EXTRA_MS = 10000;  // regroup 10s after announce
inline constexpr std::uint32_t DEFAULT_TETHER_WATCHDOG_MS = 45000;       // 45s stall watchdog

enum class TetherAction : std::uint8_t
{
    Proceed = 0,
    Wait = 1,
    AnnounceAndWait = 2,
    RegroupToHealer = 3,
    StallWatchdog = 4,
};

struct TetherInput
{
    bool hasAnyHealerSlot = false;
    bool healerAliveInInstance = false;
    bool healerInRangeAndLos = false;
    bool healerSafeForOwnerOverride = false;  // false when healer dead/absent or 0%-mana drinking
    bool ownerOverrideActive = false;         // owner-led pull command override (within 15s)
    bool engagedSkull = false;                // already-engaged skull always bypasses new-pull tether
    std::uint32_t waitedMs = 0;
    std::uint32_t waitAnnounceMs = 5000;
    std::uint32_t regroupAfterMs = 15000;
    std::uint32_t stallWatchdogMs = DEFAULT_TETHER_WATCHDOG_MS;
    bool alreadyAnnounced = false;
    bool watchdogLogged = false;
};

struct TetherDecision
{
    TetherAction action = TetherAction::Wait;
    bool allowPull = false;
    bool shouldAnnounce = false;
    bool shouldLogWatchdog = false;
    bool shouldRegroup = false;
    std::string reason;
};

inline TetherDecision EvaluateHealerTether(TetherInput const& in)
{
    TetherDecision dec;
    if (in.engagedSkull)
    {
        dec.action = TetherAction::Proceed;
        dec.allowPull = true;
        dec.reason = "engaged_skull";
        return dec;
    }
    if (!in.hasAnyHealerSlot)
    {
        // Intentional no-healer short run: do not stall waiting for a nonexistent healer.
        dec.action = TetherAction::Proceed;
        dec.allowPull = true;
        dec.reason = "no_healer_slot";
        return dec;
    }
    if (!in.healerAliveInInstance)
    {
        // Hard safety constraint: owner pull override NEVER bypasses a dead or absent healer.
        if (in.waitedMs >= in.stallWatchdogMs)
        {
            dec.action = TetherAction::StallWatchdog;
            dec.shouldAnnounce = !in.alreadyAnnounced;
            dec.shouldLogWatchdog = !in.watchdogLogged;
            dec.reason = "healer_dead_or_absent_watchdog";
            return dec;
        }
        if (in.waitedMs >= in.waitAnnounceMs && !in.alreadyAnnounced)
        {
            dec.action = TetherAction::AnnounceAndWait;
            dec.shouldAnnounce = true;
            dec.reason = "healer_dead_or_absent";
            return dec;
        }
        dec.action = TetherAction::Wait;
        dec.reason = "healer_dead_or_absent";
        return dec;
    }
    if (in.healerInRangeAndLos)
    {
        dec.action = TetherAction::Proceed;
        dec.allowPull = true;
        dec.reason = "healer_ready";
        return dec;
    }
    if (in.ownerOverrideActive && in.healerSafeForOwnerOverride)
    {
        dec.action = TetherAction::Proceed;
        dec.allowPull = true;
        dec.reason = "owner_override";
        return dec;
    }
    if (in.waitedMs >= in.stallWatchdogMs)
    {
        dec.action = TetherAction::StallWatchdog;
        dec.shouldAnnounce = !in.alreadyAnnounced;
        dec.shouldLogWatchdog = !in.watchdogLogged;
        dec.shouldRegroup = true;
        dec.reason = "tether_stall_watchdog";
        return dec;
    }
    if (in.waitedMs >= in.regroupAfterMs)
    {
        dec.action = TetherAction::RegroupToHealer;
        dec.shouldAnnounce = !in.alreadyAnnounced;
        dec.shouldRegroup = true;
        dec.reason = "tether_regroup";
        return dec;
    }
    if (in.waitedMs >= in.waitAnnounceMs && !in.alreadyAnnounced)
    {
        dec.action = TetherAction::AnnounceAndWait;
        dec.shouldAnnounce = true;
        dec.reason = "tether_announce";
        return dec;
    }
    dec.action = TetherAction::Wait;
    dec.reason = "tether_wait";
    return dec;
}

// ---------------------------------------------------------------------------
// Bounded dungeon gathering-node detour pull policy (Issue #38)
// ---------------------------------------------------------------------------

struct GatherDetourInput
{
    bool guardPullable = false;
    bool guardBlocked = false;
    bool skipUnmarked = false;            // owner-led boss/high-level mob guard
    bool guardInLos = false;              // must be in line of sight (on-route)
    bool guardInArc = false;              // must be in front of tank (prevents backtracking into cleared areas)
    bool hasValidPath = false;            // strict navmesh path (no NOPATH/SHORTCUT/INCOMPLETE/NOT_USING_PATH)
    float guardDeltaZ = 0.0f;             // vertical separation from tank (rejects other dungeon floors/ledges)
    float guardDirectDist = 0.0f;
    float guardPathDist = 0.0f;
    float maxDetourPathYards = 35.0f;     // tight on-route detour cap (not SkullRange!)
    bool hasNormalPull = false;
    float normalPullDist = 0.0f;
    float normalAdvantageMarginYards = 10.0f; // prefer closer normal progression pull over side-branch node guard
    bool ownerLed = false;
    bool ownerNearGuard = false;          // fail-closed: caller sets true when !ownerLed or owner within groupRange
    bool healerReadyForDetour = false;    // fail-closed: caller sets true when no healer slot or healer alive/ready/not gathering
};

struct GatherDetourDecision
{
    bool allowGuardPull = false;
    char const* reason = "none";
};

inline GatherDetourDecision EvaluateGatherDetourPull(GatherDetourInput const& in)
{
    GatherDetourDecision out;
    if (!in.guardPullable || in.guardBlocked)
    {
        out.reason = "guard_not_pullable";
        return out;
    }
    if (in.skipUnmarked)
    {
        out.reason = "skip_unmarked";
        return out;
    }
    if (!in.healerReadyForDetour)
    {
        out.reason = "healer_not_ready";
        return out;
    }
    if (in.ownerLed && !in.ownerNearGuard)
    {
        out.reason = "owner_off_route";
        return out;
    }
    if (!in.guardInLos)
    {
        out.reason = "no_los";
        return out;
    }
    if (!in.guardInArc)
    {
        out.reason = "behind_route";
        return out;
    }
    if (std::fabs(in.guardDeltaZ) > MAX_GATHER_LEVEL_DELTA_Z)
    {
        out.reason = "different_level";
        return out;
    }
    if (!in.hasValidPath)
    {
        out.reason = "no_path";
        return out;
    }
    if (in.guardPathDist > in.maxDetourPathYards || in.guardDirectDist > in.maxDetourPathYards)
    {
        out.reason = "off_route_too_far";
        return out;
    }
    // Intentionally compare normal direct distance against guard path distance (favors on-route progression).
    if (in.hasNormalPull && (in.normalPullDist + in.normalAdvantageMarginYards) < in.guardPathDist)
    {
        out.reason = "closer_progression_target";
        return out;
    }
    out.allowGuardPull = true;
    out.reason = "on_route_node_guard";
    return out;
}

// Live Deadmines Opp #6 deadlock fix (#17): when the tank is walking forward to a far pull target
// after a wipe/resurrection and a living non-healer, non-owner party member is ALREADY strictly closer
// to that target than the tank is (e.g. tank at entrance, DPS ahead past Rhahk'Zor), that member is
// AHEAD of the tank, not behind. Holding at the entrance waiting for them to "catch up" deadlocks
// forever; advancing toward the target reunites the party cleanly.
inline bool IsMemberAheadTowardTarget(bool isHealer, bool isOwner, bool memberAlive,
                                      float memberDistToTarget, float tankDistToTarget,
                                      float marginYards = 10.0f)
{
    if (isHealer || isOwner || !memberAlive)
        return false;
    if (!(memberDistToTarget >= 0.0f) || !(tankDistToTarget >= 0.0f))
        return false;
    return (memberDistToTarget + marginYards) < tankDistToTarget;
}

// Multi-level dungeon far-pull sort score (#17): penalizes vertical separation (|dz|) so mobs on
// the same floor/ledge as the tank are path-checked before mobs directly below a cliff or on
// another floor (e.g., Ragefire Chasm upper ledge z=-39 directly above lower cavern z=-54).
inline float FarPullSortScore(float dist3d, float absDz)
{
    if (!(dist3d >= 0.0f))
        return 1e9f;
    float const dz = (absDz >= 0.0f) ? absDz : 0.0f;
    return dist3d + 4.0f * dz;
}

// #335: Tracks strategy mutations made while default Paladin group blessings are active so that:
//  - random Paladin bots only remove "companion class nc" on exit if we added it, and
//  - both random and companion Paladin bots disable stock blessing strategies while active
//    and restore *exactly* the stock strategies that were turned off when leaving.
struct PaladinBlessingOverlayState
{
    bool active = false;
    bool addedCompanionNc = false;
    std::vector<std::string> disabledStock;
};

struct PaladinBlessingOverlayDiff
{
    std::vector<std::string> add;
    std::vector<std::string> remove;
};

template <typename HasStrategyFn>
inline PaladinBlessingOverlayDiff StepPaladinBlessingOverlay(PaladinBlessingOverlayState& state,
                                                             bool wantActive,
                                                             bool manageCompanionNc,
                                                             HasStrategyFn&& hasStrategy)
{
    static constexpr char const* kStockBlessingStrategies[] = {
        "bmight", "bwisdom", "bkings", "bsanc", "bdps", "bstats", "bhealth", "bmana",
    };

    PaladinBlessingOverlayDiff diff;
    if (wantActive)
    {
        if (!state.active)
        {
            state.active = true;
            state.addedCompanionNc = false;
            state.disabledStock.clear();
            if (manageCompanionNc && !hasStrategy("companion class nc"))
            {
                diff.add.emplace_back("companion class nc");
                state.addedCompanionNc = true;
            }
        }
        for (char const* stock : kStockBlessingStrategies)
        {
            if (hasStrategy(stock))
            {
                diff.remove.emplace_back(stock);
                bool alreadySaved = false;
                for (std::string const& saved : state.disabledStock)
                {
                    if (saved == stock)
                    {
                        alreadySaved = true;
                        break;
                    }
                }
                if (!alreadySaved)
                    state.disabledStock.emplace_back(stock);
            }
        }
        return diff;
    }

    if (state.active)
    {
        if (state.addedCompanionNc && hasStrategy("companion class nc"))
            diff.remove.emplace_back("companion class nc");
        for (std::string const& saved : state.disabledStock)
        {
            if (!hasStrategy(saved.c_str()))
                diff.add.push_back(saved);
        }
        state.active = false;
        state.addedCompanionNc = false;
        state.disabledStock.clear();
        return diff;
    }

    return diff;
}

// #336 N10: Bot-only coop Resto Shaman heal priority & Tremor Totem decisions.
// Stock RestoShamanStrategy places critical heal at 24.0f and low heal at 18.0f, below flee (ACTION_MOVE+9 = 39.0f)
// and stoneclaw totem (40.0f). In bot-only coop groups, raise critical/low heal above flee & non-emergency totems
// (keeping stock trigger thresholds and leaving cleanse spirit at 52.0f). Owner-led groups keep exact stock order.
inline constexpr float SHAMAN_STOCK_CRITICAL_HEAL_PRIO = 24.0f;
inline constexpr float SHAMAN_STOCK_LOW_HEAL_PRIO = 18.0f;
inline constexpr float SHAMAN_COOP_CRITICAL_HEAL_PRIO = 42.0f;
inline constexpr float SHAMAN_COOP_LOW_HEAL_PRIO = 41.0f;
inline constexpr float SHAMAN_STOCK_FLEE_PRIO = 39.0f;
inline constexpr float SHAMAN_STOCK_STONECLAW_PRIO = 40.0f;

struct CoopShamanHealPriorityDecision
{
    bool overrideActive = false;
    float criticalHealPrio = SHAMAN_STOCK_CRITICAL_HEAL_PRIO;
    float lowHealPrio = SHAMAN_STOCK_LOW_HEAL_PRIO;
};

inline CoopShamanHealPriorityDecision EvaluateCoopShamanHealPriority(
    bool isGroupedWithOwner,
    bool inAuthorizedCoopGroup,
    bool isRestoShaman,
    bool partyCritical,
    bool partyLow)
{
    CoopShamanHealPriorityDecision out;
    if (isGroupedWithOwner || !inAuthorizedCoopGroup || !isRestoShaman)
        return out;
    if (!partyCritical && !partyLow)
        return out;
    out.overrideActive = true;
    out.criticalHealPrio = SHAMAN_COOP_CRITICAL_HEAL_PRIO;
    out.lowHealPrio = SHAMAN_COOP_LOW_HEAL_PRIO;
    return out;
}

inline bool ShouldCastCoopTremorTotem(
    bool isGroupedWithOwner,
    bool inAuthorizedCoopGroup,
    bool inCombat,
    bool knowsTremor,
    bool hasTremorUp,
    bool spellReady,
    bool anyPartyMemberFeared)
{
    if (isGroupedWithOwner || !inAuthorizedCoopGroup)
        return false;
    return inCombat && knowsTremor && !hasTremorUp && spellReady && anyPartyMemberFeared;
}

// #360: Bot-only coop Resto Shaman non-emergency totem mana/heal gate.
// Stock TotemsShamanStrategy runs searing/stoneskin totems at priority 55.0f with no mana floor,
// preempting coop heals (42/41) and burning 27-39 mana even when OOM (<100 mana).
// Returning true suppresses non-emergency totems (multiplier 0.0f) in bot-only coop groups whenever
// manaPct < SHAMAN_COOP_TOTEM_MIN_MANA_PCT or a party member needs a heal. Owner-led groups: always false.
inline constexpr float SHAMAN_COOP_TOTEM_MIN_MANA_PCT = 40.0f;

inline bool ShouldSuppressCoopShamanTotem(
    bool isGroupedWithOwner,
    bool inAuthorizedCoopGroup,
    bool isRestoShaman,
    float healerManaPct,
    bool partyNeedsHeal)
{
    if (isGroupedWithOwner || !inAuthorizedCoopGroup || !isRestoShaman)
        return false;
    if (partyNeedsHeal)
        return true;
    return !(healerManaPct >= SHAMAN_COOP_TOTEM_MIN_MANA_PCT);
}

// #367 D: Enhanced tank pull (FarPullSortScore + PackOnPath, pre-pull Shout, ranged opener)
// for Warriors in bot-only coop groups even when TankPull.WarriorEnhanced = 0.
// Owner-led groups keep the exact legacy behavior (returns warriorEnhancedConfig).
inline bool ShouldUseEnhancedTankPull(
    bool isWarrior,
    bool warriorEnhancedConfig,
    bool isGroupedWithOwner,
    bool inAuthorizedCoopGroup)
{
    if (!isWarrior)
        return true;
    if (!isGroupedWithOwner && inAuthorizedCoopGroup)
        return true;
    return warriorEnhancedConfig;
}

// #360: In bot-only coop, a companion Druid whose accepted role in the opportunity is "tank"
// gets +bear,-cat (even after learning Cat Form at level 20 without Rank 3 Thick Hide), and
// restores its earlier strategy set when the coop party ends. Owner-led groups: never ApplyBearTank.
enum class CoopDruidTankStrategyAction : std::uint8_t
{
    None = 0,
    ApplyBearTank = 1,
    RestorePrevious = 2,
};

inline CoopDruidTankStrategyAction DecideCoopDruidTankStrategy(
    bool isDruid,
    bool isGroupedWithOwner,
    bool inAuthorizedCoopGroup,
    bool acceptedCoopTankRole,
    bool hasSavedOverlay)
{
    bool const wantBearTank =
        isDruid && !isGroupedWithOwner && inAuthorizedCoopGroup && acceptedCoopTankRole;
    if (wantBearTank)
        return CoopDruidTankStrategyAction::ApplyBearTank;
    if (hasSavedOverlay)
        return CoopDruidTankStrategyAction::RestorePrevious;
    return CoopDruidTankStrategyAction::None;
}
}  // namespace CompanionPullReadinessLogic

#endif
