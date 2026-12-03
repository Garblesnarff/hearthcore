# Atlas native cost model (source-derived)

> **Superseded in part (2026-12-03).** Master `5848056` already contains #204 (live-profile-driven duty/fish/gather fixes) and #201 (per-evaluation inventory and bank context). The current ranking is `CANDIDATES_V2.md`; the experiment protocol is `EXPERIMENTS_V2.md`. This file keeps the source map (rows A1-A9, B1-B4). Where this file says "Atlas scopes" or `AiPlayerbot.Companion.Perf.*`, that system was NOT merged (it competed with master's `[SlowTickBot]`/`[SlowDuty]` telemetry and was dropped). Use the slow-log parser instead.

**BLUF:** This is a map of where native time and memory *probably* go, built by reading the pinned source. It is **not a measurement of the Acer.** No worldserver ran in this cloud session (no client data; see `docs/crucible/NATIVE_STAGING_FEASIBILITY.md`). Every row carries an evidence label. The Python planners are not the bottleneck candidates: PR #171 measured them below 0.4 ms.

Evidence labels used below, from weakest to strongest:

| Label | Meaning |
|---|---|
| HYPOTHESIS | Reasoned from the source. No number exists. |
| SOURCE-EVIDENCE | The code path is read and cited (file:line). Its cost share is still unknown. |
| MICROBENCHMARK | A number from an isolated program. It does not represent a worldserver. |
| NATIVE-MEASUREMENT | A number from a real worldserver run. **None exist in this document.** |

## Pinned sources

