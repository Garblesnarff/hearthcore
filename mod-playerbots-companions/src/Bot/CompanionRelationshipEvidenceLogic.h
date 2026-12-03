/*
 * This file is part of the mod-playerbots-companions module for AzerothCore. See AUTHORS file for
 * Copyright information; released under GNU GPL v2 license, redistribute/modify under version 2 of
 * the License, or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_RELATIONSHIP_EVIDENCE_LOGIC_H
#define PLAYERBOTS_COMPANION_RELATIONSHIP_EVIDENCE_LOGIC_H

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

// Pure C++17 relationship evidence attribution & deduplication logic (Issue #44).
//
// Separates distinct evidence categories so proximity or individual deaths never inflate
// verified dungeon runs or actual wipes:
//   1. Proximity familiarity: same exact Map (mapId + instanceId), addRuns = 0, modest affinity (+1).
//   2. Encounter completion (boss kill): exact same dungeon instance (mapId + instanceId, isDungeon),
//      deduplicated per (instance, bossKey) with TTL & ForgetInstance() so reused instance IDs
//      never suppress repeat runs. Adds encounter affinity (+2) without inflating runsTogether on
//      every boss; credits runsTogether (+1) at most ONCE per (pair, instance).
//   3. Actual party wipe: requires a dungeon instance (isDungeon && instanceId != 0), >= 2 participants
//      in the exact same instance, and ZERO living or zoning-in participants remaining (handles human
//      dying last too!), deduplicated per instance wipe window.
namespace CompanionRelationshipEvidenceLogic
{
static constexpr std::uint32_t DEFAULT_WIPE_DEDUP_WINDOW_SEC = 120u;
static constexpr std::uint32_t DEFAULT_INSTANCE_DEDUP_TTL_SEC = 4u * 3600u;

inline std::uint64_t CanonicalPairKey(std::uint32_t a, std::uint32_t b)
{
    std::uint32_t const lo = std::min(a, b);
    std::uint32_t const hi = std::max(a, b);
    return (static_cast<std::uint64_t>(lo) << 32) | static_cast<std::uint64_t>(hi);
}

inline std::uint64_t InstanceKey(std::uint32_t mapId, std::uint32_t instanceId)
{
    return (static_cast<std::uint64_t>(mapId) << 32) | static_cast<std::uint64_t>(instanceId);
}

struct ParticipantSnapshot
{
    std::uint32_t lowGuid = 0;
    bool isCompanion = false;
    bool inWorld = false;
    bool alive = false;
    bool transferring = false;        // true when zoning/loading into the instance (blocks false wipes)
    std::uint32_t mapId = 0;
    std::uint32_t instanceId = 0;
};

struct RelationEvidenceBump
{
    std::uint32_t guidA = 0;
    std::uint32_t guidB = 0;
    std::uint32_t addRuns = 0;
    std::uint32_t addWipes = 0;
    std::uint32_t addHelp = 0;
    std::uint32_t addLoot = 0;
    std::int32_t addAffinity = 0;
    char const* category = "none";    // "proximity", "encounter", "wipe"
    std::string label;                // human-readable relationship note
};

class EvidenceTracker
{
public:
    // Clear dedup state when an instance map is destroyed or recycled (prevents reused instanceId
    // from suppressing credit on a subsequent run).
    void ForgetInstance(std::uint32_t mapId, std::uint32_t instanceId)
    {
        std::uint64_t const k = InstanceKey(mapId, instanceId);
        _instances.erase(k);
    }

    // 1. Proximity familiarity: strictly same exact Map (mapId + instanceId), NEVER increments runsTogether!
    static bool EvaluateProximityBond(ParticipantSnapshot const& actor, ParticipantSnapshot const& other,
                                      float distanceYards, float maxDistYards, std::string const& reason,
                                      RelationEvidenceBump& outBump)
    {
        if (!actor.isCompanion || !other.isCompanion || actor.lowGuid == 0 || other.lowGuid == 0 ||
            actor.lowGuid == other.lowGuid)
            return false;
        if (!actor.inWorld || !other.inWorld || !actor.alive || !other.alive)
            return false;
        if (actor.mapId != other.mapId || actor.instanceId != other.instanceId)
            return false;
        if (distanceYards > maxDistYards)
            return false;

        outBump.guidA = std::min(actor.lowGuid, other.lowGuid);
        outBump.guidB = std::max(actor.lowGuid, other.lowGuid);
        outBump.addRuns = 0;
        outBump.addWipes = 0;
        outBump.addHelp = 0;
        outBump.addLoot = 0;
        outBump.addAffinity = 1;
        outBump.category = "proximity";
        outBump.label = reason;
        return true;
    }

    // 2. Boss encounter kill: exact same (mapId, instanceId), scoped per instance so same boss GUID
    //    in two different instances both credit, and old instance state expires after instanceTtlSec.
    //    - Awards encounter affinity (+2) to every pair of companions in the exact same instance.
    //    - Awards runsTogether (+1) ONLY in dungeons (isDungeon && instanceId != 0), at most ONCE
    //      per (pair, instance) so a multi-boss dungeon run increments runsTogether by 1, not N.
    std::vector<RelationEvidenceBump> EvaluateBossKill(std::uint32_t mapId, std::uint32_t instanceId,
                                                       bool isDungeon, std::uint64_t bossKey,
                                                       std::string const& bossName,
                                                       std::vector<ParticipantSnapshot> const& groupMembers,
                                                       std::uint32_t nowSec,
                                                       std::vector<std::uint32_t>* outEventCompanionGuids = nullptr,
                                                       std::uint32_t instanceTtlSec = DEFAULT_INSTANCE_DEDUP_TTL_SEC)
    {
        std::vector<RelationEvidenceBump> bumps;
        if (bossKey == 0)
            return bumps;

        PruneExpiredInstances(nowSec, instanceTtlSec);

        std::uint64_t const instKey = InstanceKey(mapId, instanceId);
        InstanceDedupState& inst = _instances[instKey];
        inst.lastTouchedSec = nowSec;

        if (!inst.seenBossKeys.insert(bossKey).second)
            return bumps;

        std::vector<std::uint32_t> compGuids;
        for (ParticipantSnapshot const& m : groupMembers)
        {
            if (!m.isCompanion || !m.inWorld || m.lowGuid == 0)
                continue;
            if (m.mapId != mapId || m.instanceId != instanceId)
                continue;
            if (std::find(compGuids.begin(), compGuids.end(), m.lowGuid) == compGuids.end())
                compGuids.push_back(m.lowGuid);
        }
        std::sort(compGuids.begin(), compGuids.end());

        if (outEventCompanionGuids)
            *outEventCompanionGuids = compGuids;

        if (compGuids.size() < 2)
            return bumps;

        for (std::size_t i = 0; i < compGuids.size(); ++i)
        {
            for (std::size_t j = i + 1; j < compGuids.size(); ++j)
            {
                std::uint32_t const a = compGuids[i];
                std::uint32_t const b = compGuids[j];
                std::uint64_t const pKey = CanonicalPairKey(a, b);

                std::uint32_t addRuns = 0;
                if (isDungeon && instanceId != 0 && inst.creditedRunPairs.insert(pKey).second)
                    addRuns = 1;

                RelationEvidenceBump bump;
                bump.guidA = a;
                bump.guidB = b;
                bump.addRuns = addRuns;
                bump.addAffinity = 2;
                bump.category = "encounter";
                bump.label = "Defeated " + bossName + " together";
                bumps.push_back(std::move(bump));
            }
        }
        return bumps;
    }

    // 3. Actual party wipe in a dungeon instance:
    //    - Requires isDungeon && instanceId != 0 (never battlegrounds/arenas!).
    //    - Requires >= 2 participants in the exact same instance and ZERO living or zoning-in members.
    //    - Deduplicated per instance within wipeWindowSec.
    std::vector<RelationEvidenceBump> EvaluateInstanceDeathForWipe(std::uint32_t mapId, std::uint32_t instanceId,
                                                                   bool isDungeon, std::string const& killerName,
                                                                   std::vector<ParticipantSnapshot> const& groupMembers,
                                                                   std::uint32_t nowSec,
                                                                   std::uint32_t wipeWindowSec = DEFAULT_WIPE_DEDUP_WINDOW_SEC,
                                                                   std::uint32_t instanceTtlSec = DEFAULT_INSTANCE_DEDUP_TTL_SEC)
    {
        std::vector<RelationEvidenceBump> bumps;
        if (!isDungeon || instanceId == 0)
            return bumps;

        PruneExpiredInstances(nowSec, instanceTtlSec);

        std::uint32_t inInstanceTotal = 0;
        std::uint32_t inInstanceAliveOrZoning = 0;
        std::vector<std::uint32_t> deadCompanions;
        for (ParticipantSnapshot const& m : groupMembers)
        {
            if (m.lowGuid == 0)
                continue;
            if (m.mapId != mapId || m.instanceId != instanceId)
                continue;
            if (m.transferring)
            {
                ++inInstanceTotal;
                ++inInstanceAliveOrZoning;
                continue;
            }
            if (!m.inWorld)
                continue;
            ++inInstanceTotal;
            if (m.alive)
            {
                ++inInstanceAliveOrZoning;
            }
            else if (m.isCompanion)
            {
                if (std::find(deadCompanions.begin(), deadCompanions.end(), m.lowGuid) == deadCompanions.end())
                    deadCompanions.push_back(m.lowGuid);
            }
        }

        if (inInstanceTotal < 2 || inInstanceAliveOrZoning > 0 || deadCompanions.size() < 2)
            return bumps;

        std::uint64_t const instKey = InstanceKey(mapId, instanceId);
        InstanceDedupState& inst = _instances[instKey];
        inst.lastTouchedSec = nowSec;
        if (inst.lastWipeSec != 0 && nowSec >= inst.lastWipeSec && (nowSec - inst.lastWipeSec) < wipeWindowSec)
            return bumps;
        inst.lastWipeSec = nowSec;

        std::sort(deadCompanions.begin(), deadCompanions.end());
        for (std::size_t i = 0; i < deadCompanions.size(); ++i)
        {
            for (std::size_t j = i + 1; j < deadCompanions.size(); ++j)
            {
                RelationEvidenceBump bump;
                bump.guidA = deadCompanions[i];
                bump.guidB = deadCompanions[j];
                bump.addWipes = 1;
                bump.addAffinity = 1;
                bump.category = "wipe";
                bump.label = "Survived a tough wipe against " + killerName;
                bumps.push_back(std::move(bump));
            }
        }
        return bumps;
    }

private:
    struct InstanceDedupState
    {
        std::uint32_t lastTouchedSec = 0;
        std::uint32_t lastWipeSec = 0;
        std::unordered_set<std::uint64_t> seenBossKeys;
        std::unordered_set<std::uint64_t> creditedRunPairs;
    };

    void PruneExpiredInstances(std::uint32_t nowSec, std::uint32_t ttlSec)
    {
        for (auto it = _instances.begin(); it != _instances.end();)
        {
            if (it->second.lastTouchedSec > nowSec || (nowSec - it->second.lastTouchedSec) >= ttlSec)
                it = _instances.erase(it);
            else
                ++it;
        }
    }

    std::unordered_map<std::uint64_t, InstanceDedupState> _instances;
};
}  // namespace CompanionRelationshipEvidenceLogic

#endif
