#!/usr/bin/env bash
# Guarded daily worldserver restart. Safe by default: it REFUSES (exit 0, nothing restarted) unless every check passes.
# Required environment (no defaults):
#   HEARTHCORE_HUMANS_ONLINE_CMD    command that prints the number of human players online (0 = nobody)
#   HEARTHCORE_LAB_RUN_ACTIVE_CMD   command that prints the number of lab runs in progress (0 = none)
#   HEARTHCORE_WORLD_RESTART_CMD    command that restarts the worldserver (run only after both checks print 0)
# A refusal is not a failure: the unit exits 0 so no failure alert is raised. A check that errors or prints a
# non-number also refuses. Exit 1 only when the restart command itself fails.
set -uo pipefail

refuse() { echo "REFUSED: $1"; exit 0; }

[[ -n "${HEARTHCORE_HUMANS_ONLINE_CMD:-}" ]] || refuse "HEARTHCORE_HUMANS_ONLINE_CMD is not set (cannot tell whether players are online)"
[[ -n "${HEARTHCORE_LAB_RUN_ACTIVE_CMD:-}" ]] || refuse "HEARTHCORE_LAB_RUN_ACTIVE_CMD is not set (cannot tell whether a lab run is active)"
[[ -n "${HEARTHCORE_WORLD_RESTART_CMD:-}" ]] || refuse "HEARTHCORE_WORLD_RESTART_CMD is not set (no restart command)"

humans="$(bash -c "$HEARTHCORE_HUMANS_ONLINE_CMD" 2>/dev/null | head -n1 | tr -d '[:space:]')" || humans=""
[[ "$humans" =~ ^[0-9]+$ ]] || refuse "humans-online command did not print a number"
(( humans == 0 )) || refuse "$humans human player(s) online"

lab="$(bash -c "$HEARTHCORE_LAB_RUN_ACTIVE_CMD" 2>/dev/null | head -n1 | tr -d '[:space:]')" || lab=""
[[ "$lab" =~ ^[0-9]+$ ]] || refuse "lab-run command did not print a number"
(( lab == 0 )) || refuse "$lab lab run(s) in progress"

echo "RESTARTING: no humans online, no lab run active"
bash -c "$HEARTHCORE_WORLD_RESTART_CMD"
rc=$?
echo "restart command exited $rc"
exit "$rc"
