/*
 * This file is part of the mod-playerbots-companions module for AzerothCore. See AUTHORS file for
 * Copyright information; released under GNU GPL v2 license, redistribute/modify under version 2 of
 * the License, or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_QUEST_REWARD_LOGIC_H
#define PLAYERBOTS_COMPANION_QUEST_REWARD_LOGIC_H

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <unordered_map>
#include <vector>

// Pure C++17 deterministic quest reward gear-utility & prerequisite-chain scoring (Issue #50).
//
// Calibrated alongside XP (0..30), gold (0..25), reputation, and completionist (0..30) in
// CompanionQuest::QuestValue:
//   - Vendor fallback: capped at 15.0 (preserves existing behavior for non-upgrade rewards).
//   - Gear utility: capped at 18.0; avoids double-counting vendor + gear on the same item, and
//     deduplicates multiple rewards competing for the same single equipment slot.
//   - Prerequisite chain unlock: capped at 6.0 (2.0 base + 4.0 when follow-up has real gear utility).
//   - Combined reward total: capped at 25.0 so gear/chain utility complements rather than swamps XP/gold/rep.
namespace CompanionQuestRewardLogic
{
static constexpr float MAX_VENDOR_SCORE = 15.0f;
static constexpr float MAX_GEAR_UTILITY_SCORE = 18.0f;
static constexpr float MAX_CHAIN_UNLOCK_SCORE = 6.0f;
static constexpr float MAX_TOTAL_REWARD_SCORE = 25.0f;
static constexpr float NEXT_BRACKET_SCALE = 0.55f;
static constexpr std::uint32_t NEXT_BRACKET_MAX_LEVEL_GAP = 5u;
static constexpr std::uint8_t SLOT_NONE = 255u;

// Effective item power: itemLevel + quality tier weight (Uncommon +8, Rare +12, Epic +16).
// Heirlooms (quality 7) scale with character level rather than their placeholder template ItemLevel (~1).
inline std::uint32_t EffectiveItemPower(std::uint32_t itemLevel, std::uint32_t quality, std::uint32_t botLevel)
{
    if (quality == 7u) // ITEM_QUALITY_HEIRLOOM
    {
        std::uint32_t const scaledIlvl = std::max<std::uint32_t>(itemLevel, botLevel + 10u);
        return scaledIlvl + 16u;
    }
    if (itemLevel == 0 && quality == 0)
        return 0u;
    return itemLevel + quality * 4u;
}

struct RewardItemEval
{
    std::uint32_t itemId = 0;
    std::uint32_t sellPriceCopper = 0;
    std::uint32_t itemLevel = 0;
    std::uint32_t quality = 0;            // 0=Poor, 1=Common, 2=Uncommon, 3=Rare, 4=Epic, 7=Heirloom
    std::uint32_t requiredLevel = 0;
    std::uint32_t botLevel = 1;
    std::uint8_t targetEquipSlot = SLOT_NONE; // resolved candidate slot (weakest for dual slots)
    bool isEquippableGear = false;        // excludes shirts (INVTYPE_BODY) and tabards (INVTYPE_TABARD)
    bool isBag = false;
    std::uint32_t bagSlots = 0;
    std::uint32_t smallestEquippedBagSlots = 0;
    bool alreadyOwned = false;            // already equipped or in bags/bank
    bool slotProtected = false;           // protected by heirloom policy (#36) or tank shield policy
    bool usableNow = false;               // usable at current level & proficiencies
    bool usableNextBracket = false;       // requiredLevel in (botLevel, min(botLevel + 5, capLevel)]
    std::uint32_t currentSlotItemLevel = 0; // 0 if slot is empty
    std::uint32_t currentSlotQuality = 0;
};

struct QuestRewardScoreInput
{
    bool alreadyCompleted = false;        // true if quest was already rewarded (no one-time gear/chain bonus)
    bool unlocksFollowupQuest = false;    // eligible, unrewarded follow-up quest exists
    float followupUtilityHint = 0.0f;     // bounded [0..1] hint when follow-up offers real gear utility
    std::vector<RewardItemEval> fixedRewards;
    std::vector<RewardItemEval> choiceRewards;
};

struct QuestRewardScoreResult
{
    float vendorScore = 0.0f;
    float gearUtilityScore = 0.0f;
    float chainUnlockScore = 0.0f;
    float totalScore = 0.0f;
    int bestChoiceIndex = -1;
};

inline float ComputeSingleItemGearUtility(RewardItemEval const& item)
{
    if (item.alreadyOwned || item.slotProtected)
        return 0.0f;

    if (item.isBag)
    {
        if (item.bagSlots > item.smallestEquippedBagSlots)
        {
            float const delta = static_cast<float>(item.bagSlots - item.smallestEquippedBagSlots);
            return std::min<float>(12.0f, delta * 2.0f);
        }
        return 0.0f;
    }

    if (!item.isEquippableGear || (!item.usableNow && !item.usableNextBracket))
        return 0.0f;

    std::uint32_t const newPower = EffectiveItemPower(item.itemLevel, item.quality, item.botLevel);
    std::uint32_t const curPower = EffectiveItemPower(item.currentSlotItemLevel, item.currentSlotQuality, item.botLevel);
    if (newPower <= curPower)
        return 0.0f;

    float const delta = static_cast<float>(newPower - curPower);
    float score = std::min<float>(MAX_GEAR_UTILITY_SCORE, 5.0f + delta * 0.75f);
    if (!item.usableNow && item.usableNextBracket)
        score *= NEXT_BRACKET_SCALE;
    return score;
}

inline QuestRewardScoreResult EvaluateQuestRewardUtility(QuestRewardScoreInput const& in)
{
    QuestRewardScoreResult out;

    float fixedVendor = 0.0f;
    // Track best gear utility per targetEquipSlot to avoid double-counting two rewards for the same slot.
    std::unordered_map<std::uint8_t, float> slotBestGear;
    float unslottedGear = 0.0f; // bags (at most one bag counted against smallestEquippedBagSlots)

    for (RewardItemEval const& item : in.fixedRewards)
    {
        float const v = std::min<float>(MAX_VENDOR_SCORE, static_cast<float>(item.sellPriceCopper) / 50.0f);
        float const g = in.alreadyCompleted ? 0.0f : ComputeSingleItemGearUtility(item);
        if (g > 0.0f)
        {
            if (item.isBag)
                unslottedGear = std::max(unslottedGear, g);
            else if (item.targetEquipSlot != SLOT_NONE)
                slotBestGear[item.targetEquipSlot] = std::max(slotBestGear[item.targetEquipSlot], g);
            else
                unslottedGear += g;
        }
        else
        {
            fixedVendor += v;
        }
    }

    float bestChoiceGain = -1.0f;
    float bestChoiceVendor = 0.0f;
    float bestChoiceGearDelta = 0.0f;
    for (std::size_t i = 0; i < in.choiceRewards.size(); ++i)
    {
        RewardItemEval const& item = in.choiceRewards[i];
        // Apply caps BEFORE comparing choices so uncapped vendor values never beat real upgrades.
        float const vCapped = std::min<float>(MAX_VENDOR_SCORE, static_cast<float>(item.sellPriceCopper) / 50.0f);
        float const gRaw = in.alreadyCompleted ? 0.0f : ComputeSingleItemGearUtility(item);
        float gIncremental = 0.0f;
        if (gRaw > 0.0f)
        {
            if (item.isBag)
                gIncremental = std::max(0.0f, gRaw - unslottedGear);
            else if (item.targetEquipSlot != SLOT_NONE)
            {
                auto it = slotBestGear.find(item.targetEquipSlot);
                float const already = (it != slotBestGear.end()) ? it->second : 0.0f;
                gIncremental = std::max(0.0f, gRaw - already);
            }
            else
                gIncremental = gRaw;
        }

        float const choiceVal = (gIncremental > 0.0f) ? gIncremental : vCapped;
        if (out.bestChoiceIndex < 0 || choiceVal > bestChoiceGain)
        {
            out.bestChoiceIndex = static_cast<int>(i);
            bestChoiceGain = choiceVal;
            bestChoiceVendor = (gIncremental > 0.0f) ? 0.0f : vCapped;
            bestChoiceGearDelta = gIncremental;
        }
    }

    float fixedGearSum = unslottedGear;
    for (auto const& [slot, score] : slotBestGear)
        fixedGearSum += score;

    out.vendorScore = std::min<float>(MAX_VENDOR_SCORE, fixedVendor + bestChoiceVendor);
    out.gearUtilityScore = std::min<float>(MAX_GEAR_UTILITY_SCORE, fixedGearSum + bestChoiceGearDelta);

    if (!in.alreadyCompleted && in.unlocksFollowupQuest)
    {
        float const hint = std::clamp(in.followupUtilityHint, 0.0f, 1.0f);
        out.chainUnlockScore = std::min<float>(MAX_CHAIN_UNLOCK_SCORE, 2.0f + 4.0f * hint);
    }

    out.totalScore = std::min<float>(MAX_TOTAL_REWARD_SCORE,
                                     out.vendorScore + out.gearUtilityScore + out.chainUnlockScore);
    return out;
}
}  // namespace CompanionQuestRewardLogic

#endif
