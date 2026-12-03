"""Persona ambition prototype: synthetic non-Core persona with three characters."""
import tempfile
import unittest
from pathlib import Path

from hearthcore.identity import PersonaRegistry
from hearthcore.persona_ambition import (
    PROPOSAL_APPROVED, Ambition, AltProposal, CharacterView, PlayerModel,
    apply_transition, decide_proposal, knowledge_for, plan_transition, propose_alt, select_character,
)

LEATHERWORKING, TAILORING, MINING = 165, 197, 186
NOW = 1_800_000_000


def model(core=False, active="mira"):
    chars = (
        CharacterView("mira", 301, 3, 40, professions={LEATHERWORKING: 150}, knowledge=frozenset({"zone:barrens"}),
                      session_active=(active == "mira")),
        CharacterView("tessa", 302, 8, 22, professions={TAILORING: 90}, knowledge=frozenset({"zone:elwynn"}),
                      session_active=(active == "tessa")),
        CharacterView("bram", 303, 1, 12, professions={MINING: 40}, session_active=(active == "bram")),
    )
    return PlayerModel("per_synthetic_player", "guild", core, {"risk": "careful"},
                       frozenset({"dungeon:deadmines:boss_order"}), chars)


class Selection(unittest.TestCase):
    def test_profession_ambition_picks_leatherworker(self):
        a = Ambition("craft_leather_set", "Leather armor", needs_skill=LEATHERWORKING, min_skill=100)
        s = select_character(model(active="tessa"), a)
        self.assertEqual(s.slug, "mira")
        self.assertEqual(set(s.scores), {"mira"})

    def test_no_eligible_character_returns_none_not_fabrication(self):
        a = Ambition("enchant", "Enchant", needs_skill=333, min_skill=1)
        s = select_character(model(), a)
        self.assertIsNone(s.slug)

    def test_online_character_preferred_when_equally_fit_and_tie_is_deterministic(self):
        a = Ambition("any", "Any task")
        self.assertEqual(select_character(model(active="bram"), a).slug, "bram")
        s1 = select_character(model(active="none"), a)
        s2 = select_character(model(active="none"), a)
        self.assertEqual(s1, s2)

    def test_level_and_class_gates(self):
        a = Ambition("dungeon", "Dungeon", needs_class=3, min_level=30)
        self.assertEqual(select_character(model(), a).slug, "mira")
        a2 = Ambition("dungeon", "Dungeon", needs_class=3, min_level=50)
        self.assertIsNone(select_character(model(), a2).slug)

    def test_character_goal_biases_selection(self):
        m = model(active="none")
        chars = tuple(c if c.slug != "bram" else CharacterView(**{**c.__dict__, "goals": ("any",)}) for c in m.characters)
        m2 = PlayerModel(**{**m.__dict__, "characters": chars})
        self.assertEqual(select_character(m2, Ambition("any", "x")).slug, "bram")


class Knowledge(unittest.TestCase):
    def test_character_facts_not_shared_player_experience_is(self):
        k = knowledge_for(model(), "tessa")
        self.assertIn("zone:elwynn", k)
        self.assertIn("dungeon:deadmines:boss_order", k)
        self.assertNotIn("zone:barrens", k)
        self.assertEqual(knowledge_for(model(), "nobody"), frozenset())


