#!/usr/bin/env bash
# Atlas baseline sampler (Engineering North Star, #336 N8). READ-ONLY: reads /proc and, when
# HEARTHCORE_SERVER_LOG / HEARTHCORE_PLAYERBOTS_LOG are set, Server.log and Playerbots.log.
# Appends ONE CSV row to ${HEARTHCORE_ATLAS_CSV:-./runtime/atlas_samples.csv}.
#
# Usage: ops/atlas_sample.sh [--print-only]
# Environment (all optional):
#   WORLDSERVER_PID           use this PID instead of searching by name
#   WORLDSERVER_NAME          process name to search (default: worldserver)
#   HEARTHCORE_ATLAS_CSV      output CSV path (default: ./runtime/atlas_samples.csv)
#   HEARTHCORE_SERVER_LOG     path to Server.log (unset -> diff_* columns left empty)
#   HEARTHCORE_PLAYERBOTS_LOG path to Playerbots.log (default: sibling of HEARTHCORE_SERVER_LOG if set)
#   HEARTHCORE_MEM_MAX_AGE_S  max age in seconds for companion_mem: line (default: 900)
#   PROC_ROOT                 alternative /proc tree (used by tests)
# Notes:
#   - cpu_pct is one-core % over the sampling interval (may exceed 100% on multi-core hosts);
#     left empty on the first sample for a PID (no lifetime average).
set -uo pipefail

PROC_ROOT="${PROC_ROOT:-/proc}"
NAME="${WORLDSERVER_NAME:-worldserver}"
CSV="${HEARTHCORE_ATLAS_CSV:-./runtime/atlas_samples.csv}"
STATE="${HEARTHCORE_ATLAS_STATE:-${CSV}.state}"
PARTIAL="${STATE}.partial"        # lines of a diff block split across two sample windows (at most MAX_PARTIAL_LINES)
MAX_PARTIAL_LINES=20
SERVER_LOG="${HEARTHCORE_SERVER_LOG:-}"
if [[ -n "${HEARTHCORE_PLAYERBOTS_LOG:-}" ]]; then
  PLOG="$HEARTHCORE_PLAYERBOTS_LOG"
elif [[ -n "$SERVER_LOG" ]]; then
  PLOG="$(dirname "$SERVER_LOG")/Playerbots.log"
else
  PLOG=""
fi
MEM_MAX_AGE_S="${HEARTHCORE_MEM_MAX_AGE_S:-900}"
MAX_LOG_READ_BYTES=262144
HEADER="ts_utc,status,pid,uptime_s,cpu_pct,rss_kb,swap_kb,total_kb,bots,humans,diff_samples,diff_mean_ms,diff_p95_ms,diff_p99_ms,diff_max_ms"

print_only=0
case "${1:-}" in
  --print-only) print_only=1 ;;
  "") ;;
  -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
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

# Parse bots and humans from latest companion_mem: line in Playerbots.log (only if <= MEM_MAX_AGE_S old)
bots="" humans=""
if [[ -n "$PLOG" && -r "$PLOG" ]]; then
  last_mem="$(tail -c 524288 "$PLOG" 2>/dev/null | tr -d '\000' | grep "companion_mem:" | tail -n 1 || true)"
  if [[ -n "$last_mem" ]]; then
    mem_fresh=1
    mem_ts="$(echo "$last_mem" | sed -n 's/^\([0-9]\{4\}-[0-9]\{2\}-[0-9]\{2\} [0-9]\{2\}:[0-9]\{2\}:[0-9]\{2\}\).*/\1/p')"
    if [[ -n "$mem_ts" && "$MEM_MAX_AGE_S" =~ ^[1-9][0-9]*$ ]]; then
      mem_epoch="$(date -d "$mem_ts" +%s 2>/dev/null || echo "")"
      if [[ "$mem_epoch" =~ ^[0-9]+$ ]]; then
        age=$((now_epoch - mem_epoch))
        if (( age < -300 || age > MEM_MAX_AGE_S )); then
          mem_fresh=0
        fi
      fi
    fi
    if (( mem_fresh == 1 )); then
      bots="$(echo "$last_mem" | sed -n 's/.*[[:space:]]bots=\([0-9][0-9]*\).*/\1/p')"
      humans="$(echo "$last_mem" | sed -n 's/.*[[:space:]]humans=\([0-9][0-9]*\).*/\1/p')"
    fi
  fi
fi

