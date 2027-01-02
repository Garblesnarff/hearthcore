/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_COOP_LIFECYCLE_LOGIC_H
#define PLAYERBOTS_COMPANION_COOP_LIFECYCLE_LOGIC_H

#include "CompanionLfgBridgeLogic.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

// Pure C++17 native bot-only cooperative dungeon lifecycle & leader execution state machine (Issue #21).
// Zero AzerothCore header dependencies so CompanionBrain.cpp, CompanionBotMgr.cpp, CompanionLeadStrategy.cpp,
// CompanionClassStrategy.cpp, Playerbots.cpp, and standalone native C++17 tests enforce identical invariants.
//
// Core invariants:
// - Native RDF teleport & native group/instance execution only; NO encounter bypasses, NO injected loot,
//   NO model/LLM calls in combat.
// - Owner-led / human-grouped runs are strictly untouched (every evaluation checks !groupedWithOwner && !hasHuman).
// - Native group readiness: ALL 5 members must be online, in-world, alive, and on the target dungeon map before
//   pulling or traversing. Entry timeout clock starts ONLY once in LFG group or target dungeon (bounded 180s).
// - Dynamic leader & follower control: per-member leader tracking prevents mixed in/out-of-dungeon flapping;
//   effective leader has NO conflicting solo movement and keeps +loot; followers keep +follow,+loot and re-bind
//   master cleanly on leader failover.
// - In-instance progression: verified stock dungeon boss waypoints (Stockade map 34, Deadmines map 36 including
//   Sneed's Shredder door boss) guide the tank between cleared corridors. Peek is strictly read-only; only Execute
//   advances waypointIndex.
// - Honest completion evidence: separates FinalBossKill vs LfgFinished (never fabricates a boss entry!); enforces
//   bounded post-boss loot grace + bounded hard-cap exit timeout (no infinite combat/dead wedge) and force-claims
//   terminal DB outcomes on disband during loot grace.
// - Bounded wipe & stall recovery: debounced party wipes (max 3), wipe recovery timeout (300s for Deadmines ghost
//   run), and combat-stall cap (300s without kills) prevent infinite corpse loops or stuck-combat wedges.
namespace CompanionCoopLifecycle
{
inline constexpr std::uint32_t DEFAULT_ENTRY_TIMEOUT_SEC = 180;
inline constexpr std::uint32_t DEFAULT_POST_BOSS_LOOT_GRACE_SEC = 20;
inline constexpr std::uint32_t DEFAULT_MAX_COOP_WIPES = 3;
inline constexpr std::uint32_t DEFAULT_WIPE_RECOVERY_TIMEOUT_SEC = 300;
inline constexpr std::uint32_t DEFAULT_STALL_TIMEOUT_SEC = 600;
inline constexpr std::uint32_t DEFAULT_COMBAT_STALL_CAP_SEC = 300;
inline constexpr std::uint32_t DEFAULT_EXIT_HARD_CAP_SEC = 120;
inline constexpr std::uint32_t DEFAULT_EXIT_RETRY_SEC = 15;
inline constexpr float WAYPOINT_ARRIVAL_DIST = 14.0f;
inline constexpr std::uint32_t EXPECTED_COOP_PARTY_SIZE = 5;

enum class RunPhase : std::uint8_t
{
    WaitingForGroupEntry = 0,  // Waiting for all 5 native LFG members to load into the target dungeon map
    Traversing = 1,            // Active dungeon clear (pulling packs + advancing along verified wing waypoints)
    WipeRecovery = 2,          // Party wiped; bounded recovery back to all-alive in dungeon
    CompletedLootGrace = 3,    // Final boss dead / LFG finished; brief out-of-combat grace for real boss loot
    CompletedExitPending = 4,  // Ready to leave natively (TeleportToEntryPoint) & persist state='completed'
    AbortedExitPending = 5,    // Bounded failure (entry timeout / max wipes / stall): exit cleanly & persist 'aborted'
};

enum class CompletionSource : std::uint8_t
{
    None = 0,
    FinalBossKill = 1,
    LfgFinished = 2,
};

struct DungeonWaypoint
{
    float x = 0.0f;
    float y = 0.0f;
    float z = 0.0f;
    std::uint32_t bossEntry = 0;  // Optional boss creature_template entry at this waypoint (0 = corridor)
    char const* label = "";
};

struct DungeonRouteSpec
{
    std::uint32_t mapId = 0;
    std::uint32_t finalBossEntry = 0;
    char const* slug = "";
    std::vector<DungeonWaypoint> waypoints;
};

// Verified real AzerothCore 3.3.5a creature.sql coordinates for hand-authored dungeon routes.
// Multi-wing maps (e.g. Scarlet Monastery map 189: Graveyard=18, Armory=163, Cathedral=164, Library=165)
// require an explicit lfgDungeonId and fail closed (nullptr) on unknown or unspecified wings.
inline DungeonRouteSpec const* LookupDungeonRoute(std::uint32_t mapId, std::uint32_t lfgDungeonId = 0)
{
    static DungeonRouteSpec const kStockade = {
        34,
        1716,  // Bazil Thredd (final boss)
        "stockade_n",
        {
            {159.582f, 1.25311f, -25.6062f, 1696, "Targorr the Dread"},
            {166.789f, 134.787f, -33.9396f, 1663, "Dextren Ward"},
            {142.644f, -71.8536f, -34.8562f, 1666, "Kam Deepfury"},
            {89.5518f, -136.922f, -33.9396f, 1716, "Bazil Thredd"},
        },
    };
    static DungeonRouteSpec const kDeadmines = {
        36,
        639,  // Edwin VanCleef (final boss, instance_encounters lastEncounterDungeon=6)
        "deadmines_n",
        {
            {-192.915f, -448.211f, 54.4339f, 644, "Rhahk'Zor"},
            {-289.453f, -513.009f, 49.6785f, 643, "Sneed"},
            {-243.000f, -578.600f, 51.1000f, 0, "Foundry Door"},
            {-215.000f, -595.000f, 36.0000f, 0, "Foundry Ramp"},
            {-177.362f, -574.458f, 19.3113f, 1763, "Gilnid"},
            {-106.409f, -617.284f, 13.8495f, 0, "Defias Gunpowder"},
            {-107.562f, -659.674f, 7.21211f, 0, "Defias Cannon"},
            {-22.8471f, -797.283f, 20.3745f, 646, "Mr. Smite"},
            {-67.6000f, -853.700f, 17.1000f, 645, "Cookie"},
            // Logged Proofwarden ground positions from dm-fix-297 Run 5 (01:31:27 & 01:31:45 CT; #284 A.4 table).
            {-104.000f, -801.300f, 21.0000f, 0, "Ship Ramp Lower"},
            {-113.000f, -812.000f, 30.2000f, 0, "Ship Ramp Upper"},
            {-59.6200f, -820.132f, 41.6134f, 647, "Captain Greenskin"},
            {-87.3690f, -819.895f, 39.3004f, 639, "Edwin VanCleef"},
        },
    };
    static DungeonRouteSpec const kShadowfangKeep = {
        33,
        4275,  // Archmage Arugal (final boss, lfgDungeonId=8, band 16-26)
        "sfk_n",
        {
            {-229.13f, 2109.18f, 76.89f, 0, "Entrance"},
            {-252.10f, 2123.10f, 81.20f, 3914, "Rethilgore"},
            {-202.60f, 2258.00f, 76.30f, 3886, "Razorclaw the Butcher"},
            {-275.30f, 2297.40f, 76.20f, 3887, "Baron Silverlaine"},
            {-222.60f, 2259.40f, 102.80f, 4278, "Commander Springvale"},
            {-236.70f, 2146.10f, 100.10f, 4279, "Odo the Blindwatcher"},
            {-172.10f, 2180.10f, 109.80f, 0, "Upper Battlements"},
            {-128.10f, 2179.10f, 112.80f, 0, "Keep Hallway"},
            {-135.60f, 2168.70f, 128.80f, 4274, "Fenrus the Devourer"},
            {-121.80f, 2162.60f, 138.70f, 0, "Wolf Tower Stairs"},
            {-120.70f, 2162.00f, 155.80f, 3927, "Wolf Master Nandos"},
            {-76.80f, 2152.40f, 155.80f, 4275, "Archmage Arugal"},
        },
    };
    static DungeonRouteSpec const kRazorfenKraul = {
        47,
        4421,  // Charlga Razorflank (final boss, lfgDungeonId=16, band 22-32)
        "razorfen_kraul_n",
        {
            {1943.00f, 1544.63f, 82.00f, 0, "Entrance"},
            {2020.40f, 1493.40f, 74.50f, 0, "Entry Tunnel"},
            {2143.00f, 1581.60f, 80.40f, 6168, "Roogug"},
            {2122.20f, 1485.50f, 73.10f, 0, "South Crossing"},
            {2082.30f, 1463.50f, 73.20f, 4424, "Aggem Thorncurse"},
            {2146.40f, 1411.20f, 74.00f, 4428, "Death Speaker Jargba"},
            {2178.60f, 1474.30f, 72.40f, 0, "East Ramp"},
            {2203.10f, 1640.10f, 85.90f, 4420, "Overlord Ramtusk"},
            {2190.40f, 1864.30f, 79.10f, 4421, "Charlga Razorflank"},
        },
    };
    static DungeonRouteSpec const kGnomeregan = {
        90,
        7800,  // Mekgineer Thermaplugg (final boss, lfgDungeonId=14, band 23-33)
        "gnomeregan_n",
        {
            {-332.22f, -2.28f, -150.86f, 0, "Entrance"},
            {-397.20f, 50.20f, -154.70f, 0, "Hall of Gears"},
            {-508.58f, 82.35f, -154.71f, 0, "Hall of Gears West"},
            {-493.01f, 201.55f, -160.35f, 0, "Clean Zone Upper"},
            {-547.93f, 147.62f, -201.95f, 0, "Clean Zone Ramp"},
            {-471.39f, 48.48f, -207.95f, 7079, "Viscous Fallout"},
            {-478.65f, 161.35f, -208.60f, 0, "Dormitory South"},
            {-496.27f, 276.01f, -209.38f, 0, "Dormitory Mid"},
            {-520.42f, 405.25f, -230.47f, 0, "Dormitory North"},
            {-481.10f, 539.73f, -230.47f, 0, "Electrocutioner Ramp"},
            {-552.05f, 502.90f, -216.73f, 6235, "Electrocutioner 6000"},
            {-595.21f, 572.76f, -230.47f, 0, "Launch Bay North"},
            {-636.77f, 442.90f, -230.47f, 0, "Launch Bay Mid"},
            {-638.93f, 363.73f, -255.54f, 0, "Launch Bay Ramp"},
            {-717.87f, 434.67f, -272.87f, 0, "Engineering Labs Entry"},
            {-804.48f, 421.61f, -272.34f, 0, "Engineering Labs West"},
            {-889.14f, 360.67f, -272.51f, 6229, "Crowd Pummeler 9-60"},
            {-822.37f, 423.05f, -272.34f, 0, "Engineering Labs Return"},
            {-698.73f, 432.28f, -272.87f, 0, "Tinkers Hallway West"},
            {-616.45f, 485.83f, -272.87f, 0, "Tinkers Hallway East"},
            {-712.10f, 551.00f, -298.00f, 0, "Tinkers Court"},
            {-725.81f, 675.73f, -330.13f, 0, "Tinkers Descent"},
            {-589.40f, 686.10f, -327.00f, 0, "Final Chamber Entry"},
            {-531.32f, 670.16f, -325.19f, 7800, "Mekgineer Thermaplugg"},
        },
    };
    static DungeonRouteSpec const kRazorfenDowns = {
        129,
        7358,  // Amnennar the Coldbringer (final boss, lfgDungeonId=20, band 32-42)
        "razorfen_downs_n",
        {
            {2592.55f, 1107.50f, 51.29f, 0, "Entrance"},
            {2567.60f, 1087.20f, 50.90f, 0, "Entry Corridor"},
            {2566.60f, 941.90f, 54.40f, 0, "Murder Pens"},
            {2541.86f, 899.48f, 49.31f, 0, "Murder Pens South"},
            {2494.43f, 797.71f, 41.67f, 0, "Mordresh Approach"},
            {2571.30f, 711.50f, 56.10f, 0, "Mordresh Ramp"},
            {2466.62f, 671.44f, 63.47f, 7357, "Mordresh Fire Eye"},
            {2481.36f, 754.86f, 46.56f, 0, "Bone Pile Descent"},
            {2462.90f, 886.70f, 29.40f, 0, "Spiral Descent"},
            {2468.71f, 1006.83f, 23.76f, 8567, "Glutton"},
            {2388.81f, 1038.01f, 25.64f, 0, "Plague Corridor"},
            {2327.80f, 974.20f, 26.90f, 0, "Coldbringer Ascent"},
            {2427.31f, 929.12f, 35.43f, 0, "Coldbringer Spiral Lower"},
            {2391.45f, 1009.24f, 39.25f, 0, "Coldbringer Spiral Mid"},
            {2398.97f, 937.03f, 44.20f, 0, "Coldbringer Spiral Upper"},
            {2403.37f, 960.93f, 55.14f, 7358, "Amnennar the Coldbringer"},
        },
    };
    static DungeonRouteSpec const kSmGraveyard = {
        189,
        4543,  // Bloodmage Thalnos (final boss, lfgDungeonId=18, band 27-37)
        "scarlet_monastery_graveyard_n",
        {
            {1688.99f, 1053.48f, 18.68f, 0, "Entrance"},
            {1739.90f, 1092.90f, 6.90f, 0, "Entrance Corridor"},
            {1786.60f, 1124.40f, 7.60f, 3983, "Interrogator Vishas"},
            {1807.50f, 1168.00f, 6.90f, 0, "Torture Exit Stairs"},
            {1798.80f, 1246.80f, 18.40f, 0, "Graveyard South"},
            {1802.30f, 1315.80f, 18.80f, 0, "Graveyard Center"},
            {1817.80f, 1400.20f, 21.30f, 0, "Crypt Porch"},
            {1814.90f, 1417.90f, 8.40f, 0, "Crypt Upper"},
            {1787.30f, 1417.00f, 0.10f, 0, "Crypt Mid"},
            {1820.30f, 1416.70f, -7.90f, 4543, "Bloodmage Thalnos"},
        },
    };
    static DungeonRouteSpec const kSmLibrary = {
        189,
        6487,  // Arcanist Doan (final boss, lfgDungeonId=165, band 30-40)
        "scarlet_monastery_library_n",
        {
            {255.35f, -209.09f, 18.68f, 0, "Entrance"},
            {210.70f, -222.70f, 18.60f, 0, "Entry Hall"},
            {166.90f, -266.80f, 18.70f, 0, "Kennel Approach"},
            {119.90f, -260.90f, 18.60f, 3974, "Houndmaster Loksey"},
            {195.10f, -305.40f, 18.60f, 0, "Cloister West"},
            {253.90f, -332.60f, 18.60f, 0, "Reading Room Entry"},
            {265.00f, -379.00f, 20.10f, 0, "Library Stacks"},
            {216.50f, -418.50f, 18.60f, 0, "Doan Antechamber"},
            {148.30f, -428.70f, 18.50f, 6487, "Arcanist Doan"},
        },
    };
    static DungeonRouteSpec const kSmArmory = {
        189,
        3975,  // Herod (final boss, lfgDungeonId=163, band 32-42)
        "scarlet_monastery_armory_n",
        {
            {1610.83f, -323.43f, 18.67f, 0, "Entrance"},
            {1670.50f, -346.60f, 18.10f, 0, "Outer Hall"},
            {1717.20f, -362.90f, 18.70f, 0, "Courtyard Entry"},
            {1751.10f, -385.80f, 8.10f, 0, "Lower Courtyard"},
            {1802.10f, -401.30f, 8.10f, 0, "Courtyard East"},
            {1848.90f, -402.20f, 18.80f, 0, "Upper Hall West"},
            {1894.00f, -383.00f, 18.80f, 0, "Training Room"},
            {1926.00f, -394.80f, 18.10f, 0, "Herod Approach"},
            {1965.10f, -431.60f, 6.30f, 3975, "Herod"},
        },
    };
    static DungeonRouteSpec const kSmCathedral = {
        189,
        3977,  // High Inquisitor Whitemane (final boss, lfgDungeonId=164, band 35-45)
        "scarlet_monastery_cathedral_n",
        {
            {855.68f, 1321.50f, 18.67f, 0, "Entrance"},
            {868.40f, 1406.00f, 18.10f, 0, "Courtyard West"},
            {909.20f, 1399.00f, 18.10f, 0, "Fountain Center"},
            {964.30f, 1414.40f, 18.80f, 0, "Courtyard East"},
            {1050.00f, 1399.00f, 29.50f, 0, "Cathedral Nave"},
            {1153.90f, 1398.40f, 32.60f, 3976, "Scarlet Commander Mograine"},
            {1202.10f, 1399.10f, 29.10f, 3977, "High Inquisitor Whitemane"},
        },
    };
    if (mapId == 33 && (lfgDungeonId == 0 || lfgDungeonId == 8))
        return &kShadowfangKeep;
    if (mapId == 34 && (lfgDungeonId == 0 || lfgDungeonId == 12))
        return &kStockade;
    if (mapId == 36 && (lfgDungeonId == 0 || lfgDungeonId == 6))
        return &kDeadmines;
    if (mapId == 47 && (lfgDungeonId == 0 || lfgDungeonId == 16))
        return &kRazorfenKraul;
    if (mapId == 90 && (lfgDungeonId == 0 || lfgDungeonId == 14))
        return &kGnomeregan;
    if (mapId == 129 && (lfgDungeonId == 0 || lfgDungeonId == 20))
        return &kRazorfenDowns;
    if (mapId == 189 && lfgDungeonId == 18)
        return &kSmGraveyard;
    if (mapId == 189 && lfgDungeonId == 165)
        return &kSmLibrary;
    if (mapId == 189 && lfgDungeonId == 163)
        return &kSmArmory;
    if (mapId == 189 && lfgDungeonId == 164)
        return &kSmCathedral;
    return nullptr;
}

// #284 (a): Graveyard-return follower rejoins the lead tank along route waypoints instead of cutting
// a straight line through live mobs. Ends once within 25 yd (and |dz| <= 8 yd) of the tank.
// Z is weighted 3x (9x squared) so stacked ship decks (z=17, 21, 30, 41) do not alias across floors.
inline bool SelectRejoinWaypointTowardsTank(DungeonRouteSpec const& route,
                                            float botX, float botY, float botZ,
                                            float tankX, float tankY, float tankZ,
                                            float& outX, float& outY, float& outZ,
                                            std::size_t* outWpIdx = nullptr,
                                            std::size_t minWpIdx = 0)
{
    if (route.waypoints.empty())
        return false;
    float const dxT = tankX - botX;
    float const dyT = tankY - botY;
    float const dzT = tankZ - botZ;
    float const distToTank = std::sqrt(dxT * dxT + dyT * dyT + dzT * dzT);
    if (distToTank <= 25.0f && std::fabs(dzT) <= 8.0f)
        return false;

    auto nearestIdx = [&](float x, float y, float z) -> std::size_t {
        std::size_t best = 0;
        float bestD2 = std::numeric_limits<float>::max();
        for (std::size_t i = 0; i < route.waypoints.size(); ++i)
        {
            auto const& wp = route.waypoints[i];
            float const dx = wp.x - x;
            float const dy = wp.y - y;
            float const dz = wp.z - z;
            float const d2 = dx * dx + dy * dy + 9.0f * dz * dz;
            if (d2 < bestD2)
            {
                bestD2 = d2;
                best = i;
            }
        }
        return best;
    };

    std::size_t const botIdx = nearestIdx(botX, botY, botZ);
    std::size_t const tankIdx = nearestIdx(tankX, tankY, tankZ);
    if (botIdx >= tankIdx)
        return false;
    // #355: Monotonic floor — a returning member never goes back to a lower waypoint. The floor never passes the
    // tank's waypoint, and it does not end the return: only the member's own position does (last leg of the walk).
    std::size_t const floorIdx = (minWpIdx < tankIdx) ? minWpIdx : tankIdx;
    std::size_t const curIdx = (floorIdx > botIdx) ? floorIdx : botIdx;

    auto const& cur = route.waypoints[curIdx];
    float const dxC = cur.x - botX;
    float const dyC = cur.y - botY;
    float const dzC = cur.z - botZ;
    std::size_t targetIdx = (dxC * dxC + dyC * dyC + dzC * dzC <= 144.0f && curIdx + 1 <= tankIdx) ? (curIdx + 1) : curIdx;
    auto const& dst = route.waypoints[targetIdx];
    outX = dst.x;
    outY = dst.y;
    outZ = dst.z;
    if (outWpIdx)
        *outWpIdx = targetIdx;
    return true;
}

// #284 (b): Select the previous safe waypoint strictly behind the tank's nearest route waypoint.
inline bool SelectPreviousSafeWaypoint(DungeonRouteSpec const& route,
                                       float tankX, float tankY, float tankZ,
                                       float& outX, float& outY, float& outZ,
                                       std::size_t* outSegmentIdx = nullptr)
{
    if (route.waypoints.size() < 2)
        return false;
    std::size_t best = 0;
    float bestD2 = std::numeric_limits<float>::max();
    for (std::size_t i = 0; i < route.waypoints.size(); ++i)
    {
        auto const& wp = route.waypoints[i];
        float const dx = wp.x - tankX;
        float const dy = wp.y - tankY;
        float const dz = wp.z - tankZ;
        float const d2 = dx * dx + dy * dy + 9.0f * dz * dz;
        if (d2 < bestD2)
        {
            bestD2 = d2;
            best = i;
        }
    }
    std::size_t const safeIdx = (best > 0) ? (best - 1) : 0;
    auto const& wp = route.waypoints[safeIdx];
    outX = wp.x;
    outY = wp.y;
    outZ = wp.z;
    if (outSegmentIdx)
        *outSegmentIdx = best;
    return true;
}

// #284 (b): Bounded tracker for non-tank member deaths while the coop tank is parked (out of combat).
// - Fixes the retreat waypoint ONCE when armed (never walks step-by-step back to the entrance).
// - Expires after 90 s.
// - Caps retreats to at most 2 per route segment and 4 per run.
struct CoopParkDeathTracker
{
    static constexpr float kSameSpotRadius = 15.0f;
    static constexpr std::uint32_t kWindowSec = 600u;
    static constexpr std::uint32_t kRetreatThreshold = 2u;
    static constexpr std::uint32_t kRetreatTimeoutSec = 90u;
    static constexpr std::uint32_t kMaxRetreatsPerSegment = 2u;
    static constexpr std::uint32_t kMaxRetreatsPerRun = 4u;

