"""Persona ambition layer (prototype): player-level ambitions over existing characters.

Builds ON ``hearthcore.identity.PersonaRegistry`` (stable persona IDs, alt mapping, one active
session per persona). It does not replace or duplicate any of that.

What this module does:
- models a player (persona) with shared preferences and experience, and per-character
  knowledge and goals;
- selects which EXISTING character should serve a player-level ambition (pure, deterministic);
- plans a safe logout/login transition and blocks it when unsafe;
- applies a transition only through ``PersonaRegistry.set_active_session`` so the
  one-active-character invariant stays in SQLite;
- records alt-creation PROPOSALS that need owner approval. No code path here creates a
  character or an account.

Evidence level: synthetic unit tests only. Not wired to the live planner or native server.
Core-protected personas are never switched automatically.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Iterable

MAX_CHARACTERS_PER_PERSONA = 4
PROPOSAL_PENDING = "pending_approval"
PROPOSAL_APPROVED = "approved_not_executed"
PROPOSAL_REJECTED = "rejected"


@dataclass(frozen=True)
class CharacterView:
    slug: str
    guid: int
    class_id: int
    level: int
    realm_id: int = 1
    incarnation: int = 1
    professions: dict[int, int] = field(default_factory=dict)   # skill_id -> value
    knowledge: frozenset[str] = frozenset()                      # character-specific facts
    goals: tuple[str, ...] = ()                                  # character-specific goals
    session_active: bool = False
    active: bool = True


@dataclass(frozen=True)
class Ambition:
    ambition_id: str
    label: str
    needs_skill: int = 0           # profession skill id, 0 = none
    min_skill: int = 0
    needs_class: int = 0           # class id, 0 = any
    min_level: int = 1
    priority: int = 50


@dataclass(frozen=True)
class PlayerModel:
    persona_id: str
    owner_group: str = "guild"
    core_protected: bool = False
    preferences: dict[str, str] = field(default_factory=dict)       # shared by all characters
    shared_knowledge: frozenset[str] = frozenset()                  # player-level experience
    characters: tuple[CharacterView, ...] = ()
    pending_proposals: tuple["AltProposal", ...] = ()

    def active_character(self) -> CharacterView | None:
        act = [c for c in self.characters if c.session_active and c.active]
        return act[0] if len(act) == 1 else None


@dataclass(frozen=True)
class Selection:
    ambition_id: str
    slug: str | None
    scores: dict[str, int]
    why: str


def _fit(c: CharacterView, a: Ambition) -> int | None:
    """Score one character for one ambition, or None when it cannot serve it."""
    if not c.active:
        return None
    if a.needs_class and c.class_id != a.needs_class:
        return None
    if c.level < a.min_level:
        return None
    score = 10
    if a.needs_skill:
        have = c.professions.get(a.needs_skill, 0)
        if have < a.min_skill:
            return None
        score += have // 10
    if a.ambition_id in c.goals:
        score += 25                      # already working toward it
    if c.session_active:
        score += 15                      # switching has a cost; the online character is preferred
    return score


def select_character(model: PlayerModel, ambition: Ambition) -> Selection:
    """Choose among EXISTING characters. Ties break by slug so results are reproducible."""
    scores: dict[str, int] = {}
    for c in model.characters:
        s = _fit(c, ambition)
        if s is not None:
            scores[c.slug] = s
    if not scores:
        return Selection(ambition.ambition_id, None, {}, "no existing character can serve this ambition")
    best = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    return Selection(ambition.ambition_id, best, scores, f"{best} fits best among {len(scores)} eligible")


def knowledge_for(model: PlayerModel, slug: str) -> frozenset[str]:
    """Character facts stay with the character; only player-level experience is shared."""
    for c in model.characters:
        if c.slug == slug:
            return c.knowledge | model.shared_knowledge
    return frozenset()


@dataclass(frozen=True)
class TransitionPlan:
    ok: bool
    target_slug: str
    steps: tuple[str, ...]
    blockers: tuple[str, ...]


def plan_transition(
    model: PlayerModel,
    target_slug: str,
    *,
    in_combat: bool = False,
    in_instance: bool = False,
    in_group_with_core: bool = False,
    automatic: bool = True,
) -> TransitionPlan:
    """Plan logout-then-login. Never produces two active characters.

    Core-protected personas can only be switched by an explicit non-automatic request.
    """
    blockers: list[str] = []
    target = next((c for c in model.characters if c.slug == target_slug), None)
    if target is None:
        return TransitionPlan(False, target_slug, (), ("target_not_mapped_to_persona",))
    if not target.active:
        blockers.append("target_incarnation_inactive")
    active = [c for c in model.characters if c.session_active]
    if len(active) > 1:
        blockers.append("dual_active_session_conflict")
    if model.core_protected and automatic:
        blockers.append("core_protected_requires_owner")
    if in_combat:
        blockers.append("in_combat")
    if in_instance:
        blockers.append("in_instance")
    if in_group_with_core:
        blockers.append("core_group_protection")
    if len(active) == 1 and active[0].slug == target_slug:
        return TransitionPlan(True, target_slug, (), tuple(blockers))   # already active, nothing to do
    if blockers:
        return TransitionPlan(False, target_slug, (), tuple(blockers))
    steps = ([f"logout:{active[0].slug}"] if active else []) + [f"login:{target_slug}"]
    return TransitionPlan(True, target_slug, tuple(steps), ())


def apply_transition(registry: Any, model: PlayerModel, plan: TransitionPlan, *, now_ts: int | None = None) -> dict[str, Any]:
    """Apply a plan through the registry's transactional ``switch`` so the invariant holds.

    Re-checks the plan first. Returns the registry result unchanged on failure.
    """
    if not plan.ok:
        return {"ok": False, "reason": "plan_blocked", "blockers": list(plan.blockers)}
    if not plan.steps:
        return {"ok": True, "noop": True}
    target = next(c for c in model.characters if c.slug == plan.target_slug)
    return registry.set_active_session(
        persona_id=model.persona_id, realm_id=target.realm_id, character_guid=target.guid,
        incarnation=target.incarnation, active=True, switch=True, now_ts=now_ts,
    )


@dataclass(frozen=True)
class AltProposal:
    persona_id: str
    class_id: int
    reason: str
    evidence: tuple[str, ...]
    status: str = PROPOSAL_PENDING
    approver: str = ""
    executed: bool = False          # always False: this module has no executor


def propose_alt(model: PlayerModel, *, class_id: int, reason: str, evidence: Iterable[str] = ()) -> tuple[AltProposal | None, str]:
    """Record a PROPOSAL only. Refuses core-protected personas, duplicates and over-cap."""
    if model.core_protected:
        return None, "core_protected_persona"
    if len(model.characters) + len(model.pending_proposals) >= MAX_CHARACTERS_PER_PERSONA:
        return None, "character_cap_reached"
    if any(p.class_id == class_id and p.status == PROPOSAL_PENDING for p in model.pending_proposals):
        return None, "duplicate_pending_proposal"
    ev = tuple(evidence)
    if not ev:
        return None, "evidence_required"
    return AltProposal(model.persona_id, class_id, reason, ev), "proposed"


def decide_proposal(p: AltProposal, *, approver: str, approve: bool) -> AltProposal:
    """Owner decision. Approval still does not execute anything."""
    if not approver.strip():
        raise ValueError("approver required")
    return replace(p, status=PROPOSAL_APPROVED if approve else PROPOSAL_REJECTED, approver=approver.strip())
