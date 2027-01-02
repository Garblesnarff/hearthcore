"""#367: the host script that keeps the automatic update away from the game server writes its files and can undo them."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "ops" / "host" / "calm-updates.sh"


class CalmUpdates(unittest.TestCase):
    def test_apply_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = {**os.environ, "CALM_UPDATES_ROOT": td}
            subprocess.run(["bash", str(SCRIPT)], env=env, check=True, capture_output=True)
            files = {p.parent.name + "/" + p.name: p.read_text() for p in Path(td).rglob("*") if p.is_file()}
            self.assertEqual(len(files), 3)
            self.assertIn("OnCalendar=\nOnCalendar=*-*-* 04:20:00", files["apt-daily-upgrade.timer.d/hearthcore.conf"])
            service = files["apt-daily-upgrade.service.d/hearthcore.conf"]
            self.assertIn("MemoryHigh=512M", service)
            self.assertNotIn("MemoryMax", service)  # it could kill the updater in the middle of a package
            self.assertIn("docker", files["apt.conf.d/52hearthcore-no-docker"])
            subprocess.run(["bash", str(SCRIPT), "--undo"], env=env, check=True, capture_output=True)
            self.assertEqual([p for p in Path(td).rglob("*") if p.is_file()], [])


if __name__ == "__main__":
    unittest.main()
