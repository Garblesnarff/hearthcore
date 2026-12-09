"""Atlas tooling tests. ALL INPUTS ARE SYNTHETIC and labelled as such; they test the parsers and the
comparison logic, never the server. Log formats are pinned to the format strings in master's native source
(test_native_format_strings_still_match)."""
import io
import json
import random
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from hearthcore.atlas import abort as A
from hearthcore.atlas import compare as C
from hearthcore.atlas import quality as Q
from hearthcore.atlas import slowlog as S
from hearthcore.atlas import steps as ST
from hearthcore.atlas.__main__ import main as atlas_main
from hearthcore.atlas.hostsample import parse_host_csv
from hearthcore.atlas.pmon import parse_pmon
from hearthcore.atlas.stats import bootstrap_diff_ci, percentile
from hearthcore.atlas.ticklog import parse_ticklog

ROOT = Path(__file__).resolve().parent.parent
BOT = ROOT / "mod-playerbots-companions" / "src" / "Bot"

# ---- SYNTHETIC fixtures -------------------------------------------------------------------------------------
TICK_LINES = """\
2026-12-02 21:00:01 [WARN] [SlowTickBot] Brannoc total=240ms lease=1ms combat=0ms duty=215ms quest=24ms psi_cpu=0.00 psi_memory=0.00 psi_io=0.00
2026-12-02 21:00:09 [WARN] [SlowTickBot] Wren total=4400ms lease=0ms combat=0ms duty=4363ms quest=37ms
2026-12-02 21:00:11 [WARN] [SlowDuty] Wren craft=3ms fish=4363ms gather=0ms
2026-12-02 21:00:15 [WARN] [SlowDuty] Moonwhisper craft=1ms fish=2ms gather=956ms
2026-12-02 21:00:17 [WARN] [SlowTickBot] Moonwhisper total=980ms lease=2ms combat=0ms duty=960ms quest=18ms psi_cpu=1.50 psi_memory=0.20 psi_io=0.00
2026-12-02 21:00:20 [WARN] [SlowDutyEval] Brannoc total=260ms pre=230ms mid=5ms post=25ms
2026-12-02 21:00:21 [WARN] [SlowDutyEval] Wren total=4500ms pre=100ms mid=4370ms post=30ms
[SlowTickBot] malformed line without numbers
"""


