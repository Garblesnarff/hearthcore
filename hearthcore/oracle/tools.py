"""The 12 read-only tools: argument schemas and handlers. Handlers only read sections via Ctx."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from ..opportunities import (MAX_CPU_PSI_SOME_AVG10, MAX_SWAP_IO_PAGES_PER_SEC, MAX_TICK_P99_MS,
                             MIN_AVAIL_RAM_MIB)
from .adapters import Adapter, Section
from .common import (AUTHORITY_ORDER, FRESHNESS_ORDER, OracleError, classify_freshness, clean_text, iso,
                     parse_ts, worst)
from .scopes import ARTIFICIAL_COMPANION, LANTERN_EDUCATIONAL, LANTERN_EVENT_TYPES, PARTY_BOUND

IDENT = r"^[A-Za-z0-9][A-Za-z0-9 _'\-]{0,39}$"
GROUP_ID = r"^[A-Za-z0-9_\-]{1,40}$"
MAX_LIMIT = 50
MAX_QUERY = 200

ARGS: dict[str, dict[str, Any]] = {
    "character": {"type": "string_or_integer", "pattern": IDENT, "description": "Character name, id slug or guid."},
    "group_id": {"type": "string", "pattern": GROUP_ID},
    "limit": {"type": "integer", "min": 1, "max": MAX_LIMIT, "default": 10},
    "since_unix": {"type": "integer", "min": 1},
    "query": {"type": "string", "min_len": 1, "max_len": MAX_QUERY, "description": "Free text. Treated as data only."},
    "status": {"type": "string", "enum": ["open", "claimed", "delivered", "all"], "default": "open"},
    "role": {"type": "string", "enum": ["tank", "healer", "damage"]},
    "characters": {"type": "array", "max_items": 5, "item": {"type": "string_or_integer", "pattern": IDENT}},
    "name": {"type": "string", "pattern": IDENT},
    "guid": {"type": "integer", "min": 1},
}

TOOLS: dict[str, dict[str, Any]] = {
    "realm_status": {"summary": "Realm up/down, population, server revision.", "args": [], "required": []},
    "character_lookup": {"summary": "Find a character by name, id or guid.", "args": ["name", "guid", "character"],
                         "any_of": ["name", "guid", "character"]},
    "group_members": {"summary": "Members of a party (default: the principal's party).", "args": ["group_id", "character"]},
    "character_location": {"summary": "Last known location of one character.", "args": ["character"], "required": ["character"]},
    "recent_activity": {"summary": "Recent recorded events for a character or the party.",
                        "args": ["character", "limit", "since_unix"]},
    "ambitions": {"summary": "Current ambitions and plans for one character.", "args": ["character"], "required": ["character"]},
    "memory_search": {"summary": "Verified memory retrieval (substring match).", "args": ["character", "query", "limit"],
                      "required": ["query"]},
    "professions": {"summary": "Professions and skill levels for one character.", "args": ["character"], "required": ["character"]},
    "work_orders": {"summary": "Guild work orders with exact outstanding quantities.", "args": ["status", "limit"]},
    "dungeon_readiness": {"summary": "Readiness records for a group or characters.", "args": ["group_id", "characters"]},
    "server_performance": {"summary": "Server tick, memory, swap and CPU pressure against admission thresholds.", "args": []},
    "available_companions": {"summary": "Online companions not currently in a group.", "args": ["role", "limit"]},
}
TOOLS["available_companions"]["args"] = ["role", "limit"]


def _check_value(name: str, spec: dict[str, Any], value: Any) -> Any:
    t = spec["type"]

    def bad(msg: str) -> OracleError:
        return OracleError("invalid_arguments", f"{name}: {msg}")

    if t == "string_or_integer":
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise bad("must be string or integer")
        if isinstance(value, int):
            if value < 1:
                raise bad("must be >= 1")
            return value
        t = "string"
    if t == "string":
        if not isinstance(value, str):
            raise bad("must be a string")
        if spec.get("pattern") and not re.fullmatch(spec["pattern"], value):
            raise bad("contains characters not allowed for identifiers")
        if len(value) < spec.get("min_len", 0) or len(value) > spec.get("max_len", 200):
            raise bad(f"length must be {spec.get('min_len', 0)}..{spec.get('max_len', 200)}")
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise bad("control characters are not allowed")
        if "enum" in spec and value not in spec["enum"]:
            raise bad(f"must be one of {spec['enum']}")
        return value
    if t == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise bad("must be an integer")
        if value < spec.get("min", -2**63) or value > spec.get("max", 2**63):
            raise bad(f"must be {spec.get('min')}..{spec.get('max')}")
        return value
    if t == "array":
        if not isinstance(value, list) or not value or len(value) > spec["max_items"]:
            raise bad(f"must be a list of 1..{spec['max_items']}")
        return [_check_value(name, spec["item"], v) for v in value]
    raise bad("unsupported type")


def validate_args(tool: str, args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise OracleError("invalid_arguments", "arguments must be a JSON object")
    d = TOOLS[tool]
    allowed = d["args"]
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise OracleError("invalid_arguments", f"unknown argument(s): {', '.join(clean_text(k, 40) for k in extra)}")
    for r in d.get("required", []):
        if r not in args:
            raise OracleError("invalid_arguments", f"missing required argument: {r}")
    if d.get("any_of") and not any(k in args for k in d["any_of"]):
        raise OracleError("invalid_arguments", f"one of {d['any_of']} is required")
    out = {k: _check_value(k, ARGS[k], v) for k, v in args.items()}
    for k in allowed:
        if k not in out and "default" in ARGS[k]:
            out[k] = ARGS[k]["default"]
    return out


@dataclass
class Ctx:
    adapter: Adapter
    now: float
    scope: str
    principal: str | int | None = None
    metas: list[dict[str, Any]] = field(default_factory=list)
    ids: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    redactions: list[str] = field(default_factory=list)
    untrusted: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    _cache: dict[str, tuple[Section | None, dict | None]] = field(default_factory=dict)

    def sec(self, name: str) -> tuple[Any, dict[str, Any] | None]:
        """Return (data, meta). Missing section -> (None, None) and an 'unavailable' meta is recorded."""
        if name not in self._cache:
            s = self.adapter.section(name)
            meta = None
            if s is not None:
                f, age, reason = classify_freshness(parse_ts(s.observed_at), self.now, name)
                meta = {"section": name, "source": s.source, "observed_at": iso(parse_ts(s.observed_at)),
                        "age_s": None if age is None else round(age, 1), "freshness": f, "authority": s.authority}
                if reason:
                    meta["freshness_reason"] = reason
                self.notes.extend(s.notes)
            else:
                meta = {"section": name, "source": None, "observed_at": None, "age_s": None, "freshness": "unknown",
                        "authority": "advisory", "unavailable": True}
            self._cache[name] = (s, meta)
            self.metas.append(meta)
        s, meta = self._cache[name]
        return (None if s is None else s.data), meta

    def chars(self) -> list[dict[str, Any]]:
        data, _ = self.sec("characters")
        return [c for c in (data or []) if isinstance(c, dict)]

    def resolve(self, ref: Any) -> dict[str, Any] | None:
        for c in self.chars():
            if isinstance(ref, int) and c.get("guid") == ref:
                return c
            if isinstance(ref, str) and ref.lower() in (str(c.get("id", "")).lower(), str(c.get("name", "")).lower()):
                return c
        return None

    def party_guids(self) -> set[int]:
        """Guids in the principal's party (incl. principal). Fail closed when it cannot be established."""
        me = self.resolve(self.principal) if self.principal is not None else None
        groups, _ = self.sec("groups")
        if me is None or not isinstance(groups, list):
            raise OracleError("forbidden", "party boundary cannot be established for this scope")
        guids = {me["guid"]}
        for g in groups:
            if me["guid"] in {m.get("guid") for m in g.get("members", [])}:
                guids |= {m.get("guid") for m in g.get("members", [])}
        return guids

    def check_party(self, guid: int | None) -> None:
        if self.scope in PARTY_BOUND and guid not in self.party_guids():
            raise OracleError("forbidden", "target is outside the principal's party")

    def cid(self, c: dict[str, Any]) -> str:
        return f"character:{c.get('guid')}"


