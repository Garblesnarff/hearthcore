/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_SCHEDULE_LOGIC_H
#define PLAYERBOTS_COMPANION_SCHEDULE_LOGIC_H

#include <cstdint>

// Pure shift rule for a companion schedule. No AzerothCore headers, so a standalone C++17 test compiles it.
// daysMask bit n (Sunday = 0 .. Saturday = 6) names the weekday a shift STARTS. The after-midnight part of an
// overnight shift (startHour > endHour) belongs to the shift that started on the previous weekday.
namespace CompanionSchedule
{
inline constexpr std::uint8_t ALL_DAYS = 127;

// wday: tm_wday (0 = Sunday). hour: tm_hour (0..23), in the server's local time.
inline bool IsOnShift(std::uint8_t startHour, std::uint8_t endHour, std::uint8_t daysMask, int wday, int hour)
{
    if (wday < 0 || wday > 6 || hour < 0 || hour > 23)
        return false;
    std::uint8_t const dayBit = static_cast<std::uint8_t>(1u << wday);
    std::uint8_t const prevDayBit = static_cast<std::uint8_t>(1u << ((wday + 6) % 7));
    // A full-day shift: equal hours, or 0..24.
    if (startHour == endHour || (startHour == 0 && endHour == 24))
        return (daysMask & dayBit) != 0;
    if (startHour < endHour)
        return (daysMask & dayBit) != 0 && hour >= startHour && hour < endHour;
    if (hour >= startHour)
        return (daysMask & dayBit) != 0;
    if (hour < endHour)
        return (daysMask & prevDayBit) != 0;
    return false;
}
}  // namespace CompanionSchedule

#endif
