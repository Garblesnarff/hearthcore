#!/usr/bin/env bash
# Set the five dungeon-lab bots (GUIDs 1670-1674, account DUNGEONLAB ONLY) to a documented fixture level
# (18, 21, or 24) following docs/dungeon-lab-fixture.md: GM console commands only, plus the schedule toggle.
# NEVER touches family characters, named companions, or the guild bank.
#
# Authorized SQL writes (exact list — enforced by tests/test_lab_run_driver.py):
#   1. UPDATE acore_characters.companion_schedule SET days_mask=0 WHERE shift_group='dungeon-lab'
#   2. UPDATE acore_characters.companion_schedule SET days_mask=127 WHERE shift_group='dungeon-lab'
#
# Usage: ops/lab_fixture_level.sh --level <18|21|24> [--dry-run] [--log-file <PATH>]
set -euo pipefail

LEVEL=""
DRY_RUN=0
LOG_FILE="${LAB_FIXTURE_LOG_FILE:-}"
CONSOLE_SH="${WORLDSERVER_CONSOLE_SH:-$HOME/companion-tests/task-20261209/console.sh}"
LAB_NAMES=(Proofwarden Proofmend Proofshot Proofhex Proofblade)
LAB_ACCOUNT="${LAB_FIXTURE_ACCOUNT:-DUNGEONLAB}"
WAIT_POLLS="${LAB_FIXTURE_WAIT_POLLS:-90}"
WAIT_SLEEP="${LAB_FIXTURE_WAIT_SLEEP:-2}"
SCHEDULE_OPEN=0

while [ $# -gt 0 ]; do
  case "$1" in
    --level)    LEVEL="${2:-}"; shift 2 ;;
    --log-file) LOG_FILE="${2:-}"; shift 2 ;;
    --dry-run)  DRY_RUN=1; shift ;;
    -h|--help)  sed -n '2,10p' "$0"; exit 0 ;;
    *)          echo "ERROR: unknown argument: $1" >&2; exit 2 ;;
  esac
done

case "$LEVEL" in
  18|21|24) ;;
  *) echo "ERROR: --level must be one of 18, 21, 24 (got '${LEVEL}')" >&2; exit 2 ;;
esac

PREV_LEVEL=$((LEVEL - 1))
EXPECTED_TALENTS=$((LEVEL - 9))

log() {
  local line="$(date -Is) $*"
  echo "$line"
  if [ -n "$LOG_FILE" ]; then
    mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null || true
    echo "$line" >> "$LOG_FILE" 2>/dev/null || true
  fi
}

q() { docker exec ac-database sh -c "mysql -uroot -p\"\$MYSQL_ROOT_PASSWORD\" -N -e \"$1\" 2>/dev/null"; }
con() {
  local out rc=0
  out=$("$CONSOLE_SH" "$1") || rc=$?
  if [ "$rc" -ne 0 ]; then
    # console.sh detaches docker attach via ctrl-p ctrl-q, which exits 1 while printing "after: running".
    if [ "$rc" -ne 1 ] || ! echo "$out" | grep -q "after: running"; then
      log "ERROR: console command failed (rc=$rc): $1 ($out)"
      return 1
    fi
  fi
  if echo "$out" | grep -qiE "player not found|syntax|does not exist|error:"; then
    log "ERROR: console command rejected ($1): $out"
    return 1
  fi
}

cleanup() {
  if [ "$SCHEDULE_OPEN" = 1 ]; then
    log "cleanup: resetting dungeon-lab schedule days_mask=0"
    q "UPDATE acore_characters.companion_schedule SET days_mask=0 WHERE shift_group='dungeon-lab'" >/dev/null || true
    "$CONSOLE_SH" ".companion schedule reload" >/dev/null 2>&1 || true
    SCHEDULE_OPEN=0
  fi
}
trap cleanup EXIT
trap 'cleanup; exit 143' TERM
trap 'cleanup; exit 130' INT

if [ "$DRY_RUN" = 1 ]; then
  log "DRY RUN: would set lab bots (${LAB_NAMES[*]}, guids 1670-1674, account $LAB_ACCOUNT) to level $LEVEL (offline $PREV_LEVEL -> online $LEVEL, expected $EXPECTED_TALENTS talent pts, XP=0)."
  exit 0
fi

