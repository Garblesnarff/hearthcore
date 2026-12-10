"""Offline tests for ops/native-build (manifest, overlay verifier, pins)."""
import copy
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NB = ROOT / "ops" / "native-build"


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, NB / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


manifest = load("nb_manifest", "manifest.py")
overlay = load("nb_overlay", "verify-overlay.py")

SHA = "a" * 40
H64 = "b" * 64


def good_manifest() -> dict:
    return {
        "schema": manifest.SCHEMA, "created_at": "2026-12-02T00:00:00+00:00", "profile": "gcc-release",
        "pins": {"core": {"sha": SHA}, "module": {"sha": SHA}, "overlay": {}},
        "revisions": {"core": SHA, "module": SHA, "hearthcore": SHA},
        "overlay": {"summary": {"total": 1, "NEW": 1, "CHANGED": 0, "SAME": 0},
                    "files": [{"path": "src/a.cpp", "kind": "NEW", "overlay_sha256": H64}]},
        "gapfill": {"applied": True, "files": [{"path": "src/x.h", "sha256": H64, "marker": True}]},
        "fidelity": {"is_installed_server": False, "level": "compile-only reconstruction"},
        "toolchain": {}, "cmake": {}, "dependencies": {}, "resources": {},
        "diagnostics": {"warnings": 3, "errors": 0},
        "binary": {"built": True, "sha256": H64, "size_bytes": 10},
        "native_tests": {"tests_run": 5, "passed": 5, "failures": 0, "errors": 0},
        "limitations": ["compile only"],
    }


class ManifestValidation(unittest.TestCase):
    def test_good_manifest_is_valid(self):
        self.assertEqual(manifest.validate(good_manifest()), [])

    def test_missing_key(self):
        m = good_manifest(); del m["binary"]
        self.assertTrue(any("missing key: binary" in e for e in manifest.validate(m)))

    def test_gapfill_requires_not_installed_flag(self):
        m = good_manifest(); m["fidelity"]["is_installed_server"] = True
        self.assertTrue(any("is_installed_server" in e for e in manifest.validate(m)))
        m["fidelity"]["is_installed_server"] = None
        self.assertTrue(any("is_installed_server" in e for e in manifest.validate(m)))

    def test_gapfill_files_consistency(self):
        m = good_manifest(); m["gapfill"]["files"] = []
        self.assertTrue(any("no files are listed" in e for e in manifest.validate(m)))
        m = good_manifest(); m["gapfill"]["applied"] = False
        self.assertTrue(any("applied is false" in e for e in manifest.validate(m)))

    def test_bad_pin_and_revision_mismatch(self):
        m = good_manifest(); m["pins"]["core"]["sha"] = "abc123"
        self.assertTrue(any("40-hex" in e for e in manifest.validate(m)))
        m = good_manifest(); m["revisions"]["module"] = "c" * 40
        self.assertTrue(any("differs from pin" in e for e in manifest.validate(m)))

    def test_binary_rules(self):
        m = good_manifest(); m["diagnostics"]["errors"] = 2
        self.assertTrue(any("errors is non-zero" in e for e in manifest.validate(m)))
        m = good_manifest(); m["binary"] = {"built": False}
        self.assertTrue(any("no reason" in e for e in manifest.validate(m)))
        m = good_manifest(); m["binary"]["sha256"] = "zz"
        self.assertTrue(any("binary.sha256" in e for e in manifest.validate(m)))

    def test_overlay_total_and_hashes(self):
        m = good_manifest(); m["overlay"]["summary"]["total"] = 9
        self.assertTrue(any("overlay.summary.total" in e for e in manifest.validate(m)))
        m = good_manifest(); m["overlay"]["files"][0]["overlay_sha256"] = ""
        self.assertTrue(any("no sha256" in e for e in manifest.validate(m)))

    def test_limitations_required(self):
        m = good_manifest(); m["limitations"] = []
        self.assertTrue(any("limitations" in e for e in manifest.validate(m)))


class Parsers(unittest.TestCase):
    LOG = ("[1/3] Building CXX object a.o\n"
           "/x/modules/mod-playerbots/src/Bot/CompanionLife.cpp:5:1: warning: unused [-Wunused-variable]\n"
           "/x/src/server/game/Foo.cpp:9:1: warning: bar [-Wshadow]\n"
           "/x/src/server/game/Foo.cpp:9:1: warning: baz [-Wshadow]\n"
           "/x/src/server/game/Bad.cpp:1:1: error: nope\n[3/3] Linking\n")

    def test_build_log(self):
        d = manifest.parse_build_log(self.LOG)
        self.assertEqual((d["warnings"], d["errors"], d["ninja_steps"]), (3, 1, 3))
        self.assertEqual(d["warnings_in_companion_files"], 1)
        self.assertEqual(d["warning_categories_top"]["-Wshadow"], 2)

    def test_ccache(self):
        self.assertEqual(manifest.parse_ccache("Hits: 10\nMisses: 5"), {"hits": 10, "misses": 5})

    def test_isa(self):
        d = manifest.isa_counts("  vmovdqa %ymm0,%ymm1\n  vpaddd %zmm0,%zmm1,%zmm2\n  add %rax,%rbx\n")
        self.assertEqual((d["ymm_register_lines"], d["zmm_register_lines"]), (1, 1))


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


