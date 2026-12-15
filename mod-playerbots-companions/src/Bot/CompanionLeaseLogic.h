/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_LEASE_LOGIC_H
#define PLAYERBOTS_COMPANION_LEASE_LOGIC_H

#include <algorithm>
#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>

// Pure C++17 lease retry, durable caution, area/time danger history, hearth-escape guard, and
// per-character session/TTL eviction logic (Issue #29 + consolidated #67, plus generation/outcome
// foundation for Issue #28). Zero AzerothCore dependencies so CompanionLease.cpp and standalone
// native unit tests execute the exact same rules.
namespace CompanionLeaseLogic
{
inline constexpr std::uint32_t DEFAULT_DANGER_WINDOW_SEC = 600;       // 10m rolling danger/death window
inline constexpr std::uint32_t DEFAULT_CAUTION_TTL_SEC = 14400;       // 4h durable learned caution TTL
inline constexpr std::uint32_t PROFESSION_CAUTION_TTL_SEC = 1800;     // 30m bounded caution for gather/craft leases

// Selects durable caution TTL for a failed lease destination:
// gather/craft travel stalls use a 30m retry window, while danger/death ("danger", "pause-cap",
// "corpse-camp-escape") always keep the full 4h caution TTL so bots do not repeatedly run back into lethal areas.
inline std::uint32_t CautionTtlFor(std::string const& activity, std::string const& reason)
{
    if ((activity == "gather" || activity == "craft") && reason != "danger" && reason != "pause-cap" &&
        reason != "corpse-camp-escape")
        return PROFESSION_CAUTION_TTL_SEC;
    return DEFAULT_CAUTION_TTL_SEC;
}

// Pure WotLK 3.3.5a skinning requirement (Spell.cpp, SPELL_EFFECT_SKINNING):
// lvl <= 10 -> 1; 11..20 -> (lvl - 10) * 10; > 20 -> lvl * 5. Shared by gather, hunt, and spot selection (#308 N5).
inline std::uint32_t SkinningReq(std::uint32_t mobLevel)
{
    if (mobLevel <= 10u)
        return 1u;
    return mobLevel <= 20u ? (mobLevel - 10u) * 10u : mobLevel * 5u;
}

inline bool CanSkinSpot(std::uint32_t skill, std::uint32_t minMobLevel)
{
    return skill >= SkinningReq(minMobLevel);
}

// #324 D7: Pure skinning hunt spot table & ranking — prefers the highest minMobLvl spot the bot can
// legally skin (and meets minBotLvl for), breaking ties by shortest distance.
struct SkinningHuntSpot
{
    std::uint32_t mapId = 0;
    float x = 0.0f;
    float y = 0.0f;
    float z = 0.0f;
    std::uint32_t minBotLvl = 0;
    std::uint32_t minMobLvl = 0;
};

inline std::vector<SkinningHuntSpot> SkinningHuntSpotsFor(std::uint32_t mapId, std::uint32_t curSkin)
{
    std::vector<SkinningHuntSpot> spots;
    if (mapId == 0)
    {
        if (curSkin < 75)
        {
            spots.push_back({0, -9460.0f, -670.0f, 56.0f, 5, 5});    // Elwynn Forest (Lv 5-9)
            spots.push_back({0, -5620.0f, -490.0f, 396.0f, 5, 6});   // Dun Morogh (Lv 6-10)
        }
        else if (curSkin < 125)
        {
            spots.push_back({0, -5230.0f, -2950.0f, 323.0f, 12, 12}); // Loch Modan (Lv 12-16)
            spots.push_back({0, -10420.0f, 1080.0f, 35.0f, 12, 12});  // Westfall (Lv 12-17)
            spots.push_back({0, -3540.0f, -2580.0f, 12.0f, 21, 21});  // Wetlands (Lv 21-26)
        }
        else if (curSkin < 205)
        {
            spots.push_back({0, -3540.0f, -2580.0f, 12.0f, 21, 21});  // Wetlands bridge (skill 125-149)
            spots.push_back({0, -11900.0f, -400.0f, 35.0f, 30, 30});  // Stranglethorn Vale (Lv 30-36)
            spots.push_back({0, -1550.0f, -2450.0f, 55.0f, 32, 32});  // Arathi Highlands (Lv 32-36)
        }
        else if (curSkin < 250)
        {
            spots.push_back({0, -11900.0f, -400.0f, 35.0f, 30, 30});  // STV bridge (skill 205-209)
            spots.push_back({0, -100.0f, -3450.0f, 120.0f, 42, 42});  // The Hinterlands (Lv 42-46)
        }
        else
        {
            spots.push_back({0, 1750.0f, -1750.0f, 62.0f, 50, 50});   // Western Plaguelands (Lv 50-54)
        }
    }
    else if (mapId == 1)
    {
        if (curSkin < 75)
        {
            spots.push_back({1, -1080.0f, -3080.0f, 92.0f, 12, 12});  // The Barrens (Lv 12-16)
            spots.push_back({1, 6160.0f, 380.0f, 20.0f, 12, 12});     // Darkshore (Lv 12-16)
            spots.push_back({1, 9860.0f, 1020.0f, 1308.0f, 5, 5});    // Teldrassil (Lv 5-9)
        }
        else if (curSkin < 125)
        {
            spots.push_back({1, 6160.0f, 380.0f, 20.0f, 12, 12});     // Darkshore (Lv 12-18)
            spots.push_back({1, 2750.0f, -1500.0f, 95.0f, 19, 19});   // Ashenvale (Lv 19-24)
        }
        else if (curSkin < 205)
        {
            spots.push_back({1, 2750.0f, -1500.0f, 95.0f, 19, 19});   // Ashenvale bridge (skill 125-174)
            spots.push_back({1, -3620.0f, -3800.0f, 35.0f, 35, 35});  // Dustwallow Marsh (Lv 35-38)
            spots.push_back({1, -4400.0f, 1100.0f, 35.0f, 40, 40});   // Feralas (Lv 40-44)
        }
        else if (curSkin < 250)
        {
            spots.push_back({1, -4400.0f, 1100.0f, 35.0f, 40, 40});   // Feralas (Lv 40-46)
            spots.push_back({1, -7450.0f, -3850.0f, 12.0f, 43, 43});  // Tanaris (Lv 43-47)
        }
        else
        {
            spots.push_back({1, -7100.0f, -1350.0f, -270.0f, 50, 50}); // Un'Goro Crater (Lv 50-55)
            spots.push_back({1, 6600.0f, -4550.0f, 710.0f, 53, 53});   // Winterspring (Lv 53-57)
        }
    }
    return spots;
}

inline bool IsBetterSkinningSpot(std::uint32_t candMinMobLvl, float candDist, bool hasBest,
                                 std::uint32_t bestMinMobLvl, float bestDist)
{
    if (!hasBest)
        return true;
    if (candMinMobLvl != bestMinMobLvl)
        return candMinMobLvl > bestMinMobLvl;
    return candDist < bestDist;
}

// Pure net-progress travel keep-alive state for long-distance gather/craft travel.
// Keeps a lease alive on genuine net progress toward the destination (destDist improves by >= 15 yd)
// or for at most MAX_DETOUR_HOPS (3) 25 yd anchor hops during a terrain/aggro detour.
// Oscillating between two points without improving destDist exhausts detourHops and still stalls cleanly.
// Resets cleanly whenever the destination (mapId, destX, destY) changes (#308 N5).
struct TravelProgressState
{
    std::uint32_t mapId = 0;
    float anchorX = 0.0f;
    float anchorY = 0.0f;
    float bestDestDist = 0.0f;
    std::uint32_t detourHops = 0;
    bool initialized = false;
    float destX = 0.0f;
    float destY = 0.0f;
    bool hasDest = false;
};

inline constexpr float TRAVEL_ANCHOR_STEP = 25.0f;
inline constexpr float TRAVEL_NET_GAIN = 15.0f;
inline constexpr std::uint32_t TRAVEL_MAX_DETOUR_HOPS = 3;

inline bool ShouldKeepTravelAlive(TravelProgressState& st, std::uint32_t mapId, float x, float y, float destDist,
                                  float destX, float destY)
{
    bool const destChanged =
        !st.hasDest || ((destX - st.destX) * (destX - st.destX) + (destY - st.destY) * (destY - st.destY) > 1.0f);
    if (!st.initialized || st.mapId != mapId || destChanged)
    {
        st = {mapId, x, y, destDist, 0, true, destX, destY, true};
        return false;
    }
    if (destDist + TRAVEL_NET_GAIN <= st.bestDestDist)
    {
        st.bestDestDist = destDist;
        st.anchorX = x;
        st.anchorY = y;
        st.detourHops = 0;
        return true;
    }
    float const dx = x - st.anchorX;
    float const dy = y - st.anchorY;
    if (dx * dx + dy * dy >= TRAVEL_ANCHOR_STEP * TRAVEL_ANCHOR_STEP)
    {
        st.anchorX = x;
        st.anchorY = y;
        if (st.detourHops < TRAVEL_MAX_DETOUR_HOPS)
        {
            ++st.detourHops;
            return true;
        }
    }
    return false;
}

inline bool ShouldKeepTravelAlive(TravelProgressState& st, std::uint32_t mapId, float x, float y, float destDist)
{
    if (!st.initialized || st.mapId != mapId)
    {
        st = {mapId, x, y, destDist, 0, true, 0.0f, 0.0f, false};
        return false;
    }
    if (destDist + TRAVEL_NET_GAIN <= st.bestDestDist)
    {
        st.bestDestDist = destDist;
        st.anchorX = x;
        st.anchorY = y;
        st.detourHops = 0;
        return true;
    }
    float const dx = x - st.anchorX;
    float const dy = y - st.anchorY;
    if (dx * dx + dy * dy >= TRAVEL_ANCHOR_STEP * TRAVEL_ANCHOR_STEP)
    {
        st.anchorX = x;
        st.anchorY = y;
        if (st.detourHops < TRAVEL_MAX_DETOUR_HOPS)
        {
            ++st.detourHops;
            return true;
        }
    }
    return false;
}
inline constexpr std::uint32_t DEFAULT_DEST_EVICT_TTL_SEC = 21600;    // 6h stale destination eviction TTL
inline constexpr std::uint32_t DEFAULT_LOG_EVICT_TTL_SEC = 3600;      // 1h rate-limit log key eviction TTL
inline constexpr std::size_t MAX_DESTS_PER_BOT = 64;
inline constexpr std::size_t MAX_LOGS_PER_BOT = 64;
inline constexpr std::size_t MAX_DANGER_AREAS_PER_BOT = 32;

enum class OutcomeKind : std::uint8_t
{
    Success = 0,
    Failure = 1,
    Neutral = 2,
};

struct DestRecord
{
    std::string activity;
    std::uint32_t lastAttemptSec = 0;
    std::uint32_t fails = 0;
    std::uint32_t cooldownUntilSec = 0;
    std::uint32_t cautionUntilSec = 0;   // durable caution after RetryBudget failures (survives relog until TTL/level-up)
    std::uint32_t failedAtLevel = 0;     // character level when retry budget was exhausted
    std::string lastReason;
};

struct TryDecision
{
    bool allowed = true;
    std::string reason;  // "" | "cooldown" | "budget"
};

inline std::uint64_t AreaKey(std::uint32_t mapId, std::uint32_t zoneId)
{
    return (static_cast<std::uint64_t>(mapId) << 32) | static_cast<std::uint64_t>(zoneId);
}

// Evaluates whether a companion may try `dest` now, distinguishing short cooldown, retry exhaustion,
// durable caution TTL expiry, and material level improvement.
inline TryDecision EvaluateMayTry(DestRecord& dest, std::uint32_t retryBudget, std::uint32_t nowSec,
                                  std::uint32_t currentLevel = 0)
{
    std::uint32_t const budget = std::max<std::uint32_t>(1u, retryBudget);

    // 1. Retry budget exhaustion / durable caution check first so 4h caution is not hidden behind short cooldown.
    if (dest.fails >= budget)
    {
        bool const ttlElapsed = (dest.cautionUntilSec > 0 && nowSec >= dest.cautionUntilSec);
        bool const levelImproved = (currentLevel > 0 && dest.failedAtLevel > 0 && currentLevel > dest.failedAtLevel);
        if (ttlElapsed || levelImproved)
        {
            // Short cooldown still prevents an immediate retry storm right after level-up.
            if (nowSec < dest.cooldownUntilSec)
                return TryDecision{false, "cooldown"};
            dest.fails = 0;
            dest.cautionUntilSec = 0;
            dest.failedAtLevel = 0;
            return TryDecision{true, ""};
        }
        return TryDecision{false, "budget"};
    }

    // 2. Short cooldown check for non-exhausted destinations.
    if (nowSec < dest.cooldownUntilSec)
        return TryDecision{false, "cooldown"};
    return TryDecision{true, ""};
}

// Read-only variant for const callers (e.g. WhyNot/MayTry without mutating).
inline TryDecision PeekMayTry(DestRecord const& dest, std::uint32_t retryBudget, std::uint32_t nowSec,
                              std::uint32_t currentLevel = 0)
{
    DestRecord copy = dest;
    return EvaluateMayTry(copy, retryBudget, nowSec, currentLevel);
}

// Records lease outcome on a destination:
// - Success resets fails, durable caution, and failedAtLevel (optional cooldownOnSuccess).
// - Failure increments fails, applies cooldown, and sets durable caution TTL when fails >= retryBudget.
// - Neutral leaves fails and cooldown untouched.
inline void RecordDestOutcome(DestRecord& dest, OutcomeKind outcome, std::string const& reason,
                              std::uint32_t cooldownSec, std::uint32_t retryBudget, std::uint32_t cautionTtlSec,
                              bool cooldownOnSuccess, std::uint32_t nowSec, std::uint32_t currentLevel)
{
    std::uint32_t const budget = std::max<std::uint32_t>(1u, retryBudget);
    dest.lastReason = reason;
    if (dest.lastAttemptSec == 0 || nowSec > dest.lastAttemptSec)
        dest.lastAttemptSec = nowSec;

    if (outcome == OutcomeKind::Success)
    {
        dest.fails = 0;
        dest.cautionUntilSec = 0;
        dest.failedAtLevel = 0;
        if (cooldownOnSuccess && cooldownSec > 0)
            dest.cooldownUntilSec = nowSec + cooldownSec;
        else
            dest.cooldownUntilSec = 0;
    }
    else if (outcome == OutcomeKind::Failure)
    {
        ++dest.fails;
        dest.cooldownUntilSec = nowSec + cooldownSec;
        if (dest.fails >= budget)
        {
            dest.cautionUntilSec = nowSec + std::max<std::uint32_t>(cooldownSec, cautionTtlSec);
            dest.failedAtLevel = currentLevel;
        }
    }
}

// Reconsiders exhausted destinations when character gains a level (keeps active short cooldown intact).
inline void ReconsiderOnLevelUp(std::unordered_map<std::string, DestRecord>& dests, std::uint32_t newLevel)
{
    if (newLevel == 0)
        return;
    for (auto& [key, d] : dests)
    {
        if (d.failedAtLevel > 0 && newLevel > d.failedAtLevel)
        {
            d.fails = 0;
            d.cautionUntilSec = 0;
            d.failedAtLevel = 0;
        }
    }
}

// Resets transient session retry counters on logout while preserving active durable learned caution
// (cautionUntilSec > nowSec) and evicting stale entries.
inline void OnSessionLogout(std::unordered_map<std::string, DestRecord>& dests, std::uint32_t nowSec,
                            std::uint32_t retryBudget)
{
    std::uint32_t const budget = std::max<std::uint32_t>(1u, retryBudget);
    for (auto it = dests.begin(); it != dests.end();)
    {
        DestRecord& d = it->second;
        bool const hasActiveCaution = (d.fails >= budget && d.cautionUntilSec > nowSec);
        if (hasActiveCaution)
        {
            // Keep durable learned caution across relog; clear short session cooldown so only caution governs.
            d.cooldownUntilSec = 0;
            ++it;
        }
        else
        {
            // Transient session failures / expired entries are cleared on logout.
            it = dests.erase(it);
        }
    }
}

// Evicts stale destination entries by TTL and enforces MAX_DESTS_PER_BOT bound (oldest first).
inline void PruneDests(std::unordered_map<std::string, DestRecord>& dests, std::uint32_t nowSec,
                       std::uint32_t evictTtlSec = DEFAULT_DEST_EVICT_TTL_SEC,
                       std::size_t maxEntries = MAX_DESTS_PER_BOT)
{
    for (auto it = dests.begin(); it != dests.end();)
    {
        DestRecord const& d = it->second;
        bool const activeCooldown = nowSec < d.cooldownUntilSec;
        bool const activeCaution = nowSec < d.cautionUntilSec;
        bool const stale = !activeCooldown && !activeCaution && d.lastAttemptSec > 0 &&
                           nowSec > d.lastAttemptSec + evictTtlSec;
        if (stale)
            it = dests.erase(it);
        else
            ++it;
    }

    if (dests.size() <= maxEntries)
        return;

    // Evict entries without active caution/cooldown FIRST before ever evicting active cautions.
    struct EvictCandidate
    {
        bool activeHold = false;
        std::uint32_t lastAttemptSec = 0;
        std::string key;
    };
    std::vector<EvictCandidate> order;
    order.reserve(dests.size());
    for (auto const& [k, d] : dests)
    {
        bool const activeHold = (nowSec < d.cautionUntilSec || nowSec < d.cooldownUntilSec);
        order.push_back(EvictCandidate{activeHold, d.lastAttemptSec, k});
    }
    std::sort(order.begin(), order.end(), [](EvictCandidate const& a, EvictCandidate const& b) {
        if (a.activeHold != b.activeHold)
            return !a.activeHold;  // non-active holds evicted first
        return a.lastAttemptSec < b.lastAttemptSec;
    });
    std::size_t const toDrop = dests.size() - maxEntries;
    for (std::size_t i = 0; i < toDrop; ++i)
        dests.erase(order[i].key);
}

inline void PruneLogMap(std::unordered_map<std::string, std::uint32_t>& logs, std::uint32_t nowSec,
                        std::uint32_t ttlSec = DEFAULT_LOG_EVICT_TTL_SEC,
                        std::size_t maxEntries = MAX_LOGS_PER_BOT)
{
    for (auto it = logs.begin(); it != logs.end();)
    {
        if (nowSec > it->second + ttlSec)
            it = logs.erase(it);
        else
            ++it;
    }
    if (logs.size() <= maxEntries)
        return;
    std::vector<std::pair<std::uint32_t, std::string>> order;
    order.reserve(logs.size());
    for (auto const& [k, ts] : logs)
        order.emplace_back(ts, k);
    std::sort(order.begin(), order.end());
    std::size_t const toDrop = logs.size() - maxEntries;
    for (std::size_t i = 0; i < toDrop; ++i)
        logs.erase(order[i].second);
}

// #298 / N4: On idle-unstuck teleport, clear ONLY the single destination that led to the teleport
// (activeDestKey if non-empty, else the single most recently attempted non-"owner:" destination within
// fallbackMaxAgeSec), and NEVER clear danger/corpse-camp/unsafe-route cautions.
// Unrelated cooled-down destinations stay intact.
inline constexpr std::uint32_t DEFAULT_TELEPORT_FALLBACK_MAX_AGE_SEC = 900u;

inline bool ClearStallCooldownOnTeleport(std::unordered_map<std::string, DestRecord>& dests,
                                         std::string const& activeDestKey,
                                         std::uint32_t nowSec = 0,
                                         std::uint32_t fallbackMaxAgeSec = DEFAULT_TELEPORT_FALLBACK_MAX_AGE_SEC)
{
    auto isDangerReason = [](std::string const& r) {
        return r == "danger" || r == "pause-cap" || r == "corpse-camp-escape" || r == "unsafe-route";
    };

    if (!activeDestKey.empty())
    {
        auto it = dests.find(activeDestKey);
        if (it == dests.end() || isDangerReason(it->second.lastReason))
            return false;
        dests.erase(it);
        return true;
    }

    // No active lease key: clear at most the single most-recently-attempted non-"owner:" destination
    // within fallbackMaxAgeSec (900 s default), provided it is not a danger reason.
    auto best = dests.end();
    for (auto it = dests.begin(); it != dests.end(); ++it)
    {
        if (it->first.rfind("owner:", 0) == 0)
            continue;
        if (it->second.lastAttemptSec == 0)
            continue;
        if (nowSec > 0 && (nowSec < it->second.lastAttemptSec || (nowSec - it->second.lastAttemptSec) > fallbackMaxAgeSec))
            continue;
        if (best == dests.end() || it->second.lastAttemptSec > best->second.lastAttemptSec)
            best = it;
    }
    if (best == dests.end() || isDangerReason(best->second.lastReason))
        return false;
    dests.erase(best);
    return true;
}

// ---------------------------------------------------------------------------
// Area-and-Time Keyed Danger & Death History (consolidated #67)
// Survives lease changes and relog; pruned strictly by rolling window TTL.
// ---------------------------------------------------------------------------
class DangerHistory
{
public:
    void RecordDangerFight(std::uint32_t mapId, std::uint32_t zoneId, std::uint32_t nowSec,
                           std::uint32_t windowSec = DEFAULT_DANGER_WINDOW_SEC)
    {
        std::uint64_t const key = AreaKey(mapId, zoneId);
        auto& vec = _dangerByArea[key];
        PruneVec(vec, nowSec, windowSec);
        vec.push_back(nowSec);
        BoundAreas(_dangerByArea);
    }

