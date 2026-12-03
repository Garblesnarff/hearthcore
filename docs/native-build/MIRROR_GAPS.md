# Mirror gaps: why the repository alone cannot build the installed server

**BLUF:** `mod-playerbots-companions/` is a partial mirror. It does not compile on any upstream revision without
extra files that exist only on the Acer `companions` branch. It is also older than the revision its notice names.
This was measured, not assumed. Evidence level: **native compilation (syntax check and full build) of a reconstructed tree**.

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

`ops/sync-monorepo.sh --mirror-cpp` only copies the 11 files in its list, plus `Companion*.{h,cpp}` under `src/Bot/`.
It never copies the items above.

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

## 5. Recommended fixes (not done here: this PR does not edit the mirror)

1. Extend `--mirror-cpp` to copy every file in that diff, and write `MIRROR_STATE.json` (the script already expects it).
2. Replace the NOTICE claim with the real fork point and the matching core revision once the owner confirms them.
3. Add a CI job that runs `ops/native-build/build.sh fetch overlay` plus the TU syntax check **without** gap-fill, so a
   mirror gap fails in review instead of at the next build. Until the mirror is complete this job fails by design.
