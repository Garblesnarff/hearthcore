# Acer Genuine Native Source Inventory & Provenance (#228 / #216)

Captured directly from the live Acer host on `2026-12-03` (local CST / `2026-12-04T05:56Z`) during **Issue #228** execution, and re-checked from git on `2026-12-05` for section 4 of #228 ("Recover and synchronize genuine native source"). No credentials, production databases, or personal data are included. No container was stopped, restarted, built or touched, and no database was written during the 2026-12-05 pass.

## 1. Deployed Binary Identity (Live `ac-worldserver`)
Captured 2026-12-03. Not re-verified on 2026-12-05 (no docker commands were run).
- **Docker image:** `acore/ac-wotlk-worldserver:master`
- **Image digest:** `sha256:73acaa4f7ba24ac62acdb190df23ddc03782bdc8d9cd1001c85f1dc28f16eee2`
- **Created:** `2026-12-04T05:56:37.357398899Z`
- **Binary `/azerothcore/env/dist/bin/worldserver` SHA-256:** `5497596760091b5411b6443a14d43d77f56325ad938d6506ac46caf4892a7d4c`
- **Hearthcore `master` revision built into image:** `2f44dcc` (includes PRs #219, #220, #221, #222, #223, #225, #226, #227 + `FollowActions.cpp` melee/healer `MoveTo` updates)

### MapUpdate.Threads (verified 2026-12-05)
- **Effective value:** `MapUpdate.Threads = 2` at `/home/wonky/AzerothCore/azerothcore-wotlk/env/dist/etc/worldserver.conf:1334` (read-only grep).
- The shipped default in the same file's comment block is `1` (lines 1330-1332). The live container environment was not inspected, so an env-var override cannot be ruled out.

## 2. Core Repository Checkout (`azerothcore-wotlk`)
- **Host path:** `/home/wonky/AzerothCore/azerothcore-wotlk`
- **Remote (`origin`):** `https://github.com/mod-playerbots/azerothcore-wotlk.git`
- **Checked-out branch / HEAD:** `companions` @ `94c6c22659300ebdb3a1d57fdda20ca398e94c81`
- **Base for custom commits:** `7f12e89ee` (`Merge pull request #254 from mod-playerbots/test-staging`)
- **`origin/master` merge-base (local ref):** `e72b2219697d098f861e91d6c52064bfe20644c9`
- **Remote contains HEAD:** no `origin/*` ref contains `94c6c2265` (not pushed).
- **Working tree status (2026-12-05):** 0 modified tracked files. Untracked `config/` and `ip-dbc/` are excluded from export as instructed.
- **7 Local Installer Patch Commits (`git rev-list --count 7f12e89ee..94c6c2265` = 7, no merges):**
  1. `ca0ed3324` — `Installer patch 0001-lfg-unrestricted-loot (core part)`
  2. `9cece15d9` — `Installer patch 0004-playerbot-wintergrasp-siege (core part)`
  3. `8fa985361` — `Installer patch 0008-core-item-update-queue-dedup (core part)`
  4. `044e55609` — `Installer patch 0010-core-dynamic-visibility-extend (core part)`
  5. `2886fb4aa` — `Installer patch 0012-core-bot-aura-batching (core part)`
  6. `e6b1f7b14` — `Installer patch 0013-core-gameevent-sai-sweep-skip (core part)`
  7. `94c6c2265` — `Installer patch 0018-core-modifyaurastate-iterator-safety (core part)`

  Note: `7f12e89ee^..94c6c2265` would add 99 upstream commits; the base commit itself is not a custom commit, so the exclusive range is the correct one.

## 3. `mod-playerbots` Repository Checkout
- **Host path:** `/home/wonky/AzerothCore/azerothcore-wotlk/modules/mod-playerbots`
- **Remote (`origin`):** `https://github.com/mod-playerbots/mod-playerbots.git`
- **Checked-out branch / HEAD:** `build/merged-fixes-20261201` @ `13634514b1aeec616b100b7dd196031286eb4d7c`
- **Remote contains HEAD:** no `origin/*` ref contains `13634514` (not pushed).
- **Base for custom commits:** `7bae1b5c58c76a0aa20381155edc08096d1485b2` (`Merge pull request #2804 from mod-playerbots/test-staging`). Local `origin/master` is `405f8119`, which is 130 commits ahead of the base, so the fork is not rebased onto current upstream.
- **Committed range `7bae1b5c..13634514`:** 138 commits, of which 14 are merges. `203` files changed (`+62848 / -177`).
- **Working tree (2026-12-05):** 56 entries = 35 modified (`M`) + 21 untracked (`??`). Earlier notes said 144 files / 49; those counts are stale.
  - 43 are `Companion*` files. All 43 are byte-identical to `hearthcore/mod-playerbots-companions/` (checked with `diff -q`), so they are not re-exported.
  - 13 are non-`Companion*` tracked files and are exported in `working-tree-noncompanion.diff` (see section 6).

### Mirror state (`hearthcore/mod-playerbots-companions/`)
- The mirror covers all 43 dirty `Companion*` files exactly (0 differ).
- Non-`Companion*` files in the mirror: `GuildBankAction.cpp`, `ReviveFromCorpseAction.cpp`, `LfgActions.cpp`, `Playerbots.cpp` are identical to the working tree. `PlayerbotAI.h` in the mirror equals committed HEAD but **differs** from the working tree (its uncommitted edits are in the exported diff). `PlayerbotAI.cpp` is not in the mirror.
- `FollowActions.cpp` is in the mirror and is **identical to the working-tree version**, including the uncommitted lines. It is not in the `mirror-cpp` file list in `ops/sync-monorepo.sh`, so a future `--mirror-cpp` run will not refresh it.

## 4. FollowActions.cpp finding
- **Path:** `modules/mod-playerbots/src/Ai/Base/Actions/FollowActions.cpp` (header `FollowActions.h` is unchanged).
- **Changed vs base `7bae1b5c`:** yes, +47 lines in total.
  - +18 lines committed in `ef352a69` (`companions: lead mode v2 ...`), inside the committed range.
  - +29 lines uncommitted in the working tree (hunks at `@@ -209` and `@@ -263`).
- **Captured in exports:** yes, both parts.
  - Committed hunk: `committed-net-7bae1b5c..13634514.diff`.
  - Uncommitted hunk: `working-tree-noncompanion.diff`. Verified with `git apply --check` against `13634514`.
- **Against `origin/master` (`405f8119`, local ref):** 77 insertions, 4 deletions. This includes upstream drift since `7bae1b5c` (upstream changed 4 lines and removed 59 that the fork no longer has), so it is not a pure fork delta.
- **Mirror:** the mirrored copy equals the working tree (see section 3).

## 5. Runtime Coop Configuration Summary (`playerbots.conf`)
- `AiPlayerbot.Companion.Coop.Enabled = 1`
- `AiPlayerbot.Companion.Coop.EnabledDungeonMaps = "36,34,389"`
- `AiPlayerbot.Companion.Coop.EnabledLfgDungeons = "6,12,4"`
- `AiPlayerbot.Companion.Coop.AllowCrossFactionRdf = 1`
- `AiPlayerbot.Companion.Coop.MaxManagedGroups = 1`
- `AiPlayerbot.Companion.Coop.MaxTotalInstances = 4`
- `AiPlayerbot.Companion.Coop.MaxOnlinePopulation = 80`
- `AiPlayerbot.Companion.Coop.MaxTickP99Ms = 80` (code default 45; raised 2026-12-18, see PHASE_II_STAGING_THRESHOLDS.md section 1)
- `AiPlayerbot.Companion.Coop.RecoverTickP99Ms = 60` (code default 38)
- `AiPlayerbot.Companion.Lead.SearchRange = 400`

## 6. Exported Native Patches (`native-patches/`)
Generated 2026-12-05 from the git checkouts above.

| File | Bytes | Contents / verification |
|---|---|---|
| `core/0001-…-lfg-unrestricted-loot-core-part.patch` | 1472 | `format-patch` of core commit 1 of 7 |
| `core/0002-…-playerbot-wintergrasp-siege-core-part.patch` | 4040 | commit 2 of 7 |
| `core/0003-…-core-item-update-queue-dedup-core-part.patch` | 2344 | commit 3 of 7 |
| `core/0004-…-core-dynamic-visibility-extend-core-part.patch` | 2943 | commit 4 of 7 |
| `core/0005-…-core-bot-aura-batching-core-part.patch` | 2537 | commit 5 of 7 |
| `core/0006-…-core-gameevent-sai-sweep-skip-core-part.patch` | 4555 | commit 6 of 7 |
| `core/0007-…-core-modifyaurastate-iterator-safety-core-part.patch` | 4613 | commit 7 of 7 |
| `core/net-7f12e89ee..94c6c2265.diff` | 18680 | net diff of the 7 commits (9 files, +148/-46). Verified: `git am` of the 7 patches on `7f12e89ee` yields a tree identical to `94c6c2265`. |
| `mod-playerbots/committed-net-7bae1b5c..13634514.diff` | 2953513 | net committed diff, `--binary`. Verified: `git apply` onto `7bae1b5c` succeeds, and the resulting index tree is identical to `13634514`. |
| `mod-playerbots/working-tree-noncompanion.diff` | 34433 | uncommitted changes to the 13 non-`Companion*` tracked files (`conf/playerbots.conf.dist`, `ChooseTargetActions.cpp`, `EquipAction.cpp`, `FollowActions.cpp`, `GuildBankAction.cpp`, `ReleaseSpiritAction.cpp`, `ReviveFromCorpseAction.cpp`, `RestoShamanStrategy.cpp`, `PlayerbotAI.cpp/.h`, `PlayerbotAIConfig.cpp/.h`, `Script/Playerbots.cpp`). Verified: applies to `13634514`. |
| `modules/mod-multibot-bridge.diff` | 1621 | uncommitted change to `src/MultiBotBridge.cpp` (+20). Verified with a reverse check against the live tree. |

Author identities in the patch `From:` headers were replaced with `Redacted Author <redacted@users.noreply.github.com>`. Commit dates and subjects are unchanged.

Companion-named files are not exported: they are already in `mod-playerbots-companions/`.

## 7. Installed Modules (`/home/wonky/AzerothCore/azerothcore-wotlk/modules/`)

| Module | Git state | Remote | HEAD | Dirty | Export |
|---|---|---|---|---|---|
| `mod-ah-bot-plus` | not tracked by core (`modules/*` ignored), no own `.git` | n/a | n/a | n/a | none (no pin) |
| `mod-ahbot-price` | same | n/a | n/a | n/a | none (no pin) |
| `mod-arena-roster` | same | n/a | n/a | n/a | none (no pin) |
| `mod-battleground-bots` | same | n/a | n/a | n/a | none (no pin) |
| `mod-console-tools` | same | n/a | n/a | n/a | none (no pin) |
| `mod-enchanter-npc` | same | n/a | n/a | n/a | none (no pin) |
| `mod-era-talents-stub` | same | n/a | n/a | n/a | none (no pin) |
| `mod-playerbot-chatter` | same | n/a | n/a | n/a | none (no pin) |
| `mod-raid-roster` | same | n/a | n/a | n/a | none (no pin) |
| `mod-wintergrasp-bots` | same | n/a | n/a | n/a | none (no pin) |
| `mod-junk-to-gold` | own repo | `https://github.com/noisiver/mod-junk-to-gold.git` | `2134690` | 0 | n/a |
| `mod-multibot-bridge` | own repo | `https://github.com/Wishmaster117/mod-multibot-bridge.git` | `1da0598` | 1 (`src/MultiBotBridge.cpp`) | `modules/mod-multibot-bridge.diff` |
| `mod-playerbots` | own repo | `https://github.com/mod-playerbots/mod-playerbots.git` | `13634514` | 56 | section 6 |
| `mod-raid-gate` | own repo | none | `2892816` | 0 | n/a (no remote, nothing to pin) |

- The 10 "not tracked" modules are ignored by the core `.gitignore` (`/modules/*`).
- **2026-12-06 provenance update (#256):**
  - **9 of the 10 unversioned modules are 100% byte-identical** (`diff -rq` = 0 diffs) to the public wrapper repository `/home/wonky/AzerothCore/modules/` (`https://github.com/lathcf/azerothcore-playerbots-docker-automated.git` @ `e8f9c15e91781c5b18645f6ec12ca3cb92285872`): `mod-ah-bot-plus` (`sha256:7db65f20b3cd71e9`, 23 files), `mod-ahbot-price` (`ee3397efb123e86c`, 9 files), `mod-arena-roster` (`4d691c86f8649025`, 15 files), `mod-battleground-bots` (`9efbb2358403b35d`, 16 files), `mod-console-tools` (`350ab59899b9eb92`, 2 files), `mod-enchanter-npc` (`4bd4ace431cd2923`, 17 files), `mod-playerbot-chatter` (`9e4e2ecbe7b95465`, 44 files), `mod-raid-roster` (`ceb5f1b7edfc1c05`, 24 files), and `mod-wintergrasp-bots` (`547a8a8eebda8748`, 8 files). That wrapper repo also carries `repo-pins.txt` pinning `azerothcore-wotlk` (`7f12e89ee`), `mod-playerbots` (`7bae1b5c`), `mod-multibot-bridge` (`1da05982`), and `mod-era-talents` (`0dac15c4`).
  - **Only 2 small modules remain outside public remotes** (tree SHA-256 over sorted relative path + file bytes):
    - `mod-era-talents-stub`: 5 files, 10,860 B, `sha256:c8c6d80ec4be0bc2`
    - `mod-raid-gate`: 8 files, 11,416 B, local git HEAD `2892816`, `sha256:d9d4ea355f1899d9`
  - **Mirror hash check (2026-12-06):** `FollowActions.cpp` (`0aa65753f30f`), `GuildBankAction.cpp` (`ac94271889f1`), `ReviveFromCorpseAction.cpp` (`7f590ee177c6`), `LfgActions.cpp` (`77b731f13cd7`), and `Playerbots.cpp` (`8498bce80918`) are byte-identical between live and mirror; `PlayerbotAI.h` still drifts (`live=1c546298d778`, `mir=d98c0bf0d128`).

## 8. Remaining Gaps and Blockers to a Reproducible Cloud Build
1. **No pushed pins.** Neither `94c6c2265` (core) nor `13634514` (mod-playerbots) is on any remote branch. A cloud build has to use either a pushed fork or the bases plus patches. Bases: core `7f12e89ee`, mod-playerbots `7bae1b5c`. A `pins.json` does not exist in `ops/` yet.
2. **Module bases are old.** mod-playerbots' base is 130 commits behind local `origin/master`. Core's `origin/master` merge-base is `e72b2219`, which is not `7f12e89ee`.
3. **Untracked modules.** Ten modules inside the core checkout are not under git. Their content needs a separate hash-and-archive capture before they can be pinned.
4. **Commit history is not exported as patches.** The 14 merge commits make a format-patch series unappliable; `committed-net-…diff` is the reproducible form. Regenerate history with `git format-patch 7bae1b5c..13634514` from the live checkout if needed.
5. **Uncommitted core directories.** `config/` and `ip-dbc/` are untracked in core and were not exported, as instructed. A cloud build that needs them will fail.
6. **Live image not re-verified.** Section 1 is from 2026-12-03. Docker was not inspected on 2026-12-05.
7. **Mirror drift.** `src/Bot/PlayerbotAI.h` differs between the mirror and the working tree, and `PlayerbotAI.cpp` is not mirrored. `FollowActions.cpp` is mirrored but not listed in `ops/sync-monorepo.sh --mirror-cpp`.
8. **Owner first names in patch content.** Some owner first names appear in code comments, one commit subject, and a functional default string (`Aldric.Blessings` / `DEFAULT_ALDRIC_BLESSINGS`). Redacting them would change code, so they were left as-is. The same names already appear in tracked files of this repo.
9. **Secret scan.** `ops/sync-monorepo.sh --scan-only` (repo-root scan, no write mode) passed with 0 leaks on 2026-12-05. A separate grep of the new patches for `password|passwd|secret|token|api_key|PRIVATE KEY|BEGIN RSA|@gmail|MYSQL_ROOT_PASSWORD|sk-ant`, and for IPs other than 127.0.0.1, found only code identifiers (`token`, `Tokenize`, `GroupToken`) and no credentials, keys or IP addresses. Author identities were redacted as above.