    void RecordDeath(std::uint32_t mapId, std::uint32_t zoneId, std::uint32_t nowSec,
                     std::uint32_t windowSec = DEFAULT_DANGER_WINDOW_SEC)
    {
        std::uint64_t const key = AreaKey(mapId, zoneId);
        auto& vec = _deathByArea[key];
        PruneVec(vec, nowSec, windowSec);
        vec.push_back(nowSec);
        BoundAreas(_deathByArea);
    }

    std::size_t DangerCount(std::uint32_t mapId, std::uint32_t zoneId, std::uint32_t nowSec,
                            std::uint32_t windowSec = DEFAULT_DANGER_WINDOW_SEC)
    {
        std::uint64_t const key = AreaKey(mapId, zoneId);
        auto it = _dangerByArea.find(key);
        if (it == _dangerByArea.end())
            return 0;
        PruneVec(it->second, nowSec, windowSec);
        if (it->second.empty())
        {
            _dangerByArea.erase(it);
            return 0;
        }
        return it->second.size();
    }

    std::uint32_t EarliestDangerSec(std::uint32_t mapId, std::uint32_t zoneId, std::uint32_t nowSec,
                                    std::uint32_t windowSec = DEFAULT_DANGER_WINDOW_SEC)
    {
        std::uint64_t const key = AreaKey(mapId, zoneId);
        auto it = _dangerByArea.find(key);
        if (it == _dangerByArea.end())
            return 0;
        PruneVec(it->second, nowSec, windowSec);
        if (it->second.empty())
        {
            _dangerByArea.erase(it);
            return 0;
        }
        return it->second.front();
    }

