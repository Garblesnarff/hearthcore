/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_READINESS_LOGIC_H
#define PLAYERBOTS_COMPANION_READINESS_LOGIC_H

#include <algorithm>
#include <cstdint>
#include <map>
#include <utility>
#include <vector>

// Pull readiness from ONE roster snapshot (issues #39 and #35). No AzerothCore headers.
//
// The caller builds a Member per group SLOT (connected or not). A member counts as `present` only when it is in the
// tank's own Map object (ObjectAccessor::GetPlayer(*tank, guid)), which is exact-instance identity: another copy of
// the same map id is NOT present. The same Evaluate() is used for the first pull, the range check and the chain
// pull, so the three can never disagree about who the healer is.
namespace CompanionReadiness
{
enum class Reason : std::uint8_t
{
    Ready = 0,
    GroupCombat,       // a present member is in combat (soft: the group is defending itself)
    MemberOffline,     // a required slot is not connected
    MemberElsewhere,   // connected, but not in this instance (other map, other copy, loading, transfer)
    MemberDead,
    MemberLowHealth,
    HealerAbsent,      // the group has a healer slot and no healer is present and alive (offline, dead, elsewhere)
    HealerDrinking,
    HealerLowMana,
    OwnerAfk,          // a human owner who is away: separate from healing readiness
    MemberOutOfRange,
};

inline char const* ReasonName(Reason r)
{
    switch (r)
    {
        case Reason::Ready: return "ready";
        case Reason::GroupCombat: return "group-combat";
        case Reason::MemberOffline: return "member-offline";
        case Reason::MemberElsewhere: return "member-elsewhere";
        case Reason::MemberDead: return "member-dead";
        case Reason::MemberLowHealth: return "member-low-health";
        case Reason::HealerAbsent: return "healer-absent";
        case Reason::HealerDrinking: return "healer-drinking";
        case Reason::HealerLowMana: return "healer-low-mana";
        case Reason::OwnerAfk: return "owner-afk";
        case Reason::MemberOutOfRange: return "member-out-of-range";
    }
    return "unknown";
}

// Hard reasons are safety facts. An owner "pull" command never overrides them; it may only override the soft healer
// tether (distance / line of sight), see Tether below.
inline bool IsHard(Reason r)
{
    return r != Reason::Ready && r != Reason::GroupCombat && r != Reason::MemberOutOfRange;
}

struct Member
{
    std::uint32_t id = 0;
    bool self = false;          // the tank evaluating readiness
    bool isOwner = false;       // the human owner (AFK is checked for this member only)
    bool connected = false;     // the slot has a live session
    bool present = false;       // in the tank's own Map object
    bool alive = false;
    bool inCombat = false;
    std::uint8_t healthPct = 100;
    bool healerRole = false;    // verified heal role (native class/spec), known even while absent when connected
    bool drinking = false;
    bool usesMana = true;
    std::uint8_t manaPct = 100;
    bool afk = false;
    float distance = 0.0f;      // to the tank; only meaningful when present
    bool gathering = false;     // a companion gathering a node is not waited for
};

struct Policy
{
    std::uint8_t minHealthPct = 70;
    std::uint8_t minHealerManaPct = 40;
    float groupRange = 40.0f;
    bool withRange = false;
    bool ignoreCombat = false;      // chain pulls: the group is in combat by definition
    bool healerTether = true;       // the healer's range is governed by Tether, not by groupRange
    std::uint32_t offlineGraceSec = 120;   // an offline NON-healer stops blocking after this (deliberately short run)
    bool absentBlocks = true;              // false (chain pull): an absent NON-healer never blocks; a healer always does
};

struct Verdict
{
    Reason reason = Reason::Ready;
    std::uint32_t subject = 0;      // member id the reason is about (0 = group level)
    std::uint32_t healerId = 0;     // the selected healer (0 = none: the group has no healer slot)
    bool groupInCombat = false;
    bool Ready() const { return reason == Reason::Ready; }
};

// Absence of a required member is tracked so that a member who stays offline stops blocking a deliberately short
// run after a grace period. A healer is never waived: that is a "healer-absent" reason of its own.
class Absence
{
public:
    // True while this absent member must still block. Resets when the member is seen again.
    bool Blocks(std::uint32_t tank, std::uint32_t member, bool absent, std::uint32_t nowSec, std::uint32_t graceSec)
    {
        auto key = std::make_pair(tank, member);
        if (!absent)
        {
            _since.erase(key);
            return false;
        }
        auto it = _since.find(key);
        if (it == _since.end())
            it = _since.emplace(key, nowSec).first;
        return nowSec - it->second < graceSec;
    }

