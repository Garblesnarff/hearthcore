#!/usr/bin/env bash
# Runs the MySQL integration tests the way CI does, against a throwaway MySQL container.
# `python3 -m unittest discover` skips these tests, so run this before pushing anything that touches SQL.
#
# Never points at the game database: the container has no network and is removed afterwards.
# It needs about 700 MB of memory. On the game host, do not run it while someone is playing.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
name="hearthcore-testdb-$$"
password=testrootpassword
image=${HEARTHCORE_TEST_MYSQL_IMAGE:-mysql:8.4}
work=$(mktemp -d)
cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT

docker run -d --name "$name" --network none --memory 700m \
    -e MYSQL_ROOT_PASSWORD="$password" -e MYSQL_DATABASE=acore_characters_test \
    "$image" --performance-schema=OFF --innodb-buffer-pool-size=64M >/dev/null

# The tests call a `mysql` client; give them the one inside the container.
mkdir -p "$work/bin" "$work/runtime"
cat > "$work/bin/mysql" <<SHIM
#!/bin/sh
exec docker exec -i -e MYSQL_PWD $name mysql --default-character-set=utf8mb4 "\$@"
SHIM
chmod +x "$work/bin/mysql"

ready=0
for _ in $(seq 90); do
    # TCP only answers once initialisation is over.
    if docker exec "$name" mysql -h127.0.0.1 -uroot -p"$password" -e 'SELECT 1' >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 2
done
[ "$ready" = 1 ] || { echo "MySQL did not start" >&2; exit 1; }

docker exec -i -e MYSQL_PWD="$password" "$name" mysql -h127.0.0.1 -uroot acore_characters_test \
    < "$root/ops/sql/companion_schema.sql"

cd "$root"
PATH="$work/bin:$PATH" HEARTHCORE_RUNTIME_DIR="$work/runtime" HEARTHCORE_TEST_DB=1 \
    HEARTHCORE_DB_HOST=127.0.0.1 HEARTHCORE_DB_PORT=3306 HEARTHCORE_DB_NAME=acore_characters_test \
    HEARTHCORE_DB_USER=root HEARTHCORE_DB_PASSWORD="$password" \
    python3 -m unittest tests/test_mysql_integration.py tests/test_crucible_telemetry_mysql.py "$@"