    std::size_t DeathCount(std::uint32_t mapId, std::uint32_t zoneId, std::uint32_t nowSec,
                           std::uint32_t windowSec = DEFAULT_DANGER_WINDOW_SEC)
    {
        std::uint64_t const key = AreaKey(mapId, zoneId);
        auto it = _deathByArea.find(key);
        if (it == _deathByArea.end())
            return 0;
        PruneVec(it->second, nowSec, windowSec);
        if (it->second.empty())
        {
            _deathByArea.erase(it);
            return 0;
        }
        return it->second.size();
    }

    void ClearAreaDanger(std::uint32_t mapId, std::uint32_t zoneId)
    {
        _dangerByArea.erase(AreaKey(mapId, zoneId));
    }

    void PruneAll(std::uint32_t nowSec, std::uint32_t windowSec = DEFAULT_DANGER_WINDOW_SEC)
    {
        PruneMap(_dangerByArea, nowSec, windowSec);
        PruneMap(_deathByArea, nowSec, windowSec);
    }

    bool Empty() const { return _dangerByArea.empty() && _deathByArea.empty(); }

private:
    static void PruneVec(std::vector<std::uint32_t>& vec, std::uint32_t nowSec, std::uint32_t windowSec)
    {
        while (!vec.empty() && nowSec >= vec.front() && nowSec - vec.front() >= windowSec)
            vec.erase(vec.begin());
    }

