"""AutoResearch real backend: compiles the real header with g++. Small seeded sets so it stays fast.
Shows that the evaluator separates a faithful build, a behaviour change, and a stale-tail (incomplete reset) build."""
import copy
import shutil
import tempfile
import unittest
from pathlib import Path

from hearthcore.autoresearch import blackboard, guard, measure
from hearthcore.autoresearch.program import parse_program

ROOT = Path(__file__).resolve().parents[1]
HDR = ROOT / "mod-playerbots-companions/src/Bot/CompanionPartyBlackboardLogic.h"


@unittest.skipUnless(shutil.which("g++") or shutil.which("clang++"), "no C++ compiler")
class NativeBackend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = parse_program((ROOT / "research/programs/blackboard/program.json").read_text()).raw
        raw = copy.deepcopy(raw)
        raw["equivalence"]["cases_per_size"] = 15
        raw["budgets"]["cpu_core"] = -1                      # no pinning: keep the test portable
        cls.program = parse_program(__import__("json").dumps(raw))
        cls.tmp = Path(tempfile.mkdtemp(prefix="arn_"))
        cls.be = blackboard.BlackboardBackend(cls.program, {}, ROOT, cls.tmp)
        cls.base_src = HDR.read_bytes()
        cls.base = cls.be.build("base", cls.base_src)

    @classmethod
    def tearDownClass(cls):
        cls.be.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def variant(self, label, old, new):
        src = self.base_src.decode()
        self.assertEqual(src.count(old), 1)
        return self.be.build(label, src.replace(old, new).encode())

    def test_identical_source_is_equivalent_and_checksums_are_stable(self):
        twin = self.be.build("twin", self.base_src)
        eq = self.be.equivalence(self.base, twin, "dev")
        self.assertTrue(eq["ok"], eq)
        self.assertGreater(eq["cases"], 100)
        w = self.program.dev_workloads[0]
        a = measure.run_bench(self.base.bench, dict(w, iters=200), -1, 10, 20, self.tmp)
        b = measure.run_bench(twin.bench, dict(w, iters=200), -1, 10, 20, self.tmp)
        self.assertEqual(a[1], b[1])
        self.assertGreater(a[0], 0)

    def test_behaviour_change_is_caught_by_the_differential(self):
        name, old, new = self.be.M.MUTANTS[0]
        mut = self.variant("mut0", old, new)
        eq = self.be.equivalence(self.base, mut, "dev")
        self.assertFalse(eq["ok"])
        self.assertGreater(eq["mismatch"], 0)
        self.assertIn("differs from baseline", eq["first_failure"])

    def test_incomplete_reset_is_caught_by_the_checksum_gate_even_when_clean_inputs_agree(self):
        stale = self.variant("stale", "    out = Snapshot{};\n", "    { Snapshot fresh{}; fresh.killOrder = out.killOrder; out = fresh; }\n")
        bad = self.be.checksum_gate(self.base, stale, self.program.dev_workloads)
        self.assertTrue(bad, "a Build that does not fully define its output must change the checksum")
        none = self.variant("noreset", "    out = Snapshot{};\n", "")       # garbage counts: the binary crashes
        with self.assertRaises(RuntimeError):
            self.be.checksum_gate(self.base, none, self.program.dev_workloads)

    def test_candidate_with_warning_does_not_build(self):
        with self.assertRaises(blackboard.BuildError):
            self.be.build("warn", self.base_src.replace(b"inline bool IsDamageDealer", b"inline int unusedFn(int q) { int z; return q; }\ninline bool IsDamageDealer"))

    def test_mutation_guard_kills_mutants_on_the_baseline_and_reports_lost_anchors(self):
        real = self.be.M.MUTANTS
        try:
            self.be.M.MUTANTS = real[:2] + [("no-such-anchor", "this text is not in the header", "x")]
            res = self.be.mutation_guard(self.base_src)
        finally:
            self.be.M.MUTANTS = real
        self.assertEqual(res["killed"], 2)
        self.assertEqual(res["anchor_lost"], ["no-such-anchor"])
        self.assertEqual(res["survived"], [])

    def test_holdout_equivalence_and_timing_paths_run_for_real(self):
        twin = self.be.build("twin2", self.base_src)
        salt = b"unit-test-salt"
        eq = self.be.equivalence(self.base, twin, "holdout", salt)
        self.assertTrue(eq["ok"], eq)
        self.assertEqual(eq["cases"], 4 * 400)
        wl = [dict(w, iters=100) for w in blackboard.holdout_workloads(self.program, salt)[:2]]
        res = self.be.measure(self.base, twin, wl, blocks=6)
        self.assertTrue(res["chk_ok"])
        self.assertEqual(len(res["summary"]["per_workload"]), 2)
        self.assertEqual(len(res["raw"]), 6 * 2 * 4)
        self.assertTrue(0.5 < res["summary"]["agg"]["ratio"] < 2.0)

    def test_holdout_shapes_come_from_the_salt_only(self):
        a = blackboard.holdout_workloads(self.program, b"salt-one")
        b = blackboard.holdout_workloads(self.program, b"salt-two")
        self.assertEqual(a, blackboard.holdout_workloads(self.program, b"salt-one"))
        self.assertNotEqual(a, b)
        dev = {(w["seed"], w["members"], w["enemies"]) for w in self.program.dev_workloads}
        for w in a + b:
            self.assertNotIn((w["seed"], w["members"], w["enemies"]), dev)
            self.assertTrue(3 <= w["members"] <= 40 and 2 <= w["enemies"] <= 32)
        text = (ROOT / "research/programs/blackboard/program.json").read_text() + (ROOT / "research/programs/blackboard/program.md").read_text()
        for w in a:
            self.assertNotIn(str(w["seed"]), text)


if __name__ == "__main__":
    unittest.main()
