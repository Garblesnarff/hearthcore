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
using namespace CompanionPullReadinessLogic;

int main() {
    // --- ShouldRejectFarPullPath ---
    // 1. PATHFIND_NOPATH always rejected (coop or owner-led)
    assert(ShouldRejectFarPullPath(false, true, true, false, 0.0f));
    assert(ShouldRejectFarPullPath(true, false, true, false, 0.0f));

    // 2. Bot-only coop: PATHFIND_INCOMPLETE + |dz| > 8 yd (e.g. tank at z=-15, Shipbuilder at z=28 -> dz=43.5) -> REJECT
    assert(ShouldRejectFarPullPath(false, true, false, true, 43.5f));
    assert(ShouldRejectFarPullPath(false, true, false, true, -28.7f));
    assert(ShouldRejectFarPullPath(false, true, false, true, 8.1f));

    // 3. Bot-only coop: PATHFIND_INCOMPLETE on same floor (|dz| <= 8.0 yd) -> allow
    assert(!ShouldRejectFarPullPath(false, true, false, true, 8.0f));
    assert(!ShouldRejectFarPullPath(false, true, false, true, 2.5f));

    // 4. Bot-only coop: complete path even across levels -> allow (valid ramp path)
    assert(!ShouldRejectFarPullPath(false, true, false, false, 28.7f));

    // 5. Owner-led or non-authorized coop -> ZERO effect on incomplete paths
    assert(!ShouldRejectFarPullPath(true, false, false, true, 43.5f));
    assert(!ShouldRejectFarPullPath(false, false, false, true, 43.5f));

    // --- ShouldAbortPullInWater ---
    // 6. Bot-only coop tank in water targeting elevated deck mob (|dz| > 6 yd) -> abort pull (return to waypoint)
    assert(ShouldAbortPullInWater(false, true, true, 28.7f));
    assert(ShouldAbortPullInWater(false, true, true, 6.1f));
    assert(ShouldAbortPullInWater(false, true, true, -10.0f));

    // 7. In water targeting mob at water level (|dz| <= 6 yd) -> allow
    assert(!ShouldAbortPullInWater(false, true, true, 6.0f));
    assert(!ShouldAbortPullInWater(false, true, true, 1.5f));

    // 8. Not in water -> allow
    assert(!ShouldAbortPullInWater(false, true, false, 28.7f));

    // 9. Owner-led or non-authorized coop -> ZERO effect
    assert(!ShouldAbortPullInWater(true, false, true, 28.7f));
    assert(!ShouldAbortPullInWater(false, false, true, 28.7f));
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
        self.assertIn("PATHFIND_INCOMPLETE", lead)
        self.assertIn("coop_dz_nopath_drop", lead)
        self.assertIn("water_dz_skip", lead)


if __name__ == "__main__":
    unittest.main()
