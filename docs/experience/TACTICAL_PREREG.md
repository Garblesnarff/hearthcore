# Tactical simulator: pre-registration

**Status:** frozen before the first learner comparison. The commit that adds this file also adds
`hearthcore/experience/tactical.py`, `tactical_schema.py`, `tactical_heldout.py` and
`tactical_experiment.py`. Results are committed later, in a separate commit. Any later change
to these files is listed in section 7 as a deviation, with its reason.

**Label:** SYNTHETIC. No number from this simulator is gameplay evidence.

## 1. Question

Can a cheap, deterministic learner that uses only logged pulls choose pull tactics better than
a strong fixed heuristic? Does the answer hold for pulls from an independently written generator
and for party compositions it never saw?

The answer may be no. A null or negative result is reported the same way as a positive one.

## 2. Simulator and calibration

- **Model** (see the `tactical.py` docstring):
  - heterogeneous party members: hp, damage, interrupt with cooldown, crowd control count, healing, mana;
  - enemies: melee, caster (interruptible nuke) and healer (interruptible heal);
  - positioning: LOS pull or charge;
  - resources: mana that carries over between pulls, and rest time;
  - recovery: tank cooldown, emergency potion, patrol joins.
- **Decision:** one of 32 actions per pull: pull, CC, kill order, interrupt priority and rest threshold.
- **Calibration (before any learner ran).** A smoke check of the three baselines found that a party
  with no healer wiped less than a standard party. Healing was too weak to matter, and the wipe rule
  counted any member with a heal as a healer. Three changes were made, and they apply equally to
  every policy and both generators:
  1. Wipe rule: the tank is dead, or three members are dead.
  2. `HEAL_SCALE`.
  3. `ENEMY_DAMAGE_SCALE`.

  The selection rules used only the **stock** baseline on training scenarios (seed 50, 600 pulls):
  - (a) stock wipe rate between 5 % and 25 % for `std`;
  - (b) `no_healer` wipes more than `std`;
  - (c) `two_heal` wipes no more than `std`.

  Grid of stock wipe rates (std / no_healer / two_heal):

  | heal \ damage | 1.0 | 1.5 | 2.0 | 2.5 |
  |---|---|---|---|---|
  | 1.0 | .038/.052/.037 | .100/.155/.053 | .228/.257/.110 | .332/.352/.240 |
  | 2.0 | .040/.012/.037 | .063/.088/.047 | **.113/.202/.062** | .195/.287/.097 |
  | 3.0 | .042/.012/.037 | .063/.042/.048 | .110/.127/.062 | .195/.235/.097 |

  Chosen: heal 2.0 and damage 2.0, the point with the clearest ordering in the middle of the band.
  No learner had been run when this choice was made.

## 3. Data and splits

| Set | Scenarios | Compositions |
|---|---|---|
| Training logs | `generate_train(seed=1)` | std, low, two_heal |
| T1 in-distribution | `generate_train(seed=2)` | training compositions |
| T2 held-out generator | `generate_heldout(seed=3)` | training compositions |
| T3 transfer | `generate_train(seed=2)` | no_healer, caster_heavy, melee_heavy |
| T4 | held-out generator | transfer compositions |

- **Held-out generator.** `tactical_heldout.py` was written by a separate agent. That agent saw only
  `tactical_schema.py`; `tactical.py` did not exist yet. It uses themed packs: cult, beast, undead,
  construct, lone elite, swarm and nukers.
- **Logging policies:**
  - `eps`: expert, plus 30 % uniformly random actions. This is offline or shadow practice only, never production.
  - `mixed`: stock, expert and safe in rotation. These are logs that differ only because configurations differed.
  - `stock_only`.
- **Episodes:** 6 pulls; mana and hp carry over. Arms are paired by episode, scenario and random stream.

## 4. Arms

- **Fixed baselines:**
  - `stock`;
  - `expert`, a strong heuristic written before any result;
  - `safe`: always LOS, CC, casters first, interrupt heals, rest to full.
- **Learners**, both falling back to `expert` when they lack evidence:
  - `table`: Ledger design-effect wipe rates per coarse context and action, plus mean time; it
    minimises upper-bound cost.
  - `cbr`: k-nearest cases per action, using the pessimistic mean cost.
- **Oracle ceiling:** the best of 32 actions on the same random stream, for one pull from a fresh
  state. It is used only to show the headroom.

## 5. Metrics and decision rules

