"""Nexus demand reconciliation and the multi-session economic ambition fixture (synthetic)."""
import unittest

from hearthcore.nexus_demand import (
    ORIGIN_PROJECT, ORIGIN_REAL, ORIGIN_SYNTHETIC, Demand,
    fulfillment_evidence, outstanding_quantity, recipe_eligibility, reconcile_demand,
)

COPPER_BAR, BRONZE_SHORTSWORD = 2840, 2845


def order(**kw):
    base = {"id": 1, "requester_guid": 10, "item_entry": COPPER_BAR, "quantity": 10,
            "received_qty": 0, "produced_qty": 0, "status": "open"}
    base.update(kw)
    return base


class Outstanding(unittest.TestCase):
    def test_exact_remaining_and_terminal(self):
        self.assertEqual(outstanding_quantity(order(received_qty=4)), 6)
        self.assertEqual(outstanding_quantity(order(received_qty=99)), 0)
        for st in ("delivered", "expired", "cancelled"):
            self.assertEqual(outstanding_quantity(order(status=st)), 0)


class Reconcile(unittest.TestCase):
    def test_same_need_from_three_sources_is_one_need_not_sum(self):
        ds = [Demand(10, COPPER_BAR, 10, source="native"), Demand(10, COPPER_BAR, 10, source="qm"),
              Demand(10, COPPER_BAR, 8, ORIGIN_PROJECT, source="project")]
        out = reconcile_demand(ds, [], {}, {})
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0].action, out[0].net_quantity), ("create", 10))
        self.assertEqual(out[0].origin, ORIGIN_REAL)
        self.assertEqual(out[0].sources, ("native", "qm", "project"))

    def test_open_order_covers_outstanding_only(self):
        out = reconcile_demand([Demand(10, COPPER_BAR, 10)], [order(received_qty=4)], {}, {})
        # Demand is the quantity still wanted; the order owes 6 of it, so 4 is uncovered.
        self.assertEqual((out[0].open_order_outstanding, out[0].net_quantity), (6, 4))
        out = reconcile_demand([Demand(10, COPPER_BAR, 6)], [order(received_qty=4)], {}, {})
        self.assertEqual((out[0].action, out[0].net_quantity), ("skip", 0))
        out = reconcile_demand([Demand(10, COPPER_BAR, 10)], [order(quantity=3)], {}, {})
        self.assertEqual((out[0].action, out[0].net_quantity), ("create", 7))

    def test_stock_and_in_flight_shared_not_double_counted(self):
        ds = [Demand(10, COPPER_BAR, 10), Demand(11, COPPER_BAR, 10)]
        out = {d.key: d for d in reconcile_demand(ds, [], {COPPER_BAR: 12}, {COPPER_BAR: 3})}
        self.assertEqual(out[(10, COPPER_BAR)].action, "skip")        # 10 from stock
        self.assertEqual(out[(11, COPPER_BAR)].covered_by_stock, 2)   # remaining 2
        self.assertEqual(out[(11, COPPER_BAR)].covered_by_in_flight, 3)
        self.assertEqual(out[(11, COPPER_BAR)].net_quantity, 5)

    def test_reservations_reduce_available_stock(self):
        out = reconcile_demand([Demand(10, COPPER_BAR, 10)], [], {COPPER_BAR: 10}, {}, {COPPER_BAR: 8})
        self.assertEqual((out[0].covered_by_stock, out[0].net_quantity), (2, 8))

    def test_several_gatherers_in_flight_sum_into_one_supply(self):
        in_flight = {COPPER_BAR: 4 + 4}  # caller sums per-gatherer claims
        out = reconcile_demand([Demand(10, COPPER_BAR, 10)], [], {}, in_flight)
        self.assertEqual(out[0].net_quantity, 2)

    def test_synthetic_yields_and_is_capped(self):
        ds = [Demand(10, COPPER_BAR, 5, ORIGIN_SYNTHETIC), Demand(11, COPPER_BAR, 5, ORIGIN_SYNTHETIC),
              Demand(12, BRONZE_SHORTSWORD, 1)]
        out = reconcile_demand(ds, [], {}, {}, max_synthetic=1)
        self.assertEqual(out[0].origin, ORIGIN_REAL)
        acts = [(d.key[0], d.action) for d in out]
        self.assertEqual(acts, [(12, "create"), (10, "create"), (11, "skip")])
        self.assertIn("synthetic", out[1].why)
        none = reconcile_demand(ds, [], {}, {}, max_synthetic=0)
        self.assertEqual([d.action for d in none if d.origin == ORIGIN_SYNTHETIC], ["skip", "skip"])

    def test_cancellation_and_changed_demand(self):
        out = reconcile_demand([Demand(10, COPPER_BAR, 0, cancelled=True)], [order()], {}, {})
        self.assertEqual((out[0].action, out[0].why), ("skip", "demand cancelled"))
        # demand shrank from 10 to 4 while an order owes 6: nothing new is created
        out = reconcile_demand([Demand(10, COPPER_BAR, 4)], [order(received_qty=4)], {}, {})
        self.assertEqual((out[0].action, out[0].net_quantity), ("skip", 0))

    def test_expired_order_does_not_cover_demand(self):
        out = reconcile_demand([Demand(10, COPPER_BAR, 10)], [order(status="expired")], {}, {})
        self.assertEqual((out[0].action, out[0].net_quantity), ("create", 10))

    def test_deterministic_input_order_independent(self):
        ds = [Demand(11, COPPER_BAR, 6), Demand(10, COPPER_BAR, 6)]
        a = reconcile_demand(ds, [], {COPPER_BAR: 6}, {})
        b = reconcile_demand(list(reversed(ds)), [], {COPPER_BAR: 6}, {})
        self.assertEqual(a, b)


