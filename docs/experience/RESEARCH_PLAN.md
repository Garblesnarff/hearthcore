# Collective experiential learning and transferable bot intelligence

**Status:** research campaign, December 8, 2026. Offline prototype only. Nothing in this campaign is wired into the worldserver, has a config key, or runs on the Acer. No production behaviour changes.

**BLUF.**

1. The hand-authored dungeon knowledge on master covers 2 of 92 supported dungeons:
   - Routes exist only for Stockade (map 34, 4 waypoints) and Deadmines (map 36, 11 waypoints): `CompanionCoopLifecycleLogic.h:91-126`.
   - The other 90 dungeons get no route at all.
   - Levers (`CompanionBotMgr.cpp:2053-2056`) and the cannon (`:2105-2153`) are Deadmines-only.
   - The learning target with the most value is therefore *routes and procedures for dungeons nobody wrote by hand*. Tuning Deadmines further is not it.
2. Every piece of learned state in the native module today lives in process memory and is lost on restart:
   - unreachable targets: 120 s
   - wipes: 30 min
   - danger history: 10 min
   - lifecycle waypoint index
   
   No positional or route knowledge survives. Section 2 lists the evidence.
3. This PR adds an offline pipeline that reuses existing infrastructure. It contains:
   - extraction from existing log formats;
   - a knowledge ledger with provenance, confidence, expiry, contradiction and quarantine;
   - a topological map builder;
   - failure classification with bounded recovery;
   - a priors file exporter;
   - a pure, default-off C++ header that reads the file and fails closed.
4. Synthetic experiments (n = 120 paired cases per arm) show these results. All numbers are after the review fixes in §13.
   - **Cross-party, same dungeon:** experience-informed parties finish 193 s faster than naive (95% CI −235 to −151 s). Unreachable attempts drop from 0.32 to 0.01 per run.
   - **Cross-dungeon:** on held-out dungeons, only general tactical knowledge transfers (+41 points completion). A fixed "always careful" heuristic does better (+43 points), at +89 s. This negative result stands.
   - **Generalization vs memorization:** a route-replaying memorizer drops to 37% completion on held-out dungeons (naive: 53%). The learner does not drop.
   - **Tactics (§14, pre-registered):** the table learner matches a strong fixed heuristic on all four test sets but does not beat it. The k-NN learner is inconclusive on unseen party compositions. The only superiority result does not transfer.
5. **Synthetic results are not gameplay evidence.** The simulator encodes my assumptions. The first native result must come from recorded Deadmines/RFC evidence (roadmap R2). Two small telemetry additions are needed first (section 6).

## 0. Evidence labels

| Label | Meaning |
|---|---|
| SRC | Read in source at master `ea00dc0`. |
| SYNTHETIC | Produced by `hearthcore/experience/sim.py`. Validates pipeline, controls and tests only. |
| NATIVE | Measured on a real worldserver. **None in this document.** Results quoted from #256 are labelled with their opportunity id. |
| PLANNED | Proposed, not done. |

## 1. Research question and success criteria

**Question.** Can experience from one party measurably improve later parties, across party compositions and across dungeons, without human-authored dungeon-specific corrections, at negligible runtime cost on the Acer?

**What counts as success (native, staging only):**
- **(a) Same dungeon:** a route learned from parties A,B is used by party C with a different composition, on a dungeon with no hand-authored route. C is non-inferior on completion and better on time or stalls. Use Crucible `noninferiority`, at least 6 runs per arm, predeclared margins.
- **(b) Route recovery:** routes learned for Deadmines and Stockade land within the native arrival radius (14 yd) of the hand-authored boss waypoints. This is a held-out check, because the learner never reads the hand-authored table.
- **(c) Safety:** shuffled, stale and poisoned priors never make a party worse than naive beyond a predeclared margin, and they are dropped within the circuit-breaker budget.

A single clear, a merged PR or a compiled header is not success.

## 2. What exists today (grounded)

### 2.1 Hand-authored, dungeon-specific knowledge (SRC)

| Knowledge | Where | Coverage |
|---|---|---|
| Waypoint routes (boss and corridor points) | `CompanionCoopLifecycleLogic.h:91-126` `LookupDungeonRoute` | Map 34 (4 waypoints), map 36 (11 waypoints: 7 bosses, plus Foundry Door, Ramp, Gunpowder, Cannon). Any other map returns `nullptr`. |
| Final boss per dungeon | `CompanionLfgBridgeLogic.h:100+` `SupportedDungeonTable` | 92 dungeons. Final boss only, no waypoints. |
| Lever allowlist | `CompanionBotMgr.cpp:2053-2056` | 101831, 101832, 101834 (Deadmines only). Unlocked doors open anywhere within 15 yd. |
| Gunpowder → Cannon | `CompanionBotMgr.cpp:2105-2153` | `GetMapId()==36` only. |
| Z-aware pull scoring, waypoint backtrack penalty | `CompanionPullReadinessLogic.h:565`, `CompanionTankPullLogic.h:177-191` | Generic, not per dungeon. |

RFC (map 389) completed in Opp #53 (NATIVE, #256) with **no** route. The tank pulled visible mobs until the final boss died. So "no route" does not mean "cannot finish", but RFC is small. For larger dungeons with branches, the 600 s no-progress watchdog is the likely failure mode (PLANNED to verify).

### 2.2 Learned state that exists natively (SRC)

| State | Storage | Lifetime |
|---|---|---|
| `gUnreachable` (tank, target) | memory | 120 s block |
| `gWipes` per instance | memory | 30 s pause; forgotten after 1800 s |
| Lifecycle controller (waypoint index, kills, wipes) | memory | per opportunity |
| `DangerHistory` per (map, zone) | memory | 600 s |
| Gather node claims | memory | 600 s |
| `companion_events`, `companion_opportunities`, `companion_relationships.wipes` | MySQL | persistent, with **no position** |

### 2.3 Evidence channels an offline learner can read

- **Playerbots.log on master.** `hearthcore/experience/extract.py` parses these, and its tests use the exact format strings:
  - `lead decision ... pos=(x,y,z)`: throttled to one line per 15 s per bot.
  - `opened unlocked dungeon door/lever '{}' (entry {})`
  - `pull target {} unreachable, set aside for {} s`: has no target position.
  - `wipe in instance {}`
  - `defeated final boss {} (entry {}) on map {}`: final boss only.
  - `Opportunity #{} finalized as '{}' ({})`
- **`live_positions.json`.** Sampled every 3 s by the #214 draft sampler (`ops/crucible/sample-live-positions.sh`). It has no instance id.
- **#213 draft telemetry.** Includes `dungeon_entered` (map, instance), `boss_killed` (entry), `tank_pull`, `nav_failure` and `stuck_detected`. **No event carries x/y/z** (`CompanionTelemetryLogic.h`, #213).

**Two findings constrain native learning:**

1. **15 s log positions are too sparse for topology.** At about 7 yd/s, consecutive samples are about 100 yd apart, so no traversal edge can be inferred. `tests/test_experience.py::test_log_positions_are_too_sparse_for_topology` checks this. The 3 s sampler is required.
2. **Non-final boss kills have no position anywhere.** `companion_events.boss_kill` has a guid and zone; #213 `boss_killed` has an entry. Landmark learning needs the kill position. The workaround is to join the kill time to the nearest 3 s tank sample, which carries the time-window attribution caveat from `docs/crucible/NATIVE_MAPPING_228.md`.

## 3. Architecture: reuse, not parallel infrastructure

