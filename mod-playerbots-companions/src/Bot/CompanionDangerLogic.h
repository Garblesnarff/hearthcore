/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_DANGER_LOGIC_H
#define PLAYERBOTS_COMPANION_DANGER_LOGIC_H

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <string>
#include <vector>

// Pure C++17 unified zone & route danger evaluator (Issue #81).
// Zero AzerothCore dependencies so CompanionBotMgr, CompanionQuest, CompanionCraft, CompanionDuty,
// CompanionTransport, and standalone C++17 unit tests execute the exact same danger threshold,
// cross-map zone resolution, adaptive path sampling, and fail-closed unknown-zone rules.
namespace CompanionDanger
{
inline constexpr float DEFAULT_SAMPLE_STEP_YARDS = 150.0f;
inline constexpr std::uint32_t MIN_PATH_SAMPLES = 6;
inline constexpr std::uint32_t MAX_PATH_SAMPLES = 64;

struct ZoneLevelInfo
{
    bool hasHostileRange = false;  // false for known safe/sanctuary zones (e.g. capital cities with no hostile mobs)
    std::uint32_t lo = 0;          // 10th-percentile hostile mob level in zone
    std::uint32_t hi = 0;          // 90th-percentile hostile mob level in zone
};

struct WalkSegment
{
    std::uint32_t mapId = 0;
    float fromX = 0.0f;
    float fromY = 0.0f;
    float toX = 0.0f;
    float toY = 0.0f;
    bool fromBot = false;  // true for segment starting at bot's current position; false for post-flight / post-boat leg
};

// ONE shared danger gap across quest, craft, duty, and transport checks (never less than 1).
inline std::uint32_t EffectiveDangerGap(std::uint32_t configuredGap)
{
    return std::max<std::uint32_t>(1, configuredGap);
}

// Allowlist of autonomous trip lease owners subject to runtime post-leg transport danger checks.
// Excludes GM `.companion travel` (`travel:*`) and owner/coop-driven movement.
inline bool IsAutonomousTransportOwner(std::string const& owner)
{
    return owner.rfind("quest:", 0) == 0 || owner.rfind("turnin:", 0) == 0 || owner.rfind("hub:", 0) == 0 ||
           owner.rfind("mount:", 0) == 0 || owner.rfind("craft:", 0) == 0 || owner.rfind("duty:", 0) == 0 ||
           owner.rfind("gather:", 0) == 0 || owner == "fish";
}

// Single authoritative zone danger predicate shared by quest, craft, duty, and route checks.
// - zoneId == 0 is UNKNOWN: fails CLOSED when failClosedOnUnknown == true (never treated as safe for quest/cross-map).
// - zoneId > 0 with !info.hasHostileRange is a known non-hostile sanctuary/city (e.g. Stormwind/Ironforge) -> safe.
// - Otherwise dangerous iff zone's 10th-percentile hostile level >= botLevel + EffectiveDangerGap(dangerGap).
inline bool IsZoneTooDangerous(std::uint32_t botLevel, std::uint32_t zoneId, ZoneLevelInfo const& info,
                               std::uint32_t dangerGap, bool failClosedOnUnknown = true)
{
    if (zoneId == 0)
        return failClosedOnUnknown;
    if (!info.hasHostileRange)
        return false;
    return info.lo >= botLevel + EffectiveDangerGap(dangerGap);
}

// Resolves the authoritative zone for an objective point (especially cross-map objectives!).
// Prefers the actual point zone (CachedZoneAt(mapId, x, y)); falls back to questZoneOrSort ONLY when
// pointZone == 0 AND questZoneOrSort > 0 (positive zone ID, never negative sort ID). Returns 0 if unknown.
inline std::uint32_t ResolveObjectiveZone(std::uint32_t pointZone, std::int32_t questZoneOrSort)
{
    if (pointZone > 0)
        return pointZone;
    if (questZoneOrSort > 0)
        return static_cast<std::uint32_t>(questZoneOrSort);
    return 0;
}

// Computes adaptive sample count along a ground walk segment so long routes (up to ~9600 yd at 64*150 yd)
// never skip over a high-level strip between coarse fixed samples.
inline std::uint32_t ComputeSegmentSampleCount(float fromX, float fromY, float toX, float toY,
                                               float stepYards = DEFAULT_SAMPLE_STEP_YARDS)
{
    if (!std::isfinite(fromX) || !std::isfinite(fromY) || !std::isfinite(toX) || !std::isfinite(toY))
        return 0;  // invalid coordinates -> fail closed in caller
    float const dx = toX - fromX;
    float const dy = toY - fromY;
    float const dist = std::sqrt(dx * dx + dy * dy);
    if (!std::isfinite(dist))
        return 0;
    if (dist <= 1.0f)
        return 1;
    float const step = (std::isfinite(stepYards) && stepYards >= 25.0f) ? stepYards : DEFAULT_SAMPLE_STEP_YARDS;
    std::uint32_t const needed = static_cast<std::uint32_t>(std::ceil(dist / step));
    return std::clamp(needed, MIN_PATH_SAMPLES, MAX_PATH_SAMPLES);
}

// Evaluates a single ground walk segment by sampling intermediate points and endpoints.
// - includeStart == true checks t=0 (used for post-flight / post-boat arrival legs so dangerous docks/FMs are caught!).
// - originZone > 0 (only when !includeStart) lets a bot currently standing inside a dangerous zone LEAVE it through
//   an unbroken prefix of originZone toward a safe destination, while rejecting any NEW dangerous zone or re-entry.
// - Unknown zone (0) when failClosedOnUnknown == true: fails immediately at start (t=0 when includeStart) or endpoint
//   (t=1), and after 2 consecutive unknown intermediate samples (so a single sparse-grid clearing over a bridge/river
//   never causes false-positive trip blocks while real unmapped corridors fail closed).
// LookupZoneFn: std::uint32_t(std::uint32_t mapId, float x, float y)
// LookupBoundsFn: ZoneLevelInfo(std::uint32_t zoneId)
template <typename LookupZoneFn, typename LookupBoundsFn>
inline bool IsWalkSegmentTooDangerous(WalkSegment const& seg, std::uint32_t botLevel, std::uint32_t dangerGap,
                                      LookupZoneFn&& lookupZone, LookupBoundsFn&& lookupBounds,
                                      bool failClosedOnUnknown = true, bool includeStart = false,
                                      std::uint32_t originZone = 0,
                                      float stepYards = DEFAULT_SAMPLE_STEP_YARDS)
{
    std::uint32_t const samples = ComputeSegmentSampleCount(seg.fromX, seg.fromY, seg.toX, seg.toY, stepYards);
    if (samples == 0)
        return true;  // Non-finite coordinates fail closed

    std::uint32_t const startIdx = includeStart ? 0u : 1u;
    bool leavingOrigin =
        (!includeStart && originZone != 0 &&
         IsZoneTooDangerous(botLevel, originZone, lookupBounds(originZone), dangerGap, false));
    std::uint32_t consecutiveUnknown = 0;

    for (std::uint32_t i = startIdx; i <= samples; ++i)
    {
        float const t = static_cast<float>(i) / static_cast<float>(samples);
        float const px = seg.fromX + (seg.toX - seg.fromX) * t;
        float const py = seg.fromY + (seg.toY - seg.fromY) * t;
        std::uint32_t const zone = lookupZone(seg.mapId, px, py);

        if (zone == 0)
        {
            if (leavingOrigin && i < samples)
                continue;  // Still exiting an uncached/dangerous origin strip
            ++consecutiveUnknown;
            if (failClosedOnUnknown && (i == 0 || i == samples || consecutiveUnknown >= 2))
                return true;
            continue;
        }
        consecutiveUnknown = 0;

        if (leavingOrigin)
        {
            if (zone == originZone)
            {
                // Still inside the origin zone on the way out. Only reject if the destination ITSELF is still in
                // this dangerous origin zone (i == samples).
                if (i < samples)
                    continue;
            }
            else
            {
                leavingOrigin = false;
            }
        }

        ZoneLevelInfo const info = lookupBounds(zone);
        if (IsZoneTooDangerous(botLevel, zone, info, dangerGap, failClosedOnUnknown))
            return true;
    }
    return false;
}

// Evaluates a full planned route consisting of its real ground walk segments (excluding airborne flight legs and
// boat/tram/portal/hearth crossings) plus its destination zone.
template <typename LookupZoneFn, typename LookupBoundsFn>
inline bool IsPlannedRouteTooDangerous(std::vector<WalkSegment> const& walkSegments, std::uint32_t destZone,
                                       std::uint32_t botLevel, std::uint32_t dangerGap,
                                       LookupZoneFn&& lookupZone, LookupBoundsFn&& lookupBounds,
                                       bool failClosedOnUnknown = true, std::uint32_t botCurrentZone = 0,
                                       float stepYards = DEFAULT_SAMPLE_STEP_YARDS)
{
    ZoneLevelInfo const destInfo = destZone ? lookupBounds(destZone) : ZoneLevelInfo{};
    if (IsZoneTooDangerous(botLevel, destZone, destInfo, dangerGap, failClosedOnUnknown))
        return true;
    for (WalkSegment const& seg : walkSegments)
    {
        bool const includeStart = !seg.fromBot;
        std::uint32_t const origZ = seg.fromBot ? botCurrentZone : 0u;
        if (IsWalkSegmentTooDangerous(seg, botLevel, dangerGap, lookupZone, lookupBounds, failClosedOnUnknown,
                                      includeStart, origZ, stepYards))
            return true;
    }
    return false;
}

}  // namespace CompanionDanger

#endif
