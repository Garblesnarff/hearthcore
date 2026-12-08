"""Export promoted site knowledge to the text format read by CompanionExperienceLogic.h.

Only promoted, unexpired records are written. A map is written only when at
least two landmarks are usable. Expiry in the file is the earliest expiry of
the records it contains, so the C++ side never trusts a file longer than the
ledger would.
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
        route = [w for w in topo.learned_route(ledger, m, now) if _ok_waypoint(w)][:MAX_WAYPOINTS]
        if len(route) < 2 or written >= MAX_MAPS:
            continue
        recs = [r for r in ledger.usable_prefix(("landmark", m), now)]
        expires = max(1, int(min(r.last_seen for r in recs) + ledger.policy.expire_after_s))
        sources = min(w["sources"] for w in route)
        lines.append(f"M {m} {int(expires)} {sources}")
        for w in route:
            conf = min(1.0, max(0.0, w["confidence"]))
            lines.append(f"W {m} {KIND_CODE[w['kind']]} {int(w['entry'])} {_f(w['x'])} {_f(w['y'])} "
                         f"{_f(w['z'])} {conf:.3f}")
        blocked = sorted((r.key[2], r.key[3]) for r in ledger.usable_prefix(("blocked", m), now)
                         if r.key[2] != r.key[3] and all(abs(v) < 2**31 for v in (*r.key[2], *r.key[3])))
        for a, b in blocked[:MAX_BLOCKED]:
            lines.append(f"B {m} {a[0]} {a[1]} {a[2]} {b[0]} {b[1]} {b[2]}")
        written += 1
    lines.append("END")
    return "\n".join(lines) + "\n"
