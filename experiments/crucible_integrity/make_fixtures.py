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
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Callable

T0 = 1_780_000_000_000  # 2026-05-28T20:26:40Z, any plausible instant
SCEN, ATT, GROUP, INST, MAP = "deadmines-autonomous", 1, 7, 55, 36
PARTY = [101, 102, 103, 104, 105]
ROUTE = [644, 643, 1763, 646, 647]
FINAL = 639
MASK = (1 << 32) - 1  # every native event type (bits 0-31, door_near and leg_path included)
COLS = ["scenario_id", "attempt_id", "seq", "ts_ms", "event_type", "guid", "group_id", "instance_id", "map_id", "val_a", "val_b", "detail",
        "x", "y", "z"]
INT_COLS = {"attempt_id", "seq", "ts_ms", "guid", "group_id", "instance_id", "map_id", "val_a", "val_b"}
FLOAT_COLS = {"x", "y", "z"}
IDENT = "schema1|rev=800273ee|core=d01b06014c12|realm=1|boot=1780000000"   # run_start AND run_end detail since #283
LEGACY_START, LEGACY_END = "schema1|rev=800273ee|core=d01b06014c12", "end"   # what the first real run (dm-task3-277) wrote
SCOPED = {"dungeon_entered", "dungeon_exited", "boss_engaged", "boss_killed", "tank_pull", "party_wipe"}


def sig(guids) -> str:
    return hashlib.sha256(",".join(str(g) for g in sorted(guids)).encode()).hexdigest()[:16]


def ctx_default() -> dict[str, Any]:
    return {"scenario_id": SCEN, "attempt_id": ATT, "participants": PARTY, "group_id": GROUP, "instance_id": INST,
            "map_id": MAP, "provenance": "synthetic", "window_ms": [T0, T0 + 1_800_000], "route_entries": ROUTE,
            "final_boss_entry": FINAL, "gm_intervention": False, "human_intervention": False,
            "expected_build_revision": "800273ee", "expected_realm": 1}


def _row(seq: int, dt_ms: int, et: str, guid: int = 0, *, a: int = 0, b: int = 0, detail: str = "", grp: int | None = None,
         inst: int | None = None, map_id: int | None = None, **opt: Any) -> dict[str, Any]:
    scoped = et in SCOPED
    r = {"seq": seq, "ts_ms": T0 + dt_ms, "event_type": et, "guid": guid,
         "group_id": (GROUP if guid and (scoped or et.startswith("party_")) else 0) if grp is None else grp,
         "instance_id": (INST if guid and scoped else 0) if inst is None else inst,
         "map_id": (MAP if guid and scoped else 0) if map_id is None else map_id,
         "val_a": a, "val_b": b, "detail": detail, "scenario_id": SCEN, "attempt_id": ATT}
    r.update(opt)
    return r


def integrity_counters(n: int, last_seq: int | None = None) -> dict[tuple[int, str], int]:
    """Every guid-0 counter a #283 producer writes at run_end, also when 0."""
    return {(0, "_emitted"): n, (0, "_deduped"): 0, (0, "_rate_limited"): 0, (0, "_dropped_ring"): 0, (0, "_dropped_rowcap"): 0,
            (0, "_dropped_total"): 0, (0, "_counter_overflow"): 0, (0, "_accum_dropped"): 0, (0, "_handed_to_db"): n,
            (0, "_seq_max"): last_seq or n, (0, "_humans_online_max"): 0}


