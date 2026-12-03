# Adaptive decision scheduling (prototype, shadow only)

**BLUF:** `CompanionSchedPolicy.h` decides only "run strategy/trigger re-evaluation now, or skip". Execution (movement, casts, auras, world updates) is never throttled: `Decision::runExecution` is a compile-time `true`. It is **not wired into any bot**. Savings are a HYPOTHESIS. Evidence: unit tests + exhaustive state enumeration (synthetic), no native data.

## Policy
Per-activity minimum interval (ms): Combat 0, DungeonRaid 0, HostileExploration 250, Questing 500, SafeTravel 1000, Gathering 500, Crafting 1000, Fishing 1500, Resting 2000, Idle 2000. These are proposals for measurement, not tuned.
Overrides: in combat, interval <= Combat interval; hostile within aggro or human master nearby, interval <= 250 ms; for 3 s after an urgent event, interval 0; global stale cap 2500 ms; unknown activity value fails safe to 0.
Wake events (damage, engage, threat, spell complete, movement complete, target change, group command, owner invite, danger, resource, interrupt) force immediate evaluation.

## Proven (synthetic, `tests/native/atlas_sched_test.cpp`)
- Over 105,456 enumerated states: execution always runs; interval never exceeds the stale cap; any wake event forces evaluation; combat and alert states never exceed their caps.
- Simulation: event reaction is within one tick; visible hostile within alertCap+tick; silent change within staleCap+tick.
These show the policy is internally safe. They do **not** show gameplay is unchanged.

## Relation to upstream
Upstream already has `nextAICheckDelay`/`ReactDelay`, `AllowActivity` (4.5-5 s cache), `minimal` mode (relevance >= 100) and a combat-change wakeup (`PlayerbotAI.cpp:4778`, `Engine.cpp:143`). The prototype is a finer, activity-aware layer. Shadow mode answers: of the evaluations that happen today, how many would this policy skip? That is an upper bound on avoidable work, per activity.

## Plan
0. **Status: Deferred.** No call site exists. Do not wire it before the instrumentation and equivalence gates in `EXPERIMENTS_V2.md` / `EQUIVALENCE.md` pass.
1. Shadow (follow-up, needs upstream hook): call `ShadowBot::Observe` once per `DoNextAction`; log counters in the existing Playerbots log.
2. Compare skip fraction per activity. If low in combat and high when idle/travel, proceed.
3. Behind a config switch, enable for one safe activity (e.g. Resting). Run the A/B protocol before/after; require the quality guard to hold (non-inferiority margin 10%).
4. Never extend to combat without real-gameplay evidence.
