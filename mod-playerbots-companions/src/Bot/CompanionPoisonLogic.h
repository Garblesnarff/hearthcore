/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_POISON_LOGIC_H
#define PLAYERBOTS_COMPANION_POISON_LOGIC_H

#include <cstdint>
#include <string_view>

// Which poisons a companion rogue stocks. The rogue strategy applies Instant Poison to the main hand and Deadly
// Poison (or Instant Poison) to the off hand, both picked by name. No AzerothCore headers.
namespace CompanionPoison
{
inline constexpr std::uint32_t BUY_BELOW = 5;
inline constexpr std::uint32_t TARGET = 20;
inline constexpr std::uint32_t INSTANT_MIN_LEVEL = 20;
inline constexpr std::uint32_t DEADLY_MIN_LEVEL = 30;
inline constexpr std::string_view INSTANT = "Instant Poison";
inline constexpr std::string_view DEADLY = "Deadly Poison";

// "Instant Poison", "Instant Poison II", ... ; not "Handbook of Deadly Poison V".
inline bool IsRank(std::string_view name, std::string_view family)
{
    return name.substr(0, family.size()) == family && (name.size() == family.size() || name[family.size()] == ' ');
}

inline bool Needs(std::string_view family, std::uint32_t level, std::uint32_t carried)
{
    if (level < (family == DEADLY ? DEADLY_MIN_LEVEL : INSTANT_MIN_LEVEL))
        return false;
    return carried < BUY_BELOW;
}
}  // namespace CompanionPoison

#endif
