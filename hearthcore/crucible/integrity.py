"""Evidence-integrity checks over contract-shaped telemetry rows (Lane C).

``check_run`` answers one question: may this stream be used as evidence for ONE declared attempt, and in which
evidence class? It returns typed ``contract.Problem`` items. Severities:

  invalid       the stream cannot be evidence (mixed attempts, wrong scope, rebinding, restart, backwards clock, rows lost)
  inconclusive  the stream cannot be judged either way (no run_end, drop counters unknown)
  excluded      valid data, but not allowed in the "unattended" class (a human or a GM acted)
  warning       a caveat that does not change the class

Principles: no producer is trusted; a missing fact stays ``None`` and is never turned into zero; a boss kill alone never
certifies a completed run (``outcome_facts``). Pure functions, stdlib only.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from .contract import (INTEGRITY_COUNTERS, LEGACY_COUNTER_NAMES, MAX_ROWS_DEFAULT, PULL_KINDS, REWARD_COUNTER, Problem,
                       validate_capture)
from .telemetry import decode_mask

DUNGEON_SCOPED = frozenset({"dungeon_entered", "dungeon_exited", "boss_engaged", "boss_killed", "tank_pull", "party_wipe"})
RUN_LEVEL = frozenset({"run_start", "run_end", "scenario_mark"})
MIN_PLAUSIBLE_TS_MS = 946_684_800_000  # 2000-01-01: an uninitialised or stale clock reads far below this
FINAL_BOSS_ENTRY_DEFAULT = 639  # VanCleef; the Deadmines spec owns the real value, pass it in ``RunContext``


def _i(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


@dataclass
class RunContext:
    """What the operator DECLARED before the run. Rows are checked against it, never the other way round."""
    scenario_id: str
    attempt_id: int
    participants: frozenset[int]
    group_id: int | None = None
    instance_id: int | None = None
    map_id: int | None = None
    provenance: str = "live"                 # live | synthetic
    window_ms: tuple[int, int] | None = None  # declared begin/end wall clock, ms since epoch UTC
    skew_ms: int = 120_000
    max_backward_ms: int = 2_000
    export_ms: int | None = None             # wall clock when the rows were exported, if known
    max_rows: int = MAX_ROWS_DEFAULT
    final_boss_entry: int = FINAL_BOSS_ENTRY_DEFAULT
    route_entries: frozenset[int] = frozenset()
    gm_intervention: bool | None = None      # declared; None = nobody declared
    human_intervention: bool | None = None
    expected_build_revision: str | None = None   # operator's declared build; must contain run_start's rev= token
    expected_realm: int | None = None            # operator's declared RealmID; must equal run_start's realm=


@dataclass
class Fact:
    """One piece of evidence. ``value`` is True, False, or None = no evidence either way (never a pass)."""
    value: bool | None
    seqs: list[int] = field(default_factory=list)
    note: str = ""
    n: int | None = None   # how many rows or items back the fact, when it is a count

    def as_dict(self) -> dict[str, Any]:
        return {"value": self.value, "seqs": self.seqs, "note": self.note, "n": self.n}


@dataclass
class IntegrityReport:
    problems: list[Problem] = field(default_factory=list)
    assisted: bool | None = None
    provenance: str = "live"
    facts: dict[str, Fact] = field(default_factory=dict)
    legacy: bool = False   # producer before #283: no realm/boot, zero counters not written. Valid, but unproven.
    identity: dict[str, Any] = field(default_factory=dict)

    def codes(self, severity: str | None = None) -> set[str]:
        return {p.code for p in self.problems if severity is None or p.severity == severity}

    @property
    def valid(self) -> bool:
        return not any(p.severity == "invalid" for p in self.problems)

    @property
    def conclusive(self) -> bool:
        return self.valid and not any(p.severity == "inconclusive" for p in self.problems)

    @property
    def unattended(self) -> bool:
        return self.assisted is False

    @property
    def certifies_completed_run(self) -> bool:
        """True only for live, valid, conclusive, unassisted evidence in which boss kill, reward and exit are each shown."""
        done = self.facts.get("completed_run")
        return bool(self.counts_as_unattended_evidence and done is not None and done.value is True)

    @property
    def counts_as_unattended_evidence(self) -> bool:
        """The only class that may support an 'autonomous' claim: live, valid, conclusive and not assisted."""
        return self.provenance == "live" and self.conclusive and self.assisted is False and not self.legacy

    @property
    def attempt_state(self) -> str:
        """invalid | inconclusive | completed | failed | unproven. 'failed' needs a HARD negative (no final boss, a wipe the
        party never recovered from, nobody exited); a missing reward alone only makes a completion 'unproven'."""
        if not self.valid:
            return "invalid"
        if not self.conclusive:
            return "inconclusive"
        done = self.facts.get("completed_run")
        if done is not None and done.value is True:
            return "completed"
        f = self.facts
        hard = (f.get("boss_kill") is not None and f["boss_kill"].value is False) or \
               (f.get("route_bosses") is not None and f["route_bosses"].value is False) or \
               (f.get("exit") is not None and f["exit"].value is False) or \
               (f.get("recovery") is not None and f["recovery"].value is False)
        return "failed" if hard else "unproven"

    def as_dict(self) -> dict[str, Any]:
        return {"attempt_state": self.attempt_state, "legacy": self.legacy, "valid": self.valid, "conclusive": self.conclusive, "assisted": self.assisted, "provenance": self.provenance,
                "counts_as_unattended_evidence": self.counts_as_unattended_evidence,
                "certifies_completed_run": self.certifies_completed_run,
                "problems": [p.as_dict() for p in self.problems], "facts": {k: v.as_dict() for k, v in self.facts.items()}}


def _counters(counters: Iterable[Mapping[str, Any]] | Mapping[Any, int]) -> dict[tuple[int, str], int]:
    if isinstance(counters, Mapping):
        return {(int(k[0]), str(k[1])): int(v) for k, v in counters.items()}
    return {(_i(c.get("guid")), str(c.get("counter_key"))): _i(c.get("value")) for c in counters}


_SIG = re.compile(r"\A[0-9a-f]{16}\Z")


def parse_identity(detail: Any) -> dict[str, str] | None:
    """``schema1|rev=..|core=..|realm=..|boot=..`` -> dict. None when the detail is not a build-identity string (older
    producers wrote ``schema1`` on run_start and ``end`` on run_end)."""
    if not isinstance(detail, str) or not detail.startswith("schema"):
        return None
    parts = detail.split("|")
    out = {"schema": parts[0]}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        out[k] = v
    return out


def identity_of(rows: Sequence[Mapping[str, Any]], etype: str) -> dict[str, str] | None:
    r = next((x for x in rows if x.get("event_type") == etype), None)
    return parse_identity(r.get("detail")) if r else None


def _format_checks(rows: list[dict[str, Any]], cnt: dict[tuple[int, str], int], rep: "IntegrityReport") -> None:
    """Current producer (#283) vs legacy. A current run must carry every integrity counter, written even when 0."""
    st, en = identity_of(rows, "run_start"), identity_of(rows, "run_end")
    current = bool(st and st.get("realm") is not None and st.get("boot") is not None)
    rep.legacy = not current
    rep.identity = {"run_start": st, "run_end": en}
    if current:
        missing = [k for k in INTEGRITY_COUNTERS if (0, k) not in cnt and not (k in LEGACY_COUNTER_NAMES and (0, LEGACY_COUNTER_NAMES[k]) in cnt)]
        if missing and any(r.get("event_type") == "run_end" for r in rows):
            rep.problems.append(Problem("integrity_counter_missing", "invalid",
                                        f"a build that writes realm=/boot= must write every integrity counter at run_end, also when 0; missing {missing}"))
        if any(r.get("event_type") == "run_end" for r in rows) and not (en and en.get("boot") is not None):
            rep.problems.append(Problem("end_identity_missing", "invalid", "run_start carries a build identity but run_end does not: a restart cannot be excluded"))
    else:
        rep.problems.append(Problem("legacy_format_unproven", "warning",
                                    "producer before #283 (no realm=/boot= in run_start, zero counters not written): the capture can be judged for "
                                    "failure but never counts as unattended or certifying evidence"))


def _stream_checks(rows: list[dict[str, Any]], cnt: dict[tuple[int, str], int], ctx: RunContext, out: list[Problem]) -> None:
    """Completeness of the stream itself: pruned, missing, duplicated rows, drops, truncation, boundaries."""
    add = out.append
    by_seq: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_seq[_i(r.get("seq"))].append(r)
    for s, group in sorted(by_seq.items()):
        if len(group) > 1:
            same = all({k: v for k, v in g.items()} == {k: v for k, v in group[0].items()} for g in group)
            add(Problem("duplicate_row" if same else "conflicting_rows_same_seq", "invalid",
                        f"seq {s} appears {len(group)} times" + ("" if same else " with different content"), s))
    seqs = sorted(by_seq)
    if seqs:
        if seqs[0] > 1:
            add(Problem("head_pruned", "invalid", f"stream starts at seq {seqs[0]}: the first {seqs[0] - 1} row(s) are missing or were pruned", seqs[0]))
        missing = sorted(set(range(seqs[0], seqs[-1] + 1)) - set(seqs))
        if missing:
            add(Problem("missing_rows", "invalid", f"{len(missing)} row(s) missing inside the stream, first at seq {missing[0]}", missing[0]))
    starts = [r for r in rows if r.get("event_type") == "run_start"]
    ends = [r for r in rows if r.get("event_type") == "run_end"]
    if len(starts) > 1:
        add(Problem("multiple_run_start", "invalid", f"{len(starts)} run_start rows: more than one run in the stream (restart or reused attempt id)"))
    if not starts:
        add(Problem("no_run_start", "invalid", "no run_start row: the start boundary is unknown"))
    if not ends:
        add(Problem("no_run_end", "inconclusive", "no run_end row: the run was cut short or the server stopped before the attempt ended"))
    ordered = sorted(rows, key=lambda r: _i(r.get("seq")))
    if starts and ordered and ordered[0] is not starts[0]:
        add(Problem("rows_before_run_start", "invalid", "rows precede run_start by sequence"))
    if ends and ordered and ordered[-1] is not ends[-1]:
        add(Problem("rows_after_run_end", "invalid", "rows follow run_end by sequence"))
    # time boundaries
    if starts:
        t0 = _i(starts[0].get("ts_ms"))
        early = [r for r in rows if r is not starts[0] and _i(r.get("ts_ms")) < t0 - ctx.max_backward_ms]
        if early:
            add(Problem("rows_before_begin", "invalid", f"{len(early)} row(s) are timestamped before run_start", _i(early[0].get("seq"))))
    if ends:
        t1 = _i(ends[-1].get("ts_ms"))
        late = [r for r in rows if r is not ends[-1] and _i(r.get("ts_ms")) > t1 + ctx.max_backward_ms]
        if late:
            add(Problem("rows_after_end", "invalid", f"{len(late)} row(s) are timestamped after run_end", _i(late[0].get("seq"))))
    if ctx.window_ms:
        lo, hi = ctx.window_ms[0] - ctx.skew_ms, ctx.window_ms[1] + ctx.skew_ms
        out_of = [r for r in rows if not lo <= _i(r.get("ts_ms")) <= hi]
        if out_of:
            add(Problem("outside_declared_window", "invalid",
                        f"{len(out_of)} row(s) fall outside the declared run window ±{ctx.skew_ms // 1000}s", _i(out_of[0].get("seq"))))
    # clock
    implausible = [r for r in rows if _i(r.get("ts_ms")) < MIN_PLAUSIBLE_TS_MS]
    if implausible:
        add(Problem("stale_clock", "invalid", f"{len(implausible)} row(s) carry a timestamp before the year 2000: unset or stale clock",
                    _i(implausible[0].get("seq"))))
    if ctx.export_ms is not None:
        future = [r for r in rows if _i(r.get("ts_ms")) > ctx.export_ms + ctx.skew_ms]
        if future:
            add(Problem("clock_in_future", "invalid", f"{len(future)} row(s) are newer than the export time", _i(future[0].get("seq"))))
    prev = None
    for r in ordered:
        ts = _i(r.get("ts_ms"))
        if prev is not None and ts < prev - ctx.max_backward_ms:
            add(Problem("clock_backwards", "invalid", f"timestamp goes back {prev - ts} ms at seq {_i(r.get('seq'))}: clock stepped or rows from two runs", _i(r.get("seq"))))
            break
        prev = ts if prev is None else max(prev, ts)
    # producer-side drops and truncation. Unknown is not zero. Three sources must agree: _dropped_total, ring + rowcap, run_end.val_b.
    run_end_b = _i(ends[-1].get("val_b")) if ends and ends[-1].get("val_b") is not None else None
    ring, cap = cnt.get((0, "_dropped_ring")), cnt.get((0, "_dropped_rowcap"))
    sources = {"_dropped_total": cnt.get((0, "_dropped_total")),
               "_dropped_ring + _dropped_rowcap": None if ring is None and cap is None else (ring or 0) + (cap or 0),
               "run_end.val_b": run_end_b}
    known = {k: v for k, v in sources.items() if v is not None}
    if not known:
        add(Problem("drop_count_unknown", "inconclusive", "neither drop counters nor run_end report dropped rows: loss cannot be excluded"))
    else:
        if len(set(known.values())) > 1:
            add(Problem("drop_counts_disagree", "invalid", f"drop counts disagree: {known}"))
        if max(known.values()) > 0:
            add(Problem("telemetry_dropped", "invalid", f"the producer dropped {max(known.values())} row(s) (ring buffer overflow or row cap)"))
    if len(rows) >= ctx.max_rows:
        add(Problem("row_cap_reached", "invalid", f"{len(rows)} rows reach the cap of {ctx.max_rows}: the stream may be truncated"))
    if cnt.get((0, "_counter_overflow"), 0):
        add(Problem("counter_overflow", "invalid", "counter key cap reached: aggregate counters are incomplete"))
    if cnt.get((0, "_accum_dropped"), 0):
        add(Problem("accumulator_dropped", "invalid", "combat accumulator rows were dropped: damage/healing totals are incomplete"))
    # rows HANDED to the async DB queue (the database never acknowledges them); producers before #283 called it _flushed_rows
    emitted = cnt.get((0, "_emitted"))
    flushed = cnt.get((0, "_handed_to_db"), cnt.get((0, "_flushed_rows")))
    if emitted is None:
        add(Problem("emitted_counter_missing", "inconclusive", "_emitted is missing: the run was not closed, so the row count cannot be proven"))
    else:
        if emitted != len(rows):
            add(Problem("row_count_mismatch", "invalid", f"producer emitted {emitted} rows, the capture has {len(rows)}"))
        if flushed is not None and flushed != emitted:
            add(Problem("unflushed_rows", "invalid", f"producer emitted {emitted} rows but handed {flushed} to the database"))
    if (0, "_seq_max") in cnt and seqs and cnt[(0, "_seq_max")] != seqs[-1]:
        add(Problem("seq_max_mismatch", "invalid", f"producer's last seq is {cnt[(0, '_seq_max')]}, the capture ends at {seqs[-1]}: "
                    + ("rows are missing at the end" if cnt[(0, "_seq_max")] > seqs[-1] else "the capture holds rows the producer never handed out"), seqs[-1]))


def _identity_checks(rows: list[dict[str, Any]], ctx: RunContext, out: list[Problem]) -> None:
    add = out.append
    foreign = [r for r in rows if r.get("scenario_id") != ctx.scenario_id or _i(r.get("attempt_id")) != ctx.attempt_id]
    if foreign:
        add(Problem("foreign_attempt_rows", "invalid", f"{len(foreign)} row(s) belong to another scenario or attempt than declared", _i(foreign[0].get("seq"))))
    st, en = identity_of(rows, "run_start"), identity_of(rows, "run_end")
    if st and en:
        for key, code, what in (("boot", "server_restart", "the worldserver restarted inside the attempt (boot= differs between run_start and run_end)"),
                                ("realm", "realm_changed", "run_start and run_end come from different realms"),
                                ("rev", "revision_changed", "run_start and run_end carry different build revisions")):
            if st.get(key) != en.get(key):
                add(Problem(code, "invalid", f"{what}: {st.get(key)!r} vs {en.get(key)!r}"))
    if st and ctx.expected_realm is not None and st.get("realm") is not None and _i(st["realm"]) != ctx.expected_realm:
        add(Problem("realm_mismatch", "invalid", f"run_start says realm {st['realm']}, the operator declared {ctx.expected_realm}"))
    if st and ctx.expected_build_revision:
        rev = st.get("rev")
        if rev in (None, "", "unset"):
            add(Problem("build_revision_unset", "warning", "run_start carries no rev= (AiPlayerbot.Companion.Telemetry.BuildRevision unset): the build is declared, not proven"))
        elif rev not in ctx.expected_build_revision and ctx.expected_build_revision not in rev:
            add(Problem("revision_mismatch", "invalid", f"run_start says rev={rev!r}, the identity block declares {ctx.expected_build_revision!r}"))
    # party signature: sha256 over the sorted member guids (party_formed.detail). A change after the party entered is a rebind.
    if ctx.participants:
        expected = hashlib.sha256(",".join(str(g) for g in sorted(ctx.participants)).encode()).hexdigest()[:16]
        entry = min((_i(r.get("seq")) for r in rows if r.get("event_type") == "dungeon_entered"), default=None)
        late = [r for r in rows if r.get("event_type") == "party_formed" and _SIG.match(str(r.get("detail") or ""))
                and (entry is None or _i(r.get("seq")) >= entry)]
        bad = [r for r in late if r["detail"] != expected]
        if bad:
            add(Problem("party_rebind", "invalid", f"party signature {bad[0]['detail']} at seq {_i(bad[0].get('seq'))} is not the declared party's {expected}: "
                        "the party's composition changed or another party is mixed in", _i(bad[0].get("seq"))))
    # per-participant rebinding to another group or instance
    for g in sorted(ctx.participants):
        mine = [r for r in rows if _i(r.get("guid")) == g]
        groups = {_i(r.get("group_id")) for r in mine if _i(r.get("group_id"))}
        if len(groups) > 1:
            add(Problem("party_rebind", "invalid", f"guid {g} appears in groups {sorted(groups)}: rebound to another party mid-run"))
        insts = {_i(r.get("instance_id")) for r in mine if r.get("event_type") in DUNGEON_SCOPED and _i(r.get("instance_id"))}
        if len(insts) > 1:
            add(Problem("instance_rebind", "invalid", f"guid {g} acted in instances {sorted(insts)}: rebound to another instance mid-run"))
    # wrong instance / party rows mixed in
    if ctx.group_id is not None or ctx.instance_id is not None or ctx.map_id is not None:
        for r in rows:
            et = r.get("event_type")
            if et not in DUNGEON_SCOPED:
                continue
            bad = []
            if ctx.group_id is not None and _i(r.get("group_id")) != ctx.group_id:
                bad.append("group")
            if ctx.instance_id is not None and _i(r.get("instance_id")) != ctx.instance_id:
                bad.append("instance")
            if ctx.map_id is not None and _i(r.get("map_id")) != ctx.map_id:
                bad.append("map")
            if bad:
                add(Problem("wrong_scope_rows", "invalid", f"{et} row at seq {_i(r.get('seq'))} has the wrong {'/'.join(bad)} "
                            "for the declared party: another party's data is mixed into this attempt", _i(r.get("seq"))))
                break
    stray = sorted({_i(r.get("guid")) for r in rows if r.get("event_type") in DUNGEON_SCOPED and _i(r.get("guid"))
                    and _i(r.get("guid")) not in ctx.participants and _i(r.get("group_id")) == (ctx.group_id or -1)})
    if stray:
        add(Problem("undeclared_member", "invalid", f"guids {stray} act in the declared group but are not declared participants"))


def _entry_checks(rows: list[dict[str, Any]], ctx: RunContext, out: list[Problem]) -> None:
    """Dungeon-scoped evidence needs an entry event first."""
    entries = sorted((_i(r.get("seq")), _i(r.get("instance_id")), _i(r.get("guid"))) for r in rows if r.get("event_type") == "dungeon_entered")
    first_entry_seq = {inst: seq for seq, inst, _g in reversed(entries)}
    for r in rows:
        if r.get("event_type") in ("boss_engaged", "boss_killed", "tank_pull", "party_wipe"):
            inst, seq = _i(r.get("instance_id")), _i(r.get("seq"))
            if inst not in first_entry_seq or first_entry_seq[inst] > seq:
                out.append(Problem("missing_entry_event", "invalid",
                                   f"{r.get('event_type')} at seq {seq} in instance {inst} has no earlier dungeon_entered: the party's presence is unproven", seq))
                break
    entered = {g for _s, _i2, g in entries}
    missing = sorted(ctx.participants - entered)
    if missing and entries:
        out.append(Problem("participant_entry_missing", "inconclusive", f"declared participants {missing} have no dungeon_entered row"))


def _assist_checks(rows: list[dict[str, Any]], cnt: dict[tuple[int, str], int], ctx: RunContext, rep: IntegrityReport) -> None:
    detected: list[str] = []
    humans = cnt.get((0, "_humans_online_max"))
    if humans:
        detected.append(f"_humans_online_max = {humans}: a real player was online during a poll")
    if any(r.get("event_type") in ("gm_command", "human_joined") for r in rows):
        detected.append("a gm_command or human_joined row is inside the window (reserved events, no native emitter)")
    declared = bool(ctx.gm_intervention) or bool(ctx.human_intervention)
    if declared or detected:
        rep.assisted = True
        rep.problems.append(Problem("assisted_run", "excluded",
                                    "assisted run, excluded from unattended evidence: " + "; ".join(
                                        (["declared by the operator"] if declared else []) + detected)))
    elif ctx.gm_intervention is None or ctx.human_intervention is None:
        rep.assisted = None
        rep.problems.append(Problem("assistance_undeclared", "inconclusive", "nobody declared whether a human or a GM helped: unattended cannot be claimed"))
    else:
        rep.assisted = False
        if humans is None:
            rep.problems.append(Problem("assistance_unverified", "warning",
                                        "no _humans_online_max counter (producer before #283): 'unattended' rests on the operator's declaration alone"))
    if not detected or not any("gm_command" in d for d in detected):
        rep.problems.append(Problem("gm_commands_unobservable", "warning",
                                    "native telemetry records no GM commands (no event bit): GM help is known only from the operator's declaration"))


def outcome_facts(rows: Sequence[Mapping[str, Any]], ctx: RunContext, *, loot_logged: int | None = None,
                  counters: Mapping[tuple[int, str], int] | None = None) -> dict[str, Fact]:
    """Boss kill, reward, exit, death/wipe and recovery as SEPARATE facts. ``completed_run`` needs all of them.

    A fact is True, False or None. None = no evidence channel for it, which blocks certification exactly like False."""
    rows = sorted((dict(r) for r in rows), key=lambda r: _i(r.get("seq")))
    scope = [r for r in rows if _i(r.get("guid")) in ctx.participants or _i(r.get("guid")) == 0]

    def in_scope(r: Mapping[str, Any]) -> bool:
        if ctx.instance_id is not None and r.get("event_type") in DUNGEON_SCOPED and _i(r.get("instance_id")) != ctx.instance_id:
            return False
        return True
    scope = [r for r in scope if in_scope(r)]
    kills = [r for r in scope if r.get("event_type") == "boss_killed"]
    final = [r for r in kills if _i(r.get("val_a")) == ctx.final_boss_entry]
    facts: dict[str, Fact] = {}
    facts["boss_kill"] = Fact(bool(final), [_i(r["seq"]) for r in final],
                              ("final boss killed by the declared party in the declared instance" if final else
                               f"no final-boss kill row; {len(kills)} other boss kill(s): entries {sorted({_i(r.get('val_a')) for r in kills})}"),
                              n=len(kills))
    if ctx.route_entries:
        killed = {_i(r.get("val_a")) for r in kills}
        facts["route_bosses"] = Fact(ctx.route_entries <= killed, [_i(r["seq"]) for r in kills],
                                     f"missing route bosses: {sorted(ctx.route_entries - killed)}" if not ctx.route_entries <= killed else "")
    # Reward: guid counter loot_items (items a participant received from loot or a won roll while the run was active). It is a
    # per-run total, NOT per boss: it shows that something was received, not which boss dropped it.
    cnt = counters or {}
    items = [cnt[(g, REWARD_COUNTER)] for g in ctx.participants if (g, REWARD_COUNTER) in cnt]
    current = (0, "_seq_max") in cnt     # a #283+ producer: the loot hook was active, so an absent counter is a recorded zero
    if sum(items) > 0:
        facts["reward"] = Fact(True, [], f"{sum(items)} loot item(s) across {len(items)} participant(s) (per-run total, not per boss)", n=sum(items))
    elif loot_logged is not None and loot_logged > 0:
        facts["reward"] = Fact(True, [], "from the log channel (loot grace line), not telemetry", n=loot_logged)
    elif current:
        facts["reward"] = Fact(False, [], "kill without recorded reward: no participant has a loot_items counter" if kills else "no loot_items counter", n=0)
    elif loot_logged is not None:
        facts["reward"] = Fact(False, [], "from the log channel: no loot", n=0)
    else:
        facts["reward"] = Fact(None, [], "no reward evidence: this producer predates loot_items and no log count was given")
    fseq = min((_i(r["seq"]) for r in final), default=None)
    if fseq is None:
        facts["exit"] = Fact(False, [], "no final boss kill, so no post-kill exit can be judged")
    else:
        exited = {}
        for r in scope:
            if r.get("event_type") == "dungeon_exited" and _i(r["seq"]) > fseq:
                exited.setdefault(_i(r.get("guid")), _i(r["seq"]))
        missing = sorted(ctx.participants - set(exited))
        facts["exit"] = Fact(not missing, sorted(exited.values()), f"participants without a dungeon_exited after the kill: {missing}" if missing else "")
    deaths = [r for r in scope if r.get("event_type") == "bot_death"]
    wipes = [r for r in scope if r.get("event_type") == "party_wipe"]
    facts["deaths"] = Fact(len(deaths) == 0, [_i(r["seq"]) for r in deaths], f"{len(deaths)} death row(s)", n=len(deaths))
    facts["wipe"] = Fact(len(wipes) == 0, [_i(r["seq"]) for r in wipes], f"{len(wipes)} wipe row(s)", n=len(wipes))
    if wipes:
        last = max(_i(r["seq"]) for r in wipes)
        back = {_i(r.get("guid")) for r in scope if r.get("event_type") in ("dungeon_entered", "activity_selected") and _i(r["seq"]) > last}
        facts["recovery"] = Fact(ctx.participants <= back, sorted(_i(r["seq"]) for r in scope if _i(r["seq"]) > last and r.get("event_type") == "dungeon_entered")[:5],
                                 "every participant re-entered or resumed an activity after the last wipe" if ctx.participants <= back
                                 else f"no recovery shown for {sorted(ctx.participants - back)} after the wipe at seq {last}")
    else:
        facts["recovery"] = Fact(None, [], "not applicable: no wipe in this run")
    # When the operator declared a route, the route bosses are required too: a run that kills only the final boss is not the
    # declared run. With no declared route (route_entries empty) only the final boss is required.
    needed = ("boss_kill", "reward", "exit") + (("route_bosses",) if "route_bosses" in facts else ())
    vals = [facts[k].value for k in needed]
    unrecovered = bool(wipes) and facts["recovery"].value is not True
    if any(v is False for v in vals) or unrecovered:
        done: bool | None = False
    elif any(v is None for v in vals):
        done = None
    else:
        done = True
    facts["completed_run"] = Fact(done, [], "final boss kill + route bosses (when declared) + reward + exit all evidenced and no unrecovered wipe" if done else
                                  "a boss kill alone never certifies completion; reward, exit and recovery must each be evidenced")
    return facts


def check_run(rows: Iterable[Mapping[str, Any]], counters: Iterable[Mapping[str, Any]] | Mapping[Any, int], ctx: RunContext, *,
              loot_logged: int | None = None) -> IntegrityReport:
    """All stream, identity, entry and assistance checks plus the separate outcome facts."""
    rows = [dict(r) for r in rows]
    rep = IntegrityReport(provenance=ctx.provenance)
    rep.problems.extend(p for p in validate_capture(rows, [], provenance=ctx.provenance) if p.code != "no_rows")
    if not rows:
        rep.problems.append(Problem("no_rows", "inconclusive", "no telemetry rows"))
        rep.assisted = None
        return rep
    cnt = _counters(counters)
    _format_checks(rows, cnt, rep)
    _stream_checks(rows, cnt, ctx, rep.problems)
    _identity_checks(rows, ctx, rep.problems)
    _entry_checks(rows, ctx, rep.problems)
    _assist_checks(rows, cnt, ctx, rep)
    if ctx.provenance == "synthetic":
        rep.problems.append(Problem("synthetic_capture", "warning", "synthetic capture: proves the pipeline, never gameplay"))
    rep.facts = outcome_facts(rows, ctx, loot_logged=loot_logged, counters=cnt)
    return rep


def check_attempt_overlap(runs: Mapping[Any, tuple[int, int]]) -> list[Problem]:
    """``runs``: attempt key -> (start_ms, end_ms). Two attempts whose windows overlap make both unusable."""
    out: list[Problem] = []
    items = sorted(runs.items(), key=lambda kv: kv[1][0])
    for (ka, (sa, ea)), (kb, (sb, eb)) in zip(items, items[1:]):
        if sb < ea:
            out.append(Problem("overlapping_attempts", "invalid", f"attempts {ka!r} and {kb!r} overlap in time: their rows cannot be told apart"))
    # a full pairwise pass: a long attempt can overlap one that is not its neighbour
    for i, (ka, (sa, ea)) in enumerate(items):
        for kb, (sb, eb) in items[i + 2:]:
            if sb < ea:
                out.append(Problem("overlapping_attempts", "invalid", f"attempts {ka!r} and {kb!r} overlap in time"))
    return out


def run_window(rows: Iterable[Mapping[str, Any]]) -> tuple[int, int] | None:
    ts = [_i(r.get("ts_ms")) for r in rows if _i(r.get("ts_ms"))]
    return (min(ts), max(ts)) if ts else None


# ---- metrics: a missing metric stays None ------------------------------------------------------------------------

_COUNT_METRICS = {"deaths": "bot_death", "party_wipes": "party_wipe", "stuck_events": "stuck_detected", "nav_failures": "nav_failure",
                  "pulls": "tank_pull", "bosses_killed": "boss_killed", "healer_not_ready_events": "healer_not_ready"}


def pull_gates(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each tank_pull with the kind (detail) and what the pull gate said. A CHAIN pull never passed through the readiness
    gate: ``val_b = -1`` (producers before #283 wrote 1, a stale value). Neither is a failed gate nor a passed one.
    gate: ready | not_ready | unknown | no_verdict. Only a NORMAL pull with val_b = 0 is 'not_ready'."""
    out = []
    for r in sorted((dict(x) for x in rows if x.get("event_type") == "tank_pull"), key=lambda r: _i(r.get("seq"))):
        kind = r.get("detail") if r.get("detail") in PULL_KINDS else None
        b = _i(r.get("val_b"))
        if kind == "chain":
            gate = "no_verdict"
        else:
            gate = {1: "ready", 0: "not_ready"}.get(b, "unknown")
        out.append({"seq": _i(r.get("seq")), "kind": kind, "gate": gate, "stale_chain_value": kind == "chain" and b == 1})
    return out


def safe_metrics(rows: Iterable[Mapping[str, Any]], counters: Iterable[Mapping[str, Any]] | Mapping[Any, int]) -> dict[str, float | int | None]:
    """Count metrics from events. ``None`` when the build cannot emit that event (capability mask of run_start.val_b) or
    when there is no run_start: zero events from a build that cannot emit them is NOT zero failures.
    Counter metrics are the sum over participants' counters, ``None`` when no such counter exists."""
    rows = [dict(r) for r in rows]
    start = next((r for r in rows if r.get("event_type") == "run_start"), None)
    supported = decode_mask(_i(start.get("val_b"))) if start else None
    out: dict[str, float | int | None] = {}
    for name, et in _COUNT_METRICS.items():
        out[name] = (sum(1 for r in rows if r.get("event_type") == et) if supported is not None and et in supported else None)
    pulls_ok = supported is not None and "tank_pull" in supported
    gates = pull_gates(rows) if pulls_ok else None
    out["pulls_gate_not_ready"] = sum(g["gate"] == "not_ready" for g in gates) if gates is not None else None
    out["chain_pulls"] = sum(g["kind"] == "chain" for g in gates) if gates is not None else None
    cnt = _counters(counters)
    for name, key in (("damage_done", "damage_done"), ("healing_done", "heal_done"), ("damage_taken", "damage_taken"), ("nav_distance_yd", "nav_yards")):
        vals = [v for (g, k), v in cnt.items() if k == key and g != 0]
        out[name] = float(sum(vals)) if vals else None
    return out
