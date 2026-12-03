#!/usr/bin/env bash
# READ-ONLY recovery of the installed Hearthcore server's native source inventory (run ON THE ACER).
#
# Purpose: capture, without changing anything, exactly what is installed: core + mod-playerbots revisions,
# dirty/untracked/stashed work, the complete modified-vs-upstream source inventory (a copy of those source
# files), build configuration, Docker configuration and the worldserver binary identity.
# The result is ONE directory you can tar and hand back. See docs/native-build/ACER_RECOVERY.md.
#
# Safety contract (tested by tests/test_acer_recover.py against a synthetic tree):
#   - Writes ONLY inside --out (a new, empty directory that must not be inside the inspected repositories).
#   - Never runs sudo, git add/commit/checkout/stash push/reset/clean, docker start/stop/exec-with-writes.
#     git runs with GIT_OPTIONAL_LOCKS=0 so even `git status` does not refresh the index.
#   - Refuses to run under sudo (SUDO_USER set). If docker needs privileges, that step is recorded as unavailable.
#   - Never captures secrets: .env files are recorded as KEY NAMES only; passwords/tokens/DB credentials in
#     conf and compose files are redacted; the whole output is scanned and the run FAILS if a secret pattern remains.
#
# Usage: acer-recover.sh [--out DIR] [--core DIR] [--module DIR] [--build DIR] [--container NAME]
#                        [--core-pin SHA] [--module-pin SHA] [--conf-dir DIR] [--max-copy-kib N]
set -uo pipefail
export GIT_OPTIONAL_LOCKS=0 LC_ALL=C

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="" CORE="${HOME}/AzerothCore/azerothcore-wotlk" MODULE="" BUILD="" CONTAINER="ac-worldserver"
CORE_PIN="" MODULE_PIN="" CONF_DIR="" MAX_COPY_KIB=2048

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) OUT="$2"; shift 2 ;;       --core) CORE="$2"; shift 2 ;;
    --module) MODULE="$2"; shift 2 ;; --build) BUILD="$2"; shift 2 ;;
    --container) CONTAINER="$2"; shift 2 ;;
    --core-pin) CORE_PIN="$2"; shift 2 ;; --module-pin) MODULE_PIN="$2"; shift 2 ;;
    --conf-dir) CONF_DIR="$2"; shift 2 ;; --max-copy-kib) MAX_COPY_KIB="$2"; shift 2 ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

