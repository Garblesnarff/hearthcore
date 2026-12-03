#!/usr/bin/env bash
# Atlas abort watcher. READ-ONLY: reads the host CSV and ONLY the server-log bytes written since the window
# started, prints ABORT and writes a sentinel file. It NEVER signals, stops or reconfigures the worldserver;
# the owner (or run-window.sh, for its own sampler only) decides what to do.
# Usage: ops/atlas/abort-watch.sh <host.csv> <server.log> <sentinel_file> [interval_s=30] [log_start_offset=0] [log_inode]
#   log_start_offset: byte size of the server log when the window started. Older lines (history) are never read.
#   log_inode: inode of the server log at window start; a different inode or a smaller size = rotation/truncation,
#              which counts as an abort of the MEASUREMENT (the window is invalid).
# Exit: 3 when an abort threshold was crossed (sentinel written), 0 when told to stop.
set -euo pipefail
host="${1:?host.csv}"; log="${2:?server.log}"; sentinel="${3:?sentinel_file}"; interval="${4:-30}"
offset="${5:-0}"; inode="${6:-}"
host="$(realpath -m "$host")"; log="$(realpath -m "$log")"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[[ "$interval" =~ ^[0-9]+$ && "$interval" -ge 1 ]] || { echo "interval_s must be an integer >= 1" >&2; exit 2; }
[[ "$offset" =~ ^[0-9]+$ ]] || { echo "log_start_offset must be an integer" >&2; exit 2; }
rm -f "$sentinel"
args=(--host "$host" --log "$log" --log-offset "$offset")
[[ -n "$inode" ]] && args+=(--log-inode "$inode")
while :; do
  if [[ -r "$host" ]] && [[ $(grep -vc '^#' "$host" 2>/dev/null || echo 0) -ge 3 ]]; then
    set +e
    out=$(cd "$root" && python3 -m hearthcore.atlas abort-check "${args[@]}" 2>&1)
    rc=$?
    set -e
    if [[ $rc -ne 0 && $rc -ne 3 ]]; then
      echo "abort-check error (rc=$rc): $out" >&2   # surfaced, never silently treated as healthy
    fi
    if [[ $rc -eq 3 ]]; then
      echo "$out" > "$sentinel"; echo "$out"
      echo "ABORT thresholds crossed: stop this measurement (the watcher does not stop anything)." >&2
      exit 3
    fi
  fi
  sleep "$interval"
done
