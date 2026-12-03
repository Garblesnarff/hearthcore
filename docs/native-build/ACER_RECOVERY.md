# Acer source recovery (read-only)

**BLUF:** The repository mirror `mod-playerbots-companions/` does not hold the installed server's source. Run **one
read-only script** on the Acer. It records exact revisions, dirty and untracked work, stashes, build and Docker
configuration, the binary identity, and **a copy of every source file that differs from upstream**. Then verify the
mirror against that inventory. Until you do, no build from this repository is evidence about the installed server.

Evidence level of this document: **procedure only**. Nothing here was run on the Acer. The script was tested against a
synthetic fake tree (`tests/test_acer_recover.py`, offline).

## What the script cannot do and will not do

- It never writes inside `~/AzerothCore` (the output directory must be outside both repositories; the script refuses otherwise).
- It never runs `sudo` and refuses to start under it. It never runs `git add/commit/checkout/reset/clean/stash push`, `docker start/stop/run/rm`.
  `git` runs with `GIT_OPTIONAL_LOCKS=0`, so even `git status` does not refresh the index.
- It never copies secrets: `.env` files are recorded as **key names only**; passwords, tokens, `*DatabaseInfo` strings and
  URL credentials in config/compose files are redacted; Docker environment VALUES are never read (names only); container command lines and entrypoints ARE read and are redacted by the same Python redactor (`acer_redact.py`), then the whole output is scanned again.
  The whole output is scanned for secret patterns. If one remains, the run **fails with exit 3** and writes
  `SECRET-SCAN-FAILED.txt`; do not share that directory.
- Docker steps are best effort. If your user cannot talk to Docker, the step is recorded as `unavailable`. It does not escalate.

## Run it

The script needs only `bash`, `git`, `python3`, `sed`, `grep`, `sha256sum`. Use the copy in your Acer checkout of this
repository, or copy the single file from your Mac:

```bash
# copy all THREE files into one folder; the script needs its two helpers beside it
scp ops/native-build/acer-recover.sh ops/native-build/acer_redact.py ops/native-build/acer_inventory.py acer:~/
```

Then, on the Acer, as your normal user (**not** with sudo):

```bash
bash ~/acer-recover.sh --out ~/hearthcore-recovery-$(date +%Y%m%d)
```

Defaults: core `~/AzerothCore/azerothcore-wotlk`, module `<core>/modules/mod-playerbots`, container `ac-worldserver`.
Override with `--core`, `--module`, `--build`, `--conf-dir`, `--container`. If the script cannot find the upstream
base itself it prints `UNRESOLVED` for that pin. Do **not** guess. Pass it:

```bash
bash ~/acer-recover.sh --out ~/hearthcore-recovery-$(date +%Y%m%d) \
  --module-pin 405f81196161017eebae3ee7a612d786a3ed2a9d
```
(`405f8119…` is what `NOTICE.md` claims. #183 showed the mirrored code was written against an older upstream, so the
script defaults to `git merge-base HEAD origin/master`. The `pin-how.txt` file records which one was used.)

When it finishes, pack the directory:

```bash
tar czf ~/hearthcore-recovery.tgz -C ~ hearthcore-recovery-$(date +%Y%m%d)
```

## What you get

| File | What it proves |
|---|---|
| `MANIFEST.json` | Revisions, pin and how it was resolved, dirty/stash counts, step results, SHA-256 of every output file. |
| `module/INVENTORY.txt` | **Complete list** of module files that differ from the pin or are untracked. This is the authority for the mirror. |
| `core/INVENTORY.txt` | Same for AzerothCore core. Non-empty means the fork also changed the core, which the mirror does not hold at all. |
| `*/head.txt`, `branch.txt`, `remotes.txt`, `log-40.txt`, `reflog-40.txt`, `commits-since-pin.txt` | Exact revision and history, including `companions @ 862e9bb0`. |
| `*/status.porcelain.txt`, `untracked.txt`, `stash-list.txt` | Dirty working tree, untracked source files, stashed work that no commit holds. |
| `*/diff-vs-pin.patch`, `diff-stat-vs-pin.txt` | The fork's changes against upstream, committed and uncommitted. |
| `files/module/**`, `files/module.sha256` | A byte-exact copy of every inventoried source file (text types, 2 MiB cap) and the SHA-256 of the originals. |
| `module/module-list.tsv` | Which modules are present and their revisions. |
| `build/cmake-cache-selected.txt`, `build/toolchain.txt`, `build/Dockerfile` | Build type, compiler, flags, `-DAPPS_BUILD`, `-DSCRIPTS`, PCH, launcher. |
| `docker/*` | Compose files (redacted), mounts, image id/tags/digest, entrypoint, CPU pinning, environment **names**, `worldserver --version`, in-container binary SHA-256 and `ldd`. |
| `conf/*.aiplayerbot-keys.txt` | Every `AiPlayerbot.*` key and value (secrets redacted). Shows which `Companion` switches are live. |
| `host/*` | CPU model and flags, glibc, kernel, host binary identity if a host build exists. |

