"""Regression tests for Companion Enchanting (SPELL_EFFECT_ENCHANT_ITEM, SKILL_ENCHANTING)
and Disenchanting (SPELL_EFFECT_DISENCHANT) support.
"""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMP_SRC = ROOT / "mod-playerbots-companions" / "src"


class TestCompanionEnchantingAndDisenchant(unittest.TestCase):
    def test_enchanting_in_craft_skills_and_spell_scan(self) -> None:
        craft_cpp = (COMP_SRC / "Bot" / "CompanionCraft.cpp").read_text(encoding="utf-8")
        craft_h = (COMP_SRC / "Bot" / "CompanionCraft.h").read_text(encoding="utf-8")

        self.assertIn("case SKILL_ENCHANTING:", craft_cpp)
        self.assertIn("SPELL_EFFECT_ENCHANT_ITEM", craft_cpp)
        self.assertIn("SPELL_EFFECT_DISENCHANT", craft_cpp)
        self.assertIn("bool disenchantItem = false;", craft_h)
        self.assertIn("bool enchantItem = false;", craft_h)
        self.assertIn("static Item* FindEnchantTarget(Player* bot, SpellInfo const* info);", craft_h)
        self.assertIn("static Item* FindDisenchantTarget(Player* bot, uint32 entry, uint32 enchantSkill);", craft_h)

    def test_disenchant_safety_guards(self) -> None:
        craft_cpp = (COMP_SRC / "Bot" / "CompanionCraft.cpp").read_text(encoding="utf-8")
        idx = craft_cpp.index("Item* CompanionCraft::FindDisenchantTarget")
        fn = craft_cpp[idx : idx + 1200]
        # Never disenchant soulbound, non-uncommon, quest, or equipped gear
        self.assertIn("item->IsSoulBound()", fn)
        self.assertIn("ITEM_QUALITY_UNCOMMON", fn)
        self.assertIn("proto->DisenchantID", fn)
        self.assertIn("proto->RequiredDisenchantSkill > enchantSkill", fn)
        self.assertIn("BIND_QUEST_ITEM", fn)
        self.assertNotIn("EQUIPMENT_SLOT_START", fn)

    def test_strategy_casts_enchant_and_disenchant(self) -> None:
        strat = (COMP_SRC / "Ai" / "Base" / "Strategy" / "CompanionCraftStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("uint32 const stackNeed = r.disenchantItem ? 1u : TARGET_STACK;", strat)
        self.assertIn("CompanionCraft::FindDisenchantTarget(bot, entry, bot->GetSkillValue(SKILL_ENCHANTING))", strat)
        self.assertIn("CompanionCraft::FindEnchantTarget(bot, enchInfo)", strat)
        self.assertIn("botAI->CastSpell(r.spellId, bot, enchTarget)", strat)


if __name__ == "__main__":
    unittest.main()
