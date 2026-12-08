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

None yet.
