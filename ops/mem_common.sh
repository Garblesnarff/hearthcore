#!/usr/bin/env bash
# Shared helpers for mem_sample.sh and mem_alert.sh (sourced, not run). READ-ONLY.
# select_worldserver sets: WS_PID (empty when none), WS_MATCHES (number of matching processes).
# Selection: WORLDSERVER_PID when given; otherwise among processes whose comm equals the name,
# the one with the highest VmRSS (ties and unreadable status: lowest PID).
select_worldserver() {
  local proc_root="$1" name="$2" d c best="" best_rss=-1 rss
  WS_PID="" WS_MATCHES=0
  if [[ -n "${WORLDSERVER_PID:-}" ]]; then
    if [[ "$WORLDSERVER_PID" =~ ^[0-9]+$ && -d "$proc_root/$WORLDSERVER_PID" ]]; then WS_PID="$WORLDSERVER_PID"; WS_MATCHES=1; fi
    return 0
  fi
  for d in $(printf '%s\n' "$proc_root"/[0-9]* | sed 's#.*/##' | sort -n); do
    d="$proc_root/$d"
    [[ -d "$d" ]] || continue
    c="$(cat "$d/comm" 2>/dev/null || true)"
    [[ "$c" == "$name" ]] || continue
    WS_MATCHES=$((WS_MATCHES + 1))
    rss="$(awk '$1 == "VmRSS:" { print $2; exit }' "$d/status" 2>/dev/null)"
    [[ "$rss" =~ ^[0-9]+$ ]] || rss=0
    if (( rss > best_rss )); then best_rss=$rss; best="${d##*/}"; fi
  done
  WS_PID="$best"
  return 0
}