def _missing(rec: dict[str, Any], fields: list[str], prefix: str) -> list[str]:
    return [f"{prefix}.{f}" for f in fields if rec.get(f) is None]


def _public_char(c: dict[str, Any]) -> dict[str, Any]:
    return {"guid": c.get("guid"), "id": c.get("id"), "name": clean_text(c.get("name"), 32),
            "class": c.get("class"), "level": c.get("level"), "role": c.get("role"),
            "online": c.get("online"), "companion": c.get("companion"), "persona_id": c.get("persona_id")}


# ---- handlers -------------------------------------------------------------------------------

def realm_status(ctx: Ctx, a: dict) -> Any:
    d, _ = ctx.sec("realm")
    if not isinstance(d, dict):
        return None
    ctx.unknown += _missing(d, ["state", "online_players", "online_bots", "server_revision"], "data")
    ctx.ids.append(f"realm:{d.get('realm_id', 'unknown')}")
    return {k: d.get(k) for k in ("realm_id", "name", "state", "online_players", "online_bots", "server_revision")}


def character_lookup(ctx: Ctx, a: dict) -> Any:
    ref = a.get("character", a.get("guid", a.get("name")))
    data, _ = ctx.sec("characters")
    if data is None:
        return None
    c = ctx.resolve(ref)
    if c is not None:
        ctx.check_party(c.get("guid"))
    if c is None:
        return {"found": False}
    ctx.ids.append(ctx.cid(c))
    ctx.unknown += _missing(c, ["class", "level", "online"], "data.character")
    return {"found": True, "character": _public_char(c)}


