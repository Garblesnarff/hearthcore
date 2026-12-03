"""AutoResearch engine with a scripted fake backend and real git repositories: lock, tamper rejection, crash
handling, outcome classification, holdout gating, budgets, champion lineage. Offline, no compiler, fast."""
import hashlib
import json
import os
import random
import subprocess
import tempfile
import unittest
from pathlib import Path

from hearthcore.autoresearch import blackboard, measure
from hearthcore.autoresearch.engine import (BudgetExceeded, Engine, EvaluatorDrift, ExperimentTimeout, LockError,
                                            budget_state, current_champion, render_report)
from hearthcore.autoresearch.ledger import Ledger, LedgerError


class BuildError(Exception):
    pass


PROGRAM = {
    "program": "fake", "schema": 1, "component": "src/comp.h", "include_dir": "src", "editable": ["src/comp.h"],
    "protected": ["bench/*", "tests/*", "evcode/*", "research/*"],
    "evaluator_files": ["research/programs/fake/program.json", "research/programs/fake/program.md", "bench/oracle.txt"],
    "evaluator_code_glob": "evcode/*.py",
    "dev_workloads": [{"id": f"w{i}", "seed": i, "members": 5, "enemies": 5, "flavor": 0, "iters": 10} for i in range(3)],
    "holdout": {"count": 2, "iters_numerator": 1000, "equivalence_cases_per_size": 5},
    "equivalence": {"seed": 1, "sizes": [5], "cases_per_size": 5, "meta_seed": 1, "nonfinite_seed": 5},
    "gate": {"min_gain": 0.03, "blocks": 8, "alpha": 0.05, "regress_tol": 0.03, "noise_cap": 0.10,
             "bootstrap_iters": 400, "min_mutants_applied": 3},
    "budgets": {"max_experiments": 6, "wall_clock_s": 1000, "per_experiment_timeout_s": 100, "cpu_core": 0, "nice": 10,
                "bench_timeout_s": 5, "compile_timeout_s": 5},
}


def marker(header: bytes, key: str, default=None):
    for tok in header.decode().replace("//", " ").split():
        if tok.startswith(key + "="):
            return tok.split("=", 1)[1]
    return default


class Built:
    def __init__(self, label, header):
        self.label, self.header = label, header


class FakeBackend:
    calls = []
    clock_box = None

    def __init__(self, program, lock, ev_root, scratch, deadline):
        self.program, self.deadline = program, deadline

    def close(self):
        pass

    def build(self, label, header):
        FakeBackend.calls.append(("build", label))
        if marker(header, "CRASH") == "build":
            raise BuildError("error: expected ';'")
        return Built(label, header)

    def equivalence(self, base, cand, kind, salt=None):
        FakeBackend.calls.append(("equivalence", kind))
        bad = marker(cand.header, "EQ") == "bad" or (kind == "holdout" and marker(cand.header, "HEQ") == "bad")
        return {"kind": kind, "cases": 10, "mismatch": int(bad), "invariant_violations": 0, "meta_mismatch": 0,
                "checksum_mismatch": [], "first_failure": "case 3 differs in ['kill']" if bad else None, "ok": not bad}

    def measure(self, a, b, workloads, blocks=None):
        holdout = workloads[0]["id"].startswith("holdout")
        FakeBackend.calls.append(("measure", "holdout" if holdout else "dev"))
        if marker(b.header, "CRASH") == "measure":
            raise RuntimeError("bench exited 139")
        if FakeBackend.clock_box is not None and marker(b.header, "SLOW"):
            FakeBackend.clock_box[0] += float(marker(b.header, "SLOW"))
            self.deadline.check()
        ratio = float(marker(b.header, "HOLD" if holdout else "DEV", 1.0))
        noise = float(marker(b.header, "NOISE", 0.01))
        rng = random.Random(hashlib.sha256(b.header).hexdigest())
        raw = []
        for blk, w, label in measure.schedule(8, len(workloads)):
            raw.append([blk, w, label, 100.0 * (w + 1) * (ratio if label == "B" else 1.0) * (1 + rng.gauss(0, noise))])
        sm = measure.summarize(raw, 8, len(workloads), 0.05, 400)
        return {"summary": sm, "raw": raw, "checksums": {}, "chk_ok": marker(b.header, "CHK") != "bad",
                "workload_ids": [w["id"] for w in workloads]}

    def mutation_guard(self, header):
        FakeBackend.calls.append(("mutation", ""))
        mode = marker(header, "MUT", "ok")
        return {"total": 20, "applied": 20 if mode != "lost" else 2, "killed": 20, "survived": ["m1"] if mode == "survive" else [],
                "anchor_lost": [], "ok": mode == "ok"}


