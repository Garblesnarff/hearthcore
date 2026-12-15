/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_HUNTER_AMMO_LOGIC_H
#define PLAYERBOTS_COMPANION_HUNTER_AMMO_LOGIC_H

#include <cstdint>

// Pure C++17 decision rules for Hunter companion ammo restock (PR #303).
// Two-tier need prevents starving a Hunter out of ammo while avoiding needless cross-zone interrupts
// or infinite vendor loops when broke or bags are full.
namespace CompanionHunterAmmo
{
inline constexpr std::uint32_t kUrgentBelow = 100;
inline constexpr std::uint32_t kNormalBelow = 250;
inline constexpr std::uint32_t kTopUpTarget = 1000;
inline constexpr std::uint32_t kMinCopperGate = 20;
inline constexpr std::uint32_t kFailCooldownSec = 1800;

inline constexpr float kUrgentNeed = 160.0f;
inline constexpr float kNormalNeed = 90.0f;
inline constexpr float kFallbackNeed = 75.0f;

struct AmmoNeedInput
{
    bool isHunter = false;
    bool inDungeonOrCoop = false;
    std::uint32_t moneyCopper = 0;
    std::uint32_t haveAmmo = 0;
    bool hasMatchingWeapon = false;
    bool hasRoomForStack = false;
    std::uint32_t nowSec = 0;
    std::uint32_t lastBuyFailSec = 0;
};

struct AmmoNeedDecision
{
    bool needsAmmo = false;
    bool urgent = false;
    float need = 0.0f;
    bool ignoreTravelPenalty = false;
};

inline AmmoNeedDecision EvaluateAmmoNeed(AmmoNeedInput const& in)
{
    if (!in.isHunter || in.inDungeonOrCoop || !in.hasMatchingWeapon || !in.hasRoomForStack)
        return {};
    if (in.moneyCopper < kMinCopperGate || in.haveAmmo >= kNormalBelow)
        return {};

    // Recent failed ammo purchase (insufficient funds for 1 stack, vendor couldn't sell, or full bags):
    // fall back to non-urgent need with travel penalty so the bot can gather/quest to earn gold instead of looping.
    bool const inFailCooldown =
        (in.lastBuyFailSec > 0 && in.nowSec >= in.lastBuyFailSec && (in.nowSec - in.lastBuyFailSec) < kFailCooldownSec);
    if (inFailCooldown)
        return {true, false, kFallbackNeed, false};

    if (in.haveAmmo < kUrgentBelow)
        return {true, true, kUrgentNeed, true};

    return {true, false, kNormalNeed, false};
}

// Only count an ammo purchase as failed when the bot wanted ammo AND the visited vendor
// actually sells matching ammo, yet 0 rounds were bought (e.g. out of money or no room).
// A non-ammo general vendor visited to sell junk must NOT trigger the ammo-failure cooldown.
inline bool DidAmmoPurchaseFail(bool wantedAmmo, bool vendorSellsMatchingAmmo, std::uint32_t ammoBought)
{
    return wantedAmmo && vendorSellsMatchingAmmo && ammoBought == 0;
}
}  // namespace CompanionHunterAmmo

#endif
