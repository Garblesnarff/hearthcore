"""Persona lifecycle: from a player's decision to the native session that realizes it (prototype, pure logic).

Finding that shapes this module (source: mod-playerbots-companions/src/Bot/CompanionBotMgr.cpp ``LoginMissingCompanions``
and ``IsScheduledOnline``): the native server logs a companion in or out ONLY from its ``companion_schedule`` row,
keyed by character NAME. The registry flag ``persona_characters.session_active`` (hearthcore/identity.py) is a Python
coordination record. Flipping it logs nobody in or out, and nothing natively stops two characters of one persona from
being on shift together. So "one active character per persona" is true in SQLite and must be REALIZED by giving a
persona's characters non-overlapping schedule windows with a gap, which the native logout rules then honour
(it never logs a bot out in combat, in an instance, with an owner or in an authorised coop group).

This module is pure. It reads rows, returns plans and violations, and writes nothing. It never creates an account or a
character, never touches Core characters, and never calls a model.

Evidence level: unit tests with synthetic data; the shift rule is cross-checked against the compiled C++ header
(CompanionScheduleLogic.h) in tests. Not run against a live server.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping, Sequence

from .identity import is_protected_owner_group
from .persona_ambition import Ambition, CharacterView, PlayerModel, Selection, select_character

ALL_DAYS = 127
GAP_HOURS = 1           # neither character is scheduled for this long, so the first can log out before the next logs in
MIN_BLOCK_HOURS = 2     # shorter windows would make a persona thrash between characters
MAIN_TIE_BONUS = 5      # a persona's chosen main wins near-ties; it never overrides a clear fit

# ---- facts: what a persona's alts share and what stays with one character --------------------------------------
SHARED_FACT_KINDS = frozenset({"preference", "social", "route", "dungeon_lore", "economy", "guild"})
CHARACTER_FACT_KINDS = frozenset({"inventory", "quest_state", "spell_rank", "location", "gear", "cooldown"})


def is_on_shift(start_hour: int, end_hour: int, days_mask: int, wday: int, hour: int) -> bool:
    """Python mirror of CompanionSchedule::IsOnShift (verified against the C++ header in tests)."""
    if wday < 0 or wday > 6 or hour < 0 or hour > 23:
        return False
    day_bit = 1 << wday
    prev_bit = 1 << ((wday + 6) % 7)
    if start_hour == end_hour or (start_hour == 0 and end_hour == 24):
        return bool(days_mask & day_bit)
    if start_hour < end_hour:
        return bool(days_mask & day_bit) and start_hour <= hour < end_hour
    if hour >= start_hour:
        return bool(days_mask & day_bit)
    if hour < end_hour:
        return bool(days_mask & prev_bit)
    return False


def scheduled_online(row: Mapping[str, Any], wday: int, hour: int) -> bool:
    """Mirror of CompanionBotMgr::IsScheduledOnline for one companion_schedule row."""
    if int(row.get("always_online", 0) or 0):
        return True
    return is_on_shift(int(row.get("start_hour", 0)), int(row.get("end_hour", 24)),
                       int(row.get("days_mask", ALL_DAYS)), wday, hour)


# ---- experience: shared player knowledge vs character knowledge ------------------------------------------------
def record_experience(model: PlayerModel, slug: str, kind: str, fact: str) -> PlayerModel:
    """Route one observed fact. Player-level kinds are shared by every character; character kinds stay put.

    Unknown kinds are refused rather than guessed, so a fact is never silently shared with the wrong character.
    """
    key = f"{kind}:{fact}"
    if kind in SHARED_FACT_KINDS:
        return replace(model, shared_knowledge=model.shared_knowledge | {key})
    if kind in CHARACTER_FACT_KINDS:
        chars = tuple(replace(c, knowledge=c.knowledge | {key}) if c.slug == slug else c for c in model.characters)
        if chars == model.characters:
            raise ValueError(f"character {slug!r} is not part of persona {model.persona_id}")
        return replace(model, characters=chars)
    raise ValueError(f"unknown fact kind {kind!r}")


# ---- main preference --------------------------------------------------------------------------------------------
def choose_main(model: PlayerModel) -> str | None:
    """The persona's declared main if valid, else its highest-level active character (ties by slug)."""
    live = [c for c in model.characters if c.active]
    if not live:
        return None
    pref = model.preferences.get("main", "")
    if any(c.slug == pref for c in live):
        return pref
    return sorted(live, key=lambda c: (-c.level, c.slug))[0].slug


def select_with_main(model: PlayerModel, ambition: Ambition) -> Selection:
    """select_character, but a near-tie goes to the main. A clearly better-fitting alt still wins."""
    base = select_character(model, ambition)
    main = choose_main(model)
    if base.slug is None or main is None or main not in base.scores or base.slug == main:
        return base
    if base.scores[main] + MAIN_TIE_BONUS >= base.scores[base.slug]:
        return Selection(base.ambition_id, main, base.scores, f"{main} is the persona's main and within a near-tie")
    return base


