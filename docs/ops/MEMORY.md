# Worldserver memory: tools, facts and investigation plan

Status: tools added, nothing installed. The owner installs the timers by hand (see "Install").

## What is known (2026-12-14, production machine, measured by the owner's session)

- Host: 8 GB Ubuntu box. Swap is 3.6 GiB of zram plus a 4 GiB swap file. `vm.swappiness = 15`.
- The `worldserver` process runs inside the docker container `ac-worldserver`. The host sees it in `/proc`.
- **Baseline:** about **3.65 GiB** (RSS + swap) 15 minutes after a start with 65 bots online. This is the size the server needs, not growth.
- **Growth (corrected 2026-12-15):** about +150 MiB in the first hour (warm-up), then about 44 MiB per hour over the next hour and a half, and about **29 MiB per hour averaged over 26 hours** (roughly 0.7 GiB per day). An earlier figure of 70 MiB per hour was wrong: it compared an RSS-only value just after a start with RSS + swap a day later. These numbers come from few samples; the sampler below gives the real curve.
- Earlier reports recorded RSS only (about 1.9 GiB). They missed 2.5 to 2.7 GiB that the kernel had swapped out.
- After 26 hours the real size was **4.4 GiB** and host swap was **93% full**.
- A restart returns the memory.
- `/tmp` is a tmpfs. Scratch files that agents leave there count as memory.
- The cause of the growth is **not known yet**. See `docs/perf/MEMORY_PROFILE_20261205.md` for the earlier profile.

## How to read the numbers

| Number | Meaning | Trap |
|---|---|---|
| `VmRSS` | Pages of the process that are in RAM now. | Falls when the kernel swaps pages out. It hides growth. |
| `VmSwap` | Pages of the process that sit in swap. | Needed to see the true size. |
| RSS + swap (`total_kb`) | The real size of the process. | Use this number for trends. |
| `MemAvailable` | RAM the kernel can give out without swapping. | Host-wide. |
| `SwapFree` / `SwapTotal` | Free and total swap, host-wide. | Low `SwapFree` is the real danger signal. |
| zram (`zram_orig_kb`, `zram_used_kb`) | Data stored in zram, and the RAM the compressed data uses. Both from `mm_stat`. | zram swap uses RAM. It is not free. |
| tmpfs (`tmp_used_kb`) | Space used on the filesystem that holds `/tmp`. | It is RAM-backed. Clean scratch files. |

## Tools

| File | Job |
|---|---|
| `ops/mem_sample.sh` | Read-only. Appends one CSV row (UTC timestamp, pid, uptime, RSS, swap, total, host memory and swap, zram, tmpfs, bots online). `--print-only` writes nothing. Exit 0 always, also when the process is not found (the row says `no_process`). |
| `ops/mem_report.py` | Reads the CSV. Per worldserver start: first and last total, hours covered, growth in MiB per hour (least squares), projected hours until `SwapFree + MemAvailable` reaches a floor (default 512 MiB). `--json`, `--floor-mib` (all sizes are MiB = kB / 1024; `--floor-mb` still works). |
| `ops/mem_alert.sh` | Silent and exit 0 when all is well. Prints one `ALERT` line when `SwapFree` is below `HEARTHCORE_SWAP_FREE_MIN_MB` (default 1024 MiB), the worldserver total is above `HEARTHCORE_WORLD_TOTAL_MAX_MB` (default 5000 MiB), or the process is found but its size cannot be read (`worldserver size unknown`). See the repeat rule below. |
| `ops/mem_common.sh` | Shared process selection (sourced by the sampler and the alert). |
| `ops/worldserver-daily-restart.sh` | Guarded restart. See below. |
| `ops/systemd/hearthcore-mem-sample.{service,timer}` | Sampler every 10 minutes. |
| `ops/systemd/hearthcore-mem-alert.{service,timer}` | Alert check every 10 minutes. The unit runs the script with `--send`, which passes the ALERT line as `--detail` to `python3 -m hearthcore.alerts send` (the existing alert sink; its CLI accepts `--source`, `--detail`, `--severity`). The unit has no `OnFailure=`, so the generic "Unit failed" alert is not sent as well. |
| `ops/systemd/hearthcore-worldserver-daily-restart.{service,timer}` | Daily at 04:30 local time, `Persistent=false`. |

Environment variables (all optional unless stated):

