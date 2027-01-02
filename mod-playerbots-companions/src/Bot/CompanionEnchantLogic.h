/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_ENCHANT_LOGIC_H
#define PLAYERBOTS_COMPANION_ENCHANT_LOGIC_H

#include <cstdint>
#include <vector>

// Pure C++17 decision rules for Companion Enchanting self-enchanting and Disenchanting (PR #293).
// Zero AzerothCore header dependencies so CompanionCraft.cpp and standalone native unit tests execute
// the exact same safety rules.
namespace CompanionEnchantLogic
{
inline constexpr std::uint32_t ITEM_QUALITY_UNCOMMON_VAL = 2;
inline constexpr std::uint32_t DEFAULT_MAX_DISENCHANTS_PER_SESSION = 10;
inline constexpr std::uint32_t DEFAULT_MAX_OBSOLETE_BOE_REQ_LEVEL = 14;
inline constexpr std::uint32_t DEFAULT_MIN_BOE_DE_MAIL_BATCH = 3;

enum class BoEDisenchantRoute : std::uint8_t
{
    Keep = 0,
    DisenchantSelf = 1,
    MailToEnchanter = 2,
};

struct BoEDisenchantRouteInput
{
    bool featureEnabled = false;       // AiPlayerbot.Companion.Enchanting.Disenchant (default OFF)
    bool isArmorOrWeapon = false;
    std::uint32_t quality = 0;         // Must be ITEM_QUALITY_UNCOMMON (2); never Blue/Epic
    bool isBoE = false;                // !isSoulbound && Bonding == BIND_WHEN_EQUIPPED
    bool isEquipped = false;
    bool isQuestItem = false;
    bool isProtected = false;          // EvaluateProtection().action != DEFER_TO_ORDINARY or !allowDisenchant
    bool isPlannedMaterial = false;
    std::uint32_t permEnchantId = 0;
    std::uint32_t maxCount = 0;        // Unique items never DE'd
    std::uint32_t disenchantId = 0;
    std::uint32_t requiredLevel = 0;
    std::uint32_t maxObsoleteReqLevel = DEFAULT_MAX_OBSOLETE_BOE_REQ_LEVEL;
    std::uint32_t guildBankStock = 0;  // Existing copies in guild bank
    bool senderCanDisenchant = false;  // Sender has SKILL_ENCHANTING >= reqDisenchantSkill (prevents mail ping-pong)
};

// Decides whether an unwanted uncommon BoE armor/weapon should be disenchanted directly by an enchanter,
// mailed to a guild enchanter for disenchanting, or kept.
// - Never routes when Disenchant is off, for non-green (white/blue/epic), enchanted, unique, soulbound, or protected items.
// - Only routes BoE greens that are obsolete (requiredLevel <= maxObsoleteReqLevel) OR already stocked in guild bank (>= 1).
// - Enchanters who can DE the item themselves ALWAYS get DisenchantSelf (never MailToEnchanter -> zero ping-pong).
inline BoEDisenchantRoute DecideBoEDisenchantRoute(BoEDisenchantRouteInput const& in)
{
    if (!in.featureEnabled || !in.isArmorOrWeapon || in.quality != ITEM_QUALITY_UNCOMMON_VAL || !in.isBoE)
        return BoEDisenchantRoute::Keep;
    if (in.isEquipped || in.isQuestItem || in.isProtected || in.isPlannedMaterial)
        return BoEDisenchantRoute::Keep;
    if (in.permEnchantId != 0 || in.maxCount > 0 || in.disenchantId == 0)
        return BoEDisenchantRoute::Keep;
    bool const obsolete = (in.requiredLevel <= in.maxObsoleteReqLevel) || (in.guildBankStock >= 1u);
    if (!obsolete)
        return BoEDisenchantRoute::Keep;
    return in.senderCanDisenchant ? BoEDisenchantRoute::DisenchantSelf : BoEDisenchantRoute::MailToEnchanter;
}

struct DisenchantCandidate
{
    bool featureEnabled = false;       // AiPlayerbot.Companion.Enchanting.Disenchant (default OFF)
    bool classifiedAsSell = false;     // CompanionBrain::ClassifyItem == SELL (never KEEP/BANK/order/mail/upgrade)
    bool isSoulbound = false;
    bool isEquipped = false;
    std::uint32_t quality = 0;         // Must be ITEM_QUALITY_UNCOMMON (2)
    bool isArmorOrWeapon = false;
    std::uint32_t disenchantId = 0;    // proto->DisenchantID != 0
    std::uint32_t reqDisenchantSkill = 0;
    std::uint32_t enchantSkill = 0;
    bool isQuestItem = false;          // StartQuest != 0 or Bonding == BIND_QUEST_ITEM
    std::uint32_t maxCount = 0;        // proto->MaxCount (Unique items have maxCount > 0 and are never DE'd)
    bool isPlannedMaterial = false;
    std::uint32_t sessionDisenchants = 0;
    std::uint32_t maxPerSession = DEFAULT_MAX_DISENCHANTS_PER_SESSION;
};

// Returns true ONLY when an item is strictly safe to disenchant:
// - Disenchant feature switch is explicitly enabled.
// - CompanionBrain::ClassifyItem already classified the item as SELL (vendor trash), protecting
//   work-order deliveries, commissioned gear, mail-received items, owner-protected items, upgrades,
//   enchanted items, and BoE greens kept for other companions.
// - Unequipped, non-unique (maxCount == 0), non-quest, uncommon armor/weapon within skill.
//   (Note: ClassifyItem == SELL only fires for already-obsolete, non-upgrade, non-enchanted,
//   non-refundable soulbound greens about to be vendored, so soulbound is expected and safe.)
// - Within the per-session disenchant cap.
inline bool CanDisenchantItem(DisenchantCandidate const& c)
{
    if (!c.featureEnabled || !c.classifiedAsSell)
        return false;
    if (c.isEquipped || c.isQuestItem || c.isPlannedMaterial)
        return false;
    if (c.maxCount > 0)
        return false;
    if (c.quality != ITEM_QUALITY_UNCOMMON_VAL || !c.isArmorOrWeapon)
        return false;
    if (c.disenchantId == 0 || c.reqDisenchantSkill > c.enchantSkill)
        return false;
    if (c.maxPerSession == 0 || c.sessionDisenchants >= c.maxPerSession)
        return false;
    return true;
}

struct EnchantSlotCandidate
{
    std::uint8_t slot = 0;
    bool fitsSpell = false;
    std::uint32_t currentPermEnchantId = 0;
    bool isSelfAppliedEnchant = false;
};

// Picks the safest equipped slot for a self-enchant leveling cast.
// Returns the chosen slot index, or -1 if no eligible slot exists:
// - Requires AiPlayerbot.Companion.Enchanting.SelfEnchant to be explicitly enabled.
// - Pass 1: prefers any fitting slot with NO existing permanent enchant (currentPermEnchantId == 0).
// - Pass 2: only re-enchants a slot whose current permanent enchant was applied by this bot for leveling.
// - NEVER overwrites a guild/player/better permanent enchant.
inline int PickSelfEnchantSlot(bool featureEnabled, std::vector<EnchantSlotCandidate> const& slots)
{
    if (!featureEnabled)
        return -1;
    for (EnchantSlotCandidate const& s : slots)
        if (s.fitsSpell && s.currentPermEnchantId == 0)
            return static_cast<int>(s.slot);
    for (EnchantSlotCandidate const& s : slots)
        if (s.fitsSpell && s.currentPermEnchantId != 0 && s.isSelfAppliedEnchant)
            return static_cast<int>(s.slot);
    return -1;
}
}  // namespace CompanionEnchantLogic

#endif
