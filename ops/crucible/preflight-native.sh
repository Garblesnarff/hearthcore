#!/usr/bin/env bash
# Read-only check of the prerequisites for the FIRST real dungeon experiment.
# Run it on the machine that hosts the ISOLATED staging realm. It changes nothing.
# Required: HEARTHCORE_CRUCIBLE_DATA_DIR = folder you extracted from YOUR OWN 3.3.5a client (dbc maps vmaps mmaps).
set -u
fail=0
need() { if eval "$2"; then echo "OK      $1"; else echo "MISSING $1"; fail=1; fi; }
data=${HEARTHCORE_CRUCIBLE_DATA_DIR:-}
need "HEARTHCORE_CRUCIBLE_DATA_DIR set" '[ -n "$data" ]'
for d in dbc maps vmaps mmaps; do need "client data: $data/$d" '[ -n "$data" ] && [ -d "$data/$d" ] && [ -n "$(ls -A "$data/$d" 2>/dev/null | head -1)" ]'; done
need "staging flag HEARTHCORE_CRUCIBLE_NATIVE=1" '[ "${HEARTHCORE_CRUCIBLE_NATIVE:-}" = 1 ]'
need "worldserver process running" 'pgrep -x worldserver >/dev/null'
need "NOT the production host (set HEARTHCORE_CRUCIBLE_ISOLATED=1 to confirm this is a disposable realm)" '[ "${HEARTHCORE_CRUCIBLE_ISOLATED:-}" = 1 ]'
need "python3 >= 3.11" 'python3 -c "import sys; sys.exit(sys.version_info<(3,11))"'
need "Coop.Enabled is documented as staging-only (read docs/crucible/FIRST_DUNGEON_EXPERIMENT.md)" 'true'
[ "$fail" = 0 ] && echo "preflight passed" || echo "preflight FAILED: do not start the experiment"
exit "$fail"
