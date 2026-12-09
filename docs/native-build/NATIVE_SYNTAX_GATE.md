# Native syntax gate

CI job that compiles the companion C++ overlay with `-fsyntax-only` against the **genuine** upstream headers. It exists because PR #271 reached master with a struct member that does not exist (`run.gatherSpot.zoneId`), and CI only ran Python tests.

- Workflow: `.github/workflows/native-syntax.yml` (also runnable by hand with `workflow_dispatch`).
- Script: `ops/ci/native_syntax_gate.py`. Pins: `ops/ci/native-syntax-pins.json`.
- Test: `tests/test_native_syntax_gate.py` (offline: path filter, pin refusal, TU selection).

## What it does

1. Reads the pins. It exits 2 if a pin is missing or malformed.
2. Fetches AzerothCore and mod-playerbots at the pinned commits (shallow; cached by pin hash).
3. Builds the installed source state from pieces committed in this repo (`docs/native-build/ACER_SOURCE_INVENTORY.md`, section 6):
   - core pin + `native-patches/core/net-7f12e89ee..94c6c2265.diff` (the 7 installer patches; `0008`/`0009` are opt-in experiments and are **not** applied);
   - module pin + `native-patches/mod-playerbots/committed-net-7bae1b5c..13634514.diff` + `working-tree-noncompanion.diff`;
   - `mod-playerbots-companions/src/` copied over `modules/mod-playerbots/src/` (the reverse of the `ops/sync-monorepo.sh --mirror-cpp` mapping).
4. `cmake` configure only (Ninja, `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON`, `-DAPPS_BUILD=world-only`). Nothing is built.
5. Runs the compiler from `compile_commands.json` with `-fsyntax-only` on every `.cpp` under the overlay `src/` (26 files today), 2 at a time locally and 4 in CI. The same pass records each file's include set (`-MMD`).
6. **Orphan headers.** Overlay `.h` files that no `.cpp` includes (5 today: `CompanionEquivalence.h`, `CompanionExperienceLogic.h`, `CompanionPartyBlackboardLogic.h`, `CompanionPartyBlackboardShadowLogic.h`, `CompanionSchedPolicy.h`) are each compiled as their own unit, with the flags of a neighbouring `.cpp`. A wrapper includes core headers FIRST (`SharedDefines.h`, `DBCStructure.h`, `SpellInfo.h`, `Player.h`, `ObjectMgr.h`, `Playerbots.h`) and then the header, so a name that clashes with core fails. Example: `MAX_SPELL_REAGENTS` is a **macro** (`src/server/shared/DataStores/DBCStructure.h:1675`, `#define MAX_SPELL_REAGENTS 8`), so `inline constexpr int MAX_SPELL_REAGENTS = 8;` fails with `DBCStructure.h:1675:28: error: expected unqualified-id before numeric constant`. An orphan must be self-contained apart from core headers.

The script only writes inside `--work`. It never runs `git clean` or `git checkout` and refuses to delete a `tree/` it did not create.

## Run it by hand

```
sudo apt-get install -y cmake ninja-build g++ libboost-all-dev libmysqlclient-dev libssl-dev libreadline-dev libncurses-dev zlib1g-dev libbz2-dev
python3 ops/ci/native_syntax_gate.py --work /tmp/native-syntax --jobs 2
python3 ops/ci/native_syntax_gate.py --work /tmp/native-syntax --only src/Bot/CompanionBotMgr.cpp   # one file
python3 ops/ci/native_syntax_gate.py --work /tmp/native-syntax --overlay /path/to/modified/copy      # try a changed overlay
```

Exit codes: 0 pass, 1 compile errors (printed per file), 2 setup or pin error.

## Measured (Ubuntu 24.04, gcc 13.3, 2 CPUs, 7 GB RAM, cold cache, 2 jobs)

| Step | Time |
|---|---|
| Fetch core + module | 27 s |
| Patch + overlay | under 5 s |
| cmake configure | 2 s |
| 26 translation units | about 160 s (6 to 19 s each) |
| **Total** | **191 s** |

