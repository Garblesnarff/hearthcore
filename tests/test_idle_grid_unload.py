"""Checks for core patch 0008 (opt-in idle grid unload): file layout, default-off config, and patch applicability."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATCH = ROOT / "native-patches" / "core" / "0008-perf-idle-grid-unload.patch"
DOC = ROOT / "native-patches" / "core" / "IDLE_GRID_UNLOAD.md"
CORE = Path(os.environ.get("AC_CORE_DIR", "")) if os.environ.get("AC_CORE_DIR") else None
BASE = "94c6c2265"


class IdleGridUnloadPatchTests(unittest.TestCase):
    def test_patch_and_doc_exist(self) -> None:
        self.assertTrue(PATCH.is_file())
        self.assertTrue(DOC.is_file())

    def test_defaults_are_disabled(self) -> None:
        text = PATCH.read_text(encoding="utf-8")
        self.assertIn('"GridUnload.IdleTimeout", 0)', text)
        self.assertIn('"GridUnload.MapMask", 0)', text)
        self.assertIn("+GridUnload.IdleTimeout = 0", text)
        self.assertIn("+GridUnload.MapMask = 0", text)

    def test_review_guards_present(self) -> None:
        text = PATCH.read_text(encoding="utf-8")
        # 1. Loader skip & grid counter decrements strictly gated on IdleTimeout != 0
        self.assertIn("sWorld->getIntConfig(CONFIG_GRID_UNLOAD_IDLE_TIMEOUT) && map->GetCreatureBySpawnIdStore().count(guid)", text)
        self.assertIn("sWorld->getIntConfig(CONFIG_GRID_UNLOAD_IDLE_TIMEOUT) && map->GetGameObjectBySpawnIdStore().count(guid)", text)
        self.assertIn("if (sWorld->getIntConfig(CONFIG_GRID_UNLOAD_IDLE_TIMEOUT))", text)
        # 2. Deferred to Map::DelayedUpdate after RemoveAllObjectsInRemoveList
        self.assertIn(" RemoveAllObjectsInRemoveList();\n+    UnloadIdleGrids(t_diff);", text)
        # 3. Transport passenger and charmed blockers
        self.assertIn("creature->GetTransport() != nullptr || creature->IsCharmed()", text)
        self.assertIn("go->GetTransport() != nullptr", text)
        # 4. conf.dist < 30000 note
        self.assertIn("Any non-zero value below 30000 acts as 30 seconds.", text)

    def test_patch_applies_to_base_when_core_repo_present(self) -> None:
        if CORE is None or not (CORE / ".git").exists():
            self.skipTest("set AC_CORE_DIR to an AzerothCore checkout to run")
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
            subprocess.run(["git", "-C", str(CORE), "read-tree", BASE], env=env, check=True)
            result = subprocess.run(
                ["git", "-C", str(CORE), "apply", "--cached", "--check", str(PATCH)],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
