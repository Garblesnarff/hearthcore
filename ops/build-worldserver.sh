#!/usr/bin/env bash
# Build the worldserver image without filling the disk. Usage: ops/build-worldserver.sh <label>
# Tags port-<label>-<date>, builds with -j 2, restores the Dockerfile through git, prunes old build images.
# Run under systemd-run --user so an out-of-memory kill does not take the terminal with it. Does not deploy.
set -euo pipefail
label="${1:?usage: build-worldserver.sh <label>}"
here="$(cd "$(dirname "$0")" && pwd)"
core="${CORE_DIR:-$HOME/AzerothCore/azerothcore-wotlk}"
min_free_gb="${MIN_FREE_GB:-8}"
tag="port-$label-$(date +%Y%m%d)"
log="${LOG_DIR:-$HOME/companion-tests/build-$tag}"
mkdir -p "$log"
cd "$core"

free_gb="$(df --output=avail -BG "$core" | tail -1 | tr -dc 0-9)"
if [ "$free_gb" -lt "$min_free_gb" ]; then
    echo "BUILD SKIPPED: ${free_gb}G free, need ${min_free_gb}G" | tee "$log/result"
    exit 1
fi
git diff --quiet -- apps/docker/Dockerfile || { echo "BUILD SKIPPED: Dockerfile has local changes" | tee "$log/result"; exit 1; }

# git restores the file even when the disk is full; copying a backup over it truncated it on 2026-12-04.
trap 'git -C "$core" checkout -q -- apps/docker/Dockerfile' EXIT
sed -i 's/-j $(($(nproc) + 1))/-j 2/' apps/docker/Dockerfile

if docker compose build ac-worldserver >"$log/build.log" 2>&1; then
    docker tag acore/ac-wotlk-worldserver:master "acore/ac-wotlk-worldserver:$tag"
    "$here/prune-worldserver-images.sh" >"$log/pruned.log" 2>&1 || true
    echo "BUILD OK $tag $(date)" >"$log/result"
else
    echo "BUILD FAILED $(date)" >"$log/result"
    exit 1
fi
