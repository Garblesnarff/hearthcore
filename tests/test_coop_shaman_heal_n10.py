"""Compiled C++17 unit tests & wiring checks for #336 N10 (bot-only coop Resto Shaman heal priority + Tremor Totem)."""
from __future__ import annotations

import re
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

    // 5. #360 Totem mana/heal gate: suppress non-emergency totems in bot-only coop when mana < 40% OR party needs heal
    {
        // Healthy party + >= 40% mana -> allow totem (false)
        assert(!ShouldSuppressCoopShamanTotem(false, true, true, 40.0f, false));
        assert(!ShouldSuppressCoopShamanTotem(false, true, true, 85.0f, false));
        // Low mana (< 40%) even when party is healthy -> suppress (true)
        assert(ShouldSuppressCoopShamanTotem(false, true, true, 39.9f, false));
        assert(ShouldSuppressCoopShamanTotem(false, true, true, 5.0f, false));
        // Party needs heal even at 100% mana -> suppress so 55.0f totem never preempts 42/41 heal
        assert(ShouldSuppressCoopShamanTotem(false, true, true, 100.0f, true));
        // Owner-led or non-coop or non-resto -> NEVER suppress
        assert(!ShouldSuppressCoopShamanTotem(true, true, true, 5.0f, true));
        assert(!ShouldSuppressCoopShamanTotem(false, false, true, 5.0f, true));
        assert(!ShouldSuppressCoopShamanTotem(false, true, false, 5.0f, true));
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
        self.assertIn("gCoopHealCastLogAt.erase(lowGuid)", cls)
        self.assertIn("gCoopHealFailLogAt.erase(lowGuid)", cls)
        self.assertIn("case CLASS_SHAMAN:", cls)
        self.assertIn("companion coop shaman critical heal", cls)
        self.assertIn("companion coop shaman low heal", cls)
        self.assertIn("companion coop tremor totem", cls)
        self.assertIn("ShouldSuppressCoopShamanTotem(", cls)
        self.assertIn("class CoopShamanTotemManaMultiplier : public Multiplier", cls)
        self.assertIn("CompanionClassCombatStrategy::InitMultipliers(", cls)

    def test_every_companion_trigger_and_action_has_native_patch_creator(self) -> None:
        """Guard against dead strategy nodes: every `companion ...` TriggerNode and NextAction in
        Companion*.cpp must have a matching `creators["..."]` entry in the native patch."""
        patch_path = ROOT / "native-patches" / "mod-playerbots" / "committed-net-7bae1b5c..13634514.diff"
        patch = patch_path.read_text(encoding="utf-8", errors="replace")

        # Split out ActionContext.h and TriggerContext.h sections from the unified diff
        def _section(filename: str) -> str:
            marker = f"diff --git a/src/Ai/Base/{filename} "
            start = patch.index(marker)
            nxt = patch.find("\ndiff --git ", start + len(marker))
            return patch[start:] if nxt == -1 else patch[start:nxt]

        action_sec = _section("ActionContext.h")
        trigger_sec = _section("TriggerContext.h")
        action_creators = set(re.findall(r'creators\["(companion [^"]+)"\]', action_sec))
        trigger_creators = set(re.findall(r'creators\["(companion [^"]+)"\]', trigger_sec))

        missing_triggers: list[str] = []
        missing_actions: list[str] = []
        strat_dir = MIRROR / "src" / "Ai" / "Base" / "Strategy"
        for cpp_file in sorted(strat_dir.glob("Companion*.cpp")):
            txt = cpp_file.read_text(encoding="utf-8")
            for m in re.finditer(r'TriggerNode\(\s*"(companion [^"]+)"', txt):
                name = m.group(1)
                if name not in trigger_creators:
                    missing_triggers.append(f"{cpp_file.name}: {name}")
            for m in re.finditer(r'NextAction\(\s*"(companion [^"]+)"', txt):
                name = m.group(1)
                if name not in action_creators:
                    missing_actions.append(f"{cpp_file.name}: {name}")

        self.assertEqual(missing_triggers, [], f"Companion triggers missing TriggerContext creators: {missing_triggers}")
        self.assertEqual(missing_actions, [], f"Companion actions missing ActionContext creators: {missing_actions}")


if __name__ == "__main__":
    unittest.main()
