# Project Crucible — reproducible gameplay experiments

**BLUF:** Crucible turns a gameplay question into a versioned scenario, runs it through an executor, and writes a hash-verified evidence bundle with one of six outcome classes. The cloud can run only the **synthetic** executor. Synthetic output tests the framework. It never proves gameplay or performance.

Crucible extends `hearthcore/benchmark.py` (Issue #47). Performance numbers come from `build_benchmark_artifact`, so the thresholds, tick percentiles and fail-closed telemetry rules are the existing ones. Crucible adds no second metrics framework.

## Evidence levels (use these words exactly)

| Level | Meaning | Crucible support |
|---|---|---|
| Source inspection | Code was read | n/a |
| Synthetic execution | Fabricated events and telemetry from a fixture model | `SyntheticExecutor` (banner: `SYNTHETIC — no gameplay inference`) |
| Native compilation | Upstream core builds | See `NATIVE_STAGING_FEASIBILITY.md` |
| Isolated gameplay | Real worldserver on a disposable realm | `ingest` of an owner capture (`native_capture`) |
| Live verification | Production realm | Out of scope. Never automated. |

## Commands

```bash
python3 -m hearthcore.crucible validate experiments/scenarios
python3 -m hearthcore.crucible run experiments/scenarios/dungeon-5bot-deadmines.json --out /tmp/crucible
python3 -m hearthcore.crucible suite experiments/scenarios --out /tmp/crucible
python3 -m hearthcore.crucible compare experiments/scenarios/perf-population-sweep.json \
    --candidate-profile experiments/profiles/candidate-faster.json --n 5
python3 -m hearthcore.crucible bundle-validate /tmp/crucible/<scenario>/<run_id>
bash ops/crucible/run-synthetic-suite.sh        # all of the above, verified
```

Exit code: `0` success, `2` a run was not `success`, `1` usage or validation error.

## Scenario specification (`spec_version` 1)

Required top-level keys: `scenario_id`, `title`, `category`, `requires` (`server_revision` for hearthcore, core and mod_playerbots as `any` or a sha; `game_data`; `config`; `environments`), `initial_state.characters` (synthetic names only), `participants`, `preconditions`, `seed`, `max_duration_sec`, `expected_outcomes`, `invariants`, `metrics`, `safety`, `artifacts.dir_template`, `classification.on_timeout`. Optional: `sweep` (`bot_count` values), `synthetic` (the fixture model), `description`.

`safety` must say `production_access=false`, `live_characters=false`, `paid_api=false`, `network="none"` and a `max_bots` cap. The validator rejects anything else. Artifact paths must be relative and cannot escape the output directory.

Invariant types: `event_absent`, `event_max_count`, `event_order`, `field_sum_max` (for example reservations never exceed stock), `field_unique`. Metrics use names from `benchmark.py` (`tick_p99_ms`, `mem_avail_mib_min`, ...) with `max`, `min` or `report_only`.

## Outcome classes

| Class | Decided when |
|---|---|
| `success` | Telemetry complete, every expected outcome met, every invariant held, every metric in bounds |
| `legitimate_gameplay_failure` | The run completed with valid telemetry but an expected outcome, invariant or metric bound failed. `reasons` names which. An invariant violation is a **bug finding**, not noise. |
| `infrastructure_failure` | The harness or its services failed (container, DB, process) |
| `missing_telemetry` | A required metric is absent or stale. Never reported as success. |
| `unsupported_environment` | The executor is not allowed by the scenario, or the environment lacks a prerequisite |
| `aborted` | Stopped early, or the time limit hit and the scenario says `on_timeout: aborted` |

When several sweep points disagree, the worst class wins (`infrastructure_failure` > `unsupported_environment` > `aborted` > `missing_telemetry` > `legitimate_gameplay_failure` > `success`).

## Fixtures (`experiments/scenarios/`)

1. `dungeon-5bot-deadmines` — full five-bot run (issue #17).
2. `tank-pull-healer-ready` — pull gated on healer readiness (#35, #39).
3. `dungeon-wipe-bounded-recovery` — wipe then bounded recovery.
4. `hunter-ranged-melee` — hunter range/melee transition and pet.
5. `commissioned-item-delivery` — order, craft, delivery, equip (#34, #27).
6. `guild-concurrent-reservations` — no over-commit (#33).
7. `companion-questing-stuck-recovery` — stuck then recovery (#43).
8. `perf-population-sweep` — 50/100/200/400 bots, thresholds from `PHASE_II_STAGING_THRESHOLDS.md` (#49).

The numbers in each `synthetic` block (tick cost per bot, memory per bot) are **fixture constants, not measurements**. Do not quote them.

## Evidence bundle

`<out>/<scenario_id>/<run_id>/` holds `manifest.json` (hashes, build, class, banner), `scenario.json`, `events.jsonl`, `metrics.json` (full benchmark artifact per point), `tests.json` (expected outcomes and invariants), `environment.json`. `bundle-validate` checks hashes, unlisted files, the scenario digest and the SYNTHETIC banner. The writer refuses secret-like text. Same scenario, seed and profile give a byte-identical manifest.

## Baseline versus candidate

`compare` runs both builds over seeds `seed+0..n-1` of the **same scenario digest** and tests each metric per sweep point with a permutation test (exact for small n, seeded otherwise). A change is reported only when `p < 0.05` **and** the relative change is at least 5%. Fewer than 3 runs per side gives `insufficient_data`. A drop in the success rate sets `correctness_regression`. Synthetic input always prints the SYNTHETIC banner and a notice that the result is not a gameplay finding. The "candidate" profiles in `experiments/profiles/` only scale fixture numbers; they model no real build.

## Native path (telemetry, 20 scenarios, capture executor)

See `NATIVE_TELEMETRY.md` (events, counters, integrity checks), `NATIVE_HOOKS.md` (every change to existing C++ and the hooks still missing) and `NATIVE_EXPERIMENT_GUIDE.md` (staging steps, suite readiness table, baseline versus candidate with the cost guard). Scenarios live in `experiments/native/`.

## Executors

- `synthetic` — deterministic from the seed; fault injection via profile (`infra_error`, `drop_telemetry`, `abort_at_sec`, `unsupported`).
- `native` — without `--capture-dir` it returns `unsupported_environment` with the missing prerequisites and never invents a result. With `--capture-dir` it classifies an exported staging capture (`telemetry.jsonl`, optional `benchmark.json`, `capture.json`).
- `ingest` — classifies an owner capture (benchmark artifact + `events.jsonl`) with the same checks. See `FIRST_DUNGEON_EXPERIMENT.md`.
- `deadmines-analyze`, `deadmines-compare` — the autonomous Deadmines experiment (ten stages, evidence source per metric). See `DEADMINES_EXPERIMENT.md`.

## Limits

- No native scenario driver exists. Real runs need a human or script to drive the staging realm and export events.
- Native event vocabulary is incomplete: `companion_events` records `boss_kill` but not `healer_ready`, `tank_pull`, `party_wipe` or `dungeon_entered`. Adding them is a follow-up (native C++ change, needs review).
- Statistics assume independent runs. Repeats on one host share noise.

- Real run without a database: `DUMP_ROUTE.md` (Lane A dumps with read-only SELECTs; `analyze-dump` reads the files).
