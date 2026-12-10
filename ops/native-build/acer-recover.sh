#!/usr/bin/env bash
# READ-ONLY recovery of the installed Hearthcore server's native source inventory (run ON THE ACER).
#
# NOTE: this script runs read-only `docker exec` (cat/ls/sha256sum style commands) on the LIVE ac-worldserver container,
# and read-only git commands in the host checkouts. It starts, stops and modifies nothing. Run it only on the Acer.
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
#     conf, compose, patch and docker-inspect output are redacted (ops/native-build/acer_redact.py); the whole output is
#     scanned by an independent scanner and the run FAILS (exit 3) if a secret pattern remains.
#   - Never follows symlinks: they are recorded in <label>/symlinks.tsv, their targets are NOT read.
#   - Exit codes: 0 = complete capture; 3 = secret pattern left in output (do not share); 4 = INCOMPLETE capture
#     (a git command failed, a pin is unresolved, ...). MANIFEST.json then says complete=false and names the problems.
#
# Usage: acer-recover.sh [--out DIR] [--core DIR] [--module DIR] [--build DIR] [--container NAME]
#                        [--core-pin SHA] [--module-pin SHA] [--conf-dir DIR] [--max-copy-kib N]
set -uo pipefail
export GIT_OPTIONAL_LOCKS=0 LC_ALL=C

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REDACT_PY="$HERE/acer_redact.py"; INVENTORY_PY="$HERE/acer_inventory.py"
[[ -f "$REDACT_PY" && -f "$INVENTORY_PY" ]] || { echo "acer-recover: acer_redact.py and acer_inventory.py must sit next to this script" >&2; exit 2; }
command -v python3 >/dev/null || { echo "acer-recover: python3 is required" >&2; exit 2; }
OUT="" CORE="${HOME}/AzerothCore/azerothcore-wotlk" MODULE="" BUILD="" CONTAINER="ac-worldserver"
CORE_PIN="" MODULE_PIN="" CONF_DIR="" MAX_COPY_KIB=2048 MAX_PATCH_KIB=4096

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) OUT="$2"; shift 2 ;;       --core) CORE="$2"; shift 2 ;;
    --module) MODULE="$2"; shift 2 ;; --build) BUILD="$2"; shift 2 ;;
    --container) CONTAINER="$2"; shift 2 ;;
    --core-pin) CORE_PIN="$2"; shift 2 ;; --module-pin) MODULE_PIN="$2"; shift 2 ;;
    --conf-dir) CONF_DIR="$2"; shift 2 ;; --max-copy-kib) MAX_COPY_KIB="$2"; shift 2 ;;
    --max-patch-kib) MAX_PATCH_KIB="$2"; shift 2 ;;
    -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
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

# ---- redaction (one implementation, shared with the scanner's tests) --------------------------------------------------
redact() { python3 "$REDACT_PY" redact; }
FAILS="$OUT/problems.tsv"; : > "$FAILS"
problem() { printf '%s\t%s\n' "$1" "$2" >> "$FAILS"; note "$1" "FAILED" "$2"; }       # makes the run exit 4
# read-only git: stdout -> file, stderr kept SEPARATELY (never merged into data), non-zero rc is a recorded problem
gitr() {  # outfile dir args...
  local f="$1" dir="$2"; shift 2
  git -c core.quotePath=false -C "$dir" "$@" > "$f" 2> "$f.err"; local rc=$?
  if [[ $rc -ne 0 ]]; then problem "git-$*" "rc=$rc: $(head -c 200 "$f.err" | tr '\n' ' ')"; fi
  [[ -s "$f.err" ]] || rm -f "$f.err"
  return $rc
}
# cap a possibly huge output file; record truncation instead of silently shipping a partial file
cap_file() {  # file label
  local sz; sz=$(stat -c %s "$1" 2>/dev/null || echo 0)
  if (( sz > MAX_PATCH_KIB*1024 )); then
    head -c $((MAX_PATCH_KIB*1024)) "$1" > "$1.tmp" && mv "$1.tmp" "$1"; printf '\n[TRUNCATED at %s KiB; original %s bytes]\n' "$MAX_PATCH_KIB" "$sz" >> "$1"
    note "$2-truncated" "warn" "original ${sz} bytes cut to ${MAX_PATCH_KIB} KiB; INVENTORY and files/ are unaffected"
  fi
}