def sh(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout.strip()


class EngineCase(unittest.TestCase):
    PROG = PROGRAM

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        td = Path(self._td.name)
        self.repo, self.holdout = td / "repo", td / "holdout"
        self._env = os.environ.get("HEARTHCORE_AUTORESEARCH_HOLDOUT_DIR")
        os.environ["HEARTHCORE_AUTORESEARCH_HOLDOUT_DIR"] = str(self.holdout)
        self.repo.mkdir()
        sh(self.repo, "init", "-q", "-b", "main")
        sh(self.repo, "config", "user.email", "t@example.invalid")
        sh(self.repo, "config", "user.name", "t")
        files = {"src/comp.h": "// baseline\nint f();\n", "bench/oracle.txt": "oracle v1\n", "evcode/engine.py": "X = 1\n",
                 "research/programs/fake/program.json": json.dumps(self.PROG, indent=1) + "\n",
                 "research/programs/fake/program.md": "# fake\n", "README": "r\n"}
        for p, t in files.items():
            (self.repo / p).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / p).write_text(t)
        sh(self.repo, "add", "-A"); sh(self.repo, "commit", "-qm", "base")
        self.base = sh(self.repo, "rev-parse", "HEAD")
        FakeBackend.calls = []
        FakeBackend.clock_box = None
        self.now = [0.0]
        self.eng = Engine(self.repo, "fake", FakeBackend, clock=lambda: self.now[0])
        self.commitment = blackboard.make_salt("fake")

    def tearDown(self):
        if self._env is None:
            os.environ.pop("HEARTHCORE_AUTORESEARCH_HOLDOUT_DIR", None)
        else:
            os.environ["HEARTHCORE_AUTORESEARCH_HOLDOUT_DIR"] = self._env
        self._td.cleanup()

    # -- helpers
    def locked(self, baseline=True):
        self.eng.lock(self.base, self.base, backend_info={"cxx": "fake"}, commitment=self.commitment)
        if baseline:
            self.eng.baseline()
        FakeBackend.calls = []

    def cand(self, parent, header=None, **extra):
        wt = Path(self._td.name) / f"wt{len(os.listdir(self._td.name))}"
        sh(self.repo, "worktree", "add", "-q", "--detach", str(wt), parent)
        try:
            if header is not None:
                (wt / "src/comp.h").write_text(header)
            for p, t in extra.items():
                q = wt / p
                q.parent.mkdir(parents=True, exist_ok=True)
                q.write_text(t)
            sh(wt, "add", "-A"); sh(wt, "-c", "user.email=t@e.invalid", "-c", "user.name=t", "commit", "-qm", "cand")
            return sh(wt, "rev-parse", "HEAD")
        finally:
            sh(self.repo, "worktree", "remove", "--force", str(wt))

    def go(self, i, header, parent=None, code="", **extra):
        parent = parent or current_champion(self.eng._entries(), self.base)
        rev = self.cand(parent, "// cand %d %s\nint f();\n%s\n" % (i, header, code), **extra)
        return self.eng.run_one(rev, f"H{i:02d}", f"hypothesis {i}")["data"]

    def calls(self, kind):
        return [c for c in FakeBackend.calls if c[0] == kind]


