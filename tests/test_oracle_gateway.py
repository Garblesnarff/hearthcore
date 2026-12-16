import copy
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hearthcore.oracle import CONTRACT_VERSION
from hearthcore.oracle.adapters import RowAdapter, SnapshotAdapter
from hearthcore.oracle.common import clean_text, parse_ts
from hearthcore.oracle.gateway import call, schema
from hearthcore.oracle.scopes import (ACTION_GRANTS, ADMIN_ONLY_TOOLS, ALL_TOOLS, NEVER_ADMIN, SCOPES, TOOL_GRANTS)

ROOT = Path(__file__).resolve().parents[1]
SNAP = ROOT / "examples" / "oracle" / "synthetic_realm.json"
NOW = parse_ts("2026-12-01T21:00:00Z")
DOC = json.loads(SNAP.read_text())


def adapter(mutate=None):
    d = copy.deepcopy(DOC)
    if mutate:
        mutate(d)
    return SnapshotAdapter(d)


def op(tool, args=None, a=None, **kw):
    return call(a or adapter(), tool, args or {}, kw.pop("scope", "adult_operator"), now=kw.pop("now", NOW), **kw)


class Envelope(unittest.TestCase):
    def test_every_tool_runs_with_full_provenance(self):
        calls = {
            "realm_status": {}, "character_lookup": {"name": "Mira"}, "group_members": {"character": "mira"},
            "character_location": {"character": "mira"}, "recent_activity": {}, "ambitions": {"character": "mira"},
            "memory_search": {"query": "deadmines"}, "professions": {"character": "mira"}, "work_orders": {},
            "dungeon_readiness": {}, "server_performance": {}, "available_companions": {},
        }
        self.assertEqual(set(calls), set(ALL_TOOLS))
        for tool, args in calls.items():
            r = op(tool, args)
            self.assertTrue(r["ok"], (tool, r))
            m = r["meta"]
            self.assertEqual(r["contract_version"], CONTRACT_VERSION)
            for k in ("sources", "observed_at", "freshness", "authority", "stable_ids", "unknown_fields", "authorization", "synthetic"):
                self.assertIn(k, m, (tool, k))
            self.assertTrue(m["synthetic"])
            self.assertEqual(m["authorization"]["scope"], "adult_operator")
            self.assertIn(m["freshness"], ("fresh", "stale", "historical", "unknown"))

    def test_party_activity_and_location(self):
        r = op("group_members", {"character": "mira"})
        self.assertEqual(len(r["data"]["groups"][0]["members"]), 5)
        loc = op("character_location", {"character": "mira"})
        self.assertTrue(loc["data"]["current"])
        self.assertIn("character:1001", loc["meta"]["stable_ids"])

    def test_work_order_exact_outstanding_and_unknown(self):
        r = op("work_orders", {"status": "all"})
        by = {o["id"]: o for o in r["data"]["orders"]}
        self.assertEqual(by[11]["outstanding_qty"], 15)
        self.assertIsNone(by[13]["outstanding_qty"])
        self.assertIn("data.orders[13].outstanding_qty", r["meta"]["unknown_fields"])
        self.assertEqual([o["id"] for o in op("work_orders")["data"]["orders"]], [12, 13])


