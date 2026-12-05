#!/usr/bin/env bash
# Reset a LAB database to the synthetic fixture. Refuses non-lab targets. Drops and recreates ONLY the named lab_ database.
# Usage: reset.sh HOST PORT DATABASE FIXTURE_DIR   (password from env LAB_DB_PASSWORD)
set -euo pipefail
[[ $# -eq 4 ]] || { echo "usage: $0 HOST PORT DATABASE FIXTURE_DIR" >&2; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"
python3 "$HERE/lab_guard.py" "$1" "$2" "$3" || exit 2
q() { MYSQL_PWD="${LAB_DB_PASSWORD:-}" mysql -h "$1" -P "$2" -u "${LAB_DB_USER:-root}" "${@:3}"; }
q "$1" "$2" -e "DROP DATABASE IF EXISTS \`$3\`; CREATE DATABASE \`$3\`;"
[[ -f "$4/schema.sql" ]] && q "$1" "$2" -D "$3" < "$4/schema.sql"
q "$1" "$2" -D "$3" < "$4/characters.sql"
echo "reset $3 from $4"
