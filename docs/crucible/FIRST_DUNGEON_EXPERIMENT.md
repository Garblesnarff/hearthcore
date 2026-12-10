# First actual dungeon experiment — local instructions

**BLUF:** Run this on an isolated staging realm, never on the live server. Crucible only classifies what you capture. A pass here is the first real evidence for issue #17. Nothing in the cloud has produced it.

## 0. What you need
- A disposable AzerothCore + mod-playerbots realm built at the exact revisions you want to test (record both SHAs).
- Client data from your own 3.3.5a client (`dbc`, `maps`, `vmaps`, `mmaps`). Do not copy it into git.
- Staging config: `AiPlayerbot.Companion.Coop.Enabled=1`, `EnabledDungeonMaps=36`, `MaxManagedGroups=1`.
- Five synthetic-named companions at level 17–24 with a tank, a healer and three damage dealers. Never use Kaleb's four companions or any live character.
- No human owner online.

## 1. Check prerequisites
```bash
export HEARTHCORE_CRUCIBLE_DATA_DIR=/path/to/your/extracted/data
export HEARTHCORE_CRUCIBLE_NATIVE=1 HEARTHCORE_CRUCIBLE_ISOLATED=1
export HEARTHCORE_DB_HOST=127.0.0.1 HEARTHCORE_DB_PORT=<33300-33399> HEARTHCORE_DB_NAME=lab_<name>   # a lab database, positively identified
bash ops/crucible/preflight-native.sh
```
Stop if it prints `MISSING`.

## 2. Run the dungeon
Start the group through the native LFG path. Let it run to completion or wipe-limit. Keep the dashboard (`AZEROTH_WATCH_URL`) reachable so the benchmark can sample it.

## 3. Export events
Export the run window from `companion_events` as one JSON object per line, `t` in seconds since the run began:
```json
{"t": 412.5, "type": "boss_kill", "boss": "Rhahk'Zor"}
```
`experiments/event_maps/companion_events.json` maps `boss_kill` to `boss_killed`. The other scenario events (`party_formed`, `dungeon_entered`, `loot_awarded`, `dungeon_exited`) are **not** in `companion_events` today. Add them from the coop lifecycle log by hand, or the scenario will correctly report `legitimate_gameplay_failure`. Never invent events you did not observe.

## 4. Capture and classify
```bash
bash ops/crucible/capture-native.sh experiments/scenarios/dungeon-5bot-deadmines.json events.jsonl out/ 60 15
python3 -m hearthcore.crucible bundle-validate out/dungeon-5bot-deadmines/<run_id>
```
The capture needs at least a 10-minute benchmark window. Missing or stale telemetry gives `missing_telemetry`, not success.

## 5. Report
Attach the bundle (no database exports, no screenshots with player names) to issue #17. State the two revisions, the class and the reasons. A `legitimate_gameplay_failure` with a named invariant is a useful result.

## Baseline versus candidate on real hardware
Repeat step 2–4 at least 3 times per build with identical config. Then compare the benchmark values offline. The `compare` command in this PR works on runs it executes itself; wiring it to repeated `native_capture` bundles is a follow-up.
