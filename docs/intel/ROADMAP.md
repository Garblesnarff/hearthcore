# INTEL roadmap: staged, measurable

Every stage ends with a Crucible measurement. A stage is DONE only when its gate is met on a native run. Unit tests alone never close a stage.

| Stage | Work | Gate (metric) | Evidence now |
|---|---|---|---|
| 0 | Resolve overlay base and gap-fill (`HEARTHCORE-GAPFILL`); native build of the installed server | native compile and link pass | NOT DONE (Acer handoff) |
| 1 | Emit competence events (`COMPETENCE_EVENTS.md`), default off | events appear in a native run | NOT DONE |
| 2 | Baseline: run the 10 class scenarios and 4 `bb-*` scenarios with Blackboard OFF, 3 seeds each | record pass rate, `tick_p99_ms` | definitions only |
| 3 | Wire the blackboard publisher and interrupt dedup behind `AiPlayerbot.Companion.Blackboard.Enable` | `bb-interrupt-dedup`: `interrupt_duplicate` = 0 and `dangerous_cast_completed` = 0, ON beats OFF | NOT DONE |
| 4 | Heal triage adapter | `bb-heal-triage`: `healer_idle_with_injured_ally` absent; `heal_duplicate_target` at most 2 | NOT DONE |
| 5 | Focus fire and damage stop | `bb-focus-fire`: `overkill_cast` at most 4 | NOT DONE |
| 6 | Hazard and spread for bot-only groups | `bb-hazard-spread`: `hazard_damage_taken` at most 1 | NOT DONE |
| 7 | Scale test 50 / 100 / 200 bots (Atlas lane), blackboard ON and OFF | `tick_p99_ms` at or under 45; no regression vs OFF | NOT DONE |
| 8 | Owner decision: default-on for coop groups | all gates above met on 3 seeds | owner call |

Rules: one config flag per stage, default off. Any gate fail keeps the flag off. A hypothesis that a stage lowers
CPU stays a HYPOTHESIS until stage 7 data exists. The header must be copied to the Acer before stage 3.
