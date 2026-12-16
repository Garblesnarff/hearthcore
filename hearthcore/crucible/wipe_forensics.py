"""wipe-forensics: the N seconds before each party wipe (and each near-wipe) of a lab run, from a FILE dump and, optionally,
the ``Playerbots.log`` of the same run. Read-only: no database, no network, nothing is written.

Pure functions (``analyse_event``, ``classify``, ``parse_forensics_log``, ``determine_tank`` ...) take rows and log lines and return
dicts. File reading lives in ``analyse_dump`` and ``run_cli``. The dump loader, the participant filter and the near-wipe rule are the
ones of ``runsummary`` (not copied).

Where every output field comes from (the same table is in docs/crucible/DUMP_ROUTE.md and in the PR):
  DUMP  combat_engaged (guid, ts; a = group size)   CompanionTelemetryLogic.h DiffSnapshots :531, poll CompanionTelemetry.cpp :252
        combat_ended, boss_engaged (a = boss entry), tank_pull (guid = the TANK, a = target entry, b = readiness, detail normal|chain,
        x,y,z = tank), bot_death (guid = victim, x,y,z), party_wipe (x,y,z = last to die), nav_failure (guid = tank), stuck_detected
  LOG   branch=coop_engage / coop_hold_far (dist, healerDist, los, reason)   CompanionLeadStrategy.cpp :2688 / :2691
        braked stale pull path on combat entry (attackers=N)                 CompanionBotMgr.cpp :2095
        combat stuck unstuck ... attackers=N maxAttLevel=                    CompanionBotMgr.cpp :2463-2464
        lease paused-tick ... attackers=N                                    CompanionLease.cpp :774
        trip combat avoid start / skip ... attackers=N                       CompanionTrip.cpp :577 / :590
        healer hold: hold lost dist los casting tankHp mana (absolute mana)  native-patches/healer-combat-hold.patch :71 (NOT on master)
        lead decision (target name, targetDist, lead, combat, form, branch)  CompanionLeadStrategy.cpp :2931-2933
        wipe in instance N (last death: name)                                 CompanionLeadStrategy.cpp :1375
  NOWHERE  pet combat entry, attackers count in the dump, member names in the dump, a target entry or a pull distance on a tank_pull
           row, a link between one tank_pull row and one log line.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import runsummary as RS
from .dumpfile import read_dump
from .telemetry import decode_mask

DEFAULT_WINDOW_S = 90.0
MAX_PARTY_ACTORS = 5          # more distinct actor guids than this and no --participants: exit 2
CHAINED_FIGHT_S = 60.0         # a member's overlapping episode older than this before the tank's entry is a continuous (chained) fight, not a pre-pull
PRE_TANK_THRESHOLD_S = 5.0     # rule pre_tank_engage: a non-tank entered combat at least this long before the tank
HEALER_FAR_YD = 40.0           # rule healer_far_pull: a coop_engage line with healerDist above this
NEEDS_LOG = "needs --log"
NEEDS_OFFSET = "needs --log-utc-offset-minutes"
HEALER_OOM_ABS_MANA = 100      # rule healer_oom: floor of the threshold (absolute mana). The log has mana=<absolute GetPower> only, no max mana
HEALER_OOM_FRACTION = 0.10     # rule healer_oom: threshold = max(floor, this x the highest mana= seen for that healer in the run (a LOWER bound of its true max))
FORM_LOOKBACK_S = 60.0         # tank_form_at_engage: the last lead decision line this long before the tank's combat entry or less
HEALER_LINE_MAX_AGE_S = 15.0   # healer_mana_at_first_death: the last healer hold line at most this long before the first death (lines are ~5 s apart)
TANK_FIRST_DEATH_MIN_S = 10.0  # rule tank_first_death: the tank died at least this long before the wipe
FORM_NAMES = {0: "FORM_NONE", 1: "FORM_CAT", 5: "FORM_BEAR", 8: "FORM_DIREBEAR"}   # AzerothCore UnitDefines.h ShapeshiftForm
BEAR_FORMS = (5, 8)            # FORM_BEAR = 0x05, FORM_DIREBEAR = 0x08
DRUID_CLASS_ID = 11
LEGACY_LABELS = ("pre_tank_engage", "chained_fight", "healer_far_pull")
NEW_LABELS = ("tank_first_death", "healer_oom", "tank_wrong_form")
LABEL_ORDER = ("pre_tank_engage", "chained_fight", "healer_far_pull", "boss_fight", "tank_first_death", "healer_oom", "tank_wrong_form", "unknown")
HEURISTIC_NOTE = ("The labels are heuristics. Each one is a fixed rule over the rows and log lines of the window (rules below); "
                  "none of them proves a cause. More than one label may apply.")
RULES_TEXT = {
    "pre_tank_engage": f"a non-tank participant's combat episode began >= {PRE_TANK_THRESHOLD_S:g} s and <= {CHAINED_FIGHT_S:g} s before the tank's entry",
    "chained_fight": f"a non-tank participant's overlapping combat episode began MORE than {CHAINED_FIGHT_S:g} s before the tank's entry (a continuous fight, not a pre-pull; replaces pre_tank_engage for that member)",
    "healer_far_pull": f"a `branch=coop_engage` log line in the window has healerDist > {HEALER_FAR_YD:g} yd (needs --log and --log-utc-offset-minutes)",
    "boss_fight": "a boss_engaged row, or a tank_pull whose target entry is a known route boss, is in the window, and no rule above fired",
    "tank_first_death": f"HEURISTIC: the first bot_death of a participant in the window is the tank's and it is >= {TANK_FIRST_DEATH_MIN_S:g} s before the party_wipe (wipes only; a near-wipe has no wipe time). Added to the labels above; it does not hide boss_fight",
    "healer_oom": (f"HEURISTIC: the lowest `mana=` of ONE healer's `healer hold` log lines in the window is below max({HEALER_OOM_ABS_MANA}, {HEALER_OOM_FRACTION:g} x the highest mana= seen in that healer's hold lines during the run). "
                   "The max seen is only a lower bound of the true max mana (the log has absolute mana= and no max), so the threshold can be too low. "
                   f"The healer is --healer-name, else the single bot that writes hold lines in the window (several: not evaluable). --healer-oom-mana N replaces the threshold by an absolute N. Needs --log and a build with the healer-hold patch"),
    "tank_wrong_form": "HEURISTIC: the tank is a druid (class from dump.json 'classes', never from the name) and the latest form evidence (`form=` of a `lead decision` line with lead=true, or a `coop_bear_form_shift` line = FORM_BEAR) before its combat entry is not 5 (FORM_BEAR) or 8 (FORM_DIREBEAR). With no class in the data only the form value is reported and the rule is not evaluable",
    "unknown": "no rule above fired, or the data a rule needs is missing (the output says which)",
}
LIMITS = ("combat_engaged comes from a 2 s poll of companion Players (PollSeconds, default 2): entry times have about 2 s resolution; "
          "pets are not polled, so a pet's combat entry is not recorded anywhere. combat_engaged is not a milestone event: the producer's "
          "dedup and rate limit can drop rows. Log lines carry whole seconds and are rate-limited (coop lines once per 5 s per tank, "
          "lead decision once per 15 s per bot).")
EVENT_KINDS = ("combat_engaged", "combat_ended", "boss_engaged", "tank_pull", "healer_ready", "healer_not_ready", "bot_death",
               "nav_failure", "stuck_detected", "party_wipe")

_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)$")
_COOP = re.compile(r"\[Companion\] (\S+) branch=(coop_engage|coop_hold_far) dist=(-?\d+(?:\.\d+)?) healerDist=(-?\d+(?:\.\d+)?) "
                   r"los=([01]) reason=(\w+)")
_BRAKED = re.compile(r"\[Companion\] (\S+) braked stale pull path on combat entry \(attackers=(\d+)\)")
_LEAD = re.compile(r"\[Companion\] (\S+) lead decision: target=(.*?) targetDist=(-?\d+(?:\.\d+)?) lead=(\S+) .*?combat=(\S+) .*?"
                   r"branch=(\S*?)@(\d+)s")
_FORM = re.compile(r" form=(\d+) branch=")
_BEAR_SHIFT = re.compile(r"\[Companion\] (\S+) coop_bear_form_shift\b(.*)")
_HOLD = re.compile(r"\[Companion\] (\S+) healer hold: hold=(\S+) lost=(\S+) dist=(-?\d+(?:\.\d+)?) los=(\S+) casting=(\S+) "
                   r"tankHp=(-?\d+) mana=(\d+)")
_ATT_STUCK = re.compile(r"Companion (\S+): combat stuck unstuck .*?\battackers=(\d+) maxAttLevel=")
_ATT_LEASE = re.compile(r"Companion (\S+): lease paused-tick .*?\battackers=(\d+)")
_ATT_TRIP = re.compile(r"Companion (\S+): trip combat avoid (start|skip)\b.*?\battackers=(\d+)")
_WIPE_LINE = re.compile(r"\[Companion\] wipe in instance (\d+) \(last death: (.*)\)")


class TankError(ValueError):
    """The tank is not given and the data does not state it (or states several). The CLI exits 2."""


class InputError(ValueError):
    """Unusable input (bad option, missing file, dump without rows). The CLI exits 2."""


# ----------------------------------------------------------------------------- log

def parse_forensics_log(lines: Iterable[str]) -> list[dict[str, Any]]:
    """The recognised lines as ``{naive, kind, bot, ...}``; ``naive`` is the log's own clock. Unrecognised lines are ignored.
    kinds: coop_engage, coop_hold_far, braked, lead_decision (with ``form``, None when the line has no ``form=``), wipe_line,
    healer_hold (``mana`` absolute), attackers (``source``: stuck_unstuck, lease_paused_tick, trip_avoid_start, trip_avoid_skip).
    ``braked`` and ``attackers`` lines both carry ``attackers``."""
    out: list[dict[str, Any]] = []
    for line in lines:
        m = _TS.match(line.rstrip("\n"))
        if not m:
            continue
        try:
            naive = dt.datetime.fromisoformat(m[1])
        except ValueError:
            continue
        rest = m[2]
        if (c := _COOP.search(rest)):
            out.append({"naive": naive, "kind": c[2], "bot": c[1], "dist": float(c[3]), "healer_dist": float(c[4]),
                        "los": c[5] == "1", "reason": c[6]})
        elif (b := _BRAKED.search(rest)):
            out.append({"naive": naive, "kind": "braked", "bot": b[1], "attackers": int(b[2])})
        elif (ld := _LEAD.search(rest)):
            out.append({"naive": naive, "kind": "lead_decision", "bot": ld[1], "target": ld[2], "target_dist": float(ld[3]),
                        "lead": ld[4], "combat": ld[5], "branch": ld[6] or "(none)", "branch_age_s": int(ld[7]),
                        "form": int(f[1]) if (f := _FORM.search(rest)) else None})
        elif (bs := _BEAR_SHIFT.search(rest)):
            out.append({"naive": naive, "kind": "bear_form_shift", "bot": bs[1], "form": 5, "detail": bs[2].strip()})
        elif (h := _HOLD.search(rest)):
            out.append({"naive": naive, "kind": "healer_hold", "bot": h[1], "hold": h[2], "lost": h[3], "dist": float(h[4]), "los": h[5],
                        "casting": h[6], "tank_hp": int(h[7]), "mana": int(h[8])})
        elif (a := _ATT_STUCK.search(rest)):
            out.append({"naive": naive, "kind": "attackers", "source": "stuck_unstuck", "bot": a[1], "attackers": int(a[2])})
        elif (a := _ATT_LEASE.search(rest)):
            out.append({"naive": naive, "kind": "attackers", "source": "lease_paused_tick", "bot": a[1], "attackers": int(a[2])})
        elif (a := _ATT_TRIP.search(rest)):
            out.append({"naive": naive, "kind": "attackers", "source": "trip_avoid_" + a[2], "bot": a[1], "attackers": int(a[3])})
        elif (w := _WIPE_LINE.search(rest)):
            out.append({"naive": naive, "kind": "wipe_line", "bot": None, "instance": int(w[1]), "last_death": w[2]})
    return out


def log_to_utc_ms(naive: dt.datetime, utc_offset_minutes: int) -> int:
    """A log line's local time -> epoch ms. The log clock is ``UTC + offset`` (same meaning as summarize-run): utc = local - offset."""
    return int(naive.replace(tzinfo=dt.timezone(dt.timedelta(minutes=utc_offset_minutes))).timestamp() * 1000)


