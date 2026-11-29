"""Regression & native C++17 tests for Issue #81: quest path danger & cross-map objective safety."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src"

HARNESS = r"""
#include <cstdio>
#include <unordered_map>
#include "CompanionDangerLogic.h"

#define CHECK(e) if (!(e)) { std::printf("FAIL line %d: %s\n", __LINE__, #e); return 1; }

using namespace CompanionDanger;

int main()
{
    // Zone table:
    //   12   = Elwynn Forest (lv 1..10)
    //   1519 = Stormwind City (sanctuary: no hostile mobs)
    //   46   = Burning Steppes (lv 50..58) - lethal high-level strip!
    //   40   = Westfall (lv 10..20)
    //   148  = Darkshore (lv 11..20)
    //   141  = Teldrassil (lv 1..11)
    std::unordered_map<std::uint32_t, ZoneLevelInfo> bounds = {
        {12, {true, 1, 10}},
        {1519, {false, 0, 0}},
        {46, {true, 50, 58}},
        {40, {true, 10, 20}},
        {148, {true, 11, 20}},
        {141, {true, 1, 11}},
    };
    auto lookupBounds = [&](std::uint32_t z) -> ZoneLevelInfo {
        auto it = bounds.find(z);
        return it == bounds.end() ? ZoneLevelInfo{} : it->second;
    };

    // 1. Unified threshold & unknown-zone fail-closed semantics
    CHECK(!IsZoneTooDangerous(12, 1519, lookupBounds(1519), 4, true));  // Stormwind sanctuary is safe
    CHECK(!IsZoneTooDangerous(12, 12, lookupBounds(12), 4, true));      // Elwynn safe at lv12
    CHECK(IsZoneTooDangerous(12, 46, lookupBounds(46), 4, true));       // Burning Steppes dangerous at lv12
    CHECK(IsZoneTooDangerous(12, 0, ZoneLevelInfo{}, 4, true));         // Unknown zone 0 FAILS CLOSED!
    CHECK(!IsZoneTooDangerous(12, 0, ZoneLevelInfo{}, 4, false));       // Optional permissive mode
    CHECK(EffectiveDangerGap(0) == 1);                                  // Never < 1
    // Configured gap = 6: lv10 + 6 = 16 -> zone lo=15 safe, lo=16 dangerous
    CHECK(!IsZoneTooDangerous(10, 99, ZoneLevelInfo{true, 15, 20}, 6, true));
    CHECK(IsZoneTooDangerous(10, 99, ZoneLevelInfo{true, 16, 20}, 6, true));

    // 2. Safe hub behind a narrow high-level strip on a long 6000-yd walk!
    // Map 0 along x in [0..6000]: [0..2800] = Elwynn (12), [2800..3200] = Burning Steppes (46), [3200..6000] = Westfall (40)
    auto lookupMap0Strip = [](std::uint32_t mapId, float x, float /*y*/) -> std::uint32_t {
        if (mapId != 0)
            return 0;
        if (x < 2800.0f)
            return 12;
        if (x <= 3200.0f)
            return 46;
        return 40;
    };
    // Adaptive sample count over 6000 yd MUST be > 6 (40 samples at 150 yd step) so a 400-yd strip is NEVER skipped!
    CHECK(ComputeSegmentSampleCount(0.0f, 0.0f, 6000.0f, 0.0f) >= 40);
    std::vector<WalkSegment> walkThroughStrip = {{0, 0.0f, 0.0f, 6000.0f, 0.0f, true}};
    CHECK(IsPlannedRouteTooDangerous(walkThroughStrip, 40, 12, 4, lookupMap0Strip, lookupBounds, true, 12));

    // Flying over the high-level strip: only the ground segments [0..200] and [5800..6000] are walked -> SAFE!
    std::vector<WalkSegment> flightOverStrip = {
        {0, 0.0f, 0.0f, 200.0f, 0.0f, true},
        {0, 5800.0f, 0.0f, 6000.0f, 0.0f, false},
    };
    CHECK(!IsPlannedRouteTooDangerous(flightOverStrip, 40, 12, 4, lookupMap0Strip, lookupBounds, true, 12));

    // P1-1: Post-boat / post-flight arrival landing INSIDE a dangerous dock/FM (t=0 of fromBot=false segment) -> REJECTED!
    std::vector<WalkSegment> boatLandsInDanger = {
        {0, 0.0f, 0.0f, 200.0f, 0.0f, true},
        {0, 3000.0f, 0.0f, 3500.0f, 0.0f, false},  // lands in Burning Steppes (3000) -> walks to Westfall (3500)
    };
    CHECK(IsPlannedRouteTooDangerous(boatLandsInDanger, 40, 12, 4, lookupMap0Strip, lookupBounds, true, 12));

    // P1-3: Bot already standing INSIDE Burning Steppes (46) leaving toward safe Elwynn (12) -> ALLOWED!
    auto lookupLeaveDanger = [](std::uint32_t /*m*/, float x, float /*y*/) -> std::uint32_t {
        return (x < 400.0f) ? 46u : 12u;
    };
    std::vector<WalkSegment> escapeDanger = {{0, 0.0f, 0.0f, 1000.0f, 0.0f, true}};
    CHECK(!IsPlannedRouteTooDangerous(escapeDanger, 12, 12, 4, lookupLeaveDanger, lookupBounds, true, 46));
    // ...but staying inside Burning Steppes (destZone=46) is still REJECTED!
    CHECK(IsPlannedRouteTooDangerous(escapeDanger, 46, 12, 4, lookupLeaveDanger, lookupBounds, true, 46));

    // 3. Cross-map objective with a sort-type quest (questZoneOrSort < 0, e.g. -81 Epic or -261 Seasonal)
    // Resolved strictly from CachedZoneAt(poiMap, x, y); never coerced to safe 0!
    CHECK(ResolveObjectiveZone(46, -81) == 46);  // Coordinate resolves to Burning Steppes -> rejected!
    CHECK(IsZoneTooDangerous(20, ResolveObjectiveZone(46, -81), lookupBounds(46), 4, true));
    CHECK(ResolveObjectiveZone(141, -81) == 141); // Coordinate resolves to Teldrassil -> safe at lv10!
    CHECK(!IsZoneTooDangerous(10, ResolveObjectiveZone(141, -81), lookupBounds(141), 4, true));
    CHECK(ResolveObjectiveZone(0, -81) == 0);    // Both unknown -> returns 0 -> fails closed!
    CHECK(IsZoneTooDangerous(20, ResolveObjectiveZone(0, -81), ZoneLevelInfo{}, 4, true));
    // Positive quest zone fallback when pointZone == 0
    CHECK(ResolveObjectiveZone(0, 46) == 46);
    CHECK(IsZoneTooDangerous(20, ResolveObjectiveZone(0, 46), lookupBounds(46), 4, true));

    // 4. Unknown zone along a walk segment: single tiny clearing allowed, >=2 consecutive unknown samples FAIL CLOSED!
    auto lookupSingleGap = [](std::uint32_t /*m*/, float x, float /*y*/) -> std::uint32_t {
        return (x > 450.0f && x < 550.0f) ? 0u : 12u;
    };
    std::vector<WalkSegment> walkSingleGap = {{0, 0.0f, 0.0f, 1000.0f, 0.0f, true}};
    CHECK(!IsPlannedRouteTooDangerous(walkSingleGap, 12, 12, 4, lookupSingleGap, lookupBounds, true, 12));

    auto lookupWithUnknownCorridor = [](std::uint32_t /*m*/, float x, float /*y*/) -> std::uint32_t {
        return (x > 300.0f && x < 750.0f) ? 0u : 12u;
    };
    std::vector<WalkSegment> walkAcrossUnknown = {{0, 0.0f, 0.0f, 1000.0f, 0.0f, true}};
    CHECK(IsPlannedRouteTooDangerous(walkAcrossUnknown, 12, 12, 4, lookupWithUnknownCorridor, lookupBounds, true, 12));

    // P3-1: Non-finite coordinates fail closed!
    float const nanVal = std::nanf("");
    CHECK(IsWalkSegmentTooDangerous(WalkSegment{0, 0.0f, 0.0f, nanVal, 0.0f, true}, 12, 4, lookupMap0Strip, lookupBounds, true));

    // P1-6: Autonomous owner allowlist excludes GM travel:* and owner/coop moves
    CHECK(IsAutonomousTransportOwner("quest:123"));
    CHECK(IsAutonomousTransportOwner("duty:bank"));
    CHECK(IsAutonomousTransportOwner("craft:session"));
    CHECK(IsAutonomousTransportOwner("fish"));
    CHECK(!IsAutonomousTransportOwner("travel:point"));
    CHECK(!IsAutonomousTransportOwner("coop:rdf"));
    CHECK(!IsAutonomousTransportOwner("follow"));

    return 0;
}
"""


class Issue81QuestPathDangerTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_danger_logic_suite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t81.cpp", Path(tmp) / "t81"
            src.write_text(HARNESS, encoding="utf-8")
            comp = subprocess.run(
                ["g++", "-std=c++17", "-DNDEBUG", "-Wall", "-Wextra", "-Werror", f"-I{SRC / 'Bot'}", str(src), "-o", str(exe)],
                capture_output=True, text=True,
            )
            self.assertEqual(comp.returncode, 0, comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout)

    def test_quest_transport_and_strategy_wiring(self) -> None:
        quest = (SRC / "Bot/CompanionQuest.cpp").read_text(encoding="utf-8")
        mgr = (SRC / "Bot/CompanionBotMgr.cpp").read_text(encoding="utf-8")
        transport = (SRC / "Bot/CompanionTransport.cpp").read_text(encoding="utf-8")
        strat = (SRC / "Ai/World/Rpg/Strategy/CompanionQuestStrategy.cpp").read_text(encoding="utf-8")

        # Unified threshold: ZoneSafe uses CompanionBotMgr::IsZoneTooDangerous, no hard-coded `lo <= level + 3`
        self.assertNotIn("return lo <= level + 3;", quest)
        self.assertIn("sCompanionBotMgr.IsZoneTooDangerous(bot, zone, /*failClosedOnUnknown=*/true)", quest)
        self.assertIn("CompanionDanger::IsWalkSegmentTooDangerous(", mgr)
        # All option categories (Work, TurnIn, Hub, Mount) checked via RouteSafe before scoring
        self.assertGreaterEqual(quest.count("RouteSafe(bot,"), 6)
        # Cross-map work resolves objective point via CachedZoneAt + ResolveObjectiveZone
        self.assertIn("CompanionDanger::ResolveObjectiveZone(", quest)
        self.assertIn("sCompanionBotMgr.CachedZoneAt(poiMap, at.first, at.second)", quest)
        # Re-check after each transport leg, after flight landing, on SetTripPoint, and on arrival
        self.assertIn("reason=danger-after-leg", transport)
        self.assertIn("fail:danger-after-flight", strat)
        self.assertIn("fail:danger-zone", strat)
        self.assertIn("fail:danger-arrival", strat)


if __name__ == "__main__":
    unittest.main()
