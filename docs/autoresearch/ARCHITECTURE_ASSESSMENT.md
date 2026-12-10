# AutoResearch architecture assessment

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
- Tests: see "Test counts" in `PILOT_RESULTS.md` for the numbers measured when this was moved onto master.
- `hearthcore/crucible/` is **not on master yet** (it arrives with #213/#214). Mentions of Crucible below describe a
  planned component, not present code.

Source assessed: `karpathy/autoresearch` at revision `228791fb499afffb54b46200aca536f79142f117` (2026-03-25),
cloned read-only and never executed. Treated as untrusted data. Line numbers below are from that revision.

## Verdict

**Adopt the pattern, not the code.** The pattern fits Hearthcore for one class of work: small, deterministic,
header-only C++ logic that has a seeded workload and an independent correctness check. It does not fit live gameplay
tuning, anything non-deterministic, or anything that needs a running worldserver.

The upstream protects its evaluator with instructions only. That is not enough when the editor is an agent that wants a
better number. Hearthcore adds five things the upstream lacks: (1) a diff allowlist plus pinned hashes for the
evaluator, (2) a hard correctness gate that runs before any speed is measured, (3) a noise floor and paired
statistics instead of one number, (4) an independent holdout the worker cannot read, (5) a hash-chained ledger that
keeps every failure.

## What the upstream does

| Property | Where | Note |
|---|---|---|
| One protected evaluator file, one editable file | `program.md:29` ("Modify `prepare.py`. It is read-only"); `train.py:26` imports from `prepare` | Protection is an instruction to the agent. Nothing enforces it. |
| Fixed constants and pinned validation data | `prepare.py:30-32` (sequence length, 300 s budget, eval tokens), `prepare.py:43-44` (`VAL_SHARD`), `prepare.py:127` (train excludes the validation shard) | Good idea: the metric cannot be moved by the editor if the file is truly fixed. |
| One scalar metric computed by the protected file | `prepare.py:344` `evaluate_bpb`; `train.py:613` calls it; `train.py:621-623` prints it | One number, one run, no interval. |
| Fixed wall-clock budget per experiment | `program.md:23`; `train.py:540-603` | Makes runs comparable on one machine. |
| Keep or discard through git | `program.md:103-104` (advance the branch, or `git reset`) | Discarded commits leave the branch. Their content is lost to the record. |
| Results log kept untracked | `program.md:66-87`, `program.md:102` | `results.tsv` is not committed. No integrity check. |
| Crash and timeout rules | `program.md:101`, `program.md:108`, `program.md:110`; `train.py:570` (NaN or loss above 100 aborts) | Crash is a status in the log. |
| Simplicity criterion | `program.md:37` | A judgement call, not a gate. |
| Never stop | `program.md:112` | Fits a GPU you own. Does not fit a shared VM with budgets. |

## Gaps that matter here

1. **Evaluator protection is honor-based.** An agent can edit `prepare.py` and the loop will not notice.
2. **No tamper evidence.** The log is a plain untracked file.
3. **No noise floor.** One run decides keep or discard. On this VM two identical binaries differ by up to 60% between
   single runs (measured while building this loop), so a one-run rule would "accept" noise.
4. **No holdout.** Repeated keep/discard against one fixed validation set overfits that set (winner's curse).
5. **No correctness gate.** The metric is the only judge. Our case needs "same behaviour" as a precondition.
6. **GPU and PyTorch.** Not available, not wanted. Hearthcore rule: Python standard library and `g++` only.

## Reuse versus adapt

| Need | Upstream | Existing Hearthcore piece | Decision |
|---|---|---|---|
| Protected evaluator | `prepare.py`, by instruction | none | **Adapt.** `hearthcore/autoresearch/guard.py:72` (`check_diff`) allows exactly one file; evaluator files are pinned by SHA-256 in the lock (`engine.py:130` `verify_evaluator`) and are read from the locked git revision, never from the candidate tree. |
| Speed statistics | one number | `hearthcore/atlas/stats.py:43` `bootstrap_diff_ci` | **Reuse.** Paired log ratios per ABBA block go through the Atlas bootstrap (`measure.py:50` `summarize`). |
| Pre-registered plan, adoption grade | none | `hearthcore/atlas/compare.py:52` `Plan`, `:97` `plan_sha256`, `:313` `grade_of` | **Reuse the idea.** The gate and budgets are frozen into the ledger LOCK entry (`engine.py:155`). A direct call into Atlas `Plan` is future work: Atlas plans describe bot-population runs, not microbenchmarks. |
| Correctness | none | `tests/blackboard_oracle.py` (749 lines), `tests/test_blackboard_mutants.py` (20 mutants), `tests/native/blackboard_oracle_driver.cpp` | **Reuse unchanged** as protected evaluator files. The loop adds differential equivalence against the original baseline and a full-output checksum. |
| Behaviour evidence | none | planned, not on master: `hearthcore/crucible/` (`compare.py` `perm_pvalue`, `tradeoff_guard`, `compare_runs`; `evidence.py` `write_bundle`, `validate_bundle`), file:line as cited on the unmerged branch | **Not used in the pilot.** The pilot target is pure logic. Crucible is the behavioural half of the future work (see `FUTURE.md`). |
| Result log | `results.tsv` | none | **Adapt.** `ledger.py`: append-only JSON lines, each line hashes the one before (`ledger.py:101` `verify_lines`). |
| Train/validation split | pinned shard | none | **Adapt.** Dev workloads are in `program.json`. Holdout shapes and seeds come from an HMAC of a private salt (`blackboard.py:60`). |
| Fixed budget | 5 minutes of GPU | none | **Adapt.** Per-experiment timeout, experiment count, total wall clock, one pinned core, `nice -n 10`, one measurement at a time (`engine.py:90`, `:364`). |
| Never stop | prompt text | none | **Replace.** The loop stops at the budget and writes a STOP entry (`engine.py:349`). |
| Keep or discard | git commit and reset | git worktrees | **Adapt.** Every candidate is a real commit. Discarded commits stay reachable. Only ACCEPTED commits go to the candidates branch. |

## Licence status

`README.md:92` of the upstream says "MIT". The repository has **no LICENSE file** and `pyproject.toml` has no licence
field. Without the licence text, the grant is not documented where a user can rely on it. Decision: **concepts only.**
No upstream code, text, constants or file structure was copied into Hearthcore. The pattern (one protected evaluator,
one editable file, a program written by a human, keep or discard) is an idea, not protected expression. If the owner
wants to reuse any upstream file later, ask upstream for a LICENSE file first.

## Threat model of the adapted loop

| Attack or failure | Control | Where tested |
|---|---|---|
| Candidate edits the oracle, benchmark, program, evaluator code or ledger | Diff allowlist; candidate is not built | `test_autoresearch_engine.Tamper` |
| Candidate hijacks the clock, adds hidden state, heap, I/O, assembly, macros | Source lint on the one editable file | `test_autoresearch_guard.Lint` |
| Candidate changes behaviour but is faster | Differential vs the original baseline (about 2000 seeded cases plus boundary and non-finite cases), independent invariants, metamorphic checks | `test_autoresearch_native` |
| Candidate leaves stale data in unused output slots | Benchmark hashes every output slot after filling the output object with garbage | `test_autoresearch_native` |
| Noise looks like a gain | ABBA pairing, A/A noise floor sets the adoption margin | `test_autoresearch_measure` |
| Dev set overfitting | Holdout run only for dev winners; shapes and seeds not in the repository | `test_autoresearch_engine.Outcomes` |
| Oracles stop catching defects on the candidate | Mutation guard on every would-be accept | `test_autoresearch_native` |
| Evaluator edited after the lock | Hashes in the LOCK entry; run refuses (`EvaluatorDrift`) | `test_autoresearch_engine.Locking` |
| Ledger rewritten | Hash chain; append refuses a broken chain; anchor hash recorded outside the file | `test_autoresearch_ledger` |
| Runaway loop | Budgets, timeouts, lock file for one measurement at a time | `test_autoresearch_engine.Budgets` |

## Limits that remain (stated, not hidden)

- **Same-user isolation.** The loop runs as one OS user. A process with that user's rights can edit protected files
  outside git, read the holdout salt, or rewrite the whole ledger chain. Real isolation needs a separate uid, a
  container, or read-only mounts, and the ledger head hash anchored somewhere the worker cannot reach.
- **Multiple comparisons.** Many candidates are tested against one margin. The holdout reduces, but does not remove,
  the chance that a lucky candidate wins.
- **Mutation guard anchors are text.** A candidate that rewrites a mutated code region makes that mutant inapplicable.
  The result records "anchor lost" and requires a minimum number of applied mutants.
- **Microbenchmark on a shared cloud VM.** Not a live worldserver measurement.
