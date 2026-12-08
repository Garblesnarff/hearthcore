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
4. Synthetic experiments (n = 120 paired cases per arm, common random numbers) show three results:
   - **Cross-party, same dungeon:** experience-informed parties finish 189 s faster than naive parties (95% CI −229 to −150 s). Unreachable-path attempts drop from 0.32 to 0.05 per run.
   - **Cross-dungeon:** on held-out dungeons, only general tactical knowledge transfers. It raises completion by 41 points over naive, but is **worse than a fixed "always careful pull" heuristic** (+43 points, and faster). This is a negative result for the learned tactical rule.
   - **Generalization vs memorization:** a memorizer that replays a past route drops to 27% completion on held-out dungeons (naive: 53%). The learner does not drop.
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
- **`IsBlockedLeg`.** An exact cell-pair lookup, in either direction, over at most 256 edges for one map.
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

### 5.2 Results (SYNTHETIC, n = 120 paired, 95% bootstrap CI of paired difference vs naive)

| Test | Arm | Completion | Δ completion | Time (s) | Δ time (s) | Unreachable / run |
|---|---|---:|---|---:|---|---:|
| E1 seen maps, unseen comps | naive | 0.59 | — | 928 | — | 0.32 |
| | always_careful | 0.99 | +0.40 [0.31, 0.49] | 961 | +33 [−4, +69] | 0.33 |
| | site_only | 0.56 | −0.03 [−0.08, +0.02] | 816 | **−112 [−148, −77]** | 0.11 |
| | general_only | 0.98 | +0.38 [0.30, 0.48] | 892 | −36 [−74, +2] | 0.33 |
| | **experienced** | 0.98 | +0.38 [0.29, 0.48] | **739** | **−189 [−229, −150]** | **0.05** |
| E2 held-out maps | naive | 0.53 | — | 886 | — | 0.17 |
| | **always_careful** | **0.96** | **+0.43 [0.34, 0.52]** | 975 | +89 [+49, +128] | 0.17 |
| | experienced (= general_only) | 0.93 | +0.41 [0.32, 0.49] | 886 | +1 [−37, +36] | 0.17 |
| N1 shuffled | shuffled | 0.64 | +0.05 [0.02, 0.09] | 1021 | **+93 [+66, +122]** | 0.33 |
| N2 memorizer | seen / held-out | 0.61 / **0.27** | | 826 / 817 | | |

**Adversarial and stale cases:**
- **A1 (one poisoning source):** 0 fake landmarks promoted. Completion is identical to the clean ledger.
- **A1b (three colluding sources):** 0 fake landmarks promoted. The fake "all safe" statistics dilute the real ones: completion 0.93 vs 0.98 clean, still above naive at 0.59. This sets the bound on what a minority of colluding sources can do.
- **A1c (six colluding sources):** 36 fake landmarks promoted. The party loses all of its learned gain and falls exactly to naive (completion 0.59, 928 s), but not below. In the simulator this happens because the fake first landmark has no known path, so priors silently stop applying. Natively, a waypoint would be walked to directly, so the bound would have to come from `AttemptGuard`. That is untested natively (X4).
- **A2 (stale):** on the first attempt after the change, the old landmarks lose confidence and the guard stops priors after 2 failures. That attempt still completes, at 930 s vs 1105 s naive, helped by tactical knowledge. The new layout is promoted after 6 attempts, and the old places are quarantined by attempt 8. No attempt in the series completed worse than naive.
- **A3 (one lucky run):** 91 candidate records, 0 promoted, no route. This is a check of the policy constant (`min_sources`), not an empirical control.
- **Learning curve (training):** unreachable attempts stay at 0.33 per run for parties 1–6, then drop to 0 from party 7, when the blocked-edge evidence crosses the 6-source promotion bar.

### 5.3 What these results mean, and what they do not

- **The pipeline transfers site knowledge across parties and compositions as designed.** The gain is time and stalls, not completion: `site_only` has a completion CI of [−0.08, +0.02], so non-inferiority is not shown at a 0.05 margin. In the simulator, completion is set by fight risk, not navigation.
- **The learned tactical rule is beaten by a fixed heuristic on held-out dungeons.** It is deliberately conservative:
  - It acts only on buckets with at least 6 sources and a proven lower bound.
  - Unseen compositions land in unseen buckets, so they fall back to stock.
  - "Learned" is not automatically better than "sensible default". Native tactical work must include a fixed-heuristic arm, and the learned rule should *adjust* a default instead of replacing stock.
- **The shuffled control is not perfectly null.** It shows +5 points completion with +93 s time. Any bias toward careful pulls helps in this simulator. The control measures that confound, and the learner's +38 points is well above it. A native experiment needs the same control.
- **Memorization and generalization are distinguishable.** The memorizer is near naive on seen dungeons and collapses on held-out ones; the learner holds up. The same probe is designed for native use (section 7).
- **None of this says anything about real Deadmines, RFC, the Acer or bots.** The simulator's numbers (speeds, wipe logistic, careful-pull factor) are assumptions.

## 6. Minimal telemetry additions needed for native learning (PLANNED, ask to Neon / #213)

All additions are default-off and attempt-scoped:

1. **Position on `boss_killed`** for every boss, not only the final one. Either add nullable `x, y, z` FLOAT columns to `companion_telemetry_events` in migration 004 before it merges, or encode `x,y,z` in `detail` (varchar96). Columns are preferred: they are typed and need no parser.
2. **Instance id in the 3 s position sampler** (#214), or a `dungeon_entered`-joined capture, so position samples are attempt-scoped instead of time-window-scoped.
3. **Target position on `nav_failure` / `pull target … unreachable`**, so a blocked edge is (tank cell → target cell), not just the tank's cell.
4. **When priors are wired (R3):** `prior_used` (map, waypoint index), `prior_failed` (class), `prior_disabled` (guard tripped). These close the loop for contradiction learning.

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
| `hearthcore/experience/export.py` | Ledger → `HCEXP 1` priors text |
| `mod-playerbots-companions/src/Bot/CompanionExperienceLogic.h` | Pure C++17 reader and decisions; **not included anywhere** |
| `tests/test_experience.py` | 33 tests, including g++ `-Werror` with ASan/UBSan, 24 adversarial files, 20k-case fuzz and the review regressions |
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
