"""SYNTHETIC Deadmines capture writer. Deterministic from (seed, variant). NOT gameplay evidence.

Used by the tests and by ``ops/crucible/run-deadmines.sh --synthetic`` to prove the pipeline end to end.
The capture is marked ``synthetic: true`` and the analysis banner says so.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
from pathlib import Path

from . import identity, telemetry

ROLES = {101: "tank", 102: "healer", 103: "damage", 104: "damage", 105: "damage"}
NAMES = {101: "Tankbot", 102: "Healbot", 103: "Dpsbot", 104: "Dpsbot2", 105: "Dpsbot3"}
START = dt.datetime(2026, 1, 1, 20, 0, 0, tzinfo=dt.timezone.utc)
GROUP, INSTANCE, MAP = 7, 55, 36
CONFIG_HASH = hashlib.sha256(b"synthetic-fixture-config").hexdigest()
BOSSES = [644, 643, 1763, 646, 647, 639]
VARIANTS = {
    # name: (bosses_to_kill, wipes, tick_scale, hp_low_share, spread_scale)
    "completed": (6, 0, 1.0, 0.05, 1.0),
    "wiped": (2, 1, 1.0, 0.20, 1.0),
    "partial": (3, 0, 1.0, 0.08, 1.0),
    "cheap": (6, 0, 0.8, 0.05, 1.0),        # cheaper ticks, same gameplay
    "cheap_worse": (6, 0, 0.8, 0.30, 2.5),  # cheaper ticks, worse gameplay: the guard must block this
}


# Identity string #283 writes on run_start AND run_end (CompanionTelemetry.cpp:156-167): schema|rev|core|realm|boot.
IDENT = "schema1|rev={rev}|core=d01b06014c12|realm=1|boot=1780000000"


def _mask() -> int:
    ev = sum(1 << i for i, n in enumerate(telemetry.EVENT_TYPES) if n in telemetry.IMPLEMENTED_EVENTS)
    cn = sum(1 << (32 + i) for i, n in enumerate(telemetry.COUNTER_CAPS) if n in telemetry.IMPLEMENTED_COUNTER_CAPS)
    return ev | cn


def write_capture(directory: str | Path, *, seed: int = 0, variant: str = "completed", attempt_id: int | None = None) -> Path:
    kills, wipes, tick_scale, hp_low, spread_scale = VARIANTS[variant]
    rnd = random.Random(f"{variant}:{seed}")
    attempt = attempt_id if attempt_id is not None else 1000 * (list(VARIANTS).index(variant) + 1) + seed + 1
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    start_ms = int(START.timestamp() * 1000)
    seq = 0
    rows: list[dict] = []

    def ev(t_sec: float, etype: str, guid: int = 0, a: int = 0, b: int = 0, detail: str = "") -> None:
        nonlocal seq
        seq += 1
        rows.append({"scenario_id": "deadmines-autonomous", "attempt_id": attempt, "seq": seq,
                     "ts_ms": start_ms + int(t_sec * 1000), "event_type": etype, "guid": guid, "group_id": GROUP,
                     "instance_id": INSTANCE, "map_id": MAP, "val_a": a, "val_b": b, "detail": detail})

    def stamp(t_sec: float) -> str:
        return (START + dt.timedelta(seconds=t_sec)).strftime("%Y-%m-%d %H:%M:%S")

    ev(0, "run_start", 0, telemetry.TELEMETRY_SCHEMA_VERSION, _mask(), IDENT.format(rev=f"synthetic-{variant}"))
    party_sig = hashlib.sha256(",".join(str(g) for g in sorted(ROLES)).encode()).hexdigest()[:16]
    ev(5, "party_formed", 101, 5, 0, party_sig)
    for i, g in enumerate(ROLES):
        ev(20 + i, "dungeon_entered", g)
    t = 60.0
    kill_times: list[float] = []
    for i in range(kills):
        t += rnd.uniform(60, 120)
        ev(t - 20, "healer_ready", 102, 1)
        ev(t - 15, "tank_pull", 101, BOSSES[i], 1, "normal")
        ev(t - 10, "boss_engaged", 103, BOSSES[i])
        ev(t, "boss_killed", 101, BOSSES[i])
        kill_times.append(t)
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
        ev(t + 31, "party_disbanded", 101)
        for g in ROLES:
            ev(t + 32, "activity_selected", g, 1)
    ev(t + 35, "run_end", 0, 0, 0, IDENT.format(rev=f"synthetic-{variant}"))
    rows[-1]["val_a"] = len(rows)
    emitted = len(rows)
    counters = []
    for g, role in ROLES.items():
        c = {"damage_done": 0 if role == "healer" else rnd.randint(40000, 60000) if role == "damage" else 20000,
             "heal_done": rnd.randint(50000, 70000) if role == "healer" else 0,
             "damage_taken": rnd.randint(30000, 40000) if role == "tank" else rnd.randint(2000, 8000),
             "spell_casts": rnd.randint(150, 300),
             "hp_samples": 200, "hp_low_samples": int(200 * hp_low * rnd.uniform(0.8, 1.2)),
             "loot_items": rnd.randint(1, 3) if kills == 6 else 0,
             "mana_samples": 200, "mana_low_samples": int(200 * 0.1), "mana_pct_sum": 200 * (55 if role == "healer" else 70)}
        counters += [{"scenario_id": "deadmines-autonomous", "attempt_id": attempt, "guid": g, "counter_key": k, "value": v}
                     for k, v in c.items()]
    counters += [{"scenario_id": "deadmines-autonomous", "attempt_id": attempt, "guid": 0, "counter_key": k, "value": v}
                 for k, v in (("_emitted", emitted), ("_deduped", 0), ("_rate_limited", 0), ("_dropped_ring", 0), ("_dropped_rowcap", 0),
                              ("_dropped_total", 0), ("_counter_overflow", 0), ("_accum_dropped", 0), ("_handed_to_db", emitted),
                              ("_seq_max", emitted), ("_humans_online_max", 0))]
    lines = [json.dumps({**r, "kind": "event"}, sort_keys=True) for r in rows]
    lines += [json.dumps({**c, "kind": "counter"}, sort_keys=True) for c in counters]
    (d / "telemetry.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    log = [f"{stamp(4)} [CompanionCoop] Tankbot accepted native LFG proposal 9 for opp #3 (lfgId=6)"]
    for i, kt in enumerate(kill_times):
        log.append(f"{stamp(kt - 5)} [Companion] Tankbot killorder pack=2 reason=lowest-hp moves=1 engaged=3 order=[a,b]")
    for _ in range(wipes):
        log.append(f"{stamp(t + 7)} [Companion] wipe in instance {INSTANCE} (last death: Dpsbot)")
    if kills == 6:
        log.append(f"{stamp(t + 1)} [CompanionCoop] Group {GROUP} defeated final boss Edwin VanCleef (entry 639) on map {MAP} — starting loot grace")
    for _ in range(rnd.randint(2, 4)):
        log.append(f"{stamp(rnd.uniform(30, t))} [SlowTickBot] Tankbot total={int(rnd.uniform(60, 110) * tick_scale)}ms lease=1ms combat=5ms duty=0ms quest=0ms")
    (d / "Playerbots.log").write_text("\n".join(log) + "\n", encoding="utf-8")
    (d / "Server.log").write_text("\n".join(
        f"{stamp(i * (t + 30) / 60)} Update time diff: {int(rnd.uniform(18, 40) * tick_scale)}" for i in range(60)) + "\n", encoding="utf-8")

    snaps = []
    for i in range(40):
        units = []
        for j, g in enumerate(ROLES):
            units.append({"g": g, "m": MAP, "x": -100.0 + j * 4 * spread_scale + rnd.uniform(-1, 1) * spread_scale,
                          "y": -500.0 + rnd.uniform(-2, 2) * spread_scale, "hp": 1000, "d": False})
        snaps.append({"t": start_ms / 1000.0 + 5 + i * 3, "units": units})
    if wipes:
        for s in snaps[10:15]:
            s["units"][2]["d"] = True
    (d / "live_positions.jsonl").write_text("\n".join(json.dumps(s) for s in snaps) + "\n", encoding="utf-8")

    chans = {name: {"status": "collected", "origin": "synthetic_fixture", "file": fname}
             for name, fname in identity.CHANNELS.items()}
    meta = {"synthetic": True, "variant": variant, "seed": seed, "roles": {str(k): v for k, v in ROLES.items()},
            "identity": {"schema": identity.IDENTITY_SCHEMA, "build_revision": f"synthetic-{variant}", "config_hash": CONFIG_HASH,
                         "attempt_id": attempt, "scenario_id": "deadmines-autonomous",
                         "participants": [{"guid": g, "role": r, "name": NAMES[g]} for g, r in ROLES.items()],
                         "group_id": GROUP, "map_id": MAP, "instance_id": INSTANCE,
                         "start_wall": START.isoformat(), "end_wall": (START + dt.timedelta(seconds=t + 37)).isoformat(),
                         "log_utc_offset_minutes": 0, "gm_intervention": False, "human_intervention": False,
                         "synthetic": True, "channels": chans}}
    (d / "capture.json").write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    identity.reseal_capture(d)
    return d