def host_csv(cores=1.5, bots=50, wall=1200, step=5, swap_out=0, mem_avail_mb=2000, psi_mem=0.5, rss_mb=3000):
    lines = ["# clk_tck=100 pid=1 sampler=SYNTHETIC",
             "epoch_s,cpu_ticks,rss_kb,threads,mem_avail_kb,swap_free_kb,pswpin,pswpout,psi_cpu_some_avg10,"
             "psi_mem_some_avg10,load1"]
    for i in range(wall // step + 1):
        t = i * step
        lines.append(f"{1000 + t},{int(cores * 100 * t)},{rss_mb * 1024},40,{mem_avail_mb * 1024},1000,0,"
                     f"{swap_out if i == wall // step else 0},5.0,{psi_mem},1.0")
    return lines


def tick_lines(p50=20, p95=60, p99=120, mx=300, n=6, last=25):
    out = []
    for _ in range(n):
        out += [f"Update time diff: {last}ms with 50 players online", "Last 100 diffs summary:", "|- Mean: 22ms",
                f"|- Median: {p50}ms", f"|- Percentiles (95, 99, max): {p95}ms, {p99}ms, {mx}ms"]
    return out


def make_run(arm, repeat, bots, cores, quests, deaths=1.0, stuck=2.0, p99=120, seed=0, wall=1200):
    rng = random.Random(seed * 1000 + repeat)
    jitter = lambda x: x * (1 + rng.uniform(-0.02, 0.02))  # noqa: E731
    host = parse_host_csv(host_csv(cores=jitter(cores), bots=bots, wall=wall))
    ticks = parse_ticklog(tick_lines(p99=int(jitter(p99))))
    bh = bots * wall / 3600.0
    qual = {"quests_per_bot_hour": jitter(quests), "level_ups_per_bot_hour": jitter(0.5),
            "crafts_per_bot_hour": jitter(1.0), "work_order_events_per_bot_hour": jitter(0.3),
            "skill_ups_per_bot_hour": jitter(2.0), "deaths_per_bot_hour": jitter(deaths),
            "stuck_per_bot_hour": jitter(stuck), "boss_kills_per_bot_hour": jitter(0.2)}
    return ST.analyse_run(arm, bots, repeat, host, ticks, None, qual)


def runs_for(base_kw, cand_kw, n=5, bots=50):
    return ([make_run("baseline", i, bots, seed=1, **base_kw) for i in range(n)] +
            [make_run("candidate", i, bots, seed=2, **cand_kw) for i in range(n)])


class SlowLogTests(unittest.TestCase):
    def test_parse_and_summarise(self):
        log = S.parse_slowlog(TICK_LINES.splitlines())
        self.assertEqual(len(log.ticks), 3)
        self.assertEqual(len(log.duties), 2)
        self.assertEqual(len(log.evals), 2)
        self.assertEqual(log.rejected, 1)
        self.assertEqual(log.ticks[0].psi, {"cpu": 0.0, "memory": 0.0, "io": 0.0})
        self.assertEqual(log.ticks[1].psi, {})           # PressureNote can be empty
        self.assertEqual(log.ticks[0].ts, "2026-12-02 21:00:01")
        s = S.summarize(log)
        self.assertEqual(s["censored_at_ms"], 200)
        self.assertEqual(s["slow_tick_total_ms"], 240 + 4400 + 980)
        self.assertAlmostEqual(s["tick_branch_share"]["duty"], (215 + 4363 + 960) / 5620)
        self.assertEqual(s["duty_branch_max_ms"], {"craft": 3, "fish": 4363, "gather": 956})
        self.assertEqual(s["top_bots_by_slow_ms"][0][0], "Wren")
        self.assertEqual(s["psi_cpu_max"], 1.5)
        self.assertEqual(s["eval_phase_ms"], {"pre": 330, "mid": 4375, "post": 55})

    def test_native_format_strings_still_match(self):
        """If a native format string changes, the parser must be updated: fail loudly here."""
        mgr = (BOT / "CompanionBotMgr.cpp").read_text()
        duty = (BOT / "CompanionDuty.cpp").read_text()
        self.assertIn('"[SlowTickBot] {} total={}ms lease={}ms combat={}ms duty={}ms quest={}ms{}"', mgr)
        self.assertIn('"[SlowDuty] {} craft={}ms fish={}ms gather={}ms"', duty)
        self.assertIn("tot >= 200", mgr)
        self.assertIn("getMSTimeDiff(d0, d3) >= 200", duty)
        self.assertIn("psi_", mgr)
        self.assertIn('"[SlowDutyBreakdown] {}"', duty)

    def test_parses_slow_duty_breakdown_and_rejects_unknown_slow_tag(self):
        lines = [
            "2026-12-08 06:33:09 [SlowDutyBreakdown] Aldric total=1326ms eval=1326ms exec=0ms bag_scan=2ms train=1322ms craft=0ms active=craft",
            "2026-12-08 06:33:10 [SlowSomethingNew] Aldric total=500ms",
        ]
        log = S.parse_slowlog(lines)
        self.assertEqual(len(log.breakdowns), 1)
        self.assertEqual(log.rejected, 1)
        b = log.breakdowns[0]
        self.assertEqual((b.name, b.total, b.eval_ms, b.exec_ms, b.active), ("Aldric", 1326, 1326, 0, "craft"))
        self.assertEqual(b.steps["train"], 1322)
        s = S.summarize(log)
        self.assertEqual(s["slow_duty_breakdown_lines"], 1)
        self.assertEqual(s["breakdown_step_ms"]["train"], 1322)

    def test_empty_input(self):
        s = S.summarize(S.parse_slowlog([]))
        self.assertEqual(s["slow_tick_lines"], 0)
        self.assertIsNone(s["tick_branch_share"]["duty"])


class ParserTests(unittest.TestCase):
    def test_ticklog_drops_incomplete_blocks(self):
        lines = tick_lines(n=2) + ["Update time diff: 30ms with 50 players online", "Last 100 diffs summary:"]
        self.assertEqual(len(parse_ticklog(lines)), 2)

    def test_pmon_rows_including_blocked_total(self):
        rows = parse_pmon([
            "  12.500%     30.000s |     0.0 ..    10.0 (     0.100 of     300000) - Trigger    : medium health",
            "  50.000%    120.000s |     0.0 ..    90.0 (     0.200 of     600000) - Trigger    : Total",
            "   1.000%      2.000s |     0.0 ..     1.0 (     0.100 of      20000) - Mult    : Total [blocked 5]"])
        self.assertEqual(rows["Trigger"][0].name, "medium health")
        self.assertIn("Total:Trigger", rows)
        self.assertIn("Total:Mult", rows)

    def test_host_summary_rejects_restart_and_short(self):
        lines = host_csv(wall=100)
        lines[-1] = lines[-1].replace(lines[-1].split(",")[1], "0", 1)
        with self.assertRaises(ValueError):
            parse_host_csv(lines)
        with self.assertRaises(ValueError):
            parse_host_csv(host_csv()[:3])

    def test_quality_counters(self):
        ev = Q.parse_events_tsv(["event_type\tcount", "quest_done\t120", "death\t6", "wipe\t1", "level_up\t10"])
        stuck = Q.count_stuck(["Companion Bob: idle-unstuck stage=soft-reset reason=x",
                               "Companion Al: combat stuck unstuck sec=40 noProgress=30s", "noise"])
        self.assertEqual(stuck, 2)
        m = Q.quality_metrics(ev, stuck, bots=50, wall_s=3600)
        self.assertAlmostEqual(m["quests_per_bot_hour"], 120 / 50)
        self.assertAlmostEqual(m["deaths_per_bot_hour"], 7 / 50)
        with self.assertRaises(ValueError):
            Q.parse_events_tsv(["a\tb\tc"])


class StatsTests(unittest.TestCase):
    def test_percentile_and_ci_deterministic(self):
        self.assertEqual(percentile([1, 2, 3, 4], .5), 2.5)
        a, b = [10, 11, 10, 12, 11], [8, 9, 8, 9, 8]
        r1, r2 = bootstrap_diff_ci(a, b), bootstrap_diff_ci(a, b)
        self.assertEqual(r1, r2)
        self.assertLess(r1[2], 0)         # CI entirely below zero: a real drop
        with self.assertRaises(ValueError):
            bootstrap_diff_ci([1], [2, 3])


class StepTests(unittest.TestCase):
    def test_validity_reasons(self):
        host = parse_host_csv(host_csv(wall=300, swap_out=5))
        r = ST.analyse_run("baseline", 50, 1, host, parse_ticklog(tick_lines(p99=900)), None, None)
        self.assertFalse(r.valid)
        text = " ".join(r.reasons)
        for needle in ("window", "swap-out", "quality counters missing", "p99"):
            self.assertIn(needle, text)

    def test_cost_per_bot_hour_and_marginal(self):
        a = make_run("baseline", 0, 50, cores=1.0, quests=3)
        b = make_run("baseline", 0, 100, cores=2.2, quests=3)
        self.assertTrue(a.valid and b.valid, (a.reasons, b.reasons))
        self.assertAlmostEqual(a.cpu_core_s_per_bot_hour, 1.0 * 3600 / 50, delta=3)
        m = ST.marginal([a, b])[0]
        self.assertAlmostEqual(m["marginal_cpu_cores_per_bot"], 1.2 / 50, delta=0.003)
        self.assertTrue(m["valid"])


class CompareTests(unittest.TestCase):
    def test_cost_improved_quality_non_inferior(self):
        res = C.compare_arm(runs_for(dict(cores=2.0, quests=3), dict(cores=1.5, quests=3)), 50)
        self.assertEqual(res["verdict"], "COST_IMPROVED_QUALITY_NON_INFERIOR", res["problems"])

    def test_cheaper_because_bots_did_less_is_blocked(self):
        res = C.compare_arm(runs_for(dict(cores=2.0, quests=3), dict(cores=1.2, quests=1.5)), 50)
        self.assertEqual(res["verdict"], "BLOCK_QUALITY_DEGRADED")

    def test_more_deaths_is_blocked(self):
        res = C.compare_arm(runs_for(dict(cores=2.0, quests=3, deaths=1.0), dict(cores=1.5, quests=3, deaths=2.5)), 50)
        self.assertEqual(res["verdict"], "BLOCK_QUALITY_DEGRADED")

    def test_no_difference(self):
        res = C.compare_arm(runs_for(dict(cores=2.0, quests=3), dict(cores=2.0, quests=3)), 50)
        self.assertEqual(res["verdict"], "NO_CONFIRMED_DIFFERENCE")

    def test_cost_worse(self):
        res = C.compare_arm(runs_for(dict(cores=1.5, quests=3), dict(cores=2.0, quests=3)), 50)
        self.assertEqual(res["verdict"], "COST_WORSE")

    def test_tail_tradeoff_not_certified(self):
        res = C.compare_arm(runs_for(dict(cores=2.0, quests=3, p99=100), dict(cores=1.5, quests=3, p99=300)), 50)
        self.assertEqual(res["verdict"], "TRADEOFF_TAIL_WORSE")

    def test_underpowered_and_invalid_never_certify(self):
        few = runs_for(dict(cores=2.0, quests=3), dict(cores=1.0, quests=3), n=2)
        self.assertEqual(C.compare_arm(few, 50)["verdict"], "INVALID_OR_UNDERPOWERED")
        runs = runs_for(dict(cores=2.0, quests=3), dict(cores=1.0, quests=3))
        runs[-1].valid = False
        runs[-1].reasons = ["synthetic invalid"]
        self.assertEqual(C.compare_arm(runs, 50)["verdict"], "INVALID_OR_UNDERPOWERED")

    def test_markdown_renders(self):
        out = C.markdown(C.compare_all(runs_for(dict(cores=2.0, quests=3), dict(cores=1.5, quests=3))))
        self.assertIn("COST_IMPROVED_QUALITY_NON_INFERIOR", out)
        self.assertIn("Not proof of gameplay quality", out)


class AbortTests(unittest.TestCase):
    def test_ok_and_each_threshold(self):
        self.assertEqual(A.check_abort(host_csv(), tick_lines()), [])
        self.assertTrue(A.check_abort(host_csv(swap_out=5000), tick_lines()))
        self.assertTrue(A.check_abort(host_csv(mem_avail_mb=100), tick_lines()))
        self.assertTrue(A.check_abort(host_csv(psi_mem=40), tick_lines()))
        self.assertTrue(A.check_abort(host_csv(), tick_lines(p99=900)))
        self.assertTrue(A.check_abort(host_csv(), tick_lines(last=5000)))

    def test_fail_closed_on_no_data(self):
        self.assertTrue(A.check_abort(["# empty"], []))

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            h, g = Path(d, "h.csv"), Path(d, "s.log")
            h.write_text("\n".join(host_csv()))
            g.write_text("\n".join(tick_lines()))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(atlas_main(["abort-check", "--host", str(h), "--log", str(g)]), 0)
            h.write_text("\n".join(host_csv(swap_out=9999)))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(atlas_main(["abort-check", "--host", str(h), "--log", str(g)]), 3)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(atlas_main(["abort-check", "--host", str(h), "--log", d + "/missing"]), 2)


class CliEndToEnd(unittest.TestCase):
    def test_compare_from_files(self):
        with tempfile.TemporaryDirectory() as d:
            spec = {"runs": []}
            for arm, cores, quests in (("baseline", 2.0, 120), ("candidate", 1.5, 120)):
                for rep in range(3):
                    stem = f"{arm}{rep}"
                    rng = random.Random(rep + (0 if arm == "baseline" else 50))
                    Path(d, f"{stem}.csv").write_text("\n".join(host_csv(cores=cores * (1 + rng.uniform(-.02, .02)))))
                    Path(d, f"{stem}.log").write_text("\n".join(tick_lines() + TICK_LINES.splitlines()))
                    q = int(quests * (1 + rng.uniform(-.02, .02)))
                    Path(d, f"{stem}.tsv").write_text(f"event_type\tcount\nquest_done\t{q}\nlevel_up\t10\ncraft_done\t20\nwork_order\t6\n"
                                                      f"skill_up\t40\ndeath\t20\nboss_kill\t3\n"
                                                      f"# atlas-events-end rows=7\n")
                    spec["runs"].append({"arm": arm, "bots": 50, "repeat": rep, "host_csv": f"{stem}.csv",
                                         "ticklog": f"{stem}.log", "slowlog": f"{stem}.log",
                                         "events_tsv": f"{stem}.tsv"})
            exp = Path(d, "exp.json")
            exp.write_text(json.dumps(spec))
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(atlas_main(["compare", "--experiment", str(exp), "--json"]), 0)
            res = json.loads(buf.getvalue())
            self.assertEqual(res[0]["verdict"], "COST_IMPROVED_QUALITY_NON_INFERIOR", res[0]["problems"])
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(atlas_main(["runs", "--experiment", str(exp)]), 0)
            self.assertIn("not a capacity promise", buf.getvalue().lower())


if __name__ == "__main__":
    unittest.main()


class EventsSqlTests(unittest.TestCase):
    def test_fixed_select_and_validation(self):
        from hearthcore.atlas.events_sql import events_sql, events_tsv
        sql = events_sql(1000, 2000)
        self.assertTrue(sql.startswith("SELECT"))
        self.assertNotIn(";", sql)
        for bad in ((0, 5), (10, 10), (20, 10)):
            with self.assertRaises(ValueError):
                events_sql(*bad)
        with self.assertRaises(ValueError):
            events_sql("1000; DROP TABLE x", 2000)
        out = events_tsv(1000, 2000, run_sql=lambda sql, **kw: [["quest_done", "7"], ["death", 1]])
        self.assertEqual(Q.parse_events_tsv(out.splitlines()), {"quest_done": 7, "death": 1})
