"""#360 fixture spell fix, part 1 (dry run): static checks on ops/lab_trainer_gap.sh.

The script is read-only: it must issue SELECT queries only, guard the five lab GUIDs on the lab account before
anything, and refuse unknown fixture levels. Learning is not implemented here (see PR body).
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "ops" / "lab_trainer_gap.sh"


class TestLabTrainerGap360(unittest.TestCase):
    def setUp(self) -> None:
        self.src = SCRIPT.read_text(encoding="utf-8")

    def test_read_only_queries_only(self) -> None:
        queries = re.findall(r'q "([^"]*)"', self.src)
        self.assertGreaterEqual(len(queries), 3)
        for sql in queries:
            self.assertTrue(sql.lstrip().upper().startswith("SELECT"), sql)
        code = "\n".join(l for l in self.src.splitlines() if not l.lstrip().startswith("#"))
        for bad in ("INSERT", "UPDATE", "DELETE", "learn", "all_myclass"):
            self.assertNotIn(bad, code)

    def test_query_shape_uses_class_trainers_and_fixture_level(self) -> None:
        self.assertIn("tr.Requirement=c.class AND tr.Type=0", self.src)
        self.assertIn("ts.ReqLevel<=$LEVEL", self.src)
        self.assertIn("c.guid BETWEEN $GUID_LO AND $GUID_HI", self.src)
        self.assertIn('case "$LEVEL" in 18|21|24', self.src)

    def test_five_guid_guard_before_queries(self) -> None:
        guard = self.src.index('if [ "$guard" != "5" ]')
        first_trainer_query = self.src.index("rows=$(q")
        self.assertLess(guard, first_trainer_query)
        self.assertIn('LAB_ACCOUNT="DUNGEONLAB"', self.src)
        self.assertIn("GUID_LO=1670", self.src)
        self.assertIn("GUID_HI=1674", self.src)


if __name__ == "__main__":
    unittest.main()
