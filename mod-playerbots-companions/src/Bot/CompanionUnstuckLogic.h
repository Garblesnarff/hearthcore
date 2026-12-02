/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_UNSTUCK_LOGIC_H
#define PLAYERBOTS_COMPANION_UNSTUCK_LOGIC_H

#include <algorithm>
#include <cstdint>
#include <vector>

// Progress-aware unstuck decisions (issue #43). No AzerothCore headers.
//
// Elapsed time alone is never failure. A combat is stuck when it makes no PROGRESS (the attackers' total health does
// not fall and their number does not change), a standing companion is stuck when it has not moved and is NOT doing
// something that legitimately keeps it still. Recovery is bounded and escalating: clear combat / reset the AI first,
// teleport only after that did not help, and never more than MAX_TELEPORTS_PER_HOUR (no teleport loop).
namespace CompanionUnstuck
{
inline constexpr std::uint32_t HOUR_SEC = 3600;
inline constexpr std::uint32_t MAX_TELEPORTS_PER_HOUR = 2;
inline constexpr std::uint32_t COMBAT_GAP_SEC = 120;   // samples this far apart are two different fights

enum class Step : std::uint8_t
{
    None,
    Clear,       // combat: CombatStop + clear threat; idle: stop motion, reset AI, end the lease neutrally. No teleport.
    Teleport,    // emergency rescue (graveyard / homebind)
    Exhausted,   // the hourly teleport budget is spent: reported once, nothing more is done this hour
};

inline char const* StepName(Step s)
{
    switch (s)
    {
        case Step::None: return "none";
        case Step::Clear: return "clear";
        case Step::Teleport: return "teleport";
        case Step::Exhausted: return "exhausted";
    }
    return "unknown";
}

// Teleport budget shared by both watchdogs of one companion.
class TeleportBudget
{
public:
    // True when a teleport may happen now (and records it).
    bool Spend(std::uint32_t nowSec)
    {
        Prune(nowSec);
        if (_times.size() >= MAX_TELEPORTS_PER_HOUR)
            return false;
        _times.push_back(nowSec);
        return true;
    }
    std::size_t Used(std::uint32_t nowSec)
    {
        Prune(nowSec);
        return _times.size();
    }

private:
    void Prune(std::uint32_t nowSec)
    {
        _times.erase(std::remove_if(_times.begin(), _times.end(),
                                    [nowSec](std::uint32_t t) { return nowSec - t >= HOUR_SEC; }),
                     _times.end());
    }
    std::vector<std::uint32_t> _times;
};

// --- Combat ---------------------------------------------------------------------------------------------------
struct CombatInput
{
    std::uint32_t nowSec = 0;
    bool alive = true;
    bool inCombat = false;
    bool eligible = true;                 // not owner-grouped, not in an instance or battleground
    std::uint32_t attackers = 0;          // units currently attacking the companion
    std::uint64_t attackerHealth = 0;     // their summed current health
};

struct CombatConfig
{
    std::uint32_t noProgressSec = 600;    // AiPlayerbot.Companion.CombatStuck.Seconds
};

class CombatWatch
{
public:
    // One sample per tick. Returns the step to take NOW.
    Step Sample(CombatInput const& in, CombatConfig const& cfg, TeleportBudget& budget)
    {
        if (!in.alive || !in.inCombat)
        {
            // Any time out of combat or dead ends the fight: the clock never spans two fights or a death.
            Reset();
            return Step::None;
        }
        if (_lastSampleSec && in.nowSec - _lastSampleSec > COMBAT_GAP_SEC)
            Reset();
        _lastSampleSec = in.nowSec;
        if (!_active)
        {
            _active = true;
            _progressSec = in.nowSec;
            _bestHealth = in.attackerHealth;
            _lastAttackers = in.attackers;
        }
        // Progress: the attackers lost health, or their number changed (a kill, an add, a leash).
        if (in.attackers != _lastAttackers)
        {
            _lastAttackers = in.attackers;
            _bestHealth = in.attackerHealth;
            _progressSec = in.nowSec;
            _cleared = false;
        }
        else if (in.attackerHealth < _bestHealth)
        {
            _bestHealth = in.attackerHealth;
            _progressSec = in.nowSec;
            _cleared = false;
        }
        if (!in.eligible)
            return Step::None;

        std::uint32_t const idle = in.nowSec - _progressSec;
        if (!_cleared)
        {
            if (idle < cfg.noProgressSec)
                return Step::None;
            _cleared = true;
            _clearedSec = in.nowSec;
            return Step::Clear;
        }
        // Clearing did not help. A combat flag with NO attackers is fully fixed by clearing; with attackers the
        // companion may be pinned (evade bug, unreachable): rescue after another full window.
        if (in.attackers == 0 || in.nowSec - _clearedSec < cfg.noProgressSec)
            return Step::None;
        if (!budget.Spend(in.nowSec))
        {
            if (!_exhaustedReported)
            {
                _exhaustedReported = true;
                return Step::Exhausted;
            }
            return Step::None;
        }
        _clearedSec = in.nowSec;
        return Step::Teleport;
    }