```
 evidence (existing)                    offline (this PR)                         native (future, gated)
 ─────────────────────                  ─────────────────────────────             ──────────────────────────
 Playerbots.log  ─┐                     extract.py  ─► traces                     priors.txt (reload, off world thread)
 live_positions ──┼─► Crucible capture  topo.py     ─► site observations    ──►   CompanionExperienceLogic.h
 #213 telemetry ──┘   (#214 identity)   sim.learn   ─► tactical observations      ChooseRoute / IsBlockedLeg /
                                        ledger.py   ─► promote/quarantine         AttemptGuard (default OFF)
                                        export.py   ─► priors.txt
 experiments:  Crucible scenario + arms + compare.noninferiority (#213), Atlas bootstrap/verdicts (#215)
```

**Reuse decisions:**

- **Attempt identity and contamination checks.**
  - Use #214's identity contract (`hearthcore/crucible/identity.py`) and its adversarial capture tests.
  - A trace from a capture that #214 marks INVALID must not reach the ledger.
  - The ledger's `source` field is the Crucible attempt id.
- **Experiments.**
  - Naive vs experienced arms are two Crucible profiles on one scenario file (`compare_runs` refuses mismatched `scenario_sha256`).
  - Statistics come from `compare.noninferiority` with predeclared margins, at least 6 runs per arm.
  - `experiment.py` uses a tiny paired bootstrap only because #213 and #215 are not on master. When they land, replace it with `compare.py` / `atlas/stats.py`; do not keep both.
- **Python→C++ transport.** Follow the bounded, expiring, revisioned pattern that `companion_weight_overrides` already uses (`bridge.py:1766-1791` writer; `CompanionBrain.cpp:1092-1127` reader: table probe, expiry, clamp twice).
  - For the prototype, a versioned text file is simpler to audit and to fuzz than a new MySQL table.
  - The file is read once per reload.
  - A MySQL table is a later choice for the owner.
- **Storage home.** `docs/PERSISTENT_MEMORY.md` §7 already defines "practical knowledge: route works … confidence and applicability … invalidate on relevant change". The ledger is meant to become that table, not a second memory system. Ledger semantics follow the document:
  - neutral influence when knowledge is missing or stale (§7, line 129);
  - lazy decay, never computed per tick (line 132);
  - time offline does not erase practical knowledge (line 19). See section 4.3.
- **Tactical priors.**
  - The #212 blackboard already accepts `EncounterRule[]`, `EnemyObs.priorityOverride` and `wantCc`, with a comment saying they "may come from an offline file" (`CompanionPartyBlackboardLogic.h:31`).
  - Learned pull-risk statistics should enter through that input, in shadow mode, once the blackboard adapter exists.
  - No second tactical engine.

## 4. Knowledge model

### 4.1 Kinds of knowledge and what can transfer

| Kind | Key | Example | Transfers across parties | Across compositions | Across dungeons |
|---|---|---|---|---|---|
| Landmark | (map, kind, entry, cell) | boss 644 killed at cell C | yes | yes | **no** (map-keyed by design) |
| Traversal edge | (map, cellA, cellB) | tank walked A→B | yes | yes | no |
| Blocked edge | (map, cellA, cellB) | A→B unreachable in ≥6 attempts | yes | yes (movement is not role-specific) | no |
| Procedure | (map, door, lever) | lever 101832 used before door | yes | yes | no |
| Tactical statistic | (pull_unsafe, threat/power bucket) | wipe rate of normal pulls at bucket 11 | yes | **yes** (power-normalized) | **yes** |
| Failure → recovery | failure class | `nav_unreachable` → mark edge, replan, budget 2 | n/a (fixed table) | n/a | n/a |

Site knowledge is *meant* to be dungeon-specific: the same coordinates mean nothing elsewhere. What transfers across dungeons is (1) the pipeline that learns a route from a few attempts in any dungeon, and (2) power-normalized tactical statistics. The held-out design tests both separately (section 5).

### 4.2 Ledger rules (`hearthcore/experience/ledger.py`)

- **Provenance.** Every observation carries the attempt id. A record keeps per-source support and contradiction with timestamps.
- **Confidence is a lower bound.**
  - The confidence value is the one-sided 95% Wilson lower bound on the support proportion.
  - A claim is promoted only when (a) the bound is at least 0.65 and (b) at least 3 distinct attempts support it.
  - In practice this takes **6 clean independent attempts**, because 5 give a bound of 0.649. The test `test_five_clean_sources_are_not_enough` pins this.
- **Anti-poisoning.**
  - Each attempt contributes at most 1 unit of evidence per claim. Repeating an observation 500 times from one attempt still counts as 1.
  - A payload (position, rank) is the **median over sources**, one vote per source. Flooding or replaying cannot move it.
  - Rank counts distinct landmarks only. The independent review showed that the first draft let one trace with 2,000 duplicate events reverse a promoted route. Pinned by `PoisoningRegressionTests`.
  - One party, or one buggy or malicious capture, cannot promote anything. Three colluding sources cannot either (A1b).
  - **Six colluding sources can** (A1c). This is the designed boundary, not a hidden one. The defence beyond it is provenance: only captures certified by Crucible #214 may become sources, plus the per-attempt circuit breaker.
- **Recency weighting, not forgetting.**
  - A 14-day half-life changes the support proportion: a new contradiction outweighs old support.
  - It does not change the sample size, so a dungeon that is rarely run keeps its confidence.
  - Knowledge expires when nobody has observed it for 60 days.
  - The first draft let decay shrink the sample size. Its own test showed a 6-run claim becoming unusable after about 10 days. This was fixed and pinned by `test_old_unrefreshed_claim_keeps_confidence_until_expiry`.
- **Contradiction.**
  - A landmark seen at a new place adds evidence *against* the old place. It never averages the two positions: an early draft did, and that defect is pinned by `test_moved_landmark_is_contradiction_not_average`.
  - Two recent contradicting sources that outnumber recent support **quarantine** a claim that was ever promoted.
  - Leaving quarantine takes at least 3 fresh supporting sources that outnumber the contradiction 2:1.
- **Unknown means stock.** `usable()` and `rate()` return `None` when a claim is missing, too young, expired, quarantined or low-confidence. Callers fall back to stock behaviour, never to a default value. This is the QA playbook rule "unknown is None, never 0".

### 4.3 Runtime decisions (`CompanionExperienceLogic.h`, pure, not wired)

- **`ChooseRoute`.**
  - A hand-authored route always wins.
  - A learned route is used only when all of these hold: the feature is enabled (default **off**), the map has no hand-authored route, the priors are unexpired, every waypoint has confidence of at least 0.65, there are at least 2 waypoints, and at least 6 sources support them.
  - Otherwise there is no route, which is today's behaviour.
- **`IsBlockedLeg`.** An exact, **directed** cell-pair lookup (schema 2, finding F3), over at most 256 edges for one map.
  - An early draft exported the *endpoints* of blocked edges as blocked cells. That would have blocked real rooms. It was corrected before any test ran.
- **`AttemptGuard`.**
  - After 2 contradictions in one attempt, the attempt stops using priors. A contradiction is an unreachable leg, a landmark not found, or 8 prior-guided moves without progress.
  - The guard is per attempt and never shared.
