# Behavioural equivalence harness

**BLUF:** `CompanionEquivalence.h` (pure C++17, no game types) lets a candidate be compared with the baseline before it is trusted. It proves equality **on the inputs it is given.** It does not prove gameplay is unchanged.

- **Offline:** `CheckEquivalent(baseline, candidate, inputGen, n, seed)` runs both over a seeded stream and returns counts plus at most 8 recorded mismatches.
- **Shadow (in process):** `ShadowCompare::Run()` always returns the baseline result. Disabled (default) it never calls the candidate. Enabled, it samples calls and counts disagreements. The candidate must have no side effects (no SQL, no writes, no logs). The harness cannot enforce that.
- **Threading:** one instance per thread.
- **Tests:** `tests/native/atlas_equiv_test.cpp` (g++ `-Wall -Wextra -Werror`) via `tests/test_atlas_native.py`. Evidence: unit test only.
- **Not wired** into any production call site. Wiring is a separate, reviewed change.