    float spotX = 0.0f;
    float spotY = 0.0f;
    float spotZ = 0.0f;
    std::uint32_t firstDeathAt = 0;
    std::uint32_t deathsAtSpot = 0;

    bool retreatActive = false;
    std::uint32_t retreatArmedAt = 0;
    float retreatX = 0.0f;
    float retreatY = 0.0f;
    float retreatZ = 0.0f;

    std::uint32_t runInstanceId = 0;
    std::size_t lastSegmentIdx = 0;
    std::uint32_t retreatsInSegment = 0;
    std::uint32_t retreatsInRun = 0;

    void ResetIfNewRun(std::uint32_t instanceId)
    {
        if (instanceId != 0 && runInstanceId != instanceId)
        {
            ClearRetreat();
            runInstanceId = instanceId;
            lastSegmentIdx = 0;
            retreatsInSegment = 0;
            retreatsInRun = 0;
        }
    }

    bool RecordMemberDeath(float tankX, float tankY, float tankZ, std::uint32_t nowSec,
                           std::size_t segmentIdx, float safeWpX, float safeWpY, float safeWpZ,
                           std::uint32_t instanceId = 0)
    {
        ResetIfNewRun(instanceId);
        if (retreatActive)
            return false;
        float const dx = tankX - spotX;
        float const dy = tankY - spotY;
        float const dz = tankZ - spotZ;
        bool const sameSpot = (deathsAtSpot > 0) &&
                              (dx * dx + dy * dy + dz * dz <= kSameSpotRadius * kSameSpotRadius) &&
                              (nowSec >= firstDeathAt) && ((nowSec - firstDeathAt) <= kWindowSec);
        if (sameSpot)
            ++deathsAtSpot;
        else
        {
            spotX = tankX;
            spotY = tankY;
            spotZ = tankZ;
            firstDeathAt = nowSec;
            deathsAtSpot = 1;
        }
        if (deathsAtSpot < kRetreatThreshold)
            return false;
        if (retreatsInRun >= kMaxRetreatsPerRun)
            return false;
        if (segmentIdx != lastSegmentIdx)
        {
            lastSegmentIdx = segmentIdx;
            retreatsInSegment = 0;
        }
        if (retreatsInSegment >= kMaxRetreatsPerSegment)
            return false;

        retreatActive = true;
        retreatArmedAt = nowSec;
        retreatX = safeWpX;
        retreatY = safeWpY;
        retreatZ = safeWpZ;
        ++retreatsInSegment;
        ++retreatsInRun;
        return true;
    }

