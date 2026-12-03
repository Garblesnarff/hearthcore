# Blackboard adversarial validation (VAL-E)

Subject: `CompanionPartyBlackboardLogic.h` and its Python reference (PR #212 branch `claude/lucid-planck-kf860k-int-e-blackboard`).
Evidence level: unit and logic tests against independent oracles on synthetic input, compiled with g++ -std=c++17 -Wall -Wextra -Werror.
Not native compile of the server. Not gameplay.

## 1. Why the old tests could not find these defects

The 29 existing tests compare the C++ header with the Python reference byte for byte. The reference was written from the same design and has the same structure, so a shared mistake passes. One test (`naive_primary`) even encoded the expiry defect D3 in its own model. Agreement is not correctness.

## 2. Oracle independence argument

`tests/blackboard_oracle.py` does not import `hearthcore.intel.party_blackboard` and shares no code with the header. Its checks come from the design document and header comments, and are written as set equalities, exclusivity, eligibility, maximality and ordering rules, not as a second implementation of the algorithm. The checks are: bounded sizes; kill order is alive-minus-protected with the documented score order; protected enemies never focused; interrupt casts equal the qualifying casts, each member holds at most one slot, eligibility (alive, ability, cooldown, finite range), maximality (no free qualifying member while a slot is empty), ordering; threat alerts equal the recomputed set; triage equals the recomputed set; heal set equals usable healers, no dead or absent target, no idle healer while a target is uncovered; tank healer only for a living tank; crowd-control eligibility and maximality; hazard membership, safe point is safe and on the search ring; at most one movement directive per member, none into a hazard, safe point wins; directive list never truncated. Independence is limited: the scoring weights (`naive_score`) and the search steps are restated from the header comments, so a wrong weight in the design would not be caught. Weights are tuning, not logic.

Metamorphic relations (also independent): input order does not matter; time translation (including wrap through 2^32) shifts absolute outputs and changes nothing else; removing dead units changes no decision; non-finite coordinates are never chosen.

## 3. Results

| Item | Count |
|---|---|
| Generated situations per run | 16 000 (sizes 5, 10, 25, 40; three flavours; seed `BLACKBOARD_ORACLE_SEED`, default 20260101) |
| Invariants checked per situation | 57 codes (see `check()` in the oracle) |
| Scenario tests | 22 |
| Mutants | 20, all killed by oracles (19 by invariants, 1 by the wrap metamorphic relation), none by the differential test |
| Equivalent mutants identified | 0 |
| Before the fixes | 15 distinct oracle codes failed on the generated corpus (thousands of violations) |
| After the fixes | 0 violations |

## 4. Defects (ranked)

| # | Sev | Defect | Found by | Fix |
|---|---|---|---|---|
| D1 | High | A SwitchTarget rule produced a FocusTarget directive even for an enemy that is crowd-controlled and breaks on damage. A bot following the directive would break the crowd control | DIR7, scenario | focus directive only when the target is in the kill order |
| D2 | High | `Dist2 > range*range` accepts NaN, so a member with a NaN position or range qualified as an interrupter or crowd-control caster | non-finite variants, mutant | `detail::InRange`: finite positions and range >= 0 |
| D3 | High | Expired rules (`untilMs` in the past) stayed active: stop-damage, switch, protect and area-avoid rules acted after expiry. The header itself documents `untilMs` as expiry | KILL5, STOP1, TRI1, DIR* | `ruleActive` ignores a rule whose deadline has passed |
| D4 | High | A healer was reserved for a dead or absent main tank | TANK1 | reserve only for a living tank |
| D5 | Medium | Directive truncation depended on member input order and on rule order. With 40 members and 3 rules the list hit 96 and dropped directives silently apart from a flag | DIR9, scenario | one movement slot per member makes truncation unreachable (<= 40 + 1 + 16 + 16) |
| D6 | Medium | A member received several MoveTo directives from Stack, Spread and Cover rules at once | DIR9 | first rule in canonical order wins, safe point beats rules |
| D7 | Medium | Stack, Spread and Cover could send members into an active hazard; a member inside a hazard got both a safe point and a rule move | DIR4, DIR5 | destination in a hazard (with margin) or non-finite is refused |
| D8 | Low | Protect directive issued for a dead or absent member | DIR8 | refused |
| D9 | Medium | Clock wrap: deadline comparisons used plain `<`/`>` and subtraction in `Build`, the interrupt tie-break and `MustStopDamage`. A 32 bit millisecond clock wraps after about 49.7 days, so a long-running server flips decisions once | wrap metamorphic test, native test | `detail::After` and `EarlierThan` (valid for spans below 2^31 ms) |

Python reference changed in lockstep for D1 to D9. The 29 existing differential tests still pass (one test model corrected for D3).

## 5. Design gaps (not fixed, documented)

- G1 Silence, stun, line of sight and heal range are not representable in the observation. An interrupter that is silenced or stunned looks eligible. Needs an observation field per member (`canCast` or similar) before any live use.
- G2 `interruptible` source is unverified upstream (see BLACKBOARD_NATIVE_BOUNDARY.md section 2).
- G3 One timestamp for the whole observation. Individual facts (a cast read 300 ms before the rest) have no own age.
- G4 Cross-duty overlap: a member can be assigned both an interrupt slot and a crowd-control job. The snapshot does not coordinate them.
- G5 The stop-damage alert is derived from threat only; it ignores whether the holder is the main tank (a tank role is excluded by `IsDamageDealer`, so this is safe for tanks, but off-tanks marked Other are treated as damage dealers).
- G6 Scoring weights are unvalidated against real encounters. Only Crucible can say if the kill order improves play.

## 6. Reproduce

```bash
python3 -m unittest tests.test_blackboard_oracle tests.test_blackboard_mutants tests.test_intel_party_blackboard
BLACKBOARD_ORACLE_SEED=7 BLACKBOARD_ORACLE_CASES=5000 python3 -m unittest tests.test_blackboard_oracle
```
