"""Scenario schema for the tactical simulator (SYNTHETIC research code).

A scenario is ONE pull: the enemies, the terrain options and the risk of a patrol
joining. The schema is fixed BEFORE any learner result exists, so the training
generator (tactical.py) and the independently written held-out generator
(tactical_heldout.py) produce the same shape. validate() is the contract.

Units: hp in hit points, dps in damage per second against the current target,
seconds, yards. Values are on the scale of a level 20-30 five-player dungeon.
"""

from __future__ import annotations

import math
from typing import Any

MOB_KINDS = ("melee", "caster", "healer")
BOUNDS = {
    "hp": (200.0, 6000.0),
    "dps": (0.0, 80.0),            # melee auto-attack damage per second
    "cast_dmg": (0.0, 900.0),      # caster: damage of one interruptible cast
    "heal": (0.0, 1500.0),         # healer: amount of one interruptible heal on a hurt ally
    "cast_every": (3.0, 20.0),     # seconds between casts (caster or healer)
    "pull_distance": (5.0, 45.0),
    "patrol_chance": (0.0, 0.6),   # probability per 10 s of fight that the patrol joins
}
MAX_MOBS = 6
MAX_PATROL = 3


def _num(v: Any, lo: float, hi: float) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and lo <= v <= hi


def validate_mob(m: Any) -> str | None:
    if not isinstance(m, dict):
        return "mob is not an object"
    if m.get("kind") not in MOB_KINDS:
        return f"bad kind {m.get('kind')!r}"
    for k in ("hp", "dps", "cast_dmg", "heal", "cast_every"):
        if not _num(m.get(k), *BOUNDS[k]):
            return f"bad {k}: {m.get(k)!r}"
    if not isinstance(m.get("cc_immune"), bool):
        return "cc_immune must be bool"
    if m["kind"] == "melee" and (m["cast_dmg"] != 0 or m["heal"] != 0):
        return "melee mobs do not cast"
    if m["kind"] == "caster" and m["heal"] != 0:
        return "casters do not heal"
    if m["kind"] == "healer" and m["cast_dmg"] != 0:
        return "healers do not cast damage"
    return None


def validate(s: Any) -> str | None:
    """None when the scenario is valid, else the first problem found."""
    if not isinstance(s, dict) or not isinstance(s.get("id"), str) or not s["id"]:
        return "scenario needs a non-empty string id"
    mobs = s.get("mobs")
    if not isinstance(mobs, list) or not 1 <= len(mobs) <= MAX_MOBS:
        return "mobs must be a list of 1..6"
    for m in mobs:
        err = validate_mob(m)
        if err:
            return err
    patrol = s.get("patrol")
    if not isinstance(patrol, list) or len(patrol) > MAX_PATROL:
        return "patrol must be a list of 0..3"
    for m in patrol:
        err = validate_mob(m)
        if err:
            return "patrol: " + err
    if not _num(s.get("pull_distance"), *BOUNDS["pull_distance"]):
        return "bad pull_distance"
    if not _num(s.get("patrol_chance"), *BOUNDS["patrol_chance"]):
        return "bad patrol_chance"
    if not patrol and s["patrol_chance"] != 0:
        return "patrol_chance must be 0 without a patrol"
    if not isinstance(s.get("los_available"), bool):
        return "los_available must be bool"
    return None
