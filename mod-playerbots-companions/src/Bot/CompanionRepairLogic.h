/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_REPAIR_LOGIC_H
#define PLAYERBOTS_COMPANION_REPAIR_LOGIC_H

#include <cstdint>

// Pure rules for judging a repair visit by what changed, not by the native calls returning. No AzerothCore headers,
// so a standalone C++17 test compiles it. "Missing" is the sum over equipped items of (max durability - durability).
namespace CompanionRepair
{
// A visit that repairs nothing blocks repair duty until the purse grows or this long passes. No currency is added.
inline constexpr std::uint32_t MIN_FUNDS_GAIN_COPPER = 100;
inline constexpr std::uint32_t RETRY_SECONDS = 1800;

enum class Outcome : std::uint8_t
{
    InteractionFailed = 0,  // the NPC could not be used
    AlreadyRepaired = 1,    // nothing was damaged
    Full = 2,               // everything damaged is repaired
    Partial = 3,            // some durability came back, some is still missing
    Stalled = 4,            // damage remains and nothing came back: not enough gold, or the vendor did not repair
};

inline Outcome Classify(bool interacted, std::uint32_t missingBefore, std::uint32_t missingAfter)
{
    if (!interacted)
        return Outcome::InteractionFailed;
    if (missingBefore == 0)
        return Outcome::AlreadyRepaired;
    if (missingAfter == 0)
        return Outcome::Full;
    if (missingAfter < missingBefore)
        return Outcome::Partial;
    return Outcome::Stalled;
}

// Only a visit that left the bot better off, or with nothing to do, is a success for the lease.
inline bool IsProgress(Outcome o)
{
    return o == Outcome::AlreadyRepaired || o == Outcome::Full || o == Outcome::Partial;
}

// Funds clearly were the limit: damage remained and the purse was not spent.
inline bool LikelyInsufficientFunds(Outcome o, std::uint32_t moneyBefore, std::uint32_t moneyAfter)
{
    return (o == Outcome::Stalled || o == Outcome::Partial) && moneyAfter >= moneyBefore;
}

struct Stall
{
    bool active = false;
    std::uint32_t atSec = 0;
    std::uint32_t moneyAtStall = 0;
};

inline Stall Record(Outcome o, std::uint32_t nowSec, std::uint32_t moneyAfter)
{
    Stall s;
    if (o == Outcome::Stalled)
    {
        s.active = true;
        s.atSec = nowSec;
        s.moneyAtStall = moneyAfter;
    }
    return s;
}

// Repair duty (urgent or not) may be chosen again when there was no stall, the purse grew enough, or time passed.
inline bool MayRepair(Stall const& s, std::uint32_t nowSec, std::uint32_t moneyNow)
{
    if (!s.active)
        return true;
    if (moneyNow >= s.moneyAtStall && moneyNow - s.moneyAtStall >= MIN_FUNDS_GAIN_COPPER)
        return true;
    return nowSec >= s.atSec && nowSec - s.atSec >= RETRY_SECONDS;
}
}  // namespace CompanionRepair

#endif
