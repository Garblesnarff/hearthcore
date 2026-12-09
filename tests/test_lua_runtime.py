#!/usr/bin/env python3
"""Guard: when CI sets HEARTHCORE_REQUIRE_LUA=1, a real Lua 5.1 interpreter MUST be present.

Without this guard a missing interpreter silently skips every addon test (that happened before: 51 tests skipped
on CI). Locally the guard is a no-op unless the variable is set.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest


class LuaRuntimeGuard(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("HEARTHCORE_REQUIRE_LUA") == "1", "HEARTHCORE_REQUIRE_LUA is not set")
    def test_lua51_is_installed_and_really_5_1(self) -> None:
        exe = shutil.which("lua5.1")
        self.assertIsNotNone(exe, "lua5.1 not on PATH: the Lantern Lua tests would silently skip")
        proc = subprocess.run([exe, "-e", "io.write(_VERSION)"], capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.stdout, "Lua 5.1")

    def test_addon_lua_tests_find_an_interpreter_when_required(self) -> None:
        if os.environ.get("HEARTHCORE_REQUIRE_LUA") != "1":
            self.skipTest("HEARTHCORE_REQUIRE_LUA is not set")
        import importlib.util
        from pathlib import Path

        spec = importlib.util.spec_from_file_location("_k", Path(__file__).with_name("test_loganreads_keyboard.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertIsNotNone(mod.LUA_BIN)
        self.assertIn("lua5.1", os.path.basename(mod.LUA_BIN))


if __name__ == "__main__":
    unittest.main()
