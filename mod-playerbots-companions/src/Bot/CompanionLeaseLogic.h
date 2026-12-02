/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_LEASE_LOGIC_H
#define PLAYERBOTS_COMPANION_LEASE_LOGIC_H

#include <algorithm>
#include <cstdint>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

// Lease outcome contract (issue #28) and per-character lease history lifecycle (issue #29). No AzerothCore headers.
namespace CompanionLeaseLogic
{
// ---- #28: what ended the lease decides whether a quest trip failed ------------------------------------------------
enum class EndKind : std::uint8_t
{
    Unknown,   // no record (lease disabled, or the record belongs to another lease generation)
    Success,
    Failure,
    Neutral,   // replaced, owner command, group, logout, repair, safe recall, idle recovery, need gone
};

struct EndRecord
{
    std::uint32_t generation = 0;
    EndKind kind = EndKind::Unknown;
    std::string reason;
};

// A trip that could not travel (no transport, no flight master, taxi error) did not fail its quest work.
inline bool IsTransportOnly(std::string const& reason)
{
    return reason == "fail:no-transport" || reason == "fail:taxi" || reason == "fail:no-flight-master";
}

// Lease end reasons that are an attempt that did not work out (a stall, a timeout, a danger escape).
inline bool IsWorkFailureReason(std::string const& reason)
{
    return reason == "stall" || reason == "timeout" || reason == "pause-cap" || reason == "danger" ||
           reason == "corpse-camp-escape";
}

// Does this trip end count toward the "failed work trips" abandonment? Only a verified attempted-work failure does.
//   result      the reason the quest code gives EndTrip ("lease-ended", "fail:unreachable", ...)
//   success     the quest code's own success flag
//   lease       the end record of the lease generation the trip started with (Unknown when not available)
inline bool CountsAsWorkFailure(std::string const& result, bool success, EndRecord const& lease)
{
    if (success || IsTransportOnly(result))
        return false;
    if (result == "lease-ended")
    {
        // The lease went away under the trip: only a stall, timeout or danger escape is a work failure. Anything
        // else (replaced, owner invite, repair, recall, logout) and an unknown cause is neutral.
        return lease.kind == EndKind::Failure && IsWorkFailureReason(lease.reason);
    }
    if (lease.kind == EndKind::Neutral)
        return false;
    return true;
}

// Cleanup of a finished trip may end the lease only while it is still the SAME lease: a replacement lease that happens
// to use the same owner string ("quest:123") must survive a stale cleanup. generation 0 = unknown (lease disabled).
inline bool MayEndLease(std::uint32_t tripGeneration, std::uint32_t currentGeneration)
{
    return tripGeneration == 0 || currentGeneration == 0 || tripGeneration == currentGeneration;
}

// ---- #29: events keyed by area and time (danger fights, deaths) ----------------------------------------------------
// Survives a lease change (Begin no longer erases it) and is bounded: old entries fall out of the window and the list
// has a hard cap.
class AreaEvents
{
public:
    static constexpr std::size_t CAP = 16;

    void Add(std::uint32_t sec, std::uint32_t area)
    {
        _events.emplace_back(sec, area);
        if (_events.size() > CAP)
            _events.erase(_events.begin());
    }
    void Prune(std::uint32_t now, std::uint32_t window)
    {
        _events.erase(std::remove_if(_events.begin(), _events.end(),
                                     [now, window](Event const& e) { return now >= e.first && now - e.first >= window; }),
                      _events.end());
    }
    // Events in the same area as the most recent one.
    std::size_t CountLatestArea() const
    {
        if (_events.empty())
            return 0;
        std::uint32_t const area = _events.back().second;
        return static_cast<std::size_t>(std::count_if(_events.begin(), _events.end(),
                                                      [area](Event const& e) { return e.second == area; }));
    }
    bool Empty() const { return _events.empty(); }
    std::size_t Size() const { return _events.size(); }
    // Oldest event of the latest area (the start of that danger).
    std::uint32_t FirstSecLatestArea() const
    {
        if (_events.empty())
            return 0;
        std::uint32_t const area = _events.back().second;
        for (Event const& e : _events)
            if (e.second == area)
                return e.first;
        return 0;
    }
    void Clear() { _events.clear(); }

private:
    using Event = std::pair<std::uint32_t, std::uint32_t>;   // second, area id
    std::vector<Event> _events;
};

// ---- #29: destination retry budget with a success reset and a bounded hold ---------------------------------------
enum class Gate : std::uint8_t
{
    Open,
    Cooldown,   // a timed wait after a failure
    Budget,     // RetryBudget consecutive failures: held for BUDGET_HOLD_SEC or until the character grew
};

inline constexpr std::uint32_t BUDGET_HOLD_SEC = 6 * 3600;
inline constexpr std::uint32_t BUDGET_LEVEL_STEP = 2;   // two levels stronger: material change, one more attempt

struct DestHistory
{
    std::uint32_t fails = 0;             // consecutive failures since the last success
    std::uint32_t cooldownUntilSec = 0;
    std::uint32_t lastFailSec = 0;
    std::uint32_t lastFailLevel = 0;
    std::uint32_t lastAttemptSec = 0;
    std::uint32_t successes = 0;         // lifetime in this session; durable learning is kept, not erased
};

inline Gate Check(DestHistory& d, std::uint32_t now, std::uint32_t level, std::uint32_t budget)
{
    if (d.fails >= budget)
    {
        bool const held = now < d.lastFailSec + BUDGET_HOLD_SEC;
        bool const grew = level >= d.lastFailLevel + BUDGET_LEVEL_STEP;
        if (held && !grew)
            return Gate::Budget;
        // Hold over or the character is materially stronger: allow one probing attempt (a new failure re-exhausts).
        d.fails = budget - 1;
        d.cooldownUntilSec = 0;
    }
    return now < d.cooldownUntilSec ? Gate::Cooldown : Gate::Open;
}

inline void NoteSuccess(DestHistory& d, std::uint32_t now, std::uint32_t cooldownOnSuccess)
{
    d.fails = 0;                                    // success resets the failure count
    d.cooldownUntilSec = cooldownOnSuccess ? now + cooldownOnSuccess : 0;
    ++d.successes;
}

inline void NoteFailure(DestHistory& d, std::uint32_t now, std::uint32_t level, std::uint32_t cooldown)
{
    ++d.fails;
    d.lastFailSec = now;
    d.lastFailLevel = level;
    d.cooldownUntilSec = now + cooldown;
}

// Bounded history: drop destinations idle for ttl seconds (nothing pending), then the oldest beyond maxEntries.
template <typename Map>
inline std::size_t Evict(Map& m, std::uint32_t now, std::uint32_t ttl, std::size_t maxEntries)
{
    std::size_t removed = 0;
    for (auto it = m.begin(); it != m.end();)
    {
        DestHistory const& d = it->second;
        std::uint32_t const last = std::max(d.lastAttemptSec, d.lastFailSec);
        if (now >= last && now - last >= ttl && now >= d.cooldownUntilSec)
        {
            it = m.erase(it);
            ++removed;
        }
        else
            ++it;
    }
    while (m.size() > maxEntries)
    {
        auto oldest = m.begin();
        for (auto it = m.begin(); it != m.end(); ++it)
            if (std::max(it->second.lastAttemptSec, it->second.lastFailSec) <
                std::max(oldest->second.lastAttemptSec, oldest->second.lastFailSec))
                oldest = it;
        m.erase(oldest);
        ++removed;
    }
    return removed;
}
}  // namespace CompanionLeaseLogic

#endif
