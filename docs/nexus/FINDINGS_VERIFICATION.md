# Nexus findings re-check: #51, #34, #32 (and #58)

Base revision: `734dfcc8a14b7bd96bb37fdf759ace52de3de014`. Original audits used `bfeed54`.
Evidence level: **source inspection** plus **Python unit tests**. No native build, no live server.
Line numbers are for `734dfcc` unless marked "after".

## Summary

| Finding | Status on 734dfcc | Action in this branch |
|---|---|---|
| #34 native cache hides active orders (load latest 40) | **Fixed** in native | none |
| #34 fixed 2-day expiry kills long commitments | **Still applies** | handoff (native) |
| #34/#58 Python `LIMIT 16` view closes old order intentions | **Still applied** | **Fixed here** |
| #34/#58 Quartermaster `LIMIT 30` read | Still applies, low risk | documented only |
| #32 grey/capped recipe filtered before order bonus | **Fixed for gear orders only**; still applies to ordinary orders | pure policy + tests; native handoff |
| #51 demand from rotated template, not real need | **Still applies** | pure reconciler + tests; handoff |
| #51 no dedup of native / Quartermaster / project demand | **Still applies** | pure reconciler + tests |

## #34 — order visibility

- **Fixed (native).** `CompanionLife.cpp:670` says "Load ALL active (open/claimed) orders without truncation". `loadQuery("`status` IN ('open','claimed')", "")` has no `LIMIT`. History is limited to 25 rows (`:735`), and delivered gear/mats stay for 48h (`:738-739`). No 40-row cap was found (`grep` for `> 40`, `resize`, `kMax` found none in order paths).
- **Fixed (race).** The expiry `UPDATE` now runs through `DirectExecute` before the `SELECT` (`:645-660`, comment cites #27).
- **Still applies: fixed 2-day lifetime.** `CompanionLife.cpp:648-660` expires every open/claimed order older than `172800` s by `created_at`. This does not separate claim TTL from work deadline, and ignores progress. Needs native change plus `CompanionWorkOrderLogic.h` tests. Not changed here (cannot compile AzerothCore in cloud).
- **Still applies (Python): `bridge.py:944`** `... WHERE status IN ('open','claimed') ORDER BY id DESC LIMIT 16`. `memory.py:544` (before) `if oid not in open_order_ids:` closed an intention when its order fell outside the 16 newest. **Fixed in this branch:** `fetch_order_statuses()` reads the exact held IDs with no limit; `reconcile_intentions(order_status=...)` closes only on an observed terminal status; unknown IDs stay open. See `tests/test_issue58_order_status_reconcile.py` (20 newer orders, oldest intention stays open).
- **Still applies, low risk:** `quartermaster.py:140` `ORDER BY id DESC LIMIT 30`. It excludes `[Gear]`/`[Mats]` rows and only feeds menu building. A hidden old order may lead to a duplicate request. `reconcile_demand()` now has the exact-outstanding input that fixes this once wired.

## #32 — grey/capped recipes

- **Gear orders: fixed.** `CompanionCraft.cpp:1281` `ordered = CompanionLife::GearCraftRemaining(...)`; the gap filter (`:1285`) and grey filter (`:1290`) are skipped when `ordered` is non-zero; `keepWhenGrey` is set (`:1313`).
- **Ordinary work orders: still applies.** `GearCraftRemaining` only counts `IsGearOrder(story)` rows (`CompanionWorkOrderLogic.h:276`). For ordinary orders the only effect is `+180` rank (`CompanionCraft.cpp:1519`) which comes AFTER the `gapless`/`grey` `continue` at `:1285-1293`. A max-skilled alchemist therefore cannot pick a grey potion for a real open order.
- **This branch:** `nexus_demand.recipe_eligibility()` states the intended policy as pure logic (grey/capped allowed only with verified outstanding quantity; never bypasses learned recipe, skill, reagents; skill leveling unchanged) with tests. The native change is a handoff: pass `OpenOrderRemaining(crafter, product)` into the `ordered` check.

## #51 — demand generation

- **Still applies.** `TriggerWorkOrderPulse` (`CompanionLife.cpp:1847`) keeps `4` open orders (`7` on Craft Night, `:1852`) from the curated `gAutoOrderCatalog` (`:461-480`, level-banded templates). Requirement is "some online guildmate has the profession", not real need or verified recipe.
- **This branch:** `nexus_demand.reconcile_demand()` provides: one need per `(requester, item)`; max-not-sum across sources; exact outstanding order quantity; shared stock and in-flight supply allocated once; reservations subtracted; real before project before synthetic; synthetic capped; cancellation; a `why` string per decision.
- **No second ledger.** The module is pure; `companion_work_orders` stays the only order store.

## Not done / handoff

1. Wire `reconcile_demand` into `quartermaster.apply_quartermaster_plan` (needs live rows; shadow-run first).
2. Native: claim TTL vs deadline (`:648`); ordinary-order grey eligibility (`CompanionCraft.cpp:1285`); `TriggerWorkOrderPulse` demand source. Each needs `CompanionWorkOrderLogic.h` C++17 tests and an installed-revision check.
3. Verify on the installed revision before any runtime claim.


## Update (branch `claude/lucid-planck-kf860k-nexus2`)

The three native items above now have source changes with a C++17 harness and a `-fsyntax-only` check of the two
edited translation units against the pinned tree. They are NOT yet compiled into a worldserver and NOT run.
See [WORK_ORDER_LIFECYCLE.md](WORK_ORDER_LIFECYCLE.md) for what changed, what the dashboard "Complete" audit found,
and the handoff.

| Finding | Now |
|---|---|
| #34 fixed 2-day expiry | Source changed (idle-based policy). Native-unverified. |
| #32 ordinary-order grey/capped | Source changed (`GenuineCraftRemaining`). Native-unverified. |
| #51 template demand | Source changed (`[Auto]` tag, slot cap, real first). Python reconciler still not wired. |
