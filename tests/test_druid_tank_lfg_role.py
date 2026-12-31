"""Regression test: Druid tanks with Thick Hide rank 1/2/3 select PLAYER_ROLE_TANK in LfgActions.cpp."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LFG_ACTIONS_CPP = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Actions" / "LfgActions.cpp"


class TestDruidTankLfgRole(unittest.TestCase):
    def test_lfg_actions_checks_all_three_thick_hide_ranks_for_companions_and_randoms(self) -> None:
        src = LFG_ACTIONS_CPP.read_text(encoding="utf-8")
        self.assertIn("bot->HasAura(16929) || bot->HasAura(16930) || bot->HasAura(16931)", src)
        self.assertIn("bot->getClass() == CLASS_DRUID && AiFactory::GetPlayerSpecTab(bot) == 1 && hasThickHide()", src)
        self.assertIn("bot->HasSpell(5487) || bot->HasSpell(9634)", src)
        self.assertIn("else if (spec == 1 && hasThickHide())", src)


if __name__ == "__main__":
    unittest.main()
