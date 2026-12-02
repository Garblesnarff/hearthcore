"""Project Lantern, first prototype: a short read-aloud recap of things that really happened (read-only).

Fixed sentence templates over `companion_events`, no model, nothing stored, nothing sent to the game. Every sentence
comes from one recorded event; an event whose wording is not recognised is left out rather than guessed at.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Iterable

from .core import Invalid

# (event type, pattern of the server's summary, sentence). Order is the order sentences are told in.
TEMPLATES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("boss_kill", re.compile(r"^Defeated (?P<boss>.+)$"), "{who} helped defeat {boss}."),
    ("level_up", re.compile(r"^Reached level (?P<level>\d+) in (?P<place>.+)$"),
     "{who} reached level {level} in {place}."),
    ("quest_done", re.compile(r"^Finished quest (?P<quest>.+)$"), "{who} finished the quest \"{quest}\"."),
    ("craft_done", re.compile(r"^Crafted (?P<item>.+) \((?P<skill>[^()]+)\)$"),
     "{who} made {item} with {skill}."),
    ("skill_up", re.compile(r"^Reached (?P<skill>.+?) (?P<value>\d+)$"), "{who} got better at {skill}: {value}."),
)
_SYSTEM_QUEST = re.compile(r"\bRandom\b")          # dungeon finder bookkeeping, not an adventure
PER_KIND = 2                 # a recap stays short enough to read together
DEFAULT_SENTENCES = 6
_NAME = re.compile(r"^[A-Za-z]{2,12}$")


def sentences(events: Iterable[tuple[str, str, str, int]], limit: int = DEFAULT_SENTENCES) -> list[tuple[str, dict]]:
    """(sentence, the words filled in) for the newest events. events: (character, type, summary, unix time).

    Kinds take turns, so one busy crafter does not fill the whole recap.
    """
    found: dict[str, list[tuple[str, dict]]] = {kind: [] for kind, _, _ in TEMPLATES}
    seen: set[str] = set()
    for who, kind, summary, _ in sorted(events, key=lambda e: -e[3]):
        for template_kind, pattern, sentence in TEMPLATES:
            if kind != template_kind or len(found[kind]) >= PER_KIND:
                continue
            match = pattern.match(summary.strip())
            if not match or _SYSTEM_QUEST.search(match.groupdict().get("quest", "")):
                continue
            words = dict(match.groupdict(), who=who)
            text = sentence.format(**words)
            if text not in seen:
                seen.add(text)
                found[kind].append((text, words))
    chosen: list[tuple[str, dict]] = []
    for round_number in range(PER_KIND):
        for kind, _, _ in TEMPLATES:
            if len(chosen) < limit and round_number < len(found[kind]):
                chosen.append(found[kind][round_number])
    return chosen


def words_to_find(chosen: list[tuple[str, dict]], most: int = 3) -> list[str]:
    """A few longer names from the recap that a reader could spot together."""
    words: list[str] = []
    for _, filled in chosen:
        for key in ("place", "boss", "item", "quest"):
            for word in re.findall(r"[A-Za-z']+", filled.get(key, "")):
                if len(word) >= 5 and word not in words:
                    words.append(word)
    return sorted(words, key=len, reverse=True)[:most]


def render(chosen: list[tuple[str, dict]]) -> str:
    if not chosen:
        return "No adventures recorded for these characters in that time.\n"
    lines = ["# Our adventure", ""] + [text for text, _ in chosen]
    found = words_to_find(chosen)
    if found:
        lines += ["", "Words to look for: " + ", ".join(found)]
    return "\n".join(lines) + "\n"


def adventure_recap(names: list[str], hours: int = 24, limit: int = DEFAULT_SENTENCES,
                    run_sql: Callable[[str], list[list[Any]]] | None = None, now: int | None = None) -> str:
    if not names or any(not _NAME.match(n) for n in names):
        raise Invalid("Name one or more characters (letters only)")
    if run_sql is None:
        from .bridge import run_sql
    floor = int(time.time() if now is None else now) - max(1, hours) * 3600
    quoted = ",".join(f"'{n}'" for n in names)
    rows = run_sql(
        "SELECT c.name, e.event_type, e.summary, e.created_at FROM companion_events e "
        f"JOIN characters c ON c.guid = e.guid WHERE c.name IN ({quoted}) AND e.created_at >= {floor} "
        "ORDER BY e.created_at DESC LIMIT 400;")
    return render(sentences([(r[0], r[1], r[2], int(r[3])) for r in rows], limit))