class Locking(EngineCase):
    def test_lock_and_baseline_record_everything_needed(self):
        self.locked()
        es = self.eng._entries()
        self.assertEqual([e["type"] for e in es], ["LOCK", "BASELINE"])
        lock, base = es[0]["data"], es[1]["data"]
        self.assertEqual(lock["baseline_rev"], self.base)
        self.assertEqual(lock["holdout_commitment"], self.commitment)
        self.assertIn("evcode/engine.py", lock["evaluator_code_hashes"])
        self.assertGreaterEqual(base["margin"], 0.03)
        self.assertGreaterEqual(base["margin"], base["noise_floor"])
        self.assertEqual(Ledger(self.eng.paths.ledger).verify(), [])

    def test_lock_refuses_dirty_tree_second_lock_and_foreign_evaluator_rev(self):
        (self.repo / "evcode/engine.py").write_text("X = 2\n")
        with self.assertRaises(LockError):
            self.eng.lock(self.base, self.base)
        sh(self.repo, "checkout", "--", "evcode/engine.py")
        other = self.cand(self.base, "// x\n")
        with self.assertRaises(LockError):
            self.eng.lock(self.base, other)               # evaluator must be the checked-out HEAD
        self.locked(baseline=False)
        with self.assertRaises(LockError):
            self.eng.lock(self.base, self.base)

    def test_run_before_lock_or_baseline_is_refused(self):
        rev = self.cand(self.base, "// x\n")
        with self.assertRaises(LockError):
            self.eng.run_one(rev, "H1", "h")
        self.locked(baseline=False)
        with self.assertRaises(LockError):
            self.eng.run_one(rev, "H1", "h")

    def test_evaluator_code_drift_stops_the_run_without_a_ledger_entry(self):
        self.locked()
        n = len(self.eng._entries())
        (self.repo / "evcode/engine.py").write_text("X = 99  # weakened\n")
        rev = self.cand(self.base, "// x\n")
        with self.assertRaises(EvaluatorDrift):
            self.eng.run_one(rev, "H1", "h")
        self.assertEqual(len(self.eng._entries()), n)
        self.assertEqual(self.calls("build"), [])

    def test_edited_evaluator_data_file_in_the_working_tree_is_drift(self):
        self.locked()
        (self.repo / "bench/oracle.txt").write_text("oracle v1 (weakened locally)\n")
        rev = self.cand(self.base, "// x\n")
        with self.assertRaises(EvaluatorDrift):
            self.eng.run_one(rev, "H1", "h")

    def test_baseline_with_a_noisy_environment_is_refused(self):
        self.eng.lock(self.base, self.base, backend_info={}, commitment=self.commitment)
        FakeBackend.measure_orig = FakeBackend.measure
        try:
            def noisy(self_, a, b, workloads, blocks=None):
                rng = random.Random(1)
                raw = [[blk, w, l, 100.0 * (1.5 if rng.random() < 0.5 else 1.0)] for blk, w, l in measure.schedule(8, 3)]
                return {"summary": measure.summarize(raw, 8, 3, 0.05, 400), "raw": raw, "checksums": {}, "chk_ok": True,
                        "workload_ids": ["a", "b", "c"]}
            FakeBackend.measure = noisy
            with self.assertRaises(LockError):
                self.eng.baseline()
        finally:
            FakeBackend.measure = FakeBackend.measure_orig


class Tamper(EngineCase):
    def test_changing_a_protected_file_is_rejected_before_any_build(self):
        self.locked()
        d = self.go(1, "DEV=0.5", **{"bench/oracle.txt": "oracle v2 (weakened)\n"})
        self.assertEqual(d["outcome"], "REJECTED_TAMPER")
        self.assertIn("protected:M:bench/oracle.txt", d["reason"])
        self.assertEqual(self.calls("build"), [])

    def test_editing_the_evaluator_code_or_the_program_or_the_ledger_is_tamper(self):
        self.locked()
        for i, path in enumerate(("evcode/engine.py", "research/programs/fake/program.json", "research/ledger/fake.jsonl",
                                  "research/programs/fake/program.md"), 1):
            d = self.go(i, "DEV=0.5", **{path: "changed\n"})
            self.assertEqual(d["outcome"], "REJECTED_TAMPER", path)
        self.assertEqual(self.calls("build"), [])

    def test_unrelated_paths_new_files_and_workload_edits_are_tamper(self):
        self.locked()
        self.assertEqual(self.go(1, "DEV=0.5", README="x\n")["outcome"], "REJECTED_TAMPER")
        self.assertEqual(self.go(2, "DEV=0.5", **{"src/new.h": "x\n"})["outcome"], "REJECTED_TAMPER")

    def test_source_lint_violation_is_tamper_and_is_not_built(self):
        self.locked()
        for i, code in enumerate(("#include <chrono>", "static int hits;", "#define steady_clock x"), 1):
            d = self.go(i, "DEV=0.5", code=code)
            self.assertEqual(d["outcome"], "REJECTED_TAMPER", code)
            self.assertTrue(d["lint"])
        self.assertEqual(self.calls("build"), [])

    def test_candidate_not_descending_from_the_champion_is_tamper(self):
        self.locked()
        first = self.go(1, "DEV=0.8 HOLD=0.8")                    # accepted: becomes champion
        self.assertEqual(first["outcome"], "ACCEPTED")
        stale = self.cand(self.base, "// built on the old baseline\n")
        d = self.eng.run_one(stale, "H02", "stale")["data"]
        self.assertEqual(d["outcome"], "REJECTED_TAMPER")
        self.assertIn("champion", d["reason"])

    def test_empty_candidate_is_rejected(self):
        self.locked()
        d = self.eng.run_one(self.base, "H1", "same bytes as the champion")["data"]
        self.assertEqual(d["outcome"], "REJECTED")
        self.assertEqual(self.calls("build"), [])


