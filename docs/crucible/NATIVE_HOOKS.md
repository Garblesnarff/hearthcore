# Native telemetry hooks — every change to existing C++

**BLUF:** Seven existing files get one-line calls into `CompanionTelemetry`. Each call returns at once when telemetry is off. None changes a branch, a return value or a game rule. All touched files pass `-fsyntax-only` with the real worldserver flags. **No link, no run.**

## Verification state

| File | Change | Syntax check against pinned core `7f12e89ee5f4` / module `7bae1b5c58c7` |
|---|---|---|
| `src/Bot/CompanionTelemetryLogic.h` (new) | Pure logic, std types only | rc=0 with `g++ -std=c++17 -Wall -Wextra -Werror` and run by `tests/test_crucible_telemetry_native.py` |
| `src/Bot/CompanionTelemetry.h/.cpp` (new) | Engine side: config, poll, commands, flush | `.cpp` rc=0 |
| `src/Ai/Base/Strategy/CompanionLeadStrategy.cpp` | 5 calls (below; the `OnPartyWipe` call moved to `CompanionLife`) | rc=0 |
| `src/Bot/CompanionBotMgr.cpp` | tick, 2 stuck sites | rc=0 |
| `src/Bot/CompanionDuty.cpp` | activity start and end | rc=0 |
| `src/Bot/CompanionLife.cpp` | life event mirror; `OnPartyWipe` from `OnPlayerDeath` (the #199 wipe evaluator) | rc=0 |
| `src/Script/Playerbots.cpp` | `OnDamage`/`OnHeal` (UnitScript), `OnPlayerSpellCast`/`OnPlayerEnterCombat` (PlayerScript) forward to telemetry | rc=0 |
| `src/Script/PlayerbotCommandScript.cpp` | `.companion telemetry` row and handler | rc=0 |

The checks ran in a tree whose mirror is **incomplete** (compile-only gap-fill stubs from the native build lane). A binary from that tree is not the installed server. Full build, link and any runtime proof belong to the native build lane and to a staging run.

## Hook list

| Site | Call | Why there |
|---|---|---|
| `CompanionLead::NoteDeath`, first line | `OnBotDeath(victim)` | Counts a death anywhere, before the dungeon filter |
| `PlayerbotsUnitScript::OnDamage` (existing override) | `OnDamage(attacker, victim, dmg)` | Fires inside `Unit::DealDamage`. Writes a lock-free `CombatAccumulator`; the world thread drains it each poll. No SQL, no allocation on the damage path |
| `PlayerbotsUnitScript::OnHeal` (new override, `UNITHOOK_ON_HEAL`) | `OnHeal(healer, target, gain)` | `gain` is effective healing, so overheal is **not** measurable here |
| `PlayerbotsPlayerScript::OnPlayerSpellCast` (`PLAYERHOOK_ON_SPELL_CAST`) | `OnSpellCast(player, spell)` | Fires at cast START: counts attempts, not success or failure |
| `PlayerbotsPlayerScript::OnPlayerEnterCombat` (`PLAYERHOOK_ON_PLAYER_ENTER_COMBAT`) | `OnBossEngaged(player, enemy)` | Boss creatures only, 30 s dedup per boss guid |
| `CompanionTelemetry::Poll` (in-combat members) | hp and mana resource-sample counters | `hp_samples`, `hp_low_samples`, `mana_samples`, `mana_low_samples`, `mana_pct_sum` |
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
| Ability attempt, success, failure with reason (`OnAbility` is declared; no caller). `spell_casts` counts starts only | engine spell-result hook or action execution wrappers | melee, ranged, hunter pet, healer triage (ability success) |
| Threat table samples | map-thread hook; damage taken by the tank is a PROXY only | tank threat, multi-target tanking |
| Decision cost per tick (microseconds) | Atlas perf timers | coordinate with the Atlas native lane, do not add a second timer |
| `craft_failed` | `CompanionCrafting` failure branch | |
| `lfg_admitted` (native event) | LFG admission | master already logs `accepted native LFG proposal`; use `hearthcore/crucible/logchannel.py` |
| Equip event at the source | item equip handler (today: equipment hash poll) | |
| Chain-pull readiness | chain-pull path (issue #35 asks for one shared snapshot) | |
| Overheal | needs the raw heal amount, not the effective gain | healer triage |

**Not hooks any more:** lease outcomes (`lease end ... outcome=`, `lease refused`, `lease stall`), LFG admission, final-boss kill, wipes, chain pulls, healer tether waits, kill-order decisions and slow ticks are already `LOG_INFO` lines on master. They are parsed in Python by `hearthcore/crucible/logchannel.py`; no native change is needed.

## Safety review notes

- Telemetry writes only to its own two tables. It reads player state; it never writes player or world state.
- The hooks take one mutex briefly. The mutex is not held across an engine call or a DB call, except the async enqueue inside flush.
- `Poll()` iterates `ObjectAccessor::GetPlayers()` on the world thread, as `live_positions` already does. It touches companions only.
