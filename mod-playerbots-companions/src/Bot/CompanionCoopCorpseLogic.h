/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_COOP_CORPSE_LOGIC_H
#define PLAYERBOTS_COMPANION_COOP_CORPSE_LOGIC_H

#include <cstdint>

// Pure C++17 decision rules for cooperative LFG dungeon death recovery (Issue #17 live pilot fix).
// Prevents companion party members from:
//  1. Auto-releasing immediately while an alive party healer/member is still in the same dungeon instance.
//  2. Being permanently stranded as ghosts at the outdoor graveyard when their corpse is inside
//     an active LFG dungeon on another map (where Player::GetCorpse() returns nullptr and cross-map MoveTo fails).
namespace CompanionCoopCorpse
{
inline constexpr std::int64_t kWaitForHealerRezSec = 30;
inline constexpr std::int64_t kMaxCombatWaitForRezSec = 180;
inline constexpr std::int64_t kCorpseRunDelaySec = 20;
inline constexpr std::int64_t kTrackerStaleGapSec = 45;
inline constexpr std::uint32_t kDefaultDeathTimerMaxMs = 6u * 60u * 1000u;

// Converts AzerothCore's per-death countdown Player::GetDeathTimer() (starts at 6*MINUTE*1000 ms
// on death, resets to 0 on rez/release) into exact elapsed dead seconds when it is actively ticking
// (< max). In instanceable dungeons where m_deathTimer stays pinned at max, falls back to fallbackSec.
inline std::int64_t ElapsedDeadSecondsFromDeathTimer(std::uint32_t deathTimerMs, std::int64_t fallbackSec)
{
    if (deathTimerMs > 0 && deathTimerMs < kDefaultDeathTimerMaxMs)
        return static_cast<std::int64_t>((kDefaultDeathTimerMaxMs - deathTimerMs) / 1000u);
    return fallbackSec;
}

// Gap-aware elapsed-time tracker so a successful rez (which skips the dead-state cleanup path)
// can never leave a stale start timestamp for a future death minutes later.
struct BoundedWaitSample
{
    std::int64_t firstSeenSec = 0;
    std::int64_t lastSeenSec = 0;
};

inline std::int64_t AdvanceWaitSample(BoundedWaitSample& sample, std::int64_t nowSec)
{
    if (sample.firstSeenSec == 0 || nowSec < sample.lastSeenSec || (nowSec - sample.lastSeenSec) > kTrackerStaleGapSec)
    {
        sample.firstSeenSec = nowSec;
        sample.lastSeenSec = nowSec;
        return 0;
    }
    sample.lastSeenSec = nowSec;
    return nowSec - sample.firstSeenSec;
}

enum class ReleaseDecision : std::uint8_t
{
    NOT_APPLICABLE = 0,
    WAIT_FOR_REZ = 1,
    ALLOW_RELEASE = 2,
};

struct ReleaseInput
{
    bool isCompanion = false;
    bool inLfgGroup = false;
    bool inDungeonMap = false;
    bool isGhost = false;
    std::uint32_t aliveSameInstanceMembers = 0;   // excluding self
    std::int64_t deadSeconds = 0;                 // >= 0
    bool aliveSameInstanceInCombat = false;       // true if any alive same-instance party member is still fighting
    bool botOnlyCoopGroup = false;                // true only when NOT grouped with owner
    bool aliveRezCapableInInstance = false;       // true if an alive Priest/Paladin/Shaman/Druid is in instance
    std::int64_t postCombatSeconds = -1;          // >= 0 after combat ends while dead; -1 if combat never seen
};

inline ReleaseDecision DecideCoopDungeonRelease(ReleaseInput const& in)
{
    if (!in.isCompanion || !in.inLfgGroup || !in.inDungeonMap || in.isGhost)
        return ReleaseDecision::NOT_APPLICABLE;

    // Full wipe (no alive party members left in this dungeon instance): release right away to corpse-run back in.
    if (in.aliveSameInstanceMembers == 0)
        return ReleaseDecision::ALLOW_RELEASE;

    // Bot-only dungeon groups: do not release mid-combat while an alive rez-capable member is still fighting
    // (bounded at kMaxCombatWaitForRezSec), and restart the 30s rez window once combat ends so Resurrection can land.
    if (in.botOnlyCoopGroup && in.aliveRezCapableInInstance)
    {
        if (in.aliveSameInstanceInCombat && in.deadSeconds < kMaxCombatWaitForRezSec)
            return ReleaseDecision::WAIT_FOR_REZ;
        if (!in.aliveSameInstanceInCombat && in.postCombatSeconds >= 0 && in.postCombatSeconds < kWaitForHealerRezSec)
            return ReleaseDecision::WAIT_FOR_REZ;
    }

    // Give alive party healer/members a bounded window to cast resurrection before releasing.
    if (in.deadSeconds < kWaitForHealerRezSec)
        return ReleaseDecision::WAIT_FOR_REZ;

    return ReleaseDecision::ALLOW_RELEASE;
}

enum class GhostReturnDecision : std::uint8_t
{
    NOT_APPLICABLE = 0,
    WAIT_CORPSE_RUN = 1,
    REVIVE_AND_TELEPORT_LFG = 2,
};

struct GhostReturnInput
{
    bool isCompanion = false;
    bool inLfgGroup = false;
    bool isGhost = false;
    bool hasCorpse = false;
    bool corpseInDungeon = false;
    bool lfgDungeonFinished = false;
    std::uint32_t botMapId = 0;
    std::uint32_t corpseMapId = 0;
    std::uint32_t lfgDungeonMapId = 0;   // active LFG group's dungeon map id (must be non-zero to teleport)
    std::int64_t ghostSeconds = 0;       // elapsed seconds waiting as ghost outside the dungeon
};

inline GhostReturnDecision DecideCoopLfgGhostReturn(GhostReturnInput const& in)
{
    if (!in.isCompanion || !in.inLfgGroup || !in.isGhost)
        return GhostReturnDecision::NOT_APPLICABLE;

    // Never revive/teleport into an unknown or already-completed LFG dungeon.
    if (in.lfgDungeonMapId == 0 || in.lfgDungeonFinished)
        return GhostReturnDecision::NOT_APPLICABLE;

    // Only applies when the ghost is currently outside the active LFG dungeon map.
    if (in.botMapId == in.lfgDungeonMapId)
        return GhostReturnDecision::NOT_APPLICABLE;

    // Cross-map dungeon corpse (e.g. Westfall GY map 0 while corpse is in Deadmines map 36).
    bool const crossMapDungeonCorpse =
        in.hasCorpse && in.corpseInDungeon && in.corpseMapId == in.lfgDungeonMapId;

    // Defense-in-depth: ghost outside active LFG dungeon whose corpse already expired/despawned.
    bool const strandedNoCorpse = !in.hasCorpse;

    if (!crossMapDungeonCorpse && !strandedNoCorpse)
        return GhostReturnDecision::NOT_APPLICABLE;

    if (in.ghostSeconds < kCorpseRunDelaySec)
        return GhostReturnDecision::WAIT_CORPSE_RUN;

    return GhostReturnDecision::REVIVE_AND_TELEPORT_LFG;
}

enum class OrphanedGhostDecision : std::uint8_t
{
    NOT_APPLICABLE = 0,
    WAIT_GRACE = 1,
    REVIVE_IN_PLACE = 2,
};

struct OrphanedGhostInput
{
    bool isCompanion = false;
    bool isGhost = false;
    bool hasCorpse = false;
    bool inAnyGroup = false;           // true if still in a player/LFG group (normal group/LFG recovery handles it)
    std::uint32_t botMapId = 0;
    std::uint32_t corpseMapId = 0;
    std::int64_t ghostSeconds = 0;
};

// Recovers an ungrouped companion ghost whose corpse is stranded on another map (e.g. a disbanded or
// reset dungeon instance) where Player::GetCorpse() returns nullptr forever.
inline OrphanedGhostDecision DecideOrphanedCrossMapGhostRecovery(OrphanedGhostInput const& in)
{
    if (!in.isCompanion || !in.isGhost || !in.hasCorpse || in.inAnyGroup)
        return OrphanedGhostDecision::NOT_APPLICABLE;
    if (in.botMapId == in.corpseMapId)
        return OrphanedGhostDecision::NOT_APPLICABLE;
    if (in.ghostSeconds < kCorpseRunDelaySec)
        return OrphanedGhostDecision::WAIT_GRACE;
    return OrphanedGhostDecision::REVIVE_IN_PLACE;
}

// #355 Phase 2a: logging rules only (no behaviour change).
// One line per decision CHANGE for a dead bot (the first decision counts as a change), not per tick.
inline bool ReleaseDecisionChanged(ReleaseDecision prev, ReleaseDecision cur)
{
    return cur != ReleaseDecision::NOT_APPLICABLE && prev != cur;
}

// One rez-attempt log line per (healer, dead member) every kRezLogIntervalMs. lastLogMs == 0 means never logged.
inline constexpr std::uint32_t kRezLogIntervalMs = 5000u;
inline bool RezLogDue(std::uint32_t lastLogMs, std::uint32_t nowMs)
{
    return lastLogMs == 0u || (nowMs - lastLogMs) >= kRezLogIntervalMs;
}

// Why a rez-capable healer did not (or could) rez a dead party member right now. Checked in this order, so
// reason=no_strategy wins when the non-combat engine is not active (the rez only lives in that engine).
enum class RezAttemptReason : std::uint8_t
{
    NONE = 0,
    NO_STRATEGY = 1,
    COMBAT = 2,
    DRINKING = 3,
    MOVING = 4,
    RANGE = 5,
    LOS = 6,
    COOLDOWN = 7,
};

struct RezAttemptInput
{
    bool healerHasNonCombatStrategy = false;
    bool healerInCombat = false;
    bool healerDrinking = false;
    bool healerMoving = false;
    bool targetInRange = false;        // within 30 yd of the dead member
    bool targetInLineOfSight = false;
    bool rezOnCooldown = false;
};

inline RezAttemptReason DecideRezAttemptReason(RezAttemptInput const& in)
{
    if (!in.healerHasNonCombatStrategy)
        return RezAttemptReason::NO_STRATEGY;
    if (in.healerInCombat)
        return RezAttemptReason::COMBAT;
    if (in.healerDrinking)
        return RezAttemptReason::DRINKING;
    if (in.healerMoving)
        return RezAttemptReason::MOVING;
    if (!in.targetInRange)
        return RezAttemptReason::RANGE;
    if (!in.targetInLineOfSight)
        return RezAttemptReason::LOS;
    if (in.rezOnCooldown)
        return RezAttemptReason::COOLDOWN;
    return RezAttemptReason::NONE;
}

inline char const* RezAttemptReasonName(RezAttemptReason r)
{
    switch (r)
    {
        case RezAttemptReason::NO_STRATEGY: return "no_strategy";
        case RezAttemptReason::COMBAT: return "combat";
        case RezAttemptReason::DRINKING: return "drinking";
        case RezAttemptReason::MOVING: return "moving";
        case RezAttemptReason::RANGE: return "range";
        case RezAttemptReason::LOS: return "los";
        case RezAttemptReason::COOLDOWN: return "cooldown";
        default: return "none";
    }
}

// #355: Bot-only coop healer walks into line of sight and rez range (<= 25 yd, margin inside 30 yd)
// for a dead party member in the same dungeon instance once the group is out of combat.
// Zero effect on owner-led groups.
inline constexpr float kCoopRezApproachRangeYd = 25.0f;
inline constexpr float kCoopRezApproachMaxDistYd = 120.0f;

struct CoopRezApproachInput
{
    bool groupedWithOwner = false;
    bool inAuthorizedCoopGroup = false;
    bool inDungeon = false;
    bool healerAlive = false;
    bool healerInCombat = false;
    bool healerDrinking = false;
    bool hasRezSpell = false;
    bool rezOnCooldown = false;
    bool groupInCombat = false;
    bool targetDeadCorpseSameInstance = false;
    float distToTargetYd = 999.0f;
    bool targetInLineOfSight = false;
};

inline bool ShouldWalkToCoopRezTarget(CoopRezApproachInput const& in)
{
    if (in.groupedWithOwner || !in.inAuthorizedCoopGroup || !in.inDungeon)
        return false;
    if (!in.healerAlive || in.healerInCombat || in.healerDrinking || !in.hasRezSpell || in.rezOnCooldown)
        return false;
    if (in.groupInCombat || !in.targetDeadCorpseSameInstance)
        return false;
    if (in.distToTargetYd > kCoopRezApproachMaxDistYd)
        return false;
    if (in.distToTargetYd <= kCoopRezApproachRangeYd && in.targetInLineOfSight)
        return false;
    return true;
}

}   // namespace CompanionCoopCorpse

#endif