    bool IsRetreatActive(std::uint32_t nowSec, bool* outTimedOut = nullptr)
    {
        if (outTimedOut)
            *outTimedOut = false;
        if (!retreatActive)
            return false;
        if (nowSec >= retreatArmedAt && (nowSec - retreatArmedAt) >= kRetreatTimeoutSec)
        {
            ClearRetreat();
            if (outTimedOut)
                *outTimedOut = true;
            return false;
        }
        return true;
    }

    void ClearRetreat()
    {
        retreatActive = false;
        retreatArmedAt = 0;
        deathsAtSpot = 0;
        firstDeathAt = 0;
    }
};

struct MemberControlInput
{
    std::uint32_t botGuid = 0;
    std::uint64_t opportunityId = 0;
    std::uint32_t groupId = 0;
    std::uint32_t targetMapId = 0;
    std::uint32_t lfgDungeonId = 0;              // Picks the wing on multi-wing maps (0 = unknown)
    std::uint8_t difficulty = 0;                 // 0 = Normal, 1 = Heroic
    bool isLfgGroup = false;
    bool groupedWithOwner = false;
    bool hasHumanMember = false;
    bool botInTargetDungeon = false;
    bool botInCombat = false;
    bool botDead = false;
    bool groupInCombat = false;
    std::uint32_t totalMemberSlots = 0;
    std::uint32_t nativeLeaderGuid = 0;
    std::uint32_t electedTankLeadGuid = 0;       // Alive map-local tank elected by CompanionLead::GroupLead (0 if none)
    std::vector<std::uint32_t> memberSlotGuids;  // Current group member low GUIDs (from Group::GetMemberSlots)
};

struct MemberSelfReport
{
    bool inTargetDungeon = false;
    bool alive = true;
    bool inCombat = false;
    std::uint32_t updatedAt = 0;
};

enum class MemberAction : std::uint8_t
{
    Ignore = 0,         // Human/owner group or invalid/missing run
    ContinueRun = 1,    // Stay in COMPANION_COOPERATIVE and apply leader/follower strategies
    ExitCompleted = 2,  // Final boss killed / LFG finished + loot grace elapsed + safe boundary -> LeaveOrDisbandGroup!
    ExitAborted = 3,    // Bounded failure (entry timeout / max wipes / stall) at safe boundary -> LeaveOrDisbandGroup!
};

struct MemberControlDecision
{
    MemberAction action = MemberAction::Ignore;
    RunPhase phase = RunPhase::WaitingForGroupEntry;
    bool isEffectiveLeader = false;
    std::uint32_t effectiveLeaderGuid = 0;
    bool wantFollowStrategy = false;
    bool wantStayRegroup = false;  // #284: hold revived members at the entrance during WipeRecovery until all 5 are back
    bool wantLootStrategy = true;
    bool stripSoloMovement = true;
    bool allowNewPulls = false;
    bool leaderChanged = false;
    std::uint64_t opportunityId = 0;
    std::string outcomeState;   // "completed" or "aborted" when exiting
    std::string outcomeReason;  // compact <= 64 char token safe for both reason_code(64) & outcome_reason(120)
};

struct RunProgressRecord
{
    std::uint64_t opportunityId = 0;
    std::uint32_t groupId = 0;
    std::uint32_t targetMapId = 0;
    std::uint32_t lfgDungeonId = 0;
    std::uint8_t difficulty = 0;
    RunPhase phase = RunPhase::WaitingForGroupEntry;
    std::uint32_t entryClockStartedAt = 0;  // Starts ONLY once LFG group formed or any member enters dungeon (P1-5)
    std::uint32_t enteredDungeonAt = 0;
    std::uint32_t lastProgressAt = 0;
    std::uint32_t combatStartedAt = 0;      // Bounds stuck-combat progress refresh (P1-3)
    std::uint32_t terminalEnteredAt = 0;    // Bounds ExitCompleted / ExitAborted hard cap (P1-3)
    std::uint32_t lastAuthoritativeDungeonLeader = 0;
    std::uint32_t leaderFailoverCount = 0;
    std::unordered_map<std::uint32_t, std::uint32_t> lastLeaderByMember;  // P0-3: per-member leader prevents flapping!
    std::size_t waypointIndex = 0;
    bool walkbackActive = false;  // True after wipe recovery: walk back through cleared boss waypoints in order.
    bool lastAllAliveInDungeon = false;

