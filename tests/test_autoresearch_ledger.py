"""AutoResearch ledger: hash chain, append-only behaviour, outcome vocabulary. Offline, no compiler."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from hearthcore.autoresearch import OUTCOMES
from hearthcore.autoresearch.ledger import GENESIS, Ledger, LedgerError, is_extension_of


def mk(tmp):
    ts = iter(f"2026-01-01T00:00:{i:02d}.000000Z" for i in range(60))
    led = Ledger(Path(tmp) / "l.jsonl", clock=lambda: next(ts))
    led.append("LOCK", {"program": "p"})
    led.append("BASELINE", {"margin": 0.03})
    for i in range(3):
        led.append("EXPERIMENT", {"experiment": f"H{i}", "outcome": "REJECTED", "reason": "x"})
    return led


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.led = mk(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def lines(self):
        return self.led.path.read_text().splitlines()

    def write(self, lines):
        self.led.path.write_text("\n".join(lines) + "\n")

    def test_clean_chain_verifies_and_links(self):
        self.assertEqual(self.led.verify(), [])
        es = self.led.entries()
        self.assertEqual(es[0]["prev"], GENESIS)
        for a, b in zip(es, es[1:]):
            self.assertEqual(b["prev"], a["hash"])
        self.assertEqual(self.led.head(), es[-1]["hash"])

    def test_edit_of_any_field_is_detected(self):
        ls = self.lines()
        e = json.loads(ls[3])
        e["data"]["outcome"] = "ACCEPTED"          # a failure rewritten as a success
        ls[3] = json.dumps(e, sort_keys=True, separators=(",", ":"))
        self.write(ls)
        self.assertTrue(any("hash mismatch" in p for p in self.led.verify()))

    def test_edit_with_recomputed_line_hash_breaks_the_next_link(self):
        from hearthcore.autoresearch.ledger import canonical, line_hash
        ls = self.lines()
        e = json.loads(ls[3])
        e["data"]["outcome"] = "ACCEPTED"
        body = {k: v for k, v in e.items() if k != "hash"}
        e["hash"] = line_hash(body)
        ls[3] = canonical(e)
        self.write(ls)
        self.assertTrue(any("prev hash" in p for p in self.led.verify()))

    def test_delete_reorder_insert_truncate(self):
        ls = self.lines()
        for name, mutated in (("delete", ls[:2] + ls[3:]), ("reorder", ls[:2] + [ls[3], ls[2]] + ls[4:]),
                              ("duplicate", ls + [ls[-1]]), ("drop-first", ls[1:])):
            self.write(mutated)
            self.assertTrue(self.led.verify(), name)
        self.led.path.write_text("\n".join(ls) + "\n" + ls[-1][:20])     # torn write
        self.assertTrue(self.led.verify())

    def test_truncation_of_the_tail_is_caught_by_an_anchor(self):
        head = self.led.head()
        ls = self.lines()
        self.write(ls[:-1])                      # still a valid chain, but shorter
        self.assertEqual(self.led.verify(), [])
        self.assertTrue(self.led.verify(anchor=head))

    def test_append_refuses_a_broken_ledger(self):
        ls = self.lines()
        self.write(ls[:2] + ls[3:])
        with self.assertRaises(LedgerError):
            self.led.append("STOP", {"reason": "x"})

    def test_unknown_outcome_and_type_are_refused(self):
        with self.assertRaises(LedgerError):
            self.led.append("EXPERIMENT", {"experiment": "x", "outcome": "WIN"})
        with self.assertRaises(LedgerError):
            self.led.append("NOTE", {})
        self.assertEqual(self.led.verify(), [])

    def test_every_documented_outcome_is_accepted(self):
        for i, o in enumerate(OUTCOMES):
            self.led.append("EXPERIMENT", {"experiment": f"X{i}", "outcome": o, "reason": ""})
        self.assertEqual(self.led.verify(), [])

    def test_structure_rules(self):
        td = tempfile.mkdtemp()
        led = Ledger(Path(td) / "x.jsonl")
        led.append("BASELINE", {})
        self.assertTrue(led.verify())                 # first entry must be LOCK
        led2 = Ledger(Path(td) / "y.jsonl")
        led2.append("LOCK", {})
        led2.append("EXPERIMENT", {"experiment": "a", "outcome": "CRASH"})
        self.assertTrue(any("before BASELINE" in p for p in led2.verify()))

    def test_git_style_append_only_check(self):
        old = self.led.path.read_text()
        self.led.append("STOP", {"reason": "budget"})
        new = self.led.path.read_text()
        self.assertTrue(is_extension_of(old, new))
        self.assertFalse(is_extension_of(new, old))
        self.assertFalse(is_extension_of(old, old.replace("REJECTED", "ACCEPTED", 1) + "x\n"))

    def test_concurrent_appends_keep_the_chain(self):
        def work(k):
            for i in range(5):
                self.led.append("EXPERIMENT", {"experiment": f"T{k}-{i}", "outcome": "CRASH", "reason": ""})
        ts = [threading.Thread(target=work, args=(k,)) for k in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(self.led.verify(), [])
        self.assertEqual(len(self.led.entries()), 5 + 20)


class Cli(unittest.TestCase):
    def test_verify_ledger_and_report_commands(self):
        import contextlib, io
        from hearthcore.autoresearch.__main__ import main
        with tempfile.TemporaryDirectory() as td:
            led = mk(td)
            repo = Path(td) / "repo"
            (repo / "research/ledger").mkdir(parents=True)
            (repo / "research/ledger/p.jsonl").write_text(led.path.read_text())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["--repo", str(repo), "--program", "p", "verify-ledger"]), 0)
                self.assertEqual(main(["--repo", str(repo), "--program", "p", "report"]), 0)
            self.assertIn('"ok": true', out.getvalue())
            self.assertIn("Outcome counts: REJECTED=3", out.getvalue())
            p = repo / "research/ledger/p.jsonl"
            p.write_text(p.read_text().replace("REJECTED", "ACCEPTED", 1))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--repo", str(repo), "--program", "p", "verify-ledger"]), 1)


if __name__ == "__main__":
    unittest.main()
