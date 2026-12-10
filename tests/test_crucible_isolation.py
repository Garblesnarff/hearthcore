"""Identity-verified isolation (Lane C). No database, no network: every test checks a REFUSAL or a pure rule.

The flag HEARTHCORE_CRUCIBLE_ISOLATED=1 used to be the only guard. These tests prove it no longer is."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hearthcore.crucible import isolation  # noqa: E402
from hearthcore.crucible.__main__ import main  # noqa: E402
from hearthcore.crucible.telemetry import fetch_telemetry  # noqa: E402

LAB = {"HEARTHCORE_DB_HOST": "127.0.0.1", "HEARTHCORE_DB_PORT": "33306", "HEARTHCORE_DB_NAME": "lab_dm",
       "HEARTHCORE_CRUCIBLE_ISOLATED": "1"}


def env(**kw):
    e = dict(LAB)
    for k, v in kw.items():
        if v is None:
            e.pop(k, None)
        else:
            e[k] = v
    return e


class VerifyTarget(unittest.TestCase):
    def test_lab_target_is_accepted(self):
        self.assertEqual(isolation.verify_target(LAB).problems, [])

    def test_flag_alone_is_not_enough(self):
        # the old behaviour: only the flag, production defaults everywhere else
        rep = isolation.verify_target({"HEARTHCORE_CRUCIBLE_ISOLATED": "1"})
        self.assertFalse(rep.ok)
        self.assertTrue(any("HEARTHCORE_DB_HOST" in p for p in rep.problems))

    def test_flag_is_still_required_in_addition(self):
        rep = isolation.verify_target(env(HEARTHCORE_CRUCIBLE_ISOLATED=None))
        self.assertTrue(any("HEARTHCORE_CRUCIBLE_ISOLATED" in p for p in rep.problems))
        self.assertTrue(isolation.verify_target(env(HEARTHCORE_CRUCIBLE_ISOLATED="yes")).problems)

    def test_each_refusal(self):
        cases = {
            "empty host (production docker container)": env(HEARTHCORE_DB_HOST=""),
            "unset port (default 3306)": env(HEARTHCORE_DB_PORT=None),
            "unset database (default acore_characters)": env(HEARTHCORE_DB_NAME=None),
            "production port": env(HEARTHCORE_DB_PORT="3306"),
            "port outside the lab range": env(HEARTHCORE_DB_PORT="33400"),
            "non numeric port": env(HEARTHCORE_DB_PORT="abc"),
            "LAN host": env(HEARTHCORE_DB_HOST="192.168.1.20"),
            "localhost (unix socket)": env(HEARTHCORE_DB_HOST="localhost"),
            "hostname instead of loopback IP": env(HEARTHCORE_DB_HOST="hc-lab-db"),
            "production database": env(HEARTHCORE_DB_NAME="acore_characters"),
            "database not lab_": env(HEARTHCORE_DB_NAME="characters"),
            "lab_ but contains acore_": env(HEARTHCORE_DB_NAME="lab_acore_copy"),
            "lab_ but contains live": env(HEARTHCORE_DB_NAME="lab_live_clone"),
            "database with SQL in the name": env(HEARTHCORE_DB_NAME="lab_x`; DROP DATABASE y; --"),
            "option file can override host": env(HEARTHCORE_DB_DEFAULTS_FILE="/tmp/x.cnf"),
            "container option file": env(HEARTHCORE_DB_CONTAINER_DEFAULTS_FILE="/x.cnf"),
        }
        for label, e in cases.items():
            with self.subTest(label):
                self.assertTrue(isolation.verify_target(e).problems, label)
                with self.assertRaises(isolation.IsolationError):
                    isolation.verify_target(e).require()

    def test_missing_lab_guard_fails_closed(self):
        with mock.patch.object(isolation, "_LAB_GUARD", ROOT / "does-not-exist.py"):
            rep = isolation.verify_target(LAB)
        self.assertTrue(any("fail closed" in p for p in rep.problems))

    def test_require_flag_false_is_only_for_the_identity_part(self):
        self.assertEqual(isolation.verify_target(env(HEARTHCORE_CRUCIBLE_ISOLATED=None), require_flag=False).problems, [])
        self.assertTrue(isolation.verify_target(env(HEARTHCORE_DB_NAME="acore_characters"), require_flag=False).problems)


class ReadOnly(unittest.TestCase):
    def test_single_select_passes(self):
        isolation.assert_read_only("SELECT a, b FROM companion_telemetry_events WHERE scenario_id = 'x' ORDER BY seq")
        isolation.assert_read_only("select 1;")

    def test_writes_and_stacking_are_refused(self):
        for sql in ["DELETE FROM companion_telemetry_events", "UPDATE t SET a=1", "INSERT INTO t VALUES (1)",
                    "DROP TABLE t", "TRUNCATE t", "SELECT 1; DELETE FROM t", "SELECT 1 -- x", "SELECT 1 /* x */",
                    "SELECT * FROM t INTO OUTFILE '/tmp/x'", "SELECT * FROM t FOR UPDATE", "SELECT SLEEP(100)",
                    "  \n DELETE FROM t", "SET @a=1", "CALL p()", ""]:
            with self.subTest(sql), self.assertRaises(isolation.IsolationError):
                isolation.assert_read_only(sql)

    def test_wrapper_never_calls_inner_for_a_write(self):
        calls = []
        ro = isolation.ReadOnlySql(lambda q: calls.append(q) or [])
        with self.assertRaises(isolation.IsolationError):
            ro("DELETE FROM companion_telemetry_events")
        self.assertEqual(calls, [])

    def test_fetch_telemetry_statements_pass_the_read_only_filter(self):
        seen = []
        fetch_telemetry("deadmines-autonomous", 7, isolation.ReadOnlySql(lambda q: seen.append(q) or []))
        self.assertEqual(len(seen), 2)

    def test_guarded_sql_checks_identity_before_returning_a_callable(self):
        with self.assertRaises(isolation.IsolationError):
            isolation.guarded_sql(env(HEARTHCORE_DB_PORT="3306"), lambda q: [])
        self.assertIsInstance(isolation.guarded_sql(LAB, lambda q: []), isolation.ReadOnlySql)


class CommandsRefuse(unittest.TestCase):
    """The commands that touch a capture target must refuse before doing anything, even with the flag set."""

    def _run(self, argv, e):
        with mock.patch.dict(os.environ, e, clear=True):
            with mock.patch("hearthcore.bridge.run_sql", side_effect=AssertionError("database was contacted")):
                return main(argv)

    def test_export_telemetry_refuses_flag_only(self):
        rc = self._run(["export-telemetry", "--scenario-id", "deadmines-autonomous", "--attempt", "1", "--out", "/nonexistent/x"],
                       {"HEARTHCORE_CRUCIBLE_ISOLATED": "1"})
        self.assertEqual(rc, 1)

    def test_begin_and_finalize_refuse_flag_only(self):
        flag = {"HEARTHCORE_CRUCIBLE_ISOLATED": "1"}
        self.assertEqual(self._run(["deadmines-begin", "--out", "/nonexistent/x", "--playerbots-log", "a", "--server-log", "b"], flag), 1)
        self.assertEqual(self._run(["deadmines-finalize", "--out", "/nonexistent/x", "--participants", "p", "--build-revision", "abcdefg",
                                    "--config-file", "c", "--log-utc-offset-minutes", "0"], flag), 1)

    def test_verify_target_command_exit_codes(self):
        self.assertEqual(self._run(["verify-target"], LAB), 0)
        self.assertEqual(self._run(["verify-target"], env(HEARTHCORE_DB_PORT="3306")), 6)

    def test_export_with_verified_target_uses_read_only_sql(self):
        captured = []

        def fake(q):
            captured.append(q)
            return []
        with mock.patch.dict(os.environ, LAB, clear=True), mock.patch("hearthcore.bridge.run_sql", side_effect=fake):
            rc = main(["export-telemetry", "--scenario-id", "deadmines-autonomous", "--attempt", "1", "--out", "/nonexistent/x"])
        self.assertEqual(rc, 1)  # no rows: nothing exported
        self.assertEqual(len(captured), 2)
        self.assertTrue(all(q.lstrip().upper().startswith("SELECT") for q in captured))


class ScriptsRefuse(unittest.TestCase):
    """Run the real shell scripts with a flag-only environment: they must exit non-zero and say why. No server needed."""

    def _sh(self, args, extra):
        base = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "PYTHONPATH": str(ROOT)}
        return subprocess.run(["bash", *args], cwd=ROOT, env={**base, **extra}, capture_output=True, text=True, timeout=60)

    def test_export_script_refuses_flag_only_and_production_defaults(self):
        for e in ({"HEARTHCORE_CRUCIBLE_ISOLATED": "1"},
                  {"HEARTHCORE_CRUCIBLE_ISOLATED": "1", "HEARTHCORE_DB_NAME": "acore_characters"},
                  {**LAB, "HEARTHCORE_DB_PORT": "3306"}):
            r = self._sh(["ops/crucible/export-telemetry.sh", "deadmines-autonomous", "1", "/nonexistent/out"], e)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("Refusing", r.stderr)

    def test_run_deadmines_begin_and_collect_refuse_flag_only(self):
        for mode in (["--begin", "/nonexistent/out"], ["--collect", "/nonexistent/out", "1"]):
            r = self._sh(["ops/crucible/run-deadmines.sh", *mode], {"HEARTHCORE_CRUCIBLE_ISOLATED": "1", "HEARTHCORE_LOG_DIR": "/nonexistent"})
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("Refusing", r.stderr)

    def test_scripts_do_not_trust_the_flag_text(self):
        for name in ("export-telemetry.sh", "run-deadmines.sh"):
            text = (ROOT / "ops" / "crucible" / name).read_text()
            self.assertIn("verify-target", text, name)


if __name__ == "__main__":
    unittest.main()
