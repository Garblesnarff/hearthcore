"""Issue #41: repair visits are judged by durability and money before and after, not by the native calls returning."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

BOT = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src" / "Bot"

HARNESS = r"""
#include <cstdio>
#include "CompanionRepairLogic.h"
#define CHECK(e) if (!(e)) { std::printf("FAIL line %d: %s\n", __LINE__, #e); return 1; }
using namespace CompanionRepair;
int main()
{
    // invalid vendor / failed interaction
    CHECK(Classify(false, 50, 50) == Outcome::InteractionFailed && !IsProgress(Outcome::InteractionFailed));
    // already repaired: nothing to do is a success, and not a stall
    CHECK(Classify(true, 0, 0) == Outcome::AlreadyRepaired && IsProgress(Outcome::AlreadyRepaired));
    // full repair
    CHECK(Classify(true, 120, 0) == Outcome::Full && IsProgress(Outcome::Full));
    // partial funds: some durability came back
    CHECK(Classify(true, 120, 40) == Outcome::Partial && IsProgress(Outcome::Partial));
    // zero funds / fully damaged items and nothing restored: not progress
    CHECK(Classify(true, 300, 300) == Outcome::Stalled && !IsProgress(Outcome::Stalled));
    CHECK(LikelyInsufficientFunds(Outcome::Stalled, 0, 0));
    CHECK(LikelyInsufficientFunds(Outcome::Partial, 40, 40));
    CHECK(!LikelyInsufficientFunds(Outcome::Full, 500, 100));
    CHECK(!LikelyInsufficientFunds(Outcome::Partial, 500, 100));  // money was spent: not a funds stall
    // a stall is recorded only for Stalled; a success clears it
    CHECK(Record(Outcome::Stalled, 1000, 20).active && Record(Outcome::Stalled, 1000, 20).moneyAtStall == 20);
    CHECK(!Record(Outcome::Full, 1000, 20).active && !Record(Outcome::Partial, 1000, 20).active);
    CHECK(!Record(Outcome::InteractionFailed, 1000, 20).active);
    // no stall: repair is always allowed (urgent repair preserved)
    CHECK(MayRepair(Stall{}, 5, 0));
    // stalled with no income and no time passed: repair stays blocked, no loop
    Stall s = Record(Outcome::Stalled, 1000, 20);
    CHECK(!MayRepair(s, 1000, 20) && !MayRepair(s, 1500, 119));
    // the purse grew enough: allowed again; one copper is not enough
    CHECK(MayRepair(s, 1500, 120) && !MayRepair(s, 1500, 21));
    // time passed: allowed again for a bounded retry
    CHECK(!MayRepair(s, 1000 + RETRY_SECONDS - 1, 20) && MayRepair(s, 1000 + RETRY_SECONDS, 20));
    // money below the stall level (spent elsewhere) and clock going back never underflow
    CHECK(!MayRepair(s, 900, 5));
    return 0;
}
"""


class RepairOutcomeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(
                ["g++", "-std=c++17", "-DNDEBUG", "-Wall", "-Wextra", "-Werror", f"-I{BOT}", str(src), "-o", str(exe)],
                capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout)

    def test_duty_uses_the_outcome_rules(self):
        duty = (BOT / "CompanionDuty.cpp").read_text()
        self.assertIn('#include "CompanionRepairLogic.h"', duty)
        self.assertIn("CompanionRepair::Classify(true, missingBefore, missingAfter)", duty)
        self.assertIn("return CompanionRepair::IsProgress(outcome);", duty)
        # the old unconditional success is gone
        repair_at = duty[duty.index("bool RepairAt("):duty.index("// True while a far walk")]
        self.assertNotIn("    return true;\n}", repair_at)
        # both the normal and the urgent repair need are blocked while a stall stands
        self.assertIn("CompanionRepair::MayRepair(stall, NowSec(), bot->GetMoney())", duty)
        evaluate = duty[duty.index("bool const urgentRepair") if "bool const urgentRepair" in duty else duty.index("bool urgentRepair"):]
        self.assertLess(evaluate.index("urgentRepair = false;"), evaluate.index("Candidate* urgent ="))
        # no currency is injected
        self.assertNotIn("ModifyMoney(+", repair_at)
        self.assertNotIn("SetMoney(", repair_at)


if __name__ == "__main__":
    unittest.main()
