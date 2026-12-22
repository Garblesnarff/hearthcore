#!/usr/bin/env bash
# #360 fixture spell fix, part 2: offline SQL INSERT IGNORE into acore_characters.character_spell
# for the five dungeon-lab bots ONLY (GUIDs 1670-1674, account DUNGEONLAB).
#
# Rules (#360 Claude decision 2026-12-20):
#   1. Only while all 5 lab bots are verified offline (online=0) AND on account DUNGEONLAB (5/5).
#   2. Only class-trainer spells (tr.Type=0, tr.Requirement=c.class, ts.ReqSkillLine=0, ts.ReqLevel<=LEVEL),
#      excluding talent spells (Talent.dbc — required, aborts if empty/unreadable — plus character_talent)
#      and already-known spells.
#      Note: trainer_spell.ReqAbility1-3 is not checked (none present in the current lab-bot lists).
#   3. Verifies SHOW COLUMNS FROM acore_characters.character_spell (guid, spell, specMask) and copies
#      specMask from each bot's existing trained spell rows (never guesses columns).
#   4. Writes planned (not-yet-known) rows to ~/companion-tests/fixture-learned-<YYYYMMDD>.tsv before
#      executing a single atomic multi-row INSERT IGNORE guarded by WHERE NOT EXISTS (online != 0),
#      and reports the affected-row count via ROW_COUNT().
#   5. --dry-run prints planned rows and writes nothing (no DB writes, no TSV writes).
#
# Authorized SQL writes (enforced by tests/test_lab_fixture_learn_360.py):
#   - Single atomic INSERT IGNORE INTO acore_characters.character_spell (guid, spell, specMask)
#     SELECT v.guid, v.spell, v.specMask FROM (...) v WHERE NOT EXISTS (online != 0)
#
# NEVER touches family characters, named companions, or the guild bank. NEVER calls .learn all_myclass.
#
# Usage: ops/lab_fixture_learn.sh --level <18|21|24> [--dry-run] [--out-tsv <PATH>]
set -euo pipefail

LEVEL=""
DRY_RUN=0
OUT_TSV="${LAB_FIXTURE_LEARN_TSV:-$HOME/companion-tests/fixture-learned-$(date +%Y%m%d).tsv}"
LAB_ACCOUNT="DUNGEONLAB"
GUID_LO=1670
GUID_HI=1674
TALENT_DBC_CONTAINER="${LAB_FIXTURE_TALENT_DBC_CONTAINER:-ac-worldserver}"
TALENT_DBC_PATH="${LAB_FIXTURE_TALENT_DBC_PATH:-/azerothcore/env/dist/data/dbc/Talent.dbc}"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --level) LEVEL="${2:-}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --out-tsv) OUT_TSV="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

case "$LEVEL" in
  18|21|24) ;;
  *) echo "usage: $0 --level <18|21|24> [--dry-run] [--out-tsv <PATH>]" >&2; exit 2 ;;
esac

q() { docker exec ac-database sh -c "mysql -uroot -p\"\$MYSQL_ROOT_PASSWORD\" -N -e \"$1\" 2>/dev/null"; }

# 1. Strict 5-GUID DUNGEONLAB account guard (refuse on any mismatch).
guard=$(q "SELECT COUNT(*) FROM acore_characters.characters c JOIN acore_auth.account a ON a.id=c.account WHERE c.guid BETWEEN $GUID_LO AND $GUID_HI AND a.username='$LAB_ACCOUNT'")
if [ "$guard" != "5" ]; then
  echo "ERROR: expected 5 lab bots (GUIDs $GUID_LO-$GUID_HI on $LAB_ACCOUNT), got '$guard' — refusing" >&2
  exit 1
fi

# 2. Strict offline guard: all 5 lab bots must be offline (online=0) before any read-for-write / insert.
online_cnt=$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN $GUID_LO AND $GUID_HI AND online!=0")
if [ "$online_cnt" != "0" ]; then
  echo "ERROR: $online_cnt lab bot(s) online (expected 0) — refusing to modify character_spell" >&2
  exit 1
fi

# 3. Verify character_spell schema (do not guess columns).
cols=$(q "SHOW COLUMNS FROM acore_characters.character_spell" | awk '{print $1}' | paste -sd',' -)
if [ "$cols" != "guid,spell,specMask" ]; then
  echo "ERROR: unexpected acore_characters.character_spell columns: '$cols' (expected 'guid,spell,specMask')" >&2
  exit 1
fi

# 4. Copy dominant non-zero specMask per lab bot from existing trained rows.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

