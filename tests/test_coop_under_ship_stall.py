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

static CoopWaterRecoveryInput BaseWaterIn(uint32_t nowMs) {
    CoopWaterRecoveryInput in;
    in.isGroupedWithOwner = false;
    in.inAuthorizedCoopGroup = true;
    in.inDungeon = true;
    in.inCombat = false;
    in.inHold = false;
    in.botInWater = true;
    in.instanceId = 1;
    in.nowMs = nowMs;
    in.wpX = -113.0f; in.wpY = -812.0f; in.wpZ = 30.2f;
    in.wpDist = 40.0f;
    return in;
}

int main() {
    // --- ShouldRejectFarPullPath & ShouldAbortPullInWater ---
    assert(ShouldRejectFarPullPath(false, true, true, false, 0.0f));
    assert(ShouldRejectFarPullPath(true, false, true, false, 0.0f));
    assert(ShouldRejectFarPullPath(false, true, false, true, 43.5f));
    assert(ShouldRejectFarPullPath(false, true, false, true, -28.7f));
    assert(ShouldRejectFarPullPath(false, true, false, true, 8.1f));
    assert(!ShouldRejectFarPullPath(false, true, false, true, 8.0f));
    assert(!ShouldRejectFarPullPath(false, true, false, false, 28.7f));
    assert(!ShouldRejectFarPullPath(true, false, false, true, 43.5f));
    assert(ShouldAbortPullInWater(false, true, true, 28.7f));
    assert(ShouldAbortPullInWater(false, true, true, 6.1f));
    assert(!ShouldAbortPullInWater(false, true, true, 6.0f));
    assert(!ShouldAbortPullInWater(false, true, false, 28.7f));
    assert(!ShouldAbortPullInWater(true, false, true, 28.7f));

    // --- ShouldBypassHoldForWater (water ONLY; never dry ramps like Ship Ramp 9.2 or Foundry 16.7) ---
    assert(ShouldBypassHoldForWater(false, true, true));
    assert(!ShouldBypassHoldForWater(false, true, false));
    assert(!ShouldBypassHoldForWater(true, false, true));
    assert(!ShouldBypassHoldForWater(false, false, true));

    // --- UpdateCoopWaterRecovery state machine ---
    // 1. Continuous in water: 29.9s false, 30.0s true (fires once only)
    {
        CoopWaterRecoveryState st;
        for (uint32_t t = 1000; t <= 30000; t += 5000) {
            auto r = UpdateCoopWaterRecovery(st, BaseWaterIn(t));
            assert(!r.shouldAbort);
        }
        auto r = UpdateCoopWaterRecovery(st, BaseWaterIn(31000));
        assert(r.shouldAbort && r.inWaterMs == 30000);
        // Second call does not fire again
        auto r2 = UpdateCoopWaterRecovery(st, BaseWaterIn(36000));
        assert(!r2.shouldAbort);
    }
    // 2. Paused/reset in combat: 20s in water -> combat -> 20s more in water -> NO abort
    {
        CoopWaterRecoveryState st;
        assert(!UpdateCoopWaterRecovery(st, BaseWaterIn(1000)).shouldAbort);
        assert(!UpdateCoopWaterRecovery(st, BaseWaterIn(11000)).shouldAbort);
        assert(!UpdateCoopWaterRecovery(st, BaseWaterIn(21000)).shouldAbort);
        auto c = BaseWaterIn(22000); c.inCombat = true;
        assert(!UpdateCoopWaterRecovery(st, c).shouldAbort);
        assert(!UpdateCoopWaterRecovery(st, BaseWaterIn(25000)).shouldAbort);
        assert(!UpdateCoopWaterRecovery(st, BaseWaterIn(35000)).shouldAbort);
        assert(!UpdateCoopWaterRecovery(st, BaseWaterIn(45000)).shouldAbort);
    }
    // 3. Reset after >10s gap (e.g. pull/fight skipped waypoint branch): 10s swim, 60s gap, back in water -> NO instant abort
    {
        CoopWaterRecoveryState st;
        assert(!UpdateCoopWaterRecovery(st, BaseWaterIn(1000)).shouldAbort);
        assert(!UpdateCoopWaterRecovery(st, BaseWaterIn(6000)).shouldAbort);
        auto r = UpdateCoopWaterRecovery(st, BaseWaterIn(66000)); // 60s gap!
        assert(!r.shouldAbort && r.inWaterMs == 0);
    }
    // 4. Dry ramp (Ship Ramp Lower -> Upper dz=9.2) with a 60s fight: botInWater=false -> NEVER arms or aborts!
    {
        CoopWaterRecoveryState st;
        for (uint32_t t = 1000; t <= 70000; t += 5000) {
            auto dry = BaseWaterIn(t);
            dry.botInWater = false;
            auto r = UpdateCoopWaterRecovery(st, dry);
            assert(!r.shouldAbort && r.inWaterMs == 0 && r.noWpProgressMs == 0);
        }
    }
    // 5. Owner-led group -> never aborts
    {
        CoopWaterRecoveryState st;
        for (uint32_t t = 1000; t <= 50000; t += 5000) {
            auto own = BaseWaterIn(t);
            own.isGroupedWithOwner = true;
            assert(!UpdateCoopWaterRecovery(st, own).shouldAbort);
        }
    }
    // 6. LifecycleController::RequestAbort
    {
        LifecycleController ctrl;
        ctrl.RegisterOrRefreshRun(83, 1, 36, 1000, true);
        assert(ctrl.RequestAbort(1, "coop_tank_stuck_water", 1050));
        auto const* rec = ctrl.GetRun(83);
        assert(rec && rec->phase == RunPhase::AbortedExitPending && rec->abortReason == "coop_tank_stuck_water");
        assert(!ctrl.RequestAbort(1, "other", 1060));
    }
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
        self.assertIn("ShouldBypassHoldForWater(", lead)
        self.assertIn("UpdateCoopWaterRecovery(", lead)
        self.assertIn("coopDropSkull", lead)
        self.assertIn("coop_dz_nopath_drop target={} entry={} pathType=", lead)
        self.assertIn("coop_water_pull_drop where={} target={} entry=", lead)
        self.assertIn('CompanionBrain::AbortCoopRun(bot, "coop_tank_stuck_water")', lead)
        self.assertIn("inWater={}", lead)
        self.assertIn("gCoopWaterRecovery.erase(lowGuid)", lead)


if __name__ == "__main__":
    unittest.main()