| Item | Revision | How established |
|---|---|---|
| Core (`mod-playerbots/azerothcore-wotlk`, branch `Playerbot`) | `e7e2e288e7d9` (2026-11-05) | **Inferred** by the NATIVE-BUILD lane (`ops/native-build/pins.json`); the repo never records the installed core. Owner to confirm. |
| Module `mod-playerbots` | `7bae1b5c58c7` (merge #3039, 2026-11-05), the documented base `405f8119` | Documented in `mod-playerbots-companions/NOTICE.md`. |
| Companion overlay | `mod-playerbots-companions/` @ this branch (mirror of installed `862e9bb0`) | In this repo. |

Citations use module-relative paths (`src/...`) on the pinned module tree unless they start with `mod-playerbots-companions/`. Line numbers are from the pinned tree and drift after any rebase onto newer upstream (upstream master was `86d1a19` on 2026-12-02 and already differs).

## What already exists upstream (do not rebuild)

| Mechanism | Where | Consequence for Atlas |
|---|---|---|
| `PerfMonitor` (`.playerbots pmon [reset\|tick\|stack\|toggle]`, config `AiPlayerbot.PerfMonEnabled`) | `src/Bot/Debug/PerfMonitor.{h,cpp}`; hooks at `src/Bot/Engine/Engine.cpp:212` (actions), `:470` (triggers), `src/Bot/Engine/Value/Value.h:76,85,103,112` (values), `Multiplier.cpp` | **Free first measurement with zero code.** Ranks every trigger, value, action and multiplier by total time and call count. Caveats below. |
| Per-bot activity gate (`AllowActivity`, 4.5 to 5 s cache) | `src/Bot/PlayerbotAI.cpp:4778` (`AllowActive` at `:4597`) | A coarse "is this bot simulated at all" switch. `BotActiveAlone` and `SmartScale` (`AutoScaleActivity`, `:4798`) read the world diff. |
| Throttling delay (`nextAICheckDelay`, `ReactDelay`, `GlobalCooldown`, `DynamicReactDelay`, `PassiveDelay`) | `src/Bot/Engine/PlayerbotAIBase.cpp`, `src/Bot/PlayerbotAI.cpp:1488` onward | The existing cadence. Defaults in `conf/playerbots.conf.dist`: `ReactDelay 100`, `GlobalCooldown 500`, `IterationsPerTick 10`, `PassiveDelay 10000`. The installed server uses `ReactDelay=150`, `IterationsPerTick=5` (`docs/SERVER_STATE.md`). |
| `minimal` evaluation mode | `src/Bot/Engine/Engine.cpp:143` (`DoNextAction(..., minimal)`), `:442` (`ProcessTriggers`) | When a bot is not "active", only triggers and actions with relevance >= 100 run. This is already a reduced-fidelity path. |
| Wake on combat change | `src/Bot/PlayerbotAI.cpp` (`UpdateAI`, "Wake up if combat state changed") | Event-driven wakeup exists for exactly one event: combat enter or leave. |

**Caveat on upstream PerfMonitor.** Enabling it costs time: `start()` builds a `std::string`, takes a global mutex, does a `std::map<std::string>` lookup and `new`s an operation object per sample (`src/Bot/Debug/PerfMonitor.cpp`); each sample then takes a per-entry mutex. An earlier MICROBENCHMARK of that call pattern (about 91 to 105 ns per sample on one thread, 1,240 to 1,330 ns with four threads, shared 4-vCPU cloud VM) is NOT reproducible from this tree: the benchmark source and data file were not carried forward. Treat it as an unverified note. Use PerfMonitor to **rank** costs, not to quote percentages of an unmonitored server.

## Ranked findings

Rank = expected share of per-bot CPU, weighted by how cheaply and safely it could be reduced. "First measurement" is the exact next step; commands are in `docs/atlas/EXPERIMENTS_V2.md`.

### A. Upstream decision engine (applies to every bot)

| ID | Finding | Evidence | Why it may matter | Feasibility | First measurement |
|---|---|---|---|---|---|
| **A1** | Aura triggers search by **name string** across **all aura types**. `PlayerbotAI::GetAura(name,...)` and `HasAura(name,...)` convert the name to a wide string, lowercase it, then loop `auraType = SPELL_AURA_BIND_SIGHT .. TOTAL_AURAS` (1 .. 316; `TOTAL_AURAS = 317` in core `SpellAuraDefines.h:380`) and compare each aura effect's spell name. | SOURCE-EVIDENCE: `src/Bot/PlayerbotAI.cpp:3143` (`HasAura`), `:3230` (`GetAura`), `:3241` loop; callers `src/Ai/Base/Trigger/GenericTriggers.cpp:165` (`BuffTrigger::IsActive`), `:464` (`HasAuraTrigger::IsActive`), `:280` (`DebuffTrigger`); 139 subclasses of Buff/Debuff/HasAura trigger types (grep count) | One buff check costs a wstring conversion plus about 316 list lookups even when the unit has no auras. Every buff and debuff trigger repeats it every evaluation, per bot, for self and party targets. | Medium. A per-unit, per-aura-state cache keyed by a cheap "aura set version" could remove repeats, but this is an upstream patch and must stay behavior-identical. | `AiPlayerbot.PerfMonEnabled=1`, `.playerbots pmon`, then `python -m hearthcore.atlas pmon`: see whether `Trigger` rows for buff/aura names dominate total trigger time. HYPOTHESIS until then. |
| **A2** | **Every trigger is polled on every evaluation** unless it declares an interval. `Trigger::needCheck` returns true when `checkInterval < 2` (the default is 1). The trigger loop also allocates a `std::unordered_map<Trigger*, Event>` per call and iterates the trigger list three times. | SOURCE-EVIDENCE: `src/Bot/Engine/Trigger/Trigger.cpp:35-47`, `Trigger.h:21`; `src/Bot/Engine/Engine.cpp:442-502` (`ProcessTriggers`), `:444` (map) | Cost scales with (triggers per strategy set) x (evaluations per second) x (bots). Roles with many strategies run more triggers. | Medium to high for a behavior-neutral change (reuse the map, reserve). Interval changes alter behavior and need Crucible scenarios. | `pmon`: trigger call counts versus evaluations. a `trigger_eval` scope would need a new hook (none merged). |
| **A3** | **`CalculatedValue` recomputes on every `Get()`** when its interval is the default 1. Cached values use `getMSTime()` per read. | SOURCE-EVIDENCE: `src/Bot/Engine/Value/Value.h:74-76` and `:101-103` (`checkInterval < 2` recomputes) | A value read from five triggers is computed five times per evaluation unless the author set an interval. | Medium. Needs per-value audit; some values must be live. | `pmon`: `Value` rows with high count and high total. |
| **A4** | **String-keyed value lookup on every access.** `AI_VALUE2(type,name,param)` expands to `context->GetValue<type>(name, param)`, which builds `name + "::" + param` (a heap string) and looks it up in a per-bot `unordered_map<std::string,...>`, with `find` followed by `operator[]` (two lookups). | SOURCE-EVIDENCE: `src/Script/Playerbots.h:35`; `src/Bot/Engine/AiObjectContext.h:51-54`; `src/Bot/Engine/NamedObjectContext.h:129,163,204-213`; call sites: 1,507 `AI_VALUE2` and 980 `AI_VALUE` uses in `*.cpp` | A fixed per-access overhead multiplied by thousands of access sites. Also drives per-bot memory (A9). | Low to medium. Mechanical upstream refactor; high merge cost. | MICROBENCHMARK candidate only: no worldserver needed to size the string-building part, but the share needs `perf` on a live server. |
| **A5** | **Per-iteration heap churn in the action loop.** Each popped action node is created, initialised and `delete`d; `ActionBasket` and `Event` copies; `ActionNode` allocation per push. | SOURCE-EVIDENCE: `src/Bot/Engine/Engine.cpp:177-178` (`queue.Pop`, `InitializeAction`), `:222,243` (`delete actionNode`) | Allocation pressure; amplifies A2 under load. | Medium (pooling). Behavior-neutral if done carefully. | `heaptrack` on a staging worldserver (see `MEMORY.md`). |
| **A6** | **World object queries per bot.** At least 12 `Cell::VisitObjects` sites in values (collision, nearest NPCs, game objects, corpses, friendly players, possible targets, RPG targets). Bots in the same group mostly query overlapping space. | SOURCE-EVIDENCE: `src/Ai/Base/Value/PossibleTargetsValue.cpp:38,143`, `NearestNpcsValue.cpp:18-73`, `NearestGameObjects.cpp:20,37`, `CollisionValue.cpp:24`, `NearestCorpsesValue.cpp:27`, `NearestFriendlyPlayersValue.cpp:17`, `NearestNonBotPlayersValue.cpp:17`, `PossibleRpgTargetsValue.cpp:51` | Grid visits are a classic MMO server cost. A five-bot party repeats near-identical queries. | Medium. A per-group, per-tick shared observation is the Atlas "shared computation" candidate (`SHARED_COMPUTATION.md`). Must keep per-bot LOS and range semantics. | `perf record` on staging; per-value `pmon` rows for `possible targets`, `nearest npcs`, `attackers`. |
| **A7** | **Evaluation cadence.** A bot evaluates roughly every `ReactDelay` (150 ms installed) while active, regardless of activity. Safe activities (walking a road, fishing, resting) use the same cadence as combat. | SOURCE-EVIDENCE: `src/Bot/PlayerbotAI.cpp:1488` onward (`SetNextCheckDelay(...)`), config `AiPlayerbot.ReactDelay`, `docs/SERVER_STATE.md` section 1 | Cadence multiplies A1-A6 directly. This is where activity-aware scheduling acts. | **Prototype done in shadow mode** (`CompanionSchedPolicy.h`). Real effect unknown until shadow counters run on the Acer. | `AiPlayerbot.Companion.Perf.Enable=1` shadow counters; see `ADAPTIVE_SCHEDULING.md`. |
| **A8** | **Packet handlers run every AI update.** `botOutgoingPacketHandlers`, `masterIncomingPacketHandlers` and `masterOutgoingPacketHandlers` are drained on every `UpdateAIInternal`. | SOURCE-EVIDENCE: `src/Bot/PlayerbotAI.cpp:556-558` | Cheap when queues are empty. Grows with chat and group traffic. | Low priority. | `pmon` total for `PlayerbotAI::UpdateAIInternal` minus engine time. |
| **A9** | **Pathfinding on demand.** `PathGenerator path(bot)` is built in movement actions; companion routing adds `CompanionRoute` / `CompanionTrip` searches on top. | SOURCE-EVIDENCE: `src/Ai/Base/Actions/MovementActions.cpp:130`; `mod-playerbots-companions/src/Bot/CompanionRoute.cpp`, `CompanionTrip.cpp` | Navmesh queries are expensive when many bots plan at once, and spiky at start of a trip. | Medium (shared route segments; invalidation is the hard part). | `perf` / Atlas `path_move` scope around `CompanionRoute` once hooked; compare tick tails at trip starts. |

### B. Hearthcore companion subsystem (world thread unless noted)

| ID | Finding | Evidence | Why it may matter | Feasibility | First measurement |
|---|---|---|---|---|---|
| **B1** | **Synchronous SQL on the world thread, on timers.** `CompanionLife::ReloadAll` every 300,000 ms; `CompanionDuty::UpdateWorld` rebuilds the guild-bank snapshot (`guild_bank_tab` plus a `guild_bank_item` x `item_instance` join per guild) every 60 s and on invalidation; `CompanionBrain` reloads weights and bank requests on a proposal timer. Each reload first probes `information_schema` for table existence (7 probes in `CompanionBrain.cpp`, 2 in `CompanionLife.cpp`). | SOURCE-EVIDENCE: `mod-playerbots-companions/src/Bot/CompanionLife.cpp:50` (`REFRESH_INTERVAL_MS`), `:772-784` (`UpdateWorld`), `:257-263` (`TableExists`); `CompanionDuty.h:42` (`BANK_REFRESH_SECONDS = 60`), `CompanionDuty.cpp:2049-2100`; `CompanionBrain.cpp:840-842`, `:918,1022,1105,3299`; `CompanionBotMgr.cpp:820-835` (caller) | These are **tail-latency events**, not mean cost: a blocking query on the world thread is a stall in one world tick. The mean tick (10 to 15 ms, `SERVER_STATE.md`) would hide them. | **High.** `AsyncQuery` or hoisting the existence probes to startup is a bounded change. Issue #49 and #37 notes apply. | No SQL scope is merged. Compare tick max and p99 (`time.update`) against reload timestamps. Needs the Acer. |
| **B2** | **Inventory classification and bank reads are repeated** (issue #45). `ClassifyItem` runs per item per evaluation; `BankAvailable` rebuilds a policy snapshot per material lookup. | SOURCE-EVIDENCE: `CompanionBrain.cpp:539` (`ClassifyItem`), `CompanionCraft.cpp:763` (`BankAvailable`), `:1144` (`ChooseRecipe`), `:1176-1183` | Quadratic in bag size and recipe materials for duty evaluation. | Medium. Needs an immutable per-evaluation context plus freshness checks; coordinate #33 and #40 (reservations, item disposition). | #201 already reuses the per-evaluation context; re-measure with `[SlowDutyEval]` (see `CANDIDATES_V2.md`). |
| **B3** | **Roster-wide scans on events.** `MaybeBumpNearbyGuildBonds` and a second loop loop over all companion names, call `GetCharacterGuidByName`, then `FindConnectedPlayer`, per quest or level-up event. | SOURCE-EVIDENCE: `CompanionLife.cpp:505-530`, `:1004-1015`, callers `:992`, `:1043` | Fine at 38 companions. **O(roster) per event** is O(n^2) in total at hundreds of companions, which is the Persona and Civilization direction. | Medium (spatial index or map-local list). | Not a bottleneck today. Track as a scaling hazard. |
| **B4** | **Planner and telemetry overhead** (Python side). | MICROBENCHMARK: PR #171 `ops/atlas_microbench.py` (planners < 0.4 ms p50; subprocess spawn about 1 ms) | Not a bottleneck candidate. | None needed. | Already measured on cloud VM only. |

### C. Memory (details in `MEMORY.md`)

| ID | Finding | Evidence |
|---|---|---|
| **C1** | Per-bot context maps hold a heap-allocated object per touched named value, trigger and action, keyed by `std::string`. Per-bot memory therefore grows with every distinct named object ever touched. | SOURCE-EVIDENCE: `src/Bot/Engine/NamedObjectContext.h:129,163,204-213`. HYPOTHESIS for size. |
| **C2** | Native `Player` objects, sessions, inventory and spell state are core costs that a module cannot compact. | HYPOTHESIS. |

## What cannot be concluded from source

- **No share of CPU** is assigned to any row above. The ranking is by expected cost times feasibility, not by measurement.
- It is **not known** whether the installed server's bots are mostly in `minimal` mode, because `BotActiveAlone`, `BotActiveAloneForceWhenInGuild` and friends decide that per bot (`src/Bot/PlayerbotAI.cpp:4597` onward). If companions are "always active" because they are guild members, A1-A7 apply in full. If many are passive, A7 shadow savings are smaller than they look. The shadow counters and a one-time `.playerbots` activity dump on the Acer settle this.
- World tick percentiles come from the core's own log (`time.update` logger), but a healthy server logs **nothing** unless `MinRecordUpdateTimeDiff` is lowered (default 100 ms). See `EXPERIMENTS_V2.md`.

## Recommended order of work

1. Turn on upstream PerfMonitor on a **staging** server with a fixed bot count. Rank triggers, values and actions. (No code.)
2. Collect `[SlowTickBot]`, `[SlowDuty]` and `[SlowDutyEval]` lines (merged telemetry plus the Lane D split) for attribution.
3. Compare world tick max and p99 with and without the 60 s and 300 s reload timers (B1). This is the cheapest likely tail-latency win.
4. Only then pick a single optimization (A1, B1 or B2), implement it behind a switch, and run the same scenario before and after with the A/B protocol in `EXPERIMENTS_V2.md`.