# ---- independent reasons to develop another character ----------------------------------------------------------
ROLE_CLASS_PREFERENCE = {
    "tank": (1, 2, 11),          # warrior, paladin, druid
    "healer": (5, 2, 7, 11),     # priest, paladin, shaman, druid
    "damage": (3, 4, 8, 9, 6),   # hunter, rogue, mage, warlock, death knight
}


@dataclass(frozen=True)
class AltReason:
    kind: str                    # role_gap | profession_gap
    class_id: int
    reason: str
    evidence: tuple[str, ...]


def alt_reasons(model: PlayerModel, signals: Mapping[str, Sequence[Mapping[str, Any]]]) -> list[AltReason]:
    """Reasons grounded in observed shortages, never in a desire to have more characters.

    signals:
      role_shortages: [{"role": "healer", "evidence": ["event:wipe:41"]}]   (readiness / wipe evidence ids)
      profession_gaps: [{"skill": 197, "evidence": ["order:12"], "open_orders": 2}]
    A persona that already has a character serving the role or skill is not offered another.
    """
    out: list[AltReason] = []
    have_classes = {c.class_id for c in model.characters} | {p.class_id for p in model.pending_proposals}
    for sh in signals.get("role_shortages", ()):
        role = str(sh.get("role", ""))
        ev = tuple(str(e) for e in sh.get("evidence", ()))
        if not ev or role not in ROLE_CLASS_PREFERENCE:
            continue
        if any(c.class_id in ROLE_CLASS_PREFERENCE[role] and c.level >= 10 for c in model.characters):
            continue   # an existing character can already fill it; selection, not a new alt
        free = [k for k in ROLE_CLASS_PREFERENCE[role] if k not in have_classes]
        if free:
            out.append(AltReason("role_gap", free[0], f"guild groups lack a {role}", ev))
    for gap in signals.get("profession_gaps", ()):
        skill = int(gap.get("skill", 0) or 0)
        ev = tuple(str(e) for e in gap.get("evidence", ()))
        if not skill or not ev or int(gap.get("open_orders", 0) or 0) < 1:
            continue
        if any(c.professions.get(skill, 0) > 0 for c in model.characters):
            continue
        free = [k for cls in ROLE_CLASS_PREFERENCE.values() for k in cls if k not in have_classes]
        if free:
            out.append(AltReason("profession_gap", sorted(set(free))[0], f"open guild orders need skill {skill}", ev))
    return out


# ---- native realization -----------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Block:
    start_hour: int
    end_hour: int
    ambition: Ambition


@dataclass(frozen=True)
class ScheduleUpdate:
    name: str
    start_hour: int
    end_hour: int
    days_mask: int
    always_online: int
    reason: str


@dataclass(frozen=True)
class Realization:
    ok: bool
    updates: tuple[ScheduleUpdate, ...]
    blockers: tuple[str, ...]
    assignments: tuple[tuple[str, int, int], ...] = ()   # (slug, start, end) after the gap is applied


