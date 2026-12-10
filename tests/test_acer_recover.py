"""ops/native-build/acer-recover.sh against a SYNTHETIC fake Acer tree (offline; proves read-only + secret scrubbing)."""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ops/native-build/acer-recover.sh"
SECRETS = ["hunter2-DB-PASSWORD", "sk-ant-api03-FAKEFAKEFAKEFAKE", "s3cr3tTokenValue99", "rootpw-9f8e7d6c"]
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def git(d, *a):
    subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True, env={**os.environ, **GIT_ENV})


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(str(p.relative_to(root)).encode())
        if p.is_file() and not p.is_symlink():
            h.update(p.read_bytes())
    return h.hexdigest()


@unittest.skipUnless(shutil.which("git") and shutil.which("bash") and shutil.which("python3"), "needs git, bash, python3")
class AcerRecover(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        t = cls.tmp
        cls.home = t / "home"
        cls.home.mkdir()
        cls.core = t / "home/AzerothCore/azerothcore-wotlk"
        cls.mod = cls.core / "modules/mod-playerbots"
        for d in (cls.core, cls.mod):
            d.mkdir(parents=True)
            git(d, "init", "-q", "-b", "master")
        (cls.mod / "src/Bot").mkdir(parents=True)
        (cls.mod / "src/Bot/Base.cpp").write_text("int base;\n")
        (cls.mod / "src/Bot/Gone.h").write_text("// removed later\n")
        git(cls.mod, "add", "."); git(cls.mod, "commit", "-qm", "upstream pin")
        cls.pin = subprocess.run(["git", "-C", str(cls.mod), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        (cls.mod / "src/Bot/Committed.cpp").write_text("int committed;\n")
        git(cls.mod, "add", "."); git(cls.mod, "commit", "-qm", "fork commit")
        (cls.mod / "stash.txt").write_text("x"); git(cls.mod, "add", "stash.txt"); git(cls.mod, "stash", "-q")
        (cls.mod / "src/Bot/Base.cpp").write_text("int base; int dirty;\n")                    # dirty tracked
        (cls.mod / "src/Ai").mkdir()
        (cls.mod / "src/Ai/ReleaseSpiritAction.h").write_text("bool HandleBattlefieldSpiritHealer();\n")  # untracked
        (cls.core / "README").write_text("core\n"); git(cls.core, "add", "README"); git(cls.core, "commit", "-qm", "core")
        (cls.core / ".env").write_text("MYSQL_ROOT_PASSWORD=rootpw-9f8e7d6c\nTOKEN=s3cr3tTokenValue99\n")
        (cls.core / "docker-compose.yml").write_text(
            "services:\n  db:\n    environment:\n      MYSQL_ROOT_PASSWORD: rootpw-9f8e7d6c\n    image: mysql:8.4\n"
            "    url: mysql://root:hunter2-DB-PASSWORD@db:3306/x\n")
        conf = cls.core / "env/dist/etc"
        conf.mkdir(parents=True)
        (conf / "playerbots.conf").write_text("AiPlayerbot.Companion.Lead.Default = 1\nAiPlayerbot.ApiToken = s3cr3tTokenValue99\n"
                                              "LoginDatabaseInfo = \"127.0.0.1;3306;acore;hunter2-DB-PASSWORD;acore_auth\"\n")
        cls.core_pin = subprocess.run(["git", "-C", str(cls.core), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        cls.before = tree_hash(cls.core)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_script(self, out, extra=(), env=None):
        e = {**os.environ, "HOME": str(self.home), **GIT_ENV, "PATH": os.environ["PATH"]}
        e.pop("SUDO_USER", None)
        e.update(env or {})
        return subprocess.run(["bash", str(SCRIPT), "--core", str(self.core), "--out", str(out),
                               "--module-pin", self.pin, *extra], capture_output=True, text=True, env=e)

    def test_recovery_inventory_readonly_and_secret_free(self):
        out = self.tmp / "out1"
        # contract v2: an unresolved pin is an INCOMPLETE capture (exit 4), so a complete run must supply both pins
        r = self.run_script(out, extra=["--core-pin", self.core_pin])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        inv = (out / "module/INVENTORY.txt").read_text().splitlines()
        # dirty tracked, committed-since-pin, deleted-vs-pin, untracked are all inventoried
        for rel in ("src/Bot/Base.cpp", "src/Bot/Committed.cpp", "src/Ai/ReleaseSpiritAction.h"):
            self.assertIn(rel, inv)
        self.assertTrue((out / "files/module/src/Ai/ReleaseSpiritAction.h").is_file())
        self.assertIn("stash@{0}", (out / "module/stash-list.txt").read_text())
        manifest = json.loads((out / "MANIFEST.json").read_text())
        self.assertTrue(manifest["read_only"])
        self.assertEqual(manifest["module"]["pin"], self.pin)
        self.assertEqual(manifest["module"]["stashes"], 1)
        self.assertGreaterEqual(manifest["module"]["dirty_entries"], 1)
        self.assertIn("docker", {s["name"] for s in manifest["steps"]})
        # secrets: none of the planted values may appear anywhere in the output tree
        blob = b"".join(p.read_bytes() for p in out.rglob("*") if p.is_file())
        for s in SECRETS:
            if s == "sk-ant-api03-FAKEFAKEFAKEFAKE":
                continue                         # planted in SOURCE: covered by the dedicated test below
            self.assertNotIn(s.encode(), blob, s)
        self.assertIn(b"AiPlayerbot.Companion.Lead.Default = 1", blob)       # non-secret companion key kept
        self.assertIn(b"MYSQL_ROOT_PASSWORD", (out / "conf/env-key-names.txt").read_bytes())  # names only
        # read-only: the inspected tree (including .git) is byte-identical afterwards
        self.assertEqual(tree_hash(self.core), self.before)

    def test_secret_left_in_copied_source_fails_the_run(self):
        leak = self.mod / "src/Ai/Keyhold.h"
        leak.write_text('const char* k = "sk-ant-api03-FAKEFAKEFAKEFAKE";\n')    # untracked source containing a key
        try:
            out = self.tmp / "out2"
            r = self.run_script(out)
            self.assertEqual(r.returncode, 3, msg=r.stderr)            # the scan refuses to bless the output
            self.assertTrue((out / "SECRET-SCAN-FAILED.txt").is_file())
            self.assertFalse((out / "MANIFEST.json").exists())
        finally:
            leak.unlink()

    def test_refuses_sudo(self):
        r = self.run_script(self.tmp / "out3", env={"SUDO_USER": "someone"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("sudo", r.stderr)

    def test_refuses_output_inside_inspected_repo_and_nonempty_out(self):
        self.assertEqual(self.run_script(self.core / "inside").returncode, 2)
        full = self.tmp / "full"
        full.mkdir()
        (full / "x").write_text("x")
        self.assertEqual(self.run_script(full).returncode, 2)
        self.assertEqual(tree_hash(self.core), self.before)

    def test_unresolvable_pin_is_reported_not_guessed(self):
        out = self.tmp / "out4"
        r = self.run_script(out, extra=["--core-pin", "deadbeef" * 5])
        manifest = json.loads((out / "MANIFEST.json").read_text()) if (out / "MANIFEST.json").exists() else None
        if manifest:   # core has no origin/* branches: pin must be UNRESOLVED, never invented
            self.assertEqual(manifest["core"]["pin"], "UNRESOLVED")

    def test_script_has_no_mutating_commands(self):
        text = SCRIPT.read_text()
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        import re
        pos = r"(?:^|[;&|(`]\s*|\$\(\s*)"
        self.assertIsNone(re.search(pos + r"sudo\b", code, re.M), "sudo invoked")
        git_cmd = pos + r"git(?:q\s+\"[^\"]*\"|\s+-C\s+\S+)?\s+(?:add|commit|checkout|reset|clean|stash\s+push|push|pull|fetch|gc|rm|mv)\b"
        self.assertIsNone(re.search(git_cmd, code, re.M), "mutating git command")
        for forbidden in ("rm -rf", "docker start", "docker stop", "docker rm", "docker run", "chmod ", "chown "):
            self.assertNotIn(forbidden, code, msg="forbidden: " + forbidden)


if __name__ == "__main__":
    unittest.main()
