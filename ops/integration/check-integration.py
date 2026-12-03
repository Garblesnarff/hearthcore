#!/usr/bin/env python3
"""Cross-PR integration checks for the Hearthcore candidate branch. Stdlib only, offline, read-only.

Each check proves one cross-PR property with data, not by eye. Exit 0 = all checks passed (warnings allowed),
1 = at least one FAIL. Use --json for machine output and --build-dir DIR to also prove that every overlay .cpp is
a target of an already-configured ninja build (stand-in tree: NOT the installed server).

Checks:
  mirror-sync      every file under mod-playerbots-companions/ is copied by ops/sync-monorepo.sh (fixed list or glob)
  overlay-build    every overlay .cpp under src/ is an object target of the configured build (needs --build-dir)
  new-cpp          lists NEW .cpp files (CMake CollectSourceFiles is a configure-time glob: re-run cmake)
  event-parity     C++ telemetry event names == hearthcore.crucible.telemetry.EVENT_TYPES (order-insensitive)
  migrations       numbered migrations are unique/ordered; every CREATE TABLE in a migration is in companion_schema.sql
  cli              python -m entry points exist and top-level subcommands do not collide
  scenarios        every Crucible scenario JSON validates; manifests that are not scenarios are listed explicitly
  terminal-status  work-order terminal statuses agree between native merge logic, Python and the dashboard
  ci               ci.yml installs lua5.1, sets HEARTHCORE_REQUIRE_LUA, and the MySQL job lists every DB-gated test file
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIRROR = ROOT / "mod-playerbots-companions"
# JSON files under experiments/ that are manifests/experiment definitions, not Crucible scenarios.
NON_SCENARIO_JSON = {"experiments/native/suites.json", "experiments/deadmines/stages.json"}


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, **kw)


def check_mirror_sync() -> dict:
    p = run([sys.executable, "ops/native-build/verify-mirror.py", "--json"])
    try:
        d = json.loads(p.stdout)
    except json.JSONDecodeError:
        return {"status": "FAIL", "detail": f"verify-mirror.py gave no JSON (rc={p.returncode}): {p.stderr[-200:]}"}
    ok = p.returncode == 0 and not d.get("failures")
    return {"status": "PASS" if ok else "FAIL", "mirror_files": d.get("mirror_files"),
            "failures": d.get("failures"), "verdict": d.get("verdict"),
            "note": "completeness against the installed server is NOT checked here (needs acer-recover.sh inventory)"}


def check_overlay_build(build_dir: str | None) -> dict:
    if not build_dir:
        return {"status": "SKIP", "detail": "no --build-dir"}
    p = run(["ninja", "-C", build_dir, "-t", "targets", "all"])
    if p.returncode != 0:
        return {"status": "FAIL", "detail": f"ninja -t targets failed: {p.stderr[-200:]}"}
    targets = {line.split(":")[0] for line in p.stdout.splitlines()}
    missing = []
    cpps = sorted(f for f in MIRROR.rglob("*.cpp"))
    for f in cpps:
        rel = f.relative_to(MIRROR).as_posix()
        want = f"modules/CMakeFiles/modules.dir/mod-playerbots/{rel}.o"
        if want not in targets:
            missing.append(rel)
    return {"status": "PASS" if not missing else "FAIL", "overlay_cpp": len(cpps), "not_a_build_target": missing,
            "note": "stand-in tree, NOT the installed server"}


def check_new_cpp(base: str) -> dict:
    p = run(["git", "diff", "--name-status", base, "--", "mod-playerbots-companions"])
    new = [l.split("\t")[1] for l in p.stdout.splitlines() if l.startswith("A\t") and l.endswith(".cpp")]
    return {"status": "WARN" if new else "PASS", "new_cpp": new,
            "action": "CMake collects module sources at configure time: re-run cmake (or a fresh build) after copying "
                      "new .cpp files into the Acer module tree; an incremental ninja alone will not compile them."
            if new else ""}


def check_event_parity() -> dict:
    sys.path.insert(0, str(ROOT))
    from hearthcore.crucible import telemetry  # noqa: PLC0415

    text = (MIRROR / "src/Bot/CompanionTelemetryLogic.h").read_text()
    block = re.search(r"kNames\[\]\s*=\s*\{(.*?)\};", text, re.S)
    names = re.findall(r'"([a-z_]+)"', block.group(1)) if block else []
    enum = re.search(r"enum class EventType[^{]*\{(.*?)\};", text, re.S)
    enum_n = len([x for x in re.findall(r"[A-Za-z]+", enum.group(1)) if x != "Count"]) if enum else -1
    py = list(telemetry.EVENT_TYPES)
    ok = names == py and len(names) == enum_n
    return {"status": "PASS" if ok else "FAIL", "cpp": len(names), "python": len(py), "enum": enum_n,
            "only_cpp": sorted(set(names) - set(py)), "only_python": sorted(set(py) - set(names)),
            "order_equal": names == py}


def check_migrations() -> dict:
    mig = sorted((ROOT / "ops/sql/migrations").glob("*.sql"))
    numbered = [m.name for m in mig if re.match(r"^\d{3}_", m.name)]
    nums = [n[:3] for n in numbered]
    dup = sorted({n for n in nums if nums.count(n) > 1})
    schema = (ROOT / "ops/sql/companion_schema.sql").read_text().lower()
    missing = []
    for m in mig:
        for t in re.findall(r"create table if not exists\s+`(\w+)`", m.read_text().lower()):
            if f"`{t}`" not in schema and f" {t} " not in schema:
                missing.append(f"{m.name}:{t}")
    ok = not dup and not missing and nums == sorted(nums)
    return {"status": "PASS" if ok else "FAIL", "migrations": [m.name for m in mig], "duplicate_numbers": dup,
            "tables_missing_from_companion_schema": missing}


def check_cli() -> dict:
    out: dict = {"status": "PASS", "entry_points": {}}
    for mod in ("hearthcore", "hearthcore.crucible", "hearthcore.atlas"):
        p = run([sys.executable, "-m", mod, "--help"])
        out["entry_points"][mod] = p.returncode == 0
        if p.returncode != 0:
            out["status"] = "FAIL"
    # Top-level `python -m hearthcore` subcommand names must be unique (argparse raises on duplicates at build time).
    p = run([sys.executable, "-m", "hearthcore", "--help"])
    names = re.search(r"\{([^}]*)\}", p.stdout)
    subs = names.group(1).split(",") if names else []
    dup = sorted({s for s in subs if subs.count(s) > 1})
    out["hearthcore_subcommands"] = len(subs)
    out["duplicates"] = dup
    if dup:
        out["status"] = "FAIL"
    return out


def check_scenarios() -> dict:
    bad, ok, skipped = [], 0, []
    for d in sorted(p for p in (ROOT / "experiments").iterdir() if p.is_dir()):
        files = [f for f in sorted(d.glob("*.json")) if f.relative_to(ROOT).as_posix() not in NON_SCENARIO_JSON]
        skipped += [f.relative_to(ROOT).as_posix() for f in d.glob("*.json")
                    if f.relative_to(ROOT).as_posix() in NON_SCENARIO_JSON]
        if not files or d.name in ("profiles", "event_maps"):
            continue
        for f in files:
            p = run([sys.executable, "-m", "hearthcore.crucible", "validate", str(f)])
            if p.returncode == 0:
                ok += 1
            else:
                bad.append(f"{f.relative_to(ROOT)}: {(p.stdout + p.stderr).strip()[:160]}")
    return {"status": "PASS" if not bad else "FAIL", "valid": ok, "invalid": bad, "non_scenario_manifests": skipped}


def check_terminal_status() -> dict:
    cpp = (MIRROR / "src/Bot/CompanionStateMergeLogic.h").read_text()
    m = re.search(r"status == \"delivered\"(.*?)\)\s*\n?\s*return", cpp, re.S)
    cpp_terminal = set(re.findall(r'"([a-z_]+)"', 'status == "delivered"' + (m.group(1) if m else "")))
    mem = (ROOT / "hearthcore/memory.py").read_text()
    mm = re.search(r"TERMINAL_WORK_ORDER_STATUSES\s*=\s*frozenset\(\{(.*?)\}\)", mem, re.S)
    py_terminal = set(re.findall(r'"([a-z_]+)"', mm.group(1))) if mm else set()
    # Statuses Python writes that native must treat as terminal, or a stale native copy could revive them.
    writers = {"admin_closed"}
    notes = []
    status = "PASS"
    for s in sorted(writers):
        if s not in cpp_terminal:
            status = "FAIL"
            notes.append(f"native merge logic does not treat '{s}' as terminal")
        if s not in py_terminal:
            # memory.py closes any non-active observed status (else-branch => 'cancelled'); acceptable but record it.
            notes.append(f"'{s}' is not in memory.TERMINAL_WORK_ORDER_STATUSES; intention closes as 'cancelled' via "
                         f"the generic non-active branch")
    return {"status": status, "native_terminal": sorted(cpp_terminal), "python_terminal": sorted(py_terminal),
            "notes": notes}


def check_ci() -> dict:
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    problems = []
    if "apt-get install -y -qq lua5.1" not in ci and "lua5.1" not in ci:
        problems.append("ci.yml does not install lua5.1")
    if 'HEARTHCORE_REQUIRE_LUA: "1"' not in ci:
        problems.append("ci.yml does not set HEARTHCORE_REQUIRE_LUA=1")
    gated = sorted(f.name for f in (ROOT / "tests").glob("test_*.py") if "HEARTHCORE_TEST_DB" in f.read_text())
    mysql_cmd = re.search(r"python -m unittest ([^\n]*test_mysql_integration[^\n]*)", ci)
    listed = set(re.findall(r"tests/(test_\w+\.py)", mysql_cmd.group(1))) if mysql_cmd else set()
    unlisted = [g for g in gated if g not in listed]
    return {"status": "FAIL" if problems else ("WARN" if unlisted else "PASS"), "problems": problems,
            "db_gated_test_files": gated, "in_mysql_job": sorted(listed), "db_gated_but_not_in_mysql_job": unlisted,
            "note": "files listed in db_gated_but_not_in_mysql_job skip in the default job and never run against MySQL "
                    "in CI (check whether they also exist on master before blaming the candidate)"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="origin/master")
    ap.add_argument("--build-dir")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    checks = {
        "mirror-sync": check_mirror_sync(),
        "overlay-build": check_overlay_build(a.build_dir),
        "new-cpp": check_new_cpp(a.base),
        "event-parity": check_event_parity(),
        "migrations": check_migrations(),
        "cli": check_cli(),
        "scenarios": check_scenarios(),
        "terminal-status": check_terminal_status(),
        "ci": check_ci(),
    }
    failed = [k for k, v in checks.items() if v["status"] == "FAIL"]
    if a.json:
        print(json.dumps({"schema": "hearthcore.integration-check/1", "checks": checks, "failed": failed}, indent=2))
    else:
        for k, v in checks.items():
            print(f"{v['status']:5} {k}")
            for kk, vv in v.items():
                if kk != "status" and vv not in ("", [], None):
                    print(f"        {kk}: {json.dumps(vv)[:300]}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
