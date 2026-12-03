/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANIONUNSTUCKLOGIC_H
#define PLAYERBOTS_COMPANIONUNSTUCKLOGIC_H

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <unordered_map>
#include <vector>

// Pure, header-only progress-aware unstuck logic for companions (Issue #43).
//
// Design goals:
//   1. Progress-aware combat unstuck: never interrupt legitimate long fights (elite/boss/group/instance)
//      while real combat progress is occurring (a target's HP drops >= 3% below its own lowest seen HP,
//      or attacker count drops strictly below the lowest seen attacker count). Switching between two
//      unreachable targets (A->B->A->B) or evade/re-aggro bounces do NOT count as progress.
//   2. Progress-aware stationary unstuck:
//      - Hard-reset states (moved >= 12yd, map changed, dead, combat, grouped, instance, flight,
//        physical transport/teleport, LFG queue, session gap) clear the clock and escalation stage.
//      - Pause states (casting, craft/fish, errand at NPC destination, resting at inn, KeepAlive wait)
//        preserve escalation stage and pause the stuck clock, bounded by an exempt-time cap (2 * idleLimit)
//        so a stray cast never wipes Stage 1 escalation and a stuck craft/inn/cast state still recovers.
//   3. Escalation & loop prevention: Stage 1 soft-reset (clear movement/duty/lease/AI) before Stage 2
//      emergency teleport, bounded by a rolling hourly teleport cap (max 3/hr) that survives relogs.
namespace CompanionUnstuckLogic
{
static constexpr std::uint32_t DEFAULT_COMBAT_NO_PROGRESS_SEC = 180;
static constexpr std::uint32_t DEFAULT_COMBAT_UNSTUCK_COOLDOWN_SEC = 600;
static constexpr std::uint32_t DEFAULT_SOFT_RESET_GRACE_SEC = 120;
static constexpr std::uint32_t DEFAULT_TELEPORT_COOLDOWN_SEC = 600;
static constexpr std::uint32_t DEFAULT_MAX_SAMPLE_GAP_SEC = 60;
static constexpr std::uint32_t MIN_COMBAT_STUCK_LIMIT_SEC = 60;
static constexpr std::uint32_t MAX_TELEPORTS_PER_HOUR = 3;
static constexpr std::size_t MAX_TRACKED_COMBAT_TARGETS = 16;
static constexpr float MIN_HP_DROP_PCT = 3.0f;
static constexpr float ANCHOR_RADIUS_YARDS = 12.0f;
static constexpr float ANCHOR_RADIUS_SQ = ANCHOR_RADIUS_YARDS * ANCHOR_RADIUS_YARDS;

// ---------------------------------------------------------------------------
// 1. Combat-stuck progress tracking
// ---------------------------------------------------------------------------

struct CombatProgressState
{
    std::uint32_t combatSinceSec = 0;
    std::uint32_t lastSampleSec = 0;
    std::uint32_t lastProgressSec = 0;
    std::unordered_map<std::uint64_t, float> bestTargetHealthPctByGuid;
    std::uint32_t minAttackerCount = 0;
    bool hasMinAttackerCount = false;

