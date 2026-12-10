#!/usr/bin/env bash
# Export ONE finished telemetry attempt from the STAGING realm database into a capture folder.
# Usage: export-telemetry.sh <scenario_id> <attempt> <out-dir> [benchmark.json]
# Read-only: two fixed SELECTs on companion_telemetry_events / companion_telemetry_counters.
# Needs HEARTHCORE_DB_HOST/PORT/NAME pointing at a LAB database (127.0.0.1, port 33300-33399, lab_*). HEARTHCORE_CRUCIBLE_ISOLATED=1
# is an additional confirmation only. Defaults are refused: an empty host would mean the production container.
set -euo pipefail
sid=${1:?scenario_id}; attempt=${2:?attempt}; out=${3:?out dir}; bench=${4:-}
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
# Identity check, not a self-set flag: loopback IP, lab port 33300-33399, database lab_*, no acore_/live names.
# The Python command repeats this check and only runs single SELECT statements.
python3 -m hearthcore.crucible verify-target >&2 || { echo "Refusing: the HEARTHCORE_DB_* target is not positively identified as a lab database." >&2; exit 1; }
args=(--scenario-id "$sid" --attempt "$attempt" --out "$out")
[ -n "$bench" ] && args+=(--benchmark "$bench")
# Provenance: the revisions you built and ran. Export them first, for example:
#   export CRUCIBLE_REVISIONS="core_sha=<sha> mod_playerbots_sha=<sha> hearthcore_sha=<sha>"
for kv in ${CRUCIBLE_REVISIONS:-}; do args+=(--revision "$kv"); done
exec python3 -m hearthcore.crucible export-telemetry "${args[@]}"