    static void PruneMap(std::unordered_map<std::uint64_t, std::vector<std::uint32_t>>& m, std::uint32_t nowSec,
                         std::uint32_t windowSec)
    {
        for (auto it = m.begin(); it != m.end();)
        {
            PruneVec(it->second, nowSec, windowSec);
            if (it->second.empty())
                it = m.erase(it);
            else
                ++it;
        }
    }

    static void BoundAreas(std::unordered_map<std::uint64_t, std::vector<std::uint32_t>>& m)
    {
        if (m.size() <= MAX_DANGER_AREAS_PER_BOT)
            return;
        std::uint64_t oldestKey = 0;
        std::uint32_t oldestTs = 0xFFFFFFFFu;
        for (auto const& [k, vec] : m)
        {
            std::uint32_t const ts = vec.empty() ? 0u : vec.back();
            if (ts <= oldestTs)
            {
                oldestTs = ts;
                oldestKey = k;
            }
        }
        m.erase(oldestKey);
    }

    std::unordered_map<std::uint64_t, std::vector<std::uint32_t>> _dangerByArea;
    std::unordered_map<std::uint64_t, std::vector<std::uint32_t>> _deathByArea;
};

// ---------------------------------------------------------------------------
// Hearth Escape Readiness Guard (consolidated #67)
// ---------------------------------------------------------------------------
struct HearthEscapeInput
{
    bool suspended = false;        // dead or in combat
    bool isCasting = false;        // active spell cast in progress
    bool hasStone = false;
    std::uint32_t stoneSpellId = 0;
    bool onSpellCooldown = false;
    bool onItemCooldown = false;
};

struct HearthEscapeDecision
{
    bool canCast = false;
    char const* action = "end";    // "hearth" | "end-suspended" | "end-casting" | "end-cooldown" | "end-no-stone"
};

inline HearthEscapeDecision EvaluateHearthEscape(HearthEscapeInput const& in)
{
    if (in.suspended)
        return HearthEscapeDecision{false, "end-suspended"};
    if (in.isCasting)
        return HearthEscapeDecision{false, "end-casting"};
    if (!in.hasStone || in.stoneSpellId == 0)
        return HearthEscapeDecision{false, "end-no-stone"};
    if (in.onSpellCooldown || in.onItemCooldown)
        return HearthEscapeDecision{false, "end-cooldown"};
    return HearthEscapeDecision{true, "hearth"};
}
}  // namespace CompanionLeaseLogic

#endif