    // Rate-limit history (preserved across logout so relogging cannot bypass cooldowns)
    std::uint32_t lastUnstuckSec = 0;
    std::vector<std::uint32_t> unstuckTimes;
};

struct CombatCheckInput
{
    std::uint32_t nowSec = 0;
    bool inCombat = false;
    bool eligible = false;           // solo, non-instance, non-BG, feature enabled
    std::uint32_t stuckLimitSec = 300;
    std::uint32_t noProgressLimitSec = DEFAULT_COMBAT_NO_PROGRESS_SEC;
    std::uint32_t cooldownSec = DEFAULT_COMBAT_UNSTUCK_COOLDOWN_SEC;
    std::uint32_t maxSampleGapSec = DEFAULT_MAX_SAMPLE_GAP_SEC;
    std::uint64_t targetGuid = 0;    // victim GUID or deterministic lowest-GUID attacker
    float targetHealthPct = 100.0f;
    std::uint32_t attackerCount = 0;
};

enum class CombatAction : std::uint8_t
{
    None = 0,
    Unstuck = 1
};

struct CombatDecision
{
    CombatAction action = CombatAction::None;
    std::uint32_t combatSec = 0;
    std::uint32_t noProgressSec = 0;
    std::uint32_t unstucksLastHour = 0;
    char const* reason = "none";
};

inline void ResetCombatActiveState(CombatProgressState& st)
{
    st.combatSinceSec = 0;
    st.lastSampleSec = 0;
    st.lastProgressSec = 0;
    st.bestTargetHealthPctByGuid.clear();
    st.minAttackerCount = 0;
    st.hasMinAttackerCount = false;
}

inline void ResetCombatClockOnLogout(CombatProgressState& st)
{
    ResetCombatActiveState(st);
}

inline CombatDecision EvaluateCombatStuck(CombatProgressState& st, CombatCheckInput const& in)
{
    CombatDecision out;

    if (!in.inCombat)
    {
        ResetCombatActiveState(st);
        out.reason = "out_of_combat";
        return out;
    }

    // Ineligible (grouped/instance/BG/disabled): reset combat & progress clocks so leaving a group
    // mid-fight starts a fresh combat observation window instead of triggering immediately.
    if (!in.eligible)
    {
        ResetCombatActiveState(st);
        out.reason = "ineligible";
        return out;
    }

    std::uint32_t const maxGap = std::max<std::uint32_t>(DEFAULT_MAX_SAMPLE_GAP_SEC, in.maxSampleGapSec);
    bool const sessionGap =
        (st.lastSampleSec != 0) && (in.nowSec < st.lastSampleSec || (in.nowSec - st.lastSampleSec) > maxGap);
    if (st.combatSinceSec == 0 || sessionGap)
    {
        st.combatSinceSec = in.nowSec;
        st.lastProgressSec = in.nowSec;
        st.bestTargetHealthPctByGuid.clear();
        if (in.targetGuid != 0)
            st.bestTargetHealthPctByGuid[in.targetGuid] = in.targetHealthPct;
        st.minAttackerCount = in.attackerCount;
        st.hasMinAttackerCount = true;
        st.lastSampleSec = in.nowSec;
        out.reason = sessionGap ? "session_gap_reset" : "combat_started";
        return out;
    }
    st.lastSampleSec = in.nowSec;

    // Detect real combat progress:
    //   a) Active target HP dropped >= MIN_HP_DROP_PCT below THAT target's own recorded lowest HP.
    //      (Switching A->B->A->B never counts as progress because each GUID remembers its own best HP.)
    //   b) Attacker count dropped strictly below the lowest attacker count seen so far in this fight.
    //      (An evading/re-aggroing mob bouncing 2->1->2->1 only counts once, not on every bounce.)
    bool madeProgress = false;
    if (in.targetGuid != 0)
    {
        auto it = st.bestTargetHealthPctByGuid.find(in.targetGuid);
        if (it == st.bestTargetHealthPctByGuid.end())
        {
            if (st.bestTargetHealthPctByGuid.size() < MAX_TRACKED_COMBAT_TARGETS)
                st.bestTargetHealthPctByGuid.emplace(in.targetGuid, in.targetHealthPct);
        }
        else if (in.targetHealthPct + MIN_HP_DROP_PCT <= it->second)
        {
            it->second = in.targetHealthPct;
            madeProgress = true;
        }
    }
    if (!st.hasMinAttackerCount)
    {
        st.minAttackerCount = in.attackerCount;
        st.hasMinAttackerCount = true;
    }
    else if (in.attackerCount < st.minAttackerCount)
    {
        st.minAttackerCount = in.attackerCount;
        madeProgress = true;
    }

    if (madeProgress)
        st.lastProgressSec = in.nowSec;

    out.combatSec = (in.nowSec >= st.combatSinceSec) ? (in.nowSec - st.combatSinceSec) : 0;
    out.noProgressSec = (in.nowSec >= st.lastProgressSec) ? (in.nowSec - st.lastProgressSec) : 0;

    std::uint32_t const stuckLimit = std::max<std::uint32_t>(MIN_COMBAT_STUCK_LIMIT_SEC, in.stuckLimitSec);
    if (out.combatSec < stuckLimit)
    {
        out.reason = "below_stuck_limit";
        return out;
    }

    std::uint32_t const noProgReq = std::min(in.noProgressLimitSec, stuckLimit);
    if (out.noProgressSec < noProgReq)
    {
        out.reason = "making_progress";
        return out;
    }

    bool const cdOk = (st.lastUnstuckSec == 0) ||
                      (in.nowSec >= st.lastUnstuckSec && (in.nowSec - st.lastUnstuckSec) >= in.cooldownSec);
    if (!cdOk)
    {
        out.reason = "cooldown";
        return out;
    }

    // Prune rolling 1-hour unstuck counter
    st.unstuckTimes.erase(
        std::remove_if(st.unstuckTimes.begin(), st.unstuckTimes.end(),
                       [&](std::uint32_t t) { return t > in.nowSec || (in.nowSec - t) > 3600; }),
        st.unstuckTimes.end());
    st.unstuckTimes.push_back(in.nowSec);
    st.lastUnstuckSec = in.nowSec;
    ResetCombatActiveState(st);

    out.action = CombatAction::Unstuck;
    out.unstucksLastHour = static_cast<std::uint32_t>(st.unstuckTimes.size());
    out.reason = "no_combat_progress";
    return out;
}

// ---------------------------------------------------------------------------
// 2. Stationary / motionless unstuck with hard-reset vs bounded-pause states
//    and 2-stage escalation (SoftReset -> EmergencyTeleport)
// ---------------------------------------------------------------------------

struct StationaryWatchState
{
    std::uint32_t mapId = 0;
    float x = 0.0f;
    float y = 0.0f;
    std::uint32_t sinceSec = 0;
    std::uint32_t lastSampleSec = 0;
    std::uint32_t softResetAtSec = 0;
    std::uint32_t exemptAccumSec = 0;
    std::uint8_t stage = 0;          // 0 = watching, 1 = soft-reset attempted (escalate to teleport next)

