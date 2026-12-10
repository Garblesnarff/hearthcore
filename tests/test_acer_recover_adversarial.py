"""Adversarial tests for ops/native-build/acer-recover.sh, acer_redact.py, acer_inventory.py (synthetic repos only, offline)."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NB = ROOT / "ops/native-build"
sys.path.insert(0, str(NB))
import acer_redact  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def git(d, *a):
    return subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True, text=True, env={**os.environ, **GIT_ENV}).stdout.strip()


class RedactorTests(unittest.TestCase):
    def test_pem_block_body_and_footer_removed(self):
        t = "a\n-----BEGIN RSA PRIVATE KEY-----\nQUJDREVGRw==\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----\nb\n"
        r = acer_redact.redact_text(t)
        self.assertNotIn("MIIEow", r); self.assertNotIn("END RSA", r); self.assertIn("a\n", r); self.assertIn("b\n", r)

    def test_compose_list_form_and_inline_and_flags(self):
        for line, secret in [("      - MYSQL_ROOT_PASSWORD=pw-LIST-1", "pw-LIST-1"),
                             ("cmd: mysqld --password=pw-FLAG-2 --x", "pw-FLAG-2"),
                             ("run mysql -uroot -ppw-MYSQL-3 -e x", "pw-MYSQL-3"),
                             ("url: mysql://root:pw-URL-4@db/x", "pw-URL-4"),
                             ("key ghp_" + "A" * 30, "ghp_" + "A" * 30),
                             ('  "apiKey": "pw-JSON-5"', "pw-JSON-5")]:
            self.assertNotIn(secret, acer_redact.redact_text(line + "\n"), line)

    def test_bearer_and_authorization_forms_are_redacted_and_scanned(self):
        cases = [("Authorization: Bearer abcDEF123456.tok-en_x", "abcDEF123456"),
                 ("curl -H 'Authorization: Bearer abcDEF123456' http://h", "abcDEF123456"),
                 ("authorization=Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
                 ("header Bearer eyJhbGciOi.JIUzI1NiJ9.sig", "eyJhbGciOi"),
                 ("token=zz-TOKEN-eq-77", "zz-TOKEN-eq-77"),
                 ("api_key=zz-APIKEY-eq-78 more", "zz-APIKEY-eq-78"),
                 ("API_KEY: zz-APIKEY-col-79", "zz-APIKEY-col-79")]
        d = Path(tempfile.mkdtemp())
        try:
            for i, (line, secret) in enumerate(cases):
                f = d / f"raw{i}.txt"
                f.write_text(line + "\n")
                self.assertTrue(acer_redact.scan_paths([f]), "scanner must flag: " + line)
                red = acer_redact.redact_text(line + "\n")
                self.assertNotIn(secret, red, line)
                f.write_text(red)
                self.assertEqual(acer_redact.scan_paths([f]), [], "redacted output must scan clean: " + red)
        finally:
            shutil.rmtree(d)

    def test_documented_non_redactions(self):
        self.assertIn("NOT redacted", acer_redact.__doc__)
        t = "host 192.168.1.20 user /home/someone/x mail a@b.example\n"
        self.assertEqual(acer_redact.redact_text(t), t)

    def test_non_secrets_survive(self):
        t = "AiPlayerbot.Companion.Lead.Default = 1\nrepassive = 3\n"
        self.assertEqual(acer_redact.redact_text(t), t)

    def test_scanner_is_independent_and_reports_no_values(self):
        d = Path(tempfile.mkdtemp())
        try:
            (d / "x.txt").write_text("db: mysql://root:pw-SCAN-9@h/x\n")
            hits = acer_redact.scan_paths([d])
            self.assertTrue(hits)
            self.assertNotIn("pw-SCAN-9", repr(hits))
        finally:
            shutil.rmtree(d)


class RecoverPathologies(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.home = cls.tmp / "home"; cls.home.mkdir()
        cls.core = cls.home / "core"; cls.mod = cls.core / "modules/mod-playerbots"
        for d in (cls.core, cls.mod):
            d.mkdir(parents=True); git(d, "init", "-q", "-b", "master")
        (cls.mod / "src").mkdir()
        (cls.mod / "src/a b.cpp").write_text("int sp;\n")
        (cls.mod / "src/Old.cpp").write_text("int old;\n")
        (cls.mod / "src/Hidden.cpp").write_text("int h;\n")
        (cls.mod / "src/Ünï.cpp").write_text("int u;\n")
        git(cls.mod, "add", "."); git(cls.mod, "commit", "-qm", "pin")
        cls.pin = git(cls.mod, "rev-parse", "HEAD")
        git(cls.mod, "mv", "src/Old.cpp", "src/New.cpp")                                   # rename
        (cls.mod / "src/Hidden.cpp").write_text("int h_modified_secretly;\n")
        git(cls.mod, "update-index", "--assume-unchanged", "src/Hidden.cpp")               # hidden by flag
        (cls.mod / "src/a b.cpp").write_text("int sp2;\n")                                  # space in name
        (cls.mod / "src/Ünï.cpp").write_text("int u2;\n")                                   # non-ASCII
        outside = cls.tmp / "outside-secret.txt"; outside.write_text("TOP SECRET OUTSIDE\n")
        (cls.mod / "src/link.cpp").symlink_to(outside)                                     # symlink out of tree
        (cls.mod / "src/key.conf").write_text("x\n-----BEGIN PRIVATE KEY-----\nQUJDREVGRw==\n-----END PRIVATE KEY-----\n")
        (cls.mod / "src/big.cpp").write_text("// big\n" + "x" * 5000 + "\n")
        (cls.core / "README").write_text("c\n"); git(cls.core, "add", "README"); git(cls.core, "commit", "-qm", "c")
        cls.core_pin = git(cls.core, "rev-parse", "HEAD")
        # other module with a dirty file (must not vanish) and a non-git module
        om = cls.core / "modules/mod-other"; om.mkdir(); git(om, "init", "-q", "-b", "master")
        (om / "f.cpp").write_text("a\n"); git(om, "add", "."); git(om, "commit", "-qm", "o"); (om / "f.cpp").write_text("dirty\n")
        ng = cls.core / "modules/mod-nogit"; ng.mkdir(); (ng / "x.cpp").write_text("x\n")
        # fake docker: container cmd carries a password; binary reports an unrelated revision
        bindir = cls.tmp / "bin"; bindir.mkdir()
        sh = bindir / "docker"
        sh.write_text("""#!/bin/bash
