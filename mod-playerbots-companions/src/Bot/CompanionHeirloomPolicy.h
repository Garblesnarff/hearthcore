/*
 * Pure C++17 slot-aware heirloom preservation & reevaluation policy (Issue #36).
 *
 * No AzerothCore dependencies so this header compiles and runs directly in standalone C++17 unit tests
 * as well as inside CompanionBotMgr and EquipAction.
 */
#ifndef HEARTHCORE_COMPANION_HEIRLOOM_POLICY_H
#define HEARTHCORE_COMPANION_HEIRLOOM_POLICY_H

#include <cstdint>
#include <limits>
#include <vector>

namespace CompanionHeirloomPolicy
{
struct PolicyConfig
{
    // Minimum character level at which an owner-authorized heirloom upgrade may be considered.
    // 0 disables threshold reevaluation permanently.
    uint32_t reevalLevel = 60;
    // Owner opt-in gate: default false preserves owner-designated heirlooms & enchants through leveling.
    bool allowUpgradeAtThreshold = false;
    // Minimum score margin (%) above the heirloom's score required to treat an item as a genuine upgrade.
    float upgradeMarginPct = 15.0f;
};

struct SlotState
{
    uint8_t slot = 0;
    bool occupied = false;
    bool isHeirloom = false;
    bool isWeapon = false;
    float score = 0.0f;
};

struct TransitionDecision
{
    bool allowed = false;
    uint8_t chosenSlot = 255;
    bool replacesHeirloom = false;
    bool blockedByIndirectDisplacement = false;
};

inline constexpr uint8_t SLOT_OFFHAND = 16;

// Returns true if the heirloom currently in `slot` may be replaced under `cfg`.
// Non-heirlooms and empty slots are always replaceable by this policy (native CanEquipItem still governs legality).
inline bool CanReplaceSlot(SlotState const& slot, uint32_t playerLevel, float newScore,
                           bool tankShieldOffhandException, PolicyConfig const& cfg)
{
    if (!slot.occupied || !slot.isHeirloom)
        return true;
    // Tank shield rule: a shield may replace a weapon (even an heirloom) strictly in the off hand.
    if (tankShieldOffhandException && slot.slot == SLOT_OFFHAND && slot.isWeapon)
        return true;
    if (!cfg.allowUpgradeAtThreshold || cfg.reevalLevel == 0 || playerLevel < cfg.reevalLevel)
        return false;
    if (newScore <= 0.0f)
        return false;
    float const margin = cfg.upgradeMarginPct < 0.0f ? 0.0f : cfg.upgradeMarginPct;
    float const required = slot.score * (1.0f + margin / 100.0f);
    return newScore > slot.score && newScore >= required;
}

// Evaluates a legal equipment transition across candidate slots (e.g. FINGER1/FINGER2, TRINKET1/TRINKET2,
// MAINHAND/OFFHAND) plus an optional indirectly displaced slot (e.g. OFFHAND when equipping a non-TG 2H weapon).
//
// Preference order among legal replaceable slots:
//   1. First empty slot
//   2. Lowest-scoring non-heirloom slot (when `requireScoreUpgrade` is false, or `newScore > slot.score`)
//   3. Lowest-scoring replaceable heirloom slot (only if authorized by CanReplaceSlot)
inline TransitionDecision EvaluateTransition(std::vector<SlotState> const& candidates,
                                             SlotState const* indirectDisplaced,
                                             uint32_t playerLevel,
                                             float newScore,
                                             bool tankShieldOffhandException,
                                             bool requireScoreUpgrade,
                                             PolicyConfig const& cfg)
{
    TransitionDecision out;
    if (candidates.empty())
        return out;

    // Guard indirect displacement first (e.g., equipping a 2H weapon into MAINHAND unequips OFFHAND).
    if (indirectDisplaced && indirectDisplaced->occupied && indirectDisplaced->isHeirloom)
    {
        if (!CanReplaceSlot(*indirectDisplaced, playerLevel, newScore, false, cfg))
        {
            out.blockedByIndirectDisplacement = true;
            return out;
        }
    }

    // 1. Prefer any empty legal candidate slot immediately.
    for (SlotState const& s : candidates)
    {
        if (!s.occupied)
        {
            out.allowed = true;
            out.chosenSlot = s.slot;
            out.replacesHeirloom = false;
            return out;
        }
    }

    // 2. Next prefer the lowest-scoring non-heirloom slot.
    bool foundNonHeirloom = false;
    uint8_t bestNonHeirloomSlot = 255;
    float bestNonHeirloomScore = std::numeric_limits<float>::max();
    for (SlotState const& s : candidates)
    {
        if (s.isHeirloom)
            continue;
        if (requireScoreUpgrade && !(newScore > s.score))
            continue;
        if (s.score < bestNonHeirloomScore)
        {
            bestNonHeirloomScore = s.score;
            bestNonHeirloomSlot = s.slot;
            foundNonHeirloom = true;
        }
    }
    if (foundNonHeirloom)
    {
        out.allowed = true;
        out.chosenSlot = bestNonHeirloomSlot;
        out.replacesHeirloom = false;
        return out;
    }

    // 3. Finally, consider replaceable heirloom slots (tank shield exception or threshold-authorized upgrade).
    bool foundHeirloom = false;
    uint8_t bestHeirloomSlot = 255;
    float bestHeirloomScore = std::numeric_limits<float>::max();
    for (SlotState const& s : candidates)
    {
        if (!s.isHeirloom)
            continue;
        if (!CanReplaceSlot(s, playerLevel, newScore, tankShieldOffhandException, cfg))
            continue;
        if (s.score < bestHeirloomScore)
        {
            bestHeirloomScore = s.score;
            bestHeirloomSlot = s.slot;
            foundHeirloom = true;
        }
    }
    if (foundHeirloom)
    {
        out.allowed = true;
        out.chosenSlot = bestHeirloomSlot;
        out.replacesHeirloom = true;
        return out;
    }

    return out;
}

}  // namespace CompanionHeirloomPolicy

#endif  // HEARTHCORE_COMPANION_HEIRLOOM_POLICY_H
