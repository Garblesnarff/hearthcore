/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_QUEST_CLEANUP_LOGIC_H
#define PLAYERBOTS_COMPANION_QUEST_CLEANUP_LOGIC_H

#include <cstdint>
#include <string>

// Pure C++17 quest-trip cleanup & neutral lease-outcome preservation rules (Issue #28).
// Zero AzerothCore dependencies so CompanionQuest.cpp, CompanionQuestStrategy.cpp, and standalone
// native unit tests execute the exact same cleanup accounting rules.
namespace CompanionQuestCleanupLogic
{
enum class TripOutcome : std::uint8_t
{
    Success = 0,
    Failure = 1,
    Neutral = 2,
};

struct LeaseLostInput
{
    std::uint64_t tripGeneration = 0;
    std::string tripOwner;
    std::uint64_t lastEndGeneration = 0;
    std::string lastEndOwner;
    std::string lastEndReason;
    TripOutcome lastEndOutcome = TripOutcome::Neutral;
};

struct ResolvedLeaseLoss
{
    TripOutcome outcome = TripOutcome::Neutral;
    std::string reason = "lease-ended-neutral";
};

struct TripCleanupDecision
{
    TripOutcome outcome = TripOutcome::Neutral;
    std::string reason;
    bool countsAsWorkFailure = false;
    bool setsTransportSkipCooldown = false;
    bool resetsTurnInAge = false;
    bool resetsCrossMapStay = false;
};

inline bool IsTransportOnlyReason(std::string const& reason)
{
    return reason.rfind("fail:no-transport", 0) == 0 || reason.rfind("fail:no-flight-master", 0) == 0 ||
           reason.rfind("fail:taxi", 0) == 0;
}

inline bool IsNeutralLeaseReason(std::string const& reason)
{
    if (reason.empty())
        return false;
    if (reason == "logout" || reason == "need-gone" || reason == "safe-recall" || reason == "lease-ended-neutral")
        return true;
    if (reason.rfind("interrupt:", 0) == 0 || reason.rfind("replaced:", 0) == 0)
        return true;
    return false;
}

// Recovers the exact outcome & reason for a lost quest trip lease using generation matching.
// When the recorded end reason is missing or superseded by a newer lease, fails safe as Neutral
// so neutral interruptions (owner invite, repair, logout, replacement) never count as quest failure.
inline ResolvedLeaseLoss ResolveLeaseLostOutcome(LeaseLostInput const& in)
{
    if (in.tripGeneration > 0 && in.lastEndGeneration == in.tripGeneration)
    {
        std::string r = in.lastEndReason.empty() ? "lease-ended" : in.lastEndReason;
        TripOutcome o = IsNeutralLeaseReason(r) ? TripOutcome::Neutral : in.lastEndOutcome;
        return ResolvedLeaseLoss{o, std::move(r)};
    }
    if (in.tripGeneration == 0 && !in.tripOwner.empty() && in.lastEndOwner == in.tripOwner &&
        !in.lastEndReason.empty())
    {
        TripOutcome o = IsNeutralLeaseReason(in.lastEndReason) ? TripOutcome::Neutral : in.lastEndOutcome;
        return ResolvedLeaseLoss{o, in.lastEndReason};
    }
    return ResolvedLeaseLoss{TripOutcome::Neutral, "lease-ended-neutral"};
}

// Computes exact side effects of ending a quest trip:
// - Neutral outcomes (owner invite, group, repair/duty replacement, logout, safe recall) NEVER
//   increment workFails, NEVER reset turn-in waiting age (completeSince), and NEVER clear cross-map stay.
// - Transport-only failures (no-transport, no-flight-master, taxi) NEVER increment workFails.
// - Only verified attempted work failures increment workFails.
inline TripCleanupDecision EvaluateTripCleanup(TripOutcome outcome, std::string const& reason, bool isWorkTrip,
                                               bool isTurnInTrip, bool zUnknown, bool isCrossMap, bool crossArrived)
{
    TripCleanupDecision dec;
    dec.reason = reason;
    dec.outcome = outcome;

    bool const isFailure = (dec.outcome == TripOutcome::Failure);
    bool const transportOnly = IsTransportOnlyReason(reason);
    dec.countsAsWorkFailure = isFailure && isWorkTrip && !zUnknown && !transportOnly;
    dec.setsTransportSkipCooldown = isFailure && isWorkTrip && transportOnly;
    dec.resetsTurnInAge = isFailure && isTurnInTrip;
    // Any non-success before cross-map arrival clears the unstarted cross-map stay target cleanly.
    dec.resetsCrossMapStay = (dec.outcome != TripOutcome::Success) && isCrossMap && !crossArrived;
    return dec;
}
}  // namespace CompanionQuestCleanupLogic

#endif
