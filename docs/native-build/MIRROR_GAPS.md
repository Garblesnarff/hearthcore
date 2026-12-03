# Mirror gaps: why the repository alone cannot build the installed server

**BLUF:** `mod-playerbots-companions/` is a partial mirror. It does not compile on any upstream revision without
extra files that exist only on the Acer `companions` branch. It is also older than the revision its notice names.
This was measured, not assumed. Evidence level: **native compilation (syntax check and full build) of a reconstructed tree**.

**Re-evaluated against master `5848056d` (Lane A, 2026-12-03).** Result: every #183 gap is still open. One new gap was
found (`ReleaseSpiritAction.h`). Master's mirror holds 72 overlay files (62 not in upstream, 10 changed vs the pin);
#183 measured 22 `.cpp` files. Raw data: `evidence/syntax-no-gapfill.tsv` and `.json`
(23 overlay `.cpp` files compiled with `-fsyntax-only` against the overlay **without** stand-ins: **6 compile, 17 fail**).

| #183 gap | Still true on master? | Evidence |
|---|---|---|
| 53 `companion*` config members (+ `guildRosterProtectInventory`) | **Yes.** 54 distinct names are used by the overlay and none exists in the mirror | `grep` of `sPlayerbotAIConfig.companion*` in the mirror; `PlayerbotAIConfig` errors in 9 files of the matrix |
| `CompanionClassStrategy.h` | **Yes** | `No such file` in 7 files |
| `CompanionCraftStrategy.h` | **Yes** | `No such file` in `CompanionCraftStrategy.cpp` |
| `CompanionQuestStrategy.h` | **Yes** | `No such file` in `CompanionQuestStrategy.cpp` |
| `CompanionGatherStrategy.h/.cpp` | **Yes** (still included by `CompanionLeadStrategy.cpp:29`; `CompanionGather::IsGathering/PriorityPull` used at 4 sites) | `grep` |
| `LogoutCompanionBots` | **Yes** | `Playerbots.cpp` errors |
| `TrainerAction::LearnAt` | **Yes** (call at `CompanionDuty.cpp:1940`) | `grep` |
| Registration with AI contexts | Unmeasured (invisible to the compiler) | n/a |
| **NEW:** `ReleaseSpiritAction.h` declares `HandleBattlefieldSpiritHealer()` | **New on master**: `ReleaseSpiritAction.cpp` defines a method the upstream header lacks | matrix: 2 errors; gap-fill now patches the header |
| **NEW:** sync list omitted `EquipAction.cpp` and `ReleaseSpiritAction.cpp` | Fixed here: both added to `ops/sync-monorepo.sh`; `verify-mirror.py` guards it | `tests/test_native_mirror_verify.py` |

## 1. Which upstream revision is the overlay based on?

