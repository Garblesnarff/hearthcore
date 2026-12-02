"""Generator for the 10 native-only class-competence benchmark scenarios (Crucible spec_version 1).

Every scenario is NATIVE-ONLY (requires.environments == ["native"]) and carries no synthetic block:
the events it asserts on are the proposed competence events in docs/intel/COMPETENCE_EVENTS.md and
do not exist in the stock server. A scenario is therefore UNVERIFIED until the native
instrumentation lands and a native run is recorded. Do not treat generated files as results.
"""
from __future__ import annotations

import json
from pathlib import Path

SPEC_VERSION = 1

# (id, class, spec label, crucible role, support roles, outcomes, invariants, description)
SPECS = [
    ("tank-protection-warrior", "warrior", "protection", "tank",
     [("ev_threat_acquired", "tank_threat_acquired", 1, 10),
      ("ev_taunt", "taunt_cast", 1, None),
      ("ev_mitigation", "mitigation_cooldown_used", 1, None)],
     [{"id": "no_aggro_loss_on_healer", "type": "event_max_count", "event": "aggro_on_healer", "max": 0},
      {"id": "no_tank_idle_in_combat", "type": "event_absent", "event": "tank_idle_in_combat"}],
     "Protection warrior holds three mobs, taunts a mob that peels toward the healer, and uses a mitigation cooldown under load."),
    ("tank-protection-paladin", "paladin", "protection", "tank",
     [("ev_threat_acquired", "tank_threat_acquired", 1, 10),
      ("ev_taunt", "taunt_cast", 1, None),
      ("ev_mitigation", "mitigation_cooldown_used", 1, None)],
     [{"id": "no_aggro_loss_on_healer", "type": "event_max_count", "event": "aggro_on_healer", "max": 0},
      {"id": "no_tank_idle_in_combat", "type": "event_absent", "event": "tank_idle_in_combat"}],
     "Protection paladin holds three mobs; probes the taunt priority tie (taunt at 27.0 in the strategy table)."),
    ("tank-bear-druid", "druid", "feral-bear", "tank",
     [("ev_threat_acquired", "tank_threat_acquired", 1, 10),
      ("ev_taunt", "taunt_cast", 1, None),
      ("ev_mitigation", "mitigation_cooldown_used", 1, None)],
     [{"id": "no_aggro_loss_on_healer", "type": "event_max_count", "event": "aggro_on_healer", "max": 0},
      {"id": "no_tank_idle_in_combat", "type": "event_absent", "event": "tank_idle_in_combat"}],
     "Bear druid holds three mobs; probes raw-float priorities and form maintenance."),
    ("healer-holy-paladin", "paladin", "holy", "healer",
     [("ev_heal", "heal_cast", 5, None),
      ("ev_heal_tank", "heal_cast_on_tank", 3, None),
      ("ev_dispel", "dispel_cast", 1, None)],
     [{"id": "no_idle_with_injured", "type": "event_absent", "event": "healer_idle_with_injured_ally"},
      {"id": "no_dead_ally_unhealed_overheal_spam", "type": "event_max_count", "event": "overheal_cast", "max": 6}],
     "Holy paladin keeps tank and a damage-dealing ally alive through a scripted damage curve, and dispels a debuff."),
    ("healer-resto-druid", "druid", "restoration", "healer",
     [("ev_heal", "heal_cast", 5, None),
      ("ev_hot_applied", "hot_applied", 2, None),
      ("ev_heal_tank", "heal_cast_on_tank", 3, None)],
     [{"id": "no_idle_with_injured", "type": "event_absent", "event": "healer_idle_with_injured_ally"},
      {"id": "no_dead_ally_unhealed_overheal_spam", "type": "event_max_count", "event": "overheal_cast", "max": 6}],
     "Restoration druid applies HoTs ahead of damage and keeps the tank alive; checks mana is not exhausted early."),
    ("healer-resto-shaman", "shaman", "restoration", "healer",
     [("ev_heal", "heal_cast", 5, None),
      ("ev_chain_heal", "chain_heal_multi_target", 1, None),
      ("ev_heal_tank", "heal_cast_on_tank", 3, None)],
     [{"id": "no_idle_with_injured", "type": "event_absent", "event": "healer_idle_with_injured_ally"},
      {"id": "no_dead_ally_unhealed_overheal_spam", "type": "event_max_count", "event": "overheal_cast", "max": 6}],
     "Restoration shaman uses chain heal when several allies are hurt and single-target heals on the tank otherwise."),
    ("dps-frost-mage", "mage", "frost", "ranged",
     [("ev_damage", "damage_dealt", 10, None),
      ("ev_focus", "target_switch_to_marked_kill_target", 1, 15)],
     [{"id": "no_dead_zone_stall", "type": "event_absent", "event": "dps_stalled"},
      {"id": "no_pull_before_tank", "type": "event_max_count", "event": "dps_pulled_before_tank_threat", "max": 0}],
     "Frost mage follows the marked kill order and does not out-threat the tank in the opening seconds."),
    ("dps-beastmastery-hunter", "hunter", "beast-mastery", "ranged",
     [("ev_damage", "damage_dealt", 10, None),
      ("ev_pet_attack", "pet_attack", 1, None),
      ("ev_feign_or_disengage", "threat_drop_ability_used", 1, None)],
     [{"id": "no_dead_zone_stall", "type": "event_absent", "event": "dps_stalled"},
      {"id": "no_pull_before_tank", "type": "event_max_count", "event": "dps_pulled_before_tank_threat", "max": 0}],
     "Beast mastery hunter keeps pet and ranged damage active and drops threat when it holds aggro."),
    ("dps-elemental-shaman", "shaman", "elemental", "ranged",
     [("ev_damage", "damage_dealt", 10, None),
      ("ev_interrupt", "interrupt_cast", 1, 20)],
     [{"id": "no_dead_zone_stall", "type": "event_absent", "event": "dps_stalled"},
      {"id": "no_pull_before_tank", "type": "event_max_count", "event": "dps_pulled_before_tank_threat", "max": 0}],
     "Elemental shaman interrupts a scripted dangerous cast and keeps damage uptime."),
    ("dps-destruction-warlock", "warlock", "destruction", "ranged",
     [("ev_damage", "damage_dealt", 10, None),
      ("ev_dot_applied", "dot_applied", 2, None)],
     [{"id": "no_dead_zone_stall", "type": "event_absent", "event": "dps_stalled"},
      {"id": "no_pull_before_tank", "type": "event_max_count", "event": "dps_pulled_before_tank_threat", "max": 0}],
     "Destruction warlock opens with its damage-over-time effects and sustains casting."),
]

