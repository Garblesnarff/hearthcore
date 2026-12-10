# Crucible telemetry data contract

**Contract id:** `crucible-telemetry-contract/2` (`CONTRACT_VERSION = 2`). Code: `hearthcore/crucible/contract.py`. Status: **checked against the native source on master (#283) and against synthetic captures. No real capture was analysed by this lane.**

**BLUF:** One definition of a capture for Crucible, `hearthcore.experience` and `hearthcore.atlas`. Version 2 follows what #283 built: 32 event types, nullable `x`, `y`, `z`, identity text in `run_start`/`run_end` `detail`, always-written integrity counters and the per-guid `loot_items` counter. Version 2 invents no column. Old captures (12 original columns, old counter names) still validate and are labelled legacy. `None` means "not recorded". It never means zero.

## Versioning

- `contract_version` is the version of this document and module. `native_schema_version` is `run_start.val_a` (`telemetry.TELEMETRY_SCHEMA_VERSION`). They move independently. Every export records both.
- Version 1 listed optional columns that native never got (`party_sig`, `build_revision`, `boot_id`, `realm_id`, `pull_kind`, `is_human`) and reserved rows (`loot_received`, `server_restart`). Version 2 removes them. This is a changed meaning, so the version is bumped.
- A capture with another contract id or version is refused (`unsupported_contract_version`).
- `provenance` is `live` or `synthetic`. The exporter requires it and never infers it. Synthetic and live captures are never pooled or compared.

## Row fields (`companion_telemetry_events` plus the optional position columns)

| Field | Type | Required | Unit | Meaning |
|---|---|---|---|---|
| `scenario_id` | str | yes | - | Experiment id, [a-z0-9_.-]{3,64}. |
| `attempt_id` | int | yes | - | Attempt counter chosen by the GM at `telemetry begin`. |
| `seq` | int | yes | - | Per-attempt row sequence, 1-based, gap-free in a complete capture. |
| `ts_ms` | int | yes | ms since Unix epoch, UTC | Worldserver wall clock when the row was emitted. |
| `event_type` | str | yes | - | One of ALL_EVENT_TYPES. |
| `guid` | int | yes | - | Character guid, 0 for run-level rows. |
| `group_id` | int | yes | - | Group id, 0 when none. |
| `instance_id` | int | yes | - | Instance id, 0 when none. |
| `map_id` | int | yes | - | Map id, 0 when none. |
| `val_a` | int | yes | per event, see NATIVE_TELEMETRY.md | First payload number. |
| `val_b` | int | yes | per event, see NATIVE_TELEMETRY.md | Second payload number. |
| `detail` | str | yes | - | Short text, at most 96 characters. |
| `x` | float | no (nullable) | yards, world | X of the actor (the tank for `tank_pull`, the last member to die for `party_wipe`, the boss for `boss_killed`). None = not recorded. |
| `y` | float | no (nullable) | yards, world | Y position. None = not recorded. |
| `z` | float | no (nullable) | yards, world | Z position. None = not recorded. |

Rules the validator enforces (`validate_row`): integers are not booleans; `x`, `y`, `z` are all present or all null (native writes three NULLs when any value is non-finite or its absolute value is above 1e7); `detail` is at most 96 characters; a `tank_pull` detail is `normal`, `chain` or empty (legacy).

Values carried in `detail` (there is no column for them):

| Event | `detail` | Parsed by |
|---|---|---|
| `run_start`, `run_end` | `schema1\|rev=<up to 24 chars>\|core=<12>\|realm=<RealmID>\|boot=<process start epoch>`. Same text on both rows. Legacy builds wrote `schema1\|rev=..\|core=..` on `run_start` and `end` on `run_end`. | `integrity.parse_identity` |
| `party_formed` | party signature: first 16 hex of SHA-256 over the sorted member low guids joined by `,`. `val_b` 0 = new group, 1 = same group with a new composition. | `integrity._identity_checks` |
| `tank_pull` | `normal` or `chain`. `val_b` = readiness gate for `normal`, `-1` for `chain` (no verdict). Older producers wrote 1 for a chain pull. | `integrity.pull_gates` |
| `nav_failure` | `tx,ty,tz` target; `val_b` = failure kind. | adapters (not interpreted) |

## Events

Native event types: the 32 in `telemetry.EVENT_TYPES` (`docs/crucible/NATIVE_TELEMETRY.md` gives emitter and payload), including `door_near` and `leg_path`. All 32 event bits are used; counter capabilities start at bit 32 of the `run_start.val_b` mask.

NOT AVAILABLE: the contract knows two names that the native build does **not** emit. A capture cannot prove what they would prove.

| Reserved event | Status | Substitute |
|---|---|---|
| `gm_command` | NOT AVAILABLE (no free event bit; deferred by Lane A) | none. GM help is known from the operator's declaration only; the report says `gm_commands_unobservable`. |
| `human_joined` (the `is_human` flag) | NOT AVAILABLE (same reason) | counter `_humans_online_max` (guid 0): more than 0 means a human was online, so the run is not unattended. 0 does not prove no GM command. |

## Counters (`companion_telemetry_counters`)

`guid`, `counter_key` (at most 48 characters), `value` (integer, not negative).

Guid 0, always written at `run_end`, even when 0 (`CompanionTelemetry.cpp:667-677`): `_emitted`, `_deduped`, `_rate_limited`, `_dropped_ring`, `_dropped_rowcap`, `_dropped_total` (equals `run_end.val_b`), `_counter_overflow`, `_accum_dropped`, `_handed_to_db`, `_seq_max`, `_humans_online_max`. Older builds wrote `_flushed_rows` instead of `_handed_to_db` (same meaning: rows handed to the async queue, not rows the database acknowledged); the reader falls back to it. A current-format run that lacks one of these is invalid (`integrity_counter_missing`). A legacy run lacks the zero counters by design and is "legacy, unproven".

Per guid: `loot_items`, items a companion received (`CompanionTelemetry.cpp:422`). It replaces the reserved `loot_received` row and is the reward evidence. Integrity counters are never gameplay evidence.

## Export and consumers

- `contract.export_capture(rows, counters, provenance=..., meta=...)` validates, refuses an invalid capture (`ContractError`) and returns one document with all contract fields present (optional ones `None`).
- CLI: `python -m hearthcore.crucible contract-export <capture-dir> --provenance live|synthetic --out contract.json`.
- Evidence checks: `hearthcore/crucible/integrity.py` (`docs/crucible/EVIDENCE_INTEGRITY.md`).
- Adapters (`hearthcore/crucible/adapters.py`, neither package is edited): `to_experience` renders log lines and position snapshots for `hearthcore.experience.extract.parse_log` / `parse_positions`; `to_atlas_events` renders an `events.tsv` for `hearthcore.atlas.quality.parse_events_tsv(strict=True)`. `tests/test_crucible_contract.py` feeds both entry points a contract-valid synthetic capture.

## What does not line up (read before relying on an adapter)

`hearthcore.experience.extract`:
- It reads **Playerbots.log text and a position sampler**, not telemetry rows. The adapter renders text that the existing regexes accept. The rendered text is not a log; it is a test vehicle and a bridge.
- It scopes by time window (`attribution: time_window`) and cannot use `instance_id`. The adapter scopes by instance BEFORE rendering; the parser still labels the result `time_window`.
- Its timestamps are naive local time (`datetime.strptime(...).timestamp()`). The contract uses milliseconds since the Unix epoch, UTC. The adapter renders local time so the instant round-trips; across a DST fold the parse is ambiguous.
- Its final-boss line has no non-final form: every rendered `boss_killed` becomes a `final` kill. Filter by entry before use.
- A wipe line needs a last-death name; the contract has none. It is rendered as `unknown`.
- Position samples exist only for rows with `x`, `y`, `z` (#283 writes them on `boss_killed`, `tank_pull`, `party_wipe` and others). Without them the adapter returns no position line and says so in `skipped`. It does not invent a position.
- `unreachable_target` needs a target position: `nav_failure.detail` carries `tx,ty,tz` and `door_near` rows exist, but the adapter does not map them yet.

`hearthcore.atlas`:
- It reads the **`companion_events` table** (`quest_done`, `boss_kill`, `death`, `wipe` ...), a different source from the telemetry table. The adapter maps telemetry events onto those names (`adapters.ATLAS_MAP`). Do not pool the two sources.
- `quality_metrics` uses `events.get(key, 0)`: an event type that is absent becomes a **zero rate**. This is the "missing is zero" error the contract forbids. The adapter omits types the build cannot emit and lists them in `atlas_reads_absent_as_zero`. A caller must refuse to compare those rates.
- `level_up` and `skill_up` have no telemetry source at all.
- Atlas adds `death` and `wipe` into one rate. The contract keeps deaths, wipes and recovery as separate facts.
- Atlas `RunMetrics` and its window metadata (`atlas-window/2`) are about host cost windows, not attempts. The contract adds nothing there.