- `WORLDSERVER_PID`, `WORLDSERVER_NAME` (default `worldserver`): choose the process. When several processes match the name, the one with the highest `VmRSS` is used (the sampler prints `multiple=<n>` to stderr).
- `HEARTHCORE_MEM_ALERT_STATE` (default `./runtime/mem_alert.state`) and `HEARTHCORE_MEM_ALERT_REPEAT_MIN` (default 60): alert repeat rule.
- `HEARTHCORE_MEM_CSV` (default `./runtime/mem_samples.csv`; the unit runs in `%h/hearthcore`).
- `HEARTHCORE_BOTS_ONLINE_CMD`: a command that prints the number of bots online. Empty column if unset.
- `HEARTHCORE_TMP_DIR` (default `/tmp`): directory whose filesystem use is recorded.
- `PROC_ROOT`, `SYS_ROOT`: alternative `/proc` and `/sys` trees. Used by the tests.

Manual use:

```bash
ops/mem_sample.sh --print-only
python3 ops/mem_report.py            # reads runtime/mem_samples.csv
python3 ops/mem_report.py --json --floor-mib 1024
ops/mem_alert.sh; echo "exit=$?"
```

## Alert repeat rule

The alert timer runs every 10 minutes. To avoid a page every 20 minutes, `mem_alert.sh` keeps a state file with the last alert's condition (`swap`, `total`, `unknown`, or a combination) and time. It prints `ALERT` (and sends it with `--send`) only when the condition is new or the last alert for the same condition is older than `HEARTHCORE_MEM_ALERT_REPEAT_MIN` minutes (default 60). Otherwise it prints `suppressed: <line>` and exits 0. When the condition clears it prints one `RECOVERED` line, exits 0 and deletes the state file.

## Install (owner only, manual; the PR installs and enables nothing)

The units are `systemd --user` units, like the other units in `ops/systemd/`.

```bash
mkdir -p ~/.config/systemd/user
cp ops/systemd/hearthcore-mem-sample.* ops/systemd/hearthcore-mem-alert.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now hearthcore-mem-sample.timer hearthcore-mem-alert.timer
systemctl --user list-timers 'hearthcore-mem-*'
```

Optional settings go in `~/hearthcore/.env` (the units read it with `EnvironmentFile=-`). Make sure `hearthcore-failure@.service` is installed, because the alert unit depends on it.

To remove: `systemctl --user disable --now <timer>` and delete the copied files.

## Daily restart and its safety checks

The restart is a stopgap while the growth has no known cause. It is **not** installed by default. Safe by default:

1. `HEARTHCORE_HUMANS_ONLINE_CMD` must be set. It must print the number of **human** players online, and only humans. Bots are online characters too, so a plain count of online characters is wrong and would block the restart forever. The owner supplies this command; the repo does not provide one. Any number above 0 means refuse.
2. `HEARTHCORE_LAB_RUN_ACTIVE_CMD` must be set. It prints the number of lab runs in progress. Any number above 0 means refuse.
3. A command that fails or prints something that is not a number also means refuse.
4. `HEARTHCORE_WORLD_RESTART_CMD` must be set. There is no default. The script runs it only after both checks print 0.

A refusal prints `REFUSED: <reason>` and exits 0 (not a failure, so no alert). A misconfigured setup therefore refuses silently: nothing is restarted and the only trace is the journal. Check with `journalctl --user -u hearthcore-worldserver-daily-restart` after the first 04:30 run. If any variable is unset, the script refuses and says which one. The owner writes the three commands. All three run through `bash -c`. The checks and the restart are not atomic: a player can log in between the check and the restart. Example for the restart command: `docker restart ac-worldserver`.

To enable (owner only): set the three variables in `~/hearthcore/.env`, copy `hearthcore-worldserver-daily-restart.{service,timer}` to `~/.config/systemd/user/`, run `daemon-reload`, then `enable --now hearthcore-worldserver-daily-restart.timer`. Test first with `systemctl --user start hearthcore-worldserver-daily-restart.service` at a quiet time and read `journalctl --user -u hearthcore-worldserver-daily-restart.service`.

## Reading the companion_mem line

Since PR #316 the worldserver writes one line every 10 minutes into `Playerbots.log`:

```
2026-12-15 08:00:00 companion_mem: bots=65 humans=1 maps=6 grids_loaded=210 creatures=9000 gameobjects=4100 mgr_sched=65 ...
```

