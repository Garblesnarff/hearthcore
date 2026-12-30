import json
import subprocess
import sys
import unittest
from pathlib import Path

from hearthcore.oracle.adapters import SnapshotAdapter
from hearthcore.oracle.common import parse_ts
from hearthcore.oracle.mcp_server import McpServer, MODERN, PV_KEY, UNSUPPORTED_VERSION
from hearthcore.oracle.scopes import ALL_TOOLS, TOOL_GRANTS

ROOT = Path(__file__).resolve().parents[1]
SNAP = ROOT / "examples" / "oracle" / "synthetic_realm.json"
NOW = parse_ts("2026-12-01T21:00:00Z")


def srv(scope="read_only_observer", principal=None):
    return McpServer(SnapshotAdapter.from_file(SNAP), scope, principal, NOW)


def modern(method, params=None, i=1):
    p = dict(params or {}); p["_meta"] = {PV_KEY: MODERN}
    return {"jsonrpc": "2.0", "id": i, "method": method, "params": p}


class Mcp(unittest.TestCase):
    def test_modern_discover_list_call(self):
        s = srv()
        d = s.handle(modern("server/discover"))["result"]
        self.assertEqual((d["resultType"], d["supportedVersions"], d["cacheScope"]), ("complete", [MODERN], "private"))
        self.assertIn("ttlMs", d)
        names = {t["name"] for t in s.handle(modern("tools/list"))["result"]["tools"]}
        self.assertEqual(names, TOOL_GRANTS["read_only_observer"])
        r = s.handle(modern("tools/call", {"name": "realm_status", "arguments": {}}))["result"]
        self.assertEqual((r["resultType"], r["isError"]), ("complete", False))
        self.assertEqual(r["structuredContent"]["tool"], "realm_status")
        self.assertEqual(json.loads(r["content"][0]["text"])["ok"], True)

    def test_unsupported_version(self):
        m = modern("tools/list"); m["params"]["_meta"][PV_KEY] = "1999-01-01"
        e = srv().handle(m)["error"]
        self.assertEqual((e["code"], e["data"]["supported"]), (UNSUPPORTED_VERSION, [MODERN]))

    def test_legacy_handshake(self):
        s = srv()
        r = s.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})["result"]
        self.assertEqual(r["protocolVersion"], "2025-06-18")
        self.assertIsNone(s.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        lr = s.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]
        self.assertNotIn("resultType", lr)
        self.assertEqual(s.handle({"jsonrpc": "2.0", "id": 3, "method": "ping"})["result"], {})

    def test_client_cannot_widen_scope(self):
        s = srv("lantern_educational", "mira")
        for t in ("server_performance", "memory_search", "ambitions", "shell", "dungeon_readiness"):
            e = s.handle(modern("tools/call", {"name": t, "arguments": {"query": "x"}}))
            self.assertEqual(e["error"]["code"], -32602, t)
        r = s.handle(modern("tools/call", {"name": "character_location", "arguments": {"character": "dorn", "scope": "adult_operator"}}))["result"]
        self.assertTrue(r["isError"])  # extra arg rejected; scope not client controlled
        self.assertEqual(r["structuredContent"]["error"]["code"], "invalid_arguments")

    def test_malformed_requests(self):
        s = srv()
        self.assertEqual(s.handle([1, 2])["error"]["code"], -32600)
        self.assertEqual(s.handle({"jsonrpc": "2.0", "id": 1, "method": "sampling/createMessage"})["error"]["code"], -32601)
        self.assertEqual(s.handle(modern("tools/call", {"name": 5}))["error"]["code"], -32602)

    def test_stdio_process(self):
        p = subprocess.run([sys.executable, "-m", "hearthcore.oracle", "mcp", "--scope", "adult_operator", "--snapshot", str(SNAP),
                            "--now", "2026-12-01T21:00:00Z"], cwd=ROOT, capture_output=True, text=True,
                           input=json.dumps(modern("tools/list")) + "\nnot json\n" + json.dumps(modern("tools/call", {"name": "server_performance", "arguments": {}}, 3)) + "\n")
        lines = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertEqual(len(lines[0]["result"]["tools"]), len(ALL_TOOLS))
        self.assertEqual(lines[1]["error"]["code"], -32700)
        self.assertEqual(lines[2]["result"]["structuredContent"]["data"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