- **`PriorsStore`.** The loader parses into a new heap table, freezes it as `shared_ptr<PriorsTable const>`, and publishes it under a mutex. A reader takes one snapshot per attempt (`Decide` returns the snapshot with the choice), so the table lives as long as any reader holds it, across any number of reloads. A failed reload publishes nothing and keeps the last good table, which still carries its own expiry. To switch priors off, use the config flag, not a broken file. Review finding F1 replaced the first-draft double buffer; see §13.
- **`ParsePriors`.**
  - Fail-closed: any malformed, non-finite, exponent, out-of-range, over-capacity, duplicate, truncated (no `END`), CRLF, embedded-NUL, self-edge or trailing-garbage line rejects the whole file.
  - The exporter drops records the reader would reject: coordinates beyond ±20,000, map ids above 100,000, entries above 2^32 and self-edges. One bad record therefore cannot void the whole file.
  - Locale-independent number parsing, bounded line length.
  - Fills a caller-owned table of about 110 KB in place, so there is no large stack temporary.
  - Tested with 20 targeted adversarial files and 20,000 byte-mutation fuzz cases under ASan/UBSan.
- **Cost.** No model call and no allocation on use. `ChooseRoute` is O(16 maps); `IsBlockedLeg` is O(≤256). Parsing happens once per reload. This is compatible with the Acer: no new thread and no per-tick SQL.

### 4.4 Failure classification and bounded recovery (`failures.py`)

The classes come from master's log lines and lifecycle `outcome_reason` strings.

| Class | Evidence | Recovery primitive | Budget | Then |
|---|---|---|---|---|
| `nav_unreachable` | `pull target ... unreachable` | mark edge blocked, replan | 2 | stock navigation |
| `stall_no_progress` | `run_stalled`, 8 idle prior moves | drop the current prior leg, explore | 1 (30 s backoff) | lifecycle watchdog |
| `wipe_oversized_pull` | wipe with ≥4 attackers (`braked ... attackers=`) | careful pull on next similar pack | 2 (30 s) | lifecycle wipe limit |
| `wipe_boss` / `wipe_unclassified` | wipe on boss / other | full rest, retry | 1 (60 s) | lifecycle wipe limit |
| `progress_blocked_door` | locked door | seek known lever, else explore | 1 | stock navigation |
| `prior_contradicted` | landmark missing | disable priors for the attempt | 1 | stock navigation |
| `entry_timeout`, `combat_stuck` | lifecycle / unstuck | existing native handling | 0 | existing watchdog |

No primitive teleports, skips an encounter or changes loot; a test asserts no primitive name contains `teleport`.

## 5. Offline experiments (SYNTHETIC)

To reproduce, run `python3 -m hearthcore.experience --out experiments/experience/results-synthetic.json`. It takes about 11 s on one core, uses the Python 3.11+ stdlib only, and is deterministic.

The output manifest records the code sha256 and the git head.

### 5.1 Design

**Simulator.**
- Procedural dungeons: a spine of 9–12 rooms, 3–4 bosses, side branches, a lever-locked door, and 2–4 "shortcut" edges that are close in straight-line distance but unreachable.
- Wipe probability is logistic in pack threat divided by party power.
- A careful pull costs 20 s and cuts threat by 38%.
- Lifecycle limits mirror the native controller: >3 wipes aborts, as does 600 s without progress.

**Splits.**
- **Training:** maps 101–106 with compositions `std` and `low`, 8 attempts per map.
- **Online learning:** each party uses what the earlier parties recorded.
- **E1:** seen maps with **unseen** compositions (`two_heal`, `no_healer`).
- **E2:** **held-out** maps 201–206 with unseen compositions.
- Each test has 10 seeds × 6 maps × 2 compositions = 120 paired cases per arm.

**Pairing.** Each test case uses one fight-roll seed for all arms. The rolls stay aligned only while the arms take the same path, so pairing reduces luck but does not remove it.

**Arms.**
- `naive`
- `experienced` (site + tactical)
- `site_only`
- `general_only`
- `always_careful`: a fixed hand-written heuristic with no learning, added after the shuffled control exposed the confound below.

**Controls.**
- **N1 shuffled evidence:** identical records, with keys permuted. Site knowledge moves to another map (a derangement) and tactical statistics move to another bucket.
- **N2 memorizer:** replays the room sequence of a training run.
- **A1 / A1b:** poisoning by 1 and by 3 coordinated sources (fake landmarks, fake edges, "every pull is safe").
- **A2 stale:** the dungeon layout changes under the same map id, with learning left on.
- **A3:** one lucky run.

### 5.2 Results (SYNTHETIC, n = 120 paired, 95% bootstrap CI of paired difference vs naive; rerun after §13 fixes)

| Test | Arm | Completion | Δ completion | Time (s) | Δ time (s) | Unreachable / run |
|---|---|---:|---|---:|---|---:|
| E1 seen maps, unseen comps | naive | 0.59 | — | 928 | — | 0.32 |
| | always_careful | 0.99 | +0.40 [0.31, 0.49] | 961 | +33 [−4, +69] | 0.33 |
| | site_only | 0.58 | −0.01 [−0.08, +0.06] | 836 | **−92 [−132, −56]** | 0.03 |
| | general_only | 0.98 | +0.38 [0.30, 0.48] | 892 | −36 [−74, +2] | 0.33 |
| | **experienced** | 0.98 | +0.38 [0.29, 0.48] | **735** | **−193 [−235, −151]** | **0.01** |
| E2 held-out maps | naive | 0.53 | — | 886 | — | 0.17 |
| | **always_careful** | **0.96** | **+0.43 [0.34, 0.52]** | 975 | +89 [+49, +128] | 0.17 |
| | experienced (= general_only) | 0.93 | +0.41 [0.32, 0.49] | 886 | +1 [−37, +36] | 0.17 |
| N1 shuffled | shuffled | 0.64 | +0.05 [0.02, 0.09] | 1026 | **+98 [+71, +127]** | 0.33 |
| N2 memorizer | seen / held-out | 0.58 / **0.37** | | 836 / 824 | | |

**Adversarial and stale cases:**
- **A1 (one poisoning source):** 0 fake landmarks promoted. Completion is identical to the clean ledger.
- **A1b (three colluding sources):** 0 fake landmarks promoted. The fake "all safe" statistics dilute the real ones: completion 0.87 vs 0.98 clean, still above naive at 0.59 (rerun after review cycle 2; it was 0.90 before the rate fix). This sets the bound on what a minority of colluding sources can do.
- **A1c (six colluding sources):** 36 fake landmarks promoted. With the runtime-view consumer (F5) the fake waypoints are now walked to, `AttemptGuard` trips after 1.8 failures on average, and the party falls slightly **below** naive: completion 0.575 vs 0.59, −0.02 [−0.04, 0.00], +31 s. The circuit breaker bounds the harm; it does not remove it. This replaces the earlier "exactly naive" result, which came from the simulator silently ignoring priors.
- **A2 (stale):** on the first attempt after the change, the old landmarks lose confidence and the guard stops priors after 2 failures. That attempt still completes, at 960 s vs 1105 s naive, helped by tactical knowledge. The new layout is usable from attempt 6, and 2 old places are quarantined at attempt 8. No attempt in the series completed worse than naive.
- **A3 (one lucky run):** 112 candidate records, 0 promoted, no route. This is a check of the policy constant (`min_sources`), not an empirical control.
- **Learning curve (training):** unreachable attempts stay at 0.33 per run for parties 1–6, then drop to 0 from party 7, when the blocked-edge evidence crosses the 6-source promotion bar.

### 5.3 What these results mean, and what they do not

- **The pipeline transfers site knowledge across parties and compositions as designed.** The gain is time and stalls, not completion: `site_only` has a completion CI of [−0.08, +0.06], so non-inferiority is not shown at a 0.05 margin. In the simulator, completion is set by fight risk, not navigation.
- **The learned tactical rule is beaten by a fixed heuristic on held-out dungeons.** It is deliberately conservative:
  - It acts only on buckets with at least 6 sources and a proven lower bound.
  - Unseen compositions land in unseen buckets, so they fall back to stock.
  - "Learned" is not automatically better than "sensible default". Native tactical work must include a fixed-heuristic arm, and the learned rule should *adjust* a default instead of replacing stock.
