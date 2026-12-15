"""Tests for ops/lab_run_driver.sh (#308 N8 unattended lab run driver)."""
from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRIVER = ROOT / "ops" / "lab_run_driver.sh"


class TestLabRunDriver(unittest.TestCase):
    def test_bash_syntax(self) -> None:
        r = subprocess.run(["bash", "-n", str(DRIVER)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_dry_run_valid_scenario(self) -> None:
        r = subprocess.run(
            ["bash", str(DRIVER), "--scenario", "dm-night-b", "--runs", "3", "--cutoff", "0430", "--dry-run"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DRY_RUN scenario=dm-night-b runs=3 cutoff=0430", r.stdout)

    def test_rejects_uppercase_or_missing_scenario(self) -> None:
        r_missing = subprocess.run(["bash", str(DRIVER), "--dry-run"], capture_output=True, text=True)
        self.assertEqual(r_missing.returncode, 2)
        r_upper = subprocess.run(
            ["bash", str(DRIVER), "--scenario", "dm-night-A", "--dry-run"], capture_output=True, text=True
        )
        self.assertEqual(r_upper.returncode, 2)
        self.assertIn("lowercase", r_upper.stderr)

    def test_rejects_bad_runs_or_cutoff(self) -> None:
        r_runs = subprocess.run(
            ["bash", str(DRIVER), "--scenario", "dm-test", "--runs", "0", "--dry-run"], capture_output=True, text=True
        )
        self.assertEqual(r_runs.returncode, 2)
        r_cut = subprocess.run(
            ["bash", str(DRIVER), "--scenario", "dm-test", "--cutoff", "9999", "--dry-run"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r_cut.returncode, 2)

    def test_dump_route_and_crucible_wiring(self) -> None:
        text = DRIVER.read_text(encoding="utf-8")
        self.assertIn("hearthcore.crucible dump-sidecar", text)
        self.assertIn("hearthcore.crucible check-run", text)
        self.assertIn("hearthcore.crucible summarize-run", text)
        self.assertIn("ORDER BY seq", text)
        self.assertIn("ORDER BY guid, counter_key", text)
        self.assertIn("Labnoowner", text)


if __name__ == "__main__":
    unittest.main()
