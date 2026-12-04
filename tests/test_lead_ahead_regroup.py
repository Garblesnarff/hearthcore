"""Native C++17 tests for ahead-DPS regroup deadlock fix in GroupMemberBehind (#17 live pilot)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = REPO_ROOT / "mod-playerbots-companions" / "src" / "Bot"
LEAD_CPP = REPO_ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp"

CPP_HARNESS = r"""
#include "CompanionPullReadinessLogic.h"

#include <cassert>
#include <iostream>
#include <limits>

using namespace CompanionPullReadinessLogic;

int main()
{
    // Living non-healer, non-owner DPS strictly closer to target than tank -> ahead, NOT behind!
    assert(IsMemberAheadTowardTarget(false, false, true, 15.0f, 200.0f));
    assert(IsMemberAheadTowardTarget(false, false, true, 89.9f, 100.0f));
    // Within margin or further from target than tank -> behind (must wait!)
    assert(!IsMemberAheadTowardTarget(false, false, true, 90.0f, 100.0f));
    assert(!IsMemberAheadTowardTarget(false, false, true, 120.0f, 100.0f));
    // Healer, owner, or dead member -> NEVER waived (tank must always wait for them!)
    assert(!IsMemberAheadTowardTarget(true, false, true, 15.0f, 200.0f));
    assert(!IsMemberAheadTowardTarget(false, true, true, 15.0f, 200.0f));
    assert(!IsMemberAheadTowardTarget(false, false, false, 15.0f, 200.0f));
    // Negative / NaN distances -> fail closed (false)
    assert(!IsMemberAheadTowardTarget(false, false, true, -1.0f, 200.0f));
    assert(!IsMemberAheadTowardTarget(false, false, true, std::numeric_limits<float>::quiet_NaN(), 200.0f));
    std::cout << "LEAD_AHEAD_REGROUP_PASS\n";
    return 0;
}
"""


class TestLeadAheadRegroup(unittest.TestCase):
    def test_native_cpp17_logic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "test_ahead.cpp"
            exe = Path(tmp) / "test_ahead"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            comp = subprocess.run(
                ["g++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", f"-I{BOT_DIR}", str(src), "-o", str(exe)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(comp.returncode, 0, comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("LEAD_AHEAD_REGROUP_PASS", run.stdout)

    def test_wiring_in_lead_strategy(self) -> None:
        lead = LEAD_CPP.read_text(encoding="utf-8")
        self.assertIn("IsMemberAheadTowardTarget", lead)
        self.assertIn("GroupMemberBehind(bot, target)", lead)


if __name__ == "__main__":
    unittest.main()