- **The shuffled control is not perfectly null.** It shows +5 points completion with +98 s time. Any bias toward careful pulls helps in this simulator. The control measures that confound, and the learner's +38 points is well above it. A native experiment needs the same control.
- **Memorization and generalization are distinguishable.** The memorizer is near naive on seen dungeons and collapses on held-out ones; the learner holds up. The same probe is designed for native use (section 7).
- **None of this says anything about real Deadmines, RFC, the Acer or bots.** The simulator's numbers (speeds, wipe logistic, careful-pull factor) are assumptions.

## 6. Minimal telemetry additions needed for native learning (PLANNED, ask to Neon / #213)

All additions are default-off and attempt-scoped. There are **eight asks in total**: items 1–4 here and items 5–8 in §16. §16 also gives the buildable detail (event, fields, types, code location) for each one.

1. **Position on `boss_killed`** for every boss, not only the final one. Either add nullable `x, y, z` FLOAT columns to `companion_telemetry_events` in migration 004 before it merges, or encode `x,y,z` in `detail` (varchar96). Columns are preferred: they are typed and need no parser.
2. **Instance id (and z) in the 3 s position snapshot**, so position samples are attempt-scoped instead of time-window-scoped. Detail in §16.
3. **Target position on `nav_failure` / `pull target … unreachable`**, so a blocked edge is (tank cell → target cell), not just the tank's cell. Detail in §16.
4. **When priors are wired (R3):** `prior_used`, `prior_failed`, `prior_disabled`. These close the loop for contradiction learning. Field types in §16.

## 7. Native experiment designs (PLANNED, staging only, Crucible-scored)

All of these:
- run on isolated staging with one worldserver;
- are scored with Crucible `noninferiority` with predeclared margins, at least 6 runs per arm;
- record human/GM intervention as INVALID;
- run only after the #214 identity contract certifies captures.

| ID | Question | Design | Held-out property | Controls |
|---|---|---|---|---|
| X1 route recovery | Does extraction recover real routes? | Learn Deadmines and Stockade routes from ≥6 recorded attempts (existing runs). Grade with `RouteDisagreement` against `LookupDungeonRoute`. Pass if every boss is learned within 14 yd. | The learner never reads the hand-authored table. | Shuffled-trace control must fail the grade. |
| X2 cross-party, no-route dungeon | Do later parties benefit? | RFC (389, no route, completes natively). Learn from ≥6 attempts by party A, then test party B (different composition) naive vs learned-route. Then Wailing Caverns (43), a branching dungeon where a no-route stall is plausible but not yet observed. | Party B and its composition are never in training. | Shuffled priors file (map derangement); perturbed (+40 yd) priors must trip `AttemptGuard`. |
| X3 leave-one-dungeon-out tactics | Do power-normalized pull statistics transfer? | Learn bucket statistics from Deadmines + RFC. Test on Stockade / Wailing Caverns via blackboard `Config` in shadow mode first (log disagreement only). | The test dungeon is never in training. | `always_careful` fixed-heuristic arm (lesson from 5.3); shuffled buckets. |
| X4 stale and poisoning | Are safeguards real natively? | Feed staging a priors file from (a) wrong coordinates, (b) the wrong map id, (c) a malformed or truncated file. | n/a | Must equal naive within margin; (c) must be rejected at parse, and the log must show it. |

Off-policy evaluation from existing logs (inverse propensity weighting) is **not** possible: the native policy is deterministic and logs no action propensities. Benefit claims need controlled A/B runs, not replay estimates.

## 8. Roadmap with gates

