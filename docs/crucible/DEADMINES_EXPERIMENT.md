# Autonomous Deadmines experiment

**BLUF:** Run five companions through The Deadmines (map 36, normal) with no human input. Capture four channels. Score ten stages. Compare two builds with a guard that blocks "cheaper but worse". **No real capture exists yet.** The only data in this repository is a SYNTHETIC fixture that proves the code path. It is not gameplay evidence.

## Files

| File | Job |
|---|---|
| `experiments/deadmines/stages.json` | The ten stages, every metric, its evidence SOURCE and structural checks |
| `hearthcore/crucible/logchannel.py` | Parses channels that already exist on master (Playerbots.log, Server.log, live_positions) |
| `hearthcore/crucible/deadmines.py` | Ingest one capture folder, score stages, compare builds |
| `hearthcore/crucible/deadmines_fixture.py` | SYNTHETIC capture writer (five variants) |
| `ops/crucible/run-deadmines.sh` | `--procedure`, `--collect`, `--analyze`, `--compare`, `--synthetic` |
| `ops/crucible/sample-live-positions.sh` | One `live_positions.json` snapshot per 3 s into a JSONL file |
| `tests/test_crucible_deadmines.py` | 14 tests (logic only) |

## Preconditions (no live provisioning)

1. Staging realm. `HEARTHCORE_CRUCIBLE_ISOLATED=1`. Never the live Acer realm.
2. Worldserver built from a tree with the Crucible hooks. `AiPlayerbot.Companion.Telemetry.Enable=1`, `Coop.Enabled=1`, `Coop.EnabledDungeonMaps` includes `36`.
3. Five companions exist already: 1 tank, 1 healer, 3 damage, level 17–24 (`hearthcore/dungeons.py` `deadmines_n`). The script creates nothing.
4. All five start alive outside the dungeon with no deserter or LFG cooldown aura.

Run `ops/crucible/run-deadmines.sh --procedure` for the eight manual steps.

## Capture folder

`telemetry.jsonl` and `capture.json` (from `--collect`), `Playerbots.log`, `Server.log`, `live_positions.jsonl`. `capture.json` may hold `roles` (`{"<guid>": "tank|healer|damage"}`) and `start_wall` / `end_wall` to cut the logs to the run. A missing file gives `None` for its metrics and a `no_evidence` verdict. It never gives zero.

## Ten stages and evidence source

`existing` = a channel on master today. `new` = a default-off hook in this PR (or #182). `missing` = no evidence on this build.

| # | Stage | Metrics (source) | Gate (structural only) |
|---|---|---|---|
| 1 | Formation and entry | `lfg_accepts` (existing log), `party_formed_events`, `members_entered`, `time_to_entry_sec` (new) | 5 members entered |
| 2 | Pull readiness | `pulls`, `pulls_without_healer`, `healer_not_ready_events` (new); `healer_tether_waits` (existing log) | no blind pull |
| 3 | Tank threat, target choice | `tank_damage_taken_share` (new, **PROXY**); `killorder_decisions`, `chain_pulls` (existing log); `threat_table_samples` (**missing**) | none |
| 4 | DPS effectiveness | `damage_done`, `damage_per_member_sec`, `pet_damage_done`, `spell_casts` (new, casts count STARTS); `ability_success_rate` (**missing**) | damage > 0 |
| 5 | Healer triage and mana | `healing_done` (effective only), `low_health_sample_share`, `low_mana_sample_share`, `healer_mean_mana_pct` (new); `overheal_share` (**missing**) | healing > 0 |
| 6 | Party cohesion | `spread_p95_yd`, `straggler_sample_share` (existing live_positions); `stuck_events`, `nav_failures` (new); `combat_stuck_lines`, `lease_stalls` (existing log) | none |
| 7 | Deaths and recovery | `deaths`, `party_wipes` (new, #199 wipe rule); `wipe_log_lines` (existing log); `max_dead_sec` (existing live_positions) | none |
| 8 | Boss encounters | `boss_engagements`, `bosses_killed`, `distinct_route_bosses_killed` (new); `final_boss_kill_logged` (existing log) | none |
| 9 | Full completion | `completion_state`, `completion_time_sec`; final boss = entry 639 | VanCleef killed |
| 10 | Worldserver cost | `tick_diff_p50/p95/p99/max_ms` (existing Server.log), `slow_tick_count`, `slow_tick_p95_ms` (existing Playerbots.log); `decision_cost_us` (**missing**, Atlas lane) | none |

Boss entries come from master's route (`CompanionCoopLifecycleLogic.h` `kDeadmines`): 644 Rhahk'Zor, 643 Sneed, 1763 Gilnid, 646 Mr. Smite, 647 Captain Greenskin, 639 Edwin VanCleef. Cookie and the Foe Reaper 5000 are not on that route. Their entries are **unverified** and unused.

**Numeric thresholds stay `null`.** No Deadmines baseline exists. Run the baseline build at least 4 times and set thresholds from that data. Until then only the structural gates above decide a stage verdict. A stage with no gate reads `observed`.

## Outcome classes

| `completion_state` | Crucible class | Meaning |
|---|---|---|
| `completed` | `success` | VanCleef killed (telemetry or the master log line) |
| `partial` | `legitimate_gameplay_failure` | some bosses killed, no final kill |
| `wiped` | `legitimate_gameplay_failure` | `party_wipe` or the wipe log line |
| `stalled` | `legitimate_gameplay_failure` | telemetry present, no kill, no wipe |
| `no_evidence` | `missing_telemetry` | no telemetry and no log |

## Baseline versus candidate

```bash
bash ops/crucible/run-deadmines.sh --compare runs/base1 runs/base2 runs/base3 runs/base4 -- runs/cand1 runs/cand2 runs/cand3 runs/cand4
```

Exit `0` ok or warn, `3` inconclusive, `4` block. The guard is `hearthcore.crucible.compare.tradeoff_guard` from #182. A cost metric that improves while a gameplay metric gets worse blocks. A cost gain with no measurable gameplay metric is inconclusive. **Fewer than 4 runs per side is always inconclusive**: an exact permutation test cannot reach p < 0.05 with 3 runs per side (smallest p = 0.1). Cost metrics never prove quality.

## Prove the pipeline (SYNTHETIC)

```bash
bash ops/crucible/run-deadmines.sh --synthetic /tmp/dm-demo completed 0
```

Variants: `completed`, `wiped`, `partial`, `cheap` (cheaper ticks, same play), `cheap_worse` (cheaper ticks, worse play; the guard must block it). Every output says SYNTHETIC.

## Limits

- No real capture. Every number from this experiment today is a fixture.
- `damage_taken` on the tank is a proxy for threat, not a threat table.
- `spell_casts` counts cast starts. It cannot show failure.
- `healing_done` is effective healing. Overheal is not visible.
- Logs are windowed only if `capture.json` has `start_wall` / `end_wall`; otherwise the whole file counts.
- The native hooks are syntax-checked against a gap-filled tree. No native build, link or run happened.
