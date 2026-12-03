"""Nexus provenance audit: an administrative close is not proof of gameplay."""
import tempfile
import unittest
from pathlib import Path

from hearthcore.bridge import BrainStore
from hearthcore.memory import MemoryEngine
from hearthcore.nexus_provenance import (
    PROV_ACTIVE, PROV_ADMIN, PROV_UNVERIFIED, PROV_VERIFIED, admin_close_event, audit_orders, classify_order,
)

BASE = {"id": 7, "requester_guid": 10, "crafter_guid": 20, "attempt_id": 3, "quantity": 4,
        "produced_qty": 4, "received_qty": 4, "created_at": 1000, "updated_at": 2000, "status": "delivered"}
EV = {"guid": 20, "partner_guid": 10, "event_type": "work_order",
      "summary": "Delivered Linen Bandage x4 in the guild bank for Aldric (guild work order)", "created_at": 1990}


class Classify(unittest.TestCase):
    def test_native_delivery_with_event_is_verified(self):
        p = classify_order(BASE, [EV])
        self.assertEqual(p.label, PROV_VERIFIED)
        self.assertTrue(p.counts_as_gameplay)

    def test_requester_side_event_also_verifies(self):
        ev = dict(EV, guid=10, partner_guid=20, summary="Kelda delivered x4 for my work order")
        self.assertEqual(classify_order(BASE, [ev]).label, PROV_VERIFIED)

    def test_legacy_admin_complete_looks_like_delivery_but_is_unverified(self):
        # the old Complete wrote status=delivered and set both counters to quantity; no attempt, no crafter
        legacy = dict(BASE, attempt_id=0, crafter_guid=0)
        p = classify_order(legacy, [])
        self.assertEqual(p.label, PROV_UNVERIFIED)
        self.assertFalse(p.counts_as_gameplay)

    def test_legacy_close_of_claimed_order_has_counters_but_no_event(self):
        p = classify_order(BASE, [])   # claimed order closed the old way: attempt and crafter exist
        self.assertEqual(p.label, PROV_UNVERIFIED)
        self.assertIn("no native delivery event", " ".join(p.reasons))

    def test_event_for_other_people_or_outside_window_does_not_verify(self):
        self.assertEqual(classify_order(BASE, [dict(EV, partner_guid=99)]).label, PROV_UNVERIFIED)
        self.assertEqual(classify_order(BASE, [dict(EV, created_at=5000)]).label, PROV_UNVERIFIED)
        self.assertEqual(classify_order(BASE, [dict(EV, event_type="craft_done")]).label, PROV_UNVERIFIED)

    def test_admin_closed_never_counts(self):
        row = dict(BASE, status="admin_closed", produced_qty=0, received_qty=0)
        p = classify_order(row, [EV])
        self.assertEqual(p.label, PROV_ADMIN)
        self.assertFalse(p.counts_as_gameplay)

    def test_active_orders(self):
        self.assertEqual(classify_order(dict(BASE, status="claimed"), []).label, PROV_ACTIVE)

    def test_admin_event_is_factual_and_not_a_milestone(self):
        ev = admin_close_event({"id": 7, "item_name": "Linen Bandage", "requester_guid": 10, "crafter_guid": 20}, 3000)
        self.assertEqual(ev["event_type"], "order_admin_close")
        self.assertIn("not a delivery", ev["summary"])
        from hearthcore.memory import MILESTONE_EVENT_TYPES
        self.assertNotIn(ev["event_type"], MILESTONE_EVENT_TYPES)
        self.assertLessEqual(len(ev["event_type"]), 24)
        self.assertLessEqual(len(ev["summary"]), 200)

    def test_audit_flags_only_unproven_rows(self):
        rows = [BASE, dict(BASE, id=8, attempt_id=0, crafter_guid=0), dict(BASE, id=9, status="admin_closed")]
        out = audit_orders(rows, [EV])
        self.assertEqual(out["counts"][PROV_VERIFIED], 1)
        self.assertEqual([f["id"] for f in out["unverified"]], [8])


class IntentionsAreNotCompletedByNonDelivery(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        path = Path(self._tmp.name) / "brain.db"
        BrainStore(path)
        self.mem = MemoryEngine(path)
        self.comp = {"guid": 101, "name": "Brannoc", "slug": "brannoc", "level": 28, "skills": {}}
        self.mem.record_plan_intention("brannoc", {"primary_goal_id": "guild_order:7:brannoc"}, "Rough Stone", 1_800_000_000)

    def tearDown(self):
        self._tmp.cleanup()

    def _status(self):
        with self.mem._conn() as db:
            r = db.execute("SELECT status, evidence FROM intentions WHERE character_id='brannoc'").fetchone()
        return r["status"], r["evidence"]

    def test_admin_closed_is_not_completed(self):
        """Master (#184) closes any observed non-delivered terminal status as 'cancelled'. An operator close must never complete."""
        self.mem.reconcile_intentions(self.comp, set(), 1_800_000_010, order_statuses={7: "admin_closed"})
        status, evidence = self._status()
        self.assertEqual(status, "cancelled")
        self.assertIn("admin_closed", evidence)
        self.assertEqual(self.mem.recent_completed_intentions(), [])

    def test_expired_is_not_completed(self):
        self.mem.reconcile_intentions(self.comp, set(), 1_800_000_010, order_statuses={7: "expired"})
        self.assertEqual(self._status()[0], "expired")

    def test_delivered_still_completes(self):
        self.mem.reconcile_intentions(self.comp, set(), 1_800_000_010, order_statuses={7: "delivered"})
        self.assertEqual(self._status()[0], "completed")


if __name__ == "__main__":
    unittest.main()


class AuditFromSql(unittest.TestCase):
    def test_read_only_audit_issues_only_selects(self):
        from hearthcore.nexus_provenance import audit_from_sql
        seen = []

        def fake(sql):
            seen.append(sql)
            if "companion_work_orders" in sql:
                return [["7", "10", "20", "3", "2570", "4", "4", "4", "delivered", "1000", "2000"],
                        ["8", "10", "0", "0", "2570", "4", "4", "4", "delivered", "1000", "2000"],
                        ["9", "11", "21", "4", "2571", "1", "0", "0", "admin_closed", "1000", "2000"]]
            return [["20", "10", "work_order", "Delivered Boots x4 by mail for Aldric (guild work order)", "1990"]]

        out = audit_from_sql(fake, since_ts=500, limit=50)
        self.assertTrue(all(s.lstrip().upper().startswith("SELECT") for s in seen))
        self.assertEqual(out["rows_checked"], 3)
        self.assertEqual(out["counts"], {PROV_VERIFIED: 1, PROV_UNVERIFIED: 1, PROV_ADMIN: 1})
        self.assertEqual([f["id"] for f in out["unverified"]], [8])
        self.assertIn("not proof of tampering", out["note"])
