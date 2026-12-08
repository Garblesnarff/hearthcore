"""Topological knowledge from observed movement and outcomes.

Input is a normalized *trace* per attempt (same shape for native evidence and
for the offline simulator):

    {"attempt": "opp-58", "map": 36, "party": "comp-a", "ok": True,
     "samples": [[t, x, y, z], ...],                 # tank positions, ~3 s apart
     "events":  [{"t":..., "type": "boss_kill", "entry": 644, "x":..,"y":..,"z":..},
                 {"type": "lever"|"door"|"wipe"|"unreachable"|"pull", ...}]}

Positions are quantized into cells (8 yd horizontally, 5 yd vertically so
stacked floors stay apart, as in Deadmines' foundry ramp). Consecutive samples
closer than JUMP_YD become traversal edges; larger jumps (release, graveyard,
teleport) are not edges. Landmarks are where progress happened: boss kills,
levers and doors. Their order comes from the median rank across attempts.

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


def edges_of(samples: list[list[float]]) -> list[tuple[tuple, tuple]]:
    out = []
    for prev, cur in zip(samples, samples[1:]):
        if _dist(prev[1:4], cur[1:4]) > JUMP_YD:
            continue
        a, b = cell(*prev[1:4]), cell(*cur[1:4])
        if a != b:
            out.append((a, b) if a <= b else (b, a))
    return out


def landmark_id(ev: dict[str, Any]) -> tuple[str, int]:
    return (ev["type"], int(ev.get("entry", 0)))


def observe_trace(ledger: Ledger, trace: dict[str, Any], ts: float) -> None:
    """Turn one attempt into supporting/contradicting observations (site knowledge)."""
    src = str(trace["attempt"])
    m = int(trace["map"])
    for a, b in set(edges_of(trace["samples"])):
        ledger.observe(("edge", m, a, b), supports=True, source=src, ts=ts)
        ledger.observe(("blocked", m, a, b), supports=False, source=src, ts=ts)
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
            a, b = cell(*ev["from"]), cell(*ev["to"])
            pair = (a, b) if a <= b else (b, a)
            ledger.observe(("blocked", m, pair[0], pair[1]), supports=True, source=src, ts=ts)
            ledger.observe(("edge", m, pair[0], pair[1]), supports=False, source=src, ts=ts)
        elif ev["type"] == "landmark_missing":
            for key in [k for k in ledger.records
                        if k[:4] == ("landmark", m, ev["kind"], int(ev["entry"]))]:
                ledger.observe(key, supports=False, source=src, ts=ts)
    # Procedural order: a lever that was used before a door was passed.
    levers = [e for e in lms if e["type"] == "lever"]
    doors = [e for e in lms if e["type"] == "door"]
    for d in doors:
        for lv in levers:
            if lv["t"] <= d["t"]:
                ledger.observe(("lever_before", m, int(d["entry"]), int(lv["entry"])),
                               supports=True, source=src, ts=ts)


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
                    "rank": p["rank"], "sources": len(r.support), "confidence": round(lb, 3)})
    out.sort(key=lambda w: (w["rank"], w["kind"], w["entry"]))
    return out


def known_graph(ledger: Ledger, map_id: int, now: float) -> dict[tuple, set[tuple]]:
    g: dict[tuple, set[tuple]] = {}
    blocked = {(r.key[2], r.key[3]) for r in ledger.usable_prefix(("blocked", map_id), now)}
    for r in ledger.usable_prefix(("edge", map_id), now):
        a, b = r.key[2], r.key[3]
        if (a, b) in blocked:
            continue
        g.setdefault(a, set()).add(b)
        g.setdefault(b, set()).add(a)
    return g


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
