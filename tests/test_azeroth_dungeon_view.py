"""Unit tests for the Azeroth Watch dungeon run view (/api/dungeon).

Covers: coop route header parsing, the bounded Playerbots.log tail (trip-route drop, partial-line
hold-back, mid-line alignment after a skip-ahead, lead/gate/bind/finalize parsing, gate run timing),
and the /api/dungeon auth gate (same as /api/state). No database is touched.
"""
import importlib.util
import os
import unittest.mock
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ROOT = Path(os.environ.get("AZEROTH_WATCH_DIR", str(REPO / "azeroth-watch")))
sys.path.insert(0, str(ROOT))
import collector  # noqa: E402

_spec = importlib.util.spec_from_file_location("aw_server_dungeon", ROOT / "server.py")
server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(server)

REAL_HEADER = REPO / "mod-playerbots-companions" / "src" / "Bot" / "CompanionCoopLifecycleLogic.h"

SYNTH_HEADER = """
// comment line with {1, 2, 3}
static DungeonRouteSpec const kFoo = {
    389,
    1234,  // final boss
    "ragefire_n",
    {
        {1.5f, -2.25f, 3.0f, 10, "Taskmaster Garr"},
        {-4.0f, 5.5f, 6.25f, 11, "Oggleflint"},
    },
};
static DungeonRouteSpec const kBar = {
    36,
    639,
    "deadmines_n",
    {
        {-192.915f, -448.211f, 54.4339f, 644, "Rhahk'Zor"},
        {-87.3690f, -819.895f, 39.3004f, 639, "Edwin VanCleef"},
    },
};
"""


class RouteParseTests(unittest.TestCase):
    def test_synthetic_header_maps_and_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "h.h"
            p.write_text(SYNTH_HEADER, encoding="utf-8")
            routes = collector.load_coop_routes(str(p))
        self.assertEqual(sorted(routes), [36, 389])
        self.assertEqual(routes[389]["key"], "ragefire_n")
        self.assertEqual([w["name"] for w in routes[389]["waypoints"]], ["Taskmaster Garr", "Oggleflint"])
        self.assertAlmostEqual(routes[389]["waypoints"][0]["y"], -2.25)
        self.assertEqual(routes[36]["final_boss_entry"], 639)
        self.assertEqual(routes[36]["waypoints"][0]["name"], "Rhahk'Zor")

    def test_missing_header_is_empty_not_error(self):
        self.assertEqual(collector.load_coop_routes("/nonexistent/header.h"), {})

    @unittest.skipUnless(REAL_HEADER.exists(), "real coop header not present")
    def test_real_header_deadmines(self):
        routes = collector.load_coop_routes(str(REAL_HEADER))
        self.assertIn(36, routes)
        names = [w["name"] for w in routes[36]["waypoints"]]
        self.assertEqual(
            names,
            [
                "Rhahk'Zor",
                "Sneed",
                "Foundry Door",
                "Foundry Ramp",
                "Gilnid",
                "Defias Gunpowder",
                "Defias Cannon",
                "Mr. Smite",
                "Cookie",
                "Ship Ramp Lower",
                "Ship Ramp Upper",
                "Captain Greenskin",
                "Edwin VanCleef",
            ],
        )


def _line(ts, text):
    return f"{ts} {text}\n"


class TailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "Playerbots.log"
        self.path.write_bytes(b"")

    def _tail(self, **kw):
        return collector.CompanionLogTail(path=str(self.path), **kw)

    def test_ingest_parses_structured_lines_and_drops_trip_route(self):
        self.path.write_text(
            _line("2026-12-05 10:00:00", "Bot trip route wp=1 noise")
            + _line("2026-12-05 10:00:05", "[Companion] Proofwarden lead decision: target=Defias Strip Miner targetDist=26.0 lead=true ownerGrouped=false peek=true wp=(-177.4,-574.5,19.3) pos=(-298.3,-567.7,50.2) combat=false")
            + _line("2026-12-05 10:00:10", "[Companion] Proofwarden ready gate: reason=member_out_of_range coop=true lifecycleReady=true wipePausing=false pauseElapsed=true")
            + _line("2026-12-05 10:00:25", "[Companion] Proofwarden ready gate: reason=member_out_of_range coop=true lifecycleReady=true wipePausing=false pauseElapsed=true")
            + _line("2026-12-05 10:00:30", "[CompanionCoop] Bound opportunity #40 (rev 3) to native LFG group 1 (5 members)")
            + _line("2026-12-05 10:30:00", "[CompanionCoop] Opportunity #40 finalized as 'aborted' (wipe_limit_exceeded)"),
            encoding="utf-8",
        )
        tail = self._tail()
        self.assertFalse(any("trip route" in t for t in tail.snapshot()))
        lead = tail.lead["Proofwarden"]
        self.assertEqual(lead["target"], "Defias Strip Miner")
        self.assertEqual(lead["targetDist"], 26.0)
        self.assertTrue(lead["lead"])
        self.assertFalse(lead["ownerGrouped"])
        self.assertEqual(lead["wp"], [-177.4, -574.5, 19.3])
        gate = tail.gate["Proofwarden"]
        self.assertEqual(gate["reason"], "member_out_of_range")
        # Same reason on consecutive lines (15 s apart): the run started at the first line.
        self.assertEqual(gate["reason_since"], gate["ts"] - 15)
        self.assertEqual(gate["fields"]["pauseElapsed"], "true")
        self.assertEqual(tail.binds[40]["group"], 1)
        self.assertEqual(tail.finals[40]["state"], "aborted")

    def test_gate_reason_change_resets_run_start(self):
        self.path.write_text(
            _line("2026-12-05 10:00:00", "[Companion] Tank ready gate: reason=healer_drinking coop=true")
            + _line("2026-12-05 10:00:15", "[Companion] Tank ready gate: reason=member_in_combat coop=true"),
            encoding="utf-8",
        )
        gate = self._tail().gate["Tank"]
        self.assertEqual(gate["reason"], "member_in_combat")
        self.assertEqual(gate["reason_since"], gate["ts"])

    def test_partial_last_line_is_held_until_newline(self):
        self.path.write_text(_line("2026-12-05 10:00:00", "[CompanionCoop] Bound opportunity #7 (rev 1) to native LFG group 2 (5 members)"), encoding="utf-8")
        tail = self._tail()
        self.assertIn(7, tail.binds)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write("2026-12-05 10:00:09 [CompanionCoop] Opportunity #8 finalized as 'com")
        tail.poll()
        self.assertNotIn(8, tail.finals)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write("pleted'\n")
        tail.poll()
        self.assertEqual(tail.finals[8]["state"], "completed")

    def test_skip_ahead_never_replays_history_or_partial_line(self):
        tail = self._tail(max_lines=1000)  # empty file at prime
        with unittest.mock.patch.object(collector, "DUNGEON_TAIL_BYTES", 300):
            with open(self.path, "a", encoding="utf-8") as f:
                f.write("".join(_line("2026-12-05 10:00:00", f"row {i:03d} padding-padding") for i in range(60)))
            tail.poll()  # far more than one tail behind: skip ahead, align on a line start
        texts = tail.snapshot()
        self.assertGreater(len(texts), 0)
        self.assertLess(len(texts), 60)
        self.assertTrue(all(t.startswith("2026-12-05 10:00:00 row ") for t in texts))
        self.assertIn("row 059", texts[-1])
        self.assertFalse(any("row 000" == t[20:27] for t in texts))


class _FakeCollector:
    def get_dungeon_json(self):
        return json.dumps({"ok": True, "run": None, "members": []}).encode("utf-8")


class DungeonAuthGateTests(unittest.TestCase):
    """Same gate as /api/state: strict reads -> 401 without token; token header -> 200."""

    def _base(self, **kwargs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        handler = server.make_handler(
            _FakeCollector(), admin_token="secret-token", audit_path=str(Path(tmp.name) / "a.log"),
            env_path=str(Path(tmp.name) / ".env"), allowed_hosts={"127.0.0.1"},
            trust_loopback_reads=False, trust_loopback_writes=False, **kwargs,
        )
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return f"http://127.0.0.1:{httpd.server_address[1]}"

    def _get(self, url, headers=None):
        req = urllib.request.Request(url, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_strict_reads_require_token(self):
        base = self._base(open_reads=False, require_auth_for_reads=True)
        self.assertEqual(self._get(base + "/api/dungeon")[0], 401)
        st, body = self._get(base + "/api/dungeon", {"X-Azeroth-Admin-Token": "secret-token"})
        self.assertEqual((st, body["ok"]), (200, True))

    def test_open_reads_serve_without_token(self):
        base = self._base(open_reads=True, require_auth_for_reads=False)
        self.assertEqual(self._get(base + "/api/dungeon")[0], 200)


if __name__ == "__main__":
    unittest.main()
