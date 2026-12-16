#!/usr/bin/env bash
# Atlas baseline sampler (Engineering North Star, #336 N8). READ-ONLY: reads /proc, Server.log,
# and Playerbots.log only. Appends ONE CSV row to ${HEARTHCORE_ATLAS_CSV:-./runtime/atlas_samples.csv}.
#
# Usage: ops/atlas_sample.sh [--print-only]
# Environment (all optional):
#   WORLDSERVER_PID          use this PID instead of searching by name
#   WORLDSERVER_NAME         process name to search (default: worldserver)
#   HEARTHCORE_ATLAS_CSV     output CSV path (default: ./runtime/atlas_samples.csv)
#   HEARTHCORE_SERVER_LOG    path to Server.log (default: auto-detected or /home/wonky/AzerothCore/azerothcore-wotlk/env/dist/logs/Server.log)
#   HEARTHCORE_PLAYERBOTS_LOG path to Playerbots.log (default: sibling of Server.log)
#   PROC_ROOT                alternative /proc tree (used by tests)
set -uo pipefail

PROC_ROOT="${PROC_ROOT:-/proc}"
NAME="${WORLDSERVER_NAME:-worldserver}"
CSV="${HEARTHCORE_ATLAS_CSV:-./runtime/atlas_samples.csv}"
STATE="${HEARTHCORE_ATLAS_STATE:-${CSV}.state}"
SERVER_LOG="${HEARTHCORE_SERVER_LOG:-/home/wonky/AzerothCore/azerothcore-wotlk/env/dist/logs/Server.log}"
PLOG="${HEARTHCORE_PLAYERBOTS_LOG:-$(dirname "$SERVER_LOG")/Playerbots.log}"
HEADER="ts_utc,status,pid,uptime_s,cpu_pct,rss_kb,swap_kb,total_kb,bots,humans,diff_samples,diff_mean_ms,diff_p95_ms,diff_p99_ms,diff_max_ms"

print_only=0
case "${1:-}" in
  --print-only) print_only=1 ;;
  "") ;;
  -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
  *) echo "usage: $0 [--print-only]" >&2; exit 0 ;;
esac

ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
now_epoch="$(date +%s)"
clk="$(getconf CLK_TCK 2>/dev/null || echo 100)"

# shellcheck source=ops/mem_common.sh
. "$(dirname "${BASH_SOURCE[0]}")/mem_common.sh"
select_worldserver "$PROC_ROOT" "$NAME"
pid="$WS_PID"

status_kb() { awk -v k="$2:" '$1 == k { print $2; exit }' "$PROC_ROOT/$1/status" 2>/dev/null; }

proc_stat_fields() {
  # Prints: utime stime starttime
  sed 's/^.*) //' "$PROC_ROOT/$1/stat" 2>/dev/null | awk '{print $12, $13, $20}'
}

proc_uptime_s() {
  local start="$1" up
  up="$(awk '{print $1}' "$PROC_ROOT/uptime" 2>/dev/null)"
  if [[ "$start" =~ ^[0-9]+$ && -n "$up" ]]; then
    awk -v u="$up" -v s="$start" -v c="$clk" 'BEGIN { v = u - s / c; if (v < 0) v = 0; printf "%d", v }'
  fi
}

# Load previous state (prev_epoch prev_pid prev_start prev_ticks prev_inode prev_offset)
prev_epoch="" prev_pid="" prev_start="" prev_ticks="" prev_inode="" prev_offset="0"
if [[ -r "$STATE" ]]; then
  read -r prev_epoch prev_pid prev_start prev_ticks prev_inode prev_offset < "$STATE" || true
fi

# Parse bots and humans from latest companion_mem: line in Playerbots.log
bots="" humans=""
if [[ -r "$PLOG" ]]; then
  last_mem="$(tail -c 65536 "$PLOG" 2>/dev/null | tr -d '\000' | grep "companion_mem:" | tail -n 1 || true)"
  if [[ -n "$last_mem" ]]; then
    bots="$(echo "$last_mem" | sed -n 's/.*[[:space:]]bots=\([0-9][0-9]*\).*/\1/p')"
    humans="$(echo "$last_mem" | sed -n 's/.*[[:space:]]humans=\([0-9][0-9]*\).*/\1/p')"
  fi
fi

