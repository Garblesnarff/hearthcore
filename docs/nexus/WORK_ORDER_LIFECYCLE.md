# Nexus work-order lifecycle, provenance and the equipment-upgrade experiment

Base: `734dfcc` + PR #169 (`5eafb5f`). Evidence levels are named per item. **Nothing here ran on a live server or a native worldserver.**

## 1. What changed (source) and how it was checked

| Area | Change | Files | Check run |
|---|---|---|---|
| #34 lifetime | The fixed 2-day clock no longer destroys claimed work. Unclaimed: 2 days from creation. Claimed: 7 days idle. Claimed with finished product still in the crafter's bags: 14 days idle. Claimed with bank stock already received: never lapses by clock. | `CompanionWorkOrderLogic.h` (`ShouldExpire`, `ExpirySqlWhere`), `CompanionLife.cpp` expiry `UPDATE` | C++17 `-Wall -Wextra -Werror` harness; the SQL predicate is run in SQLite against the C++ decision on 9 row types (`tests/test_nexus_native_policy.py`); `CompanionLife.cpp` passes `-fsyntax-only` against the pinned tree |
| #32 grey/capped | A verified outstanding quantity on ANY real order (gear, guild stock, buff, hand-made GM order) unlocks grey and capped recipes. Synthetic template orders and Mats orders do not. Skill-up crafting is unchanged. | `GenuineCraftRemaining` in the logic header; `CompanionLife.{h,cpp}`; `CompanionCraft.cpp` (`ordered`, rank bonus stays gear-only) | harness assertions; `-fsyntax-only` on `CompanionCraft.cpp` |
| #51 synthetic demand | Template orders are tagged `[Auto]`. Real demand fills the target first. Synthetic is capped at 2 open and none are created while real demand meets the target. | `IsSyntheticOrder`, `SyntheticSlots`, `TriggerWorkOrderPulse` | harness assertions; `-fsyntax-only` |
| Complete audit | Dashboard "Complete" is now "Close". It writes `status='admin_closed'`, leaves `produced_qty` / `received_qty` / `attempt_id` alone and records an `order_admin_close` event. | `character_ctl.complete_work_order`, `azeroth-watch/collector.py`, `static/app.js` | `tests/test_work_order_complete.py` (updated), `tests/test_nexus_provenance.py` |
| Provenance | `classify_order` labels a row `verified_delivery`, `unverified_delivered`, `admin_closed`, `expired` or `active`. Read-only audit: `python3 ops/nexus_audit_orders.py`. | `hearthcore/nexus_provenance.py`, `ops/nexus_audit_orders.py` | unit tests with synthetic rows |
| Intentions | An order that ends `admin_closed`, `expired` or `cancelled` closes its intention as `closed`, not `completed`, so it never appears in "recent completed". | `hearthcore/memory.py` | `tests/test_nexus_provenance.py` |

No table, column or ledger was added. `admin_closed` is 12 characters and fits `status varchar(16)`.

## 2. The Complete audit (finding)

Before: the button wrote `status='delivered'` and set `produced_qty` and `received_qty` to the ordered quantity. Those are the same fields the native tracker writes only after a verified craft and a verified bank deposit. Every reader therefore treated an operator click as a delivery: the per-crafter `orders_delivered` count (`bridge.py:725`), the delivered-stock reservation (`ReservedBankQty`, `GearForRequester`), the `distribution.py` duplicate check and the "completed" intention.

After: an operator close is its own terminal state with its own event type. The native tracker ignores `admin_closed` (it is neither open, claimed nor delivered), so it credits no crafter, reserves nothing and counts as no delivery.

Known limits:
- Rows closed the OLD way cannot be told apart from real ones by status. `classify_order` calls a `delivered` row `verified_delivery` only when the counters, a recorded claim attempt and a native `work_order` delivery event all agree. Missing evidence means `unverified_delivered`: "no proof", not "proven fake". Routine events are bounded per character and can roll off, so old real rows may also show as unverified. Run the audit and read it as a list to inspect.
- Closing a claimed order that already has bank stock for the requester drops that reservation (native reserves only claimed/delivered). That is the operator's decision. Check the bank first.
- The dashboard's gear-plan button (`plan-complete-btn`, "Mark crafted & hide") only hides a plan row in a local file. It writes no order state. It was not changed.
- A pre-existing `delivered` row written by the old button still counts in `orders_delivered` until its status is corrected. Nothing here rewrites history.

## 3. The equipment-upgrade experiment (synthetic)

`hearthcore/nexus_project.py` judges eight stages from evidence rows: need identified (a measured upgrade), crafter accepted (claimed, with a recorded attempt), materials identified, materials secured, crafted (counter AND a craft event), delivered (verified provenance only), equipped (the requester observed wearing it AFTER delivery), recorded (a factual `gear_upgrade` row with `[verified]`). Negative cases are tested: operator close, legacy delivered row without events, counter without craft event, cancelled demand, expired order, material shortage, item worn before delivery, another character wearing it, an order for another requester, self-crafting.

Crucible scenarios (spec v1, validated and run with the PR #175 synthetic executor, all four `success`):

```
experiments/nexus/nexus-equipment-upgrade-e2e.json
experiments/nexus/nexus-admin-close-not-proof.json
experiments/nexus/nexus-changed-demand-and-stale-order.json
experiments/nexus/nexus-real-demand-before-synthetic.json
```

```bash
git checkout claude/lucid-planck-kf860k-crucible        # PR #175 provides the runner
python3 -m hearthcore.crucible validate <path-to>/experiments/nexus
python3 -m hearthcore.crucible suite   <path-to>/experiments/nexus --out /tmp/crucible
```

A synthetic pass tests the evidence rules and the runner. It says nothing about whether companions behave this way. A native run needs `item_equipped`, `history_recorded` and `order_admin_closed` events that the server does not emit yet (see the Crucible native-events work).

## 4. Not done, and why

| Item | State |
|---|---|
| Wire `reconcile_demand` into the Quartermaster | Not done. It needs live rows and a shadow run first. |
| Recipe-learned check on template demand | Not done. The pulse still requires "an online guildmate has the skill", not "knows this recipe". Needs a native recipe query. |
| Personal financial constraints | Read-only finding: the native spend rules live in `CompanionSpendLogic.h` and gate vendor/repair/train spend. Work orders do not charge the requester. No change made. |
| Long-term profession ambitions | `memory.py` `skill_tier` intentions cover it. No new ambition type was added. |
| Order rows created before this change | They carry no `[Auto]` tag and count as real demand until they lapse (2 days). |
| Full native build | `CompanionLife.cpp` and `CompanionCraft.cpp` pass `-fsyntax-only` with the real flags against the pinned tree (gap-fill stubs present, see the native-build lane). No link, no run. |

## 5. Local Acer handoff

1. Back up `acore_characters`. No migration is needed.
2. `python3 ops/nexus_audit_orders.py --since-days 60` and read the `unverified` list.
3. After a native rebuild: `.companion life order` a gear order, watch it claim, craft and deliver. Confirm one `work_order` event on each side and the row reaching `delivered`.
4. Press the dashboard Close button on a throwaway open order. Confirm `status=admin_closed`, counters unchanged and one `order_admin_close` event.
5. Idle a claimed order for 7 days (or set `updated_at` back in a test DB) and confirm it lapses; confirm one with `received_qty>0` does not.
