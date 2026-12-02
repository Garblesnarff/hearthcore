"""Issue #28: Preserve neutral lease outcomes during quest trip cleanup.

Compiles and runs pure C++17 tests against CompanionQuestCleanupLogic.h with -Wall -Wextra -Werror,
and verifies generation-guarded wiring in CompanionQuest.{h,cpp} and CompanionQuestStrategy.cpp.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
STRAT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "World" / "Rpg" / "Strategy"
QUEST_H = BOT_DIR / "CompanionQuest.h"
QUEST_CPP = BOT_DIR / "CompanionQuest.cpp"
QUEST_STRAT_CPP = STRAT_DIR / "CompanionQuestStrategy.cpp"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionQuestCleanupLogic.h"

#include <cassert>
#include <iostream>
#include <string>

using namespace CompanionQuestCleanupLogic;

static void TestThreeOwnerInterruptionsNeverAbandon()
{
    int workFails = 0;
    char const* const neutralReasons[] = {
        "interrupt:group",
        "interrupt:owner-cmd",
        "replaced:duty:repair",
        "logout",
        "safe-recall",
    };

    for (std::uint64_t gen = 1; gen <= 5; ++gen)
    {
        LeaseLostInput lin;
        lin.tripGeneration = gen;
        lin.tripOwner = "quest:42";
        lin.lastEndGeneration = gen;
        lin.lastEndOwner = "quest:42";
        lin.lastEndReason = neutralReasons[gen - 1];
        lin.lastEndOutcome = TripOutcome::Neutral;

        auto resolved = ResolveLeaseLostOutcome(lin);
        assert(resolved.outcome == TripOutcome::Neutral);
        assert(resolved.reason == neutralReasons[gen - 1]);

        auto dec = EvaluateTripCleanup(resolved.outcome, resolved.reason,
                                       /*isWorkTrip=*/true, /*isTurnInTrip=*/false,
                                       /*zUnknown=*/false, /*isCrossMap=*/true, /*crossArrived=*/false);
        assert(!dec.countsAsWorkFailure);
        assert(!dec.resetsTurnInAge);
        assert(dec.resetsCrossMapStay);   // unstarted cross-map stay target cleared on any non-success
        if (dec.countsAsWorkFailure)
            ++workFails;
    }
    assert(workFails == 0);

    // Turn-in trip interrupted by owner group invite must NOT reset completeSince waiting age.
    auto turnInDec = EvaluateTripCleanup(TripOutcome::Neutral, "interrupt:group",
                                         /*isWorkTrip=*/false, /*isTurnInTrip=*/true,
                                         /*zUnknown=*/false, /*isCrossMap=*/false, /*crossArrived=*/false);
    assert(!turnInDec.resetsTurnInAge);
}

static void TestTransportOnlyDistinguishedFromGenuineWorkFailures()
{
    // Transport-only failures never count as quest work failure, but set a per-quest skip cooldown.
    for (char const* reason : {"fail:no-transport", "fail:no-flight-master", "fail:taxi", "fail:taxi:busy"})
    {
        auto dec = EvaluateTripCleanup(TripOutcome::Failure, reason, true, false, false, true, false);
        assert(dec.outcome == TripOutcome::Failure);
        assert(!dec.countsAsWorkFailure);
        assert(dec.setsTransportSkipCooldown);
        assert(dec.resetsCrossMapStay);
    }

    // Genuine work failures still count and remain bounded (3 failures -> abandon).
    int workFails = 0;
    for (char const* reason : {"stall", "timeout", "danger"})
    {
        LeaseLostInput lin{10, "quest:99", 10, "quest:99", reason, TripOutcome::Failure};
        auto resolved = ResolveLeaseLostOutcome(lin);
        assert(resolved.outcome == TripOutcome::Failure);
        auto dec = EvaluateTripCleanup(resolved.outcome, resolved.reason, true, false, false, false, false);
        assert(dec.countsAsWorkFailure);
        ++workFails;
    }
    assert(workFails == 3);

    // Failed turn-in resets turn-in age so a failing turn-in does not starve other picks.
    auto turnInFail = EvaluateTripCleanup(TripOutcome::Failure, "fail:ender-missing", false, true, false, false, false);
    assert(turnInFail.resetsTurnInAge);
}

static void TestSupersededGenerationFailsSafeAsNeutral()
{
    // Trip had generation 5, but LastEnded is generation 6 (a newer lease already replaced and ended).
    LeaseLostInput lin;
    lin.tripGeneration = 5;
    lin.tripOwner = "quest:42";
    lin.lastEndGeneration = 6;
    lin.lastEndOwner = "quest:42";
    lin.lastEndReason = "stall";
    lin.lastEndOutcome = TripOutcome::Failure;

    auto resolved = ResolveLeaseLostOutcome(lin);
    assert(resolved.outcome == TripOutcome::Neutral);
    assert(resolved.reason == "lease-ended-neutral");
}

int main()
{
    TestThreeOwnerInterruptionsNeverAbandon();
    TestTransportOnlyDistinguishedFromGenuineWorkFailures();
    TestSupersededGenerationFailsSafeAsNeutral();
    std::cout << "ALL_ISSUE28_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue28NeutralQuestCleanup(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_quest_cleanup_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue28.cpp"
            exe = pathlib.Path(td) / "test_issue28"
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
            self.assertIn("ALL_ISSUE28_TESTS_PASSED", run.stdout)

    def test_wiring_in_quest_and_strategy(self) -> None:
        quest_h = QUEST_H.read_text(encoding="utf-8")
        quest_cpp = QUEST_CPP.read_text(encoding="utf-8")
        strat_cpp = QUEST_STRAT_CPP.read_text(encoding="utf-8")

        self.assertIn("uint64 leaseGeneration = 0;", quest_h)
        self.assertIn("static void EndTripOutcome(", quest_h)
        self.assertIn("static void HandleLeaseLost(", quest_h)
        self.assertIn('#include "CompanionQuestCleanupLogic.h"', quest_cpp)
        self.assertIn("CompanionLease::HoldsGeneration(low, tripOwner, tripGen)", quest_cpp)
        self.assertIn("HandleLeaseLost(botAI, tripGen);", quest_cpp)
        self.assertIn("CompanionLease::EndGeneration(", quest_cpp)
        self.assertIn("if (stillHolds)\n        CompanionTransport::Reset(low);", quest_cpp)
        self.assertIn("CompanionLease::HoldsGeneration(low, trip.owner, trip.leaseGeneration)", strat_cpp)
        self.assertIn("CompanionQuest::HandleLeaseLost(botAI, trip.leaseGeneration);", strat_cpp)
        # No blind EndTrip(botAI, "lease-ended", false) remaining!
        self.assertNotIn('EndTrip(botAI, "lease-ended", false)', quest_cpp)
        self.assertNotIn('EndTrip(botAI, "lease-ended", false)', strat_cpp)


if __name__ == "__main__":
    unittest.main()
