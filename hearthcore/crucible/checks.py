"""Evaluate expected outcomes and invariants over an event list. Pure functions."""
from __future__ import annotations

from collections import defaultdict
from typing import Any


def _matches(ev: dict, where: dict | None) -> bool:
    return all(ev.get(k) == v for k, v in (where or {}).items())


def evaluate_expected(outcomes: list[dict], events: list[dict]) -> list[dict]:
    res = []
    for o in outcomes:
        hits = [e for e in events if e.get("type") == o["event"] and _matches(e, o.get("where"))]
        if o.get("within_sec") is not None:
            hits = [e for e in hits if float(e.get("t", 0)) <= float(o["within_sec"])]
        need = int(o.get("min_count", 1))
        res.append({"id": o["id"], "met": len(hits) >= need, "count": len(hits), "required": need})
    return res


def evaluate_invariants(invariants: list[dict], events: list[dict]) -> list[dict]:
    res = []
    for v in invariants:
        t = v["type"]
        ok, detail = True, ""
        of = [e for e in events if e.get("type") == v.get("event")]
        if t == "event_absent":
            ok = not of
            detail = f"{len(of)} forbidden event(s)"
        elif t == "event_max_count":
            ok = len(of) <= int(v["max"])
            detail = f"{len(of)} > max {v['max']}" if not ok else ""
        elif t == "event_order":
            first = {}
            for e in events:
                first.setdefault(e.get("type"), float(e.get("t", 0)))
            b, a = v["before"], v["after"]
            if a in first:
                ok = b in first and first[b] <= first[a]
                detail = f"'{a}' occurred without earlier '{b}'" if not ok else ""
        elif t == "field_sum_max":
            sums: dict[Any, float] = defaultdict(float)
            caps: dict[Any, float] = {}
            key = v.get("group_by")
            for e in of:
                g = e.get(key) if key else None
                sums[g] += float(e.get(v["field"], 0))
                if e.get(v["max_field"]) is not None:
                    caps[g] = min(caps.get(g, float("inf")), float(e[v["max_field"]]))
            bad = [g for g, s in sums.items() if s > caps.get(g, float("inf"))]
            ok = not bad
            detail = f"over-allocation for {sorted(map(str, bad))}" if bad else ""
        elif t == "field_unique":
            seen: set = set()
            dup = []
            for e in of:
                val = e.get(v["field"])
                if val in seen:
                    dup.append(val)
                seen.add(val)
            ok = not dup
            detail = f"duplicate {v['field']}: {sorted(map(str, set(dup)))}" if dup else ""
        res.append({"id": v["id"], "ok": ok, "detail": detail})
    return res


def evaluate_metrics(specs: list[dict], metrics: dict[str, Any]) -> list[dict]:
    res = []
    for m in specs:
        val = metrics.get(m["name"])
        entry = {"name": m["name"], "value": val, "required": bool(m.get("required", True)), "ok": None}
        if val is None:
            entry["ok"] = None
        else:
            ok = True
            if "max" in m and val > m["max"]:
                ok = False
            if "min" in m and val < m["min"]:
                ok = False
            entry["ok"] = ok
        res.append(entry)
    return res
