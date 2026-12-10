#!/usr/bin/env bash
# Export ONE finished telemetry attempt from the STAGING realm database into a capture folder.
# Usage: export-telemetry.sh <scenario_id> <attempt> <out-dir> [benchmark.json]
# Read-only: two fixed SELECTs on companion_telemetry_events / companion_telemetry_counters.
# Needs the usual HEARTHCORE_DB_* variables pointing at the STAGING database, never the live realm.
set -euo pipefail
sid=${1:?scenario_id}; attempt=${2:?attempt}; out=${3:?out dir}; bench=${4:-}
[ "${HEARTHCORE_CRUCIBLE_ISOLATED:-}" = 1 ] || { echo "Refusing: set HEARTHCORE_CRUCIBLE_ISOLATED=1 to confirm the database is a disposable staging realm." >&2; exit 1; }
case "${HEARTHCORE_DB_NAME:-}" in *live*|acore_characters) echo "Refusing: HEARTHCORE_DB_NAME looks like a live database ('${HEARTHCORE_DB_NAME:-}')." >&2; exit 1;; esac
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
args=(--scenario-id "$sid" --attempt "$attempt" --out "$out")
[ -n "$bench" ] && args+=(--benchmark "$bench")
# Provenance: the revisions you built and ran. Export them first, for example:
#   export CRUCIBLE_REVISIONS="core_sha=<sha> mod_playerbots_sha=<sha> hearthcore_sha=<sha>"
for kv in ${CRUCIBLE_REVISIONS:-}; do args+=(--revision "$kv"); done
exec python3 -m hearthcore.crucible export-telemetry "${args[@]}"