# Parse complete world update diff blocks appended to Server.log since prev_offset (capped on first read / rotation)
cur_inode="" cur_size="0"
diff_samples="" diff_mean="" diff_p95="" diff_p99="" diff_max=""
if [[ -n "$SERVER_LOG" && -r "$SERVER_LOG" ]]; then
  cur_inode="$(stat -c%i "$SERVER_LOG" 2>/dev/null || echo "")"
  cur_size="$(stat -c%s "$SERVER_LOG" 2>/dev/null || echo 0)"
  read_from=0
  use_partial=0
  if [[ -n "$prev_inode" && "$cur_inode" == "$prev_inode" && "$prev_offset" =~ ^[0-9]+$ && "$cur_size" -ge "$prev_offset" ]]; then
    read_from="$prev_offset"
    if (( cur_size - read_from > MAX_LOG_READ_BYTES )); then
      read_from=$((cur_size - MAX_LOG_READ_BYTES))
    else
      use_partial=1   # contiguous with the last sample: the saved partial block continues here
    fi
  elif (( cur_size > MAX_LOG_READ_BYTES )); then
    read_from=$((cur_size - MAX_LOG_READ_BYTES))
  fi
  if (( cur_size > read_from )); then
    # Only count complete blocks where both Mean and Percentiles lines appear together.
    rm -f "$PARTIAL.new"
    parsed="$( { if (( use_partial == 1 )) && [[ -r "$PARTIAL" ]]; then head -n "$MAX_PARTIAL_LINES" "$PARTIAL"; fi
                 tail -c "+$((read_from + 1))" "$SERVER_LOG" 2>/dev/null; } | tr -d '\000' | awk -v pf="$PARTIAL.new" -v maxp="$MAX_PARTIAL_LINES" '
      /Last 500 diffs summary/ { in_blk = 1; np = 0; has_mean = 0 }
      /\|- Mean: [0-9]+ms/ && !in_blk { in_blk = 1; np = 0 }
      in_blk && np < maxp { buf[++np] = $0 }
      /\|- Mean: [0-9]+ms/ {
        m = $0; sub(/.*Mean: /, "", m); sub(/ms.*/, "", m);
        pending_mean = m + 0; has_mean = 1;
      }
      /\|- Percentiles \(95, 99, max\): / && has_mean {
        line = $0; sub(/.*: /, "", line);
        gsub(/ms/, "", line); gsub(/,/, "", line);
        split(line, a, /[[:space:]]+/);
        sum_mean += pending_mean;
        if (a[1]+0 > max_p95) max_p95 = a[1]+0;
        if (a[2]+0 > max_p99) max_p99 = a[2]+0;
        if (a[3]+0 > max_max) max_max = a[3]+0;
        n_blk++;
        has_mean = 0; in_blk = 0; np = 0;
      }
      END {
        # A block that has started but not finished is kept for the next sample.
        if (in_blk && np > 0) { for (i = 1; i <= np; i++) print buf[i] > pf; close(pf) }
        if (n_blk > 0) {
          printf "%d %.2f %d %d %d", n_blk, sum_mean / n_blk, max_p95, max_p99, max_max;
        } else {
          printf "0    ";
        }
      }
    ')"
    read -r diff_samples diff_mean diff_p95 diff_p99 diff_max <<< "$parsed" || true
  else
    diff_samples="0"
  fi
fi
partial_changed=0
if [[ -n "$SERVER_LOG" && -r "$SERVER_LOG" ]] && (( cur_size > read_from )); then partial_changed=1; fi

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
    # Only report interval CPU % when we have a valid previous sample for the same PID & starttime.
    if [[ "$pid" == "$prev_pid" && "${start_ticks:-}" == "$prev_start" && "$prev_ticks" =~ ^[0-9]+$ && "$prev_epoch" =~ ^[0-9]+$ ]]; then
      dt=$((now_epoch - prev_epoch))
      dticks=$((cur_ticks - prev_ticks))
      if (( dt > 0 && dticks >= 0 )); then
        cpu_pct="$(awk -v d="$dticks" -v c="$clk" -v t="$dt" 'BEGIN { printf "%.2f", (d / c) / t * 100.0 }')"
      fi
    fi
  fi
  row="$ts,ok,$pid,${up_s},${cpu_pct},${rss},${swp},${total},${bots},${humans},${diff_samples},${diff_mean},${diff_p95},${diff_p99},${diff_max}"
  next_state="$now_epoch $pid ${start_ticks:-0} ${cur_ticks:-0} ${cur_inode:-0} ${cur_size:-0}"
fi

if [[ "$print_only" -eq 1 ]]; then
  rm -f "$PARTIAL.new"
  echo "$HEADER"
  echo "$row"
  exit 0
fi

if mkdir -p "$(dirname "$CSV")" 2>/dev/null; then
  if [[ ! -s "$CSV" ]]; then echo "$HEADER" >> "$CSV" 2>/dev/null || echo "WARN: cannot write $CSV" >&2; fi
  echo "$row" >> "$CSV" 2>/dev/null || echo "WARN: cannot write $CSV" >&2
  echo "$next_state" > "$STATE" 2>/dev/null || true
  if (( partial_changed == 1 )); then
    if [[ -s "$PARTIAL.new" ]]; then mv -f "$PARTIAL.new" "$PARTIAL" 2>/dev/null || true; else rm -f "$PARTIAL" "$PARTIAL.new"; fi
  fi
else
  echo "WARN: cannot create directory for $CSV" >&2
fi
echo "$row"
exit 0
