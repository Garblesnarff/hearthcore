"""Experiment engine: lock, baseline, run-one, loop, report. The backend does the C++ work; this file decides.

Order of gates for one candidate (the first failure ends the experiment, and it is always written to the ledger):
 1 budget            2 evaluator integrity   3 diff allowlist + lineage   4 source lint     5 build
 6 differential equivalence vs the ORIGINAL baseline + independent invariants + metamorphic checks
 7 dev timing (ABBA vs the current champion)    8 holdout equivalence + holdout timing    9 mutation guard
"""
from __future__ import annotations

import fcntl
import json
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import OUTCOMES, guard, measure
from .ledger import Ledger
from .program import Program, parse_program


class BudgetExceeded(Exception):
    pass


class ExperimentTimeout(Exception):
    pass


class EvaluatorDrift(Exception):
    pass


class LockError(Exception):
    pass


class Deadline:
    def __init__(self, seconds: float, now: Callable[[], float] = time.monotonic):
        self._now, self.limit, self.start = now, float(seconds), now()

    def check(self) -> None:
        if self._now() - self.start > self.limit:
            raise ExperimentTimeout(f"experiment exceeded {self.limit:.0f}s")

    def remaining(self) -> float:
        return max(0.0, self.limit - (self._now() - self.start))


class Paths:
    def __init__(self, repo: Path, name: str):
        self.repo = Path(repo)
        self.program_dir = self.repo / "research" / "programs" / name
        self.ledger = self.repo / "research" / "ledger" / f"{name}.jsonl"
        self.measure_lock = self.repo / "research" / ".measure.lock"


def code_hashes(repo: Path, glob_pat: str) -> Dict[str, str]:
    return {str(p.relative_to(repo)): guard.sha256_file(p) for p in sorted(repo.glob(glob_pat)) if p.is_file()}


# ---- pure decision functions (unit-tested without any compiler) --------------------------------------------------
def decide_perf_stage(summary: Dict[str, Any], margin: float, regress_tol: float, chk_ok: bool) -> Dict[str, str]:
    if not chk_ok:
        return {"outcome": "INVALID_EQUIVALENCE", "reason": "bench checksum differs between baseline and candidate binaries"}
    verdict, why = measure.classify_perf(summary, margin, regress_tol)
    return {"WIN": {"outcome": "ACCEPTED", "reason": why}, "NO_WIN": {"outcome": "REJECTED", "reason": why},
            "INCONCLUSIVE": {"outcome": "INCONCLUSIVE", "reason": why}}[verdict]


def current_champion(entries: List[Dict[str, Any]], baseline_rev: str) -> str:
    rev = baseline_rev
    for e in entries:
        if e["type"] == "EXPERIMENT" and e["data"]["outcome"] == "ACCEPTED":
            rev = e["data"]["rev"]
    return rev


def budget_state(entries: List[Dict[str, Any]], budgets: Dict[str, Any]) -> Dict[str, Any]:
    exps = [e for e in entries if e["type"] == "EXPERIMENT"]
    used_s = sum(float(e["data"].get("duration_s", 0)) for e in entries if e["type"] in ("EXPERIMENT", "BASELINE"))
    return {"experiments_used": len(exps), "experiments_left": int(budgets["max_experiments"]) - len(exps),
            "wall_used_s": used_s, "wall_left_s": float(budgets["wall_clock_s"]) - used_s}


def check_budget(entries: List[Dict[str, Any]], budgets: Dict[str, Any], extra_wall_left: Optional[float] = None) -> None:
    st = budget_state(entries, budgets)
    if st["experiments_left"] <= 0:
        raise BudgetExceeded(f"experiment budget spent ({st['experiments_used']}/{budgets['max_experiments']})")
    if st["wall_left_s"] <= 0:
        raise BudgetExceeded(f"wall-clock budget spent ({st['wall_used_s']:.0f}s of {budgets['wall_clock_s']}s)")
    if extra_wall_left is not None and extra_wall_left <= 0:
        raise BudgetExceeded("session wall-clock budget spent")


