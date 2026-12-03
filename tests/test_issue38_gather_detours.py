"""Issue #38: Constrain dungeon gathering detours to shared progression and party cohesion.

Compiles and runs pure C++17 tests against CompanionPullReadinessLogic.h with -Wall -Wextra -Werror,
and verifies wiring in CompanionLeadStrategy.cpp.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
LEAD_CPP = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionPullReadinessLogic.h"

#include <cassert>
#include <cstring>
#include <iostream>

using namespace CompanionPullReadinessLogic;

static RosterMember MakeMember(std::uint32_t guid, bool isTank, bool isHealer, bool isOwner,
                               float dist, bool gathering, float deltaZ = 0.0f, bool inLos = true)
{
    RosterMember m;
    m.lowGuid = guid;
    m.name = "m" + std::to_string(guid);
    m.isTank = isTank;
    m.isHealer = isHealer;
    m.isOwner = isOwner;
    m.isSelf = isTank;
    m.connected = true;
    m.inSameInstance = true;
    m.alive = true;
    m.distance = dist;
    m.deltaZ = deltaZ;
    m.inLos = inLos;
    m.isGathering = gathering;
    m.maxMana = isHealer ? 1000 : 0;
    m.manaPct = 100;
    return m;
}

static void TestHealerAndOwnerNeverWaivedWhileGathering()
{
    RosterReadinessPolicy pol;
    pol.requireInRange = true;
    pol.groupRangeYards = 40.0f;

    // 1. Actual healer gathering at 45yd (> 40yd groupRange) MUST NOT be waived, even with skipHealerInRange=true!
    pol.skipHealerInRange = true;
    pol.tetherHealerGuid = 2;
    std::vector<RosterMember> r1 = {
        MakeMember(1, true, false, false, 0.0f, false),
        MakeMember(2, false, true, false, 45.0f, true),
        MakeMember(3, false, false, true, 10.0f, false),
    };
    auto res1 = EvaluateRosterReadiness(r1, pol);
    assert(!res1.ready && res1.reason == "gatherer_stranded");

    // 2. Owner gathering at 45yd (> 40yd groupRange) MUST NOT be waived!
    std::vector<RosterMember> r2 = {
        MakeMember(1, true, false, false, 0.0f, false),
        MakeMember(2, false, true, false, 10.0f, false),
        MakeMember(3, false, false, true, 45.0f, true),
    };
    auto res2 = EvaluateRosterReadiness(r2, pol);
    assert(!res2.ready && res2.reason == "gatherer_stranded");
}

static void TestNonHealerGathererWaiverBoundedByDistLevelAndLos()
{
    RosterReadinessPolicy pol;
    pol.requireInRange = true;
    pol.groupRangeYards = 40.0f; // GatherWaiverRange = max(60, 50) = 60yd

    // 1. Non-healer DPS gathering at 55yd, same floor, in LOS -> allowed to catch up!
    std::vector<RosterMember> rOk = {
        MakeMember(1, true, false, false, 0.0f, false),
        MakeMember(2, false, true, false, 10.0f, false),
        MakeMember(3, false, false, true, 10.0f, false),
        MakeMember(4, false, false, false, 55.0f, true, 2.0f, true),
    };
    assert(EvaluateRosterReadiness(rOk, pol).ready);

    // 2. Non-healer DPS gathering at 75yd (> 60yd bound) -> tank waits!
    std::vector<RosterMember> rFar = {
        MakeMember(1, true, false, false, 0.0f, false),
        MakeMember(2, false, true, false, 10.0f, false),
        MakeMember(3, false, false, true, 10.0f, false),
        MakeMember(4, false, false, false, 75.0f, true, 0.0f, true),
    };
    auto resFar = EvaluateRosterReadiness(rFar, pol);
    assert(!resFar.ready && resFar.reason == "gatherer_stranded");

    // 3. Gnomeregan multi-level: gatherer at 45yd straight-line but 15yd below (> 8yd deltaZ) -> NOT waived!
    std::vector<RosterMember> rBelow = {
        MakeMember(1, true, false, false, 0.0f, false),
        MakeMember(2, false, true, false, 10.0f, false),
        MakeMember(3, false, false, true, 10.0f, false),
        MakeMember(4, false, false, false, 45.0f, true, 15.0f, true),
    };
    auto resBelow = EvaluateRosterReadiness(rBelow, pol);
    assert(!resBelow.ready && resBelow.reason == "gatherer_stranded");

    // 4. Out of LOS gatherer at 45yd -> NOT waived!
    std::vector<RosterMember> rNoLos = {
        MakeMember(1, true, false, false, 0.0f, false),
        MakeMember(2, false, true, false, 10.0f, false),
        MakeMember(3, false, false, true, 10.0f, false),
        MakeMember(4, false, false, false, 45.0f, true, 0.0f, false),
    };
    auto resNoLos = EvaluateRosterReadiness(rNoLos, pol);
    assert(!resNoLos.ready && resNoLos.reason == "gatherer_stranded");
}

static void TestGatherDetourPullBoundsAndFailClosedDefaults()
{
    // Fail-closed defaults: an uninitialized GatherDetourInput must NOT allow a pull.
    GatherDetourInput empty;
    assert(!EvaluateGatherDetourPull(empty).allowGuardPull);

    GatherDetourInput in;
    in.guardPullable = true;
    in.guardInLos = true;
    in.guardInArc = true;
    in.hasValidPath = true;
    in.guardDeltaZ = 1.5f;
    in.guardDirectDist = 20.0f;
    in.guardPathDist = 22.0f;
    in.maxDetourPathYards = 35.0f;
    in.ownerLed = true;
    in.ownerNearGuard = true;
    in.healerReadyForDetour = true;

    // 1. On-route node guard with no closer progression pull -> allowed.
    auto d1 = EvaluateGatherDetourPull(in);
    assert(d1.allowGuardPull && std::strcmp(d1.reason, "on_route_node_guard") == 0);

    // 2. Closer normal progression target (10yd vs 25yd node guard) -> normal progression wins!
    GatherDetourInput in2 = in;
    in2.guardPathDist = 25.0f;
    in2.hasNormalPull = true;
    in2.normalPullDist = 10.0f;
    auto d2 = EvaluateGatherDetourPull(in2);
    assert(!d2.allowGuardPull && std::strcmp(d2.reason, "closer_progression_target") == 0);

    // 3. Side-branch path (Gnomeregan ledge/ramp: direct 25yd, path 65yd > 35yd) -> rejected!
    GatherDetourInput in3 = in;
    in3.guardPathDist = 65.0f;
    auto d3 = EvaluateGatherDetourPull(in3);
    assert(!d3.allowGuardPull && std::strcmp(d3.reason, "off_route_too_far") == 0);

    // 4. Different dungeon level (deltaZ = 12yd > 8yd) -> rejected!
    GatherDetourInput inLvl = in;
    inLvl.guardDeltaZ = 12.0f;
    auto dLvl = EvaluateGatherDetourPull(inLvl);
    assert(!dLvl.allowGuardPull && std::strcmp(dLvl.reason, "different_level") == 0);

    // 5. Guard behind tank (not in front arc) -> rejected!
    GatherDetourInput inBehind = in;
    inBehind.guardInArc = false;
    auto dBehind = EvaluateGatherDetourPull(inBehind);
    assert(!dBehind.allowGuardPull && std::strcmp(dBehind.reason, "behind_route") == 0);

    // 6. Guard out of LOS -> rejected!
    GatherDetourInput inLos = in;
    inLos.guardInLos = false;
    auto dLos = EvaluateGatherDetourPull(inLos);
    assert(!dLos.allowGuardPull && std::strcmp(dLos.reason, "no_los") == 0);

    // 7. Unmarked boss/high mob guarding node in owner-led run -> rejected!
    GatherDetourInput in4 = in;
    in4.skipUnmarked = true;
    auto d4 = EvaluateGatherDetourPull(in4);
    assert(!d4.allowGuardPull && std::strcmp(d4.reason, "skip_unmarked") == 0);

    // 8. Owner off-route (owner far from guard) -> rejected!
    GatherDetourInput in5 = in;
    in5.ownerNearGuard = false;
    auto d5 = EvaluateGatherDetourPull(in5);
    assert(!d5.allowGuardPull && std::strcmp(d5.reason, "owner_off_route") == 0);

    // 9. Healer not ready (or busy gathering) -> rejected!
    GatherDetourInput in6 = in;
    in6.healerReadyForDetour = false;
    auto d6 = EvaluateGatherDetourPull(in6);
    assert(!d6.allowGuardPull && std::strcmp(d6.reason, "healer_not_ready") == 0);

    // 10. Shortcut/incomplete/no path -> rejected!
    GatherDetourInput in7 = in;
    in7.hasValidPath = false;
    auto d7 = EvaluateGatherDetourPull(in7);
    assert(!d7.allowGuardPull && std::strcmp(d7.reason, "no_path") == 0);
}

int main()
{
    TestHealerAndOwnerNeverWaivedWhileGathering();
    TestNonHealerGathererWaiverBoundedByDistLevelAndLos();
    TestGatherDetourPullBoundsAndFailClosedDefaults();
    std::cout << "ALL_ISSUE38_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue38GatherDetours(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_gather_detour_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue38.cpp"
            exe = pathlib.Path(td) / "test_issue38"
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
            self.assertIn("ALL_ISSUE38_TESTS_PASSED", run.stdout)

    def test_wiring_in_lead_strategy(self) -> None:
        lead = LEAD_CPP.read_text(encoding="utf-8")
        self.assertIn("CompanionPullReadinessLogic::EvaluateGatherDetourPull(", lead)
        self.assertIn("CompanionPullReadinessLogic::IsGatherRangeWaived(", lead)
        self.assertIn("gather-detour pull guard=", lead)
        self.assertIn("PATHFIND_SHORTCUT", lead)
        self.assertIn("rm.deltaZ", lead)
        self.assertIn("rm.inLos", lead)


if __name__ == "__main__":
    unittest.main()
