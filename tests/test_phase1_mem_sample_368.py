"""Unit tests for ops/phase1_mem_sample.py (#368 Phase 1 memory sampler & OLS fitter)."""
from __future__ import annotations

import csv
import importlib.util
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "ops" / "phase1_mem_sample.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("phase1_mem_sample", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestPhase1MemSample368(unittest.TestCase):
    def test_fit_csv_recovers_exact_linear_model(self) -> None:
        mod = _load_mod()
        # Synthetic exact data: total_mib = 2700 + 1.25 * grids + 3.0 * bots
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sample.csv"
            fields = [
                "ts_utc", "elapsed_s", "pid", "rss_mib", "swap_mib", "total_mib",
                "bots_online", "humans_online", "mem_ts", "mem_bots",
                "grids_continent", "grids_instance", "creatures", "gameobjects",
            ]
            with p.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                w.writeheader()
                # Settled base points (bots=0, grids=0)
                for el in (60.0, 65.0, 70.0):
                    w.writerow({
                        "ts_utc": "2026-12-22T00:01:00Z", "elapsed_s": str(el), "pid": "1",
                        "rss_mib": "2700.00", "swap_mib": "0.00", "total_mib": "2700.00",
                        "bots_online": "0", "humans_online": "0", "mem_ts": "", "mem_bots": "",
                        "grids_continent": "", "grids_instance": "", "creatures": "", "gameobjects": "",
                    })
                for idx, g in enumerate((500, 600, 700, 800)):
                    tot = 2700.0 + 1.25 * g + 3.0 * 67
                    w.writerow({
                        "ts_utc": f"2026-12-22T00:{10*(idx+1):02d}:00Z", "elapsed_s": str(600 * (idx + 1)),
                        "pid": "1", "rss_mib": f"{tot:.2f}", "swap_mib": "0.00", "total_mib": f"{tot:.2f}",
                        "bots_online": "67", "humans_online": "0",
                        "mem_ts": f"2026-12-21 23:{10*(idx+1):02d}:00", "mem_bots": "67",
                        "grids_continent": str(g), "grids_instance": "0",
                        "creatures": str(g * 85), "gameobjects": str(g * 27),
                    })
            buf = io.StringIO()
            with redirect_stdout(buf):
                mod.fit_csv(p)
            out = buf.getvalue()
            self.assertIn("base     = 2700.00 MiB", out)
            self.assertIn("per_grid = 1.250 MiB/grid", out)
            self.assertIn("per_bot  = 3.00 MiB/bot", out)
            self.assertIn("RMSE     = 0.00 MiB", out)

    def test_mem_regex_parses_companion_mem_line(self) -> None:
        mod = _load_mod()
        line = (
            "2026-12-21 23:44:56 companion_mem: bots=67 humans=0 maps=31 "
            "grids_loaded=705 grids_continent=705 grids_instance=0 "
            "creatures=59535 gameobjects=19197 mgr_sched=47"
        )
        m = mod.MEM_RE.search(line)
        self.assertIsNotNone(m)
        assert m is not None
        self.assertEqual(m.group(1), "2026-12-21 23:44:56")
        self.assertEqual(m.group(2), "67")
        self.assertEqual(m.group(4), "705")
        self.assertEqual(m.group(5), "0")
        self.assertEqual(m.group(6), "59535")
        self.assertEqual(m.group(7), "19197")


if __name__ == "__main__":
    unittest.main()
