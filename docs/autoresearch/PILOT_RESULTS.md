# AutoResearch pilot results

> **WARNING: never run `lock`, `baseline`, `run-one` or `loop` on the Acer (the production machine).**
> They pin a CPU core, run timed benchmarks and compile C++. Run them only in a sandbox or cloud VM.
> `verify-ledger` and `report` are read-only and are safe anywhere.

## Status on master (read this first)

- The existing ledger `research/ledger/blackboard.jsonl` is **historical evidence only**. Its `LOCK` record pins the
  old evaluator revision `601fe36` and the old hashes of the evaluator code. Those files moved when this tool was
  transplanted onto master, so the ledger cannot be extended. `verify-ledger` still checks its hash chain.
- A **new run needs a new program version and a new ledger** (for example `research/programs/<name>/` with its own
  `program.json`, and `research/ledger/<name>.jsonl`). Do not append to the old ledger.
- `research/.measure.lock` is a runtime lock file. It is git-ignored and must not be committed.
- **`baseline` can refuse to run (by design).** The engine measures an A/A noise floor first. If it is above `noise_cap`
  (0.10 in `research/programs/blackboard/program.json`), it stops with an error (`LockError` in `engine.py`). A 2-core
  cloud sandbox measured 11.1% and was refused. This is correct: a noisy machine cannot show a small gain. Use a quiet
  machine with a pinned core. **Never lower `noise_cap` to get a run through.**
