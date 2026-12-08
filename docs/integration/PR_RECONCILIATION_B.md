# PR reconciliation (Lane B): #168, #169, #172, #178, #181

Base: `master` `5848056d56f244ced60cc8bb712dd1ce244ad540` (master merged #184-#206 after the reviewed `734dfcc`).
Method: `git diff master...<branch>` per PR, `git merge-tree --write-tree` against master, and a read of the merged native PRs' code. Evidence level of every verdict: **source inspection + merge dry run + the test commands named below**. Nothing here ran in game. Lanes A, C, D, E, F cover #183, #175/#182, #171/#180, #177, #170/#179/#173/#174/#176.

Classes: **Already** = already implemented on master. **Partial** = partly superseded. **Unique** = unique and valuable. **Conflict** = conflicts and master's version wins. **Obsolete**. **Deferred**.

## Verdict per PR

| PR | Branch | Merge dry run vs master | Verdict | Action |
|---|---|---|---|---|
| #168 Rook research + plugin | `…-oracle-research` | Clean (no conflict) | **Deferred** (parked by directive) | Keep open. Not touched. |
| #172 Oracle core | `…-oracle-core` | Clean | **Deferred** (parked) | Keep open. Not touched. |
| #169 Nexus demand reconcile | `…-nexus` | 2 conflicts (`bridge.py`, `memory.py`) | **Obsolete** (all code already implemented by #184/#203) | Do not merge. Salvage nothing. |
| #178 Nexus lifetime / Complete audit / e2e | `…-nexus2` | 4 conflicts (`bridge.py`, `memory.py`, `CompanionCraft.cpp`, `CompanionLife.cpp`) | **Partial**: 1 unique item, rest superseded or deferred | Unique item salvaged as **#207**. Do not merge #178. |
| #181 Reliability fixes | `…-reliability` | 5 conflicts (`CompanionLeadStrategy.cpp`, `CompanionBotMgr.cpp/.h`, `CompanionLease.cpp/.h`) | **Obsolete** (master #186-#190 implement the same issues with tests) | Do not merge. Regression scenario JSON deferred to Lane C. |

Parked-PR check: #168 and #172 merged together onto master give **375 tests, OK, 10 skipped** (292 master + 83). Both can be reopened later without rebase work.

## #169 file by file

| File | Class | Evidence on master |
|---|---|---|
| `hearthcore/bridge.py` `fetch_order_statuses`, batched held-order read | **Already** | `bridge.py` `fetch_work_order_statuses` (chunked, no row limit, `missing` after a successful query), added by #184 (`e3d102a`). |
| `hearthcore/memory.py` `held_order_ids`, `order_status=` close-only-on-terminal | **Already** | `memory.py:503` `TERMINAL_WORK_ORDER_STATUSES`, `list_open_work_order_intention_ids`, `reconcile_intentions(order_statuses=)` (#184). Parameter name differs (`order_statuses`), so #169's call sites would break. |
| `hearthcore/nexus_demand.py` + `tests/test_nexus_demand.py` | **Obsolete** | Same rules (dedupe, outstanding qty, in-flight supply, recipe eligibility) are native C++ on master: `CompanionDemandReconcileLogic.h` (#203), `CompanionCraftDemandLogic.h` (#185). The Python model was never wired to anything. |
| `tests/test_issue58_order_status_reconcile.py` | **Obsolete** | Covered by `tests/test_issue34_work_order_reconcile.py` (old active order + >40 newer rows, restart). |
| `docs/nexus/FINDINGS_VERIFICATION.md` | **Obsolete** | Findings were written against `734dfcc`; #184/#185/#203 fixed them. See `ISSUE_VERIFICATION.md`. |

## #178 file by file

| File | Class | Evidence / action |
|---|---|---|
| `hearthcore/character_ctl.py` (`complete_work_order` → `admin_closed`), `azeroth-watch/collector.py`, `azeroth-watch/static/app.js`, `tests/test_work_order_complete.py` | **Unique** | Master still writes `status='delivered'` and sets `produced_qty`/`received_qty` (`character_ctl.py:1508-1510`). No `admin_closed` anywhere on master. **Salvaged in #207.** |
| `hearthcore/nexus_provenance.py`, `ops/nexus_audit_orders.py`, `tests/test_nexus_provenance.py` | **Unique** | New read-only classifier and audit. Salvaged in #207. Test adapted to master's `reconcile_intentions(order_statuses=)` and master's rule that a non-delivered terminal status ends as `cancelled` (not `closed`). |
| `CompanionStateMergeLogic.h` (not in #178) | **Unique (found during salvage)** | `WorkOrderStatusRank("admin_closed")` is 0 on master, so a stale `claimed` copy at the same revision could win in the grace window. Fixed in #207 with a g++ test that fails before and passes after. |
| `hearthcore/memory.py`, `hearthcore/bridge.py`, `tests/test_issue58_order_status_reconcile.py`, `hearthcore/nexus_demand.py`, `tests/test_nexus_demand.py` | **Already / Conflict** | Same as #169 rows. |
| `CompanionWorkOrderLogic.h` (`ShouldExpire`, `ExpirySqlWhere`, lifetime policy), `CompanionLife.cpp` expiry UPDATE | **Conflict / Partial** | Master #184: open 48 h (`CompanionWorkOrderLogic.h:28`), claimed 48 h + 24 h idle grace (`:30`, `:164-174`), claim TTL separate from deadline, SQL mirrored in `CompanionLife.cpp:692-705`. Master's policy wins. One idea not on master: a claimed order whose requester already holds delivered bank stock never lapses by clock. Marginal; listed as a decision, not carried. |
| `CompanionLife::GenuineCraftRemaining`, `CompanionCraft.cpp` `ordered` | **Already / Conflict** | #185 `WorkOrderCraftRemaining`/`WorkOrderCraftDemand`, `CompanionCraftDemandLogic.h`, `boundOrderId` claim. |
| `[Auto]` tag, `SyntheticSlots`, `TriggerWorkOrderPulse` changes | **Already / Conflict** | #203 tags optional social orders `[Social]` (`CompanionDemandReconcileLogic.h`, `CompanionLife.cpp:2079`), `quartermaster.py:551` excludes `[Social]` from its cap. Two tag names would conflict. Master's wins. |
| `tests/test_nexus_native_policy.py` | **Obsolete** | Tests #178's own policy. |
| `hearthcore/nexus_project.py`, `tests/test_nexus_project.py`, `experiments/nexus/*.json` (4) | **Deferred** | Synthetic eight-stage equipment-upgrade judge and Crucible scenarios. Depend on the spec in #175 (not on master) and on native events that do not exist (`item_equipped`, `history_recorded`, `order_admin_closed`). Hand to Lane C. They test the evidence rules only, not companion behaviour. |
| `docs/nexus/FINDINGS_VERIFICATION.md`, `WORK_ORDER_LIFECYCLE.md` | **Partial** | Complete-audit and Acer handoff text carried into `docs/nexus/WORK_ORDER_PROVENANCE.md` (#207). The rest describes superseded changes. |

## #181 file by file

| File | Class | Evidence |
|---|---|---|
| `CompanionReadinessLogic.h`, `CompanionLeadStrategy.cpp` (#39, #35) | **Obsolete / Conflict** | Master `CompanionPullReadinessLogic.h` (#188, #189): roster snapshot, exact instance, nearest live healer, `EvaluateHealerTether` (wait → announce → regroup → stall watchdog). Tests `test_issue39_pull_readiness.py`, `test_issue35_healer_readiness.py`. |
| `CompanionUnstuckLogic.h`, `CompanionBotMgr.cpp/.h` (#43) | **Obsolete / Conflict** | Master `CompanionUnstuckLogic.h` (#190), same file name, 2-stage escalation, 3 teleports/hour cap (#181 used 2). `test_issue43_unstuck_recovery.py`. |
| `CompanionLeaseLogic.h`, `CompanionLease.cpp/.h`, `CompanionQuest.cpp/.h`, `Playerbots.cpp` (#28, #29) | **Obsolete / Conflict** | Master `CompanionLeaseLogic.h` (#186), `CompanionQuestCleanupLogic.h` (#187), lease generation + `LastEnded`. `test_issue29_lease_lifecycle.py`, `test_issue28_neutral_quest_cleanup.py`. |
| `tests/test_reliability_{lease,readiness,unstuck}.py` | **Obsolete** | Cover behaviours master tests already cover. |
| `experiments/regression/reg-{28,29,35,39,43}-*.json` | **Deferred** | Crucible scenario definitions labelled NOT EXECUTED. Useful as regression-scenario seeds once #175/#182 land. Hand to Lane C. |
| `docs/reliability/ISSUE_STATUS.md` | **Obsolete** | Superseded by `docs/integration/ISSUE_VERIFICATION.md`. |

## #168, #172 (parked)

| Item | Class |
|---|---|
| `docs/oracle/*`, `integrations/rook/*`, `tests/test_oracle_rook_plugin.py` (#168) | **Deferred**. Clean merge. |
| `hearthcore/oracle/*`, `docs/oracle/*`, `examples/oracle/*`, `tests/test_oracle_*.py` (#172) | **Deferred**. Clean merge. |

## Salvage PRs from this lane

| PR | Content | Tests |
|---|---|---|
| #207 | Operator Close is `admin_closed`, not a delivery; provenance classifier + read-only audit; dashboard labels; `admin_closed` terminal in native merge | 308 tests OK (10 skipped, MySQL). g++ `-Werror` harness fails before / passes after. Header syntax-checked against the gap-filled tree (not the installed server). |

No other salvage PR is warranted: every other unique-looking item is either deferred to Lane C or depends on #175.

## Process notes

- #203 merged with a compile error in `CompanionLife.cpp` (`deliveredQty` vs `receivedQty`), fixed by #205. The pure-logic g++ tests did not catch a wiring error. Native compile is not a merge gate today.
- `ops/sync-monorepo.sh --mirror-cpp` explicit file list does not name `EquipAction.cpp` or `ReleaseSpiritAction.cpp`, both present under `mod-playerbots-companions/`. Lane A owns the fix.
