"""Topological knowledge from observed movement and outcomes.

Input is a normalized *trace* per attempt (same shape for native evidence and
for the offline simulator):

    {"attempt": "opp-58", "map": 36, "party": "comp-a", "ok": True,
     "samples": [[t, x, y, z], ...],                 # tank positions, ~3 s apart
     "events":  [{"t":..., "type": "boss_kill", "entry": 644, "x":..,"y":..,"z":..},
                 {"type": "lever"|"door"|"wipe"|"unreachable"|"pull", ...}]}

Positions are quantized into cells (8 yd horizontally, 5 yd vertically so
stacked floors stay apart, as in Deadmines' foundry ramp). Landmarks are where
progress happened: boss kills, levers and doors.

Edges (review finding F3):
* An edge is DIRECTED. Moving a->b is evidence for a->b only. A one-way drop
  is never learned as a way back up.
* An edge is TIME-VALIDATED. Two consecutive samples make an edge only when
  0 < dt <= MAX_DT_S, the distance is <= JUMP_YD and the implied speed is
  <= MAX_SPEED. A sampling gap (missed samples, 15 s log throttle), a
  teleport, a knockback or a charge makes no edge. Losing an edge only loses
  a prior; inventing one could send a party through a wall.
* An edge is CONDITIONAL when it was only ever crossed after a door event
  near its start: ("gated", m, a, b, door). A route may use a gated edge only
  after the door waypoint.

Procedures (review finding F4): see observe_procedures(). Order alone is
recorded as ("lever_precedes", ...) and is never used. A dependency
("requires", m, door, lever) is supported only by a natural experiment in
one attempt: the door was found blocked, the lever was then used, then the
door was passed. Passing the door without the lever refutes it.

This module only produces observations for the ledger. Whether a claim is
trusted is the ledger's decision (ledger.py), not this module's.
"""

from __future__ import annotations

import heapq
import math
from statistics import median
from typing import Any, Iterable

from .ledger import Ledger

CELL_XY = 8.0
CELL_Z = 5.0
JUMP_YD = 25.0
LANDMARK_KINDS = ("boss_kill", "lever", "door")
MOVED_YD = 20.0


def cell(x: float, y: float, z: float) -> tuple[int, int, int]:
    return (math.floor(x / CELL_XY), math.floor(y / CELL_XY), math.floor(z / CELL_Z))


def cell_center(c: tuple[int, int, int]) -> tuple[float, float, float]:
    return ((c[0] + 0.5) * CELL_XY, (c[1] + 0.5) * CELL_XY, (c[2] + 0.5) * CELL_Z)


def _dist(a, b) -> float:
    return math.dist(a, b)


MAX_DT_S = 9.0  # 3x the 3 s live_positions sampler period
MAX_SPEED = 12.0  # yd/s; run speed is 7, so 12 allows lag jitter but rejects charge, blink and teleport
GATE_YD = 12.0  # an edge starting this close to a passed door is gated by it
GATE_WINDOW_S = 12.0


def edges_of(samples: list[list[float]], max_dt: float = MAX_DT_S,
             max_speed: float = MAX_SPEED) -> list[tuple[tuple, tuple]]:
    """Directed, time-validated cell transitions, in order."""
    out = []
    for prev, cur in zip(samples, samples[1:]):
        dt = cur[0] - prev[0]
        if not (math.isfinite(dt) and 0.0 < dt <= max_dt):
            continue
        d = _dist(prev[1:4], cur[1:4])
        if not math.isfinite(d) or d > JUMP_YD or d / dt > max_speed:
            continue
        a, b = cell(*prev[1:4]), cell(*cur[1:4])
        if a != b:
            out.append((a, b))
    return out


def _timed_edges(samples, max_dt=MAX_DT_S, max_speed=MAX_SPEED):
    for prev, cur in zip(samples, samples[1:]):
        if edges_of([prev, cur], max_dt, max_speed):
            yield prev[0], cell(*prev[1:4]), cell(*cur[1:4]), prev[1:4]


def trace_cluster(trace: dict[str, Any]) -> str | None:
    """Correlation cluster of an attempt (F2): party member set + software revision. None = attempt alone."""
    if trace.get("party") is None:
        return None
    return f"{trace['party']}|{trace.get('revision', 'unknown')}"


class _Clustered:
    """Ledger view that stamps every observation with the attempt's cluster."""

    def __init__(self, ledger: Any, cluster: str | None):
        self.inner = ledger.inner if isinstance(ledger, _Clustered) else ledger
        self.cluster = cluster
        self.records = self.inner.records

    def observe(self, key, **kw):
        return self.inner.observe(key, cluster=self.cluster, **kw)