def base() -> tuple[list[dict[str, Any]], dict[tuple[int, str], int]]:
    rows: list[dict[str, Any]] = []

    def add(dt: int, et: str, guid: int = 0, **kw: Any) -> None:
        rows.append(_row(len(rows) + 1, dt, et, guid, **kw))
    add(0, "run_start", a=1, b=MASK, detail=IDENT)
    for k, g in enumerate(PARTY):
        add(1_000 + k, "party_formed", g, a=5, b=0, detail=sig(PARTY))
    for k, g in enumerate(PARTY):
        add(5_000 + k, "dungeon_entered", g, a=MAP, b=INST)
    add(20_000, "tank_pull", 101, a=1001, b=1, detail="normal", x=-120.0, y=-210.5, z=50.0)
    t = 60_000
    for e in ROUTE + [FINAL]:
        add(t, "boss_engaged", 101, a=e)
        add(t + 30_000, "boss_killed", 101, a=e, x=-100.5 + e % 7, y=-200.25, z=50.0)
        t += 120_000
    for k, g in enumerate(PARTY):
        add(t + 10_000 + k, "dungeon_exited", g, a=MAP, b=INST)
    for k, g in enumerate(PARTY):
        add(t + 20_000 + k, "activity_selected", g, detail="gather")
    add(t + 30_000, "run_end", a=0, b=0, detail=IDENT)
    n = len(rows)
    rows[-1]["val_a"] = n
    cnt = integrity_counters(n)
    cnt[(101, "loot_items")] = 3     # the reward evidence: items received from loot or a won roll while the run was active
    cnt[(103, "loot_items")] = 1
    return rows, cnt


def _renumber(rows: list[dict[str, Any]]) -> None:
    for i, r in enumerate(rows, 1):
        r["seq"] = i


def _sync(rows, cnt):
    """Make the producer counters agree with the rows (a mutation that should only break ONE thing)."""
    _renumber(rows)
    n = len(rows)
    for k in ("_emitted", "_handed_to_db", "_seq_max", "_flushed_rows"):
        if (0, k) in cnt:
            cnt[(0, k)] = n
    if rows and rows[-1]["event_type"] == "run_end":
        rows[-1]["val_a"] = n


def _legacy(rows, cnt):
    """Shape of a producer before #283: no realm/boot, run_end detail 'end', only non-zero integrity counters, old counter name."""
    for r in rows:
        if r["event_type"] == "run_start":
            r["detail"] = LEGACY_START
        elif r["event_type"] == "run_end":
            r["detail"] = LEGACY_END
        elif r["event_type"] == "party_formed":
            pass
        for k in ("x", "y", "z"):
            if r["event_type"] in ("tank_pull", "party_wipe"):
                r.pop(k, None)
        if r["event_type"] == "tank_pull":
            r["detail"] = ""
    for k in [k for k in cnt if k[0] == 0 and k[1] not in ("_emitted", "_handed_to_db")]:
        del cnt[k]
    cnt[(0, "_flushed_rows")] = cnt.pop((0, "_handed_to_db"))
    for k in [k for k in cnt if k[1] == "loot_items"]:
        del cnt[k]


Mut = Callable[[list, dict, dict], tuple[str, list[str]]]


def m_clean(rows, cnt, ctx):
    return "A complete, unassisted run in the #283 shape. Boss kill, reward (loot_items), exit and recovery are all evidenced.", []


def m_legacy_clean(rows, cnt, ctx):
    _legacy(rows, cnt)
    cnt[(101, "loot_items")] = 0
    del cnt[(101, "loot_items")]
    return "The same run from a producer before #283 (old counter name, no realm/boot, no humans or loot counters): valid, but legacy and unproven.", []


def m_overlap_marker(rows, cnt, ctx):
    ctx["_other_attempt"] = [T0 + 600_000, T0 + 2_400_000]
    return "Attempt 1 is also declared to run 10 minutes after attempt 2 started (the other attempt's window overlaps).", ["overlapping_attempts"]


def m_rebind_party(rows, cnt, ctx):
    for r in rows[12:]:
        if r["guid"] == 103:
            r["group_id"] = 99
    return "Bot 103 reports another group id (99) after the first pulls: rebound to a different party mid-run.", ["party_rebind", "wrong_scope_rows"]


