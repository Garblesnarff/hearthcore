"""Issue #44: Separate relationship evidence from proximity, boss kills and actual wipes.

Compiles and runs pure C++17 tests against CompanionRelationshipEvidenceLogic.h with -Wall -Wextra -Werror,
and verifies wiring in CompanionLife.cpp.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
LIFE_CPP = BOT_DIR / "CompanionLife.cpp"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionRelationshipEvidenceLogic.h"

#include <cassert>
#include <cstring>
#include <iostream>

using namespace CompanionRelationshipEvidenceLogic;

static void TestTwoBotsInTownAndCrossInstanceProximity()
{
    ParticipantSnapshot a{101, true, true, true, false, 0, 0};
    ParticipantSnapshot b{102, true, true, true, false, 0, 0};

    // 1. Two bots in town (same map 0, instance 0, 20yd) -> affinity only, NEVER increments runsTogether!
    RelationEvidenceBump bump;
    assert(EvidenceTracker::EvaluateProximityBond(a, b, 20.0f, 100.0f, "Stormwind", bump));
    assert(bump.addRuns == 0);
    assert(bump.addWipes == 0);
    assert(bump.addAffinity == 1);
    assert(std::strcmp(bump.category, "proximity") == 0);
    assert(bump.label == "Stormwind");

    // 2. Two bots in DIFFERENT instances of the same dungeon map (map 36, inst 10 vs inst 11) -> rejected!
    ParticipantSnapshot d1{101, true, true, true, false, 36, 10};
    ParticipantSnapshot d2{102, true, true, true, false, 36, 11};
    assert(!EvidenceTracker::EvaluateProximityBond(d1, d2, 5.0f, 100.0f, "Deadmines", bump));
}

static void TestMultiBossRunSameGuidAcrossInstancesForgetInstanceAndBgExclusion()
{
    EvidenceTracker tr;
    std::vector<ParticipantSnapshot> members = {
        {101, true, true, true, false, 36, 42},
        {102, true, true, true, false, 36, 42},
        {103, true, true, true, false, 36, 42},
        {999, false, true, true, false, 36, 42}, // human owner
        {104, true, true, true, false, 36, 99},  // wrong instance of same map 36!
    };

    // Boss 1 (Rhahk'Zor, guid 5001) in inst 42: credits 3 pairs, addRuns=1, addAffinity=2, human-readable label.
    std::vector<std::uint32_t> evGuids;
    auto b1 = tr.EvaluateBossKill(36, 42, true, 5001, "Rhahk'Zor", members, 1000, &evGuids);
    assert(evGuids.size() == 3);
    assert(b1.size() == 3);
    for (auto const& b : b1)
    {
        assert(b.addRuns == 1);
        assert(b.addAffinity == 2);
        assert(std::strcmp(b.category, "encounter") == 0);
        assert(b.label == "Defeated Rhahk'Zor together");
    }

    // Repeated callback for Boss 1 (same bossKey 5001 in inst 42) -> deduplicated!
    assert(tr.EvaluateBossKill(36, 42, true, 5001, "Rhahk'Zor", members, 1005).empty());

    // Boss 2 (Edwin VanCleef, guid 5002) in SAME instance 42 -> addRuns=0 (no inflation!), addAffinity=2!
    auto b2 = tr.EvaluateBossKill(36, 42, true, 5002, "Edwin VanCleef", members, 1200);
    assert(b2.size() == 3 && b2[0].addRuns == 0 && b2[0].addAffinity == 2);

    // Same bossGuid 5001 in a DIFFERENT instance 43 -> BOTH credit!
    std::vector<ParticipantSnapshot> inst43 = {
        {101, true, true, true, false, 36, 43},
        {102, true, true, true, false, 36, 43},
    };
    auto b43 = tr.EvaluateBossKill(36, 43, true, 5001, "Rhahk'Zor", inst43, 1300);
    assert(b43.size() == 1 && b43[0].addRuns == 1);

    // Reused instanceId 42 after ForgetInstance() -> second run credits addRuns=1 again!
    tr.ForgetInstance(36, 42);
    auto bReuse = tr.EvaluateBossKill(36, 42, true, 5001, "Rhahk'Zor", members, 1400);
    assert(bReuse.size() == 3 && bReuse[0].addRuns == 1);

    // Battleground map (isDungeon=false, map 30 AV, inst 7) -> ZERO runsTogether!
    std::vector<ParticipantSnapshot> bgMembers = {
        {101, true, true, true, false, 30, 7},
        {102, true, true, true, false, 30, 7},
    };
    auto bBg = tr.EvaluateBossKill(30, 7, false, 7001, "Drek'Thar", bgMembers, 1500);
    assert(bBg.size() == 1 && bBg[0].addRuns == 0);
}

static void TestPartialDeathsZoningMemberHumanLastAndBgWipeExclusion()
{
    EvidenceTracker tr;
    // 1. Partial deaths (2 companions dead, 1 companion + 1 human STILL ALIVE) -> NOT a wipe!
    std::vector<ParticipantSnapshot> party = {
        {101, true, true, false, false, 36, 42},
        {102, true, true, false, false, 36, 42},
        {103, true, true, true, false, 36, 42},
        {999, false, true, true, false, 36, 42},
    };
    assert(tr.EvaluateInstanceDeathForWipe(36, 42, true, "VanCleef", party, 1000).empty());

    // 2. Member zoning in (transferring=true, inWorld=false) blocks false wipe!
    party[2].alive = false;
    party[3].alive = false;
    party[3].inWorld = false;
    party[3].transferring = true;
    assert(tr.EvaluateInstanceDeathForWipe(36, 42, true, "VanCleef", party, 1005).empty());

    // 3. Human owner dies last in dungeon (all 4 dead in inst 42) -> ACTUAL WIPE emits 3 companion pairs!
    party[3].inWorld = true;
    party[3].transferring = false;
    party[3].alive = false;
    auto wipeBumps = tr.EvaluateInstanceDeathForWipe(36, 42, true, "VanCleef", party, 1010);
    assert(wipeBumps.size() == 3);
    for (auto const& b : wipeBumps)
    {
        assert(b.addWipes == 1);
        assert(b.addRuns == 0);
        assert(std::strcmp(b.category, "wipe") == 0);
        assert(b.label == "Survived a tough wipe against VanCleef");
    }

    // 4. Repeated death within 120s window -> deduplicated!
    assert(tr.EvaluateInstanceDeathForWipe(36, 42, true, "VanCleef", party, 1025).empty());

    // 5. After wipeWindowSec elapses -> records new wipe!
    assert(tr.EvaluateInstanceDeathForWipe(36, 42, true, "VanCleef", party, 1200).size() == 3);

    // 6. Battleground (isDungeon=false) -> NEVER emits dungeon wipe!
    assert(tr.EvaluateInstanceDeathForWipe(36, 42, false, "VanCleef", party, 1500).empty());
}

int main()
{
    TestTwoBotsInTownAndCrossInstanceProximity();
    TestMultiBossRunSameGuidAcrossInstancesForgetInstanceAndBgExclusion();
    TestPartialDeathsZoningMemberHumanLastAndBgWipeExclusion();
    std::cout << "ALL_ISSUE44_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue44RelationshipEvidence(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_relationship_evidence_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue44.cpp"
            exe = pathlib.Path(td) / "test_issue44"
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
            self.assertIn("ALL_ISSUE44_TESTS_PASSED", run.stdout)

    def test_wiring_in_companion_life(self) -> None:
        life_cpp = LIFE_CPP.read_text(encoding="utf-8")
        self.assertIn('#include "CompanionRelationshipEvidenceLogic.h"', life_cpp)
        self.assertIn("EvidenceTracker::EvaluateProximityBond(", life_cpp)
        self.assertIn("gEvidenceTracker.EvaluateBossKill(", life_cpp)
        self.assertIn("gEvidenceTracker.EvaluateInstanceDeathForWipe(", life_cpp)
        self.assertIn("other->FindMap() != actorMap", life_cpp)
        self.assertIn("m->FindMap() != killedMap", life_cpp)
        self.assertIn("m->FindMap() == victimMap", life_cpp)
        self.assertIn("victimMap->IsDungeon()", life_cpp)


if __name__ == "__main__":
    unittest.main()
