"""Native C++17 tests for cooperative LFG dungeon death & ghost recovery (Issue #17 live pilot fix)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = REPO_ROOT / "mod-playerbots-companions" / "src" / "Bot"
ACTIONS_DIR = REPO_ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Actions"

CPP_HARNESS = r"""
#include "CompanionCoopCorpseLogic.h"

#include <cassert>
#include <iostream>

using namespace CompanionCoopCorpse;

static void TestBoundedWaitSampleResetsAfterRezGap()
{
    BoundedWaitSample sample;
    assert(AdvanceWaitSample(sample, 1000) == 0);
    assert(AdvanceWaitSample(sample, 1015) == 15);
    assert(AdvanceWaitSample(sample, 1035) == 35); // 20s trigger interval MUST NOT reset timer!
    // Simulate bot getting resurrected, fighting for 10 minutes, then dying again at t=1635:
    // Gap (600s) > kTrackerStaleGapSec (90s) -> must reset cleanly to 0!
    assert(AdvanceWaitSample(sample, 1635) == 0);
    assert(AdvanceWaitSample(sample, 1650) == 15);

    // Authoritative Player::GetDeathTimer() conversion (counts down from 360000ms when ticking;
    // pinned at 360000ms in dungeons -> falls back cleanly to fallbackSec):
    assert(ElapsedDeadSecondsFromDeathTimer(360000, 99) == 99);
    assert(ElapsedDeadSecondsFromDeathTimer(331000, 0) == 29);
    assert(ElapsedDeadSecondsFromDeathTimer(330000, 0) == 30);
    assert(ElapsedDeadSecondsFromDeathTimer(0, 17) == 17); // fallback when timer is 0
}

static void TestReleaseDecisions()
{
    // Non-companion or non-LFG or outdoor -> NOT_APPLICABLE
    assert(DecideCoopDungeonRelease({false, true, true, false, 3, 5}) == ReleaseDecision::NOT_APPLICABLE);
    assert(DecideCoopDungeonRelease({true, false, true, false, 3, 5}) == ReleaseDecision::NOT_APPLICABLE);
    assert(DecideCoopDungeonRelease({true, true, false, false, 3, 5}) == ReleaseDecision::NOT_APPLICABLE);
    assert(DecideCoopDungeonRelease({true, true, true, true, 3, 5}) == ReleaseDecision::NOT_APPLICABLE);

    // Alive party members in same dungeon instance -> wait for healer rez up to kWaitForHealerRezSec
    assert(DecideCoopDungeonRelease({true, true, true, false, 3, 0}) == ReleaseDecision::WAIT_FOR_REZ);
    assert(DecideCoopDungeonRelease({true, true, true, false, 1, kWaitForHealerRezSec - 1}) == ReleaseDecision::WAIT_FOR_REZ);
    assert(DecideCoopDungeonRelease({true, true, true, false, 1, kWaitForHealerRezSec}) == ReleaseDecision::ALLOW_RELEASE);

    // Full wipe (0 alive same-instance members) -> release immediately
    assert(DecideCoopDungeonRelease({true, true, true, false, 0, 0}) == ReleaseDecision::ALLOW_RELEASE);
}

static void TestGhostReturnDecisions()
{
    // Not applicable when not companion, not LFG, or not ghost
    assert(DecideCoopLfgGhostReturn({false, true, true, true, true, false, 0, 36, 36, 30}) == GhostReturnDecision::NOT_APPLICABLE);
    assert(DecideCoopLfgGhostReturn({true, false, true, true, true, false, 0, 36, 36, 30}) == GhostReturnDecision::NOT_APPLICABLE);
    assert(DecideCoopLfgGhostReturn({true, true, false, true, true, false, 0, 36, 36, 30}) == GhostReturnDecision::NOT_APPLICABLE);

    // Never revive/teleport if LFG dungeon map is unknown (0) or dungeon already finished
    assert(DecideCoopLfgGhostReturn({true, true, true, true, true, false, 0, 36, 0, 30}) == GhostReturnDecision::NOT_APPLICABLE);
    assert(DecideCoopLfgGhostReturn({true, true, true, true, true, true, 0, 36, 36, 30}) == GhostReturnDecision::NOT_APPLICABLE);

    // Already inside the LFG dungeon map or corpse is not in the LFG dungeon -> NOT_APPLICABLE
    assert(DecideCoopLfgGhostReturn({true, true, true, true, true, false, 36, 36, 36, 30}) == GhostReturnDecision::NOT_APPLICABLE);
    assert(DecideCoopLfgGhostReturn({true, true, true, true, false, false, 0, 0, 36, 30}) == GhostReturnDecision::NOT_APPLICABLE);

    // Cross-map dungeon corpse (Westfall GY map 0, Deadmines corpse map 36): wait 20s then revive & teleport
    assert(DecideCoopLfgGhostReturn({true, true, true, true, true, false, 0, 36, 36, 0}) == GhostReturnDecision::WAIT_CORPSE_RUN);
    assert(DecideCoopLfgGhostReturn({true, true, true, true, true, false, 0, 36, 36, kCorpseRunDelaySec - 1}) == GhostReturnDecision::WAIT_CORPSE_RUN);
    assert(DecideCoopLfgGhostReturn({true, true, true, true, true, false, 0, 36, 36, kCorpseRunDelaySec}) == GhostReturnDecision::REVIVE_AND_TELEPORT_LFG);

    // Stranded ghost outside active LFG dungeon with expired corpse -> wait 20s then recover
    assert(DecideCoopLfgGhostReturn({true, true, true, false, false, false, 0, 0, 36, 0}) == GhostReturnDecision::WAIT_CORPSE_RUN);
    assert(DecideCoopLfgGhostReturn({true, true, true, false, false, false, 0, 0, 36, kCorpseRunDelaySec}) == GhostReturnDecision::REVIVE_AND_TELEPORT_LFG);
}