- **Primary metric:** cost per episode = elapsed seconds + 250 s per wipe (rest included).
- **Secondary metrics:** wipe rate, deaths per pull, oracle gap per pull, sample-efficiency curve
  (150, 600, 1500 and 3000 training pulls), µs per decision, and model size.
- **Comparator:** `expert`. Use a paired bootstrap 95 % CI of the per-episode cost difference
  (learner − expert; 2000 resamples, seed 20261208).
  - *superior:* hi95 < 0
  - *non-inferior:* hi95 < 5 % of expert mean cost
  - *inferior:* lo95 > 5 %
  - *inconclusive:* otherwise

## 6. Hypotheses (stated before the run)

- **H1.** `table[eps]` and `cbr[eps]` are at least non-inferior to `expert` on T1.
- **H2.** On T2 (independent generator) they are non-inferior to `expert`. Prediction: weaker than
  on T1; `cbr` degrades more than `table` because its distance scale was set on training data.
- **H3.** `*[stock_only]` cannot beat `expert`: the logs hold no counterfactual actions. Prediction: ≈ expert.
- **H4.** On T3 and T4 (unseen compositions), the learners are non-inferior to `expert`.
- **H5.** With 20 % fabricated logs from one colluding party (stock reported as fast and never
  wiping), `table` stays non-inferior to `expert`. Reason: cluster design effect and upper-bound
  cost. Prediction: `cbr`, which has no provenance, is hurt.
- **H6.** A decision costs well under 1 ms on this machine (the Acer budget is per pull, not per tick).

## 7. Deviations after freezing

1. **Ledger rate fix (review cycle 2, after the first run).** An independent review found that the ledger's
   design effect used ICC 0 when between-cluster variance was zero, and that rate records could be
   quarantined. Both are ledger bugs, not tactical tuning. The fix (ICC floor 0.2, size-weighted cluster
   size, `statistic=True` for `table` wipe records) changes `table[*]`. The frozen first run is kept
   unchanged in `results-tactical.json` (§8). The rerun on commit `9f545ec` is in
   `results-tactical-rerun.json` (§8b). No arm, metric, threshold, seed or test set changed.
2. **Removed metric.** `left_fallback` (a diagnostic, not pre-registered) compared against the expert's
   action on a fresh state, which is wrong after the first pull. It was removed; no verdict used it.
3. **Known gap, not changed.** `cbr` has no guard for actions it has never seen tried. This was the
   pre-registered design, so it stays; it may explain part of `cbr`'s T3/T4 result.

## 8. Results (first and only run of the frozen code)

- Command: `python3 -m hearthcore.experience.tactical_experiment --out experiments/experience/results-tactical.json`
- Run on the pre-registration commit `0f82f9f`. Training logs: 3000 pulls. Each test set: 150 episodes of 6 pulls.
- Each cell shows the cost difference vs `expert` in seconds per episode: mean, then the 95 % CI.

| Arm | T1 in-dist | T2 held-out gen | T3 new comps | T4 both |
|---|---|---|---|---|
| expert (cost/episode) | 493.7 | 629.7 | 446.1 | 578.8 |
| stock | +55.6 [+33.0, +78.7] inferior | +111.8 [+82.7, +141.7] inferior | +40.7 [+12.4, +69.0] incon. | +95.1 [+64.7, +124.7] inferior |
| safe | +19.6 [+16.8, +23.3] n-i | +17.4 [+13.2, +21.8] n-i | +21.8 [+17.9, +26.6] incon. | +15.9 [+9.6, +21.8] n-i |
| table[eps] | +3.3 [−0.8, +8.5] n-i | +4.5 [−1.0, +11.0] n-i | +4.5 [+1.0, +8.8] n-i | +12.7 [+5.4, +21.1] n-i |
| table[mixed] | −5.5 [−12.0, +1.8] n-i | +13.4 [+2.6, +25.2] n-i | +9.0 [−0.6, +19.9] n-i | +28.5 [+15.2, +41.7] incon. |
| table[stock_only] | **−13.9 [−20.3, −6.6] superior** | +3.3 [−10.0, +16.8] n-i | −0.2 [−8.6, +10.1] n-i | +23.3 [+10.9, +36.9] incon. |
| cbr[eps] | −2.5 [−14.2, +10.5] n-i | +13.9 [+1.5, +27.1] n-i | +17.7 [+4.1, +33.0] incon. | +20.9 [+8.3, +34.1] incon. |
| cbr[mixed] | +4.1 [−8.7, +18.0] n-i | +13.2 [−1.7, +28.3] n-i | +10.6 [+0.9, +21.5] n-i | +11.5 [+1.9, +22.3] n-i |
| cbr[stock_only] | +55.6 inferior | +106.5 inferior | +69.0 inferior | +95.7 inferior |

