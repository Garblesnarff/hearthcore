#!/usr/bin/env bash
# Read-only evidence extraction from a LAB database. Refuses non-lab targets. Uses only SELECT, in a READ ONLY transaction.
# Usage: extract.sh HOST PORT DATABASE OUT_DIR   (password from env LAB_DB_PASSWORD; never on the command line)
set -euo pipefail
[[ $# -eq 4 ]] || { echo "usage: $0 HOST PORT DATABASE OUT_DIR" >&2; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"
python3 "$HERE/lab_guard.py" "$1" "$2" "$3" || exit 2
mkdir -p "$4"
for t in characters companion_events companion_proposals; do
  MYSQL_PWD="${LAB_DB_PASSWORD:-}" mysql --protocol=TCP -h "$1" -P "$2" -u "${LAB_DB_USER:-lab_ro}" -D "$3" --batch \
    -e "SET SESSION TRANSACTION READ ONLY; START TRANSACTION; SELECT * FROM \`$t\`; COMMIT;" > "$4/$t.tsv"
done
echo "extracted read-only from $3 into $4"