    // Rate-limit history (preserved across logout so relogging cannot bypass the hourly cap or cooldown)
    std::uint32_t lastTeleportSec = 0;
    std::vector<std::uint32_t> teleportTimes;
};

struct StationaryCheckInput
{
    std::uint32_t nowSec = 0;
    std::uint32_t mapId = 0;
    float x = 0.0f;
    float y = 0.0f;
    std::uint32_t idleLimitSec = 900;
    std::uint32_t softGraceSec = DEFAULT_SOFT_RESET_GRACE_SEC;
    std::uint32_t teleportCooldownSec = DEFAULT_TELEPORT_COOLDOWN_SEC;
    std::uint32_t maxSampleGapSec = DEFAULT_MAX_SAMPLE_GAP_SEC;

    // Hard-reset states (clear clock and escalation stage)
    bool alive = true;
    bool inCombat = false;
    bool inInstance = false;
    bool grouped = false;
    bool inFlight = false;
    bool onTransport = false;       // physical transport / boat / teleporting
    bool inLfgQueue = false;        // queued for dungeon finder / coop assembly

    // Pause states (preserve stage, pause clock, bounded by 2 * idleLimit exempt cap)
    bool isCasting = false;
    bool legitStationaryDuty = false; // craft, fish, errand at destination, resting at inn, KeepAlive wait
};

enum class StationaryAction : std::uint8_t
{
    None = 0,
    SoftReset = 1,
    EmergencyTeleport = 2,
    LoopGuardSoftReset = 3
};

struct StationaryDecision
{
    StationaryAction action = StationaryAction::None;
    std::uint32_t stuckForSec = 0;
    std::uint32_t teleportsLastHour = 0;
    char const* reason = "none";
};

inline void ResetStationaryClock(StationaryWatchState& w, std::uint32_t mapId, float x, float y, std::uint32_t nowSec)
{
    w.mapId = mapId;
    w.x = x;
    w.y = y;
    w.sinceSec = nowSec;
    w.lastSampleSec = nowSec;
    w.softResetAtSec = 0;
    w.exemptAccumSec = 0;
    w.stage = 0;
}

inline void ResetStationaryClockOnLogout(StationaryWatchState& w)
{
    w.sinceSec = 0;
    w.lastSampleSec = 0;
    w.softResetAtSec = 0;
    w.exemptAccumSec = 0;
    w.stage = 0;
}

inline StationaryDecision EvaluateStationaryUnstuck(StationaryWatchState& w, StationaryCheckInput const& in)
{
    StationaryDecision out;

    // 1. Hard-reset exemptions: clear clock and escalation stage completely.
    if (!in.alive || in.inCombat || in.inInstance || in.grouped || in.inFlight || in.onTransport || in.inLfgQueue)
    {
        ResetStationaryClock(w, in.mapId, in.x, in.y, in.nowSec);
        out.reason = "exempt_hard_reset";
        return out;
    }

    std::uint32_t const maxGap = std::max<std::uint32_t>(DEFAULT_MAX_SAMPLE_GAP_SEC, in.maxSampleGapSec);
    bool const sampleGap =
        (w.lastSampleSec != 0) && (in.nowSec < w.lastSampleSec || (in.nowSec - w.lastSampleSec) > maxGap);
    float const dx = in.x - w.x;
    float const dy = in.y - w.y;
    bool const moved = (w.sinceSec == 0) || (w.mapId != in.mapId) || ((dx * dx + dy * dy) >= ANCHOR_RADIUS_SQ);

    if (sampleGap || moved)
    {
        ResetStationaryClock(w, in.mapId, in.x, in.y, in.nowSec);
        out.reason = sampleGap ? "session_gap_reset" : "moved";
        return out;
    }

    std::uint32_t const sampleDelta = (in.nowSec >= w.lastSampleSec) ? (in.nowSec - w.lastSampleSec) : 0;
    w.lastSampleSec = in.nowSec;

    std::uint32_t const idleLimit = std::max<std::uint32_t>(180u, in.idleLimitSec);
    std::uint32_t const exemptCap = idleLimit * 2u;

    // 2. Pause exemptions (casting, craft/fish, errand at NPC, inn rest, KeepAlive wait):
    //    Preserve stage and shift clocks forward by sampleDelta, capped at 2 * idleLimit so a stray
    //    cast never wipes Stage 1 escalation and a permanently stuck craft/inn/cast state still recovers.
    if (in.isCasting || in.legitStationaryDuty)
    {
        if (w.exemptAccumSec < exemptCap)
        {
            std::uint32_t const credit = std::min(sampleDelta, exemptCap - w.exemptAccumSec);
            w.exemptAccumSec += credit;
            w.sinceSec += credit;
            if (w.softResetAtSec != 0)
                w.softResetAtSec += credit;
            out.reason = "exempt_paused";
            return out;
        }
        // Exempt time cap reached without moving >= ANCHOR_RADIUS_YARDS: fall through and allow recovery.
    }

    out.stuckForSec = (in.nowSec >= w.sinceSec) ? (in.nowSec - w.sinceSec) : 0;

    // Stage 0 -> Stage 1: SoftReset once idleLimit is reached.
    if (w.stage == 0)
    {
        if (out.stuckForSec < idleLimit)
        {
            out.reason = "watching";
            return out;
        }
        w.stage = 1;
        w.softResetAtSec = in.nowSec;
        out.action = StationaryAction::SoftReset;
        out.reason = "soft_reset";
        return out;
    }

    // Stage 1 -> Stage 2: EmergencyTeleport if still motionless after softGraceSec.
    std::uint32_t const sinceSoft = (in.nowSec >= w.softResetAtSec) ? (in.nowSec - w.softResetAtSec) : 0;
    if (sinceSoft < in.softGraceSec)
    {
        out.reason = "soft_reset_grace";
        return out;
    }

    // Prune rolling 1-hour teleport window and enforce loop guard.
    w.teleportTimes.erase(
        std::remove_if(w.teleportTimes.begin(), w.teleportTimes.end(),
                       [&](std::uint32_t t) { return t > in.nowSec || (in.nowSec - t) > 3600; }),
        w.teleportTimes.end());
    out.teleportsLastHour = static_cast<std::uint32_t>(w.teleportTimes.size());

    if (w.teleportTimes.size() >= MAX_TELEPORTS_PER_HOUR)
    {
        // Loop guard: refuse emergency teleport, emit a bounded soft-reset + WARN once per idleLimit.
        w.sinceSec = in.nowSec;
        w.softResetAtSec = 0;
        w.exemptAccumSec = 0;
        w.stage = 0;
        out.action = StationaryAction::LoopGuardSoftReset;
        out.reason = "teleport_loop_guard";
        return out;
    }

    std::uint32_t const cdReq = in.teleportCooldownSec;
    bool const cdOk = (w.lastTeleportSec == 0) ||
                      (in.nowSec >= w.lastTeleportSec && (in.nowSec - w.lastTeleportSec) >= cdReq);
    if (!cdOk)
    {
        out.reason = "teleport_cooldown";
        return out;
    }

    w.teleportTimes.push_back(in.nowSec);
    w.lastTeleportSec = in.nowSec;
    ResetStationaryClock(w, in.mapId, in.x, in.y, in.nowSec);

    out.action = StationaryAction::EmergencyTeleport;
    out.teleportsLastHour = static_cast<std::uint32_t>(w.teleportTimes.size());
    out.reason = "emergency_teleport";
    return out;
}
}  // namespace CompanionUnstuckLogic

#endif
