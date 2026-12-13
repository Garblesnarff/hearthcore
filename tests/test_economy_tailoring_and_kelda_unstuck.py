"""Tests for Tailoring cloth/bolts, Disenchant logout cleanup, and EmergencyTeleport cooldown reset."""
from __future__ import annotations

import unittest
from pathlib import Path

from hearthcore.guides import ORDER_BY_ENTRY

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestEconomyTailoringAndKeldaUnstuck(unittest.TestCase):
    def test_tailoring_starter_bolt_orders_present(self) -> None:
        self.assertIn(2996, ORDER_BY_ENTRY)
        self.assertEqual(ORDER_BY_ENTRY[2996].skill_id, 197)
        self.assertEqual(ORDER_BY_ENTRY[2996].min_skill, 1)
        self.assertEqual(ORDER_BY_ENTRY[2996].category, "bolts")

        self.assertIn(2997, ORDER_BY_ENTRY)
        self.assertEqual(ORDER_BY_ENTRY[2997].skill_id, 197)
        self.assertEqual(ORDER_BY_ENTRY[2997].min_skill, 75)
        self.assertEqual(ORDER_BY_ENTRY[2997].category, "bolts")

        dist_py = (ROOT / "hearthcore/distribution.py").read_text(encoding="utf-8")
        self.assertIn('tpl.category in ("bars", "bolts")', dist_py)

    def test_first_aid_does_not_hoard_cloth_and_primary_crafts_preferred(self) -> None:
        craft_cpp = (MIRROR / "src/Bot/CompanionCraft.cpp").read_text(encoding="utf-8")
        self.assertIn("it->second->SkillLine != SKILL_FIRST_AID", craft_cpp)
        self.assertIn("if (skillId != SKILL_FIRST_AID && skillId != SKILL_COOKING)", craft_cpp)
        self.assertIn("void CompanionCraft::ClearSessionDisenchants(uint32 lowGuid)", craft_cpp)

    def test_emergency_teleport_clears_non_danger_stall_cooldowns_and_logout_clears_de(self) -> None:
        lease_cpp = (MIRROR / "src/Bot/CompanionLease.cpp").read_text(encoding="utf-8")
        self.assertIn("void CompanionLease::ClearStallCooldownsOnTeleport(uint32 lowGuid)", lease_cpp)
        self.assertIn('r == "danger" || r == "pause-cap" || r == "corpse-camp-escape"', lease_cpp)
        self.assertIn('"caution:" + std::to_string(dest.cautionUntilSec)', lease_cpp)

        mgr_cpp = (MIRROR / "src/Bot/CompanionBotMgr.cpp").read_text(encoding="utf-8")
        self.assertIn("CompanionCraft::ClearSessionDisenchants(lowGuid);", mgr_cpp)
        self.assertGreaterEqual(mgr_cpp.count("CompanionLease::ClearStallCooldownsOnTeleport(low);"), 2)


if __name__ == "__main__":
    unittest.main()
