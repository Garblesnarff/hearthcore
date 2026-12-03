"""SYNTHETIC Deadmines capture writer. Deterministic from (seed, variant). NOT gameplay evidence.

Used by the tests and by ``ops/crucible/run-deadmines.sh --synthetic`` to prove the pipeline end to end.
The capture is marked ``synthetic: true`` and the analysis banner says so.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

ROLES = {101: "tank", 102: "healer", 103: "damage", 104: "damage", 105: "damage"}
BOSSES = [644, 643, 1763, 646, 647, 639]
VARIANTS = {
    # name: (bosses_to_kill, wipes, tick_scale, hp_low_share, spread_scale)
    "completed": (6, 0, 1.0, 0.05, 1.0),
    "wiped": (2, 1, 1.0, 0.20, 1.0),
    "partial": (3, 0, 1.0, 0.08, 1.0),
    "cheap": (6, 0, 0.8, 0.05, 1.0),        # cheaper ticks, same gameplay
    "cheap_worse": (6, 0, 0.8, 0.30, 2.5),  # cheaper ticks, worse gameplay: the guard must block this
}


def write_capture(directory: str | Path, *, seed: int = 0, variant: str = "completed") -> Path:
    kills, wipes, tick_scale, hp_low, spread_scale = VARIANTS[variant]
    rnd = random.Random(f"{variant}:{seed}")
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    seq = 0
    rows: list[dict] = []

    def ev(t_sec: float, etype: str, guid: int = 0, a: int = 0, b: int = 0, detail: str = "") -> None:
        nonlocal seq
        seq += 1
        rows.append({"scenario_id": "deadmines-autonomous", "attempt_id": 1, "seq": seq, "ts_ms": int(1_000_000 + t_sec * 1000),
                     "event_type": etype, "guid": guid, "group_id": 7, "instance_id": 55, "map_id": 36,
                     "val_a": a, "val_b": b, "detail": detail})

    ev(0, "run_start", 0, 1, 0)
    ev(5, "party_formed", 101, 5)
    for i, g in enumerate(ROLES):
        ev(20 + i, "dungeon_entered", g)
    t = 60.0
    for i in range(kills):
        t += rnd.uniform(60, 120)
        ev(t - 20, "healer_ready", 101, 1)
        ev(t - 15, "tank_pull", 101, BOSSES[i], 1)
        ev(t - 10, "boss_engaged", 103, BOSSES[i])
        ev(t, "boss_killed", 101, BOSSES[i])
    for _ in range(wipes):
        for g in list(ROLES)[:3]:
            ev(t + 5, "bot_death", g)
        ev(t + 6, "party_wipe", 103, 5, 0, "evidence_wipe")
    if variant == "cheap_worse":
        for g in (103, 104):
            ev(t + 1, "bot_death", g)
    if kills == 6:
        for g in ROLES:
            ev(t + 30, "dungeon_exited", g)
    ev(t + 35, "run_end", 0)
    counters = []
    for g, role in ROLES.items():
        c = {"damage_done": 0 if role == "healer" else rnd.randint(40000, 60000) if role == "damage" else 20000,
             "heal_done": rnd.randint(50000, 70000) if role == "healer" else 0,
             "damage_taken": rnd.randint(30000, 40000) if role == "tank" else rnd.randint(2000, 8000),
             "spell_casts": rnd.randint(150, 300),
             "hp_samples": 200, "hp_low_samples": int(200 * hp_low * rnd.uniform(0.8, 1.2)),
             "mana_samples": 200, "mana_low_samples": int(200 * 0.1), "mana_pct_sum": 200 * (55 if role == "healer" else 70)}
        counters += [{"scenario_id": "deadmines-autonomous", "attempt_id": 1, "guid": g, "counter_key": k, "value": v}
                     for k, v in c.items()]
    lines = [json.dumps({**r, "kind": "event"}, sort_keys=True) for r in rows]
    lines += [json.dumps({**c, "kind": "counter"}, sort_keys=True) for c in counters]
    (d / "telemetry.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (d / "capture.json").write_text(json.dumps({"synthetic": True, "variant": variant, "seed": seed,
                                                "roles": {str(k): v for k, v in ROLES.items()}}, indent=1) + "\n", encoding="utf-8")

    log = ["2026-01-01 20:00:00 [CompanionCoop] Tankbot accepted native LFG proposal 9 for opp #3 (lfgId=6)"]
    for i, e in enumerate(BOSSES[:kills]):
        log.append(f"2026-01-01 20:{i + 1:02d}:00 [Companion] Tankbot killorder pack=2 reason=lowest-hp moves=1 engaged=3 order=[a,b]")
    for _ in range(wipes):
        log.append("2026-01-01 20:08:00 [Companion] wipe in instance 55 (last death: Dpsbot)")
    if kills == 6:
        log.append("2026-01-01 20:09:00 [CompanionCoop] Group 7 defeated final boss Edwin VanCleef (entry 639) on map 36 — starting loot grace")
    for _ in range(rnd.randint(2, 4)):
        log.append(f"2026-01-01 20:05:00 [SlowTickBot] Tankbot total={int(rnd.uniform(60, 110) * tick_scale)}ms lease=1ms combat=5ms duty=0ms quest=0ms")
    (d / "Playerbots.log").write_text("\n".join(log) + "\n", encoding="utf-8")
    (d / "Server.log").write_text("\n".join(
        f"2026-01-01 20:00:{i % 60:02d} Update time diff: {int(rnd.uniform(18, 40) * tick_scale)}" for i in range(60)) + "\n", encoding="utf-8")

    snaps = []
    for i in range(40):
        units = []
        for j, g in enumerate(ROLES):
            units.append({"g": g, "m": 36, "x": -100.0 + j * 4 * spread_scale + rnd.uniform(-1, 1) * spread_scale,
                          "y": -500.0 + rnd.uniform(-2, 2) * spread_scale, "hp": 1000, "d": False})
        snaps.append({"t": 1000 + i * 3, "units": units})
    if wipes:
        for s in snaps[10:15]:
            s["units"][2]["d"] = True
    (d / "live_positions.jsonl").write_text("\n".join(json.dumps(s) for s in snaps) + "\n", encoding="utf-8")
    return d
