/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_BANK_PICKUP_LOGIC_H
#define PLAYERBOTS_COMPANION_BANK_PICKUP_LOGIC_H

#include <cstdint>
#include <string_view>

// Pure rules for what a companion takes from the guild bank, and what the organizer may never pull out to vendor.
// No AzerothCore headers, so a standalone C++17 test compiles it. Numbers are the 3.3.5a item_template values.
namespace CompanionBankPickup
{
inline constexpr std::uint32_t CLASS_CONSUMABLE = 0;
inline constexpr std::uint32_t CLASS_CONTAINER = 1;
inline constexpr std::uint32_t CLASS_WEAPON = 2;
inline constexpr std::uint32_t CLASS_ARMOR = 4;
inline constexpr std::uint32_t CLASS_PROJECTILE = 6;
inline constexpr std::uint32_t CLASS_RECIPE = 9;
inline constexpr std::uint32_t SUBCLASS_GENERAL_BAG = 0;
inline constexpr std::uint32_t QUALITY_UNCOMMON = 2;

// Per bank visit, so one companion does not empty the bank before the others arrive.
inline constexpr std::uint32_t MAX_RECIPES_PER_VISIT = 5;
inline constexpr std::uint32_t MAX_BAGS_PER_VISIT = 2;
inline constexpr std::uint32_t MAX_GEAR_PER_VISIT = 2;
// Supplies: a companion tops up to these counts and no further.
inline constexpr std::uint32_t POTION_TARGET = 5;           // healing and mana potions, each
inline constexpr std::uint32_t AMMO_REFILL_BELOW = 500;
inline constexpr std::uint32_t AMMO_TARGET = 1000;
inline constexpr std::uint32_t MAX_POTIONS_PER_VISIT = 4;   // withdrawals, not items
inline constexpr std::uint32_t MAX_AMMO_PER_VISIT = 5;
inline constexpr std::uint32_t MAX_TOOLS_PER_VISIT = 2;
// A pickup raises the bank duty at most this often, so a refused withdrawal (rank daily limit) cannot loop.
inline constexpr std::uint32_t RETRY_SECONDS = 1800;
// Armor-type precedence window (#308 N6): a guildmate blocks the empty-slot lower-armor fallback only when
// RequiredLevel <= guildmateLevel <= RequiredLevel + 8 (so high-level guildmates never lock out low-level pieces).
inline constexpr std::uint32_t ARMOR_PRECEDENCE_LEVEL_WINDOW = 8;

inline bool GuildmateLevelInArmorWindow(std::uint32_t guildmateLevel, std::uint32_t requiredLevel)
{
    return guildmateLevel >= requiredLevel && guildmateLevel <= requiredLevel + ARMOR_PRECEDENCE_LEVEL_WINDOW;
}

enum class Kind : std::uint8_t
{
    None = 0,
    Recipe = 1,
    Bag = 2,
    Gear = 3,
    Potion = 4,
    Ammo = 5,
    Tool = 6,
    Glyph = 7,
};

enum class Potion : std::uint8_t
{
    None = 0,
    Healing = 1,
    Mana = 2,
};

// Owner deposits of these are never vendored by the organizer, whatever the stock limit says. Ammunition and
// profession tools stay too, because companions take them from the bank. Consumables (potions, oils, poisons, food,
// bandages) are guild supplies and are never vendored either.
inline bool NeverPurge(std::uint32_t itemClass, std::uint32_t quality, bool isTool = false)
{
    if (isTool || itemClass == CLASS_CONSUMABLE || itemClass == CLASS_CONTAINER || itemClass == CLASS_RECIPE || itemClass == CLASS_PROJECTILE)
        return true;
    return (itemClass == CLASS_WEAPON || itemClass == CLASS_ARMOR) && quality >= QUALITY_UNCOMMON;
}

struct Candidate
{
    std::uint32_t itemClass = 0;
    std::uint32_t subClass = 0;
    bool canUse = false;          // class, race, level, skill rank and required spell all pass
    bool alreadyHolds = false;    // a copy is equipped or in the bags
    bool teachesSpell = false;    // recipe has a learn spell
    bool knowsSpell = false;
    bool emptyBagSlot = false;
    bool biggerBag = false;       // larger than the smallest equipped general bag
    bool isUpgrade = false;       // item usage says equip / replace
    bool equipAllowed = false;    // companion equip rules (heirlooms, armor type)
    bool isArmorFallback = false; // true when equipAllowed passed only via empty-slot lower-armor fallback (#308 N6)
    bool preferredGuildmateCanUse = false; // true when a guild companion whose armor list holds this type can use it
    bool isGlyph = false;
    bool glyphFits = false;       // a matching glyph slot is unlocked and empty
    bool isTool = false;          // a tool one of its professions needs
    Potion potion = Potion::None;
    bool usesMana = false;
    bool ammoFits = false;        // matches the equipped ranged weapon (hunters)
    std::uint32_t carried = 0;    // potions of that kind, matching ammo, or tools of that kind already carried
};

inline Kind Decide(Candidate const& c)
{
    if (!c.canUse)
        return Kind::None;
    if (c.isTool)
        return c.carried == 0 ? Kind::Tool : Kind::None;
    if (c.isGlyph)
        return c.glyphFits && !c.alreadyHolds ? Kind::Glyph : Kind::None;
    if (c.potion != Potion::None)
    {
        if (c.potion == Potion::Mana && !c.usesMana)
            return Kind::None;
        return c.carried < POTION_TARGET ? Kind::Potion : Kind::None;
    }
    if (c.itemClass == CLASS_PROJECTILE)
        return c.ammoFits && c.carried < AMMO_REFILL_BELOW ? Kind::Ammo : Kind::None;
    if (c.alreadyHolds)
        return Kind::None;
    if (c.itemClass == CLASS_RECIPE)
        return c.teachesSpell && !c.knowsSpell ? Kind::Recipe : Kind::None;
    if (c.itemClass == CLASS_CONTAINER)
        return c.subClass == SUBCLASS_GENERAL_BAG && (c.emptyBagSlot || c.biggerBag) ? Kind::Bag : Kind::None;
    if (c.itemClass == CLASS_WEAPON || c.itemClass == CLASS_ARMOR)
    {
        if (c.itemClass == CLASS_ARMOR && c.isArmorFallback && c.preferredGuildmateCanUse)
            return Kind::None;
        return c.isUpgrade && c.equipAllowed ? Kind::Gear : Kind::None;
    }
    return Kind::None;
}

// Guild tax: a companion hands the guild bank whatever it holds above keepGold, in lumps of at least 1 gold.
// keepGold 0 turns the tax off. Amounts in copper.
inline constexpr std::uint32_t COPPER_PER_GOLD = 10000;
inline constexpr std::uint32_t TAX_VISIT_GOLD = 10;   // this much due is a reason to visit the bank
inline std::uint32_t TaxDue(std::uint32_t money, std::uint32_t keepGold)
{
    std::uint64_t const keep = static_cast<std::uint64_t>(keepGold) * COPPER_PER_GOLD;
    if (!keepGold || money < keep + COPPER_PER_GOLD)
        return 0;
    return static_cast<std::uint32_t>(money - keep);
}

// Who clears the guild bank (merge, sort, sell surplus): the named companion, or any companion when none is named.
inline bool IsClearer(std::string_view clearer, std::string_view bot) { return clearer.empty() || clearer == bot; }

// Personal bank storage. Surplus crafting supplies are stored, never sold; they come back out when the guild bank
// has less than one stack, or the owner is short of a reagent of its own recipes.
inline bool StashComesBack(std::uint32_t guildStock, std::uint32_t maxStack, bool ownReagent, std::uint32_t carried)
{
    if (carried >= maxStack)
        return false;
    return ownReagent ? carried == 0 : guildStock < maxStack;
}

// How many items of one bank stack to take, once Decide chose a kind.
inline std::uint32_t TakeCount(Kind kind, std::uint32_t carried, std::uint32_t inSlot)
{
    std::uint32_t want = 1;
    if (kind == Kind::Potion)
        want = carried < POTION_TARGET ? POTION_TARGET - carried : 0;
    else if (kind == Kind::Ammo)
        want = carried < AMMO_TARGET ? AMMO_TARGET - carried : 0;
    else if (kind == Kind::None)
        want = 0;
    return want < inSlot ? want : inSlot;
}
}  // namespace CompanionBankPickup

#endif