| Phase | Work | Owner / where | Gate to next |
|---|---|---|---|
| **R0 (this PR)** | Offline ledger, topology, failures, extraction, exporter, pure header, synthetic experiments, tests | Claude, cloud | Review. No production effect possible: the header is included nowhere. |
| R1 | Telemetry additions (section 6) folded into #213 before it merges. #214 sampler gains instance id. | Neon / owner (native) | Default-off equivalence. Hook cost measured on staging (the #213 body already requires this). |
| R2 | Run extraction on **recorded** Deadmines and RFC evidence (Opp #53, #54, #58 and later). X1 route recovery. Replace the local bootstrap with Crucible `compare`. | Claude (offline, given exported logs) | X1 passes, or the failure is documented. First NATIVE-derived result. |
| R3 | Wire the header **shadow-only**: on maps with no route, log what `ChooseRoute` would have chosen and the `prior_*` events; movement unchanged. Config key `AiPlayerbot.Companion.Experience.Enable=0`. | Neon (native), staging | Shadow logs show learned waypoints reachable (no `nav_failure` at learned legs) across ≥6 attempts. |
| R4 | X2 staging A/B on RFC, then Wailing Caverns. X4 safeguards. | Neon (staging), Claude (analysis) | Crucible verdict non_inferior or better on completion; no safety regression. |
| R5 | Owner decision on production enablement per dungeon. | Owner | Explicit approval. Rollback = config 0 or delete the priors file. |
| R6 | Tactical statistics through the blackboard `EncounterRule`/`Config` input, shadow first (X3). | after #212 adapter exists | Beats or matches the `always_careful` arm in shadow disagreement analysis. |

## 9. Scientific grounding

- **Topological maps from experience.** This follows semi-parametric topological memory and its descendants: graphs of observed states with traversability edges, sparsified as experience grows ([experience-graph navigation, arXiv 2106.03665](https://arxiv.org/pdf/2106.03665.pdf); [Scaling Local Control to Large-Scale Topological Navigation](https://ar5iv.labs.arxiv.org/html/1909.12329); [TOMA landmark abstraction](https://ar5iv.arxiv.org/html/2005.06061)). The difference here: no learned embedding is needed. Game coordinates are exact, so cells plus observed transitions are enough, and they are deterministic and cheap.
- **Case-based reasoning in game AI.** Retrieval keyed on exact situation features beat nearest-neighbour retrieval under imperfect information ([Weber & Mateas, AIIDE 2009](https://ojs.aaai.org/index.php/AIIDE/article/view/12360)). Case-based plan selection must handle unseen opponents ([Aha et al., ICCBR 2005](https://www.cs.auckland.ac.nz/~ian/CBR/Aha.pdf)). This supports map-keyed site cases plus power-normalized tactical keys instead of free-form similarity.
- **Non-stationary evidence.** Discounted Beta/Bernoulli counts weight recent evidence more ([exponential forgetting in graph-aware Thompson sampling, arXiv 2602.05087](https://arxiv.org/pdf/2602.05087); [sliding-window analysis](https://arxiv.org/abs/2409.05181)). Recent work gates when a learner may leave its long-run estimate on accumulated evidence ([e-ATS, 2026](https://arxiv.org/pdf/2610.03646)). The ledger uses the conservative version: recency shifts proportions, quarantine requires independent contradiction, and exploration is never done in production.
- **Interval choice.** The Wilson lower bound is used because it behaves at small n and at p near 1, which is exactly the "few clean runs" regime.

## 10. Coordination with Neon (#256)

- **Not touched:** the live server, Docker, MySQL, any running experiment, and Neon's open drafts #270, #271 and #272. No native file outside the new, unincluded header was modified. `CompanionCoopLifecycleLogic.h`, `CompanionBotMgr.cpp` and the strategies are unchanged.
- **Asks for Neon:** section 6 items 1–3, folded into the existing #213 migration and the #214 sampler, not into a new channel. Export of the recorded Deadmines/RFC `Playerbots.log` windows and 3 s position samples for Opp #53, #54, #58 and later. That export must follow the issue's non-sensitive evidence rule: bot names and positions only, no account data.
- **No production behaviour** is proposed before R5 and explicit owner approval.

## 11. Files

| Path | Purpose |
|---|---|
| `hearthcore/experience/ledger.py` | Provenance, confidence, recency, expiry, quarantine, bounded rate estimates |
| `hearthcore/experience/topo.py` | Cells, traversal edges, landmarks, consensus route, shortest path |
| `hearthcore/experience/failures.py` | Failure taxonomy, bounded recovery budget |
| `hearthcore/experience/extract.py` | Master log formats and live-position JSONL → traces |
| `hearthcore/experience/sim.py` | SYNTHETIC procedural dungeon simulator and policies |
| `hearthcore/experience/experiment.py` | Splits, arms, controls, adversarial cases, manifest |
| `hearthcore/experience/export.py` | Ledger → `HCEXP 2` priors text (directed blocked edges, corridor waypoints, expiry over every asserted record) |
| `hearthcore/experience/runtime_view.py` | Second, independent reader of the priors file + `ChooseRoute` mirror; the only thing the simulated experienced party sees (F5) |
| `hearthcore/experience/gaps.py` | Knowledge gaps → bounded, expiring, shadow-only dungeon suggestions (§15.3) |
| `hearthcore/experience/tactical*.py` | Pre-registered tactical simulator, schema, independent held-out generator, experiment (§14) |
| `docs/experience/TACTICAL_PREREG.md` | Pre-registration, calibration record, results and verdicts for §14 |
| `experiments/experience/results-tactical.json` | Tactical results, frozen first run, with manifest |
| `experiments/experience/results-tactical-rerun.json` | Tactical rerun after the ledger rate fix (prereg §7 deviation 1) |
| `mod-playerbots-companions/src/Bot/CompanionExperienceLogic.h` | Pure C++17 reader and decisions; **not included anywhere** |
| `tests/test_experience.py` | 57 tests (ThreadSanitizer publication test included), including g++ `-Werror` with ASan/UBSan, 24 adversarial files, 20k-case fuzz and the review regressions |
| `experiments/experience/results-synthetic.json` | Reproducible SYNTHETIC results with manifest |

## 12. Independent review (same day) and what changed

An independent reviewer read the code, not this document, and reproduced each finding with programs.

| Severity | Finding | Status |
|---|---|---|
| P1 | One source could reorder a promoted route: duplicate events inflated the rank, and the payload was a running mean not capped per source. | Fixed: rank over distinct landmarks, per-source median payload. Regression tests added. |
| P1 | The poisoning control could not fail: each colluder invented different fake positions. | Fixed: colluders now agree. Added A1c (six sources), which does defeat the ledger. Reported in 5.2. |
| P2 | Parse-in-place raced with readers if reloads ran off the world thread. | Superseded: the double buffer was still unsafe across two reloads (F1, §13). Now `PriorsStore`. |
| P2 | The exporter could write records the reader rejects, voiding the whole file. | Fixed: out-of-range records dropped at export. Test added. |
| P2 | Log extraction emitted `unreachable_target` (unclassified) and labelled levers as doors. | Fixed: classified as `nav_unreachable`; lever names map to `lever`. Without a target position it still cannot become a blocked edge (section 6, ask 3). |
| P3 | `"- 5"` accepted; embedded NUL truncated a line; self-edges accepted; NaN or huge float→int cast in `CellOf`; `parse_positions` crashed on non-object rows and passed NaN; the shuffle dropped `ever_promoted`; common-random-numbers claim overstated; A3 tautological. | All fixed or relabelled. `-0.0` confidence, `HCEXP 0001` and `expires 0` stay accepted as harmless. |

The reviewer checked and found correct:
- float parsing matches `strtof` for every 3-decimal value used;
- Python and C++ cell math agree over ±20,000;
- `Reset()` behaves on reuse;
- train and test seeds are disjoint;
- held-out maps export nothing.


## 13. Review findings F1–F6 (second review cycle)

Each finding was reproduced before it was fixed. Each fix has a regression test.

| # | Finding | Evidence before the fix | Fix | Evidence after |
|---|---|---|---|---|
| F1 | The atomic double buffer did not keep a reader's table alive across two reloads. | The old buffer under ThreadSanitizer showed **5 data-race reports** and 17 torn reads; a plain `-O2` build showed 116 torn reads. | `PriorsStore`: an immutable `shared_ptr<const PriorsTable>` snapshot published under a mutex. `Decide()` returns the snapshot it chose from. A failed parse never publishes. | TSan (`-Werror`): 0 reports, 0 torn reads in 327,413 reads, with 2 writers, interleaved bad reloads and 3 readers that hold tables across reloads. The old design is kept in the test as a negative control, and the test asserts that TSan flags it. |
| F2 | Distinct attempt ids are not independent evidence. | A defective party (two valid legs always reported unreachable) repeating a dungeon 6 times promoted **12 false blocked edges**. | Each observation carries a cluster (party member set + software revision). **Claims:** each cluster counts for at most 2 units, and promotion needs 3 distinct clusters. **Rates:** the sample size is divided by the Kish design effect, with the intra-cluster correlation estimated by one-way ANOVA. Quarantine deliberately still counts sources, because stopping is the safe direction. | 0 false blocked edges. **Cost 1:** after review cycle 2 (ICC floor 0.2 on rates, §13.1) the cluster arm is a little worse: completion 0.95 vs 0.975 with attempt counting, wipes 1.14 vs 0.81 per run, +17 s (means only; no paired CI; the likely cause, wider rate bounds giving fewer careful pulls, is not measured). **Cost 2:** a guild with only 1 or 2 distinct parties promotes nothing (`F2_party_diversity_cost`). A first attempt that used a hard cluster minimum for rates as well removed rare high-risk buckets and dropped completion from 0.98 to 0.77; it was replaced by the design effect and is reported here. |
| F3 | Edges ignored elapsed time and were treated as bidirectional. | n/a (by inspection) | Edges are directed. An edge needs 0 < dt ≤ 9 s and ≤ 12 yd/s, so sampling gaps, teleports, charges and blinks make no edge. Edges first crossed after a door are **gated** by that door. The check also exposed a simulator defect: the sampler stopped during fights. It was fixed (the native 3 s sampler keeps running). | Undirected learning promotes 472 edges vs 300 directed; the extra 172 were never observed in that direction. **Behaviour is identical in the simulator**, because the runtime re-plans every leg with stock pathing. Direction matters for knowledge correctness and for `IsBlockedLeg`, not for this consumer. |
| F4 | Lever-before-door is association, not causation. | A decoy lever (usable, no effect), added to the generator, was promoted as a requirement on **4 maps** under the temporal rule. | "Door D requires lever L" is supported only by a within-attempt contrast: D blocked, then L used, then D passed. When several levers fall in that window, each gets 1/k of a unit. Passing D without L refutes it. Order alone is a diagnostic record that nothing reads. A requirement is used only to order the route (a door after its proven levers) and to drop levers proven unnecessary. | Causal rule: **0 false**, 2 of 6 true requirements promoted. Temporal rule: 4 false, 6 of 6 true. **Recall is the cost.** Native logs today have no `door_blocked` event, so no requirement can be promoted from them (telemetry ask, §16). |
| F5 | The learned graph was not what the exporter writes or the runtime reads. | The simulated experienced party walked the learned cell graph directly. The native follower only has an ordered waypoint list plus stock pathing. | The exporter compiles **corridor waypoints** (kind 4) from the shortest path over promoted directed edges. The simulated experienced party now reads only the exported file, through a second parser and a `ChooseRoute` mirror, and follows waypoints with a stock pather limited to `PATH_MAX_HOPS`. | Hops 2: corridors save 100 s over landmarks-only. Hops 99 (unlimited pathing): landmarks-only is 16 s faster. Hops 1: corridors with a partly working prior (0.92 completion) do worse than landmarks-only (0.98), whose guard trips cleanly. **The value of corridors depends on a native fact nobody has measured: how far stock pathing reaches per dungeon.** The N1 shuffled control no longer gains completion in the quick run, but it still shows +0.05 [+0.02, +0.09] in the full run, so the confound is reduced, not removed. |
| F6 | Export expiry ignored blocked edges. | The expiry used landmark records only. | Per-map expiry = the earliest expiry of every asserted record: landmarks, corridor edges and blocked edges. Restricting records (gated edges, requirements) are not asserted, so their expiry cannot make the written file unsafe. | Tests cover blocked and corridor expiry. A test also proves that the lower bound stays constant after the last observation (uniform decay), so no record becomes unusable before its expiry without new evidence. |

### 13.1 Independent review of this cycle (fixed before merge review)

- **P2-1 G1 confound:** the gap policy changed the party as well as the dungeon. Factorial arms added; the multiplier's effect is null (§15.3).
- **P2-2 rate design effect:** a cluster with zero between-cluster variance gave ICC 0, so correlated data counted as independent. Fixed: ICC floor 0.2 and size-weighted cluster size; n_eff ≤ n is tested. Cost: see F2 row.
- **P2-3 parser parity:** the Python runtime view accepted lines the C++ parser rejects. `runtime_view.parse` now mirrors `ParsePriors` byte for byte; a g++ differential test runs 1504 cases (25 reviewer cases included).
- **P2-4 gate contradiction:** a gated edge crossed without a door pass did not count against the gate. Fixed and tested.
- **P2-5 rate quarantine:** a statistic (e.g. "this pull wiped") could be quarantined like a claim. Statistics are now exempt from promote and quarantine.
- **P2-6 overstatement in §14:** reworded with the inconclusive cells.
- **P3:** header comment (blocked edges are directed); `PriorsStore::Reload` now publishes only the newest-started reload; export expiry covers the records behind an omitted lever; the experiment manifest records a dirty tree; a dead `left_fallback` metric was removed. The CBR learner has no guard for actions never tried; this is documented, not changed (it was not the pre-registered design).

Schema bumps: the priors file is `HCEXP 2` and the ledger JSON is schema 2. Schema 1 is rejected, because reading undirected edges as directed would be silently wrong. Nothing had been deployed.

## 14. Tactical simulator (pre-registered; full record in `TACTICAL_PREREG.md`)

**Setup.**
- Heterogeneous members (interrupt cooldowns, CC counts, mana), three enemy kinds, LOS vs charge pulls, carried-over mana, and recovery (tank cooldown, potion, patrol joins).
- 32 actions per pull.
- Baselines: stock, expert (strong heuristic) and safe.
- Learners: `table` (ledger design-effect rates, upper-bound cost) and `cbr` (k-nearest cases).
- Held-out scenarios come from a generator written by a separate agent that saw only the schema.
- Calibration used only the stock baseline, and the grid is recorded.

**Results** (cost per 6-pull episode vs expert, 95% CI; rerun after the review-cycle-2 rate fix, original run kept in `results-tactical.json`, no verdict changed):
- T1 (in-distribution) and T2 (held-out generator): both learners are non-inferior in every training-log variant except `*[stock_only]` for cbr (inferior).
- T3 and T4 (unseen compositions): `table[eps]` is non-inferior on both. `cbr[eps]` is **inconclusive** on T3 and T4. `table[mixed]` and `table[stock_only]` are **inconclusive** on T4.
- No learner is superior anywhere except `table[stock_only]` on T1 (−14.8 s [−18.4, −10.3]). It came from learning where the expert over-prepares, and it did not transfer (inconclusive on T4).
- The expert is within 7.2 s per pull of the per-pull oracle, so the headroom is small.
- More data (150 to 3000 pulls) changed nothing.
- **Poisoning:**
  - `cbr` without provenance is inferior (+53 s).
  - `table` with clusters: +13.8 s [+3.7, +25.2], which misses the 24.7 s non-inferiority margin by 0.5 s (inconclusive).
- **Cost:**
  - expert: about 1 µs per decision;
  - table: about 100 µs;
  - cbr: about 1.5 ms (timings vary run to run on this machine). With a linear scan, cbr is not fit for the worldserver.

**What follows.**
- In this model, writing one good heuristic beats learning tactics from logs.
- The defensible native use of tactical statistics is narrower: bounded rates that let the existing heuristic **skip a precaution** where it is proven unnecessary, gated by Crucible non-inferiority.
- R6 is re-scoped accordingly.

## 15. Roadmap v2

### 15.1 Hierarchical knowledge scopes

The scopes map onto `PERSISTENT_MEMORY.md` §7–§9. No new store is created.

| Scope | Holds | Store | Who may read | Promotion rule |
|---|---|---|---|---|
| Individual | Own practical knowledge: what this character saw and did; familiarity | persistent memory §7 "practical knowledge" (per character, map-scoped) | the character | its own evidence; neutral when unknown |
| Party | Run-local facts: this attempt's blocked legs, the AttemptGuard state, the current route index | native in-memory state, attempt-scoped (`gUnreachable`, AttemptGuard) | the party, this attempt | none: discarded at attempt end |
| Guild | Shared site and procedure knowledge, tactical rates | experience ledger (`ledger.py`): provenance, clusters, expiry, quarantine | exported priors only; a character reads it as "legitimately shared guild information" (§9) | ≥3 clusters, Wilson LB ≥ 0.65, design effect for rates |
| World | Facts true for every guild: the game data (`creature.sql`, `gameobject` locks), the hand-authored tables | SRC; Oracle in NORTH_STAR (read-only, versioned) | everyone | not learned; only verified from source |

A party fact can become guild knowledge only through the ledger. Guild knowledge never overrides world facts (a learned route never beats `LookupDungeonRoute`, and a learned procedure never makes a locked GO usable).

### 15.2 Methods considered

| Method | Use here | Status |
|---|---|---|
| Case-based reasoning | Site cases keyed by map (in use). Tactical k-NN tested in §14: no gain, fails under poisoning, 1.5 ms. | Keep map-keyed cases. Drop free-form tactical CBR for native use. |
| Active learning / uncertainty-driven exploration | Only in **which eligible dungeon** is suggested (§15.3). Never inside a dungeon in production; ε-exploration only in offline or shadow practice. | Prototype (`gaps.py`) + G1 experiment. |
| Causal inference | Within-attempt contrasts for procedures (F4). Natural experiments only; no interventions on live parties. | Implemented. Needs `door_blocked` telemetry. |
| Hierarchical planning | Already implicit: route (landmark order) → leg (corridor waypoints) → stock pathing. Learning stays at the top two levels; the bottom level stays mmaps. | In use. |
| Off-policy evaluation | Not possible from native logs: the policy is deterministic and logs no propensities (§7). | Unchanged. |

### 15.3 Knowledge gaps → informative activity through existing scheduling

`gaps.py` reads the ledger once per scheduling pass. For each **already eligible** dungeon it returns:
- a multiplier in [1.00, 1.10] (the `PERSISTENT_MEMORY` §8 ceiling);
- reasons: no knowledge, candidates near promotion, needs a new party, contradiction to recheck, or route expiring;
- a list of parties whose repeat would add little (F2);
- `expires_at` and `shadow: true`.

**Where it could enter.** The scheduler does not choose dungeons today: every entry point takes `dungeon_id` (`commitments.py:843` `advertise_future_intent`, `:1229` `propose_future_commitment`). The natural place is a shadow selector that chooses which `dungeon_id` to advertise, with `reason_code="knowledge_gap"` (`commitments.py:853`).

**What it never bypasses.** It does not bypass and does not read: protected owner groups, owner recall, raid readiness, family schedule windows, the roster shift guard, headroom and admission limits, busy personas, the instances-per-hour cap or enablement. All of these stay in `commitments.py` / `opportunities.py`.

**Measured (G1, SYNTHETIC; 48 runs over 12 dungeons, 8 parties, 10 repetitions).** Measure: dungeons with a usable learned route. Factorial design (review cycle 2): the gap policy chooses two things, the dungeon and a party that adds new evidence, so each is varied on its own. Differences vs uniform, 95% CI:

| Dungeon choice | Party choice | Dungeons with a route | vs uniform |
|---|---|---:|---|
| uniform | random | 2.1 | — |
| uniform | fresh party (gap rule) | 2.8 | +0.7 [−0.1, +1.5] |
| bounded multiplier (≤ 1.10) | random | 1.9 | −0.2 [−1.5, +0.9] |
| bounded multiplier (≤ 1.10) | fresh party | 2.7 | +0.6 [−0.2, +1.5] |
| greedy largest gap (unbounded reference) | random | 6.3 | **+4.2 [+3.4, +5.0]** |
| greedy largest gap | fresh party | 6.9 | **+4.8 [+4.1, +5.5]** |

**Dose arms (owner decision 2026-12-08: test a medium cap in shadow).** Weighted random choice, fresh party unless stated. Variety = effective number of distinct dungeons run (1 / Σ share²; 12 = perfectly even; uniform gives 9.7).

| Arm | Dungeons with a route | vs uniform | Effective dungeons | vs uniform |
|---|---:|---|---:|---|
| cap ×1.10 | 2.7 | +0.6 [−0.2, +1.5] | 9.4 | −0.3 [−1.3, +0.5] |
| cap ×1.5 | 2.2 | +0.1 [−0.7, +0.8] | 10.0 | +0.3 [−0.4, +1.0] |
| cap ×1.5, random party | 2.1 | 0.0 [−1.0, +1.0] | 10.1 | +0.4 [−0.2, +1.1] |
| cap ×3.0 | 2.1 | 0.0 [−1.1, +1.0] | 10.0 | +0.3 [−0.3, +1.0] |
| greedy (argmax) | 6.9 | +4.8 [+4.1, +5.5] | 8.7 | **−1.0 [−1.6, −0.4]** |
| greedy, random party | 6.3 | +4.2 [+3.4, +5.0] | 8.4 | **−1.3 [−2.0, −0.6]** |

**The medium cap does not work.** Even ×3.0 weighting has no effect. The gain comes from the *selection rule*, not the size of the weight: a route needs about 6 independent runs on one dungeon, and greedy choice keeps running the same gap until it closes, then moves on. Weighted random choice spreads runs and rarely closes any gap within the budget. The argmax rule does not depend on the cap at all. Its variety cost is about 1 effective dungeon of 12 (8.7 vs 9.7), and it does not raise the largest single-dungeon share (0.135 vs 0.158). A sequencing rule ("finish the closest gap first", among eligible dungeons, shadow only) is the design worth a native shadow test, not a larger multiplier.

**Owner decision (2026-12-08):** the next shadow test uses the sequencing rule, not a larger multiplier. Constraints carried into its design: it chooses only among dungeons that existing scheduling already allows; it never reads or bypasses any guard listed below; it is shadow-only (it logs the choice it would make next to the real choice); and it reports the same two variety measures as G1, so a native variety loss can be compared with the simulated one (about 1 of 12 effective dungeons).

Interpretation (corrected): the bounded ×1.10 multiplier has **no measurable effect on its own** (−0.2). The earlier "+0.6" came from the party rule, not the multiplier. Party choice alone adds about +0.7 (not significant at n = 10). Strong dungeon steering adds about +4 whatever the party rule. So the memory-system ceiling is too weak to speed up guild learning. A stronger lever exists, and it trades against variety and player-facing behaviour. That is an owner decision, not a technical one.

### 15.4 Learning topology and procedures without hand-authored routes, preserving encounter requirements

- **Rule:** learning may choose order and path. It must never create a capability.
  - Only GOs the native allowlist already permits may be used.
  - Locked GOs (lockId with the LOCKED flag) stay locked.
  - Gossip and escorts stay unimplemented unless separately built and reviewed.
  - Summoned encounters must be killed.
- **The learner treats a failed requirement as a contradiction** (the door stays blocked), never as a reason to try a workaround.
- **Dungeon verification** (AzerothCore source, read by an independent agent; SRC, not yet re-read by me):
  - **Wailing Caverns (43):** Mutanus (3654) has no spawn. He is summoned at the end of the Disciple of Naralex escort, which starts by gossip (SmartAI `smart_scripts.sql` ~7669–7704). Bots cannot do gossip or escorts. **Not suitable** without new, separately reviewed native work.
  - **Blackfathom Deeps (48):** Aku'mai (4829) is a static spawn behind the Portal of Aku'Mai (GO 21117; lockId 85, LOCKED|NODESPAWN). The instance script opens it after the four Fire of Aku'mai braziers (GO 21118–21121; BUTTON, no lock) are lit and every summoned wave is killed. **Suitable**, provided an allowlist covers exactly those four buttons, every wave is killed, and the encounter is not bypassed.
    - Risks: the summon counter is not saved across a restart, and the long swimming sections have unverified bot pathing.
  - **Razorfen Kraul (47):** no gates in the instance script. The ward (GO 21099) is tied to the optional Agathelos. Suitable, but a level 20–21 party is underlevelled (range about 23–33, UNVERIFIED).
  - **Shadowfang Keep (33):** the courtyard door needs prisoner gossip. Not suitable.
  - **Gnomeregan (90):** unclear, and too large and high level for a first test.

### 15.5 First native transfer experiment (PLANNED; staging only; Crucible-scored)

- **Dungeon: Blackfathom Deeps (map 48)**, not Wailing Caverns.
  - It has no hand-authored route (`LookupDungeonRoute` returns `nullptr`).
  - It is in `SupportedDungeonTable` (`{10, 48, …, 4829, "bfd_n"}`).
  - Its procedure (four braziers, then waves, then the door opens) is exactly the kind a learner must discover without a hand-authored correction.
- **Gate 0 (source and progression).** Before any run, re-verify the AzerothCore source on the staging build:
  - the brazier SmartAI and summon groups;
  - the door script;
  - the BFD level range in `lfgdungeons`;
  - that stock bots can swim the route.

  If bots cannot path the water sections, stop and report: a blocked prerequisite, not a learner failure.
- **Phase A (naive baseline):**
  - Stock bots with no route. Expected: they stall at the portal, because they never light braziers outside the allowlist.
  - This measures the **legitimate** gap: a brazier allowlist entry is a separate, reviewed native change (a capability, not knowledge) and is owner-gated.
- **Phase B (after the allowlist change is approved):**
  - ≥6 attempts by ≥3 distinct parties. The priors needed are the landmarks + corridor waypoints + the order of braziers before the portal.
  - The order is promoted only from `door_blocked` → brazier → passed contrasts (F4).
- **Phase C (transfer A/B):**
  - A fourth party with an unseen composition, naive vs priors. ≥6 runs per arm, Crucible `noninferiority` on completion, superiority test on time and stalls.
  - Controls: a shuffled priors file (map derangement), a +40 yd perturbed file (must trip `AttemptGuard`), and a malformed file (must be rejected at parse).
- **Measures:**
  - sample efficiency: attempts until the route is usable;
  - behavioural quality: completion, time, stalls, wipes, prior failures;
  - cost: parse time and per-decision µs on the Acer;
  - robustness: the controls above;
  - transfer: an unseen composition.
- **Stop rules:** any intervention by a human or GM makes the run INVALID. Two consecutive aborts in Phase C stop the experiment for review.

### 15.6 Gated roadmap v2

| Phase | Work | Gate |
|---|---|---|
| R0 ✔ | Prototype, review fixes F1–F6, tactical pre-registration, gaps prototype | Independent review of this draft PR |
| R1 | Telemetry (§16) folded into #213/#214 by Neon | Default-off equivalence, hook cost measured |
| R2 | X1 route recovery on recorded Deadmines/Stockade; measure stock pathing reach per leg (the F5 unknown) | X1 passes or the failure is documented |
| R3 | Header wired shadow-only on maps with no route | Shadow logs: learned legs reachable across ≥6 attempts |
| R4 | §15.5 BFD Gate 0 → Phase A → (owner-approved allowlist) → B → C | Crucible verdict; no safety regression |
| R5 | Owner decision per dungeon | Explicit approval |
| R6 (re-scoped) | Bounded "skip a precaution" rates for the existing heuristic, shadow first | Non-inferior to the heuristic on Crucible |
| R7 | Gap-directed suggestions, shadow first, then at whatever strength the owner chooses | G1-style measurement on staging |

## 16. Telemetry needs: the eight asks, buildable

Eight asks in total (§6 items 1–4, this section items 5–8). Code locations were read on master at `816cd61`, #213 head `381ec19` (`claude/lucid-planck-kf860k-int-c-salvage`) and #214 head `49df88c` (`claude/lucid-planck-kf860k-int-c-crucible`); line numbers will drift. Every event goes into the existing #213 table `companion_telemetry_events` (migration 004) through `PushFor`, so `guid`, `group_id`, `instance_id`, `map_id` and `ts_ms` are already filled. Only `event_type` (varchar 32), `val_a` (bigint), `val_b` (bigint) and `detail` (varchar 96) need defining. Positions in `detail` use `%.1f` and commas; the longest form below, `"-12345.6,-12345.6,-1234.5;-12345.6,-12345.6,-1234.5"`, is 51 characters.

| # | Event or field | Fields and types | Code location | Notes |
|---|---|---|---|---|
| 1 | `boss_killed` position | Preferred: nullable `x, y, z FLOAT` columns on `companion_telemetry_events` in migration 004. Fallback: `detail` = `"x,y,z"` of the boss. | #213 `CompanionTelemetry.cpp:303` `OnBossKilled` (call site `CompanionLeadStrategy.cpp:1125`) | `boss->GetPositionX/Y/Z()`. Today `detail` is `""`. |
| 2 | Instance id and z in the 3 s snapshot | New keys `"i":%u` = `p->GetInstanceId()` (uint32; 0 outside an instance) and `"pz":%.1f` = `p->GetPositionZ()` (`"z"` is already the zone id) | master `CompanionBotMgr.cpp:930-938`, the `fprintf` in the "3-second atomic live-position snapshot" block of `CompanionBotMgr::Update` | #214's `ops/crucible/sample-live-positions.sh` copies `live_positions.json` whole each 3 s, so it needs **no change**; the field must come from the writer. The snapshot has no z today, and topology cells are 3-D. |
| 3 | Target position on `nav_failure` | `val_a` = target entry (unchanged); `detail` = `"tx,ty,tz"` of the target | #213 `CompanionTelemetry.cpp:370` `OnNavFailure(Player*, char const* kind, uint32 targetEntry)`; call site `CompanionLeadStrategy.cpp:2246` (#213), next to master's `pull target … unreachable` log at `:2434` | Change the hook to take `Unit const* target`. `kind` moves out of `detail`: see item 6. |
| 4a | `prior_used` | `val_a` = waypoint index reached (int, 0-based); `val_b` = waypoint kind (1 boss, 2 lever, 3 door, 4 corridor, as `HCEXP 2`); `detail` = `"gen=<PriorsStore::Generation()>"` (uint64 in decimal) | Not wired (R3). Emit on the transition to the next waypoint, in the place that advances the lifecycle waypoint (`CompanionBrain.cpp:2070` `NextCoopProgressionWaypoint`) | Once per waypoint, never per tick. |
| 4b | `prior_failed` | `val_a` = waypoint index (int); `val_b` = failure class code (int: 1 `nav_unreachable`, 2 `stall_no_progress`, 3 `progress_blocked_door`, 4 `prior_contradicted`, 0 other); `detail` = class name (≤ 32 chars, as `failures.py`) | Where `AttemptGuard::NoteFailure` is called (R3) | One per failure that the guard counts. |
| 4c | `prior_disabled` | `val_a` = `AttemptGuard::failures` at trip (uint32); `val_b` = `Config::maxPriorFailures` (uint32); `detail` = class name of the last failure | Where `NoteFailure` first returns false (R3) | Once per attempt. |
| 5 | `door_blocked` | `val_a` = door GO entry (uint32); `val_b` = GO lock id (uint32); `detail` = `"x,y,z"` of the bot | master `CompanionBotMgr.cpp:2040-2065`: the `UnlockedDoorOrLeverCheck` scan already visits every door within `DOOR_INTERACT_RANGE`. A door with `GO_STATE_READY` (closed) that this check rejects (lock or `GO_FLAG_LOCKED`) is the event. | Needs a second, separate predicate; it must never open anything. Once per (bot, door) per attempt. Without it no procedure can be promoted (F4). |
| 6 | Directed nav failure | Same event as item 3; `detail` = `"fx,fy,fz;tx,ty,tz"` (bot position, then target); `val_b` = kind code (1 `pull_unreachable`, 2 other) | Same as item 3 | If item 1 adds x/y/z columns, put the bot position there and keep only the target in `detail`. Direction is part of the fact (F3). |
| 7 | `leg_path` (leg-pathing reach) | `val_a` = `PathGenerator::GetPathType()` bit mask (int; `PATHFIND_NORMAL`, `PATHFIND_INCOMPLETE`, `PATHFIND_NOPATH` …); `val_b` = path length in decimetres (int: sum of segment lengths over `path.GetPath()`, × 10); `detail` = `"wx,wy,wz"` of the waypoint | master `CompanionLeadStrategy.cpp:2406-2410`: after `NextCoopProgressionWaypoint` returns a waypoint and `MoveTo` is called. `LogWaypoint` (`:2645`) already builds `PathGenerator path(bot); path.CalculatePath(x, y, z)` there and logs `pathType`. | Emit once when the waypoint changes, not on the 15 s log throttle. This decides whether corridor waypoints are worth exporting (F5). |
| 8 | Party signature + revision | **Offline, no native change.** `party` = first 16 lowercase hex chars of SHA-256 over the ASCII string of `identity.participants[].guid` (unique positive integers, validated by `_validate_party`), sorted ascending as integers, in decimal, joined by `","` (example: guids 5, 12, 40 → `sha256("5,12,40")[:16]`). `revision` = `identity.build_revision` as recorded. | #214 `hearthcore/crucible/identity.py`: `MANDATORY` already holds `build_revision` and `participants`. The learner's cluster key is `"<party>|<revision>"` (`topo.trace_cluster`). | Stops one party, or one buggy build, counting as many independent witnesses (F2). Neon only needs to confirm that `participants[].guid` is the character low guid (`GetGUID().GetCounter()`), the same id the events table stores in `guid`. |
