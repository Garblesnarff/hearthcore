#!/usr/bin/env bash
# Deterministic rebuild of the Hearthcore integration candidate from the PR heads listed in
# docs/integration/CANDIDATE_MANIFEST.json. Never merges to master, never pushes unless --push is given, never touches
# any PR branch (read-only fetch of origin/<ref>).
#
# Usage:
#   ops/integration/build-candidate.sh [--worktree DIR] [--branch NAME] [--tips] [--verify] [--push]
#     --worktree DIR   git worktree to build in (default: the repo containing this script; it must be clean)
#     --branch NAME    candidate branch (default: manifest.branch); created/reset with `checkout -B`
#     --tips           use the CURRENT tip of every PR branch instead of the recorded head SHA, then rewrite the manifest
#     --verify         rebuild on a throw-away branch from the recorded heads and compare the content tree with the
#                      manifest; exit 1 on mismatch; changes nothing else
#     --push           `git push -u origin <branch>` after a successful build (the candidate branch only)
#
# Steps: base check -> reset -> merge each PR in order (--no-ff, fixed dates) -> apply integration-fix patches in
# ops/integration/fixes/ -> record content tree -> restore tooling + manifest -> commit. Conflicts abort the build and
# name the PR; resolving them is a human decision recorded as a new patch in ops/integration/fixes/.
set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WT="$(cd "$SELF_DIR/../.." && pwd)"
BRANCH=""
TIPS=0; VERIFY=0; PUSH=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --worktree) WT="$(cd "$2" && pwd)"; shift 2 ;;
    --branch) BRANCH="$2"; shift 2 ;;
    --tips) TIPS=1; shift ;;
    --verify) VERIFY=1; shift ;;
    --push) PUSH=1; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

cd "$WT"
MANIFEST_REL=docs/integration/CANDIDATE_MANIFEST.json
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
# Tooling and manifest must come from the working tree we start in (they are re-committed on top of the rebuilt tree).
mkdir -p "$TMP/keep/ops" "$TMP/keep/docs/integration"
cp -a ops/integration "$TMP/keep/ops/integration"
cp -a "$MANIFEST_REL" "$TMP/keep/$MANIFEST_REL"
for f in docs/integration/CANDIDATE_MANIFEST.md; do [[ -f $f ]] && cp -a "$f" "$TMP/keep/$f" || true; done

mj() { python3 - "$TMP/keep/$MANIFEST_REL" "$@" <<'PY'
import json, sys
m = json.load(open(sys.argv[1])); k = sys.argv[2]
if k == "base": print(m["base"]["sha"])
elif k == "branch": print(m["branch"])
elif k == "built_at": print(m["built_at"])
elif k == "prs":
    for p in m["merge_order"]: print(p["order"], p["pr"], p["ref"], p["head"])
elif k == "content_tree": print(m.get("result", {}).get("content_tree", ""))
PY
}

BASE_SHA="$(mj base)"
[[ -n "$BRANCH" ]] || BRANCH="$(mj branch)"
[[ $VERIFY -eq 1 ]] && BRANCH="integration-candidate-verify-$$"
BUILT_AT="$(mj built_at)"
export GIT_AUTHOR_NAME="Claude" GIT_AUTHOR_EMAIL="noreply@anthropic.com"
export GIT_COMMITTER_NAME="Claude" GIT_COMMITTER_EMAIL="noreply@anthropic.com"
export GIT_AUTHOR_DATE="$BUILT_AT" GIT_COMMITTER_DATE="$BUILT_AT"
TRAILER=$'\n\nCo-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>\nClaude-Session: https://claude.ai/code/session_01Ae3u6CjNdkNjyKjCXXE8t7'

[[ -z "$(git status --porcelain)" ]] || { echo "ERROR: $WT has uncommitted changes" >&2; exit 1; }
git fetch -q origin
git cat-file -e "$BASE_SHA^{commit}" 2>/dev/null || { echo "ERROR: base $BASE_SHA is not in this clone" >&2; exit 1; }
echo "[candidate] base $BASE_SHA (origin/master now: $(git rev-parse origin/master))"

START_REF="$(git rev-parse HEAD)"
git checkout -q -B "$BRANCH" "$BASE_SHA"

NEW_HEADS="$TMP/heads.tsv"; : > "$NEW_HEADS"
while read -r order pr ref head; do
  want="$head"
  if [[ $TIPS -eq 1 ]]; then want="$(git rev-parse "origin/$ref")"; fi
  git cat-file -e "$want^{commit}" 2>/dev/null || { echo "ERROR: #$pr head $want is not fetched; run git fetch origin $ref" >&2; exit 1; }
  echo "[candidate] merge #$pr $ref @ ${want:0:9}"
  if ! git merge --no-ff --no-edit -q -m "integration: merge #$pr ($ref @ ${want:0:9})$TRAILER" "$want" >/dev/null 2>"$TMP/merge.err"; then
    echo "ERROR: merge of #$pr conflicts:" >&2; git diff --name-only --diff-filter=U >&2; cat "$TMP/merge.err" >&2
    git merge --abort || true; git checkout -q "$START_REF"; exit 1
  fi
  printf '%s\t%s\t%s\t%s\n' "$order" "$pr" "$ref" "$want" >> "$NEW_HEADS"
done < <(mj prs)

shopt -s nullglob
for patch in "$TMP"/keep/ops/integration/fixes/*.patch; do
  echo "[candidate] integration-fix $(basename "$patch")"
  git am -q --committer-date-is-author-date "$patch" || { git am --abort || true; echo "ERROR: fix $patch does not apply" >&2; git checkout -q "$START_REF"; exit 1; }
done

CONTENT_TREE="$(git rev-parse 'HEAD^{tree}')"
echo "[candidate] content tree $CONTENT_TREE"

if [[ $VERIFY -eq 1 ]]; then
  want="$(mj content_tree)"
  git checkout -q "$START_REF"; git branch -q -D "$BRANCH"
  if [[ "$CONTENT_TREE" == "$want" ]]; then echo "VERIFY OK: rebuilt content tree equals the manifest"; exit 0; fi
  echo "VERIFY FAILED: rebuilt $CONTENT_TREE, manifest $want" >&2; exit 1
fi

# Restore tooling + manifest (heads/tree updated) and commit them as the last commit.
rm -rf ops/integration; cp -a "$TMP/keep/ops/integration" ops/integration
mkdir -p docs/integration
cp -a "$TMP/keep/$MANIFEST_REL" "$MANIFEST_REL"
[[ -f "$TMP/keep/docs/integration/CANDIDATE_MANIFEST.md" ]] && cp -a "$TMP/keep/docs/integration/CANDIDATE_MANIFEST.md" docs/integration/CANDIDATE_MANIFEST.md
python3 - "$MANIFEST_REL" "$NEW_HEADS" "$CONTENT_TREE" <<'PY'
import json, sys
path, heads, tree = sys.argv[1:4]
m = json.load(open(path))
newh = {int(l.split("\t")[1]): l.rstrip("\n").split("\t")[3] for l in open(heads) if l.strip()}
for p in m["merge_order"]:
    p["head"] = newh[p["pr"]]
m.setdefault("result", {})["content_tree"] = tree
json.dump(m, open(path, "w"), indent=2); open(path, "a").write("\n")
PY
git add -A ops/integration docs/integration
git commit -q -m "integration: candidate tooling and manifest (content tree ${CONTENT_TREE:0:12})$TRAILER" || true
echo "[candidate] $BRANCH at $(git rev-parse --short HEAD)"
[[ $PUSH -eq 1 ]] && git push -u origin "$BRANCH"
exit 0
