"""Quartermaster gear orders: pure planning rules (no database, no DBC files)."""
from __future__ import annotations

import unittest

from hearthcore.crafted_gear import Member, Recipe, Suggestion, best_armor, plan_bags
from hearthcore.gear_ambition import CatalogItem
from hearthcore.gear_orders import (
    BANK_NOTE,
    MAX_OPEN_FOCUS,
    focus_requests,
    mark_bank_stock,
    plan_bank_assignments,
    plan_craft_orders,
    plan_glyph_orders,
    plan_material_orders,
    statements,
)

MAGE, DRUID, CLOTH, FEET, NECK = 8, 11, 1, 8, 2


def item(entry: int, inventory_type: int = FEET, *, intellect: float = 0, item_level: int = 10, item_class: int = 4,
         subclass: int = CLOTH, quality: int = 2) -> CatalogItem:
    return CatalogItem(entry=entry, name=f"item {entry}", item_level=item_level, required_level=1, quality=quality,
                       item_class=item_class, item_subclass=subclass, inventory_type=inventory_type,
                       stats={"intellect": intellect} if intellect else {})


def member(guid: int, name: str, *, level: int = 20, cls: int = MAGE, known: set[int] | None = None,
           equipped: dict | None = None, held: dict | None = None, owner: bool = False,
           role: str = "damage") -> Member:
    return Member(guid, name, cls, 1, level, role, {}, known or set(), equipped or {}, held or {}, owner=owner,
                  armor=("cloth",))


def suggestion(wearer: str, product: int, crafter: str, *, inventory_type: int = FEET, gain: float = 10,
               how: str = "known", later: bool = False, replaces: CatalogItem | None = None) -> Suggestion:
    made = item(product, inventory_type, intellect=10)
    return Suggestion(wearer, "feet", made, crafter, Recipe(product, 197, "r", product=product), how, 0, gain,
                      replaces, False, True, later)


