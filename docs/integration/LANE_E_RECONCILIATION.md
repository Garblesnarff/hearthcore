# Lane E reconciliation: PR #177 (Intel) against master `5848056`

BLUF: #177 is additive only (docs, catalog tools, scenario files). It does not conflict with master.
Four of its ten ranked findings are now fixed or partly fixed in master. Six are still open at the
pinned upstream. No finding was measured natively. Every status below is **source evidence**
(reading code), not gameplay evidence.

- Master inspected: `5848056d56f244ced60cc8bb712dd1ce244ad540`.
- Upstream module inspected: `/home/user/native/acore/modules/mod-playerbots` at `7bae1b5c` (the pin
  from PR #183, which is **inferred, not confirmed by the owner**). #177 used upstream master `86d1a19`.
  Line numbers below are for `7bae1b5c` unless the path starts with `mod-playerbots-companions/`.
- Tests: `python -m unittest tests.test_intel_catalogs tests.test_intel_competence` ran 9 tests, OK, 1 skipped
  (the skip is the Crucible validator: the Crucible package is not in master yet).

## 1. Finding-by-finding status

| # | #177 finding | Status on master | Evidence |
|---|---|---|---|
| 1a | `FindGroupHealer` takes the first healer slot with no alive/nearest check | **FIXED-BY #189** (and #188) | `mod-playerbots-companions/src/Ai/Base/Strategy/CompanionLeadStrategy.cpp:206-260`: nearest alive healer in the exact instance, lowest GUID tie-break, remembers known healers. |
| 1b | Coop group with no healer returns null and gates on the wrong unit | **FIXED-BY #188** | `CompanionPullReadinessLogic.h:~283-290`: coop group with no healer slot returns `healer_unavailable`. |
| 1c | "Which healer is on the tank" is not considered | **STILL OPEN** | `FindGroupHealer` picks the healer nearest to the tank, not the healer assigned to the tank. Two healers: both are checked for mana only. |
| 2 | Owner-led groups gate on the human owner's mana | **STILL PRESENT** | `CompanionPullReadinessLogic.h:232-239,275-278`: `owner_low_mana` blocks a non-coop pull whenever the owner has a mana pool. No test asserts or rejects it. May be intended (a human waits to drink). Owner decision. |
| 3 | `avoid aoe` only with a human master | **STILL OPEN** | `src/Bot/Factory/AiFactory.cpp:290`: `autoAvoidAoe && facade->HasGameClientMaster()`. The overlay does not change it. |
| 4 | Interrupts have no importance filter | **STILL OPEN** | `src/Bot/PlayerbotAI.cpp:4293-4318` checks only the bot's own interrupt spell. `src/Ai/Base/Trigger/GenericTriggers.cpp:419-421` fires on any interruptible cast. |
| 5 | Healing target choice is percent based | **STILL OPEN** | `src/Ai/Base/Value/PartyMemberToHeal.cpp:28` (`compareByHealth`), `:53,:78` (`GetHealthPct`). |
| 6 | Priority scale inconsistency | **UNVERIFIED** | Not re-checked in this lane. |
| 7 | Threat control is a binary cutoff, attackers x group loops | **STILL OPEN** (cost is a **hypothesis**) | `src/Ai/Base/Value/ThreatValues.cpp:17` (loop over attackers), `:51` (loop over group per attacker). Each bot repeats it. |
| 8 | Pull selection ignores pack size and patrols | **PARTIAL** | `CompanionLeadStrategy.cpp:406,717-728`: far pulls avoid paths within 15 yd of another pullable unit. No pack size, caster mix or patrol term. `CompanionRouteLogic.h` (#200) weights exposure for quest travel, not pulls. |
| 9 | #39 / #43 / #44 need verification | **FIXED-BY #188 / #190 / #199 (in code)** | `CompanionPullReadinessLogic.h`, `CompanionUnstuckLogic.h`, `CompanionRelationshipEvidenceLogic.h` exist on master. Not verified in gameplay. #17 stays open. |
| 10 | 50 of 92 dungeon rows have no upstream strategy | **STILL TRUE** (93 rows now) | Re-ran `hearthcore.intel.encounter_catalog` at `7bae1b5c`: 42 with, 50 without. No strategy for The Deadmines, The Stockade, Wailing Caverns, Shadowfang Keep. |

## 2. Classification of #177 content

| File group | Class | Reason |
|---|---|---|
| `docs/intel/PLAYERBOT_AI_AUDIT.md` | Partially superseded | Findings 1a, 1b, 9 fixed. A status block was added (section 1 above). Keep. |
| `docs/intel/TANK_HEALER_DPS.md` | Partially superseded | Tank pull and healer readiness text predates #188/#189. Status pointer added in `docs/intel/README.md`. |
| `docs/intel/ARCHITECTURE_OPTIONS.md` | Unique and valuable | No equivalent in master. Basis for the blackboard work. |
| `docs/intel/CLASS_COMPETENCE.md`, `data/class_strategy_tables.json` | Unique and valuable | No equivalent. |
| `docs/intel/DUNGEON_RAID_CATALOG.md`, `data/encounter_catalog.json`, `hearthcore/intel/*.py` | Unique and valuable | Re-verified at the pin. Catalog JSON is for `86d1a19`; counts match at `7bae1b5c`. |
| `docs/intel/EXTERNAL_RESEARCH.md` | Unique, partly unverified | arXiv and some pages were blocked. Marked in the file. |
| `docs/intel/COMPETENCE_EVENTS.md`, `experiments/competence/*.json` | Unique, **Deferred** | Scenarios assert events that no native emitter writes on master. Crucible reconciliation (Lane C) decides the schema. Definition only. |
| `tests/test_intel_*.py` | Unique and valuable | Pass. |
| Conflicts | none | `git diff --name-only` shows no overlap with files changed in master. |
| Obsolete | none | |

## 3. Integration plan

1. Salvage PR (this lane): #177 content + this document + status block. Docs and tools only.
2. Blackboard PR (stacked on the salvage PR): pure component, tests, design, roadmap.
3. Do not close #177. Close it only after the salvage PR merges (owner decision).
