# Native experiment guide — Acer or Mac staging

**BLUF:** Run each scenario on a **disposable staging realm**, record it with `.companion telemetry`, export it, and let Crucible classify it. Six of the 14 suites and two of the six regression scenarios cannot run yet because their hooks do not exist. Nothing in this guide touches the live realm. Nothing in the cloud has run a native scenario.

## What is proven and what is not

| Claim | State |
|---|---|
| Telemetry logic (dedup, rate caps, ring, row cap, wipe definition, SQL builders) | Tested: C++ harness, `-Wall -Wextra -Werror`, run in `tests/test_crucible_telemetry_native.py` |
| The INSERT and upsert SQL | Tested against MySQL 8.4 (`bash ops/test-mysql.sh`) |
| Python ingest, classification, windows, guard | Tested with hand-built capture fixtures. These are **not** gameplay |
| The hooks compile in the worldserver | Syntax only (`NATIVE_HOOKS.md`). Not linked, not run |
| The scenarios discriminate good from bad play | Tested only on fixtures that model the defect (for example a blind pull). **Never run on a real worldserver** |
| Bots play better, or cost less | **Unmeasured.** No native run exists |

## 0. Rules (the safety block of every scenario enforces most of them)

- Staging only. Never the production Acer, never the live realm, never Kaleb's four companions or any live character.
- Staging characters have the `Stage-` prefix and are created by you on the staging realm. Crucible never creates or grants anything.
- Client data comes from your own 3.3.5a client. It is never copied into git.
- No paid API. Local LLM inference is not part of any scenario and must stay out of the real-time path.

## 1. One-time setup on the staging machine

1. Build the worldserver at revisions you will record. The pinned set used by the native build lane is core `7f12e89ee5f4` and mod-playerbots `7bae1b5c58c7`. The repository mirror `mod-playerbots-companions/` is a partial overlay: the build lane reconstructs the missing files as compile-only stubs. **Until the real companion branch is available, a binary from the stubbed tree is not the server you run.** Record the exact SHAs you built.
2. Create a separate staging database (name must not be `acore_characters`; the export script refuses live-looking names). Load `ops/sql/companion_schema.sql` or run `python3 ops/sql/apply_migrations.py` against it.
3. In the staging `worldserver.conf`:
   ```
   AiPlayerbot.Companion.Telemetry.Enable = 1
   ```
   plus the scenario's own `requires.config` (printed by step 2 below). Restart the worldserver.
4. Check prerequisites, as in `FIRST_DUNGEON_EXPERIMENT.md`:
   ```bash
   export HEARTHCORE_CRUCIBLE_DATA_DIR=/path/to/your/extracted/data
   export HEARTHCORE_CRUCIBLE_NATIVE=1 HEARTHCORE_CRUCIBLE_ISOLATED=1
   export HEARTHCORE_DB_HOST=127.0.0.1 HEARTHCORE_DB_PORT=<33300-33399> HEARTHCORE_DB_NAME=lab_<name>   # a lab database, positively identified
   bash ops/crucible/preflight-native.sh
   ```
5. Point the `HEARTHCORE_DB_*` variables at the **staging** database (host, port, name, user, password).

### Acer versus Mac

| | Acer (Windows or Linux staging host) | Mac mini |
|---|---|---|
| Use for | Full five-bot dungeons, population sweeps (more RAM and cores) | Navigation, quest, crafting and single-bot scenarios; Python analysis |
| Run the worldserver | Native build, or Docker if you already use it | Docker or a native build on arm64 only if you have one; otherwise run the server on the Acer and only Python on the Mac |
| Run Crucible | Same machine, or copy the capture folder | `python3 -m hearthcore.crucible` needs only Python 3.11+ and no network |

Measure before you promise a bot count: the cloud probe saw 16 GiB RAM and a 12-minute 4-core build; it ran no gameplay. Use `ops/crucible/capture-native.sh` benchmark sampling for the population sweep.

## 2. Run one scenario

```bash
python3 -m hearthcore.crucible suites                       # which suites the current hooks can run
bash ops/crucible/print-procedure.sh native-regress-44-wipe-definition
```

Follow the printed numbered steps exactly. Marks (`.companion telemetry mark <label>`) are part of the scenario: the windowed assertions read them, and a missing mark gives `missing_telemetry` with "scenario procedure not followed". Do not invent or backfill marks.

Finish with `.companion telemetry end`. If you stop the server before `end`, the attempt has no `run_end` and is classified `missing_telemetry`.

## 3. Export and classify

```bash
export HEARTHCORE_CRUCIBLE_ISOLATED=1
export HEARTHCORE_DB_HOST=127.0.0.1 HEARTHCORE_DB_PORT=<33300-33399> HEARTHCORE_DB_NAME=lab_<name>   # a lab database, positively identified
export CRUCIBLE_REVISIONS="core_sha=<sha> mod_playerbots_sha=<sha> hearthcore_sha=<sha>"
bash ops/crucible/export-telemetry.sh native-regress-44-wipe-definition 1 out/capture-44 [benchmark.json]

python3 -m hearthcore.crucible run experiments/native/scenarios/native-regress-44-wipe-definition.json \
    --executor native --capture-dir out/capture-44 --out out/bundles
python3 -m hearthcore.crucible bundle-validate out/bundles/native-regress-44-wipe-definition/<run_id>
```

