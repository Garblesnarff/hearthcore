"""Hearthcore AutoResearch: a small, protected, ledgered experiment loop for header-only C++ logic.

Method adapted (concepts only, no code copied) from Karpathy's "autoresearch": a human writes the research
program, an agent may edit ONE file, a fixed evaluator scores it, and results are kept or discarded.
Differences that matter here: the evaluator is protected by hash and by a diff allowlist (not by instructions),
every experiment lands in a hash-chained ledger (including failures), correctness is a hard gate, speed is judged
by paired ABBA measurements against an A/A noise floor, and a holdout set the worker cannot read confirms wins.

Evidence level of every result: microbenchmark on a shared cloud VM. Never a claim about a live worldserver.
"""

OUTCOMES = ("ACCEPTED", "REJECTED", "INCONCLUSIVE", "CRASH", "REJECTED_TAMPER", "INVALID_EQUIVALENCE")
ENTRY_TYPES = ("LOCK", "BASELINE", "EXPERIMENT", "STOP")
