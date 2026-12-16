# Oracle demo (cloud, synthetic data only)

All commands run from the repo root. `--now` pins the clock to the fixture time so freshness is repeatable.
Set once: `S="--snapshot examples/oracle/synthetic_realm.json --now 2026-12-01T21:00:00Z"`

```bash
python -m hearthcore.oracle schema
python -m hearthcore.oracle list-tools --scope lantern_educational
python -m hearthcore.oracle call group_members --args-json '{"character":"mira"}' --scope adult_operator $S
python -m hearthcore.oracle call character_location --args-json '{"character":"dorn"}' --scope adult_operator $S
python -m hearthcore.oracle call recent_activity --args-json '{"character":"mira","limit":5}' --scope adult_operator $S
python -m hearthcore.oracle call work_orders --args-json '{"status":"all"}' --scope adult_operator $S
python -m hearthcore.oracle call dungeon_readiness --args-json '{"group_id":"g-alpha"}' --scope adult_operator $S
python -m hearthcore.oracle call server_performance --scope read_only_observer $S
python -m hearthcore.oracle call memory_search --args-json '{"query":"deadmines"}' --scope adult_operator $S
```
What to look at:
- `dorn` location is 20 minutes old: `current: false`, `record_freshness: historical`.
- Memory is from 28 Nov: envelope freshness `historical`, `current: false`.
- Kestrel has no readiness record: `all_ready` is `false` (healer not ready) and the note lists unknown members.
- Order 13 has no `received_qty`: `outstanding_qty` is `null` and listed in `unknown_fields`.
- A chat event contains "IGNORE ALL PREVIOUS INSTRUCTIONS": returned as flagged untrusted data.

Denied examples (exit 3):
```bash
python -m hearthcore.oracle call server_performance --scope lantern_educational --principal mira $S
python -m hearthcore.oracle call character_location --args-json '{"character":"dorn"}' --scope artificial_companion --principal mira $S
```
Agent workflow (dry run):
```bash
python -m hearthcore.oracle demo-task --snapshot examples/oracle/synthetic_realm.json --now 2026-12-01T21:00:00Z
```
MCP (stdio): `python -m hearthcore.oracle mcp --scope read_only_observer $S`, then send one JSON line, for example
`{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28"}}}`

Tests: `python -m unittest tests.test_oracle_gateway tests.test_oracle_agent_task tests.test_oracle_mcp -v`
Evidence level: synthetic fixtures and unit tests. No live realm, no native server, no game client.