def plan_persona_day(model: PlayerModel, blocks: Sequence[Block], schedule_rows: Mapping[str, Mapping[str, Any]],
                     *, use_main_tiebreak: bool = True) -> Realization:
    """Turn a day of ambitions into one non-overlapping window per character.

    The schema holds ONE window per character name, so a character that would need two separate windows blocks the
    plan. ``schedule_rows`` maps character slug -> its current companion_schedule row (also the safety check).
    Core-protected personas, and any character whose current shift group is a core group, are refused outright.
    """
    blockers: list[str] = []
    if model.core_protected:
        return Realization(False, (), ("core_protected_persona",))
    if not blocks:
        return Realization(False, (), ("no_blocks",))
    ordered = sorted(blocks, key=lambda b: b.start_hour)
    chooser = select_with_main if use_main_tiebreak else select_character
    picked: list[tuple[str, int, int]] = []
    for b in ordered:
        if not (0 <= b.start_hour < b.end_hour <= 24):
            blockers.append(f"bad_block:{b.start_hour}-{b.end_hour}")
            continue
        sel = chooser(model, b.ambition)
        if sel.slug is None:
            blockers.append(f"no_character_for:{b.ambition.ambition_id}")
            continue
        if picked and picked[-1][0] == sel.slug and picked[-1][2] == b.start_hour:
            picked[-1] = (sel.slug, picked[-1][1], b.end_hour)         # merge contiguous blocks
        else:
            picked.append((sel.slug, b.start_hour, b.end_hour))
    seen: set[str] = set()
    for slug, _, _ in picked:
        if slug in seen:
            blockers.append(f"non_contiguous_window:{slug}")
        seen.add(slug)
    for prev, nxt in zip(picked, picked[1:]):
        if prev[2] > nxt[1]:
            blockers.append("overlapping_blocks")
    if blockers:
        return Realization(False, (), tuple(blockers))

    # gap between different characters: the earlier one ends GAP_HOURS sooner
    final: list[tuple[str, int, int]] = []
    for i, (slug, s, e) in enumerate(picked):
        nxt = picked[i + 1] if i + 1 < len(picked) else None
        end = e - GAP_HOURS if nxt and nxt[0] != slug and nxt[1] == e else e
        if end - s < MIN_BLOCK_HOURS:
            blockers.append(f"window_too_short:{slug}")
        final.append((slug, s, end))
    if blockers:
        return Realization(False, (), tuple(blockers))

    updates: list[ScheduleUpdate] = []
    for slug, s, e in final:
        row = schedule_rows.get(slug)
        if row is None:
            return Realization(False, (), (f"no_schedule_row:{slug}",))
        if is_protected_owner_group(str(row.get("shift_group", ""))):
            return Realization(False, (), (f"core_schedule_row:{slug}",))
        updates.append(ScheduleUpdate(slug, s, e, ALL_DAYS, 0, "persona day plan"))
    # characters of the persona with no block are switched off for the day (never left on from an older plan)
    planned = {u.name for u in updates}
    for c in model.characters:
        if c.slug in planned or not c.active:
            continue
        row = schedule_rows.get(c.slug)
        if row is not None and is_protected_owner_group(str(row.get("shift_group", ""))):
            return Realization(False, (), (f"core_schedule_row:{c.slug}",))
        if row is not None and any(scheduled_online(row, d, h) for d in range(7) for h in range(24)):
            updates.append(ScheduleUpdate(c.slug, 0, 0, 0, 0, "not scheduled today"))
    return Realization(True, tuple(updates), (), tuple(final))


def overlap_violations(model: PlayerModel, schedule_rows: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every (weekday, hour) at which two characters of this persona are scheduled online together."""
    out: list[dict[str, Any]] = []
    for wday in range(7):
        for hour in range(24):
            on = sorted(c.slug for c in model.characters
                        if c.slug in schedule_rows and scheduled_online(schedule_rows[c.slug], wday, hour))
            if len(on) > 1:
                out.append({"wday": wday, "hour": hour, "characters": on})
    return out


def verify_updates(model: PlayerModel, current: Mapping[str, Mapping[str, Any]], r: Realization) -> list[dict[str, Any]]:
    """Overlap violations that would exist AFTER applying a realization. A valid plan returns []."""
    after = {k: dict(v) for k, v in current.items()}
    for u in r.updates:
        after[u.name] = {"start_hour": u.start_hour, "end_hour": u.end_hour, "days_mask": u.days_mask,
                         "always_online": u.always_online, "shift_group": after.get(u.name, {}).get("shift_group", "")}
    return overlap_violations(model, after)


# ---- DB state vs native session ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class SessionReport:
    status: str                       # consistent | dual_native_online | db_ahead_of_native | native_ahead_of_db | schedule_overlap
    detail: str
    characters: tuple[str, ...] = field(default_factory=tuple)


def reconcile_sessions(model: PlayerModel, native_online: Iterable[str], schedule_rows: Mapping[str, Mapping[str, Any]],
                       *, wday: int, hour: int) -> list[SessionReport]:
    """Compare three different things and keep them apart:
    the registry flag (``session_active``, a DB record), the native online set (observed), and the schedule
    (what the native server WILL do). The registry flag alone never proves anyone is logged in.
    """
    online = {s for s in native_online if any(c.slug == s for c in model.characters)}
    db_active = {c.slug for c in model.characters if c.session_active}
    out: list[SessionReport] = []
    if len(online) > 1:
        out.append(SessionReport("dual_native_online", "two characters of one persona are logged in", tuple(sorted(online))))
    if overlap_violations(model, schedule_rows):
        out.append(SessionReport("schedule_overlap", "schedule would put several characters online together",
                                 tuple(sorted({s for v in overlap_violations(model, schedule_rows) for s in v["characters"]}))))
    for slug in sorted(db_active - online):
        row = schedule_rows.get(slug)
        wants = bool(row) and scheduled_online(row, wday, hour)
        out.append(SessionReport("db_ahead_of_native",
                                 "registry says active; native shows offline" + (" (login due by schedule)" if wants else " (NOT scheduled online)"),
                                 (slug,)))
    for slug in sorted(online - db_active):
        out.append(SessionReport("native_ahead_of_db", "native shows online; registry has no active session", (slug,)))
    return out or [SessionReport("consistent", "registry, schedule and native session agree", tuple(sorted(online)))]
