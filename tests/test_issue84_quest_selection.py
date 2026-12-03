"""Issue #84: Quest selection — solo elite/group filter, in-progress log-slot protection, absent turn-ins.

Compiles and runs pure C++17 tests against CompanionQuestSelectionLogic.h with -Wall -Wextra -Werror,
and verifies wiring in CompanionQuest.cpp.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
QUEST_CPP = BOT_DIR / "CompanionQuest.cpp"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionQuestSelectionLogic.h"

#include <cassert>
#include <cstring>
#include <iostream>

using namespace CompanionQuestSelectionLogic;

static void TestSoloWorkFiltersGroupTypedEliteAndInstanceQuests()
{
    SoloWorkEligibilityInput base;
    base.groupedNearby = false;
    base.inInstance = false;
    base.botLevel = 20;
    base.maxLevelAbove = 3;
    base.questLevel = 22;
    base.questType = 0;
    base.suggestedPlayers = 0;
    base.objectiveMobs = {{21, 0, false}};

    // 1. Normal solo quest within level -> eligible.
    assert(EvaluateSoloWorkEligibility(base).eligible);

    // 2. World Event (82) / Life (21) / Escort (84) without suggestedPlayers>=2 -> allowed solo!
    SoloWorkEligibilityInput worldEvt = base;
    worldEvt.questType = 82;
    assert(EvaluateSoloWorkEligibility(worldEvt).eligible);

    // 3. Suggested players >= 2 solo -> rejected; groupedNearby -> allowed!
    SoloWorkEligibilityInput grp = base;
    grp.suggestedPlayers = 3;
    auto dGrp = EvaluateSoloWorkEligibility(grp);
    assert(!dGrp.eligible && std::strcmp(dGrp.reason, "group_suggested_solo") == 0);
    grp.groupedNearby = true;
    assert(EvaluateSoloWorkEligibility(grp).eligible);

    // 4. Group questType (1) solo -> rejected; groupedNearby -> allowed!
    SoloWorkEligibilityInput typed = base;
    typed.questType = 1;
    auto dTyped = EvaluateSoloWorkEligibility(typed);
    assert(!dTyped.eligible && std::strcmp(dTyped.reason, "typed_quest_solo") == 0);
    typed.groupedNearby = true;
    assert(EvaluateSoloWorkEligibility(typed).eligible);

    // 5. Raid/Dungeon/Heroic questType (62/81/85/88/89) -> rejected in open world EVEN WHEN grouped!
    SoloWorkEligibilityInput raid = base;
    raid.questType = 62;
    raid.groupedNearby = true;
    raid.inInstance = false;
    auto dRaid = EvaluateSoloWorkEligibility(raid);
    assert(!dRaid.eligible && std::strcmp(dRaid.reason, "instance_quest_open_world") == 0);
    raid.inInstance = true;
    assert(EvaluateSoloWorkEligibility(raid).eligible);

    // 6. Elite creature objective (rank 1/2/3) solo -> rejected; non-elite Rare (rank 4) -> allowed!
    SoloWorkEligibilityInput elite = base;
    elite.objectiveMobs = {{20, 1, false}};
    auto dElite = EvaluateSoloWorkEligibility(elite);
    assert(!dElite.eligible && std::strcmp(dElite.reason, "elite_objective_solo") == 0);
    elite.objectiveMobs = {{20, 1, true}, {20, 0, false}};
    assert(EvaluateSoloWorkEligibility(elite).eligible);
    SoloWorkEligibilityInput rare = base;
    rare.objectiveMobs = {{20, 4, false}};
    assert(EvaluateSoloWorkEligibility(rare).eligible);

    // 7. Item/GO-only quest with no creature objectives still enforces questLevel <= botLevel + maxLevelAbove!
    SoloWorkEligibilityInput itemHigh = base;
    itemHigh.objectiveMobs.clear();
    itemHigh.questLevel = 28;
    auto dItem = EvaluateSoloWorkEligibility(itemHigh);
    assert(!dItem.eligible && std::strcmp(dItem.reason, "quest_level_too_high") == 0);
}

static void TestLogSlotPriorityOrderAndAntiDeadlockLastResort()
{
    std::vector<LogSlotCandidate> cands = {
        // 0: Active trip quest (value 1.0) -> NEVER in abandon order!
        {101, 0, 1.0f, false, false, true, false, false, false, false},
        // 1: Workable 9/10 in-progress quest (value 2.0) -> NEVER in abandon order!
        {102, 1, 2.0f, false, false, false, true, false, false, false},
        // 2: Turn-in-ready completed quest -> NEVER in abandon order!
        {103, 2, 0.5f, true, false, false, true, false, false, false},
        // 3: Ordinary zero-progress one-time story quest (Tier 3)
        {104, 3, 10.0f, false, false, false, false, false, false, false},
        // 4: Zero-progress daily/repeatable quest (Tier 2)
        {105, 4, 25.0f, false, false, false, false, true, false, false},
        // 5: Zero-progress solo-ineligible quest (Tier 1)
        {106, 5, 30.0f, false, false, false, false, false, true, false},
        // 6: Failed quest (Tier 0)
        {107, 6, 50.0f, false, true, false, true, false, false, false},
        // 7: Last-resort anti-deadlock: in-progress solo-ineligible elite quest (Tier 4)
        {108, 7, 15.0f, false, false, false, true, false, true, false},
        // 8: Last-resort anti-deadlock: complete quest with NO reachable turn-in NPC (Tier 4)
        {109, 8, 5.0f, true, false, false, true, false, false, true},
    };

    auto order = OrderLogSlotAbandonCandidates(cands);
    // Expected order: 6 (Tier 0 failed), 5 (Tier 1 solo-ineligible 0-prog), 4 (Tier 2 daily 0-prog),
    //                 3 (Tier 3 normal 0-prog), 8 (Tier 4 no-turnin val=5), 7 (Tier 4 in-prog elite val=15).
    // Indices 0 (active trip), 1 (workable in-progress), 2 (turn-in-ready complete) are EXCLUDED!
    assert(order.size() == 6);
    assert(order[0] == 6);
    assert(order[1] == 5);
    assert(order[2] == 4);
    assert(order[3] == 3);
    assert(order[4] == 8);
    assert(order[5] == 7);

    // If ONLY active trip, workable in-progress, and turn-in-ready completes exist -> empty (safe no-drop).
    std::vector<LogSlotCandidate> allProtected = {cands[0], cands[1], cands[2]};
    assert(OrderLogSlotAbandonCandidates(allProtected).empty());
}

int main()
{
    TestSoloWorkFiltersGroupTypedEliteAndInstanceQuests();
    TestLogSlotPriorityOrderAndAntiDeadlockLastResort();
    std::cout << "ALL_ISSUE84_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue84QuestSelection(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_quest_selection_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue84.cpp"
            exe = pathlib.Path(td) / "test_issue84"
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
            self.assertIn("ALL_ISSUE84_TESTS_PASSED", run.stdout)

    def test_wiring_in_companion_quest(self) -> None:
        quest_cpp = QUEST_CPP.read_text(encoding="utf-8")
        self.assertIn('#include "CompanionQuestSelectionLogic.h"', quest_cpp)
        self.assertIn("CompanionQuestSelectionLogic::EvaluateSoloWorkEligibility(", quest_cpp)
        self.assertIn("CompanionQuestSelectionLogic::OrderLogSlotAbandonCandidates(", quest_cpp)
        self.assertIn("HasNearbyGroupMate(", quest_cpp)
        self.assertIn("gec.eventEntry > 0", quest_cpp)
        self.assertIn("geg.eventEntry > 0", quest_cpp)
        self.assertIn("spot.phaseMask & botPhase", quest_cpp)
        self.assertIn("spawnMask & 1", quest_cpp)


if __name__ == "__main__":
    unittest.main()
