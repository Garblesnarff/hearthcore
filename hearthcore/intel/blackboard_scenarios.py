"""Generator for 4 native-only Crucible scenarios that A/B the party tactical blackboard.

DEFINITION ONLY. NOT EXECUTED. Each scenario is run twice by a future harness: once with
AiPlayerbot.Companion.Blackboard.Enable=0 (baseline) and once with =1. The asserted events are
proposed in docs/intel/COMPETENCE_EVENTS.md and do not exist in the stock server. The blackboard
header is not wired into any server module yet, so these scenarios are UNVERIFIED.
"""
from __future__ import annotations

import json
from pathlib import Path

from hearthcore.intel import competence

CONFIG_KEY = "AiPlayerbot.Companion.Blackboard.Enable"

# (id, title, description, outcomes, invariants, extra metrics)
SPECS = [
    ("bb-interrupt-dedup", "Blackboard: one interrupter per dangerous cast",
     "Scripted boss casts an interruptible spell every 12 s. Baseline risk: several bots interrupt at once or none do. Expected: exactly one interrupt per cast, none wasted.",
     [("ev_interrupt", "interrupt_cast", 5, None)],
     [{"id": "no_double_interrupt", "type": "event_max_count", "event": "interrupt_duplicate", "max": 0},
      {"id": "no_missed_cast", "type": "event_max_count", "event": "dangerous_cast_completed", "max": 0}]),
    ("bb-heal-triage", "Blackboard: healer triage under spike damage",
     "Two healers, tank plus two injured allies on a fixed damage curve. Expected: healers split targets and do not both heal the same ally at once.",
     [("ev_heal", "heal_cast", 10, None), ("ev_heal_tank", "heal_cast_on_tank", 3, None)],
     [{"id": "no_idle_with_injured", "type": "event_absent", "event": "healer_idle_with_injured_ally"},
      {"id": "no_double_heal_same_target", "type": "event_max_count", "event": "heal_duplicate_target", "max": 2}]),
    ("bb-focus-fire", "Blackboard: shared kill order and damage stop",
     "Three mobs, one marked primary. Expected: all damage dealers pick the primary target and stop damage on a target that is nearly dead.",
     [("ev_focus", "target_switch_to_marked_kill_target", 3, 15)],
     [{"id": "no_overkill_waste", "type": "event_max_count", "event": "overkill_cast", "max": 4},
      {"id": "no_dps_stall", "type": "event_absent", "event": "dps_stalled"}]),
    ("bb-hazard-spread", "Blackboard: ground hazard and spread",
     "Boss places a ground hazard under the group every 20 s and requires 8-yard spread. Expected: bots leave the hazard before it hits and keep spread.",
     [("ev_hazard_exit", "hazard_exited_before_hit", 3, None)],
     [{"id": "no_hazard_damage", "type": "event_max_count", "event": "hazard_damage_taken", "max": 1},
      {"id": "no_stack_damage", "type": "event_max_count", "event": "spread_violation", "max": 2}]),
]

METRICS = [{"name": "tick_p99_ms", "max": 45.0, "required": True},
           {"name": "mem_avail_mib_min", "min": 512.0, "required": True}]


def build(i: int, spec: tuple, enabled: bool) -> dict:
    sid, title, desc, outs, invs = spec
    base = competence.build(0, competence.SPECS[0])  # reuse safe skeleton
    chars = [{"name": "Synth-Tank", "class": "warrior", "spec": "protection", "level": 80, "role": "tank", "synthetic": True},
             {"name": "Synth-Healer", "class": "priest", "level": 80, "role": "healer", "synthetic": True},
             {"name": "Synth-Healer2", "class": "druid", "level": 80, "role": "healer", "synthetic": True},
             {"name": "Synth-Dps1", "class": "mage", "level": 80, "role": "ranged", "synthetic": True},
             {"name": "Synth-Dps2", "class": "rogue", "level": 80, "role": "melee", "synthetic": True}]
    expected = []
    for oid, ev, mn, within in outs:
        o = {"id": oid, "event": ev, "min_count": mn}
        if within:
            o["within_sec"] = within
        expected.append(o)
    arm = "on" if enabled else "off"
    s = dict(base)
    s.update({
        "scenario_id": f"{sid}-{arm}",
        "title": f"{title} ({arm})",
        "description": desc + f" Arm: blackboard {arm}. DEFINITION ONLY, NOT EXECUTED. NATIVE-ONLY; asserted events are proposed in docs/intel/COMPETENCE_EVENTS.md; blackboard is not wired into the server yet. UNVERIFIED.",
        "initial_state": {"characters": chars},
        "participants": [{"character": c["name"], "role": c["role"]} for c in chars],
        "seed": 6100 + i,
        "expected_outcomes": expected,
        "invariants": invs + [{"id": "no_party_wipe", "type": "event_absent", "event": "party_wipe"}],
        "metrics": list(METRICS),
    })
    s["requires"] = dict(base["requires"], config={CONFIG_KEY: "1" if enabled else "0"})
    s["safety"] = dict(base["safety"], max_bots=5)
    return s


def build_all() -> list[dict]:
    return [build(i, spec, en) for i, spec in enumerate(SPECS) for en in (False, True)]


def write(out_dir: str | Path) -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for s in build_all():
        p = out / f"{s['scenario_id']}.json"
        p.write_text(json.dumps(s, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        paths.append(p)
    return paths


if __name__ == "__main__":
    import sys
    for p in write(sys.argv[1] if len(sys.argv) > 1 else "experiments/competence"):
        print(p)
