"""Unit tests for ops/atlas_sample.sh and ops/atlas_report.py (#336 N8)."""
from __future__ import annotations

import csv
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAMPLER = ROOT / "ops" / "atlas_sample.sh"
REPORT = ROOT / "ops" / "atlas_report.py"


def _make_fake_proc(proc: Path, pid: int, utime: int, stime: int, rss_kb: int, swap_kb: int, uptime_s: int = 1000) -> None:
    pdir = proc / str(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    (proc / "uptime").write_text(f"{uptime_s}.00 0.00\n", encoding="utf-8")
    (pdir / "comm").write_text("worldserver\n", encoding="utf-8")
    # stat fields: 1=pid 2=(comm) 3=S ... 14=utime 15=stime ... 22=starttime
    # After stripping "pid (comm) ", field 12=utime, 13=stime, 20=starttime.
    after = ["S"] + ["0"] * 10 + [str(utime), str(stime)] + ["0"] * 6 + ["10000"] + ["0"] * 5
    (pdir / "stat").write_text(f"{pid} (worldserver) " + " ".join(after) + "\n", encoding="utf-8")
    (pdir / "status").write_text(f"Name:\tworldserver\nVmRSS:\t{rss_kb} kB\nVmSwap:\t{swap_kb} kB\n", encoding="utf-8")


class TestAtlasBaseline(unittest.TestCase):
    def test_sampler_and_report_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            proc = t / "proc"
            _make_fake_proc(proc, 4242, utime=2000, stime=500, rss_kb=2048000, swap_kb=1024000, uptime_s=1000)

            slog = t / "Server.log"
            slog.write_text(
                "Update time diff: 10ms with 0 players online\n"
                "Last 500 diffs summary:\n"
                "|- Mean: 10ms\n"
                "|- Median: 10ms\n"
                "|- Percentiles (95, 99, max): 14ms, 20ms, 40ms\n"
                "Update time diff: 14ms with 0 players online\n"
                "Last 500 diffs summary:\n"
                "|- Mean: 14ms\n"
                "|- Median: 13ms\n"
                "|- Percentiles (95, 99, max): 18ms, 25ms, 55ms\n",
                encoding="utf-8",
            )
            plog = t / "Playerbots.log"
            plog.write_text(
                "2026-12-15 22:48:19 companion_mem: bots=65 humans=0 maps=31 grids_loaded=674 lease_bots=17 craft_bots=17\n",
                encoding="utf-8",
            )
            out_csv = t / "atlas.csv"

            env = {
                **os.environ,
                "PROC_ROOT": str(proc),
                "WORLDSERVER_PID": "4242",
                "HEARTHCORE_ATLAS_CSV": str(out_csv),
                "HEARTHCORE_SERVER_LOG": str(slog),
                "HEARTHCORE_PLAYERBOTS_LOG": str(plog),
            }
            r1 = subprocess.run(["bash", str(SAMPLER)], env=env, capture_output=True, text=True, check=True)
            self.assertIn(",ok,4242,", r1.stdout)

            # Append a second diff block and verify second sample reads only new diff block
            with slog.open("a", encoding="utf-8") as f:
                f.write(
                    "Last 500 diffs summary:\n"
                    "|- Mean: 12ms\n"
                    "|- Percentiles (95, 99, max): 16ms, 22ms, 30ms\n"
                )
            subprocess.run(["bash", str(SAMPLER)], env=env, capture_output=True, text=True, check=True)

            with out_csv.open("r", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["bots"], "65")
            self.assertEqual(rows[0]["humans"], "0")
            self.assertEqual(rows[0]["total_kb"], "3072000")
            self.assertEqual(rows[0]["diff_samples"], "2")
            self.assertEqual(rows[0]["diff_mean_ms"], "12.00")
            self.assertEqual(rows[0]["diff_max_ms"], "55")
            self.assertEqual(rows[1]["diff_samples"], "1")
            self.assertEqual(rows[1]["diff_mean_ms"], "12.00")
            self.assertEqual(rows[1]["diff_max_ms"], "30")

            rep = subprocess.run(["python3", str(REPORT), str(out_csv)], capture_output=True, text=True, check=True)
            self.assertIn("median 65 bots", rep.stdout)
            self.assertIn("46.15 MiB/bot", rep.stdout)
            self.assertIn("0.185 ms/bot", rep.stdout)

    def test_missing_process_writes_no_process_and_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            proc = t / "proc"
            proc.mkdir()
            (proc / "uptime").write_text("1000.00 0.00\n", encoding="utf-8")
            out_csv = t / "atlas.csv"
            env = {
                **os.environ,
                "PROC_ROOT": str(proc),
                "HEARTHCORE_ATLAS_CSV": str(out_csv),
                "HEARTHCORE_SERVER_LOG": str(t / "missing.log"),
                "HEARTHCORE_PLAYERBOTS_LOG": str(t / "missing2.log"),
            }
            r = subprocess.run(["bash", str(SAMPLER)], env=env, capture_output=True, text=True, check=True)
            self.assertIn(",no_process,", r.stdout)


if __name__ == "__main__":
    unittest.main()