def landmark_id(ev: dict[str, Any]) -> tuple[str, int]:
    return (ev["type"], int(ev.get("entry", 0)))


def observe_trace(ledger: Ledger, trace: dict[str, Any], ts: float) -> None:
    """Turn one attempt into supporting/contradicting observations (site knowledge)."""
    src = str(trace["attempt"])
    m = int(trace["map"])
    cl = trace_cluster(trace)
    ledger = _Clustered(ledger, cl)
    directed = trace.get("directed", True)  # False only for the F3 ablation (first-draft behaviour)
    doors_passed = [e for e in trace["events"] if e["type"] == "door"]
    seen_edges = set()
    gates: dict[tuple, set[int]] = {}
    for k in ledger.records:
        if k[0] == "gated" and k[1] == m:
            gates.setdefault((k[2], k[3]), set()).add(k[4])
    for t, a0, b0, pos in _timed_edges(trace["samples"]):
        # The undirected ablation records both directions for every traversal (first-draft semantics).
        for a, b in ([(a0, b0)] if directed else [(a0, b0), (b0, a0)]):
            if (a, b) in seen_edges:
                continue
            seen_edges.add((a, b))
            ledger.observe(("edge", m, a, b), supports=True, source=src, ts=ts)
            ledger.observe(("blocked", m, a, b), supports=False, source=src, ts=ts)
            near = {int(d["entry"]) for d in doors_passed
                    if 0.0 <= t - d["t"] <= GATE_WINDOW_S and _dist(pos, (d["x"], d["y"], d["z"])) <= GATE_YD}
            for door in sorted(near):
                ledger.observe(("gated", m, a, b, door), supports=True, source=src, ts=ts)
            # Crossing the edge with no such door event refutes "only after the door" (review cycle 2, P2-4).
            for door in sorted(gates.get((a, b), set()) - near):
                ledger.observe(("gated", m, a, b, door), supports=False, source=src, ts=ts)
    lms = [e for e in trace["events"] if e["type"] in LANDMARK_KINDS]
    first: list[dict[str, Any]] = []
    seen = set()
    for ev in sorted(lms, key=lambda e: e["t"]):
        if landmark_id(ev) not in seen:  # rank counts distinct landmarks only: duplicates cannot inflate it
            seen.add(landmark_id(ev))
            first.append(ev)
    for rank, ev in enumerate(first):
        lid = landmark_id(ev)
        here = cell(ev["x"], ev["y"], ev["z"])
        # A landmark is keyed by where it happened. The same boss seen somewhere else is
        # evidence AGAINST the old place, never an average of two places.
        for key in [k for k in ledger.records if k[:4] == ("landmark", m) + lid and k[4] != here]:
            if _dist(cell_center(key[4]), cell_center(here)) > MOVED_YD:
                ledger.observe(key, supports=False, source=src, ts=ts)
        ledger.observe(("landmark", m) + lid + (here,), supports=True, source=src, ts=ts,
                       payload={"x": ev["x"], "y": ev["y"], "z": ev["z"], "rank": float(rank)})
    for ev in trace["events"]:
        if ev["type"] == "unreachable":
            a0, b0 = cell(*ev["from"]), cell(*ev["to"])
            if a0 == b0:
                continue
            for a, b in ([(a0, b0)] if directed else [(a0, b0), (b0, a0)]):
                ledger.observe(("blocked", m, a, b), supports=True, source=src, ts=ts)
                ledger.observe(("edge", m, a, b), supports=False, source=src, ts=ts)
        elif ev["type"] == "landmark_missing":
            for key in [k for k in ledger.records
                        if k[:4] == ("landmark", m, ev["kind"], int(ev["entry"]))]:
                ledger.observe(key, supports=False, source=src, ts=ts)
    observe_procedures(ledger.inner, trace, ts, temporal_only=trace.get("temporal_procedures", False))


