/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_DEMAND_RECONCILE_LOGIC_H
#define PLAYERBOTS_COMPANION_DEMAND_RECONCILE_LOGIC_H

#include <algorithm>
#include <cstdint>
#include <limits>
#include <string>

// Pure C++17 guild demand reconciliation logic (Issue #51).
// Reconciles actual requester need, learned crafter recipe capability, guild bank stock,
// open/claimed work orders, and active in-flight gatherer runs so native synthetic social
// orders and multi-gatherer bank-request runs do not create duplicates or oversupply.
namespace CompanionDemandReconcile
{
inline std::uint32_t SaturatingAddU32(std::uint32_t a, std::uint32_t b)
{
    std::uint64_t const sum = static_cast<std::uint64_t>(a) + static_cast<std::uint64_t>(b);
    return sum > std::numeric_limits<std::uint32_t>::max() ? std::numeric_limits<std::uint32_t>::max()
                                                           : static_cast<std::uint32_t>(sum);
}

enum class DemandOrigin : std::uint8_t
{
    ACTUAL_NEED = 0,
    SYNTHETIC_SOCIAL = 1,
};

struct WorkOrderCandidate
{
    std::uint32_t requesterGuid = 0;
    std::uint32_t itemEntry = 0;
    std::uint32_t templateQty = 0;
    std::uint32_t requesterHeldQty = 0;        // bags + personal bank
    std::uint32_t guildBankStock = 0;          // current guild bank stock of itemEntry
    std::uint32_t openOrClaimedForItem = 0;    // remaining qty across open/claimed orders for itemEntry
    bool requesterHasOpenOrder = false;
    bool otherCrafterKnowsRecipe = false;      // verified learned recipe on another online guildmate
    DemandOrigin origin = DemandOrigin::SYNTHETIC_SOCIAL;
};

struct WorkOrderDecision
{
    bool allow = false;
    std::uint32_t adjustedQty = 0;
    DemandOrigin origin = DemandOrigin::SYNTHETIC_SOCIAL;
    std::string reason;
};

inline WorkOrderDecision EvaluateWorkOrderCandidate(WorkOrderCandidate const& cand)
{
    WorkOrderDecision out;
    out.origin = cand.origin;

    if (cand.requesterGuid == 0 || cand.itemEntry == 0 || cand.templateQty == 0)
    {
        out.reason = "invalid_candidate";
        return out;
    }
    if (cand.requesterHasOpenOrder)
    {
        out.reason = "requester_already_has_order";
        return out;
    }
    if (cand.openOrClaimedForItem > 0)
    {
        out.reason = "duplicate_open_order";
        return out;
    }
    if (cand.requesterHeldQty >= cand.templateQty)
    {
        out.reason = "requester_already_stocked";
        return out;
    }
    if (cand.guildBankStock >= cand.templateQty)
    {
        out.reason = "bank_already_stocked";
        return out;
    }
    std::uint32_t const combinedStock = SaturatingAddU32(cand.requesterHeldQty, cand.guildBankStock);
    if (combinedStock >= cand.templateQty)
    {
        out.reason = "combined_stock_sufficient";
        return out;
    }
    if (!cand.otherCrafterKnowsRecipe)
    {
        out.reason = "no_capable_crafter";
        return out;
    }

    out.allow = true;
    out.adjustedQty = cand.templateQty - combinedStock;
    out.reason = (cand.origin == DemandOrigin::SYNTHETIC_SOCIAL) ? "synthetic_social_need" : "actual_need";
    return out;
}

inline std::string TagSyntheticSocialStory(std::string const& baseStory)
{
    if (baseStory.rfind("[Social] ", 0) == 0)
        return baseStory;
    return "[Social] " + baseStory;
}

struct GatherDemandInput
{
    std::uint32_t itemEntry = 0;            // requested item (e.g. Copper Bar)
    std::uint32_t gatherItem = 0;           // raw gatherable (e.g. Copper Ore)
    std::uint32_t minCount = 0;             // guild bank reserve target
    std::uint32_t bankStockTarget = 0;      // current guild bank stock of itemEntry
    std::uint32_t bankStockRaw = 0;         // current guild bank stock of gatherItem
    std::uint32_t inFlightGatherQty = 0;    // planned net qty of other guild-request gatherers for gatherItem
    std::uint32_t openOrderDemandQty = 0;   // additional demand from open/claimed guild work orders (never supply!)
    std::uint32_t botHeldQty = 0;           // qty this gatherer already holds in bags
    std::uint32_t maxBatchSize = 0;         // per-bot bag/config batch cap
};

struct GatherDemandDecision
{
    bool shouldGather = false;
    std::uint32_t targetCount = 0;   // total bag count this bot should reach (botHeldQty + bounded deficit)
    std::uint32_t deficit = 0;       // remaining guild deficit after bank + in-flight + held
    std::string reason;
};

inline GatherDemandDecision ReconcileGatherDemand(GatherDemandInput const& in)
{
    GatherDemandDecision out;
    if (in.gatherItem == 0 || in.minCount == 0 || in.maxBatchSize == 0)
    {
        out.reason = "invalid_request";
        return out;
    }

    std::uint32_t const effectiveDemand = SaturatingAddU32(in.minCount, in.openOrderDemandQty);
    std::uint32_t const bankTotal =
        (in.itemEntry != 0 && in.itemEntry != in.gatherItem)
            ? SaturatingAddU32(in.bankStockTarget, in.bankStockRaw)
            : in.bankStockRaw;

    std::uint32_t const effectiveSupply =
        SaturatingAddU32(SaturatingAddU32(bankTotal, in.inFlightGatherQty), in.botHeldQty);

    if (effectiveSupply >= effectiveDemand)
    {
        out.reason = "supply_sufficient";
        return out;
    }

    out.deficit = effectiveDemand - effectiveSupply;
    std::uint32_t const desiredBagTotal = std::min(in.maxBatchSize, SaturatingAddU32(in.botHeldQty, out.deficit));
    if (desiredBagTotal <= in.botHeldQty)
    {
        out.reason = "batch_cap_reached";
        return out;
    }

    out.shouldGather = true;
    out.targetCount = desiredBagTotal;
    out.reason = "guild_deficit";
    return out;
}

}   // namespace CompanionDemandReconcile

#endif
