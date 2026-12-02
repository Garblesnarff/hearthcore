"""Evaluate expected outcomes and invariants over an event list. Pure functions."""
from __future__ import annotations

from collections import defaultdict
from typing import Any


def _matches(ev: dict, where: dict | None) -> bool:
    return all(ev.get(k) == v for k, v in (where or {}).items())


def _mark_time(events: list[dict], label: str) -> float | None:
    """Time of the first ``scenario_mark`` event whose detail is ``label`` (the GM marks the procedure steps)."""
    for e in events:
        if e.get("type") == "scenario_mark" and e.get("detail") == label:
            return float(e.get("t", 0))
    return None


def _window(events: list[dict], win: dict | None) -> tuple[list[dict], str | None]:
    """Events inside ``{"start_mark", "end_mark"}``. A missing mark means the procedure was not followed."""
    if not win:
        return events, None
    t0 = _mark_time(events, win["start_mark"])
    if t0 is None:
        return [], f"mark '{win['start_mark']}' missing"
    t1 = _mark_time(events, win["end_mark"]) if win.get("end_mark") else float("inf")
    if t1 is None:
        return [], f"mark '{win['end_mark']}' missing"
    return [e for e in events if t0 <= float(e.get("t", 0)) <= t1], None


def evaluate_expected(outcomes: list[dict], events: list[dict]) -> list[dict]:
    res = []
    for o in outcomes:
        scope, missing = _window(events, o.get("window"))
        if missing:
            res.append({"id": o["id"], "met": False, "count": 0, "required": int(o.get("min_count", 1)), "missing_input": missing})
            continue
        hits = [e for e in scope if e.get("type") == o["event"] and _matches(e, o.get("where"))]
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
        scope, missing = _window(events, v.get("window"))
        if missing:
            res.append({"id": v["id"], "ok": False, "detail": missing, "missing_input": True})
            continue
        of = [e for e in scope if e.get("type") == v.get("event") and _matches(e, v.get("where"))]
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


def evaluate_counters(expected: list[dict], counters: dict | None) -> list[dict]:
    """``expected_counters``: {id, key, min_total}. ``key`` may end in ``*`` for a prefix. Guid 0 is integrity data."""
    res = []
    for c in expected:
        key = c["key"]
        total = sum(v for (g, k), v in (counters or {}).items()
                    if g != 0 and (k.startswith(key[:-1]) if key.endswith("*") else k == key))
        res.append({"id": c["id"], "met": total >= int(c["min_total"]), "count": total, "required": int(c["min_total"])})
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
