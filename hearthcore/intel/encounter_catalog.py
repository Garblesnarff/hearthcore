"""Catalog of upstream mod-playerbots dungeon/raid strategies joined with Hearthcore's dungeon catalog.

Read-only text scan of a mod-playerbots source tree (untrusted data). Heuristic parts are labelled
HEURISTIC in the output: primitive tagging is by class-name keywords, not by reading behaviour.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

# HEURISTIC keyword -> encounter primitive. First match wins per class name; one class may tag several.
PRIMITIVE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "avoid_area": ("moveaway", "avoid", "escape", "dodge", "outof", "stayaway", "leave", "clearhazard", "kite"),
    "interrupt_cast": ("interrupt", "spellsteal", "spellreflection", "counterspell", "stopcast"),
    "spread": ("spread",),
    "stack": ("stack", "movetostack"),
    "switch_target": ("focus", "marktarget", "marktkill", "assigntarget", "assigndps", "attackassigned", "killtarget",
                      "attackchannelers", "targetpriority"),
    "prioritize_adds": ("adds", "spawns", "tentacle", "assignaddtanks", "destroyshadowy", "killpowerspark"),
    "protect_vulnerable": ("soak", "protect", "cure", "cleanse", "removeimpaling", "breakfatal", "dispel", "heal"),
    "threat_transition": ("taunt", "swaptanks", "newmaintank", "misdirect", "dropthreat", "droppemperorthreat",
                          "acceptnewmaintank", "tankspickup", "threat"),
    "stop_damage": ("stopattack", "stopattacking", "stopwand", "holdpullspot", "wait", "stopdps", "managedpstimer"),
    "behind_cover": ("pillar", "underpillar", "understatue", "behind", "corner", "hideb", "grate"),
    "positioning": ("position", "assignspot", "movetoassigned", "movetostart", "rotate", "spot", "platform", "side"),
}

_CLASS = re.compile(r"\bclass\s+([A-Za-z0-9_]+)\s*:\s*(?:public\s+)?([A-Za-z0-9_:]+)")
_CASE = re.compile(r'case\s+(\d+)\s*:\s*strategyName\s*=\s*"([^"]+)"\s*;\s*(?://\s*(.*))?')
_NAME = re.compile(r'getName\(\)\s*override\s*\{\s*return\s*"([^"]+)"')


def parse_instance_map(player_bot_ai_cpp: Path) -> dict[int, dict[str, str]]:
    """map_id -> {strategy, comment} from ``PlayerbotAI::ApplyInstanceStrategies``."""
    text = player_bot_ai_cpp.read_text(encoding="utf-8", errors="replace")
    out: dict[int, dict[str, str]] = {}
    for m in _CASE.finditer(text):
        out[int(m.group(1))] = {"strategy": m.group(2), "comment": (m.group(3) or "").strip(),
                                "line": text.count("\n", 0, m.start()) + 1}
    return out


def _class_names(paths: list[Path]) -> list[str]:
    """Class names declared in the given files (``class X : public Y``)."""
    names: list[str] = []
    for p in paths:
        names.extend(m.group(1) for m in _CLASS.finditer(p.read_text(encoding="utf-8", errors="replace")))
    return names


def tag_primitives(names: list[str]) -> dict[str, list[str]]:
    tags: dict[str, list[str]] = {k: [] for k in PRIMITIVE_KEYWORDS}
    for n in names:
        low = n.lower()
        for prim, kws in PRIMITIVE_KEYWORDS.items():
            if any(k in low for k in kws):
                tags[prim].append(n)
    return {k: sorted(set(v)) for k, v in tags.items() if v}


def scan_strategy_dir(d: Path) -> dict[str, Any]:
    cpp = sorted(d.rglob("*.cpp"))
    hdr = sorted(d.rglob("*.h"))
    strategy_names = sorted({m.group(1) for h in hdr for m in _NAME.finditer(h.read_text(encoding="utf-8", errors="replace"))})
    cls = _class_names(hdr + cpp)
    actions = [c for c in cls if c.endswith("Action")]
    triggers = [c for c in cls if c.endswith("Trigger")]
    mults = [c for c in cls if c.endswith("Multiplier")]
    lines = sum(len(p.read_text(encoding="utf-8", errors="replace").splitlines()) for p in cpp)
    return {
        "dir": d.name, "strategy_names": strategy_names, "cpp_lines": lines,
        "actions": len(set(actions)), "triggers": len(set(triggers)), "multipliers": len(set(mults)),
        "primitives_heuristic": tag_primitives(sorted(set(actions + mults))),
    }


def build_catalog(mpb_src: Path, hearthcore_catalog: Any | None = None, upstream_rev: str = "unknown") -> dict[str, Any]:
    pbai = mpb_src / "Bot" / "PlayerbotAI.cpp"
    inst_map = parse_instance_map(pbai)
    by_strategy: dict[str, dict[str, Any]] = {}
    for kind in ("Dungeon", "Raid"):
        base = mpb_src / "Ai" / kind
        if not base.is_dir():
            continue
        for d in sorted(p for p in base.iterdir() if p.is_dir()):
            info = scan_strategy_dir(d)
            info["kind"] = kind.lower()
            for n in info["strategy_names"]:
                by_strategy[n] = info
    rows = []
    for map_id, meta in sorted(inst_map.items()):
        info = by_strategy.get(meta["strategy"])
        rows.append({
            "map_id": map_id, "strategy": meta["strategy"], "name": meta["comment"], "source_line": meta["line"],
            "kind": info["kind"] if info else "unknown",
            "dir": info["dir"] if info else None,
            "cpp_lines": info["cpp_lines"] if info else 0,
            "actions": info["actions"] if info else 0,
            "triggers": info["triggers"] if info else 0,
            "multipliers": info["multipliers"] if info else 0,
            "primitives_heuristic": info["primitives_heuristic"] if info else {},
        })
    hc_rows = []
    if hearthcore_catalog is not None:
        for spec in hearthcore_catalog:
            hc_rows.append({
                "dungeon_id": spec.dungeon_id, "name": spec.name, "map_id": spec.map_id,
                "difficulty": spec.difficulty, "supported": spec.supported,
                "recommended": [spec.recommended_min, spec.recommended_max], "raid_stage_min": spec.raid_stage_min,
                "upstream_strategy": inst_map.get(spec.map_id, {}).get("strategy"),
            })
    uncovered = sorted({r["name"] for r in hc_rows if r["supported"] and not r["upstream_strategy"]})
    covered = sorted({r["name"] for r in hc_rows if r["supported"] and r["upstream_strategy"]})
    return {
        "intel_catalog_version": 1, "upstream_rev": upstream_rev,
        "upstream_instance_strategies": rows, "hearthcore_dungeons": hc_rows,
        "hearthcore_supported_with_upstream_strategy": covered,
        "hearthcore_supported_without_upstream_strategy": uncovered,
        "notes": ["primitives_heuristic is keyword tagging of class names, not behaviour verification"],
    }


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print("usage: python -m hearthcore.intel.encounter_catalog <mod-playerbots/src> [rev]", file=sys.stderr)
        return 2
    from hearthcore import dungeons
    cat = build_catalog(Path(argv[0]), dungeons.DUNGEON_CATALOG, argv[1] if len(argv) > 1 else "unknown")
    print(json.dumps(cat, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