# ---- git inventory for one checkout --------------------------------------------------------------------------
inventory_repo() {  # label dir pin default_branches...
  local label="$1" dir="$2" pin="$3" d="$OUT/$1"; shift 3
  local head_ok=1
  gitr "$d/head.txt" "$dir" rev-parse HEAD || head_ok=0
  if [[ $head_ok -eq 1 ]] && ! grep -Eqx '[0-9a-f]{40}' "$d/head.txt"; then problem "$label-head" "HEAD is not a 40-hex sha"; fi
  gitr "$d/branch.txt" "$dir" rev-parse --abbrev-ref HEAD
  { git -C "$dir" remote -v 2>&1 | redact; } > "$d/remotes.txt"
  gitr "$d/branches.txt" "$dir" branch -a -vv
  gitr "$d/log-40.txt" "$dir" log --oneline -40
  gitr "$d/reflog-40.txt" "$dir" reflog -n 40
  gitr "$d/status.porcelain.txt" "$dir" status --porcelain=v1 --untracked-files=all
  gitr "$d/stash-list.txt" "$dir" stash list
  git -C "$dir" submodule status > "$d/submodules.txt" 2>&1 || note "$label-submodule-status" "warn" "git submodule status failed (gitlink without .gitmodules?); see submodules.txt"
  # resolve the upstream pin. An EXPLICIT pin that cannot be resolved is a problem; it is never replaced by a guess.
  local resolved="" how=""
  if [[ -n "$pin" ]]; then
    if git -C "$dir" cat-file -e "$pin^{commit}" 2>/dev/null; then resolved="$(git -C "$dir" rev-parse "$pin^{commit}")"; how="explicit"
    else problem "$label-pin" "explicit pin $pin is not a commit in this checkout (fetch it or fix the value); NOT falling back to a guess"; fi
  else
    local b
    for b in "$@"; do
      if git -C "$dir" rev-parse --verify -q "$b" >/dev/null; then
        resolved="$(git -C "$dir" merge-base HEAD "$b" 2>/dev/null)"; how="merge-base with $b"; [[ -n "$resolved" ]] && break
      fi
    done
  fi
  if [[ -z "$resolved" ]]; then
    printf 'UNRESOLVED\n' > "$d/pin.txt"; [[ -n "$pin" ]] || problem "$label-pin" "unresolved: no origin/default branch found; pass --$label-pin <full sha>"
    resolved="UNRESOLVED"
  else
    printf '%s\n' "$resolved" > "$d/pin.txt"; printf '%s\n' "$how" > "$d/pin-how.txt"; note "$label-pin" "ok" "$how"
    local hd; hd="$(cat "$d/head.txt" 2>/dev/null)"
    [[ "$how" == explicit || "$resolved" != "$hd" ]] || note "$label-pin-suspicious" "warn" "merge-base equals HEAD: if the fork's commits were pushed to origin/master the committed fork changes are invisible; pass an explicit upstream pin"
    case "$(grep -m1 -E '^origin' "$d/remotes.txt" 2>/dev/null)" in
      *mod-playerbots*|*azerothcore*) : ;; *) note "$label-origin-not-upstream" "warn" "origin does not look like upstream mod-playerbots/azerothcore; merge-base may hide fork commits" ;;
    esac
    gitr "$d/diff-stat-vs-pin.txt" "$dir" diff --stat "$resolved"
    { git -c core.quotePath=false -C "$dir" diff "$resolved" 2>"$d/diff-vs-pin.patch.err" | redact; } > "$d/diff-vs-pin.patch"
    [[ -s "$d/diff-vs-pin.patch.err" ]] && problem "$label-diff" "$(head -c 200 "$d/diff-vs-pin.patch.err" | tr '\n' ' ')"; rm -f "$d/diff-vs-pin.patch.err"
    cap_file "$d/diff-vs-pin.patch" "$label-patch"
    gitr "$d/commits-since-pin.txt" "$dir" log --oneline "$resolved"..HEAD
  fi
  # complete modified source inventory (NUL-safe, symlink-safe, hidden-flag aware, copies source): see acer_inventory.py
  python3 "$INVENTORY_PY" --label "$label" --dir "$dir" --pin "$resolved" --out "$d" --files "$OUT/files" --max-copy-kib "$MAX_COPY_KIB" \
    || problem "$label-inventory" "acer_inventory.py crashed"
  if [[ -f "$d/inventory.json" ]]; then
    python3 - "$d/inventory.json" "$label" "$FAILS" "$STEPS" <<'PYEOF'
