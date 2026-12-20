"""LAB_DRIVER_ALLOWED_HUMAN_ACCOUNT: one owner account may stay online without blocking a lab run.

Static wiring checks on ops/lab_run_driver.sh (the driver itself needs a live DB and the worldserver).
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRIVER = ROOT / "ops" / "lab_run_driver.sh"


class TestLabDriverOwnerExemption(unittest.TestCase):
    def setUp(self) -> None:
        self.src = DRIVER.read_text(encoding="utf-8")

    def test_account_name_is_validated_before_use(self) -> None:
        self.assertIn('ALLOWED_HUMAN_ACCOUNT="${LAB_DRIVER_ALLOWED_HUMAN_ACCOUNT:-}"', self.src)
        self.assertRegex(self.src, r"\^\[A-Za-z0-9_\]\+\$")
        self.assertIn("must be a plain account name", self.src)

    def test_humans_excludes_only_the_allowed_account(self) -> None:
        m = re.search(r"^humans\(\) \{ q \"(.*?)\"; \}$", self.src, re.M)
        self.assertIsNotNone(m, "humans() one-liner not found")
        query = m.group(1)
        # Bots and lab accounts stay excluded, and the owner exemption is one extra clause.
        self.assertIn("a.username NOT LIKE 'RNDBOT%'", query)
        self.assertIn("AND a.username <> '$ALLOWED_HUMAN_ACCOUNT'", query)

    def test_exemption_is_off_when_unset(self) -> None:
        # The clause only appears when the variable is non-empty (shell ${VAR:+...}).
        self.assertIn("${ALLOWED_HUMAN_ACCOUNT:+", self.src)


if __name__ == "__main__":
    unittest.main()
