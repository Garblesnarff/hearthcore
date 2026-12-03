"""Compile and run the pure-C++ Atlas tests with g++ (skipped when g++ is missing).

Evidence level: native COMPILATION and UNIT TEST of header-only logic. Nothing here runs inside a worldserver,
and nothing here measures speed.
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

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
        for name in ("atlas_sched_test", "atlas_equiv_test"):
            exe = Path(cls.tmp.name) / name
            r = subprocess.run(CXX + [str(NATIVE / f"{name}.cpp"), "-o", str(exe)], capture_output=True, text=True)
            if r.returncode != 0:
                raise AssertionError(f"compile failed for {name}:\n{r.stderr}")
            cls.exes[name] = exe

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _run(self, name):
        return subprocess.run([str(self.exes[name])], capture_output=True, text=True, timeout=120)

    def test_scheduler_policy_and_safety_invariant(self):
        r = self._run("atlas_sched_test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("atlas_sched_test OK", r.stdout)

    def test_equivalence_harness(self):
        r = self._run("atlas_equiv_test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("atlas_equiv_test OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
