"""Backend for the 'blackboard' program: builds, differential equivalence, mutation guard and timing.

Everything that judges a candidate comes from the PROTECTED evaluator extracted from the locked evaluator revision
(never from the candidate's tree). The candidate contributes exactly one thing: the bytes of the one editable header.
"""
from __future__ import annotations

import hashlib
import hmac
import importlib.util
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import guard, measure
from .program import Program


class BuildError(Exception):
    pass


class HoldoutUnavailable(Exception):
    pass


def holdout_dir() -> Path:
    return Path(os.environ.get("HEARTHCORE_AUTORESEARCH_HOLDOUT_DIR") or (Path.home() / ".hearthcore-autoresearch"))


def salt_path(program: str) -> Path:
    return holdout_dir() / f"{program}.salt"


def read_salt(program: str, commitment: str) -> bytes:
    p = salt_path(program)
    if not p.exists():
        raise HoldoutUnavailable(f"holdout salt not found at the configured private location")
    salt = p.read_bytes().strip()
    if hashlib.sha256(salt).hexdigest() != commitment:
        raise HoldoutUnavailable("holdout salt does not match the commitment in the lock")
    return salt


def make_salt(program: str) -> str:
    """Create the private salt if missing. Returns its sha256 (the commitment recorded in the lock)."""
    p = salt_path(program)
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(os.urandom(32).hex().encode())
    return hashlib.sha256(p.read_bytes().strip()).hexdigest()


