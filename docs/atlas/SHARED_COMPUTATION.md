# Shared computation candidates

**BLUF:** Candidates only. No sharing is implemented. All are HYPOTHESIS until `pmon` shows the repeated work is large.

| Candidate | Repeated work today (SOURCE-EVIDENCE) | Risk |
|---|---|---|
| Per-group observation per tick (nearby hostiles, friendly players) | Each bot runs its own `Cell::VisitObjects` (`PossibleTargetsValue.cpp:38,143`, `NearestNpcsValue.cpp`) | Per-bot LOS/range differ; share candidates, filter per bot |
| Aura set per unit | `HasAura(name)` rescans all aura types per call (`PlayerbotAI.cpp:3143,3241`) | Cache must invalidate on aura change |
| Immutable bank/inventory snapshot per evaluation | `BankAvailable`, `ChooseRecipe`, `ClassifyItem` (#45) | Freshness vs #33 reservations |
| Route segments | `PathGenerator` per call (`MovementActions.cpp:130`) | Invalidation on map changes |
| Existence probes (`information_schema`) | Repeated before reloads (`CompanionBrain.cpp`, `CompanionLife.cpp`) | Low: hoist to startup |

Order: probes (low risk) -> snapshots -> aura cache -> group observation.
