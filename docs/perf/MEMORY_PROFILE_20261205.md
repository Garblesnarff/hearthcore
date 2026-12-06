# Worldserver memory profile and per-bot cost (2026-12-05)

Scope: read-only measurement of the live worldserver (about 77 online characters) and the host. No restarts, builds, config edits, SQL writes, GM commands, or changes under the AzerothCore tree. Samples were taken once a minute for 60 minutes, with one read-only DB query per sample.

Evidence levels used below: **measured** (read directly from /proc, docker, SQL or config files at a stated time), **inferred** (follows from measured facts plus source reading, not tested), **unknown** (could not be measured read-only).

## Summary

- **Footprint.** At 13:08 the worldserver had 1.85 GiB resident and 1.97 GiB swapped, about 3.8 GiB of anonymous memory in total. The mysqld process had 0.31 GiB resident and 0.59 GiB swapped. (measured)
- **Where it sits.** Almost all worldserver memory is private anonymous heap (1.81 GiB resident, 1.94 GiB swapped). Thread stacks and misc add 25 MiB. The binary and shared libraries add about 17 MiB. No map, vmap, mmap or dbc data is file-mapped, so terrain data lives in the malloc heap. (measured for mappings, inferred for the terrain source)
- **Allocator.** Plain glibc malloc. The container's `ldd` shows no jemalloc or tcmalloc, and no such library is mapped in the process. No `MALLOC_*` or `LD_PRELOAD` variables are set in the container. (measured)
- **Swap.** The host's zram device (zstd, 3.6 GiB, priority 100) was 2.9 GiB full. The swap file `/swap.img` (4 GiB, priority -1) held 1.3 GiB. Pages that overflow zram go to disk. That disk swap is the likely source of the I/O stalls seen during the earlier build (inferred; the stall timing itself was not captured). (measured for the sizes)
- **Grid unload.** The build has no `GridUnload` or `GridCleanUpDelay` setting. Continent grids (maps 0 and 1) are unloaded only at shutdown (`MapMgr::UnloadAll`, `World.cpp:1062`). Instance maps unload after `Instance.UnloadDelay`. Continent memory therefore grows with the set of areas visited since startup, not with the online count (upstream commit ee69a569c, #20955, removed runtime grid unloading; verified by the coordinator). The 60-minute sample rose about 50 MiB/hour at constant online count, consistent with this but not proof.
- **Per-bot cost.** The online count did not vary during the sample window (77 throughout), so the per-bot slope cannot be measured from this data. The total footprint divided by 77 gives about 50 MiB per character, but that is an upper bound on the marginal cost, not an estimate. See Estimate for 1000.
- **Bottom line.** For 1000 bots to fit in the host's 7.2 GB alongside the desktop, the marginal worldserver cost would need to be on the order of a few MiB per bot. Nothing measured here shows that. Treat the 1000-bot goal as not reachable on this host with the current architecture until a measured slope says otherwise.

## Breakdown

Source: `/proc/2949425/smaps` parsed by category, read at about 13:08 (sampler's first row). Pid 2949425 is the `worldserver` process. Totals match `VmRSS` (1849.6 MiB) and `VmSwap` (1968.5 MiB) at the same moment.

| Category | Mappings | RSS MiB | Swap MiB |
|---|---:|---:|---:|
| Private anonymous rw (malloc heap, grid and map data, object pools) | 19 | 1808.3 | 1935.9 |
| Small anonymous rw (thread stacks, misc) | 24 | 25.2 | 30.1 |
| Worldserver binary (file) | 5 | 13.8 | 1.4 |
| Shared libraries, code | 20 | 1.6 | 0.0 |
| Shared libraries, data | 80 | 1.0 | 0.8 |
| Stack, vdso, vvar, guard pages | 13 + 4 | 0.0 | 0.0 |
| **Total** | 166 | **1849.9** | **1968.2** |

Notes on the breakdown:

- **Anonymous heap cannot be split further read-only.** Subsystems (terrain, creature templates, Player objects, bot AI) all sit in the same private mappings, and the kernel merges adjacent anonymous regions in `smaps`. The largest merged regions are 1394 MiB (816 MiB resident, 81 MiB swapped), 996 MiB (304 resident, 599 swapped), 876 MiB (222 resident, 594 swapped) and 845 MiB (259 resident, 518 swapped). Three regions hold most of the swapped pages. (measured)
- **Resident versus cold.** The `Referenced` field in `smaps_rollup` was 1.14 GB at 13:07 and 1.53 GB at 13:11, out of about 1.9 GB resident. So most resident pages were touched recently. The cold part is the swapped set. (measured)
- **Fault rates.** Counters at about 13:11 were `majflt` 54635 and `cmajflt` 139813 for the worldserver, `pswpin` 17,595,598 and `pswpout` 37,031,653 host-wide, `pgmajfault` 16,179,916. Per-minute deltas over the sample window are in Samples. (measured at start; deltas below)
- **Threads.** 15 threads in total, all named `worldserver` in `comm`, so they cannot be told apart by name. The config asks for 2 map-update threads (`MapUpdate.Threads = 2`), 2 character DB workers and 2 character sync threads, 2 playerbot DB workers and 2 playerbot sync threads, and 1 login worker and 1 login sync thread. That accounts for 12 threads, plus the main thread and about 2 others. (inferred)
- **Glibc arenas.** Not directly countable read-only (`malloc_info` needs a debugger attach, which I did not do). Upper bounds: the merged anonymous mappings total 4.64 GiB of virtual space, which is about 74 slots of 64 MiB. Glibc caps arenas at 8 times the number of online CPUs, so 16 to 32 on this host depending on how the container counts CPUs. Actual arena count and fragmentation are **unknown**.

The 14 non-main threads are the set described above. The benchmark files in `runtime/benchmarks/` give a comparison point, though the builds differ (see Estimate).

## Samples

Sampler: `/tmp/claude-1000/s/165891144754/scratchpad/sampler.py`, output `/tmp/claude-1000/s/165891144754/scratchpad/mem_samples.csv`. One row per minute, 61 rows from 13:08:08. Columns: timestamp, worldserver pid, RSS MiB, swap MiB, thread count, mysqld RSS MiB, mysqld swap MiB, online characters, distinct (map, zone) among online characters, `io some avg60`.

Window: 13:08:08 to 14:08:14, 61 rows, one per minute. (measured)

| Metric | Start | End | Summary |
|---|---:|---:|---|
| Worldserver RSS + swap (MiB) | 3818 | 3869 | mean 3840, sd 15.6, OLS slope +0.85 MiB/min (about +50 MiB/hour) |
| Worldserver RSS (MiB) | 1849.6 | 1946.2 | rising |
| Worldserver swap (MiB) | 1968.5 | 1922.9 | falling: pages moved back into RSS |
| Mysqld RSS + swap (MiB) | 904 | 904 | flat |
| Online characters | 77 | 77 | constant throughout |
| Distinct (map, zone) online | 24 | 20 to 24 | fluctuates; no monotonic trend |
| Worldserver threads (sampler count) | 14 | 14 | constant |
| `io some avg60` | 0.19 | 0.13 mean, 0.79 max, 0.0 min | low, not a sustained stall |

Fault counters over the window, 13:11:51 to 14:08 (about 56 min). (measured)

- Worldserver major faults: `majflt` 54635 to 65404 (+10,769, about 190 per minute). `cmajflt` 139813 to 219465.
- Host pages swapped in (`pswpin`): +15,015 pages, about 59 MiB. Pages swapped out (`pswpout`): +1,522 pages, about 6 MiB.
- zram used: 2.85 GiB to 2.79 GiB of 3.58 GiB. `/swap.img` used: 1.35 GiB, unchanged.
- `Playerbots.log` grew about 0.44 MB over the window (about 8 KB per minute), so log writes are not a material I/O source.

Reading the samples: at constant online count and constant bot count, the worldserver's total anonymous footprint still rose by about 50 MiB per hour, with the swap-to-RSS shift looking like the cause of the RSS climb. This is consistent with the coverage model (world coverage grows), but a 60-minute window with 24 distinct zones cannot separate that from noise or from slow heap growth. (inferred)

## Config levers

Live values come from `env/dist/etc/worldserver.conf` and `env/dist/etc/modules/playerbots.conf`. Defaults come from the `.conf.dist` files in the same directory. Only values that differ from default are listed as changed. Source citations are `path:line` under `~/AzerothCore/azerothcore-wotlk/`.

| Setting | Live | Default | Expected memory effect | Source |
|---|---|---|---|---|
| `DontCacheRandomMovementPaths` | 0 | 0 | Set to 0 the random-movement path cache is kept per generator (`std::map _preComputedPaths`). The dist comment says the cache "may use up considerable amount of memory", and 1 disables it at a CPU cost. Strongest per-creature memory lever in the code. Whether bots use this generator is not verified. | `env/dist/etc/worldserver.conf.dist:1417-1424`; `src/server/game/Movement/MovementGenerators/RandomMovementGenerator.cpp:248`; `RandomMovementGenerator.h:69` |
| `Instance.UnloadDelay` | 1800000 ms | 1800000 ms | Instance maps stay loaded 30 min after the last player leaves. Matters only if bots run dungeons (`RandomBotJoinLfg = 1`). Floored at `MIN_UNLOAD_DELAY`. | `WorldConfig.cpp:276`; `Map.cpp:2182` |
| Continent grid unload | no key in this build | no key | None. There is no `GridUnload` or `GridCleanUpDelay` in the source or the confs (grep). `UnloadGrid` is reached only through `Map::UnloadAll`, which runs at shutdown (`World.cpp:1062`) or when an instance empties. Continent grids therefore stay resident once loaded. This is the largest open question. | `src/server/game/Maps/Map.cpp:1048-1085`; `src/server/game/Grids/MapGridManager.cpp:49` |
| `PreloadAllNonInstancedMapGrids` | 0 | 0 | 0 loads grids on demand. 1 would preload all grids of maps 0 and 1 at startup, which is the ceiling for continent memory. | `World.cpp:1023`; dist `worldserver.conf.dist:1405-1414` |
| `MapUpdate.Threads` | 2 | 1 | Each extra thread can add a glibc arena. Small effect on memory, mainly CPU. | `WorldConfig.cpp:575`; `worldserver.conf:1330-1334` |
| `Visibility.Distance.Continents` | 70 | 100 | Fewer objects visible per player, so less object churn in the active set. Indirect; grids already loaded stay loaded. | `World.cpp:222-230`; `worldserver.conf:1297` |
| `AiPlayerbot.MinRandomBots` / `MaxRandomBots` | 50 / 50 | 500 / 500 | Population knob. Memory scales with this. The owner will not cut it. | `modules/mod-playerbots/src/PlayerbotAIConfig.cpp:246-247`; `playerbots.conf.dist:89-90` |
| `AiPlayerbot.RandomBotMaps` | 0,1 | 0,1,530,571 | Removes Outland and Northrend from the random-bot map set, so fewer distinct continent grids get touched. | `playerbots.conf.dist:1702` (live value in `playerbots.conf`) |
| `AiPlayerbot.RandomBotConcentrateInPlayerZone` | 1 | 0 | Keeps bots in the zones of real players. Fewer distinct zones, so fewer grids touched. | `playerbots.conf.dist` near line 874 |
| `AiPlayerbot.MinRandomBotTeleportInterval` / `Max...` | 3600 / 18000 s | same | Each teleport can load new grids. Longer intervals slow how fast new grids are touched. Not changed. | `playerbots.conf:1880-1881` |
| `AiPlayerbot.RandomBotsPerInterval` | 25 | 60 | Login pacing. Lower means slower login bursts, which lowers the peak but not the steady state. | `playerbots.conf:1866` (dist value 60) |
| `AiPlayerbot.BotActiveAlone` | 10 (default) | 10 | Limits how many inactive bots run AI. Affects CPU, not the memory a logged-in bot holds. | `modules/mod-playerbots/src/PlayerbotAIConfig.cpp:744` |
| `AiPlayerbot.BotActiveAloneForceWhenInRadius` | 110 | 150 | As above (CPU). | `playerbots.conf:1418` |
| `AiPlayerbot.AddClassAccountPoolSize` | 50 | 50 | Account pool size. Memory effect unknown. | `PlayerbotAIConfig.cpp:647` |
| `PlayerSaveInterval` | 300000 ms | 900000 ms | Not memory. Saves run more often, so more DB writes. | `worldserver.conf:1805` |
| `MapUpdateInterval` | 100 ms | 10 ms | Not memory. Sets tick cadence (CPU and latency). | `worldserver.conf:1327` |

Other live deviations from default that do not affect memory: `CharacterDatabase.WorkerThreads = 2` and `PlayerbotsDatabase.WorkerThreads = 2` (default 1), `Warden.Enabled = 0`, `SOAP.Enabled = 1`, `Compression = 0`. Mysqld: `innodb_buffer_pool_size` is 256 MiB and `max_connections` is 40. (measured)

## Host

| Item | Value | Evidence |
|---|---|---|
| RAM | 7341 MiB total, 4536 used, 1521 free, 1689 buff/cache, 2805 available (snapshot at start) | `free -m` (measured) |
| Swap total | 7766 MiB, 4241 used (zram 3.6 GiB + `/swap.img` 4 GiB) | `/proc/swaps` (measured) |
| zram0 | disksize 3.58 GiB, algorithm `[zstd]`, priority 100 | `/sys/block/zram0` (measured) |
| zram0 `mm_stat` | orig 2.65 GiB, compressed 832 MiB, mem_used 858 MiB, mem_used_max 1.06 GiB, same-pages 442 | `mm_stat` fields, in order: orig, compr, mem_used, limit, max, same, compacted, huge (measured) |
| `/swap.img` | file, priority -1, 1.3 GiB used of 4 GiB | `swapon --show` (measured) |
| zswap | disabled | `/sys/module/zswap/parameters/enabled` = N (measured) |
| `vm.swappiness` | 15 | `/proc/sys/vm/swappiness` (measured) |
| `vm.page-cluster` | 3 | `/proc/sys/vm/page-cluster` (measured) |
| THP | `madvise`; worldserver `AnonHugePages` 0 kB | `/sys/kernel/mm/transparent_hugepage/enabled` (measured) |
| Pressure, io | `some avg60` 0.14 at start; see Samples | `/proc/pressure/io` (measured) |
| Docker memory limits | ac-worldserver, ac-database, ac-authserver: memory 0, memory-swap 0 (no limit) | `docker inspect` (measured) |
| CPU pinning | all three containers `cpuset 2-3`, so worldserver, mysqld and authserver share 2 CPUs | `docker inspect` (measured) |
| Disk | `/` 85 of 107 GB used, 17 GB free, 84 percent | `df` (measured) |

Interpretation:

- The zram device is nearly full (2.9 of 3.6 GiB). Pages that do not fit go to `/swap.img`, and that disk I/O shows up in `io` pressure. Expanding zram would move that overflow back into RAM as compressed pages, but compressed pages still take RAM (858 MiB now for 2.65 GiB of swapped data). (measured and inferred)
- zram priority is above the swap file, so disk swap is used only as overflow, as intended.
- Swappiness of 15 favours keeping anonymous pages in RAM, yet 4.2 GiB is swapped. The swapped pages are mostly cold map data. Cold pages cost I/O only when touched. (inferred)

## Estimate for 1000

Model: worldserver memory = (a) world coverage + (b) per-bot cost.

- **(a) World coverage.** Continent grids are never unloaded at runtime in this build. Upstream commit ee69a569c (#20955, Feb 2025) removed runtime grid unloading, and in this tree `UnloadGrid` is reached only through `UnloadAll` (`Map.cpp:1074-1085`). Grid memory therefore grows as bots visit new grids, and is bounded by full continents 0 and 1 being loaded. That ceiling is the footprint of `PreloadAllNonInstancedMapGrids` for maps 0 and 1, which is not measured here. (source and upstream commit, the commit reference verified by the coordinator)
- **(b) Per-bot cost.** The per-bot marginal cost, on top of coverage.
- **The per-bot slope cannot be separated at a constant online count.** All 61 samples had 77 online, so (a) and (b) are confounded in the window: the +0.85 MiB/min rise is coverage growth, per-bot growth, or heap noise, and the data cannot tell them apart. Any per-bot number I report would be invented.

**What the data supports.**

- At 77 online characters (50 random bots, 27 companions) the total anonymous footprint is 3.8 GiB, about 50 MiB per character. This is an **upper bound** on the per-bot marginal cost, because it assumes coverage and base are zero. It is not a per-bot estimate.
- The benchmark files in `runtime/benchmarks/` give a rough cross-check. The 2026-12-02 and 2026-12-03 runs with 66 to 67 logged-in bots show worldserver RSS means of 2846 MiB and 2541 MiB. The 2026-11-25 run with 62 bots showed 2561 MiB. Those are RSS only, not RSS plus swap, and they come from different builds (`hearthcore_sha` 2dc23c7, 917a554, 5ee45be), so they do not fix the slope. (measured, different builds, weak)
- Across those runs, the same bot count gave RSS 300 MiB apart, so the footprint depends on more than the online count. That fits the grid-ratchet model, but it is not proof.

**What 1000 bots would need.**

- Assumption, not measured: the desktop and other services keep about 2.7 GiB of the 7.2 GiB host RAM, which leaves about 4.5 GiB for worldserver plus mysqld.
- mysqld today is about 0.9 GiB (RSS plus swap). It would grow with more characters, but no slope is available for it either.
- This ignores the coverage ceiling (a), which is unmeasured and could alone exceed the budget. Assuming a base of 1 GiB and no coverage term, the marginal per-bot cost would have to be at most about (4.5 − 1.0 − 0.9) GiB / 1000 ≈ 2.6 MiB per bot. Today's upper bound is about 50 MiB per character, roughly 19 times that. Even with the base set to zero, 50 MiB × 1000 is about 48 GiB.
- Conclusion: 1000 bots on this host are not reachable by tuning alone unless the measured slope is far below the upper bound. The first thing to learn is the true slope and base, then decide between a much cheaper per-bot path, more RAM, or a second process or host.

## Proposed experiments

Ranked by expected gain divided by risk. Each one changes exactly one thing. Each one is gated on the owner being offline or on a restart already scheduled with nobody logged in, per the standing rule that the worldserver is not restarted while people are online.

1. **Sample RSS+swap against cumulative distinct grids (coverage cost).** Highest priority. From server start, record every minute the count of distinct (map, zone, area) that online characters have occupied, cumulatively, alongside worldserver RSS+swap. Fit RSS+swap = a + c × (distinct areas). The slope `c` estimates the cost of full coverage per area, and the intercept with the per-bot term separated gives the per-bot remainder once the bot count varies. Gain: separates coverage from per-bot cost, the question the current data cannot answer. Risk: none, read-only sampling, but it needs the count to vary (bots must visit new areas, which they do). Measure: linear fit with residuals, plus a check against the continent 0 and 1 ceiling. Source of positions to be confirmed: `runtime/` or the dashboard's `live_positions.json` (not verified).
2. **Measure base and slope at a restart already scheduled.** No config change. Start from zero bots, let the playerbot autologin add bots at its pace (`RandomBotsPerInterval` 25 per `RandomBotUpdateInterval` 20 s), and sample worldserver RSS, swap, and thread count every 5 s. Plot RSS+swap against online count. Gain: the first real base and slope. Risk: none, read-only sampling. Measure: linear fit of RSS+swap versus online count with residuals.
2. **`DontCacheRandomMovementPaths = 1`.** One change. Measure RSS+swap and tick p99 over 30 minutes at constant bot count, against the 60-minute baseline in Samples. Expected gain: lower per-creature memory if random-movement paths are a large share, with some CPU cost. Risk: low, one line and reversible. Measure: `ws_rss + ws_swap` delta and `tick p99` from `/api/state`.
3. **Continent grid growth test.** One change: none, observe only. Count `ws_rss + ws_swap` over a 6-hour window while `distinct_map_zone` changes. If the total ratchets with the set of zones visited, grid memory is the big lever and `RandomBotMaps` or `RandomBotConcentrateInPlayerZone` become the next tests. Gain: decides the model. Risk: none, observation only. Measure: slope of memory against cumulative distinct grids.
4. **`MALLOC_ARENA_MAX=2` on the worldserver container.** One change (requires a container recreate, so schedule it). Measure: RSS+swap and thread count after one hour. Expected gain: less arena fragmentation, unknown size. Risk: moderate, lock contention on malloc with 15 threads. Measure: RSS+swap delta and tick p99.
5. **Enlarge zram.** One change (`disksize`), then `mm_stat` and `/proc/swaps`. Expected gain: swap-file overflow (1.3 GiB) moves into RAM as compressed pages, lowering disk I/O and `io` pressure. Risk: low to moderate, because compressed pages use RAM, and the free margin is only about 1.5 GiB. Measure: `pswpout` and `pswpin` per minute, `io some avg60`.
6. **`Instance.UnloadDelay` 1800000 to 300000.** One change. Gain: dungeon memory freed sooner, only if bots run instances. Risk: low. Measure: instance count and RSS after an instance clears.
7. **`MapUpdate.Threads` 2 to 1.** One change. Gain: fewer arenas, CPU cost. Risk: tick latency. Measure: tick p99 and thread count. Low priority.

Not a config change, and not proposed here: more RAM on the host is the only lever that scales to 1000 bots without a measured per-bot cost near the budget above.

## Not measured

- Per-bot slope and base (no variation in online count during the window).
- Heap attribution by subsystem (no malloc introspection read-only).
- Glibc arena count and fragmentation.
- Whether bots use `RandomMovementGenerator`, which governs the path-cache lever.
- Continent grid unload at runtime (only the shutdown path was located).
- Companion bots' memory separately from random bots.
- mysqld slope.

## Update, 2026-12-05 evening: memory against loaded grids

The `[MemCoverage]` log line (#252) has run since 14:32, and a read-only sampler recorded worldserver RSS and swap every minute. The online count stayed at 77 (one sample at 78) from 15:02 to 19:32, so the growth below is map coverage, not more bots.

| Time | Online | Eastern Kingdoms (0) | Kalimdor (1) | Outland (530) | Northrend (571) | Total grids | RSS+swap MiB |
|---|---|---|---|---|---|---|---|
| 14:32 | 68 | 151 | 124 | 37 | 159 | 471 | 3518 |
| 15:32 | 77 | 275 | 213 | 51 | 181 | 720 | 3827 |
| 16:32 | 77 | 287 | 237 | 53 | 181 | 758 | 3882 |
| 17:32 | 77 | 291 | 255 | 57 | 181 | 784 | 3919 |
| 18:32 | 77 | 295 | 269 | 57 | 181 | 802 | 3948 |
| 19:32 | 77 | 296 | 360 | 58 | 181 | 895 | 4067 |

- From 14:32 to 19:32 the server loaded 424 more grids and grew 549 MiB: about **1.3 MiB per loaded grid**. The first hour also included 9 more characters logging in, so this is a rough figure.
- Since grids are never unloaded at runtime (upstream ee69a569c), memory only ratchets up with the area bots have visited.
- Northrend holds 181 grids with nobody there. The transports keep loading their routes (`MotionTransport::UpdatePosition` calls `LoadGrid`).
- The two code levers that follow are an opt-in idle-grid unloader, and transports that do not load grids while nobody is aboard or nearby.

## Config decided on 2026-12-05 (applies at the next restart)

Owner decision: the server is soft-capped at vanilla, Outland and Northrend are not needed for now, and only one or two DKs are wanted for the raid group.

- `playerbots.conf`: `AiPlayerbot.RandomBotMaxLevel = 60` (was 80). No random bot was above 60 when this was set (0 of 620).
- `worldserver.conf`: `CharacterCreating.Disabled.ClassMask = 32` (was 0) stops new Death Knights, including bot-made ones (`RandomPlayerbotFactory` honours it). The 62 existing DK random bots stay.
- Both edits are in the live config on the host (`env/dist/etc`, not tracked in git). The pre-change copies sit next to the run log as `*.pre-cap60`. Neither is active until the worldserver restarts.
