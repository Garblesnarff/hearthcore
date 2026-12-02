"""Deterministic equipment-upgrade project: need -> ... -> equipped -> recorded (synthetic evidence).

Evidence level: unit tests over pure logic with synthetic rows. Not a native or live run.
"""
import json
import unittest
from pathlib import Path

from hearthcore.nexus_project import BLOCKED, DONE, INVALID, PENDING, STAGES, evaluate_project

ROOT = Path(__file__).resolve().parent.parent
REQ, CRAFT, ITEM = 10, 20, 2570

NEED = {"requester_guid": REQ, "slot": "feet", "item_entry": ITEM, "upgrade": True, "observed_at": 1000}
MATS = [{"item": 2589, "required": 4, "secured": 4}, {"item": 2320, "required": 1, "secured": 1}]


def order(**kw):
    base = {"id": 7, "requester_guid": REQ, "crafter_guid": CRAFT, "attempt_id": 3, "item_entry": ITEM,
            "quantity": 1, "produced_qty": 1, "received_qty": 1, "status": "delivered",
            "created_at": 1100, "updated_at": 2000}
    base.update(kw)
    return base


CRAFT_EV = {"guid": CRAFT, "partner_guid": 0, "event_type": "craft_done", "summary": "Crafted Boots", "created_at": 1900}
DELIVER_EV = {"guid": CRAFT, "partner_guid": REQ, "event_type": "work_order",
              "summary": "Delivered Boots x1 by mail for Aldric (guild work order)", "created_at": 1995}
WORN_AFTER = {"guid": REQ, "item_entry": ITEM, "observed_at": 2100}


def run(**kw):
    args = dict(need=NEED, order=order(), materials=MATS, events=[CRAFT_EV, DELIVER_EV],
                equipment_observations=[WORN_AFTER], now=2200)
    args.update(kw)
    return evaluate_project(**args)


