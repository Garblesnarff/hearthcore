# Where AutoResearch could go next (proposals, nothing here is built)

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

The pilot (`PILOT_RESULTS.md`) shows the loop on one pure C++ header. This file lists five larger uses. For each one it
names what the worker may edit, what must be protected, and which Hearthcore tool supplies the evidence.

**Evidence split.**
- **Atlas = computational evidence.** Time, memory, tick cost, slow ticks, population scaling. Repeated runs, paired
  comparison, confidence intervals, plan hash, adoption grade (`hearthcore/atlas/`).
- **Crucible = behavioural evidence.** Did the bots do the right thing: scenarios, invariants, outcomes, trade-off guard,
  sealed evidence bundles (`hearthcore/crucible/`, **not on master yet**; planned in #213/#214).
- **Oracles and mutants = correctness evidence** for pure logic (the pilot uses these).

A change may be called an improvement only when it has the evidence type that matches the claim. A speed number never
supports a behaviour claim. A synthetic scenario never supports a claim about live players.

## 1. Native server optimization

- **Editable:** one hot header or source file in `mod-playerbots-companions/` per program (like the pilot).
- **Protected:** microbenchmark, oracle, mutants, differential baseline, lint rules.
- **Evidence:** oracles for equivalence. Atlas for the real tick cost once a disposable lab server exists.
- **Needs first:** a second pure-logic component with a seeded workload. Candidates already in the tree:
  `CompanionEvalContextLogic.h`, `CompanionRouteLogic.h`. They need their own independent oracles before they are fit.
  `CompanionHotspotOptLogic.h` is only 69 lines and was already tuned.
- **Risk:** a faster function that is not on the hot path. Check with Atlas slow-tick data before spending the budget.

## 2. Class combat competence

- **Editable:** one strategy or priority table per class (data or a small header), never the scenario files.
- **Protected:** Crucible scenario set, invariants, scoring, seeds, the dummy and target definitions.
- **Evidence:** Crucible (behavioural). Atlas only as a cost guard so a smarter rotation does not blow the tick budget.
- **Needs first:** a class-level scenario family with ground truth that is not the same number the worker optimises.
  Use the Crucible `tradeoff_guard` so "more damage" cannot hide "more deaths".
- **Risk:** reward hacking (kill faster by pulling extra mobs). Holdout scenarios with different mob counts are required.

## 3. Dungeon and raid tactics

- **Editable:** encounter rule data (`EncounterRule` records: spread, stack, interrupt, avoid area, cover) per boss, loaded
  from an offline file. Rules are data, so a candidate is a data diff that is easy to review.
- **Protected:** the encounter simulator or capture format, the scoring spec, the holdout bosses.
- **Evidence:** Crucible Deadmines-style capture analysis for behaviour. The blackboard oracles check that the rule engine
  still obeys its own invariants (no move into a hazard, one move per member).
- **Needs first:** more than one scripted encounter, with ground truth from real captures from the lab realm.
- **Risk:** overfitting a boss script. Holdout is a different encounter, not a different seed.

## 4. Profession and economy

- **Editable:** planner heuristics (what to craft, when to sell) in `hearthcore/`, pure Python.
- **Protected:** a deterministic economy simulator with fixed price series and seeds.
- **Evidence:** the simulator is a model. It supports "better under this model", never "better in the real economy".
- **Needs first:** the simulator itself. It does not exist. Never test against the live auction house or a live character.
- **Risk:** the worker finds an exploit of the model. Mutation tests on the simulator are the guard.

## 5. Bot population scaling

- **Editable:** scheduling, sampling or batching knobs in one native or Python file.
- **Protected:** Atlas run plan, population sizes, seeds, the cost metrics.
- **Evidence:** Atlas (computational): tick time, memory, slow ticks across bot counts. Crucible only to show the bots still
  behave (a guard, not the goal).
- **Needs first:** the disposable cloud lab server and a repeatable population start. Holdout = bot counts the worker
  never sees.
- **Risk:** one shared VM is noisy. Use the A/A noise floor from this pilot and refuse to adopt inside it.

## Integration requirements for any of these

1. **Real isolation.** Run the worker and the evaluator as different OS users or containers. Mount the evaluator and the
   holdout salt read-only for the worker. The pilot cannot enforce this.
2. **Anchored ledger.** Publish the ledger head hash after every session (PR text, a signed tag, an external log). The
   hash chain only shows tampering when the head is stored where the worker cannot rewrite it.
3. **No automatic merge.** ACCEPTED means "worth a human review". The loop never merges, deploys or pushes to `master`.
4. **Budgets in the program.** Experiment count, wall clock, per-run timeout, one measurement at a time, `nice`.
5. **Cost control.** No paid API in the loop. The pilot uses only `g++` and the Python standard library.
6. **One program, one ledger.** A changed gate or workload is a new program version with a new ledger, not an edit.
7. **Review pack per accepted candidate.** Diff, ledger entry, holdout result, mutation-guard result, and the list of
   assumptions the candidate makes.
