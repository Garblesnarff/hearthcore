/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_PULL_READINESS_LOGIC_H
#define PLAYERBOTS_COMPANION_PULL_READINESS_LOGIC_H

#include <cstdint>
#include <limits>
#include <string>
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
    float healthPct = 100.0f;
    std::uint32_t maxMana = 0;
    std::uint32_t manaPct = 100;
    float distance = 0.0f;
    bool inLos = false;
};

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
        if (pol.requireInRange && !m.isSelf && !m.isGathering && !(pol.skipHealerInRange && isTetherHealer) &&
            m.distance > pol.groupRangeYards)
        {
            if (firstFailure.empty())
                firstFailure = "member_out_of_range";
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
}  // namespace CompanionPullReadinessLogic

#endif
