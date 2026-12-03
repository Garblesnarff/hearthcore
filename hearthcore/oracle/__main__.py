"""CLI: python -m hearthcore.oracle {call,list-tools,schema,task,demo-task} ..."""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from . import CONTRACT_VERSION
from .adapters import RowAdapter, SnapshotAdapter
from .common import OracleError, parse_ts
from .gateway import MAX_REQUEST_BYTES, call, error_envelope, schema
from .scopes import SCOPES, tools_for


def _out(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=True) + "\n")


def _adapter(args: argparse.Namespace):
    if bool(args.snapshot) == bool(args.sqlite):
        raise OracleError("invalid_arguments", "give exactly one of --snapshot or --sqlite")
    return SnapshotAdapter.from_file(args.snapshot) if args.snapshot else RowAdapter.from_sqlite_readonly(args.sqlite)


def _now(args: argparse.Namespace) -> float | None:
    if not getattr(args, "now", None):
        return None
    ts = parse_ts(args.now)
    if ts is None:
        raise OracleError("invalid_arguments", "--now must be ISO-8601 or unix seconds")
    return ts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m hearthcore.oracle", description="Hearthcore Oracle: read-only gateway")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("call", help="Call one read-only tool")
    c.add_argument("tool")
    c.add_argument("--args-json", default="{}")
    c.add_argument("--scope", required=True)
    c.add_argument("--principal", help="Character id/name/guid; required for companion and lantern scopes")
    c.add_argument("--snapshot")
    c.add_argument("--sqlite", help="Read-only SQLite copy of companion_* tables")
    c.add_argument("--now", help="Override clock (ISO-8601) for deterministic runs")
    lt = sub.add_parser("list-tools")
    lt.add_argument("--scope")
    sub.add_parser("schema")
    m = sub.add_parser("mcp", help="Serve the read-only tools over MCP stdio (scope fixed at launch)")
    m.add_argument("--scope", required=True)
    m.add_argument("--principal")
    m.add_argument("--snapshot")
    m.add_argument("--sqlite")
    m.add_argument("--now")
    t = sub.add_parser("task", help="Agent-task workflow (dry-run only)")
    t.add_argument("rest", nargs=argparse.REMAINDER)
    d = sub.add_parser("demo-task", help="Synthetic end-to-end agent-task demonstration")
    d.add_argument("--snapshot", required=True)
    d.add_argument("--now")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "schema":
            _out(schema())
            return 0
        if args.cmd == "list-tools":
            if args.scope and args.scope not in SCOPES:
                raise OracleError("forbidden", "unknown scope")
            _out({"contract_version": CONTRACT_VERSION,
                  "tools": sorted(tools_for(args.scope)) if args.scope else sorted(schema()["tools"])})
            return 0
        if args.cmd == "mcp":
            from .mcp_server import McpServer, serve
            if args.scope not in SCOPES:
                raise OracleError("forbidden", "unknown scope")
            pr = int(args.principal) if args.principal and args.principal.isdigit() else args.principal
            serve(McpServer(_adapter(args), args.scope, pr, _now(args)))
            return 0
        if args.cmd == "call":
            if len(args.args_json.encode()) > MAX_REQUEST_BYTES:
                raise OracleError("invalid_arguments", "arguments too large")
            try:
                a = json.loads(args.args_json)
            except json.JSONDecodeError:
                raise OracleError("invalid_arguments", "--args-json is not valid JSON")
            pr = int(args.principal) if args.principal and args.principal.isdigit() else args.principal
            env = call(_adapter(args), args.tool, a, args.scope, principal=pr, now=_now(args))
            _out(env)
            return 0 if env["ok"] else OracleError.EXIT.get(env["error"]["code"], 1)
        from . import agent_task
        return agent_task.cli(args)
    except OracleError as e:
        _out(error_envelope(getattr(args, "tool", None), getattr(args, "scope", None), e))
        return OracleError.EXIT.get(e.code, 1)


if __name__ == "__main__":
    sys.exit(main())
