# Reproduce the Hearthcore native build

**BLUF (re-based on master `5848056`, 2026-12-03):** one script builds the pinned core + module + companion overlay and writes an evidence manifest.
Evidence level reached: **native compilation of a reconstructed tree** (see `MIRROR_GAPS.md`). No worldserver was
started. Nothing is deployed.

## Pins (`ops/native-build/pins.json`)

| Part | Repository | Revision | Confidence |
|---|---|---|---|
| Core | `mod-playerbots/azerothcore-wotlk`, branch `Playerbot` | `7f12e89ee5f467a50e62eba1d525eac7dc953d03` (2026-09-20, merge #254) | **inferred** (repo never records it) |
| Module | `mod-playerbots/mod-playerbots` | `7bae1b5c58c76a0aa20381155edc08096d1485b2` (2026-09-20, merge #2804) | **inferred** from diff scores; `NOTICE.md` says `405f8119`, which does not compile |
| Overlay | this repo `mod-playerbots-companions/` | **72 files** at master `5848056`: 62 new, 10 replace upstream files | exact (hash-listed in the manifest) |
| Gap-fill | this repo `ops/native-build/gapfill/` | reconstructed stand-ins | not installed code |

Core and module merges of 2026-09-20 were made 19 seconds apart (`08:10:47` / `08:11:06`), which is how the pair was chosen.
Short SHAs cannot be fetched from GitHub: pins use full SHAs.

## Prerequisites (Ubuntu 24.04)

```bash
sudo apt-get update
sudo apt-get install -y build-essential cmake ninja-build ccache clang git python3 \
  libboost-all-dev libmysqlclient-dev libssl-dev libreadline-dev libbz2-dev zlib1g-dev libncurses-dev
```
Disk: about 4 GB (source 1 GB, build 2–3 GB). RAM: 8 GB is enough. Time: see `CACHING.md`.

## Build

```bash
export HC_NATIVE_DIR=$HOME/hearthcore-native        # work area, outside the repo
bash ops/native-build/build.sh all                  # fetch overlay configure build test manifest
```
Stages can run alone: `fetch | overlay | configure | build | test | manifest`.

| Variable | Meaning |
|---|---|
| `HC_PROFILE=gcc-release` (default) | host gcc, `Release`. Fast check of the source. |
| `HC_PROFILE=docker-parity` | `clang++`, `RelWithDebInfo`, `WITH_WARNINGS=ON`, static Boost: the flags of `apps/docker/Dockerfile` |
| `HC_JOBS` | parallel jobs (default `nproc`) |
| `HC_NO_GAPFILL=1` | skip the gap-fill. The build **fails**. Use it to prove the mirror gap. |

Outputs in `$HC_NATIVE_DIR`: `out/manifest-<profile>.json`, `out/overlay-analysis.json`, `out/native-tests.json`,
`logs/build-<profile>.log`, `out/build-<profile>.usage.json`.

## Check one file after you edit C++ (about 8 s)

```bash
python3 ops/native-build/compile-tu.py --build "$HC_NATIVE_DIR/build-gcc-release" \
  "$HC_NATIVE_DIR/acore/modules/mod-playerbots/src/Bot/CompanionLease.cpp"
```
It runs the real compile command with `-fsyntax-only`. Headers are checked through a temporary translation unit.
Use `--object` to produce a real object instead. Copy your edit back into `mod-playerbots-companions/` in your branch.

## Inspect the overlay

```bash
python3 ops/native-build/verify-overlay.py analyze --module "$HC_NATIVE_DIR/acore/modules/mod-playerbots"
python3 ops/native-build/verify-overlay.py drift   --module "$HC_NATIVE_DIR/acore/modules/mod-playerbots" --other FETCH_HEAD
```
`drift` lists upstream files that the overlay replaces **and** that changed upstream since the pin. Exit code 1 means a
manual merge is needed before the pin can move.

## Native tests

```bash
python3 ops/native-build/run-native-tests.py --out /tmp/native-tests.json
```
These are the unittest modules that compile the header-only `Companion*Logic.h` files with `g++` and run them
(39 modules, 95 tests on master). They do **not** start a worldserver. Upstream AzerothCore has no unit-test target enabled in this
configuration (`-DTOOLS_BUILD=none`, no `-DBUILD_TESTING`), so there are no `ctest` tests to run.

## Verify the manifest

```bash
python3 ops/native-build/manifest.py validate "$HC_NATIVE_DIR/out/manifest-gcc-release.json"
python3 -m unittest tests.test_native_build_manifest
```

## What a green result means (and does not)

* Means: the mirrored C++ compiles and links against the pinned upstream, with the listed stand-ins.
* Does not mean: the installed server behaves the same; any gameplay works; any performance number. It also does not
  prove the pins match the Acer. Run the owner commands in `pins.json` (`owner_confirm`) and compare.


## Added on master `5848056` (Lane A)

| Tool | Use |
|---|---|
| `acer-recover.sh` | **Read-only** capture of the installed server's revisions, dirty/untracked/stashed work, modified-source inventory, build and Docker configuration. Run on the Acer. See `ACER_RECOVERY.md`. |
| `verify-mirror.py` (also `ops/sync-monorepo.sh --verify-mirror`) | Fails explicitly when the mirror is incomplete or inconsistent. With `--recovery DIR` it checks against the Acer inventory and can print `COMPLETE_VS_INVENTORY`. Without it, it can never prove completeness. |
| `syntax-matrix.py` | `-fsyntax-only` over every overlay `.cpp`, optionally against a module tree **without** stand-ins, to list per-file what is missing. Evidence: `evidence/syntax-no-gapfill.tsv`. |

### Shared trees: do not build in a tree other people edit
Lanes copy edited files into a shared syntax-check tree. A full build in that tree once linked a stale object that
referred to another lane's `CompanionTelemetry` code (`undefined reference to CompanionTelemetry::OnStuck`).
Build in a **private** copy (`HC_NATIVE_DIR=/home/user/native-a bash ops/native-build/build.sh all`), and run
`ccache -o base_dir=$HOME -o hash_dir=false` so copies of the tree share cache hits.

### Evidence levels (strongest first)
1. Installed server on the Acer (not reachable from the cloud; not reached).
2. Gameplay run on an isolated server built from recovered, stand-in-free source (not reached).
3. Native build from the recovered source with **no** gap-fill (blocked: the source is not in this repository).
4. **Native compile and link of the overlay with reconstructed stand-ins** (reached; `fidelity.is_installed_server=false`).
5. Header-only logic tests with `g++ -Wall -Wextra -Werror` (reached: 39 modules, 95 tests).
6. Python unit tests and syntax checks.