class Recipes(unittest.TestCase):
    base = dict(recipe_known=True, skill_value=300, recipe_min_skill=100, recipe_grey_at=200,
                skill_cap=300, order_outstanding=0, reagents_available=True)

    def check(self, **kw):
        return recipe_eligibility(**{**self.base, **kw})

    def test_capped_alchemist_grey_potion_without_demand_refused(self):
        self.assertFalse(self.check().eligible)

    def test_capped_commission_with_demand_allowed(self):
        r = self.check(order_outstanding=3)
        self.assertEqual((r.eligible, r.purpose), (True, "work_order"))

    def test_never_bypasses_recipe_skill_or_reagents(self):
        self.assertFalse(self.check(recipe_known=False, order_outstanding=3).eligible)
        self.assertFalse(self.check(skill_value=50, order_outstanding=3).eligible)
        self.assertFalse(self.check(reagents_available=False, order_outstanding=3).eligible)

    def test_expired_claim_no_outstanding_stops_production(self):
        self.assertFalse(self.check(order_outstanding=outstanding_quantity(order(status="expired"))).eligible)

    def test_skill_leveling_unaffected(self):
        r = self.check(skill_value=150, skill_cap=300)
        self.assertEqual((r.eligible, r.purpose), (True, "skill_advancement"))


class AmbitionFixture(unittest.TestCase):
    """Need -> material acquisition -> craft -> delivery -> equipment use, over four sessions."""

    def test_multi_session_progression(self):
        requester, crafter_skill = 10, 160
        sword = BRONZE_SHORTSWORD
        orders: list[dict] = []
        stock = {COPPER_BAR: 0}
        flight = {COPPER_BAR: 0}

        # Session 1: genuine gear need exists; materials and sword both uncovered.
        need = [Demand(requester, sword, 1, ORIGIN_REAL, "gear_ambition")]
        d = reconcile_demand(need, orders, stock, flight)
        self.assertEqual((d[0].action, d[0].net_quantity), ("create", 1))
        orders.append(order(id=1, requester_guid=requester, item_entry=sword, quantity=1))
        mats = [Demand(requester, COPPER_BAR, 6, ORIGIN_PROJECT, "project:sword")]
        d = reconcile_demand(mats, orders, stock, flight)
        self.assertEqual(d[0].net_quantity, 6)
        flight[COPPER_BAR] = 6                       # a gatherer claims all 6

        # Session 2: gatherer is partway; repeating the request must not duplicate supply.
        stock[COPPER_BAR], flight[COPPER_BAR] = 2, 4
        d = reconcile_demand(mats, orders, stock, flight)
        self.assertEqual((d[0].action, d[0].net_quantity), ("skip", 0))

        # Session 3: materials arrive; crafter may craft because the order is verified and outstanding.
        stock[COPPER_BAR], flight[COPPER_BAR] = 6, 0
        d = reconcile_demand(mats, orders, stock, flight)
        self.assertEqual(d[0].action, "skip")
        chk = recipe_eligibility(recipe_known=True, skill_value=crafter_skill, recipe_min_skill=130,
                                 recipe_grey_at=170, skill_cap=300,
                                 order_outstanding=outstanding_quantity(orders[0]), reagents_available=True)
        self.assertTrue(chk.eligible)
        orders[0].update(produced_qty=1, status="claimed")
        self.assertFalse(fulfillment_evidence(orders[0], []).complete)

        # Session 4: delivered, but not complete until actually equipped.
        orders[0].update(received_qty=1, status="delivered")
        self.assertEqual(fulfillment_evidence(orders[0], []).reason, "received but not observed equipped")
        done = fulfillment_evidence(orders[0], [sword])
        self.assertTrue(done.complete)
        # Demand gone: a delivered order no longer covers a NEW identical need (changed demand).
        d = reconcile_demand(need, orders, stock, flight)
        self.assertEqual(d[0].action, "create")

    def test_cancellation_mid_project_releases_nothing_fictitious(self):
        o = order(item_entry=BRONZE_SHORTSWORD, quantity=1, produced_qty=0, status="cancelled")
        self.assertEqual(fulfillment_evidence(o, [BRONZE_SHORTSWORD]).reason, "order cancelled")


if __name__ == "__main__":
    unittest.main()