import json, sys
j = json.load(open(sys.argv[1])); label = sys.argv[2]
with open(sys.argv[3], "a") as pf, open(sys.argv[4], "a") as sf:
    for e in j["errors"]:
        pf.write(f"{label}-inventory\t{e}\n"); sf.write(f"{label}-inventory\tFAILED\t{e}\n")
    for w in j["warnings"]:
        sf.write(f"{label}-inventory\twarn\t{w}\n")
    sf.write(f"{label}-copy\tok\tinventory={j['inventory']} copied={j['copied']} skipped={j['skipped']} deleted={j['deleted']} symlinks={j['symlinks']} hidden={j['hidden_flags']} ignored={j['ignored']}\n")
PYEOF
  fi
}

inventory_repo core "$CORE_ABS" "$CORE_PIN" origin/Playerbot origin/master
inventory_repo module "$MODULE_ABS" "$MODULE_PIN" origin/master origin/test-staging

# ---- every OTHER module: head + dirty names (git) or file hashes (not git). Never silently omitted. ----------------
mkdir -p "$OUT/modules-other"
{ for m in "$CORE_ABS"/modules/*/; do
    [[ -d "$m" ]] || continue
    n="$(basename "$m")"; [[ "$m" -ef "$MODULE_ABS/" ]] && continue
    if [[ -e "$m/.git" ]]; then
      printf '%s\t%s\t%s dirty-entries\n' "$n" "$(git -C "$m" rev-parse HEAD 2>/dev/null || echo UNKNOWN)" "$(git -C "$m" status --porcelain 2>/dev/null | wc -l)"
      git -c core.quotePath=false -C "$m" status --porcelain=v1 --untracked-files=all > "$OUT/modules-other/$n.status.txt" 2>&1
      git -C "$m" remote -v 2>&1 | redact > "$OUT/modules-other/$n.remotes.txt"
    else
      printf '%s\t(not a git checkout)\t%s files\n' "$n" "$(find "$m" -type f 2>/dev/null | wc -l)"
      (cd "$m" && find . -type f \( -name '*.cpp' -o -name '*.h' -o -name 'CMakeLists.txt' -o -name '*.cmake' -o -name '*.conf*' \) -print0 2>/dev/null | sort -z | head -z -n 5000 | xargs -0 -r sha256sum 2>/dev/null) > "$OUT/modules-other/$n.sha256"
    fi
  done; } > "$OUT/module/module-list.tsv"
while IFS=$'\t' read -r n h c; do
  case "$c" in "0 dirty-entries"|"") ;; *dirty-entries) note "other-module-$n" "warn" "$c: see modules-other/$n.status.txt (NOT part of INVENTORY)";; *files) note "other-module-$n" "warn" "not a git checkout ($c): hashes in modules-other/$n.sha256, no upstream to diff against";; esac
done < "$OUT/module/module-list.tsv"

# ---- build configuration ---------------------------------------------------------------------------------------
if [[ -z "$BUILD" ]]; then
  for c in "$CORE_ABS/build" "$CORE_ABS/../build" "$HOME/AzerothCore/build" "$CORE_ABS/var/build/obj"; do
    [[ -f "$c/CMakeCache.txt" ]] && { BUILD="$c"; break; }
  done
fi
if [[ -n "$BUILD" && -f "$BUILD/CMakeCache.txt" ]]; then
  grep -E '^(CMAKE_BUILD_TYPE|CMAKE_C_COMPILER|CMAKE_CXX_COMPILER|CMAKE_CXX_FLAGS[A-Z_]*|CMAKE_C_FLAGS[A-Z_]*|CMAKE_EXE_LINKER_FLAGS[A-Z_]*|CMAKE_CXX_COMPILER_LAUNCHER|CMAKE_C_COMPILER_LAUNCHER|CMAKE_GENERATOR|CMAKE_INSTALL_PREFIX|APPS_BUILD|TOOLS_BUILD|SCRIPTS|MODULES|WITH_[A-Z_]+|USE_[A-Z_]+|NOPCH|Boost_[A-Z_]*STATIC[A-Z_]*|MYSQL_[A-Z_]+|CMAKE_HOME_DIRECTORY)[:=]' "$BUILD/CMakeCache.txt" | redact > "$OUT/build/cmake-cache-selected.txt"
  home="$(sed -n 's/^CMAKE_HOME_DIRECTORY:INTERNAL=//p' "$BUILD/CMakeCache.txt")"
  if [[ -n "$home" && "$(realpath -m "$home")" != "$CORE_ABS" ]]; then note "build-cache" "warn" "CMakeCache.txt belongs to $home, not the inspected core $CORE_ABS: the build config may describe another tree"
  else note "build-cache" "ok" "$BUILD"; fi
else
  : > "$OUT/build/cmake-cache-selected.txt"; note "build-cache" "unavailable" "no CMakeCache.txt found (use --build)"
fi
{ for t in "c++ --version" "g++ --version" "clang++ --version" "cmake --version" "ninja --version" "ccache --version" "make --version"; do
    echo "## $t"; $t 2>&1 | head -3; done; } > "$OUT/build/toolchain.txt"
for f in "$CORE_ABS/apps/docker/Dockerfile" "$CORE_ABS/apps/docker/Dockerfile.dev-server" "$CORE_ABS/acore.json" "$CORE_ABS/conf/config.sh"; do
  [[ -f "$f" && ! -L "$f" ]] && redact < "$f" > "$OUT/build/$(basename "$f")"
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
    [[ -f "$e" ]] && { echo "## $e (KEY NAMES ONLY)"; grep -Eo '^[[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*=' "$e" | tr -d ' =' ; }; done; } > "$OUT/conf/env-key-names.txt"

# ---- docker (best effort, read-only; never sudo). Command lines and entrypoints can carry passwords: redacted. ----------
BIN_REV=""
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  docker ps -a --format '{{.Names}}\t{{.Image}}\t{{.Status}}' 2>&1 | redact > "$OUT/docker/ps.tsv"
  docker image ls --digests --format '{{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.Digest}}\t{{.CreatedAt}}' 2>&1 > "$OUT/docker/images.tsv"
  docker inspect "$CONTAINER" --format 'image={{.Config.Image}} id={{.Image}} created={{.Created}} cmd={{json .Config.Cmd}} entrypoint={{json .Config.Entrypoint}} restart={{.HostConfig.RestartPolicy.Name}} cpuset={{.HostConfig.CpusetCpus}} mem={{.HostConfig.Memory}}' 2>&1 | redact > "$OUT/docker/container-inspect.txt"
  docker inspect "$CONTAINER" --format '{{range .Mounts}}{{.Type}} {{.Source}} -> {{.Destination}} rw={{.RW}}{{"\n"}}{{end}}' 2>&1 | redact > "$OUT/docker/mounts.txt"
  docker inspect "$CONTAINER" --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null | sed -E 's/=.*/=***NAMES-ONLY***/' > "$OUT/docker/env-key-names.txt"
  img="$(docker inspect "$CONTAINER" --format '{{.Config.Image}}' 2>/dev/null)"
  [[ -n "$img" ]] && docker image inspect "$img" --format 'id={{.Id}} tags={{json .RepoTags}} digests={{json .RepoDigests}} created={{.Created}} arch={{.Architecture}} os={{.Os}}' 2>&1 | redact > "$OUT/docker/image-inspect.txt"
  docker exec "$CONTAINER" sh -c 'worldserver --version 2>&1 | head -3; P=$(command -v worldserver || echo /azerothcore/env/dist/bin/worldserver); echo path=$P; sha256sum "$P" 2>&1; (readelf -n "$P" 2>&1 | grep -i "build id"); stat -c "mtime=%y size=%s" "$P" 2>&1; ldd "$P" 2>&1 | head -80' 2>&1 | redact > "$OUT/docker/worldserver-in-container.txt"
  BIN_REV="$(grep -Eo 'rev\. [0-9a-f]{7,40}' "$OUT/docker/worldserver-in-container.txt" | head -1 | awk '{print $2}')"
  grep -q '^path=' "$OUT/docker/worldserver-in-container.txt" && grep -qiE 'No such container|Error response' "$OUT/docker/worldserver-in-container.txt" && problem "docker-exec" "could not read the worldserver binary in container $CONTAINER"
  note "docker" "ok" "container=$CONTAINER"
else
  note "docker" "unavailable" "docker missing or not permitted for this user (no sudo attempted)"
fi
for f in "$CORE_ABS/docker-compose.yml" "$CORE_ABS/docker-compose.override.yml" "$HOME/AzerothCore/docker-compose.yml" "$HOME/AzerothCore/docker-compose.override.yml"; do
  [[ -f "$f" && ! -L "$f" ]] && redact < "$f" > "$OUT/docker/$(echo "$f" | tr '/' '_' | sed 's/^_//')"
done

# ---- host worldserver binary (if a host build exists) -------------------------------------------------------------------
bin="$(find "$CORE_ABS/env" -maxdepth 4 -name worldserver -type f 2>/dev/null | head -1)"
if [[ -n "$bin" ]]; then
  { echo "path=$bin"; sha256sum "$bin"; "$bin" --version 2>&1 | head -3; file "$bin" 2>&1; readelf -n "$bin" 2>&1 | grep -i 'build id'; stat -c 'mtime=%y size=%s' "$bin"; ldd "$bin" 2>&1 | head -80; } | redact > "$OUT/host/worldserver-host.txt"
  [[ -n "$BIN_REV" ]] || BIN_REV="$(grep -Eo 'rev\. [0-9a-f]{7,40}' "$OUT/host/worldserver-host.txt" | head -1 | awk '{print $2}')"
  note "host-binary" "ok" "$bin"
else
  note "host-binary" "unavailable" "no host worldserver under $CORE_ABS/env"
fi
# source/binary link: does the running binary's embedded revision belong to the inspected checkout?
CORE_HEAD="$(cat "$OUT/core/head.txt" 2>/dev/null)"; MOD_HEAD="$(cat "$OUT/module/head.txt" 2>/dev/null)"
if [[ -z "$BIN_REV" ]]; then BIN_MATCH="unknown"
elif [[ "$CORE_HEAD" == "$BIN_REV"* || "$MOD_HEAD" == "$BIN_REV"* ]]; then BIN_MATCH="yes"
else BIN_MATCH="no"; note "binary-vs-checkout" "warn" "binary reports rev $BIN_REV; checkout HEADs are core ${CORE_HEAD:0:12} module ${MOD_HEAD:0:12}: the source here may NOT be what is running"; fi
printf 'binary_revision=%s\nbinary_matches_checkout=%s\n' "${BIN_REV:-unknown}" "$BIN_MATCH" > "$OUT/host/binary-link.txt"
{ uname -a; lscpu 2>/dev/null | grep -E 'Model name|Flags|Architecture'; cat /etc/os-release 2>/dev/null | head -4; ldd --version 2>&1 | head -1; free -m; } | redact > "$OUT/host/host.txt"

# ---- secret scan of the whole output (independent of the redactor), then manifest ------------------------------------------
if scan_out="$(python3 "$REDACT_PY" scan "$OUT")"; then :; else
  printf '%s\n' "$scan_out" > "$OUT/SECRET-SCAN-FAILED.txt"
  echo "acer-recover: SECRET PATTERN LEFT IN OUTPUT (see $OUT/SECRET-SCAN-FAILED.txt: file:line:rule only). Do NOT share this directory." >&2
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
        if rel == "MANIFEST.json" or os.path.islink(p):
            continue
        with open(p, "rb") as f:
            files[rel] = hashlib.sha256(f.read()).hexdigest()
steps = [dict(zip(("name", "status", "detail"), l.rstrip("\n").split("\t", 2))) for l in open(os.path.join(out, "steps.tsv"))]
problems = [l.rstrip("\n").split("\t", 1) for l in open(os.path.join(out, "problems.tsv")) if l.strip()]
def first(p):
    try:
        return open(os.path.join(out, p)).read().strip()
    except OSError:
        return None
def lines(p):
    return [x for x in (first(p) or "").splitlines() if x]
def repo(l):
    inv = {}
    try:
        inv = json.load(open(os.path.join(out, l, "inventory.json")))
    except (OSError, ValueError):
        pass
    return {"head": first(l + "/head.txt"), "pin": first(l + "/pin.txt"), "pin_how": first(l + "/pin-how.txt"),
            "dirty_entries": len(lines(l + "/status.porcelain.txt")), "stashes": len(lines(l + "/stash-list.txt")),
            "inventory_count": len(lines(l + "/INVENTORY.txt")), "deleted_count": len(lines(l + "/INVENTORY-DELETED.txt")),
            "skipped_count": len(lines(l + "/SKIPPED.tsv")), "symlink_count": len(lines(l + "/symlinks.tsv")),
            "hidden_flag_count": len(lines(l + "/hidden-flags.txt")), "inventory_errors": inv.get("errors", ["inventory.json missing"])}
link = dict(l.split("=", 1) for l in lines("host/binary-link.txt"))
m = {
    "schema": "hearthcore.acer-recovery/2",
    "created_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "read_only": True,
    "complete": not problems,
    "problems": [{"step": a, "detail": b} for a, b in problems],
    "core": repo("core"), "module": repo("module"),
    "binary": {"revision": link.get("binary_revision"), "matches_checkout": link.get("binary_matches_checkout")},
    "steps": steps,
    "files_sha256": files,
}
with open(os.path.join(out, "MANIFEST.json"), "w") as f:
    json.dump(m, f, indent=2, sort_keys=True)
print(json.dumps({k: m[k] for k in ("complete", "problems", "core", "module", "binary")}, indent=2))
sys.exit(0 if m["complete"] else 4)
PYEOF
rc=$?
if [[ $rc -ne 0 ]]; then echo "acer-recover: INCOMPLETE capture (exit $rc): see problems in MANIFEST.json. Do not treat this directory as a full recovery." >&2; exit "$rc"; fi
echo "acer-recover: done -> $OUT   (tar czf \"$OUT.tgz\" -C \"$(dirname "$OUT")\" \"$(basename "$OUT")\")"