class OverlayVerifier(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.mod, self.ov = t / "mod", t / "ov"
        (self.mod / "src").mkdir(parents=True)
        (self.ov / "src").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.mod)], check=True)
        (self.mod / "src/same.cpp").write_text("same\n")
        (self.mod / "src/changed.cpp").write_text("old\n")
        (self.mod / "src/other.cpp").write_text("o\n")
        git(self.mod, "add", "-A")
        git(self.mod, "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "base")
        self.sha = git(self.mod, "rev-parse", "HEAD").strip()
        (self.ov / "src/same.cpp").write_text("same\n")
        (self.ov / "src/changed.cpp").write_text("new\n")
        (self.ov / "src/added.cpp").write_text("add\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_classify(self):
        rels = overlay.overlay_files(self.ov, "src")
        rows = {r["path"]: r["kind"] for r in overlay.classify(self.mod, self.sha, self.ov, rels)}
        self.assertEqual(rows, {"src/added.cpp": "NEW", "src/changed.cpp": "CHANGED", "src/same.cpp": "SAME"})
        self.assertEqual(overlay.summarize(overlay.classify(self.mod, self.sha, self.ov, rels))["NEW"], 1)

    def test_apply_and_revert_round_trip(self):
        rels = overlay.overlay_files(self.ov, "src")
        overlay.apply(self.mod, self.ov, rels)
        self.assertEqual((self.mod / "src/changed.cpp").read_text(), "new\n")
        self.assertTrue((self.mod / "src/added.cpp").exists())
        overlay.revert(self.mod, self.sha, rels)
        self.assertEqual((self.mod / "src/changed.cpp").read_text(), "old\n")
        self.assertFalse((self.mod / "src/added.cpp").exists())
        self.assertEqual(git(self.mod, "status", "--porcelain").strip(), "")

    def test_apply_refuses_foreign_edits(self):
        (self.mod / "src/other.cpp").write_text("tampered\n")
        with self.assertRaises(SystemExit):
            overlay.apply(self.mod, self.ov, overlay.overlay_files(self.ov, "src"))

    def test_revert_refuses_foreign_edits_and_keeps_them(self):
        rels = overlay.overlay_files(self.ov, "src")
        overlay.apply(self.mod, self.ov, rels)
        (self.mod / "src/other.cpp").write_text("precious uncommitted work\n")
        with self.assertRaises(SystemExit):
            overlay.revert(self.mod, self.sha, rels)
        self.assertEqual((self.mod / "src/other.cpp").read_text(), "precious uncommitted work\n")
        self.assertTrue((self.mod / "src/added.cpp").exists())  # nothing was reverted

    def test_live_looking_module_refused_unless_flagged(self):
        live = Path(self.tmp.name) / "AzerothCore" / "azerothcore-wotlk" / "modules" / "mod-playerbots"
        live.parent.mkdir(parents=True)
        self.mod.rename(live)
        rels = overlay.overlay_files(self.ov, "src")
        self.assertTrue(overlay.looks_live(live))
        for fn in (lambda: overlay.apply(live, self.ov, rels), lambda: overlay.revert(live, self.sha, rels)):
            with self.assertRaises(SystemExit) as cm:
                fn()
            self.assertIn("live install", str(cm.exception))
        self.assertEqual((live / "src/changed.cpp").read_text(), "old\n")
        overlay.apply(live, self.ov, rels, allow_live=True)
        self.assertEqual((live / "src/changed.cpp").read_text(), "new\n")
        self.mod = live  # tearDown cleans the whole tmp dir

    def test_scratch_module_is_not_live(self):
        self.assertFalse(overlay.looks_live(self.mod))

    def test_drift_detection(self):
        (self.mod / "src/changed.cpp").write_text("upstream moved\n")
        git(self.mod, "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qam", "drift")
        self.assertEqual(overlay.drift(self.mod, self.sha, "HEAD", ["src/changed.cpp", "src/same.cpp"]), ["src/changed.cpp"])


class MirrorCompleteness(unittest.TestCase):
    """The repo mirror alone must satisfy every Companion*.h include (no stand-ins)."""

    def test_companion_includes_resolve(self):
        have = {p.name for p in (ROOT / "mod-playerbots-companions/src").rglob("*.h")}
        missing = set()
        for p in (ROOT / "mod-playerbots-companions/src").rglob("*"):
            if p.suffix in (".h", ".cpp"):
                for m in re.finditer(r'#include "(Companion[A-Za-z]+\.h)"', p.read_text(errors="replace")):
                    if m.group(1) not in have:
                        missing.add(m.group(1))
        self.assertEqual(missing, set(), "Companion headers used but not mirrored")


class PinsAndTools(unittest.TestCase):
    def test_pins(self):
        p = json.loads((NB / "pins.json").read_text())
        for k in ("core", "module"):
            self.assertRegex(p[k]["sha"], r"^[0-9a-f]{40}$")
            self.assertIn(p[k]["confidence"], ("documented", "inferred"))
        self.assertTrue(p["owner_confirm"])
        self.assertIn("-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", p["cmake"]["flags"])


if __name__ == "__main__":
    unittest.main()
