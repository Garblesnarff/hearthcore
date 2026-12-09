"""Export promoted site knowledge to the text format read by CompanionExperienceLogic.h.

Only promoted, unexpired records are written. A map is written only when at
least two landmarks are usable.

Expiry (review finding F6): the file's per-map expiry is the earliest expiry
of EVERY record whose content the file asserts: each landmark waypoint, each
edge behind each corridor waypoint, and each blocked edge. The C++ side never
trusts a line longer than the ledger would. (Recency weighting cannot make a
record unusable earlier: after the last observation every weight decays by the
same factor, so the proportion, and with it the lower bound, is constant until
expiry. tests/test_experience.py checks this.) A lever left out of the route
asserts that it is not needed, so the records that refute its necessity count
too. Records that only RESTRICT the route (gated edges, lever requirements)
are not asserted by the file; if they
expire, the written route is still conservative.

Schema 2 (findings F3, F5): blocked edges are directed (a -> b), and corridor
waypoints (kind 4) carry the learned path between landmarks, which is what the
native waypoint follower consumes.
"""

from __future__ import annotations

import math

from . import SCHEMA_VERSION, topo
from .ledger import Ledger

KIND_CODE = {"boss_kill": 1, "lever": 2, "door": 3, "corridor": 4}
MAX_WAYPOINTS = 32
MAX_BLOCKED = 256
MAX_MAPS = 16
COORD_LIMIT = 20000.0  # CompanionExperienceLogic.h kCoordLimit
MAX_MAP_ID = 100000
U32 = 0xFFFFFFFF


def _ok_waypoint(w: dict) -> bool:
    return (0 <= int(w["entry"]) <= U32
            and all(math.isfinite(w[k]) and abs(w[k]) <= COORD_LIMIT for k in ("x", "y", "z")))


def _f(v: float) -> str:
    if not math.isfinite(v):
        raise ValueError("non-finite coordinate")
    s = f"{v:.3f}"
    return "0.000" if s == "-0.000" else s


def export_priors(ledger: Ledger, map_ids: list[int], now: float) -> str:
    lines = [f"HCEXP {SCHEMA_VERSION}"]
    written = 0
    for m in sorted(set(map_ids)):
        if not 0 <= m <= MAX_MAP_ID:
            continue
        # A record the C++ reader would reject is dropped here, so one bad record cannot void the file.
        route = [w for w in topo.compile_route(ledger, m, now) if _ok_waypoint(w)]
        if len(route) > MAX_WAYPOINTS:  # keep every landmark; drop corridor points evenly
            route = _thin(route, MAX_WAYPOINTS)
        if sum(1 for w in route if w["kind"] != "corridor") < 2 or written >= MAX_MAPS:
            continue
        blocked_recs = sorted((r for r in ledger.usable_prefix(("blocked", m), now)
                               if r.key[2] != r.key[3] and all(abs(v) < 2**31 for v in (*r.key[2], *r.key[3]))),
                              key=lambda r: (r.key[2], r.key[3]))[:MAX_BLOCKED]
        asserted = ([ledger.records[k] for w in route for k in w["keys"]] + blocked_recs
                    + [ledger.records[k] for k in topo.omission_keys(ledger, m, now)])
        expires = max(1, int(min(r.last_seen for r in asserted) + ledger.policy.expire_after_s))
        sources = min(w["sources"] for w in route)
        lines.append(f"M {m} {int(expires)} {sources}")
        for w in route:
            conf = min(1.0, max(0.0, w["confidence"]))
            lines.append(f"W {m} {KIND_CODE[w['kind']]} {int(w['entry'])} {_f(w['x'])} {_f(w['y'])} "
                         f"{_f(w['z'])} {conf:.3f}")
        for a, b in ((r.key[2], r.key[3]) for r in blocked_recs):
            lines.append(f"B {m} {a[0]} {a[1]} {a[2]} {b[0]} {b[1]} {b[2]}")
        written += 1
    lines.append("END")
    return "\n".join(lines) + "\n"


def _thin(route: list[dict], cap: int) -> list[dict]:
    landmarks = [i for i, w in enumerate(route) if w["kind"] != "corridor"]
    if len(landmarks) >= cap:
        return [route[i] for i in landmarks[:cap]]
    corridors = [i for i, w in enumerate(route) if w["kind"] == "corridor"]
    keep_n = cap - len(landmarks)
    keep = {corridors[int(j * len(corridors) / keep_n)] for j in range(keep_n)}
    return [w for i, w in enumerate(route) if w["kind"] != "corridor" or i in keep]
