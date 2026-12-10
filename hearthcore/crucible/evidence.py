"""Evidence bundles: a directory of files plus a manifest with SHA-256 hashes."""
from __future__ import annotations

import hashlib
import json
import platform
import re
import sys
from pathlib import Path
from typing import Any

from . import BUNDLE_VERSION, OUTCOMES
from .spec import canonical_json
from .verdict import evaluator_sha256, read_lock

SECRET_RE = re.compile(r"(-----BEGIN [A-Z ]*PRIVATE KEY-----|(?i:password|passwd|secret|api[_-]?key|token)\s*[:=]\s*[\"']?[A-Za-z0-9_\-/+]{8,})")
REQUIRED_FILES = ("manifest.json", "scenario.json", "events.jsonl", "metrics.json", "tests.json", "environment.json")


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def write_bundle(result: dict[str, Any], scenario: dict[str, Any], out_root: str | Path, *,
                 external_tests: list[dict] | None = None, generated_at: str = "1970-01-01T00:00:00Z") -> Path:
    """Write the bundle under ``out_root/<dir_template>``. Refuses unsafe templates and secret-like content."""
    rel = scenario["artifacts"]["dir_template"].format(scenario_id=result["scenario_id"], run_id=result["run_id"])
    root = Path(out_root).resolve()
    d = (root / rel).resolve()
    if root not in d.parents and d != root:
        raise ValueError("artifact directory escapes output root")
    d.mkdir(parents=True, exist_ok=True)
    events = [dict(e, point=p["point"]) for p in result["points"] for e in p["events"]]
    files: dict[str, bytes] = {
        "scenario.json": (canonical_json(scenario) + "\n").encode(),
        "events.jsonl": ("".join(canonical_json(e) + "\n" for e in events)).encode(),
        "metrics.json": (canonical_json([{"point": p["point"], "metrics": p["metrics"],
                                          "benchmark_artifact": p["benchmark_artifact"]} for p in result["points"]]) + "\n").encode(),
        "tests.json": (canonical_json({
            "points": [{"point": p["point"], "expected": p["expected"], "invariants": p["invariants"]} for p in result["points"]],
            "external": external_tests or []}) + "\n").encode(),
        "environment.json": (canonical_json({"python": sys.version.split()[0], "platform": platform.platform(),
                                             "executor": result["executor"], "synthetic": result["synthetic"]}) + "\n").encode(),
    }
    if any(p.get("telemetry") for p in result["points"]):
        files["telemetry.json"] = (canonical_json([{"point": p["point"], "report": p.get("telemetry"), "counters": p.get("counters", []),
                                                   "capture_meta": p.get("capture_meta", {})} for p in result["points"]]) + "\n").encode()
    for name, data in files.items():
        if SECRET_RE.search(data.decode("utf-8", "replace")):
            raise ValueError(f"secret-like content refused in {name}")
    manifest = {
        "bundle_version": BUNDLE_VERSION, "generated_at": generated_at,
        "run_id": result["run_id"], "scenario_id": result["scenario_id"],
        "scenario_sha256": result["scenario_sha256"], "executor": result["executor"],
        "synthetic": result["synthetic"], "banner": result["banner"], "build": result["build"],
        "seed": result["seed"], "classification": result["classification"], "reasons": result["reasons"],
        # frozen-evaluator hash: the code and predeclared spec that produced and will judge this bundle (see verdict.py)
        "evaluator_sha256": evaluator_sha256(),
        "files": {n: _sha(b) for n, b in files.items()},
    }
    files["manifest.json"] = (canonical_json(manifest) + "\n").encode()
    for name, data in files.items():
        (d / name).write_bytes(data)
    return d


def validate_bundle(path: str | Path) -> list[str]:
    """Return errors. Checks schema, hashes, scenario digest and classification vocabulary."""
    d = Path(path)
    errs: list[str] = []
    for f in REQUIRED_FILES:
        if not (d / f).is_file():
            errs.append(f"missing file: {f}")
    if errs:
        return errs
    try:
        m = json.loads((d / "manifest.json").read_text())
    except json.JSONDecodeError as exc:
        return [f"manifest unreadable: {exc}"]
    if m.get("bundle_version") != BUNDLE_VERSION:
        errs.append("unsupported bundle_version")
    if m.get("classification") not in OUTCOMES:
        errs.append("invalid classification")
    if m.get("synthetic") is True and "SYNTHETIC" not in str(m.get("banner")):
        errs.append("synthetic bundle lacks SYNTHETIC banner")
    ev = m.get("evaluator_sha256")
    if not (isinstance(ev, str) and len(ev) == 64):
        errs.append("manifest records no evaluator_sha256: the bundle cannot be tied to a frozen evaluator")
    else:
        lock = read_lock()
        if lock is None:
            errs.append("no evaluator.lock.json: the evaluator is not frozen")
        elif lock.get("sha256") != ev:
            errs.append("evaluator_sha256 differs from the frozen evaluator: the bundle was produced by other code or another predeclared spec")
    for name, h in (m.get("files") or {}).items():
        p = d / name
        if not p.is_file():
            errs.append(f"listed file missing: {name}")
        elif _sha(p.read_bytes()) != h:
            errs.append(f"hash mismatch: {name}")
    extra = {p.name for p in d.iterdir()} - set(m.get("files", {})) - {"manifest.json"}
    if extra:
        errs.append(f"unlisted files: {sorted(extra)}")
    try:
        sc = json.loads((d / "scenario.json").read_text())
        from .spec import scenario_sha256
        if scenario_sha256(sc) != m.get("scenario_sha256"):
            errs.append("scenario digest mismatch")
    except json.JSONDecodeError:
        errs.append("scenario.json unreadable")
    return errs
