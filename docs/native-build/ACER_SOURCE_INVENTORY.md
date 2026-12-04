# Acer Genuine Native Source Inventory & Provenance (#228 / #216)

Captured directly from the live Acer host on `2026-12-03` (local CST / `2026-12-04T05:56Z`) during **Issue #228** execution. No credentials, production databases, or personal data are included.

## 1. Deployed Binary Identity (Live `ac-worldserver`)
- **Docker image:** `acore/ac-wotlk-worldserver:master`
- **Image digest:** `sha256:73acaa4f7ba24ac62acdb190df23ddc03782bdc8d9cd1001c85f1dc28f16eee2`
- **Created:** `2026-12-04T05:56:37.357398899Z`
- **Binary `/azerothcore/env/dist/bin/worldserver` SHA-256:** `5497596760091b5411b6443a14d43d77f56325ad938d6506ac46caf4892a7d4c`
- **Hearthcore `master` revision built into image:** `2f44dcc` (includes PRs #219, #220, #221, #222, #223, #225, #226, #227 + `FollowActions.cpp` melee/healer `MoveTo` updates)
- **Effective `MapUpdate.Threads`:** `2` (`/home/wonky/AzerothCore/azerothcore-wotlk/env/dist/etc/worldserver.conf:1334`)

## 2. Core Repository Checkout (`azerothcore-wotlk`)
- **Host path:** `/home/wonky/AzerothCore/azerothcore-wotlk`
- **Remote (`origin`):** `https://github.com/mod-playerbots/azerothcore-wotlk.git`
- **Checked-out branch / HEAD:** `companions` @ `94c6c22659300ebdb3a1d57fdda20ca398e94c81`
- **Upstream `origin/Playerbot` base commit:** `7f12e89ee` (`Merge pull request #254 from mod-playerbots/test-staging`)
- **Upstream `origin/master` merge-base:** `e72b2219697d098f861e91d6c52064bfe20644c9`
- **Working tree status:** Clean (0 modified tracked files; 2 local untracked dirs `config/`, `ip-dbc/`).
- **7 Local Installer Patch Commits (`7f12e89ee..94c6c2265`):**
  1. `ca0ed3324` — `Installer patch 0001-lfg-unrestricted-loot (core part)`
  2. `9cece15d9` — `Installer patch 0004-playerbot-wintergrasp-siege (core part)`
  3. `8fa985361` — `Installer patch 0008-core-item-update-queue-dedup (core part)`
  4. `044e55609` — `Installer patch 0010-core-dynamic-visibility-extend (core part)`
  5. `2886fb4aa` — `Installer patch 0012-core-bot-aura-batching (core part)`
  6. `e6b1f7b14` — `Installer patch 0013-core-gameevent-sai-sweep-skip (core part)`
  7. `94c6c2265` — `Installer patch 0018-core-modifyaurastate-iterator-safety (core part)`

## 3. `mod-playerbots` Repository Checkout
- **Host path:** `/home/wonky/AzerothCore/azerothcore-wotlk/modules/mod-playerbots`
- **Remote (`origin`):** `https://github.com/mod-playerbots/mod-playerbots.git`
- **Checked-out branch / HEAD:** `build/merged-fixes-20261201` @ `13634514b1aeec616b100b7dd196031286eb4d7c`
- **Upstream `origin/master` merge-base:** `7bae1b5c58c76a0aa20381155edc08096d1485b2`
- **Commits ahead of `7bae1b5c`:** `138` local commits touching `203` files, plus `28` modified tracked files and `21` untracked `*Logic.h` / `*Policy.h` / `*Disposition.h` headers in the working tree (`224` total distinct files modified/added vs upstream `7bae1b5c`).

### Mirror Completeness (`hearthcore/mod-playerbots-companions/`)
- **Working-tree modified + untracked files (`49` total):** **49/49 (100%)** now byte-for-byte mirrored into `hearthcore/mod-playerbots-companions/` (recovered `src/Ai/Base/Actions/FollowActions.cpp`).
- **All `Companion*` files vs upstream `7bae1b5c`:** **100%** mirrored (recovered all 7 missing files that PR #216 previously had to gapfill with stand-ins):
  - `src/Ai/Base/Strategy/CompanionClassStrategy.h`
  - `src/Ai/Base/Strategy/CompanionCraftStrategy.h`
  - `src/Ai/Base/Strategy/CompanionDutyStrategy.cpp`
  - `src/Ai/Base/Strategy/CompanionDutyStrategy.h`
  - `src/Ai/Base/Strategy/CompanionGatherStrategy.cpp`
  - `src/Ai/Base/Strategy/CompanionGatherStrategy.h`
  - `src/Ai/World/Rpg/Strategy/CompanionQuestStrategy.h`
- **Remaining non-`Companion*` modified files vs `7bae1b5c` (`144` files):** Stock `mod-playerbots` files modified on local branch `build/merged-fixes-20261201` (e.g., `mod-playerbots.cmake`, `conf/playerbots.conf.dist`, `ActionContext.h`, `MovementActions.cpp`, `PullActions.cpp`, `LootAction.cpp`, SQL updates). These are **not** yet mirrored in `hearthcore/mod-playerbots-companions/`; to build a 100% reproducible cloud binary without stand-ins, either:
  1. Push the local `companions` (`94c6c2265`) and `build/merged-fixes-20261201` (`13634514`) forks to private/public GitHub forks and pin them in `ops/native-build/pins.json`, **or**
  2. Export the exact `7bae1b5c..13634514` patch series for those 144 files (plus the 7 core patches `7f12e89ee..94c6c2265`).

## 4. Installed Modules (`/home/wonky/AzerothCore/azerothcore-wotlk/modules/`)
14 modules present on the live server:
- `mod-ah-bot-plus`
- `mod-ahbot-price`
- `mod-arena-roster`
- `mod-battleground-bots`
- `mod-console-tools`
- `mod-enchanter-npc`
- `mod-era-talents-stub`
- `mod-junk-to-gold`
- `mod-multibot-bridge`
- `mod-playerbot-chatter`
- `mod-playerbots`
- `mod-raid-gate`
- `mod-raid-roster`
- `mod-wintergrasp-bots`

## 5. Runtime Coop Configuration Summary (`playerbots.conf`)
- `AiPlayerbot.Companion.Coop.Enabled = 1`
- `AiPlayerbot.Companion.Coop.EnabledDungeonMaps = "36,34,389"`
- `AiPlayerbot.Companion.Coop.EnabledLfgDungeons = "6,12,4"`
- `AiPlayerbot.Companion.Coop.AllowCrossFactionRdf = 1`
- `AiPlayerbot.Companion.Coop.MaxManagedGroups = 1`
- `AiPlayerbot.Companion.Coop.MaxTotalInstances = 4`
- `AiPlayerbot.Companion.Coop.MaxOnlinePopulation = 80`
- `AiPlayerbot.Companion.Lead.SearchRange = 400`
