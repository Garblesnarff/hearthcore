"""Tests for ops/mem_report.py and the memory shell tools (mem_sample.sh, mem_alert.sh, worldserver-daily-restart.sh).

The shell tests run the scripts against a FAKE /proc and /sys tree (PROC_ROOT / SYS_ROOT) and never touch the real host.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hearthcore.core import ROOT

OPS = ROOT / "ops"
_spec = importlib.util.spec_from_file_location("mem_report", OPS / "mem_report.py")
mem_report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mem_report)

HEADER = "ts_utc,status,pid,uptime_s,rss_kb,swap_kb,total_kb,mem_available_kb,swap_total_kb,swap_free_kb,zram_orig_kb,zram_used_kb,tmp_used_kb,bots_online"
MB = 1024


def csv_line(minute: int, uptime_s: int, total_mb: float, avail_mb: float = 3000.0, status: str = "ok") -> str:
    hh, mm = divmod(minute, 60)
    ts = f"2026-12-14T{hh:02d}:{mm:02d}:00Z"
    total_kb = int(total_mb * MB)
    rss_kb = total_kb // 2
    return (f"{ts},{status},123,{uptime_s},{rss_kb},{total_kb - rss_kb},{total_kb},"
            f"{int(avail_mb * MB // 2)},4096000,{int(avail_mb * MB // 2)},,,,")


def make_csv(lines: list[str]) -> list[str]:
    return [HEADER, *lines]


class MemReportTests(unittest.TestCase):
    def test_steady_growth_gives_slope_and_projection(self):
        # 70 MB per hour, one sample every 10 minutes for 5 hours.
        lines = [csv_line(m, m * 60, 3000 + 70 * m / 60) for m in range(0, 301, 10)]
        rep = mem_report.build_report(mem_report.load_rows(make_csv(lines)), floor_mib=512)
        self.assertEqual(len(rep["runs"]), 1)
        run = rep["runs"][0]
        self.assertAlmostEqual(run["growth_mib_per_hour"], 70.0, delta=0.5)
        self.assertEqual(run["hours"], 5.0)
        self.assertAlmostEqual(run["first_total_mib"], 3000.0, delta=0.1)
        self.assertAlmostEqual(run["last_total_mib"], 3350.0, delta=0.1)
        # headroom 3000 MB, floor 512 MB: (3000 - 512) / 70 = 35.5 hours
        self.assertAlmostEqual(run["hours_to_floor"], 35.5, delta=0.5)

    def test_restart_in_the_middle_makes_two_runs(self):
        a = [csv_line(m, 3600 * 10 + m * 60, 4000 + 50 * m / 60) for m in range(0, 121, 10)]
        b = [csv_line(m, (m - 130) * 60, 1500 + 20 * (m - 130) / 60) for m in range(130, 251, 10)]
        rep = mem_report.build_report(mem_report.load_rows(make_csv(a + b)))
        self.assertEqual(len(rep["runs"]), 2)
        self.assertAlmostEqual(rep["runs"][0]["growth_mib_per_hour"], 50.0, delta=0.5)
        self.assertAlmostEqual(rep["runs"][1]["growth_mib_per_hour"], 20.0, delta=0.5)
        self.assertLess(rep["runs"][1]["first_total_mib"], rep["runs"][0]["last_total_mib"])

    def test_too_few_points(self):
        rows = mem_report.load_rows(make_csv([csv_line(0, 100, 2000), csv_line(10, 700, 2010)]))
        run = mem_report.build_report(rows)["runs"][0]
        self.assertIsNone(run["growth_mib_per_hour"])
        self.assertIsNone(run["hours_to_floor"])
        self.assertIn("too few", run["note"])

    def test_no_growth_has_no_projection(self):
        lines = [csv_line(m, m * 60, 2000.0) for m in range(0, 61, 10)]
        run = mem_report.build_report(mem_report.load_rows(make_csv(lines)))["runs"][0]
        self.assertEqual(run["growth_mib_per_hour"], 0.0)
        self.assertIsNone(run["hours_to_floor"])

    def test_no_process_rows_are_skipped(self):
        lines = [csv_line(0, 0, 0, status="no_process"), "garbage,line"]
        rows = mem_report.load_rows(make_csv(lines))
        self.assertEqual(rows, [])
        self.assertIn("No samples", mem_report.format_report(mem_report.build_report(rows)))

    def test_fit_slope_pure(self):
        self.assertAlmostEqual(mem_report.fit_slope([0, 1, 2, 3], [1, 3, 5, 7]), 2.0)
        self.assertIsNone(mem_report.fit_slope([1], [1]))
        self.assertIsNone(mem_report.fit_slope([1, 1], [1, 2]))

    def test_cli_json(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.csv"
            p.write_text("\n".join(make_csv([csv_line(m, m * 60, 3000 + m) for m in range(0, 61, 10)])) + "\n")
            res = subprocess.run(["python3", str(OPS / "mem_report.py"), str(p), "--json"], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(len(json.loads(res.stdout)["runs"]), 1)
            res = subprocess.run(["python3", str(OPS / "mem_report.py"), str(Path(td) / "missing.csv")], capture_output=True, text=True)
            self.assertEqual(res.returncode, 2)


@unittest.skipUnless(shutil.which("bash"), "bash not available")
class ShellToolTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.proc = Path(self.td.name) / "proc"
        self.sys = Path(self.td.name) / "sys"
        self.proc.mkdir()

    def write_meminfo(self, swap_free_kb=3_000_000, avail_kb=2_000_000):
        (self.proc / "meminfo").write_text(
            f"MemTotal:        8000000 kB\nMemAvailable:    {avail_kb} kB\nSwapTotal:       7600000 kB\nSwapFree:        {swap_free_kb} kB\n")
        (self.proc / "uptime").write_text("100000.00 200000.00\n")

    def add_proc(self, pid=4242, comm="worldserver", rss_kb=1_900_000, swap_kb=2_600_000, start_ticks=100):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "comm").write_text(comm + "\n")
        (d / "status").write_text(f"Name:\t{comm}\nVmRSS:\t{rss_kb} kB\nVmSwap:\t{swap_kb} kB\n")
        fields = ["S"] + ["0"] * 18 + [str(start_ticks)] + ["0"] * 5
        (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields) + "\n")

    def env(self, **extra):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("HEARTHCORE_", "WORLDSERVER_"))}
        e.update(PROC_ROOT=str(self.proc), SYS_ROOT=str(self.sys), HEARTHCORE_TMP_DIR=self.td.name)
        e.update(extra)
        return e

    def run_sh(self, script, *args, **env):
        return subprocess.run(["bash", str(OPS / script), *args], capture_output=True, text=True, env=self.env(**env))

    def test_sample_found_process(self):
        self.write_meminfo()
        self.add_proc()
        zr = self.sys / "block" / "zram0"
        zr.mkdir(parents=True)
        (zr / "mm_stat").write_text("4194304 1048576 2097152 0 0 0 0 0\n")
        res = self.run_sh("mem_sample.sh", "--print-only", HEARTHCORE_BOTS_ONLINE_CMD="echo 77")
        self.assertEqual(res.returncode, 0, res.stderr)
        header, row = res.stdout.strip().splitlines()
        self.assertEqual(header, HEADER)
        rec = dict(zip(header.split(","), row.split(",")))
        self.assertEqual(rec["status"], "ok")
        self.assertEqual(rec["pid"], "4242")
        self.assertEqual(rec["rss_kb"], "1900000")
        self.assertEqual(rec["swap_kb"], "2600000")
        self.assertEqual(rec["total_kb"], "4500000")
        self.assertEqual(rec["swap_free_kb"], "3000000")
        self.assertEqual(rec["mem_available_kb"], "2000000")
        self.assertEqual(rec["zram_orig_kb"], "4096")
        self.assertEqual(rec["zram_used_kb"], "2048")
        self.assertEqual(rec["bots_online"], "77")
        self.assertRegex(rec["ts_utc"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertTrue(rec["uptime_s"].isdigit())
        self.assertTrue(rec["tmp_used_kb"].isdigit())

    def test_sample_print_only_writes_nothing_and_append_writes_header_once(self):
        self.write_meminfo()
        self.add_proc()
        csv_path = Path(self.td.name) / "out" / "m.csv"
        self.run_sh("mem_sample.sh", "--print-only", HEARTHCORE_MEM_CSV=str(csv_path))
        self.assertFalse(csv_path.exists())
        for _ in range(2):
            self.assertEqual(self.run_sh("mem_sample.sh", HEARTHCORE_MEM_CSV=str(csv_path)).returncode, 0)
        lines = csv_path.read_text().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], HEADER)

    def test_sample_no_process_exits_zero_with_row(self):
        self.write_meminfo()
        self.add_proc(pid=77, comm="mysqld")
        res = self.run_sh("mem_sample.sh", "--print-only")
        self.assertEqual(res.returncode, 0)
        row = res.stdout.strip().splitlines()[1]
        self.assertIn(",no_process,", row)
        res = self.run_sh("mem_sample.sh", "--print-only", WORLDSERVER_NAME="mysqld")
        self.assertIn(",ok,77,", res.stdout)

    def test_alert_quiet_when_ok(self):
        self.write_meminfo(swap_free_kb=3_000_000)
        self.add_proc(rss_kb=1_900_000, swap_kb=2_600_000)
        res = self.run_sh("mem_alert.sh")
        self.assertEqual((res.returncode, res.stdout), (0, ""))

    def test_alert_low_swap(self):
        self.write_meminfo(swap_free_kb=500_000)
        self.add_proc()
        res = self.run_sh("mem_alert.sh", HEARTHCORE_MEM_ALERT_STATE=str(Path(self.td.name) / "a1"))
        self.assertEqual(res.returncode, 1)
        self.assertEqual(len(res.stdout.strip().splitlines()), 1)
        self.assertTrue(res.stdout.startswith("ALERT"))
        self.assertIn("SwapFree", res.stdout)

    def test_alert_big_worldserver_and_threshold_env(self):
        self.write_meminfo(swap_free_kb=3_000_000)
        self.add_proc(rss_kb=2_000_000, swap_kb=3_500_000)
        res = self.run_sh("mem_alert.sh", HEARTHCORE_MEM_ALERT_STATE=str(Path(self.td.name) / "a2"))
        self.assertEqual(res.returncode, 1)
        self.assertTrue(res.stdout.startswith("ALERT"))
        self.assertIn("worldserver", res.stdout)
        res = self.run_sh("mem_alert.sh", HEARTHCORE_WORLD_TOTAL_MAX_MB="9000")
        self.assertEqual(res.returncode, 0)

    def test_alert_state_first_repeat_suppressed_repeat_after_window_and_recovery(self):
        self.write_meminfo(swap_free_kb=500_000)
        state = Path(self.td.name) / "st" / "alert.state"
        kw = dict(HEARTHCORE_MEM_ALERT_STATE=str(state))
        res = self.run_sh("mem_alert.sh", **kw)
        self.assertEqual(res.returncode, 1)
        self.assertTrue(res.stdout.startswith("ALERT"))
        res = self.run_sh("mem_alert.sh", **kw)
        self.assertEqual(res.returncode, 0)
        self.assertTrue(res.stdout.startswith("suppressed: ALERT"))
        key, ts = state.read_text().split()
        state.write_text(f"{key} {int(ts) - 61 * 60}\n")
        res = self.run_sh("mem_alert.sh", **kw)
        self.assertEqual(res.returncode, 1)
        self.assertTrue(res.stdout.startswith("ALERT"))
        # a different condition alerts at once
        state.write_text(f"total {int(ts)}\n")
        self.assertEqual(self.run_sh("mem_alert.sh", **kw).returncode, 1)
        # recovery
        self.write_meminfo(swap_free_kb=3_000_000)
        res = self.run_sh("mem_alert.sh", **kw)
        self.assertEqual(res.returncode, 0)
        self.assertTrue(res.stdout.startswith("RECOVERED"))
        self.assertFalse(state.exists())
        res = self.run_sh("mem_alert.sh", **kw)
        self.assertEqual((res.returncode, res.stdout), (0, ""))

    def test_two_worldserver_processes_prefer_highest_rss(self):
        self.write_meminfo()
        self.add_proc(pid=100, rss_kb=500_000, swap_kb=100_000)
        self.add_proc(pid=20, rss_kb=1_500_000, swap_kb=2_000_000)
        res = self.run_sh("mem_sample.sh", "--print-only")
        self.assertIn(",ok,20,", res.stdout)
        self.assertIn("multiple=2", res.stderr)
        res = self.run_sh("mem_alert.sh", HEARTHCORE_WORLD_TOTAL_MAX_MB="3000",
                          HEARTHCORE_MEM_ALERT_STATE=str(Path(self.td.name) / "s"))
        self.assertEqual(res.returncode, 1)
        self.assertIn("3417 MiB", res.stdout)

    def test_alert_unreadable_status_says_size_unknown(self):
        self.write_meminfo()
        self.add_proc(pid=55)
        (self.proc / "55" / "status").write_text("Name:\tworldserver\n")
        res = self.run_sh("mem_alert.sh", HEARTHCORE_MEM_ALERT_STATE=str(Path(self.td.name) / "s"))
        self.assertEqual(res.returncode, 1)
        self.assertIn("worldserver size unknown", res.stdout)

    def test_alert_no_process_with_good_swap_is_quiet(self):
        self.write_meminfo()
        res = self.run_sh("mem_alert.sh")
        self.assertEqual((res.returncode, res.stdout), (0, ""))

    def test_restart_refuses_when_vars_unset(self):
        res = self.run_sh("worldserver-daily-restart.sh")
        self.assertEqual(res.returncode, 0)
        self.assertIn("REFUSED", res.stdout)
        self.assertIn("HEARTHCORE_HUMANS_ONLINE_CMD", res.stdout)
        res = self.run_sh("worldserver-daily-restart.sh", HEARTHCORE_HUMANS_ONLINE_CMD="echo 0",
                          HEARTHCORE_WORLD_RESTART_CMD="true")
        self.assertIn("REFUSED", res.stdout)
        self.assertIn("HEARTHCORE_LAB_RUN_ACTIVE_CMD", res.stdout)

    def test_restart_refuses_when_humans_online_or_lab_active(self):
        marker = Path(self.td.name) / "restarted"
        restart = f"touch {marker}"
        res = self.run_sh("worldserver-daily-restart.sh", HEARTHCORE_HUMANS_ONLINE_CMD="echo 2",
                          HEARTHCORE_LAB_RUN_ACTIVE_CMD="echo 0", HEARTHCORE_WORLD_RESTART_CMD=restart)
        self.assertIn("REFUSED", res.stdout)
        self.assertIn("human", res.stdout)
        res = self.run_sh("worldserver-daily-restart.sh", HEARTHCORE_HUMANS_ONLINE_CMD="echo 0",
                          HEARTHCORE_LAB_RUN_ACTIVE_CMD="echo 1", HEARTHCORE_WORLD_RESTART_CMD=restart)
        self.assertIn("REFUSED", res.stdout)
        res = self.run_sh("worldserver-daily-restart.sh", HEARTHCORE_HUMANS_ONLINE_CMD="echo oops",
                          HEARTHCORE_LAB_RUN_ACTIVE_CMD="echo 0", HEARTHCORE_WORLD_RESTART_CMD=restart)
        self.assertIn("REFUSED", res.stdout)
        self.assertFalse(marker.exists())

    def test_restart_runs_command_when_all_clear(self):
        marker = Path(self.td.name) / "restarted"
        res = self.run_sh("worldserver-daily-restart.sh", HEARTHCORE_HUMANS_ONLINE_CMD="echo 0",
                          HEARTHCORE_LAB_RUN_ACTIVE_CMD="echo 0", HEARTHCORE_WORLD_RESTART_CMD=f"touch {marker}")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(marker.exists())

    def test_bash_syntax_of_every_script(self):
        for name in ("mem_sample.sh", "mem_alert.sh", "worldserver-daily-restart.sh", "mem_common.sh"):
            res = subprocess.run(["bash", "-n", str(OPS / name)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
