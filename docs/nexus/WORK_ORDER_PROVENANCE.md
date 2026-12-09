# Work-order provenance: an operator Close is not a delivery

Base: `master` `5848056`. Salvaged from PR #178 (Nexus). Master's #184/#185/#203 already own work-order lifetime, grey/capped production and synthetic-demand handling; this change does not touch them.

## Finding (source, master `5848056`)

`hearthcore/character_ctl.py:1508-1510` (before this change) wrote `status='delivered'` and set `produced_qty` and `received_qty` to the ordered quantity when the dashboard Complete button was pressed. Those are the same fields the native tracker writes only after a verified craft and bank deposit. Every reader (per-crafter `orders_delivered` at `bridge.py:741`, delivered-stock reservations in `CompanionWorkOrderLogic.h`, `distribution.py:166`) therefore treated a click as gameplay.

## Change

| Area | Change | Evidence level |
|---|---|---|
| `character_ctl.complete_work_order` | Writes `status='admin_closed'`, bumps `revision`, leaves `produced_qty`/`received_qty`/`attempt_id` alone, records an `order_admin_close` event | Python unit test (mocked SQL) |
| `hearthcore/nexus_provenance.py` | Read-only classifier: `verified_delivery` / `unverified_delivered` / `admin_closed` / `expired` / `active` | Python unit tests (synthetic rows) |
| `azeroth-watch/collector.py`, `static/app.js` | Board rows carry `provenance`; button reads "Close"; labels say "closed by operator" / "delivered (unverified)" | Source only (no browser run) |
| `ops/nexus_audit_orders.py` | Read-only audit of live rows. Writes nothing | Not run against a database |
| `CompanionStateMergeLogic.h` `WorkOrderStatusRank` | `admin_closed` is terminal (rank 3). Before: rank 0, so a stale local `claimed` copy at the same revision could win inside the async grace window | g++ `-Wall -Wextra -Werror` harness, failing before / passing after; header syntax-checked against the gap-filled tree (not the installed server) |

No table, column or ledger added. `admin_closed` is 12 characters and fits `status varchar(16)`. Master's `memory.py` (#184) already closes an intention on any observed non-active status; `admin_closed` ends as `cancelled`, never `completed`. A test pins that.

## Limits

- Rows closed the old way cannot be told apart from real ones by status. `classify_order` marks a `delivered` row `verified_delivery` only when counters, a claim attempt and a native `work_order` delivery event agree. Missing evidence means "no proof", not "proven fake": routine events roll off.
- Closing a claimed order that already has bank stock for the requester drops that reservation (native reserves claimed/delivered only). Check the bank first.
- The gear-plan "Mark crafted & hide" button writes no order state and was not changed.
- Nothing here ran against a live database, the dashboard in a browser, or a native worldserver.

## Acer handoff

1. `python3 ops/nexus_audit_orders.py --since-days 60` and read the `unverified` list (read-only).
2. After a native rebuild, press Close on a throwaway open order. Confirm `status=admin_closed`, counters unchanged, one `order_admin_close` event, and that the native tracker does not reload it as open/claimed.
