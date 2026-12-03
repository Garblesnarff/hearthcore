#!/usr/bin/env bash
# Capture an ACTUAL run on an isolated staging realm, then classify it.
# Usage: capture-native.sh <scenario.json> <events.jsonl> <out-dir> [samples] [interval-sec]
# events.jsonl: one JSON object per line: {"t": <seconds since start>, "type": "...", ...}
set -euo pipefail
scenario=${1:?scenario.json}; events=${2:?events.jsonl}; out=${3:?out dir}
samples=${4:-60}; interval=${5:-15}
root=$(cd "$(dirname "$0")/../.." && pwd)
"$root/ops/crucible/preflight-native.sh"
cd "$root"
# Existing read-only benchmark capture (hearthcore/benchmark.py). It prints "Benchmark saved: <path>".
log=$(python3 -m hearthcore phase2-benchmark --samples "$samples" --interval "$interval") \
    || { echo "benchmark capture failed; cannot classify as success"; exit 1; }
echo "$log"
bench=$(printf '%s\n' "$log" | sed -n 's/^Benchmark saved: //p' | head -n 1)
[ -f "$bench" ] || { echo "benchmark artifact not found"; exit 1; }
python3 -m hearthcore.crucible ingest "$scenario" --benchmark "$bench" --events "$events" --out "$out" \
    --event-map experiments/event_maps/companion_events.json
