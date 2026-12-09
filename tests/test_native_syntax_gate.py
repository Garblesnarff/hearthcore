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


def paths_of(event: str) -> list[str]:
    block = re.search(rf"^  {event}:\n(.*?)(?=^  \w|^\w)", WORKFLOW, re.S | re.M).group(1)
    return re.findall(r'^\s+- "([^"]+)"', block, re.M)


class PathFilter(unittest.TestCase):
    def test_native_paths_trigger_both_events(self):
        for ev in ("pull_request", "push"):
            p = paths_of(ev)
            self.assertIn("mod-playerbots-companions/**", p)
            self.assertIn("native-patches/**", p)
            self.assertIn("ops/ci/native_syntax_gate.py", p)

    def test_python_only_paths_are_not_listed(self):
        for ev in ("pull_request", "push"):
            for p in paths_of(ev):
                self.assertFalse(p.startswith(("hearthcore", "tests", "docs")), p)
                self.assertNotIn(p, ("**", "*"))

    def test_dispatch_timeout_and_cache_present(self):
        self.assertIn("workflow_dispatch:", WORKFLOW)
        self.assertRegex(WORKFLOW, r"timeout-minutes:\s*\d+")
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