A suite run reads `<capture-dir>/<scenario_id>/` per scenario; scenarios with no folder report `unsupported_environment`:

```bash
python3 -m hearthcore.crucible suite experiments/native/scenarios --executor native --capture-dir out --out out/bundles
```

The bundle banner reads `ACTUAL CAPTURE (owner-supplied; unverified provenance)`. Crucible cannot prove where a capture came from; the revisions in `capture.json` are what you typed.

## 4. Baseline versus candidate

Run the same scenario at least **3 times per build** (attempts 1, 2, 3 ...) on the same machine and workload, export each attempt into its own folder, then:

```bash
python3 -m hearthcore.crucible compare-captures experiments/native/scenarios/native-population-sweep.json \
    --baseline out/base-1 out/base-2 out/base-3 --candidate out/cand-1 out/cand-2 out/cand-3
echo $?     # 0 ok or warn, 3 inconclusive, 4 block
```

Read `guard.status` first. `block` means a cost metric improved while gameplay got worse. Do not ship a change that gets `block`. `inconclusive` means the gameplay side was not measured; add the missing hooks or more runs before you call it an improvement.

## 5. Suites and their readiness today

"Runnable" means the current hooks can emit every event the scenario requires. It does not mean a bot passes it.

| Suite | Scenario | Needs | Runnable now |
|---|---|---|---|
| solo-leveling | `native-solo-leveling` | quests, activity, stuck | yes |
| melee | `native-melee-combat` | ability and damage counters | **no** |
| ranged | `native-ranged-combat` | ability and damage counters | **no** |
| hunter-pet | `native-hunter-pet` | ability counters | **no** |
| tank-threat | `native-tank-threat` | threat and ability counters | **no** |
| multi-target-tanking | `native-multi-target-tanking` | threat and ability counters | **no** |
| healer-triage | `native-healer-triage` | ability and healing counters | **no** |
| dungeon-navigation | `native-dungeon-navigation` | dungeon, nav events, `nav_yards` | yes |
| five-player-dungeon | `native-five-player-dungeon` | boss kill, wipe, pull gate | yes (no `boss_engaged`) |
| party-wipe-recovery | `native-party-wipe-recovery` | wipe, activity, marks | yes |
| quest-nav-stuck | `native-quest-nav-stuck` | quest, stuck, nav | yes |
| guild-crafting | `native-guild-crafting-delivery` | craft, delivery, equip | yes (no `craft_failed`) |
| gear-selection | `native-gear-selection` | equip hash poll | yes |
| population-sweep | `native-population-sweep` | login events and a benchmark artifact per point | yes, needs `point-<n>/benchmark.json` |

Regression scenarios (each is one issue turned into assertions):

| Issue | Scenario | What it asserts | Runnable now |
|---|---|---|---|
| #35 healer readiness | `native-regress-35-healer-readiness` | no pull inside the window where the GM drained the healer; no `pull_without_healer` | yes |
| #39 roster and instance | `native-regress-39-roster-instance` | no pull while a member is logged out | yes (the second map copy is part of the procedure; the telemetry cannot yet see the pull gate's roster view) |
| #43 unstuck | `native-regress-43-unstuck-progress` | no `stuck_detected` during a long real fight; a real stuck is still reported | yes |
| #29 lease lifecycle | `native-regress-29-lease-lifecycle` | needs lease outcome counters | **no** |
| #28 neutral lease outcome | `native-regress-28-neutral-lease-outcome` | needs lease outcome counters | **no** |
| #44 wipe definition | `native-regress-44-wipe-definition` | no wipe from two deaths in town; one real wipe; wipe rows carry group and instance ids | yes |

The scenarios describe the **desired** behaviour. Run against today's code they may report `legitimate_gameplay_failure`. That is a bug finding, not a harness fault.

Known weak spots of the telemetry itself (so you read results correctly):
- `healer_ready` and `tank_pull.b` come from the existing pull gate. They cannot expose a wrong gate. #35 relies on the GM-marked window.
- `stuck_detected` is emitted where the watchdog acts, not when a bot is "really" stuck. #43's false-trigger check relies on the marked long-fight window.
- `item_equipped` comes from an equipment hash poll every 2 s. A swap that reverts inside one poll is invisible.
- Dedup and rate limits drop repeated non-milestone events. Any drop is counted, and any dropped event blocks a verdict (`missing_telemetry`), so a verdict is never based on silently thinned data.

## 6. Clean up

Delete the attempt rows after export (two `DELETE` statements are in `ops/sql/migrations/004_crucible_telemetry.sql`). Turn `Telemetry.Enable` back to `0`.

## 7. What to do next for the bots themselves

Add the missing hooks in this order, because each unlocks a measurable suite: abilities (unlocks melee, ranged, hunter pet, healer triage), threat (tank suites), lease outcomes (#28, #29), decision cost (shared with the Atlas native lane). Do not add a second timer; read the Atlas lane's timers.
