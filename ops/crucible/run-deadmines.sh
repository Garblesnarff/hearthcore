#!/usr/bin/env bash
# Autonomous Deadmines experiment driver. It never starts, stops or provisions a server and never touches a live realm.
#
#   run-deadmines.sh --synthetic <out-dir> [variant] [seed]   write a SYNTHETIC capture and analyse it (pipeline proof only)
#   run-deadmines.sh --collect <out-dir> <attempt>            after a staging run: copy logs, export telemetry, write capture.json
#   run-deadmines.sh --analyze <capture-dir>                  score ten stages for one capture
#   run-deadmines.sh --compare <baseline-dir>... -- <candidate-dir>...   guard exit: 0 ok/warn, 3 inconclusive, 4 block
#   run-deadmines.sh --procedure                              print the manual steps
#
# --collect needs: HEARTHCORE_CRUCIBLE_ISOLATED=1 (staging realm), HEARTHCORE_DB_* for the STAGING database,
# HEARTHCORE_LOG_DIR (folder with Playerbots.log and Server.log), and optionally HEARTHCORE_ROLES='{"101":"tank",...}'.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
scenario=deadmines-autonomous
py() { python3 -m hearthcore.crucible "$@"; }
case "${1:-}" in
  --procedure)
    cat <<'TXT'
Deadmines experiment, manual steps on a STAGING realm (never the live Acer realm):
 1. Build the worldserver from a tree that includes the Crucible telemetry hooks. Set AiPlayerbot.Companion.Telemetry.Enable=1.
 2. Start the sampler in a second shell:  ops/crucible/sample-live-positions.sh <logs>/live_positions.json <out>/live_positions.jsonl
 3. In the console or as a GM:  .companion telemetry begin deadmines-autonomous <attempt>
 4. Let the five companions run the dungeon unattended. Do not command them.
 5. When the run ends or the stall window (600 s without progress) passes:  .companion telemetry end
 6. Stop the sampler. Run:  ops/crucible/run-deadmines.sh --collect <out> <attempt>
 7. Analyse:  ops/crucible/run-deadmines.sh --analyze <out>
 8. Repeat at least 4 times per build (baseline and candidate), then --compare.
TXT
    ;;
  --synthetic)
    out=${2:?out dir}; variant=${3:-completed}; seed=${4:-0}
    python3 -c 'import sys; from hearthcore.crucible.deadmines_fixture import write_capture; write_capture(sys.argv[1], seed=int(sys.argv[3]), variant=sys.argv[2])' "$out" "$variant" "$seed"
    py deadmines-analyze "$out" --out "$out"
    ;;
  --collect)
    out=${2:?out dir}; attempt=${3:?attempt}
    [ "${HEARTHCORE_CRUCIBLE_ISOLATED:-}" = 1 ] || { echo "Refusing: set HEARTHCORE_CRUCIBLE_ISOLATED=1 (staging realm only)." >&2; exit 1; }
    logs=${HEARTHCORE_LOG_DIR:?HEARTHCORE_LOG_DIR}
    mkdir -p "$out"
    for f in Playerbots.log Server.log; do [ -r "$logs/$f" ] && cp "$logs/$f" "$out/$f" || echo "warning: $logs/$f missing; its metrics will read no_evidence" >&2; done
    bash ops/crucible/export-telemetry.sh "$scenario" "$attempt" "$out"
    python3 - "$out" <<'PY'
import json, os, sys
d = sys.argv[1]
p = os.path.join(d, "capture.json")
meta = json.load(open(p)) if os.path.exists(p) else {}
if os.environ.get("HEARTHCORE_ROLES"):
    meta["roles"] = json.loads(os.environ["HEARTHCORE_ROLES"])
meta["synthetic"] = False
json.dump(meta, open(p, "w"), indent=1, sort_keys=True)
PY
    echo "Collected into $out. Copy live_positions.jsonl there too if you ran the sampler."
    ;;
  --analyze)
    py deadmines-analyze "${2:?capture dir}" --out "$2"
    ;;
  --compare)
    shift; base=(); cand=(); side=base
    for a in "$@"; do if [ "$a" = "--" ]; then side=cand; elif [ $side = base ]; then base+=("$a"); else cand+=("$a"); fi; done
    [ ${#base[@]} -gt 0 ] && [ ${#cand[@]} -gt 0 ] || { echo "usage: --compare <baseline>... -- <candidate>..." >&2; exit 1; }
    exec python3 -m hearthcore.crucible deadmines-compare --baseline "${base[@]}" --candidate "${cand[@]}"
    ;;
  *) sed -n 2,12p "$0"; exit 1 ;;
esac
