"""#360 fixture spell fix, part 2: offline SQL INSERT IGNORE tests for ops/lab_fixture_learn.sh."""
from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "ops" / "lab_fixture_learn.sh"


def _make_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _stub_docker(bin_dir: Path, *, guard_cnt: str = "5", online_cnt: str = "0",
                 second_online_cnt: str | None = None,
                 cols: str = "guid\tint\nspell\tint\nspecMask\ttinyint",
                 affected_rows: str = "3",
                 sql_log: Path) -> None:
    online_state = bin_dir / "online_calls.txt"
    second_val = online_cnt if second_online_cnt is None else second_online_cnt
    _make_exec(
        bin_dir / "docker",
        f"""#!/usr/bin/env bash
if [ "$1" = "exec" ] && [ "$2" = "ac-worldserver" ]; then
  exit 1
fi
sql="$*"
echo "$sql" >> "{sql_log}"
if [[ "$sql" == *"INSERT IGNORE INTO acore_characters.character_spell"* ]]; then
  echo "{affected_rows}"
  exit 0
fi
if [[ "$sql" == *"SHOW COLUMNS FROM acore_characters.character_spell"* ]]; then
  printf '{cols}\\n'
  exit 0
fi
if [[ "$sql" == *"a.username='DUNGEONLAB'"* ]]; then
  echo "{guard_cnt}"
  exit 0
fi
if [[ "$sql" == *"online!=0"* ]]; then
  n=0
  if [ -f "{online_state}" ]; then n=$(cat "{online_state}"); fi
  n=$((n + 1))
  echo "$n" > "{online_state}"
  if [ "$n" -ge 2 ]; then
    echo "{second_val}"
  else
    echo "{online_cnt}"
  fi
  exit 0
fi
if [[ "$sql" == *"GROUP BY guid, specMask"* ]]; then
  printf '1670\\t255\\n1671\\t255\\n1672\\t255\\n1673\\t255\\n1674\\t255\\n'
  exit 0
fi
if [[ "$sql" == *"acore_world.trainer_spell"* ]]; then
  printf '1671\\tProofmend\\t8004\\t20\\n'
  printf '1671\\tProofmend\\t52127\\t20\\n'
  printf '1671\\tProofmend\\t547\\t8\\n'
  printf '1671\\tProofmend\\t99999\\t20\\n'
  printf '1674\\tProofblade\\t674\\t10\\n'
  exit 0
fi
if [[ "$sql" == *"SELECT guid, spell FROM acore_characters.character_spell"* ]]; then
  printf '1671\\t547\\n'
  exit 0
fi
if [[ "$sql" == *"FROM acore_characters.character_talent"* ]]; then
  printf '99999\\n'
  exit 0
fi
if [[ "$sql" == *"GROUP BY guid ORDER BY guid"* ]]; then
  printf '1671\\t66\\n1674\\t44\\n'
  exit 0
fi
exit 0
""",
    )


def _write_talent_ids(path: Path, ids: str = "99999\n") -> Path:
    path.write_text(ids, encoding="utf-8")
    return path


