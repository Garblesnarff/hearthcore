"""Work-order provenance: what counts as proof that gameplay happened (Nexus, Issue #34/#27 audit).

The dashboard "Complete" button used to write ``status='delivered'`` and set ``produced_qty`` and
``received_qty`` to the ordered quantity. Those are the same fields the native tracker writes after a
VERIFIED craft and a VERIFIED bank deposit, so an administrative click became indistinguishable from
real gameplay in every reader (outcome counts, reservations, history).

This module is pure and read-only. It adds NO ledger and NO table. The administrative path now writes
the distinct terminal status ``admin_closed`` and leaves the counters alone. This module classifies a
row so readers can tell the cases apart, including legacy rows closed the old way.

Evidence level: unit-tested logic only. Not wired into native code (native ignores ``admin_closed``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

STATUS_ADMIN_CLOSED = "admin_closed"
ADMIN_EVENT_TYPE = "order_admin_close"   # not a milestone type: it is bounded history, never a memory fact

PROV_ACTIVE = "active"
PROV_VERIFIED = "verified_delivery"         # native counters AND a native delivery event agree
PROV_UNVERIFIED = "unverified_delivered"   # status delivered, but no surviving evidence (legacy admin close or rolled-off events)
PROV_ADMIN = "admin_closed"                # operator decision; no gameplay claimed
PROV_EXPIRED = "expired"
PROV_OTHER = "other"

EVENT_SLACK_SEC = 600  # native events are written asynchronously; allow a small window after updated_at


@dataclass(frozen=True)
class OrderProvenance:
    label: str
    counts_as_gameplay: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)


def _i(row: Mapping[str, object], key: str) -> int:
    try:
        return int(row.get(key, 0) or 0)
    except (TypeError, ValueError):
        return 0


def _counter_evidence(order: Mapping[str, object]) -> list[str]:
    """Reasons the native counters are NOT consistent with a verified delivery (empty list = consistent)."""
    problems: list[str] = []
    qty = _i(order, "quantity")
    if qty <= 0:
        problems.append("quantity missing")
    if _i(order, "crafter_guid") <= 0:
        problems.append("no crafter recorded")
    if _i(order, "attempt_id") <= 0:
        problems.append("no claim attempt recorded")
    if _i(order, "produced_qty") < qty:
        problems.append("produced_qty below quantity")
    if _i(order, "received_qty") < qty:
        problems.append("received_qty below quantity")
    return problems


def _delivery_event(order: Mapping[str, object], events: Iterable[Mapping[str, object]]) -> Mapping[str, object] | None:
    """A native 'work_order' delivery event for this requester/crafter pair inside the order's lifetime."""
    requester = _i(order, "requester_guid")
    crafter = _i(order, "crafter_guid")
    start = _i(order, "created_at")
    end = _i(order, "updated_at") + EVENT_SLACK_SEC
    for ev in events:
        if str(ev.get("event_type", "")) != "work_order":
            continue
        guid, partner = _i(ev, "guid"), _i(ev, "partner_guid")
        if {guid, partner} != {requester, crafter}:
            continue
        if "deliver" not in str(ev.get("summary", "")).lower():
            continue
        at = _i(ev, "created_at")
        if start <= at <= end:
            return ev
    return None