def m_rebind_sig(rows, cnt, ctx):
    k = next(i for i, r in enumerate(rows) if r["event_type"] == "tank_pull")
    rows.insert(k, _row(0, 0, "party_formed", 101, a=4, b=1, detail=sig([101, 102, 103, 104, 999]), ts_ms=rows[k]["ts_ms"] - 1))
    _sync(rows, cnt)
    return "party_formed (same group, new composition, val_b = 1) after entry carries another party signature.", ["party_rebind"]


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
    _sync(rows, cnt)
    return "Guid 777 kills a boss inside the declared group and instance but is not a declared participant.", ["undeclared_member"]


def m_missing_entry(rows, cnt, ctx):
    rows[:] = [r for r in rows if r["event_type"] != "dungeon_entered"]
    _sync(rows, cnt)
    return "No dungeon_entered rows at all, yet bosses are killed in instance 55.", ["missing_entry_event"]


def m_row_before_begin(rows, cnt, ctx):
    rows[3]["ts_ms"] = T0 - 600_000
    return "One row is timestamped 10 minutes before run_start.", ["rows_before_begin", "outside_declared_window", "clock_backwards"]


def m_row_after_end(rows, cnt, ctx):
    rows[-3]["ts_ms"] = T0 + 9_000_000
    return "One row is timestamped hours after run_end.", ["rows_after_end", "outside_declared_window", "clock_backwards"]


def m_restart_boot(rows, cnt, ctx):
    rows[-1]["detail"] = IDENT.replace("boot=1780000000", "boot=1780000999")
    return "run_end carries another boot= than run_start: the worldserver restarted inside the attempt.", ["server_restart"]


def m_restart_seq(rows, cnt, ctx):
    k = 25
    extra = [dict(r) for r in rows[:6]]
    for j, r in enumerate(extra):
        r["ts_ms"] = rows[k]["ts_ms"] + 1000 + j
    rows[k:k] = extra
    _sync(rows, cnt)
    return "A second run_start appears mid-stream, as after a restart that reused the attempt id.", ["multiple_run_start"]


def m_run_end_without_identity(rows, cnt, ctx):
    rows[-1]["detail"] = "end"
    return "run_start carries a build identity but run_end says only 'end': a restart cannot be excluded.", ["end_identity_missing"]


def m_realm_changed(rows, cnt, ctx):
    rows[-1]["detail"] = IDENT.replace("realm=1", "realm=2")
    return "run_end names realm 2, run_start realm 1.", ["realm_changed"]


def m_realm_mismatch(rows, cnt, ctx):
    ctx["expected_realm"] = 2
    return "The operator declared realm 2, the capture was made on realm 1.", ["realm_mismatch"]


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
    for k in ("_emitted", "_handed_to_db"):
        cnt[(0, k)] += 0
    return "The first four rows were pruned: the stream starts at seq 5 and run_start is gone.", ["head_pruned", "no_run_start", "row_count_mismatch"]


def m_missing_rows(rows, cnt, ctx):
    del rows[10:13]
    return "Three rows are missing from the middle.", ["missing_rows", "row_count_mismatch", "participant_entry_missing"]


def m_tail_lost(rows, cnt, ctx):
    del rows[-4:]
    return "The producer wrote its counters at run_end but the last 4 rows (run_end included) never reached the table: _seq_max is ahead of the stored maximum.", ["seq_max_mismatch", "row_count_mismatch", "no_run_end"]


def m_seq_max_ahead(rows, cnt, ctx):
    cnt[(0, "_seq_max")] += 5
    return "_seq_max is 5 above the highest stored seq: rows are missing at the end.", ["seq_max_mismatch"]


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


def m_assisted_humans(rows, cnt, ctx):
    cnt[(0, "_humans_online_max")] = 1
    return "_humans_online_max = 1 although nobody declared help: a real player was online during a poll.", ["assisted_run"]


def m_assisted_gm(rows, cnt, ctx):
    rows.insert(15, _row(0, 0, "gm_command", 0, detail="tele", ts_ms=rows[14]["ts_ms"] + 1))
    _sync(rows, cnt)
    return "A gm_command row (reserved, NOT emitted by any native build) is inside the window.", ["assisted_run"]


