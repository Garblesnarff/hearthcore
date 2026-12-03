"""Versioned experiment specification: loading and strict validation (stdlib only)."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import SPEC_VERSION
from .telemetry import CAPABILITIES, GAMEPLAY_METRICS

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,63}$")
INVARIANT_TYPES = {"event_absent", "event_max_count", "event_order", "field_sum_max", "field_unique"}


def _check_window(w, where: str, errs: list[str]) -> None:
    if w is None:
        return
    if not (isinstance(w, dict) and isinstance(w.get("start_mark"), str) and set(w) <= {"start_mark", "end_mark"}
            and isinstance(w.get("end_mark", ""), str)):
        errs.append(f"{where}.window must be {{start_mark, end_mark?}} (marks come from `.companion telemetry mark`)")
ROLES = {"tank", "healer", "damage", "ranged", "melee", "crafter", "requester", "gatherer", "quester", "load"}
CATEGORIES = {"dungeon", "combat", "economy", "quest", "performance"}
TIMEOUT_CLASSES = {"aborted", "legitimate_gameplay_failure"}
# Metric names must exist in hearthcore.benchmark artifacts ("metrics") or workload block.
KNOWN_METRICS = {
    "tick_p50_ms", "tick_p95_ms", "tick_p99_ms", "tick_max_ms", "worldserver_rss_mib_mean",
    "worldserver_pss_mib_mean", "worldserver_cpu_pct_mean", "mem_avail_mib_min", "swap_delta_mib",
    "sql_query_ms_mean",
}
PERF_METRICS = frozenset(KNOWN_METRICS)  # cost metrics from hearthcore.benchmark
KNOWN_METRICS = KNOWN_METRICS | set(GAMEPLAY_METRICS)  # plus gameplay metrics derived from native telemetry
LOWER_IS_BETTER = {m: True for m in KNOWN_METRICS}
LOWER_IS_BETTER["mem_avail_mib_min"] = False
for _m, _dir in GAMEPLAY_METRICS.items():
    LOWER_IS_BETTER[_m] = _dir != "higher"
REPORT_ONLY_METRICS = frozenset(m for m, d in GAMEPLAY_METRICS.items() if d == "report")
NATIVE_EVENTS = set(CAPABILITIES) | {"pull_without_healer"}  # the last one is derived from tank_pull


class SpecError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def scenario_sha256(scenario: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(scenario).encode("utf-8")).hexdigest()


def _need(d: dict, key: str, typ, errs: list[str], where: str):
    if key not in d:
        errs.append(f"{where}: missing '{key}'")
        return None
    if not isinstance(d[key], typ) or isinstance(d[key], bool) and typ is not bool:
        errs.append(f"{where}.{key}: expected {typ.__name__ if isinstance(typ, type) else typ}")
        return None
    return d[key]


def validate_scenario(s: Any) -> list[str]:
    """Return a list of human-readable errors. Empty list means valid."""
    errs: list[str] = []
    if not isinstance(s, dict):
        return ["scenario must be an object"]
    if s.get("spec_version") != SPEC_VERSION:
        errs.append(f"spec_version must be {SPEC_VERSION}")
    sid = s.get("scenario_id")
    if not isinstance(sid, str) or not ID_RE.match(sid):
        errs.append("scenario_id must match " + ID_RE.pattern)
    if s.get("category") not in CATEGORIES:
        errs.append(f"category must be one of {sorted(CATEGORIES)}")
    _need(s, "title", str, errs, "scenario")

    req = _need(s, "requires", dict, errs, "scenario")
    if req is not None:
        rev = req.get("server_revision")
        if not isinstance(rev, dict) or not {"hearthcore", "core", "mod_playerbots"} <= set(rev):
            errs.append("requires.server_revision needs hearthcore, core, mod_playerbots ('any' or a sha)")
        if not isinstance(req.get("game_data"), list):
            errs.append("requires.game_data must be a list (maps, vmaps, mmaps, dbc, ...)")
        if not isinstance(req.get("config"), dict):
            errs.append("requires.config must be an object")
        envs = req.get("environments")
        if not (isinstance(envs, list) and envs and set(envs) <= {"synthetic", "native"}):
            errs.append("requires.environments must be a non-empty subset of ['synthetic','native']")

    st = _need(s, "initial_state", dict, errs, "scenario")
    chars = (st or {}).get("characters")
    if not isinstance(chars, list) or not chars:
        errs.append("initial_state.characters must be a non-empty list")
        chars = []
    names = set()
    for i, c in enumerate(chars):
        if not isinstance(c, dict) or not isinstance(c.get("name"), str):
            errs.append(f"initial_state.characters[{i}] needs name")
            continue
        names.add(c["name"])
        if not isinstance(c.get("level"), int) or not 1 <= c["level"] <= 80:
            errs.append(f"character {c['name']}: level must be 1..80")
        if c.get("synthetic") is not True and c.get("kind") != "live_character_forbidden":
            pass  # real names are never required; safety block below forbids live characters

    parts = s.get("participants")
    if not isinstance(parts, list) or not parts:
        errs.append("participants must be a non-empty list")
        parts = []
    for i, p in enumerate(parts):
        if not isinstance(p, dict) or p.get("role") not in ROLES:
            errs.append(f"participants[{i}]: role must be one of {sorted(ROLES)}")
        elif names and p.get("character") not in names:
            errs.append(f"participants[{i}]: character '{p.get('character')}' not in initial_state")

    pre = s.get("preconditions")
    if not isinstance(pre, list):
        errs.append("preconditions must be a list")
    else:
        for i, p in enumerate(pre):
            if not (isinstance(p, dict) and isinstance(p.get("id"), str) and isinstance(p.get("description"), str)):
                errs.append(f"preconditions[{i}] needs id and description")

    if not (isinstance(s.get("seed"), int) and not isinstance(s.get("seed"), bool)):
        errs.append("seed must be an integer")
    md = s.get("max_duration_sec")
    if not (isinstance(md, (int, float)) and not isinstance(md, bool) and 0 < md <= 6 * 3600):
        errs.append("max_duration_sec must be in (0, 21600]")

    outs = s.get("expected_outcomes")
    if not isinstance(outs, list) or not outs:
        errs.append("expected_outcomes must be a non-empty list")
    else:
        for i, o in enumerate(outs):
            if not (isinstance(o, dict) and isinstance(o.get("id"), str) and isinstance(o.get("event"), str)):
                errs.append(f"expected_outcomes[{i}] needs id and event")
                continue
            _check_window(o.get("window"), f"expected_outcomes[{i}]", errs)
            if not isinstance(o.get("min_count", 1), int) or o.get("min_count", 1) < 1:
                errs.append(f"expected_outcomes[{i}].min_count must be >= 1")
            w = o.get("within_sec")
            if w is not None and not (isinstance(w, (int, float)) and 0 < w <= (md or 0)):
                errs.append(f"expected_outcomes[{i}].within_sec must be in (0, max_duration_sec]")

    invs = s.get("invariants")
    if not isinstance(invs, list) or not invs:
        errs.append("invariants must be a non-empty list")
    else:
        for i, v in enumerate(invs):
            if not (isinstance(v, dict) and isinstance(v.get("id"), str) and v.get("type") in INVARIANT_TYPES):
                errs.append(f"invariants[{i}] needs id and type in {sorted(INVARIANT_TYPES)}")
                continue
            t = v["type"]
            _check_window(v.get("window"), f"invariants[{i}]", errs)
            need = {"event_absent": ["event"], "event_max_count": ["event", "max"], "event_order": ["before", "after"],
                    "field_sum_max": ["event", "field", "max_field"], "field_unique": ["event", "field"]}[t]
            for k in need:
                if k not in v:
                    errs.append(f"invariants[{i}] ({t}) missing '{k}'")

    ecs = s.get("expected_counters")
    if ecs is not None:
        if not isinstance(ecs, list) or not all(
                isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("key"), str)
                and isinstance(c.get("min_total"), int) and not isinstance(c.get("min_total"), bool) and c["min_total"] >= 1
                for c in ecs):
            errs.append("expected_counters must be a list of {id, key, min_total>=1}")
    mets = s.get("metrics")
    if not isinstance(mets, list):
        errs.append("metrics must be a list")
    else:
        for i, m in enumerate(mets):
            if not (isinstance(m, dict) and m.get("name") in KNOWN_METRICS):
                errs.append(f"metrics[{i}].name must be one of {sorted(KNOWN_METRICS)}")
                continue
            if "max" not in m and "min" not in m and not m.get("report_only"):
                errs.append(f"metrics[{i}] needs max, min or report_only")
            if not isinstance(m.get("required", True), bool):
                errs.append(f"metrics[{i}].required must be boolean")

    safety = _need(s, "safety", dict, errs, "scenario")
    if safety is not None:
        for k in ("production_access", "live_characters", "paid_api"):
            if safety.get(k) is not False:
                errs.append(f"safety.{k} must be false")
        if safety.get("network") != "none":
            errs.append("safety.network must be 'none'")
        if not isinstance(safety.get("max_bots"), int) or not 1 <= safety["max_bots"] <= 2000:
            errs.append("safety.max_bots must be 1..2000")

    art = _need(s, "artifacts", dict, errs, "scenario")
    if art is not None:
        d = art.get("dir_template")
        if not isinstance(d, str) or d.startswith("/") or ".." in d.split("/") or "{scenario_id}" not in d:
            errs.append("artifacts.dir_template must be relative, contain {scenario_id}, and not contain '..'")

    cl = s.get("classification")
    if not (isinstance(cl, dict) and cl.get("on_timeout") in TIMEOUT_CLASSES):
        errs.append(f"classification.on_timeout must be one of {sorted(TIMEOUT_CLASSES)}")
    elif set(cl) - {"on_timeout", "notes"}:
        errs.append("classification has unknown keys")

    sw = s.get("sweep")
    if sw is not None:
        if not (isinstance(sw, dict) and isinstance(sw.get("values"), list) and sw["values"]
                and all(isinstance(v, int) and v > 0 for v in sw["values"]) and sw.get("param") == "bot_count"):
            errs.append("sweep must be {param:'bot_count', values:[positive ints]}")
        elif isinstance(safety, dict) and max(sw["values"]) > safety.get("max_bots", 0):
            errs.append("sweep value exceeds safety.max_bots")

    nat = s.get("native")
    if nat is not None:
        if not isinstance(nat, dict) or set(nat) - {"telemetry_required", "gm_setup", "config", "assertions_note"}:
            errs.append("native must be an object with telemetry_required, gm_setup, config, assertions_note")
        else:
            tr = nat.get("telemetry_required", [])
            if not (isinstance(tr, list) and all(isinstance(x, str) and x in NATIVE_EVENTS for x in tr)):
                errs.append(f"native.telemetry_required must list event names from {sorted(NATIVE_EVENTS)}")
            if not (isinstance(nat.get("gm_setup", []), list) and all(isinstance(x, str) for x in nat.get("gm_setup", []))):
                errs.append("native.gm_setup must be a list of strings")
            if not isinstance(nat.get("config", {}), dict):
                errs.append("native.config must be an object")
    syn = s.get("synthetic")
    if syn is not None and not isinstance(syn, dict):
        errs.append("synthetic must be an object when present")
    unknown = set(s) - {"spec_version", "scenario_id", "title", "category", "description", "requires", "initial_state",
                        "participants", "preconditions", "seed", "max_duration_sec", "expected_outcomes",
                        "invariants", "metrics", "safety", "artifacts", "classification", "sweep", "synthetic", "native", "expected_counters"}
    if unknown:
        errs.append(f"unknown top-level keys: {sorted(unknown)}")
    return errs


def load_scenario(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SpecError([f"{p}: cannot read scenario: {exc}"]) from exc
    errs = validate_scenario(data)
    if errs:
        raise SpecError([f"{p.name}: {e}" for e in errs])
    return data


def load_suite(directory: str | Path) -> list[dict[str, Any]]:
    out = [load_scenario(p) for p in sorted(Path(directory).glob("*.json"))]
    ids = [s["scenario_id"] for s in out]
    if len(ids) != len(set(ids)):
        raise SpecError(["duplicate scenario_id in suite"])
    return out


