/*
 * This file is part of the mod-playerbots-companions module for AzerothCore. See AUTHORS file for
 * Copyright information; released under GNU GPL v2 license, redistribute/modify under version 2 of
 * the License, or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_ROUTE_LOGIC_H
#define PLAYERBOTS_COMPANION_ROUTE_LOGIC_H

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <vector>

// Pure C++17 level- & rank-weighted route danger evaluation and refusal logic (Issue #82).
//
// Upgrades CompanionRoute from unweighted yards-in-aggro-radius to:
//   1. Level-difference & creature-rank weighted danger exposure (a skull elite >> a trivial mob).
//   2. Nearest-first blocker truncation when creature count exceeds MAX_CREATURES.
//   3. Pull-danger refusal (based on unique mobs pulled and max single mob danger, NOT raw travel
//      distance, so ordinary questing past normal/grey mobs is never refused while walking straight
//      into a skull elite or lethal pack is refused).
namespace CompanionRouteLogic
{
static constexpr float DEFAULT_MAX_SAFE_PULL_DANGER = 15.0f;    // sum of unique hit mob dangerWeights
static constexpr float DEFAULT_MAX_SAFE_SINGLE_WEIGHT = 10.0f;  // refuses skull elites (22.0) / world bosses (48.0)
static constexpr float MAX_AGGRO_SEARCH_PAD_YD = 45.0f;
static constexpr std::size_t DEFAULT_MAX_BLOCKERS = 200u;

struct Vec3
{
    float x = 0.0f;
    float y = 0.0f;
    float z = 0.0f;
};

struct WeightedBlocker
{
    Vec3 pos;
    float radius = 0.0f;
    float distSqFromStart = 0.0f;
    std::uint32_t level = 1;
    std::uint32_t rank = 0;         // 0=Normal, 1=Elite, 2=RareElite, 3=WorldBoss, 4=Rare
    float dangerWeight = 1.0f;
};

struct WeightedExposure
{
    float rawYards = 0.0f;
    float weightedDanger = 0.0f;    // yards * dangerWeight (used to rank detour vs direct)
    float uniquePullDanger = 0.0f;  // sum of dangerWeight once per unique mob hit (used for refusal!)
    float maxSingleWeight = 0.0f;   // highest single-mob dangerWeight hit on path
    std::uint32_t mobs = 0;
    int firstSample = -1;
    int firstBlocker = -1;
};

inline float ComputeCreatureDangerWeight(std::uint32_t creatureLevel, std::uint32_t creatureRank,
                                         std::uint32_t botLevel)
{
    int const diff = static_cast<int>(creatureLevel) - static_cast<int>(botLevel);
    float levelWeight = 1.0f;
    if (diff <= -5)
        levelWeight = 0.35f;
    else if (diff <= -2)
        levelWeight = 0.65f;
    else if (diff <= 1)
        levelWeight = 1.0f;
    else if (diff <= 4)
        levelWeight = 1.8f;
    else if (diff <= 7)
        levelWeight = 3.5f;
    else
        levelWeight = 8.0f; // skull / +8 or higher

    float rankMult = 1.0f;
    switch (creatureRank)
    {
        case 1u: rankMult = 2.75f; break; // CREATURE_ELITE_ELITE
        case 2u: rankMult = 3.25f; break; // CREATURE_ELITE_RAREELITE
        case 3u: rankMult = 6.0f; break;  // CREATURE_ELITE_WORLDBOSS
        case 4u: rankMult = 1.35f; break; // CREATURE_ELITE_RARE (non-elite rare)
        default: rankMult = 1.0f; break;
    }
    return levelWeight * rankMult;
}

// Keep the nearest `cap` blockers by squared distance from the bot (instead of arbitrary grid order).
inline void SelectNearestBlockers(std::vector<WeightedBlocker>& blockers, std::size_t cap = DEFAULT_MAX_BLOCKERS)
{
    if (blockers.size() <= cap)
        return;
    std::nth_element(blockers.begin(), blockers.begin() + static_cast<std::ptrdiff_t>(cap), blockers.end(),
                     [](WeightedBlocker const& a, WeightedBlocker const& b) {
                         return a.distSqFromStart < b.distSqFromStart;
                     });
    blockers.resize(cap);
}

inline WeightedExposure MeasureWeightedExposure(std::vector<Vec3> const& samples,
                                                std::vector<WeightedBlocker> const& blockers,
                                                float sampleStepYd)
{
    WeightedExposure e;
    std::vector<bool> hit(blockers.size(), false);
    for (std::size_t s = 0; s < samples.size(); ++s)
    {
        float sampleWeight = 0.0f;
        int bestBlockerAtSample = -1;
        float bestBlockerWeightAtSample = -1.0f;
        for (std::size_t b = 0; b < blockers.size(); ++b)
        {
            float const dx = samples[s].x - blockers[b].pos.x;
            float const dy = samples[s].y - blockers[b].pos.y;
            float const dz = samples[s].z - blockers[b].pos.z;
            float const r = blockers[b].radius;
            if ((dx * dx + dy * dy + dz * dz) <= r * r)
            {
                hit[b] = true;
                sampleWeight += blockers[b].dangerWeight;
                if (blockers[b].dangerWeight > e.maxSingleWeight)
                    e.maxSingleWeight = blockers[b].dangerWeight;
                if (blockers[b].dangerWeight > bestBlockerWeightAtSample)
                {
                    bestBlockerWeightAtSample = blockers[b].dangerWeight;
                    bestBlockerAtSample = static_cast<int>(b);
                }
            }
        }
        if (sampleWeight > 0.0f)
        {
            e.rawYards += sampleStepYd;
            e.weightedDanger += sampleWeight * sampleStepYd;
            if (e.firstBlocker < 0)
            {
                e.firstBlocker = bestBlockerAtSample;
                e.firstSample = static_cast<int>(s);
            }
        }
    }
    for (std::size_t b = 0; b < blockers.size(); ++b)
    {
        if (hit[b])
        {
            ++e.mobs;
            e.uniquePullDanger += blockers[b].dangerWeight;
        }
    }
    return e;
}

// Refuse a route only when unique pulled mob danger or single-mob danger is genuinely lethal
// (ordinary questing past 1-3 normal/grey mobs never refuses; skull elites & lethal packs refuse).
inline bool ShouldRefuseUnsafeRoute(float uniquePullDanger, float maxSingleWeight,
                                    float maxSafePullDanger = DEFAULT_MAX_SAFE_PULL_DANGER,
                                    float maxSafeSingleWeight = DEFAULT_MAX_SAFE_SINGLE_WEIGHT)
{
    return maxSingleWeight >= maxSafeSingleWeight || uniquePullDanger >= maxSafePullDanger;
}
}  // namespace CompanionRouteLogic

#endif