class GearOrderTests(unittest.TestCase):
    def test_bank_gear_goes_to_the_wearer_it_helps_most_one_copy_each(self) -> None:
        items = {1: item(1, intellect=10), 2: item(2, intellect=8)}
        bare = member(1, "Bare")
        shod = member(2, "Shod", equipped={"feet": (2, False, False)})
        found = plan_bank_assignments([bare, shod], items, [(1, 0)], [])
        self.assertEqual([(o["requester_name"], o["tab"]) for o in found], [("Bare", 0)])
        self.assertIn(BANK_NOTE, found[0]["story"])
        found = plan_bank_assignments([bare, shod], items, [(1, 0), (1, 1)], [])
        # A second copy does not go to someone it barely helps.
        self.assertEqual([o["requester_name"] for o in found], ["Bare"])
        promised = [{"requester_guid": 1, "item_entry": 1, "status": "delivered", "in_bank": True}]
        self.assertNotIn("Bare", [o["requester_name"] for o in
                                  plan_bank_assignments([bare, shod], items, [(1, 0)], promised)])

    def test_bank_gear_never_for_owners_heirloom_slots_or_a_lower_item_level(self) -> None:
        items = {1: item(1, intellect=10, item_level=10), 7: item(7, quality=7), 3: item(3, item_level=30)}
        owner = member(1, "Owner", owner=True)
        heirloom = member(2, "Heirloom", equipped={"feet": (7, False, False)})
        higher = member(3, "Higher", equipped={"feet": (3, False, False)})
        self.assertEqual(plan_bank_assignments([owner, heirloom, higher], items, [(1, 0)], []), [])

    def test_craft_queue_prefers_focus_crafter_and_limits_duplicates(self) -> None:
        guids = {"A": 1, "B": 2, "C": 3}
        found = plan_craft_orders(
            [suggestion("A", 10, "Other", gain=50), suggestion("B", 11, "Wren", inventory_type=NECK, gain=5),
             suggestion("C", 11, "Wren", inventory_type=NECK, gain=4), suggestion("C", 12, "Other", how="trainer"),
             suggestion("C", 13, "Other", later=True)], [], {}, [], guids)
        self.assertEqual([(o["requester_name"], o["item_entry"]) for o in found], [("B", 11), ("A", 10)])
        self.assertIn("[Gear]", found[0]["story"])

    def test_craft_queue_skips_bank_stock_downgrades_and_busy_wearers(self) -> None:
        guids = {"A": 1, "B": 2}
        active = [{"requester_guid": 1, "item_entry": 99, "status": "open", "crafter": ""}]
        found = plan_craft_orders(
            [suggestion("A", 10, "Wren"), suggestion("B", 11, "Wren"),
             suggestion("B", 12, "Wren", replaces=item(5, item_level=40))], [], {11: 1}, active, guids)
        self.assertEqual(found, [])
        many = [suggestion(f"W{i}", 100 + i, "Wren") for i in range(9)]
        found = plan_craft_orders(many, [], {}, [], {f"W{i}": 10 + i for i in range(9)})
        self.assertEqual(len(found), MAX_OPEN_FOCUS)

    def test_glyphs_fill_empty_sockets_only(self) -> None:
        wren = member(1, "Wren", cls=4, known={500, 501})
        mage = member(2, "Mage", level=16)
        glyphed = member(3, "Glyphed", level=16)
        low = member(4, "Low", level=12)
        recipes = {500: Recipe(500, 773, "g", product=900)}
        items = {900: CatalogItem(900, "Glyph of Frost Nova", 1, 15, 1, 16, MAGE, 0)}
        found = plan_glyph_orders([wren, mage, glyphed, low], recipes, items, {900: (318, 0)},
                                  {3: (5, 0, 0, 0, 0, 0)}, [])
        self.assertEqual([o["requester_name"] for o in found], ["Mage"])
        # One bank copy is promised once, also across runs.
        other = member(5, "Other", level=16)
        found = plan_glyph_orders([mage, other], {}, items, {900: (318, 0)}, {}, [], [(900, 1)])
        self.assertEqual(len(found), 1)
        held = [{"requester_guid": found[0]["requester_guid"], "item_entry": 900, "status": "delivered",
                 "in_bank": True}]
        self.assertEqual(plan_glyph_orders([mage, other], {}, items, {900: (318, 0)}, {}, held, [(900, 1)]), [])

    def test_materials_come_from_other_companions(self) -> None:
        recipe = Recipe(100, 755, "ring", product=1, reagents=((20, 4),))
        wren = member(1, "Wren", known={100}, held={20: 1})
        miner = member(2, "Miner", held={20: 10})
        found = plan_material_orders([(wren, recipe)], [wren, miner], {100: recipe}, {}, {}, set(), [])
        self.assertEqual([(o["requester_name"], o["item_entry"], o["quantity"]) for o in found], [("Wren", 20, 3)])
        self.assertIn("[Mats]", found[0]["story"])
        self.assertEqual(plan_material_orders([(wren, recipe)], [wren], {100: recipe}, {}, {}, set(), []), [])
        miner.online = False
        self.assertEqual(plan_material_orders([(wren, recipe)], [wren, miner], {100: recipe}, {}, {}, set(), []), [])

    def test_scribe_gets_herbs_when_nobody_holds_pigment(self) -> None:
        ink = Recipe(300, 773, "ink", product=60, reagents=((39334, 2),), grey=80)
        scroll = Recipe(301, 773, "scroll", product=61, reagents=((60, 1),), grey=110)
        wren = member(1, "Wren", cls=4, known={300, 301})
        wren.skills, wren.skill_max = {773: 81}, {773: 150}
        herbalist = member(2, "Herbalist", held={785: 40, 2450: 12})
        requests = focus_requests([wren, herbalist], {300: ink, 301: scroll})
        self.assertEqual([r[1].spell for r in requests], [301])      # the grey ink itself gives no skill
        found = plan_material_orders(requests, [wren, herbalist], {300: ink, 301: scroll}, {}, {}, set(), [])
        self.assertEqual([(o["item_entry"], o["crafter"]) for o in found], [(785, "Herbalist")])
        self.assertEqual(found[0]["quantity"] % 5, 0)

    def test_owner_is_not_asked_to_craft_what_the_bank_or_an_order_already_covers(self) -> None:
        now, later = suggestion("A", 10, "Owner", gain=5), suggestion("B", 10, "Owner", gain=50, later=True)
        other = suggestion("C", 11, "Owner")
        marked = mark_bank_stock([later, now, other], [(10, 1)], [{"requester_name": "C", "item_entry": 11}])
        self.assertEqual([(s.wearer, held) for s, held in marked], [("A", True), ("B", False)])
        marked = mark_bank_stock([now], [(10, 1)], [{"requester_name": "Z", "item_entry": 10, "in_bank": True}])
        self.assertEqual([held for _, held in marked], [False])

    def test_bags_needed_and_materials_to_make_them(self) -> None:
        pack = Recipe(200, 197, "pack", product=50, reagents=((20, 12), (21, 2)))
        tailor = member(1, "Tailor", known={200}, held={20: 6}, owner=True)
        bare = member(2, "Bare")
        half = member(3, "Half")
        half.bags = [50, 50, 40]
        state = {"members": [tailor, bare, half], "bank": {50: 1, 21: 4}, "vendor": set(),
                 "bag_sizes": {50: ("Small Silk Pack", 10), 40: ("Pouch", 6)}}
        bags = plan_bags(state, {200: pack})
        self.assertEqual((bags["bots"], bags["needed"], bags["in_bank"], bags["to_craft"]), (2, 6, 1, 5))
        self.assertEqual((bags["crafter"], bags["farm"]), ("Tailor", {20: 54, 21: 6}))

    def test_inserts_are_guarded_and_bank_rows_are_delivered(self) -> None:
        plan = {"craft_orders": [{"requester_guid": 1, "requester_name": "A", "item_entry": 5, "name": "O'Ring",
                                  "quantity": 1, "story": "A: [Gear] x"}], "material_orders": [],
                "bank_assignments": [{"requester_guid": 2, "requester_name": "B", "item_entry": 6, "name": "n",
                                      "quantity": 1, "story": "B: [Gear] y", "tab": 1}]}
        sql = statements(plan, lambda v: v.replace("'", "''"), 1000)
        joined = "\n".join(sql)
        self.assertIn("'O''Ring', 1, 0, 0, 0, 255, 'A: [Gear] x', 'open'", joined)
        self.assertIn("'n', 1, 1, 1, 1, 1, 'B: [Gear] y', 'delivered'", joined)
        self.assertEqual(joined.count("WHERE NOT EXISTS"), 2)
        self.assertNotIn("o.story LIKE", joined)
        mats = {"craft_orders": [], "bank_assignments": [], "material_orders": [
            {"requester_guid": 1, "requester_name": "A", "item_entry": 2840, "name": "Copper Bar", "quantity": 7,
             "story": "A: [Mats] bars", "crafter_guid": 3, "crafter": "C"}]}
        mats_sql = "\n".join(statements(mats, str, 100_000))
        self.assertIn("AND o.item_entry = 2840 AND o.story LIKE '%[Mats]%'", mats_sql)
        self.assertIn(f"o.updated_at > {100_000 - 3 * 3600}", mats_sql)
        self.assertEqual((sql[0], sql[-1]), ("START TRANSACTION;", "COMMIT;"))

    def test_materials_do_not_ping_pong_between_two_crafters_needing_same_mat(self) -> None:
        """Two Leatherworkers both needing Ruined Leather Scraps (2934) must not mail their scraps back and forth."""
        lw_recipe = Recipe(200, 165, "leather_pants", product=2, reagents=((2934, 10),))
        kelda = member(1558, "Kelda", known={200}, held={2934: 2})
        bramblepaw = member(1637, "Bramblepaw", known={200}, held={2934: 2})
        gatherer = member(1649, "Nightstep", held={2934: 5})
        # With only Kelda + Bramblepaw (both needing 2934), neither can raid the other's scraps.
        self.assertEqual(
            plan_material_orders([(kelda, lw_recipe), (bramblepaw, lw_recipe)], [kelda, bramblepaw],
                                 {200: lw_recipe}, {}, {}, set(), []),
            [],
        )
        # A third companion who does NOT need 2934 can still supply Kelda.
        found = plan_material_orders([(kelda, lw_recipe), (bramblepaw, lw_recipe)], [kelda, bramblepaw, gatherer],
                                     {200: lw_recipe}, {}, {}, set(), [])
        self.assertEqual([(o["requester_name"], o["crafter"], o["item_entry"], o["quantity"]) for o in found],
                         [("Kelda", "Nightstep", 2934, 5)])

    def test_armor_rule_matches_the_server_with_and_without_the_update(self) -> None:
        self.assertEqual(best_armor(7, 20, every_class=False), 0)
        self.assertEqual((best_armor(7, 20, True), best_armor(7, 40, True), best_armor(DRUID, 60, True)), (2, 3, 2))
        self.assertEqual((best_armor(1, 20, False), best_armor(4, 60, False)), (3, 2))


if __name__ == "__main__":
    unittest.main()