## After you have the directory

Work in a checkout of this repository (Mac or cloud). Nothing below touches the Acer.

1. **Verify the mirror against the inventory.** It is expected to FAIL the first time.
   ```bash
   python3 ops/native-build/verify-mirror.py --recovery ~/hearthcore-recovery-YYYYMMDD
   ```
   It prints, by name: inventory files missing from the mirror (for example a fork-only `ReleaseSpiritAction.h`),
   files outside `src/`, modified core files, Acer files whose hash differs from the mirror, mirror files the sync script
   would never refresh, and any `HEARTHCORE-GAPFILL` text inside the mirror.
2. **Copy the missing source into the mirror.** On the Acer (only this step needs a host checkout; it only copies
   *from* the module *into* the repository checkout):
   ```bash
   ops/sync-monorepo.sh --mirror-cpp --dry-run --inventory ~/hearthcore-recovery-YYYYMMDD/module/INVENTORY.txt
   ops/sync-monorepo.sh --mirror-cpp --inventory ~/hearthcore-recovery-YYYYMMDD/module/INVENTORY.txt
   ```
   With `--inventory` the script copies exactly the inventoried files, refuses any inventoried file outside `src/`, and
   re-runs the verifier afterwards. Without it, the script warns that completeness is unverified.
3. **Files the mirror cannot hold** (outside `src/`, or core changes): keep `diff-vs-pin.patch` as a patch file in a
   new `native-patches/` directory in the repository, applied by `build.sh` after the overlay. Do not hand-edit them into the mirror.
4. **Pins.** Put the confirmed `core/head.txt`, `core/pin.txt`, `module/pin.txt` into `ops/native-build/pins.json` and
   change their `confidence` from `inferred` to `confirmed`.
5. **Rebuild without stand-ins.** When `verify-mirror.py --recovery` reports `COMPLETE_VS_INVENTORY`, run
   `HC_NO_GAPFILL=1 bash ops/native-build/build.sh all`. If it compiles, the gap-fill directory can be deleted.
   Only then may a manifest say `is_installed_server=true`, and only if the binary SHA-256 is compared with
   `docker/worldserver-in-container.txt` (a source-equal rebuild is still not bit-identical unless flags and toolchain match).

## What to decide about dirty or stashed work

The script only reports. If `status.porcelain.txt`, `untracked.txt` or `stash-list.txt` is non-empty, the installed
server may be running code that no commit holds. Decide on the Acer, by hand:
commit it to a named recovery branch (`git -C ... switch -c recovery-YYYYMMDD && git add -A && git commit`),
or confirm it is disposable. The copy in `files/` is already a safe backup. **Do not run `git stash drop`, `git clean`
or `git checkout .` before you have the tarball in a second location.**

## Manual fallback (read-only, if the script cannot run)

```bash
cd ~/AzerothCore/azerothcore-wotlk && git rev-parse HEAD && git remote -v && git status --short | head -50
cd modules/mod-playerbots && git rev-parse HEAD && git log -1 --format='%H %cI %s' && git status --short | head -50
git merge-base HEAD origin/master
git diff --name-status "$(git merge-base HEAD origin/master)"
git ls-files -o --exclude-standard
git stash list
docker exec ac-worldserver worldserver --version
```


## Contract v2 (exit codes and what "complete" means)

- Exit 0: complete capture. Exit 3: a secret-looking value was left in the output; do not share it. Exit 4: INCOMPLETE capture (a git command failed, a pin could not be resolved, a docker read failed, or an inventory error). `MANIFEST.json` lists every problem; `"complete": false` must not be treated as a recovery.
- An explicit `--core-pin`/`--module-pin` that is not a commit in the checkout is a problem. It is never replaced by a guess. Without a pin, the merge-base with origin is used and a warning says it can hide fork commits already pushed to origin.
- Inventory is NUL-safe (spaces, non-ASCII names), uses `--no-renames` (renamed-away files appear in `INVENTORY-DELETED.txt`), lists files hidden by `assume-unchanged` or `skip-worktree` (`hidden-flags.txt`), and never follows symlinks (`symlinks.tsv`; targets outside the tree are marked). Every file not copied is in `SKIPPED.tsv` with a reason.
- Other modules under `modules/` are listed in `module/module-list.tsv`; dirty ones get a status file. They are NOT part of the INVENTORY.
- `host/binary-link.txt` says whether the running binary's embedded revision matches the checkout HEADs (`yes`/`no`/`unknown`).
- Patches are capped (`--max-patch-kib`, default 4096). A cut patch ends with a `[TRUNCATED ...]` line.
