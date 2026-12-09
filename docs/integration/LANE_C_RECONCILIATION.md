# Lane C (Crucible) reconciliation with master

**BLUF:** Master has no Crucible code. Both PRs add it. #182 contains all of #175. This branch merges both onto master `5848056`, re-sources the wipe event from #199, and adds **default-off** hooks only where master has no evidence. **Evidence level reached: source review, logic tests, and syntax checks against a gap-filled tree. No native build, no isolated run, no live run.** None of this is verified gameplay improvement.

| Item | State |
|---|---|
| Base | `origin/master` `5848056` (PRs #184–#206 merged) |
| PR #175 `claude/lucid-planck-kf860k-crucible` | open, draft. **Superseded by this branch. Do not close.** |
| PR #182 `claude/lucid-planck-kf860k-crucible-native` | open, draft. **Superseded by this branch. Do not close.** |
| Pins | core `7f12e89ee5f4`, module `7bae1b5c58c7` are inferred, not owner-confirmed |

## 1. File-group classification

| File group | #175 | #182 | Class | Action here |
|---|---|---|---|---|
| `hearthcore/crucible/{spec,runner,executors,checks,compare,evidence,ingest,__main__}.py` | first version | extended | **Unique and valuable** (nothing on master). The #175 copies are **Obsolete** | #182 versions kept |
| `hearthcore/crucible/telemetry.py` | — | new | **Unique and valuable** | extended: damage, heal, cast, resource metrics |
| `experiments/scenarios/*.json` (8), `experiments/profiles/*.json` | yes | yes | **Unique and valuable** (synthetic only) | kept |
| `experiments/native/{scenarios,suites.json}` (20 scenarios) | — | new | **Unique and valuable** | kept |
| `experiments/event_maps/companion_events.json` | yes | yes | **Partially superseded**: master's `companion_events` has `boss_kill`, `death`, `quest_done`, `craft_done`, `work_order`; the map only renames them | kept |
| `docs/crucible/*.md` | yes | yes | **Unique and valuable** | updated for new hooks, wipe source, bits 35/39/40 |
| `ops/crucible/*.sh` | 3 scripts | 5 scripts | **Unique and valuable** | kept; adds `run-deadmines.sh`, `sample-live-positions.sh` |
| `ops/sql/migrations/004_crucible_telemetry.sql`, `companion_schema.sql` | — | new | **Unique and valuable**. No number clash: master's other migration is `2026_11_27_issue20_native_lfg_columns.sql` | kept |
| `ops/test-mysql.sh` (+1 test file) | — | yes | **Unique and valuable** | kept |
| `CompanionTelemetryLogic.h`, `CompanionTelemetry.{h,cpp}` | — | new | **Unique and valuable** | kept; accumulator and 4 new emitters added |
| `CompanionLeadStrategy.cpp` | — | 6 calls | **Partially superseded**. The `OnPartyWipe` call sat in `NoteDeath`. Master's #199 wipe evaluator in `CompanionLife` is the authority | wipe call **removed** from `NoteDeath`; other 5 calls kept |
| `CompanionLife.cpp` | — | mirror call | **Conflicting** (master #190 log line) | resolved: master line + telemetry call; `OnPartyWipe` now fires from `OnPlayerDeath` when #199 counts a wipe |
| `CompanionBotMgr.cpp` | — | 4 lines | **Conflicting** (includes) | resolved: includes combined |
| `CompanionDuty.cpp`, `PlayerbotCommandScript.cpp` | — | small | **Unique and valuable** | kept |
| `tests/test_crucible_*.py` | framework | 4 files | **Unique and valuable** | kept; accumulator and Deadmines tests added |
| #182 `lease_outcomes` capability bit and `lfg_admitted` native emitter | — | planned | **Obsolete**: master already logs both | not built; Python log parser instead |
| Optional Lantern/Oracle/Persona work | — | — | **Deferred** | out of scope |

## 2. Telemetry that exists on master

Master channels: `Playerbots.log` lines, `Server.log` "Update time diff", `live_positions.json` (every 3 s: guid, map, zone, x, y, hp, dead, combat, group, lfg), SQL `companion_events` / `companion_relationships`, `hearthcore/stall_report.py` slow-tick parser.

## 3. Each #182 event: Already available / Missing / Obsolete

| #182 event or counter | Class | Master source, or what this branch does |
|---|---|---|
| `run_start`, `run_end`, `scenario_mark` | Missing | Crucible run envelope; kept |
| `bot_login`, `bot_logout` | Missing | poll-derived; kept |
| `bot_death` | Already available | `companion_events` `death`. Telemetry copy kept for one ordered stream |
| `activity_*` (4 types) | Missing | master logs `duty decision` / `duty ended` as text only; structured outcome kept |
| `combat_engaged`, `combat_ended` | Missing | kept |
| `tank_pull`, `healer_ready`, `healer_not_ready` | Missing | master logs only chain pulls and tether waits; kept |
| `lfg_admitted` | **Obsolete** as native event | log `accepted native LFG proposal`; `logchannel.py` |
| `party_formed`, `party_disbanded` | Missing | master logs group clear and opportunity finalize only; kept |
| `dungeon_entered`, `dungeon_exited` | Missing | partly derivable from `live_positions` map id; kept |
| `boss_killed` | Already available | `companion_events` `boss_kill`; final boss also logged. Kept for timeline |
| `boss_engaged` | **Missing → added here** | `OnPlayerEnterCombat` hook |
| `party_wipe` | Already available | #199 evaluator and log `wipe in instance`. Telemetry now sourced from it |
| `stuck_detected` | Already available (partly) | log `combat stuck unstuck`; kept for typed events |
| `nav_failure` | Missing | kept |
| `quest_turned_in`, `craft_completed`, `order_delivered` | Already available | `companion_events` `quest_done`, `craft_done`, `work_order` |
| `item_equipped` | Missing | hash-poll proxy |
| `craft_failed` | Missing | not implemented |
| `damage_done`, `heal_done`, `pet_damage_done`, `damage_taken`, `spell_casts`, hp/mana samples | **Missing → added here** | UnitScript / PlayerScript hooks; default off |
| lease outcomes | Already available | log `lease end ... outcome=`, `refused`, `stall`, `interrupt` |
| `nav_yards` | Missing | kept (2 s poll; `live_positions` is 3 s) |
| ability attempt / ok / fail with reason | **Missing, still missing** | needs an upstream engine hook |
| threat table samples | **Missing, still missing** | needs a map-thread hook; tank damage share is a proxy |
| decision cost | Missing | Atlas lane owns it |

## 4. What this branch adds

- **Native, default off** (`AiPlayerbot.Companion.Telemetry.Enable=0`; active only after `.companion telemetry begin`):
  - `CombatAccumulator`: a lock-free 128-slot table. The damage path only does atomic adds. The world thread drains it each poll.
  - `OnDamage`, `OnHeal`, `OnSpellCast`, `OnBossEngaged` forward from **existing mirrored script classes**. No upstream engine file is edited.
  - In-combat hp and mana sample counters. Capability bits 35, 39, 40. `_accum_dropped` integrity counter.
- **Python:** `logchannel.py` (existing-channel parser), the Deadmines experiment (`docs/crucible/DEADMINES_EXPERIMENT.md`).

## 5. Evidence levels

| Level | Reached? | Proof |
|---|---|---|
| Source review | yes | this document |
| Unit / logic test | yes | `tests/test_crucible_*.py`; g++ `-Wall -Wextra -Werror` logic tests incl. 4-thread accumulator test |
| Syntax check against gap-filled tree | yes | `compile-tu.py`; **not** the installed server |
| Native compile / link | **no** | owner build lane |
| Isolated gameplay run | **no** | no capture |
| Live gameplay | **no** | forbidden in this lane |

## 6. Risks

- Hooks sit on hot paths (`OnDamage` fires per hit). The cost is **unmeasured**. Measure with the Deadmines `--compare` on staging before any default-on.
- `OnPlayerSpellCast` counts cast starts, not results.
- Gap-fill stand-ins may differ from the real core; a native build can still fail.
