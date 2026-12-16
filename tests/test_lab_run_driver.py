"""Tests for ops/lab_run_driver.sh (#308 N8 unattended lab run driver)."""
from __future__ import annotations

import os
import re
import signal
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRIVER = ROOT / "ops" / "lab_run_driver.sh"

# Exact allowed SQL write statements in ops/lab_run_driver.sh (per #321 review).
ALLOWED_SQL_WRITE_PATTERNS = [
    r"UPDATE acore_characters\.companion_schedule SET days_mask=\$1 WHERE shift_group='dungeon-lab'",
    r"INSERT INTO acore_characters\.companion_opportunities \(",
    r"UPDATE acore_characters\.companion_opportunities SET correlation_key=",
    r"INSERT INTO acore_characters\.companion_opportunity_interests \(",
    r"UPDATE acore_characters\.companion_opportunities SET state='cancelled', outcome_reason=",
]


def _make_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _setup_stub_env(tmp: Path, *, mode: str = "happy", check_rc: int = 0) -> tuple[dict[str, str], Path, Path]:
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    state_dir = tmp / "state"
    state_dir.mkdir()
    plog = tmp / "Playerbots.log"
    plog.write_text("old boot line\n", encoding="utf-8")
    console_sh = tmp / "console.sh"

    _make_executable(
        console_sh,
        f"""#!/usr/bin/env bash
echo "$1" >> "{state_dir}/console.log"
if [[ "$1" == ".companion telemetry begin "* ]]; then
  rest="${{1#.companion telemetry begin }}"
  scn="${{rest%% *}}"
  att="${{rest##* }}"
  echo "telemetry begin scenario=$scn attempt=$att" >> "{plog}"
fi
if [[ "$1" == ".companion schedule reload" ]]; then
  echo "owner 'Labnoowner' state=unresolved_assignment" >> "{plog}"
fi
exit 0
""",
    )

    # Stub docker: handles inspect + exec mysql queries cleanly.
    _make_executable(
        bin_dir / "docker",
        f"""#!/usr/bin/env bash
echo "$*" >> "{state_dir}/docker.log"
if [ "$1" = "inspect" ]; then
  echo "running"
  exit 0
fi
sql="$*"
# Track days_mask updates to toggle labonline
if [[ "$sql" == *"SET days_mask=127"* ]]; then
  echo "5" > "{state_dir}/labonline"
  exit 0
fi
if [[ "$sql" == *"SET days_mask=0"* ]]; then
  echo "0" > "{state_dir}/labonline"
  exit 0
fi
if [[ "$sql" == *"WHERE guid BETWEEN 1670 AND 1674 AND online=1"* ]]; then
  cat "{state_dir}/labonline" 2>/dev/null || echo "0"
  exit 0
fi
if [[ "$sql" == *"NOT LIKE 'RNDBOT%'"* ]]; then
  if ([ "{mode}" = "human_midrun" ] || [ "{mode}" = "human_active" ]) && [ -f "{state_dir}/polled" ]; then
    echo "1"
  else
    echo "0"
  fi
  exit 0
fi
if [[ "$sql" == *"WHERE creator_guid=1670 AND state IN ('assembling','active')"* ]]; then
  if [ "{mode}" = "existing_opp" ]; then
    echo "1"
  elif [ "{mode}" = "db_empty" ]; then
    echo ""
  else
    echo "0"
  fi
  exit 0
fi
if [[ "$sql" == *"AND event_type='run_end'"* ]]; then
  echo "1"
  exit 0
fi
if [[ "$sql" == *"FROM acore_characters.companion_telemetry_events WHERE scenario_id="* ]] && [[ "$sql" == *"COUNT(*)"* ]]; then
  echo "0"
  exit 0
fi
if [[ "$sql" == *"EXISTS (SELECT 1 FROM acore_characters.character_talent"* ]]; then
  echo "5"
  exit 0
fi
if [[ "$sql" == *"WHERE guid BETWEEN 1670 AND 1674 AND level=18"* ]]; then
  echo "5"
  exit 0
fi
if [[ "$sql" == *"GROUP_CONCAT(xp)"* ]]; then
  echo "0,0,0,0,0"
  exit 0
fi
if [[ "$sql" == *"INSERT INTO acore_characters.companion_opportunities"* ]]; then
  echo "99"
  exit 0
fi
if [[ "$sql" == *"SELECT state, group_guid"* ]]; then
  if [ "{mode}" = "human_active" ]; then
    if [ ! -f "{state_dir}/polled" ]; then
      touch "{state_dir}/polled"
      echo "active 1 q1 2"
    else
      echo "completed 1 q1 2"
    fi
    exit 0
  fi
  touch "{state_dir}/polled"
  if [ "{mode}" = "timeout" ] || [ "{mode}" = "signal" ]; then
    echo "active 1 q1 2"
    [ "{mode}" = "signal" ] && sleep 2
  elif [ "{mode}" = "human_midrun" ]; then
    echo "assembling 0 - 0"
  else
    echo "completed 1 q1 2"
  fi
  exit 0
fi
if [[ "$sql" == *"SELECT outcome_reason"* ]]; then
  echo "boss_killed:e639:b7:l4"
  exit 0
fi
if [[ "$sql" == *"FROM acore_characters.companion_telemetry_events"* ]] && [[ "$sql" == *"ORDER BY seq"* ]]; then
  printf "id\\tscenario_id\\tattempt_id\\tseq\\tts_ms\\tevent_type\\tguid\\tgroup_id\\tinstance_id\\tmap_id\\tval_a\\tval_b\\tdetail\\tx\\ty\\tz\\n"
  exit 0
fi
if [[ "$sql" == *"FROM acore_characters.companion_telemetry_counters"* ]]; then
  printf "scenario_id\\tattempt_id\\tguid\\tcounter_key\\tvalue\\n"
  exit 0
fi
exit 0
""",
    )

    # Stub python3 that delegates dump-sidecar/summarize-run/check-run with controlled exit code.
    _make_executable(
        bin_dir / "python3",
        f"""#!/usr/bin/env bash
echo "$*" >> "{state_dir}/python.log"
if [[ "$*" == *"dump-sidecar"* ]]; then
  echo '{{"schema":"crucible-dump/1"}}' > "$4/dump.json"
  exit 0
fi
if [[ "$*" == *"check-run"* ]]; then
  echo "## check-run: STUB (exit {check_rc})"
  echo "stderr diagnostic should not be posted" >&2
  exit {check_rc}
fi
if [[ "$*" == *"summarize-run"* ]]; then
  echo "| scenario | run | final state |"
  exit 0
fi
exec /usr/bin/python3 "$@"
""",
    )

    _make_executable(
        bin_dir / "gh",
        f"""#!/usr/bin/env bash
echo "$*" >> "{state_dir}/gh.args"
cat >> "{state_dir}/gh.body"
exit 0
""",
    )

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    env["PLAYERBOTS_LOG"] = str(plog)
    env["WORLDSERVER_CONSOLE_SH"] = str(console_sh)
    env["LAB_DRIVER_LOCK_FILE"] = str(tmp / "driver.lock")
    env["LAB_DRIVER_TEST_MODE"] = "1"
    env["LAB_DRIVER_FAST"] = "1"
    env["LAB_DRIVER_POLL_MAX"] = "3"
    return env, state_dir, tmp / "out"


