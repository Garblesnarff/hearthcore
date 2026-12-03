"""Program definition (research/programs/<name>/program.json) and the lock record that freezes it."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

REQUIRED = ("program", "schema", "component", "include_dir", "editable", "protected", "evaluator_files",
            "evaluator_code_glob", "dev_workloads", "holdout", "equivalence", "gate", "budgets")
GATE_KEYS = ("min_gain", "blocks", "alpha", "regress_tol", "noise_cap", "bootstrap_iters", "min_mutants_applied")
BUDGET_KEYS = ("max_experiments", "wall_clock_s", "per_experiment_timeout_s", "cpu_core", "nice", "bench_timeout_s",
               "compile_timeout_s")


class ProgramError(Exception):
    pass


@dataclass(frozen=True)
class Program:
    raw: Dict[str, Any]

    @property
    def name(self) -> str: return self.raw["program"]
    @property
    def component(self) -> str: return self.raw["component"]
    @property
    def include_dir(self) -> str: return self.raw["include_dir"]
    @property
    def editable(self) -> List[str]: return list(self.raw["editable"])
    @property
    def protected(self) -> List[str]: return list(self.raw["protected"])
    @property
    def gate(self) -> Dict[str, Any]: return self.raw["gate"]
    @property
    def budgets(self) -> Dict[str, Any]: return self.raw["budgets"]
    @property
    def dev_workloads(self) -> List[Dict[str, Any]]: return list(self.raw["dev_workloads"])


def parse_program(text: str) -> Program:
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ProgramError(f"program.json is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ProgramError("program.json must be an object")
    for k in REQUIRED:
        if k not in raw:
            raise ProgramError(f"program.json lacks '{k}'")
    for k in GATE_KEYS:
        if k not in raw["gate"]:
            raise ProgramError(f"gate lacks '{k}'")
    for k in BUDGET_KEYS:
        if k not in raw["budgets"]:
            raise ProgramError(f"budgets lacks '{k}'")
    g, b = raw["gate"], raw["budgets"]
    if not (0 < g["min_gain"] < 0.5) or g["blocks"] < 6 or not (0 < g["alpha"] < 0.5):
        raise ProgramError("gate values out of range (min_gain 0..0.5, blocks >= 6, alpha 0..0.5)")
    if b["max_experiments"] < 1 or b["wall_clock_s"] < 1 or b["per_experiment_timeout_s"] < 1:
        raise ProgramError("budgets must be positive")
    if not raw["editable"] or raw["component"] not in raw["editable"]:
        raise ProgramError("editable must contain the component")
    if len(raw["editable"]) != 1:
        raise ProgramError("exactly one editable file is allowed")
    ids = [w["id"] for w in raw["dev_workloads"]]
    if len(ids) != len(set(ids)) or not ids:
        raise ProgramError("dev workload ids must be unique and non-empty")
    return Program(raw)
