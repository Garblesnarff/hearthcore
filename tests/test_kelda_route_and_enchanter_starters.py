"""Regression tests for Stormwind->Elwynn road routing (Kelda gather:2318 stall)
and Apprentice Enchanting starter spell provisioning (Ashwick & guild Enchanters).
"""
from __future__ import annotations

import heapq
import math
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMP_SRC = ROOT / "mod-playerbots-companions" / "src"


def _parse_road_nodes(route_cpp: str) -> list[tuple[int, float, float, list[int]]]:
    pat = re.compile(
        r"\{(\d+),\s*(-?\d+(?:\.\d+)?)f,\s*(-?\d+(?:\.\d+)?)f,\s*-?\d+(?:\.\d+)?f,\s*\{([^}]+)\}\}"
    )
    nodes: list[tuple[int, float, float, list[int]]] = []
    for m in pat.finditer(route_cpp):
        map_id = int(m.group(1))
        x = float(m.group(2))
        y = float(m.group(3))
        nbrs = [int(tok.strip()) for tok in m.group(4).split(",") if int(tok.strip()) >= 0]
        nodes.append((map_id, x, y, nbrs))
    return nodes


def _road_ratio(
    nodes: list[tuple[int, float, float, list[int]]],
    sx: float, sy: float, dx: float, dy: float,
    map_id: int = 0,
    exclude_nodes: set[int] | None = None,
) -> float:
    exclude = exclude_nodes or set()
    direct = math.hypot(dx - sx, dy - sy)
    entry = min(
        ((math.hypot(x - sx, y - sy), i) for i, (m, x, y, _) in enumerate(nodes) if m == map_id and i not in exclude),
        key=lambda t: t[0],
    )
    exit_n = min(
        ((math.hypot(x - dx, y - dy), i) for i, (m, x, y, _) in enumerate(nodes) if m == map_id and i not in exclude),
        key=lambda t: t[0],
    )
    dist = [1e9] * len(nodes)
    dist[entry[1]] = 0.0
    pq = [(0.0, entry[1])]
    while pq:
        d, u = heapq.heappop(pq)
        if d > dist[u]:
            continue
        _, ux, uy, nbrs = nodes[u]
        for v in nbrs:
            if v in exclude:
                continue
            _, vx, vy, _ = nodes[v]
            nd = d + math.hypot(vx - ux, vy - uy)
            if nd < dist[v]:
                dist[v] = nd
                heapq.heappush(pq, (nd, v))
    total = entry[0] + dist[exit_n[1]] + exit_n[0]
    return total / direct


class TestKeldaRouteAndEnchanterStarters(unittest.TestCase):
    def test_elwynn_midroad_node_and_road_factor_logic(self) -> None:
        route_cpp = (COMP_SRC / "Bot" / "CompanionRoute.cpp").read_text(encoding="utf-8")
        self.assertIn("{0, -9490.0f, -550.0f, 57.0f, {3, 7, -1, -1}}", route_cpp)
        self.assertIn("{0, -9465.5f, 74.0f, 56.8f, {2, 4, 6, 28}}", route_cpp)
        self.assertIn("{0, -9610.2f, -1032.1f, 41.3f, {28, 8, -1, -1}}", route_cpp)
        self.assertIn("constexpr float ROAD_MAX_FACTOR = 1.65f;", route_cpp)

        # Verify actual Dijkstra road/direct ratio for Stormwind Trade District -> Elwynn skinning spot
        nodes = _parse_road_nodes(route_cpp)
        self.assertGreaterEqual(len(nodes), 29)
        ratio_with_28 = _road_ratio(nodes, -8897.5, 621.6, -9460.0, -670.0)
        self.assertLess(ratio_with_28, 1.65, f"Expected ratio < 1.65 with node 28, got {ratio_with_28:.3f}")
        self.assertLess(ratio_with_28, 1.30)

        # Without node 28 (direct edge 3<->7), the same route exceeds 1.65 (would have been rejected!)
        nodes_no28 = [
            (m, x, y, [7 if n == 28 else n for n in nbrs] if i == 3 else ([3 if n == 28 else n for n in nbrs] if i == 7 else nbrs))
            for i, (m, x, y, nbrs) in enumerate(nodes)
        ]
        ratio_without_28 = _road_ratio(nodes_no28, -8897.5, 621.6, -9460.0, -670.0, exclude_nodes={28})
        self.assertGreater(ratio_without_28, ratio_with_28 + 0.30)

    def test_enchanter_starter_spells_provisioned(self) -> None:
        mgr_cpp = (COMP_SRC / "Bot" / "CompanionBotMgr.cpp").read_text(encoding="utf-8")
        self.assertIn("if (player->HasSkill(SKILL_ENCHANTING))", mgr_cpp)
        self.assertIn("static constexpr uint32 kEnchantStarterSpells[] = {7418, 7420, 7421, 13262};", mgr_cpp)
        self.assertIn("player->learnSpell(spellId);", mgr_cpp)


if __name__ == "__main__":
    unittest.main()
