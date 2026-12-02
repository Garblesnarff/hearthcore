/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_ELIXIR_LOGIC_H
#define PLAYERBOTS_COMPANION_ELIXIR_LOGIC_H

#include <cstdint>

// Which buff consumables are useful to a companion. One pick per slot: a battle elixir, a guardian elixir and a
// weapon oil. Slots match the core's elixir groups (spell_group 1 and 2). No AzerothCore headers.
namespace CompanionElixir
{
enum class Role : std::uint8_t
{
    Tank = 1,
    Strength = 2,     // strength melee damage
    Agility = 4,      // agility damage, hunters included
    Caster = 8,       // spell damage
    Healer = 16,
};

enum class Slot : std::uint8_t
{
    Battle = 0,
    Guardian = 1,
    Weapon = 2,
};

struct Entry
{
    std::uint32_t item;
    std::uint32_t spell;    // the buff; 0 for a weapon oil (the weapon holds the enchant)
    Slot slot;
    std::uint8_t level;     // required level
    std::uint8_t roles;
};

constexpr std::uint8_t R(Role a) { return static_cast<std::uint8_t>(a); }
constexpr std::uint8_t R(Role a, Role b) { return R(a) | R(b); }
constexpr std::uint8_t ALL_ROLES = 31;
constexpr std::uint8_t PHYSICAL = R(Role::Tank, Role::Strength) | R(Role::Agility);
constexpr std::uint8_t MAGIC = R(Role::Caster, Role::Healer);

// Best first within each slot.
inline constexpr Entry ENTRIES[] = {
    {9206, 11405, Slot::Battle, 38, R(Role::Tank, Role::Strength)},    // Elixir of Giants
    {9187, 11334, Slot::Battle, 38, R(Role::Agility)},                 // Greater Agility
    {8949, 11328, Slot::Battle, 27, R(Role::Agility)},                 // Agility
    {3391, 3164, Slot::Battle, 20, R(Role::Tank, Role::Strength)},     // Ogre's Strength
    {3390, 3160, Slot::Battle, 18, R(Role::Agility)},                  // Lesser Agility
    {2457, 2374, Slot::Battle, 2, R(Role::Agility)},                   // Minor Agility
    {2454, 2367, Slot::Battle, 1, R(Role::Tank, Role::Strength)},      // Lion's Strength
    {13447, 17535, Slot::Guardian, 44, MAGIC},                         // Elixir of the Sages
    {13445, 11348, Slot::Guardian, 43, R(Role::Tank)},                 // Superior Defense
    {9179, 11396, Slot::Guardian, 37, MAGIC},                          // Greater Intellect
    {8951, 11349, Slot::Guardian, 29, R(Role::Tank)},                  // Greater Defense
    {3389, 3220, Slot::Guardian, 16, R(Role::Tank)},                   // Defense
    {3383, 3166, Slot::Guardian, 10, MAGIC},                           // Wisdom
    {5997, 673, Slot::Guardian, 1, R(Role::Tank)},                     // Minor Defense
    {3825, 3593, Slot::Guardian, 25, ALL_ROLES},                       // Fortitude
    {2458, 2378, Slot::Guardian, 2, ALL_ROLES},                        // Minor Fortitude
    {3388, 3222, Slot::Guardian, 15, PHYSICAL},                        // Strong Troll's Blood
    {3382, 3219, Slot::Guardian, 1, PHYSICAL},                         // Weak Troll's Blood
    {20749, 0, Slot::Weapon, 45, R(Role::Caster)},                     // Brilliant Wizard Oil
    {20750, 0, Slot::Weapon, 40, R(Role::Caster)},                     // Wizard Oil
    {20746, 0, Slot::Weapon, 30, R(Role::Caster)},                     // Lesser Wizard Oil
    {20748, 0, Slot::Weapon, 45, MAGIC},                               // Brilliant Mana Oil
    {20747, 0, Slot::Weapon, 40, MAGIC},                               // Lesser Mana Oil
    {20745, 0, Slot::Weapon, 20, MAGIC},                               // Minor Mana Oil
    {20744, 0, Slot::Weapon, 5, R(Role::Caster)},                      // Minor Wizard Oil
};

inline bool Fits(Entry const& entry, Slot slot, std::uint8_t roles, std::uint32_t level)
{
    return entry.slot == slot && (entry.roles & roles) && level >= entry.level;
}

// The item to use for a slot: the best one already carried, else the best one the bank holds; 0 when neither.
template <typename Carried, typename Banked>
std::uint32_t Pick(Slot slot, std::uint8_t roles, std::uint32_t level, Carried carried, Banked banked)
{
    for (Entry const& entry : ENTRIES)
        if (Fits(entry, slot, roles, level) && carried(entry.item))
            return entry.item;
    for (Entry const& entry : ENTRIES)
        if (Fits(entry, slot, roles, level) && banked(entry.item))
            return entry.item;
    return 0;
}

inline std::uint32_t WantedCount(Slot slot) { return slot == Slot::Weapon ? 1 : 2; }
}  // namespace CompanionElixir

#endif