class TestLabRunDriver(unittest.TestCase):
    def test_bash_syntax(self) -> None:
        r = subprocess.run(["bash", "-n", str(DRIVER)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_sql_write_scope_guard(self) -> None:
        """Fail if any new UPDATE/INSERT/DELETE appears outside the documented allowlist."""
        text = DRIVER.read_text(encoding="utf-8")
        writes = []
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if re.search(r"\b(UPDATE|INSERT\s+INTO|DELETE\s+FROM)\b", stripped):
                writes.append((lineno, stripped))
        self.assertGreaterEqual(len(writes), 5)
        for lineno, stmt in writes:
            matched = any(re.search(pat, stmt) for pat in ALLOWED_SQL_WRITE_PATTERNS)
            self.assertTrue(matched, f"Unexpected SQL write at line {lineno}: {stmt}")

    def test_rejects_newline_uppercase_bad_cutoff_and_bad_issue(self) -> None:
        bad_cases = [
            ["--dry-run"],
            ["--scenario", "dm-night-A", "--dry-run"],
            ["--scenario", "abc\nx;DROP", "--dry-run"],
            ["--scenario", "dm-test", "--runs", "0", "--dry-run"],
            ["--scenario", "dm-test", "--cutoff", "2900", "--dry-run"],
            ["--scenario", "dm-test", "--cutoff", "2360", "--dry-run"],
            ["--scenario", "dm-test", "--post-issue", "12\n34", "--dry-run"],
            ["--scenario", "dm-test", "--repo", "bad repo", "--dry-run"],
        ]
        for args in bad_cases:
            r = subprocess.run(["bash", str(DRIVER), *args], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, f"Expected exit 2 for {args}, got {r.returncode}: {r.stdout}")

    def test_cutoff_across_midnight_computes_future_epoch(self) -> None:
        # 2330 must always be accepted and resolve to a future epoch (> now).
        now = int(time.time())
        r = subprocess.run(
            ["bash", str(DRIVER), "--scenario", "dm-night-b", "--cutoff", "2330", "--dry-run"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        m = re.search(r"cutoff_epoch=(\d+)", r.stdout)
        self.assertIsNotNone(m, r.stdout)
        self.assertGreater(int(m.group(1)), now)

    def test_happy_path_and_check_run_exit_codes(self) -> None:
        for check_rc, expected_verdict in ((0, "PASS"), (1, "FAIL"), (2, "UNKNOWN")):
            with tempfile.TemporaryDirectory() as td:
                env, state_dir, out_dir = _setup_stub_env(Path(td), mode="happy", check_rc=check_rc)
                r = subprocess.run(
                    [
                        "bash",
                        str(DRIVER),
                        "--scenario",
                        "dm-stub-ok",
                        "--runs",
                        "1",
                        "--out-dir",
                        str(out_dir),
                        "--post-issue",
                        "308",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                log_txt = (out_dir / "driver.log").read_text(encoding="utf-8")
                self.assertIn(f"verdict={expected_verdict}", log_txt)
                gh_body = (state_dir / "gh.body").read_text(encoding="utf-8")
                self.assertIn(f"verdict=`{expected_verdict}`", gh_body)
                self.assertNotIn("stderr diagnostic should not be posted", gh_body)

    def test_human_midrun_cancels_and_stops(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, state_dir, out_dir = _setup_stub_env(Path(td), mode="human_midrun", check_rc=2)
            r = subprocess.run(
                ["bash", str(DRIVER), "--scenario", "dm-human", "--runs", "2", "--out-dir", str(out_dir)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            log_txt = (out_dir / "driver.log").read_text(encoding="utf-8")
            self.assertIn("human logged in mid-run", log_txt)
            self.assertIn("stopping driver because human logged in mid-run", log_txt)
            docker_log = (state_dir / "docker.log").read_text(encoding="utf-8")
            self.assertIn("operator_human_online", docker_log)
            py_log = (state_dir / "python.log").read_text(encoding="utf-8")
            self.assertIn("--allow-humans-online", py_log)

    def test_human_while_active_lets_run_finish_and_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, state_dir, out_dir = _setup_stub_env(Path(td), mode="human_active", check_rc=2)
            r = subprocess.run(
                ["bash", str(DRIVER), "--scenario", "dm-hact", "--runs", "2", "--out-dir", str(out_dir)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            log_txt = (out_dir / "driver.log").read_text(encoding="utf-8")
            self.assertIn("human logged in mid-run (state=active)", log_txt)
            self.assertIn("RUN_COMPLETE 1 state=completed", log_txt)
            self.assertNotIn("run 2:", log_txt)
            self.assertFalse((out_dir / "done").exists())
            docker_log = (state_dir / "docker.log").read_text(encoding="utf-8")
            self.assertNotIn("operator_human_online", docker_log)
            py_log = (state_dir / "python.log").read_text(encoding="utf-8")
            self.assertIn("--allow-humans-online", py_log)

    def test_refusal_on_existing_opp_does_not_harm_other_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, state_dir, out_dir = _setup_stub_env(Path(td), mode="existing_opp")
            r = subprocess.run(
                ["bash", str(DRIVER), "--scenario", "dm-refuse", "--runs", "1", "--out-dir", str(out_dir)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r.returncode, 0)
            docker_log = (state_dir / "docker.log").read_text(encoding="utf-8")
            self.assertNotIn("SET days_mask=0", docker_log)
            self.assertFalse((state_dir / "console.log").exists())

    def test_empty_db_query_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, state_dir, out_dir = _setup_stub_env(Path(td), mode="db_empty")
            r = subprocess.run(
                ["bash", str(DRIVER), "--scenario", "dm-dbdown", "--runs", "1", "--out-dir", str(out_dir)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r.returncode, 0)
            log_txt = (out_dir / "driver.log").read_text(encoding="utf-8")
            self.assertIn("non-integer", log_txt)
            docker_log = (state_dir / "docker.log").read_text(encoding="utf-8")
            self.assertNotIn("SET days_mask=0", docker_log)

    def test_live_positions_xp_cap_lock_check(self) -> None:
        import json

        valid_units = [
            {"g": g, "xp_fail_closed": True, "xp_eligible": False, "owner_name": "Labnoowner"}
            for g in range(1670, 1675)
        ]

        # 1. Fresh, valid live_positions.json passes even when Playerbots.log has no new Labnoowner line
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env, _, out_dir = _setup_stub_env(tmp, mode="happy", check_rc=0)
            live = tmp / "live_positions.json"
            live.write_text(json.dumps({"t": int(time.time()), "units": valid_units}), encoding="utf-8")
            env["LAB_DRIVER_LIVE_POS_JSON"] = str(live)
            r = subprocess.run(
                ["bash", str(DRIVER), "--scenario", "dm-live-ok", "--runs", "1", "--out-dir", str(out_dir)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        # 2. Unlocked lab bot in fresh live_positions.json fails closed
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env, _, out_dir = _setup_stub_env(tmp, mode="happy", check_rc=0)
            live = tmp / "live_positions.json"
            units = valid_units[:-1] + [
                {"g": 1674, "xp_fail_closed": False, "xp_eligible": True, "owner_name": "Wonky"}
            ]
            live.write_text(json.dumps({"t": int(time.time()), "units": units}), encoding="utf-8")
            env["LAB_DRIVER_LIVE_POS_JSON"] = str(live)
            r = subprocess.run(
                ["bash", str(DRIVER), "--scenario", "dm-live-bad", "--runs", "1", "--out-dir", str(out_dir)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("XP-cap fail-closed lock check failed", (out_dir / "driver.log").read_text(encoding="utf-8"))

        # 3. Stale mtime (>30s old) fails closed even with valid units and fresh JSON timestamp
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env, _, out_dir = _setup_stub_env(tmp, mode="happy", check_rc=0)
            live = tmp / "live_positions.json"
            now = time.time()
            live.write_text(json.dumps({"t": int(now), "units": valid_units}), encoding="utf-8")
            os.utime(live, (now - 120, now - 120))
            env["LAB_DRIVER_LIVE_POS_JSON"] = str(live)
            r = subprocess.run(
                ["bash", str(DRIVER), "--scenario", "dm-live-stale-mtime", "--runs", "1", "--out-dir", str(out_dir)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("XP-cap fail-closed lock check failed", (out_dir / "driver.log").read_text(encoding="utf-8"))

        # 4. Stale JSON "t" timestamp (>30s old) fails closed even with fresh mtime and valid units
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env, _, out_dir = _setup_stub_env(tmp, mode="happy", check_rc=0)
            live = tmp / "live_positions.json"
            live.write_text(json.dumps({"t": int(time.time()) - 120, "units": valid_units}), encoding="utf-8")
            env["LAB_DRIVER_LIVE_POS_JSON"] = str(live)
            r = subprocess.run(
                ["bash", str(DRIVER), "--scenario", "dm-live-stale-ts", "--runs", "1", "--out-dir", str(out_dir)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("XP-cap fail-closed lock check failed", (out_dir / "driver.log").read_text(encoding="utf-8"))

    def test_timeout_cancels_opportunity_and_stops(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, state_dir, out_dir = _setup_stub_env(Path(td), mode="timeout")
            r = subprocess.run(
                ["bash", str(DRIVER), "--scenario", "dm-timeout", "--runs", "2", "--out-dir", str(out_dir)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r.returncode, 0)
            log_txt = (out_dir / "driver.log").read_text(encoding="utf-8")
            self.assertIn("TIMEOUT", log_txt)
            docker_log = (state_dir / "docker.log").read_text(encoding="utf-8")
            self.assertIn("operator_run_timeout", docker_log)
            self.assertIn("SET days_mask=0", docker_log)

    def test_signal_cleanup_resets_schedule_cancels_opp_and_ends_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, state_dir, out_dir = _setup_stub_env(Path(td), mode="signal")
            proc = subprocess.Popen(
                ["bash", str(DRIVER), "--scenario", "dm-sig", "--runs", "1", "--out-dir", str(out_dir)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            # Wait until poll loop starts (polled marker created)
            for _ in range(50):
                if (state_dir / "polled").exists():
                    break
                time.sleep(0.05)
            proc.send_signal(signal.SIGTERM)
            proc.communicate(timeout=10)
            docker_log = (state_dir / "docker.log").read_text(encoding="utf-8")
            console_log = (state_dir / "console.log").read_text(encoding="utf-8")
            self.assertIn("operator_driver_cleanup", docker_log)
            self.assertIn("SET days_mask=0", docker_log)
            self.assertIn(".companion telemetry end", console_log)

    def test_stockade_map_34_and_level_override_validation(self) -> None:
        # Unsupported map is rejected with exit 2
        r_bad = subprocess.run(
            ["bash", str(DRIVER), "--scenario", "bad-map", "--map", "99", "--dry-run"],
            capture_output=True, text=True,
        )
        self.assertEqual(r_bad.returncode, 2)
        self.assertIn("unsupported", r_bad.stderr)

        # Map 34 dry-run succeeds
        r_stk = subprocess.run(
            ["bash", str(DRIVER), "--scenario", "stk-dry", "--map", "34", "--dry-run"],
            capture_output=True, text=True,
        )
        self.assertEqual(r_stk.returncode, 0, r_stk.stdout + r_stk.stderr)

        # Map 36 with --level 21 dry-run succeeds
        r_dm21 = subprocess.run(
            ["bash", str(DRIVER), "--scenario", "dm-l21", "--map", "36", "--level", "21", "--dry-run"],
            capture_output=True, text=True,
        )
        self.assertEqual(r_dm21.returncode, 0, r_dm21.stdout + r_dm21.stderr)

        # Fixture script dry-run & syntax check
        fix = ROOT / "ops" / "lab_fixture_level.sh"
        subprocess.run(["bash", "-n", str(fix)], check=True)
        r_fix = subprocess.run(["bash", str(fix), "--level", "24", "--dry-run"], capture_output=True, text=True)
        self.assertEqual(r_fix.returncode, 0, r_fix.stdout + r_fix.stderr)
        self.assertIn("level 24", r_fix.stdout)
        r_fix_bad = subprocess.run(["bash", str(fix), "--level", "60", "--dry-run"], capture_output=True, text=True)
        self.assertEqual(r_fix_bad.returncode, 2)

    def test_n10_driver_nits_wiring(self) -> None:
        src = DRIVER.read_text(encoding="utf-8")
        # 1. Empty run_end count must NOT be treated as success (requires positive integer regex)
        self.assertIn('[[ "$run_end_cnt" =~ ^[1-9][0-9]*$ ]]', src)
        # 2. Unreadable INSERT id recovers or cancels orphan by correlation_key + creator_guid=1670
        self.assertIn("driver_unreadable_id", src)
        self.assertIn("WHERE correlation_key='$corr_key' AND creator_guid=1670", src)

    def test_fixture_script_sql_write_guard_and_stubbed_safety(self) -> None:
        fix = ROOT / "ops" / "lab_fixture_level.sh"
        src = fix.read_text(encoding="utf-8")
        # 1. SQL write scope guard on lab_fixture_level.sh: ONLY companion_schedule dungeon-lab toggles allowed.
        allowed_fix = [
            r"UPDATE acore_characters\.companion_schedule SET days_mask=(0|127) WHERE shift_group='dungeon-lab'",
        ]
        for lineno, line in enumerate(src.splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if re.search(r"\b(UPDATE|INSERT\s+INTO|DELETE\s+FROM|ALTER\s+TABLE|DROP\s+TABLE)\b", stripped, re.I):
                self.assertTrue(
                    any(re.search(pat, stripped) for pat in allowed_fix),
                    f"Unauthorized SQL write in lab_fixture_level.sh:{lineno}: {stripped}",
                )

        # 1b. companion_schedule is keyed by `name` (not `character_guid`).
        self.assertIn("cs.name = c.name", src)
        self.assertNotIn("cs.character_guid", src)

        # 2. Stubbed test: refuses when a human is online
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            _make_executable(
                bin_dir / "docker",
                '#!/usr/bin/env bash\n'
                'sql="$*"\n'
                'if [[ "$sql" == *"NOT EXISTS"* ]]; then echo "1"; exit 0; fi\n'
                'echo "0"\n',
            )
            con = tmp / "console.sh"
            _make_executable(con, '#!/usr/bin/env bash\necho "ok"\n')
            env = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "WORLDSERVER_CONSOLE_SH": str(con),
                "LAB_FIXTURE_WAIT_POLLS": "2",
                "LAB_FIXTURE_WAIT_SLEEP": "0",
            }
            r_hum = subprocess.run(["bash", str(fix), "--level", "24"], env=env, capture_output=True, text=True)
            self.assertNotEqual(r_hum.returncode, 0)
            self.assertIn("humans online", r_hum.stdout + r_hum.stderr)

        # 3. Stubbed test: refuses when lab bots do not log out (after passing human & name/account checks)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            _make_executable(
                bin_dir / "docker",
                '#!/usr/bin/env bash\n'
                'sql="$*"\n'
                'if [[ "$sql" == *"NOT EXISTS"* ]]; then echo "0"; exit 0; fi\n'
                'if [[ "$sql" == *"a.username="* ]]; then echo "1"; exit 0; fi\n'
                'if [[ "$sql" == *"online=1"* ]]; then echo "5"; exit 0; fi\n'
                'echo "0"\n',
            )
            con = tmp / "console.sh"
            # Verify detach rc=1 with "after: running" is accepted by con().
            _make_executable(con, '#!/usr/bin/env bash\necho "after: running restarts=0"\nexit 1\n')
            env = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "WORLDSERVER_CONSOLE_SH": str(con),
                "LAB_FIXTURE_WAIT_POLLS": "2",
                "LAB_FIXTURE_WAIT_SLEEP": "0",
            }
            r_out = subprocess.run(["bash", str(fix), "--level", "24"], env=env, capture_output=True, text=True)
            self.assertNotEqual(r_out.returncode, 0)
            self.assertIn("did not log out", r_out.stdout + r_out.stderr)

            # Verify rc=1 WITHOUT "after: running" fails immediately.
            _make_executable(con, '#!/usr/bin/env bash\necho "after: exited restarts=1"\nexit 1\n')
            r_dead = subprocess.run(["bash", str(fix), "--level", "24"], env=env, capture_output=True, text=True)
            self.assertNotEqual(r_dead.returncode, 0)
            self.assertIn("console command failed", r_dead.stdout + r_dead.stderr)

    def test_stockade_map_34_insert_uses_lfg_12(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env, state_dir, out_dir = _setup_stub_env(tmp, mode="happy", check_rc=0)
            # Patch stub docker to accept level=24 for map 34
            dk = tmp / "bin" / "docker"
            dk.write_text(dk.read_text(encoding="utf-8").replace("level=18", "level=24"), encoding="utf-8")
            r = subprocess.run(
                ["bash", str(DRIVER), "--scenario", "stk-test", "--map", "34", "--runs", "1", "--out-dir", str(out_dir)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            docker_log = (state_dir / "docker.log").read_text(encoding="utf-8")
            self.assertIn("VALUES (1,1,'dungeon_run',1670,'alliance',6,34,0,", docker_log)
            self.assertIn(",0,12,'',0,'',", docker_log)


if __name__ == "__main__":
    unittest.main()
