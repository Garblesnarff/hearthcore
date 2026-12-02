"""Nexus economic project: an equipment upgrade followed from need to equipped item (pure logic).

One project is the chain  need -> accepted -> materials identified -> materials secured -> crafted ->
delivered -> equipped -> recorded.  Each stage is judged ONLY from observed evidence rows. A status
flag, an operator close, or a counter without a matching event never advances a stage past what
the evidence supports. No ledger, no database, no model call: the existing ``companion_work_orders``,
``companion_events`` and observed equipment stay the only sources of truth.

Evidence level: deterministic unit-tested logic and a synthetic Crucible scenario. Not native.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

from .nexus_provenance import PROV_VERIFIED, classify_order

STAGES = (
    "need_identified",
    "crafter_accepted",
    "materials_identified",
    "materials_secured",
    "crafted",
    "delivered",
    "equipped",
    "recorded",
)
DONE, PENDING, INVALID, BLOCKED = "done", "pending", "invalid", "blocked"


@dataclass(frozen=True)
class Stage:
    name: str
    state: str
    reason: str


@dataclass(frozen=True)
class ProjectResult:
    stages: tuple[Stage, ...]
    complete: bool
    outcome: str                  # complete | in_progress | invalid | cancelled | stale
    history_row: dict | None = None   # factual companion_events row, only when complete
    notes: tuple[str, ...] = field(default_factory=tuple)

    def stage(self, name: str) -> Stage:
        return next(s for s in self.stages if s.name == name)


def _i(m: Mapping[str, object], k: str) -> int:
    try:
        return int(m.get(k, 0) or 0)
    except (TypeError, ValueError):
        return 0


def evaluate_project(
    *,
    need: Mapping[str, object],
    order: Mapping[str, object] | None,
    materials: Sequence[Mapping[str, object]],
    events: Sequence[Mapping[str, object]],
    equipment_observations: Sequence[Mapping[str, object]],
    demand_cancelled: bool = False,
    now: int = 0,
) -> ProjectResult:
    """Judge a project from evidence.

    need: requester_guid, slot, item_entry (the wanted item), upgrade (True when it beats what is worn or fills an
          empty slot), observed_at.
    order: a companion_work_orders row (or None before one exists).
    materials: [{item, required, secured}] where ``secured`` counts only stock/received/gathered quantities that were
          observed (never an operator decision).
    events: companion_events rows (native craft_done / work_order delivery events).
    equipment_observations: [{guid, item_entry, observed_at}] of what a character was seen wearing.
    """
    st: dict[str, tuple[str, str]] = {}
    notes: list[str] = []
    item = _i(need, "item_entry")
    requester = _i(need, "requester_guid")

    # 1 need
    if demand_cancelled:
        for n in STAGES:
            st[n] = (BLOCKED, "demand cancelled")
        st["need_identified"] = (DONE if need.get("upgrade") else PENDING, "need was identified, then cancelled")
        return _result(st, "cancelled", None, ("demand cancelled; nothing further counts",))
    if not need.get("upgrade"):
        st["need_identified"] = (INVALID, "no measured upgrade: item does not beat what is worn")
        return _finish(st, "invalid", None, ["no legitimate need"])
    st["need_identified"] = (DONE, "upgrade over observed equipment")

    # 2 accepted
    if order is None:
        st["crafter_accepted"] = (PENDING, "no work order yet")
        return _finish(st, "in_progress", None, notes)
    status = str(order.get("status", ""))
    if status in ("expired", "cancelled"):
        st["crafter_accepted"] = (BLOCKED, f"order {status}")
        return _finish(st, "stale", None, [f"order {status}: project cannot continue without a new order"])
    if status == "admin_closed":
        st["crafter_accepted"] = (INVALID, "order closed by an operator; this is not gameplay")
        return _finish(st, "invalid", None, ["admin close is not proof of crafting, delivery or equipping"])
    if _i(order, "requester_guid") != requester or _i(order, "item_entry") != item:
        st["crafter_accepted"] = (INVALID, "order does not match the need")
        return _finish(st, "invalid", None, notes)
    if _i(order, "crafter_guid") > 0 and _i(order, "attempt_id") > 0 and _i(order, "crafter_guid") != requester:
        st["crafter_accepted"] = (DONE, "claimed with a recorded attempt")
    else:
        st["crafter_accepted"] = (PENDING, "order open, not claimed")
        return _finish(st, "in_progress", None, notes)

    # 3 materials identified
    if not materials:
        st["materials_identified"] = (PENDING, "no material list yet")
        return _finish(st, "in_progress", None, notes)
    st["materials_identified"] = (DONE, f"{len(materials)} material line(s)")

    # 4 materials secured
    short = [m for m in materials if _i(m, "secured") < _i(m, "required")]
    if short:
        st["materials_secured"] = (PENDING, "short: " + ", ".join(str(m.get("item")) for m in short))
        return _finish(st, "in_progress", None, notes)
    st["materials_secured"] = (DONE, "all materials observed secured")

    # 5 crafted: counters AND a native craft event by the crafter after the claim
    crafter = _i(order, "crafter_guid")
    qty = _i(order, "quantity")
    craft_ev = [e for e in events if str(e.get("event_type")) == "craft_done" and _i(e, "guid") == crafter
                and _i(e, "created_at") >= _i(order, "created_at")]
    if _i(order, "produced_qty") < qty:
        st["crafted"] = (PENDING, "produced_qty below quantity")
        return _finish(st, "in_progress", None, notes)
    if not craft_ev:
        st["crafted"] = (PENDING, "counter says produced but no craft event observed")
        return _finish(st, "in_progress", None, notes)
    st["crafted"] = (DONE, "produced_qty met and craft event observed")

    # 6 delivered: only verified provenance counts
    prov = classify_order(order, events)
    if prov.label != PROV_VERIFIED:
        st["delivered"] = (PENDING, f"not a verified delivery ({prov.label}: {'; '.join(prov.reasons)})")
        return _finish(st, "in_progress", None, notes)
    delivered_at = _i(order, "updated_at")
    st["delivered"] = (DONE, "native counters and delivery event agree")

    # 7 equipped: observed AFTER delivery, by the requester
    worn = [o for o in equipment_observations if _i(o, "guid") == requester and _i(o, "item_entry") == item]
    after = [o for o in worn if _i(o, "observed_at") >= delivered_at]
    if not worn:
        st["equipped"] = (PENDING, "requester not observed wearing the item")
        return _finish(st, "in_progress", None, notes)
    if not after:
        st["equipped"] = (INVALID, "item observed worn only BEFORE delivery; that is not this upgrade")
        return _finish(st, "invalid", None, ["equip observation predates delivery"])
    st["equipped"] = (DONE, "requester observed wearing the delivered item")

    # 8 recorded: a factual history row, written only now
    row = {
        "guid": requester,
        "event_type": "gear_upgrade",
        "summary": f"Wore a crafted upgrade (order #{_i(order, 'id')}) delivered by guild crafter [verified]"[:200],
        "partner_guid": crafter,
        "zone_id": 0,
        "created_at": int(now),
    }
    st["recorded"] = (DONE, "factual history row prepared with verified provenance")
    return _finish(st, "complete", row, notes)


def _finish(st: dict[str, tuple[str, str]], outcome: str, row: dict | None, notes: Iterable[str]) -> ProjectResult:
    return _result(st, outcome, row, tuple(notes))


def _result(st: dict[str, tuple[str, str]], outcome: str, row: dict | None, notes: tuple[str, ...]) -> ProjectResult:
    stages = []
    for n in STAGES:
        state, reason = st.get(n, (PENDING, "not reached"))
        stages.append(Stage(n, state, reason))
    return ProjectResult(tuple(stages), outcome == "complete", outcome, row, notes)
