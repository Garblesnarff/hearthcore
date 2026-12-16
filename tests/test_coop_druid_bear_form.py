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
#include "CompanionTankPullLogic.h"
using namespace CompanionPullReadinessLogic;

int main() {
    // 1. Bot-only coop druid in dungeon, caster form, alive, not mounted/drinking/eating/casting -> SHIFT!
    assert(ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, false, true, false, false, false, false));

    // 2. Already in Bear/Dire Bear Form -> no-op
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, true, true, false, false, false, false));

    // 3. Drinking, eating, casting (e.g. rez), mounted, or dead -> do not interrupt
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, false, true, false, true, false, false));
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, false, true, false, false, true, false));
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, false, true, false, false, false, true));
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, false, true, true, false, false, false));
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, false, false, false, false, false, false));

    // 4. Non-druid -> no-op
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, true, false, false, true, false, false, false, false));

    // 5. Owner-led group / non-authorized coop / outside dungeon -> ZERO effect
    assert(!ShouldCoopDruidShiftBearBeforeLead(true, false, true, true, false, true, false, false, false, false));
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, false, true, true, false, true, false, false, false, false));
    assert(!ShouldCoopDruidShiftBearBeforeLead(false, true, false, true, false, true, false, false, false, false));

    // 6. #333 Fix 1: strip recorded cooldown before strip -> cast fails -> no second strip for 10 s
    assert(CompanionTankPullLogic::CanAttemptPrePullBuff(0, false, 1000));
    assert(!CompanionTankPullLogic::CanAttemptPrePullBuff(1000, true, 1000));
    assert(!CompanionTankPullLogic::CanAttemptPrePullBuff(1000, true, 10999));
    assert(CompanionTankPullLogic::CanAttemptPrePullBuff(1000, true, 11000));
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
        self.assertIn("ownerGrouped, authCoop, inDungeon, isDruid, inBear", lead)
        self.assertIn("IsDrinking(bot)", lead)
        self.assertIn("SPELL_AURA_MOD_REGEN", lead)
        self.assertIn("isEating, isCasting", lead)
        self.assertIn("bool const coopOnly =", lead)
        self.assertIn("HasGlobalCooldown(buffInfo)", lead)
        self.assertIn("coop_bear_form_shift before_lead", lead)
        self.assertIn("gBearShiftLogAt.erase(lowGuid)", lead)
        self.assertLess(lead.index("ShouldCoopDruidShiftBearBeforeLead("), lead.index("Unit* attacker = CoopGroupAttacker(botAI)"))
        # All three pre-pull buff changes sit under coopOnly guard; cooldown recorded before strip
        coop_idx = lead.index("bool const coopOnly =")
        buff_block = lead[coop_idx:]
        self.assertIn("HasGlobalCooldown(buffInfo)", buff_block)
        self.assertLess(
            buff_block.index("lastBuffAttemptMs[buffKey] = nowMs;"),
            buff_block.index("bot->RemoveAurasByType(SPELL_AURA_MOD_SHAPESHIFT);"),
        )


if __name__ == "__main__":
    unittest.main()
