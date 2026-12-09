"""Issue #228: guarded cancel of a published MySQL opportunity."""
from __future__ import annotations

import unittest

from hearthcore.native_lfg_bridge import build_cancel_statement, cancel_published_opportunity


class BuildCancelStatementTests(unittest.TestCase):
    def test_guards_state_and_id(self) -> None:
        ok, sql = build_cancel_statement(17, "restart_stranded_party")
        self.assertTrue(ok)
        self.assertIn("WHERE id = 17 AND state IN ('assembling', 'active')", sql)
        self.assertIn("outcome_reason = 'restart_stranded_party'", sql)

    def test_rejects_bad_id(self) -> None:
        self.assertEqual(build_cancel_statement(0, "x"), (False, "invalid_opportunity_id"))

    def test_rejects_unsafe_reason(self) -> None:
        self.assertEqual(build_cancel_statement(5, "x'; DROP TABLE t;--"), (False, "invalid_reason"))
        self.assertEqual(build_cancel_statement(5, ""), (False, "invalid_reason"))


class CancelPublishedOpportunityTests(unittest.TestCase):
    def test_reports_ok_when_row_is_aborted(self) -> None:
        calls: list[str] = []

        def fake_sql(sql: str):
            calls.append(sql)
            if sql.startswith("SELECT"):
                return [["aborted", "diagnostic"]]
            return []

        res = cancel_published_opportunity(16, "diagnostic", fake_sql)
        self.assertEqual(res, {"ok": True, "opportunity_id": 16, "outcome_reason": "diagnostic"})
        self.assertEqual(len(calls), 2)

    def test_reports_failure_when_state_did_not_change(self) -> None:
        def fake_sql(sql: str):
            return [["active", ""]] if sql.startswith("SELECT") else []

        res = cancel_published_opportunity(16, "diagnostic", fake_sql)
        self.assertFalse(res["ok"])
        self.assertTrue(res["reason"].startswith("cancel_not_applied"))

    def test_reports_missing_readback(self) -> None:
        res = cancel_published_opportunity(16, "diagnostic", lambda sql: [])
        self.assertEqual(res, {"ok": False, "reason": "cancel_readback_missing"})


if __name__ == "__main__":
    unittest.main()