def holdout_workloads(program: Program, salt: bytes) -> List[Dict[str, Any]]:
    """Holdout shapes and seeds derived from the salt. They appear nowhere in the repository."""
    out = []
    num = int(program.raw["holdout"]["iters_numerator"])
    for i in range(int(program.raw["holdout"]["count"])):
        d = hmac.new(salt, f"{program.name}:holdout:{i}".encode(), hashlib.sha256).digest()
        nm, ne = 3 + d[8] % 38, 2 + d[9] % 31
        out.append({"id": f"holdout-{i}", "seed": int.from_bytes(d[:6], "big"), "members": nm, "enemies": ne,
                    "flavor": d[10] % 4, "iters": max(500, num // (nm + ne))})
    return out


def holdout_equivalence_seeds(program: Program, salt: bytes) -> List[Tuple[int, int, str]]:
    out = []
    for i in range(int(program.raw["holdout"]["count"])):
        d = hmac.new(salt, f"{program.name}:holdout-eq:{i}".encode(), hashlib.sha256).digest()
        out.append((int.from_bytes(d[:6], "big"), 3 + d[8] % 38, ("mixed", "hazard", "rules")[d[9] % 3]))
    return out


class Built:
    def __init__(self, label: str, root: Path, bench: Path, driver: Path, header_sha: str):
        self.label, self.root, self.bench, self.driver, self.header_sha = label, root, bench, driver, header_sha


def _fresh_module(name: str, path: Path, extra_path: Path):
    for n in ("blackboard_oracle", "test_blackboard_oracle", "test_blackboard_mutants"):
        sys.modules.pop(n, None)
    sys.path.insert(0, str(extra_path))
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(extra_path))


class BlackboardBackend:
    def __init__(self, program: Program, lock: Dict[str, Any], ev_root: Path, scratch: Path, deadline=None):
        self.program, self.lock, self.ev, self.scratch = program, lock, Path(ev_root), Path(scratch)
        self.deadline = deadline
        self.cxx = shutil.which("g++") or shutil.which("clang++")
        if not self.cxx:
            raise BuildError("no C++ compiler found")
        self._saved = {n: sys.modules.get(n) for n in ("blackboard_oracle", "test_blackboard_oracle", "test_blackboard_mutants")}
        tests = self.ev / "tests"
        self.O = _fresh_module("blackboard_oracle", tests / "blackboard_oracle.py", tests)
        sys.modules["blackboard_oracle"] = self.O
        self.T = _fresh_module("test_blackboard_oracle", tests / "test_blackboard_oracle.py", tests)
        sys.modules["test_blackboard_oracle"] = self.T
        self.M = _fresh_module("test_blackboard_mutants", tests / "test_blackboard_mutants.py", tests)
        self._cases: Optional[Dict[str, Any]] = None
        self._base_out: Dict[str, Any] = {}

    def close(self) -> None:
        for n, m in self._saved.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m

    # ---- build -------------------------------------------------------------------------------------------------
    def _compile(self, args: List[str], what: str) -> None:
        b = self.program.budgets
        cmd = measure.wrap_pinned([self.cxx, *args], int(b["cpu_core"]), int(b["nice"]))
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=float(b["compile_timeout_s"]))
        except subprocess.TimeoutExpired as exc:
            raise BuildError(f"{what}: compile timed out") from exc
        if r.returncode != 0:
            raise BuildError(f"{what}: {r.stderr.strip()[:600]}")

    def build(self, label: str, header: bytes) -> Built:
        root = self.scratch / "builds" / label
        inc = root / "inc"
        inc.mkdir(parents=True, exist_ok=True)
        (inc / Path(self.program.component).name).write_bytes(header)
        bench, driver = root / "bench", root / "driver"
        self._compile(["-std=c++17", "-O2", "-Wall", "-Wextra", f"-I{inc}",
                       str(self.ev / "research/programs/blackboard/bench.cpp"), "-o", str(bench)], "bench")
        self._compile(["-std=c++17", "-Wall", "-Wextra", "-Werror", "-O1", f"-I{inc}",
                       str(self.ev / "tests/native/blackboard_oracle_driver.cpp"), "-o", str(driver)], "oracle driver")
        return Built(label, root, bench, driver, hashlib.sha256(header).hexdigest())

    # ---- equivalence -------------------------------------------------------------------------------------------
    def _dev_cases(self):
        if self._cases is None:
            O, eq = self.O, self.program.raw["equivalence"]
            cases = []
            for n in eq["sizes"]:
                cases += O.gen_cases(eq["seed"], n, eq["cases_per_size"])
            cases += O.boundary_cases()
            nonfinite = O.nonfinite_variants(O.gen_cases(eq["nonfinite_seed"], 10, 200) + O.gen_cases(eq["nonfinite_seed"] + 1, 25, 200),
                                             random.Random(eq["nonfinite_seed"]))
            self._cases = {"main": cases, "nonfinite": nonfinite}
        return self._cases

    def _holdout_cases(self, salt: bytes):
        O = self.O
        per = int(self.program.raw["holdout"]["equivalence_cases_per_size"])
        cases = []
        for seed, n, flavor in holdout_equivalence_seeds(self.program, salt):
            cases += O.gen_cases(seed, n, per, flavor)
        return {"main": cases, "nonfinite": []}

    def equivalence(self, base: Built, cand: Built, kind: str, salt: Optional[bytes] = None) -> Dict[str, Any]:
        O = self.O
        sets = self._dev_cases() if kind == "dev" else self._holdout_cases(salt)
        res: Dict[str, Any] = {"kind": kind, "cases": 0, "mismatch": 0, "invariant_violations": 0, "meta_mismatch": 0,
                               "first_failure": None}
        for tag, cases in sets.items():
            if not cases:
                continue
            key = f"{kind}:{tag}:{base.header_sha}"
            if key not in self._base_out:
                self._base_out[key] = O.run_driver(base.driver, cases)
            bo = self._base_out[key]
            co = O.run_driver(cand.driver, cases)
            for i, (c, b, o) in enumerate(zip(cases, bo, co)):
                res["cases"] += 1
                if O.canon(b) != O.canon(o):
                    res["mismatch"] += 1
                    if res["first_failure"] is None:
                        diff = [k for k in O.canon(b) if O.canon(b)[k] != O.canon(o)[k]]
                        res["first_failure"] = f"{tag}[{i}] differs from baseline in {diff}"
                v = O.check(c, o)
                if v:
                    res["invariant_violations"] += 1
                    if res["first_failure"] is None:
                        res["first_failure"] = f"{tag}[{i}] violates an independent invariant: {str(v)[:160]}"
        if kind == "dev":
            eq = self.program.raw["equivalence"]
            res["meta_mismatch"] = int(O.meta_mismatches(cand.driver, sets["main"], random.Random(eq["meta_seed"])))
        wl = self.program.dev_workloads if kind == "dev" else holdout_workloads(self.program, salt)
        res["checksum_mismatch"] = self.checksum_gate(base, cand, wl)
        if res["checksum_mismatch"] and res["first_failure"] is None:
            res["first_failure"] = f"bench checksum (full output incl. unused tails, dirty output object) differs on {len(res['checksum_mismatch'])} workload(s)"
        res["ok"] = (res["mismatch"] == 0 and res["invariant_violations"] == 0 and res["meta_mismatch"] == 0
                     and not res["checksum_mismatch"])
        return res

    def checksum_gate(self, base: Built, cand: Built, workloads: List[Dict[str, Any]]) -> List[str]:
        """Quick bench run (300 Builds, dirty output object) per workload: checksums must equal the baseline's."""
        bud, cwd = self.program.budgets, self.scratch / "run"
        cwd.mkdir(parents=True, exist_ok=True)
        bad = []
        for w in workloads:
            ww = dict(w, iters=300)
            args = (int(bud["cpu_core"]), int(bud["nice"]), float(bud["bench_timeout_s"]), cwd)
            if measure.run_bench(base.bench, ww, *args)[1] != measure.run_bench(cand.bench, ww, *args)[1]:
                bad.append(w["id"])
        return bad

    # ---- mutation guard ----------------------------------------------------------------------------------------
    def _detect(self, exe: Path) -> Optional[str]:
        O, sets = self.O, self._dev_cases()
        for tag, cs in (("invariant", sets["main"]), ("invariant-nonfinite", sets["nonfinite"])):
            for c, o in zip(cs, O.run_driver(exe, cs)):
                if O.check(c, o):
                    return tag
        eq = self.program.raw["equivalence"]
        if O.meta_mismatches(exe, sets["main"], random.Random(eq["meta_seed"])):
            return "metamorphic"
        return None

    def mutation_guard(self, header: bytes) -> Dict[str, Any]:
        src = header.decode("ascii", "replace")
        killed, survived, lost = [], [], []
        for name, old, new in self.M.MUTANTS:
            if self.deadline:
                self.deadline.check()
            if src.count(old) != 1:
                lost.append(name)
                continue
            d = self.scratch / "mutants" / name.split(" ")[0]
            (d / "inc").mkdir(parents=True, exist_ok=True)
            (d / "inc" / Path(self.program.component).name).write_text(src.replace(old, new))
            self._compile(["-std=c++17", "-O1", f"-I{d / 'inc'}", str(self.ev / "tests/native/blackboard_oracle_driver.cpp"),
                           "-o", str(d / "drv")], f"mutant {name}")
            how = self._detect(d / "drv")
            (killed if how else survived).append(name)
            shutil.rmtree(d, ignore_errors=True)
        applied = len(killed) + len(survived)
        return {"total": len(self.M.MUTANTS), "applied": applied, "killed": len(killed), "survived": survived,
                "anchor_lost": lost, "ok": not survived and applied >= int(self.program.gate["min_mutants_applied"])}

    # ---- timing ------------------------------------------------------------------------------------------------
    def measure(self, a: Built, b: Built, workloads: List[Dict[str, Any]], blocks: Optional[int] = None) -> Dict[str, Any]:
        g, bud = self.program.gate, self.program.budgets
        blocks = int(blocks or g["blocks"])
        cwd = self.scratch / "run"
        cwd.mkdir(parents=True, exist_ok=True)

        def run(label: str, w: int):
            exe = (a if label == "A" else b).bench
            return measure.run_bench(exe, workloads[w], int(bud["cpu_core"]), int(bud["nice"]), float(bud["bench_timeout_s"]), cwd)

        out = measure.run_pairs(run, blocks, len(workloads), self.deadline.check if self.deadline else (lambda: None))
        sm = measure.summarize(out["raw"], blocks, len(workloads), float(g["alpha"]), int(g["bootstrap_iters"]))
        # checksum agreement between A and B per workload (same bytes of output on every Build in the checksum pass)
        out["chk_equal_ab"] = out["chk_consistent"]
        return {"summary": sm, "raw": out["raw"], "checksums": out["checksums"], "chk_ok": out["chk_consistent"],
                "workload_ids": [w["id"] for w in workloads]}
