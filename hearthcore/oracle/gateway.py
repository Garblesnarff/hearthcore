"""Gateway: scope check, argument validation, handler call, provenance envelope."""
from __future__ import annotations

import time
from typing import Any

from . import CONTRACT_VERSION
from .adapters import Adapter
from .common import AUTHORITY_ORDER, FRESHNESS_ORDER, OracleError, iso, worst
from .scopes import SCOPES, tools_for, TOOL_GRANTS, ALL_TOOLS, PARTY_BOUND
from .tools import HANDLERS, TOOLS, Ctx, validate_args

MAX_REQUEST_BYTES = 8192


def error_envelope(tool: Any, scope: Any, err: OracleError) -> dict[str, Any]:
    return {"contract_version": CONTRACT_VERSION, "ok": False, "tool": tool if isinstance(tool, str) and len(tool) <= 40 else None,
            "error": {"code": err.code, "message": err.message}}


def call(adapter: Adapter, tool: str, args: Any, scope: str, *, principal: str | int | None = None,
         now: float | None = None) -> dict[str, Any]:
    """Execute one read-only tool call. Never raises OracleError: returns an error envelope instead."""
    try:
        return _call(adapter, tool, args, scope, principal, now)
    except OracleError as e:
        return error_envelope(tool, scope, e)


def _call(adapter, tool, args, scope, principal, now) -> dict[str, Any]:
    now = time.time() if now is None else float(now)
    if scope not in SCOPES:
        raise OracleError("forbidden", "unknown scope; access denied by default")
    if not isinstance(tool, str) or tool not in TOOLS:
        raise OracleError("unknown_tool", "no such tool")
    if tool not in tools_for(scope):
        raise OracleError("forbidden", f"scope {scope} may not call this tool")
    if scope in PARTY_BOUND and principal is None:
        raise OracleError("forbidden", "this scope requires a principal character")
    clean = validate_args(tool, args)
    ctx = Ctx(adapter=adapter, now=now, scope=scope, principal=principal)
    if scope in PARTY_BOUND:
        ctx.party_guids()  # fail closed if the principal or party cannot be established
    data = HANDLERS[tool](ctx, clean)
    metas = ctx.metas
    unavailable = [m["section"] for m in metas if m.get("unavailable")]
    freshness = worst(FRESHNESS_ORDER, [m["freshness"] for m in metas])
    authority = worst(AUTHORITY_ORDER, [m["authority"] for m in metas if not m.get("unavailable")] or ["advisory"])
    observed = [m["observed_at"] for m in metas if m.get("observed_at")]
    meta = {
        "sources": [{k: m[k] for k in ("section", "source", "observed_at", "age_s", "freshness", "authority") if k in m} for m in metas],
        "observed_at": min(observed) if observed else None,
        "freshness": freshness,
        "current": freshness == "fresh" and not unavailable,
        "authority": authority,
        "freshness_thresholds_s": {m["section"]: _thr(m["section"]) for m in metas},
        "stable_ids": sorted(set(ctx.ids)),
        "unknown_fields": sorted(set(ctx.unknown)),
        "unavailable_sections": unavailable,
        "untrusted_text_fields": sorted(set(ctx.untrusted)),
        "authorization": {"scope": scope, "principal": principal, "tool_granted": True, "redactions": sorted(set(ctx.redactions))},
        "synthetic": bool(getattr(adapter, "synthetic", False)),
        "generated_at": iso(now),
    }
    if unavailable:
        meta["note"] = "Required data is unavailable; nothing is known about it."
    elif freshness in ("historical", "stale"):
        meta["note"] = "Data is not current. Do not state it as the present situation."
    return {"contract_version": CONTRACT_VERSION, "ok": True, "tool": tool, "data": data, "meta": meta}


def _thr(section: str) -> list[int]:
    from .common import FRESHNESS_THRESHOLDS
    return list(FRESHNESS_THRESHOLDS[section])


def schema() -> dict[str, Any]:
    from .tools import ARGS
    return {
        "contract_version": CONTRACT_VERSION,
        "read_only": True,
        "tools": {n: {"summary": d["summary"], "args": {a: ARGS[a] for a in d["args"]}, "required": d.get("required", []),
                      "any_of": d.get("any_of", [])} for n, d in TOOLS.items()},
        "scopes": {s: sorted(TOOL_GRANTS[s]) for s in SCOPES},
        "freshness_values": list(FRESHNESS_ORDER),
        "authority_values": list(AUTHORITY_ORDER),
        "error_codes": {"invalid_arguments": 2, "forbidden": 3, "unknown_tool": 4, "adapter_error": 5},
    }
