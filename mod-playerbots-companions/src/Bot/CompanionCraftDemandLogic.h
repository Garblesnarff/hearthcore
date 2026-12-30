/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_CRAFT_DEMAND_LOGIC_H
#define PLAYERBOTS_COMPANION_CRAFT_DEMAND_LOGIC_H

#include <algorithm>
#include <cstdint>
#include <string>

// Pure C++17 separation of profession leveling from demand-driven production for capped and grey recipes
// (Issue #32). Zero AzerothCore dependencies so CompanionCraft.cpp and standalone native unit tests execute
// the exact same eligibility, batch-bounding, and priority rules.
namespace CompanionCraftDemandLogic
{
inline constexpr std::uint32_t GEAR_COMMISSION_DEMAND_GAP = 30;
inline constexpr std::uint32_t WORK_ORDER_DEMAND_GAP = 25;
inline constexpr std::uint32_t INTERMEDIATE_DEMAND_GAP = 20;

enum class CraftPurpose : std::uint8_t
{
    None = 0,
    SkillLeveling = 1,
    IntermediateForDemand = 2,
    WorkOrderProduction = 3,
    GearCommission = 4,
    SmeltForSmithing = 5,
};

struct RecipeDemandInput
{
    std::uint32_t skillGap = 0;            // 0 when profession is at rank/level cap
    bool isGrey = false;                   // true when recipe grants no skill-up
    bool isSmelting = false;               // Mining smelting recipe
    bool smithingHasGap = false;           // BS / JC / Eng has a skill gap (smelting feeds it)
    std::uint32_t gearOrderRemaining = 0;  // verified remaining qty on an eligible [Gear] commission
    std::uint32_t workOrderRemaining = 0;  // verified remaining qty on an eligible guild work order
    std::uint64_t boundOrderId = 0;        // exact work-order ID backing the demand (0 if none)
    bool isProposalBound = false;          // true if boundOrderId matches active AI order proposal
    std::uint32_t intermediateNeed = 0;    // reagent pieces needed by another eligible recipe
    std::uint32_t batchLimit = 10;         // configured Craft.BatchSize
    std::uint32_t outputPerCast = 1;       // exact native items produced per cast (>= 1)
    std::uint32_t intermediateRuns = 2;    // multiplier for intermediate runs when no skill-up
    bool isProfessionTool = false;         // true for profession tools (Runed Rods, Arclight Spanner, etc.)
    bool alreadyOwnsProduct = false;       // true when bot already owns >= 1 of product (bags or bank)
};

struct RecipeDemandDecision
{
    bool eligible = false;
    CraftPurpose purpose = CraftPurpose::None;
    bool keepWhenGrey = false;             // true iff production should finish even when recipe is grey
    std::uint32_t maxCrafts = 0;           // bounded number of casts to plan (never infinite)
    std::uint32_t effectiveGap = 0;        // skill gap or synthetic demand floor so need > 0
    std::uint64_t boundOrderId = 0;
    std::string rejectReason;              // non-empty when eligible == false
};

inline std::uint32_t CeilDivU32(std::uint32_t qty, std::uint32_t perCast)
{
    if (qty == 0)
        return 0;
    std::uint32_t const denom = perCast > 0 ? perCast : 1u;
    std::uint64_t const num = static_cast<std::uint64_t>(qty) + static_cast<std::uint64_t>(denom) - 1u;
    return static_cast<std::uint32_t>(num / denom);
}

inline RecipeDemandDecision EvaluateRecipeDemand(RecipeDemandInput const& in)
{
    RecipeDemandDecision dec;
    std::uint32_t const batch = std::max<std::uint32_t>(1u, in.batchLimit);
    std::uint32_t const perCast = std::max<std::uint32_t>(1u, in.outputPerCast);
    bool const noSkillUp = (in.skillGap == 0 || in.isGrey);

    // 1. Verified [Gear] commission: eligible even when capped or grey; strictly bounded to remaining qty when noSkillUp.
    if (in.gearOrderRemaining > 0)
    {
        dec.eligible = true;
        dec.purpose = CraftPurpose::GearCommission;
        dec.keepWhenGrey = true;
        dec.boundOrderId = in.boundOrderId;
        dec.effectiveGap = std::max<std::uint32_t>(in.skillGap, GEAR_COMMISSION_DEMAND_GAP);
        std::uint32_t const neededCasts = CeilDivU32(in.gearOrderRemaining, perCast);
        dec.maxCrafts = noSkillUp ? std::min(batch, neededCasts) : batch;
        return dec;
    }

    // 2. Verified guild work order (potions, elixirs, bandages, food, bars, raid supplies, etc.):
    //    eligible even when capped or grey; strictly bounded to remaining qty when noSkillUp (never infinite production).
    //    If the same item is also a needed intermediate, take the larger of the two bounded counts.
    if (in.workOrderRemaining > 0)
    {
        dec.eligible = true;
        dec.purpose = CraftPurpose::WorkOrderProduction;
        dec.keepWhenGrey = true;
        dec.boundOrderId = in.boundOrderId;
        dec.effectiveGap = std::max<std::uint32_t>(in.skillGap, WORK_ORDER_DEMAND_GAP);
        std::uint32_t neededCasts = CeilDivU32(in.workOrderRemaining, perCast);
        if (in.intermediateNeed > 0)
        {
            std::uint32_t const mult = std::max<std::uint32_t>(1u, in.intermediateRuns);
            std::uint32_t const targetPieces = static_cast<std::uint32_t>(std::min<std::uint64_t>(
                static_cast<std::uint64_t>(in.intermediateNeed) * static_cast<std::uint64_t>(mult), 1000000u));
            neededCasts = std::max(neededCasts, CeilDivU32(targetPieces, perCast));
        }
        dec.maxCrafts = noSkillUp ? std::min(batch, neededCasts) : batch;
        return dec;
    }

    // 3. Intermediate feeding a higher-level leveling or demand-backed recipe:
    //    eligible even when capped or grey; bounded to intermediateNeed * intermediateRuns casts.
    if (in.intermediateNeed > 0)
    {
        dec.eligible = true;
        dec.purpose = CraftPurpose::IntermediateForDemand;
        dec.keepWhenGrey = true;
        dec.effectiveGap = std::max<std::uint32_t>(in.skillGap, INTERMEDIATE_DEMAND_GAP);
        std::uint32_t const mult = std::max<std::uint32_t>(1u, in.intermediateRuns);
        std::uint32_t const targetPieces =
            static_cast<std::uint32_t>(std::min<std::uint64_t>(
                static_cast<std::uint64_t>(in.intermediateNeed) * static_cast<std::uint64_t>(mult), 1000000u));
        std::uint32_t const neededCasts = CeilDivU32(targetPieces, perCast);
        dec.maxCrafts = noSkillUp ? std::min(batch, neededCasts) : batch;
        return dec;
    }

    // 4. Smelting feeding a smithing profession that still has a skill gap.
    if (in.isSmelting && in.smithingHasGap)
    {
        dec.eligible = true;
        dec.purpose = CraftPurpose::SmeltForSmithing;
        dec.keepWhenGrey = noSkillUp;
        dec.effectiveGap = in.skillGap;  // caller folds in smithing gap
        dec.maxCrafts = batch;
        return dec;
    }

    // 5. Pure skill advancement: ONLY when skillGap > 0 AND recipe is NOT grey.
    //    Profession tools (e.g. Runed Copper Rod, Arclight Spanner) are never crafted in duplicates for skill-ups:
    //    reject if the bot already owns one, and cap first-time crafting to 1 (never a full batch of soulbound rods).
    if (in.skillGap > 0 && !in.isGrey)
    {
        if (in.isProfessionTool)
        {
            if (in.alreadyOwnsProduct)
            {
                dec.eligible = false;
                dec.purpose = CraftPurpose::None;
                dec.rejectReason = "already_owns_tool";
                return dec;
            }
            dec.eligible = true;
            dec.purpose = CraftPurpose::SkillLeveling;
            dec.keepWhenGrey = false;
            dec.effectiveGap = in.skillGap;
            dec.maxCrafts = 1u;
            return dec;
        }
        dec.eligible = true;
        dec.purpose = CraftPurpose::SkillLeveling;
        dec.keepWhenGrey = false;
        dec.effectiveGap = in.skillGap;
        dec.maxCrafts = batch;
        return dec;
    }

    // No verified demand and no skill advancement: fail closed (zero infinite production).
    dec.eligible = false;
    dec.purpose = CraftPurpose::None;
    dec.rejectReason = (in.skillGap == 0) ? "gapless_no_demand" : "grey_no_demand";
    return dec;
}
}  // namespace CompanionCraftDemandLogic

#endif