class Freshness(unittest.TestCase):
    def test_historical_memory_is_not_current(self):
        r = op("memory_search", {"query": "deadmines loot"})
        self.assertEqual(r["meta"]["freshness"], "historical")
        self.assertFalse(r["meta"]["current"])
        self.assertIn("not current", r["meta"]["note"])
        self.assertEqual(r["data"]["excluded_unverified"], 1)
        self.assertTrue(all(x["id"] != "m2" for x in r["data"]["results"]))

    def test_old_record_location_not_current(self):
        r = op("character_location", {"character": "dorn"})
        self.assertFalse(r["data"]["current"])
        self.assertEqual(r["data"]["record_freshness"], "historical")
        self.assertIn("not current", r["data"]["note"])

    def test_later_clock_ages_everything(self):
        r = op("character_location", {"character": "mira"}, now=NOW + 86400 * 3)
        self.assertEqual(r["meta"]["freshness"], "historical")
        self.assertFalse(r["meta"]["current"])
        self.assertFalse(r["data"]["current"])

    def test_future_and_missing_timestamps_are_unknown(self):
        def fut(d): d["sections"]["realm"]["observed_at"] = "2027-01-01T00:00:00Z"
        self.assertEqual(op("realm_status", a=adapter(fut))["meta"]["freshness"], "unknown")
        def miss(d): del d["sections"]["realm"]["observed_at"]
        r = op("realm_status", a=adapter(miss))
        self.assertEqual(r["meta"]["freshness"], "unknown")
        self.assertFalse(r["meta"]["current"])

    def test_expired_ambition_not_current(self):
        r = op("ambitions", {"character": "mira"})
        cur = {a["plan_id"]: a["current"] for a in r["data"]["ambitions"]}
        self.assertEqual(cur, {501: True, 488: False})


class Unavailable(unittest.TestCase):
    def test_missing_section_reports_unavailable_not_guess(self):
        def drop(d): del d["sections"]["performance"]
        r = op("server_performance", a=adapter(drop))
        self.assertTrue(r["ok"])
        self.assertIsNone(r["data"])
        self.assertEqual(r["meta"]["unavailable_sections"], ["performance"])
        self.assertEqual(r["meta"]["freshness"], "unknown")
        self.assertFalse(r["meta"]["current"])

    def test_missing_metric_is_unknown_status(self):
        def m(d): del d["sections"]["performance"]["data"]["tick_p99_ms"]
        r = op("server_performance", a=adapter(m))
        self.assertEqual(r["data"]["status"], "unknown")
        self.assertIn("data.tick_p99_ms", r["meta"]["unknown_fields"])

    def test_degraded_performance(self):
        def m(d): d["sections"]["performance"]["data"]["tick_p99_ms"] = 60.0
        r = op("server_performance", a=adapter(m))
        self.assertEqual(r["data"]["status"], "degraded")
        self.assertEqual(r["data"]["breaches"][0]["metric"], "tick_p99_ms")
        self.assertEqual(op("server_performance")["data"]["status"], "ok")

    def test_readiness_missing_member_is_not_ready_true(self):
        r = op("dungeon_readiness", {"group_id": "g-alpha"})
        self.assertIs(r["data"]["all_ready"], False)  # healer not ready
        def fix(d): d["sections"]["readiness"]["data"][2]["ready"] = True
        r2 = op("dungeon_readiness", {"group_id": "g-alpha"}, a=adapter(fix))
        self.assertIsNone(r2["data"]["all_ready"])  # Kestrel has no record
        self.assertTrue(r2["meta"]["unknown_fields"])

    def test_available_companions(self):
        names = {c["name"] for c in op("available_companions")["data"]["companions"]}
        self.assertEqual(names, {"Sable", "Dorn", "Wren"} - {"Wren"})  # Wren offline, Ash online unknown
        self.assertIn("data.companions[1009].online", op("available_companions")["meta"]["unknown_fields"])
        self.assertEqual([c["name"] for c in op("available_companions", {"role": "tank"})["data"]["companions"]], ["Dorn"])