# ---- engine ---------------------------------------------------------------------------------------------------------
class Engine:
    def __init__(self, repo: Path, name: str, backend_factory: Optional[Callable[..., Any]] = None,
                 clock: Callable[[], float] = time.monotonic, ledger_clock=None):
        self.repo, self.name = Path(repo), name
        self.paths = Paths(repo, name)
        self.ledger = Ledger(self.paths.ledger, clock=ledger_clock)
        self.backend_factory = backend_factory
        self.clock = clock

    # -- helpers
    def _entries(self) -> List[Dict[str, Any]]:
        return self.ledger.entries()

    def _lock_entry(self, entries=None) -> Dict[str, Any]:
        for e in (entries if entries is not None else self._entries()):
            if e["type"] == "LOCK":
                return e["data"]
        raise LockError("program is not locked: run `lock` first")

    def _baseline_entry(self, entries=None) -> Dict[str, Any]:
        for e in (entries if entries is not None else self._entries()):
            if e["type"] == "BASELINE":
                return e["data"]
        raise LockError("no BASELINE entry: run `baseline` first")

    def _program_at(self, rev: str) -> Program:
        return parse_program(guard.blob(self.repo, rev, f"research/programs/{self.name}/program.json").decode())

    # -- integrity of the evaluator (hashes pinned in the lock)
    def verify_evaluator(self, lock: Dict[str, Any], program: Program) -> None:
        for path, want in lock["evaluator_hashes"].items():
            got = guard.sha256_bytes(guard.blob(self.repo, lock["evaluator_rev"], path))
            if got != want:
                raise EvaluatorDrift(f"{path} at the locked evaluator revision no longer hashes to the locked value")
            wt = self.repo / path
            if not wt.is_file() or guard.sha256_file(wt) != want:
                raise EvaluatorDrift(f"{path} in the working tree differs from the locked evaluator")
        now = code_hashes(self.repo, program.raw["evaluator_code_glob"])
        if now != lock["evaluator_code_hashes"]:
            changed = sorted(set(now) ^ set(lock["evaluator_code_hashes"]) |
                             {p for p in now if p in lock["evaluator_code_hashes"] and now[p] != lock["evaluator_code_hashes"][p]})
            raise EvaluatorDrift("evaluator code in the working tree differs from the lock: " + ", ".join(changed[:5]))

    def extract_evaluator(self, lock: Dict[str, Any], program: Program, dest: Path) -> Path:
        for path in program.raw["evaluator_files"]:
            data = guard.blob(self.repo, lock["evaluator_rev"], path)
            if guard.sha256_bytes(data) != lock["evaluator_hashes"][path]:
                raise EvaluatorDrift(f"{path}: hash differs from the lock")
            out = dest / path
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
        return dest

    # -- lock
    def lock(self, baseline_rev: str, evaluator_rev: str, backend_info: Optional[Dict[str, Any]] = None,
             commitment: str = "") -> Dict[str, Any]:
        if self._entries():
            raise LockError("ledger already exists: a locked program is never re-locked (start a new program version)")
        brev, erev = guard.rev_parse(self.repo, baseline_rev), guard.rev_parse(self.repo, evaluator_rev)
        program = self._program_at(erev)
        status = guard.git(self.repo, "status", "--porcelain", "--untracked-files=no").stdout
        if status.strip():
            raise LockError("working tree has uncommitted changes to tracked files; commit the evaluator first")
        if guard.git(self.repo, "rev-parse", "HEAD").stdout.strip() != erev:
            raise LockError("evaluator revision must be the checked-out HEAD (the code that runs is the code that is locked)")
        hashes = {p: guard.sha256_bytes(guard.blob(self.repo, erev, p)) for p in program.raw["evaluator_files"]}
        data = {
            "program": self.name, "baseline_rev": brev, "evaluator_rev": erev,
            "baseline_header_sha256": guard.sha256_bytes(guard.blob(self.repo, brev, program.component)),
            "program_sha256": hashes[f"research/programs/{self.name}/program.json"],
            "evaluator_hashes": hashes,
            "evaluator_code_hashes": code_hashes(self.repo, program.raw["evaluator_code_glob"]),
            "holdout_commitment": commitment, "gate": program.gate, "budgets": program.budgets,
            "toolchain": backend_info or toolchain_info(),
            "evidence_level": "microbenchmark on shared cloud VM; not a live worldserver measurement",
        }
        for p in program.raw["evaluator_files"] + [program.component]:
            if p in program.editable and p in program.raw["evaluator_files"]:
                raise LockError("the editable file may not be part of the evaluator")
        return self.ledger.append("LOCK", data)

    # -- baseline (A/A noise floor + absolute numbers + oracle sanity on the baseline)
    def baseline(self, blocks: Optional[int] = None) -> Dict[str, Any]:
        entries = self._entries()
        lock = self._lock_entry(entries)
        if any(e["type"] == "BASELINE" for e in entries):
            raise LockError("BASELINE already recorded")
        program = self._program_at(lock["evaluator_rev"])
        self.verify_evaluator(lock, program)
        t0 = self.clock()
        with MeasureLock(self.paths.measure_lock), tempfile.TemporaryDirectory(prefix="ar_") as td:
            td = Path(td)
            ev = self.extract_evaluator(lock, program, td / "ev")
            dl = Deadline(program.budgets["per_experiment_timeout_s"] * 4, self.clock)
            be = self.backend_factory(program, lock, ev, td, dl)
            try:
                header = guard.blob(self.repo, lock["baseline_rev"], program.component)
                a, b = be.build("base-a", header), be.build("base-b", header)
                eq = be.equivalence(a, b, "dev")
                if not eq["ok"]:
                    raise LockError(f"baseline fails its own oracles: {eq['first_failure']}")
                mut = be.mutation_guard(header)
                if mut["survived"] or mut["anchor_lost"]:
                    raise LockError(f"oracles do not kill every mutant on the baseline: {mut}")
                res = be.measure(a, b, program.dev_workloads, blocks)
            finally:
                be.close()
        margin, floor = measure.noise_margin(res["summary"], float(program.gate["min_gain"]))
        if margin > float(program.gate["noise_cap"]):
            raise LockError(f"A/A noise floor {floor:.1%} exceeds noise_cap {program.gate['noise_cap']:.0%}: environment too noisy")
        data = {"aa": res["summary"], "aa_raw": res["raw"], "aa_checksums": res["checksums"], "aa_chk_ok": res["chk_ok"],
                "workload_ids": res["workload_ids"], "margin": margin, "noise_floor": floor,
                "equivalence_self_check": eq, "mutation_on_baseline": mut,
                "baseline_ns_per_build": {res["workload_ids"][w["workload"]]: w["base_ns_median"] for w in res["summary"]["per_workload"]},
                "duration_s": self.clock() - t0}
        return self.ledger.append("BASELINE", data)

    # -- one experiment
    def run_one(self, rev: str, exp_id: str, hypothesis: str, session_wall_left: Optional[float] = None) -> Dict[str, Any]:
        entries = self._entries()
        lock, base = self._lock_entry(entries), self._baseline_entry(entries)
        program = self._program_at(lock["evaluator_rev"])
        check_budget(entries, program.budgets, session_wall_left)
        if any(e["type"] == "EXPERIMENT" and e["data"]["experiment"] == exp_id for e in entries):
            raise LockError(f"experiment id {exp_id} was already used (ids are never reused)")
        self.verify_evaluator(lock, program)
        t0 = self.clock()
        deadline = Deadline(min(program.budgets["per_experiment_timeout_s"],
                                session_wall_left if session_wall_left is not None else 1e12), self.clock)
        rec: Dict[str, Any] = {"experiment": exp_id, "hypothesis": hypothesis, "stage": "start",
                               "baseline": lock["baseline_rev"], "margin": base["margin"], "noise_floor": base["noise_floor"]}
        try:
            full = guard.rev_parse(self.repo, rev)
            rec["rev"] = full
            champion = current_champion(entries, lock["baseline_rev"])
            rec["champion"] = champion
            with MeasureLock(self.paths.measure_lock):
                self._run_gates(rec, full, champion, lock, program, base, deadline)
        except (BudgetExceeded, EvaluatorDrift):
            raise
        except ExperimentTimeout as exc:
            rec.update(outcome="CRASH", reason=f"timeout: {exc}")
        except Exception as exc:   # crash handling: the experiment is recorded, the loop goes on
            rec.setdefault("rev", rev)
            rec.update(outcome="CRASH", reason=f"{type(exc).__name__}: {str(exc)[:400]}")
        rec["duration_s"] = round(self.clock() - t0, 3)
        assert rec["outcome"] in OUTCOMES
        return self.ledger.append("EXPERIMENT", rec)

    def _run_gates(self, rec, rev, champion, lock, program, base, deadline) -> None:
        comp = program.component
        # 3 diff allowlist + lineage
        rec["stage"] = "diff"
        if not guard.is_ancestor(self.repo, champion, rev):
            rec.update(outcome="REJECTED_TAMPER", reason="candidate does not descend from the current champion")
            return
        changed = guard.changed_paths(self.repo, champion, rev)
        rec["diff_paths"] = [f"{s}:{p}" for s, p in changed]
        bad = guard.check_diff(changed, program.editable, program.protected)
        if bad:
            rec.update(outcome="REJECTED_TAMPER", reason="paths outside the allowlist changed: " + ", ".join(bad[:6]))
            return
        if not changed:
            rec.update(outcome="REJECTED", reason="candidate makes no change")
            return
        if guard.file_mode(self.repo, rev, comp) != "100644":
            rec.update(outcome="REJECTED_TAMPER", reason="editable file is not a regular file")
            return
        header = guard.blob(self.repo, rev, comp)
        rec["header_sha256"] = guard.sha256_bytes(header)
        # 4 lint
        rec["stage"] = "lint"
        viol = guard.lint_source(header, guard.blob(self.repo, lock["baseline_rev"], comp))
        rec["lint"] = viol
        if viol:
            rec.update(outcome="REJECTED_TAMPER", reason="source lint: " + "; ".join(viol[:4]))
            return
        with tempfile.TemporaryDirectory(prefix="ar_") as td:
            td = Path(td)
            ev = self.extract_evaluator(lock, program, td / "ev")
            be = self.backend_factory(program, lock, ev, td, deadline)
            try:
                self._gates_with_backend(rec, rev, champion, lock, program, base, header, be, deadline)
            finally:
                be.close()

    def _gates_with_backend(self, rec, rev, champion, lock, program, base, header, be, deadline) -> None:
        comp, gate = program.component, program.gate
        rec["stage"] = "build"
        try:
            base_hdr = guard.blob(self.repo, lock["baseline_rev"], comp)
            champ_hdr = guard.blob(self.repo, champion, comp)
            b0 = be.build("baseline", base_hdr)
            champ = b0 if champ_hdr == base_hdr else be.build("champion", champ_hdr)
            cand = be.build("candidate", header)
        except Exception as exc:
            if type(exc).__name__ == "BuildError":
                rec.update(outcome="CRASH", reason=f"build failed: {str(exc)[:400]}")
                return
            raise
        rec["stage"] = "equivalence"
        eq = be.equivalence(b0, cand, "dev")
        rec["equivalence"] = eq
        if not eq["ok"]:
            rec.update(outcome="INVALID_EQUIVALENCE", reason=f"differs from the original baseline: {eq['first_failure']}")
            return
        rec["stage"] = "dev-timing"
        dev = be.measure(champ, cand, program.dev_workloads)
        rec["dev"] = dev
        d = decide_perf_stage(dev["summary"], base["margin"], float(gate["regress_tol"]), dev["chk_ok"])
        if d["outcome"] != "ACCEPTED":
            rec.update(d)
            return
        # dev-accepted: independent holdout (separate seeds and shapes, derived from a salt the worker cannot read)
        rec["stage"] = "holdout"
        try:
            from .blackboard import HoldoutUnavailable, holdout_workloads, read_salt
            salt = read_salt(self.name, lock["holdout_commitment"])
        except Exception as exc:
            if type(exc).__name__ == "HoldoutUnavailable":
                rec.update(outcome="INCONCLUSIVE", reason=f"dev win cannot be confirmed: {exc}")
                return
            raise
        heq = be.equivalence(b0, cand, "holdout", salt)
        rec["holdout_equivalence"] = {k: heq[k] for k in ("cases", "mismatch", "invariant_violations", "checksum_mismatch", "ok")}
        if not heq["ok"]:
            rec.update(outcome="INVALID_EQUIVALENCE", reason="holdout differential found a behaviour change")
            return
        hold = be.measure(champ, cand, holdout_workloads(program, salt))
        rec["holdout"] = hold
        h = decide_perf_stage(hold["summary"], base["margin"], float(gate["regress_tol"]), hold["chk_ok"])
        if h["outcome"] != "ACCEPTED":
            rec.update(outcome=("INVALID_EQUIVALENCE" if h["outcome"] == "INVALID_EQUIVALENCE" else
                                "INCONCLUSIVE" if h["outcome"] == "INCONCLUSIVE" else "REJECTED"),
                       reason="holdout: " + h["reason"])
            return
        rec["stage"] = "mutation-guard"
        mut = be.mutation_guard(header)
        rec["mutation"] = mut
        if mut["survived"]:
            rec.update(outcome="INVALID_EQUIVALENCE", reason=f"mutants survive on the candidate: {mut['survived'][:4]}")
            return
        if not mut["ok"]:
            rec.update(outcome="INCONCLUSIVE", reason=f"mutation guard applied only {mut['applied']} mutants")
            return
        rec.update(outcome="ACCEPTED", stage="done", reason=d["reason"] + "; holdout " + h["reason"])

    # -- loop
    def loop(self, queue: List[Dict[str, str]], max_experiments: Optional[int] = None,
             wall_clock_s: Optional[float] = None) -> List[Dict[str, Any]]:
        out, t0 = [], self.clock()
        for item in queue:
            if max_experiments is not None and len(out) >= max_experiments:
                break
            left = None if wall_clock_s is None else wall_clock_s - (self.clock() - t0)
            try:
                out.append(self.run_one(item["rev"], item["id"], item["hypothesis"], left))
            except BudgetExceeded as exc:
                self.ledger.append("STOP", {"reason": str(exc), "completed": len(out), "next_id": item["id"]})
                break
        return out


