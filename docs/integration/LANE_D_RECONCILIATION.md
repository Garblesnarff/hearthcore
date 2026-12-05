# Lane D reconciliation: Atlas (#171, #180 vs master 5848056)

| Item | Status vs master | Action |
|---|---|---|
| #171 microbench (planners) | Partially superseded; `nexus_demand` case invalid | Kept, case removed |
| #171 CANDIDATES/EXPERIMENTS docs | Obsolete after #201/#204 | Replaced by `*_V2.md` |
| #180 `CompanionPerf` profiler | **Conflicting** with merged telemetry and files | Dropped |
| #180 tick/PerfMonitor/host parsers | Unique, valuable | Salvaged, `pmon` Total fix |
| #180 scheduler policy | Unique, unwired | Salvaged as **Deferred**, shadow only |
| #180 step runner | Replaced | New `runs`/`compare` with bootstrap CI and quality guard |
| New | master has `[SlowTickBot]`/`[SlowDuty]` but no parser | `slowlog` parser (censoring noted) |
| New | duty cost split unknown | `[SlowDutyEval]` total/pre/mid/post (syntax-checked only) |

Do not close #171/#180: this PR supersedes them; the owner decides.
Evidence level of this PR: unit tests, syntax check against real build flags with a negative control. **No native run, no gameplay evidence.**
