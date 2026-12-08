"""The runtime view: exactly what the native header would see (review finding F5).

The first draft let the simulated "experienced" party walk the learned cell
graph directly. The native runtime cannot: it reads only the exported text
(CompanionExperienceLogic.h ParsePriors), applies ChooseRoute, and follows an
ordered waypoint list with stock pathing (as it does for LookupDungeonRoute).
This module parses the same text with the same rules and applies the same
gate, so the simulator's experienced arm consumes nothing the runtime lacks.

It is deliberately a second reader of the format. tests/test_experience.py
runs a g++ differential test: both parsers must accept and reject the same files.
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
    blocked_order: list = field(default_factory=list)  # file order, for the capacity check


@dataclass(frozen=True)
class Gate:
    """Mirror of CompanionExperience::Config (defaults copied from the header)."""
    enable: bool = True  # the header defaults to false; experiments enable it explicitly
    min_confidence: float = 0.65
    min_waypoints: int = 2
    min_sources: int = 5


MAX_LINE, MAX_MAPS, MAX_WAYPOINTS, MAX_BLOCKED = 160, 16, 32, 256  # header kMaxLine/kMaxMaps/...


class _Tok:
    """Byte cursor that mirrors detail::ParseU64 / ParseI32 / ParseFloat / AtEnd in the header."""

    def __init__(self, b: bytes, i: int = 0):
        self.b, self.i = b, i

    def _c(self) -> int:
        return self.b[self.i] if self.i < len(self.b) else 0

    def _skip(self) -> None:
        while self._c() == 0x20:
            self.i += 1

    def _digit(self) -> bool:
        return 0x30 <= self._c() <= 0x39

    def u64(self) -> int | None:
        self._skip()
        if not self._digit():
            return None
        v, digits = 0, 0
        while self._digit():
            digits += 1
            if digits > 19:
                return None
            v = v * 10 + self._c() - 0x30
            self.i += 1
        v &= 0xFFFFFFFFFFFFFFFF  # uint64 wrap, as in C++
        return v if self._c() in (0x20, 0) else None

    def i32(self) -> int | None:
        self._skip()
        neg = False
        if self._c() == 0x2D:
            neg = True
            self.i += 1
            if not self._digit():
                return None
        v = self.u64()
        if v is None or v > 2147483647:
            return None
        return -v if neg else v

    def f(self) -> float | None:
        self._skip()
        neg = False
        if self._c() == 0x2D:
            neg = True
            self.i += 1
        if not self._digit():
            return None
        v, digits = 0.0, 0
        while self._digit():
            digits += 1
            if digits > 9:
                return None
            v = v * 10.0 + (self._c() - 0x30)
            self.i += 1
        if self._c() == 0x2E:
            self.i += 1
            if not self._digit():
                return None
            scale, frac = 0.1, 0
            while self._digit():
                frac += 1
                if frac > 6:
                    return None
                v += (self._c() - 0x30) * scale
                scale *= 0.1
                self.i += 1
        if self._c() not in (0x20, 0):
            return None
        return -v if neg else v

    def at_end(self) -> bool:
        self._skip()
        return self._c() == 0


def parse(text: str | bytes) -> dict[int, MapView] | None:
    """None when the file is rejected. Mirrors ParsePriors byte for byte (checked by a g++ differential test)."""
    b = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    if not b:
        return None
    out: dict[int, MapView] = {}
    saw_header = saw_end = False
    for line in b.split(b"\n") if not b.endswith(b"\n") else b[:-1].split(b"\n"):
        if b"\0" in line or len(line) > MAX_LINE:
            return None
        if not line:
            continue
        if saw_end:
            return None
        if not saw_header:
            if not line.startswith(b"HCEXP "):
                return None
            t = _Tok(line, 5)
            v = t.u64()
            if v is None or not t.at_end() or v != SCHEMA_VERSION:
                return None
            saw_header = True
            continue
        if line == b"END":
            saw_end = True
            continue
        if len(line) < 2 or line[1:2] != b" ":
            return None
        tag = line[0:1]
        t = _Tok(line, 1)
        m = t.u64()
        if m is None or m > 100000:
            return None
        if tag == b"M":
            exp, src = t.u64(), t.u64()
            if exp is None or src is None or not t.at_end():
                return None
            if m in out or len(out) >= MAX_MAPS or src == 0 or src > 1000000:
                return None
            out[m] = MapView(m, exp, src)
            continue
        if m not in out:
            return None
        mv = out[m]
        if tag == b"W":
            kind, entry = t.u64(), t.u64()
            x, y, z, conf = t.f(), t.f(), t.f(), t.f()
            if None in (kind, entry, x, y, z, conf) or not t.at_end():
                return None
            if kind not in KIND_NAME or entry > 0xFFFFFFFF:
                return None
            if any(abs(v) > COORD_LIMIT for v in (x, y, z)) or not 0.0 <= conf <= 1.0:
                return None
            if len(mv.waypoints) >= MAX_WAYPOINTS:
                return None
            mv.waypoints.append((KIND_NAME[kind], entry, x, y, z, conf))
            continue
        if tag == b"B":
            c = [t.i32() for _ in range(6)]
            if None in c or not t.at_end():
                return None
            a, bb = tuple(c[:3]), tuple(c[3:])
            if a == bb or len(mv.blocked_order) >= MAX_BLOCKED:
                return None
            mv.blocked.add((a, bb))
            mv.blocked_order.append((a, bb))
            continue
        return None
    if not saw_header or not saw_end:
        return None
    return out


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