q "SELECT guid, specMask FROM (SELECT guid, specMask, COUNT(*) AS cnt FROM acore_characters.character_spell WHERE guid BETWEEN $GUID_LO AND $GUID_HI AND specMask > 0 GROUP BY guid, specMask) t ORDER BY guid ASC, cnt DESC, specMask ASC" > "$tmp/specmasks.txt"

# 5. Collect trainer gap rows (class trainers only: tr.Type=0, tr.Requirement=c.class, ReqSkillLine=0, ReqLevel<=LEVEL).
q "SELECT DISTINCT c.guid, c.name, ts.SpellId, ts.ReqLevel FROM acore_characters.characters c JOIN acore_world.trainer tr ON tr.Requirement=c.class AND tr.Type=0 JOIN acore_world.trainer_spell ts ON ts.TrainerId=tr.Id WHERE c.guid BETWEEN $GUID_LO AND $GUID_HI AND ts.ReqSkillLine=0 AND ts.ReqLevel<=$LEVEL ORDER BY c.guid, ts.SpellId" > "$tmp/trainer.txt"
q "SELECT guid, spell FROM acore_characters.character_spell WHERE guid BETWEEN $GUID_LO AND $GUID_HI" > "$tmp/known.txt"
q "SELECT DISTINCT spell FROM acore_characters.character_talent WHERE guid BETWEEN $GUID_LO AND $GUID_HI" > "$tmp/char_talents.txt"

# Required Talent.dbc spell-id exclusion so no talent spell can ever be inserted.
: > "$tmp/dbc_talents.txt"
if [ -n "${LAB_FIXTURE_TALENT_IDS_FILE:-}" ] && [ -r "${LAB_FIXTURE_TALENT_IDS_FILE}" ]; then
  cp "${LAB_FIXTURE_TALENT_IDS_FILE}" "$tmp/dbc_talents.txt"
elif docker exec "$TALENT_DBC_CONTAINER" test -r "$TALENT_DBC_PATH" 2>/dev/null; then
  docker exec "$TALENT_DBC_CONTAINER" cat "$TALENT_DBC_PATH" 2>/dev/null | python3 -c '
import struct, sys
data = sys.stdin.buffer.read()
if len(data) >= 20 and data[:4] == b"WDBC":
    _, nrec, nfld, rsize, _ = struct.unpack("<4sIIII", data[:20])
    out = set()
    for i in range(nrec):
        rec = struct.unpack("<" + "I"*nfld, data[20+i*rsize:20+(i+1)*rsize])
        for r in range(5):
            if rec[4+r]:
                out.add(rec[4+r])
    for sp in sorted(out):
        print(sp)
' > "$tmp/dbc_talents.txt" || true
fi

dbc_talent_cnt=$(grep -cE '^[0-9]+$' "$tmp/dbc_talents.txt" || true)
if [ "$dbc_talent_cnt" -eq 0 ]; then
  echo "ERROR: Talent.dbc spell ID list is empty (unreadable or failed to parse '$TALENT_DBC_PATH' in '$TALENT_DBC_CONTAINER') — refusing to proceed without talent exclusion" >&2
  exit 1
fi

# Build filtered plan: (guid, name, spell, reqLevel, specMask)
python3 - "$tmp/trainer.txt" "$tmp/known.txt" "$tmp/char_talents.txt" "$tmp/dbc_talents.txt" "$tmp/specmasks.txt" "$GUID_LO" "$GUID_HI" > "$tmp/plan.tsv" <<'PY'
import sys

trainer_p, known_p, ctal_p, dtal_p, sm_p, lo, hi = sys.argv[1:8]
lo, hi = int(lo), int(hi)

known = set()
for ln in open(known_p, encoding="utf-8"):
    parts = ln.split()
    if len(parts) >= 2:
        known.add((int(parts[0]), int(parts[1])))

talents = set()
for p in (ctal_p, dtal_p):
    for ln in open(p, encoding="utf-8"):
        s = ln.strip()
        if s.isdigit():
            talents.add(int(s))

spec_mask = {}
for ln in open(sm_p, encoding="utf-8"):
    parts = ln.split()
    if len(parts) >= 2:
        g, sm = int(parts[0]), int(parts[1])
        if g not in spec_mask:
            spec_mask[g] = sm

