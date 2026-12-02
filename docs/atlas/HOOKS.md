# Atlas hook points (companion overlay)

**BLUF:** 9 one-line scopes in 5 existing files, plus one `Tick` call. All are no-ops when `AiPlayerbot.Companion.Perf.Enable=0` (one relaxed atomic load). All 6 files syntax-check against the pinned compile flags (`python ops/atlas/syntax-check.py`, with `HC_NATIVE_DIR` set). **Not linked or run**: no worldserver was built here. Evidence: SOURCE-EVIDENCE + syntax check only.

| File:line | Scope | What it times |
|---|---|---|
| `CompanionBotMgr.cpp:823` | `hc_perf::Tick(elapsed)` | Flush check; first call loads config |
| `CompanionBotMgr.cpp:831` | `COMPANION_PLANNER` | Whole companion world update |
| `CompanionDuty.cpp:2053` | `BANK_INSPECT` | Guild-bank snapshot SQL, every 60 s |
| `CompanionCraft.cpp:766` | `BANK_INSPECT` | `BankAvailable` (#45) |
| `CompanionCraft.cpp:1150` | `RECIPE_SELECT` | `ChooseRecipe` (#45) |
| `CompanionBrain.cpp:542` | `INVENTORY_SCAN` | One sample per `ClassifyItem` |
| `CompanionBrain.cpp:920` | `SQL` | `ReloadWeights` |
| `CompanionBrain.cpp:1024` | `SQL` | `ReloadBankRequests` |
| `CompanionLife.cpp:542` | `SQL` | `ReloadAll` (300 s sync) |

## Rebase note for CRUCIBLE-NATIVE and other lanes
Hooks are single statements placed right after function entry. If another lane edits the same functions, keep both; the scope line has no dependencies besides `#include "CompanionPerf.h"`. Line numbers drift; grep `HC_PERF_SCOPE`.

## Not hooked (needs upstream patch)
Upstream `Engine::ProcessTriggers`, `PlayerbotAI::UpdateAIInternal`, aura search and grid queries live in mod-playerbots, not the overlay. Use upstream `PerfMonitor` for those (see `EXPERIMENTS.md`). The scheduler shadow counters (`CTR_SHADOW_*`) exist in the registry but have **no call site yet**: wiring `ShadowBot::Observe` into `PlayerbotAI::DoNextAction` requires an upstream patch and is a follow-up.
