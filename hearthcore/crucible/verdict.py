"""Verdict discipline for candidate-versus-baseline comparisons (Lane C).

Five verdicts, nothing else:

  SUPERIOR      the candidate is better than the baseline with confidence (one-sided bound strictly past zero)
  NON_INFERIOR  the candidate is not worse than the PREDECLARED margin, with confidence
  INFERIOR      the candidate is worse than the predeclared margin, with confidence
  INCONCLUSIVE  the data cannot tell: small samples, intervals that overlap the margin, a missing metric, unproven runs
  INVALID       the inputs cannot be compared at all: identity, provenance, build or evaluator problems

"No significant difference" is INCONCLUSIVE. It is never "equivalent". Only an interval that stays inside a margin
that was declared BEFORE the data is NON_INFERIOR. A metric missing from any run stays missing (None) and makes that
metric INCONCLUSIVE; it is never dropped and never read as zero.

The evaluator is frozen: ``evaluator_sha256()`` hashes the code and the predeclared spec that produce a verdict.
``evaluator.lock.json`` pins it. A comparison made with a different evaluator is INVALID, and every evidence bundle
records the hash. Change the evaluator, then re-freeze it in git with a reason, BEFORE the next run.
"""
from __future__ import annotations

import hashlib
import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .compare import noninferiority

VERDICTS = ("SUPERIOR", "NON_INFERIOR", "INFERIOR", "INCONCLUSIVE", "INVALID")
_ROOT = Path(__file__).resolve().parents[2]
# What is in the lock, and why (a file is in when changing it can change a verdict or an integrity result):
#   compare.py, verdict.py     the statistics and the five verdicts
#   integrity.py, contract.py  the evidence checks and the capture vocabulary
#   identity.py, deadmines.py  what a capture is tied to; the analysis that uses the checks
#   telemetry.py               row loading, stream checks, derived events
#   capture.py                 builds the identity block (build, config hash, declarations) and the flush-complete test the
#                              integrity result rests on
#   dumpfile.py                the file route: decides which dump files are accepted as a capture
#   isolation.py               decides which database a capture may be read from, so which data can enter the evidence
#   evidence.py                bundle manifest and ``validate_bundle``, the check that a bundle used this frozen evaluator
#   stages.json                the predeclared margins and minimum runs
# Not in: adapters.py (renders views for other packages, decides nothing), runner/executors/spec (workload definition and
# the synthetic executor, covered by the scenario digest), the shell scripts (they call the guarded commands).
EVALUATOR_FILES = (
    "hearthcore/crucible/compare.py", "hearthcore/crucible/verdict.py", "hearthcore/crucible/integrity.py",
    "hearthcore/crucible/contract.py", "hearthcore/crucible/identity.py", "hearthcore/crucible/telemetry.py",
    "hearthcore/crucible/deadmines.py", "hearthcore/crucible/capture.py", "hearthcore/crucible/dumpfile.py",
    "hearthcore/crucible/isolation.py", "hearthcore/crucible/evidence.py", "experiments/deadmines/stages.json",
)
LOCK_PATH = _ROOT / "hearthcore" / "crucible" / "evaluator.lock.json"
_MAP = {"candidate_better": "SUPERIOR", "non_inferior": "NON_INFERIOR", "candidate_worse": "INFERIOR", "inconclusive": "INCONCLUSIVE"}
_RANK = {"SUPERIOR": 3, "NON_INFERIOR": 2, "INCONCLUSIVE": 1, "INFERIOR": 0}


def evaluator_sha256(root: Path | None = None, files: Sequence[str] = EVALUATOR_FILES) -> str:
    """sha256 over ``path NUL sha256(content with LF endings)`` for each evaluator file, in a fixed order."""
    base = root or _ROOT
    h = hashlib.sha256()
    for rel in files:
        data = (base / rel).read_bytes().replace(b"\r\n", b"\n")
        h.update(rel.encode() + b"\0" + hashlib.sha256(data).hexdigest().encode() + b"\n")
    return h.hexdigest()


