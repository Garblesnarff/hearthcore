# Atlas Baseline Sampler (`ops/atlas_sample.sh`)

Read-only host + worldserver sampler for the Engineering North Star (#336 N8).

## Configuration
- `HEARTHCORE_ATLAS_CSV`: output CSV path (default `./runtime/atlas_samples.csv`).
- `HEARTHCORE_SERVER_LOG`: path to `Server.log`. Required for `diff_*` columns; if unset, log-derived columns are left empty.
- `HEARTHCORE_PLAYERBOTS_LOG`: path to `Playerbots.log` (defaults to sibling of `HEARTHCORE_SERVER_LOG` when set).
- `HEARTHCORE_MEM_MAX_AGE_S`: maximum age in seconds of the latest `companion_mem:` line (default `900`). Stale lines leave `bots`/`humans` empty.

## CSV Schema
`ts_utc,status,pid,uptime_s,cpu_pct,rss_kb,swap_kb,total_kb,bots,humans,diff_samples,diff_mean_ms,diff_p95_ms,diff_p99_ms,diff_max_ms`

- `cpu_pct`: **one-core CPU %** over the sampling interval (`(delta_ticks / CLK_TCK) / delta_wall_s * 100`). May exceed `100%` on multi-core hosts. Left empty on the first sample for a PID (never reports a lifetime average).
- `rss_kb`, `swap_kb`, `total_kb`: `VmRSS`, `VmSwap`, and their sum in kB from `/proc/<pid>/status`.
- `diff_samples`, `diff_mean_ms`, `diff_p95_ms`, `diff_p99_ms`, `diff_max_ms`: parsed from complete `Last 500 diffs summary` blocks appended to `Server.log` since the last sample (reads capped at 256 KiB on first sample or log rotation).
- `ops/atlas_report.py` reports **average per bot including fixed server cost (not marginal)** and computes a **marginal step** for each pair of ADJACENT bot-count levels (consecutive in sorted order) and prints every pair. A pair is refused when either level has fewer than `n = 3` samples. The caveat is unconditional: the higher bot-count level coincides with an active lab dungeon run, so this marginal cost includes the lab run's own load and is an upper bound.
