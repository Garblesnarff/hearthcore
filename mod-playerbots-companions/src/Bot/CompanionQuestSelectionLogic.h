/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_QUEST_SELECTION_LOGIC_H
#define PLAYERBOTS_COMPANION_QUEST_SELECTION_LOGIC_H

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <vector>

// Pure C++17 quest selection, solo-work safety, and log-slot protection logic (Issue #84).
namespace CompanionQuestSelectionLogic
{
// Mirrors AzerothCore SharedDefines.h CreatureEliteType:
//   0 = NORMAL, 1 = ELITE, 2 = RAREELITE, 3 = WORLDBOSS, 4 = RARE (non-elite rare!)
inline bool IsEliteCreatureRank(std::uint32_t rank)
{
    return rank == 1u || rank == 2u || rank == 3u;
}

// Mirrors AzerothCore QuestDef.h QuestTypes:
//   1 = GROUP, 41 = PVP, 62 = RAID, 81 = DUNGEON, 85 = HEROIC, 88 = RAID_10, 89 = RAID_25
// Leaves World Event (82), Life (21), Legendary (83), Escort (84) allowed unless suggestedPlayers >= 2.
inline bool IsInstanceQuestType(std::uint32_t questType)
{
    return questType == 62u || questType == 81u || questType == 85u || questType == 88u || questType == 89u;
}

inline bool IsSoloUnsafeQuestType(std::uint32_t questType)
{
    return questType == 1u || questType == 41u || IsInstanceQuestType(questType);
}

struct ObjectiveMobInfo
{
    std::uint32_t minLevel = 0;
    std::uint32_t rank = 0;
    bool completed = false;
};

struct SoloWorkEligibilityInput
{
    bool groupedNearby = false;          // true ONLY when another living group member is on same map within ~60yd
    bool inInstance = false;             // true when inside a dungeon/raid instance
    std::uint32_t botLevel = 1;
    std::uint32_t maxLevelAbove = 3;
    std::int32_t questLevel = 0;         // <= 0 means scaling/unknown quest level
    std::uint32_t questType = 0;
    std::uint32_t suggestedPlayers = 0;
    std::vector<ObjectiveMobInfo> objectiveMobs;
};

struct SoloWorkDecision
{
    bool eligible = false;
    char const* reason = "none";
};

// Solo work safety filter (Issue #84a):
// - Rejects instance quest types (Dungeon/Raid/Heroic) in the open world even when grouped.
// - Rejects solo-unsafe quest types (Group/PvP/etc.) and suggestedPlayers >= 2 unless groupedNearby.
// - Rejects any incomplete elite/rare-elite/boss creature objective unless groupedNearby.
// - Enforces level bound on both incomplete creature objectives AND questLevel (covers item/GO-only quests).
inline SoloWorkDecision EvaluateSoloWorkEligibility(SoloWorkEligibilityInput const& in)
{
    SoloWorkDecision out;
    if (!in.inInstance && IsInstanceQuestType(in.questType))
    {
        out.reason = "instance_quest_open_world";
        return out;
    }
    if (!in.groupedNearby)
    {
        if (IsSoloUnsafeQuestType(in.questType))
        {
            out.reason = "typed_quest_solo";
            return out;
        }
        if (in.suggestedPlayers >= 2)
        {
            out.reason = "group_suggested_solo";
            return out;
        }
    }

    std::uint32_t const maxAllowedLevel = in.botLevel + in.maxLevelAbove;
    if (in.questLevel > 0 && static_cast<std::uint32_t>(in.questLevel) > maxAllowedLevel)
    {
        out.reason = "quest_level_too_high";
        return out;
    }

    for (ObjectiveMobInfo const& mob : in.objectiveMobs)
    {
        if (mob.completed)
            continue;
        if (!in.groupedNearby && IsEliteCreatureRank(mob.rank))
        {
            out.reason = "elite_objective_solo";
            return out;
        }
        if (mob.minLevel > maxAllowedLevel)
        {
            out.reason = "objective_level_too_high";
            return out;
        }
    }

    out.eligible = true;
    out.reason = "eligible";
    return out;
}

// ---------------------------------------------------------------------------
// Log-slot abandonment ordering (Issue #84b)
// ---------------------------------------------------------------------------

struct LogSlotCandidate
{
    std::uint32_t questId = 0;
    std::uint8_t slot = 0;
    float value = 0.0f;
    bool isComplete = false;
    bool isFailed = false;              // QUEST_STATUS_FAILED (failed escort / expired timer)
    bool isActiveTrip = false;
    bool hasProgress = false;           // any kill/GO/item/explore progress recorded
    bool isDailyOrRepeatable = false;   // daily, weekly, seasonal, or repeatable quest
    bool isSoloIneligible = false;      // EvaluateSoloWorkEligibility rejected this quest
    bool hasNoTurnIn = false;           // complete quest with no reachable ender spawn
};

// Returns candidate indices sorted in abandonment priority order so the caller can lazily check
// KeepForOwner(bot, questId) one-by-one and stop at the first droppable quest (avoids 25x log spam).
//
// Priority tiers (NEVER includes isActiveTrip, workable in-progress quests, or turn-in-ready completes):
//   Tier 0: QUEST_STATUS_FAILED quests
//   Tier 1: Zero-progress quests that fail solo work eligibility
//   Tier 2: Zero-progress daily/repeatable/seasonal quests
//   Tier 3: Zero-progress ordinary incomplete quests
//   Tier 4 (anti-deadlock last resort): in-progress solo-ineligible OR complete quests with no turn-in NPC
// Within each tier, drops lowest value first (deterministic questId tie-break).
inline std::vector<std::size_t> OrderLogSlotAbandonCandidates(std::vector<LogSlotCandidate> const& candidates)
{
    struct Ranked
    {
        std::uint8_t tier;
        float value;
        std::uint32_t questId;
        std::size_t idx;
    };

    std::vector<Ranked> ranked;
    ranked.reserve(candidates.size());
    for (std::size_t i = 0; i < candidates.size(); ++i)
    {
        LogSlotCandidate const& c = candidates[i];
        if (c.isActiveTrip)
            continue;

        std::uint8_t tier = 255;
        if (c.isFailed)
            tier = 0;
        else if (c.isComplete)
        {
            if (c.hasNoTurnIn)
                tier = 4;
            else
                continue; // turn it in instead
        }
        else if (!c.hasProgress)
        {
            if (c.isSoloIneligible)
                tier = 1;
            else if (c.isDailyOrRepeatable)
                tier = 2;
            else
                tier = 3;
        }
        else if (c.isSoloIneligible)
        {
            // Last-resort anti-deadlock: unworkable elite/group quest with partial progress.
            tier = 4;
        }
        else
        {
            continue; // workable quest with progress: protected!
        }

        ranked.push_back({tier, c.value, c.questId, i});
    }

    std::sort(ranked.begin(), ranked.end(), [](Ranked const& a, Ranked const& b) {
        if (a.tier != b.tier)
            return a.tier < b.tier;
        if (a.value != b.value)
            return a.value < b.value;
        return a.questId < b.questId;
    });

    std::vector<std::size_t> out;
    out.reserve(ranked.size());
    for (Ranked const& r : ranked)
        out.push_back(r.idx);
    return out;
}
}  // namespace CompanionQuestSelectionLogic

#endif
