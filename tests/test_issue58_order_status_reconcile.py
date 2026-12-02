"""Issues #34/#58: an order intention closes only on an observed terminal status."""
import tempfile
import unittest
from pathlib import Path

from hearthcore.bridge import BrainStore, fetch_order_statuses
from hearthcore.memory import MemoryEngine

NOW = 1_800_000_000
COMP = {"guid": 101, "name": "Brannoc", "slug": "brannoc", "level": 28, "skills": {}}


class OrderStatusReconcile(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        path = Path(self._tmp.name) / "brain.db"
        BrainStore(path)
        self.mem = MemoryEngine(path)
        self.mem.record_plan_intention("brannoc", {"primary_goal_id": "guild_order:7:brannoc"}, "Rough Stone", NOW)

    def tearDown(self):
        self._tmp.cleanup()

    def test_legacy_bounded_view_wrongly_closes_oldest_order(self):
        # Documents the original defect: 16 newer open orders hide order 7 from the bounded set.
        self.assertEqual(self.mem.held_order_ids("brannoc"), [7])
        self.mem.reconcile_intentions(COMP, set(range(100, 116)), NOW + 5)
        self.assertEqual(self.mem.held_order_ids("brannoc"), [])

    def test_oldest_open_order_stays_open_with_status_map(self):
        self.mem.reconcile_intentions(COMP, set(range(100, 120)), NOW + 5, order_status={7: "open"})
        self.assertEqual(self.mem.held_order_ids("brannoc"), [7])

    def test_unknown_order_stays_open(self):
        self.mem.reconcile_intentions(COMP, set(), NOW + 5, order_status={})
        self.assertEqual(self.mem.held_order_ids("brannoc"), [7])

    def test_claimed_stays_open_terminal_closes(self):
        self.mem.reconcile_intentions(COMP, set(), NOW + 5, order_status={7: "claimed"})
        self.assertEqual(self.mem.held_order_ids("brannoc"), [7])
        self.mem.reconcile_intentions(COMP, set(), NOW + 6, order_status={7: "delivered"})
        self.assertEqual(self.mem.held_order_ids("brannoc"), [])

    def test_expired_closes(self):
        self.mem.reconcile_intentions(COMP, set(), NOW + 5, order_status={7: "expired"})
        self.assertEqual(self.mem.held_order_ids("brannoc"), [])

    def test_fetch_order_statuses_uses_exact_ids_without_limit(self):
        seen = []

        def fake(sql):
            seen.append(sql)
            return [["7", "open"], ["9", "delivered"]]

        out = fetch_order_statuses([9, 7, 7, -1, 0], fake)
        self.assertEqual(out, {7: "open", 9: "delivered"})
        self.assertIn("IN (7,9)", seen[0])
        self.assertNotIn("LIMIT", seen[0])
        self.assertEqual(fetch_order_statuses([], fake), {})


if __name__ == "__main__":
    unittest.main()