    // Real in-instance combat, boss kill, and loot evidence (NEVER fabricated!)
    std::uint32_t creatureKills = 0;
    std::unordered_set<std::uint32_t> killedBossEntries;
    std::uint32_t finalBossEntryKilled = 0;
    CompletionSource completionSource = CompletionSource::None;
    bool lfgDungeonFinished = false;
    std::uint32_t completedAt = 0;
    std::uint32_t lootItemCount = 0;
    std::vector<std::uint32_t> lootItemSample;  // Bounded sample (max 16) for audit logging

    // Bounded wipe tracking (1 wipe per all-dead episode)
    std::uint32_t wipeCount = 0;
    bool inActiveWipeEpisode = false;
    std::uint32_t wipeStartedAt = 0;
    std::string abortReason;

    // Per-member self-reported status (thread-safe across map boundaries, including ghosts at outside graveyards!)
    std::unordered_map<std::uint32_t, MemberSelfReport> memberReports;

    // Per-member exit retry pacing so LeaveOrDisbandGroup isn't spammed every tick
    std::unordered_map<std::uint32_t, std::uint32_t> exitInitiatedAtByMember;
    bool completionDbQueued = false;
};

struct LifecycleConfig
{
    std::uint32_t entryTimeoutSec = DEFAULT_ENTRY_TIMEOUT_SEC;
    std::uint32_t postBossLootGraceSec = DEFAULT_POST_BOSS_LOOT_GRACE_SEC;
    std::uint32_t maxWipes = DEFAULT_MAX_COOP_WIPES;
    std::uint32_t wipeRecoveryTimeoutSec = DEFAULT_WIPE_RECOVERY_TIMEOUT_SEC;
    std::uint32_t stallTimeoutSec = DEFAULT_STALL_TIMEOUT_SEC;
    std::uint32_t combatStallCapSec = DEFAULT_COMBAT_STALL_CAP_SEC;
    std::uint32_t exitHardCapSec = DEFAULT_EXIT_HARD_CAP_SEC;
    std::uint32_t exitRetrySec = DEFAULT_EXIT_RETRY_SEC;
};

// Compact, SQL-safe (alphanumeric + ':' + '_' + '-', strictly <= 64 chars) honest completion token (P1-2 & Must-Verify #8).
inline std::string FormatCompletionOutcomeReason(RunProgressRecord const& rec)
{
    if (rec.completionSource == CompletionSource::FinalBossKill && rec.finalBossEntryKilled != 0)
    {
        return "boss_killed:e" + std::to_string(rec.finalBossEntryKilled) +
               ":b" + std::to_string(rec.killedBossEntries.size()) +
               ":l" + std::to_string(rec.lootItemCount);
    }
    return "lfg_finished:k" + std::to_string(rec.creatureKills) +
           ":l" + std::to_string(rec.lootItemCount);
}

class LifecycleController
{
public:
    bool HasActiveRuns() const { return !_runs.empty(); }

    void RegisterOrRefreshRun(std::uint64_t opportunityId, std::uint32_t groupId, std::uint32_t targetMapId,
                              std::uint32_t nowSec, bool startEntryClock = false,
                              std::uint32_t lfgDungeonId = 0, std::uint8_t difficulty = 0)
    {
        if (opportunityId == 0 || groupId == 0 || targetMapId == 0)
            return;
        auto& rec = _runs[opportunityId];
        if (rec.opportunityId == 0)
        {
            rec.opportunityId = opportunityId;
            rec.groupId = groupId;
            rec.targetMapId = targetMapId;
            rec.difficulty = difficulty;
            rec.phase = RunPhase::WaitingForGroupEntry;
            rec.entryClockStartedAt = startEntryClock ? nowSec : 0;
            rec.lastProgressAt = nowSec;
        }
        else
        {
            if (rec.groupId != 0 && rec.groupId != groupId)
                _oppByGroup.erase(rec.groupId);
            rec.groupId = groupId;
            rec.targetMapId = targetMapId;
            rec.difficulty = difficulty;
            if (startEntryClock && rec.entryClockStartedAt == 0)
                rec.entryClockStartedAt = nowSec;
        }
        if (lfgDungeonId != 0)
            rec.lfgDungeonId = lfgDungeonId;
        _oppByGroup[groupId] = opportunityId;
    }

