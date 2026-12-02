#!/usr/bin/env bash
# Reproducible build of the Hearthcore modified worldserver (core + mod-playerbots + companion overlay).
# Stages: fetch | overlay | configure | build | test | manifest | all     (default: all)
# See docs/native-build/REPRODUCE.md. Never deploys anything.
#
# Environment:
#   HC_NATIVE_DIR   work directory (default: $HOME/hearthcore-native). Holds acore/, build-<profile>/, logs/, out/
#   HC_PROFILE      gcc-release (default; host compiler, fast) | docker-parity (clang++ RelWithDebInfo, like apps/docker/Dockerfile)
#   HC_JOBS         parallel jobs (default: nproc)
#   HC_NO_GAPFILL=1 skip the reconstructed compile-only gap-fill (build is then EXPECTED to fail; proves the mirror gap)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
DIR="${HC_NATIVE_DIR:-$HOME/hearthcore-native}"
PROFILE="${HC_PROFILE:-gcc-release}"
JOBS="${HC_JOBS:-$(nproc)}"
STAGE="${1:-all}"
SRC="$DIR/acore"
MODULE="$SRC/modules/mod-playerbots"
BUILD="$DIR/build-$PROFILE"
LOGS="$DIR/logs"
OUT="$DIR/out"
mkdir -p "$LOGS" "$OUT"

pin() { python3 -c "import json,sys; d=json.load(open('$HERE/pins.json')); print(eval(sys.argv[1]))" "$1"; }
CORE_URL="$(pin "d['core']['url']")";   CORE_SHA="$(pin "d['core']['sha']")"
MOD_URL="$(pin "d['module']['url']")";  MOD_SHA="$(pin "d['module']['sha']")"

fetch_pinned() {  # url sha dir
  local url="$1" sha="$2" dir="$3"
  if [[ -d "$dir/.git" || -f "$dir/.git" ]]; then
    local head; head="$(git -C "$dir" rev-parse HEAD)"
    [[ "$head" == "$sha" ]] || { echo "ERROR: $dir is at $head, pin is $sha" >&2; exit 1; }
    echo "[fetch] $dir already at $sha"; return
  fi
  mkdir -p "$dir"; git -C "$dir" init -q; git -C "$dir" remote add origin "$url"
  git -C "$dir" fetch -q --depth=1 origin "$sha"      # full SHA only: GitHub refuses short SHAs
  git -C "$dir" checkout -q --detach FETCH_HEAD
  [[ "$(git -C "$dir" rev-parse HEAD)" == "$sha" ]] || { echo "ERROR: fetched revision mismatch" >&2; exit 1; }
  echo "[fetch] $dir at $sha"
}

do_fetch() {
  fetch_pinned "$CORE_URL" "$CORE_SHA" "$SRC"
  mkdir -p "$SRC/modules"
  fetch_pinned "$MOD_URL" "$MOD_SHA" "$MODULE"
}

do_overlay() {
  # The module checkout is pristine by contract: reset, then apply overlay, then gap-fill.
  git -C "$MODULE" checkout -q -- . && git -C "$MODULE" clean -fdq
  python3 "$HERE/verify-overlay.py" analyze --module "$MODULE" --json > "$OUT/overlay-analysis.json"
  python3 "$HERE/verify-overlay.py" apply --module "$MODULE"
  if [[ "${HC_NO_GAPFILL:-0}" != "1" ]]; then
    python3 "$HERE/gapfill/apply-gapfill.py" --module "$MODULE"
  else
    echo "[overlay] HC_NO_GAPFILL=1: build is expected to fail (mirror is incomplete)"
  fi
}

configure_flags() {
  local common=(-G Ninja -DTOOLS_BUILD=none -DSCRIPTS=static -DMODULES=static -DAPPS_BUILD=world-only
                -DCMAKE_C_COMPILER_LAUNCHER=ccache -DCMAKE_CXX_COMPILER_LAUNCHER=ccache -DCMAKE_EXPORT_COMPILE_COMMANDS=ON)
  case "$PROFILE" in
    gcc-release)   echo "${common[@]}" -DCMAKE_BUILD_TYPE=Release ;;
    docker-parity) echo "${common[@]}" -DCMAKE_BUILD_TYPE=RelWithDebInfo -DWITH_WARNINGS=ON \
                        -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_C_COMPILER=clang -DBoost_USE_STATIC_LIBS=ON ;;
    *) echo "unknown HC_PROFILE=$PROFILE" >&2; exit 2 ;;
  esac
}

do_configure() {
  command -v ccache >/dev/null || { echo "ERROR: ccache missing (apt-get install ccache)" >&2; exit 1; }
  # shellcheck disable=SC2046
  cmake -S "$SRC" -B "$BUILD" $(configure_flags) 2>&1 | tee "$LOGS/cmake-$PROFILE.log" | tail -3
}

do_build() {
  ccache -o sloppiness=pch_defines,time_macros,include_file_mtime >/dev/null   # same as apps/docker/Dockerfile; lets PCH builds cache
  ccache -z >/dev/null
  python3 "$HERE/timed.py" --out "$OUT/build-$PROFILE.usage.json" -- \
      ninja -C "$BUILD" -j"$JOBS" worldserver 2>&1 | tee "$LOGS/build-$PROFILE.log" | tail -3
  ccache -s > "$OUT/ccache-$PROFILE.txt" 2>&1 || true
}

do_test() {
  python3 "$HERE/run-native-tests.py" --out "$OUT/native-tests.json"
}

do_manifest() {
  python3 "$HERE/manifest.py" build --native-dir "$DIR" --profile "$PROFILE" --out "$OUT/manifest-$PROFILE.json"
  python3 "$HERE/manifest.py" validate "$OUT/manifest-$PROFILE.json"
}

case "$STAGE" in
  fetch) do_fetch ;; overlay) do_overlay ;; configure) do_configure ;; build) do_build ;;
  test) do_test ;; manifest) do_manifest ;;
  all) do_fetch; do_overlay; do_configure; do_build; do_test; do_manifest ;;
  *) echo "usage: $0 [fetch|overlay|configure|build|test|manifest|all]" >&2; exit 2 ;;
esac
