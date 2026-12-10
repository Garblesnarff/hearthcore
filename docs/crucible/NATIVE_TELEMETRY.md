# Native telemetry — what the worldserver records

**BLUF:** Telemetry is **off by default**. A GM turns on one bounded recording per scenario attempt. The worldserver writes transition events and a few counters to two MySQL tables. Crucible reads them, checks that nothing was lost, and derives gameplay metrics. No LLM runs in this path. Nothing here changes a game rule or an outcome.

Status of this document: **source-inspected and compiled for syntax only.** No worldserver with these hooks has been run. Every claim about runtime behaviour below is a design statement, not a measurement.

## Turn-on and limits

| Setting (`worldserver.conf` / `playerbots.conf`) | Default | Hard ceiling |
|---|---|---|
| `AiPlayerbot.Companion.Telemetry.Enable` | `0` | — |
| `...Telemetry.RingCapacity` (events held in memory) | 2048 | 16384 |
| `...Telemetry.MaxRows` (rows per attempt) | 50000 | 200000 |
| `...Telemetry.FlushBatch` (rows per INSERT) | 200 | 500 (min 10) |
| `...Telemetry.FlushSeconds` | 10 | min 2 |
| `...Telemetry.PollSeconds` (state poll) | 2 | min 1 |
| `...Telemetry.DedupMs` (identical event window) | 1500 | — |
| `...Telemetry.PerTypePerMinute` (per guid and type) | 30 | — |

With `Enable=0` the only cost is one atomic read per hook. Without `.companion telemetry begin` nothing is recorded even when enabled. Milestone events (boss kills, wipes, deaths, run start and end, marks, quest, craft, delivery and equip events) skip the dedup and rate limits. When the ring or row cap is full the **newest** event is dropped and counted; a small reserve keeps `run_end` from being lost. Rows are written in batches with the async character DB connection, never one per game tick.

## GM commands (security level GM; also from the console)

```
.companion telemetry begin <scenario_id> <attempt>   # scenario_id: [a-z0-9_.-]{3,64}
.companion telemetry mark <label>                    # label: [a-z0-9_]{1,40}, during a run
.companion telemetry flush
.companion telemetry status
.companion telemetry end                             # writes integrity counters, final flush
```

## Tables (migration `004_crucible_telemetry.sql`, also in `companion_schema.sql`)

`companion_telemetry_events(scenario_id, attempt_id, seq, ts_ms, event_type, guid, group_id, instance_id, map_id, val_a, val_b, detail)` and `companion_telemetry_counters(scenario_id, attempt_id, guid, counter_key, value)`. `CREATE TABLE IF NOT EXISTS`; no change to any existing table. Purge a finished attempt with two `DELETE ... WHERE scenario_id=... AND attempt_id=...` statements (see the migration header).

Counters are written with `INSERT ... AS new_row ON DUPLICATE KEY UPDATE tbl.value = tbl.value + new_row.value` (MySQL 8.0.19 or later; the project pins 8.4). A real MySQL 8.4 test caught an ambiguous-column error in the first draft of this statement; the fix is covered by `tests/test_crucible_telemetry_mysql.py`.

Text is sanitised before it reaches SQL: quotes, backslash, braces, backtick, `;` and `%` are removed and length is capped (detail 96, counter key 48). Numbers are formatted by the code. The reader (`fetch_telemetry`) validates the scenario id and builds only two fixed `SELECT`s.

## Events

`a` and `b` are the two numeric payload fields (`val_a`, `val_b`). `Emitter` says where the worldserver produces the event; `poll` means a 2 s sample over companions only (`sCompanionBotMgr.IsCompanion`).

