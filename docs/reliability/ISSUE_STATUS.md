# Reliability issue status

Base: origin/master `734dfcc8a14b7bd96bb37fdf759ace52de3de014`. Branch: `claude/lucid-planck-kf860k-reliability`.

Evidence levels used here: **logic-tested** = header logic compiled with `g++ -std=c++17 -Wall -Wextra -Werror` and run by `python -m unittest`. **syntax-checked** = the C++ wiring file passed `-fsyntax-only` with the real native build flags (NATIVE-BUILD `compile-tu.py`, gap-filled tree). **not run in game** = nothing here ran on a worldserver. No gameplay evidence exists for any item.

| Issue | Verdict on master `734dfcc` | Verdict after this branch | Evidence |
|---|---|---|---|
| #39 pull readiness roster and exact instance | OPEN | FIXED in code (logic-tested, wiring syntax-checked, not run in game) | `CompanionReadinessLogic.h` `Evaluate`; `CompanionLeadStrategy.cpp:362` and `:848` call it; slots use `ObjectAccessor::GetPlayer(*bot, guid)` (exact map object) |
| #35 healer selection and bounded tether | PARTIAL (first pull used owner as healer; tether had no stall exit) | FIXED in code (same evidence level) | `SelectHealer`, `Tether` in `CompanionReadinessLogic.h`; one `Evaluate` for first pull, range check and chain pull |
| #43 progress-aware unstuck | OPEN (elapsed-time only, repeated teleports) | FIXED in code (same evidence level) | `CompanionUnstuckLogic.h` `CombatWatch`, `IdleWatch`, `TeleportBudget`; `CompanionBotMgr.cpp:1976`, `:2343`; `CompanionBotMgr.h:361` |
| #28 neutral lease outcomes | OPEN (any lease end counted as quest failure) | FIXED in code (same evidence level) | `CompanionLeaseLogic.h` `CountsAsWorkFailure`, `MayEndLease`; `CompanionQuest.cpp:1727`, `:1747` |
| #29 lease retry and history | PARTIAL | FIXED in code (same evidence level) | `CompanionLeaseLogic.h` `Check`, `NoteSuccess`, `AreaEvents`, `Evict`; `CompanionLease.cpp:102-107`, `:372`; `OnBotLogout` in `CompanionBotMgr` |
| #34 work orders | PARTIAL | NOT CHANGED here. Owner: NEXUS2 fork. `bridge.py:944` still reads `LIMIT 16`; native 2-day expiry not verified by this fork | no edit made; the work-order files were out of scope |
| #17 native end-to-end RDF test | OPEN | OPEN. Needs a native run (Crucible lane). Only definitions added | `experiments/regression/*.json` are definitions, never executed |
| #38 gathering detours | OPEN | OPEN, not touched. Needs a cohesion rule decision | `CompanionCraftStrategy.cpp` and `CompanionLeadStrategy.cpp` contain gather logic; no change made |

## Not claimed
- No issue is closed by this work. Each fix needs a native build and a gameplay run before it counts.
- No tank "small fix" was made: no evidence in this pass beyond what #78 already fixed (`CompanionLeadStrategy.cpp:104-111`, unreachable target list).

## Regression scenarios (definitions only, NOT EXECUTED)
`experiments/regression/reg-39-*.json`, `reg-35-*.json`, `reg-43-*.json`, `reg-28-*.json`, `reg-29-*.json`. They pass `hearthcore.crucible.spec.validate_scenario` from PR #175. They have no `synthetic` block, so no result is implied.
