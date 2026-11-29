/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_TRIP_AVOID_LOGIC_H
#define PLAYERBOTS_COMPANION_TRIP_AVOID_LOGIC_H

#include <algorithm>
#include <cstdint>
#include <unordered_map>
#include <vector>

// Pure C++17 companion trip ride-through & pursuer safety rules (Issue #79).
// Zero AzerothCore dependencies so CompanionTrip.cpp and standalone C++17 tests execute identical
// pursuer bounds (count, elite/boss rank, level gap), hub/player train prevention, non-evicting
// oldest-hitter tracking, and one-shot-from-full death classification.
namespace CompanionTripAvoid
{
// WotLK 3.3.5a CreatureEliteType (SharedDefines.h)
inline constexpr std::uint32_t RANK_NORMAL = 0;
inline constexpr std::uint32_t RANK_ELITE = 1;
inline constexpr std::uint32_t RANK_RARE_ELITE = 2;
inline constexpr std::uint32_t RANK_WORLD_BOSS = 3;
inline constexpr std::uint32_t RANK_RARE = 4;

inline constexpr std::size_t MAX_HITTER_ENTRIES = 128;

inline std::uint32_t TimeDiffMs(std::uint32_t oldMs, std::uint32_t newMs)
{
    return newMs - oldMs;  // unsigned 32-bit wrap-safe elapsed ms
}

inline bool IsEliteOrBossRank(std::uint32_t rank)
{
    return rank == RANK_ELITE || rank == RANK_RARE_ELITE || rank == RANK_WORLD_BOSS;
}

struct AvoidConfig
{
    float minHealthPct = 50.0f;
    std::uint32_t caughtSeconds = 10;
    std::uint32_t hitWindowMs = 3000;
    std::uint32_t maxAttackers = 3;    // 0 = unbounded
    std::uint32_t maxLevelAbove = 4;   // 0 = unbounded
    float hubStopYards = 60.0f;
    float playerStopYards = 45.0f;
    bool stopOnElite = true;
};

struct HitterEntry
{
    std::uint64_t guid = 0;
    std::uint32_t firstMs = 0;       // first sight or hit in this fight (preserved, never overwritten)
    std::uint32_t lastMs = 0;        // last damage dealt to the companion (0 = none yet)
    std::uint32_t lastSeenMs = 0;    // last time seen attacking or dealing damage
    std::uint32_t questCheckMs = 0;  // last quest-log scan timestamp (0 = never)
    bool questMob = false;
};

// Tracks all attackers for the current fight WITHOUT losing the oldest active attacker even under large mob trains.
// When full, evicts stale entries (not seen within staleWindowMs) first; only if all entries are active does it
// evict the newest active entry so the oldest attacker's firstMs is always preserved for 'caught'.
class HitterTracker
{
public:
    HitterEntry& Record(std::uint64_t guid, std::uint32_t nowMs, bool dealtDamage,
                        std::uint32_t staleWindowMs = 3000)
    {
        auto it = _entries.find(guid);
        if (it != _entries.end())
        {
            it->second.lastSeenMs = nowMs;
            if (dealtDamage)
                it->second.lastMs = nowMs;
            return it->second;
        }
        if (_entries.size() >= MAX_HITTER_ENTRIES)
        {
            // First try to evict the stalest inactive entry (not seen within staleWindowMs).
            auto staleVictim = _entries.end();
            std::uint32_t maxStaleAge = 0;
            for (auto cur = _entries.begin(); cur != _entries.end(); ++cur)
            {
                std::uint32_t const unseenAge = TimeDiffMs(cur->second.lastSeenMs, nowMs);
                if (unseenAge > staleWindowMs && (staleVictim == _entries.end() || unseenAge > maxStaleAge))
                {
                    maxStaleAge = unseenAge;
                    staleVictim = cur;
                }
            }
            if (staleVictim != _entries.end())
            {
                _entries.erase(staleVictim);
            }
            else
            {
                // All entries are currently active: NEVER evict the oldest attacker (largest age since firstMs).
                auto victim = _entries.begin();
                std::uint32_t minAge = TimeDiffMs(victim->second.firstMs, nowMs);
                for (auto cur = _entries.begin(); cur != _entries.end(); ++cur)
                {
                    std::uint32_t const age = TimeDiffMs(cur->second.firstMs, nowMs);
                    if (age < minAge)
                    {
                        minAge = age;
                        victim = cur;
                    }
                }
                _entries.erase(victim);
            }
        }
        HitterEntry entry;
        entry.guid = guid;
        entry.firstMs = nowMs;
        entry.lastMs = dealtDamage ? nowMs : 0;
        entry.lastSeenMs = nowMs;
        auto [inserted, _] = _entries.emplace(guid, entry);
        return inserted->second;
    }

    HitterEntry* Find(std::uint64_t guid)
    {
        auto it = _entries.find(guid);
        return it == _entries.end() ? nullptr : &it->second;
    }

