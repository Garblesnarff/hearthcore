"""Compiled C++17 unit tests & wiring checks for #324 D11 (bot-only coop druid Bear Form before lead)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCoopDruidBearForm(unittest.TestCase):
    def test_compiled_d11_logic(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

int main() {
    // 1. Bot-only coop druid in dungeon, caster form, alive, not mounted, not drinking -> SHIFT!
    assert(ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, false, true, false, false));

    // 2. Already in Bear/Dire Bear Form -> no-op
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, true, true, false, false));

    // 3. Drinking or mounted or dead -> do not interrupt
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, false, true, false, true));
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, false, true, true, false));
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, false, false, false, false));

    // 4. Non-druid -> no-op
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, false, false, true, false, false));

    // 5. Owner-led group / non-authorized coop / outside dungeon -> ZERO effect
    assert(!ShouldCoopDruidShiftBearBeforeLead(true, false, true, true, false, true, false, false));
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, false, true, true, false, true, false, false));
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, false, true, false, true, false, false));
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_d11.cpp"
            exe = Path(tmp) / "t_d11"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_d11_wiring(self) -> None:
        lead = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("ShouldCoopDruidShiftBearBeforeLead(", lead)
        self.assertIn("coop_bear_form_shift before_lead", lead)
        self.assertIn("gBearShiftLogAt.erase(lowGuid)", lead)
        # Must run BEFORE CoopGroupAttacker so coop_engage never enters combat in caster form
        self.assertLess(lead.index("ShouldCoopDruidShiftBearBeforeLead("), lead.index("Unit* attacker = CoopGroupAttacker(botAI)"))


if __name__ == "__main__":
    unittest.main()