class TestLabFixtureLearn360(unittest.TestCase):
    def test_bash_syntax_and_sql_write_guard(self) -> None:
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
        src = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("all_myclass", "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#")))
        allowed = [
            r"INSERT IGNORE INTO acore_characters\.character_spell \(guid, spell, specMask\) SELECT v\.guid, v\.spell, v\.specMask FROM \(\$rows_sql\) v WHERE NOT EXISTS \(SELECT 1 FROM acore_characters\.characters WHERE guid BETWEEN \$GUID_LO AND \$GUID_HI AND online!=0\); SELECT ROW_COUNT\(\);",
        ]
        for lineno, line in enumerate(src.splitlines(), 1):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if re.search(r"\b(INSERT\s+(?:IGNORE\s+)?INTO|REPLACE\s+INTO|UPDATE\s+\w|DELETE\s+FROM|ALTER\s+TABLE|DROP\s+TABLE|TRUNCATE)\b", s, re.I):
                self.assertTrue(
                    any(re.search(p, s) for p in allowed),
                    f"Unauthorized SQL write at {SCRIPT.name}:{lineno}: {s}",
                )

    def test_dry_run_filters_known_and_talents_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            sql_log = tmp / "sql.log"
            out_tsv = tmp / "learned.tsv"
            talent_ids = _write_talent_ids(tmp / "talents.txt")
            _stub_docker(bin_dir, sql_log=sql_log)
            env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "LAB_FIXTURE_TALENT_IDS_FILE": str(talent_ids)}
            r = subprocess.run(
                ["bash", str(SCRIPT), "--level", "21", "--dry-run", "--out-tsv", str(out_tsv)],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("1671\tProofmend\t8004\t20\t255", r.stdout)
            self.assertIn("1671\tProofmend\t52127\t20\t255", r.stdout)
            self.assertIn("1674\tProofblade\t674\t10\t255", r.stdout)
            # Known (547) and talent (99999) must be filtered out
            self.assertNotIn("\t547\t", r.stdout)
            self.assertNotIn("\t99999\t", r.stdout)
            # Zero DB inserts and zero TSV file written in --dry-run
            self.assertFalse(out_tsv.exists())
            self.assertNotIn("INSERT", sql_log.read_text(encoding="utf-8"))

    def test_apply_inserts_ignore_and_writes_revert_tsv(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            sql_log = tmp / "sql.log"
            out_tsv = tmp / "learned.tsv"
            talent_ids = _write_talent_ids(tmp / "talents.txt")
            _stub_docker(bin_dir, sql_log=sql_log, affected_rows="3")
            env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "LAB_FIXTURE_TALENT_IDS_FILE": str(talent_ids)}
            r = subprocess.run(
                ["bash", str(SCRIPT), "--level", "21", "--out-tsv", str(out_tsv)],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sql_txt = sql_log.read_text(encoding="utf-8")
            insert_lines = [ln for ln in sql_txt.splitlines() if "INSERT IGNORE INTO acore_characters.character_spell" in ln]
            self.assertEqual(len(insert_lines), 1, f"Expected single atomic INSERT IGNORE, got {len(insert_lines)}")
            stmt = insert_lines[0]
            self.assertIn("SELECT 1671 AS guid, 8004 AS spell, 255 AS specMask", stmt)
            self.assertIn("UNION ALL SELECT 1671, 52127, 255", stmt)
            self.assertIn("UNION ALL SELECT 1674, 674, 255", stmt)
            self.assertIn("WHERE NOT EXISTS (SELECT 1 FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online!=0)", stmt)
            self.assertIn("SELECT ROW_COUNT();", stmt)
            self.assertIn("Affected rows: 3 (planned: 3)", r.stdout)
            self.assertNotIn("99999", sql_txt)
            self.assertEqual(
                out_tsv.read_text(encoding="utf-8").splitlines(),
                ["guid\tspell\tspecMask", "1671\t8004\t255", "1671\t52127\t255", "1674\t674\t255"],
            )

    def test_refuses_when_online_or_bad_guard_or_bad_schema_or_empty_talents(self) -> None:
        for label, kwargs, use_talent_file, expected in [
            ("online_first_check", {"online_cnt": "1"}, True, "online"),
            ("online_second_check", {"online_cnt": "0", "second_online_cnt": "1"}, True, "came online before insert"),
            ("bad_guard", {"guard_cnt": "4"}, True, "expected 5 lab bots"),
            ("bad_schema", {"cols": "guid\tint\nspell\tint"}, True, "unexpected acore_characters.character_spell columns"),
            ("empty_talent_list", {}, False, "Talent.dbc spell ID list is empty"),
        ]:
            with self.subTest(label), tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                bin_dir = tmp / "bin"
                bin_dir.mkdir()
                sql_log = tmp / "sql.log"
                out_tsv = tmp / "learned.tsv"
                _stub_docker(bin_dir, sql_log=sql_log, **kwargs)
                env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
                if use_talent_file:
                    talent_ids = _write_talent_ids(tmp / "talents.txt")
                    env["LAB_FIXTURE_TALENT_IDS_FILE"] = str(talent_ids)
                else:
                    env.pop("LAB_FIXTURE_TALENT_IDS_FILE", None)
                r = subprocess.run(
                    ["bash", str(SCRIPT), "--level", "21", "--out-tsv", str(out_tsv)],
                    env=env, capture_output=True, text=True,
                )
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(expected, r.stdout + r.stderr)
                self.assertNotIn("INSERT", sql_log.read_text(encoding="utf-8"))
                self.assertFalse(out_tsv.exists())


if __name__ == "__main__":
    unittest.main()