| Event | Emitter | `a` | `b` | `detail` |
|---|---|---|---|---|
| `run_start` | `telemetry begin` | schema version (1) | capability mask | `schema1\|rev=<AiPlayerbot.Companion.Telemetry.BuildRevision or unset>\|core=<core git hash, 12>\|realm=<RealmID>\|boot=<process start, epoch s>` (build identity; module revision cut to 24 chars) |
| `run_end` | `telemetry end` | rows emitted | rows dropped (= `_dropped_total`) | the same build identity string as `run_start` (a different `boot=` means a restart inside the attempt; producers before this change wrote `end`) |
| `bot_login` / `bot_logout` | poll | login: `1` if after run start, `0` if already online | — | `poll` |
| `bot_death` | `CompanionLead::NoteDeath` (any companion death) | — | — | — |
| `activity_selected` | `CompanionDuty` adopt | — | — | duty name |
| `activity_completed` / `_failed` / `_interrupted` | `CompanionDuty::CompleteDuty` | — | — | duty name |
| `combat_engaged` / `combat_ended` | poll | engaged: group size; ended: `1` alive, `0` dead | — | — |
| `tank_pull` | tank pull action or chain pull action, once per target | target creature entry | normal: last pull-gate readiness `1` ready, `0` not ready, `-1` unknown; chain: `-1` (the normal gate gave no verdict; producers before this change wrote `1`) | `normal` or `chain` (x, y, z = the tank) |
| `healer_ready` / `healer_not_ready` | pull gate, edge only | `1`/`0` | — | `pull_gate` |
| `party_formed` / `party_disbanded` | poll; `party_formed` also when the same group's membership changes | group size | formed: `0` new group, `1` same group with a new composition | formed: party signature = first 16 hex of SHA-256 over the sorted member low guids joined by `,` (RESEARCH_PLAN section 16 item 8) |
| `dungeon_entered` | poll | map id | instance id | — |
| `dungeon_exited` | poll | map id | instance id | — |
| `boss_engaged` | `OnPlayerEnterCombat` (a member enters combat with a boss creature; 30 s dedup per boss) | boss creature entry | — | — |
| `boss_killed` | `CompanionLead::NoteBossKill` | boss creature entry | — | — (x, y, z = the boss) |
| `party_wipe` | master's #199 `EvaluateInstanceDeathForWipe` via `CompanionLife::OnPlayerDeath` | group size | — | `evidence_wipe` (x, y, z = the last member to die) |
| `stuck_detected` | combat watchdog or idle unstick | — | — | `combat` or `idle` |
| `nav_failure` | tank cannot reach a pull target (directed) | target entry | kind: `1` pull_unreachable, `2` other | `tx,ty,tz` of the target (x, y, z = the bot, the "from" end) |
| `door_near` | lead door scan in a dungeon, out of combat: a closed door in 15 yd that the opener rejects (locked); never opens it; once per (bot, door) per attempt | door GO entry | lock id | `near` (an observation, NOT proof that the door blocked the route; x, y, z = the bot) |
| `leg_path` | lead waypoint log, from the path it already built (no extra pathfinding); once per (bot, waypoint) | `PathType` bit mask | path length in decimetres | `wx,wy,wz` of the waypoint (x, y, z = the bot) |
| `quest_turned_in` / `craft_completed` / `order_delivered` | `CompanionLife::RecordEventInternal` | zone id | — | — |
| `item_equipped` | poll: equipment hash changed | hash (31 bit) | — | `equip_hash_changed` |
| `scenario_mark` | `telemetry mark` | — | — | label |
| `craft_failed`, `lfg_admitted` | **no emitter yet** (`lfg_admitted` is a master log line; see `logchannel.py`) | | | |

`group_id`, `instance_id` and `map_id` are filled from the player when the event has one. The nullable `x`, `y`, `z` columns are filled only where the table says so, otherwise NULL. A position is all three values or none: if one is not finite, all three are NULL.

