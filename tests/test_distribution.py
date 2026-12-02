import unittest

from hearthcore.distribution import (
    MAX_NEED_ORDERS_PER_RUN,
    MAX_OPEN_ORDERS_WITH_NEEDS,
    need_order_statements,
    plan_need_orders,
)


def char(guid, name, cls, level=34, skills=None, holds=None, bags=(8, 8, 8, 12)):
    return {"guid": guid, "name": name, "class": cls, "level": level,
            "skills": {k: (v, 300) for k, v in (skills or {}).items()}, "holds": dict(holds or {}), "bags": list(bags)}


MINER = char(1, "Brannoc", 1, skills={186: 175})
JEWELLER = char(2, "Wren", 4, skills={755: 31})
ALCHEMIST = char(3, "Aldric", 2, skills={171: 106})


class NeedOrderTests(unittest.TestCase):
    def test_starved_crafter_gets_bars_from_the_miner_first(self):
        orders = plan_need_orders([MINER, JEWELLER, ALCHEMIST], {}, set(), set(), 0)
        first = orders[0]
        self.assertEqual((first["item_entry"], first["requester_name"]), (2840, "Wren"))

    def test_nothing_ordered_when_the_bank_or_the_bot_holds_it(self):
        orders = plan_need_orders([MINER, JEWELLER], {2840: 5}, set(), set(), 0)
        self.assertNotIn(2840, [o["item_entry"] for o in orders])
        holder = char(2, "Wren", 4, skills={755: 31}, holds={2840: 3})
        self.assertNotIn(2840, [o["item_entry"] for o in plan_need_orders([MINER, holder], {}, set(), set(), 0)])

    def test_no_order_without_another_crafter(self):
        self.assertEqual(plan_need_orders([JEWELLER], {}, set(), set(), 0), [])

    def test_requester_never_crafts_their_own_order(self):
        for o in plan_need_orders([MINER, JEWELLER, ALCHEMIST], {}, set(), set(), 0):
            if o["item_entry"] in (118, 858, 2454, 2455, 3385):   # alchemy
                self.assertNotEqual(o["requester_name"], "Aldric")

    def test_one_order_per_item_limits_and_cooldown(self):
        members = [MINER, JEWELLER, ALCHEMIST] + [char(10 + i, f"Bot{i}", 3) for i in range(12)]
        orders = plan_need_orders(members, {}, set(), set(), 0)
        entries = [o["item_entry"] for o in orders]
        self.assertEqual(len(entries), len(set(entries)))
        self.assertLessEqual(len(orders), MAX_NEED_ORDERS_PER_RUN)
        self.assertEqual(plan_need_orders(members, {}, set(), set(), MAX_OPEN_ORDERS_WITH_NEEDS), [])
        self.assertNotIn(2840, [o["item_entry"] for o in plan_need_orders(members, {}, {2840}, set(), 0)])
        self.assertNotIn((2, 2840), [(o["requester_guid"], o["item_entry"])
                                     for o in plan_need_orders(members, {}, set(), {(2, 2840)}, 0)])

    def test_statements_are_one_guarded_transaction(self):
        orders = plan_need_orders([MINER, JEWELLER], {}, set(), set(), 0)
        stmts = need_order_statements(orders, lambda t: t.replace("'", "''"), 100)
        self.assertEqual((stmts[0], stmts[-1]), ("START TRANSACTION;", "COMMIT;"))
        self.assertTrue(all("NOT EXISTS" in s for s in stmts if s.startswith("INSERT")))


if __name__ == "__main__":
    unittest.main()
