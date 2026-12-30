"""Minimal stdlib MCP stdio server (newline-delimited JSON-RPC), no dependencies.

Verified against the MCP spec repository (modelcontextprotocol/modelcontextprotocol @ d1671b8):
- 2026-07-28 "modern" era: stateless; every request carries _meta["io.modelcontextprotocol/protocolVersion"];
  server/discover, tools/list, tools/call; results carry resultType and (list/discover) ttlMs + cacheScope;
  unsupported version -> error -32022 with data.supported.
- 2025-11-25 and earlier "legacy" era: initialize handshake. Served for older clients.
Scope, principal and data source are fixed at process start by the human who launches the server.
A client can never choose or widen its scope. Only read-only Oracle tools are exposed.
"""
from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from . import CONTRACT_VERSION
from .adapters import Adapter
from .gateway import call
from .scopes import tools_for
from .tools import ARGS, TOOLS

MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
PV_KEY = "io.modelcontextprotocol/protocolVersion"
UNSUPPORTED_VERSION = -32022
SERVER_INFO = {"name": "hearthcore-oracle", "version": CONTRACT_VERSION}
MAX_LINE = 65536


def _schema_for(tool: str) -> dict[str, Any]:
    props: dict[str, Any] = {}
    for a in TOOLS[tool]["args"]:
        s = ARGS[a]
        t = s["type"]
        p: dict[str, Any] = {"type": ["string", "integer"] if t == "string_or_integer" else t}
        for k, j in (("pattern", "pattern"), ("enum", "enum"), ("min", "minimum"), ("max", "maximum"),
                     ("min_len", "minLength"), ("max_len", "maxLength"), ("default", "default")):
            if k in s:
                p[j] = s[k]
        if t == "array":
            p["maxItems"] = s["max_items"]; p["minItems"] = 1
            p["items"] = {"type": ["string", "integer"], "pattern": s["item"]["pattern"]}
        props[a] = p
    return {"type": "object", "properties": props, "required": TOOLS[tool].get("required", []), "additionalProperties": False}


class McpServer:
    def __init__(self, adapter: Adapter, scope: str, principal: str | int | None = None, now=None):
        self.adapter, self.scope, self.principal, self.now = adapter, scope, principal, now

    def _tools(self) -> list[dict[str, Any]]:
        return [{"name": n, "description": TOOLS[n]["summary"] + " Read-only.", "inputSchema": _schema_for(n),
                 "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}}
                for n in sorted(tools_for(self.scope))]

    @staticmethod
    def _err(i: Any, code: int, msg: str, data: Any = None) -> dict[str, Any]:
        e: dict[str, Any] = {"code": code, "message": msg}
        if data is not None:
            e["data"] = data
        return {"jsonrpc": "2.0", "id": i, "error": e}

    def handle(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return self._err(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
        i, method = msg.get("id"), msg["method"]
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if "id" not in msg:
            return None  # notification: never answered
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        modern = PV_KEY in meta
        if modern and meta[PV_KEY] != MODERN:
            return self._err(i, UNSUPPORTED_VERSION, "unsupported protocol version", {"supported": [MODERN]})
        info = {"io.modelcontextprotocol/serverInfo": SERVER_INFO}
        rt = {"resultType": "complete"} if modern else {}
        if method == "initialize":
            v = params.get("protocolVersion")
            return {"jsonrpc": "2.0", "id": i, "result": {"protocolVersion": v if v in LEGACY else LEGACY[0],
                    "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO,
                    "instructions": "Read-only Hearthcore world facts. Check meta.freshness before stating anything as current."}}
        if method == "server/discover":
            return {"jsonrpc": "2.0", "id": i, "result": {"resultType": "complete", "supportedVersions": [MODERN],
                    "capabilities": {"tools": {}}, "_meta": info, "ttlMs": 0, "cacheScope": "private"}}
        if method == "ping" and not modern:
            return {"jsonrpc": "2.0", "id": i, "result": {}}
        if method == "tools/list":
            res = {**rt, "tools": self._tools()}
            if modern:
                res.update(ttlMs=0, cacheScope="private", _meta=info)
            return {"jsonrpc": "2.0", "id": i, "result": res}
        if method == "tools/call":
            name, args = params.get("name"), params.get("arguments", {})
            if not isinstance(name, str) or name not in {t["name"] for t in self._tools()}:
                return self._err(i, -32602, "unknown tool")
            env = call(self.adapter, name, args, self.scope, principal=self.principal, now=self.now)
            res = {**rt, "content": [{"type": "text", "text": json.dumps(env, sort_keys=True)}],
                   "structuredContent": env, "isError": not env["ok"]}
            if modern:
                res["_meta"] = info
            return {"jsonrpc": "2.0", "id": i, "result": res}
        return self._err(i, -32601, "method not found")


def serve(server: McpServer, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
    for line in stdin:
        if len(line) > MAX_LINE:
            out: Any = McpServer._err(None, -32600, "request too large")
        else:
            try:
                out = server.handle(json.loads(line))
            except json.JSONDecodeError:
                out = McpServer._err(None, -32700, "parse error")
        if out is not None:
            stdout.write(json.dumps(out) + "\n")
            stdout.flush()
