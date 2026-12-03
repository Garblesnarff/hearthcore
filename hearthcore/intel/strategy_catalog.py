"""Extract trigger -> action priority tables from mod-playerbots strategy sources.

Read-only text parsing (regex). Output is evidence for docs/intel; every row carries file:line.
This does not understand C++ fully. Rows it cannot parse are reported in ``unparsed``.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

PRIORITY_CONSTANTS = {
    "ACTION_IDLE": 0.0, "ACTION_BG": 1.0, "ACTION_DEFAULT": 5.0, "ACTION_NORMAL": 10.0,
    "ACTION_HIGH": 20.0, "ACTION_MOVE": 30.0, "ACTION_INTERRUPT": 40.0, "ACTION_DISPEL": 50.0,
    "ACTION_RAID": 60.0, "ACTION_LIGHT_HEAL": 10.0, "ACTION_MEDIUM_HEAL": 20.0,
    "ACTION_CRITICAL_HEAL": 30.0, "ACTION_EMERGENCY": 90.0, "ACTION_PASSTHROUGH": 100.0,
}

_NEXT = re.compile(r'NextAction\(\s*"([^"]+)"\s*(?:,\s*([^)]+?))?\s*\)')
_TRIG = re.compile(r'new\s+TriggerNode\(\s*"([^"]+)"', re.S)
_DEFAULTS = re.compile(r"getDefaultActions\s*\(\s*\)\s*\{(.*?)\n\}", re.S)


def eval_priority(expr: str | None) -> float | None:
    """Evaluate ``ACTION_HIGH + 7`` or ``28.0f`` style priority expressions. None when unknown."""
    if expr is None:
        return None
    text = expr.strip().replace("f", "") if re.fullmatch(r"[0-9.]+f", expr.strip()) else expr.strip()
    total = 0.0
    sign = 1.0
    for tok in re.findall(r"[+-]|[A-Za-z_][A-Za-z_0-9]*|[0-9]+\.?[0-9]*f?", text):
        if tok == "+":
            sign = 1.0
        elif tok == "-":
            sign = -1.0
        elif tok in PRIORITY_CONSTANTS:
            total += sign * PRIORITY_CONSTANTS[tok]
            sign = 1.0
        elif re.fullmatch(r"[0-9]+\.?[0-9]*f?", tok):
            total += sign * float(tok.rstrip("f"))
            sign = 1.0
        else:
            return None
    return total


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def extract_file(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    triggers: list[dict[str, Any]] = []
    unparsed: list[int] = []
    matches = list(_TRIG.finditer(text))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        block = text[m.end():end]
        # stop at the end of the enclosing function so later code is not attributed to this trigger
        cut = re.search(r"\n\}\s*\n", block)
        if cut:
            block = block[:cut.start()]
        actions = []
        for a in _NEXT.finditer(block):
            actions.append({"action": a.group(1), "expr": (a.group(2) or "").strip() or None,
                            "priority": eval_priority(a.group(2))})
        if not actions:
            unparsed.append(_line_of(text, m.start()))
        triggers.append({"trigger": m.group(1), "line": _line_of(text, m.start()), "actions": actions})
    defaults = []
    d = _DEFAULTS.search(text)
    if d:
        base = d.start(1)
        for a in _NEXT.finditer(d.group(1)):
            defaults.append({"action": a.group(1), "expr": (a.group(2) or "").strip() or None,
                             "priority": eval_priority(a.group(2)), "line": _line_of(text, base + a.start())})
    return {"file": str(path), "default_actions": defaults, "triggers": triggers, "unparsed_lines": unparsed}


def extract_tree(root: Path, rel_files: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"root": str(root), "files": {}}
    for rel in rel_files:
        p = root / rel
        if p.is_file():
            res = extract_file(p)
            res["file"] = rel
            out["files"][rel] = res
        else:
            out["files"][rel] = {"file": rel, "missing": True}
    return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2:
        print("usage: python -m hearthcore.intel.strategy_catalog <src_root> <rel_file> [...]", file=sys.stderr)
        return 2
    print(json.dumps(extract_tree(Path(argv[0]), argv[1:]), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