static void TestOrphanedCrossMapGhostRecovery()
{
    // Non-companion, non-ghost, or no corpse -> NOT_APPLICABLE
    assert(DecideOrphanedCrossMapGhostRecovery({false, true, true, false, 0, 36, 30}) == OrphanedGhostDecision::NOT_APPLICABLE);
    assert(DecideOrphanedCrossMapGhostRecovery({true, false, true, false, 0, 36, 30}) == OrphanedGhostDecision::NOT_APPLICABLE);
    assert(DecideOrphanedCrossMapGhostRecovery({true, true, false, false, 0, 36, 30}) == OrphanedGhostDecision::NOT_APPLICABLE);
    // Still in a group (player-formed or LFG) -> NOT_APPLICABLE (never hijacks active group corpse runs)
    assert(DecideOrphanedCrossMapGhostRecovery({true, true, true, true, 0, 36, 30}) == OrphanedGhostDecision::NOT_APPLICABLE);
    // Same map -> normal corpse run
    assert(DecideOrphanedCrossMapGhostRecovery({true, true, true, false, 0, 0, 30}) == OrphanedGhostDecision::NOT_APPLICABLE);
    // Ungrouped companion ghost on map 0 with orphaned corpse on map 36: wait 20s then revive in place
    assert(DecideOrphanedCrossMapGhostRecovery({true, true, true, false, 0, 36, 0}) == OrphanedGhostDecision::WAIT_GRACE);
    assert(DecideOrphanedCrossMapGhostRecovery({true, true, true, false, 0, 36, kCorpseRunDelaySec - 1}) == OrphanedGhostDecision::WAIT_GRACE);
    assert(DecideOrphanedCrossMapGhostRecovery({true, true, true, false, 0, 36, kCorpseRunDelaySec}) == OrphanedGhostDecision::REVIVE_IN_PLACE);
}

int main()
{
    TestBoundedWaitSampleResetsAfterRezGap();
    TestReleaseDecisions();
    TestGhostReturnDecisions();
    TestOrphanedCrossMapGhostRecovery();
    std::cout << "COOP_LFG_CORPSE_TESTS_PASS\n";
    return 0;
}
"""


class TestCoopLfgCorpseReturn(unittest.TestCase):
    def test_native_cpp17_logic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "test_coop_corpse.cpp"
            exe = Path(tmp) / "test_coop_corpse"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            compile_res = subprocess.run(
                [
                    "g++",
                    "-std=c++17",
                    "-O2",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    f"-I{BOT_DIR}",
                    str(src),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(compile_res.returncode, 0, f"Compile failed:\n{compile_res.stderr}")
            run_res = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
            self.assertEqual(run_res.returncode, 0, f"Test failed:\n{run_res.stdout}\n{run_res.stderr}")
            self.assertIn("COOP_LFG_CORPSE_TESTS_PASS", run_res.stdout)

    def test_wiring_in_release_and_revive_actions(self) -> None:
        release_cpp = (ACTIONS_DIR / "ReleaseSpiritAction.cpp").read_text(encoding="utf-8")
        revive_cpp = (ACTIONS_DIR / "ReviveFromCorpseAction.cpp").read_text(encoding="utf-8")
        self.assertIn("DecideCoopDungeonRelease", release_cpp)
        self.assertIn("GetInstanceId()", release_cpp)
        self.assertIn("TryCompanionCoopLfgCorpseReturn", revive_cpp)
        self.assertIn("bot->HasCorpse()", revive_cpp)
        self.assertIn("bot->GetCorpseLocation()", revive_cpp)
        self.assertIn("LFG_STATE_FINISHED_DUNGEON", revive_cpp)
        self.assertIn("sLFGMgr->TeleportPlayer(bot, false)", revive_cpp)


if __name__ == "__main__":
    unittest.main()