    HitterEntry const* Find(std::uint64_t guid) const
    {
        auto it = _entries.find(guid);
        return it == _entries.end() ? nullptr : &it->second;
    }

    // Merges a freshly computed quest verdict into the live tracker using the REAL current clock `nowMs`
    // (never using past `seen.firstMs` for eviction math!). Preserves live `firstMs` & `lastMs`.
    void MergeQuestVerdict(HitterEntry const& seen, std::uint32_t nowMs, std::uint32_t staleWindowMs = 3000)
    {
        if (!seen.guid)
            return;
        if (HitterEntry* existing = Find(seen.guid))
        {
            existing->questCheckMs = seen.questCheckMs;
            existing->questMob = seen.questMob;
            existing->lastSeenMs = nowMs;
            return;
        }
        HitterEntry& live = Record(seen.guid, nowMs, false, staleWindowMs);
        live.firstMs = seen.firstMs;
        live.questCheckMs = seen.questCheckMs;
        live.questMob = seen.questMob;
    }

    bool HasCaught(std::uint64_t guid, std::uint32_t nowMs, bool inMeleeRange,
                   std::uint32_t caughtSeconds, std::uint32_t hitWindowMs) const
    {
        HitterEntry const* h = Find(guid);
        if (!h)
            return false;
        bool const hitting = inMeleeRange || (h->lastMs && TimeDiffMs(h->lastMs, nowMs) <= hitWindowMs);
        if (!hitting)
            return false;
        std::uint64_t const thresholdMs = static_cast<std::uint64_t>(caughtSeconds) * 1000ull;
        return static_cast<std::uint64_t>(TimeDiffMs(h->firstMs, nowMs)) >= thresholdMs;
    }

    std::unordered_map<std::uint64_t, HitterEntry> const& Entries() const { return _entries; }
    std::size_t Size() const { return _entries.size(); }
    void Clear() { _entries.clear(); }

private:
    std::unordered_map<std::uint64_t, HitterEntry> _entries;
};

struct PursuerInfo
{
    std::uint64_t guid = 0;
    std::uint32_t level = 0;
    std::uint32_t rank = RANK_NORMAL;
    bool isQuestMob = false;
    bool inMeleeRange = false;
};

struct RideThroughInput
{
    bool mounted = false;
    bool alreadyRiding = false;
    bool stuck = false;
    float healthPct = 100.0f;
    std::uint32_t botLevel = 1;
    std::uint32_t nowMs = 0;
    bool nearHubOrTown = false;     // within hubStopYards of town/hub/guard/inn/FM/destination, resting, or sanctuary
    bool nearOtherPlayer = false;   // within playerStopYards of a real human player
    std::vector<PursuerInfo> pursuers;
};

// Returns nullptr to keep riding through, or the concrete stop reason string in strict priority order:
// dismounted > health > too-many-attackers > elite > high-level > quest > caught > near-hub > near-player > stuck.
inline char const* EvaluateRideThrough(AvoidConfig const& cfg, RideThroughInput const& in,
                                       HitterTracker const& tracker)
{
    if (!in.mounted)
        return "dismounted";
    if (in.healthPct < cfg.minHealthPct)
        return "health";
    if (cfg.maxAttackers > 0 && in.pursuers.size() > cfg.maxAttackers)
        return "too-many-attackers";

    if (cfg.stopOnElite)
    {
        for (PursuerInfo const& p : in.pursuers)
            if (IsEliteOrBossRank(p.rank))
                return "elite";
    }
    if (cfg.maxLevelAbove > 0)
    {
        for (PursuerInfo const& p : in.pursuers)
            if (p.level > in.botLevel + cfg.maxLevelAbove)
                return "high-level";
    }
    for (PursuerInfo const& p : in.pursuers)
        if (p.isQuestMob)
            return "quest";
    if (in.alreadyRiding)
    {
        for (PursuerInfo const& p : in.pursuers)
            if (tracker.HasCaught(p.guid, in.nowMs, p.inMeleeRange, cfg.caughtSeconds, cfg.hitWindowMs))
                return "caught";
    }

    if (!in.pursuers.empty())
    {
        if (in.nearHubOrTown)
            return "near-hub";
        if (in.nearOtherPlayer)
            return "near-player";
    }

    if (in.alreadyRiding && in.stuck)
        return "stuck";

    return nullptr;
}

inline bool IsOneShotFromFull(float preHitHealthPct, std::uint32_t preHitHealth, std::uint32_t damage)
{
    return preHitHealth > 0 && preHitHealthPct >= 95.0f && damage >= preHitHealth;
}

inline char const* ClassifyDeathReason(bool oneShotFromFull)
{
    return oneShotFromFull ? "one-shot" : "dead";
}

}  // namespace CompanionTripAvoid

#endif
