# Hearthcore INTEL lane

Evidence labels used in every document here:

- **SRC** - source evidence: read from a file at a named revision (file:line given).
- **HYP** - hypothesis: reasoned from source, not measured.
- **UNVERIFIED** - from memory of literature or a search snippet; not fetched or re-read.
- No document here contains a native measurement or gameplay result. None exists yet.

Revisions inspected: upstream `mod-playerbots/mod-playerbots` master `86d1a19c774a`; Hearthcore master `734dfcc`
and the `mod-playerbots-companions` overlay checkout (read-only). The pinned overlay base `405f8119` could not be
fetched by short SHA; the BUILD lane must resolve it. Findings about upstream may therefore differ from the pin.

| File | Contents |
|---|---|
| PLAYERBOT_AI_AUDIT.md | How the engine decides; ranked defects and opportunities |
| ARCHITECTURE_OPTIONS.md | Candidate architectures; recommended party blackboard |
| CLASS_COMPETENCE.md | 10-spec strategy-table audit and benchmark plan |
| TANK_HEALER_DPS.md | Role-level findings and proposed changes |
| DUNGEON_RAID_CATALOG.md | Encounter coverage and reusable primitives |
| EXTERNAL_RESEARCH.md | Sources, status, licenses |
| COMPETENCE_EVENTS.md | Proposed native events the benchmarks assert on |
| data/ | Generated catalogs (reproduce with `python -m hearthcore.intel.*`) |

Reproduce: `python -m hearthcore.intel.encounter_catalog <mod-playerbots>/src 86d1a19c774a`,
`python -m hearthcore.intel.strategy_catalog <src> <rel-file>...`, `python -m hearthcore.intel.competence`.

Reconciliation with current master: `docs/integration/LANE_E_RECONCILIATION.md` (adds finding status; tank-pull and healer-readiness text in `TANK_HEALER_DPS.md` predates #188/#189).
