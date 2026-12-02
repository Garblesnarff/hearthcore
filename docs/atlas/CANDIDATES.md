# Atlas candidates (research ranking)

Base `734dfcc`. Evidence labels: **measured** (ran here, synthetic input), **source** (read, not measured), **hypothesis**.
No claim here applies to the Acer, to native bot capacity, or to gameplay fidelity. Native numbers need the installed profile in #49.

## What was measured (Python planners only)

`python ops/atlas_microbench.py --repeat 300` on this cloud host (x86_64, Python 3.13, synthetic 38-character roster):

| Case | p50 | p95 |
|---|---|---|
| `compute_supply_report` | 0.29 ms | 0.34 ms |
| `build_eligible_menus` | 0.03 ms | 0.04 ms |
| `_fallback_quartermaster` | 0.02 ms | 0.03 ms |
| `reconcile_demand` (152 demands) | 0.24 ms | 0.26 ms |
| subprocess spawn floor (`true`) | 0.92 ms | 1.16 ms |

**Result:** the pure-Python planners cost well under 1 ms. A single `mysql` client spawn (`bridge.run_sql`, 18 call sites in `bridge.py`) costs at least the spawn floor and is far larger than the planning logic. No behavior-preserving pure-Python optimization is justified by this data, so none was made. The one Atlas-relevant change in this branch avoids a cost: the #58 order-status check reads all held order IDs in ONE batched query per cycle, not one per companion.

## Ranked candidates

| # | Candidate | Evidence | Why / risk | First experiment |
|---|---|---|---|---|
| 1 | Fewer `run_sql` process spawns per cycle (batch or reuse one connection) | measured floor + source (`bridge.py`: 18 call sites; 7 in `fetch_world_context`) | Python side only; keeps native outcomes unchanged. Risk: connection lifetime, timeouts | Count real spawns per `brain-tick` with a wrapper counter on the Mac against a disposable MySQL; compare wall time |
| 2 | Reuse inventory/bank evaluation context (#45) | source only (`CompanionBrain.cpp:166-230`, `CompanionCraft.cpp:727-775`) | Native C++; protections and reservation semantics must be kept. Stale snapshot risk | Add call-count and time instrumentation first, then compare equal-workload runs |
| 3 | Shared pathfinding/detour caching (#49) | source only (`CompanionRoute.cpp:430-544`) | Invalidation and thread ownership unknown | Measure path-call counts per bot-hour in staging |
| 4 | Batched world queries (roster proximity, boss-pair updates) | source only (`CompanionLife.cpp:340-370`, `881-914`) | O(n^2) shape is a hypothesis until profiled | Profile with 38 vs 76 synthetic companions |
| 5 | Event-driven instead of polled updates (dashboard, 15-minute pulse) | hypothesis | Needs a native event source; keep deterministic fallback | Measure dashboard poll cost first (`azeroth-watch/collector.py`) |
| 6 | Adaptive decision frequency | hypothesis | Could change behavior; needs Crucible A/B evidence | Use Crucible baseline/candidate with fixed seed |
| 7 | Planner context/inference size | source (`memory.build_packet` is bounded to about 200-320 tokens) | Model cost, not game-loop cost; inference is already out of loop | Token and cost per plan from `plans` table |
| 8 | Memory allocation | hypothesis | No allocation data exists | Run worldserver under a heap profiler on the Acer |

## Repeatable local experiments

1. Python planners: run `python ops/atlas_microbench.py --repeat 300 --json before.json`, apply the change, run again with `--json after.json`. Compare p50 and p95. Run both on the same idle machine.
2. SQL spawns: wrap `bridge.run_sql` with a counter in a test copy and run `python -m hearthcore brain-tick --shadow` (or the equivalent offline command) against a disposable MySQL (see `ops/test-mysql.sh`). Record calls and wall time.
3. Native (Acer or Mac staging only): follow #49 acceptance. Capture world update tick, DB queue and per-bot memory before any change.

## Limits

Synthetic roster. One host. No native code touched. No capacity claim.

> Native-side cost model, hooks and experiments: see `COST_MODEL.md`, `HOOKS.md`, `EXPERIMENTS.md` in this folder.