def observe_procedures(ledger: Ledger, trace: dict[str, Any], ts: float, temporal_only: bool = False) -> None:
    """Evidence for "door D requires lever L" (necessity), from one attempt.

    Events: door_blocked (also sim "door_locked") = the door stopped the party; door = the door was
    passed; lever = a lever was used. Within one attempt (one instance, so one door state):

    * SUPPORT  blocked at tb, lever L first used in (tb, tp], door passed at tp. This is the only
               within-attempt contrast: the same door, closed before and open after. When several
               levers were used in that interval each gets 1/k of a unit (the attempt cannot tell
               them apart; promotion then needs more attempts).
    * REFUTE   the door was passed at tp and lever L (known for this map) was not used before tp.
               Necessity is falsified by one clean counter-example per attempt.
    * NEUTRAL  lever before the door with no observed block. Recorded as ("lever_precedes", ...)
               for diagnostics only; nothing reads it. Order is association, not dependency.

    `temporal_only` reproduces the first draft (order = dependency) for the P1 control.
    """
    src = str(trace["attempt"])
    m = int(trace["map"])
    ledger = _Clustered(ledger, trace_cluster(trace))
    evs = sorted(trace["events"], key=lambda e: e["t"])
    lever_first: dict[int, float] = {}
    for e in evs:
        if e["type"] == "lever":
            lever_first.setdefault(int(e["entry"]), e["t"])
    known_levers = set(lever_first) | {k[3] for k in ledger.records if k[:2] == ("requires", m)}
    passes: dict[int, float] = {}
    for e in evs:
        if e["type"] == "door":
            passes.setdefault(int(e["entry"]), e["t"])
    for door, tp in passes.items():
        before = {lv for lv, tl in lever_first.items() if tl <= tp}
        for lv in sorted(before):
            ledger.observe(("lever_precedes", m, door, lv), supports=True, source=src, ts=ts)
        if temporal_only:
            for lv in sorted(before):
                ledger.observe(("requires", m, door, lv), supports=True, source=src, ts=ts)
            continue
        blocks = [e["t"] for e in evs if e["type"] in ("door_blocked", "door_locked")
                  and int(e.get("entry", -1)) == door and e["t"] < tp]
        if blocks:
            tb = blocks[-1]
            cands = sorted(lv for lv, tl in lever_first.items() if tb < tl <= tp)
            for lv in cands:
                ledger.observe(("requires", m, door, lv), supports=True, source=src, ts=ts,
                               weight=1.0 / len(cands))
        for lv in sorted(known_levers - before):
            ledger.observe(("requires", m, door, lv), supports=False, source=src, ts=ts)


def learned_route(ledger: Ledger, map_id: int, now: float) -> list[dict[str, Any]]:
    """Promoted landmarks for one map, in consensus order. Empty list = no prior."""
    best: dict[tuple, Any] = {}
    for r in ledger.usable_prefix(("landmark", map_id), now):
        lb = r.lower_bound(now, ledger.policy)
        k = (r.key[2], r.key[3])
        if k not in best or lb > best[k][0]:
            best[k] = (lb, r)
    out = []
    for lb, r in best.values():
        p = r.payload
        out.append({"kind": r.key[2], "entry": r.key[3], "x": p["x"], "y": p["y"], "z": p["z"],
                    "rank": p["rank"], "sources": len(r.support), "confidence": round(lb, 3),
                    "keys": [r.key]})
    out.sort(key=lambda w: (w["rank"], w["kind"], w["entry"]))
    return out


def known_graph(ledger: Ledger, map_id: int, now: float,
                open_doors: frozenset[int] | set[int] = frozenset()) -> dict[tuple, set[tuple]]:
    """Directed graph of promoted edges. A blocked or a gated edge (door not yet open) is left out."""
    g: dict[tuple, set[tuple]] = {}
    blocked = {(r.key[2], r.key[3]) for r in ledger.usable_prefix(("blocked", map_id), now)}
    gated: dict[tuple, set[int]] = {}
    for r in ledger.usable_prefix(("gated", map_id), now):
        gated.setdefault((r.key[2], r.key[3]), set()).add(r.key[4])
    for r in ledger.usable_prefix(("edge", map_id), now):
        a, b = r.key[2], r.key[3]
        if (a, b) in blocked or not gated.get((a, b), set()) <= set(open_doors):
            continue
        g.setdefault(a, set()).add(b)
        g.setdefault(b, set())
    return g


def required_levers(ledger: Ledger, map_id: int, now: float) -> dict[int, set[int]]:
    """door -> levers with a PROMOTED necessity claim (causal evidence only)."""
    out: dict[int, set[int]] = {}
    for r in ledger.usable_prefix(("requires", map_id), now):
        out.setdefault(r.key[2], set()).add(r.key[3])
    return out


def optional_levers(ledger: Ledger, map_id: int, now: float, upper: float = 0.35) -> set[int]:
    """Levers that independent attempts showed are NOT needed: every requirement claim on them has a
    bounded rate whose upper bound is below `upper` (doors were passed without them). A lever with no
    evidence either way is kept: dropping it on no evidence could strand a party at a door."""
    per: dict[int, list[bool]] = {}
    for k in ledger.records:
        if k[:2] == ("requires", map_id):
            rate = ledger.rate(k, now)
            per.setdefault(k[3], []).append(rate is not None and rate[1] < upper)
    return {lv for lv, refuted in per.items() if refuted and all(refuted)}


