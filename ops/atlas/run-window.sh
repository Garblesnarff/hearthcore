#!/usr/bin/env bash
# Atlas measurement window for ONE repeat of ONE arm at ONE bot count. READ-ONLY with respect to the server:
# it samples /proc, copies a byte range of the server log, and runs the abort watcher. It does not start, stop,
# signal, renice or configure the worldserver, change bot counts, or touch the database. The owner prepares the
# server first (docs/atlas/EXPERIMENTS_V2.md) and runs this only on a STAGING copy unless they explicitly approve.
#
# Usage: ops/atlas/run-window.sh <label> <outdir> <worldserver_pid> <server_log> <warmup_s> <window_s>
# Writes (all NEW files; the script refuses to run if any <outdir>/<label>.* already exists):
#   <label>.host.csv  <label>.log (the window's bytes of the server log ONLY)  <label>.meta.json
#   [<label>.ABORT]  [<label>.presence.csv when ATLAS_LIVE_POSITIONS=<path to live_positions.json> is set]
# Environment (all optional): ATLAS_EXPECT_COMM (default worldserver), ATLAS_MIN_WINDOW_S (default 600; lower
#   values are for tests only), ATLAS_SAMPLE_INTERVAL_S (5), ATLAS_WATCH_INTERVAL_S (30), ATLAS_LIVE_POSITIONS.
# Exit: 0 valid window, 3 aborted by the guard (measurement stopped; the server was NOT touched), 4 window invalid.
# SAFETY: the only processes this script ever signals are its OWN background children (watcher, sampler,
# presence sampler), after checking that the target's parent is this shell and that it is not the worldserver pid.
set -uo pipefail
label="${1:?label}"; outdir="${2:?outdir}"; ws_pid="${3:?pid}"; log="${4:?server_log}"
warmup="${5:?warmup_s}"; window="${6:?window_s}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
min_window="${ATLAS_MIN_WINDOW_S:-600}"; sample_iv="${ATLAS_SAMPLE_INTERVAL_S:-5}"; watch_iv="${ATLAS_WATCH_INTERVAL_S:-30}"
expect_comm="${ATLAS_EXPECT_COMM:-worldserver}"
[[ "$label" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "label must match [A-Za-z0-9._-]+" >&2; exit 2; }
[[ "$ws_pid" =~ ^[0-9]+$ && "$ws_pid" -gt 1 ]] || { echo "pid must be an integer > 1" >&2; exit 2; }
[[ "$warmup" =~ ^[0-9]+$ && "$window" =~ ^[0-9]+$ && "$min_window" =~ ^[0-9]+$ && "$window" -ge "$min_window" ]] \
  || { echo "window_s >= ${min_window} required" >&2; exit 2; }
[[ "$sample_iv" =~ ^[0-9]+$ && "$watch_iv" =~ ^[0-9]+$ ]] || { echo "intervals must be integers" >&2; exit 2; }
[[ -r "/proc/$ws_pid/stat" && -r "$log" ]] || { echo "cannot read pid or log" >&2; exit 2; }
comm="$(cat "/proc/$ws_pid/comm" 2>/dev/null || true)"
[[ "$comm" == "$expect_comm" ]] || { echo "pid $ws_pid is '$comm', expected '$expect_comm': wrong process" >&2; exit 2; }
mkdir -p "$outdir"
if compgen -G "$outdir/$label.*" > /dev/null; then echo "$outdir/$label.* already exists: refusing to reuse a capture" >&2; exit 2; fi
host="$outdir/$label.host.csv"; wlog="$outdir/$label.log"; meta="$outdir/$label.meta.json"
sentinel="$outdir/$label.ABORT"; presence="$outdir/$label.presence.csv"

starttime_of() { sed 's/^.*) //' "/proc/$1/stat" 2>/dev/null | awk '{print $20}'; }
parent_of()    { sed 's/^.*) //' "/proc/$1/stat" 2>/dev/null | awk '{print $2}'; }
watch_pid=""; sampler_pid=""; presence_pid=""
# Stop one of OUR OWN children. Never the worldserver, never anything that is not a direct child of this shell.
stop_child() {
  local p="$1"
  [[ -n "$p" && "$p" != "$ws_pid" && "$p" != "$$" && "$p" -gt 1 ]] || return 0
  [[ "$(parent_of "$p")" == "$$" ]] || return 0
  kill "$p" 2>/dev/null
  return 0
}
trap 'stop_child "$watch_pid"; stop_child "$sampler_pid"; stop_child "$presence_pid"' EXIT

echo "warm-up ${warmup}s (not measured)..."; sleep "$warmup"
[[ -r "/proc/$ws_pid/stat" ]] || { echo "worldserver pid $ws_pid ended during warm-up" >&2; exit 2; }
ws_start="$(starttime_of "$ws_pid")"
start_epoch=$(date +%s); start_off=$(stat -c %s "$log"); start_inode=$(stat -c %i "$log")

"$here/abort-watch.sh" "$host" "$log" "$sentinel" "$watch_iv" "$start_off" "$start_inode" &
watch_pid=$!
"$here/sample-host.sh" "$ws_pid" "$sample_iv" "$host" "$window" &
sampler_pid=$!
if [[ -n "${ATLAS_LIVE_POSITIONS:-}" ]]; then
  (cd "$here/../.." && exec python3 -m hearthcore.atlas presence-sample --json "$ATLAS_LIVE_POSITIONS" \
     --interval 3 --duration "$window" --out "$presence") &
  presence_pid=$!
fi

aborted=false
while kill -0 "$sampler_pid" 2>/dev/null; do
  if [[ -e "$sentinel" ]]; then
    aborted=true
    echo "abort sentinel seen: stopping the measurement sampler (NOT the worldserver)" >&2
    stop_child "$sampler_pid"
    break
  fi
  sleep 1
done
sampler_rc=0; wait "$sampler_pid" 2>/dev/null || sampler_rc=$?
[[ -e "$sentinel" ]] && aborted=true
stop_child "$watch_pid"; stop_child "$presence_pid"
watcher_rc=0; wait "$watch_pid" 2>/dev/null || watcher_rc=$?
presence_rc=0; [[ -n "$presence_pid" ]] && { wait "$presence_pid" 2>/dev/null || presence_rc=$?; }
end_epoch=$(date +%s); end_off=$(stat -c %s "$log" 2>/dev/null || echo 0); end_inode=$(stat -c %i "$log" 2>/dev/null || echo 0)

errors=()
log_truncated=false
if [[ "$end_inode" != "$start_inode" || "$end_off" -lt "$start_off" ]]; then
  log_truncated=true; errors+=("server log rotated or truncated during the window")
  : > "$wlog"
else
  tail -c +"$((start_off + 1))" "$log" | head -c "$((end_off - start_off))" > "$wlog"
fi
pid_changed=false
[[ "$sampler_rc" -eq 4 ]] && { pid_changed=true; errors+=("worldserver pid identity changed during the window"); }
[[ "$(starttime_of "$ws_pid")" != "$ws_start" ]] && { pid_changed=true; errors+=("worldserver restarted or pid reused"); }
sampler_failed=false
if [[ "$aborted" == false && "$sampler_rc" -ne 0 ]]; then sampler_failed=true; errors+=("sampler exit code $sampler_rc"); fi
[[ "$aborted" == true ]] && errors+=("aborted by the guard: $(head -c 300 "$sentinel" 2>/dev/null | tr '\n"\\' '   ')")
[[ -n "$presence_pid" && "$presence_rc" -ne 0 && "$presence_rc" -ne 143 ]] && errors+=("presence sampler exit code $presence_rc")
[[ "$watcher_rc" -ne 0 && "$watcher_rc" -ne 3 && "$watcher_rc" -ne 143 ]] && errors+=("abort watcher exit code $watcher_rc")
valid=true; [[ ${#errors[@]} -gt 0 ]] && valid=false
python3 - "$meta" "$label" "$ws_pid" "$ws_start" "$comm" "$start_epoch" "$end_epoch" "$start_off" "$end_off" \
  "$aborted" "$log_truncated" "$pid_changed" "$sampler_failed" "$sampler_rc" "$watcher_rc" "$valid" "${errors[@]}" <<'PY'
import json, sys
a = sys.argv[1:]
b = lambda s: s == "true"
json.dump({"schema": "atlas-window/2", "label": a[1], "pid": int(a[2]), "pid_starttime_ticks": a[3], "comm": a[4],
           "start_epoch": int(a[5]), "end_epoch": int(a[6]), "log_start_offset": int(a[7]), "log_end_offset": int(a[8]),
           "aborted": b(a[9]), "log_truncated": b(a[10]), "pid_changed": b(a[11]), "sampler_failed": b(a[12]),
           "sampler_rc": int(a[13]), "watcher_rc": int(a[14]), "valid": b(a[15]), "errors": a[16:]},
          open(a[0], "w"), indent=1, sort_keys=True)
PY
echo "done: $outdir/$label.* (aborted=$aborted valid=$valid)"
echo "next: python3 -m hearthcore.atlas events-tsv --since $start_epoch --until $end_epoch > $outdir/$label.tsv"
[[ "$aborted" == true ]] && exit 3
[[ "$valid" == true ]] || exit 4
exit 0
