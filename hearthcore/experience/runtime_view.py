"""The runtime view: exactly what the native header would see (review finding F5).

The first draft let the simulated "experienced" party walk the learned cell
graph directly. The native runtime cannot: it reads only the exported text
(CompanionExperienceLogic.h ParsePriors), applies ChooseRoute, and follows an
ordered waypoint list with stock pathing (as it does for LookupDungeonRoute).
This module parses the same text with the same rules and applies the same
gate, so the simulator's experienced arm consumes nothing the runtime lacks.

It is deliberately a second, independent reader of the format: a test checks
that it and the C++ parser accept and reject the same files.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import SCHEMA_VERSION

KIND_NAME = {1: "boss_kill", 2: "lever", 3: "door", 4: "corridor"}
COORD_LIMIT = 20000.0


@dataclass
class MapView:
    map_id: int
    expires: int
    sources: int
    waypoints: list[tuple[str, int, float, float, float, float]] = field(default_factory=list)
    blocked: set[tuple[tuple[int, int, int], tuple[int, int, int]]] = field(default_factory=set)


@dataclass(frozen=True)
class Gate:
    """Mirror of CompanionExperience::Config (defaults copied from the header)."""
    enable: bool = True  # the header defaults to false; experiments enable it explicitly
    min_confidence: float = 0.65
    min_waypoints: int = 2
    min_sources: int = 5


def parse(text: str) -> dict[int, MapView] | None:
    """None when the file is rejected (fail closed, like the header)."""
    lines = text.split("\n")
    if not lines or lines[0] != f"HCEXP {SCHEMA_VERSION}":
        return None
    out: dict[int, MapView] = {}
    ended = False
    for ln in lines[1:]:
        if ended:
            if ln != "":
                return None
            continue
        if ln == "END":
            ended = True
            continue
        parts = ln.split(" ")
        try:
            if parts[0] == "M" and len(parts) == 4:
                m, exp, src = int(parts[1]), int(parts[2]), int(parts[3])
                if m < 0 or src < 1 or m in out:
                    return None
                out[m] = MapView(m, exp, src)
            elif parts[0] == "W" and len(parts) == 8:
                m, kind, entry = int(parts[1]), int(parts[2]), int(parts[3])
                x, y, z, conf = (float(v) for v in parts[4:8])
                if m not in out or kind not in KIND_NAME or not all(
                        math.isfinite(v) and abs(v) <= COORD_LIMIT for v in (x, y, z)) or not 0 <= conf <= 1:
                    return None
                out[m].waypoints.append((KIND_NAME[kind], entry, x, y, z, conf))
            elif parts[0] == "B" and len(parts) == 8:
                m = int(parts[1])
                a = (int(parts[2]), int(parts[3]), int(parts[4]))
                b = (int(parts[5]), int(parts[6]), int(parts[7]))
                if m not in out or a == b:
                    return None
                out[m].blocked.add((a, b))
            else:
                return None
        except ValueError:
            return None
    return out if ended else None


def choose(view: dict[int, MapView] | None, map_id: int, has_stock: bool, now: float,
           gate: Gate = Gate()) -> MapView | None:
    """Mirror of ChooseRoute: stock wins; otherwise a fully confident, unexpired route or nothing."""
    if has_stock or not gate.enable or not view or map_id not in view:
        return None
    mv = view[map_id]
    if now >= mv.expires or mv.sources < gate.min_sources or len(mv.waypoints) < gate.min_waypoints:
        return None
    if any(w[5] < gate.min_confidence for w in mv.waypoints):
        return None
    return mv