Disk: 325 MB fetch cache, 975 MB exported tree, 36 MB build dir. `ccache` does not help a syntax-only run, so it is not used.

Negative control (run on this sandbox): reverting only the fix of commit `d0b3d4b` in a temp copy gives exit 1:

```
CompanionCraftStrategy.cpp:917:68: error: 'struct CompanionCraft::Place' has no member named 'zoneId'
```

Current master: 26 of 26 pass.

## Which core patches are applied

`core_patches` in `ops/ci/native-syntax-pins.json` is an ordered list of `native-patches/core/*.patch` applied on top of the net `0001-0007` diff. Default: `0008` then `0009`. Evidence in the repo: `IDLE_GRID_UNLOAD.md` says image `port-idle-grid-0008-20261207` was built with 0008 applied alongside 0009, and `TRANSPORT_GRID_LOAD.md` says 0009 was soak-tested in `port-soak259v2-20261206`. **The Acer agent must confirm the real set** (image tag and `git log` of the core checkout), then edit the list. Each patch is checked with `git apply --reverse --check` after it is applied. Master passes 26/26 and all orphans with `[]`, `[0008]` and `[0008, 0009]`; 0008 changes `Map.h` and 0009 changes `Transport.h`, which companion code includes, so the list matters for future changes.

## Required or advisory

The workflow has no `paths:` filter. Job `changes` (`ops/ci/native_paths_changed.py`) decides; `syntax` runs only for native changes (`mod-playerbots-companions/*`, `native-patches/*`, the gate files); `native-syntax-result` always runs and is green when nothing native changed or the gate passed. **Until a branch-protection rule requires `native-syntax-result`, the gate is ADVISORY**: a red run does not block a merge. Python-only PRs pay for two tiny jobs (checkout and a `git diff`, about 10 s each), not the build. Only make `native-syntax-result` required, never `syntax` (a skipped required job would block).

## What it proves

- Every overlay `.cpp` parses and type-checks (missing members, wrong signatures, missing includes, bad templates) against the real headers at the pins plus the exported patches.
- Overlay `.cpp` files are discovered by CMake (a missing `compile_commands.json` entry is an error).

## What it does NOT prove

- No link: undefined references, ODR problems and duplicate symbols are not found.
- No runtime behaviour, no tests, no performance.
- The pins are the upstream bases. The installed fork commits (`94c6c2265`, `13634514`) are not on any remote; the gate rebuilds them from the exported diffs. If the diffs in `native-patches/` drift from the Acer, the gate drifts too. Check with `ops/sync-monorepo.sh --verify-mirror` and `acer-recover.sh`.
- Warnings are not errors. Only compiler errors fail the job.
- Runner measurement (`ubuntu-latest`, 4 jobs, cold cache): 81 s for the script, about 40 s more for apt. The first runner run failed 16 of 26 files because `git apply` inside the runner's repo checkout did not apply the module diffs completely. The script now hides enclosing repos (`GIT_CEILING_DIRECTORIES`) and runs `git apply --reverse --check` after each patch, so an incomplete patch is a setup error (exit 2), not a flood of fake compile errors.

## Update the pins

1. Get the new base commits from the Acer (`ops/native-build/acer-recover.sh`, or `git rev-parse` on the core and module checkouts) and update `docs/native-build/ACER_SOURCE_INVENTORY.md`.
2. Regenerate the three diffs in `native-patches/` against the new bases.
3. Edit the two `sha` values (and `core_patches` if the Acer's set changed) in `ops/ci/native-syntax-pins.json` (40-hex only). `ops/native-build/pins.json` (from #276) must carry the same SHAs and URLs; a test compares them when both exist. After #276 merges, the gate should read that single file. The cache key changes with the file.
4. Run the script by hand and confirm 26 of 26 pass. Then run the negative control: put `run.gatherSpot.zoneId` back in a temp overlay copy and confirm exit 1.
