"""Crafted gear planner: pure planning rules (no database, no DBC files)."""
from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from hearthcore.crafted_gear import (
    Member,
    Recipe,
    armor_types,
    bot_will_craft,
    bot_would_wear,
    enchant_fits,
    enchant_slots,
    how_available,
    missing_materials,
    slot_gain,
    suggest_gear,
)
from hearthcore.gear_ambition import CatalogItem

MAGE, CLOTH, FEET, MAIN_HAND, TWO_HAND = 8, 1, 8, 21, 17
TAILORING = 197


def item(entry: int, inventory_type: int = FEET, *, intellect: float = 0, quality: int = 2, bonding: int = 0,
         required_level: int = 1, item_class: int = 4, subclass: int = CLOTH) -> CatalogItem:
    return CatalogItem(entry=entry, name=f"item {entry}", item_level=10, required_level=required_level,
                       quality=quality, item_class=item_class, item_subclass=subclass,
                       inventory_type=inventory_type, bonding=bonding,
                       stats={"intellect": intellect} if intellect else {})


def member(guid: int, name: str, *, level: int = 20, skill: int = 0, known: set[int] | None = None,
           equipped: dict | None = None, held: dict | None = None, owner: bool = False) -> Member:
    return Member(guid, name, MAGE, 1, level, "damage", {TAILORING: skill} if skill else {}, known or set(),
                  equipped or {}, held or {}, owner=owner, armor=("cloth",))


