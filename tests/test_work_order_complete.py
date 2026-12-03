#!/usr/bin/env python3
"""Tests for Work Orders #ID display and dashboard Complete endpoint."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from hearthcore import character_ctl

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_PY = REPO_ROOT / "azeroth-watch" / "server.py"
INDEX_HTML = REPO_ROOT / "azeroth-watch" / "static" / "index.html"
APP_JS = REPO_ROOT / "azeroth-watch" / "static" / "app.js"


def _load_aw_server():
    aw_dir = str(REPO_ROOT / "azeroth-watch")
    if aw_dir not in sys.path:
        sys.path.insert(0, aw_dir)
    spec = importlib.util.spec_from_file_location("aw_server_wo_test", SERVER_PY)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class _DummyCollector:
    def get_snapshot(self):
        return 1, {"order_board": [], "work_orders": []}

    def refresh_once(self):
        pass


class TestCompleteWorkOrderCtl(unittest.TestCase):
    def test_complete_open_order_is_administrative_close_not_delivery(self) -> None:
        """Audit (Nexus): an operator click must never look like a verified craft or delivery."""
        calls: list[str] = []

        def fake_sql(sql: str) -> str:
            calls.append(sql)
            if sql.lstrip().upper().startswith("SELECT"):
                return "139\tWonky\tBrannoc\tSilk Cloth\t40\topen\t7\t0\n"
            return ""

        res = character_ctl.complete_work_order(139, sql_exec=fake_sql, now_ts=1796200000)
        self.assertTrue(res["ok"])
        self.assertEqual(res["order_id"], 139)
        self.assertEqual(res["status"], "admin_closed")
        self.assertEqual(res["provenance"], "administrative")
        self.assertEqual(res["item_name"], "Silk Cloth")
        self.assertEqual(len(calls), 2)
        write = calls[1]
        self.assertIn("SET status = 'admin_closed'", write)
        self.assertIn("WHERE id = 139 AND status IN ('open', 'claimed')", write)
        # no fabricated gameplay counters, no delivered status
        self.assertNotIn("'delivered'", write)
        self.assertNotIn("produced_qty", write)
        self.assertNotIn("received_qty", write)
        # a factual, non-milestone history row says what really happened
        self.assertIn("INSERT INTO companion_events", write)
        self.assertIn("'order_admin_close'", write)
        self.assertIn("not a delivery", write)
        self.assertNotIn("'work_order'", write)

    def test_close_without_known_requester_skips_history_row(self) -> None:
        calls: list[str] = []

        def fake_sql(sql: str) -> str:
            calls.append(sql)
            return "139\tWonky\tBrannoc\tSilk Cloth\t40\topen\n" if sql.lstrip().upper().startswith("SELECT") else ""

        character_ctl.complete_work_order(139, sql_exec=fake_sql, now_ts=1796200000)
        self.assertNotIn("INSERT INTO companion_events", calls[1])

    def test_item_name_with_quote_is_escaped_in_history_row(self) -> None:
        calls: list[str] = []

        def fake_sql(sql: str) -> str:
            calls.append(sql)
            return "9\tA\tB\tDruid's Hide\t1\tclaimed\t7\t8\n" if sql.lstrip().upper().startswith("SELECT") else ""

        character_ctl.complete_work_order(9, sql_exec=fake_sql, now_ts=1796200000)
        self.assertIn("Druid\\'s Hide", calls[1])

    def test_rejects_already_delivered_order(self) -> None:
        def fake_sql(sql: str) -> str:
            return "139\tWonky\tBrannoc\tSilk Cloth\t40\tdelivered\n"

        with self.assertRaises(character_ctl.Invalid):
            character_ctl.complete_work_order(139, sql_exec=fake_sql)

    def test_rejects_missing_order(self) -> None:
        with self.assertRaises(KeyError):
            character_ctl.complete_work_order(999999, sql_exec=lambda _: "")

    def test_rejects_non_positive_id(self) -> None:
        with self.assertRaises(character_ctl.Invalid):
            character_ctl.complete_work_order(0, sql_exec=lambda _: "")
        with self.assertRaises(character_ctl.Invalid):
            character_ctl.complete_work_order(-5, sql_exec=lambda _: "")


class TestWorkOrderCompleteHTTP(unittest.TestCase):
    def setUp(self) -> None:
        self.aw = _load_aw_server()
        self.tmp = tempfile.TemporaryDirectory()
        self.audit = Path(self.tmp.name) / "audit.log"
        self.settings = Path(self.tmp.name) / ".env"
        self.settings.write_text("", encoding="utf-8")
        self.token = "test-admin-secret-token-1234"
        self.completed: list[int] = []

        class FakeCtl:
            Invalid = character_ctl.Invalid

            def complete_work_order(_, oid: int):
                if oid == 404:
                    raise KeyError("Work order #404 not found")
                if oid <= 0:
                    raise character_ctl.Invalid("Invalid order_id")
                self.completed.append(oid)
                return {"ok": True, "order_id": oid, "item_name": "Small Silk Pack", "status": "admin_closed"}

        handler = self.aw.make_handler(
            _DummyCollector(),
            admin_token=self.token,
            audit_path=self.audit,
            character_ctl=FakeCtl(),
        )
        self.srv = self.aw.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def _post(self, path: str, payload: dict, token: str | None = None):
        headers = {
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{self.port}",
        }
        if token:
            headers["X-Azeroth-Admin-Token"] = token
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_requires_admin_auth(self) -> None:
        code, body = self._post("/api/work-orders/complete", {"order_id": 139})
        self.assertEqual(code, 401)
        self.assertFalse(body["ok"])
        self.assertEqual(self.completed, [])

    def test_completes_when_authenticated(self) -> None:
        code, body = self._post("/api/work-orders/complete", {"order_id": 139}, token=self.token)
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(self.completed, [139])

    def test_returns_404_when_missing(self) -> None:
        code, body = self._post("/api/work-orders/complete", {"order_id": 404}, token=self.token)
        self.assertEqual(code, 404)
        self.assertFalse(body["ok"])

    def test_ui_includes_order_id_and_complete_button(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        js = APP_JS.read_text(encoding="utf-8")
        self.assertIn('<th class="num">#</th>', html)
        self.assertIn("order-complete-btn", js)
        self.assertIn("/api/work-orders/complete", js)


if __name__ == "__main__":
    unittest.main()
