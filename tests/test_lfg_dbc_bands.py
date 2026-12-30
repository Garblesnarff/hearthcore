"""#367 Step 5B: verify Python DUNGEON_CATALOG and C++ CompanionLfgBridgeLogic.h match LFGDungeons.dbc.

Compares min_level and max_level for every entry in hearthcore/dungeons.py and
mod-playerbots-companions/src/Bot/CompanionLfgBridgeLogic.h against data/lfg_dungeons_dbc.csv
(exported directly from the server's installed WotLK 3.3.5a LFGDungeons.dbc).
"""
from __future__ import annotations

import csv
import re
import unittest
from pathlib import Path

from hearthcore.dungeons import DUNGEON_CATALOG

ROOT = Path(__file__).resolve().parent.parent
DBC_CSV = ROOT / "data" / "lfg_dungeons_dbc.csv"
CPP_HDR = ROOT / "mod-playerbots-companions" / "src" / "Bot" / "CompanionLfgBridgeLogic.h"


def _load_dbc_csv() -> dict[int, dict[str, int | str]]:
    out: dict[int, dict[str, int | str]] = {}
    with DBC_CSV.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            lid = int(row["lfg_id"])
            out[lid] = {
                "lfg_id": lid,
                "map_id": int(row["map_id"]),
                "difficulty": int(row["difficulty"]),
                "min_level": int(row["min_level"]),
                "max_level": int(row["max_level"]),
                "name": row["name"],
            }
    return out


class TestLfgDbcBands(unittest.TestCase):
    def test_python_catalog_matches_dbc_csv(self) -> None:
        dbc = _load_dbc_csv()
        self.assertGreaterEqual(len(dbc), 92)
        mismatches: list[str] = []
        for spec in DUNGEON_CATALOG:
            row = dbc.get(spec.lfg_dungeon_id)
            if row is None:
                mismatches.append(f"{spec.dungeon_id}: lfg_id={spec.lfg_dungeon_id} missing from CSV")
                continue
            if (spec.min_level, spec.max_level) != (row["min_level"], row["max_level"]):
                mismatches.append(
                    f"{spec.dungeon_id} (lfg={spec.lfg_dungeon_id}): "
                    f"py=({spec.min_level},{spec.max_level}) != dbc=({row['min_level']},{row['max_level']})"
                )
        self.assertEqual(mismatches, [], "\n".join(mismatches))

    def test_cpp_fallback_table_matches_dbc_csv(self) -> None:
        dbc = _load_dbc_csv()
        txt = CPP_HDR.read_text(encoding="utf-8")
        matched = 0
        mismatches: list[str] = []
        for m in re.finditer(r"\{\s*(\d+)u?\s*,\s*(\d+)u?\s*,\s*(\d+)u?\s*,\s*(\d+)u?\s*,\s*(\d+)u?\s*,", txt):
            lid, map_id, diff, min_l, max_l = map(int, m.groups())
            row = dbc.get(lid)
            if row is None or row["map_id"] != map_id:
                continue
            matched += 1
            if (min_l, max_l) != (row["min_level"], row["max_level"]):
                mismatches.append(
                    f"lfg={lid} map={map_id} diff={diff}: "
                    f"cpp=({min_l},{max_l}) != dbc=({row['min_level']},{row['max_level']})"
                )
        self.assertGreaterEqual(matched, 92, f"expected >= 92 C++ LFG rows, matched {matched}")
        self.assertEqual(mismatches, [], "\n".join(mismatches))


if __name__ == "__main__":
    unittest.main()
