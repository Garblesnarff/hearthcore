# ADR-0001: Oracle is a read-only, provider-neutral intelligence gateway

Status: proposed (draft PR). Base revision: `734dfcc8a14b7bd96bb37fdf759ace52de3de014`.

## Context
Operators, coding agents, voice front ends and (later) Lantern need facts about the realm. Today each tool reads
MySQL, SQLite or Azeroth Watch in its own way. Some facts are live (position snapshot every 3 s). Some are history
(memory, plans). An assistant can wrongly say a historical fact is true now. See `docs/ORACLE_VOICE_RESEARCH.md`.

## Decision
1. Oracle is a small **gateway** with a **versioned read-only tool contract** (`contract_version` 1.0, 12 tools).
   It is not a simulation engine and has no database of its own.
2. Oracle reads through **adapters** over existing records:
   - `SnapshotAdapter`: synthetic or exported JSON. Used for demos and tests.
   - `RowAdapter`: read-only access to the `companion_*` tables through a fixed, parameterised, SELECT-only query
     catalog. No caller text ever enters SQL.
   - Planned adapters (not built here): `live_positions.json`, `brain.db` memory/plans, benchmark artifacts,
     readiness telemetry. Each reuses the existing reader (`readiness.fetch_raid_readiness_telemetry`,
     `benchmark`, `memory.MemoryEngine`) instead of copying its logic.
3. Every result carries **provenance**: source, observation time, freshness, authority, stable ids, unknown fields,
   and the authorization applied. Freshness has explicit thresholds per data section. Missing or future timestamps
   give `unknown`, never `fresh`.
4. **Scopes are fixed by the launcher**, not by the caller. Five scopes, deny by default. Child-facing and in-game
   scopes never reach engineering, admin or world-wide state.
5. Interfaces: a stdlib CLI first (`python -m hearthcore.oracle`), then a stdlib MCP stdio server (spec verified).
   No new dependency. Any voice product (Rook or other) talks to the CLI or MCP and stays replaceable.
6. Engineering hand-off uses an **agent-task contract** with a human approval gate bound to the brief hash.
   Only a dry-run sink exists in this change.

## Alternatives rejected
- Give assistants raw SQL or shell: unbounded power and prompt-injection risk.
- New Oracle database: a second source of truth that drifts from native state.
- Depend on one voice product: breaks the "model and transport replaceable" rule.
- MCP SDK dependency: the protocol is small; the spec is changing (modern and legacy eras); a stdlib server is easier to audit.

## Consequences
- Good: one audited surface; honest "I do not know / not current"; easy to test with synthetic data.
- Cost: adapters for live sources are still to build (see HANDOFF_MAC_ACER.md).
- Risk: freshness thresholds are provisional; tune after live measurement.

## Evidence level
Source inspection and mocked/synthetic tests only. No live realm, no native build, no real client.
