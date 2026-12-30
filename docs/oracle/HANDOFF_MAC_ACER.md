# Local hand-off: Mac and Acer

Nothing here was run on the Acer, a live realm or a game client. These steps are for the owner or a local agent.

## Mac (read-only, no server needed)
1. `git fetch` and check out the PR branch. Run `python -m unittest discover -s tests` (Python ≥ 3.11).
2. Run the DEMO.md commands. Expect the same output as the cloud (synthetic).
3. Voice front end: see the Rook research dossier. Point it at `python -m hearthcore.oracle mcp --scope read_only_observer --snapshot <file>`
   or at the CLI. Test with adult synthetic data only. Do not install upstream scripts without reading them.
4. Verify an MCP client (Claude Code or Rook) can list and call tools. This is untested.

## Acer (live adapters; do after review)
1. Copy `companion_*` tables to a **read-only SQLite copy** or use a MySQL account with SELECT only on `acore_characters.companion_*`
   (`ops/provision-least-priv-db.sh` shows the pattern). Then: `python -m hearthcore.oracle call recent_activity --sqlite <copy> --scope read_only_observer`.
2. Build adapters (follow-up issues): live positions (`live_positions.json`, 3 s), `brain.db` plans and memory, readiness telemetry,
   latest benchmark artifact, group membership from native state. Reuse the existing readers; keep SELECT-only.
3. Compare Oracle output with Azeroth Watch for the same moment. Record mismatches.
4. Check freshness thresholds against real write intervals; adjust `FRESHNESS_THRESHOLDS`.
5. Keep Oracle off the worldserver host's hot path: run it on demand, never in a game tick.

## Decisions needed from the owner
- Freshness thresholds (provisional).
- Which scope a family voice front end may use (recommend `read_only_observer`).
- Whether to expose MCP on the Mac only (recommended) or also on the LAN (not recommended).
- Which agent sink comes first (T3 Code, Herdr, GitHub issue).