    // Forget everything about a tank (logout / group left).
    void Forget(std::uint32_t tank)
    {
        for (auto it = _since.begin(); it != _since.end();)
            it = it->first.first == tank ? _since.erase(it) : std::next(it);
    }

    std::size_t Size() const { return _since.size(); }

private:
    std::map<std::pair<std::uint32_t, std::uint32_t>, std::uint32_t> _since;
};

// The healer to wait for: a present, alive member with the heal role, nearest to the tank (lowest id on a tie).
inline Member const* SelectHealer(std::vector<Member> const& roster)
{
    Member const* best = nullptr;
    for (Member const& m : roster)
    {
        if (m.self || !m.healerRole || !m.present || !m.alive)
            continue;
        if (!best || m.distance < best->distance || (m.distance == best->distance && m.id < best->id))
            best = &m;
    }
    return best;
}

inline bool HasHealerSlot(std::vector<Member> const& roster)
{
    for (Member const& m : roster)
        if (!m.self && m.healerRole)
            return true;
    return false;
}

// One decision. Order matters: structural problems (roster) first, then the group's own state, then the healer.
// `absence` (optional) lets an offline non-healer stop blocking after the grace period.
inline Verdict Evaluate(std::vector<Member> const& roster, Policy const& policy, std::uint32_t tankId = 0,
                        std::uint32_t nowSec = 0, Absence* absence = nullptr)
{
    Verdict v;
    Member const* healer = SelectHealer(roster);
    v.healerId = healer ? healer->id : 0;

    auto fail = [&v](Reason r, std::uint32_t subject) {
        if (v.reason == Reason::Ready)
        {
            v.reason = r;
            v.subject = subject;
        }
    };

    for (Member const& m : roster)
    {
        bool const absent = !m.present && !m.self;
        if (absent)
        {
            bool blocks = policy.absentBlocks;
            if (absence)   // always advance the clock, also for a healer (which is never waived)
            {
                bool const clock = absence->Blocks(tankId, m.id, true, nowSec, policy.offlineGraceSec);
                blocks = blocks && (m.healerRole || clock);
            }
            if (!m.healerRole && blocks)   // an absent healer is reported once below
                fail(m.connected ? Reason::MemberElsewhere : Reason::MemberOffline, m.id);
            continue;
        }
        if (absence)
            absence->Blocks(tankId, m.id, false, nowSec, policy.offlineGraceSec);   // seen again: reset the clock
        if (m.inCombat)
            v.groupInCombat = true;
        if (m.inCombat && !policy.ignoreCombat)
            fail(Reason::GroupCombat, m.id);
        if (!m.alive)
        {
            if (!m.healerRole)   // a dead healer is reported as healer-absent below
                fail(Reason::MemberDead, m.id);
        }
        else if (m.healthPct < policy.minHealthPct)
            fail(Reason::MemberLowHealth, m.id);
    }

    if (HasHealerSlot(roster))
    {
        if (!healer)
        {
            // Name the missing healer: first healer-role slot that is not present and alive.
            std::uint32_t who = 0;
            for (Member const& m : roster)
                if (!m.self && m.healerRole) { who = m.id; break; }
            fail(Reason::HealerAbsent, who);
        }
        else
        {
            for (Member const& m : roster)
                if (!m.self && m.healerRole && m.present && m.alive && m.drinking)
                    fail(Reason::HealerDrinking, m.id);
            // At least one present healer must have mana (or not use mana).
            bool manaOk = false;
            for (Member const& m : roster)
                if (!m.self && m.healerRole && m.present && m.alive &&
                    (!m.usesMana || m.manaPct >= policy.minHealerManaPct))
                    manaOk = true;
            if (!manaOk)
                fail(Reason::HealerLowMana, healer->id);
        }
    }

    for (Member const& m : roster)
        if (!m.self && m.isOwner && m.present && (m.afk || (m.drinking && !m.healerRole)))
            fail(Reason::OwnerAfk, m.id);

    if (policy.withRange)
    {
        for (Member const& m : roster)
        {
            if (m.self || !m.present || m.gathering)
                continue;
            if (policy.healerTether && healer && m.id == healer->id)
                continue;
            if (m.distance > policy.groupRange)
                fail(Reason::MemberOutOfRange, m.id);
        }
    }
    return v;
}

// --- Healer tether: bounded wait, regroup, stall watchdog (issue #35) ------------------------------------------
enum class TetherAction : std::uint8_t
{
    Proceed,    // healer in range and in line of sight (or an allowed owner override)
    Wait,       // wait in place
    Announce,   // say "Waiting for heals." once
    Regroup,    // walk back toward the healer
    Stalled,    // no pull and no progress for STALL_MS: log the reason once and ask for group-level recovery
    Blocked,    // the healer is absent or dead: hard, an owner override does not apply
};

inline constexpr std::uint32_t TETHER_REGROUP_DELAY_MS = 8000;   // after the announce
inline constexpr std::uint32_t TETHER_STALL_MS = 90000;
inline constexpr std::uint32_t TETHER_OVERRIDE_MS = 15000;

class Tether
{
public:
    // healerUsable = present AND alive. An override only applies to range/LOS, never to an absent or dead healer.
    TetherAction Step(std::uint32_t nowMs, bool healerUsable, float distance, bool inLos, float maxRange,
                      std::uint32_t waitMs)
    {
        if (healerUsable && distance <= maxRange && inLos)
        {
            Clear();
            return TetherAction::Proceed;
        }
        if (healerUsable && _overrideMs && nowMs - _overrideMs < TETHER_OVERRIDE_MS)
            return TetherAction::Proceed;
        _overrideMs = 0;
        if (!_since)
        {
            _since = nowMs ? nowMs : 1;
            _announced = _stalled = false;
        }
        std::uint32_t const waited = nowMs - _since;
        if (waited >= TETHER_STALL_MS && !_stalled)
        {
            _stalled = true;
            return TetherAction::Stalled;
        }
        if (!healerUsable)
            return TetherAction::Blocked;
        if (waited >= waitMs && !_announced)
        {
            _announced = true;
            return TetherAction::Announce;
        }
        if (_announced && waited >= waitMs + TETHER_REGROUP_DELAY_MS)
            return TetherAction::Regroup;
        return TetherAction::Wait;
    }

    // The owner said pull. True when it ended a wait on range/LOS (the caller still checks the hard reasons).
    bool OwnerOverride(std::uint32_t nowMs)
    {
        bool const was = _since != 0;
        _since = 0;
        _announced = _stalled = false;
        _overrideMs = nowMs ? nowMs : 1;
        return was;
    }

    // The group fought: an old override must not carry into the next pull.
    void ClearOverride() { _overrideMs = 0; }
    bool Waiting() const { return _since != 0; }
    void Clear()
    {
        _since = 0;
        _announced = _stalled = false;
    }

private:
    std::uint32_t _since = 0;
    std::uint32_t _overrideMs = 0;
    bool _announced = false;
    bool _stalled = false;
};
}  // namespace CompanionReadiness

#endif
