#!/usr/bin/env bash
# #360 fixture spell fix, part 1: DRY RUN ONLY. Lists, per dungeon-lab bot, the class trainer spells with
# required level <= the fixture level that the bot does not know (matched by spell family, not rank).
# Read-only: SELECT queries only. It does NOT learn anything. Learning is not implemented yet (see PR body:
# docs/dungeon-lab-fixture.md says .learn needs an in-game target, so the console path is unverified).
#
# Usage: ops/lab_trainer_gap.sh <fixture-level>      (18, 21 or 24)
set -euo pipefail

LEVEL="${1:-}"
case "$LEVEL" in 18|21|24) ;; *) echo "usage: $0 <18|21|24>" >&2; exit 2 ;; esac

LAB_ACCOUNT="DUNGEONLAB"
GUID_LO=1670
GUID_HI=1674

q() { docker exec ac-database sh -c "mysql -uroot -p\"\$MYSQL_ROOT_PASSWORD\" -N -e \"$1\" 2>/dev/null"; }

# 5-GUID guard: exactly the five lab bots on the lab account, or refuse.
guard=$(q "SELECT COUNT(*) FROM acore_characters.characters c JOIN acore_auth.account a ON a.id=c.account WHERE c.guid BETWEEN $GUID_LO AND $GUID_HI AND a.username='$LAB_ACCOUNT'")
if [ "$guard" != "5" ]; then
  echo "ERROR: expected 5 lab bots (GUIDs $GUID_LO-$GUID_HI on $LAB_ACCOUNT), got '$guard' — refusing" >&2
  exit 1
fi

# Read-only query: class trainers (Type=0, Requirement=class) teach spells with ReqLevel <= fixture level.
# Known spells are matched by the same spell family via the spell name (names come from the DBC, so this
# script prints spell ids; the family match is done by the caller with the DBC names).
rows=$(q "SELECT c.guid, c.class, ts.SpellId, ts.ReqLevel FROM acore_characters.characters c JOIN acore_world.trainer tr ON tr.Requirement=c.class AND tr.Type=0 JOIN acore_world.trainer_spell ts ON ts.TrainerId=tr.Id WHERE c.guid BETWEEN $GUID_LO AND $GUID_HI AND ts.ReqLevel<=$LEVEL ORDER BY c.guid, ts.SpellId")
known=$(q "SELECT guid, spell FROM acore_characters.character_spell WHERE guid BETWEEN $GUID_LO AND $GUID_HI")

echo "DRY RUN (no changes): trainer spells with ReqLevel <= $LEVEL missing by spell id, per lab bot"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
printf '%s\n' "$rows" | awk 'NF==4 {print $1" "$3" "$4}' > "$tmp/trainer.txt"
printf '%s\n' "$known" | awk 'NF==2 {print $1" "$2}' > "$tmp/known.txt"
awk 'NR==FNR {k[$1" "$2]=1; next} !(($1" "$2) in k) {print}' "$tmp/known.txt" "$tmp/trainer.txt"