def log_status(log_given: bool, offset: int | None) -> str | None:
    """None when log lines can be placed on the dump clock, else the text to print in the affected fields."""
    if not log_given:
        return NEEDS_LOG
    return NEEDS_OFFSET if offset is None else None


# ----------------------------------------------------------------------------- tank

def determine_tank(rows: Sequence[dict[str, Any]], given: int | None) -> tuple[int, str]:
    """``--tank`` wins. Otherwise only rows that STATE the tank count: ``tank_pull`` (emitted by the tank pull action, guid = tank)
    and ``nav_failure`` (the tank cannot reach a pull target; guid = tank). One distinct guid -> that guid. None or several -> TankError.
    Never guessed from class, name or position."""
    if given is not None:
        return given, "--tank"
    cand = sorted({r["guid"] for r in rows if r["event_type"] in ("tank_pull", "nav_failure") and r["guid"] != 0})
    if len(cand) == 1:
        return cand[0], "tank_pull/nav_failure rows (guid = the tank)"
    if not cand:
        raise TankError("no tank_pull or nav_failure row names the tank: pass --tank GUID")
    raise TankError(f"tank_pull/nav_failure rows name several guids {cand}: pass --tank GUID")


# ----------------------------------------------------------------------------- one window

def build_episodes(rows: Sequence[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    """Per guid, the combat episodes from the combat_engaged / combat_ended edges of the WHOLE dump (rows sorted by ts, seq).
    ``{start_ms, end_ms}``: ``end_ms`` None = still open at the dump end; ``start_ms`` None = a combat_ended with no engaged before it
    (the fight began before the dump). A second combat_engaged while an episode is open is the same episode (a lost edge)."""
    eps: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        if r["event_type"] not in ("combat_engaged", "combat_ended"):
            continue
        lst = eps.setdefault(r["guid"], [])
        open_ep = lst[-1] if lst and lst[-1]["end_ms"] is None else None
        if r["event_type"] == "combat_engaged":
            if open_ep is None:
                lst.append({"start_ms": r["ts_ms"], "end_ms": None})
        elif open_ep is not None:
            open_ep["end_ms"] = r["ts_ms"]
        else:
            lst.append({"start_ms": None, "end_ms": r["ts_ms"]})
    return eps


def select_episodes(episodes: dict[int, list[dict[str, Any]]], tank: int, anchor_ms: int) -> dict[str, Any]:
    """The fight that matters for one wipe: the tank's episode that is open at the anchor, or else the last one that began before it
    (closed episodes before that are ignored). For every other guid, its EARLIEST episode that overlaps the tank episode: open at the
    tank's entry (its true start may be long before the window), or starting later, but not after the anchor. ``start_ms`` None =
    the episode began before the dump: only a lower bound exists. Returns ``{tank, members, reason}``; ``tank`` None with a reason
    when the tank has no usable episode."""
    cand = [e for e in episodes.get(tank, []) if e["start_ms"] is not None and e["start_ms"] <= anchor_ms]
    if not cand:
        unk = [e for e in episodes.get(tank, []) if e["start_ms"] is None]
        why = ("the tank was already in combat when the dump began: its entry time is not recorded" if unk
               else "the tank has no combat_engaged row before the anchor")
        return {"tank": None, "members": {}, "reason": why}
    t_ep = max(cand, key=lambda e: e["start_ms"])
    hi = anchor_ms if t_ep["end_ms"] is None else min(anchor_ms, t_ep["end_ms"])
    members: dict[int, dict[str, Any]] = {}
    for g, lst in episodes.items():
        if g == tank:
            continue
        ov = [e for e in lst if (e["end_ms"] is None or e["end_ms"] >= t_ep["start_ms"]) and (e["start_ms"] is None or e["start_ms"] <= hi)]
        if ov:
            members[g] = min(ov, key=lambda e: (e["start_ms"] is not None, e["start_ms"] or 0))
    return {"tank": t_ep, "members": members, "reason": None}


def pre_tank_engage(sel: dict[str, Any], first_ts_ms: int) -> dict[str, Any]:
    """tank entry minus the earliest non-tank entry, in seconds (positive = someone fought before the tank), over the episodes of
    ``select_episodes``. A member whose episode began before the dump (``start_ms`` None) cannot be measured: it goes to
    ``lower_bounds`` as ``>= tank entry - first row of the dump``. ``seconds`` is None, with a reason, when nothing can be computed."""
    t = sel["tank"]
    if t is None:
        return {"seconds": None, "who": [], "chained_who": [], "lower_bounds": {}, "chained": {}, "reason": sel["reason"]}
    known = {g: e for g, e in sel["members"].items() if e["start_ms"] is not None}
    lower = {g: round((t["start_ms"] - first_ts_ms) / 1000.0, 1) for g, e in sel["members"].items() if e["start_ms"] is None}
    lead = {g: round((t["start_ms"] - e["start_ms"]) / 1000.0, 1) for g, e in known.items()}
    chained = {g: v for g, v in lead.items() if v > CHAINED_FIGHT_S}
    chained.update({g: v for g, v in lower.items() if v > CHAINED_FIGHT_S})
    base = {"who": [], "chained_who": [], "lower_bounds": lower, "chained": chained, "earliest": None, "seconds": None, "reason": None}
    if not known:
        base["reason"] = ("no non-tank participant has a combat episode that overlaps the tank's fight" if not lower else
                          "every overlapping non-tank episode began before the dump")
        return base
    first = min(known, key=lambda g: (known[g]["start_ms"], g))
    order = lambda gs: sorted(gs, key=lambda g: (known[g]["start_ms"], g))  # noqa: E731
    base.update(seconds=lead[first], earliest=first,
                who=order(g for g, v in lead.items() if PRE_TANK_THRESHOLD_S <= v <= CHAINED_FIGHT_S),
                chained_who=order(g for g, v in lead.items() if v > CHAINED_FIGHT_S))
    return base


def _pre_rules(pre: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Status of rules pre_tank_engage (lead 5..60 s) and chained_fight (lead > 60 s). Fired only on a measured lead; a lead that is
    only a lower bound (the fight began before the dump) is never a label."""
    sec = pre["seconds"]
    out = {}
    for key, who, what in (("pre_tank_engage", pre["who"], f"member(s) {pre['who']} entered {PRE_TANK_THRESHOLD_S:g}..{CHAINED_FIGHT_S:g} s before the tank"),
                           ("chained_fight", pre.get("chained_who", []), f"member(s) {pre.get('chained_who')} were in a fight more than {CHAINED_FIGHT_S:g} s before the tank (earliest lead {sec} s)")):
        if who:
            out[key] = {"status": "fired", "reason": what}
        elif pre["lower_bounds"]:
            out[key] = {"status": "not_evaluable", "reason": "; ".join(
                f">= {v:g} s (lower bound) for guid {g}: in combat before the dump began" for g, v in sorted(pre["lower_bounds"].items()))}
        elif sec is None:
            out[key] = {"status": "not_evaluable", "reason": pre["reason"]}
        else:
            out[key] = {"status": "not_fired", "reason": f"pre_tank_engage_seconds={sec:g} (pre_tank_engage {PRE_TANK_THRESHOLD_S:g}..{CHAINED_FIGHT_S:g} s, chained_fight > {CHAINED_FIGHT_S:g} s)"}
    return out


def classify(pre: dict[str, Any], healer: dict[str, Any], boss: dict[str, Any], extra: dict[str, dict[str, str]] | None = None) -> dict[str, Any]:
    """Apply the rules (RULES_TEXT). Inputs: ``pre`` from ``pre_tank_engage``, ``healer`` = {status: fired|not_fired|not_evaluable,
    reason}, ``boss`` = {fired: bool}, ``extra`` = the same status dicts for NEW_LABELS (tank_first_death, healer_oom, tank_wrong_form).
    The new labels are added to the labels of the older rules; they do not hide boss_fight, and ``unknown`` appears only when no rule
    fired at all. Returns ``{labels, rules, unknown_reason}``; labels are in LABEL_ORDER."""
    rules = {**_pre_rules(pre), "healer_far_pull": dict(healer)}
    labels = [k for k in LEGACY_LABELS if rules[k]["status"] == "fired"]
    if not labels and boss["fired"]:
        labels.append("boss_fight")
        rules["boss_fight"] = {"status": "fired", "reason": boss["reason"]}
    else:
        rules["boss_fight"] = {"status": "not_fired" if not boss["fired"] else "suppressed",
                               "reason": boss["reason"] if boss["fired"] else "no boss in the window"}
    for k in NEW_LABELS:
        if extra and k in extra:
            rules[k] = dict(extra[k])
            if rules[k]["status"] == "fired":
                labels.append(k)
    unknown_reason = None
    if not labels:
        labels.append("unknown")
        bad = [f"{k}: {v['reason']}" for k, v in rules.items() if v["status"] == "not_evaluable"]
        unknown_reason = "; ".join(bad) if bad else "no rule fired"
    return {"labels": labels, "rules": rules, "unknown_reason": unknown_reason}


def _rel(ts_ms: int, anchor_ms: int) -> float:
    return round((ts_ms - anchor_ms) / 1000.0, 1)


def analyse_event(rows: Sequence[dict[str, Any]], anchor_ms: int, kind: str, *, tank: int, window_s: float = DEFAULT_WINDOW_S,
                  end_ms: int | None = None, place: list[float] | None = None, log_events: Sequence[dict[str, Any]] | None = None,
                  log_state: str | None = None, boss_by_entry: dict[int, str] | None = None,
                  episodes: dict[int, list[dict[str, Any]]] | None = None, first_ts_ms: int | None = None,
                  clip_ms: int | None = None, tank_class: str | None = None,
                  healer_oom_mana: int | None = None, tank_name: str | None = None, healer_name: str | None = None,
                  healer_max_mana: dict[str, int] | None = None) -> dict[str, Any]:
    """The report of one wipe or near-wipe. ``rows``: participant-filtered dump rows sorted by (ts_ms, seq). ``anchor_ms``: the
    party_wipe time, or for a near-wipe the first death. ``end_ms``: last death of a near-wipe fight (deaths up to it are listed).
    ``episodes``: ``build_episodes`` of the WHOLE dump (combat entry is not limited to the window). ``first_ts_ms``: time of the first
    dump row (lower bound for a fight that began before the dump). ``clip_ms``: the previous wipe's last time: this window starts after
    it, so a second wipe does not list the first one's rows. ``log_events``: parsed log lines with ``utc_ms``; ``log_state``: None
    when usable, else the NEEDS_* text. ``tank_name``: the tank's bot name (``--tank-name``), else taken from the lead decision / branch
    lines of the window when exactly one bot writes them. ``healer_name`` / ``healer_max_mana``: see ``_new_rules``. ``tank_class``: "druid" / "other" from the data, None when the data has no class."""
    boss_by_entry = boss_by_entry or {}
    start_ms = anchor_ms - int(window_s * 1000)
    eff_start = start_ms if clip_ms is None else max(start_ms, clip_ms + 1)
    win = [r for r in rows if eff_start <= r["ts_ms"] <= anchor_ms]
    episodes = build_episodes(rows) if episodes is None else episodes
    first_ts = rows[0]["ts_ms"] if first_ts_ms is None and rows else (first_ts_ms or anchor_ms)
    sel = select_episodes(episodes, tank, anchor_ms)
    pre = pre_tank_engage(sel, first_ts)
    tank_ep = sel["tank"]
    combat_order = []
    if tank_ep is not None:
        for g, e in [(tank, tank_ep), *sel["members"].items()]:
            st = e["start_ms"]
            combat_order.append({"guid": g, "is_tank": g == tank, "t": None if st is None else _rel(st, anchor_ms),
                                 "episode_end_t": None if e["end_ms"] is None else _rel(e["end_ms"], anchor_ms),
                                 "entry_is_lower_bound": st is None,
                                 "delta_to_tank_s": None if st is None else round((st - tank_ep["start_ms"]) / 1000.0, 1)})
        combat_order.sort(key=lambda c: (c["t"] is not None, c["t"] if c["t"] is not None else 0, c["guid"]))
    def prev_ended(g: int, ep: dict[str, Any]) -> Any:
        lst = episodes.get(g, [])
        i = next((k for k, x in enumerate(lst) if x is ep), -1)
        prev = lst[i - 1] if i > 0 else None
        return "none in dump" if prev is None or prev["end_ms"] is None else _rel(prev["end_ms"], anchor_ms)
    ctx = None
    if tank_ep is not None and pre["earliest"] is not None:
        eg = pre["earliest"]
        ctx = {"member": eg, "member_previous_combat_ended_t": prev_ended(eg, sel["members"][eg]),
               "tank_previous_combat_ended_t": prev_ended(tank, tank_ep)}
    chained_notes = [f"member {g} was in a continuous fight since "
                     + ("before the dump began" if g in pre["lower_bounds"] else f"t={_rel(tank_ep['start_ms'] - int(v * 1000), anchor_ms):g}s")
                     + f" ({'>= ' if g in pre['lower_bounds'] else ''}{v:g} s before the tank): may be a chained fight, not a pre-pull"
                     for g, v in sorted(pre["chained"].items())] if tank_ep is not None else []
    pulls = [{"t": _rel(r["ts_ms"], anchor_ms), "guid": r["guid"], "branch": r["detail"], "target_entry": r["val_a"],
              "target_name": boss_by_entry.get(r["val_a"]),
              "gate_readiness": {1: "ready", 0: "not_ready", -1: "unknown"}.get(r["val_b"], str(r["val_b"])),
              "tank_pos": RS._round(RS._pos(r)), "distance_yd": "not in the dump: see engage_decisions", "reason": "not in the dump: see engage_decisions"}
             for r in win if r["event_type"] == "tank_pull"]
    bosses = sorted({r["val_a"] for r in win if r["event_type"] == "boss_engaged"} |
                    {p["target_entry"] for p in pulls if p["target_entry"] in boss_by_entry})
    boss = {"fired": bool(bosses), "entries": bosses,
            "reason": ("boss in the window: " + ", ".join(f"{boss_by_entry.get(b, 'entry ' + str(b))} ({b})" for b in bosses)) if bosses else ""}
    deaths_hi = anchor_ms if end_ms is None else max(anchor_ms, end_ms)
    deaths = [{"guid": r["guid"], "t": _rel(r["ts_ms"], anchor_ms), "pos": RS._round(RS._pos(r))}
              for r in rows if r["event_type"] == "bot_death" and eff_start <= r["ts_ms"] <= deaths_hi]
    first_death = None if not deaths else {**deaths[0], "seconds_before_anchor": -deaths[0]["t"]}
    # log-only fields
    lw = [e for e in (log_events or []) if eff_start <= e["utc_ms"] <= anchor_ms] if log_state is None else []
    coop = [e for e in lw if e["kind"] in ("coop_engage", "coop_hold_far")]
    engage = [{"t": _rel(e["utc_ms"], anchor_ms), "bot": e["bot"], "dist": e["dist"], "healer_dist": e["healer_dist"], "los": e["los"],
               "reason": e["reason"]} for e in coop if e["kind"] == "coop_engage"]
    hold_lines = [e for e in coop if e["kind"] == "coop_hold_far"]
    by_reason: dict[str, dict[str, Any]] = {}
    for e in hold_lines:
        d = by_reason.setdefault(e["reason"], {"lines": 0, "max_healer_dist": None})
        d["lines"] += 1
        d["max_healer_dist"] = e["healer_dist"] if d["max_healer_dist"] is None else max(d["max_healer_dist"], e["healer_dist"])
    holds = ({"status": log_state, "by_reason": None, "lines": None} if log_state else
             {"status": "ok", "lines": len(hold_lines), "by_reason": dict(sorted(by_reason.items())),
              "list": [{"t": _rel(e["utc_ms"], anchor_ms), "reason": e["reason"], "healer_dist": e["healer_dist"], "dist": e["dist"]}
                       for e in hold_lines]})
    # attackers= is a count on ONE bot (bot->getAttackers().size()): only the tank's lines are used, never a max across bots
    tank_names = sorted({e["bot"] for e in lw if e["kind"] in ("lead_decision", "coop_engage", "coop_hold_far")})
    tname = tank_name if tank_name else (tank_names[0] if len(tank_names) == 1 else None)
    att_lines = [e for e in lw if e.get("attackers") is not None and e["bot"] == tname]
    top = max(att_lines, key=lambda e: (e["attackers"], -e["utc_ms"]), default=None)
    att_kinds = sorted({e.get("source", "braked") for e in att_lines})
    if log_state:
        max_att = {"value": None, "status": log_state}
    elif tname is None:
        max_att = {"value": None, "status": "needs --tank-name" + (f" (several bots write lead lines in the window: {', '.join(tank_names)})" if tank_names
                                                                   else " (no lead decision or branch= line in the window names the tank)")}
    else:
        max_att = {"value": top["attackers"] if top else None,
                   "status": "ok" if top else f"none seen: no log line with attackers= of bot {tname} in the window"}
    att_info = {"max_attackers_on_tank_bot": None if log_state else tname,
                "max_attackers_line_types": [] if log_state else att_kinds, "max_attackers_lines": None if log_state else len(att_lines),
                "max_attackers_at": None if top is None else {"t": _rel(top["utc_ms"], anchor_ms), "bot": top["bot"], "line": top.get("source", "braked")}}
    leads = [{"t": _rel(e["utc_ms"], anchor_ms), "bot": e["bot"], "target": e["target"], "target_dist": e["target_dist"],
              "combat": e["combat"], "branch": e["branch"]} for e in lw if e["kind"] == "lead_decision" and e["lead"] == "true"]
    far = [x for x in engage if x["healer_dist"] > HEALER_FAR_YD]
    if log_state:
        healer = {"status": "not_evaluable", "reason": f"healerDist exists only in the log: {log_state}"}
    elif far:
        healer = {"status": "fired", "reason": "coop_engage with healerDist " + ", ".join(f"{x['healer_dist']:g} at t={x['t']:g}" for x in far)}
    else:
        healer = {"status": "not_fired", "reason": "no coop_engage line in the window with healerDist > %g (%d engage line(s) seen; lines are rate-limited)"
                  % (HEALER_FAR_YD, len(engage))}
    extra, derived = _new_rules(rows, win, deaths, kind, tank, tank_ep, anchor_ms, eff_start, lw, log_events, log_state,
                                tank_class, healer_oom_mana, healer_name, healer_max_mana)
    cls = classify(pre, healer, boss, extra)
    # timeline: dump rows and log lines, one clock
    tl: list[dict[str, Any]] = []
    for r in win:
        if r["event_type"] in EVENT_KINDS:
            tl.append({"t": _rel(r["ts_ms"], anchor_ms), "src": "dump", "event": r["event_type"], "guid": r["guid"],
                       "tank": r["guid"] == tank, "text": _row_text(r, boss_by_entry), "_k": (r["ts_ms"], 0, r["seq"])})
    for e in lw:
        if e["kind"] == "lead_decision" and e["lead"] != "true":
            continue
        tl.append({"t": _rel(e["utc_ms"], anchor_ms), "src": "log", "event": e["kind"], "guid": None, "tank": None,
                   "text": _log_text(e), "_k": (e["utc_ms"], 1, 0)})
    tl.sort(key=lambda x: x["_k"])
    for x in tl:
        del x["_k"]
    missing = []
    if log_state:
        missing.append(f"holds, healer distance, attackers, engage decisions: {log_state}")
    hn = sorted({e["bot"] for e in lw if e["kind"] == "healer_hold"})
    if len(hn) > 1:
        missing.append(f"healer hold lines in the window come from {len(hn)} bots ({', '.join(hn)}): the mana fields name the bot")
    if place is None:
        missing.append("place: the row has no x,y,z")
    if tank_ep is None:
        missing.append(f"tank combat episode: {sel['reason']}")
    return {"kind": kind, "anchor_utc": RS._iso(anchor_ms), "anchor_ms": anchor_ms, "window_s": window_s, "window_clipped_at_previous_event": eff_start > start_ms, "place": place,
            "labels": cls["labels"], "rules": cls["rules"], "unknown_reason": cls["unknown_reason"],
            "pre_tank_engage_seconds": pre["seconds"], "pre_tank_engage_who": pre["who"], "pre_tank_engage_reason": pre["reason"],
            "pre_tank_engage_earliest": pre.get("earliest"), "pre_tank_engage_lower_bounds": pre["lower_bounds"],
            "chained_fight_notes": chained_notes, "earliest_member_context": ctx, "chained_who": pre["chained_who"],
            "combat_entry_order": combat_order, "pulls": pulls, "engage_decisions": engage if not log_state else log_state,
            "lead_decisions": leads if not log_state else log_state, "holds": holds, "max_attackers_on_tank": max_att,
            "boss": boss, "first_death": first_death, "deaths": deaths, "timeline": tl, "missing": missing, **att_info, **derived}


HEALER_MANA_NO_PERCENT = ("true percent not available: the healer hold line has mana=<absolute GetPower> and no max mana, and the dump has no mana "
                          "column; `pct_of_max_seen` is relative to the highest mana= seen (a lower bound of the max, so it overstates the percent)")


def form_label(v: int) -> str:
    return f"{v} ({FORM_NAMES[v]})" if v in FORM_NAMES else str(v)


def _new_rules(rows: Sequence[dict[str, Any]], win: Sequence[dict[str, Any]], deaths: Sequence[dict[str, Any]], kind: str, tank: int,
               tank_ep: dict[str, Any] | None, anchor_ms: int, eff_start: int, lw: Sequence[dict[str, Any]],
               log_events: Sequence[dict[str, Any]] | None, log_state: str | None, tank_class: str | None,
               healer_oom_mana: int | None, healer_name: str | None = None,
               healer_max_mana: dict[str, int] | None = None) -> tuple[dict[str, dict[str, str]], dict[str, Any]]:
    """Rules tank_first_death, healer_oom, tank_wrong_form and the fields they use. Returns ``(rule statuses, extra event fields)``."""
    out: dict[str, dict[str, str]] = {}
    # 1. tank_first_death (dump only)
    if not deaths:
        out["tank_first_death"] = {"status": "not_fired", "reason": "no bot_death of a participant in the window"}
    elif kind != "wipe":
        out["tank_first_death"] = {"status": "not_fired", "reason": "near-wipe: its anchor is the first death, there is no wipe time to measure from"}
    else:
        fd = deaths[0]
        sec = -fd["t"]
        if fd["guid"] != tank:
            out["tank_first_death"] = {"status": "not_fired", "reason": f"the first death was guid {fd['guid']}, not the tank {tank}"}
        elif sec >= TANK_FIRST_DEATH_MIN_S:
            out["tank_first_death"] = {"status": "fired", "reason": f"the tank (guid {tank}) was the first death, {sec:g} s before the wipe (>= {TANK_FIRST_DEATH_MIN_S:g} s)"}
        else:
            out["tank_first_death"] = {"status": "not_fired", "reason": f"the tank was the first death but only {sec:g} s before the wipe (< {TANK_FIRST_DEATH_MIN_S:g} s)"}
    # 2. healer mana (log only: `healer hold` lines)
    all_holds = [e for e in lw if e["kind"] == "healer_hold"]
    hnames = sorted({e["bot"] for e in all_holds})
    hname = healer_name if healer_name else (hnames[0] if len(hnames) == 1 else None)
    holds = [e for e in all_holds if e["bot"] == hname]
    mana_first: Any
    mana_min: Any
    hthr: dict[str, Any] = {"healer_oom_threshold_mana": None, "healer_max_mana_seen": None, "healer_bot": hname}
    if log_state:
        mana_first = mana_min = {"value": None, "status": log_state}
        out["healer_oom"] = {"status": "not_evaluable", "reason": f"mana exists only in the log: {log_state}"}
    elif len(hnames) > 1 and not healer_name:
        why = f"needs --healer-name: several bots write `healer hold` lines in the window: {', '.join(hnames)}"
        mana_first = mana_min = {"value": None, "status": why}
        out["healer_oom"] = {"status": "not_evaluable", "reason": why}
    elif not holds:
        why = ("no `healer hold` line" + (f" of bot {healer_name}" if healer_name else "") + " in the window (the line exists only in a build with native-patches/healer-combat-hold.patch; "
               "it is logged every 5 s while the healer holds the combat engine)")
        mana_first = mana_min = {"value": None, "status": why}
        out["healer_oom"] = {"status": "not_evaluable", "reason": why}
    else:
        low = min(holds, key=lambda e: (e["mana"], e["utc_ms"]))
        mana_min = {"value": low["mana"], "status": "ok", "bot": low["bot"], "t": _rel(low["utc_ms"], anchor_ms)}
        if not deaths:
            mana_first = {"value": None, "status": "no bot_death in the window"}
        else:
            d_ms = anchor_ms + int(round(deaths[0]["t"] * 1000))
            before = [e for e in holds if e["utc_ms"] <= d_ms and d_ms - e["utc_ms"] <= HEALER_LINE_MAX_AGE_S * 1000]
            if before:
                last = max(before, key=lambda e: e["utc_ms"])
                mana_first = {"value": last["mana"], "status": "ok", "bot": last["bot"], "line_age_s": round((d_ms - last["utc_ms"]) / 1000.0, 1)}
            else:
                mana_first = {"value": None, "status": f"no `healer hold` line within {HEALER_LINE_MAX_AGE_S:g} s before the first death"}
        seen = max([e["mana"] for e in holds] + [(healer_max_mana or {}).get(hname, 0)])
        if healer_oom_mana is not None:
            thr: float = healer_oom_mana
            basis = f"absolute override --healer-oom-mana {healer_oom_mana}"
        else:
            thr = max(HEALER_OOM_ABS_MANA, HEALER_OOM_FRACTION * seen)
            basis = (f"max({HEALER_OOM_ABS_MANA}, {HEALER_OOM_FRACTION:g} x {seen} (highest mana= seen for {hname}; a lower bound of its true max mana))")
        mana_min["pct_of_max_seen"] = round(100.0 * low["mana"] / seen, 1) if seen else None
        hthr = {"healer_oom_threshold_mana": thr, "healer_max_mana_seen": seen, "healer_bot": hname}
        what = f"lowest healer mana in the window {low['mana']} ({low['bot']} at t={_rel(low['utc_ms'], anchor_ms):g})"
        if low["mana"] < thr:
            out["healer_oom"] = {"status": "fired", "reason": f"{what} < {thr:g} = {basis}"}
        else:
            out["healer_oom"] = {"status": "not_fired", "reason": f"{what} >= {thr:g} = {basis}"}
    # 3. tank form at engage (log) + class (dump.json)
    form: dict[str, Any]
    if log_state:
        form = {"value": None, "status": log_state}
    elif tank_ep is None:
        form = {"value": None, "status": "the tank has no combat entry in the dump: no point to read the form at"}
    else:
        entry = tank_ep["start_ms"]
        lead_cands = [e for e in (log_events or []) if e["kind"] == "lead_decision" and e["lead"] == "true" and e.get("form") is not None
                      and entry - FORM_LOOKBACK_S * 1000 <= e["utc_ms"] <= entry]
        lead_bots = {e["bot"] for e in lead_cands}
        shift_cands = [e for e in (log_events or []) if e["kind"] == "bear_form_shift"
                       and entry - FORM_LOOKBACK_S * 1000 <= e["utc_ms"] <= entry
                       and (not lead_bots or e["bot"] in lead_bots)]
        cand = lead_cands + shift_cands
        if cand:
            last = max(cand, key=lambda e: (e["utc_ms"], 1 if e["kind"] == "bear_form_shift" else 0))
            form = {"value": last["form"], "name": FORM_NAMES.get(last["form"]), "status": "ok", "bot": last["bot"],
                    "source": last["kind"], "line_age_s": round((entry - last["utc_ms"]) / 1000.0, 1)}
        else:
            form = {"value": None, "status": f"no `lead decision` (lead=true, with form=) or `coop_bear_form_shift` line in the {FORM_LOOKBACK_S:g} s before the tank's combat entry"}
    if form["value"] is None:
        out["tank_wrong_form"] = {"status": "not_evaluable", "reason": f"form: {form['status']}"}
    elif tank_class is None:
        out["tank_wrong_form"] = {"status": "not_evaluable", "reason": f"form={form_label(form['value'])} was seen, but the tank's class is not in the data (dump.json 'classes'): not labelled"}
    elif tank_class != "druid":
        out["tank_wrong_form"] = {"status": "not_fired", "reason": f"the tank is not a druid (class {tank_class}); form={form_label(form['value'])}"}
    elif form["value"] in BEAR_FORMS:
        out["tank_wrong_form"] = {"status": "not_fired", "reason": f"druid tank in form {form_label(form['value'])}"}
    else:
        out["tank_wrong_form"] = {"status": "fired", "reason": f"druid tank entered combat with form={form_label(form['value'])}, not 5 (FORM_BEAR) or 8 (FORM_DIREBEAR)"}
    return out, {"healer_mana_at_first_death": mana_first, "healer_mana_min_in_window": mana_min, "healer_mana_percent": HEALER_MANA_NO_PERCENT,
                 **hthr, "tank_form_at_engage": form, "tank_class": tank_class}


def _row_text(r: dict[str, Any], boss_by_entry: dict[int, str]) -> str:
    et = r["event_type"]
    if et == "tank_pull":
        return f"tank_pull target={r['val_a']}" + (f" ({boss_by_entry[r['val_a']]})" if r["val_a"] in boss_by_entry else "") + f" {r['detail']}"
    if et == "boss_engaged":
        return f"boss_engaged entry={r['val_a']}" + (f" ({boss_by_entry[r['val_a']]})" if r["val_a"] in boss_by_entry else "")
    if et == "combat_ended":
        return "combat_ended " + ("alive" if r["val_a"] == 1 else "dead")
    if et == "bot_death" or et == "party_wipe":
        p = RS._pos(r)
        return et + ("" if p is None else f" at {RS._xyz(RS._round(p))}")
    return et + (f" {r['detail']}" if r["detail"] else "")


def _log_text(e: dict[str, Any]) -> str:
    k = e["kind"]
    if k in ("coop_engage", "coop_hold_far"):
        return f"{k} dist={e['dist']:g} healerDist={e['healer_dist']:g} los={int(e['los'])} reason={e['reason']}"
    if k == "braked":
        return f"braked stale pull path on combat entry (attackers={e['attackers']})"
    if k == "lead_decision":
        return (f"lead decision target={e['target']} targetDist={e['target_dist']:g} combat={e['combat']}"
                + ("" if e.get("form") is None else f" form={e['form']}") + f" branch={e['branch']}")
    if k == "bear_form_shift":
        return f"coop_bear_form_shift {e['detail']}".strip()
    if k == "healer_hold":
        return (f"healer hold: hold={e['hold']} lost={e['lost']} dist={e['dist']:g} los={e['los']} casting={e['casting']} "
                f"tankHp={e['tank_hp']} mana={e['mana']}")
    if k == "attackers":
        return {"stuck_unstuck": "combat stuck unstuck", "lease_paused_tick": "lease paused-tick", "trip_avoid_start": "trip combat avoid start",
                "trip_avoid_skip": "trip combat avoid skip"}[e["source"]] + f" (attackers={e['attackers']})"
    return f"wipe in instance {e['instance']} (last death: {e['last_death']})"


# ----------------------------------------------------------------------------- streaming log

def iter_file_lines(path: str | Path) -> Iterable[str]:
    """Yield the lines of a text log one at a time (never the whole file). Not UTF-8 text, or a NUL byte -> InputError."""
    try:
        with open(path, "r", encoding="utf-8", errors="strict", newline=None) as f:
            for line in f:
                if "\x00" in line:
                    raise InputError("the log holds NUL bytes: it is not a text log")
                yield line
    except UnicodeDecodeError as exc:
        raise InputError(f"the log is not UTF-8 text ({exc.reason} at byte {exc.start})") from None


def stream_log_windows(lines: Iterable[str], windows: Sequence[tuple[int, int]], utc_offset_minutes: int,
                       tank_name: str | None = None, hold_max: dict[str, int] | None = None,
                       hold_range: tuple[int, int] | None = None) -> list[dict[str, Any]]:
    """Read ``lines`` once, one at a time, and keep only the recognised lines whose UTC time lies in one of ``windows``
    (``(lo_ms, hi_ms)`` inclusive). Memory is bounded by the windows, not by the log. ``tank_name`` keeps the lines of that bot
    only, except ``healer_hold`` (the healer is another bot) and ``wipe_line``. ``hold_max`` (filled in place): per bot the highest ``mana=`` of every ``healer hold`` line whose time lies in
    ``hold_range`` (the whole run), so a healer's max mana seen is known beyond the windows; only one integer per bot is kept."""
    out: list[dict[str, Any]] = []
    for line in lines:
        m = _TS.match(line.rstrip("\n"))
        if not m:
            continue
        try:
            ms = log_to_utc_ms(dt.datetime.fromisoformat(m[1]), utc_offset_minutes)
        except ValueError:
            continue
        if hold_max is not None and hold_range is not None and hold_range[0] <= ms <= hold_range[1] and "healer hold:" in line:
            for h in parse_forensics_log([line]):
                if h["kind"] == "healer_hold":
                    hold_max[h["bot"]] = max(hold_max.get(h["bot"], 0), h["mana"])
        if not any(lo <= ms <= hi for lo, hi in windows):
            continue
        for e in parse_forensics_log([line]):
            if tank_name is not None and e["kind"] not in ("wipe_line", "healer_hold") and e["bot"] != tank_name:
                continue
            out.append({**e, "utc_ms": ms})
    return out


# ----------------------------------------------------------------------------- one run

def analyse_dump(dump_dir: str | Path, *, tank: int | None = None, window_s: float = DEFAULT_WINDOW_S,
                 log_lines: Iterable[str] | None = None, log_utc_offset_minutes: int | None = None,
                 participants: Iterable[int] | str | None = None, near_wipe_window_s: float = RS.NEAR_WIPE_WINDOW_S,
                 healer_guids: Iterable[int] = (), tank_name: str | None = None, all_actors: bool = False,
                 healer_oom_mana: int | None = None, healer_name: str | None = None, map_id: int | None = None) -> dict[str, Any]:
    """One dump (+ optional log) -> the run report. ``log_lines`` is consumed ONCE, line by line (a generator is fine): only lines
    inside the windows of the wipes are kept. Raises DumpError / SummaryError / ParticipantsError / TankError / InputError (all
    ValueError)."""
    cap = read_dump(dump_dir)
    all_rows = sorted(cap["rows"], key=lambda r: r["seq"])
    start = next((r for r in all_rows if r["event_type"] == "run_start"), None)
    if start is None:
        raise RS.SummaryError("the dump has no run_start event: it is not a whole run")
    pset, pmode = RS.resolve_participants(participants, dump_dir)
    dungeon = RS.map_for_rows(all_rows, map_id, pset)  # a conflict (two dungeons in one dump, or --map against the rows) is exit 2 here
    pinfo = RS._participant_info(all_rows, cap["counters"], pset, pmode)
    if tank is not None and not any(r["guid"] == tank for r in all_rows):
        raise InputError(f"--tank {tank} has no row in the dump: check the guid")
    if pset is None and not all_actors and pinfo["distinct_actors"] > MAX_PARTY_ACTORS:
        raise InputError(f"the dump holds {pinfo['distinct_actors']} distinct actor guids (more than a party of {MAX_PARTY_ACTORS}): rows of "
                         "other companions would set labels. Pass --participants GUIDS, or --all-actors to accept them")
    rows = sorted(RS.filter_participant_rows(all_rows, pset), key=lambda r: (r["ts_ms"], r["seq"]))
    wipe_rows = [r for r in rows if r["event_type"] == "party_wipe"]
    deaths = [r for r in rows if r["event_type"] == "bot_death"]
    near = RS.find_near_wipes(deaths, [r["ts_ms"] for r in wipe_rows], window_s=near_wipe_window_s, healer_guids=healer_guids)
    cnt = {(c["guid"], c["counter_key"]): c["value"] for c in cap["counters"]}
    notes = []
    if cnt.get((0, "_dropped_total")):
        notes.append(f"{cnt[(0, '_dropped_total')]} events were dropped by the producer: orders and counts may be incomplete")
    if cnt.get((0, "_rate_limited")) or cnt.get((0, "_deduped")):
        notes.append("the producer rate-limited or deduplicated some events (combat_engaged and tank_pull are not milestones): entry times may be late or missing")
    mask = start["val_b"]
    if mask:
        can = decode_mask(mask)
        notes += [f"{e} is not in the capability mask: this build does not record it" for e in ("combat_engaged", "boss_engaged", "tank_pull")
                  if e not in can]
    out: dict[str, Any] = {"scenario": cap["meta"]["scenario_id"], "run_id": cap["meta"]["attempt_id"], "participants": pinfo,
                           "filter_line": RS.describe_filter(pinfo), "tank": None, "events": [], "notes": notes,
                           "log": {"given": log_lines is not None, "utc_offset_minutes": log_utc_offset_minutes,
                                   "status": log_status(log_lines is not None, log_utc_offset_minutes)}}
    if not wipe_rows and not near:
        return out
    tank_guid, source = determine_tank(rows, tank)
    if pset is not None and tank_guid not in pset:
        raise TankError(f"the tank {tank_guid} is not in --participants: check the list or --tank")
    out["tank"] = {"guid": tank_guid, "source": source}
    st = out["log"]["status"]
    bosses = RS.boss_names(dungeon)
    pending = [(r["ts_ms"], "wipe", None, RS._round(RS._pos(r))) for r in wipe_rows]
    for n in near:
        first = next((d for d in deaths if d["ts_ms"] == n["start_ms"]), None)
        pending.append((n["start_ms"], "near_wipe", n["end_ms"], RS._round(RS._pos(first)) if first else None))
    pending.sort(key=lambda p: (p[0], p[1]))
    parsed: list[dict[str, Any]] = []
    hold_max: dict[str, int] = {}
    episodes = build_episodes(rows)
    tank_class = _tank_class(dump_dir, tank_guid)
    if log_lines is not None and st is None:
        windows = []
        for ts, _k, _e, _p in pending:
            lo = ts - int(window_s * 1000) - 1000
            t_ep = select_episodes(episodes, tank_guid, ts)["tank"]
            if t_ep is not None:      # the lead decision lines before the tank's entry (tank_form_at_engage) may precede the window
                lo = min(lo, t_ep["start_ms"] - int(FORM_LOOKBACK_S * 1000) - 1000)
            windows.append((lo, ts))
        parsed = stream_log_windows(log_lines, windows, log_utc_offset_minutes, tank_name, hold_max=hold_max,  # type: ignore[arg-type]
                                    hold_range=(all_rows[0]["ts_ms"], all_rows[-1]["ts_ms"]))
    prev_end: int | None = None
    for ts, kind, end_ms, place in pending:
        ev = analyse_event(rows, ts, kind, tank=tank_guid, window_s=window_s, end_ms=end_ms, place=place, log_events=parsed,
                           log_state=st, boss_by_entry=bosses, episodes=episodes, first_ts_ms=start["ts_ms"], clip_ms=prev_end,
                           tank_class=tank_class, healer_oom_mana=healer_oom_mana, tank_name=tank_name, healer_name=healer_name,
                           healer_max_mana=hold_max)
        prev_end = max(ts, end_ms or ts) if prev_end is None else max(prev_end, ts, end_ms or ts)
        if st is None:
            names = sorted({e["bot"] for e in parsed if e["kind"] in ("coop_engage", "coop_hold_far", "braked", "attackers")
                            and ts - int(window_s * 1000) <= e["utc_ms"] <= ts})
            if len(names) > 1:
                ev["missing"].append(f"log lines in the window come from {len(names)} bots ({', '.join(names)}): several tanks or a lead change; "
                                     "use --tank-name to keep one")
        out["events"].append(ev)
    return out


def _tank_class(dump_dir: str | Path, tank_guid: int) -> str | None:
    """The tank's class from the optional ``classes`` map of ``dump.json`` (written by the operator; the native producer records no
    class): ``{"<guid>": "druid" | 11 | "warrior" | ...}``. Returns ``"druid"``, ``"other"`` or None (not recorded). Never guessed."""
    try:
        side = RS.read_sidecar(dump_dir)
    except (OSError, ValueError):
        return None
    classes = side.get("classes") if isinstance(side, dict) else None
    if not isinstance(classes, dict) or str(tank_guid) not in classes:
        return None
    v = classes[str(tank_guid)]
    if isinstance(v, bool) or not isinstance(v, (str, int)):
        return None
    if isinstance(v, int):
        return "druid" if v == DRUID_CLASS_ID else "other"
    return "druid" if v.strip().lower() == "druid" else ("other" if v.strip() else None)


# ----------------------------------------------------------------------------- set and formats

def summary_rows(runs: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for r in runs:
        for e in r["events"]:
            ma = e["max_attackers_on_tank"]
            rows.append({"run": r["run_id"], "kind": e["kind"], "time": e["anchor_utc"], "place": e["place"], "labels": e["labels"],
                         "pre_tank_engage_seconds": e["pre_tank_engage_seconds"],
                         "max_attackers_on_tank": ma["value"] if ma["value"] is not None or not ma["status"].startswith("needs") else ma["status"],
                         "first_death": e["first_death"]})
    return rows


def label_counts(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    allc = {k: 0 for k in LABEL_ORDER}
    wip = {k: 0 for k in LABEL_ORDER}
    n_all = n_wipe = 0
    for r in runs:
        for e in r["events"]:
            n_all += 1
            n_wipe += e["kind"] == "wipe"
            for lab in e["labels"]:
                allc[lab] += 1
                if e["kind"] == "wipe":
                    wip[lab] += 1
    return {"runs": len(runs), "events": n_all, "wipes": n_wipe, "labels_all_events": allc, "labels_wipes_only": wip}


def build_report(runs: Sequence[dict[str, Any]], *, as_set: bool) -> dict[str, Any]:
    rep: dict[str, Any] = {"command": "wipe-forensics", "heuristics": HEURISTIC_NOTE, "rules": RULES_TEXT, "limits": LIMITS,
                           "runs": list(runs), "summary_table": summary_rows(runs)}
    if as_set:
        rep["label_counts"] = label_counts(runs)
    return rep


def format_json(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2)


def _xyz(p: list[float] | None) -> str:
    return "no position" if p is None else f"{p[0]:g},{p[1]:g},{p[2]:g}"


def _t(v: float) -> str:
    return f"{v:+.1f}s" if v else "0.0s"


def _lab(r: Any) -> str:
    return r if isinstance(r, str) else "none"


def format_markdown(report: dict[str, Any]) -> str:
    L: list[str] = ["# wipe-forensics", "", f"NOTE: {HEURISTIC_NOTE}", ""]
    L += ["Rules:"] + [f"- `{k}`: {v}" for k, v in RULES_TEXT.items()] + ["", f"Limits: {LIMITS}"]
    for r in report["runs"]:
        L += ["", f"## Run {r['scenario']} #{r['run_id']}", "", f"- {r['filter_line']}"]
        if r["participants"]["warning"]:
            L.append(f"- WARNING: {r['participants']['warning']}")
        if r["participants"]["problem"]:
            L.append(f"- WARNING: {r['participants']['problem']}")
        L += [f"- Note: {n}" for n in r["notes"]]
        lg = r["log"]
        L.append("- Log: " + ("not given (log fields print `needs --log`)" if not lg["given"] else
                              f"given, but {NEEDS_OFFSET} (the log has local time; cannot be placed on the dump clock)" if lg["status"] else
                              f"given, log clock = UTC {lg['utc_offset_minutes']:+d} min"))
        if not r["events"]:
            L.append("- no wipes (and no near-wipes) in this run")
            continue
        L.append(f"- Tank: guid {r['tank']['guid']} (from {r['tank']['source']})")
        for e in r["events"]:
            L += _event_md(e)
    L += ["", "## Summary table", ""]
    if not report["summary_table"]:
        L.append("no wipes (and no near-wipes) in the given run(s)")
    else:
        L += ["| run | kind | time (UTC) | place x,y,z | labels | pre_tank_engage_seconds | max attackers on tank | first death |", "|---|---|---|---|---|---|---|---|"]
        for s in report["summary_table"]:
            fd = s["first_death"]
            L.append(f"| {s['run']} | {s['kind']} | {s['time']} | {_xyz(s['place'])} | {', '.join(s['labels'])} | "
                     f"{'n/a' if s['pre_tank_engage_seconds'] is None else s['pre_tank_engage_seconds']} | "
                     f"{'none seen' if s['max_attackers_on_tank'] is None else s['max_attackers_on_tank']} | "
                     f"{'none' if fd is None else 'guid %s at %s' % (fd['guid'], _t(fd['t']))} |")
    if "label_counts" in report:
        c = report["label_counts"]
        L += ["", f"## Label counts over {c['runs']} run(s), {c['events']} event(s) ({c['wipes']} wipe(s), the rest near-wipes)", "",
              "| label | all events | wipes only |", "|---|---|---|"]
        L += [f"| {k} | {c['labels_all_events'][k]} | {c['labels_wipes_only'][k]} |" for k in LABEL_ORDER]
        L += ["", HEURISTIC_NOTE]
    return "\n".join(L) + "\n"


def _event_md(e: dict[str, Any]) -> list[str]:
    L = ["", f"### {e['kind'].replace('_', '-')} at {e['anchor_utc']}, place {_xyz(e['place'])}, window {e['window_s']:g} s before"
         + (" (anchor = first death of the fight)" if e["kind"] == "near_wipe" else ""), ""]
    L.append(f"- Labels: {', '.join(e['labels'])}  (heuristic)")
    for k, v in e["rules"].items():
        L.append(f"  - rule `{k}`: {v['status']}: {v['reason']}")
    if e["unknown_reason"]:
        L.append(f"  - unknown because: {e['unknown_reason']}")
    p = e["pre_tank_engage_seconds"]
    L.append("- pre_tank_engage_seconds: " + (f"n/a ({e['pre_tank_engage_reason']})" if p is None else
             f"{p:g}" + (f" (non-tank before the tank by 5 s or more: {', '.join(map(str, e['pre_tank_engage_who']))}; earliest {e['pre_tank_engage_earliest']})"
                          if e["pre_tank_engage_who"] else f" (earliest non-tank: {e['pre_tank_engage_earliest']})")))
    L += [f"- Lower bound only: guid {g} was in combat before the dump began: lead >= {v:g} s (not measurable, never a label)"
          for g, v in e["pre_tank_engage_lower_bounds"].items()]
    L += [f"- NOTE: {n}" for n in e["chained_fight_notes"]]
    if e["earliest_member_context"] and ({"pre_tank_engage", "chained_fight"} & set(e["labels"])):
        c = e["earliest_member_context"]
        fmt = lambda v: v if isinstance(v, str) else _t(v)  # noqa: E731
        L.append(f"- Previous combat_ended before the episodes used: earliest member {c['member']}: {fmt(c['member_previous_combat_ended_t'])}; "
                 f"tank: {fmt(c['tank_previous_combat_ended_t'])}")
    if e["window_clipped_at_previous_event"]:
        L.append("- Window clipped: it starts after the previous wipe/near-wipe of this run (their rows are not repeated here)")
    L.append("- Combat episode used per participant (the tank's fight at the anchor; entry = episode start, t relative to the anchor; delta to the tank's entry):")
    L += [f"  - {c['guid']}{' (tank)' if c['is_tank'] else ''}: "
          + ("began before the dump (entry unknown)" if c["entry_is_lower_bound"] else f"entry {_t(c['t'])}")
          + (", still in combat" if c["episode_end_t"] is None else f", ended {_t(c['episode_end_t'])}")
          + ("" if c["delta_to_tank_s"] is None else f", {format(c['delta_to_tank_s'], '+.1f')} s") for c in e["combat_entry_order"]] or ["  - none"]
    L.append("- Pulls (dump `tank_pull`): " + ("none in the window" if not e["pulls"] else f"{len(e['pulls'])}"))
    L += [f"  - {_t(p['t'])} {p['branch']} target {p['target_entry']}{' (' + p['target_name'] + ')' if p['target_name'] else ''}, "
          f"gate {p['gate_readiness']}, tank at {_xyz(p['tank_pos'])}; distance and reason are not in the dump" for p in e["pulls"]]
    if isinstance(e["engage_decisions"], str):
        L.append(f"- Engage decisions and pull distance (log): {e['engage_decisions']}")
    else:
        L.append("- Engage decisions (log, `branch=coop_engage`): " + ("none in the window" if not e["engage_decisions"] else ""))
        L += [f"  - {_t(x['t'])} dist={x['dist']:g} healerDist={x['healer_dist']:g} los={int(x['los'])} reason={x['reason']}" for x in e["engage_decisions"]]
        if e["lead_decisions"]:
            L.append("- Lead decisions (log, lead=true): " + "; ".join(f"{_t(x['t'])} target={x['target']} dist={x['target_dist']:g} branch={x['branch']}" for x in e["lead_decisions"]))
    h = e["holds"]
    if h["status"] != "ok":
        L.append(f"- Holds (`coop_hold_far`): {h['status']}")
    else:
        L.append(f"- Holds (`coop_hold_far`): {h['lines']} line(s)" + ("" if h["lines"] else " (none in the window)"))
        L += [f"  - reason {k}: {v['lines']} line(s), max healerDist {v['max_healer_dist']:g}" for k, v in h["by_reason"].items()]
    m = e["max_attackers_on_tank"]
    L.append("- Max attackers on the tank: " + (m["status"] if m["value"] is None else str(m["value"]))
             + (f" (bot {e['max_attackers_on_tank_bot']}; max over {e['max_attackers_lines']} log line(s) with attackers=, types: {', '.join(e['max_attackers_line_types'])}; the dump has no attackers count)"
                if m["value"] is not None else ""))
    f_ = e["healer_mana_at_first_death"]
    n_ = e["healer_mana_min_in_window"]
    fv = lambda x: x["status"] if x["value"] is None else f"{x['value']} ({x.get('bot', '?')})"  # noqa: E731
    L.append(f"- Healer mana at first death (absolute, last `healer hold` line): {fv(f_)}")
    L.append(f"- Healer mana, minimum in the window (absolute): {fv(n_)}; percent: {e['healer_mana_percent']}")
    tf = e["tank_form_at_engage"]
    L.append("- Tank form at engage (`form=` of the last lead decision before the tank's combat entry): "
             + (tf["status"] if tf["value"] is None else f"{form_label(tf['value'])}, line {tf['line_age_s']:g} s before the entry")
             + f"; tank class: {e['tank_class'] or 'not in the data'}")
    fd = e["first_death"]
    L.append("- First death: " + ("none in the window" if fd is None else f"guid {fd['guid']} at {_t(fd['t'])} ({fd['seconds_before_anchor']:g} s before the anchor), {_xyz(fd['pos'])}"))
    L.append("- Deaths in order: " + (", ".join(f"{d['guid']}@{_t(d['t'])}" for d in e["deaths"]) or "none"))
    L += [f"- Missing: {m_}" for m_ in e["missing"]]
    L += ["- Timeline (t relative to the anchor):"] + [f"  - {_t(x['t'])} [{x['src']}] {x['text']}" + (f" guid={x['guid']}{' (tank)' if x['tank'] else ''}" if x['guid'] else "")
                                                       for x in e["timeline"]] if e["timeline"] else ["- Timeline: empty"]
    return L


# ----------------------------------------------------------------------------- CLI

def run_cli(a: Any, out=None, err=None) -> int:
    """Exit 0: a report was printed (also with 0 wipes). Exit 2: unusable input. ``a`` is the argparse namespace."""
    import sys
    from .dumpfile import DumpError
    out, err = out or sys.stdout, err or sys.stderr

    def bad(msg: str) -> int:
        print(f"error: {msg}", file=err)
        return 2
    try:
        if a.window_seconds <= 0 or not math.isfinite(a.window_seconds):
            return bad("--window-seconds must be a positive number")
        if getattr(a, "healer_oom_mana", None) is not None and a.healer_oom_mana < 0:
            return bad("--healer-oom-mana must be >= 0")
        if not a.as_set and len(a.dump_dirs) != 1:
            return bad("wipe-forensics reports ONE run: pass one dump_dir, or --set for several")
        if a.log and not Path(a.log).is_file():
            return bad(f"--log file not found: {a.log}")
        if a.log_utc_offset_minutes is not None and not a.log:
            return bad("--log-utc-offset-minutes needs --log")
        if a.log:
            with open(a.log, "rb") as f:     # a cheap look at the start: a binary file is refused even when no wipe needs the log
                head = f.read(65536)
            if b"\x00" in head:
                return bad(f"--log {a.log} is not a text log (NUL bytes)")
            import codecs
            codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
        try:
            part = None if a.participants is None else ("auto" if a.participants == "auto" else RS.parse_participants(a.participants))
        except RS.ParticipantsError as exc:
            return bad(str(exc))
        runs = []
        for d in a.dump_dirs:
            try:
                runs.append(analyse_dump(d, tank=a.tank, window_s=a.window_seconds, log_lines=iter_file_lines(a.log) if a.log else None,
                                         log_utc_offset_minutes=a.log_utc_offset_minutes, participants=part,
                                         near_wipe_window_s=a.near_wipe_window, healer_guids=a.healer, tank_name=a.tank_name, all_actors=a.all_actors,
                                         healer_oom_mana=getattr(a, "healer_oom_mana", None),
                                         healer_name=getattr(a, "healer_name", None), map_id=getattr(a, "map", None)))
            except TankError as exc:
                return bad(f"{d}: {exc}")
            except (DumpError, RS.SummaryError, RS.ParticipantsError, InputError) as exc:
                return bad(f"{d}: {exc}")
    except UnicodeDecodeError as exc:
        return bad(f"--log is not UTF-8 text: {exc.reason}")
    except OSError as exc:
        return bad(str(exc))
    rep = build_report(runs, as_set=a.as_set)
    print(format_json(rep) if a.format == "json" else format_markdown(rep), end="\n" if a.format == "json" else "", file=out)
    return 0