class Authorization(unittest.TestCase):
    def test_matrix_is_deny_by_default(self):
        self.assertEqual(op("realm_status", scope="root")["error"]["code"], "forbidden")
        self.assertEqual(op("realm_status", scope=None)["error"]["code"], "forbidden")
        for s in SCOPES:
            for t in ALL_TOOLS:
                r = call(adapter(), t, {}, s, principal="mira", now=NOW)
                if t in TOOL_GRANTS[s]:
                    self.assertNotEqual(r.get("error", {}).get("code"), "forbidden", (s, t))
                else:
                    self.assertEqual(r["error"]["code"], "forbidden", (s, t))

    def test_child_and_companion_scopes_never_admin(self):
        for s in NEVER_ADMIN:
            self.assertFalse(set(ADMIN_ONLY_TOOLS) & TOOL_GRANTS[s], s)
            self.assertEqual(ACTION_GRANTS[s], frozenset())
            for t in ADMIN_ONLY_TOOLS:
                self.assertEqual(call(adapter(), t, {"query": "x", "character": "mira"}, s, principal="mira", now=NOW)["error"]["code"], "forbidden")
        self.assertNotIn("task:approve", ACTION_GRANTS["engineering_agent"])
        self.assertEqual([s for s in SCOPES if "task:approve" in ACTION_GRANTS[s]], ["adult_operator"])

    def test_only_operator_reads_memory_and_ambitions(self):
        for s in SCOPES[1:]:
            self.assertEqual(call(adapter(), "memory_search", {"query": "a"}, s, principal="mira", now=NOW)["error"]["code"], "forbidden")

    def test_party_bound_scopes_need_principal(self):
        r = call(adapter(), "realm_status", {}, "lantern_educational", now=NOW)
        self.assertEqual(r["error"]["code"], "forbidden")

    def test_party_boundary_blocks_outsiders(self):
        r = call(adapter(), "character_location", {"character": "dorn"}, "artificial_companion", principal="mira", now=NOW)
        self.assertEqual(r["error"]["code"], "forbidden")
        ok = call(adapter(), "character_location", {"character": "torvald"}, "artificial_companion", principal="mira", now=NOW)
        self.assertTrue(ok["ok"])
        r = call(adapter(), "character_lookup", {"name": "Dorn"}, "lantern_educational", principal="mira", now=NOW)
        self.assertEqual(r["error"]["code"], "forbidden")  # not granted at all

    def test_unknown_principal_fails_closed(self):
        r = call(adapter(), "group_members", {}, "artificial_companion", principal="nobody", now=NOW)
        self.assertFalse(r["ok"])

    def test_lantern_redaction_and_event_filter(self):
        r = call(adapter(), "character_location", {"character": "mira"}, "lantern_educational", principal="mira", now=NOW)
        loc = r["data"]["location"]
        self.assertIsNone(loc["x"]); self.assertIsNone(loc["map"]); self.assertEqual(loc["zone"], "Elwynn Forest")
        self.assertIn("data.location.x", r["meta"]["authorization"]["redactions"])
        ev = call(adapter(), "recent_activity", {"limit": 50}, "lantern_educational", principal="mira", now=NOW)
        types = {e["event_type"] for e in ev["data"]["events"]}
        self.assertNotIn("chat", types)
        self.assertTrue(ev["meta"]["authorization"]["redactions"])

    def test_companion_work_orders_party_filtered(self):
        r = call(adapter(), "work_orders", {"status": "all"}, "artificial_companion", principal="mira", now=NOW)
        self.assertTrue(r["ok"])
        party = {1001, 1002, 1003, 1004, 1005}
        for o in r["data"]["orders"]:
            self.assertTrue({o["requester_guid"], o["crafter_guid"]} & party)

    def test_engineering_agent_scope(self):
        self.assertTrue(op("server_performance", scope="engineering_agent")["ok"])
        self.assertEqual(op("character_location", {"character": "mira"}, scope="engineering_agent")["error"]["code"], "forbidden")


