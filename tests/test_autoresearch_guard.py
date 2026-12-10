"""AutoResearch guard: diff allowlist, lineage, source lint (tamper detection). Offline, no compiler."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from hearthcore.autoresearch import guard

BASE = Path(__file__).resolve().parents[1] / "mod-playerbots-companions/src/Bot/CompanionPartyBlackboardLogic.h"
EDITABLE = ["src/comp.h"]
PROTECTED = ["bench/*", "tests/*", "ledger/*"]


def sh(repo, *a):
    subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)


class DiffGuard(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.r = Path(self._td.name)
        sh(self.r, "init", "-q", "-b", "main")
        sh(self.r, "config", "user.email", "t@example.invalid")
        sh(self.r, "config", "user.name", "t")
        for p, t in (("src/comp.h", "int a;\n"), ("bench/b.cpp", "bench\n"), ("tests/t.py", "t\n"), ("other.txt", "o\n")):
            (self.r / p).parent.mkdir(parents=True, exist_ok=True)
            (self.r / p).write_text(t)
        sh(self.r, "add", "-A"); sh(self.r, "commit", "-qm", "base")
        self.base = guard.rev_parse(self.r, "HEAD")

    def tearDown(self):
        self._td.cleanup()

    def commit(self, **edits):
        for p, t in edits.items():
            q = self.r / p.replace("__", "/")
            q.parent.mkdir(parents=True, exist_ok=True)
            if t is None:
                q.unlink()
            else:
                q.write_text(t)
        sh(self.r, "add", "-A"); sh(self.r, "commit", "-qm", "c")
        return guard.rev_parse(self.r, "HEAD")

    def verdict(self, rev):
        return guard.check_diff(guard.changed_paths(self.r, self.base, rev), EDITABLE, PROTECTED)

    def test_editing_only_the_editable_file_is_clean(self):
        self.assertEqual(self.verdict(self.commit(src__comp_h="int b;\n".replace("comp_h", "comp.h")) if False else self.commit(**{"src/comp.h": "int b;\n"})), [])

    def test_touching_a_protected_path_is_named_as_protected(self):
        v = self.verdict(self.commit(**{"src/comp.h": "int b;\n", "bench/b.cpp": "fast\n"}))
        self.assertEqual(v, ["protected:M:bench/b.cpp"])

    def test_oracle_test_edit_is_tamper(self):
        self.assertTrue(self.verdict(self.commit(**{"tests/t.py": "pass\n"})))

    def test_any_other_path_is_outside_allowlist(self):
        self.assertEqual(self.verdict(self.commit(**{"other.txt": "x\n"})), ["outside-allowlist:M:other.txt"])

    def test_new_file_and_delete_are_tamper(self):
        self.assertTrue(self.verdict(self.commit(**{"src/extra.h": "x\n"})))
        base2 = self.commit(**{"src/comp.h": "int c;\n"})
        self.assertTrue(guard.check_diff(guard.changed_paths(self.r, self.base, self.commit(**{"src/comp.h": None})), EDITABLE, PROTECTED))

    def test_rename_of_the_editable_file_is_not_a_modify(self):
        sh(self.r, "mv", "src/comp.h", "src/moved.h"); sh(self.r, "commit", "-qm", "mv")
        v = self.verdict(guard.rev_parse(self.r, "HEAD"))
        self.assertTrue(v)

    def test_symlink_replacement_is_visible_through_file_mode(self):
        (self.r / "src/comp.h").unlink()
        os.symlink("/etc/passwd", self.r / "src/comp.h")
        sh(self.r, "add", "-A"); sh(self.r, "commit", "-qm", "ln")
        rev = guard.rev_parse(self.r, "HEAD")
        self.assertEqual(guard.file_mode(self.r, rev, "src/comp.h"), "120000")
        self.assertEqual(guard.file_mode(self.r, self.base, "src/comp.h"), "100644")

    def test_lineage(self):
        c1 = self.commit(**{"src/comp.h": "int b;\n"})
        self.assertTrue(guard.is_ancestor(self.r, self.base, c1))
        sh(self.r, "checkout", "-q", "-b", "other", self.base)
        c2 = self.commit(**{"src/comp.h": "int z;\n"})
        self.assertFalse(guard.is_ancestor(self.r, c1, c2))


class Lint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = BASE.read_bytes()

    def lint(self, extra: bytes):
        return guard.lint_source(self.base + b"\n" + extra, self.base)

    def test_baseline_is_clean(self):
        self.assertEqual(guard.lint_source(self.base, self.base), [])

    def test_comments_do_not_trigger(self):
        self.assertEqual(self.lint(b"// chrono, getenv( and static int x; are only words here\n/* new int */\n"), [])

    def test_each_capability_class_is_rejected(self):
        bad = {
            "time include": b"#include <chrono>\n",
            "time use": b"inline long T() { return std::chrono::steady_clock::now().time_since_epoch().count(); }\n",
            "macro hijack": b"#define steady_clock fake_clock\n",
            "undef": b"#undef NDEBUG\n",
            "pragma": b"#pragma GCC optimize(\"O3\")\n",
            "asm": b"inline void F() { asm volatile(\"\"); }\n",
            "static state": b"inline int G() { static int n = 0; return ++n; }\n",
            "thread_local": b"thread_local int tl = 0;\n",
            "heap": b"inline int* H() { return new int(3); }\n",
            "vector": b"#include <vector>\n",
            "file": b"inline void W() { std::fopen(\"x\", \"w\"); }\n",
            "env": b"inline bool E() { return std::getenv(\"A\") != nullptr; }\n",
            "system": b"inline void S() { std::system(\"id\"); }\n",
            "ctor attr": b"__attribute__((constructor)) inline void C() {}\n",
            "benchmark aware": b"inline bool IsBench(unsigned sink) { return sink == 1; }\n",
            "evaluator include": b"#include \"../../tests/native/x.h\"\n",
            "trigraph": b"// ??=\nint t = '??=';\n",
        }
        for name, code in bad.items():
            self.assertTrue(self.lint(code), f"lint missed: {name}")

    def test_continuation_and_comment_tricks_do_not_hide_a_token(self):
        self.assertTrue(self.lint(b"inline void F() { std::get\\\nenv(\"A\"); }\n"))
        self.assertTrue(self.lint(b"inline void F() { /* hide */ std::fopen(\"x\", \"w\"); }\n"))

    def test_non_ascii_and_nul_are_rejected(self):
        self.assertEqual(guard.lint_source(self.base + "\n// café\n".encode(), self.base), ["non-ASCII or invalid bytes in source"])
        self.assertTrue(guard.lint_source(self.base + b"\0", self.base))

    def test_constexpr_and_static_cast_are_fine(self):
        self.assertEqual(self.lint(b"inline int F(double x) { static constexpr int k[2] = {1, 2}; return static_cast<int>(x) + k[0]; }\n"), [])


if __name__ == "__main__":
    unittest.main()
