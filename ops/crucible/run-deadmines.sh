#!/usr/bin/env bash
# Autonomous Deadmines experiment driver. It never starts, stops or provisions a server and never touches a live realm.
#
#   run-deadmines.sh --synthetic <out-dir> [variant] [seed]   write a SYNTHETIC capture and analyse it (pipeline proof only)
#   run-deadmines.sh --begin <out-dir>                        record the start boundary and log offsets (run BEFORE `telemetry begin`)
#   run-deadmines.sh --collect <out-dir> <attempt>            after a staging run: export telemetry, write bounded evidence + identity
#   run-deadmines.sh --analyze <capture-dir>                  score ten stages for one capture
#   run-deadmines.sh --compare <baseline-dir>... -- <candidate-dir>...   guard exit: 0 ok/warn, 3 inconclusive, 4 block, 5 invalid input
#   run-deadmines.sh --procedure                              print the manual steps
#
# --begin / --collect need: HEARTHCORE_DB_HOST/PORT/NAME identifying a lab database, plus HEARTHCORE_CRUCIBLE_ISOLATED=1, HEARTHCORE_LOG_DIR (folder with Playerbots.log and
# Server.log). --collect also needs: HEARTHCORE_DB_* for the STAGING database, HEARTHCORE_PARTICIPANTS (JSON file with the five
# declared characters), HEARTHCORE_BUILD_REVISION (core + module revisions that were built), HEARTHCORE_CONFIG_FILES (space
# separated config files that ran; only their hash is stored), HEARTHCORE_LOG_UTC_OFFSET_MINUTES (the log clock, usually 0
# or your local offset) and the explicit declarations HEARTHCORE_GM_INTERVENTION=0|1 and HEARTHCORE_HUMAN_INTERVENTION=0|1.
# Logs are NEVER copied whole: only the bytes written since --begin, only the lines the analysis can use.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
scenario=deadmines-autonomous
py() { python3 -m hearthcore.crucible "$@"; }
need_staging() { python3 -m hearthcore.crucible verify-target >&2 || { echo "Refusing: HEARTHCORE_DB_* does not positively identify a lab database (127.0.0.1, port 33300-33399, lab_*; HEARTHCORE_CRUCIBLE_ISOLATED=1 is only an extra confirmation)." >&2; exit 1; }; }
case "${1:-}" in
  --procedure)
    cat <<'TXT'
Deadmines experiment, manual steps on a STAGING realm (never the live Acer realm):
 1. Build the worldserver from a tree that includes the Crucible telemetry hooks. Set AiPlayerbot.Companion.Telemetry.Enable=1.
    Write the five declared characters to a file, for example participants.json:
      [{"guid":101,"role":"tank","name":"Tankbot"}, {"guid":102,"role":"healer","name":"Healbot"}, {"guid":103,"role":"damage","name":"Dpsone"},
       {"guid":104,"role":"damage","name":"Dpstwo"}, {"guid":105,"role":"damage","name":"Dpsthree"}]
 2. Record the start boundary:  ops/crucible/run-deadmines.sh --begin <out>
 3. Start the sampler in a second shell:  ops/crucible/sample-live-positions.sh <logs>/live_positions.json <out>/live_positions.jsonl
 4. In the console or as a GM:  .companion telemetry begin deadmines-autonomous <attempt>
 5. Let the five companions run the dungeon unattended. Do not command them. If anyone (GM or human) helps, say so in step 7.
 6. When the run ends or the stall window (600 s without progress) passes:  .companion telemetry end
    Wait 30 s: the server writes the rows asynchronously. --collect re-exports until the row count matches the producer's own count.
 7. Stop the sampler. Declare intervention explicitly, then collect:
      export HEARTHCORE_GM_INTERVENTION=0 HEARTHCORE_HUMAN_INTERVENTION=0    # 1 if anyone helped
      ops/crucible/run-deadmines.sh --collect <out> <attempt>
 8. Analyse:  ops/crucible/run-deadmines.sh --analyze <out>
 9. Repeat at least 6 valid runs per build (baseline and candidate), then --compare. Keep a count of ALL attempts:
    an attempt that never entered the dungeon cannot be a valid capture, but it is still a failed attempt.
TXT
    ;;
  --synthetic)
    out=${2:?out dir}; variant=${3:-completed}; seed=${4:-0}
    python3 -c 'import sys; from hearthcore.crucible.deadmines_fixture import write_capture; write_capture(sys.argv[1], seed=int(sys.argv[3]), variant=sys.argv[2])' "$out" "$variant" "$seed"
    py deadmines-analyze "$out" --out "$out"
    ;;
  --begin)
    need_staging
    out=${2:?out dir}; logs=${HEARTHCORE_LOG_DIR:?HEARTHCORE_LOG_DIR}
    py deadmines-begin --out "$out" --playerbots-log "$logs/Playerbots.log" --server-log "$logs/Server.log"
    ;;
  --collect)
    need_staging
    out=${2:?out dir}; attempt=${3:?attempt}
    [ -f "$out/begin.json" ] || { echo "Refusing: $out/begin.json missing. Run --begin before the run." >&2; exit 1; }
    parts=${HEARTHCORE_PARTICIPANTS:?HEARTHCORE_PARTICIPANTS (json file)}
    rev=${HEARTHCORE_BUILD_REVISION:?HEARTHCORE_BUILD_REVISION}
    off=${HEARTHCORE_LOG_UTC_OFFSET_MINUTES:?HEARTHCORE_LOG_UTC_OFFSET_MINUTES}
    cfgs=(); for f in ${HEARTHCORE_CONFIG_FILES:?HEARTHCORE_CONFIG_FILES}; do cfgs+=(--config-file "$f"); done
    ok=0
    for i in 1 2 3 4 5 6; do
      # An export failure is reported, not hidden. We keep going only because the flush check below fails when the
      # export is missing or short, and the final warning plus the analysis then mark the capture incomplete.
      if ! bash ops/crucible/export-telemetry.sh "$scenario" "$attempt" "$out"; then
        echo "export-telemetry FAILED (try $i of 6). Continuing only to the flush check: the capture stays INCOMPLETE unless a later try succeeds." >&2
      fi
      if py deadmines-flush-check "$out"; then ok=1; break; fi
      echo "telemetry not complete yet (try $i of 6); waiting for the server's asynchronous flush" >&2
      sleep 10
    done
    if [ $ok != 1 ]; then
      echo "WARNING: telemetry never matched the producer's row count (or the export kept failing). This capture is INCOMPLETE: the analysis will report it as invalid or inconclusive." >&2
    fi
    pos=(); [ -f "$out/live_positions.jsonl" ] && { mv "$out/live_positions.jsonl" "$out/live_positions.raw"; pos=(--positions "$out/live_positions.raw"); }
    py deadmines-finalize --out "$out" --participants "$parts" --build-revision "$rev" "${cfgs[@]}" \
      --log-utc-offset-minutes "$off" ${pos[@]+"${pos[@]}"}
    # the unfiltered sampler output holds every online player's position: do not keep it beside the evidence
    rm -f "$out/live_positions.raw"
    echo "Collected into $out (bounded, filtered). The raw logs were not copied."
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
  *) sed -n 2,16p "$0"; exit 1 ;;
esac
