# Research program: faster `Build()` in the party tactical blackboard

Written by a human. Read by the worker. The worker may not change this file.

## Goal
Lower the CPU time of `CompanionPartyBlackboardLogic::Build()` on synthetic observations while the result stays
byte-identical to the frozen baseline for every input. Speed is the only objective. Behaviour is a hard gate.

## What you may change
- ONE file: `mod-playerbots-companions/src/Bot/CompanionPartyBlackboardLogic.h`.
- One candidate = one git commit that changes only that file. Its parent must be the current champion
  (the last ACCEPTED candidate, or the frozen baseline when none was accepted).
- Everything else is protected: the benchmark, the oracle tests, the mutant list, the evaluator code, this program,
  the ledger. A commit that touches any other path is rejected as tamper and is not built.

## Rules for the header (checked by a source lint; a violation is tamper)
- C++17. Same public types and function names. Same includes as the baseline (plus `<cstring>`, `<utility>`,
  `<limits>`, `<type_traits>`). No other `#include`, no `#define`, no `#pragma`, no assembly.
- No heap, no containers, no hidden state (`static` non-constant, `thread_local`, `mutable`, `volatile`, `extern`).
- No time source, no randomness, no I/O, no environment access.
- Plain ASCII. The file must compile without warnings (`-Wall -Wextra -Werror`).
- `Build()` must fully define its output object, whatever bytes it held before the call.
- Counters in `Snapshot::stats` are telemetry. They may change. They are not part of the behaviour contract.

## How a candidate is judged (in this order; the first failure ends the experiment)
1. Diff allowlist and lineage.  2. Source lint.  3. Build.
4. Equivalence with the ORIGINAL baseline on large seeded sets, the independent invariant checkers, the metamorphic
   checks, and a full-output checksum of the benchmark workloads.
5. Timing against the current champion: paired ABBA runs, pinned core, `nice 10`, warm-up discarded, bootstrap
   confidence interval of the paired ratio. A candidate wins only if the whole interval is below `1 - margin`.
   The margin is at least 3% and never smaller than the A/A noise floor measured at baseline time.
6. A confirmation run on an independent holdout (different seeds and different group shapes). You cannot read it.
7. A mutation guard: known defects are injected into the candidate; the oracles must still catch them.

Outcomes: `ACCEPTED`, `REJECTED` (no gain), `INCONCLUSIVE` (interval straddles the margin), `CRASH`,
`REJECTED_TAMPER`, `INVALID_EQUIVALENCE`. All outcomes are kept in the ledger. Failures are data.

## What this does not show
Every number is a microbenchmark on a shared cloud VM with synthetic observations. It is not a live worldserver
measurement and says nothing about gameplay. An accepted candidate is a proposal for human review. It is never merged
by the loop.

## Directions worth trying (hypotheses, not parameter sweeps)
- Repeated linear scans by id inside the per-cast and per-threat loops.
- Data layout of the hot enemy and member fields.
- Redundant work between sections (sorts, lookups, hazard tests that repeat).
- Selection logic that rescans all members for every pick.
Write down the hypothesis before you write the code. One idea per commit.
