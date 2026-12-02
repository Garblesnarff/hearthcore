#!/usr/bin/env python3
"""Demo of the six spec 3.3 questions through the Rook plugin's client.

  python3 integrations/rook/demo.py --stub
      Offline. Uses canned STUB answers inside this file. Proves only the plugin's own code path, not Oracle.
  HEARTHCORE_REPO=<repo> HEARTHCORE_ORACLE_SNAPSHOT=examples/oracle/synthetic_realm.json python3 integrations/rook/demo.py
      Calls the real `python -m hearthcore.oracle call ...` CLI on a synthetic snapshot.
No game, database, network or paid service is used. Names below are synthetic.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("oracle_client", HERE / "hearthcore-oracle/oracle_client.py")
client = importlib.util.module_from_spec(spec)
sys.modules["oracle_client"] = client
spec.loader.exec_module(client)

QUESTIONS = (
    ("What is my party doing?", (("group_members", {"group_id": "g-alpha"}), ("recent_activity", {"limit": 5}))),
    ("Where is Torvald?", (("character_location", {"character": "Torvald"}),)),
    ("What has Torvald accomplished recently?", (("recent_activity", {"character": "Torvald", "limit": 5}),)),
    ("Which work orders remain open?", (("work_orders", {"status": "open"}),)),
    ("Which companions are ready for a dungeon?", (("dungeon_readiness", {"group_id": "g-alpha"}),)),
    ("Is the server having performance problems?", (("server_performance", {}),)),
)


def _stub(data, freshness="fresh", unavailable=()):  # STUB: contract-shaped but invented, for the offline path only.
    return {"contract_version": client.CONTRACT_VERSION, "ok": True, "data": data,
            "meta": {"sources": [{"source": "STUB"}], "observed_at": "2026-12-01T21:00:00Z", "freshness": freshness,
                     "current": freshness == "fresh" and not unavailable, "authority": "advisory", "synthetic": True,
                     "unavailable_sections": list(unavailable), "authorization": {"scope": "read_only_observer"}}}


STUB = {
    "group_members": _stub({"groups": [{"group_id": "g-alpha", "members": [{"name": "Torvald", "role": "tank"}]}]}),
    "recent_activity": _stub({"events": [{"character": "Torvald", "summary": "completed a quest"}]}, "stale"),
    "character_location": _stub({}, "unknown", ["locations"]),
    "work_orders": _stub({"work_orders": [{"id": 1, "item": "Copper Bar", "outstanding": 20, "status": "open"}]}),
    "dungeon_readiness": _stub({"readiness": [{"name": "Elowen", "ready": False, "reasons": ["mana low"]}]}),
    "server_performance": _stub({"mean_tick_ms": 12}, "historical"),
}


def stub_runner(argv, cwd=None, timeout=0):
    tool = argv[argv.index("call") + 1]
    return 0, json.dumps(STUB[tool]).encode(), ""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stub", action="store_true", help="use canned STUB answers instead of the real CLI")
    options = parser.parse_args(argv)
    environ = dict(os.environ)
    runner = client.default_runner
    if options.stub:
        environ.setdefault("HEARTHCORE_ORACLE_SNAPSHOT", "stub.json")
        runner = stub_runner
        print("[STUB MODE: canned answers, not Oracle output]\n")
    failures = 0
    for question, calls in QUESTIONS:
        print(f"Q: {question}")
        for tool, args in calls:
            try:
                print("\n".join("   " + line for line in client.render(tool, client.call(tool, args, environ, runner))))
            except client.OracleError as error:
                failures += 1
                print(f"   {error}")
        print()
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