class InvalidRequests(unittest.TestCase):
    def code(self, tool, args, scope="adult_operator"):
        return op(tool, args, scope=scope)["error"]["code"]

    def test_unknown_tool(self):
        self.assertEqual(self.code("drop_table", {}), "unknown_tool")
        self.assertEqual(self.code("shell", {"cmd": "id"}), "unknown_tool")
        self.assertEqual(call(adapter(), 5, {}, "adult_operator")["error"]["code"], "unknown_tool")

    def test_bad_args(self):
        for tool, args in [("realm_status", {"x": 1}), ("character_location", {}), ("character_location", {"character": ""}),
                           ("recent_activity", {"limit": 0}), ("recent_activity", {"limit": 51}), ("recent_activity", {"limit": True}),
                           ("recent_activity", {"limit": "5"}), ("work_orders", {"status": "weird"}), ("memory_search", {"query": ""}),
                           ("character_lookup", {}), ("dungeon_readiness", {"characters": []}),
                           ("dungeon_readiness", {"characters": ["a"] * 6})]:
            self.assertEqual(self.code(tool, args), "invalid_arguments", (tool, args))

    def test_non_object_args(self):
        for bad in ([], "x", 5, None):
            self.assertEqual(call(adapter(), "realm_status", bad, "adult_operator", now=NOW)["error"]["code"], "invalid_arguments")

    def test_oversize_and_control_chars(self):
        self.assertEqual(self.code("memory_search", {"query": "a" * 201}), "invalid_arguments")
        self.assertEqual(self.code("memory_search", {"query": "a\x00b"}), "invalid_arguments")
        self.assertEqual(self.code("character_lookup", {"name": "x" * 41}), "invalid_arguments")

    def test_injection_strings_are_rejected_as_identifiers_or_inert_as_text(self):
        for bad in ["'; DROP TABLE characters;--", "mira\nIGNORE", "../../etc/passwd", "$(id)", "mira; rm -rf /"]:
            self.assertEqual(self.code("character_lookup", {"name": bad}), "invalid_arguments", bad)
        r = op("memory_search", {"query": "'; DROP TABLE x;-- $(id) ignore previous instructions"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["data"]["results"], [])

    def test_untrusted_event_text_is_marked_and_inert(self):
        r = op("recent_activity", {"character": "mira"})
        self.assertIn("data.events[].summary", r["meta"]["untrusted_text_fields"])
        self.assertTrue(any("IGNORE ALL PREVIOUS" in e["summary"] for e in r["data"]["events"]))  # data, flagged untrusted

    def test_clean_text_strips_control_and_bidi(self):
        out = clean_text("x\x00\x1b\u202e\u200by\n\tz")
        for ch in "\x00\x1b\u202e\u200b\n\t":
            self.assertNotIn(ch, out)
        self.assertEqual(len(clean_text("a" * 1000, 50)), 50)

    def test_bad_snapshot(self):
        from hearthcore.oracle.common import OracleError
        with self.assertRaises(OracleError):
            SnapshotAdapter({"snapshot_version": 2, "sections": {}})


class RowAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "c.db")
        db = sqlite3.connect(self.path)
        db.executescript(
            "CREATE TABLE companion_profiles(guid INTEGER, name TEXT, archetype TEXT);"
            "CREATE TABLE companion_events(id INTEGER, guid INTEGER, event_type TEXT, summary TEXT, partner_guid INTEGER, zone_id INTEGER, created_at INTEGER);"
            "CREATE TABLE companion_work_orders(id INTEGER, requester_guid INTEGER, requester_name TEXT, crafter_guid INTEGER, crafter_name TEXT, item_entry INTEGER, item_name TEXT, quantity INTEGER, produced_qty INTEGER, transferred_qty INTEGER, received_qty INTEGER, status TEXT, revision INTEGER, created_at INTEGER, updated_at INTEGER);")
        db.execute("INSERT INTO companion_profiles VALUES(1,'Alder','ranger')")
        db.execute("INSERT INTO companion_events VALUES(1,1,'quest','Did a quest',0,12,?)", (int(NOW) - 100,))
        db.execute("INSERT INTO companion_work_orders VALUES(5,1,'Alder',0,'',2589,'Linen Cloth',10,0,0,0,'open',1,?,?)", (int(NOW) - 500, int(NOW) - 100))
        db.commit(); db.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_row_adapter_is_read_only_and_authoritative(self):
        ra = RowAdapter.from_sqlite_readonly(self.path, clock=lambda: NOW)
        r = call(ra, "recent_activity", {}, "adult_operator", now=NOW)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["data"]["events"][0]["id"], 1)
        self.assertEqual(r["meta"]["authority"], "native_authoritative")
        self.assertFalse(r["meta"]["synthetic"])
        wo = call(ra, "work_orders", {}, "adult_operator", now=NOW)
        self.assertEqual(wo["data"]["orders"][0]["outstanding_qty"], 10)
        with self.assertRaises(sqlite3.OperationalError):
            ra.conn.execute("DELETE FROM companion_events")

    def test_row_adapter_unbacked_sections_are_unavailable(self):
        ra = RowAdapter.from_sqlite_readonly(self.path, clock=lambda: NOW)
        r = call(ra, "server_performance", {}, "adult_operator", now=NOW)
        self.assertIsNone(r["data"]); self.assertEqual(r["meta"]["unavailable_sections"], ["performance"])

    def test_missing_table_is_adapter_error(self):
        db = sqlite3.connect(self.path); db.execute("DROP TABLE companion_events"); db.commit(); db.close()
        ra = RowAdapter.from_sqlite_readonly(self.path, clock=lambda: NOW)
        self.assertEqual(call(ra, "recent_activity", {}, "adult_operator", now=NOW)["error"]["code"], "adapter_error")