    // Records real creature kill in an active cooperative dungeon instance (zero bypassed encounters!).
    // Returns true if this kill completed the dungeon's final boss.
    bool RecordCreatureKill(std::uint32_t groupId, std::uint32_t mapId, std::uint32_t creatureEntry,
                            bool isDungeonBoss, std::uint32_t nowSec)
    {
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return false;
        auto rit = _runs.find(git->second);
        if (rit == _runs.end())
            return false;
        auto& rec = rit->second;
        if (rec.targetMapId != mapId || creatureEntry == 0)
            return false;

        ++rec.creatureKills;
        rec.lastProgressAt = nowSec;
        rec.combatStartedAt = nowSec;  // Real kill resets stuck-combat stall timer!
        DungeonRouteSpec const* spec = LookupDungeonRoute(mapId, rec.lfgDungeonId);
        bool const isKnownRouteBoss = (spec && spec->finalBossEntry == creatureEntry) ||
                                      (spec && std::any_of(spec->waypoints.begin(), spec->waypoints.end(),
                                                           [creatureEntry](DungeonWaypoint const& wp) {
                                                               return wp.bossEntry == creatureEntry;
                                                           }));
        // Dungeons without a scripted route take their final boss from the supported-dungeon table. 0 (unknown
        // or ambiguous wing) leaves completion to the native LFG_STATE_FINISHED_DUNGEON observation.
        std::uint32_t const finalBoss =
            spec ? spec->finalBossEntry : CompanionLfgBridge::LookupDungeonFinalBoss(mapId, rec.lfgDungeonId);
        if (isDungeonBoss || isKnownRouteBoss)
        {
            rec.killedBossEntries.insert(creatureEntry);
            if (spec)
            {
                for (std::size_t i = 0; i < spec->waypoints.size(); ++i)
                {
                    if (spec->waypoints[i].bossEntry == creatureEntry && i + 1 > rec.waypointIndex)
                    {
                        rec.waypointIndex = i + 1;
                        rec.walkbackActive = false;
                        break;
                    }
                }
            }
        }

        if (finalBoss != 0 && creatureEntry == finalBoss)
        {
            rec.finalBossEntryKilled = creatureEntry;
            rec.completionSource = CompletionSource::FinalBossKill;
            if (rec.phase != RunPhase::CompletedLootGrace && rec.phase != RunPhase::CompletedExitPending &&
                rec.phase != RunPhase::AbortedExitPending)
            {
                rec.phase = RunPhase::CompletedLootGrace;
                rec.completedAt = nowSec;
            }
            return true;
        }
        return false;
    }

    // Records real loot acquired natively (direct loot OR group roll reward) inside the cooperative dungeon!
    bool RecordLootItem(std::uint32_t groupId, std::uint32_t mapId, std::uint32_t itemEntry, std::uint32_t count,
                        std::uint32_t nowSec)
    {
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return false;
        auto rit = _runs.find(git->second);
        if (rit == _runs.end())
            return false;
        auto& rec = rit->second;
        if (rec.targetMapId != mapId || itemEntry == 0 || count == 0)
            return false;
        rec.lootItemCount += count;
        if (rec.lootItemSample.size() < 16)
            rec.lootItemSample.push_back(itemEntry);
        rec.lastProgressAt = nowSec;
        return true;
    }

    // Called from WORLD THREAD when sLFGMgr->GetState(groupGuid) == LFG_STATE_FINISHED_DUNGEON.
    // P1-2: NEVER invents finalBossEntryKilled! Uses honest CompletionSource::LfgFinished if boss kill wasn't observed.
    bool ObserveLfgDungeonFinished(std::uint32_t groupId, std::uint32_t nowSec)
    {
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return false;
        auto rit = _runs.find(git->second);
        if (rit == _runs.end())
            return false;
        auto& rec = rit->second;
        bool const wasFinished = rec.lfgDungeonFinished;
        rec.lfgDungeonFinished = true;
        if (rec.creatureKills == 0 && rec.finalBossEntryKilled == 0)
            return false;  // Require real in-instance combat/kill evidence
        if (rec.completionSource == CompletionSource::None)
            rec.completionSource = CompletionSource::LfgFinished;
        if (rec.phase != RunPhase::CompletedLootGrace && rec.phase != RunPhase::CompletedExitPending &&
            rec.phase != RunPhase::AbortedExitPending)
        {
            rec.phase = RunPhase::CompletedLootGrace;
            rec.completedAt = nowSec;
            return true;
        }
        return !wasFinished;
    }

    // Records real player death from PlayerScript::OnPlayerKilledByCreature (works even after ghost release!).
    void RecordMemberDeath(std::uint32_t groupId, std::uint32_t botGuid, std::uint32_t nowSec)
    {
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end() || botGuid == 0)
            return;
        auto rit = _runs.find(git->second);
        if (rit == _runs.end())
            return;
        auto& rep = rit->second.memberReports[botGuid];
        rep.alive = false;
        rep.inCombat = false;
        rep.updatedAt = nowSec;
    }

