"""Regression & native C++17 tests for Issue #79: trip ride-through bounds, hub protection, hitter tracking & one-shot."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src"

HARNESS = r"""
#include <cstdio>
#include <cstring>
#include "CompanionTripAvoidLogic.h"

#define CHECK(e) if (!(e)) { std::printf("FAIL line %d: %s\n", __LINE__, #e); return 1; }

using namespace CompanionTripAvoid;

int main()
{
    AvoidConfig cfg;
    cfg.minHealthPct = 50.0f;
    cfg.caughtSeconds = 10;
    cfg.hitWindowMs = 3000;
    cfg.maxAttackers = 3;
    cfg.maxLevelAbove = 4;
    cfg.hubStopYards = 60.0f;
    cfg.playerStopYards = 45.0f;
    cfg.stopOnElite = true;

    // 1. Safe ride-through with 2 normal mobs at bot level -> keep riding (nullptr)
    HitterTracker tr;
    tr.Record(101, 1000, true);
    tr.Record(102, 1200, true);
    RideThroughInput in;
    in.mounted = true;
    in.alreadyRiding = true;
    in.healthPct = 85.0f;
    in.botLevel = 20;
    in.nowMs = 5000;
    in.pursuers = {
        {101, 20, RANK_NORMAL, false, false},
        {102, 22, RANK_NORMAL, false, false},
    };
    CHECK(EvaluateRideThrough(cfg, in, tr) == nullptr);

    // 2. 10 pursuers -> stops with "too-many-attackers"
    RideThroughInput ten = in;
    ten.pursuers.clear();
    for (std::uint64_t g = 1; g <= 10; ++g)
        ten.pursuers.push_back({g, 20, RANK_NORMAL, false, false});
    char const* rTen = EvaluateRideThrough(cfg, ten, tr);
    CHECK(rTen != nullptr && std::strcmp(rTen, "too-many-attackers") == 0);

    // 3. One elite pursuer -> stops with "elite"
    RideThroughInput elite = in;
    elite.pursuers = {{201, 20, RANK_ELITE, false, false}};
    char const* rElite = EvaluateRideThrough(cfg, elite, tr);
    CHECK(rElite != nullptr && std::strcmp(rElite, "elite") == 0);

    // 4. High-level pursuer (> botLevel + 4) -> stops with "high-level"
    RideThroughInput hiLvl = in;
    hiLvl.pursuers = {{202, 25, RANK_NORMAL, false, false}};
    char const* rHi = EvaluateRideThrough(cfg, hiLvl, tr);
    CHECK(rHi != nullptr && std::strcmp(rHi, "high-level") == 0);

    // 5. Arrival at hub with 3 pursuers -> stops with "near-hub" (never drag train into town!)
    RideThroughInput hub = in;
    hub.nearHubOrTown = true;
    hub.pursuers = {
        {301, 20, RANK_NORMAL, false, false},
        {302, 20, RANK_NORMAL, false, false},
        {303, 20, RANK_NORMAL, false, false},
    };
    char const* rHub = EvaluateRideThrough(cfg, hub, tr);
    CHECK(rHub != nullptr && std::strcmp(rHub, "near-hub") == 0);

    // 6. Riding near another non-grouped player with pursuers -> stops with "near-player"
    RideThroughInput nearP = in;
    nearP.nearOtherPlayer = true;
    char const* rPlayer = EvaluateRideThrough(cfg, nearP, tr);
    CHECK(rPlayer != nullptr && std::strcmp(rPlayer, "near-player") == 0);

    // 7. Oldest hitter is NEVER evicted even when > 8 (or > MAX_HITTER_ENTRIES) attackers hit the companion!
    HitterTracker flood;
    flood.Record(9000, 1000, true);  // oldest attacker at t=1000ms
    for (std::uint64_t g = 1; g <= MAX_HITTER_ENTRIES + 20; ++g)
        flood.Record(g, static_cast<std::uint32_t>(2000 + g * 10), true);
    CHECK(flood.Find(9000) != nullptr);
    CHECK(flood.Find(9000)->firstMs == 1000);
    // At t=12000ms (11s later), attacker 9000 hits again in melee -> "caught" fires!
    AvoidConfig highCap = cfg;
    highCap.maxAttackers = 200;
    RideThroughInput caughtIn;
    caughtIn.mounted = true;
    caughtIn.alreadyRiding = true;
    caughtIn.healthPct = 80.0f;
    caughtIn.botLevel = 20;
    caughtIn.nowMs = 12000;
    caughtIn.pursuers = {{9000, 20, RANK_NORMAL, false, true}};
    char const* rCaught = EvaluateRideThrough(highCap, caughtIn, flood);
    CHECK(rCaught != nullptr && std::strcmp(rCaught, "caught") == 0);

    // 8. One-shot from full health classified cleanly as "one-shot"
    CHECK(IsOneShotFromFull(100.0f, 500, 500));
    CHECK(IsOneShotFromFull(96.0f, 480, 600));
    CHECK(!IsOneShotFromFull(80.0f, 400, 450));
    CHECK(!IsOneShotFromFull(100.0f, 500, 499));
    CHECK(std::strcmp(ClassifyDeathReason(true), "one-shot") == 0);
    CHECK(std::strcmp(ClassifyDeathReason(false), "dead") == 0);

    // 9. P2/P3: Stale entries evicted first when full; MergeQuestVerdict uses real nowMs; wraparound near 0xFFFFFFF0;
    // strict priority across all pursuers (elite beats quest even if quest mob is earlier in vector).
    HitterTracker staleTest;
    for (std::uint64_t g = 1; g <= MAX_HITTER_ENTRIES; ++g)
        staleTest.Record(g, 1000, true, 3000);
    // At t=10000, all old entries are stale (>3000ms unseen). Two new active mobs alternate and stay tracked!
    staleTest.Record(7001, 10000, true, 3000);
    staleTest.Record(7002, 10100, true, 3000);
    CHECK(staleTest.Find(7001) != nullptr && staleTest.Find(7002) != nullptr);
    CHECK(staleTest.HasCaught(7001, 21000, true, 10, 3000));

    // Wraparound across UINT32_MAX
    HitterTracker wrap;
    wrap.Record(8001, 0xFFFFFFF0u, true, 3000);
    CHECK(wrap.HasCaught(8001, 12000u, true, 10, 3000));

    // Strict rule priority: pursuer 0 is quest mob, pursuer 1 is elite -> reports "elite"!
    RideThroughInput prio = in;
    prio.pursuers = {
        {401, 20, RANK_NORMAL, true, false},
        {402, 20, RANK_ELITE, false, false},
    };
    char const* rPrio = EvaluateRideThrough(cfg, prio, tr);
    CHECK(rPrio != nullptr && std::strcmp(rPrio, "elite") == 0);

    return 0;
}
"""


class Issue79TripRideThroughTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_ridethrough_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t79.cpp", Path(tmp) / "t79"
            src.write_text(HARNESS, encoding="utf-8")
            comp = subprocess.run(
                ["g++", "-std=c++17", "-DNDEBUG", "-Wall", "-Wextra", "-Werror", f"-I{SRC / 'Bot'}", str(src), "-o", str(exe)],
                capture_output=True, text=True,
            )
            self.assertEqual(comp.returncode, 0, comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout)

    def test_companion_trip_wiring_and_header_docs(self) -> None:
        hdr = (SRC / "Bot/CompanionTrip.h").read_text(encoding="utf-8")
        cpp = (SRC / "Bot/CompanionTrip.cpp").read_text(encoding="utf-8")
        pb = (SRC / "Script/Playerbots.cpp").read_text(encoding="utf-8")

        # Header documents all covered lease types (quest + duty/craft/gather/fish)
        self.assertIn("TripAvoid.DutyAndCraft", hdr)
        self.assertIn("too-many-attackers", hdr)
        self.assertIn("near-hub", hdr)
        self.assertIn("near-player", hdr)
        self.assertIn("one-shot", hdr)
        # Old fixed 8-slot array replaced with HitterTracker + EvaluateRideThrough + NoteDamage(damage)
        self.assertNotIn("HITTER_SLOTS", cpp)
        self.assertIn("CompanionTripAvoid::HitterTracker", cpp)
        self.assertIn("CompanionTripAvoid::EvaluateRideThrough(", cpp)
        self.assertIn("reason=one-shot", cpp)
        self.assertIn("CompanionTrip::NoteDamage(attacker, victim, damage);", pb)


if __name__ == "__main__":
    unittest.main()