die() { echo "acer-recover: $*" >&2; exit 2; }
[[ -z "${SUDO_USER:-}" ]] || die "refusing to run under sudo (this tool is read-only and never needs it)"
[[ -d "$CORE/.git" || -f "$CORE/.git" ]] || die "core checkout not found: $CORE (use --core)"
MODULE="${MODULE:-$CORE/modules/mod-playerbots}"
[[ -d "$MODULE/.git" || -f "$MODULE/.git" ]] || die "module checkout not found: $MODULE (use --module)"
[[ -n "$OUT" ]] || OUT="$PWD/acer-recovery-$(date -u +%Y%m%dT%H%M%SZ)"
CORE_ABS="$(cd "$CORE" && pwd)"; MODULE_ABS="$(cd "$MODULE" && pwd)"
OUT="$(realpath -m -- "$OUT")"          # resolve WITHOUT creating anything: the check must precede every write
case "$OUT/" in "$CORE_ABS"/*|"$MODULE_ABS"/*) die "--out must be OUTSIDE the inspected repositories" ;; esac
if [[ -e "$OUT" ]]; then [[ -d "$OUT" && -z "$(ls -A "$OUT")" ]] || die "--out must be an empty directory: $OUT"; fi
mkdir -p "$OUT" || die "cannot create $OUT"
mkdir -p "$OUT"/{core,module,build,docker,host,files}

STEPS="$OUT/steps.tsv"; : > "$STEPS"
note() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" >> "$STEPS"; }       # name status detail

# ---- redaction ---------------------------------------------------------------------------------------------
# Redacts values of secret-looking keys, DB connection strings and URL credentials. Reads stdin, writes stdout.
redact() {
  sed -E \
    -e 's#(://)[^/@[:space:]]+@#\1***REDACTED***@#g' \
    -e 's#^([-+]?[[:space:]]*[A-Za-z0-9_.-]*(Password|PASSWORD|password|Passwd|PASSWD|Token|TOKEN|token|Secret|SECRET|secret|ApiKey|API_KEY|APIKEY|Credential|CREDENTIAL|DatabaseInfo|DSN)[A-Za-z0-9_.-]*[[:space:]]*[=:][[:space:]]*).*#\1***REDACTED***#' \
    -e 's#(sk-ant-)[A-Za-z0-9_-]+#\1***REDACTED***#g' \
    -e 's#-----BEGIN [A-Z ]*PRIVATE KEY-----#***REDACTED-PRIVATE-KEY***#g'
}
gitq() { git -C "$1" "${@:2}" 2>&1; }   # read-only git, stderr merged for the record

# ---- git inventory for one checkout --------------------------------------------------------------------------
inventory_repo() {  # label dir pin default_branches...
  local label="$1" dir="$2" pin="$3" d="$OUT/$1"; shift 3
  gitq "$dir" rev-parse HEAD > "$d/head.txt"
  gitq "$dir" rev-parse --abbrev-ref HEAD > "$d/branch.txt"
  gitq "$dir" remote -v | redact > "$d/remotes.txt"
  gitq "$dir" branch -a -vv > "$d/branches.txt"
  gitq "$dir" log --oneline -40 > "$d/log-40.txt"
  gitq "$dir" reflog -n 40 > "$d/reflog-40.txt"
  gitq "$dir" status --porcelain=v1 --untracked-files=all > "$d/status.porcelain.txt"
  gitq "$dir" stash list > "$d/stash-list.txt"
  gitq "$dir" ls-files -m -o --exclude-standard > "$d/modified-or-untracked.txt"
  gitq "$dir" ls-files -o --exclude-standard > "$d/untracked.txt"
  gitq "$dir" submodule status > "$d/submodules.txt"
  # resolve the upstream pin: explicit, else merge-base with the first default branch that exists
  local resolved="" how=""
  if [[ -n "$pin" ]] && git -C "$dir" cat-file -e "$pin^{commit}" 2>/dev/null; then resolved="$(git -C "$dir" rev-parse "$pin^{commit}")"; how="explicit"; fi
  if [[ -z "$resolved" ]]; then
    local b
    for b in "$@"; do
      if git -C "$dir" rev-parse --verify -q "$b" >/dev/null; then
        resolved="$(git -C "$dir" merge-base HEAD "$b" 2>/dev/null)"; how="merge-base with $b"; [[ -n "$resolved" ]] && break
      fi
    done
  fi
  if [[ -z "$resolved" ]]; then
    printf 'UNRESOLVED\n' > "$d/pin.txt"; note "$label-pin" "unresolved" "pass --$label-pin <full sha>"
    : > "$d/diff-name-status-vs-pin.txt"
  else
    printf '%s\n' "$resolved" > "$d/pin.txt"; printf '%s\n' "$how" > "$d/pin-how.txt"; note "$label-pin" "ok" "$how"
    # committed changes since the pin AND working-tree changes (git diff <pin> covers both tracked states)
    gitq "$dir" diff --name-status "$resolved" > "$d/diff-name-status-vs-pin.txt"
    gitq "$dir" diff --stat "$resolved" > "$d/diff-stat-vs-pin.txt"
    gitq "$dir" diff --name-only "$resolved" > "$d/diff-names-vs-pin.txt"
    gitq "$dir" diff "$resolved" | redact > "$d/diff-vs-pin.patch"
    gitq "$dir" log --oneline "$resolved"..HEAD > "$d/commits-since-pin.txt"
  fi
  # complete modified source inventory = changed-vs-pin + untracked (deduplicated, sorted)
  cat "$d/diff-names-vs-pin.txt" "$d/untracked.txt" 2>/dev/null | sed '/^$/d' | sort -u > "$d/INVENTORY.txt"
}

inventory_repo core "$CORE_ABS" "$CORE_PIN" origin/Playerbot origin/master
inventory_repo module "$MODULE_ABS" "$MODULE_PIN" origin/master origin/test-staging

# ---- copy of every modified/untracked SOURCE file (size capped, text only, never .env/credentials) ---------------
copy_inventory() {  # label dir
  local label="$1" dir="$2" n=0 skipped=0 rel src dst
  : > "$OUT/files/$label.sha256"
  while IFS= read -r rel; do
    [[ -n "$rel" ]] || continue
    src="$dir/$rel"; [[ -f "$src" ]] || continue
    case "$rel" in
      *.cpp|*.h|*.hpp|*.cc|*.c|*.cmake|CMakeLists.txt|*.sql|*.dist|*.md|*.sh|*.py|*.json|*.yml|*.yaml|*.txt) ;;
      *) skipped=$((skipped+1)); continue ;;
    esac
    case "$rel" in .env|*/.env|*.env|*secret*|*credential*|*password*|*.pem|*.key) skipped=$((skipped+1)); continue ;; esac
    if (( $(stat -c %s "$src") > MAX_COPY_KIB*1024 )); then skipped=$((skipped+1)); continue; fi
    dst="$OUT/files/$label/$rel"; mkdir -p "$(dirname "$dst")"
    case "$rel" in
      *.dist|*.conf|*.yml|*.yaml|*.json) redact < "$src" > "$dst" ;;   # config-like: redact secrets
      *) cp -- "$src" "$dst" ;;                                          # source: byte-exact; the final scan guards secrets
    esac
    printf '%s  %s\n' "$(sha256sum < "$src" | cut -d' ' -f1)" "$rel" >> "$OUT/files/$label.sha256"   # hash of the ORIGINAL
    n=$((n+1))
  done < "$OUT/$label/INVENTORY.txt"
  note "copy-$label" "ok" "copied=$n skipped=$skipped"
}
copy_inventory core "$CORE_ABS"
copy_inventory module "$MODULE_ABS"