class CraftedGearTests(unittest.TestCase):
    boots = Recipe(spell=100, skill=TAILORING, name="Boots", product=2, reagents=((10, 2),))

    def test_recipe_availability(self) -> None:
        tailor = member(1, "Tailor", skill=50)
        self.assertIsNone(how_available(tailor, self.boots, {}, {}, {}))
        self.assertEqual(how_available(tailor, self.boots, {100: (40, 0)}, {}, {}), ("trainer", 40))
        self.assertIsNone(how_available(tailor, self.boots, {100: (60, 0)}, {}, {}))
        self.assertIsNone(how_available(tailor, self.boots, {100: (40, 35)}, {}, {}))
        self.assertEqual(how_available(tailor, self.boots, {}, {100: [(500, 45)]}, {500: 1}), ("pattern", 45))
        self.assertIsNone(how_available(tailor, self.boots, {}, {100: [(500, 45)]}, {}))
        self.assertEqual(how_available(tailor, replace(self.boots, auto=True), {}, {}, {})[0], "known")
        tailor.known.add(100)
        self.assertEqual(how_available(tailor, self.boots, {}, {}, {})[0], "known")
        self.assertIsNone(how_available(member(2, "Cook"), self.boots, {100: (1, 0)}, {}, {}))

    def test_heirlooms_stay(self) -> None:
        items = {1: item(1, quality=7), 2: item(2, intellect=20)}
        wearer = member(1, "Mage", equipped={"feet": (1, False, False)})
        self.assertIsNone(slot_gain(wearer, items[2], "feet", items))

    def test_two_hand_is_compared_with_both_hands(self) -> None:
        staff = item(3, TWO_HAND, intellect=10, item_class=2, subclass=10)
        items = {1: item(1, MAIN_HAND, intellect=8, item_class=2, subclass=7),
                 2: item(2, 23, intellect=8), 3: staff}
        wearer = member(1, "Mage", equipped={"main_hand": (1, False, False), "off_hand": (2, False, False)})
        self.assertLess(slot_gain(wearer, staff, "main_hand", items)[0], 0)

    def test_random_stats_are_marked_unsure(self) -> None:
        items = {1: item(1), 2: item(2, intellect=20)}
        wearer = member(1, "Mage", equipped={"feet": (1, True, False)})
        self.assertTrue(slot_gain(wearer, items[2], "feet", items)[2])

    def test_suggestions_respect_binding_level_and_ownership(self) -> None:
        recipes = {100: self.boots}
        tailor = member(1, "Tailor", skill=50, known={100})
        low = member(2, "Low", level=5)
        wearer = member(3, "Mage")
        owned = member(4, "Owner", held={2: 1})
        items = {2: item(2, intellect=20, required_level=12)}
        found = suggest_gear([tailor, low, wearer, owned], recipes, items, {}, {}, {})
        self.assertEqual(sorted(s.wearer for s in found), ["Mage", "Tailor"])
        items = {2: item(2, intellect=20, bonding=1)}
        found = suggest_gear([tailor, wearer], recipes, items, {}, {}, {})
        self.assertEqual([s.wearer for s in found], ["Tailor"])

    def test_gear_for_later_only_from_a_person_who_can_hold_it(self) -> None:
        recipes = {100: self.boots}
        items = {2: item(2, intellect=20, required_level=19)}
        wearer = member(3, "Mage", level=18)
        bot = member(1, "Bot", level=30, skill=50, known={100})
        bot.skill_max = {TAILORING: 150}
        self.assertNotIn("Mage", [s.wearer for s in suggest_gear([bot, wearer], recipes, items, {}, {}, {})])
        person = member(2, "Person", level=30, skill=50, known={100}, owner=True)
        found = {s.wearer: s.later for s in suggest_gear([person, wearer], recipes, items, {}, {}, {})}
        self.assertEqual(found, {"Mage": True, "Person": False})

    def test_materials_follow_intermediate_crafts_and_share_stock(self) -> None:
        bolt = Recipe(spell=101, skill=TAILORING, name="Bolt", product=10, reagents=((20, 3),))
        recipes = {100: self.boots, 101: bolt}
        tailor = member(1, "Tailor", skill=50, known={100, 101})
        stock = {10: 1, 20: 2}
        farm, buy = missing_materials(self.boots, tailor, recipes, stock, set())
        self.assertEqual((farm, buy), ({20: 1}, {}))
        farm, _ = missing_materials(self.boots, tailor, recipes, stock, set())
        self.assertEqual(farm, {20: 6})
        farm, buy = missing_materials(self.boots, tailor, recipes, {}, {10})
        self.assertEqual((farm, buy), ({}, {10: 2}))

    def test_enchant_slots_from_spell_masks(self) -> None:
        self.assertEqual(enchant_slots(2, 0), ("main_hand", "off_hand"))
        self.assertEqual(enchant_slots(4, 0, 1 << 6), ("off_hand",))
        self.assertEqual(enchant_slots(4, (1 << 5) | (1 << 20)), ("chest",))
        self.assertEqual(enchant_slots(4, 1 << 8), ("feet",))
        self.assertEqual(enchant_slots(0, 0), ())

    def test_enchant_needs_matching_weapon_and_item_level(self) -> None:
        two_hand_only = Recipe(spell=1, skill=333, name="2H", enchant_slots=("main_hand",), item_class=2,
                               subclasses=1 << 10, min_item_level=20)
        staff = item(1, TWO_HAND, item_class=2, subclass=10)
        self.assertFalse(enchant_fits(two_hand_only, staff))          # item level 10 is too low
        two_hand_only = replace(two_hand_only, min_item_level=0)
        self.assertTrue(enchant_fits(two_hand_only, staff))
        self.assertFalse(enchant_fits(two_hand_only, item(2, MAIN_HAND, item_class=2, subclass=7)))

    def test_bots_follow_server_armor_and_heirloom_rules(self) -> None:
        cloth = item(2, intellect=20)
        items = {1: item(1, 12, quality=7), 2: cloth, 3: item(3, 12, intellect=5)}
        shaman = member(1, "Shaman")
        shaman.class_id, shaman.armor = 7, ("best",)
        self.assertFalse(bot_would_wear(shaman, cloth, items))        # "best" names no armour for a shaman
        shaman.armor = ("cloth",)
        self.assertTrue(bot_would_wear(shaman, cloth, items))
        trinket_wearer = member(2, "Mage", equipped={"trinket1": (1, False, False)})
        self.assertFalse(bot_would_wear(trinket_wearer, items[3], items))

    def test_fishing_pole_is_not_a_weapon_to_beat(self) -> None:
        items = {1: item(1, TWO_HAND, item_class=2, subclass=20),
                 2: item(2, MAIN_HAND, intellect=20, item_class=2, subclass=7)}
        wearer = member(1, "Mage", equipped={"main_hand": (1, False, False)})
        self.assertIsNone(slot_gain(wearer, items[2], "main_hand", items))

    def test_bot_crafts_only_while_skill_can_rise(self) -> None:
        recipe = replace(self.boots, grey=80)
        tailor = member(1, "Tailor", skill=50)
        tailor.skill_max = {TAILORING: 150}
        self.assertTrue(bot_will_craft(tailor, recipe))
        tailor.skills[TAILORING] = 90
        self.assertFalse(bot_will_craft(tailor, recipe))
        tailor.skills[TAILORING], tailor.level = 50, 10
        self.assertFalse(bot_will_craft(tailor, recipe))

    def test_armor_types_are_read_from_the_server_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "playerbots.conf"
            conf.write_text('# AiPlayerbot.Companion.ArmorTypes.Nobody = "plate"\n'
                            'AiPlayerbot.Companion.ArmorTypes.Aldric = "leather,best"\n', encoding="utf-8")
            self.assertEqual(armor_types(conf), {"aldric": ("leather", "best")})


if __name__ == "__main__":
    unittest.main()
