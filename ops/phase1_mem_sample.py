#!/usr/bin/env python3
"""#368 Phase 1: 5-second worldserver memory + bot + grid sampler & OLS fitter.

Run right before (or immediately at) a needed worldserver restart (e.g. Build I).
Samples every 5 s from worldserver PID start until all bots are online, then for 60 min:
  - VmRSS, VmSwap, Total (MiB) from /proc/<pid>/status
  - bots_online, humans_online from MySQL acore_characters
  - grids_continent, grids_instance, creatures, gameobjects from Playerbots.log `companion_mem:`

After sampling, fits OLS: total_mib = base + per_grid * grids_total + per_bot * bots_online
across the startup base point (bots=0, grids=0) + all companion_mem checkpoints, and prints
the 3 fitted parameters and residuals.
"""
from __future__ import annotations

import argparse
import csv
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# Same variable as ops/atlas_sample.sh; default is the usual checkout under the current user's home.
PLOG = Path(
    os.getenv("HEARTHCORE_PLAYERBOTS_LOG")
    or Path.home() / "AzerothCore" / "azerothcore-wotlk" / "env" / "dist" / "logs" / "Playerbots.log"
)
MEM_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+companion_mem:.*?"
    r"\bbots=(\d+).*?\bgrids_loaded=(\d+).*?\bgrids_continent=(\d+).*?"
    r"\bgrids_instance=(\d+).*?\bcreatures=(\d+).*?\bgameobjects=(\d+)"
)


def get_ws_pid() -> int | None:
    out = subprocess.run(["pgrep", "-x", "worldserver"], capture_output=True, text=True)
    pids = [int(x) for x in out.stdout.split() if x.isdigit()]
    return pids[0] if pids else None


def read_proc_mem_mib(pid: int) -> tuple[float, float] | None:
    try:
        txt = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
    except OSError:
        return None
    rss_kb = swap_kb = 0
    for ln in txt.splitlines():
        if ln.startswith("VmRSS:"):
            rss_kb = int(ln.split()[1])
        elif ln.startswith("VmSwap:"):
            swap_kb = int(ln.split()[1])
    return rss_kb / 1024.0, swap_kb / 1024.0


def query_online() -> tuple[int, int]:
    sql = (
        "SELECT "
        "COALESCE(SUM(CASE WHEN a.username LIKE 'RNDBOT%' OR a.username IN "
        "('PARTY','PARTY2','GUILD1','GUILD2','GUILD3','GUILD4','DUNGEONLAB') THEN 1 ELSE 0 END), 0), "
        "COALESCE(SUM(CASE WHEN a.username NOT LIKE 'RNDBOT%' AND a.username NOT IN "
        "('PARTY','PARTY2','GUILD1','GUILD2','GUILD3','GUILD4','DUNGEONLAB') THEN 1 ELSE 0 END), 0) "
        "FROM characters c JOIN acore_auth.account a ON a.id=c.account WHERE c.online=1;"
    )
    res = subprocess.run(
        ["docker", "exec", "-i", "ac-database", "sh", "-c",
         'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -N -B acore_characters 2>/dev/null'],
        input=sql + "\n", capture_output=True, text=True,
    )
    parts = res.stdout.strip().split("\t")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return int(parts[0]), int(parts[1])
    return -1, -1


def latest_companion_mem(min_ts_local: str = "") -> dict[str, str] | None:
    if not PLOG.exists():
        return None
    with PLOG.open("rb") as f:
        f.seek(0, 2)
        sz = f.tell()
        f.seek(max(0, sz - 1048576))
        chunk = f.read().replace(b"\x00", b"").decode("utf-8", errors="replace")
    matches = [m for m in MEM_RE.finditer(chunk) if not min_ts_local or m.group(1) >= min_ts_local]
    if not matches:
        return None
    m = matches[-1]
    return {
        "mem_ts": m.group(1),
        "mem_bots": m.group(2),
        "grids_loaded": m.group(3),
        "grids_continent": m.group(4),
        "grids_instance": m.group(5),
        "creatures": m.group(6),
        "gameobjects": m.group(7),
    }


def solve_3x3(A: list[list[float]], b: list[float]) -> list[float]:
    # Gaussian elimination with partial pivoting for 3x3 normal equations
    M = [A[i][:] + [b[i]] for i in range(3)]
    for col in range(3):
        piv = max(range(col, 3), key=lambda r: abs(M[r][col]))
        M[col], M[piv] = M[piv], M[col]
        for r in range(col + 1, 3):
            f = M[r][col] / M[col][col]
            for c in range(col, 4):
                M[r][c] -= f * M[col][c]
    x = [0.0, 0.0, 0.0]
    for i in range(2, -1, -1):
        x[i] = (M[i][3] - sum(M[i][j] * x[j] for j in range(i + 1, 3))) / M[i][i]
    return x


