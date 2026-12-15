# Worldserver memory: tools, facts and investigation plan

Status: tools added, nothing installed. The owner installs the timers by hand (see "Install").

## What is known (2026-12-14, production machine, measured by the owner's session)

- Host: 8 GB Ubuntu box. Swap is 3.6 GiB of zram plus a 4 GiB swap file. `vm.swappiness = 15`.
- The `worldserver` process runs inside the docker container `ac-worldserver`. The host sees it in `/proc`.
- Its size grows by about **70 MB per hour** when RSS and swap are counted together.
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
| `ops/mem_report.py` | Reads the CSV. Per worldserver start: first and last total, hours covered, growth in MB per hour (least squares), projected hours until `SwapFree + MemAvailable` reaches a floor (default 512 MiB). `--json`, `--floor-mb`. |
| `ops/mem_alert.sh` | Silent and exit 0 when all is well. Prints one `ALERT` line and exits 1 when `SwapFree` is below `HEARTHCORE_SWAP_FREE_MIN_MB` (default 1024) or the worldserver total is above `HEARTHCORE_WORLD_TOTAL_MAX_MB` (default 5000). |
| `ops/worldserver-daily-restart.sh` | Guarded restart. See below. |
| `ops/systemd/hearthcore-mem-sample.{service,timer}` | Sampler every 10 minutes. |
| `ops/systemd/hearthcore-mem-alert.{service,timer}` | Alert check every 10 minutes. A non-zero exit triggers `hearthcore-failure@.service`, which calls `python3 -m hearthcore.alerts send` (the existing alert sink). |
| `ops/systemd/hearthcore-worldserver-daily-restart.{service,timer}` | Daily at 04:30 local time, `Persistent=false`. |

Environment variables (all optional unless stated):

- `WORLDSERVER_PID`, `WORLDSERVER_NAME` (default `worldserver`): choose the process.
- `HEARTHCORE_MEM_CSV` (default `./runtime/mem_samples.csv`; the unit runs in `%h/hearthcore`).
- `HEARTHCORE_BOTS_ONLINE_CMD`: a command that prints the number of bots online. Empty column if unset.
- `HEARTHCORE_TMP_DIR` (default `/tmp`): directory whose filesystem use is recorded.
- `PROC_ROOT`, `SYS_ROOT`: alternative `/proc` and `/sys` trees. Used by the tests.

Manual use:

```bash
ops/mem_sample.sh --print-only
python3 ops/mem_report.py            # reads runtime/mem_samples.csv
python3 ops/mem_report.py --json --floor-mb 1024
ops/mem_alert.sh; echo "exit=$?"
```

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

1. `HEARTHCORE_HUMANS_ONLINE_CMD` must be set. It is a command that prints the number of human players online. Any number above 0 means refuse.
2. `HEARTHCORE_LAB_RUN_ACTIVE_CMD` must be set. It prints the number of lab runs in progress. Any number above 0 means refuse.
3. A command that fails or prints something that is not a number also means refuse.
4. `HEARTHCORE_WORLD_RESTART_CMD` must be set. There is no default. The script runs it only after both checks print 0.

A refusal prints `REFUSED: <reason>` and exits 0 (not a failure, so no alert). If any variable is unset, the script refuses and says which one. The owner writes the three commands. Example for the restart command: `docker restart ac-worldserver`.

To enable (owner only): set the three variables in `~/hearthcore/.env`, copy `hearthcore-worldserver-daily-restart.{service,timer}` to `~/.config/systemd/user/`, run `daemon-reload`, then `enable --now hearthcore-worldserver-daily-restart.timer`. Test first with `systemctl --user start hearthcore-worldserver-daily-restart.service` at a quiet time and read `journalctl --user -u hearthcore-worldserver-daily-restart.service`.

## Investigation plan

The cause is unknown. Work in this order and record each result in `docs/perf/`.

1. **Bots and loaded grids.** Run the sampler for several days with `HEARTHCORE_BOTS_ONLINE_CMD` set. Compare the growth per hour (`mem_report.py`) at different bot counts, and with and without players loading new areas.
2. **`companion_mem` log line.** A native log line that lists the size of every static container in the companion module. Another worker is writing it. When it lands, compare the sizes at two times several hours apart.
3. **`smaps_rollup` / `pmap -x` diffs.** Take `/proc/<pid>/smaps_rollup` and `pmap -x <pid>` now and 3 hours later (on the host, read only). Find which mappings grew.
4. **If the heap grows:** run a jemalloc profile or heaptrack on a **lab copy**. Never on the live realm.