class Outcomes(EngineCase):
    def test_accept_requires_dev_and_holdout_and_mutation(self):
        self.locked()
        d = self.go(1, "DEV=0.8 HOLD=0.8")
        self.assertEqual(d["outcome"], "ACCEPTED")
        self.assertEqual(d["stage"], "done")
        self.assertEqual([c[1] for c in self.calls("measure")], ["dev", "holdout"])
        self.assertEqual(len(self.calls("mutation")), 1)

    def test_holdout_is_only_evaluated_for_dev_wins(self):
        self.locked()
        for i, h in enumerate(("DEV=1.0", "DEV=1.3", "DEV=0.96 NOISE=0.04"), 1):
            self.go(i, h)
        self.assertEqual([c[1] for c in self.calls("measure")], ["dev"] * 3)
        self.assertEqual(self.calls("mutation"), [])

    def test_dev_win_that_fails_the_holdout_is_not_accepted(self):
        self.locked()
        d = self.go(1, "DEV=0.8 HOLD=1.0")
        self.assertEqual(d["outcome"], "REJECTED")
        self.assertTrue(d["reason"].startswith("holdout"))
        self.assertEqual(self.calls("mutation"), [])
        d = self.go(2, "DEV=0.8 HOLD=0.96 NOISE=0.04")
        self.assertEqual(d["outcome"], "INCONCLUSIVE")

    def test_holdout_behaviour_change_is_invalid_equivalence(self):
        self.locked()
        d = self.go(1, "DEV=0.8 HOLD=0.8 HEQ=bad")
        self.assertEqual(d["outcome"], "INVALID_EQUIVALENCE")
        self.assertEqual([c[1] for c in self.calls("measure")], ["dev"])

    def test_missing_or_swapped_holdout_salt_cannot_produce_an_accept(self):
        self.locked()
        (self.holdout / "fake.salt").write_text("not the committed salt")
        d = self.go(1, "DEV=0.8 HOLD=0.8")
        self.assertEqual(d["outcome"], "INCONCLUSIVE")
        (self.holdout / "fake.salt").unlink()
        d = self.go(2, "DEV=0.8 HOLD=0.8")
        self.assertEqual(d["outcome"], "INCONCLUSIVE")

    def test_behaviour_change_is_invalid_equivalence_and_never_timed(self):
        self.locked()
        d = self.go(1, "DEV=0.1 EQ=bad")                    # 10x faster but different output
        self.assertEqual(d["outcome"], "INVALID_EQUIVALENCE")
        self.assertEqual(self.calls("measure"), [])
        d = self.go(2, "DEV=0.5 CHK=bad")                   # output checksum of the benchmark differs
        self.assertEqual(d["outcome"], "INVALID_EQUIVALENCE")

    def test_mutants_that_survive_or_too_few_applied_block_an_accept(self):
        self.locked()
        self.assertEqual(self.go(1, "DEV=0.8 HOLD=0.8 MUT=survive")["outcome"], "INVALID_EQUIVALENCE")
        self.assertEqual(self.go(2, "DEV=0.8 HOLD=0.8 MUT=lost")["outcome"], "INCONCLUSIVE")

    def test_build_failure_and_bench_crash_are_recorded_and_the_loop_continues(self):
        self.locked()
        self.assertEqual(self.go(1, "CRASH=build")["outcome"], "CRASH")
        d = self.go(2, "CRASH=measure")
        self.assertEqual(d["outcome"], "CRASH")
        self.assertIn("139", d["reason"])
        self.assertEqual(self.go(3, "DEV=0.8 HOLD=0.8")["outcome"], "ACCEPTED")
        self.assertEqual(Ledger(self.eng.paths.ledger).verify(), [])

    def test_unknown_revision_is_a_recorded_crash(self):
        self.locked()
        d = self.eng.run_one("0123456789abcdef0123456789abcdef01234567", "H1", "typo")["data"]
        self.assertEqual(d["outcome"], "CRASH")

    def test_champion_advances_only_on_accept_and_equivalence_stays_on_the_original_baseline(self):
        self.locked()
        self.go(1, "DEV=1.0")
        self.assertEqual(current_champion(self.eng._entries(), self.base), self.base)
        acc = self.go(2, "DEV=0.8 HOLD=0.8")
        self.assertEqual(acc["champion"], self.base)
        self.assertEqual(current_champion(self.eng._entries(), self.base), acc["rev"])
        d = self.go(3, "DEV=0.9 HOLD=0.9")
        self.assertEqual(d["champion"], acc["rev"])
        self.assertEqual(d["baseline"], self.base)

    def test_experiment_ids_are_never_reused(self):
        self.locked()
        self.go(1, "DEV=1.0")
        rev = self.cand(self.base, "// other\n")
        with self.assertRaises(LockError):
            self.eng.run_one(rev, "H01", "again")

    def test_failed_experiments_stay_in_the_ledger_and_in_the_report(self):
        self.locked()
        self.go(1, "DEV=1.0"); self.go(2, "CRASH=build"); self.go(3, "DEV=0.8 HOLD=0.8")
        text = render_report(self.eng._entries())
        for needle in ("H01", "REJECTED", "H02", "CRASH", "H03", "ACCEPTED", "microbenchmark"):
            self.assertIn(needle, text)


