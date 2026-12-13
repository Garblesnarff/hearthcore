"""Regression tests for Stormwind->Elwynn road routing (Kelda gather:2318 stall)
and Apprentice Enchanting starter spell provisioning (Ashwick & guild Enchanters).
"""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMP_SRC = ROOT / "mod-playerbots-companions" / "src"


class TestKeldaRouteAndEnchanterStarters(unittest.TestCase):
    def test_elwynn_midroad_node_and_road_factor(self) -> None:
        route_cpp = (COMP_SRC / "Bot" / "CompanionRoute.cpp").read_text(encoding="utf-8")
        self.assertIn("{0, -9490.0f, -550.0f, 57.0f, {3, 7, -1, -1}}", route_cpp)
        self.assertIn("{0, -9465.5f, 74.0f, 56.8f, {2, 4, 6, 28}}", route_cpp)
        self.assertIn("{0, -9610.2f, -1032.1f, 41.3f, {28, 8, -1, -1}}", route_cpp)
        self.assertIn("constexpr float ROAD_MAX_FACTOR = 2.15f;", route_cpp)

    def test_enchanter_starter_spells_provisioned(self) -> None:
        mgr_cpp = (COMP_SRC / "Bot" / "CompanionBotMgr.cpp").read_text(encoding="utf-8")
        self.assertIn("if (player->HasSkill(SKILL_ENCHANTING))", mgr_cpp)
        self.assertIn("static constexpr uint32 kEnchantStarterSpells[] = {7418, 7420, 7421, 13262};", mgr_cpp)
        self.assertIn("player->learnSpell(spellId);", mgr_cpp)


if __name__ == "__main__":
    unittest.main()