def group_members(ctx: Ctx, a: dict) -> Any:
    groups, _ = ctx.sec("groups")
    if groups is None:
        return None
    ref = a.get("character")
    if ref is None and ctx.scope in PARTY_BOUND:
        ref = ctx.principal
        if ref is None:
            raise OracleError("forbidden", "principal required")
    me = ctx.resolve(ref) if ref is not None else None
    if ref is not None and me is None:
        return {"groups": [], "note": "character not found"}
    if me is not None:
        ctx.check_party(me.get("guid"))
    out = []
    for g in groups:
        guids = [m.get("guid") for m in g.get("members", [])]
        if a.get("group_id") and g.get("group_id") != a["group_id"]:
            continue
        if me is not None and me["guid"] not in guids:
            continue
        members = []
        for m in g.get("members", []):
            c = ctx.resolve(m.get("guid")) or {}
            members.append({"guid": m.get("guid"), "name": clean_text(c.get("name"), 32) or None,
                            "role": m.get("role"), "online": c.get("online")})
            ctx.ids.append(f"character:{m.get('guid')}")
        ctx.ids.append(f"group:{g.get('group_id')}")
        out.append({"group_id": g.get("group_id"), "leader_guid": g.get("leader_guid"),
                    "activity": clean_text(g.get("activity"), 120) or None, "members": members})
        if not g.get("activity"):
            ctx.unknown.append(f"data.groups[{g.get('group_id')}].activity")
    ctx.untrusted += ["data.groups[].members[].name", "data.groups[].activity"]
    return {"groups": out}


