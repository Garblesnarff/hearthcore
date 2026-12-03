# Experiment identity contract (Deadmines)

A capture folder is evidence only if `capture.json` has an `identity` block and every channel file matches it. Code: `hearthcore/crucible/identity.py` (schema, validator, hashes), `deadmines.py` (enforcement), `capture.py` (writer). Missing or malformed mandatory fields give **INVALID**. Incomplete evidence gives **INCONCLUSIVE**. Neither is ever `success`.

## Block

| Field | Rule |
|---|---|
| `schema` | `1` |
| `build_revision` | string, at least 7 characters (core + module revisions that were built) |
| `config_hash` | sha256 of the config files that ran (`--config-file`); identical on both sides of a comparison |
| `attempt_id` | positive integer; equals `attempt_id` of every telemetry row; unique across a comparison |
| `scenario_id` | `deadmines-autonomous` |
| `participants` | exactly five `{guid, role, name}`: 1 tank, 1 healer, 3 damage; unique guids and names |
| `group_id`, `instance_id`, `map_id` | positive integers; `map_id` 36. Taken from the participants' own `dungeon_entered` rows; one group, one instance, or the capture is refused |
| `start_wall`, `end_wall` | ISO-8601 **with** UTC offset (naive times are rejected); end after start; at most 6 h |
| `log_utc_offset_minutes` | the clock of the text logs |
| `gm_intervention`, `human_intervention` | booleans with no default: the operator must declare them |
| `synthetic` | optional; ANY synthetic marker anywhere (`capture.json`, identity, a channel origin `synthetic*`, `variant`/`seed` keys) taints the whole capture |
| `channels.<name>` | for `telemetry`, `playerbots_log`, `server_log`, `live_positions`: `status` (`collected` / `empty` / `failed` / `truncated`), `origin`, `file`, `bytes`, `sha256`; logs also `source_byte_range`, `source_sha256`, `lines_read`, `lines_kept` |

`empty` = the channel worked and recorded nothing. `failed` = the channel did not work. They are different outcomes: `infrastructure_failure` versus a genuine zero.

## Enforcement

- A channel whose size or sha256 differs from its record is INVALID (edited, replaced or re-used file).
- Telemetry rows are restricted to the five participants. Boss, dungeon and wipe events also need the declared group, instance and map. A foreign guid acting in the declared group and instance is INVALID (substituted or extra member). Rows of another attempt are INVALID.
- Rows outside the window (±120 s), or with timestamps running backwards (more than 2 s), are INVALID.
- Log lines are windowed with the declared clock offset and restricted to the participants' names, the declared group and map (boss kill) or instance (wipe). A `Server.log` with samples but none in the window is INCONCLUSIVE (wrong offset or file).
- Position samples are windowed and restricted to the participants on map 36.
- Producer integrity (`validate_stream`): drops, missing `run_end`, seq gaps, `_emitted` mismatch, accumulator drops, rows outside `run_start` / `run_end` are INCONCLUSIVE.

## Two results, never one

`final_boss_completion.confirmed`: a participant killed entry 639 in the declared instance, someone was already inside, the party was not disbanded. `full_autonomous_success`: that plus group formed, all five entered and exited after the kill, all six route bosses, loot grace logged, each participant selected an individual activity after leaving, no GM or human intervention. Only the second is `success`. See `experiments/deadmines/stages.json` (`lifecycle`).

## Not covered

Looted items, repair, resupply and quest progress are not measured. A run that never enters the dungeon has no instance to scope to and is not a valid capture. Hashes prove a file was not changed after capture; they do not prove the operator ran what they declared.