seen = set()
for ln in open(trainer_p, encoding="utf-8"):
    parts = ln.split()
    if len(parts) < 4:
        continue
    g, name, sp, req = int(parts[0]), parts[1], int(parts[2]), int(parts[3])
    if not (lo <= g <= hi):
        continue
    if (g, sp) in known or (g, sp) in seen:
        continue
    if sp in talents:
        continue
    if g not in spec_mask:
        sys.stderr.write(f"ERROR: no existing non-zero specMask found for guid {g}\n")
        sys.exit(1)
    seen.add((g, sp))
    print(f"{g}\t{name}\t{sp}\t{req}\t{spec_mask[g]}")
PY

plan_cnt=$(wc -l < "$tmp/plan.tsv" | tr -d ' ')

if [ "$DRY_RUN" = "1" ]; then
  echo "DRY RUN (no DB or TSV changes): $plan_cnt class-trainer spell(s) to learn for level <= $LEVEL (GUIDs $GUID_LO-$GUID_HI on $LAB_ACCOUNT)"
  printf "guid\tname\tspell\treqLevel\tspecMask\n"
  cat "$tmp/plan.tsv"
  exit 0
fi

if [ "$plan_cnt" = "0" ]; then
  echo "No missing class-trainer spells for level <= $LEVEL (GUIDs $GUID_LO-$GUID_HI); nothing to insert."
  exit 0
fi

# Read-back counts BEFORE insert
echo "character_spell count BEFORE insert:"
q "SELECT guid, COUNT(*) FROM acore_characters.character_spell WHERE guid BETWEEN $GUID_LO AND $GUID_HI GROUP BY guid ORDER BY guid"

# Re-verify offline immediately before writing TSV and executing atomic insert.
online_cnt=$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN $GUID_LO AND $GUID_HI AND online!=0")
if [ "$online_cnt" != "0" ]; then
  echo "ERROR: $online_cnt lab bot(s) came online before insert — aborting" >&2
  exit 1
fi

# Build validated multi-row SELECT union and write planned (not-yet-known) TSV rows BEFORE the insert.
rows_sql=""
row_cnt=0
: > "$tmp/out_rows.tsv"
while IFS=$'\t' read -r g name sp req sm; do
  [[ "$g" =~ ^[0-9]+$ && "$sp" =~ ^[0-9]+$ && "$sm" =~ ^[0-9]+$ ]] || continue
  if [ "$g" -lt "$GUID_LO" ] || [ "$g" -gt "$GUID_HI" ]; then
    echo "ERROR: guid $g outside $GUID_LO-$GUID_HI — aborting" >&2
    exit 1
  fi
  if [ "$row_cnt" -eq 0 ]; then
    rows_sql="SELECT $g AS guid, $sp AS spell, $sm AS specMask"
  else
    rows_sql="$rows_sql UNION ALL SELECT $g, $sp, $sm"
  fi
  printf "%s\t%s\t%s\n" "$g" "$sp" "$sm" >> "$tmp/out_rows.tsv"
  row_cnt=$((row_cnt + 1))
done < "$tmp/plan.tsv"

mkdir -p "$(dirname "$OUT_TSV")"
if [ ! -s "$OUT_TSV" ]; then
  printf "guid\tspell\tspecMask\n" > "$OUT_TSV"
fi
cat "$tmp/out_rows.tsv" >> "$OUT_TSV"

# Single atomic multi-row INSERT IGNORE guarded by NOT EXISTS (online != 0); report ROW_COUNT().
affected=$(q "INSERT IGNORE INTO acore_characters.character_spell (guid, spell, specMask) SELECT v.guid, v.spell, v.specMask FROM ($rows_sql) v WHERE NOT EXISTS (SELECT 1 FROM acore_characters.characters WHERE guid BETWEEN $GUID_LO AND $GUID_HI AND online!=0); SELECT ROW_COUNT();" | tail -n 1 | tr -d '[:space:]')
if ! [[ "$affected" =~ ^[0-9]+$ ]]; then
  echo "ERROR: unexpected ROW_COUNT() result: '$affected'" >&2
  exit 1
fi
if [ "$affected" -eq 0 ] && [ "$row_cnt" -gt 0 ]; then
  echo "ERROR: 0 of $row_cnt planned spell row(s) inserted (lab bot may have come online or rows already existed)" >&2
  exit 1
fi

echo "Affected rows: $affected (planned: $row_cnt) via atomic INSERT IGNORE; revert log written to $OUT_TSV"
echo "character_spell count AFTER insert:"
q "SELECT guid, COUNT(*) FROM acore_characters.character_spell WHERE guid BETWEEN $GUID_LO AND $GUID_HI GROUP BY guid ORDER BY guid"
