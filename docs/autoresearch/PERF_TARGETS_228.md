# Companion performance targets (#49, #228): step 1 plan

Status: plan only. No server change, no SQL write, no build, no edit outside this repo.
Evidence levels used below:

- **Measured**: wall-clock durations from existing native log lines, read-only, uncontrolled host. Not a profile.
- **Source**: read from the code at the cited file:line. Not run.
- **Hypothesis**: plausible but not measured. Needs a sub-timer before any change.

## 1. Baseline (tool status)

| Check | Result | Level |
|---|---|---|
| AutoResearch unit tests (`python3 -m unittest discover -s tests -p 'test_autoresearch_*'`), branch `claude/lucid-planck-kf860k-autoresearch` | 79 run, OK | unit test |
| `python3 -m hearthcore.autoresearch verify-ledger` (blackboard) | ok, 0 problems | ledger check |
| `python3 -m hearthcore.autoresearch report` (blackboard) | 22 entries, head `4ad784c1…5500f2`; ACCEPTED 1, INCONCLUSIVE 5, INVALID_EQUIVALENCE 3, REJECTED 6, REJECTED_TAMPER 5 | matches PR #218 body |
| Atlas `hearthcore.atlas slowlog` on the same window (see section 2) | parses 291 tick and 36 duty lines; phase sums match the streaming count exactly | cross-check |
| Full hearthcore suite (`python3 -m unittest discover -s tests`) | run before commit (see PR) | unit test |
| `ops/sync-monorepo.sh --scan-only` | 0 leaks | scan |

Not done in step 1: no AutoResearch loop run, no benchmark run, no full 730-test AutoResearch suite. The 730-test figure came from the old combined branch and is not valid on master; see `PILOT_RESULTS.md` for the measured count.

## 2. Measured costs

Source: the installed server's `Playerbots.log`, read-only, streamed.

- Window: 2026-12-01 00:00 to 2026-12-05 11:01 (end of log at analysis time).
- Exclusion: 10 minutes after each server start. Starts were marked by the line `PlayerbotWorldThreadProcessor initialized`: 33 starts in the window.
- Wall-clock, so it includes contention from anything else on the host. No CPU, memory or IO was sampled at the time of the events. Builds in the window were not checked. Events cluster in a few hours (for example 2026-12-03 07:xx has 48 SlowTickBot lines), so treat these figures as one uncontrolled sample.
- Censored: `SlowTickBot` and `SlowDuty` are logged only at >= 200 ms. The numbers describe the slow tail, not the average tick.

### 2.1 Per tag

| Tag | Lines used | Excluded | Median | p95 | Max | >= 1 s | Sum |
|---|---|---|---|---|---|---|---|
| SlowTickBot | 291 | 8 | 700 ms | 6.13 s | 20.2 s | 119 | 462.2 s |
| SlowDoNext | 1021 | 34 | 630 ms | 5.40 s | 22.3 s | 366 | 1435.6 s |
| SlowBot | 859 | 30 | 1.52 s | 7.80 s | 25.4 s | 572 | 2124.4 s |

The three tags overlap in what they time, so their sums are not additive.

### 2.2 SlowTickBot by phase (291 lines)

| Phase | Sum | Share of slow-tick time | Lines with > 0 | Median | p95 | Max |
|---|---|---|---|---|---|---|
| duty | 361.8 s | 78.3% | 239 | 464 ms | 5.16 s | 20.2 s |
| quest | 56.0 s | 12.1% | 65 | 0 | 890 ms | 7.4 s |
| lease | 39.1 s | 8.5% | 31 | 0 | 578 ms | 6.1 s |
| combat | 5.3 s | 1.1% | 5 | 0 | 0 | 2.1 s |

### 2.3 Sub-steps where the log gives one

- **Duty, `[SlowDuty]`** (36 lines, 47.1 s, censored at 200 ms): fish 30.8 s (65%, max 6.3 s), craft 15.7 s (33%, max 4.8 s), gather 0.6 s (1%). These lines cover only 13% of the 361.8 s duty phase. The other duty candidates are not split by the log.
- **SlowBot**: the `doNext=` field is 0 on every line in the window, so only the `tickBot=` part is usable (550 s of 2124 s). Not attributable further.
- **SlowDoNext**: the `action=` trace is empty on 1002 of 1021 lines. Not attributable.
- The `SlowDoNext` and `SlowBot` emitters are not in `mod-playerbots-companions/src`. They are in the native patch (`native-patches/mod-playerbots/`), so they are a different code state from this tree. Check that before naming a target from them.

### 2.4 Comparison with #49 (not a trend)

| | #49 (2026-11-22 to 11-30, steady) | This window (2026-12-01 to 12-05) |
|---|---|---|
| SlowTickBot events | 268 | 291 |
| Median / p95 / max | 603 ms / 5.9 s / 26.3 s | 700 ms / 6.1 s / 20.2 s |
| Phase shares duty / quest / lease / combat | 50% / 25% / 24% / ~0% | 78% / 12% / 8.5% / 1.1% |

The windows differ and #49's included builds, so the phase-share shift is not explained by this data. The #49 ranking (duty first) holds in both samples. The sub-step split in 2.3 is the only new part.

## 3. Targets (ranked by measured share)

### T1. Duty phase, fish evaluator (78% of slow-tick time; fish is 65% of logged duty sub-time)

