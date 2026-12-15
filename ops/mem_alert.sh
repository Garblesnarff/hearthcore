#!/usr/bin/env bash
# Low-swap / large-worldserver alert. READ-ONLY apart from its small state file.
# Usage: ops/mem_alert.sh [--send]
# Silent and exit 0 when all is well. When a condition holds:
#   SwapFree < ${HEARTHCORE_SWAP_FREE_MIN_MB:-1024} MiB, worldserver RSS+swap > ${HEARTHCORE_WORLD_TOTAL_MAX_MB:-5000} MiB,
#   or the worldserver is found but its size cannot be read ("worldserver size unknown"),
# it prints ONE line starting with ALERT and exits 1, but only when the condition is new or the last alert for the
# same condition is older than ${HEARTHCORE_MEM_ALERT_REPEAT_MIN:-60} minutes. Otherwise it prints
# `suppressed: <line>` and exits 0. When the condition clears it prints one RECOVERED line (exit 0) and clears the state.
# State file: ${HEARTHCORE_MEM_ALERT_STATE:-./runtime/mem_alert.state} ("<condition key> <epoch seconds>").
# --send: also dispatch the ALERT line through the existing sink (`python3 -m hearthcore.alerts send --detail <line>`)
#   and then exit 0 (the unit then does not also raise the generic "Unit failed" alert).
# Environment: PROC_ROOT (default /proc), WORLDSERVER_PID, WORLDSERVER_NAME (default worldserver), HEARTHCORE_PYTHON.
set -uo pipefail

PROC_ROOT="${PROC_ROOT:-/proc}"
NAME="${WORLDSERVER_NAME:-worldserver}"
SWAP_MIN_MB="${HEARTHCORE_SWAP_FREE_MIN_MB:-1024}"
TOTAL_MAX_MB="${HEARTHCORE_WORLD_TOTAL_MAX_MB:-5000}"
REPEAT_MIN="${HEARTHCORE_MEM_ALERT_REPEAT_MIN:-60}"
STATE="${HEARTHCORE_MEM_ALERT_STATE:-./runtime/mem_alert.state}"
send=0
[[ "${1:-}" == "--send" ]] && send=1

# shellcheck source=ops/mem_common.sh
. "$(dirname "${BASH_SOURCE[0]}")/mem_common.sh"

swap_free_kb="$(awk '$1 == "SwapFree:" { print $2; exit }' "$PROC_ROOT/meminfo" 2>/dev/null)"
select_worldserver "$PROC_ROOT" "$NAME"
pid="$WS_PID"

total_kb="" unknown=0
if [[ -n "$pid" ]]; then
  rss="$(awk '$1 == "VmRSS:" { print $2; exit }' "$PROC_ROOT/$pid/status" 2>/dev/null)"
  swp="$(awk '$1 == "VmSwap:" { print $2; exit }' "$PROC_ROOT/$pid/status" 2>/dev/null)"
  if [[ "$rss" =~ ^[0-9]+$ && "$swp" =~ ^[0-9]+$ ]]; then total_kb=$((rss + swp)); else unknown=1; fi
fi

keys=() problems=()
if [[ "$swap_free_kb" =~ ^[0-9]+$ ]] && (( swap_free_kb / 1024 < SWAP_MIN_MB )); then
  keys+=(swap); problems+=("SwapFree $((swap_free_kb / 1024)) MiB is below $SWAP_MIN_MB MiB")
fi
if [[ "$total_kb" =~ ^[0-9]+$ ]] && (( total_kb / 1024 > TOTAL_MAX_MB )); then
  keys+=(total); problems+=("worldserver RSS+swap $((total_kb / 1024)) MiB is above $TOTAL_MAX_MB MiB")
fi
if (( unknown )); then
  keys+=(unknown); problems+=("worldserver size unknown (pid $pid found, VmRSS/VmSwap unreadable)")
fi

now="$(date +%s)"
if (( ${#problems[@]} == 0 )); then
  if [[ -s "$STATE" ]]; then
    rm -f "$STATE" 2>/dev/null || true
    echo "RECOVERED memory: swap and worldserver size are back within limits"
  fi
  exit 0
fi

key="$(IFS=+; echo "${keys[*]}")"
line="ALERT memory: ${problems[0]}"
for ((i = 1; i < ${#problems[@]}; i++)); do line="$line; ${problems[$i]}"; done

last_key="" last_ts=0
if [[ -r "$STATE" ]]; then read -r last_key last_ts < "$STATE" || true; fi
[[ "$last_ts" =~ ^[0-9]+$ ]] || last_ts=0
if [[ "$last_key" == "$key" ]] && (( now - last_ts < REPEAT_MIN * 60 )); then
  echo "suppressed: $line"
  exit 0
fi

if mkdir -p "$(dirname "$STATE")" 2>/dev/null; then echo "$key $now" > "$STATE" 2>/dev/null || true; fi
echo "$line"
if (( send )); then
  "${HEARTHCORE_PYTHON:-python3}" -m hearthcore.alerts send --severity warning --source mem_alert --detail "$line" || true
  exit 0
fi
exit 1