class Project(unittest.TestCase):
    def test_full_chain_completes_and_writes_verified_history(self):
        r = run()
        self.assertTrue(r.complete)
        self.assertEqual(r.outcome, "complete")
        self.assertEqual([s.state for s in r.stages], [DONE] * len(STAGES))
        self.assertEqual(r.history_row["event_type"], "gear_upgrade")
        self.assertIn("[verified]", r.history_row["summary"])
        self.assertEqual(r.history_row["partner_guid"], CRAFT)

    def test_admin_close_is_not_proof(self):
        r = run(order=order(status="admin_closed", produced_qty=0, received_qty=0), equipment_observations=[])
        self.assertFalse(r.complete)
        self.assertEqual(r.outcome, "invalid")
        self.assertEqual(r.stage("crafter_accepted").state, INVALID)
        self.assertIsNone(r.history_row)

    def test_admin_close_cannot_be_rescued_by_later_equip(self):
        r = run(order=order(status="admin_closed"), equipment_observations=[WORN_AFTER])
        self.assertFalse(r.complete)
        self.assertIsNone(r.history_row)

    def test_legacy_admin_delivered_without_events_does_not_complete(self):
        legacy = order(attempt_id=0, crafter_guid=0)  # old Complete on an unclaimed order
        r = run(order=legacy, events=[])
        self.assertFalse(r.complete)
        self.assertEqual(r.stage("crafter_accepted").state, PENDING)

    def test_legacy_close_of_claimed_order_counters_without_events(self):
        r = run(events=[CRAFT_EV])   # craft event exists, delivery event does not
        self.assertFalse(r.complete)
        self.assertEqual(r.stage("crafted").state, DONE)
        self.assertEqual(r.stage("delivered").state, PENDING)
        self.assertIn("unverified_delivered", r.stage("delivered").reason)

    def test_counter_without_craft_event_is_not_crafted(self):
        r = run(events=[DELIVER_EV])
        self.assertEqual(r.stage("crafted").state, PENDING)
        self.assertFalse(r.complete)

    def test_no_measured_upgrade_means_no_project(self):
        r = run(need=dict(NEED, upgrade=False))
        self.assertEqual(r.outcome, "invalid")
        self.assertEqual(r.stage("need_identified").state, INVALID)

    def test_cancelled_demand_blocks_everything(self):
        r = run(demand_cancelled=True)
        self.assertEqual(r.outcome, "cancelled")
        self.assertFalse(r.complete)
        self.assertEqual(r.stage("delivered").state, BLOCKED)
        self.assertIsNone(r.history_row)

    def test_stale_expired_order_blocks_project(self):
        r = run(order=order(status="expired", produced_qty=0, received_qty=0))
        self.assertEqual(r.outcome, "stale")
        self.assertFalse(r.complete)

    def test_missing_materials_stop_before_crafting(self):
        r = run(materials=[{"item": 2589, "required": 4, "secured": 2}], order=order(status="claimed", produced_qty=0, received_qty=0))
        self.assertEqual(r.stage("materials_secured").state, PENDING)
        self.assertEqual(r.stage("crafted").state, PENDING)

    def test_item_worn_before_delivery_is_not_this_upgrade(self):
        r = run(equipment_observations=[{"guid": REQ, "item_entry": ITEM, "observed_at": 1500}])
        self.assertEqual(r.outcome, "invalid")
        self.assertEqual(r.stage("equipped").state, INVALID)
        self.assertFalse(r.complete)

    def test_other_character_wearing_it_does_not_count(self):
        r = run(equipment_observations=[{"guid": 99, "item_entry": ITEM, "observed_at": 2100}])
        self.assertEqual(r.stage("equipped").state, PENDING)
        self.assertFalse(r.complete)

    def test_order_for_other_requester_is_invalid(self):
        r = run(order=order(requester_guid=99))
        self.assertEqual(r.stage("crafter_accepted").state, INVALID)

    def test_self_crafted_is_not_acceptance(self):
        r = run(order=order(crafter_guid=REQ))
        self.assertFalse(r.complete)

    def test_multi_session_progress_is_monotonic_and_history_only_at_end(self):
        snaps = [
            dict(order=None, materials=[], events=[], equipment_observations=[]),
            dict(order=order(status="open", crafter_guid=0, attempt_id=0, produced_qty=0, received_qty=0), materials=[], events=[], equipment_observations=[]),
            dict(order=order(status="claimed", produced_qty=0, received_qty=0), materials=[{"item": 2589, "required": 4, "secured": 1}], events=[], equipment_observations=[]),
            dict(order=order(status="claimed", produced_qty=1, received_qty=0), events=[CRAFT_EV], equipment_observations=[]),
            dict(equipment_observations=[]),
            dict(),
        ]
        done_counts = []
        for s in snaps:
            r = run(**s)
            done_counts.append(sum(1 for st in r.stages if st.state == DONE))
            if s is not snaps[-1]:
                self.assertIsNone(r.history_row)
        self.assertEqual(done_counts, sorted(done_counts))
        self.assertEqual(done_counts[-1], len(STAGES))

    def test_deterministic(self):
        self.assertEqual(run(), run())


class ScenarioFiles(unittest.TestCase):
    def test_nexus_scenarios_are_valid_json_and_synthetic_only(self):
        files = sorted((ROOT / "experiments" / "nexus").glob("*.json"))
        self.assertGreaterEqual(len(files), 3)
        for f in files:
            d = json.loads(f.read_text())
            self.assertEqual(d["spec_version"], 1, f.name)
            self.assertFalse(d["safety"]["production_access"], f.name)
            self.assertFalse(d["safety"]["live_characters"], f.name)
            self.assertFalse(d["safety"]["paid_api"], f.name)
            for c in d["initial_state"]["characters"]:
                self.assertTrue(c["synthetic"], f.name)

    def test_scenarios_validate_against_crucible_spec_when_present(self):
        try:
            from hearthcore.crucible import spec  # PR #175
        except ImportError:
            self.skipTest("hearthcore.crucible not on this branch (PR #175)")
        for f in sorted((ROOT / "experiments" / "nexus").glob("*.json")):
            errs = spec.validate_scenario(json.loads(f.read_text()))
            self.assertEqual(errs, [], f"{f.name}: {errs}")


if __name__ == "__main__":
    unittest.main()
