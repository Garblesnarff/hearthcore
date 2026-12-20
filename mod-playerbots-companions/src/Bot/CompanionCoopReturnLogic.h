/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_COOP_RETURN_LOGIC_H
#define PLAYERBOTS_COMPANION_COOP_RETURN_LOGIC_H

#include <cstdint>

// #355 Phase 2c (approved, revised on review): a bot-only coop member released after a death and walking back alone.
// The party holds (no new pulls) while the member is walking back and not yet near the party. The return ends at
// kArrivedYards (the same 25 yd where the rejoin route stops in CompanionCoopLifecycleLogic.h) or at the timeout.
// The timeout is kReturnTimeoutSec, which is below the 600 s coop stall timer (DEFAULT_STALL_TIMEOUT_SEC), so the hold
// always ends before run_stalled could fire. The death-to-rejoin window stays at kReturnWindowSec (unchanged).
namespace CompanionCoopReturn
{
inline constexpr float kArrivedYards = 25.0f;
inline constexpr std::uint32_t kReturnTimeoutSec = 480u;   // 8 min (revised from 10 min for the stall timer)
inline constexpr std::uint32_t kReturnWindowSec = 180u;    // death -> rejoin start (unchanged)

// The party holds only for a bot-only coop group, a member that is returning, and a member not yet near.
inline bool ReturnHoldActive(bool coopBotOnly, bool returning, float distToParty)
{
    return coopBotOnly && returning && distToParty > kArrivedYards;
}

// The return has arrived: the member is within the rejoin end distance.
inline bool ReturnArrived(float distToParty)
{
    return distToParty <= kArrivedYards;
}

// The return has timed out: more than kReturnTimeoutSec since the rejoin started.
inline bool ReturnTimedOut(std::uint32_t startedSec, std::uint32_t nowSec)
{
    return nowSec >= startedSec && (nowSec - startedSec) > kReturnTimeoutSec;
}

}   // namespace CompanionCoopReturn

#endif   // PLAYERBOTS_COMPANION_COOP_RETURN_LOGIC_H