The 3 s `live_positions.json` snapshot (not telemetry, always on) now also carries `"pz"` (position z; `"z"` stays the zone id) and `"i"` (instance id, 0 outside an instance) for companions. A wipe row without both a group id and an instance id is flagged as ambiguous (issue #44).

**Derived, never emitted:** `pull_without_healer` = a `tank_pull` with `b == 0`. It shows that the **pull gate said "not ready" and the tank pulled anyway**. It does not show that the gate was right. If the gate itself is wrong (issue #35: it checks the owner's mana, not the healer's), `b` is `1` and this event stays silent. For that reason the #35 scenario also asserts "no `tank_pull` inside the window where the GM drained the healer".

## Counters

`counter_key` is per guid. Guid `0` holds integrity counters (`_emitted`, `_deduped`, `_rate_limited`, `_dropped_ring`, `_dropped_rowcap`, `_dropped_total`, `_counter_overflow`, `_accum_dropped`, `_handed_to_db`, `_seq_max`, `_humans_online_max`), written at `run_end` **even when 0**; they are never gameplay evidence. `_handed_to_db` counts rows given to the async DB queue, which does not acknowledge them: the exporter compares it with the stored rows (older producers wrote it as `_flushed_rows`, still read). `_seq_max` is the highest `seq` handed out: a lower stored maximum means rows are missing at the end. `_humans_online_max` is the most real players (no PlayerbotAI) seen in one 2 s poll; `0` records the attempt as unattended.

| Key | Meaning | Emitted now |
|---|---|---|
| `nav_yards` | yards walked between 2 s polls (a jump over 100 yd is not walking) | yes |
| `loot_items` | items a companion received from loot or a won roll during the attempt (PlayerScript loot hooks) | yes |
| `act:<duty>:sel` / `:done` / `:fail` / `:int` | activity outcomes per duty | yes |
| `spell:<id>:attempt` / `:ok` / `:fail` | ability use | **hook missing** |
| `damage_done`, `pet_damage_done`, `damage_taken`, `damage_taken_creature`, `heal_done` | totals per member (UnitScript `OnDamage`/`OnHeal`; `heal_done` is effective healing) | yes (bit 35) |
| `spell_casts` | cast starts (PlayerScript `OnPlayerSpellCast`) | yes (bit 39) |
| `hp_samples`, `hp_low_samples`, `mana_samples`, `mana_low_samples`, `mana_pct_sum` | in-combat resource samples each poll | yes (bit 40) |
| `_accum_dropped` (guid 0) | accumulator slots lost to a full 128-slot table; non-zero means damage totals are incomplete | integrity |
| `copper_spent` | totals | **hook missing** |
| `decision_us` | time spent deciding | **hook missing** (owned by the Atlas perf lane) |
| threat counters, lease outcome counters | | **hook missing** |

## Capability mask

`run_start.val_b` is a bitmask of what this build can emit: bits 0–29 are event types in the order of the table in `hearthcore/crucible/telemetry.py` (a test compares it with the C++ enum), bits 32+ are counter capabilities (`counter:activity`, `counter:nav_yards`, `counter:abilities`, `counter:damage_healing`, `counter:decision_cost`, `counter:threat`, `counter:lease_outcomes`, `counter:spell_casts`, `counter:resource_samples`). A scenario that requires something outside the mask is classified `unsupported_environment`, not failed and not passed.

## Integrity checks (Python, no trust in the producer)

`validate_stream` blocks a verdict (`missing_telemetry`) when: no `run_start` or no `run_end`; unknown schema; unknown event type; duplicate or missing `seq`; rows from another scenario or attempt; any `_dropped_*` counter above zero; `_accum_dropped` above zero (damage, healing and spell totals incomplete); counter key cap reached; `_emitted` missing or different from the number of rows; `_flushed_rows` different from `_emitted`; rows before `run_start` or after `run_end` (the attempt boundary is ambiguous). It warns on a wipe with no group or instance id, and when `_rate_limited` or `_deduped` is above zero (counts of non-milestone events such as pulls, deaths, stuck and navigation events are then lower bounds).

`load_telemetry_lenient` reads an export without raising: unparseable lines and a cut-off last line are reported (`bad_lines`, `torn_tail`) so a truncated file is "incomplete", never a crash and never a smaller-but-complete run.

## Lifecycle notes (adversarial audit)

- `begin` writes `run_start` under the lock BEFORE the gate (`gActive`) opens, so it is always row 1. Before this fix a hook on a map thread could add a row ahead of it.
- `end` pushes `run_end`, then closes the gate, then drains the combat accumulator once more, then writes the integrity counters and flushes. Before this fix the gate closed after the flush, so late rows could land after `run_end` and damage/healing deltas added between the final poll and the flush were lost silently. A hook that passed the gate check just before it closed can still push once after the final flush; that row is never written, `_emitted` stays consistent with the database, and the exporter flags any row it does find after `run_end`.
- The flush is asynchronous (`CharacterDatabase.Execute`). An export made right after `end` can be short; `_emitted` then differs from the exported row count and the run is reported incomplete. Export again after the flush (`ops/crucible/run-deadmines.sh --collect` does this).
- Disabled path: `UNITHOOK_ON_HEAL`, `PLAYERHOOK_ON_SPELL_CAST` and `PLAYERHOOK_ON_PLAYER_ENTER_COMBAT` are registered whether or not telemetry is on. Each call is a script dispatch plus one relaxed atomic load; `IsCompanion` (string lowercase + set lookup) runs only after the gate. A microbenchmark of that pattern measured about 2 ns per hook call on the audit sandbox (`g++ -O2`, not the worldserver). The real dispatch cost on the worldserver is NOT measured.
- `IsCompanion` reads `_names`, which `CompanionBotMgr::LoadConfig` fills once before `_configLoaded` is set; no later writer exists in this tree, so the read from map threads is not a data race today.

## Gameplay metrics derived from telemetry

`None` means "no basis", never zero. `activity_success_rate` (completed / (completed + failed)), `completion_time_sec`, `deaths`, `party_wipes`, `avoidable_failures` (blind pulls + failed activities + nav failures), `stuck_events`, `nav_failures`, `nav_distance_yd`, `pulls`, `pulls_without_healer`, `bosses_killed`, `quests_completed`, `items_crafted`, `orders_delivered`, `items_equipped`; `damage_done`, `pet_damage_done`, `damage_taken`, `damage_taken_creature`, `healing_done`, `spell_casts`, `boss_engagements`, `low_health_sample_share`, `low_mana_sample_share`, `mean_mana_pct`; and, once their hooks exist, `ability_success_rate`, `resources_spent`, `decision_cost_us`. Cost metrics (`tick_*`, memory, CPU) come only from `hearthcore.benchmark`.

## Cost guard

`compare` and `compare-captures` add a `guard` block. `block` = a cost metric got better while a gameplay metric got worse, an underpowered gameplay metric already points past its predeclared margin, or the success rate fell. `inconclusive` = a cost metric got better but gameplay quality is not SHOWN non-inferior. "No detectable difference" is never read as "not worse": it is also what a small, noisy experiment shows for a candidate that is much worse. A gameplay metric is `non_inferior` only when the one-sided (1 - alpha) confidence bound of its degradation stays inside a margin declared BEFORE the runs (`compare_runs(..., margins={metric: {"abs": x} | {"rel": x}})`, equivalence-style one-sided test, needs 6 runs per side, `compare.noninferiority`). Without a margin the metric stays unproven. A cheaper bot that plays worse is not an optimisation. `compare-captures` exits `3` for inconclusive and `4` for block.
