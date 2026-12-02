# Native telemetry hooks — every change to existing C++

**BLUF:** Five existing files get one-line calls into `CompanionTelemetry`. Each call returns at once when telemetry is off. None changes a branch, a return value or a game rule. All touched files pass `-fsyntax-only` with the real worldserver flags. **No link, no run.**

## Verification state

| File | Change | Syntax check against pinned core `7f12e89ee5f4` / module `7bae1b5c58c7` |
|---|---|---|
| `src/Bot/CompanionTelemetryLogic.h` (new) | Pure logic, std types only | rc=0 with `g++ -std=c++17 -Wall -Wextra -Werror` and run by `tests/test_crucible_telemetry_native.py` |
| `src/Bot/CompanionTelemetry.h/.cpp` (new) | Engine side: config, poll, commands, flush | `.cpp` rc=0 |
| `src/Ai/Base/Strategy/CompanionLeadStrategy.cpp` | 6 calls (below) | rc=0 |
| `src/Bot/CompanionBotMgr.cpp` | tick, 2 stuck sites | rc=0 |
| `src/Bot/CompanionDuty.cpp` | activity start and end | rc=0 |
| `src/Bot/CompanionLife.cpp` | life event mirror | rc=0 |
| `src/Script/PlayerbotCommandScript.cpp` | `.companion telemetry` row and handler | rc=0 |

The checks ran in a tree whose mirror is **incomplete** (compile-only gap-fill stubs from the native build lane). A binary from that tree is not the installed server. Full build, link and any runtime proof belong to the native build lane and to a staging run.

## Hook list

| Site | Call | Why there |
|---|---|---|
| `CompanionLead::NoteDeath`, first line | `OnBotDeath(victim)` | Counts a death anywhere, before the dungeon filter |
| `NoteDeath`, inside `gWipes.Note(...)` true branch | `OnPartyWipe(victim)` | Reuses the existing all-members-dead detector; the branch now has braces |
| `NoteBossKill`, after the boss check | `OnBossKilled(killer, killed)` | Only dungeon or world bosses |
| `PickPullTarget`, around `ReadyToPull(botAI, true)` | `OnPullReadiness(bot, ready)` | The result is stored once; `ReadyToPull` is **not** called a second time because it has side effects |
| pull action, after `NoteTankAttack(target)` | `OnTankPull(bot, target)` | Reads the stored gate result |
| pull action, "cannot reach" branch | `OnNavFailure(bot, "pull_unreachable", entry)` | |
| `CompanionBotMgr::Update` | `CompanionTelemetry::Update(elapsed)` | Poll, flush |
| combat watchdog, before teleport | `OnStuck(bot, "combat")` | |
| idle unstick, start of `doUnstuck` | `OnStuck(bot, "idle")` | |
| `CompanionDuty` adopt (two sites) | `OnActivitySelected(guid, name)` | |
| `CompanionDuty::CompleteDuty`, before `EndDutyState` | `OnActivityEnd(guid, name, how)` | `EndDutyState` clears the name, so the hook runs first |
| `CompanionLife::RecordEventInternal` | `OnLifeEvent(guid, type, summary, zone)` | Maps `quest_done`, `craft_done`, and `work_order` "Delivered ..." |

## Pending hook sites (not implemented; scenarios that need them are `unsupported_environment`)

| Need | Where it likely goes | Blocks |
|---|---|---|
| Ability attempt, success, failure with reason (`OnAbility` is declared; no caller) | action execution wrappers in the class strategies | melee, ranged, hunter pet, tank threat, multi-target tanking, healer triage |
| Damage and healing totals | `Unit::DealDamage` / heal script hooks | the same suites |
| Threat table samples | tank action tick | tank threat, multi-target tanking |
| Decision cost per tick (microseconds) | Atlas perf timers | coordinate with the Atlas native lane, do not add a second timer |
| Lease outcomes (`neutral`, `success`, `fail`) | `CompanionLease` end paths | regression #28, #29 |
| `boss_engaged` | boss pull | |
| `craft_failed` | `CompanionCrafting` failure branch | |
| `lfg_admitted` | LFG admission | |
| Equip event at the source | item equip handler (today: equipment hash poll) | |
| Chain-pull readiness | chain-pull path (issue #35 asks for one shared snapshot) | |

## Safety review notes

- Telemetry writes only to its own two tables. It reads player state; it never writes player or world state.
- The hooks take one mutex briefly. The mutex is not held across an engine call or a DB call, except the async enqueue inside flush.
- `Poll()` iterates `ObjectAccessor::GetPlayers()` on the world thread, as `live_positions` already does. It touches companions only.