SUPPORT = {
    "tank": [("Synth-Healer", "healer", "healer"), ("Synth-Dps1", "ranged", "ranged"), ("Synth-Dps2", "melee", "melee")],
    "healer": [("Synth-Tank", "tank", "tank"), ("Synth-Dps1", "ranged", "ranged"), ("Synth-Dps2", "melee", "melee")],
    "ranged": [("Synth-Tank", "tank", "tank"), ("Synth-Healer", "healer", "healer"), ("Synth-Dps2", "melee", "melee")],
}
SUPPORT_CLASS = {"tank": "warrior", "healer": "priest", "ranged": "mage", "melee": "rogue"}


def build(i: int, spec: tuple) -> dict:
    sid, cls, label, role, outs, invs, desc = spec
    main = "Synth-Subject"
    chars = [{"name": main, "class": cls, "spec": label, "level": 80, "role": role, "synthetic": True}]
    parts = [{"character": main, "role": role}]
    for name, r, _ in SUPPORT[role]:
        sc = {"tank": "warrior", "healer": "priest", "ranged": "mage", "melee": "rogue"}[r]
        chars.append({"name": name, "class": sc, "level": 80, "role": r, "synthetic": True})
        parts.append({"character": name, "role": r})
    expected = []
    for oid, ev, mn, within in outs:
        o = {"id": oid, "event": ev, "min_count": mn}
        if within:
            o["within_sec"] = within
        expected.append(o)
    return {
        "spec_version": SPEC_VERSION,
        "scenario_id": sid,
        "title": f"Competence: {label} {cls} ({role})",
        "category": "combat",
        "description": desc + " NATIVE-ONLY. Asserted events are proposed in docs/intel/COMPETENCE_EVENTS.md and are not emitted by the stock server; UNVERIFIED until native instrumentation exists and a native run is recorded.",
        "requires": {"environments": ["native"], "game_data": ["dbc", "maps", "vmaps", "mmaps"], "config": {},
                     "server_revision": {"core": "any", "hearthcore": "any", "mod_playerbots": "any"}},
        "initial_state": {"characters": chars},
        "participants": parts,
        "preconditions": [
            {"id": "open_area", "description": "Flat open-world test area with no other players or hostile spawns within 100 yards."},
            {"id": "scripted_pack", "description": "Three level-80 elite test mobs spawned by a GM script at a fixed point; damage curve is fixed by the scenario seed."},
            {"id": "gear_synthetic", "description": "All characters are synthetic and equipped by an explicit test fixture; no live character is used."},
        ],
        "seed": 5100 + i,
        "max_duration_sec": 300,
        "expected_outcomes": expected,
        "invariants": invs + [{"id": "no_subject_death", "type": "event_absent", "event": "subject_died"}],
        "metrics": [{"name": "tick_p99_ms", "max": 45.0, "required": True},
                    {"name": "mem_avail_mib_min", "min": 512.0, "required": True}],
        "safety": {"production_access": False, "live_characters": False, "paid_api": False, "network": "none", "max_bots": 4},
        "artifacts": {"dir_template": "{scenario_id}/{run_id}"},
        "classification": {"on_timeout": "legitimate_gameplay_failure"},
    }


def build_all() -> list[dict]:
    return [build(i, s) for i, s in enumerate(SPECS)]


def write(out_dir: str | Path) -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    scenarios = build_all()
    for s in scenarios:
        p = out / f"{s['scenario_id']}.json"
        p.write_text(json.dumps(s, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        paths.append(p)
    idx = {"index_version": 1, "status": "UNVERIFIED: native-only, requires competence instrumentation",
           "scenarios": [s["scenario_id"] for s in scenarios]}
    (out / "INDEX.json.txt").write_text(json.dumps(idx, indent=2) + "\n", encoding="utf-8")
    return paths


if __name__ == "__main__":
    import sys
    for p in write(sys.argv[1] if len(sys.argv) > 1 else "experiments/competence"):
        print(p)