    // Evaluates cooperative group readiness, leader/follower control, wipe recovery, loot grace, and native exit.
    MemberControlDecision EvaluateMember(MemberControlInput const& in, std::uint32_t nowSec,
                                         LifecycleConfig const& cfg = LifecycleConfig{})
    {
        MemberControlDecision dec;
        // P0-1: Strict owner-led / human-group isolation AND fail-closed on missing opportunityId/groupId/targetMapId!
        if (in.groupedWithOwner || in.hasHumanMember || in.botGuid == 0 || in.opportunityId == 0 || in.groupId == 0 ||
            in.targetMapId == 0)
            return dec;

        bool const shouldStartEntryClock = (in.isLfgGroup || in.botInTargetDungeon);
        RegisterOrRefreshRun(in.opportunityId, in.groupId, in.targetMapId, nowSec, shouldStartEntryClock,
                             in.lfgDungeonId, in.difficulty);
        auto runIt = _runs.find(in.opportunityId);
        if (runIt == _runs.end())
            return dec;
        RunProgressRecord& rec = runIt->second;

        // Update this member's own self-report (ZERO cross-map-thread Player* dereferences!).
        rec.memberReports[in.botGuid] = MemberSelfReport{
            in.botInTargetDungeon,
            !in.botDead,
            in.botInCombat,
            nowSec,
        };

        // Prune stale reports for members no longer in the group
        if (!in.memberSlotGuids.empty())
        {
            std::unordered_set<std::uint32_t> liveSet(in.memberSlotGuids.begin(), in.memberSlotGuids.end());
            for (auto it = rec.memberReports.begin(); it != rec.memberReports.end();)
            {
                if (liveSet.count(it->first) == 0)
                    it = rec.memberReports.erase(it);
                else
                    ++it;
            }
        }

        // Aggregate party readiness / wipe / combat from fresh self-reports (within 30s).
        std::uint32_t const expectedMembers =
            !in.memberSlotGuids.empty() ? static_cast<std::uint32_t>(in.memberSlotGuids.size()) : in.totalMemberSlots;
        std::uint32_t onlineInDungeonCount = 0;
        std::uint32_t aliveInDungeonCount = 0;
        std::uint32_t deadMemberCount = 0;
        bool anyMemberInCombat = in.groupInCombat || in.botInCombat;
        for (auto const& [guid, rep] : rec.memberReports)
        {
            if (rep.updatedAt > 0 && nowSec > rep.updatedAt + 30)
                continue;
            if (rep.inCombat)
                anyMemberInCombat = true;
            if (!rep.alive)
                ++deadMemberCount;
            if (rep.inTargetDungeon)
            {
                ++onlineInDungeonCount;
                if (rep.alive)
                    ++aliveInDungeonCount;
            }
        }

        // P0-3: Per-member leader tracking prevents mixed in/out-of-dungeon flapping when native leader != tank!
        std::uint32_t const effectiveLeader =
            (in.botInTargetDungeon && in.electedTankLeadGuid != 0) ? in.electedTankLeadGuid : in.nativeLeaderGuid;
        if (effectiveLeader != 0)
        {
            auto lit = rec.lastLeaderByMember.find(in.botGuid);
            if (lit != rec.lastLeaderByMember.end() && lit->second != effectiveLeader)
                dec.leaderChanged = true;
            rec.lastLeaderByMember[in.botGuid] = effectiveLeader;

            // Count run-level failovers ONLY when in-dungeon authoritative leader changes!
            if (in.botInTargetDungeon)
            {
                if (rec.lastAuthoritativeDungeonLeader != 0 && rec.lastAuthoritativeDungeonLeader != effectiveLeader)
                    ++rec.leaderFailoverCount;
                rec.lastAuthoritativeDungeonLeader = effectiveLeader;
            }
        }

        dec.opportunityId = in.opportunityId;
        dec.effectiveLeaderGuid = effectiveLeader;
        dec.isEffectiveLeader = (effectiveLeader != 0 && effectiveLeader == in.botGuid);
        dec.wantFollowStrategy = !dec.isEffectiveLeader && (effectiveLeader != 0);
        dec.wantLootStrategy = true;
        dec.stripSoloMovement = true;

        bool const fullPartyInDungeon = (expectedMembers >= EXPECTED_COOP_PARTY_SIZE &&
                                         onlineInDungeonCount >= expectedMembers);
        bool const allAliveInDungeon = fullPartyInDungeon && (aliveInDungeonCount >= expectedMembers) &&
                                       (deadMemberCount == 0);
        bool const allDeadWipe = (expectedMembers >= EXPECTED_COOP_PARTY_SIZE &&
                                  deadMemberCount >= expectedMembers);
        rec.lastAllAliveInDungeon = allAliveInDungeon;

        // P1-3: Bound how long continuous combat without a kill can refresh lastProgressAt (prevents stuck-combat wedge!)
        if (anyMemberInCombat)
        {
            if (rec.combatStartedAt == 0)
                rec.combatStartedAt = nowSec;
            if (nowSec < rec.combatStartedAt + std::max<std::uint32_t>(30, cfg.combatStallCapSec))
                rec.lastProgressAt = nowSec;
        }
        else
        {
            rec.combatStartedAt = 0;
        }

        // 1. State transitions based on current phase
        if (rec.phase == RunPhase::WaitingForGroupEntry)
        {
            if (fullPartyInDungeon)
            {
                rec.phase = RunPhase::Traversing;
                rec.enteredDungeonAt = nowSec;
                rec.lastProgressAt = nowSec;
            }
            else if (rec.entryClockStartedAt > 0 &&
                     nowSec >= rec.entryClockStartedAt + std::max<std::uint32_t>(30, cfg.entryTimeoutSec))
            {
                rec.phase = RunPhase::AbortedExitPending;
                rec.abortReason = "entry_timeout";
                rec.terminalEnteredAt = nowSec;
            }
        }
        else if (rec.phase == RunPhase::Traversing)
        {
            if (allDeadWipe && !rec.inActiveWipeEpisode)
            {
                rec.inActiveWipeEpisode = true;
                ++rec.wipeCount;
                rec.wipeStartedAt = nowSec;
                if (rec.wipeCount >= std::max<std::uint32_t>(1, cfg.maxWipes))
                {
                    rec.phase = RunPhase::AbortedExitPending;
                    rec.abortReason = "wipe_limit_exceeded";
                    rec.terminalEnteredAt = nowSec;
                }
                else
                {
                    rec.phase = RunPhase::WipeRecovery;
                }
            }
            else if (nowSec >= rec.lastProgressAt + std::max<std::uint32_t>(60, cfg.stallTimeoutSec))
            {
                rec.phase = RunPhase::AbortedExitPending;
                rec.abortReason = "run_stalled";
                rec.terminalEnteredAt = nowSec;
            }
        }
        else if (rec.phase == RunPhase::WipeRecovery)
        {
            if (allAliveInDungeon)
            {
                rec.inActiveWipeEpisode = false;
                rec.wipeStartedAt = 0;
                rec.phase = RunPhase::Traversing;
                rec.lastProgressAt = nowSec;
                // Re-anchor route to the entrance (#256): after a wipe, walk back through cleared boss
                // waypoints sequentially instead of trying one unpathable entrance-to-deep-boss jump.
                if (rec.waypointIndex > 0)
                {
                    rec.waypointIndex = 0;
                    rec.walkbackActive = true;
                }
            }
            else if (rec.wipeStartedAt > 0 &&
                     nowSec >= rec.wipeStartedAt + std::max<std::uint32_t>(30, cfg.wipeRecoveryTimeoutSec))
            {
                rec.phase = RunPhase::AbortedExitPending;
                rec.abortReason = "wipe_recovery_timeout";
                rec.terminalEnteredAt = nowSec;
            }
        }
        else if (rec.phase == RunPhase::CompletedLootGrace)
        {
            // P1-B: On native LFG groups, wait for core LFG_STATE_FINISHED_DUNGEON before leaving so members NEVER
            // trigger LFG_SPELL_DUNGEON_DESERTER on a successful boss clear (bounded by hardGraceCap!).
            bool const graceDone = (nowSec >= rec.completedAt + cfg.postBossLootGraceSec);
            bool const lfgSafe = (!in.isLfgGroup || rec.lfgDungeonFinished);
            bool const hardGraceCap = (nowSec >= rec.completedAt + cfg.postBossLootGraceSec +
                                                 std::max<std::uint32_t>(30, cfg.exitHardCapSec));
            if ((graceDone && lfgSafe && !anyMemberInCombat) || hardGraceCap)
            {
                rec.phase = RunPhase::CompletedExitPending;
                rec.terminalEnteredAt = nowSec;
            }
        }

        dec.phase = rec.phase;

        // 2. Exit decisions (Completed or Bounded Abort — safe boundary out of combat, with bounded hard cap P1-3!)
        if (rec.phase == RunPhase::CompletedExitPending || rec.phase == RunPhase::AbortedExitPending)
        {
            bool const isComp = (rec.phase == RunPhase::CompletedExitPending);
            dec.outcomeState = isComp ? "completed" : "aborted";
            dec.outcomeReason = isComp ? FormatCompletionOutcomeReason(rec) : rec.abortReason;
            dec.allowNewPulls = false;

            if (rec.terminalEnteredAt == 0)
                rec.terminalEnteredAt = nowSec;
            bool const exitHardCapped = (nowSec >= rec.terminalEnteredAt + std::max<std::uint32_t>(30, cfg.exitHardCapSec));

            // Respect safe boundary out of combat for BOTH Completed & Aborted exits until hard cap expires!
            bool const unsafeNow = isComp ? (anyMemberInCombat || in.botDead) : anyMemberInCombat;
            if (unsafeNow && !exitHardCapped)
            {
                dec.action = MemberAction::ContinueRun;
                return dec;
            }

            // Pace LeaveOrDisbandGroup retries so we don't spam CMSG_GROUP_DISBAND every tick
            auto eit = rec.exitInitiatedAtByMember.find(in.botGuid);
            if (eit != rec.exitInitiatedAtByMember.end() &&
                nowSec < eit->second + std::max<std::uint32_t>(1, cfg.exitRetrySec))
            {
                dec.action = MemberAction::ContinueRun;
                return dec;
            }
            rec.exitInitiatedAtByMember[in.botGuid] = nowSec ? nowSec : 1;
            dec.action = isComp ? MemberAction::ExitCompleted : MemberAction::ExitAborted;
            return dec;
        }

        // Pulls are allowed ONLY during Traversing when all 5 members are alive & in dungeon!
        dec.allowNewPulls = (rec.phase == RunPhase::Traversing && allAliveInDungeon);
        // Issue #284: During WipeRecovery, hold every revived in-dungeon member at the entrance until all 5 are
        // back alive (unless combat starts, which releases stay immediately so the party can defend itself).
        if (rec.phase == RunPhase::WipeRecovery && in.botInTargetDungeon && !in.botDead && !anyMemberInCombat)
        {
            dec.wantStayRegroup = true;
            dec.wantFollowStrategy = false;
        }
        dec.action = MemberAction::ContinueRun;
        return dec;
    }

    // P2: Uses BOTH phase == Traversing AND lastAllAliveInDungeon so pulls halt immediately on any member death!
    bool IsGroupReadyForPull(std::uint32_t groupId) const
    {
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return false;
        auto rit = _runs.find(git->second);
        if (rit == _runs.end())
            return false;
        return rit->second.phase == RunPhase::Traversing && rit->second.lastAllAliveInDungeon;
    }

    // Issue #284: When the lead tank revives at the entrance after a non-wipe death while waypointIndex is deep
    // in the instance (e.g. 438 yd from Deadmines entrance to Greenskin/VanCleef, causing Detour pathType=10),
    // re-anchor to the nearest earlier waypoint so the tank steps back through pathable intermediate waypoints.
    static constexpr float WAYPOINT_REANCHOR_DIST = 220.0f;
    static constexpr float WAYPOINT_REANCHOR_GAIN = 40.0f;

    static std::size_t FindReanchorWaypoint(DungeonRouteSpec const& spec, std::size_t idx, float curX, float curY,
                                            float curZ)
    {
        if (idx == 0 || idx >= spec.waypoints.size())
            return idx;
        auto distTo = [&](std::size_t i) -> float {
            DungeonWaypoint const& w = spec.waypoints[i];
            float const dx = w.x - curX;
            float const dy = w.y - curY;
            float const dz = w.z - curZ;
            return std::sqrt(dx * dx + dy * dy + dz * dz);
        };
        float const curDist = distTo(idx);
        if (curDist <= WAYPOINT_REANCHOR_DIST)
            return idx;
        std::size_t bestIdx = idx;
        float bestDist = curDist;
        for (std::size_t j = 0; j < idx; ++j)
        {
            float const d = distTo(j);
            // Never re-anchor to a waypoint we are already standing on (prevents arrived -> ++idx -> re-anchor ping-pong).
            if (d <= WAYPOINT_ARRIVAL_DIST)
                continue;
            if (d < bestDist)
            {
                bestDist = d;
                bestIdx = j;
            }
        }
        return (bestIdx < idx && bestDist + WAYPOINT_REANCHOR_GAIN < curDist) ? bestIdx : idx;
    }

