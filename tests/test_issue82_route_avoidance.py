"""Issue #82: Route avoidance — level/rank danger weighting, horizon search, nearest-first cap, unsafe refusal.

Compiles and runs pure C++17 tests against CompanionRouteLogic.h with -Wall -Wextra -Werror,
and verifies wiring in CompanionRoute.cpp.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
ROUTE_CPP = BOT_DIR / "CompanionRoute.cpp"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionRouteLogic.h"

#include <cassert>
#include <iostream>

using namespace CompanionRouteLogic;

static void TestLevelAndRankWeightingBoundaries()
{
    float const trivial = ComputeCreatureDangerWeight(15, 0, 20);      // -5 normal (0.35)
    float const lowNormal = ComputeCreatureDangerWeight(18, 0, 20);    // -2 normal (0.65)
    float const sameNormal = ComputeCreatureDangerWeight(21, 0, 20);   // +1 normal (1.0)
    float const highNormal = ComputeCreatureDangerWeight(24, 0, 20);   // +4 normal (1.8)
    float const veryHigh = ComputeCreatureDangerWeight(27, 0, 20);     // +7 normal (3.5)
    float const sameElite = ComputeCreatureDangerWeight(20, 1, 20);    // 0 elite (2.75)
    float const skullNormal = ComputeCreatureDangerWeight(28, 0, 20);  // +8 normal (8.0)
    float const skullElite = ComputeCreatureDangerWeight(28, 1, 20);   // +8 elite (22.0)
    float const worldBoss = ComputeCreatureDangerWeight(28, 3, 20);    // +8 world boss (48.0)

    assert(trivial < lowNormal);
    assert(lowNormal < sameNormal);
    assert(sameNormal < highNormal);
    assert(highNormal < sameElite);
    assert(sameElite < veryHigh);
    assert(veryHigh < skullNormal);
    assert(skullNormal < skullElite);
    assert(skullElite < worldBoss);
}

static void TestNearestFirstBlockerSelection()
{
    std::vector<WeightedBlocker> blockers;
    for (int i = 250; i >= 1; --i)
    {
        WeightedBlocker b;
        b.distSqFromStart = static_cast<float>(i * i);
        blockers.push_back(b);
    }
    SelectNearestBlockers(blockers, 200);
    assert(blockers.size() == 200);
    float maxKept = 0.0f;
    for (auto const& b : blockers)
        if (b.distSqFromStart > maxKept)
            maxKept = b.distSqFromStart;
    assert(maxKept <= 200.0f * 200.0f);
}

static void TestOrdinaryQuestingNotRefusedAndSkullEliteRefused()
{
    // 50-yard path across 1 same-level normal mob (radius 20yd) -> 5 samples hit, but uniquePullDanger = 1.0!
    // MUST NOT refuse ordinary questing!
    std::vector<Vec3> path = {{0, 0, 0}, {10, 0, 0}, {20, 0, 0}, {30, 0, 0}, {40, 0, 0}, {50, 0, 0}};
    WeightedBlocker normalMob;
    normalMob.pos = {20, 0, 0};
    normalMob.radius = 20.0f;
    normalMob.dangerWeight = ComputeCreatureDangerWeight(20, 0, 20); // 1.0
    auto expNorm = MeasureWeightedExposure(path, {normalMob}, 10.0f);
    assert(expNorm.mobs == 1);
    assert(expNorm.uniquePullDanger == 1.0f);
    assert(!ShouldRefuseUnsafeRoute(expNorm.uniquePullDanger, expNorm.maxSingleWeight));

    // Path through 1 skull elite (dangerWeight = 22.0 >= 10.0) -> REFUSED!
    WeightedBlocker skullElite;
    skullElite.pos = {20, 0, 0};
    skullElite.radius = 20.0f;
    skullElite.dangerWeight = ComputeCreatureDangerWeight(30, 1, 20); // 22.0
    auto expSkull = MeasureWeightedExposure(path, {skullElite}, 10.0f);
    assert(expSkull.mobs == 1);
    assert(expSkull.weightedDanger > expNorm.weightedDanger * 20.0f);
    assert(ShouldRefuseUnsafeRoute(expSkull.uniquePullDanger, expSkull.maxSingleWeight));
}

int main()
{
    TestLevelAndRankWeightingBoundaries();
    TestNearestFirstBlockerSelection();
    TestOrdinaryQuestingNotRefusedAndSkullEliteRefused();
    std::cout << "ALL_ISSUE82_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue82RouteAvoidance(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_route_avoidance_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue82.cpp"
            exe = pathlib.Path(td) / "test_issue82"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            compile_cmd = [
                CXX,
                "-std=c++17",
                "-Wall",
                "-Wextra",
                "-Werror",
                f"-I{BOT_DIR}",
                str(src),
                "-o",
                str(exe),
            ]
            res = subprocess.run(compile_cmd, capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, msg=f"Compile failed:\n{res.stderr}")
            run = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 0, msg=f"Test binary failed:\n{run.stderr}\n{run.stdout}")
            self.assertIn("ALL_ISSUE82_TESTS_PASSED", run.stdout)

    def test_wiring_in_companion_route(self) -> None:
        route_cpp = ROUTE_CPP.read_text(encoding="utf-8")
        self.assertIn('#include "CompanionRouteLogic.h"', route_cpp)
        self.assertIn("HORIZON_YD + CompanionRouteLogic::MAX_AGGRO_SEARCH_PAD_YD", route_cpp)
        self.assertIn("CompanionRouteLogic::ComputeCreatureDangerWeight(", route_cpp)
        self.assertIn("CompanionRouteLogic::SelectNearestBlockers(", route_cpp)
        self.assertIn("CompanionRouteLogic::MeasureWeightedExposure(", route_cpp)
        self.assertIn("CompanionRouteLogic::ShouldRefuseUnsafeRoute(", route_cpp)
        self.assertIn("trip route refused reason=unsafe_route_danger", route_cpp)


if __name__ == "__main__":
    unittest.main()