def character_location(ctx: Ctx, a: dict) -> Any:
    chars, _ = ctx.sec("characters")
    locs, lmeta = ctx.sec("locations")
    if chars is None or locs is None:
        return None
    c = ctx.resolve(a["character"])
    if c is None:
        return {"found": False}
    ctx.check_party(c.get("guid"))
    ctx.ids.append(ctx.cid(c))
    rec = next((r for r in locs if r.get("guid") == c.get("guid")), None)
    if rec is None:
        ctx.unknown.append("data.location")
        return {"found": True, "guid": c["guid"], "location": None, "current": False}
    f, age, _r = classify_freshness(parse_ts(rec.get("observed_at")) or parse_ts(lmeta["observed_at"]), ctx.now, "locations")
    loc = {"zone": clean_text(rec.get("zone"), 64) or None, "map": rec.get("map"), "x": rec.get("x"), "y": rec.get("y")}
    if ctx.scope == LANTERN_EDUCATIONAL:
        loc.update(map=None, x=None, y=None)
        ctx.redactions += ["data.location.map", "data.location.x", "data.location.y"]
    ctx.unknown += _missing(loc, ["zone"] + ([] if ctx.scope == LANTERN_EDUCATIONAL else ["x", "y"]), "data.location")
    ctx.untrusted.append("data.location.zone")
    if f in ("stale", "historical"):
        lmeta["freshness"] = worst(FRESHNESS_ORDER, [lmeta["freshness"], f])
    return {"found": True, "guid": c["guid"], "location": loc, "record_age_s": None if age is None else round(age, 1),
            "record_freshness": f, "current": f == "fresh",
            "note": None if f == "fresh" else "Last known position only; not current."}


def recent_activity(ctx: Ctx, a: dict) -> Any:
    evs, _ = ctx.sec("events")
    if evs is None:
        return None
    guids = None
    if "character" in a:
        c = ctx.resolve(a["character"])
        if c is None:
            return {"found": False, "events": []}
        ctx.check_party(c.get("guid"))
        guids = {c["guid"]}
    elif ctx.scope in PARTY_BOUND:
        guids = ctx.party_guids()
    rows = [e for e in evs if isinstance(e, dict) and (guids is None or e.get("guid") in guids)
            and (not a.get("since_unix") or (parse_ts(e.get("created_at")) or 0) >= a["since_unix"])]
    if ctx.scope == LANTERN_EDUCATIONAL:
        before = len(rows)
        rows = [e for e in rows if e.get("event_type") in LANTERN_EVENT_TYPES]
        if before != len(rows):
            ctx.redactions.append("data.events (non-milestone event types omitted)")
    rows.sort(key=lambda e: (parse_ts(e.get("created_at")) or 0, e.get("id") or 0), reverse=True)
    rows = rows[: a["limit"]]
    out = []
    for e in rows:
        ts = parse_ts(e.get("created_at"))
        ctx.ids.append(f"event:{e.get('id')}")
        out.append({"id": e.get("id"), "guid": e.get("guid"), "event_type": e.get("event_type"),
                    "summary": clean_text(e.get("summary"), 200), "at": iso(ts), "age_s": None if ts is None else round(max(ctx.now - ts, 0), 1)})
    ctx.untrusted.append("data.events[].summary")
    return {"events": out, "count": len(out),
            "latest_event_at": out[0]["at"] if out else None,
            "note": "Events are recorded history. No event does not prove the character is idle."}


def ambitions(ctx: Ctx, a: dict) -> Any:
    rows, _ = ctx.sec("ambitions")
    chars, _ = ctx.sec("characters")
    if rows is None or chars is None:
        return None
    c = ctx.resolve(a["character"])
    if c is None:
        return {"found": False}
    ctx.ids.append(ctx.cid(c))
    out = []
    for r in rows:
        if r.get("guid") != c["guid"]:
            continue
        exp = parse_ts(r.get("expires_at"))
        expired = exp is not None and exp < ctx.now
        ctx.ids.append(f"plan:{r.get('plan_id')}")
        out.append({"goal_id": r.get("goal_id"), "goal_type": r.get("goal_type"), "status": r.get("status"),
                    "plan_id": r.get("plan_id"), "expires_at": iso(exp), "expired": expired,
                    "current": (not expired) and r.get("status") in ("accepted", "executing", "proposed")})
        if exp is None:
            ctx.unknown.append(f"data.ambitions[{r.get('plan_id')}].expires_at")
    return {"found": True, "guid": c["guid"], "ambitions": out}


