#!/usr/bin/env bash
# Low-swap / large-worldserver alert. READ-ONLY.
# Silent and exit 0 when all is well. Prints ONE line starting with ALERT and exits 1 when
#   SwapFree < ${HEARTHCORE_SWAP_FREE_MIN_MB:-1024} MB   or   worldserver RSS+swap > ${HEARTHCORE_WORLD_TOTAL_MAX_MB:-5000} MB.
# The systemd unit has OnFailure=hearthcore-failure@%n.service, which sends the alert through
# `python3 -m hearthcore.alerts send` (the existing alert sink), so this script only prints the line and sets the exit code.
# Environment: PROC_ROOT (default /proc), WORLDSERVER_PID, WORLDSERVER_NAME (default worldserver),
#   HEARTHCORE_SWAP_FREE_MIN_MB, HEARTHCORE_WORLD_TOTAL_MAX_MB.
set -uo pipefail

PROC_ROOT="${PROC_ROOT:-/proc}"
NAME="${WORLDSERVER_NAME:-worldserver}"
SWAP_MIN_MB="${HEARTHCORE_SWAP_FREE_MIN_MB:-1024}"
TOTAL_MAX_MB="${HEARTHCORE_WORLD_TOTAL_MAX_MB:-5000}"

swap_free_kb="$(awk '$1 == "SwapFree:" { print $2; exit }' "$PROC_ROOT/meminfo" 2>/dev/null)"
pid="${WORLDSERVER_PID:-}"
if [[ -z "$pid" ]]; then
  for d in "$PROC_ROOT"/[0-9]*; do
    [[ -d "$d" ]] || continue
    if [[ "$(cat "$d/comm" 2>/dev/null || true)" == "$NAME" ]]; then pid="${d##*/}"; break; fi
  done
fi

total_kb=""
if [[ -n "$pid" && -r "$PROC_ROOT/$pid/status" ]]; then
  rss="$(awk '$1 == "VmRSS:" { print $2; exit }' "$PROC_ROOT/$pid/status")"
  swp="$(awk '$1 == "VmSwap:" { print $2; exit }' "$PROC_ROOT/$pid/status")"
  if [[ "$rss" =~ ^[0-9]+$ && "$swp" =~ ^[0-9]+$ ]]; then total_kb=$((rss + swp)); fi
fi

problems=()
if [[ "$swap_free_kb" =~ ^[0-9]+$ ]] && (( swap_free_kb / 1024 < SWAP_MIN_MB )); then
  problems+=("SwapFree $((swap_free_kb / 1024)) MB is below $SWAP_MIN_MB MB")
fi
if [[ "$total_kb" =~ ^[0-9]+$ ]] && (( total_kb / 1024 > TOTAL_MAX_MB )); then
  problems+=("worldserver RSS+swap $((total_kb / 1024)) MB is above $TOTAL_MAX_MB MB")
fi

if (( ${#problems[@]} > 0 )); then
  line="ALERT memory: ${problems[0]}"
  for ((i = 1; i < ${#problems[@]}; i++)); do line="$line; ${problems[$i]}"; done
  echo "$line"
  exit 1
fi
exit 0
