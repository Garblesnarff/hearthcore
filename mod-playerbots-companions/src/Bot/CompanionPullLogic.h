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
inline constexpr std::uint32_t GAP_MS = 3000;        // a pause in the approach (waiting for the group) restarts it
inline constexpr std::uint32_t BLOCK_MS = 120000;
inline constexpr float PROGRESS_YARDS = 3.0f;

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
        bool const was = Blocked(tank, target, nowMs);
        _blocked[{tank, target}] = nowMs;
        return !was;
    }

    bool Blocked(std::uint32_t tank, std::uint64_t target, std::uint32_t nowMs) const
    {
        auto it = _blocked.find({tank, target});
        return it != _blocked.end() && nowMs - it->second < BLOCK_MS;
    }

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
