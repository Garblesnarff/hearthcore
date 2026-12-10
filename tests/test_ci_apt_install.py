"""CI helper ops/ci/apt_install.sh: update and install are retried together.

`apt-get update` can exit 0 after a failed index download; the install then fails with "Unable to locate package".
The helper must retry both, stop after the attempt limit with exit 1, and both workflows must use it.
The tests run the real script against a stub `apt-get` on PATH. No network, no sudo, no package is installed.
"""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ops" / "ci" / "apt_install.sh"
WORKFLOWS = ROOT / ".github" / "workflows"

STUB = """#!/usr/bin/env bash
# Stub apt-get: logs each call; `install` fails until the call count in $STUB_DIR/n reaches $STUB_OK_AT.
echo "$*" >> "$STUB_DIR/calls"
case " $* " in
  *" update "*) exit "${STUB_UPDATE_RC:-0}" ;;
  *" install "*)
    n=$(( $(cat "$STUB_DIR/n" 2>/dev/null || echo 0) + 1 ))
    echo "$n" > "$STUB_DIR/n"
    [ "$n" -ge "${STUB_OK_AT:-1}" ] && exit 0
    echo "E: Unable to locate package cmake" >&2
    exit 100 ;;
esac
exit 0
"""


class AptInstallTest(unittest.TestCase):
    def run_script(self, args, ok_at, attempts="3", update_rc="0"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stub = Path(tmp.name) / "apt-get"
        stub.write_text(STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        env = dict(os.environ, PATH=f"{tmp.name}:{os.environ['PATH']}", STUB_DIR=tmp.name, STUB_OK_AT=str(ok_at),
                   STUB_UPDATE_RC=update_rc, APT_INSTALL_SUDO="", APT_INSTALL_SLEEP="0", APT_INSTALL_ATTEMPTS=attempts)
        proc = subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)
        calls_file = Path(tmp.name) / "calls"
        calls = calls_file.read_text().splitlines() if calls_file.exists() else []
        return proc, calls

    def test_first_attempt_ok(self):
        proc, calls = self.run_script(["lua5.1"], ok_at=1)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(calls), 2)
        self.assertIn("update", calls[0])
        self.assertIn("install", calls[1])
        self.assertTrue(calls[1].endswith("lua5.1"))

    def test_install_failure_is_retried_with_a_fresh_update(self):
        proc, calls = self.run_script(["cmake", "g++"], ok_at=3)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([c.split()[0] for c in calls], ["update", "install"] * 3)
        self.assertIn("ok on attempt 3", proc.stdout)

    def test_gives_up_with_exit_1_after_the_limit(self):
        proc, calls = self.run_script(["cmake"], ok_at=99, attempts="3")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(len([c for c in calls if c.startswith("install")]), 3)
        self.assertIn("FAILED after 3 attempts", proc.stderr)

    def test_failed_update_is_retried_and_never_reaches_install(self):
        proc, calls = self.run_script(["cmake"], ok_at=1, attempts="2", update_rc="100")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual([c.split()[0] for c in calls], ["update", "update"])

    def test_no_recommends_flag_is_passed_to_install_only(self):
        proc, calls = self.run_script(["--no-recommends", "cmake"], ok_at=1)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("--no-install-recommends", calls[0])
        self.assertIn("--no-install-recommends", calls[1])

    def test_no_packages_is_a_usage_error(self):
        proc, calls = self.run_script([], ok_at=1)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(calls, [])

    def test_workflows_use_the_helper_and_no_bare_apt_get(self):
        for wf in sorted(WORKFLOWS.glob("*.yml")):
            text = wf.read_text(encoding="utf-8")
            self.assertNotIn("apt-get", text, f"{wf.name}: use ops/ci/apt_install.sh")
        self.assertIn("ops/ci/apt_install.sh lua5.1", (WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))
        self.assertIn("ops/ci/apt_install.sh --no-recommends cmake",
                      (WORKFLOWS / "native-syntax.yml").read_text(encoding="utf-8"))

    def test_script_is_executable_and_in_the_gate_path_list(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        self.assertIn('"ops/ci/apt_install.sh"', (ROOT / "ops" / "ci" / "native_paths_changed.py").read_text())


if __name__ == "__main__":
    unittest.main()