    // P2: Strictly READ-ONLY peek for Trigger::IsActive / Action::isUseful (zero state mutation!).
    bool PeekProgressionWaypoint(std::uint32_t groupId, std::uint32_t mapId, float curX, float curY, float curZ,
                                 float& outX, float& outY, float& outZ) const
    {
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return false;
        auto rit = _runs.find(git->second);
        if (rit == _runs.end())
            return false;
        RunProgressRecord const& rec = rit->second;
        if (rec.phase != RunPhase::Traversing || rec.targetMapId != mapId)
            return false;
        DungeonRouteSpec const* spec = LookupDungeonRoute(mapId, rec.lfgDungeonId);
        if (!spec || spec->waypoints.empty())
            return false;

        std::size_t idx = rec.waypointIndex;
        bool walkback = rec.walkbackActive;
        bool reanchored = false;
        std::size_t const maxSteps = spec->waypoints.size() * 2 + 1;
        for (std::size_t step = 0; step < maxSteps && idx < spec->waypoints.size(); ++step)
        {
            DungeonWaypoint const& wp = spec->waypoints[idx];
            bool const killedBoss = (wp.bossEntry != 0 && rec.killedBossEntries.count(wp.bossEntry) > 0);
            if (killedBoss && !walkback)
            {
                ++idx;
                continue;
            }
            if (!killedBoss && wp.bossEntry != 0)
                walkback = false;
            float const dx = wp.x - curX;
            float const dy = wp.y - curY;
            float const dz = wp.z - curZ;
            if (std::sqrt(dx * dx + dy * dy + dz * dz) <= WAYPOINT_ARRIVAL_DIST)
            {
                ++idx;
                continue;
            }
            if (!reanchored)
            {
                std::size_t const reanchor = FindReanchorWaypoint(*spec, idx, curX, curY, curZ);
                if (reanchor < idx)
                {
                    idx = reanchor;
                    walkback = true;
                    reanchored = true;
                    continue;
                }
            }
            outX = wp.x;
            outY = wp.y;
            outZ = wp.z;
            return true;
        }
        return false;
    }

    // Mutating advancement called ONLY from CompanionLeadPullAction::Execute!
    bool NextProgressionWaypoint(std::uint32_t groupId, std::uint32_t mapId, float curX, float curY, float curZ,
                                 std::uint32_t nowSec, float& outX, float& outY, float& outZ,
                                 bool* outReanchored = nullptr)
    {
        if (outReanchored)
            *outReanchored = false;
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return false;
        auto rit = _runs.find(git->second);
        if (rit == _runs.end())
            return false;
        RunProgressRecord& rec = rit->second;
        if (rec.phase != RunPhase::Traversing || rec.targetMapId != mapId)
            return false;

        DungeonRouteSpec const* spec = LookupDungeonRoute(mapId, rec.lfgDungeonId);
        if (!spec || spec->waypoints.empty())
            return false;

        bool reanchored = false;
        std::size_t const maxSteps = spec->waypoints.size() * 2 + 1;
        for (std::size_t step = 0; step < maxSteps && rec.waypointIndex < spec->waypoints.size(); ++step)
        {
            DungeonWaypoint const& wp = spec->waypoints[rec.waypointIndex];
            bool const killedBoss = (wp.bossEntry != 0 && rec.killedBossEntries.count(wp.bossEntry) > 0);
            if (killedBoss && !rec.walkbackActive)
            {
                ++rec.waypointIndex;
                rec.lastProgressAt = nowSec;
                continue;
            }
            if (!killedBoss && wp.bossEntry != 0)
                rec.walkbackActive = false;
            float const dx = wp.x - curX;
            float const dy = wp.y - curY;
            float const dz = wp.z - curZ;
            if (std::sqrt(dx * dx + dy * dy + dz * dz) <= WAYPOINT_ARRIVAL_DIST)
            {
                ++rec.waypointIndex;
                rec.lastProgressAt = nowSec;
                continue;
            }
            // If we bypassed an earlier corridor waypoint and are already at a later waypoint, advance past it
            // so the tank never backtracks off a dock/corridor to touch a skipped intermediate point.
            if (!rec.walkbackActive)
            {
                bool jumpedAhead = false;
                for (std::size_t j = rec.waypointIndex + 1; j < spec->waypoints.size(); ++j)
                {
                    DungeonWaypoint const& later = spec->waypoints[j];
                    float const ldx = later.x - curX;
                    float const ldy = later.y - curY;
                    float const ldz = later.z - curZ;
                    if (std::sqrt(ldx * ldx + ldy * ldy + ldz * ldz) <= WAYPOINT_ARRIVAL_DIST)
                    {
                        rec.waypointIndex = j + 1;
                        rec.lastProgressAt = nowSec;
                        jumpedAhead = true;
                        break;
                    }
                }
                if (jumpedAhead)
                    continue;
            }
            if (!reanchored)
            {
                std::size_t const reanchor = FindReanchorWaypoint(*spec, rec.waypointIndex, curX, curY, curZ);
                if (reanchor < rec.waypointIndex)
                {
                    rec.waypointIndex = reanchor;
                    rec.walkbackActive = true;
                    reanchored = true;
                    if (outReanchored)
                        *outReanchored = true;
                    continue;
                }
            }
            outX = wp.x;
            outY = wp.y;
            outZ = wp.z;
            return true;
        }
        return false;
    }

    // Marks the run's DB terminal outcome write as queued (once per opportunity).
    bool ClaimTerminalDbWrite(std::uint64_t opportunityId, std::string& outState, std::string& outReason)
    {
        auto it = _runs.find(opportunityId);
        if (it == _runs.end() || it->second.completionDbQueued)
            return false;
        if (it->second.phase == RunPhase::CompletedExitPending)
        {
            it->second.completionDbQueued = true;
            outState = "completed";
            outReason = FormatCompletionOutcomeReason(it->second);
            return true;
        }
        if (it->second.phase == RunPhase::AbortedExitPending)
        {
            it->second.completionDbQueued = true;
            outState = "aborted";
            outReason = it->second.abortReason.empty() ? "coop_run_aborted" : it->second.abortReason;
            return true;
        }
        return false;
    }

    // P0-4: Force-claims any unclaimed CompletedLootGrace / CompletedExitPending / AbortedExitPending outcome
    // right before RemoveGroup on native group disband so a disband during loot grace NEVER leaves DB stuck in 'active'!
    bool ForceClaimTerminalOnDisband(std::uint32_t groupId, std::uint64_t& outOppId, std::string& outState,
                                     std::string& outReason)
    {
        outOppId = 0;
        outState.clear();
        outReason.clear();
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return false;
        auto rit = _runs.find(git->second);
        if (rit == _runs.end())
            return false;
        auto& rec = rit->second;
        if (rec.phase == RunPhase::CompletedLootGrace)
            rec.phase = RunPhase::CompletedExitPending;
        if (rec.completionDbQueued)
            return false;
        if (rec.phase == RunPhase::CompletedExitPending)
        {
            rec.completionDbQueued = true;
            outOppId = rec.opportunityId;
            outState = "completed";
            outReason = FormatCompletionOutcomeReason(rec);
            return true;
        }
        if (rec.phase == RunPhase::AbortedExitPending)
        {
            rec.completionDbQueued = true;
            outOppId = rec.opportunityId;
            outState = "aborted";
            outReason = rec.abortReason.empty() ? "coop_run_aborted" : rec.abortReason;
            return true;
        }
        return false;
    }

    bool IsCompletedGroup(std::uint32_t groupId, std::uint64_t* outOppId = nullptr) const
    {
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return false;
        auto rit = _runs.find(git->second);
        if (rit == _runs.end())
            return false;
        if (rit->second.phase == RunPhase::CompletedLootGrace ||
            rit->second.phase == RunPhase::CompletedExitPending)
        {
            if (outOppId)
                *outOppId = rit->second.opportunityId;
            return true;
        }
        return false;
    }

    std::vector<std::uint32_t> ActiveGroupIds() const
    {
        std::vector<std::uint32_t> out;
        out.reserve(_runs.size());
        for (auto const& [_, rec] : _runs)
        {
            if (rec.groupId != 0 && !rec.lfgDungeonFinished && rec.phase != RunPhase::CompletedExitPending &&
                rec.phase != RunPhase::AbortedExitPending)
                out.push_back(rec.groupId);
        }
        return out;
    }

    // P2: Sweep runs whose native group no longer exists (prevents unbounded growth if a disband hook was missed!)
    std::size_t SweepOrphanedGroups(std::unordered_set<std::uint32_t> const& liveGroupIds)
    {
        std::size_t removed = 0;
        for (auto it = _runs.begin(); it != _runs.end();)
        {
            if (it->second.groupId == 0 || liveGroupIds.count(it->second.groupId) == 0)
            {
                _oppByGroup.erase(it->second.groupId);
                it = _runs.erase(it);
                ++removed;
            }
            else
            {
                ++it;
            }
        }
        return removed;
    }

