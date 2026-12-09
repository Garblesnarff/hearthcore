"""Failure classification and bounded recovery (offline design, mirrors native names).

Classes come from evidence that exists on master today (log lines in
CompanionLeadStrategy.cpp / CompanionBotMgr.cpp / CompanionBrain.cpp and the
lifecycle outcome_reason strings in CompanionCoopLifecycleLogic.h). Each class
maps to one *bounded* recovery primitive: a fixed retry budget and a backoff,
after which the run falls back to stock behaviour. No primitive teleports to a
boss, skips an encounter or changes loot.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Ordered: first match wins. Each entry: (class, predicate over a normalized event).
UNREACHABLE = "nav_unreachable"
STALL = "stall_no_progress"
WIPE_PACK = "wipe_oversized_pull"
WIPE_BOSS = "wipe_boss"
WIPE_OTHER = "wipe_unclassified"
DOOR = "progress_blocked_door"
ENTRY = "entry_timeout"
COMBAT_STUCK = "combat_stuck"
PRIOR_CONTRADICTED = "prior_contradicted"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Recovery:
    primitive: str
    max_attempts: int
    backoff_s: int
    then: str  # what happens when the budget is spent


RECOVERY: dict[str, Recovery] = {
    UNREACHABLE: Recovery("mark_edge_blocked_and_replan", 2, 0, "stock_navigation"),
    STALL: Recovery("drop_current_prior_leg_and_explore", 1, 30, "lifecycle_watchdog"),
    WIPE_PACK: Recovery("careful_pull_next_similar_pack", 2, 30, "lifecycle_wipe_limit"),
    WIPE_BOSS: Recovery("full_rest_then_retry", 1, 60, "lifecycle_wipe_limit"),
    WIPE_OTHER: Recovery("full_rest_then_retry", 1, 60, "lifecycle_wipe_limit"),
    DOOR: Recovery("seek_known_lever_else_explore", 1, 0, "stock_navigation"),
    ENTRY: Recovery("none", 0, 0, "lifecycle_abort"),
    COMBAT_STUCK: Recovery("existing_combat_unstuck", 0, 0, "existing_watchdog"),
    PRIOR_CONTRADICTED: Recovery("disable_priors_for_attempt", 1, 0, "stock_navigation"),
    UNKNOWN: Recovery("none", 0, 0, "stock_behaviour"),
}

LIFECYCLE_REASONS = {
    "run_stalled": STALL,
    "wipe_limit_exceeded": WIPE_OTHER,
    "wipe_recovery_timeout": WIPE_OTHER,
    "entry_timeout": ENTRY,
}


def classify(ev: dict[str, Any]) -> str:
    t = ev.get("type")
    if t in ("unreachable", "unreachable_target"):
        return UNREACHABLE
    if t == "landmark_missing":
        return PRIOR_CONTRADICTED
    if t == "door_locked":
        return DOOR
    if t == "combat_stuck":
        return COMBAT_STUCK
    if t == "wipe":
        if ev.get("boss"):
            return WIPE_BOSS
        attackers = ev.get("attackers")
        size = ev.get("pack")
        if (attackers is not None and attackers >= 4) or (size is not None and size >= 4):
            return WIPE_PACK
        return WIPE_OTHER
    if t == "outcome":
        return LIFECYCLE_REASONS.get(str(ev.get("reason", "")).split(":")[0], UNKNOWN)
    return UNKNOWN


class RecoveryBudget:
    """Per-attempt counter. Deterministic; the caller passes time."""

    def __init__(self):
        self.used: dict[str, int] = {}
        self.until: dict[str, float] = {}

    def allow(self, cls: str, now: float) -> bool:
        rec = RECOVERY.get(cls, RECOVERY[UNKNOWN])
        if self.used.get(cls, 0) >= rec.max_attempts:
            return False
        if now < self.until.get(cls, -1.0):
            return False
        self.used[cls] = self.used.get(cls, 0) + 1
        self.until[cls] = now + rec.backoff_s
        return True


def summarize(events: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for ev in events:
        c = classify(ev)
        if c != UNKNOWN:
            out[c] = out.get(c, 0) + 1
    return dict(sorted(out.items()))
