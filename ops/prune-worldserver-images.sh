#!/usr/bin/env bash
# Remove old worldserver build images. Keeps: anything not tagged port-* (:master, keep-*, hand-made rollback tags),
# the image any container uses, and the newest KEEP port-* tags. Use --dry-run to list without removing.
set -euo pipefail
REPO="${REPO:-acore/ac-wotlk-worldserver}"
KEEP="${KEEP:-3}"
dry=0
[ "${1:-}" = "--dry-run" ] && dry=1

used="$(docker ps -aq | xargs -r docker inspect -f '{{.Image}}' | sed 's/^sha256://' | cut -c1-12 | sort -u)"
docker images "$REPO" --no-trunc --format '{{.CreatedAt}}|{{.Tag}}|{{.ID}}' |
    grep '|port-' | sort -r | tail -n +$((KEEP + 1)) |
    while IFS='|' read -r _ tag id; do
        id="${id#sha256:}"
        grep -qx "${id:0:12}" <<<"$used" && continue
        if [ "$dry" = 1 ]; then
            echo "would remove $REPO:$tag"
        else
            docker rmi "$REPO:$tag" >/dev/null && echo "removed $REPO:$tag"
        fi
    done