def classify_order(
    order: Mapping[str, object],
    events: Sequence[Mapping[str, object]] = (),
) -> OrderProvenance:
    """Classify one ``companion_work_orders`` row.

    ``events`` are ``companion_events`` rows (guid, partner_guid, event_type, summary, created_at).
    Only ``verified_delivery`` counts as gameplay. A ``delivered`` row without surviving native evidence is
    reported as unverified, which means "no proof", not "proven fake": routine events are bounded per
    character and can roll off.
    """
    status = str(order.get("status", ""))
    if status in ("open", "claimed"):
        return OrderProvenance(PROV_ACTIVE, False, ("order still active",))
    if status == STATUS_ADMIN_CLOSED:
        return OrderProvenance(PROV_ADMIN, False, ("closed by an operator; no delivery claimed",))
    if status == "expired":
        return OrderProvenance(PROV_EXPIRED, False, ("order lapsed",))
    if status != "delivered":
        return OrderProvenance(PROV_OTHER, False, (f"status {status!r}",))

    problems = _counter_evidence(order)
    if problems:
        return OrderProvenance(PROV_UNVERIFIED, False, tuple(problems))
    ev = _delivery_event(order, events)
    if ev is None:
        return OrderProvenance(PROV_UNVERIFIED, False, ("counters consistent but no native delivery event found",))
    return OrderProvenance(PROV_VERIFIED, True, ("native counters and delivery event agree",))


def admin_close_event(order: Mapping[str, object], now: int) -> dict[str, object]:
    """The ``companion_events`` row recorded when an operator closes an order. Factual: says what happened."""
    oid = _i(order, "id")
    item = str(order.get("item_name", "") or "item")
    return {
        "guid": _i(order, "requester_guid"),
        "event_type": ADMIN_EVENT_TYPE,
        "summary": f"Work order #{oid} for {item} was closed by an operator (administrative, not a delivery)"[:200],
        "partner_guid": _i(order, "crafter_guid"),
        "zone_id": 0,
        "created_at": int(now),
    }


def audit_orders(
    orders: Sequence[Mapping[str, object]],
    events: Sequence[Mapping[str, object]] = (),
) -> dict[str, object]:
    """Summarise provenance over many rows (read-only audit for the owner; writes nothing)."""
    counts: dict[str, int] = {}
    flagged: list[dict[str, object]] = []
    for o in orders:
        p = classify_order(o, events)
        counts[p.label] = counts.get(p.label, 0) + 1
        if p.label == PROV_UNVERIFIED:
            flagged.append({"id": _i(o, "id"), "reasons": list(p.reasons)})
    return {"counts": counts, "unverified": flagged}


def audit_from_sql(run_sql, *, since_ts: int = 0, limit: int = 500) -> dict[str, object]:
    """Read-only audit over live rows: one SELECT of delivered/admin_closed orders, one of their delivery events.

    ``run_sql(sql) -> list[list[str]]`` is the caller's reader (``hearthcore.bridge.run_sql``). Nothing is written.
    """
    lim = max(1, min(int(limit), 2000))
    since = max(0, int(since_ts))
    cols = ("id", "requester_guid", "crafter_guid", "attempt_id", "item_entry", "quantity", "produced_qty",
            "received_qty", "status", "created_at", "updated_at")
    rows = run_sql(
        f"SELECT {', '.join(cols)} FROM companion_work_orders WHERE status IN ('delivered', 'admin_closed') "
        f"AND updated_at >= {since} ORDER BY id DESC LIMIT {lim};"
    )
    orders = [dict(zip(cols, (int(v) if str(v).lstrip('-').isdigit() else str(v) for v in r))) for r in rows if len(r) >= len(cols)]
    events: list[dict[str, object]] = []
    if orders:
        oldest = min(int(o["created_at"]) for o in orders)
        for r in run_sql(
            "SELECT guid, partner_guid, event_type, summary, created_at FROM companion_events "
            f"WHERE event_type = 'work_order' AND created_at >= {oldest} ORDER BY id DESC LIMIT 5000;"
        ):
            if len(r) >= 5:
                events.append({"guid": int(r[0]), "partner_guid": int(r[1]), "event_type": r[2],
                               "summary": r[3], "created_at": int(r[4])})
    out = audit_orders(orders, events)
    out["rows_checked"] = len(orders)
    out["note"] = ("unverified_delivered means no surviving native evidence (legacy operator Complete or rolled-off "
                   "events). It is not proof of tampering. Read-only; nothing was changed.")
    return out