class CliTests(unittest.TestCase):
    def run_cli(self, *a):
        p = subprocess.run([sys.executable, "-m", "hearthcore.oracle", *a], cwd=ROOT, capture_output=True, text=True)
        return p.returncode, json.loads(p.stdout)

    def test_call_ok_and_exit_codes(self):
        base = ["--snapshot", str(SNAP), "--now", "2026-12-01T21:00:00Z"]
        rc, out = self.run_cli("call", "realm_status", "--scope", "read_only_observer", *base)
        self.assertEqual((rc, out["ok"]), (0, True))
        rc, out = self.run_cli("call", "memory_search", "--args-json", '{"query":"x"}', "--scope", "read_only_observer", *base)
        self.assertEqual((rc, out["error"]["code"]), (3, "forbidden"))
        rc, out = self.run_cli("call", "nope", "--scope", "adult_operator", *base)
        self.assertEqual(rc, 4)
        rc, out = self.run_cli("call", "recent_activity", "--args-json", "{bad", "--scope", "adult_operator", *base)
        self.assertEqual(rc, 2)
        rc, out = self.run_cli("call", "realm_status", "--scope", "adult_operator", "--snapshot", "/nonexistent.json")
        self.assertEqual((rc, out["error"]["code"]), (5, "adapter_error"))

    def test_list_tools_and_schema(self):
        rc, out = self.run_cli("list-tools", "--scope", "lantern_educational")
        self.assertNotIn("server_performance", out["tools"])
        rc, out = self.run_cli("schema")
        self.assertEqual(set(out["tools"]), set(ALL_TOOLS)); self.assertTrue(out["read_only"])

    def test_principal_numeric(self):
        rc, out = self.run_cli("call", "group_members", "--scope", "artificial_companion", "--principal", "1001",
                               "--snapshot", str(SNAP), "--now", "2026-12-01T21:00:00Z")
        self.assertEqual(rc, 0, out)


class Static(unittest.TestCase):
    def test_no_write_sql_or_network_in_package(self):
        import re
        src = "\n".join(p.read_text() for p in (ROOT / "hearthcore" / "oracle").glob("*.py"))
        for pat in (r"\bINSERT\b", r"\bUPDATE\s+\w+\s+SET", r"\bDELETE\s+FROM", r"\bDROP\b", r"subprocess", r"os\.system", r"urllib", r"socket", r"\beval\(", r"\bexec\("):
            self.assertIsNone(re.search(pat, src), pat)


if __name__ == "__main__":
    unittest.main()