def read_lock(path: Path | None = None) -> dict[str, Any] | None:
    try:
        return json.loads((path or LOCK_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_lock(reason: str, path: Path | None = None) -> dict[str, Any]:
    """Re-freeze. The reason is stored; review it in git like any predeclared margin."""
    if not reason.strip():
        raise ValueError("a re-freeze needs a reason")
    lock = {"sha256": evaluator_sha256(), "files": list(EVALUATOR_FILES), "reason": reason.strip()}
    (path or LOCK_PATH).write_text(json.dumps(lock, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return lock


def evaluator_status(path: Path | None = None) -> dict[str, Any]:
    """{sha256, locked, frozen}: ``frozen`` is True only when a lock exists and equals the current hash."""
    lock = read_lock(path)
    cur = evaluator_sha256()
    return {"sha256": cur, "locked": (lock or {}).get("sha256"), "frozen": bool(lock) and lock.get("sha256") == cur}


@dataclass
class RunSummary:
    """One attempt, reduced to what a verdict may use. Build it with ``summary_from_analysis`` or by hand in tests."""
    attempt_id: Any
    build_revision: str | None
    config_hash: str | None
    provenance: str                      # live | synthetic
    metrics: dict[str, float | None]
    valid: bool = True                   # integrity valid (not invalid)
    conclusive: bool = True              # integrity conclusive
    assisted: bool | None = False        # a human or GM acted; None = undeclared
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class MetricPlan:
    name: str
    margin_abs: float | None = None      # exactly one of margin_abs / margin_rel, declared in advance
    margin_rel: float | None = None
    lower_better: bool = True
    conditional_on: str | None = None    # judge this metric only on runs where that 0/1 metric is 1 (time to complete a run that completed)
    rate: bool = False                   # one 0/1 outcome per run (success): judged with the Newcombe/Wilson interval


@dataclass(frozen=True)
class Plan:
    """Predeclared before any run. ``primary`` decides SUPERIOR; ``guards`` may only veto."""
    primary: MetricPlan
    guards: tuple[MetricPlan, ...] = ()
    min_runs_per_side: int = 6
    alpha: float = 0.05

    def digest(self) -> str:
        return hashlib.sha256(json.dumps({"primary": self.primary.__dict__, "guards": [g.__dict__ for g in self.guards],
                                          "min": self.min_runs_per_side, "alpha": self.alpha}, sort_keys=True).encode()).hexdigest()


def plan_from_spec(spec: Mapping[str, Any]) -> Plan:
    """Deadmines spec -> Plan: success rate is primary, every predeclared margin is a guard."""
    from .deadmines import CONDITIONAL_ON_SUCCESS, HIGHER_BETTER, LOWER_BETTER  # local import: deadmines imports this module
    cmp_spec = spec["comparison"]
    guards = []
    for name, mg in sorted(cmp_spec["margins"].items()):
        guards.append(MetricPlan(name, mg.get("abs"), mg.get("rel"), name in LOWER_BETTER and name not in HIGHER_BETTER,
                                 "full_autonomous_success" if name in CONDITIONAL_ON_SUCCESS else None))
    return Plan(MetricPlan("full_autonomous_success", margin_abs=float(cmp_spec["success_rate_margin_abs"]), lower_better=False, rate=True),
                tuple(guards), int(cmp_spec["min_runs_per_side"]), float(cmp_spec["alpha"]))


def _margin(mp: MetricPlan, baseline_mean: float) -> float:
    return mp.margin_abs if mp.margin_abs is not None else abs(baseline_mean) * float(mp.margin_rel or 0.0)


def _metric_verdict(mp: MetricPlan, base: Sequence[RunSummary], cand: Sequence[RunSummary], plan: Plan) -> dict[str, Any]:
    if mp.conditional_on:
        base = [r for r in base if r.metrics.get(mp.conditional_on) == 1]
        cand = [r for r in cand if r.metrics.get(mp.conditional_on) == 1]
        if not base or not cand:
            return {"metric": mp.name, "verdict": "INCONCLUSIVE", "n_baseline": len(base), "n_candidate": len(cand), "missing": 0,
                    "reason": f"no run succeeded on one side, so {mp.name} (judged only on runs that {mp.conditional_on}) has no data"}
    a_all = [r.metrics.get(mp.name) for r in base]
    b_all = [r.metrics.get(mp.name) for r in cand]
    missing = sum(v is None for v in a_all) + sum(v is None for v in b_all)
    row: dict[str, Any] = {"metric": mp.name, "n_baseline": len(a_all), "n_candidate": len(b_all), "missing": missing,
                           "margin_abs": mp.margin_abs, "margin_rel": mp.margin_rel, "lower_better": mp.lower_better}
    if missing:
        return {**row, "verdict": "INCONCLUSIVE", "reason": f"{missing} run(s) have no value for this metric. Missing is not zero and the runs are not dropped."}
    a, b = [float(v) for v in a_all], [float(v) for v in b_all]  # type: ignore[arg-type]
    if min(len(a), len(b)) < plan.min_runs_per_side:
        return {**row, "verdict": "INCONCLUSIVE", "reason": f"fewer than {plan.min_runs_per_side} runs per side: a regression of the predeclared size cannot be excluded"}
    margin = _margin(mp, statistics.fmean(a))
    if margin <= 0:
        return {**row, "verdict": "INCONCLUSIVE", "reason": "the predeclared margin resolves to zero for this baseline: nothing can be shown non-inferior"}
    res = noninferiority(a, b, margin=margin, lower_better=mp.lower_better, alpha=plan.alpha, rate=mp.rate)
    row.update({k: res.get(k) for k in ("worse", "upper_bound", "lower_bound", "df", "se", "method")})
    row["margin"] = margin
    row["verdict"] = _MAP[res["verdict"]]
    if row["verdict"] == "INCONCLUSIVE":
        row["reason"] = res.get("reason", "the confidence interval overlaps the margin")
    return row


def _identity_findings(base: Sequence[RunSummary], cand: Sequence[RunSummary]) -> tuple[list[str], bool]:
    """(INVALID findings, all_synthetic)."""
    bad: list[str] = []
    allr = list(base) + list(cand)
    provs = {r.provenance for r in allr}
    if not provs <= {"live", "synthetic"}:
        bad.append(f"unknown provenance {sorted(provs - {'live', 'synthetic'})}")
    if len(provs) > 1:
        bad.append("synthetic and live captures are mixed in one comparison: they can never be pooled or compared")
    for side, rs in (("baseline", base), ("candidate", cand)):
        revs = {r.build_revision for r in rs}
        if None in revs or any(not isinstance(x, str) or len(x.strip()) < 7 for x in revs if x is not None):
            bad.append(f"{side}: a run has no recorded build identity (revision of at least 7 characters)")
        elif len(revs) > 1:
            bad.append(f"{side}: runs come from more than one build revision {sorted(revs)}")
        if len({r.config_hash for r in rs}) > 1:
            bad.append(f"{side}: runs use more than one configuration hash")
    brevs = {r.build_revision for r in base}
    crevs = {r.build_revision for r in cand}
    if brevs and brevs == crevs and None not in brevs:
        bad.append(f"baseline and candidate have the same build identity {sorted(brevs)}: that is a self-comparison, not an experiment")
    cfg = {r.config_hash for r in allr}
    if len(cfg) > 1 or None in cfg:
        bad.append("baseline and candidate must record one identical configuration hash: the workloads would differ")
    ids = [(r.attempt_id) for r in allr]
    if len(set(ids)) != len(ids) or None in ids:
        bad.append("attempt ids are missing or not unique across both sides: a capture was used twice")
    return bad, provs == {"synthetic"}


def decide(baseline: Iterable[RunSummary], candidate: Iterable[RunSummary], plan: Plan, *, check_evaluator: bool = True) -> dict[str, Any]:
    """The only comparison entry point that returns a verdict. Never raises on bad data: bad data is INVALID/INCONCLUSIVE."""
    base, cand = list(baseline), list(candidate)
    status = evaluator_status() if check_evaluator else {"sha256": evaluator_sha256(), "locked": None, "frozen": None}
    out: dict[str, Any] = {"verdict": "INVALID", "reasons": [], "evaluator_sha256": status["sha256"], "evaluator_frozen": status["frozen"],
                           "plan_sha256": plan.digest(), "n_baseline": len(base), "n_candidate": len(cand), "excluded": [],
                           "metrics": [], "synthetic": None, "counts_as_evidence": False}
    if check_evaluator and not status["frozen"]:
        out["reasons"].append("the evaluator is not frozen: its hash differs from evaluator.lock.json (or there is no lock). "
                              "Re-freeze in git with a reason before comparing candidates.")
        return out
    if not base or not cand:
        out["reasons"].append("need runs on both sides")
        return out
    invalid = [f"{s} attempt {r.attempt_id}: integrity INVALID ({'; '.join(r.problems[:2]) or 'no detail'})"
               for s, rs in (("baseline", base), ("candidate", cand)) for r in rs if not r.valid]
    ident, all_synth = _identity_findings(base, cand)
    out["synthetic"] = all_synth
    if invalid or ident:
        out["reasons"] = invalid + ident
        return out
    # assisted runs leave the unattended set; they are listed, never silently dropped
    kept_b = [r for r in base if r.assisted is False]
    kept_c = [r for r in cand if r.assisted is False]
    out["excluded"] = [f"{s} attempt {r.attempt_id}: " + ("assisted" if r.assisted else "assistance undeclared")
                       for s, rs in (("baseline", base), ("candidate", cand)) for r in rs if r.assisted is not False]
    inconc = [f"{s} attempt {r.attempt_id}: integrity inconclusive" for s, rs in (("baseline", kept_b), ("candidate", kept_c))
              for r in rs if not r.conclusive]
    if inconc:
        out["reasons"] = inconc
        out["verdict"] = "INCONCLUSIVE"
        return out
    if not kept_b or not kept_c:
        out.update(verdict="INCONCLUSIVE", reasons=["no unattended run left on one side after excluding assisted runs"])
        return out
    rows = [_metric_verdict(plan.primary, kept_b, kept_c, plan)] + [_metric_verdict(g, kept_b, kept_c, plan) for g in plan.guards]
    out["metrics"] = rows
    out["n_baseline"], out["n_candidate"] = len(kept_b), len(kept_c)
    vs = [r["verdict"] for r in rows]
    if "INFERIOR" in vs:
        verdict = "INFERIOR"
        out["reasons"] = [f"{r['metric']}: worse than the margin with confidence" for r in rows if r["verdict"] == "INFERIOR"]
    elif "INCONCLUSIVE" in vs:
        verdict = "INCONCLUSIVE"
        out["reasons"] = [f"{r['metric']}: {r.get('reason', 'inconclusive')}" for r in rows if r["verdict"] == "INCONCLUSIVE"]
    elif rows[0]["verdict"] == "SUPERIOR":
        verdict = "SUPERIOR"
    else:
        verdict = "NON_INFERIOR"
    out["verdict"] = verdict
    out["counts_as_evidence"] = not all_synth
    if all_synth:
        out["reasons"].append("synthetic inputs: the verdict reflects the fixture model only and is never gameplay evidence")
    return out


def summary_from_analysis(a: Mapping[str, Any]) -> RunSummary:
    """A Deadmines analysis (``deadmines.analyze_capture``) as a RunSummary."""
    ident = a.get("identity_summary") or {}
    gm, human = ident.get("gm_intervention"), ident.get("human_intervention")
    assisted = None if gm is None or human is None else bool(gm or human)
    return RunSummary(attempt_id=ident.get("attempt_id"), build_revision=ident.get("build_revision"), config_hash=ident.get("config_hash"),
                      provenance="synthetic" if a.get("synthetic") else "live", metrics=dict(a.get("metrics") or {}),
                      valid=a.get("validity") != "invalid", conclusive=a.get("validity") == "valid", assisted=assisted,
                      problems=list(a.get("problems") or []))
