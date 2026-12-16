"""Compiled C++17 unit tests & wiring checks for #324 D9 (under-ship water / incomplete cross-level path stall)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCoopUnderShipStall(unittest.TestCase):
    def test_compiled_d9_logic(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include "CompanionPullReadinessLogic.h"
#include "CompanionCoopLifecycleLogic.h"
using namespace CompanionPullReadinessLogic;
using namespace CompanionCoopLifecycle;

int main() {
    // --- ShouldRejectFarPullPath ---
    assert(ShouldRejectFarPullPath(false, true, true, false, 0.0f));
    assert(ShouldRejectFarPullPath(true, false, true, false, 0.0f));
    assert(ShouldRejectFarPullPath(false, true, false, true, 43.5f));
    assert(ShouldRejectFarPullPath(false, true, false, true, -28.7f));
    assert(ShouldRejectFarPullPath(false, true, false, true, 8.1f));
    assert(!ShouldRejectFarPullPath(false, true, false, true, 8.0f));
    assert(!ShouldRejectFarPullPath(false, true, false, true, 2.5f));
    assert(!ShouldRejectFarPullPath(false, true, false, false, 28.7f));
    assert(!ShouldRejectFarPullPath(true, false, false, true, 43.5f));
    assert(!ShouldRejectFarPullPath(false, false, false, true, 43.5f));

    // --- ShouldAbortPullInWater (incl. INCOMPLETE + water together) ---
    assert(ShouldAbortPullInWater(false, true, true, 28.7f));
    assert(ShouldAbortPullInWater(false, true, true, 6.1f));
    assert(ShouldAbortPullInWater(false, true, true, -10.0f));
    assert(!ShouldAbortPullInWater(false, true, true, 6.0f));
    assert(!ShouldAbortPullInWater(false, true, true, 1.5f));
    assert(!ShouldAbortPullInWater(false, true, false, 28.7f));
    assert(!ShouldAbortPullInWater(true, false, true, 28.7f));
    assert(!ShouldAbortPullInWater(false, false, true, 28.7f));

    // Combined: tank in water AND PATHFIND_INCOMPLETE on deck mob -> both reject
    assert(ShouldAbortPullInWater(false, true, true, 43.5f) &&
           ShouldRejectFarPullPath(false, true, false, true, 43.5f));

    // --- ShouldBypassHoldForWaterOrElevation ---
    // Tank in water -> bypass holds even if waypoint dz is small
    assert(ShouldBypassHoldForWaterOrElevation(false, true, true, true, 2.0f));
    assert(ShouldBypassHoldForWaterOrElevation(false, true, true, false, 0.0f));
    // Not in water, but waypoint |dz| > 8 yd -> bypass holds
    assert(ShouldBypassHoldForWaterOrElevation(false, true, false, true, 15.0f));
    assert(ShouldBypassHoldForWaterOrElevation(false, true, false, true, -8.1f));
    // Not in water and waypoint |dz| <= 8.0 yd -> normal holds apply
    assert(!ShouldBypassHoldForWaterOrElevation(false, true, false, true, 8.0f));
    assert(!ShouldBypassHoldForWaterOrElevation(false, true, false, false, 30.0f));
    // Owner-led / non-coop -> never bypass
    assert(!ShouldBypassHoldForWaterOrElevation(true, false, true, true, 30.0f));
    assert(!ShouldBypassHoldForWaterOrElevation(false, false, true, true, 30.0f));

    // --- ShouldAbortCoopTankStuckWater ---
    // Water bound: 29.9s false, 30.0s true
    assert(!ShouldAbortCoopTankStuckWater(false, true, true, true, 29999, 0));
    assert(ShouldAbortCoopTankStuckWater(false, true, true, true, 30000, 0));
    // No-progress bound: 44.9s false, 45.0s true
    assert(!ShouldAbortCoopTankStuckWater(false, true, true, false, 0, 44999));
    assert(ShouldAbortCoopTankStuckWater(false, true, true, false, 0, 45000));
    // Owner-led / non-coop / non-dungeon -> never abort
    assert(!ShouldAbortCoopTankStuckWater(true, false, true, true, 60000, 60000));
    assert(!ShouldAbortCoopTankStuckWater(false, false, true, true, 60000, 60000));
    assert(!ShouldAbortCoopTankStuckWater(false, true, false, true, 60000, 60000));

    // --- LifecycleController::RequestAbort ---
    LifecycleController ctrl;
    ctrl.RegisterOrRefreshRun(83, 1, 36, 1000, true);
    assert(ctrl.RequestAbort(1, "coop_tank_stuck_water", 1050));
    auto const* rec = ctrl.GetRun(83);
    assert(rec != nullptr);
    assert(rec->phase == RunPhase::AbortedExitPending);
    assert(rec->abortReason == "coop_tank_stuck_water");
    assert(rec->terminalEnteredAt == 1050);
    // Second RequestAbort is a safe no-op
    assert(!ctrl.RequestAbort(1, "other", 1060));
    assert(rec->abortReason == "coop_tank_stuck_water");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_d9.cpp"
            exe = Path(tmp) / "t_d9"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_d9_wiring(self) -> None:
        lead = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("ShouldRejectFarPullPath(", lead)
        self.assertIn("ShouldAbortPullInWater(", lead)
        self.assertIn("ShouldBypassHoldForWaterOrElevation(", lead)
        self.assertIn("ShouldAbortCoopTankStuckWater(", lead)
        self.assertIn("!SkullHasPath(bot, unit)", lead)
        self.assertIn("coop_dz_nopath_drop target={} entry={} pathType=", lead)
        self.assertIn("coop_water_pull_drop target={} entry=", lead)
        self.assertIn('CompanionBrain::AbortCoopRun(bot, "coop_tank_stuck_water")', lead)
        self.assertIn("inWater={}", lead)
        self.assertIn("gCoopWaterRecovery.erase(lowGuid)", lead)


if __name__ == "__main__":
    unittest.main()