def fit_csv(csv_path: Path) -> None:
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8")))
    # Use: (1) settled base points where bots_online == 0 and grids == 0 (last 3 before bots > 0),
    # plus (2) first sample where each new companion_mem timestamp appears.
    pts: list[tuple[str, float, float, float]] = []  # (label, grids, bots, total_mib)
    seen_mem_ts: set[str] = set()
    zero_pts = [r for r in rows if int(r["bots_online"]) == 0 and float(r["total_mib"]) > 100.0]
    for r in zero_pts[-3:]:
        pts.append((f"startup@{r['elapsed_s']}s", 0.0, 0.0, float(r["total_mib"])))
    for r in rows:
        mts = r["mem_ts"]
        if mts and mts not in seen_mem_ts:
            seen_mem_ts.add(mts)
            g = float(r["grids_continent"]) + float(r["grids_instance"])
            b = float(r["mem_bots"])
            pts.append((f"mem@{mts}", g, b, float(r["total_mib"])))
    if len(pts) < 4:
        print(f"Not enough distinct points ({len(pts)}) for 3-parameter OLS fit.")
        return
    # Normal equations X^T X beta = X^T y for [1, grids, bots]
    X = [[1.0, p[1], p[2]] for p in pts]
    y = [p[3] for p in pts]
    XtX = [[sum(X[k][i] * X[k][j] for k in range(len(pts))) for j in range(3)] for i in range(3)]
    Xty = [sum(X[k][i] * y[k] for k in range(len(pts))) for i in range(3)]
    base, per_grid, per_bot = solve_3x3(XtX, Xty)
    resids = [y[k] - (base + per_grid * X[k][1] + per_bot * X[k][2]) for k in range(len(pts))]
    rmse = math.sqrt(sum(r * r for r in resids) / len(resids))
    print(f"=== OLS Fit ({len(pts)} points): total_mib = base + per_grid * grids + per_bot * bots ===")
    print(f"  base     = {base:.2f} MiB")
    print(f"  per_grid = {per_grid:.3f} MiB/grid")
    print(f"  per_bot  = {per_bot:.2f} MiB/bot")
    print(f"  RMSE     = {rmse:.2f} MiB, max |resid| = {max(abs(r) for r in resids):.2f} MiB")
    for p, r in zip(pts, resids):
        print(f"  {p[0]:24s} grids={p[1]:5.0f} bots={p[2]:3.0f} actual={p[3]:7.1f} resid={r:+6.2f} MiB")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--post-online-min", type=float, default=60.0)
    ap.add_argument("--target-bots", type=int, default=60)
    ap.add_argument("--fit-only", action="store_true")
    args = ap.parse_args()

    if args.fit_only:
        fit_csv(args.out)
        return 0

    args.out.parent.mkdir(parents=True, exist_ok=True)
    # Wait for fresh worldserver PID
    old_pid = get_ws_pid()
    print(f"Waiting for worldserver PID (current={old_pid})...", flush=True)
    t0 = time.time()
    min_ts_local = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t0))
    pid = old_pid
    while pid is None:
        time.sleep(1.0)
        pid = get_ws_pid()
    print(f"Tracking worldserver PID={pid} (min_ts_local={min_ts_local})", flush=True)

    fields = [
        "ts_utc", "elapsed_s", "pid", "rss_mib", "swap_mib", "total_mib",
        "bots_online", "humans_online", "mem_ts", "mem_bots",
        "grids_continent", "grids_instance", "creatures", "gameobjects",
    ]
    all_online_at: float | None = None
    with args.out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        while True:
            now = time.time()
            mem = read_proc_mem_mib(pid)
            if mem is None:
                pid = get_ws_pid()
                if pid is None:
                    time.sleep(args.interval)
                    continue
                mem = read_proc_mem_mib(pid)
                if mem is None:
                    continue
            rss, swap = mem
            bots, humans = query_online()
            cm = latest_companion_mem(min_ts_local) or {}
            w.writerow({
                "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                "elapsed_s": f"{now - t0:.1f}",
                "pid": pid,
                "rss_mib": f"{rss:.2f}",
                "swap_mib": f"{swap:.2f}",
                "total_mib": f"{rss + swap:.2f}",
                "bots_online": bots,
                "humans_online": humans,
                "mem_ts": cm.get("mem_ts", ""),
                "mem_bots": cm.get("mem_bots", ""),
                "grids_continent": cm.get("grids_continent", ""),
                "grids_instance": cm.get("grids_instance", ""),
                "creatures": cm.get("creatures", ""),
                "gameobjects": cm.get("gameobjects", ""),
            })
            f.flush()
            if all_online_at is None and bots >= args.target_bots:
                all_online_at = now
                print(f"All bots online ({bots}) at +{now - t0:.0f}s; continuing for {args.post_online_min:.0f} min...", flush=True)
            if all_online_at is not None and (now - all_online_at) >= args.post_online_min * 60.0:
                break
            time.sleep(args.interval)
    fit_csv(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