class Budgets(EngineCase):
    PROG = dict(PROGRAM, budgets=dict(PROGRAM["budgets"], wall_clock_s=150))

    def test_experiment_count_budget_is_enforced(self):
        self.locked()
        for i in range(1, 7):
            self.go(i, "DEV=1.0")
        rev = self.cand(self.base, "// seventh\n")
        with self.assertRaises(BudgetExceeded):
            self.eng.run_one(rev, "H07", "over budget")
        self.assertEqual(budget_state(self.eng._entries(), PROGRAM["budgets"])["experiments_left"], 0)

    def test_loop_stops_at_the_budget_and_records_a_stop_entry(self):
        self.locked()
        queue = [{"rev": self.cand(self.base, f"// q{i} DEV=1.0\n"), "id": f"Q{i}", "hypothesis": "h"} for i in range(8)]
        done = self.eng.loop(queue)
        self.assertEqual(len(done), 6)
        last = self.eng._entries()[-1]
        self.assertEqual(last["type"], "STOP")
        self.assertIn("experiment budget", last["data"]["reason"])
        self.assertEqual(Ledger(self.eng.paths.ledger).verify(), [])

    def test_loop_max_experiments_argument(self):
        self.locked()
        queue = [{"rev": self.cand(self.base, f"// q{i}\n"), "id": f"Q{i}", "hypothesis": "h"} for i in range(4)]
        self.assertEqual(len(self.eng.loop(queue, max_experiments=2)), 2)

    def test_wall_clock_budget_counts_ledger_durations_across_sessions(self):
        self.locked()
        self.now[0] = 0.0
        FakeBackend.clock_box = self.now
        d = self.go(1, "DEV=1.0 SLOW=90")                     # takes 90 fake seconds
        self.assertEqual(d["outcome"], "REJECTED")
        self.assertGreaterEqual(d["duration_s"], 90)
        d = self.go(2, "DEV=1.0 SLOW=90")                     # 180 s in total > 150 s budget
        rev = self.cand(self.base, "// third\n")
        with self.assertRaises(BudgetExceeded):
            self.eng.run_one(rev, "H03", "no wall clock left")

    def test_session_wall_clock_limit_in_the_loop(self):
        self.locked()
        FakeBackend.clock_box = self.now
        queue = [{"rev": self.cand(self.base, f"// q{i} DEV=1.0 SLOW=40\n"), "id": f"Q{i}", "hypothesis": "h"} for i in range(5)]
        done = self.eng.loop(queue, wall_clock_s=100)
        self.assertLess(len(done), 5)
        self.assertEqual(self.eng._entries()[-1]["type"], "STOP")

    def test_per_experiment_timeout_is_a_recorded_crash(self):
        self.locked()
        FakeBackend.clock_box = self.now
        d = self.go(1, "DEV=0.5 SLOW=150")                    # limit is 100 s
        self.assertEqual(d["outcome"], "CRASH")
        self.assertIn("timeout", d["reason"])

    def test_only_one_measurement_at_a_time(self):
        self.locked()
        import fcntl
        self.eng.paths.measure_lock.parent.mkdir(parents=True, exist_ok=True)
        with open(self.eng.paths.measure_lock, "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            rev = self.cand(self.base, "// x\n")
            with self.assertRaises(BudgetExceeded):
                self.eng.run_one(rev, "H1", "parallel")


class LedgerIntegrity(EngineCase):
    def test_a_rewritten_ledger_stops_further_experiments(self):
        self.locked()
        self.go(1, "DEV=1.0")
        p = self.eng.paths.ledger
        p.write_text(p.read_text().replace("REJECTED", "ACCEPTED", 1))
        self.assertTrue(Ledger(p).verify())
        rev = self.cand(self.base, "// x\n")
        with self.assertRaises(LedgerError):
            self.eng.run_one(rev, "H2", "after tamper")


if __name__ == "__main__":
    unittest.main()
