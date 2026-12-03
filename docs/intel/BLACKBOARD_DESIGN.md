# Party tactical blackboard: design

Status: component and tests exist. It is NOT wired into any server module. No gameplay result exists.
Supersedes the blackboard sketch in `ARCHITECTURE_OPTIONS.md` (do not delete that file).

## 1. Evidence levels

| Level | What exists for the blackboard | Result |
|---|---|---|
| Source inspection | Upstream and overlay reading in `PLAYERBOT_AI_AUDIT.md` | done (SRC) |
| Unit test (pure logic) | `tests/test_intel_party_blackboard.py`, 29 tests | pass |
| Differential test (C++ vs Python reference) | random observations, byte-equal output | pass, no mismatch |
| Mutation test | 4 mutants of the header | all detected |
| Native syntax check against AzerothCore headers | not applicable: header has zero AzerothCore includes | n/a |
| Native compile and link in the server | not done | NOT DONE |
| Isolated gameplay (Crucible) | 8 scenario definitions, NOT EXECUTED | NOT DONE |
| Live | none | NOT DONE |

Passing unit tests do not show a gameplay improvement. Cost figures below are a MICROBENCHMARK on a cloud VM,
not a server measurement.

## 2. What it is

`mod-playerbots-companions/src/Bot/CompanionPartyBlackboardLogic.h`. Header-only C++17. No AzerothCore types.
One publisher writes an `Observation` (plain ids and numbers). `Build()` returns an immutable `Snapshot`. Bots read it.

The snapshot holds: primary kill target, per-target "stop damage" flags, interrupt assignments, threat alerts
(tank must taunt), heal triage, tank-healer pairing, low-mana healers, crowd-control casters, hazard states and
encounter directives (avoid area, spread, stack, switch target, protect member, stop damage, cover).

## 3. Upstream cost table

| Calculation today | Done per | Evidence |
|---|---|---|
| Attacker list (`AttackersValue`, cached about 1000 ms) | bot | SRC audit sec. 1 (Values cached per bot) |
| Heal target pick (`PartyMemberToHeal`, percent based) | bot | SRC audit finding 5 |
| Interrupt choice (each bot tests the enemy cast list) | bot | SRC audit sec. 3 |
| Hazard / avoid-aoe search | bot, human master only | SRC audit finding 3 |
| Kill order (overlay lead mode, raid icons) | group (lead tank) | SRC `CompanionLeadStrategy.cpp` |

With N bots, the per-bot rows run N times per cycle. The blackboard runs them once. Share of server tick time:
HYPOTHESIS. Not measured natively.

MICROBENCHMARK (cloud VM, g++ -O2, `tests/native/party_blackboard_bench.cpp`, one `Build()` call):

| Party | ns per Build |
|---|---|
| 5 members, 6 enemies | 526 |
| 10 members, 12 enemies | 795 |
| 25 members, 24 enemies | 1843 |
| 40 members, 32 enemies | 3462 |

At one build per 500 ms per group this is under 0.001 % of a tick. This says Build is cheap. It does not say the whole design is faster.

## 4. Invariants

- Single publisher per `(groupId, instanceId)`. Readers advise only.
- Immutable snapshot. Total-order keys that end in the id: input order never changes output (tested by shuffling).
- Fixed arrays. Oversize input is clamped and `truncated` is set. No heap use.
- Integer decision arithmetic (permille, milliseconds, squared distances). Needed for byte-equal C++ and Python.
- No time source, no random, no I/O, no lock. Caller passes `nowMs`.
- No LLM call per tick. Encounter rules come from an offline file.

## 5. Cache and invalidation

A snapshot is usable only when `IsUsable(snapshot, nowMs, groupId, instanceId, rosterHash)` is true: not older than
`maxAgeMs` (2000), same group, same instance, same roster hash, and `valid`. `Board::Invalidate` is called on wipe,
instance reset, roster change and lead-tank change. Epoch increases on each publish.

When not usable, a bot MUST use its existing per-bot logic. The blackboard can never be the only path.

## 6. Thread safety

Not thread safe by design. Playerbot updates run on the map thread. Own one `Board` per `(groupId, instanceId)`
and publish and read on that thread. Do not reuse the global `gStateMutex` maps for it. If a later design needs
cross-thread access, add it in the adapter, not in this header.

## 7. Adapter points (not written)

Class strategies keep their tables. The blackboard adds advice at these points only:

1. Trigger: "snapshot says I am the interrupter" raises the interrupt action.
2. Multiplier: zero damage actions when `MustStopDamage(target)`; zero heals for a target another healer owns.
3. `Value<>` wrapper: primary target and heal target read the snapshot first, fall back to the stock value.
4. Lead strategy: publisher calls `Board::Publish` from the lead tank update.

Config, default off: `AiPlayerbot.Companion.Blackboard.Enable = 0`, `.MaxAgeMs = 2000`, `.ReactionMs = 400`.

## 8. Risks

| Risk | Control |
|---|---|
| Stale advice causes wrong action | maxAgeMs, epoch, invalidation, fallback |
| Two bots take one assignment | assignments are decided once in Build, keyed by id |
| Upstream refactor breaks the adapter | header has no upstream includes; only the thin adapter touches upstream |
| Win is only cost, not competence | Crucible A/B on `bb-*` scenarios gates each step |
| Overlay mirror is incomplete (`HEARTHCORE-GAPFILL`) | the Acer must receive a copy of the header when wiring starts; `--mirror-cpp` globs `Companion*.h` |
| Determinism lost by float use | decision math is integer; only distances use squared compare |

Upstream compatibility: pinned core `7f12e89e`, module `7bae1b5c` (inferred in PR #183). The header was not built against them.

## 9. Harness record format

`tests/native/party_blackboard_harness.cpp` reads text records on stdin and prints canonical lines. The Python
reference `hearthcore/intel/party_blackboard.py` reads the same records. Records start with a letter tag:
`OBS` (time, group, instance, main tank), `M` member, `E` enemy, `T` threat, `C` cast, `H` hazard, `R` rule, `V` roster
value. Output lines: `VALID KILL PRIMARY NODMG INT THREAT TRIAGE HEAL TANKHEALER LOWMANA CC HAZARDS HAZ DIR STOPALL STATS`.
Field order is defined by `parse()` and `dump()` in the Python file. Both languages must print identical bytes.

## 10. Reproduce

```
python -m unittest tests.test_intel_party_blackboard
g++ -std=c++17 -O2 -I mod-playerbots-companions/src/Bot tests/native/party_blackboard_bench.cpp -o /tmp/pbb && /tmp/pbb
```

Scenario definitions: `python -m hearthcore.intel.blackboard_scenarios`. All eight are DEFINITION ONLY, NOT EXECUTED.
