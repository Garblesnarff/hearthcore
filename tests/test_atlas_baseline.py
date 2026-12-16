"""Unit tests for ops/atlas_sample.sh and ops/atlas_report.py (#336 N8)."""
from __future__ import annotations

import csv
import datetime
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
    after = ["S"] + ["0"] * 10 + [str(utime), str(stime)] + ["0"] * 6 + ["10000"] + ["0"] * 5
    (pdir / "stat").write_text(f"{pid} (worldserver) " + " ".join(after) + "\n", encoding="utf-8")
    (pdir / "status").write_text(f"Name:\tworldserver\nVmRSS:\t{rss_kb} kB\nVmSwap:\t{swap_kb} kB\n", encoding="utf-8")


class TestAtlasBaseline(unittest.TestCase):
    def test_sampler_first_sample_no_cpu_fresh_mem_and_partial_block_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            proc = t / "proc"
            _make_fake_proc(proc, 4242, utime=2000, stime=500, rss_kb=2048000, swap_kb=1024000, uptime_s=1000)

            slog = t / "Server.log"
            # Starts with an orphaned Percentiles line (partial block) -> must be skipped.
            slog.write_text(
                "|- Percentiles (95, 99, max): 99ms, 99ms, 999ms\n"
                "Update time diff: 10ms with 0 players online\n"
                "Last 500 diffs summary:\n"
                "|- Mean: 10ms\n"
                "|- Median: 10ms\n"
                "|- Percentiles (95, 99, max): 14ms, 20ms, 40ms\n"
                "Last 500 diffs summary:\n"
                "|- Mean: 14ms\n"
                "|- Percentiles (95, 99, max): 18ms, 25ms, 55ms\n",
                encoding="utf-8",
            )
            now_local = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            plog = t / "Playerbots.log"
            plog.write_text(
                f"{now_local} companion_mem: bots=65 humans=0 maps=31 grids_loaded=674 lease_bots=17 craft_bots=17\n",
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
            subprocess.run(["bash", str(SAMPLER)], env=env, capture_output=True, text=True, check=True)
            with out_csv.open("r", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            # First sample MUST NOT report lifetime average CPU %
            self.assertEqual(rows[0]["cpu_pct"], "")
            self.assertEqual(rows[0]["bots"], "65")
            self.assertEqual(rows[0]["humans"], "0")
            self.assertEqual(rows[0]["diff_samples"], "2")
            self.assertEqual(rows[0]["diff_mean_ms"], "12.00")
            self.assertEqual(rows[0]["diff_max_ms"], "55")

    def test_unset_server_log_and_stale_mem_leave_columns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            proc = t / "proc"
            _make_fake_proc(proc, 4242, utime=2000, stime=500, rss_kb=1024000, swap_kb=0)
            out_csv = t / "atlas.csv"
            env = {k: v for k, v in os.environ.items() if not k.startswith("HEARTHCORE_")}
            env.update({"PROC_ROOT": str(proc), "WORLDSERVER_PID": "4242", "HEARTHCORE_ATLAS_CSV": str(out_csv)})
            subprocess.run(["bash", str(SAMPLER)], env=env, capture_output=True, text=True, check=True)
            with out_csv.open("r", encoding="utf-8") as f:
                r = list(csv.DictReader(f))[0]
            self.assertEqual(r["bots"], "")
            self.assertEqual(r["diff_samples"], "")

            # Stale companion_mem line (> 900 s old) must be ignored
            plog = t / "Playerbots.log"
            plog.write_text("2020-01-01 00:00:00 companion_mem: bots=65 humans=0\n", encoding="utf-8")
            env["HEARTHCORE_PLAYERBOTS_LOG"] = str(plog)
            subprocess.run(["bash", str(SAMPLER)], env=env, capture_output=True, text=True, check=True)
            with out_csv.open("r", encoding="utf-8") as f:
                r2 = list(csv.DictReader(f))[1]
            self.assertEqual(r2["bots"], "")

    def test_report_average_caveat_and_marginal_step(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.csv"
            hdr = "ts_utc,status,pid,uptime_s,cpu_pct,rss_kb,swap_kb,total_kb,bots,humans,diff_samples,diff_mean_ms,diff_p95_ms,diff_p99_ms,diff_max_ms\n"
            # 1) Too few samples (< 3 per level) -> marginal refused
            p.write_text(
                hdr
                + "2026-12-16T05:00:00Z,ok,1,100,24.0,2000000,1000000,3072000,65,0,50,10.00,14,20,40\n"
                + "2026-12-16T05:10:00Z,ok,1,700,26.0,2100000,1000000,3174400,70,0,50,12.00,16,22,50\n",
                encoding="utf-8",
            )
            r1 = subprocess.run(["python3", str(REPORT), str(p)], capture_output=True, text=True, check=True)
            self.assertIn("average per bot, including fixed server cost; not marginal", r1.stdout)
            self.assertNotIn("ms/bot", r1.stdout)
            self.assertIn("refused", r1.stdout)

            # 2) >= 3 samples at 65 bots (3000 MiB, 24%) and >= 3 samples at 70 bots (3100 MiB, 26%) -> +20 MiB/bot, +0.40%/bot
            rows = [hdr]
            for i in range(3):
                rows.append(f"2026-12-16T05:0{i}:00Z,ok,1,100,24.0,2048000,1024000,3072000,65,0,50,10.00,14,20,40\n")
            for i in range(3):
                rows.append(f"2026-12-16T05:1{i}:00Z,ok,1,700,26.0,2150400,1024000,3174400,70,0,50,10.00,14,20,40\n")
            p.write_text("".join(rows), encoding="utf-8")
            r2 = subprocess.run(["python3", str(REPORT), str(p)], capture_output=True, text=True, check=True)
            self.assertIn("+20.00 MiB/bot", r2.stdout)
            self.assertIn("+0.40%/bot", r2.stdout)
            self.assertIn("coincides with an active lab dungeon run", r2.stdout)
            self.assertIn("is an upper bound", r2.stdout)

            # 3) Three levels: ADJACENT pairs only (65->70 and 70->80), each printed; 65->80 is not compared.
            rows = [hdr]
            for i in range(3):
                rows.append(f"2026-12-16T05:0{i}:00Z,ok,1,100,24.0,2048000,1024000,3072000,65,0,50,10.00,14,20,40\n")
            for i in range(3):
                rows.append(f"2026-12-16T05:1{i}:00Z,ok,1,700,26.0,2150400,1024000,3174400,70,0,50,10.00,14,20,40\n")
            for i in range(3):
                rows.append(f"2026-12-16T05:2{i}:00Z,ok,1,900,30.0,2252800,1024000,3276800,80,0,50,10.00,14,20,40\n")
            p.write_text("".join(rows), encoding="utf-8")
            r3 = subprocess.run(["python3", str(REPORT), str(p)], capture_output=True, text=True, check=True)
            self.assertIn("`65` bots n=3 -> `70` bots n=3", r3.stdout)
            self.assertIn("`70` bots n=3 -> `80` bots n=3", r3.stdout)
            self.assertNotIn("`65` bots n=3 -> `80`", r3.stdout)
            self.assertIn("+10.00 MiB/bot", r3.stdout)
            self.assertIn("is an upper bound", r3.stdout)

            # 4) A middle level with < 3 samples: its pairs are refused, not skipped over.
            rows = [hdr]
            for i in range(3):
                rows.append(f"2026-12-16T05:0{i}:00Z,ok,1,100,24.0,2048000,1024000,3072000,65,0,50,10.00,14,20,40\n")
            rows.append("2026-12-16T05:10:00Z,ok,1,700,26.0,2150400,1024000,3174400,70,0,50,10.00,14,20,40\n")
            for i in range(3):
                rows.append(f"2026-12-16T05:2{i}:00Z,ok,1,900,30.0,2252800,1024000,3276800,80,0,50,10.00,14,20,40\n")
            p.write_text("".join(rows), encoding="utf-8")
            r4 = subprocess.run(["python3", str(REPORT), str(p)], capture_output=True, text=True, check=True)
            self.assertIn("refused", r4.stdout)
            self.assertEqual(r4.stdout.count("refused"), 3)  # 65->70, 70->80 refused; no valid pair -> overall refusal
            self.assertNotIn("is an upper bound", r4.stdout)

    def test_split_diff_block_is_completed_in_the_next_sample(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            proc = t / "proc"
            _make_fake_proc(proc, 4242, utime=2000, stime=500, rss_kb=2048000, swap_kb=0)
            slog = t / "Server.log"
            slog.write_text("Last 500 diffs summary:\n|- Mean: 10ms\n", encoding="utf-8")
            out_csv = t / "atlas.csv"
            env = {**os.environ, "PROC_ROOT": str(proc), "WORLDSERVER_PID": "4242",
                   "HEARTHCORE_ATLAS_CSV": str(out_csv), "HEARTHCORE_SERVER_LOG": str(slog),
                   "HEARTHCORE_PLAYERBOTS_LOG": str(t / "none.log")}
            subprocess.run(["bash", str(SAMPLER)], env=env, capture_output=True, text=True, check=True)
            with slog.open("a", encoding="utf-8") as f:
                f.write("|- Percentiles (95, 99, max): 14ms, 20ms, 40ms\n")
            subprocess.run(["bash", str(SAMPLER)], env=env, capture_output=True, text=True, check=True)
            with out_csv.open("r", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(rows[0]["diff_samples"], "0")
            self.assertEqual(rows[1]["diff_samples"], "1")
            self.assertEqual(rows[1]["diff_mean_ms"], "10.00")
            self.assertEqual(rows[1]["diff_max_ms"], "40")
            # The block is counted once: a third sample with no new data sees nothing.
            subprocess.run(["bash", str(SAMPLER)], env=env, capture_output=True, text=True, check=True)
            with out_csv.open("r", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(rows[2]["diff_samples"], "0")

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