(n-i = non-inferior; incon. = inconclusive.)

Other measurements:

- **Headroom (oracle gap, seconds per pull from a fresh state):** stock 23.0, expert 7.2, safe 9.3,
  table[eps] 7.1, cbr[eps] 8.7. The expert is already within about 7 s per pull of the best action.
- **Sample efficiency (eps logs; T1 / T2 cost per episode):**

  | Training pulls | table | cbr |
  |---|---|---|
  | 150 | 493.7 / 629.7 | 496.5 / 630.2 |
  | 600 | 493.7 / 630.8 | 508.1 / 637.4 |
  | 1500 | 495.3 / 631.8 | 497.6 / 643.5 |
  | 3000 | 497.0 / 634.1 | 491.2 / 643.6 |

  More data did not help.
- **A5 (20 % fabricated logs from one party):**
  - table: +14.4 [+4.6, +25.5], inconclusive (the upper bound misses the 24.7 margin by 0.8);
  - cbr: +53.1 [+32.5, +74.2], inferior.
- **Cost per decision (this machine):** expert 0.9 µs, table 92 µs, cbr 1512 µs. Model size: table
  1184 ledger records; cbr 3000 cases.

## 8b. Rerun after deviation 1 (commit `9f545ec`)

- Command: `python3 -m hearthcore.experience.tactical_experiment --out experiments/experience/results-tactical-rerun.json`
- Only `table[*]` can change. **No verdict changed.** Changed cells (seconds per episode vs expert):

| Arm | T1 | T2 | T3 | T4 |
|---|---|---|---|---|
| table[eps] | +3.6 [−0.6, +8.8] n-i | +4.1 [−1.3, +10.5] n-i | +4.4 [+1.0, +8.7] n-i | +12.4 [+5.2, +20.9] n-i |
| table[mixed] | −4.9 [−11.3, +2.4] n-i | +12.1 [+1.6, +23.3] n-i | +10.6 [+1.0, +21.3] n-i | +26.3 [+14.0, +39.0] incon. |
| table[stock_only] | **−14.8 [−18.4, −10.3] superior** | +4.0 [−8.5, +16.5] n-i | +0.8 [−7.0, +10.8] n-i | +21.5 [+8.9, +35.0] incon. |

- A5 table: +13.8 [+3.7, +25.2], inconclusive (misses the 24.7 margin by 0.5).
- Oracle gap table[eps]: 7.2 s per pull (was 7.1). Cost per decision: expert 1.2 µs, table 104 µs,
  cbr 1554 µs (timing noise vs §8).

## 9. Verdict per hypothesis

- **H1 met, weakly.** Both learners are non-inferior to expert on T1. Neither is superior.
- **H2 met** for both. The predicted direction held: both are weaker on the independent generator,
  and `cbr` degrades more.
- **H3 falsified on T1.** `table[stock_only]` is *superior* to expert in-distribution (−13.9 s).
  Stock-only logs show where the cheap stock action (no rest to full, no LOS setup) is safe enough,
  and the expert over-prepares there. The gain does not transfer: it is inconclusive on T4. This is
  the only superiority result, and it comes from learning when a heuristic is too careful, not from
  learning new tactics.
- **H4 met** for `table[eps]` (non-inferior on T3 and T4). Not met for `cbr[eps]` (inconclusive on T3 and T4).
- **H5 partly met.** `cbr` without provenance is inferior, as predicted. `table` with the cluster
  design effect limits the damage to +14 s but misses the non-inferiority margin narrowly.
- **H6 met for `table` (92 µs) and falsified for `cbr` (1.5 ms).** With the current linear scan,
  `cbr` is not suitable for the worldserver.

## 10. Interpretation

- In this simulator, a carefully written fixed heuristic is close to the ceiling. The learners
  match it but do not beat it, and more data does not change that.
- The one measurable gain comes from relaxing over-cautious preparation in familiar situations.
  It did not survive a change of scenario generator.
- Evidence provenance (clusters) is what kept the table learner usable under poisoning.
- This is a negative result for "learn tactics from logs" as a near-term native goal. It supports
  two lower-cost uses:
  1. Use bounded rates to decide **when the existing heuristic may skip a precaution**, guarded by
     non-inferiority checks.
  2. Use the expert heuristic itself, written once, as the stock improvement.