def omission_keys(ledger: Ledger, map_id: int, now: float) -> list[tuple]:
    """Ledger keys behind every lever that compile_route leaves out (finding F6): dropping a lever asserts
    that it is not needed, so the exporter's expiry must cover the refuting records too."""
    optional = optional_levers(ledger, map_id, now)
    return [k for k in ledger.records if k[:2] == ("requires", map_id) and k[3] in optional]


def compile_route(ledger: Ledger, map_id: int, now: float, corridor_gap: float = 30.0) -> list[dict[str, Any]]:
    """What the native runtime consumes (review finding F5): an ordered waypoint list.

    Landmarks in consensus order; a door is moved after every lever it is proven to require;
    between consecutive waypoints, corridor waypoints (kind "corridor") from the shortest path over
    promoted directed edges, simplified. A leg with no learned path gets no corridor points (the
    runtime then relies on stock pathing for that leg). Each waypoint lists the ledger keys it came
    from, so the exporter can apply the expiry of every included record (finding F6).
    """
    route = learned_route(ledger, map_id, now)
    req = required_levers(ledger, map_id, now)
    optional = optional_levers(ledger, map_id, now)
    ordered: list[dict[str, Any]] = [w for w in route if not (w["kind"] == "lever" and w["entry"] in optional)]
    # Enforce proven dependencies: a door never precedes a lever it requires.
    changed = True
    while changed:
        changed = False
        for i, w in enumerate(ordered):
            if w["kind"] != "door":
                continue
            need = req.get(w["entry"], set())
            later = [j for j, v in enumerate(ordered) if j > i and v["kind"] == "lever" and v["entry"] in need]
            if later:
                ordered.insert(later[-1], ordered.pop(i))
                changed = True
                break
    out: list[dict[str, Any]] = []
    opened: set[int] = set()
    for i, w in enumerate(ordered):
        if i:
            prev = ordered[i - 1]
            g = known_graph(ledger, map_id, now, opened)
            path = shortest_path(g, cell(prev["x"], prev["y"], prev["z"]), cell(w["x"], w["y"], w["z"]))
            if path and len(path) > 2:
                pts = simplify([cell_center(c) for c in path], min_gap=corridor_gap)[1:-1]
                keys = [("edge", map_id, a, b) for a, b in zip(path, path[1:])]
                for x, y, z in pts:
                    out.append({"kind": "corridor", "entry": 0, "x": x, "y": y, "z": z, "rank": w["rank"],
                                "sources": min(len(ledger.records[k].support) for k in keys),
                                "confidence": round(min(ledger.records[k].lower_bound(now, ledger.policy)
                                                        for k in keys), 3), "keys": keys})
        out.append(w)
        if w["kind"] == "door":
            opened.add(w["entry"])
    return out


def shortest_path(graph: dict[tuple, set[tuple]], start: tuple, goal: tuple) -> list[tuple] | None:
    if start == goal:
        return [start]
    if start not in graph or goal not in graph:
        return None
    dist = {start: 0.0}
    prev: dict[tuple, tuple] = {}
    heap = [(0.0, start)]
    while heap:
        d, u = heapq.heappop(heap)
        if u == goal:
            break
        if d > dist.get(u, math.inf):
            continue
        for v in sorted(graph[u]):
            nd = d + _dist(cell_center(u), cell_center(v))
            if nd < dist.get(v, math.inf):
                dist[v] = nd
                prev[v] = u
                heapq.heappush(heap, (nd, v))
    if goal not in dist:
        return None
    path = [goal]
    while path[-1] != start:
        path.append(prev[path[-1]])
    return path[::-1]


def simplify(points: Iterable[tuple[float, float, float]], min_gap: float = 30.0,
             z_turn: float = 6.0) -> list[tuple[float, float, float]]:
    """Keep a point when it is far from the last kept one or changes height (ramps)."""
    pts = list(points)
    if len(pts) <= 2:
        return pts
    out = [pts[0]]
    for p in pts[1:-1]:
        if _dist(p, out[-1]) >= min_gap or abs(p[2] - out[-1][2]) >= z_turn:
            out.append(p)
    out.append(pts[-1])
    return out


def consensus_ranks(traces: list[dict[str, Any]]) -> dict[tuple[str, int], float]:
    """Median rank of every landmark across successful attempts (diagnostic helper)."""
    ranks: dict[tuple[str, int], list[int]] = {}
    for tr in traces:
        lms = sorted((e for e in tr["events"] if e["type"] in LANDMARK_KINDS), key=lambda e: e["t"])
        for i, ev in enumerate(lms):
            ranks.setdefault(landmark_id(ev), []).append(i)
    return {k: median(v) for k, v in ranks.items()}