# Parse world update diff summaries appended to Server.log since prev_offset
cur_inode="" cur_size="0"
diff_samples="0" diff_mean="" diff_p95="" diff_p99="" diff_max=""
if [[ -r "$SERVER_LOG" ]]; then
  cur_inode="$(stat -c%i "$SERVER_LOG" 2>/dev/null || echo "")"
  cur_size="$(stat -c%s "$SERVER_LOG" 2>/dev/null || echo 0)"
  read_from=0
  if [[ -n "$prev_inode" && "$cur_inode" == "$prev_inode" && "$prev_offset" =~ ^[0-9]+$ && "$cur_size" -ge "$prev_offset" ]]; then
    read_from="$prev_offset"
  elif [[ "$cur_size" -gt 65536 ]]; then
    # First sample: read last 64 KiB of Server.log for an initial window
    read_from=$((cur_size - 65536))
  fi
  if [[ "$cur_size" -gt "$read_from" ]]; then
    parsed="$(tail -c "+$((read_from + 1))" "$SERVER_LOG" 2>/dev/null | tr -d '\000' | awk '
      /\|- Mean: [0-9]+ms/ {
        m = $0; sub(/.*Mean: /, "", m); sub(/ms.*/, "", m);
        sum_mean += m + 0; n_mean++;
      }
      /\|- Percentiles \(95, 99, max\): / {
        line = $0; sub(/.*: /, "", line);
        gsub(/ms/, "", line); gsub(/,/, "", line);
        split(line, a, /[[:space:]]+/);
        if (a[1]+0 > max_p95) max_p95 = a[1]+0;
        if (a[2]+0 > max_p99) max_p99 = a[2]+0;
        if (a[3]+0 > max_max) max_max = a[3]+0;
        n_pct++;
      }
      END {
        if (n_mean > 0) {
          printf "%d %.2f %d %d %d", n_mean, sum_mean / n_mean, max_p95, max_p99, max_max;
        } else {
          printf "0    ";
        }
      }
    ')"
    read -r diff_samples diff_mean diff_p95 diff_p99 diff_max <<< "$parsed" || true
  fi
fi

if [[ -z "$pid" ]]; then
  row="$ts,no_process,,,,,,,${bots},${humans},${diff_samples},${diff_mean},${diff_p95},${diff_p99},${diff_max}"
  next_state="$now_epoch 0 0 0 ${cur_inode:-0} ${cur_size:-0}"
else
  read -r utime stime start_ticks <<< "$(proc_stat_fields "$pid")"
  rss="$(status_kb "$pid" VmRSS)"
  swp="$(status_kb "$pid" VmSwap)"
  up_s="$(proc_uptime_s "${start_ticks:-}")"
  total=""
  if [[ "$rss" =~ ^[0-9]+$ && "$swp" =~ ^[0-9]+$ ]]; then total=$((rss + swp)); fi
  cur_ticks=""
  cpu_pct=""
  if [[ "${utime:-}" =~ ^[0-9]+$ && "${stime:-}" =~ ^[0-9]+$ ]]; then
    cur_ticks=$((utime + stime))
    if [[ "$pid" == "$prev_pid" && "${start_ticks:-}" == "$prev_start" && "$prev_ticks" =~ ^[0-9]+$ && "$prev_epoch" =~ ^[0-9]+$ ]]; then
      dt=$((now_epoch - prev_epoch))
      dticks=$((cur_ticks - prev_ticks))
      if (( dt > 0 && dticks >= 0 )); then
        cpu_pct="$(awk -v d="$dticks" -v c="$clk" -v t="$dt" 'BEGIN { printf "%.2f", (d / c) / t * 100.0 }')"
      fi
    elif [[ "${up_s:-0}" =~ ^[1-9][0-9]*$ ]]; then
      # First sample for this PID: use process-lifetime average CPU %
      cpu_pct="$(awk -v d="$cur_ticks" -v c="$clk" -v t="$up_s" 'BEGIN { printf "%.2f", (d / c) / t * 100.0 }')"
    fi
  fi
  row="$ts,ok,$pid,${up_s},${cpu_pct},${rss},${swp},${total},${bots},${humans},${diff_samples},${diff_mean},${diff_p95},${diff_p99},${diff_max}"
  next_state="$now_epoch $pid ${start_ticks:-0} ${cur_ticks:-0} ${cur_inode:-0} ${cur_size:-0}"
fi

if [[ "$print_only" -eq 1 ]]; then
  echo "$HEADER"
  echo "$row"
  exit 0
fi

if mkdir -p "$(dirname "$CSV")" 2>/dev/null; then
  if [[ ! -s "$CSV" ]]; then echo "$HEADER" >> "$CSV" 2>/dev/null || echo "WARN: cannot write $CSV" >&2; fi
  echo "$row" >> "$CSV" 2>/dev/null || echo "WARN: cannot write $CSV" >&2
  echo "$next_state" > "$STATE" 2>/dev/null || true
else
  echo "WARN: cannot create directory for $CSV" >&2
fi
echo "$row"
exit 0
