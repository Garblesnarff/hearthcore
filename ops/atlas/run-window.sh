#!/usr/bin/env bash
# Atlas measurement window for ONE repeat of ONE arm at ONE bot count. READ-ONLY with respect to the server:
# it samples /proc, copies a byte-range of the server log, and runs the abort watcher. It does not start, stop or
# configure the worldserver, change bot counts, or touch the database. The owner prepares the server first
# (docs/atlas/EXPERIMENTS_V2.md) and runs this only on a STAGING copy unless they explicitly approve otherwise.
#
# Usage: ops/atlas/run-window.sh <label> <outdir> <worldserver_pid> <server_log> <warmup_s> <window_s>
# Writes: <outdir>/<label>.host.csv  <outdir>/<label>.log  <outdir>/<label>.meta.json  [<outdir>/<label>.ABORT]
# Then (separately, read-only SELECT): python3 -m hearthcore.atlas events-tsv --since START --until END > <label>.tsv
set -euo pipefail
label="${1:?label}"; outdir="${2:?outdir}"; pid="${3:?pid}"; log="${4:?server_log}"
warmup="${5:?warmup_s}"; window="${6:?window_s}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[[ "$label" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "label must match [A-Za-z0-9._-]+" >&2; exit 2; }
[[ "$warmup" =~ ^[0-9]+$ && "$window" =~ ^[0-9]+$ && "$window" -ge 600 ]] || { echo "window_s >= 600 required" >&2; exit 2; }
[[ -r "/proc/$pid/stat" && -r "$log" ]] || { echo "cannot read pid or log" >&2; exit 2; }
mkdir -p "$outdir"
echo "warm-up ${warmup}s (not measured)..."; sleep "$warmup"
start_epoch=$(date +%s); start_off=$(stat -c %s "$log")
"$here/abort-watch.sh" "$outdir/$label.host.csv" "$log" "$outdir/$label.ABORT" 30 &
watch_pid=$!
trap 'kill $watch_pid 2>/dev/null || true' EXIT
"$here/sample-host.sh" "$pid" 5 "$outdir/$label.host.csv" "$window" || true
end_epoch=$(date +%s); end_off=$(stat -c %s "$log")
kill $watch_pid 2>/dev/null || true
tail -c +"$((start_off + 1))" "$log" | head -c "$((end_off - start_off))" > "$outdir/$label.log"
aborted=false; [[ -e "$outdir/$label.ABORT" ]] && aborted=true
printf '{"label":"%s","pid":%s,"start_epoch":%s,"end_epoch":%s,"log_bytes":%s,"aborted":%s}\n' \
  "$label" "$pid" "$start_epoch" "$end_epoch" "$((end_off - start_off))" "$aborted" > "$outdir/$label.meta.json"
echo "done: $outdir/$label.* (aborted=$aborted)"
echo "next: python3 -m hearthcore.atlas events-tsv --since $start_epoch --until $end_epoch > $outdir/$label.tsv"