The first six keys are world counters. The other keys (about 100) are the sizes of the companion containers. All values are unsigned integers. The format comes from `FormatMemStatsLine` in `mod-playerbots-companions/src/Bot/CompanionMemStatsLogic.h`. The time at the start of the line is local time of the log, with no zone.

`ops/companion_mem_report.py` reads these lines (stdlib only), splits them at server restarts and shows which keys grow without bound:

```bash
python3 ops/companion_mem_report.py <Playerbots.log> --mem-csv runtime/mem_samples.csv --log-utc-offset-minutes <minutes> [--since ISO] [--top 15] [--json] [--csv-out FILE]
```

- A key is `GROWING` when the slope is above 0, the last value is above the first, at least 90% of the steps do not go down, there are at least 4 samples, the growth is at least max(3, 1% of the last value) with at least 2 upward steps, the mean of the last third is above the mean of the first third, and the series does not reset (one step down by more than 50%, or a return to within 10% of the minimum after reaching within 10% of the maximum). Other classes: `FLAT`, `BOUNDED`, `TOO_FEW`.
- A restart is detected by a gap of more than 25 minutes (`gap (restart or log hole)`; a gap alone does not prove a restart, the log may simply have a hole), by `bots` falling to a small value while most containers fall to half or less (`drop`), by at least 60% of the containers that were 20 or more (and at least 3 of them) falling to half or less in one step whatever `bots` does (`container_drop`), or by the clock going back (`time_backwards`). The line has no counter, so there is no counter-reset rule. The report prints the rule for each run.
- The memory CSV is UTC (`ts_utc`). The log time has no zone. `--mem-csv` therefore needs `--log-utc-offset-minutes` (for example `-360` for UTC-6). Without it the tool refuses and exits 2. Each log line is paired with the nearest memory sample within 10 minutes. The correlation is printed only with 6 or more aligned points.
- Exit code 2 also means: no `companion_mem:` line in the file.

Sample of the output (synthetic data, generated by running the tool on a made-up log; the real format has about 100 container keys):

```
companion_mem lines: 14 used, 0 malformed (skipped)
runs: 1
== Run 1  2026-12-15 08:00:00 .. 2026-12-15 10:10:00  samples=14  mean bots=65
   start detected by: start
-- top 5 GROWING container keys (by absolute growth; counts, not bytes)
   key                             first     last   growth  per hour  per bot/h  mono
   lease_hist                        100      217      117        54      0.831  1.00
   route_seen                         20       59       39        18      0.277  1.00
   container classes: BOUNDED=1, FLAT=2, GROWING=2
-- world counters
   key               first     last      min      max  hours   slope/h  mono  class
   bots                 65       65       65       65   2.17         0  1.00  FLAT
   humans                1        1        1        1   2.17         0  1.00  FLAT
   maps                  6        6        6        6   2.17         0  1.00  FLAT
   grids_loaded        210      211      210      212   2.17      0.07  0.69  BOUNDED
   creatures          9000     9010     9000     9030   2.17      0.92  0.77  BOUNDED
   gameobjects        4100     4100     4100     4100   2.17         0  1.00  FLAT
-- correlation with worldserver total (RSS + swap, MiB); aligned points=14
   grids_loaded                +0.095
   creatures                   +0.060
   gameobjects                 undefined (no variation)
   bots                        undefined (no variation)
   lease_hist                  +0.999
   route_seen                  +0.999

...
Time zone assumption: Playerbots.log time is UTC-06:00 (-360 min) (as given); the memory CSV is UTC. Nearest memory sample within 10 minutes.
```

Two cautions:

1. **Correlation is not cause.** Two series that both rise over time correlate even when neither drives the other.
2. **Container sizes are element counts, not bytes.** A growing count of small records may explain little memory.

## Investigation plan

The cause is unknown. Work in this order and record each result in `docs/perf/`.

1. **Bots and loaded grids.** Run the sampler for several days with `HEARTHCORE_BOTS_ONLINE_CMD` set. Compare the growth per hour (`mem_report.py`) at different bot counts, and with and without players loading new areas.
2. **`companion_mem` log line.** A native log line that lists the size of every static container in the companion module. Planned: issue #308 item N2. When it lands, compare the sizes at two times several hours apart.
3. **`smaps_rollup` / `pmap -x` diffs.** Take `/proc/<pid>/smaps_rollup` and `pmap -x <pid>` now and 3 hours later (on the host, read only). Find which mappings grew.
4. **If the heap grows:** run a jemalloc profile or heaptrack on a **lab copy**. Never on the live realm.
