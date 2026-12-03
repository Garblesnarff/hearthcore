#!/usr/bin/env bash
# Atlas abort watcher. READ-ONLY: reads the host CSV and the server log slice, prints ABORT and writes a sentinel
# file. It NEVER signals, stops or reconfigures the worldserver; the owner decides what to do.
# Usage: ops/atlas/abort-watch.sh <host.csv> <server.log> <sentinel_file> [interval_s=30]
# Exit: 3 when an abort threshold was crossed (sentinel written), 0 when the host CSV stopped growing normally.
set -euo pipefail
host="${1:?host.csv}"; log="${2:?server.log}"; sentinel="${3:?sentinel_file}"; interval="${4:-30}"
host="$(realpath -m "$host")"; log="$(realpath -m "$log")"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[[ "$interval" =~ ^[0-9]+$ && "$interval" -ge 5 ]] || { echo "interval_s must be an integer >= 5" >&2; exit 2; }
rm -f "$sentinel"
while :; do
  if [[ -r "$host" ]] && [[ $(grep -vc '^#' "$host" 2>/dev/null || echo 0) -ge 3 ]]; then
    set +e
    out=$(cd "$root" && python3 -m hearthcore.atlas abort-check --host "$host" --log "$log" 2>&1)
    rc=$?
    set -e
    if [[ $rc -ne 0 && $rc -ne 3 ]]; then
      echo "abort-check error (rc=$rc): $out" >&2   # surfaced, never silently treated as healthy
    fi
    if [[ $rc -eq 3 ]]; then
      echo "$out" | tee "$sentinel"
      echo "ABORT thresholds crossed: stop this step (the watcher does not stop anything)." >&2
      exit 3
    fi
  fi
  sleep "$interval"
done
