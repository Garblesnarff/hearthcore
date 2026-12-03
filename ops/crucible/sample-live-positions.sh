#!/usr/bin/env bash
# Append one live_positions.json snapshot per line (JSONL) every 3 s until stopped. Read-only on the file.
# Usage: sample-live-positions.sh <live_positions.json> <out.jsonl> [seconds]   (default: until Ctrl-C)
# Each line gets a "t" field (epoch seconds) so cohesion and dead-time can be measured.
set -euo pipefail
src=${1:?path to live_positions.json}; out=${2:?out jsonl}; secs=${3:-0}
[ -r "$src" ] || { echo "cannot read $src" >&2; exit 1; }
end=$(( secs > 0 ? $(date +%s) + secs : 0 ))
last=""
while :; do
  if cur=$(python3 -c 'import json,sys,time
d=json.load(open(sys.argv[1])); d["t"]=int(time.time()); print(json.dumps(d,separators=(",",":")))' "$src" 2>/dev/null); then
    printf '%s\n' "$cur" >> "$out"
  fi
  [ "$end" -gt 0 ] && [ "$(date +%s)" -ge "$end" ] && break
  sleep 3
done
