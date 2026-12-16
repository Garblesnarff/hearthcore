#!/usr/bin/env bash
# Set the five dungeon-lab bots (GUIDs 1670-1674 ONLY) to a documented fixture level (18, 21, or 24)
# following docs/dungeon-lab-fixture.md: GM console commands only, plus the schedule days_mask toggle.
# NEVER touches family characters, named companions, or the guild bank.
#
# Usage: ops/lab_fixture_level.sh --level <18|21|24> [--dry-run]
set -euo pipefail

LEVEL=""
DRY_RUN=0
CONSOLE_SH="${WORLDSERVER_CONSOLE_SH:-$HOME/companion-tests/task-20261209/console.sh}"
LAB_NAMES=(Proofwarden Proofmend Proofshot Proofhex Proofblade)

while [ $# -gt 0 ]; do
  case "$1" in
    --level)   LEVEL="${2:-}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *)         echo "ERROR: unknown argument: $1" >&2; exit 2 ;;
  esac
done

case "$LEVEL" in
  18|21|24) ;;
  *) echo "ERROR: --level must be one of 18, 21, 24 (got '${LEVEL}')" >&2; exit 2 ;;
esac

PREV_LEVEL=$((LEVEL - 1))
EXPECTED_TALENTS=$((LEVEL - 9))

q() { docker exec ac-database sh -c "mysql -uroot -p\"\$MYSQL_ROOT_PASSWORD\" -N -e \"$1\" 2>/dev/null"; }
con() { "$CONSOLE_SH" "$1"; }

if [ "$DRY_RUN" = 1 ]; then
  echo "DRY RUN: would set lab bots (${LAB_NAMES[*]}, guids 1670-1674) to level $LEVEL (offline $PREV_LEVEL -> online $LEVEL, expected $EXPECTED_TALENTS talent pts, XP=0)."
  exit 0
fi

humans=$(q "SELECT COUNT(*) FROM acore_characters.characters c JOIN acore_auth.account a ON a.id=c.account WHERE c.online=1 AND a.username NOT LIKE 'RNDBOT%' AND c.guid NOT IN (SELECT character_guid FROM acore_characters.companion_schedule) AND c.guid NOT BETWEEN 1670 AND 1674")
if [ "${humans:-1}" != "0" ]; then
  echo "ERROR: humans online ($humans) — refusing to modify lab fixture" >&2
  exit 1
fi

echo "Step 1: logging out dungeon-lab bots..."
q "UPDATE acore_characters.companion_schedule SET days_mask=0 WHERE shift_group='dungeon-lab'"
con ".companion schedule reload"
for _ in $(seq 1 90); do
  on=$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1")
  [ "$on" = "0" ] && break
  sleep 2
done
[ "$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1")" = "0" ] || {
  echo "ERROR: lab bots did not log out" >&2; exit 1
}

echo "Step 2: offline commands -> level $PREV_LEVEL, revive, Stormwind..."
for name in "${LAB_NAMES[@]}"; do
  con ".character level $name $PREV_LEVEL"
  con ".revive $name"
  con ".tele name $name Stormwind"
done

echo "Step 3: logging in dungeon-lab bots..."
q "UPDATE acore_characters.companion_schedule SET days_mask=127 WHERE shift_group='dungeon-lab'"
con ".companion schedule reload"
for _ in $(seq 1 90); do
  on=$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1")
  [ "$on" = "5" ] && break
  sleep 2
done
[ "$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1")" = "5" ] || {
  echo "ERROR: lab bots did not log in" >&2; exit 1
}

echo "Step 4: online level-up -> $LEVEL (triggers AutoPickTalents) + .saveall..."
for name in "${LAB_NAMES[@]}"; do
  con ".character level $name $LEVEL"
done
sleep 5
con ".saveall"
sleep 3

echo "Step 5: logging out dungeon-lab bots and verifying fixture..."
q "UPDATE acore_characters.companion_schedule SET days_mask=0 WHERE shift_group='dungeon-lab'"
con ".companion schedule reload"
for _ in $(seq 1 90); do
  on=$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1")
  [ "$on" = "0" ] && break
  sleep 2
done

ok_lvl=$(q "SELECT COUNT(*) FROM acore_characters.characters c WHERE c.guid BETWEEN 1670 AND 1674 AND c.level=$LEVEL AND c.xp=0 AND EXISTS (SELECT 1 FROM acore_characters.character_talent t WHERE t.guid=c.guid)")
bad_gear=$(q "SELECT COUNT(*) FROM acore_characters.character_inventory ci JOIN acore_characters.item_instance ii ON ii.guid=ci.item JOIN acore_world.item_template it ON it.entry=ii.itemEntry WHERE ci.guid BETWEEN 1670 AND 1674 AND ci.bag=0 AND ci.slot<19 AND it.RequiredLevel>$LEVEL")
echo "Fixture check: ok_lvl=$ok_lvl/5 bad_gear=$bad_gear (expected 5/5 and 0)"
[ "$ok_lvl" = "5" ] && [ "$bad_gear" = "0" ]
