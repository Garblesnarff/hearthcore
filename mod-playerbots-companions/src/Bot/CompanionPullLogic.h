/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_PULL_LOGIC_H
#define PLAYERBOTS_COMPANION_PULL_LOGIC_H

#include <cstdint>
#include <map>
#include <utility>

// Pull targets a lead tank cannot get to (issue #78). A target the tank approaches for STALL_MS without gaining
// PROGRESS_YARDS is set aside for BLOCK_MS, so the pull and the skull move on. No AzerothCore headers.
namespace CompanionPull
{
inline constexpr std::uint32_t STALL_MS = 12000;
inline constexpr std::uint32_t GAP_MS = 10000;       // above 3-9s AI tick gaps (#284), strictly below STALL_MS so a pause resets
inline constexpr std::uint32_t BLOCK_MS = 120000;
inline constexpr float PROGRESS_YARDS = 3.0f;

// Wipes (issue #76): after WIPE_LIMIT wipes in an instance with no boss kill between them, the tank stops pulling on
// its own until the owner says pull. A wipe also holds the next pull for WIPE_PAUSE_SEC.
inline constexpr std::uint32_t WIPE_LIMIT = 2;
inline constexpr std::uint32_t WIPE_PAUSE_SEC = 30;
inline constexpr std::uint32_t WIPE_DEBOUNCE_SEC = 60;   // deaths this close together are one wipe
inline constexpr std::uint32_t UNMARKED_LEVELS_ABOVE = 4;
// A halt is forgotten this long after the last wipe: instance ids are reused, and a later run must not inherit it.
inline constexpr std::uint32_t WIPE_FORGET_SEC = 1800;

class Wipes
{
public:
    // True when this death, with nobody left alive, counts as a new wipe.
    bool Note(std::uint32_t instance, std::uint32_t nowSec)
    {
        State& s = _state[instance];
        if (s.lastSec && nowSec - s.lastSec >= WIPE_FORGET_SEC)
            s = State();
        bool const fresh = !s.lastSec || nowSec - s.lastSec >= WIPE_DEBOUNCE_SEC;
        s.lastSec = nowSec;
        if (fresh)
        {
            ++s.count;
            s.announced = false;
        }
        return fresh;
    }

    bool Halted(std::uint32_t instance, std::uint32_t nowSec) const
    {
        auto it = _state.find(instance);
        return it != _state.end() && it->second.count >= WIPE_LIMIT && nowSec - it->second.lastSec < WIPE_FORGET_SEC;
    }

    bool Pausing(std::uint32_t instance, std::uint32_t nowSec) const
    {
        auto it = _state.find(instance);
        return it != _state.end() && it->second.lastSec && nowSec - it->second.lastSec < WIPE_PAUSE_SEC;
    }

    // True once per halt.
    bool Announce(std::uint32_t instance, std::uint32_t nowSec)
    {
        if (!Halted(instance, nowSec) || _state[instance].announced)
            return false;
        _state[instance].announced = true;
        return true;
    }

    // A boss died, or the owner told the tank to pull.
    void Reset(std::uint32_t instance) { _state.erase(instance); }

    std::size_t Size() const { return _state.size(); }

private:
    struct State
    {
        std::uint32_t count = 0;
        std::uint32_t lastSec = 0;
        bool announced = false;
    };
    std::map<std::uint32_t, State> _state;
};

// What an unmarked pull in an owner-led run leaves alone: bosses and mobs far above the tank.
inline bool LeaveForOwner(bool boss, std::uint32_t mobLevel, std::uint32_t tankLevel)
{
    return boss || mobLevel > tankLevel + UNMARKED_LEVELS_ABOVE;
}

class Unreachable
{
public:
    // One approach step. True once, when this step makes the target blocked.
    bool Note(std::uint32_t tank, std::uint64_t target, float distance, std::uint32_t nowMs)
    {
        Approach& a = _approach[tank];
        if (a.target != target || nowMs - a.lastMs > GAP_MS || distance <= a.bestDistance - PROGRESS_YARDS)
        {
            a = {target, distance, nowMs, nowMs};
            return false;
        }
        a.lastMs = nowMs;
        if (nowMs - a.sinceMs < STALL_MS)
            return false;
        Block(tank, target, nowMs);
        _approach.erase(tank);
        return true;
    }

    // True when this call newly blocks the target (so it is announced once).
    bool Block(std::uint32_t tank, std::uint64_t target, std::uint32_t nowMs)
    {
        if (_blocked.size() > 32)
            Prune(nowMs);
        bool const was = Blocked(tank, target, nowMs);
        _blocked[{tank, target}] = nowMs;
        return !was;
    }

    // Erases expired _blocked and _approach entries so long-running servers stay bounded (#308 R3).
    void Prune(std::uint32_t nowMs)
    {
        for (auto it = _blocked.begin(); it != _blocked.end();)
        {
            if (nowMs - it->second >= BLOCK_MS)
                it = _blocked.erase(it);
            else
                ++it;
        }
        for (auto it = _approach.begin(); it != _approach.end();)
        {
            if (nowMs - it->second.lastMs > GAP_MS)
                it = _approach.erase(it);
            else
                ++it;
        }
    }

    bool Blocked(std::uint32_t tank, std::uint64_t target, std::uint32_t nowMs) const
    {
        auto it = _blocked.find({tank, target});
        return it != _blocked.end() && nowMs - it->second < BLOCK_MS;
    }

    std::size_t BlockedSize() const { return _blocked.size(); }
    std::size_t ApproachSize() const { return _approach.size(); }

private:
    struct Approach
    {
        std::uint64_t target = 0;
        float bestDistance = 0.0f;
        std::uint32_t sinceMs = 0;
        std::uint32_t lastMs = 0;
    };
    std::map<std::uint32_t, Approach> _approach;
    std::map<std::pair<std::uint32_t, std::uint64_t>, std::uint32_t> _blocked;
};
}  // namespace CompanionPull

#endif
