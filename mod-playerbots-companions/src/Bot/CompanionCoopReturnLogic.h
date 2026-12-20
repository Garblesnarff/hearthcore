/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_COOP_RETURN_LOGIC_H
#define PLAYERBOTS_COMPANION_COOP_RETURN_LOGIC_H

#include <cstdint>

// #355 Phase 2c (approved): a bot-only coop member that was released and is walking back alone.
// The party holds (no new pulls) until the member is within kArrivedYards, or the return times out.
// Pure rules; the call sites in CompanionLeadStrategy.cpp and CompanionPullReadinessLogic.h are gated on
// bot-only coop (owner-led groups never set a returning member, so they are unchanged).
namespace CompanionCoopReturn
{
inline constexpr float kArrivedYards = 15.0f;
inline constexpr std::uint32_t kReturnTimeoutSec = 600u;                 // 10 min, approved
inline constexpr std::uint32_t kReturnWindowSec = kReturnTimeoutSec + 180u;   // death-to-return window

enum class ReturnState : std::uint8_t
{
    IDLE = 0,
    RETURNING = 1,
    ARRIVED = 2,
    TIMEOUT = 3,
};

enum class ReturnEvent : std::uint8_t
{
    NONE = 0,
    START = 1,
    ARRIVED = 2,
    TIMEOUT = 3,
};

struct ReturnInput
{
    bool returning = false;     // the member is released and walking back (rejoin branch active)
    bool timedOut = false;      // the return window ran out
    float distToParty = 0.0f;   // yards from the member to the party
};

// The party holds (no new pulls) while a member is returning and not yet near.
inline bool ReturnHoldActive(bool returning, float distToParty)
{
    return returning && distToParty > kArrivedYards;
}

inline ReturnState NextReturnState(ReturnState prev, ReturnInput const& in)
{
    if (in.timedOut)
        return ReturnState::TIMEOUT;
    if (!in.returning)
        return ReturnState::IDLE;
    if (prev == ReturnState::IDLE || prev == ReturnState::TIMEOUT)
        return ReturnState::RETURNING;
    if (prev == ReturnState::RETURNING && in.distToParty <= kArrivedYards)
        return ReturnState::ARRIVED;
    return prev;
}

// One log line per transition: start, arrived, timeout. Staying in a state logs nothing.
inline ReturnEvent ReturnTransitionEvent(ReturnState prev, ReturnState next)
{
    if (prev == next)
        return ReturnEvent::NONE;
    switch (next)
    {
        case ReturnState::RETURNING: return ReturnEvent::START;
        case ReturnState::ARRIVED: return ReturnEvent::ARRIVED;
        case ReturnState::TIMEOUT: return ReturnEvent::TIMEOUT;
        default: return ReturnEvent::NONE;
    }
}

}   // namespace CompanionCoopReturn

#endif   // PLAYERBOTS_COMPANION_COOP_RETURN_LOGIC_H
