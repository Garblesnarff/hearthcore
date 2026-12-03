# Atlas experiments v2 (baseline vs candidate, 50 / 100 / 200 bots)

**BLUF:** These are the owner's steps. Nothing here has been run. 50 -> 100 -> 200 are **research milestones, not capacity promises.** Run on a STAGING copy. This repo deploys nothing and the scripts only read `/proc`, the server log and (via `events-tsv`) run a fixed read-only `SELECT`.

Acer limits that shape the design: i5-7400 (4 cores, 4 threads), 7.2 GiB RAM, Docker pinned to cores 2-3. Do not run 200 bots on the live realm. The abort guard stops the measurement window, never the server.

## Arms
- **baseline** = current master build `5848056` (or the installed build, if the owner prefers; record the revision).
- **candidate** = one change at a time (for example, master + one candidate from `CANDIDATES_V2.md`).
Same bot count, same config, same time of day, same seed where a seed exists. Alternate arms (A,B,A,B,A,B). At least **3 repeats per arm**.

## Step 0: config (staging `worldserver.conf`)
`MinRecordUpdateTimeDiff = 0`, `RecordUpdateTimeDiffInterval = 60000`. Optional ranking run only: `AiPlayerbot.PerfMonEnabled = 1` (adds overhead; do not mix with A/B arms).

## Step 1: one window (per arm, per repeat, per N)
```bash
bash ops/atlas/run-window.sh base_n50_r1 runs/ $(pidof worldserver) /path/to/Server.log 600 1200
```
Writes `.host.csv`, `.log`, `.meta.json`, and `.ABORT` if a threshold is crossed. Then, read-only:
```bash
python3 -m hearthcore.atlas events-tsv --since START_EPOCH --until END_EPOCH > runs/base_n50_r1.tsv
```
(`START_EPOCH`/`END_EPOCH` are printed by `run-window.sh`.)

## Step 2: describe the runs in `experiment.json`
```json
{"runs":[{"arm":"baseline","bots":50,"repeat":1,"host_csv":"runs/base_n50_r1.host.csv","ticklog":"runs/base_n50_r1.log","slowlog":"runs/base_n50_r1.log","events_tsv":"runs/base_n50_r1.tsv","aborted":false}]}
```

## Step 3: analyse
```bash
python3 -m hearthcore.atlas runs --experiment experiment.json
python3 -m hearthcore.atlas compare --experiment experiment.json --margin 0.10
python3 -m hearthcore.atlas slowlog --log runs/base_n50_r1.log
```
`compare` reports, per N: CPU core-seconds per bot-hour, median RSS, tick p95/p99/max, slow ticks per bot-hour, plus quality counters. Confidence intervals are percentile bootstrap over **repeats** (not over samples).

## Verdicts
`COST_IMPROVED_QUALITY_NON_INFERIOR`, `COST_IMPROVED_QUALITY_INCONCLUSIVE`, `TRADEOFF_TAIL_WORSE`, `BLOCK_QUALITY_DEGRADED`, `COST_WORSE`, `NO_CONFIRMED_DIFFERENCE`, `INVALID_OR_UNDERPOWERED`. Only the first is a basis for adoption. With fewer than 3 repeats, an aborted run, or no quality data, the verdict is `INVALID_OR_UNDERPOWERED`.

## Abort thresholds (read-only watcher)
Swap-out > 1000 pages; MemAvailable < 500 MB; memory PSI some avg10 > 10%; CPU PSI some avg10 > 85%; last tick p99 > 600 ms; any single tick > 2000 ms. Stop the window, do not raise N.

## Quality guard (gameplay non-inferiority)
Counters per bot-hour from `companion_events` (quest_done, level_up, craft_done, work_order, skill_up, boss_kill, death, wipe) and unstuck log lines. A drop larger than the 10% margin (or more deaths/wipes/stuck) blocks the cost result.

## Before adaptive throttling
Order is fixed: (1) this instrumentation, (2) equivalence proof (`EQUIVALENCE.md`), (3) shadow counters, (4) gameplay A/B on one safe activity. The scheduler policy has no call site today.

## Evidence labels for results
Output of these steps is **NATIVE-MEASUREMENT** of the Acer or staging only. Capacity claims need quality data from the same arm. Fixtures and unit tests are not substitutes.