class Transitions(unittest.TestCase):
    def test_safe_switch_logs_out_then_in(self):
        p = plan_transition(model(active="tessa"), "mira")
        self.assertTrue(p.ok)
        self.assertEqual(p.steps, ("logout:tessa", "login:mira"))

    def test_blockers(self):
        for kw, name in ((dict(in_combat=True), "in_combat"), (dict(in_instance=True), "in_instance"),
                         (dict(in_group_with_core=True), "core_group_protection")):
            p = plan_transition(model(active="tessa"), "mira", **kw)
            self.assertFalse(p.ok)
            self.assertIn(name, p.blockers)

    def test_core_persona_never_switched_automatically(self):
        m = model(core=True, active="tessa")
        self.assertIn("core_protected_requires_owner", plan_transition(m, "mira").blockers)
        self.assertTrue(plan_transition(m, "mira", automatic=False).ok)

    def test_unmapped_inactive_and_dual_active(self):
        self.assertIn("target_not_mapped_to_persona", plan_transition(model(), "ghost").blockers)
        dual = PlayerModel(**{**model().__dict__, "characters": tuple(
            CharacterView(**{**c.__dict__, "session_active": True}) for c in model().characters)})
        self.assertIn("dual_active_session_conflict", plan_transition(dual, "mira").blockers)

    def test_already_active_is_noop(self):
        p = plan_transition(model(active="mira"), "mira")
        self.assertEqual((p.ok, p.steps), (True, ()))

    def test_registry_invariant_after_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = PersonaRegistry(Path(tmp) / "brain.db")
            reg.sync_from_companions({"mira": {"guid": 301, "slug": "mira", "race_id": 3, "class_id": 3,
                                               "shift_group": "evening-crew", "online": True}}, realm_id=1, now_ts=NOW)
            pid = reg.persona_for_guid(301).persona_id
            reg.register_alt(persona_id=pid, slug="tessa", character_guid=302, realm_id=1, now_ts=NOW)
            reg.register_alt(persona_id=pid, slug="bram", character_guid=303, realm_id=1, now_ts=NOW)
            reg.set_active_session(persona_id=pid, realm_id=1, character_guid=301, switch=True, now_ts=NOW)
            m = PlayerModel(**{**model(active="mira").__dict__, "persona_id": pid})
            res = apply_transition(reg, m, plan_transition(m, "tessa"), now_ts=NOW + 1)
            self.assertTrue(res["ok"])
            self.assertEqual(reg.active_character_for_persona(pid)["slug"], "tessa")
            snap = PersonaRegistry.read_only_snapshot(Path(tmp) / "brain.db")
            self.assertEqual(len(snap["by_persona_session"]), 1)
            blocked = apply_transition(reg, m, plan_transition(m, "bram", in_combat=True))
            self.assertEqual(blocked["reason"], "plan_blocked")
            self.assertEqual(reg.active_character_for_persona(pid)["slug"], "tessa")


class AltProposals(unittest.TestCase):
    def test_proposal_is_pending_never_executed(self):
        p, why = propose_alt(model(), class_id=5, reason="needs a healer for the group", evidence=("event:wipe:41",))
        self.assertEqual(why, "proposed")
        self.assertEqual((p.status, p.executed), ("pending_approval", False))
        approved = decide_proposal(p, approver="owner", approve=True)
        self.assertEqual(approved.status, PROPOSAL_APPROVED)
        self.assertFalse(approved.executed)
        with self.assertRaises(ValueError):
            decide_proposal(p, approver=" ", approve=True)

    def test_duplicate_pending_refused(self):
        two = PlayerModel(**{**model().__dict__, "characters": model().characters[:2]})
        p, _ = propose_alt(two, class_id=5, reason="x", evidence=("e",))
        m = PlayerModel(**{**two.__dict__, "pending_proposals": (p,)})
        self.assertEqual(propose_alt(m, class_id=5, reason="x", evidence=("e",))[1], "duplicate_pending_proposal")

    def test_refusals(self):
        self.assertEqual(propose_alt(model(core=True), class_id=5, reason="x", evidence=("e",))[1], "core_protected_persona")
        self.assertEqual(propose_alt(model(), class_id=5, reason="x")[1], "evidence_required")
        p, _ = propose_alt(model(), class_id=5, reason="x", evidence=("e",))
        m = PlayerModel(**{**model().__dict__, "pending_proposals": (p,)})
        self.assertEqual(propose_alt(m, class_id=5, reason="x", evidence=("e",))[1], "character_cap_reached")
        m4 = PlayerModel(**{**model().__dict__, "characters": model().characters + (
            CharacterView("d", 304, 4, 5),)})
        self.assertEqual(propose_alt(m4, class_id=9, reason="x", evidence=("e",))[1], "character_cap_reached")


if __name__ == "__main__":
    unittest.main()