def m_assistance_undeclared(rows, cnt, ctx):
    ctx["gm_intervention"] = None
    return "The operator never declared GM help either way: unattended cannot be claimed.", ["assistance_undeclared"]


def m_dropped_ring(rows, cnt, ctx):
    cnt[(0, "_dropped_ring")] = 37
    cnt[(0, "_dropped_total")] = 37
    rows[-1]["val_b"] = 37
    return "The producer ring buffer overflowed and dropped 37 events.", ["telemetry_dropped"]


def m_dropped_rowcap(rows, cnt, ctx):
    cnt[(0, "_dropped_rowcap")] = 5
    cnt[(0, "_dropped_total")] = 5
    rows[-1]["val_b"] = 5
    return "The 50k row cap was hit and 5 events were dropped.", ["telemetry_dropped"]


def m_drop_counters_missing(rows, cnt, ctx):
    _legacy(rows, cnt)
    rows[-1]["val_b"] = None
    return "Legacy producer: drop counters absent and run_end carries no drop count: loss is unknown, not zero.", ["drop_count_unknown", "bad_value"]


def m_integrity_counter_missing(rows, cnt, ctx):
    for k in ("_seq_max", "_humans_online_max", "_dropped_total"):
        del cnt[(0, k)]
    return "A #283 producer (realm=/boot= present) that did not write _seq_max, _humans_online_max and _dropped_total: a missing counter is itself a problem.", ["integrity_counter_missing"]


def m_drop_disagree(rows, cnt, ctx):
    cnt[(0, "_dropped_ring")] = 2
    return "_dropped_ring says 2, _dropped_total and run_end say 0.", ["drop_counts_disagree", "telemetry_dropped"]


def m_row_cap(rows, cnt, ctx):
    ctx["max_rows"] = len(rows)
    return "The row count equals the configured cap: the stream may have been cut by it.", ["row_cap_reached"]


def m_no_run_end(rows, cnt, ctx):
    rows.pop()
    for k in [k for k in cnt if k[0] == 0]:
        del cnt[k]
    return "No run_end and no integrity counters: the server stopped before the attempt ended.", ["no_run_end", "emitted_counter_missing", "drop_count_unknown"]


def m_foreign_attempt(rows, cnt, ctx):
    rows[8]["attempt_id"] = 2
    return "One row carries attempt id 2.", ["foreign_attempt_rows"]


def m_boss_only(rows, cnt, ctx):
    rows[:] = [r for r in rows if r["event_type"] != "dungeon_exited"]
    _sync(rows, cnt)
    for k in [k for k in cnt if k[1] == "loot_items"]:
        del cnt[k]
    return "Every boss dies but nobody leaves the dungeon and no loot_items counter exists: a boss kill alone is not a completed run.", []


def m_final_boss_only(rows, cnt, ctx):
    rows[:] = [r for r in rows if not (r["event_type"] in ("boss_engaged", "boss_killed") and r["val_a"] in ROUTE)]
    _sync(rows, cnt)
    return ("Only the final boss dies (the five route bosses were skipped), loot exists, everyone exits: a valid capture, but not the "
            "declared route, so not a completed run."), []


def m_kill_without_reward(rows, cnt, ctx):
    for k in [k for k in cnt if k[1] == "loot_items"]:
        del cnt[k]
    return "All six bosses die and everyone exits, but no participant has a loot_items counter: kill without recorded reward.", []


def m_legacy_no_reward_channel(rows, cnt, ctx):
    _legacy(rows, cnt)
    return "Same, from a producer before #283 (no loot_items counter exists at all): reward is unknown, not false.", []


def m_wipe_unrecovered(rows, cnt, ctx):
    k = next(i for i, r in enumerate(rows) if r["event_type"] == "boss_engaged")
    rows.insert(k + 1, _row(0, 0, "party_wipe", 101, a=5, detail="evidence_wipe", ts_ms=rows[k]["ts_ms"] + 1, x=-130.0, y=-215.0, z=49.0))
    _sync(rows, cnt)
    for r in rows:   # nobody re-enters or resumes after the wipe
        if r["seq"] > rows[k + 1]["seq"] and r["event_type"] in ("dungeon_entered", "activity_selected"):
            r["event_type"] = "scenario_mark"
    return "A wipe happens early and the party never re-enters or resumes an activity.", []