def memory_search(ctx: Ctx, a: dict) -> Any:
    rows, _ = ctx.sec("memory")
    if rows is None:
        return None
    guid = None
    if "character" in a:
        c = ctx.resolve(a["character"])
        if c is None:
            return {"found": False, "results": []}
        guid = c["guid"]
    words = [w for w in re.split(r"\W+", a["query"].lower()) if w]
    scored, excluded = [], 0
    for r in rows:
        if guid is not None and r.get("guid") != guid:
            continue
        if not r.get("verified"):
            excluded += 1
            continue
        text = str(r.get("text", "")).lower()
        score = sum(1 for w in words if w in text)
        if score:
            scored.append((score, parse_ts(r.get("created_at")) or 0, r))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    out = []
    for score, _ts, r in scored[: a["limit"]]:
        ctx.ids.append(f"memory:{r.get('id')}")
        out.append({"id": r.get("id"), "guid": r.get("guid"), "kind": r.get("kind"), "score": score,
                    "text": clean_text(r.get("text"), 240), "evidence_event_ids": r.get("evidence_event_ids") or []})
    ctx.untrusted.append("data.results[].text")
    return {"results": out, "excluded_unverified": excluded}


def professions(ctx: Ctx, a: dict) -> Any:
    rows, _ = ctx.sec("professions")
    chars, _ = ctx.sec("characters")
    if rows is None or chars is None:
        return None
    c = ctx.resolve(a["character"])
    if c is None:
        return {"found": False}
    ctx.check_party(c.get("guid"))
    ctx.ids.append(ctx.cid(c))
    out = []
    for r in rows:
        if r.get("guid") == c["guid"]:
            ctx.unknown += _missing(r, ["skill", "max_skill", "recipes_known"], f"data.professions[{r.get('profession')}]")
            out.append({k: r.get(k) for k in ("profession", "skill", "max_skill", "recipes_known")})
    return {"found": True, "guid": c["guid"], "professions": out}


def work_orders(ctx: Ctx, a: dict) -> Any:
    rows, _ = ctx.sec("work_orders")
    if rows is None:
        return None
    party = ctx.party_guids() if ctx.scope in PARTY_BOUND else None
    st = a["status"]
    out = []
    for r in rows:
        if st != "all" and r.get("status") != st:
            continue
        if party is not None and not ({r.get("requester_guid"), r.get("crafter_guid")} & party):
            continue
        qty = r.get("quantity")
        got = r.get("received_qty")
        outstanding = (qty - got) if isinstance(qty, int) and isinstance(got, int) else None
        if outstanding is None:
            ctx.unknown.append(f"data.orders[{r.get('id')}].outstanding_qty")
        ctx.ids.append(f"work_order:{r.get('id')}")
        out.append({"id": r.get("id"), "status": r.get("status"), "item_entry": r.get("item_entry"),
                    "item_name": clean_text(r.get("item_name"), 80), "quantity": qty,
                    "produced_qty": r.get("produced_qty"), "transferred_qty": r.get("transferred_qty"),
                    "received_qty": got, "outstanding_qty": outstanding,
                    "requester_guid": r.get("requester_guid"), "crafter_guid": r.get("crafter_guid") or None,
                    "revision": r.get("revision")})
    out.sort(key=lambda o: o["id"] or 0)
    ctx.untrusted.append("data.orders[].item_name")
    return {"orders": out[: a["limit"]], "total_matching": len(out)}


