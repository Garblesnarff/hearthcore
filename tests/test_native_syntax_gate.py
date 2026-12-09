"""Offline tests for ops/ci/native_syntax_gate.py and .github/workflows/native-syntax.yml (no network, no compiler)."""
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("native_syntax_gate", ROOT / "ops/ci/native_syntax_gate.py")
gate = importlib.util.module_from_spec(spec)
sys.modules["native_syntax_gate"] = gate
spec.loader.exec_module(gate)
WORKFLOW = (ROOT / ".github/workflows/native-syntax.yml").read_text()


spec2 = importlib.util.spec_from_file_location("native_paths_changed", ROOT / "ops/ci/native_paths_changed.py")
paths = importlib.util.module_from_spec(spec2)
sys.modules["native_paths_changed"] = paths
spec2.loader.exec_module(paths)


class PathFilter(unittest.TestCase):
    def test_native_paths_trigger(self):
        for f in ("mod-playerbots-companions/src/Bot/CompanionMail.cpp", "native-patches/core/0008-perf-idle-grid-unload.patch",
                  "ops/ci/native_syntax_gate.py", "ops/ci/native-syntax-pins.json", ".github/workflows/native-syntax.yml"):
            self.assertTrue(paths.is_native(f), f)

    def test_python_only_paths_do_not_trigger(self):
        for f in ("hearthcore/cli.py", "tests/test_x.py", "docs/native-build/NATIVE_SYNTAX_GATE.md", "ops/sync-monorepo.sh",
                  "azeroth-watch/static/app.js", "README.md", ".github/workflows/ci.yml"):
            self.assertFalse(paths.is_native(f), f)

    def test_changed_files_in_a_scratch_repo(self):
        with tempfile.TemporaryDirectory() as t:
            def g(*a):
                return subprocess.run(["git", "-C", t, "-c", "user.email=a@b", "-c", "user.name=t", *a],
                                      check=True, capture_output=True, text=True).stdout
            g("init", "-q", "-b", "main")
            Path(t, "a.py").write_text("1")
            g("add", "-A"); g("commit", "-qm", "base")
            g("checkout", "-qb", "pr")
            Path(t, "b.py").write_text("2")
            g("add", "-A"); g("commit", "-qm", "py only")
            out = subprocess.run([sys.executable, str(ROOT / "ops/ci/native_paths_changed.py"), "--base", "main"],
                                 cwd=t, capture_output=True, text=True).stdout.strip()
            self.assertEqual(out, "native=false")
            Path(t, "mod-playerbots-companions/src").mkdir(parents=True)
            Path(t, "mod-playerbots-companions/src/x.cpp").write_text("3")
            g("add", "-A"); g("commit", "-qm", "native")
            out = subprocess.run([sys.executable, str(ROOT / "ops/ci/native_paths_changed.py"), "--base", "main"],
                                 cwd=t, capture_output=True, text=True).stdout.strip()
            self.assertEqual(out, "native=true")

    def test_unknown_base_means_run_the_gate(self):
        for base in ("0" * 40, "no-such-ref"):
            r = subprocess.run([sys.executable, str(ROOT / "ops/ci/native_paths_changed.py"), "--base", base],
                               cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), "native=true", base)


class Workflow(unittest.TestCase):
    def test_no_workflow_level_path_filter_and_always_run_result_job(self):
        self.assertNotRegex(WORKFLOW, r"(?m)^\s+paths:")
        self.assertIn("native-syntax-result:", WORKFLOW)
        self.assertRegex(WORKFLOW, r"(?s)native-syntax-result:.*?if: always\(\)")
        self.assertIn("needs.changes.outputs.native == 'true'", WORKFLOW)  # the expensive job is skipped for Python-only PRs

    def test_dispatch_timeout_and_cache_present(self):
        self.assertIn("workflow_dispatch:", WORKFLOW)
        self.assertEqual(len(re.findall(r"timeout-minutes:\s*\d+", WORKFLOW)), 3)
        self.assertIn("actions/cache@", WORKFLOW)
        self.assertIn("ops/ci/native_syntax_gate.py", WORKFLOW)
        self.assertNotIn("pull_request_target", WORKFLOW)

    def test_workflow_actions_are_pinned_to_full_sha(self):
        for ref in re.findall(r"uses:\s*\S+@(\S+)", WORKFLOW):
            self.assertRegex(ref, r"^[0-9a-f]{40}$")


