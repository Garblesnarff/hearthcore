# Per-issue verification against master `5848056`

Scope: #17, #28, #29, #32, #34, #35, #38, #39, #43, #44, #45, #49, #50, #51, #82, #84.
Method: read the merged PR bodies and the current source (`mod-playerbots-companions/src/Bot/*.h`, `hearthcore/*.py`), then compare each issue's acceptance list with what the code and tests show. **No issue is closed or reopened by this document.**

Evidence vocabulary used below:
- **Unit** = pure C++17 logic compiled with `g++ -Wall -Wextra -Werror` by a Python test, or Python unit test. It proves the rule, not the game.
- **Wired** = the rule is called from the native `.cpp`. Seen in source. Not compiled here against the installed server (the installed source is not in the repo; see PR #183).
- **Live-pilot-reported** = the PR body says a live Acer pilot found or checked it. Not reproducible from the repo.
- **Gameplay evidence**: none unless a live-pilot report is named. Merged PRs and green unit tests are not gameplay evidence.

All 16 issues except #17 are closed on GitHub. All merged PR bodies report an Opus 5.5 High review and `sync-monorepo.sh --scan-only` 0 leaks. None reports a native compile of the installed fork or an in-game run, except where named.

| # | State | Master PR | Logic (file:line) | Tests | Residual gap against acceptance | Gameplay evidence |
|---|---|---|---|---|---|---|
| 17 | **open** | #198, #202, #206 (partial) | `CompanionCoopCorpseLogic.h`; `ReleaseSpiritAction.cpp`, `ReviveFromCorpseAction.cpp` | `test_coop_lfg_corpse_return.py`, `test_phase2.py`, `test_issue20_native_rdf_bridge.py` | All three acceptance boxes open: no repeatable native run with real group and boss kills; no failure/recovery matrix with actual evidence; no baseline vs pilot comparison. Python Phase II tests are fixtures. | **Live-pilot-reported** (#202: Deadmines Opp #4 ghosts at Westfall graveyard). No repeatable run. |
| 28 | closed | #187 | `CompanionQuestCleanupLogic.h:71` `ResolveLeaseLostOutcome`, `:93` `EvaluateTripCleanup` | `test_issue28_neutral_quest_cleanup.py` | None found against the 3 criteria. Stale-cleanup-vs-replacement-lease guarded by generation. | none |
| 29 | closed | #186 | `CompanionLeaseLogic.h:61` `EvaluateMayTry`, `:151` `OnSessionLogout`, `:174` `PruneDests`; hearth-escape cooldown check | `test_issue29_lease_lifecycle.py` | "multi-day soak" is a simulated eviction test, not a real soak. Login/logout hooks wired in `Playerbots.cpp`; installed hook audit not possible from repo. | none |
| 32 | closed | #185 | `CompanionCraftDemandLogic.h` (eligibility classes), `CompanionWorkOrderLogic.h` `WorkOrderCraftRemaining`, `CompanionCraft.cpp` `boundOrderId` | `test_issue32_craft_production.py` | None against acceptance. Wiring in `ChooseRecipe` not run in game; "actual native output" is bound by `outputPerCast`, unit-tested only. | none |
| 34 | closed | #184 | `CompanionWorkOrderLogic.h:27` `MAX_ACTIVE_WORK_ORDERS=64`, `:28-30,:139-174` expiry (open 48 h; claimed 48 h + 24 h idle), `:229` `CanAdmitNewOrder`; `CompanionLife.cpp:692-705` SQL; `bridge.py` `fetch_work_order_statuses`; `memory.py:503` | `test_issue34_work_order_reconcile.py` (old active + >40 newer rows, restart) | None against the 3 boxes. Open question (not a defect): a claimed order whose requester already holds delivered bank stock still expires once it is older than 48 h and idle for more than 24 h (`CompanionWorkOrderLogic.h:164-174`). Python `LIMIT 16`/`30` removed (no match in `hearthcore/*.py`). | none |
| 35 | closed | #189 | `CompanionPullReadinessLogic.h:374` `EvaluateHealerTether`; `CompanionLeadStrategy.cpp` nearest-alive healer | `test_issue35_healer_readiness.py` | LOS/range checked via roster snapshot. Owner "AFK/commands separate from healing readiness" kept per PR text; not separately tested for AFK. Not run with a real group. | none |
| 38 | closed | #191 | `CompanionPullReadinessLogic.h:64` `IsGatherRangeWaived`, `:487` `EvaluateGatherDetourPull` | `test_issue38_gather_detours.py` | The issue asks to regress Gnomeregan with/without a nearby node. Test uses synthetic geometry (ledge/shortcut cases), not the dungeon. | none |
| 39 | closed | #188 | `CompanionPullReadinessLogic.h:129` `EvaluateRosterReadiness` (exact instance, all slots) | `test_issue39_pull_readiness.py` | None against acceptance. "Continue defending engaged group even if not ready" is wired (`EngagedWithGroup`); not run live. | none |
| 43 | closed | #190 | `CompanionUnstuckLogic.h:107` `EvaluateCombatStuck`, `:302` `EvaluateStationaryUnstuck` (2-stage, 3 teleports/hour) | `test_issue43_unstuck_recovery.py` | Boat wait and relog are covered as logic states; no real transport run. | none |
| 44 | closed | #199 | `CompanionRelationshipEvidenceLogic.h:84,:115,:183` proximity / boss kill / wipe | `test_issue44_relationship_evidence.py` | **Open item**: acceptance says "legacy ambiguous data labeled/isolated". No code or test mentions legacy rows (`grep -i legacy` empty in the header and `CompanionLife.cpp`). Existing `runs_together`/`wipes` values from before #199 are still ambiguous. Whether assist and trade events are separated categories was not checked. | none |
| 45 | closed | #201 | `CompanionEvalContextLogic.h:32` `InventoryEvalContext`, `IndexedBankContext`; `CompanionBrain.cpp`, `CompanionCraft.cpp` | `test_issue45_eval_context.py` | Acceptance wants measured call counts/time/allocations in the installed workload and a recorded actual gain. PR reports **3.46x-3.73x** for the pure index path (microbenchmark) only. No installed before/after. | none (microbenchmark) |
| 49 | closed | #204 | `CompanionHotspotOptLogic.h:34` `SelectFirstPassingByScore`; `CompanionCraft.cpp`, `CompanionDuty.cpp` (shared `EvalBankSnapshot`) | `test_issue49_hotspot_optimization.py` | Profile is **before-only**: `SlowTickBot` 123 samples, `duty` 83.9 %, `fish` up to 4,363 ms, `craft` 4,847 ms, `gather` 956 ms (live, `Playerbots.log`). **No after-profile on the same workload**; the 4.30x figure counts expensive-predicate calls in a synthetic test. Per-bot memory, DB queue, navmesh counts not captured. | **Live-pilot-reported (profile only)**; improvement unmeasured |
| 50 | closed | #197 | `CompanionQuestRewardLogic.h:118` `EvaluateQuestRewardUtility` | `test_issue50_quest_reward_utility.py` | None against acceptance. Slot mapping and `CanUseItem` wired in `CompanionQuest.cpp`; not run in game. | none |
| 51 | closed | #203, #205 | `CompanionDemandReconcileLogic.h:55` `EvaluateWorkOrderCandidate`, `:131` `ReconcileGatherDemand`; `CompanionLife.cpp:2079`; `quartermaster.py:551` | `test_issue51_demand_reconcile.py` | "Actual ambitions, consumption, stock deficits" are only approximated by requester held stock + bank stock. Template orders are still created (tagged `[Social]`); no ambition or project input appears in `WorkOrderCandidate` / `GatherDemandInput` (read, not tested). Quartermaster dedups by `item_entry` only. #205 fixed a **compile error** that #203 merged, so no native compile gate caught it. | none |
| 82 | closed | #200 | `CompanionRouteLogic.h:59` `ComputeCreatureDangerWeight`, `:155` `ShouldRefuseUnsafeRoute`; `CompanionRoute.cpp` | `test_issue82_route_avoidance.py` | Refusal thresholds (`uniquePullDanger >= 15.0`, `maxSingleWeight >= 10.0`) are calibrated by the author on synthetic cases, not measured routes. | none |
| 84 | closed | #192 | `CompanionQuestSelectionLogic.h:68` `EvaluateSoloWorkEligibility`, `:142-178` log-slot tiers incl. daily/repeatable; `CompanionQuest.cpp` `LoadEnders` | `test_issue84_quest_selection.py` | None against acceptance. | none |

## Items that look unfinished (candidate follow-ups, none filed)

1. **#17**: still open. Needs a native, repeatable, evidence-backed run. Crucible work (#175/#182) targets this.
2. **#44**: legacy relationship rows are not labeled or isolated.
3. **#49 / #45**: no installed after-measurement. A like-for-like `SlowTickBot`/`SlowDuty` capture after the #201 and #204 build is the missing evidence. Lane D owns the experiment design.
4. **#51**: demand does not read long-term ambitions or projects; only held and bank stock.
5. **Merge gate**: #203 reached master with a compile error (`deliveredQty` vs `receivedQty`, fixed in #205). Pure-logic g++ tests do not compile the `.cpp` wiring.

## Conflict with my earlier reports

- My earlier claim that #34's native expiry was open (`CompanionLife.cpp:648`) is out of date: #184 replaced it. My earlier PR #178 and #181 changes for #34/#32/#51/#35/#39/#43/#28/#29 duplicate master and are classified Obsolete in `PR_RECONCILIATION_B.md`.