# ---- module list -----------------------------------------------------------------------------------------------
{ for m in "$CORE_ABS"/modules/*/; do
    [[ -d "$m" ]] || continue
    n="$(basename "$m")"
    if [[ -e "$m/.git" ]]; then printf '%s\t%s\t%s\n' "$n" "$(git -C "$m" rev-parse HEAD 2>/dev/null)" "$(git -C "$m" status --porcelain 2>/dev/null | wc -l) dirty-entries"
    else printf '%s\t(not a git checkout)\t-\n' "$n"; fi
  done; } > "$OUT/module/module-list.tsv"

# ---- build configuration ---------------------------------------------------------------------------------------
if [[ -z "$BUILD" ]]; then
  for c in "$CORE_ABS/build" "$CORE_ABS/../build" "$HOME/AzerothCore/build" "$CORE_ABS/var/build/obj"; do
    [[ -f "$c/CMakeCache.txt" ]] && { BUILD="$c"; break; }
  done
fi
if [[ -n "$BUILD" && -f "$BUILD/CMakeCache.txt" ]]; then
  grep -E '^(CMAKE_BUILD_TYPE|CMAKE_C_COMPILER|CMAKE_CXX_COMPILER|CMAKE_CXX_FLAGS[A-Z_]*|CMAKE_C_FLAGS[A-Z_]*|CMAKE_EXE_LINKER_FLAGS[A-Z_]*|CMAKE_CXX_COMPILER_LAUNCHER|CMAKE_C_COMPILER_LAUNCHER|CMAKE_GENERATOR|CMAKE_INSTALL_PREFIX|APPS_BUILD|TOOLS_BUILD|SCRIPTS|MODULES|WITH_[A-Z_]+|USE_[A-Z_]+|NOPCH|Boost_[A-Z_]*STATIC[A-Z_]*|MYSQL_[A-Z_]+|CMAKE_HOME_DIRECTORY)[:=]' "$BUILD/CMakeCache.txt" | redact > "$OUT/build/cmake-cache-selected.txt"
  note "build-cache" "ok" "$BUILD"
else
  : > "$OUT/build/cmake-cache-selected.txt"; note "build-cache" "unavailable" "no CMakeCache.txt found (use --build)"
fi
{ for t in "c++ --version" "g++ --version" "clang++ --version" "cmake --version" "ninja --version" "ccache --version" "make --version"; do
    echo "## $t"; $t 2>&1 | head -3; done; } > "$OUT/build/toolchain.txt"
for f in "$CORE_ABS/apps/docker/Dockerfile" "$CORE_ABS/apps/docker/Dockerfile.dev-server" "$CORE_ABS/acore.json" "$CORE_ABS/conf/config.sh"; do
  [[ -f "$f" ]] && redact < "$f" > "$OUT/build/$(basename "$f")"
done

# ---- configuration: companion keys only (values kept, secrets redacted); .env as KEY NAMES only ---------------------
if [[ -z "$CONF_DIR" ]]; then
  for c in "$CORE_ABS/env/dist/etc" "$CORE_ABS/env/dist/etc/modules" "$HOME/AzerothCore/env/dist/etc" "$HOME/AzerothCore/etc"; do [[ -d "$c" ]] && { CONF_DIR="$c"; break; }; done
fi
mkdir -p "$OUT/conf"
if [[ -n "$CONF_DIR" && -d "$CONF_DIR" ]]; then
  while IFS= read -r f; do
    grep -E '^[[:space:]]*AiPlayerbot\.' "$f" | grep -v '^[[:space:]]*#' | redact > "$OUT/conf/$(basename "$f").aiplayerbot-keys.txt"
  done < <(find "$CONF_DIR" -maxdepth 2 \( -name 'playerbots.conf*' -o -name 'worldserver.conf*' \) -type f 2>/dev/null)
  note "conf" "ok" "$CONF_DIR"
else
  note "conf" "unavailable" "no conf dir found (use --conf-dir)"
fi
{ for e in "$CORE_ABS/.env" "$HOME/AzerothCore/.env" "$CORE_ABS/../.env"; do
    [[ -f "$e" ]] && { echo "## $e (KEY NAMES ONLY)"; grep -Eo '^[[:space:]]*[A-Za-z_][A-Za-z0-9_]*=' "$e" | tr -d ' =' ; }; done; } > "$OUT/conf/env-key-names.txt"

# ---- docker (best effort, read-only; never sudo) ---------------------------------------------------------------------
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  docker ps -a --format '{{.Names}}\t{{.Image}}\t{{.Status}}' > "$OUT/docker/ps.tsv" 2>&1
  docker image ls --digests --format '{{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.Digest}}\t{{.CreatedAt}}' > "$OUT/docker/images.tsv" 2>&1
  docker inspect "$CONTAINER" --format 'image={{.Config.Image}} id={{.Image}} created={{.Created}} cmd={{json .Config.Cmd}} entrypoint={{json .Config.Entrypoint}} restart={{.HostConfig.RestartPolicy.Name}} cpuset={{.HostConfig.CpusetCpus}} mem={{.HostConfig.Memory}}' > "$OUT/docker/container-inspect.txt" 2>&1
  docker inspect "$CONTAINER" --format '{{range .Mounts}}{{.Type}} {{.Source}} -> {{.Destination}} rw={{.RW}}{{"\n"}}{{end}}' > "$OUT/docker/mounts.txt" 2>&1
  docker inspect "$CONTAINER" --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null | sed -E 's/=.*/=***NAMES-ONLY***/' > "$OUT/docker/env-key-names.txt"
  img="$(docker inspect "$CONTAINER" --format '{{.Config.Image}}' 2>/dev/null)"
  [[ -n "$img" ]] && docker image inspect "$img" --format 'id={{.Id}} tags={{json .RepoTags}} digests={{json .RepoDigests}} created={{.Created}} arch={{.Architecture}} os={{.Os}}' > "$OUT/docker/image-inspect.txt" 2>&1
  docker exec "$CONTAINER" sh -c 'worldserver --version 2>&1 | head -3; P=$(command -v worldserver || echo /azerothcore/env/dist/bin/worldserver); echo path=$P; sha256sum "$P" 2>&1; ldd "$P" 2>&1 | head -80' > "$OUT/docker/worldserver-in-container.txt" 2>&1
  note "docker" "ok" "container=$CONTAINER"
else
  note "docker" "unavailable" "docker missing or not permitted for this user (no sudo attempted)"
fi
for f in "$CORE_ABS/docker-compose.yml" "$CORE_ABS/docker-compose.override.yml" "$HOME/AzerothCore/docker-compose.yml" "$HOME/AzerothCore/docker-compose.override.yml"; do
  [[ -f "$f" ]] && redact < "$f" > "$OUT/docker/$(echo "$f" | tr '/' '_' | sed 's/^_//')"
done

# ---- host worldserver binary (if a host build exists) -------------------------------------------------------------------
bin="$(find "$CORE_ABS/env" -maxdepth 4 -name worldserver -type f 2>/dev/null | head -1)"
if [[ -n "$bin" ]]; then
  { echo "path=$bin"; sha256sum "$bin"; "$bin" --version 2>&1 | head -3; file "$bin" 2>&1; ldd "$bin" 2>&1 | head -80; } > "$OUT/host/worldserver-host.txt"
  note "host-binary" "ok" "$bin"
else
  note "host-binary" "unavailable" "no host worldserver under $CORE_ABS/env"
fi
{ uname -a; lscpu 2>/dev/null | grep -E 'Model name|Flags|Architecture'; cat /etc/os-release 2>/dev/null | head -4; ldd --version 2>&1 | head -1; free -m; } | redact > "$OUT/host/host.txt"

# ---- secret scan of the whole output, then manifest -----------------------------------------------------------------------
if grep -rIE '(sk-ant-[A-Za-z0-9_-]{10,}|(PASSWORD|TOKEN|SECRET)=[A-Za-z0-9_/+=-]{8,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|://[^/@[:space:]*]+:[^/@[:space:]*]+@)' "$OUT" --exclude=steps.tsv >/dev/null 2>&1; then
  grep -rIlE '(sk-ant-[A-Za-z0-9_-]{10,}|(PASSWORD|TOKEN|SECRET)=[A-Za-z0-9_/+=-]{8,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|://[^/@[:space:]*]+:[^/@[:space:]*]+@)' "$OUT" --exclude=steps.tsv > "$OUT/SECRET-SCAN-FAILED.txt"
  echo "acer-recover: SECRET PATTERN LEFT IN OUTPUT (see $OUT/SECRET-SCAN-FAILED.txt). Do NOT share this directory." >&2
  exit 3
fi
note "secret-scan" "ok" "0 hits"
python3 - "$OUT" <<'PYEOF'
import hashlib, json, os, sys, datetime
out = sys.argv[1]
files = {}
for root, _, names in os.walk(out):
    for n in sorted(names):
        p = os.path.join(root, n)
        rel = os.path.relpath(p, out)
        if rel == "MANIFEST.json":
            continue
        with open(p, "rb") as f:
            files[rel] = hashlib.sha256(f.read()).hexdigest()
steps = [dict(zip(("name", "status", "detail"), l.rstrip("\n").split("\t", 2))) for l in open(os.path.join(out, "steps.tsv"))]
def first(p):
    try:
        return open(os.path.join(out, p)).read().strip()
    except OSError:
        return None
inv = lambda l: [x for x in (first(l + "/INVENTORY.txt") or "").splitlines() if x]
m = {
    "schema": "hearthcore.acer-recovery/1",
    "created_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "read_only": True,
    "core": {"head": first("core/head.txt"), "pin": first("core/pin.txt"), "pin_how": first("core/pin-how.txt"),
             "dirty_entries": len([x for x in (first("core/status.porcelain.txt") or "").splitlines() if x]),
             "stashes": len([x for x in (first("core/stash-list.txt") or "").splitlines() if x]),
             "inventory_count": len(inv("core"))},
    "module": {"head": first("module/head.txt"), "pin": first("module/pin.txt"), "pin_how": first("module/pin-how.txt"),
               "dirty_entries": len([x for x in (first("module/status.porcelain.txt") or "").splitlines() if x]),
               "stashes": len([x for x in (first("module/stash-list.txt") or "").splitlines() if x]),
               "inventory_count": len(inv("module"))},
    "steps": steps,
    "files_sha256": files,
}
with open(os.path.join(out, "MANIFEST.json"), "w") as f:
    json.dump(m, f, indent=2, sort_keys=True)
print(json.dumps({k: m[k] for k in ("core", "module")}, indent=2))
PYEOF
echo "acer-recover: done -> $OUT   (tar czf \"$OUT.tgz\" -C \"$(dirname "$OUT")\" \"$(basename "$OUT")\")"