class Pins(unittest.TestCase):
    def good(self, **over):
        d = {"core": {"url": "https://github.com/a/b", "sha": "a" * 40},
             "module": {"url": "https://github.com/a/c", "sha": "b" * 40}}
        d.update(over)
        return d

    def load(self, data):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "pins.json"
            if data is not None:
                p.write_text(data if isinstance(data, str) else json.dumps(data))
            return gate.load_pins(p)

    def test_repo_pins_are_valid_and_match_inventory_document(self):
        pins = gate.load_pins()
        doc = (ROOT / "docs/native-build/ACER_SOURCE_INVENTORY.md").read_text()
        self.assertIn(pins["core"]["sha"][:9], doc)
        self.assertIn(pins["module"]["sha"][:8], doc)

    def test_bad_core_patch_list_refused(self):
        for bad in (["../../etc/passwd"], "0008.patch", ["0008 x.patch"], [1]):
            with self.assertRaises(gate.GateError):
                self.load(self.good(core_patches=bad))
        self.assertEqual(self.load(self.good(core_patches=["0008-a.patch"]))["core_patches"], ["0008-a.patch"])

    def test_refuses_without_pins_file(self):
        with self.assertRaises(gate.GateError):
            self.load(None)

    def test_refuses_bad_json_short_sha_missing_key_and_bad_url(self):
        for bad in ("{not json",
                    self.good(core={"url": "https://github.com/a/b", "sha": "7f12e89ee"}),
                    {"module": self.good()["module"]},
                    self.good(module={"url": "file:///etc", "sha": "b" * 40}),
                    self.good(module={"url": "https://github.com/a/c"})):
            with self.assertRaises(gate.GateError, msg=str(bad)):
                self.load(bad)

    def test_cli_exit_2_without_pins_and_never_creates_the_work_dir_tree(self):
        with tempfile.TemporaryDirectory() as t:
            r = subprocess.run([sys.executable, str(ROOT / "ops/ci/native_syntax_gate.py"), "--work", t + "/w",
                                "--pins", t + "/missing.json"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("pins file not found", r.stderr)
            self.assertFalse((Path(t) / "w").exists())


class PinsAgreement(unittest.TestCase):
    def test_core_patches_exist_and_are_ordered_names(self):
        pins = gate.load_pins()
        self.assertEqual(pins["core_patches"], sorted(pins["core_patches"]))
        for n in pins["core_patches"]:
            self.assertTrue((ROOT / "native-patches/core" / n).is_file(), n)

    def test_both_pins_files_agree_when_the_second_exists(self):
        other = ROOT / "ops/native-build/pins.json"
        if not other.is_file():
            self.skipTest("ops/native-build/pins.json not on this branch (arrives with #276)")
        a = json.loads((ROOT / "ops/ci/native-syntax-pins.json").read_text())
        b = json.loads(other.read_text())
        for k in ("core", "module"):
            self.assertEqual((a[k]["sha"], a[k]["url"]), (b[k]["sha"], b[k]["url"]), k)


class Orphans(unittest.TestCase):
    def test_depfile_parse_and_orphan_detection(self):
        d = parse = gate.parse_depfile("a.o: /m/src/a.cpp \\\n /m/src/Bot/Used.h /x/core.h\n")
        self.assertEqual(d, {"/m/src/a.cpp", "/m/src/Bot/Used.h", "/x/core.h"})
        with tempfile.TemporaryDirectory() as t:
            ov, mod = Path(t) / "ov", Path(t) / "mod"
            for rel in ("src/Bot/Used.h", "src/Bot/Orphan.h", "src/Bot/a.cpp"):
                (ov / rel).parent.mkdir(parents=True, exist_ok=True)
                (ov / rel).write_text("")
            (mod / "src/Bot").mkdir(parents=True)
            self.assertEqual(gate.orphan_headers(ov, mod, {str(mod / "src/Bot/Used.h")}), ["src/Bot/Orphan.h"])

    def test_wrapper_includes_core_prelude_before_the_header(self):
        src = gate.wrapper_source("/m/src/Bot/H.h")
        lines = src.strip().splitlines()
        self.assertEqual(lines[-1], '#include "/m/src/Bot/H.h"')
        self.assertIn('#include "SharedDefines.h"', lines[:-1])
        self.assertIn('#include "DBCStructure.h"', lines[:-1])


class Selection(unittest.TestCase):
    def test_translation_units_are_every_overlay_cpp(self):
        tus = gate.overlay_translation_units(ROOT / "mod-playerbots-companions")
        on_disk = sorted(str(p.relative_to(ROOT / "mod-playerbots-companions"))
                         for p in (ROOT / "mod-playerbots-companions/src").rglob("*.cpp"))
        self.assertEqual(tus, on_disk)
        self.assertIn("src/Ai/Base/Strategy/CompanionCraftStrategy.cpp", tus)  # the file of the #271 defect
        self.assertTrue(all(t.startswith("src/") for t in tus))

    def test_empty_overlay_is_an_error(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "src").mkdir()
            with self.assertRaises(gate.GateError):
                gate.overlay_translation_units(Path(t))

    def test_syntax_only_command_rewrite(self):
        e = {"directory": "/b", "file": "/s/a.cpp",
             "command": "ccache /usr/bin/g++ -DX=1 -I/inc -O3 -MD -MT a.o -MF a.o.d -o a.o -c /s/a.cpp"}
        cmd = gate.syntax_only_command(e)
        self.assertEqual(cmd[:2], ["/usr/bin/g++", "-fsyntax-only"])
        for bad in ("-o", "-c", "-MD", "-MF", "a.o", "ccache"):
            self.assertNotIn(bad, cmd)
        self.assertEqual(cmd[-1], "/s/a.cpp")

    def test_refuses_to_delete_a_tree_it_did_not_create(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "tree").mkdir()
            (Path(t) / "tree" / "precious.txt").write_text("x")
            with self.assertRaises(gate.GateError):
                gate.prepare(Path(t), ROOT / "mod-playerbots-companions", gate.load_pins(), lambda m: None)
            self.assertTrue((Path(t) / "tree" / "precious.txt").exists())


if __name__ == "__main__":
    unittest.main()
