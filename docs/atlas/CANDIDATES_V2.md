# Atlas candidates v2 (ranking after master 5848056)

**BLUF:** Master already shipped the two biggest source-derived wins: #204 (duty/fish/gather hotspots) and #201 (per-evaluation inventory and bank context). The next step is **measurement, not new optimisation.** No ranked item below has a measured native effect. Nothing here applies to the Acer until the experiment in `EXPERIMENTS_V2.md` runs.

Evidence labels: **MEASURED-LIVE** (owner's own live log, quoted in a merged PR; not reproduced here), **SOURCE-EVIDENCE**, **MICROBENCHMARK** (isolated program), **HYPOTHESIS**. A merged PR, a passing unit test or a clean compile is **not** gameplay evidence.

## 1. What is measured, and what is only hypothesised

| Statement | Label | Source | Limit |
|---|---|---|---|
| Duty was 83.9% of all `[SlowTickBot]` time (126,936 of 151,338 ms) | MEASURED-LIVE | #204 commit text (owner's live `Playerbots.log`) | **Censored.** Slow lines only exist for ticks >= 200 ms. This is a share of the slow tail, not of CPU. |
| Fish spikes up to 4,363 ms; gather up to 956 ms; five 202-237 ms pure-CPU spikes on one bot every 30 s | MEASURED-LIVE | #204 commit text | One log, one bot set. Raw log is not in the repo. |
| #204 fish/gather selection: 4.30x fewer expensive predicate calls, identical winners | MICROBENCHMARK | #204 `CompanionHotspotOptLogic.h` tests | Synthetic input. Not a server number. |
| #201 pure lookup path 3.46x-3.73x faster | MICROBENCHMARK | #201 tests | Pure lookup only; excludes mutex and DB cost. |
| Python planners < 0.4 ms; one `mysql` spawn ~1-4 ms | MICROBENCHMARK | `ops/atlas_microbench.py` (re-run here: spawn floor p50 ~4 ms on this VM) | Not a bottleneck. |
| Aura triggers rescan all aura types by name (A1); triggers polled every evaluation (A2); values recomputed per `Get()` (A3); string-keyed value lookup (A4) | SOURCE-EVIDENCE | `COST_MODEL.md` rows A1-A4 | **No share of CPU is known.** |
| `CompanionLife::ReloadAll` loads `companion_events` with an unbounded `ORDER BY` | SOURCE-EVIDENCE | Lane D read of `CompanionLife.cpp` | Cost unmeasured. Candidate only. |
| Adaptive scheduling would skip X% of evaluations | HYPOTHESIS | none | Policy is shadow-only and has no call site. |

## 2. Ranking (expected value x safety, after #204/#201)

| Rank | Candidate | Status | Why this rank | Gate before any code change |
|---|---|---|---|---|
| 1 | **Re-measure after #204/#201** with the new `[SlowDutyEval]` split (pre/mid/post) and the A/B protocol | Ready (tooling in this PR) | Master's fixes have no after-data. The remaining duty cost may be in `pre` or `post` phases, not in craft/fish/gather. | Run `EXPERIMENTS_V2.md` Experiment 1. |
| 2 | Upstream `PerfMonitor` ranking (`AiPlayerbot.PerfMonEnabled=1`) at fixed N | Ready, config only | Only way to get a CPU share (not a tail share) for A1-A4. | Use for ranking only; PerfMonitor has its own overhead. |
| 3 | Block-time of synchronous SQL on the world thread (B1) | Instrument first | Tail events hide in mean tick. | `time.update` p99/max vs reload timestamps; `MinRecordUpdateTimeDiff=0`. |
| 4 | `companion_events` bounded load (new) | Candidate | Cheap and local, but cost unknown. | Measure reload wall time first. |
| 5 | Aura-name cache (A1), trigger-map reuse (A2) | Upstream patch | Needs behaviour-identical proof. | `CompanionEquivalence.h` harness + PerfMonitor rows. |
| 6 | Shared per-group observation | Deferred | Belongs with Lane E blackboard; must keep per-bot LOS. | Equivalence harness + gameplay A/B. |
| 7 | Adaptive evaluation cadence (`CompanionSchedPolicy.h`) | **Deferred** | Highest saving, highest fidelity risk. | Instrumentation, shadow counters and equivalence must all exist first. Never in combat/dungeon without real gameplay evidence. |

Rule kept from the directive: no item may reduce cost by making bots less competent. The A/B comparison blocks a cost win when the quality guard fails (`BLOCK_QUALITY_DEGRADED`).

## 3. What was dropped from #171/#180 and why

| Dropped | Reason |
|---|---|
| `CompanionPerf` scope profiler and its hooks | Competes with master's `[SlowTickBot]`/`[SlowDuty]` telemetry; hooks touch files master has since changed. |
| `nexus_demand` microbenchmark case | Module does not exist on master. |
| Scope-based `perf-report`, `steps` subcommands | Replaced by `slowlog`, `runs`, `compare`, `quality`, `abort-check`. |

Kept and re-tested: tick/PerfMonitor/host parsers, shadow scheduler policy (Deferred), plus new `slowlog`, `compare`, `quality`, `abort`, equivalence harness, `[SlowDutyEval]` timer.