- `mod-playerbots-companions/src/Bot/CompanionDuty.cpp:1368` `CompanionDuty::Evaluate`, timers at 1657-1664, `[SlowDuty]` at 1664.
- `mod-playerbots-companions/src/Bot/CompanionCraft.cpp:2158` `EvaluateFish`. Hole loop at 2239. Per-hole predicate at 2261-2264: `IsZoneTooDangerous`, `CompanionTransport::NeedsLegs`, `IsPathTooDangerous`. Fallback `FindWaterRadial` at 2309.
- Skill-to-catch-chance arithmetic at 2290-2296 is pure.
- Category: **c** for the per-hole predicate (zone, path and liquid lookups). **b** for the winner choice and the chance arithmetic, which could be extracted. The code comment at 2234 says an earlier change already cut `IsPathTooDangerous`/`NeedsLegs` calls, so the remaining cost is partly known.

### T2. Quest phase (12%)

- `mod-playerbots-companions/src/Bot/CompanionQuest.cpp:2786` `CompanionQuest::Evaluate`. Route planning at 2948 and 3263 (`RoutePlanner` class at 789). `QuestValue` calls at 2990, 3053, 3240.
- `QuestValue` at 1619 mixes engine reads (bag slots, item and quest templates, reputation rank) with pure reward scoring. The pure part is `CompanionQuestRewardLogic::EvaluateQuestRewardUtility` (`CompanionQuestRewardLogic.h:118`, called at `CompanionQuest.cpp:1835`) and already has tests (`tests/test_issue50_quest_reward_utility.py`).
- Category: **c** for route planning and reads. **a** for the reward scoring, but its share of the quest phase is not measured.

### T3. Lease phase (8.5%)

- `mod-playerbots-companions/src/Bot/CompanionLease.cpp:647` `CompanionLease::Tick`. `gLeaseMutex` is taken at 661, before the decision logic.
- Decision logic is pure and tested: `CompanionLeaseLogic.h` (`tests/test_issue29_lease_lifecycle.py`).
- Category: **c** (hypothesis). The log cannot separate lock wait from logic time. If the cost is lock wait, AutoResearch cannot see it, because its benchmark is single-threaded.

## 4. Proposed first AutoResearch program

No program is ready to run. Two steps come first.

**Step 0 (not AutoResearch; a native change that needs owner review and staging).** Add sub-timers, which the logs do not give today:

1. In `EvaluateFish`: time the hole predicate separately from the winner choice.
2. In `CompanionQuest::Evaluate`: time `RoutePlanner::Plan` separately from `QuestValue`.
3. In `CompanionLease::Tick`: time the wait for `gLeaseMutex` separately from the body.

Without these, T2 and T3 have no measured pure share, and the first program would be chosen blind.

**Program 1 (candidate, after step 0): fish hole selection, `CompanionFishSelectionLogic.h` (new).**

- Extract the winner choice from `EvaluateFish` (2239-2265) into a pure header. Inputs are plain structs with precomputed facts (distance, zone-danger flag, legs flag, path-danger flag). The engine layer computes the facts and passes them in.
- The loop evaluates facts lazily in distance order and stops at the first valid hole. This reduces engine calls.
- **Behaviour oracle**: the new selection returns the same hole as the current predicate loop for every input in a seeded corpus. Build the corpus from synthetic hole sets, with the expected winner computed by the current loop logic. Use the existing C++ harness style from `tests/test_issue50_quest_reward_utility.py` (`g++ -Wall -Wextra -Werror`).
- **Benchmark workload**: seeded synthetic hole lists of 50, 200 and 500 entries. The primary metric is deterministic: predicate calls per selection and winner equality. Wall-clock ns per call is secondary, because it is noisy on a shared host.
- **Ceiling**: the predicate calls are engine lookups that stay outside the header. A pure-side change can only reduce how many of them are made. The achievable reduction is not measured. Do not claim a server-side gain from the microbenchmark alone.
- Acceptance follows the AutoResearch protocol: ABBA against an A/A noise floor, holdout, and a ledger entry for every attempt, including failures.

If step 0 shows the quest or lease phase is dominated by something else, reorder: the reward-scoring header T2 is the ready-made alternative (header, tests and wiring already exist).

## 5. Not suitable for AutoResearch (category c)

- Fish predicates and lookups: `IsZoneTooDangerous`, `CompanionTransport::NeedsLegs`, `IsPathTooDangerous`, `CachedZoneAt`, `FindWaterRadial` (`CompanionCraft.cpp:2261-2264`, `2309`). Map, path and liquid engine reads.
- Route planning: `RoutePlanner::Plan` (`CompanionQuest.cpp:789`; calls at `2948`, `3263`). Pathfinding.
- Guild bank refresh: `CharacterDatabase.Query` in `CompanionDuty::UpdateWorld` (`CompanionDuty.cpp:2138`, `2150`). SQL. The read path `BankSnapshot` (`2184`) is a mutex-guarded cache copy.
- Lease lock contention (`CompanionLease.cpp:661`). Concurrency. A single-threaded benchmark cannot see it.
- Startup and reload SQL probes (`information_schema` checks noted in #49). Not in the measured top three; SQL, so out of scope here.

## 6. What was not done

- No server change, no docker command, no SQL write, no edit under the AzerothCore tree. The log was read only.
- No new instrumentation; sub-timers are step 0 and need owner review.
- No AutoResearch benchmark or loop was run.
- Host contention was not sampled at event time.
