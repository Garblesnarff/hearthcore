# Memory efficiency

**BLUF:** Per-bot memory is not measured. Source shows per-bot `unordered_map<std::string, T*>` context maps (`NamedObjectContext.h:129,163,204-213`) that grow as named values/triggers/actions are touched. HYPOTHESIS for size.

## Measure on the Acer (staging server, no code)
1. Baseline: `grep VmRSS /proc/<pid>/status` at 0 bots, then after each step (50, 100, 200).
2. Per-bot marginal = (RSS_N - RSS_0)/N. Include `smaps_rollup` Pss.
3. Allocation attribution: `heaptrack ./worldserver` (LGPL, ef86ce5 reviewed) on a staging run, or valgrind massif. Look for `NamedObjectContext`, `ActionNode`, `Event`, `std::string` growth.
4. Record via `ops/atlas/sample-host.sh` (RSS column) and `python -m hearthcore.atlas runs` (RSS per arm).

## Candidates
Pool `ActionNode`/`Event` (A5); avoid `name + "::" + param` heap strings (A4); drop double lookup (`find` then `operator[]`); #45 snapshots keep one immutable bank view per evaluation instead of per-material copies.
