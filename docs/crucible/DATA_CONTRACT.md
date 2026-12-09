# Crucible telemetry data contract

**Contract id:** `crucible-telemetry-contract/1` (`CONTRACT_VERSION = 1`). Code: `hearthcore/crucible/contract.py`. Status: **designed and tested on synthetic captures only.** No native build has emitted the optional fields yet.

**BLUF:** One definition of a capture for Crucible, `hearthcore.experience` and `hearthcore.atlas`. Old captures (only the 12 original columns) still validate. Position, party, revision, boot, pull kind and human flag are optional and nullable. `None` means "not recorded". It never means zero.

## Versioning

- `contract_version` is the version of this document and module. `native_schema_version` is `run_start.val_a` (`telemetry.TELEMETRY_SCHEMA_VERSION`). They move independently. Every export records both.
- New optional field or new reserved event: keep the version. New required field, changed unit or changed meaning: bump the version.
- A capture with another contract id or version is refused (`unsupported_contract_version`).
- `provenance` is `live` or `synthetic`. The exporter requires it and never infers it. Synthetic and live captures are never pooled or compared.

## Row fields (`companion_telemetry_events` plus the optional extensions)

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
| `x` | float | no (nullable) | yards, world | X position of the actor (or of the boss for boss_killed). None = not recorded. |
| `y` | float | no (nullable) | yards, world | Y position. None = not recorded. |
| `z` | float | no (nullable) | yards, world | Z position. None = not recorded. |
| `party_sig` | str | no (nullable) | - | First 16 lowercase hex chars of sha256 over the sorted decimal member guids joined by ','. |
| `build_revision` | str | no (nullable) | - | Build revision that emitted the row (core + module). |
| `boot_id` | str | no (nullable) | - | Changes on every worldserver start. A change inside one attempt is a restart. |
| `realm_id` | int | no (nullable) | - | Realm id of the worldserver that emitted the row (run_start/run_end at least). Proves where a capture was made. |
| `pull_kind` | str | no (nullable) | - | tank_pull only: 'normal' or 'chain'. None = not attributed. |
| `is_human` | int | no (nullable) | 0/1 | 1 when the actor is a human player, 0 for a bot. None = not recorded. |

Rules the validator enforces (`validate_row`): integers are not booleans; `x`, `y`, `z` are all present or all null and finite; `detail` is at most 96 characters; `pull_kind` is `normal`, `chain` or null; `is_human` is 0, 1 or null; `party_sig` is 16 lowercase hex characters (SHA-256 prefix over the sorted decimal member guids joined by `,`, as `RESEARCH_PLAN.md` section 16 item 8).

## Events

Native event types: the 30 in `telemetry.EVENT_TYPES` (`docs/crucible/NATIVE_TELEMETRY.md` gives emitter and payload). Reserved event types: the contract knows them, the current native build does **not** emit them. A capture without them is valid but cannot prove what they would prove (assistance, reward, restart).

| Reserved event | Purpose | `val_a` / `val_b` |
|---|---|---|
| `gm_command` | A GM command ran inside the run window. Marks the run as assisted. | none / none |
| `human_joined` | A human player entered the group. Marks the run as assisted. | none / none |
| `loot_received` | A participant received the boss reward. Separate fact from `boss_killed`. | item entry or boss entry / count |
| `server_restart` | The worldserver restarted inside the attempt. Invalidates the attempt. | none / none |

## Counters (`companion_telemetry_counters`)

`guid`, `counter_key` (at most 48 characters), `value` (integer, not negative). Guid 0 holds integrity counters: `_emitted`, `_flushed_rows`, `_dropped_ring`, `_dropped_rowcap`, `_counter_overflow`, `_accum_dropped`, `_rate_limited`, `_deduped`. Requested, optional today: `_seq_max`, `_dropped_total`. Integrity counters are never gameplay evidence.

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
- Position samples exist only for rows with `x`, `y`, `z` (today: none; requested for `boss_killed`). Without them the adapter returns no position line and says so in `skipped`. It does not invent a position.
- `unreachable_target` and door events need a target position and a `door_blocked` event. The contract has neither yet.

`hearthcore.atlas`:
- It reads the **`companion_events` table** (`quest_done`, `boss_kill`, `death`, `wipe` ...), a different source from the telemetry table. The adapter maps telemetry events onto those names (`adapters.ATLAS_MAP`). Do not pool the two sources.
- `quality_metrics` uses `events.get(key, 0)`: an event type that is absent becomes a **zero rate**. This is the "missing is zero" error the contract forbids. The adapter omits types the build cannot emit and lists them in `atlas_reads_absent_as_zero`. A caller must refuse to compare those rates.
- `level_up` and `skill_up` have no telemetry source at all.
- Atlas adds `death` and `wipe` into one rate. The contract keeps deaths, wipes and recovery as separate facts.
- Atlas `RunMetrics` and its window metadata (`atlas-window/2`) are about host cost windows, not attempts. The contract adds nothing there.