def m_chain_pull(rows, cnt, ctx):
    k = next(i for i, r in enumerate(rows) if r["event_type"] == "tank_pull")
    rows.insert(k + 1, _row(0, 0, "tank_pull", 101, a=1002, b=-1, detail="chain", ts_ms=rows[k]["ts_ms"] + 5000, x=-121.0, y=-211.0, z=50.0))
    _sync(rows, cnt)
    return "One chain pull (val_b = -1, detail chain): the normal gate gave no verdict. It is not a failed readiness gate.", []


def m_partial_position(rows, cnt, ctx):
    k = next(i for i, r in enumerate(rows) if r["event_type"] == "boss_killed")
    rows[k]["y"] = None
    return "A boss_killed row has x and z but no y: a half position cannot be placed.", ["partial_position"]


def m_expected_build(rows, cnt, ctx):
    ctx["expected_build_revision"] = "deadbeef"
    return "run_start says rev=800273ee, the identity block declares another build.", ["revision_mismatch"]


def m_dm_task3_shape(rows, cnt, ctx):
    """The Acer's first real run (dm-task3-277, issue #277), reduced: legacy counters, no realm/boot, 1 of 6 bosses, 3 wipes,
    abort wipe_limit_exceeded. SYNTHETIC: the real rows were not available to this lane."""
    party = [1670, 1671, 1672, 1673, 1674]
    ctx.update(participants=party, group_id=1, instance_id=1, map_id=36, expected_build_revision="800273ee", expected_realm=None)
    out: list[dict[str, Any]] = []

    def add(dt, et, guid=0, **kw):
        out.append(_row(len(out) + 1, dt, et, guid, grp=kw.pop("grp", 1 if guid and (et in SCOPED or et.startswith("party_")) else 0),
                        inst=kw.pop("inst", 1 if guid and et in SCOPED else 0), **kw))
    add(0, "run_start", a=1, b=MASK, detail=LEGACY_START)
    for k, g in enumerate(party):
        add(1_000 + k, "party_formed", g, a=5, b=0, detail=sig(party))
    for k, g in enumerate(party):
        add(5_000 + k, "dungeon_entered", g, a=36, b=1)
    for i in range(3):
        add(20_000 + i * 35_000, "tank_pull", 1670, a=1001 + i, b=1)                     # legacy: no detail, no position
    add(100_000, "boss_engaged", 1670, a=644)
    add(145_000, "boss_killed", 1670, a=644, x=-187.0, y=-446.0, z=55.0)
    add(160_000, "boss_engaged", 1670, a=643)                                             # engaged, never killed
    for w in range(3):                                                                    # three wipes, then the abort
        base_t = 400_000 + w * 500_000
        for g in party:
            add(base_t, "bot_death", g)
        add(base_t + 2_000, "party_wipe", 1670, a=5, detail="evidence_wipe")
        if w < 2:
            for g in party:
                add(base_t + 60_000, "dungeon_exited", g, a=36, b=1)    # graveyard run
            for g in party:
                add(base_t + 120_000, "dungeon_entered", g, a=36, b=1)  # and back in
    for g in party:
        add(1_500_000, "dungeon_exited", g, a=36, b=1)
    add(1_510_000, "run_end", a=0, b=0, detail=LEGACY_END)
    out[-1]["val_a"] = len(out)
    rows[:] = out
    cnt.clear()
    cnt.update({(0, "_emitted"): len(out), (0, "_flushed_rows"): len(out)})   # old name, zero counters not written
    ctx["window_ms"] = [T0, T0 + 1_800_000]
    return ("SYNTHETIC reduction of dm-task3-277: legacy format, 1 of 6 bosses, 3 wipes, 17 party deaths, aborted. "
            "The attempt FAILED; it is not invalid and not completed."), []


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
