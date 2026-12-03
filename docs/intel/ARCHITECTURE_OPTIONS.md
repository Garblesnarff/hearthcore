# Architecture options

Constraint: native rules remain authoritative; no LLM in the real-time loop; cost per bot must fall, not rise.

## Candidates

| Option | Fit for Playerbots | Cost | Risk |
|---|---|---|---|
| Keep trigger/priority engine, fix tables | Native fit; zero rewrite | none | priority-scale ties persist |
| Utility AI (IAUS-style scoring) | Replace priority ints with scored considerations | per-action scoring each tick | tuning surface large |
| Behavior trees | Good for scripted boss sequences | low | duplicates Engine structure |
| HTN / GOAP | Good for long plans (pull -> kill -> loot -> rest) | planner cost | latency; stale plans |
| Event-driven strategy selection | Swap strategy sets on events (boss start, add spawn) | very low | needs event hooks |
| Party blackboard | Shared state computed once per group, read by all bots | **lowers** per-bot cost | needs ownership rules |
| Deterministic combat state machines | Per-encounter phases | very low | per-encounter authoring |
| Simulation LOD | Cheap logic for distant/idle bots | lowers cost | behaviour drift at boundaries |

## Recommendation (HYP): party blackboard + event-driven strategy switching, on the existing engine

Do not replace the engine. Add one shared structure per group, written by one elected bot (the existing group lead)
and read by every bot's Triggers/Values:

```
PartyBlackboard (per group id, owner = lead tank, tick ~500 ms)
  roles        { tank, offtank[], healers[], interrupters[] }   // from EncounterHelpers class-role assignment
  intent       { phase: pull|fight|recover|wipe, killOrder[], focusTarget, ccTargets[] }
  hazards      [ { area, expiresAt } ]                          // computed once, read by all bots
  resources    { healerManaPct[], lowestHpPct, deficitByMember }
  version      monotonically increasing; readers skip recompute when unchanged
```

Rules: single writer per field; readers never mutate; entries expire by timestamp; guarded by the existing mutex
discipline in the overlay; cleared on wipe and instance reset. Effects on cost (HYP): hazard and threat searches
move from once-per-bot to once-per-group. Effects on competence (HYP): healers read `deficitByMember` instead of raw
percent; DPS read `focusTarget`; autonomous groups get hazards without a human master.

Incremental path: (1) roles and healer selection fix (issue #35 remainder); (2) hazards + avoid-aoe for autonomous
groups; (3) deficit-based heal target; (4) interrupt importance table; (5) per-boss phase machines for Deadmines.
Each step ships behind a config flag, default off, and is gated by a Crucible A/B on the competence scenarios.