# 0. Refuse if any human is online (NOT EXISTS avoids NULL-set traps).
humans=$(q "SELECT COUNT(*) FROM acore_characters.characters c JOIN acore_auth.account a ON a.id=c.account WHERE c.online=1 AND a.username NOT LIKE 'RNDBOT%' AND a.username != '$LAB_ACCOUNT' AND NOT EXISTS (SELECT 1 FROM acore_characters.companion_schedule cs WHERE cs.name = c.name) AND c.guid NOT BETWEEN 1670 AND 1674")
if [[ ! "$humans" =~ ^[0-9]+$ ]] || [ "$humans" != "0" ]; then
  log "ERROR: humans online ('$humans') — refusing to modify lab fixture"
  exit 1
fi

# 1. Verify every target name resolves strictly to GUID 1670-1674 on account $LAB_ACCOUNT before ANY GM command.
for name in "${LAB_NAMES[@]}"; do
  verified=$(q "SELECT COUNT(*) FROM acore_characters.characters c JOIN acore_auth.account a ON a.id=c.account WHERE c.name='$name' AND c.guid BETWEEN 1670 AND 1674 AND a.username='$LAB_ACCOUNT'")
  if [ "$verified" != "1" ]; then
    log "ERROR: character '$name' did not verify as GUID 1670-1674 on account $LAB_ACCOUNT (got '$verified') — aborting"
    exit 1
  fi
done
log "Verified all 5 lab bots (${LAB_NAMES[*]}) map to GUIDs 1670-1674 on account $LAB_ACCOUNT."

log "Step 1: logging out dungeon-lab bots..."
q "UPDATE acore_characters.companion_schedule SET days_mask=0 WHERE shift_group='dungeon-lab'"
con ".companion schedule reload"
for _ in $(seq 1 "$WAIT_POLLS"); do
  on=$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1")
  [ "$on" = "0" ] && break
  [ "$WAIT_SLEEP" -gt 0 ] && sleep "$WAIT_SLEEP"
done
[ "$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1")" = "0" ] || {
  log "ERROR: lab bots did not log out"
  exit 1
}

log "Step 2: offline commands -> level $PREV_LEVEL, revive, Stormwind..."
for name in "${LAB_NAMES[@]}"; do
  con ".character level $name $PREV_LEVEL"
  con ".revive $name"
  con ".tele name $name Stormwind"
done

log "Step 3: logging in dungeon-lab bots..."
SCHEDULE_OPEN=1
q "UPDATE acore_characters.companion_schedule SET days_mask=127 WHERE shift_group='dungeon-lab'"
con ".companion schedule reload"
for _ in $(seq 1 "$WAIT_POLLS"); do
  on=$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1")
  [ "$on" = "5" ] && break
  [ "$WAIT_SLEEP" -gt 0 ] && sleep "$WAIT_SLEEP"
done
[ "$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1")" = "5" ] || {
  log "ERROR: lab bots did not log in"
  exit 1
}

log "Step 4: online level-up -> $LEVEL (triggers AutoPickTalents) + .saveall..."
for name in "${LAB_NAMES[@]}"; do
  con ".character level $name $LEVEL"
done
[ "$WAIT_SLEEP" -gt 0 ] && sleep 5
con ".saveall"
[ "$WAIT_SLEEP" -gt 0 ] && sleep 3

log "Step 5: logging out dungeon-lab bots and verifying fixture..."
q "UPDATE acore_characters.companion_schedule SET days_mask=0 WHERE shift_group='dungeon-lab'"
con ".companion schedule reload"
SCHEDULE_OPEN=0
for _ in $(seq 1 "$WAIT_POLLS"); do
  on=$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1")
  [ "$on" = "0" ] && break
  [ "$WAIT_SLEEP" -gt 0 ] && sleep "$WAIT_SLEEP"
done
[ "$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1")" = "0" ] || {
  log "ERROR: lab bots did not log out after level-up"
  exit 1
}

ok_lvl=$(q "SELECT COUNT(*) FROM acore_characters.characters c WHERE c.guid BETWEEN 1670 AND 1674 AND c.level=$LEVEL AND c.xp=0 AND EXISTS (SELECT 1 FROM acore_characters.character_talent t WHERE t.guid=c.guid)")
bad_gear=$(q "SELECT COUNT(*) FROM acore_characters.character_inventory ci JOIN acore_characters.item_instance ii ON ii.guid=ci.item JOIN acore_world.item_template it ON it.entry=ii.itemEntry WHERE ci.guid BETWEEN 1670 AND 1674 AND ci.bag=0 AND ci.slot<19 AND it.RequiredLevel>$LEVEL")
log "Fixture check: ok_lvl=$ok_lvl/5 bad_gear=$bad_gear (expected 5/5 and 0)"
[ "$ok_lvl" = "5" ] && [ "$bad_gear" = "0" ]
