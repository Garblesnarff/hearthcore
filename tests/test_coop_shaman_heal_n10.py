"""Compiled C++17 unit tests & wiring checks for #336 N10 (bot-only coop Resto Shaman heal priority + Tremor Totem)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCoopShamanHealN10(unittest.TestCase):
    def test_compiled_shaman_heal_and_tremor_logic(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

int main() {
    // 1. Flee (39.0) + party critical health both active:
    //    - bot-only coop Resto Shaman -> heal wins (42.0 > flee 39.0 and > stoneclaw 40.0, stays < cleanse 52.0)
    //    - owner-led -> stock order (24.0 < flee 39.0, overrideActive=false)
    {
        auto coop = EvaluateCoopShamanHealPriority(false, true, true, true, false);
        assert(coop.overrideActive);
        assert(coop.criticalHealPrio > SHAMAN_STOCK_FLEE_PRIO);
        assert(coop.criticalHealPrio > SHAMAN_STOCK_STONECLAW_PRIO);
        assert(coop.criticalHealPrio < 52.0f);  // cleanse spirit untouched

        auto own = EvaluateCoopShamanHealPriority(true, true, true, true, false);
        assert(!own.overrideActive);
        assert(own.criticalHealPrio == SHAMAN_STOCK_CRITICAL_HEAL_PRIO);
        assert(own.criticalHealPrio < SHAMAN_STOCK_FLEE_PRIO);
    }

    // 2. Flee (39.0) + party low health both active:
    //    - bot-only coop -> low heal (41.0) wins over flee (39.0) and stoneclaw (40.0)
    //    - owner-led -> stock order (18.0 < 39.0)
    {
        auto coop = EvaluateCoopShamanHealPriority(false, true, true, false, true);
        assert(coop.overrideActive);
        assert(coop.lowHealPrio > SHAMAN_STOCK_FLEE_PRIO);
        assert(coop.lowHealPrio > SHAMAN_STOCK_STONECLAW_PRIO);

        auto own = EvaluateCoopShamanHealPriority(true, true, true, false, true);
        assert(!own.overrideActive);
        assert(own.lowHealPrio == SHAMAN_STOCK_LOW_HEAL_PRIO);
        assert(own.lowHealPrio < SHAMAN_STOCK_FLEE_PRIO);
    }

    // 3. Non-resto / non-coop / neither crit nor low -> no override
    {
        assert(!EvaluateCoopShamanHealPriority(false, false, true, true, true).overrideActive);
        assert(!EvaluateCoopShamanHealPriority(false, true, false, true, true).overrideActive);
        assert(!EvaluateCoopShamanHealPriority(false, true, true, false, false).overrideActive);
    }

    // 4. Tremor Totem: fear aura on member, no tremor up, in combat, knows tremor, spell ready -> true
    {
        assert(ShouldCastCoopTremorTotem(false, true, true, true, false, true, true));
        // On cooldown (spellReady=false) -> false
        assert(!ShouldCastCoopTremorTotem(false, true, true, true, false, false, true));
        // Tremor already up -> false
        assert(!ShouldCastCoopTremorTotem(false, true, true, true, true, true, true));
        // Out of combat -> false
        assert(!ShouldCastCoopTremorTotem(false, true, false, true, false, true, true));
        // No fear aura -> false
        assert(!ShouldCastCoopTremorTotem(false, true, true, true, false, true, false));
        // Does not know Tremor Totem -> false
        assert(!ShouldCastCoopTremorTotem(false, true, true, false, false, true, true));
        // Owner-led -> false (never fires)
        assert(!ShouldCastCoopTremorTotem(true, true, true, true, false, true, true));
        // Not in authorized coop group -> false
        assert(!ShouldCastCoopTremorTotem(false, false, true, true, false, true, true));
    }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_n10.cpp"
            exe = Path(tmp) / "t_n10"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_n10_wiring(self) -> None:
        cls = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionClassStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("EvaluateCoopShamanHealPriority(", cls)
        self.assertIn("ShouldCastCoopTremorTotem(", cls)
        self.assertIn("sPlayerbotAIConfig.criticalHealth", cls)
        self.assertIn("sPlayerbotAIConfig.lowHealth", cls)
        self.assertIn("SPELL_AURA_MOD_FEAR", cls)
        self.assertIn("coop_heal spell=", cls)
        self.assertIn("coop_tremor_totem result=", cls)
        self.assertIn("gCoopHealLogAt.erase(lowGuid)", cls)
        self.assertIn("case CLASS_SHAMAN:", cls)
        self.assertIn("companion coop shaman critical heal", cls)
        self.assertIn("companion coop shaman low heal", cls)
        self.assertIn("companion coop tremor totem", cls)


if __name__ == "__main__":
    unittest.main()
