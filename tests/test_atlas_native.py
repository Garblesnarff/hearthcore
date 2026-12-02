"""Compiles and runs the pure-C++ Atlas tests with g++ (skipped when g++ is missing).

Evidence level: native COMPILATION and UNIT TEST of header-only logic. Nothing here runs inside a worldserver.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hearthcore.atlas import histogram
from hearthcore.atlas.perf_parse import parse_lines

ROOT = Path(__file__).resolve().parent.parent
BOT = ROOT / "mod-playerbots-companions" / "src" / "Bot"
NATIVE = ROOT / "tests" / "native"
CXX = ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-pthread", f"-I{BOT}"]


@unittest.skipUnless(shutil.which("g++"), "g++ not available")
class AtlasNativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.exes = {}
        for name in ("atlas_perf_test", "atlas_sched_test"):
            exe = Path(cls.tmp.name) / name
            r = subprocess.run(CXX + [str(NATIVE / f"{name}.cpp"), "-o", str(exe)], capture_output=True, text=True)
            if r.returncode != 0:
                raise AssertionError(f"compile failed for {name}:\n{r.stderr}")
            cls.exes[name] = exe

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_exe(self, name, *args, stdin=None):
        return subprocess.run([str(self.exes[name]), *args], input=stdin, capture_output=True, text=True,
                              timeout=120)

    def test_perf_logic(self):
        r = self.run_exe("atlas_perf_test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("atlas_perf_test OK", r.stdout)

    def test_scheduler_policy_and_safety_invariant(self):
        r = self.run_exe("atlas_sched_test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("atlas_sched_test OK", r.stdout)

    def test_python_bucket_function_matches_cpp(self):
        values = list(range(0, 300)) + [1 << k for k in range(2, 41)] + [(1 << k) - 1 for k in range(3, 41)] + \
            [123456789, 987654321012, (1 << 41), (1 << 50), 2 ** 63]
        r = self.run_exe("atlas_perf_test", "buckets", stdin="\n".join(map(str, values)))
        self.assertEqual(r.returncode, 0, r.stderr)
        got = [tuple(map(int, line.split())) for line in r.stdout.strip().splitlines()]
        self.assertEqual(len(got), len(values))
        for v, idx, lo, hi in got:
            self.assertEqual(histogram.bucket_index(v), idx, v)
            self.assertEqual(histogram.bucket_lower(idx), lo, v)
            self.assertEqual(histogram.bucket_upper(idx), hi, v)

    def test_python_parses_real_cpp_json_line(self):
        r = self.run_exe("atlas_perf_test", "emit")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = r.stdout.strip()
        obj = json.loads(line)
        self.assertEqual(obj["schema"], "hc-perf/1")
        s = parse_lines([line, line])           # two identical intervals merge exactly
        self.assertEqual(s.rejected, [])
        self.assertEqual(s.intervals, 2)
        self.assertEqual(s.cats["sql"].count, 400)
        self.assertEqual(s.cats["trigger_eval"].count, 2000)
        self.assertEqual(s.counters["shadow_skip_questing"], 120)
        # exact merge: p50 of doubled data equals p50 of single data
        single = parse_lines([line])
        for q in (0.5, 0.95, 0.99):
            self.assertEqual(s.cats["sql"].percentile(q), single.cats["sql"].percentile(q))
        # percentile upper-edge never under-reports and stays within 25%
        truth_p95 = 190 * 5000
        p95 = single.cats["sql"].percentile(0.95)
        self.assertGreaterEqual(p95, truth_p95)
        self.assertLessEqual(p95, truth_p95 * 1.25 + 1)


if __name__ == "__main__":
    unittest.main()
