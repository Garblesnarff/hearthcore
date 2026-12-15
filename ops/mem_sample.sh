#!/usr/bin/env bash
# Memory sampler for the worldserver process. READ-ONLY: it only reads /proc, /sys and df output.
# Appends ONE CSV row to ${HEARTHCORE_MEM_CSV:-./runtime/mem_samples.csv} and prints the row.
# The sampler never fails a timer: when the process is not found it writes a row with status=no_process and exits 0.
#
# Usage: ops/mem_sample.sh [--print-only]
#   --print-only   print the row (and header) but write nothing.
# Environment (all optional):
#   WORLDSERVER_PID                use this PID instead of searching by name
#   WORLDSERVER_NAME               process name to search (default: worldserver)
#   HEARTHCORE_MEM_CSV             output file (default: ./runtime/mem_samples.csv)
#   HEARTHCORE_TMP_DIR             directory whose tmpfs use is reported (default: /tmp)
#   HEARTHCORE_BOTS_ONLINE_CMD     command that prints the number of bots online (default: none, column left empty)
#   PROC_ROOT, SYS_ROOT            alternative /proc and /sys trees (used by tests)
# Columns: see HEADER below. Sizes are in kB unless the name says otherwise.
set -uo pipefail

PROC_ROOT="${PROC_ROOT:-/proc}"
SYS_ROOT="${SYS_ROOT:-/sys}"
NAME="${WORLDSERVER_NAME:-worldserver}"
CSV="${HEARTHCORE_MEM_CSV:-./runtime/mem_samples.csv}"
TMP_DIR="${HEARTHCORE_TMP_DIR:-/tmp}"
HEADER="ts_utc,status,pid,uptime_s,rss_kb,swap_kb,total_kb,mem_available_kb,swap_total_kb,swap_free_kb,zram_orig_kb,zram_used_kb,tmp_used_kb,bots_online"

print_only=0
case "${1:-}" in
  --print-only) print_only=1 ;;
  "") ;;
  -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
  *) echo "usage: $0 [--print-only]" >&2; exit 0 ;;
esac

ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

meminfo_kb() { awk -v k="$1:" '$1 == k { print $2; exit }' "$PROC_ROOT/meminfo" 2>/dev/null; }
status_kb() { awk -v k="$2:" '$1 == k { print $2; exit }' "$PROC_ROOT/$1/status" 2>/dev/null; }

find_pid() {
  local p d c
  if [[ -n "${WORLDSERVER_PID:-}" ]]; then
    [[ "$WORLDSERVER_PID" =~ ^[0-9]+$ && -r "$PROC_ROOT/$WORLDSERVER_PID/status" ]] && echo "$WORLDSERVER_PID"
    return 0
  fi
  for d in "$PROC_ROOT"/[0-9]*; do
    [[ -d "$d" ]] || continue
    c="$(cat "$d/comm" 2>/dev/null || true)"
    if [[ "$c" == "$NAME" ]]; then p="${d##*/}"; echo "$p"; return 0; fi
  done
  return 0
}

proc_uptime_s() {
  # Process uptime = system uptime - start time (field 22 of stat, in clock ticks).
  local pid="$1" start up clk
  start="$(sed 's/^.*) //' "$PROC_ROOT/$pid/stat" 2>/dev/null | awk '{print $20}')"
  up="$(awk '{print $1}' "$PROC_ROOT/uptime" 2>/dev/null)"
  clk="$(getconf CLK_TCK 2>/dev/null || echo 100)"
  if [[ "$start" =~ ^[0-9]+$ && -n "$up" ]]; then
    awk -v u="$up" -v s="$start" -v c="$clk" 'BEGIN { v = u - s / c; if (v < 0) v = 0; printf "%d", v }'
  fi
}

pid="$(find_pid)"
mem_avail="$(meminfo_kb MemAvailable)"
swap_total="$(meminfo_kb SwapTotal)"
swap_free="$(meminfo_kb SwapFree)"

zram_orig="" zram_used=""
if [[ -r "$SYS_ROOT/block/zram0/mm_stat" ]]; then
  read -r z_orig _ z_used _ < "$SYS_ROOT/block/zram0/mm_stat" || true
  [[ "$z_orig" =~ ^[0-9]+$ ]] && zram_orig=$((z_orig / 1024))
  [[ "$z_used" =~ ^[0-9]+$ ]] && zram_used=$((z_used / 1024))
fi

tmp_used="$(df -Pk "$TMP_DIR" 2>/dev/null | awk 'NR == 2 { print $3 }')"

bots=""
if [[ -n "${HEARTHCORE_BOTS_ONLINE_CMD:-}" ]]; then
  bots="$(bash -c "$HEARTHCORE_BOTS_ONLINE_CMD" 2>/dev/null | head -n1 | tr -d ',\r' || true)"
fi

if [[ -z "$pid" ]]; then
  row="$ts,no_process,,,,,,${mem_avail},${swap_total},${swap_free},${zram_orig},${zram_used},${tmp_used},${bots}"
else
  rss="$(status_kb "$pid" VmRSS)"
  swp="$(status_kb "$pid" VmSwap)"
  up_s="$(proc_uptime_s "$pid")"
  total=""
  if [[ "$rss" =~ ^[0-9]+$ && "$swp" =~ ^[0-9]+$ ]]; then total=$((rss + swp)); fi
  row="$ts,ok,$pid,${up_s},${rss},${swp},${total},${mem_avail},${swap_total},${swap_free},${zram_orig},${zram_used},${tmp_used},${bots}"
fi

if [[ "$print_only" -eq 1 ]]; then
  echo "$HEADER"
  echo "$row"
  exit 0
fi

if mkdir -p "$(dirname "$CSV")" 2>/dev/null; then
  if [[ ! -s "$CSV" ]]; then echo "$HEADER" >> "$CSV" 2>/dev/null || echo "WARN: cannot write $CSV" >&2; fi
  echo "$row" >> "$CSV" 2>/dev/null || echo "WARN: cannot write $CSV" >&2
else
  echo "WARN: cannot create directory for $CSV" >&2
fi
echo "$row"
exit 0
