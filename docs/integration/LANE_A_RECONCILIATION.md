# Lane A reconciliation: native source integrity (#183 against master `5848056d`)

**BLUF:** #183's tooling and findings still hold on master. Its mirror gaps are all still open, and master adds one more
(`ReleaseSpiritAction.h`). Nothing in this repository is the installed server's source. This PR carries the tooling
forward on a new branch, adds Acer recovery and mirror verification, and **does not close #183**. Recommendation: close
#183 as superseded once this PR is reviewed.

Base: `origin/master` = `5848056d56f244ced60cc8bb712dd1ce244ad540`. Branch: `claude/lucid-planck-kf860k-int-a-native`.

## Evidence levels used here (strongest first)

1. Installed server on the Acer. **Not available to this lane.**
2. Gameplay run on a stand-in-free rebuilt server. **None.**
3. Stand-in-free native build. **Impossible today** (17 of 23 `.cpp` fail without stand-ins).
4. Native compile and link of the overlay **with** stand-ins. See "Full build" below.
5. Header-only logic tests under `g++ -Wall -Wextra -Werror`. 39 modules, 95 tests, 0 failures.
6. Python tests and syntax checks. 339 tests, 0 failures, 10 skipped (MySQL).

Levels 4 to 6 say nothing about gameplay quality or installed-server compatibility.

## What changed against #183

| Item | #183 | This branch |
|---|---|---|
| Overlay size measured | 22 `.cpp` files | 72 overlay files, 23 `.cpp` (master) |
| Stand-ins | `gapfill/` (4 headers + patcher) | Same, plus a patch for the `ReleaseSpiritAction.h` gap. Still marked `HEARTHCORE-GAPFILL`. Manifest keeps `is_installed_server=false` |
| Sync list | not touched | `EquipAction.cpp`, `ReleaseSpiritAction.cpp` added (they were in the mirror but never refreshed) |
| Completeness check | none | `verify-mirror.py` + `sync-monorepo.sh --verify-mirror` and automatic check after sync |
| Acer recovery | commands in a doc | `acer-recover.sh` (read-only, secret-scrubbed, tested) + `ACER_RECOVERY.md` |
| Logic tests | 35 modules | 39 modules (marker widened to catch `g++`/`clang++` and `-std=c++14/17`) |
| Old evidence | top-level | moved to `evidence/historical-734dfcc/` with a README (it measured another tree) |

## Content of #183 that is superseded

- `MIRROR_GAPS.md`, `REPRODUCE.md`, `pins.json`, the manifest tests: replaced by the master versions in this branch.
- #183's 22-file numbers and its evidence under `docs/native-build/evidence/`: kept only as history.
- Unchanged and carried forward: `build.sh`, `compile-tu.py/.sh`, `manifest.py`, `timed.py`, `verify-overlay.py`, `CACHING.md`, `ACER_BINARY_FEASIBILITY.md`.

## Per-file native status (overlay `.cpp`, master)

`-fsyntax-only`, same compile commands as the build, against the overlay **without** stand-ins
(`evidence/syntax-no-gapfill.tsv`):

- Compile: `AcceptInvitationAction`, `EquipAction`, `LfgActions`, `CompanionMail`, `CompanionTransport`, `PlayerbotCommandScript` (6).
- Fail, missing header `CompanionClassStrategy.h`/`CompanionCraftStrategy.h`/`CompanionQuestStrategy.h`: `GuildBankAction`, `CompanionClassStrategy`, `CompanionCraftStrategy`, `CompanionLeadStrategy`, `CompanionQuestStrategy`, `CompanionBotMgr`, `CompanionBrain`, `CompanionDuty`.
- Fail, missing `PlayerbotAIConfig companion*` members: `ReviveFromCorpseAction`, `CompanionCraft`, `CompanionLease`, `CompanionLife` (50 errors), `CompanionQuest`, `CompanionRoute`, `CompanionTrip`.
- Fail, `ReleaseSpiritAction.h` lacks `HandleBattlefieldSpiritHealer`: `ReleaseSpiritAction`.
- Fail, missing `LogoutCompanionBots`: `Playerbots.cpp`.

With stand-ins: see "Full build" below.

## Full build (private tree)

Command: `ninja -C /home/user/native-a/build -j4 -k 0 worldserver` (core `7f12e89e`, module `7bae1b5c`, 72-file overlay
plus stand-ins, gcc 13.3.0, Release, `APPS_BUILD=world-only`, ccache cold).

| Result | Value |
|---|---|
| ninja steps | 1813 of 1813, return code 0 |
| Wall time | 2849 s (47.5 min) on 4 cores shared with other lanes. User 9486 s, sys 1090 s, peak RSS of the largest child 1.9 GiB |
| Errors / warnings in log | 0 / 0 |
| ccache | 580 hits, 3618 misses (cold cache; every overlay `.cpp` compiled) |
| Binary | `worldserver`, 74,791,640 bytes, sha256 `26bdf0f3...232cdd1f`. Not run, not deployed |
| Manifest | `evidence/manifest-master.json` (validates). `fidelity.is_installed_server=false`, gap-fill hashes listed |

Per-`.cpp` status with stand-ins: all 23 overlay `.cpp` files compiled and linked (they are part of the 1813 steps; the
build has 0 errors). Without stand-ins: 6 compile, 17 fail (section above).
This is evidence level 4. It does **not** show the stand-in code (config defaults `0/false`, no-op `CompanionGather`,
`LogoutCompanionBots` returns 0, `LearnAt` empty) behaves like the installed fork.

Native logic tests: `run-native-tests.py` over master: 39 modules, 95 tests, 0 failures (level 5, header-only,
`/home/user/native-a/out/native-tests-master.json`).

## Open owner actions

1. Run `ops/native-build/acer-recover.sh` on the Acer (`ACER_RECOVERY.md`). Nothing else can raise the evidence level.
2. Confirm the core and module pins (`pins.json`, both `inferred`).
3. Decide whether to close #183.

## What is NOT proven

Installed-server source (unknown), installed-server binary identity (unknown), any gameplay behaviour, performance, and
the runtime registration of strategies, triggers and actions.
