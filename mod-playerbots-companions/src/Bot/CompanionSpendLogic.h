/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_SPEND_LOGIC_H
#define PLAYERBOTS_COMPANION_SPEND_LOGIC_H

#include <cstdint>
#include <limits>

// Pure rules for the daily crafting vendor budget. No AzerothCore headers, so a standalone C++17 test compiles it.
// The day is the UTC epoch day (now / 86400). The spent amount is loaded once per bot per day from the ledger, so a
// restart cannot reset it. A budget whose load has not happened is UNKNOWN, which is not the same as zero spent.
namespace CompanionSpend
{
inline constexpr std::uint32_t SECONDS_PER_DAY = 86400;
inline constexpr std::uint32_t COPPER_PER_GOLD = 10000;
inline constexpr std::uint32_t FULL_ALLOWANCE_LEVEL = 20;

inline std::uint32_t DayOf(std::uint32_t nowSec) { return nowSec / SECONDS_PER_DAY; }
inline std::uint32_t DayStartSec(std::uint32_t day) { return day * SECONDS_PER_DAY; }

// The daily allowance: MaxVendorSpend gold, scaled down below level 20. Negative config counts as zero.
inline std::uint32_t CapCopper(float maxGold, std::uint32_t level)
{
    if (maxGold < 0.0f)
        maxGold = 0.0f;
    float cap = maxGold * static_cast<float>(COPPER_PER_GOLD);
    if (level < FULL_ALLOWANCE_LEVEL)
        cap = cap * static_cast<float>(level) / static_cast<float>(FULL_ALLOWANCE_LEVEL);
    return static_cast<std::uint32_t>(cap);
}

struct Budget
{
    std::uint32_t day = 0;
    bool known = false;
    std::uint32_t spent = 0;
};

// True when the spent amount must be read from the ledger: never loaded, or the day changed.
inline bool NeedsLoad(Budget const& b, std::uint32_t day) { return !b.known || b.day != day; }

inline std::uint32_t Saturate(std::uint64_t value)
{
    return value > std::numeric_limits<std::uint32_t>::max() ? std::numeric_limits<std::uint32_t>::max()
                                                             : static_cast<std::uint32_t>(value);
}

// Sets the day's spent amount from the ledger. Does nothing when the budget is already known for that day, so a
// slower second loader cannot overwrite spending added in between.
inline bool Load(Budget& b, std::uint32_t day, std::uint64_t spentFromLedger)
{
    if (!NeedsLoad(b, day))
        return false;
    b.day = day;
    b.known = true;
    b.spent = Saturate(spentFromLedger);
    return true;
}

// Adds a purchase. Ignored (false) while the budget is unknown for the day: load first.
inline bool Add(Budget& b, std::uint32_t day, std::uint32_t copper)
{
    if (NeedsLoad(b, day))
        return false;
    b.spent = Saturate(static_cast<std::uint64_t>(b.spent) + copper);
    return true;
}

// What may still be spent. An unknown budget allows nothing (unavailable, not "nothing spent").
inline std::uint32_t Left(Budget const& b, std::uint32_t day, std::uint32_t capCopper)
{
    if (NeedsLoad(b, day))
        return 0;
    return capCopper > b.spent ? capCopper - b.spent : 0;
}
}  // namespace CompanionSpend

#endif
