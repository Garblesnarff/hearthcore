# Atlas (#215) adversarial findings

Evidence level: tool tests with SYNTHETIC inputs. Nothing here shows a gameplay or performance gain on a real server.
Each defect was reproduced by a test in `tests/test_atlas_adversarial.py` that FAILS on base `ba8182a` and PASSES now.

| # | Sev | Defect (reproduced) | Fix |
|---|-----|---------------------|-----|
| 1 | High | A run with a missing or partly missing metric could still be graded; omitted metrics were silently skipped. | Plan lists required metrics; partial availability is a problem; `not_evaluated` is shown. |
| 2 | High | Cost and quality comparison accepted 2 repeats. | `ValueError` below 3 repeats; ADOPTION_GRADE needs the predeclared plan. |
| 3 | High | Boss kills were not a quality guard: a candidate that stopped killing bosses could be adopted. | `boss_kills_per_bot_hour` is a "higher is better" guard. |
| 4 | High | An empty or truncated events file gave zero counters (looked like "no events"). | Strict events channel: header + `# atlas-events-end rows=N`; `EventsChannelError`. |
| 5 | High | `run-window.sh` did not stop its sampler on abort, and used `\|\| true`. | Watcher sentinel stops only the sampler; return codes recorded in `atlas-window/2` meta. |
| 6 | High | The abort watcher read the whole server log, so old history could abort a new window. | `--log-offset` / `--log-inode`; rotation or truncation fails closed. |
| 7 | Med | `sample-host.sh` appended to old captures and had no PID identity check. | Exclusive create; comm + start-time check each sample; exit 4/5. |
| 8 | Med | A window could be reused or overwritten. | `run-window.sh` refuses when `<label>.*` exists. |
| 9 | Med | Bot-hours were nominal (bots x wall), not measured. | Presence sampler (`presence-sample`), measured bot-hours, declared-vs-measured check. |
| 10 | Med | Zero baseline gave inf/NaN or hid regressions. | Absolute-margin bootstrap; relative change with zero baseline raises or is `None`. |
| 11 | Med | NaN, inf, bool and str inputs passed into statistics. | `check_finite` rejects them. |

Not solved: no real worldserver was measured. The thresholds in `abort.py` are still proposals for the owner.
Native requirement: `live_positions.json` must be written while the window runs (read from `CompanionBotMgr.cpp`, not run).