class MeasureLock:
    """One measurement at a time, across processes."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a+")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.fh.close()
            raise BudgetExceeded("another measurement is running (one measurement at a time)")
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def toolchain_info() -> Dict[str, Any]:
    cxx = shutil.which("g++") or shutil.which("clang++") or ""
    ver = subprocess.run([cxx, "--version"], capture_output=True, text=True).stdout.splitlines()[0] if cxx else "none"
    model = ""
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {"cxx": ver, "python": sys.version.split()[0], "platform": platform.platform(), "cpu_model": model,
            "cpu_count": __import__("os").cpu_count()}


# ---- report ---------------------------------------------------------------------------------------------------------
def render_report(entries: List[Dict[str, Any]], problems: Optional[List[str]] = None) -> str:
    lock = next((e["data"] for e in entries if e["type"] == "LOCK"), None)
    base = next((e["data"] for e in entries if e["type"] == "BASELINE"), None)
    lines = ["# AutoResearch ledger report", "", "Evidence level: microbenchmark on a shared cloud VM. Not a live worldserver measurement.", ""]
    if problems:
        lines += ["**LEDGER FAILS VERIFICATION: " + "; ".join(problems[:3]) + "**", ""]
    if lock:
        lines += [f"- program: `{lock['program']}`  baseline `{str(lock.get('baseline_rev', '?'))[:10]}`  evaluator `{str(lock.get('evaluator_rev', '?'))[:10]}`",
                  f"- ledger head: `{entries[-1]['hash']}`  entries: {len(entries)}"]
    if base and "noise_floor" in base:
        lines += [f"- A/A noise floor: {base['noise_floor']:.1%}; adoption margin: {base['margin']:.1%}", ""]
    lines += ["| id | outcome | stage | dev ratio (CI) | holdout ratio (CI) | reason |", "|---|---|---|---|---|---|"]
    counts: Dict[str, int] = {}
    for e in entries:
        if e["type"] != "EXPERIMENT":
            continue
        d = e["data"]
        counts[d["outcome"]] = counts.get(d["outcome"], 0) + 1

        d.setdefault("stage", "?"); d.setdefault("reason", "")

        def fmt(k):
            s = d.get(k, {}).get("summary") if isinstance(d.get(k), dict) else None
            return f"{s['agg']['ratio']:.3f} [{s['agg']['lo']:.3f}, {s['agg']['hi']:.3f}]" if s else "-"
        lines.append(f"| {d['experiment']} | {d['outcome']} | {d['stage']} | {fmt('dev')} | {fmt('holdout')} | {d['reason'][:110].replace('|', '/')} |")
    lines += ["", "Outcome counts: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))]
    return "\n".join(lines) + "\n"