    void Reset() { *this = CombatWatch(); }
    std::uint32_t NoProgressSec(std::uint32_t nowSec) const { return _active ? nowSec - _progressSec : 0; }

private:
    bool _active = false;
    bool _cleared = false;
    bool _exhaustedReported = false;
    std::uint32_t _lastSampleSec = 0;
    std::uint32_t _progressSec = 0;
    std::uint32_t _clearedSec = 0;
    std::uint32_t _lastAttackers = 0;
    std::uint64_t _bestHealth = 0;
};

// --- Standing still -----------------------------------------------------------------------------------------
// Why a companion may legitimately stand still. Each reason has its own cap so that a craft or a boat wait that never
// ends is still recovered. None = nothing explains it.
enum class Still : std::uint8_t
{
    None,
    Craft,        // work-order craft or crafting duty
    Fish,
    Rest,         // sitting, eating or drinking
    Casting,
    Interaction,  // vendor, trainer, bank, quest dialog, trade
    Transport,    // waiting for a boat, zeppelin or flight
    Queue,        // dungeon queue or loading
    GroupFollow,  // grouped with a human: the group decides where it stands
};

inline std::uint32_t StillCapSec(Still s, std::uint32_t idleLimit)
{
    switch (s)
    {
        case Still::None: return 0;
        case Still::Craft: return 3 * idleLimit;
        case Still::Fish: return 8 * idleLimit;
        case Still::Rest: return idleLimit;
        case Still::Casting: return idleLimit / 3;
        case Still::Interaction: return idleLimit / 3;
        case Still::Transport: return 2 * idleLimit;
        case Still::Queue: return 4 * idleLimit;
        case Still::GroupFollow: return 0xFFFFFFFFu;   // never: the owner's group is not the watchdog's business
    }
    return 0;
}

struct IdleInput
{
    std::uint32_t nowSec = 0;
    bool eligible = true;        // alive, out of combat, in the world, not in an instance
    std::uint32_t mapId = 0;
    float x = 0.0f, y = 0.0f;
    Still still = Still::None;
};

struct IdleConfig
{
    std::uint32_t idleLimitSec = 900;    // AiPlayerbot.Companion.IdleUnstuck.Seconds
};

class IdleWatch
{
public:
    Step Sample(IdleInput const& in, IdleConfig const& cfg, TeleportBudget& budget)
    {
        if (!in.eligible)
        {
            Reset();   // combat, death, logout: the clock never spans them (a long fight must not end in an unstuck)
            return Step::None;
        }
        float const dx = in.x - _x, dy = in.y - _y;
        bool const moved = !_since || in.mapId != _mapId || dx * dx + dy * dy >= 9.0f;
        if (moved)
        {
            _mapId = in.mapId;
            _x = in.x;
            _y = in.y;
            _since = in.nowSec ? in.nowSec : 1;
            _stage = 0;
            _exhaustedReported = false;
            return Step::None;
        }
        std::uint32_t const still = in.nowSec - _since;
        if (in.still != Still::None && still < StillCapSec(in.still, cfg.idleLimitSec))
            return Step::None;
        std::uint32_t const limit = _stage == 0 ? cfg.idleLimitSec : cfg.idleLimitSec / 2;
        if (still < limit)
            return Step::None;
        if (_stage == 0)
        {
            _stage = 1;
            _since = in.nowSec;   // the next window starts after the clean recovery
            return Step::Clear;
        }
        if (!budget.Spend(in.nowSec))
        {
            _since = in.nowSec;
            if (!_exhaustedReported)
            {
                _exhaustedReported = true;
                return Step::Exhausted;
            }
            return Step::Clear;   // keep trying the clean recovery, never the teleport
        }
        _since = in.nowSec;
        return Step::Teleport;
    }

    void Reset() { *this = IdleWatch(); }

private:
    std::uint32_t _mapId = 0;
    float _x = 0.0f, _y = 0.0f;
    std::uint32_t _since = 0;
    std::uint32_t _stage = 0;
    bool _exhaustedReported = false;
};
}  // namespace CompanionUnstuck

#endif
