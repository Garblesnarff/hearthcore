"""Nexus demand reconciliation: pure, deterministic logic (Issues #51, #34, #32).

Scope: decide which demands deserve a work order, and whether a recipe may be used for an
existing order. This module holds NO state and writes NO ledger. The existing
``companion_work_orders`` rows stay the only order ledger; callers pass rows in and receive
decisions out. Nothing here talks to MySQL, the native server or a model.

Evidence level: unit-tested logic only. It is not wired into the live Quartermaster or the
native pulse yet (see docs/nexus/FINDINGS_VERIFICATION.md for the handoff).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping

ORIGIN_REAL = "real"            # actual ambition, deficit or approved reserve target
ORIGIN_PROJECT = "project"      # long-term economic project step (still real need)
ORIGIN_SYNTHETIC = "synthetic"  # optional social/flavor activity, never counts as need
_ORIGIN_RANK = {ORIGIN_REAL: 0, ORIGIN_PROJECT: 1, ORIGIN_SYNTHETIC: 2}

ACTIVE_STATUSES = frozenset({"open", "claimed"})
TERMINAL_STATUSES = frozenset({"delivered", "expired", "cancelled", "completed", "admin_closed"})


@dataclass(frozen=True)
class Demand:
    """One claimed need. The same need may arrive from several sources (native, QM, project)."""
    requester_guid: int
    item_entry: int
    quantity: int
    origin: str = ORIGIN_REAL
    source: str = ""
    cancelled: bool = False


@dataclass(frozen=True)
class Decision:
    key: tuple[int, int]            # stable ID: (requester_guid, item_entry)
    origin: str
    action: str                     # "create" | "skip"
    net_quantity: int               # quantity a new order should carry (0 when skip)
    requested: int
    open_order_outstanding: int
    covered_by_stock: int
    covered_by_in_flight: int
    sources: tuple[str, ...]
    why: str


def outstanding_quantity(order: Mapping[str, object]) -> int:
    """Exact quantity still owed on one order row. Terminal orders owe nothing."""
    if str(order.get("status", "")) not in ACTIVE_STATUSES:
        return 0
    qty = int(order.get("quantity", 0) or 0)
    received = int(order.get("received_qty", 0) or 0)
    return max(0, qty - max(0, received))


def reconcile_demand(
    demands: Iterable[Demand],
    orders: Iterable[Mapping[str, object]],
    stock: Mapping[int, int],
    in_flight: Mapping[int, int],
    reserved: Mapping[int, int] | None = None,
    *,
    max_synthetic: int = 0,
) -> list[Decision]:
    """Turn raw demands into at most one decision per (requester, item).

    Rules, in order:
    1. Cancelled demand is dropped. A cancelled source cannot revive a need seen elsewhere.
    2. The same need from several sources is ONE need: quantity is the maximum, not the sum.
    3. Open or claimed orders for the same requester and item already cover their exact
       outstanding quantity.
    4. Item-level stock (minus reservations held for other work) and in-flight supply are
       shared among demands in deterministic order (real, project, synthetic; then key).
       Shared supply is allocated once, never counted twice.
    5. Synthetic demand yields to real demand and is capped by ``max_synthetic`` creations.
    """
    reserved = reserved or {}
    merged: dict[tuple[int, int], dict] = {}
    cancelled_keys: set[tuple[int, int]] = set()
    for d in demands:
        key = (int(d.requester_guid), int(d.item_entry))
        if d.cancelled:
            cancelled_keys.add(key)
            continue
        if int(d.quantity) <= 0:
            continue
        m = merged.setdefault(key, {"qty": 0, "origin": d.origin, "sources": []})
        m["qty"] = max(m["qty"], int(d.quantity))
        if _ORIGIN_RANK.get(d.origin, 9) < _ORIGIN_RANK.get(m["origin"], 9):
            m["origin"] = d.origin       # any real source makes the need real
        if d.source and d.source not in m["sources"]:
            m["sources"].append(d.source)

    covered_by_order: dict[tuple[int, int], int] = {}
    for o in orders:
        key = (int(o.get("requester_guid", 0) or 0), int(o.get("item_entry", 0) or 0))
        covered_by_order[key] = covered_by_order.get(key, 0) + outstanding_quantity(o)

    stock_left = {int(i): max(0, int(stock.get(i, 0)) - max(0, int(reserved.get(i, 0)))) for i in stock}
    flight_left = {int(i): max(0, int(q)) for i, q in in_flight.items()}

    decisions: list[Decision] = []
    synthetic_created = 0
    order = sorted(merged, key=lambda k: (_ORIGIN_RANK.get(merged[k]["origin"], 9), k))
    for key in order:
        m = merged[key]
        item = key[1]
        need = m["qty"]
        have_order = min(need, covered_by_order.get(key, 0))
        need -= have_order
        take_stock = min(need, stock_left.get(item, 0))
        stock_left[item] = stock_left.get(item, 0) - take_stock
        need -= take_stock
        take_flight = min(need, flight_left.get(item, 0))
        flight_left[item] = flight_left.get(item, 0) - take_flight
        need -= take_flight

        action, why = "create", "uncovered need"
        if need <= 0:
            action, why = "skip", "covered by existing orders, stock or in-flight supply"
        elif m["origin"] == ORIGIN_SYNTHETIC:
            if synthetic_created >= max_synthetic:
                action, why = "skip", "synthetic demand capped; real demand has priority"
            else:
                synthetic_created += 1
                why = "optional synthetic social activity (not a verified need)"
        decisions.append(Decision(
            key=key, origin=m["origin"], action=action,
            net_quantity=need if action == "create" else 0, requested=m["qty"],
            open_order_outstanding=have_order, covered_by_stock=take_stock,
            covered_by_in_flight=take_flight, sources=tuple(m["sources"]), why=why,
        ))
    for key in sorted(cancelled_keys - set(merged)):
        decisions.append(Decision(key, ORIGIN_REAL, "skip", 0, 0, 0, 0, 0, (), "demand cancelled"))
    return decisions


@dataclass(frozen=True)
class RecipeCheck:
    eligible: bool
    reason: str
    purpose: str = ""    # "work_order" | "skill_advancement" | ""


def recipe_eligibility(
    *,
    recipe_known: bool,
    skill_value: int,
    recipe_min_skill: int,
    recipe_grey_at: int,
    skill_cap: int,
    order_outstanding: int,
    reagents_available: bool,
) -> RecipeCheck:
    """May this crafter use this recipe now? (Issue #32)

    A grey or capped recipe is eligible only for verified outstanding demand. Skill
    advancement never uses a grey or capped recipe. Unlearned recipes and missing skill or
    reagents are never bypassed, so production cannot run without a real order.
    """
    if not recipe_known:
        return RecipeCheck(False, "recipe not learned")
    if skill_value < recipe_min_skill:
        return RecipeCheck(False, "skill below recipe requirement")
    if not reagents_available:
        return RecipeCheck(False, "legal reagents unavailable")
    if order_outstanding > 0:
        return RecipeCheck(True, "verified outstanding order quantity", "work_order")
    if skill_value >= skill_cap:
        return RecipeCheck(False, "skill capped and no verified demand")
    if skill_value >= recipe_grey_at:
        return RecipeCheck(False, "recipe is grey and no verified demand")
    return RecipeCheck(True, "skill advancement", "skill_advancement")


@dataclass(frozen=True)
class Fulfillment:
    complete: bool
    reason: str
    evidence: dict = field(default_factory=dict)


def fulfillment_evidence(order: Mapping[str, object], equipped_items: Iterable[int]) -> Fulfillment:
    """Judge legitimate fulfillment of a gear order from recorded counters and observed state.

    Complete only when received quantity covers the order AND the requester is observed
    wearing the item. Status text alone is not evidence.
    """
    qty = int(order.get("quantity", 0) or 0)
    produced = int(order.get("produced_qty", 0) or 0)
    received = int(order.get("received_qty", 0) or 0)
    item = int(order.get("item_entry", 0) or 0)
    ev = {"quantity": qty, "produced": produced, "received": received}
    if str(order.get("status", "")) == "cancelled":
        return Fulfillment(False, "order cancelled", ev)
    if produced < qty:
        return Fulfillment(False, "not fully produced", ev)
    if received < qty:
        return Fulfillment(False, "produced but not received by requester", ev)
    if item not in set(int(i) for i in equipped_items):
        return Fulfillment(False, "received but not observed equipped", ev)
    return Fulfillment(True, "produced, received and equipped", ev)
