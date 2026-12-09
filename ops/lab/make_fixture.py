#!/usr/bin/env python3
"""Generate the 5 synthetic lab characters: fixture.json (explicit level, gear, talents, role) + characters.sql.

SYNTHETIC. No production data. The SQL targets a minimal column subset of AzerothCore's `characters` table; it has NOT been
run against a real AzerothCore schema in this repository's CI (evidence level: logic test only). gear/talents are recorded in the
manifest only; loading them needs item_instance/character_inventory/character_talent rows that depend on the installed DB version.
Usage: make_fixture.py OUT_DIR [--seed N]. Deterministic for a given seed.
"""
from __future__ import annotations
import argparse, json, random
from pathlib import Path

PARTY = [  # name, race, class, role, level, spec
    ("Labtank", 1, 1, "tank", 20, "protection"), ("Labheal", 1, 5, "healer", 20, "holy"),
    ("Labmage", 1, 8, "dps", 20, "frost"), ("Labrogue", 1, 4, "dps", 20, "combat"),
    ("Labhunt", 1, 3, "dps", 20, "beast_mastery")]
BASE_GUID = 900001
ACCOUNT = 900001  # synthetic account id range, never a real one


def build(seed: int = 1) -> dict:
    rng = random.Random(seed)
    chars = []
    for i, (name, race, cls, role, level, spec) in enumerate(PARTY):
        chars.append({"guid": BASE_GUID + i, "account": ACCOUNT, "name": name, "race": race, "class": cls, "role": role,
                      "level": level, "spec": spec, "map": 0, "x": -5600.0 + rng.random(), "y": -480.0 + rng.random(), "z": 396.0,
                      "gear": f"synthetic-level-{level}-{role}-set", "talents": f"synthetic-{spec}-{level}"})
    return {"synthetic": True, "seed": seed, "group": {"leader_guid": BASE_GUID, "size": len(chars)}, "characters": chars}


def to_sql(fx: dict) -> str:
    lines = ["-- SYNTHETIC lab characters. Target database must start with lab_ (see lab_guard.py).", "START TRANSACTION;"]
    for c in fx["characters"]:
        lines.append("INSERT INTO characters (guid, account, name, race, class, gender, level, map, position_x, position_y, position_z) "
                     f"VALUES ({c['guid']}, {c['account']}, '{c['name']}', {c['race']}, {c['class']}, 0, {c['level']}, {c['map']}, "
                     f"{c['x']:.3f}, {c['y']:.3f}, {c['z']:.3f});")
    lines.append("COMMIT;")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out"); ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    fx = build(a.seed)
    (out / "fixture.json").write_text(json.dumps(fx, indent=2, sort_keys=True) + "\n")
    (out / "characters.sql").write_text(to_sql(fx))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