def dungeon_readiness(ctx: Ctx, a: dict) -> Any:
    rows, _ = ctx.sec("readiness")
    if rows is None:
        return None
    wanted = None
    if a.get("group_id"):
        groups, _ = ctx.sec("groups")
        g = next((g for g in groups or [] if g.get("group_id") == a["group_id"]), None)
        if g is None:
            return {"found": False}
        wanted = [m.get("guid") for m in g.get("members", [])]
    elif a.get("characters"):
        wanted = []
        for ref in a["characters"]:
            c = ctx.resolve(ref)
            if c is None:
                ctx.unknown.append(f"data.characters[{clean_text(ref, 40)}]")
            else:
                wanted.append(c["guid"])
    by = {r.get("guid"): r for r in rows}
    targets = wanted if wanted is not None else list(by)
    out, ready_all, unknown_n = [], True, 0
    for g in targets:
        r = by.get(g)
        if r is None:
            unknown_n += 1
            out.append({"guid": g, "ready": None, "reasons": ["no_readiness_record"]})
            continue
        ctx.ids.append(f"character:{g}")
        out.append({"guid": g, "role": r.get("role"), "ready": r.get("ready"), "reasons": [clean_text(x, 80) for x in r.get("reasons", [])]})
        if r.get("ready") is None:
            unknown_n += 1
        elif not r["ready"]:
            ready_all = False
    ctx.untrusted.append("data.members[].reasons")
    verdict = False if not ready_all else (None if unknown_n else True)
    if unknown_n:
        ctx.unknown.append("data.all_ready (some members have no readiness record)")
    return {"all_ready": verdict, "members": out}


def server_performance(ctx: Ctx, a: dict) -> Any:
    d, _ = ctx.sec("performance")
    if not isinstance(d, dict):
        return None
    th = {"tick_p99_ms": ("max", MAX_TICK_P99_MS), "mem_avail_mib": ("min", MIN_AVAIL_RAM_MIB),
          "swap_io_pages_per_sec": ("max", MAX_SWAP_IO_PAGES_PER_SEC), "cpu_psi_some_avg10": ("max", MAX_CPU_PSI_SOME_AVG10)}
    breaches, missing = [], []
    for k, (kind, lim) in th.items():
        v = d.get(k)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v != v:
            missing.append(k)
        elif (kind == "max" and v > lim) or (kind == "min" and v < lim):
            breaches.append({"metric": k, "value": v, "limit": lim, "kind": kind})
    ctx.unknown += [f"data.{k}" for k in missing]
    status = "degraded" if breaches else ("unknown" if missing else "ok")
    ctx.ids.append("performance:latest")
    return {"status": status, "breaches": breaches, "missing_metrics": missing,
            "metrics": {k: d.get(k) for k in list(th) + ["tick_p50_ms", "online_bots", "active_instances"]},
            "thresholds_source": "hearthcore.opportunities admission thresholds"}


def available_companions(ctx: Ctx, a: dict) -> Any:
    chars, _ = ctx.sec("characters")
    groups, _ = ctx.sec("groups")
    if chars is None or groups is None:
        return None
    grouped = {m.get("guid") for g in groups for m in g.get("members", [])}
    out = []
    for c in ctx.chars():
        if not c.get("companion"):
            continue
        if c.get("online") is None:
            ctx.unknown.append(f"data.companions[{c.get('guid')}].online")
            continue
        if not c["online"] or c["guid"] in grouped:
            continue
        if a.get("role") and c.get("role") != a["role"]:
            continue
        ctx.ids.append(ctx.cid(c))
        out.append(_public_char(c))
    return {"companions": out[: a["limit"]], "count": len(out)}


HANDLERS: dict[str, Callable[[Ctx, dict], Any]] = {
    "realm_status": realm_status, "character_lookup": character_lookup, "group_members": group_members,
    "character_location": character_location, "recent_activity": recent_activity, "ambitions": ambitions,
    "memory_search": memory_search, "professions": professions, "work_orders": work_orders,
    "dungeon_readiness": dungeon_readiness, "server_performance": server_performance,
    "available_companions": available_companions,
}
assert set(HANDLERS) == set(TOOLS)
