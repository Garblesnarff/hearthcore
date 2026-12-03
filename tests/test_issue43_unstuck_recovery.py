"""Issue #43: Make unstuck recovery progress-aware and safe for legitimate gameplay.

Compiles and runs pure C++17 tests against CompanionUnstuckLogic.h with -Wall -Wextra -Werror,
and verifies wiring in CompanionBotMgr.{h,cpp} and Playerbots.cpp.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
MGR_H = BOT_DIR / "CompanionBotMgr.h"
MGR_CPP = BOT_DIR / "CompanionBotMgr.cpp"
PLAYERBOTS_CPP = ROOT / "mod-playerbots-companions" / "src" / "Script" / "Playerbots.cpp"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionUnstuckLogic.h"

#include <cassert>
#include <cstring>
#include <iostream>

using namespace CompanionUnstuckLogic;

static void TestLongProductiveEliteFightNotInterrupted()
{
    CombatProgressState st;
    CombatCheckInput in;
    in.inCombat = true;
    in.eligible = true;
    in.stuckLimitSec = 180;
    in.noProgressLimitSec = 90;
    in.targetGuid = 777;
    in.attackerCount = 1;

    // 300-second elite fight at real 10s sync intervals where HP drops steadily -> NEVER interrupted!
    for (std::uint32_t t = 0; t <= 300; t += 10)
    {
        in.nowSec = 1000 + t;
        in.targetHealthPct = std::max(5.0f, 100.0f - static_cast<float>(t) / 3.0f);
        auto dec = EvaluateCombatStuck(st, in);
        assert(dec.action == CombatAction::None);
    }
}

static void TestTargetFlippingAndEvadeBounceDoNotFakeProgress()
{
    CombatProgressState st;
    CombatCheckInput in;
    in.inCombat = true;
    in.eligible = true;
    in.stuckLimitSec = 180;
    in.noProgressLimitSec = 90;
    in.cooldownSec = 600;
    in.targetHealthPct = 100.0f;

    // Flipping A->B->A->B at 100% HP and bouncing attackerCount 2->1->2->1 must STILL trigger unstuck!
    // (Attacker count drops 2->1 only once at t=10s; subsequent 2->1 bounces never go below minAttackerCount=1.)
    bool triggered = false;
    for (std::uint32_t t = 0; t <= 200; t += 10)
    {
        in.nowSec = 5000 + t;
        in.targetGuid = ((t / 10) % 2 == 0) ? 1001ULL : 1002ULL;
        in.attackerCount = ((t / 10) % 2 == 0) ? 2u : 1u;
        auto dec = EvaluateCombatStuck(st, in);
        if (dec.action == CombatAction::Unstuck)
        {
            triggered = true;
            assert(std::strcmp(dec.reason, "no_combat_progress") == 0);
            break;
        }
    }
    assert(triggered);
}

static void TestIneligibleResetsCombatClockAndZeroLimitClamped()
{
    CombatProgressState st;
    CombatCheckInput in;
    in.inCombat = true;
    in.eligible = false;  // grouped
    in.stuckLimitSec = 0; // misconfigured 0 -> clamped to 60s
    in.noProgressLimitSec = 60;
    in.targetGuid = 555;
    in.targetHealthPct = 100.0f;
    in.attackerCount = 1;

    // Grouped in combat for 300s -> ineligible resets clocks.
    for (std::uint32_t t = 0; t <= 300; t += 10)
    {
        in.nowSec = 1000 + t;
        auto dec = EvaluateCombatStuck(st, in);
        assert(dec.action == CombatAction::None);
    }

    // Leave group mid-fight at t=310: must NOT trigger immediately, and stuckLimitSec=0 is clamped to >= 60s!
    in.eligible = true;
    for (std::uint32_t t = 310; t < 370; t += 10)
    {
        in.nowSec = 1000 + t;
        assert(EvaluateCombatStuck(st, in).action == CombatAction::None);
    }
    in.nowSec = 1370;
    assert(EvaluateCombatStuck(st, in).action == CombatAction::Unstuck);
}

static void TestTrueCombatLockAndCooldownSurvivesLogout()
{
    CombatProgressState st;
    CombatCheckInput in;
    in.inCombat = true;
    in.eligible = true;
    in.stuckLimitSec = 180;
    in.noProgressLimitSec = 90;
    in.cooldownSec = 600;
    in.targetGuid = 888;
    in.targetHealthPct = 100.0f;
    in.attackerCount = 1;

    for (std::uint32_t t = 0; t < 180; t += 10)
    {
        in.nowSec = 2000 + t;
        assert(EvaluateCombatStuck(st, in).action == CombatAction::None);
    }
    in.nowSec = 2180;
    auto dec = EvaluateCombatStuck(st, in);
    assert(dec.action == CombatAction::Unstuck);

    // Relog does NOT clear combat unstuck cooldown!
    ResetCombatClockOnLogout(st);
    for (std::uint32_t t = 0; t <= 200; t += 10)
    {
        in.nowSec = 2200 + t;
        assert(EvaluateCombatStuck(st, in).action == CombatAction::None);
    }
}

static void TestLegitimateStationaryStatesAndRelogGap()
{
    StationaryWatchState w;
    StationaryCheckInput in;
    in.mapId = 0;
    in.x = 100.0f;
    in.y = 200.0f;
    in.idleLimitSec = 900;

    // 1. Physical transport wait -> hard reset.
    in.nowSec = 1000;
    in.onTransport = true;
    assert(EvaluateStationaryUnstuck(w, in).action == StationaryAction::None);
    in.nowSec = 2500;
    assert(EvaluateStationaryUnstuck(w, in).action == StationaryAction::None);
    in.onTransport = false;

    // 2. Idle group / owner group -> hard reset.
    in.grouped = true;
    in.nowSec = 4000;
    assert(EvaluateStationaryUnstuck(w, in).action == StationaryAction::None);
    in.grouped = false;

    // 3. Relog / session gap: sample at t=5000, then offline until t=8000 -> resets clock, NO teleport!
    in.nowSec = 5000;
    assert(EvaluateStationaryUnstuck(w, in).action == StationaryAction::None);
    in.nowSec = 8000;
    auto gapDec = EvaluateStationaryUnstuck(w, in);
    assert(gapDec.action == StationaryAction::None && std::strcmp(gapDec.reason, "session_gap_reset") == 0);
}

static void TestStrayCastDuringStage1DoesNotResetEscalation()
{
    StationaryWatchState w;
    StationaryCheckInput in;
    in.mapId = 0;
    in.x = 50.0f;
    in.y = 60.0f;
    in.idleLimitSec = 180;
    in.softGraceSec = 60;

    // Reach Stage 1 SoftReset at t=180s (ticks every 10s).
    for (std::uint32_t t = 0; t < 180; t += 10)
    {
        in.nowSec = 10000 + t;
        assert(EvaluateStationaryUnstuck(w, in).action == StationaryAction::None);
    }
    in.nowSec = 10180;
    assert(EvaluateStationaryUnstuck(w, in).action == StationaryAction::SoftReset);
    assert(w.stage == 1);

    // Stray self-buff cast lands on tick t=200s -> pauses clock by 10s, MUST KEEP stage == 1!
    in.nowSec = 10190;
    assert(EvaluateStationaryUnstuck(w, in).action == StationaryAction::None);
    in.nowSec = 10200;
    in.isCasting = true;
    auto castDec = EvaluateStationaryUnstuck(w, in);
    assert(castDec.action == StationaryAction::None && std::strcmp(castDec.reason, "exempt_paused") == 0);
    assert(w.stage == 1);
    in.isCasting = false;

    // 60s of non-paused grace after SoftReset (at t=250s = 180 + 60 + 10s paused) -> EmergencyTeleport!
    for (std::uint32_t t = 210; t < 250; t += 10)
    {
        in.nowSec = 10000 + t;
        assert(EvaluateStationaryUnstuck(w, in).action == StationaryAction::None);
    }
    in.nowSec = 10250;
    assert(EvaluateStationaryUnstuck(w, in).action == StationaryAction::EmergencyTeleport);
}

static void TestExemptTimeCapBreaksStuckCraftOrInnState()
{
    StationaryWatchState w;
    StationaryCheckInput in;
    in.mapId = 0;
    in.x = 10.0f;
    in.y = 10.0f;
    in.idleLimitSec = 180; // exemptCap = 360s
    in.softGraceSec = 60;
    in.legitStationaryDuty = true;

    // Even if legitStationaryDuty stays stuck true forever without moving, after 2*idleLimit + idleLimit = 540s
    // it MUST break out with SoftReset, and 60s later EmergencyTeleport!
    bool sawSoft = false;
    bool sawTp = false;
    for (std::uint32_t t = 0; t <= 700; t += 10)
    {
        in.nowSec = 20000 + t;
        auto d = EvaluateStationaryUnstuck(w, in);
        if (d.action == StationaryAction::SoftReset)
            sawSoft = true;
        if (d.action == StationaryAction::EmergencyTeleport)
        {
            sawTp = true;
            break;
        }
    }
    assert(sawSoft && sawTp);
}

static void TestSmallOscillationDoesNotResetAnchor()
{
    StationaryWatchState w;
    StationaryCheckInput in;
    in.mapId = 0;
    in.idleLimitSec = 180;
    in.softGraceSec = 60;

    // Bouncing back and forth 6 yards (< 12yd anchor radius) must NOT reset the stuck watchdog!
    bool sawSoft = false;
    for (std::uint32_t t = 0; t <= 200; t += 10)
    {
        in.nowSec = 30000 + t;
        in.x = ((t / 10) % 2 == 0) ? 100.0f : 106.0f;
        in.y = 200.0f;
        if (EvaluateStationaryUnstuck(w, in).action == StationaryAction::SoftReset)
        {
            sawSoft = true;
            break;
        }
    }
    assert(sawSoft);
}

static void TestHourlyTeleportCapSurvivesRelogAndBackwardClockSafe()
{
    StationaryWatchState w;
    StationaryCheckInput in;
    in.mapId = 0;
    in.x = 10.0f;
    in.y = 20.0f;
    in.idleLimitSec = 180;
    in.softGraceSec = 60;
    in.teleportCooldownSec = 300;

    std::uint32_t now = 40000;
    int teleports = 0;
    int loopGuards = 0;
    for (int cycle = 0; cycle < 5; ++cycle)
    {
        // Simulate relog between cycles: hourly teleport history MUST survive!
        if (cycle == 2)
            ResetStationaryClockOnLogout(w);

        for (std::uint32_t dt = 0; dt <= 360; dt += 10)
        {
            now += 10;
            in.nowSec = now;
            auto d = EvaluateStationaryUnstuck(w, in);
            if (d.action == StationaryAction::EmergencyTeleport)
                ++teleports;
            if (d.action == StationaryAction::LoopGuardSoftReset)
                ++loopGuards;
        }
    }
    assert(teleports == static_cast<int>(MAX_TELEPORTS_PER_HOUR));
    assert(loopGuards >= 1);

    // Backward clock guard: lastTeleportSec in the future must NOT underflow and trigger teleport.
    StationaryWatchState w2;
    w2.lastTeleportSec = 999999;
    StationaryCheckInput in2 = in;
    in2.nowSec = 50000;
    for (std::uint32_t dt = 0; dt <= 300; dt += 10)
    {
        in2.nowSec = 50000 + dt;
        assert(EvaluateStationaryUnstuck(w2, in2).action != StationaryAction::EmergencyTeleport);
    }
}

int main()
{
    TestLongProductiveEliteFightNotInterrupted();
    TestTargetFlippingAndEvadeBounceDoNotFakeProgress();
    TestIneligibleResetsCombatClockAndZeroLimitClamped();
    TestTrueCombatLockAndCooldownSurvivesLogout();
    TestLegitimateStationaryStatesAndRelogGap();
    TestStrayCastDuringStage1DoesNotResetEscalation();
    TestExemptTimeCapBreaksStuckCraftOrInnState();
    TestSmallOscillationDoesNotResetAnchor();
    TestHourlyTeleportCapSurvivesRelogAndBackwardClockSafe();
    std::cout << "ALL_ISSUE43_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue43UnstuckRecovery(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_unstuck_recovery_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue43.cpp"
            exe = pathlib.Path(td) / "test_issue43"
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
            self.assertIn("ALL_ISSUE43_TESTS_PASSED", run.stdout)

    def test_wiring_in_bot_mgr_and_playerbots(self) -> None:
        mgr_h = MGR_H.read_text(encoding="utf-8")
        mgr_cpp = MGR_CPP.read_text(encoding="utf-8")
        pb_cpp = PLAYERBOTS_CPP.read_text(encoding="utf-8")

        self.assertIn('#include "CompanionUnstuckLogic.h"', mgr_h)
        self.assertIn("void OnCompanionLogout(uint32 lowGuid);", mgr_h)
        self.assertIn("_idleUnstuckSeconds", mgr_h)
        self.assertIn("CompanionUnstuckLogic::EvaluateCombatStuck(", mgr_cpp)
        self.assertIn("CompanionUnstuckLogic::EvaluateStationaryUnstuck(", mgr_cpp)
        self.assertIn("ResetCombatClockOnLogout(", mgr_cpp)
        self.assertIn("ResetStationaryClockOnLogout(", mgr_cpp)
        self.assertIn("stage=soft-reset", mgr_cpp)
        self.assertIn("stage=loop-guard-soft-reset", mgr_cpp)
        self.assertIn("stage=teleport", mgr_cpp)
        self.assertNotIn('activeDuty == "travel"', mgr_cpp)
        self.assertIn("sCompanionBotMgr.OnCompanionLogout(", pb_cpp)


if __name__ == "__main__":
    unittest.main()