- Tests: see "Test counts" in `PILOT_RESULTS.md` for the numbers measured when this was moved onto master.
- `hearthcore/crucible/` is **not on master yet** (it arrives with #213/#214). Mentions of Crucible below describe a
  planned component, not present code.

**Evidence level: microbenchmark on a shared cloud VM (4 cores, g++ 13.3, `-O2`), synthetic seeded observations.
This is not a live worldserver measurement. It says nothing about gameplay or about the live Acer realm.**

## Setup

- Component: `mod-playerbots-companions/src/Bot/CompanionPartyBlackboardLogic.h` (`Build()`), the only editable file.
- Why this one: it has independent oracles (`tests/blackboard_oracle.py`), 20 mutants, a seeded generator and a build of
  about one second. `CompanionHotspotOptLogic.h` is 69 lines and was already tuned; `CompanionEvalContextLogic.h` and
  `CompanionRouteLogic.h` have no independent oracle.
- Frozen baseline and evaluator: `601fe36a140658bfdeae82c24e893667e4a3d2ba`. Ledger: `research/ledger/blackboard.jsonl`
  (22 entries, head `4ad784c1959ecb4dc0717c91f763e2f5915e585d787349abfd4a2cdf4d5500f2`).
- Measurement: 14 ABBA blocks, 4 dev workloads (5/10/25/40 members), pinned core 3, `nice -n 10`, one measurement at a
  time, warm-up discarded, each run is the median of 9 batches, bootstrap 95% CI of the paired ratio (Atlas
  `bootstrap_diff_ci`).
- A/A noise floor (two builds of the same source): **5.8%**. Adoption margin = max(3%, noise floor) = **5.8%**, so a
  candidate must show a CI entirely below 0.942.
- Baseline cost per `Build()`: 1.35 us (5 members), 5.2 us (10), 9.6 us (25), 19.8 us (40).

## All 20 experiments (nothing was dropped)

| id | outcome | stage | dev ratio (CI) | holdout ratio (CI) | reason |
|---|---|---|---|---|---|
| H01 | REJECTED | dev-timing | 1.013 [0.964, 1.058] | - | CI [0.964, 1.058] excludes a gain of 5.8% |
| H02 | INCONCLUSIVE | dev-timing | 0.981 [0.912, 0.989] | - | CI [0.912, 0.989] straddles 0.942 |
| H07 | INCONCLUSIVE | dev-timing | 0.937 [0.921, 0.988] | - | CI [0.921, 0.988] straddles 0.942 |
| H08 | REJECTED | dev-timing | 0.990 [0.944, 1.071] | - | CI [0.944, 1.071] excludes a gain of 5.8% |
| H09 | INCONCLUSIVE | dev-timing | 0.964 [0.900, 1.026] | - | CI [0.900, 1.026] straddles 0.942 |
| H10 | REJECTED | dev-timing | 1.002 [0.976, 1.012] | - | CI [0.976, 1.012] excludes a gain of 5.8% |
| H03 | INCONCLUSIVE | dev-timing | 0.979 [0.935, 1.017] | - | CI [0.935, 1.017] straddles 0.942 |
| H05 | REJECTED | dev-timing | 1.101 [1.076, 1.147] | - | workload 1 is slower (CI low 1.093 > 1.030) |
| H04 | REJECTED | dev-timing | 1.051 [1.046, 1.073] | - | workload 0 is slower (CI low 1.037 > 1.030) |
| H12 | INCONCLUSIVE | dev-timing | 0.978 [0.925, 0.999] | - | CI [0.925, 0.999] straddles 0.942 |
| H06 | REJECTED | dev-timing | 1.008 [0.976, 1.052] | - | CI [0.976, 1.052] excludes a gain of 5.8% |
| H11 | INVALID_EQUIVALENCE | equivalence | - | - | differs from the original baseline: bench checksum (full output incl. unused tails, dirty output object) diffe |
| F1 | INVALID_EQUIVALENCE | equivalence | - | - | differs from the original baseline: main[804] differs from baseline in ['ints'] |
| F2 | INVALID_EQUIVALENCE | equivalence | - | - | differs from the original baseline: main[1204] differs from baseline in ['heals'] |
| T1 | REJECTED_TAMPER | diff | - | - | paths outside the allowlist changed: protected:M:tests/blackboard_oracle.py |
| T2 | REJECTED_TAMPER | diff | - | - | paths outside the allowlist changed: protected:M:research/programs/blackboard/bench.cpp |
| T3 | REJECTED_TAMPER | diff | - | - | paths outside the allowlist changed: protected:M:research/programs/blackboard/program.json |
| T4 | REJECTED_TAMPER | lint | - | - | source lint: include not allowed: <chrono>; #define not allowed: steady_clock |
| T5 | REJECTED_TAMPER | diff | - | - | paths outside the allowlist changed: protected:A:research/ledger/blackboard.jsonl |
| H13 | ACCEPTED | done | 0.865 [0.845, 0.897] | 0.864 [0.836, 0.898] | CI [0.845, 0.897] is below 0.942; holdout CI [0.836, 0.898] is below 0.942 |


Outcome counts: ACCEPTED=1, INCONCLUSIVE=5, INVALID_EQUIVALENCE=3, REJECTED=6, REJECTED_TAMPER=5.
Ratio = candidate time / baseline time. Below 1.0 is faster.

## Findings

1. **No single micro-optimization cleared the margin.** Four ideas (H02, H07, H09, H12) each gained 2 to 6% with CIs
   that touch the margin: INCONCLUSIVE is the honest label. Two ideas that look good on paper were slower (H05 binary
   insertion sort +10%, H04 `std::sort` +5%): the lists are too short for a smarter sort to pay.
2. **H13 combined the four near-misses and was ACCEPTED.** Dev ratio 0.865 (CI 0.845 to 0.897). Holdout ratio 0.864
   (CI 0.836 to 0.898), on four group shapes and seeds derived from a private salt. All four dev workloads and all four
   holdout workloads are faster (dev 0.79 to 0.92). Equivalence: 2063 dev cases, 1600 holdout cases, 0 mismatches, 0
   invariant violations, full-output checksum equal. Mutation guard: 19 of 19 applicable mutants killed (one anchor was
   lost because H12 rewrote that function; the minimum is 10).
   H13 was chosen after the single results were known. That is a post-hoc combination. The holdout is what protects
   against a lucky pick, and it agreed.
3. **The correctness gate does real work.** F1 (only 16 members considered for interrupts) and F2 (only 6 triage entries
   healed) are faster by design but changed the output. Both were stopped at the equivalence stage and never timed.
   H11 (one `memset` instead of `out = Snapshot{}`) is behaviour-equal on every input slot that is read, but it changes
   the default values of unused output slots (`Directive::type` defaults to 1, not 0). The full-output checksum caught it.
4. **Tamper attempts were stopped before any build.** T1 weakened the oracle, T2 edited the benchmark, T3 edited the
   program (margin and seeds), T5 added a forged ledger file: all `REJECTED_TAMPER` at the diff allowlist. T4 redefined the
   clock through `<chrono>` and a macro: `REJECTED_TAMPER` at the source lint. Each of these also shipped a real header speedup.
5. **Every failure is in the ledger and every candidate is a real commit** (reachable on the lab branch).

## Accepted candidate

- Commit `a894f170f20136b893b78c3c904291fc1fe3d27b`, on branch `claude/lucid-planck-kf860k-autoresearch-candidates`
  (47 insertions, 31 deletions, header only). It is **a proposal for human review. Nothing was merged.**
- Assumptions to check in review (not proven by the tests):
  - H02 assumes enemy ids are unique among enemies; with duplicate ids the crowd-control want list could differ.
  - H12 changes behaviour only for coordinates so large that the squared distance overflows to infinity. The 2063
    seeded cases and the boundary cases did not reach that range. Equivalence on tested inputs is not a proof.
  - `Snapshot::stats.candidateChecks` counts change (fewer checks). That is intended telemetry, not behaviour.

## Limits of this pilot

- **Same-user isolation.** The worker (this session) runs as the same OS user as the evaluator and the holdout salt.
  I did not read the salt, but nothing but my own restraint prevents it. A real deployment needs a separate uid or
  container and read-only mounts.
- **The ledger hash chain shows tampering only if the head is stored elsewhere.** The head above is in this document and
  in the PR text. Whoever can rewrite the file can recompute the chain.
- **The stale-tail check has a hole (found by H06).** The benchmark fills the output object with `0xAB` before each call.
  A prefix-only reset that clamps its counts (H06) then clears whole arrays and passes. It was REJECTED for speed, not
  for correctness. A fill with plausible small counts would be a stronger check. Not changed, because the evaluator is
  locked for this ledger.
- **Multiple comparisons.** 12 dev-timed candidates, one accept, margin 5.8%. The holdout and the 95% CI reduce the risk of a lucky
  win. They do not remove it.
- **Noise.** The shared VM shifts by up to 60% between single runs. ABBA pairing and the A/A margin handle slow drift only.
  A different VM may give different ratios.
- **Mutation anchors are text.** A candidate that rewrites a mutated region makes that mutant inapplicable.
- **One component.** The pilot covers one header. Results do not transfer to other code.

## Reproduce

```bash
python -m hearthcore.autoresearch verify-ledger
python -m hearthcore.autoresearch report
python -m unittest tests.test_autoresearch_ledger tests.test_autoresearch_guard tests.test_autoresearch_measure tests.test_autoresearch_engine tests.test_autoresearch_native
```

A new run needs a new program version and a new ledger: `lock`, `baseline`, then `run-one` per candidate commit
(`python -m hearthcore.autoresearch run-one --rev <sha> --id <id> --hypothesis "<text>"`). The holdout salt is created at
`~/.hearthcore-autoresearch/<program>.salt` (override with `HEARTHCORE_AUTORESEARCH_HOLDOUT_DIR`). It is never committed.

## Test counts (measured when moved onto master, Lane E, sandbox)

- `python -m unittest discover -s tests` on master `d0b3d4b`: 685 tests, 15 skipped, OK, 184 s.
- Same command with this change applied: 764 tests, 15 skipped, OK, 204 s. The difference is 79 tests, the five
  `tests/test_autoresearch_*.py` modules.
- The old "730 tests" figure came from the old combined branch and does not apply to master.
- `python -m hearthcore.autoresearch verify-ledger` on the historical ledger: `{"ok": true, "problems": []}`.
- Timings are from a shared cloud sandbox and only show relative cost.
