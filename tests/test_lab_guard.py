import json, subprocess, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "ops/lab"
sys.path.insert(0, str(LAB))
import lab_guard, make_fixture  # noqa: E402


class Guard(unittest.TestCase):
    def test_allows_lab_targets(self):
        self.assertEqual(lab_guard.check("127.0.0.1", 33306, "lab_dm"), [])
        self.assertEqual(lab_guard.check("hc-lab-db", 33301, "lab_x"), [])

    def test_refuses_production_shapes(self):
        for h, p, d in [("10.1.2.3", 33306, "lab_x"), ("127.0.0.1", 3306, "lab_x"), ("127.0.0.1", 33306, "acore_characters"),
                        ("ac-database", 33306, "lab_x"), ("127.0.0.1", 8787, "lab_x"), ("127.0.0.1", 33306, "characters"),
                        ("acer-host", 33306, "lab_x"), ("10.0.0.5", 33306, "lab_x"),
                        ("localhost", 33306, "lab_x"), ("hc-lab-x.example.com", 33306, "lab_x")]:
            self.assertTrue(lab_guard.check(h, p, d), (h, p, d))

    def test_refuses_sql_and_newline_injection_in_db_name(self):
        for bad_db in [
            "lab_x`; DROP DATABASE acore_characters; -- ",
            "lab_x\n",
            "lab_X",
            "lab_",
            "lab_" + "a" * 41,
        ]:
            self.assertTrue(lab_guard.check("127.0.0.1", 33306, bad_db), repr(bad_db))

    def test_reset_dry_run_does_not_call_mysql(self):
        r = subprocess.run(
            ["bash", str(LAB / "reset.sh"), "--dry-run", "127.0.0.1", "33306", "lab_dm", "/tmp/fix"],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DRY-RUN", r.stdout)

    def test_cli_exit_codes(self):
        run = lambda *a: subprocess.run([sys.executable, str(LAB / "lab_guard.py"), *a], capture_output=True).returncode
        self.assertEqual(run("127.0.0.1", "33306", "lab_a"), 0)
        self.assertEqual(run("127.0.0.1", "3306", "acore_characters"), 2)
        self.assertEqual(run("127.0.0.1", "abc", "lab_a"), 2)

    def test_scripts_refuse_before_any_mysql_call(self):
        for s in ("extract.sh", "reset.sh"):
            r = subprocess.run(["bash", str(LAB / s), "10.1.2.3", "3306", "acore_characters", "/nonexistent"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, s)
            self.assertIn("REFUSED", r.stderr)


class Fixture(unittest.TestCase):
    def test_five_synthetic_roles_deterministic(self):
        a, b = make_fixture.build(7), make_fixture.build(7)
        self.assertEqual(a, b)
        self.assertTrue(a["synthetic"])
        self.assertEqual(len(a["characters"]), 5)
        self.assertEqual(sorted(c["role"] for c in a["characters"]), ["dps", "dps", "dps", "healer", "tank"])
        self.assertEqual(len({c["guid"] for c in a["characters"]}), 5)
        self.assertTrue(all(c["guid"] >= 900001 and c["level"] > 0 and c["gear"] and c["talents"] for c in a["characters"]))

    def test_sql_is_lab_marked_and_writes_files(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run([sys.executable, str(LAB / "make_fixture.py"), d], check=True)
            self.assertEqual(json.loads((Path(d) / "fixture.json").read_text())["group"]["size"], 5)
            sql = (Path(d) / "characters.sql").read_text()
            self.assertEqual(sql.count("INSERT INTO characters"), 5)
            self.assertIn("lab_", sql)


if __name__ == "__main__":
    unittest.main()