case "$*" in
 info) exit 0;;
 *"inspect"*"Config.Image"*) echo img:1;;
 *"inspect"*"cmd="*) echo 'image=img cmd=["mysqld","--password=pw-DOCKER-CMD"] entrypoint=["x"]';;
 *"exec"*) echo 'AzerothCore rev. 1111111aaaaaaa'; echo path=/w;;
 *) echo ok;;
esac
""")
        sh.chmod(sh.stat().st_mode | stat.S_IXUSR)
        cls.bindir = bindir

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_script(self, out, extra=(), path_prefix=None):
        e = {**os.environ, "HOME": str(self.home), **GIT_ENV}
        e.pop("SUDO_USER", None)
        if path_prefix:
            e["PATH"] = f"{path_prefix}:{e['PATH']}"
        return subprocess.run(["bash", str(NB / "acer-recover.sh"), "--core", str(self.core), "--out", str(out),
                               "--module-pin", self.pin, "--core-pin", self.core_pin, *extra], capture_output=True, text=True, env=e)

    def test_full_pathology_capture(self):
        out = self.tmp / "o1"
        r = self.run_script(out, extra=["--max-copy-kib", "1"], path_prefix=self.bindir)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        inv = (out / "module/INVENTORY.txt").read_text().splitlines()
        for rel in ("src/a b.cpp", "src/Ünï.cpp", "src/New.cpp", "src/Hidden.cpp"):
            self.assertIn(rel, inv, rel)                                   # spaces, unicode, rename-new, assume-unchanged
        self.assertIn("src/Old.cpp", (out / "module/INVENTORY-DELETED.txt").read_text().splitlines())   # rename-old not lost
        self.assertIn("src/Hidden.cpp", (out / "module/hidden-flags.txt").read_text())
        self.assertIn("src/link.cpp", (out / "module/symlinks.tsv").read_text())
        self.assertIn("OUTSIDE-TREE", (out / "module/symlinks.tsv").read_text())
        blob = b"".join(p.read_bytes() for p in out.rglob("*") if p.is_file())
        self.assertNotIn(b"TOP SECRET OUTSIDE", blob)                      # symlink never followed
        self.assertNotIn(b"QUJDREVGRw", blob)                              # PEM body gone
        self.assertNotIn(b"pw-DOCKER-CMD", blob)                           # docker cmd redacted
        skipped = (out / "module/SKIPPED.tsv").read_text()
        self.assertIn("too-large", skipped)                                # skipped files are listed, not silent
        self.assertTrue((out / "modules-other" / "mod-other.status.txt").is_file())
        self.assertIn("mod-nogit", (out / "module/module-list.tsv").read_text())
        m = json.loads((out / "MANIFEST.json").read_text())
        self.assertEqual(m["binary"]["matches_checkout"], "no")            # binary rev != checkout HEADs
        self.assertTrue(m["complete"])

    def test_explicit_bad_pin_is_incomplete_exit_4(self):
        out = self.tmp / "o2"
        r = self.run_script(out, extra=["--module-pin", "deadbeef" * 5], path_prefix=None)
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        m = json.loads((out / "MANIFEST.json").read_text())
        self.assertFalse(m["complete"]); self.assertEqual(m["module"]["pin"], "UNRESOLVED")

    def test_git_failure_is_a_problem_not_exit_0(self):
        # a broken checkout (HEAD ref corrupted) makes git fail: run must not report a clean capture
        bad = self.tmp / "badcore"; shutil.copytree(self.core, bad, symlinks=True)
        (bad / ".git/HEAD").write_text("ref: refs/heads/does-not-exist-\x00\n".replace("\x00", ""))
        (bad / "modules/mod-playerbots/.git/HEAD").write_text("garbage\n")
        e = {**os.environ, "HOME": str(self.home), **GIT_ENV}; e.pop("SUDO_USER", None)
        r = subprocess.run(["bash", str(NB / "acer-recover.sh"), "--core", str(bad), "--out", str(self.tmp / "o3"),
                            "--module-pin", self.pin, "--core-pin", self.core_pin], capture_output=True, text=True, env=e)
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)

    def test_patch_cap_records_truncation(self):
        out = self.tmp / "o4"
        r = self.run_script(out, extra=["--max-patch-kib", "0"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("TRUNCATED", (out / "module/diff-vs-pin.patch").read_text())


if __name__ == "__main__":
    unittest.main()
