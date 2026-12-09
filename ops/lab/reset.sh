#!/usr/bin/env bash
# Reset a LAB database to the synthetic fixture. Refuses non-lab targets. Drops and recreates ONLY the named lab_ database.
# Usage: reset.sh [--dry-run] HOST PORT DATABASE FIXTURE_DIR   (password from env LAB_DB_PASSWORD)
set -euo pipefail
DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY_RUN=1
  shift
fi
[[ $# -eq 4 ]] || { echo "usage: $0 [--dry-run] HOST PORT DATABASE FIXTURE_DIR" >&2; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"
python3 "$HERE/lab_guard.py" "$1" "$2" "$3" || exit 2
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "DRY-RUN: would drop/recreate $3 on $1:$2 as ${LAB_DB_USER:-lab_admin} and load $4/characters.sql"
  exit 0
fi
q() { MYSQL_PWD="${LAB_DB_PASSWORD:-}" mysql --protocol=TCP -h "$1" -P "$2" -u "${LAB_DB_USER:-lab_admin}" "${@:3}"; }
q "$1" "$2" -e "DROP DATABASE IF EXISTS \`$3\`; CREATE DATABASE \`$3\`;"
[[ -f "$4/schema.sql" ]] && q "$1" "$2" -D "$3" < "$4/schema.sql"
q "$1" "$2" -D "$3" < "$4/characters.sql"
echo "reset $3 from $4"
