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

    def test_first_aid_does_not_hoard_cloth_and_primary_crafts_preferred(self) -> None:
        craft_cpp = (MIRROR / "src/Bot/CompanionCraft.cpp").read_text(encoding="utf-8")
        self.assertIn("it->second->SkillLine != SKILL_FIRST_AID", craft_cpp)
        self.assertIn("if (skillId != SKILL_FIRST_AID && skillId != SKILL_COOKING)", craft_cpp)
        self.assertIn("void CompanionCraft::ClearSessionDisenchants(uint32 lowGuid)", craft_cpp)

    def test_emergency_teleport_clears_non_danger_stall_cooldowns_and_logout_clears_de(self) -> None:
        lease_cpp = (MIRROR / "src/Bot/CompanionLease.cpp").read_text(encoding="utf-8")
        lease_hdr = (MIRROR / "src/Bot/CompanionLeaseLogic.h").read_text(encoding="utf-8")
        self.assertIn("void CompanionLease::ClearStallCooldownsOnTeleport(uint32 lowGuid)", lease_cpp)
        self.assertIn("CompanionLeaseLogic::ClearStallCooldownOnTeleport(it->second.dests, activeKey, nowSec);", lease_cpp)
        self.assertIn('r == "danger" || r == "pause-cap" || r == "corpse-camp-escape" || r == "unsafe-route"', lease_hdr)
        self.assertIn('"caution:" + std::to_string(dest.cautionUntilSec)', lease_cpp)

        mgr_cpp = (MIRROR / "src/Bot/CompanionBotMgr.cpp").read_text(encoding="utf-8")
        self.assertIn("CompanionCraft::ClearSessionDisenchants(lowGuid);", mgr_cpp)
        self.assertGreaterEqual(mgr_cpp.count("CompanionLease::ClearStallCooldownsOnTeleport(low);"), 2)
        self.assertIn("isEngGoggles", mgr_cpp)
        self.assertIn("IsBodyArmorInvType(proto->InventoryType) && bestArmor > 0", mgr_cpp)

        brain_cpp = (MIRROR / "src/Bot/CompanionBrain.cpp").read_text(encoding="utf-8")
        self.assertIn("sCompanionBotMgr.ArmorTypeAllowed(bot, proto) || sCompanionBotMgr.CanEquip(bot, proto)", brain_cpp)
        # Confirm soulbound upgrades (ITEM_USAGE_EQUIP / ITEM_USAGE_REPLACE) are classified KEEP before SELL
        self.assertIn("usage == ITEM_USAGE_EQUIP || usage == ITEM_USAGE_REPLACE", brain_cpp)

    def test_engineering_goggles_and_empty_slot_fallback(self) -> None:
        from hearthcore.crafted_gear import Member, bot_would_wear
        from hearthcore.gear_ambition import CatalogItem

        goggles = CatalogItem(
            entry=4385, name="Green Tinted Goggles", item_class=4, item_subclass=1,
            inventory_type=1, quality=2, item_level=30, required_level=0,
            required_skill=202, required_skill_rank=150, armor=39, bonding=0,
            stats={"stamina": 8, "spirit": 7},
        )
        cloth_helm = CatalogItem(
            entry=7048, name="Azure Silk Hood", item_class=4, item_subclass=1,
            inventory_type=1, quality=2, item_level=29, required_level=24,
            armor=38, bonding=0, stats={"intellect": 6},
        )
        mail_helm = CatalogItem(
            entry=3837, name="Green Iron Helm", item_class=4, item_subclass=3,
            inventory_type=1, quality=2, item_level=29, required_level=24,
            armor=169, bonding=0, stats={"stamina": 4, "spirit": 10},
        )
        items = {4385: goggles, 7048: cloth_helm, 3837: mail_helm}

        # Warrior with empty head slot: allowed to wear temporary cloth helm AND goggles
        vance_empty = Member(
            guid=1648, name="Vance", class_id=1, race_id=1, level=27, role="melee",
            owner=False, armor=("best",), skills={202: 150}, skill_max={202: 225},
            known=set(), equipped={}, held={},
        )
        self.assertTrue(bot_would_wear(vance_empty, cloth_helm, items))
        self.assertTrue(bot_would_wear(vance_empty, goggles, items))

        # Warrior with Mail helm already equipped: rejects cloth helm, still allows Engineering goggles
        vance_helmed = Member(
            guid=1648, name="Vance", class_id=1, race_id=1, level=27, role="melee",
            owner=False, armor=("best",), skills={202: 150}, skill_max={202: 225},
            known=set(), equipped={"head": (3837, False)}, held={},
        )
        self.assertFalse(bot_would_wear(vance_helmed, cloth_helm, items))
        self.assertTrue(bot_would_wear(vance_helmed, goggles, items))

        # Bank precedence: cloth caster takes cloth helm before warrior with empty head slot
        from hearthcore.gear_orders import plan_bank_assignments
        caster = Member(
            guid=1633, name="Pooferz", class_id=8, race_id=7, level=27, role="damage",
            owner=False, armor=("cloth",), skills={}, skill_max={},
            known=set(), equipped={}, held={},
        )
        orders = plan_bank_assignments(
            [vance_empty, caster], items, bank_rows=[(7048, 1)], active=[],
        )
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["requester_name"], "Pooferz")


if __name__ == "__main__":
    unittest.main()
