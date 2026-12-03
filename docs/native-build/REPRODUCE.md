# Reproduce the Hearthcore native build

**BLUF:** one script builds the pinned core + module + companion overlay and writes an evidence manifest.
Evidence level reached: **native compilation of a reconstructed tree** (see `MIRROR_GAPS.md`). No worldserver was
started. Nothing is deployed.

## Pins (`ops/native-build/pins.json`)

| Part | Repository | Revision | Confidence |
|---|---|---|---|
| Core | `mod-playerbots/azerothcore-wotlk`, branch `Playerbot` | `7f12e89ee5f467a50e62eba1d525eac7dc953d03` (2026-09-20, merge #254) | **inferred** (repo never records it) |
| Module | `mod-playerbots/mod-playerbots` | `7bae1b5c58c76a0aa20381155edc08096d1485b2` (2026-09-20, merge #2804) | **inferred** from diff scores; `NOTICE.md` says `405f8119`, which does not compile |
| Overlay | this repo `mod-playerbots-companions/` | 58 files: 49 new, 9 replace upstream files | exact (hash-listed in the manifest) |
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
(23 modules). They do **not** start a worldserver. Upstream AzerothCore has no unit-test target enabled in this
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