    // #324 D9: Fast named abort for an active coop run (e.g. coop_tank_stuck_water).
    bool RequestAbort(std::uint32_t groupId, std::string const& reason, std::uint32_t nowSec)
    {
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return false;
        auto it = _runs.find(git->second);
        if (it == _runs.end())
            return false;
        RunProgressRecord& rec = it->second;
        if (rec.phase == RunPhase::CompletedLootGrace || rec.phase == RunPhase::CompletedExitPending ||
            rec.phase == RunPhase::AbortedExitPending)
            return false;
        rec.phase = RunPhase::AbortedExitPending;
        rec.abortReason = reason.empty() ? "coop_run_aborted" : reason;
        rec.terminalEnteredAt = nowSec;
        return true;
    }

    RunProgressRecord const* GetRun(std::uint64_t opportunityId) const
    {
        auto it = _runs.find(opportunityId);
        return (it != _runs.end()) ? &it->second : nullptr;
    }

    std::uint32_t GetGroupLfgDungeonId(std::uint32_t groupId) const
    {
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return 0;
        auto it = _runs.find(git->second);
        return (it != _runs.end()) ? it->second.lfgDungeonId : 0;
    }

    bool HasKilledBoss(std::uint32_t groupId, std::uint32_t bossEntry) const
    {
        if (groupId == 0 || bossEntry == 0)
            return false;
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return false;
        auto it = _runs.find(git->second);
        if (it == _runs.end())
            return false;
        return it->second.killedBossEntries.count(bossEntry) > 0;
    }

    void RemoveGroup(std::uint32_t groupId)
    {
        auto git = _oppByGroup.find(groupId);
        if (git == _oppByGroup.end())
            return;
        _runs.erase(git->second);
        _oppByGroup.erase(git);
    }

    void Clear()
    {
        _runs.clear();
        _oppByGroup.clear();
    }

private:
    std::unordered_map<std::uint64_t, RunProgressRecord> _runs;
    std::unordered_map<std::uint32_t, std::uint64_t> _oppByGroup;
};

// #367: Shadowfang Keep (map 33) courtyard door progression (bot-only coop runs; owner groups untouched).
// After Rethilgore (3914) dies, the leader walks to the freed prisoner (Sorcerer Ashcrombe 3850 Alliance,
// Deathstalker Adamant 3849 Horde), uses the normal gossip option 0, and waits for the NPC to walk over
// and open Courtyard Door (18895). If the door does not open within 180 s, abort cleanly with
// "sfk_courtyard_door_timeout".
inline constexpr std::uint32_t SFK_MAP_ID = 33;
inline constexpr std::uint32_t SFK_BOSS_RETHILGORE = 3914;
inline constexpr std::uint32_t SFK_PRISONER_ADAMANT = 3849;
inline constexpr std::uint32_t SFK_PRISONER_ASHCROMBE = 3850;
inline constexpr std::uint32_t SFK_COURTYARD_DOOR = 18895;
inline constexpr std::uint32_t SFK_COURTYARD_DOOR_TIMEOUT_SEC = 180;
inline constexpr float SFK_PRISONER_INTERACT_RANGE = 5.0f;

enum class SfkDoorAction : std::uint8_t
{
    None = 0,
    MoveToPrisoner = 1,
    TalkToPrisoner = 2,
    WaitForDoor = 3,
    TimeoutAbort = 4,
};

struct SfkCourtyardDoorState
{
    std::uint32_t waitStartedAt = 0;
    std::uint32_t gossipSentAt = 0;
    bool gossipSent = false;
    bool timeoutLogged = false;
    // Latched once the door was seen open in this instance. The last bosses are more than 120 yd from the door, so it
    // can no longer be found from there; without the latch the 180 s wait would start again and abort a good run.
    bool opened = false;

    void Reset()
    {
        waitStartedAt = 0;
        gossipSentAt = 0;
        gossipSent = false;
        timeoutLogged = false;
    }
};

struct SfkCourtyardDoorInput
{
    bool isOwnerGrouped = false;
    bool isAuthorizedCoop = false;
    std::uint32_t mapId = 0;
    bool rethilgoreKilled = false;
    bool doorOpen = false;
    bool prisonerFound = false;
    float distToPrisoner = 999.0f;
    std::uint32_t nowSec = 0;
    bool doorFound = true;   // false: the door object is out of range, so its state is unknown
};

inline SfkDoorAction EvaluateSfkCourtyardDoor(SfkCourtyardDoorInput const& in, SfkCourtyardDoorState& st)
{
    if (in.isOwnerGrouped || !in.isAuthorizedCoop || in.mapId != SFK_MAP_ID || !in.rethilgoreKilled)
        return SfkDoorAction::None;
    if (st.opened)
        return SfkDoorAction::None;
    if (in.doorOpen)
    {
        st.Reset();
        st.opened = true;
        return SfkDoorAction::None;
    }
    if (!in.doorFound)
        return SfkDoorAction::None;
    if (st.waitStartedAt == 0)
        st.waitStartedAt = in.nowSec;
    if (in.nowSec >= st.waitStartedAt && (in.nowSec - st.waitStartedAt) >= SFK_COURTYARD_DOOR_TIMEOUT_SEC)
        return SfkDoorAction::TimeoutAbort;
    if (!st.gossipSent)
    {
        if (!in.prisonerFound)
            return SfkDoorAction::WaitForDoor;
        if (in.distToPrisoner > SFK_PRISONER_INTERACT_RANGE)
            return SfkDoorAction::MoveToPrisoner;
        return SfkDoorAction::TalkToPrisoner;
    }
    return SfkDoorAction::WaitForDoor;
}

// #367: Scarlet Monastery Library -> Armory/Cathedral key progression (bot-only coop runs; owner groups untouched).
// 1. Only a bot without The Scarlet Key (7146) in an authorized bot-only SM Library run after Arcanist Doan (6487)
//    is killed may loot Doan's Strongbox (103821).
// 2. A locked dungeon door (e.g. Herod's Door 101854 / Chapel Door 104591, Lock.dbc 299 -> key item 7146) opens
//    ONLY in an authorized bot-only coop run when THAT bot owns the exact LOCK_KEY_ITEM required by the lock.
inline constexpr std::uint32_t SM_MAP_ID = 189;
inline constexpr std::uint32_t SM_BOSS_ARCANIST_DOAN = 6487;
inline constexpr std::uint32_t SM_GO_DOANS_STRONGBOX = 103821;
inline constexpr std::uint32_t ITEM_THE_SCARLET_KEY = 7146;
inline constexpr std::uint32_t SM_LOCK_SCARLET_KEY = 299;
inline constexpr float DOANS_STRONGBOX_INTERACT_RANGE = 25.0f;

struct DoansStrongboxInput
{
    bool isOwnerGrouped = false;
    bool isAuthorizedCoop = false;
    std::uint32_t mapId = 0;
    bool doanKilled = false;
    bool botHasScarletKey = false;
    bool strongboxSpawned = false;
    bool strongboxReady = false;
    float distToStrongbox = 999.0f;
};

inline bool ShouldLootDoansStrongbox(DoansStrongboxInput const& in)
{
    if (in.isOwnerGrouped || !in.isAuthorizedCoop)
        return false;
    if (in.mapId != SM_MAP_ID || !in.doanKilled)
        return false;
    if (in.botHasScarletKey)
        return false;
    if (!in.strongboxSpawned || !in.strongboxReady)
        return false;
    return in.distToStrongbox <= DOANS_STRONGBOX_INTERACT_RANGE;
}

struct LockedDoorKeyInput
{
    bool isOwnerGrouped = false;
    bool isAuthorizedCoop = false;
    bool isDoor = false;
    bool isSpawned = false;
    bool isClosed = false;
    bool withinRange = false;
    bool hasBlockingFlags = false;  // GO_FLAG_NOT_SELECTABLE | GO_FLAG_IN_USE | GO_FLAG_INTERACT_COND
    std::uint32_t requiredKeyItemId = 0;
    bool botHasExactKeyItem = false;
};

inline bool CanOpenLockedDoorWithKey(LockedDoorKeyInput const& in)
{
    if (in.isOwnerGrouped || !in.isAuthorizedCoop)
        return false;
    if (!in.isDoor || !in.isSpawned || !in.isClosed || !in.withinRange || in.hasBlockingFlags)
        return false;
    if (in.requiredKeyItemId == 0 || !in.botHasExactKeyItem)
        return false;
    return true;
}

}  // namespace CompanionCoopLifecycle

#endif