| Claim | Evidence | Verdict |
|---|---|---|
| README and `NOTICE.md`: derived from mod-playerbots `405f8119` (2026-11-05) | Overlay compiled against `405f8119`: **169 errors**. Examples: `PlayerbotAIConfig` has no member `reactDistance` (upstream renamed it to `ReactDistance`), `WorldSession::IsBot`, `bgStrategies`. | **Not the base of the mirrored code.** |
| Upstream renamed config members | Pickaxe on `src/PlayerbotAIConfig.h`: commit `ed54b45939` "Rename config members" (#2854), 2026-10-06. | Overlay was written **before 2026-10-06**. |
| Best base by diff score over the 9 files that replace upstream files | Total changed lines at upstream merge points: 09-20 `7bae1b5c58` = 3184 (lowest), 09-11 = 3291, 09-04 = 3297, 10-02 = 3415, 10-06 = 3525. | Base is about **2026-09-20 (`7bae1b5c58`)**. |
| Overlay compiles at `7bae1b5c58` | Upstream-drift errors drop to 0; only missing-file errors remain (section 2). | Consistent. |

Caveat: scores are dominated by files the fork rewrote (e.g. `GuildBankAction.cpp`, 1347 changed lines), so the base is
"closest merge point", not a proven fork point. The owner can settle it in one command (section 4).

## 2. What the mirror is missing (measured: compile errors at `7bae1b5c58`)

| Missing item | Needed by | Where it must live |
|---|---|---|
| `PlayerbotAIConfig.h/.cpp`: 53 `companion*` members and `guildRosterProtectInventory` (config loading, defaults) | most overlay `.cpp` files (16 of 22 failed to compile at `7bae1b5c58` before the gap-fill) | upstream file patched on the fork |
| `CompanionClassStrategy.h` | 6 files | new header |
| `CompanionCraftStrategy.h` | `CompanionCraftStrategy.cpp` | new header |
| `CompanionQuestStrategy.h` | `CompanionQuestStrategy.cpp` | new header |
| `CompanionGatherStrategy.h` **and `.cpp`** (dungeon gathering, fishing weapon guard) | `CompanionLeadStrategy.cpp`, `CompanionBotMgr.cpp` | new source files; behaviour is not recoverable |
| `PlayerbotHolder::LogoutCompanionBots(bool)` | `Script/Playerbots.cpp` | upstream `PlayerbotMgr.{h,cpp}` patched |
| `TrainerAction::LearnAt(Creature*)` | `CompanionDuty.cpp` | upstream `TrainerAction.{h,cpp}` patched |
| Registration of the strategies, triggers and actions with the AI contexts (not measured: it is invisible to the compiler until link and run time) | runtime | upstream `*Context.h` patched |

`ops/sync-monorepo.sh --mirror-cpp` copies a fixed file list (now including `EquipAction.cpp` and `ReleaseSpiritAction.cpp`)
plus `Companion*.{h,cpp}` under `src/Bot/`. Without `--inventory` it never copies the items above, and it warns.
With `--inventory` (from `acer-recover.sh`) it copies exactly what the Acer says differs from upstream.

## 3. What this repository does about it

`ops/native-build/gapfill/` adds **reconstructed, compile-only** stand-ins (marker `HEARTHCORE-GAPFILL`):
config members default to `0/false`, three headers are derived from the `.cpp` definitions, `CompanionGather` is a
no-op stub, `LogoutCompanionBots` returns 0, `LearnAt` does nothing. With them all 22 overlay `.cpp` files compile and
the server links. The manifest records every gap-fill file by hash and sets `fidelity.is_installed_server = false`.

**A binary from this tree is not Hearthcore's installed server.** It is valid evidence that the mirrored code compiles
and links against the pinned upstream. It is not evidence about behaviour, performance or gameplay.

## 4. Owner commands to close the gap (run on the Acer, read-only)

```bash
cd ~/AzerothCore/azerothcore-wotlk/modules/mod-playerbots
git rev-parse HEAD && git log -1 --format='%H %cI %s'
git merge-base HEAD origin/master
git diff --name-status "$(git merge-base HEAD origin/master)" HEAD
```
```bash
git -C ~/AzerothCore/azerothcore-wotlk rev-parse HEAD
git -C ~/AzerothCore/azerothcore-wotlk remote -v
```
The first `diff` lists every file the fork changed. Anything not in `mod-playerbots-companions/` is a gap.

## 5. Recommended fixes (the mirror content itself is still NOT edited: only the Acer holds the source)

1. Run `ops/native-build/acer-recover.sh` (see `ACER_RECOVERY.md`), then `sync-monorepo.sh --mirror-cpp --inventory ...`. Done in this PR: inventory-driven sync and `verify-mirror.py`. Still open: `MIRROR_STATE.json` is not yet written by the script.
2. Replace the NOTICE claim with the real fork point and the matching core revision once the owner confirms them.
3. (Not done.) Add a CI job that runs `ops/native-build/build.sh fetch overlay` plus the TU syntax check **without** gap-fill, so a
   mirror gap fails in review instead of at the next build. Until the mirror is complete this job fails by design.
