#!/usr/bin/env python3
"""Generate the small, readable integrity fixtures under tests/fixtures/crucible_integrity/.

Every fixture is ONE tab-separated file: a few `#` header lines (description, declared context, expected finding codes),
the event rows, then a `#counters` section. They are SYNTHETIC. They prove the checks, never gameplay.
Usage: python3 experiments/crucible_integrity/make_fixtures.py [out-dir]   (default: tests/fixtures/crucible_integrity)
tests/test_crucible_integrity.py regenerates them in memory and fails if a committed file differs.
Stdlib only. Writes only into the output directory.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any, Callable

T0 = 1_780_000_000_000  # 2026-05-28T20:26:40Z, any plausible instant
SCEN, ATT, GROUP, INST, MAP = "deadmines-autonomous", 1, 7, 55, 36
PARTY = [101, 102, 103, 104, 105]
ROUTE = [644, 643, 1763, 646, 647]
FINAL = 639
MASK = (1 << 30) - 1  # every native event type
COLS = ["scenario_id", "attempt_id", "seq", "ts_ms", "event_type", "guid", "group_id", "instance_id", "map_id", "val_a", "val_b", "detail",
        "x", "y", "z", "party_sig", "build_revision", "boot_id", "pull_kind", "is_human"]
INT_COLS = {"attempt_id", "seq", "ts_ms", "guid", "group_id", "instance_id", "map_id", "val_a", "val_b", "is_human"}
FLOAT_COLS = {"x", "y", "z"}
SIG = "0123456789abcdef"
REV = "core-aaaaaaa+mod-bbbbbbb"


def ctx_default() -> dict[str, Any]:
    return {"scenario_id": SCEN, "attempt_id": ATT, "participants": PARTY, "group_id": GROUP, "instance_id": INST,
            "map_id": MAP, "provenance": "synthetic", "window_ms": [T0, T0 + 1_800_000], "route_entries": ROUTE,
            "final_boss_entry": FINAL, "gm_intervention": False, "human_intervention": False}


def _row(seq: int, dt_ms: int, et: str, guid: int = 0, *, a: int = 0, b: int = 0, detail: str = "", grp: int | None = None,
         inst: int | None = None, map_id: int | None = None, **opt: Any) -> dict[str, Any]:
    scoped = et in {"dungeon_entered", "dungeon_exited", "boss_engaged", "boss_killed", "tank_pull", "party_wipe"}
    r = {"seq": seq, "ts_ms": T0 + dt_ms, "event_type": et, "guid": guid,
         "group_id": (GROUP if guid and (scoped or et.startswith("party_")) else 0) if grp is None else grp,
         "instance_id": (INST if guid and scoped else 0) if inst is None else inst,
         "map_id": (MAP if guid and scoped else 0) if map_id is None else map_id,
         "val_a": a, "val_b": b, "detail": detail, "scenario_id": SCEN, "attempt_id": ATT, "party_sig": SIG, "build_revision": REV, "boot_id": "boot-1"}
    r.update(opt)
    return r


def base() -> tuple[list[dict[str, Any]], dict[tuple[int, str], int]]:
    rows: list[dict[str, Any]] = []

    def add(dt: int, et: str, guid: int = 0, **kw: Any) -> None:
        rows.append(_row(len(rows) + 1, dt, et, guid, **kw))
    add(0, "run_start", a=1, b=MASK, detail="schema1")
    for k, g in enumerate(PARTY):
        add(1_000 + k, "party_formed", g, a=5)
    for k, g in enumerate(PARTY):
        add(5_000 + k, "dungeon_entered", g, a=MAP, b=INST)
    add(20_000, "tank_pull", 101, a=1001, b=1, pull_kind="normal")
    t = 60_000
    for e in ROUTE + [FINAL]:
        add(t, "boss_engaged", 101, a=e)
        add(t + 30_000, "boss_killed", 101, a=e, x=-100.5 + e % 7, y=-200.25, z=50.0)
        t += 120_000
    add(t, "loot_received", 101, a=FINAL, b=1)
    for k, g in enumerate(PARTY):
        add(t + 10_000 + k, "dungeon_exited", g, a=MAP, b=INST)
    for k, g in enumerate(PARTY):
        add(t + 20_000 + k, "activity_selected", g, detail="gather")
    add(t + 30_000, "run_end", a=0, b=0, detail="end")
    n = len(rows)
    rows[-1]["val_a"] = n
    cnt = {(0, "_emitted"): n, (0, "_flushed_rows"): n, (0, "_dropped_ring"): 0, (0, "_dropped_rowcap"): 0,
           (0, "_counter_overflow"): 0, (0, "_accum_dropped"): 0, (0, "_deduped"): 0, (0, "_rate_limited"): 0}
    return rows, cnt


def _renumber(rows: list[dict[str, Any]]) -> None:
    for i, r in enumerate(rows, 1):
        r["seq"] = i


def _sync(rows, cnt):
    """Make the producer counters agree with the rows (a mutation that should only break ONE thing)."""
    cnt[(0, "_emitted")] = cnt[(0, "_flushed_rows")] = len(rows)


Mut = Callable[[list, dict, dict], tuple[str, list[str]]]


def m_clean(rows, cnt, ctx):
    return "A complete, unassisted, live-shaped run. Boss kill, reward, exit and recovery are all evidenced.", []


def m_overlap_marker(rows, cnt, ctx):
    ctx["_other_attempt"] = [T0 + 600_000, T0 + 2_400_000]
    return "Attempt 1 is also declared to run 10 minutes after attempt 2 started (the other attempt's window overlaps).", ["overlapping_attempts"]


def m_rebind_party(rows, cnt, ctx):
    for r in rows[12:]:
        if r["guid"] == 103:
            r["group_id"] = 99
    return "Bot 103 reports another group id (99) after the first pulls: rebound to a different party mid-run.", ["party_rebind", "wrong_scope_rows"]


def m_rebind_sig(rows, cnt, ctx):
    for r in rows[20:]:
        r["party_sig"] = "fedcba9876543210"
    return "The party signature changes halfway through the attempt.", ["party_rebind"]


def m_rebind_instance(rows, cnt, ctx):
    for r in rows:
        if r["guid"] == 104 and r["event_type"] == "dungeon_exited":
            r["instance_id"] = 56
    return "Bot 104 exits from instance 56 while the party entered instance 55.", ["instance_rebind", "wrong_scope_rows"]


def m_wrong_instance(rows, cnt, ctx):
    k = next(i for i, r in enumerate(rows) if r["event_type"] == "boss_killed")
    rows[k]["instance_id"] = 98
    return "One boss_killed row carries instance 98: another party's kill is mixed into this stream.", ["wrong_scope_rows", "instance_rebind", "missing_entry_event"]


def m_wrong_party(rows, cnt, ctx):
    k = next(i for i, r in enumerate(rows) if r["event_type"] == "boss_killed")
    rows.insert(k + 1, _row(0, 0, "boss_killed", 777, a=643, grp=GROUP, inst=INST, map_id=MAP, ts_ms=rows[k]["ts_ms"] + 1))
    _renumber(rows); _sync(rows, cnt); rows[-1]["val_a"] = len(rows)
    return "Guid 777 kills a boss inside the declared group and instance but is not a declared participant.", ["undeclared_member"]


def m_missing_entry(rows, cnt, ctx):
    rows[:] = [r for r in rows if r["event_type"] != "dungeon_entered"]
    _renumber(rows); _sync(rows, cnt); rows[-1]["val_a"] = len(rows)
    return "No dungeon_entered rows at all, yet bosses are killed in instance 55.", ["missing_entry_event"]


def m_row_before_begin(rows, cnt, ctx):
    rows[3]["ts_ms"] = T0 - 600_000
    return "One row is timestamped 10 minutes before run_start.", ["rows_before_begin", "outside_declared_window", "clock_backwards"]


def m_row_after_end(rows, cnt, ctx):
    rows[-3]["ts_ms"] = T0 + 9_000_000
    return "One row is timestamped hours after run_end.", ["rows_after_end", "outside_declared_window", "clock_backwards"]


def m_restart_boot(rows, cnt, ctx):
    for r in rows[25:]:
        r["boot_id"] = "boot-2"
    return "boot_id changes at seq 26: the worldserver restarted inside the window.", ["server_restart"]


def m_restart_seq(rows, cnt, ctx):
    k = 25
    extra = [dict(r) for r in rows[:6]]
    for j, r in enumerate(extra):
        r["ts_ms"] = rows[k]["ts_ms"] + 1000 + j
    rows[k:k] = extra
    _renumber(rows); _sync(rows, cnt); rows[-1]["val_a"] = len(rows)
    return "A second run_start appears mid-stream, as after a restart that reused the attempt id.", ["multiple_run_start"]


def m_clock_backwards(rows, cnt, ctx):
    for r in rows[18:]:
        r["ts_ms"] -= 3_600_000
    return "The wall clock steps back one hour at seq 19 (NTP step or DST).", ["clock_backwards", "outside_declared_window", "rows_before_begin", "rows_after_end"]


def m_stale_clock(rows, cnt, ctx):
    for r in rows:
        r["ts_ms"] = r["ts_ms"] - T0 + 86_400_000
    ctx["window_ms"] = None
    return "Every timestamp is in 1970: the worldserver clock was never set.", ["stale_clock"]


def m_future_clock(rows, cnt, ctx):
    ctx["export_ms"] = T0 + 600_000
    return "The export claims to be made 10 minutes into a 30 minute run: later rows are from the future.", ["clock_in_future"]


def m_pruned_head(rows, cnt, ctx):
    del rows[:4]
    cnt[(0, "_emitted")] = cnt[(0, "_flushed_rows")] = len(rows) + 4
    return "The first four rows were pruned: the stream starts at seq 5 and run_start is gone.", ["head_pruned", "no_run_start", "row_count_mismatch"]


def m_missing_rows(rows, cnt, ctx):
    del rows[10:13]
    return "Three rows are missing from the middle.", ["missing_rows", "row_count_mismatch", "participant_entry_missing"]


def m_duplicate_rows(rows, cnt, ctx):
    rows.insert(11, dict(rows[10]))
    return "Row seq 11 appears twice, byte for byte.", ["duplicate_row", "row_count_mismatch"]


def m_conflicting(rows, cnt, ctx):
    dup = dict(rows[10]); dup["val_a"] = 4242
    rows.insert(11, dup)
    return "Two different rows share seq 11.", ["conflicting_rows_same_seq", "row_count_mismatch"]


def m_assisted_declared(rows, cnt, ctx):
    ctx["human_intervention"] = True
    return "The operator declares that a human helped.", ["assisted_run"]


def m_assisted_row(rows, cnt, ctx):
    k = next(i for i, r in enumerate(rows) if r["event_type"] == "tank_pull")
    rows[k]["is_human"] = 1
    return "The tank_pull row marks its actor as a human player, although nobody declared help.", ["assisted_run"]


def m_assisted_gm(rows, cnt, ctx):
    rows.insert(15, _row(0, 0, "gm_command", 0, detail="tele", ts_ms=rows[14]["ts_ms"] + 1))
    _renumber(rows); _sync(rows, cnt); rows[-1]["val_a"] = len(rows)
    return "A gm_command row (reserved event, requested from native) is inside the window.", ["assisted_run"]


def m_assistance_undeclared(rows, cnt, ctx):
    ctx["gm_intervention"] = None
    return "The operator never declared GM help either way: unattended cannot be claimed.", ["assistance_undeclared"]


def m_dropped_ring(rows, cnt, ctx):
    cnt[(0, "_dropped_ring")] = 37
    rows[-1]["val_b"] = 37
    return "The producer ring buffer overflowed and dropped 37 events.", ["telemetry_dropped"]


def m_dropped_rowcap(rows, cnt, ctx):
    cnt[(0, "_dropped_rowcap")] = 5
    rows[-1]["val_b"] = 5
    return "The 50k row cap was hit and 5 events were dropped.", ["telemetry_dropped"]


def m_drop_counters_missing(rows, cnt, ctx):
    for k in ("_dropped_ring", "_dropped_rowcap"):
        cnt.pop((0, k))
    rows[-1].pop("val_b", None)
    rows[-1]["val_b"] = None
    return "Drop counters are absent and run_end carries no drop count: loss is unknown, not zero.", ["drop_count_unknown", "bad_value"]


def m_drop_disagree(rows, cnt, ctx):
    cnt[(0, "_dropped_ring")] = 2
    return "Counters say 2 dropped, run_end says 0.", ["drop_counts_disagree", "telemetry_dropped"]


def m_row_cap(rows, cnt, ctx):
    ctx["max_rows"] = len(rows)
    return "The row count equals the configured cap: the stream may have been cut by it.", ["row_cap_reached"]


def m_no_run_end(rows, cnt, ctx):
    rows.pop()
    for k in ("_emitted", "_flushed_rows"):
        cnt.pop((0, k))
    return "No run_end and no integrity counters: the server stopped before the attempt ended.", ["no_run_end", "emitted_counter_missing"]


def m_foreign_attempt(rows, cnt, ctx):
    rows[8]["attempt_id"] = 2
    return "One row carries attempt id 2.", ["foreign_attempt_rows"]


def m_boss_only(rows, cnt, ctx):
    rows[:] = [r for r in rows if r["event_type"] not in ("loot_received", "dungeon_exited")]
    _renumber(rows); _sync(rows, cnt); rows[-1]["val_a"] = len(rows)
    return "Every boss dies but there is no reward row and nobody leaves the dungeon: a boss kill alone is not a completed run.", []


def m_wipe_unrecovered(rows, cnt, ctx):
    k = next(i for i, r in enumerate(rows) if r["event_type"] == "boss_engaged")
    rows.insert(k + 1, _row(0, 0, "party_wipe", 101, a=5, detail="evidence_wipe", ts_ms=rows[k]["ts_ms"] + 1))
    _renumber(rows); _sync(rows, cnt); rows[-1]["val_a"] = len(rows)
    for r in rows:   # nobody re-enters or resumes after the wipe
        if r["seq"] > rows[k + 1]["seq"] and r["event_type"] in ("dungeon_entered", "activity_selected"):
            r["event_type"] = "scenario_mark"
    return "A wipe happens early and the party never re-enters or resumes an activity.", []


def m_no_reward_channel(rows, cnt, ctx):
    rows[:] = [r for r in rows if r["event_type"] != "loot_received"]
    _renumber(rows); _sync(rows, cnt); rows[-1]["val_a"] = len(rows)
    return "No loot_received rows (today's native build cannot emit them): reward is unknown, not false.", []


def m_expected_build(rows, cnt, ctx):
    ctx["expected_build_revision"] = "core-ccccccc+mod-ddddddd"
    return "Rows say one build, the identity block declares another.", ["revision_mismatch"]


MUTATIONS: dict[str, Mut] = {k[2:]: v for k, v in sorted(globals().items()) if k.startswith("m_")}


def build(name: str) -> tuple[list[dict[str, Any]], dict[tuple[int, str], int], dict[str, Any], str, list[str]]:
    rows, cnt = base()
    ctx = ctx_default()
    desc, expect = MUTATIONS[name](rows, cnt, ctx)
    return copy.deepcopy(rows), dict(cnt), ctx, desc, expect


def render(name: str) -> str:
    rows, cnt, ctx, desc, expect = build(name)
    lines = [f"# fixture: {name}", f"# description: {desc}", f"# expect: {','.join(expect)}",
             f"# context: {json.dumps(ctx, sort_keys=True)}", "\t".join(COLS)]
    for r in rows:
        lines.append("\t".join("" if r.get(c) is None else str(r[c]) for c in COLS))
    lines.append("#counters")
    lines += [f"{g}\t{k}\t{v}" for (g, k), v in sorted(cnt.items())]
    return "\n".join(lines) + "\n"


def parse(text: str) -> dict[str, Any]:
    """Inverse of ``render``. Empty cells are None (an absent optional column), never zero."""
    meta: dict[str, str] = {}
    rows: list[dict[str, Any]] = []
    counters: list[dict[str, Any]] = []
    section = "header"
    cols: list[str] = []
    for line in text.splitlines():
        if line.startswith("#counters"):
            section = "counters"
        elif line.startswith("# ") and ": " in line:
            k, v = line[2:].split(": ", 1)
            meta[k] = v
        elif section == "header" and line and not line.startswith("#") and not cols:
            cols = line.split("\t")
            section = "rows"
        elif section == "rows" and line:
            vals = line.split("\t")
            r: dict[str, Any] = {}
            for c, v in zip(cols, vals):
                r[c] = None if v == "" else int(v) if c in INT_COLS else float(v) if c in FLOAT_COLS else v
            r["detail"] = r.get("detail") or ""
            rows.append(r)
        elif section == "counters" and line:
            g, k, v = line.split("\t")
            counters.append({"guid": int(g), "counter_key": k, "value": int(v)})
    return {"name": meta.get("fixture"), "description": meta.get("description"), "expect": [c for c in meta.get("expect", "").split(",") if c],
            "context": json.loads(meta["context"]), "rows": rows, "counters": counters}


def main(argv: list[str]) -> int:
    out = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "crucible_integrity"
    out.mkdir(parents=True, exist_ok=True)
    for name in MUTATIONS:
        (out / f"{name}.tsv").write_text(render(name), encoding="utf-8")
    print(f"wrote {len(MUTATIONS)} fixtures to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
