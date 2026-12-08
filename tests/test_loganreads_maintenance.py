#!/usr/bin/env python3
"""Lua 5.1 regression tests for Lantern maintenance (review of PR #173 and #174).

Evidence level: MOCKED (real addon Lua against a small WoW 3.3.5a API mock). Not proof of client behaviour; see
docs/lantern/CLIENT_VERIFICATION_CHECKLIST.md.

Covers: manual parent approval is the default for new keys, action-bar slots the player filled are never
overwritten, binding restoration is safe/idempotent/partial-failure aware, never runs in combat, pet prompts do not
contradict the child's own commands, stale recipe colours are not trusted.
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("_lr_kbd", Path(__file__).with_name("test_loganreads_keyboard.py"))
_kbd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_kbd)
_run, _run_pure, LUA_BIN = _kbd._run, _kbd._run_pure, _kbd.LUA_BIN
_prof = importlib.util.module_from_spec(
    importlib.util.spec_from_file_location("_lr_prof", Path(__file__).with_name("test_loganreads_professions.py"))
)
_prof.__spec__.loader.exec_module(_prof)

NEEDS_LUA = unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")


@NEEDS_LUA
class ManualApprovalDefault(unittest.TestCase):
    def test_default_is_manual_and_v1_data_is_reset_once(self) -> None:
        out = _run_pure(r"""
local fresh = K.ensure({})
assert(fresh.autoIntro == false, "manual parent approval is the default")
local v1 = K.ensure({ v = 1, autoIntro = true })
assert(v1.autoIntro == false, "v1 saved data defaulted to automatic without a parent choice; reset once")
assert(v1.v == K.VERSION)
-- a parent who opts in AFTER the upgrade keeps the choice
v1.autoIntro = true
K.ensure(v1)
assert(v1.autoIntro == true, "a v2 opt-in is kept")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_proposal_never_unlocks_anything(self) -> None:
        out = _run_pure(r"""
local s = K.ensure({}); s.layout = "compact"
local known = {}
for _, n in pairs(K.COMPACT.HUNTER) do known[n] = true end
s.familiarity["1"] = { pressed = 9 }; s.familiarity["2"] = { pressed = 9 }
assert(K.proposal(s, "HUNTER", known) == "R", "R is READY")
assert(K.nextIntroduction(s, "HUNTER", known) == nil, "but nothing is unlocked without a parent")
assert(next(s.unlocked) == nil)
s.autoIntro = true
assert(K.nextIntroduction(s, "HUNTER", known) == "R", "opt-in restores automatic introduction")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_coach_only_proposes_until_parent_unlocks(self) -> None:
        out = _run(r"""
cmd("layout compact")
local k = kbd()
assert(k.autoIntro == false)
for i = 1, 9 do sim.time = sim.time + 1; press("1"); sim.time = sim.time + 1; press("2") end
for i = 1, 60 do step(0.2) end
assert(not k.unlocked.R and not bound("R"), "R must wait for the parent")
assert(sim.bindings.R == "REPLY", "the original R binding is untouched")
local said = 0
for _, m in ipairs(_G.DEFAULT_CHAT_FRAME.messages) do
	if string.find(m, "keys unlock R", 1, true) then said = said + 1 end
end
assert(said == 1, "the parent is told once, not nagged: " .. said)
cmd("keys unlock R")
assert(k.unlocked.R and bound("R"))
cmd("keys auto on")
assert(k.autoIntro == true)
cmd("keys auto off")
assert(k.autoIntro == false)
print("OK")""")
        self.assertEqual(out, "OK")


@NEEDS_LUA
class ActionBarProtection(unittest.TestCase):
    def test_occupied_main_bar_slot_is_never_overwritten(self) -> None:
        out = _run(r"""
sim.actionSlots = {}
sim.actionSlots[4] = 777            -- the player already put something on bar button 4
cmd("layout compact")
assert(sim.actionSlots[4] == 777, "player's slot must survive")
assert(bound("4"), "the key still works through the binding")
assert(btn("4"):GetAttribute("macrotext") == "/cast Serpent Sting")
assert(sim.actionSlots[1] ~= nil and sim.actionSlots[2] ~= nil, "empty slots are still filled")
cmd("bars")
local told = false
for _, m in ipairs(_G.DEFAULT_CHAT_FRAME.messages) do
	if string.find(m, "left alone", 1, true) and string.find(m, "slot 4", 1, true) then told = true end
end
assert(told, "the parent is told which slots were left alone")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_occupied_fixed_slot_in_legacy_layout_is_kept(self) -> None:
        out = _run(r"""
sim.actionSlots = {}
sim.actionSlots[62] = 888
cmd("bars")
assert(sim.actionSlots[62] == 888, "slots 61-72 are the player's too")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_has_action_is_the_authority_when_the_client_has_it(self) -> None:
        out = _run(r"""
sim.actionSlots = {}
local occupied = { [3] = true }       -- e.g. an item or macro: GetActionInfo may not say "spell"
_G.HasAction = function(slot) return occupied[slot] or sim.actionSlots[slot] ~= nil end
cmd("layout compact")
assert(sim.actionSlots[3] == nil, "a slot HasAction reports as used is not touched")
print("OK")""")
        self.assertEqual(out, "OK")


@NEEDS_LUA
class BindingRestoration(unittest.TestCase):
    def test_player_rebind_wins_over_our_restore(self) -> None:
        out = _run(r"""
assert(bound("H"))
sim.bindings.H = "USERMACRO"        -- the parent bound H to something else meanwhile
cmd("keys off")
assert(sim.bindings.H == "USERMACRO", "never overwrite what the player chose: " .. tostring(sim.bindings.H))
assert(sim.bindings.R == "REPLY", "keys that are still ours go back")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_layout_change_does_not_clobber_a_player_rebind(self) -> None:
        out = _run(r"""
sim.bindings.H = "USERMACRO"
cmd("layout compact")
assert(sim.bindings.H == "USERMACRO", "migration must not reset a key the player took back")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_refused_binding_is_not_claimed_and_original_survives(self) -> None:
        out = _run(r"""
cmd("layout compact")
local real = _G.SetBinding
_G.SetBinding = function(k, act)
	if k == "X" and act then return false end
	return real(k, act)
end
cmd("keys unlock X")
assert(not kbd().bound.X, "a refused binding must not be recorded as bound")
assert(sim.bindings.X == "SITORSTAND", "the original binding stays")
_G.SetBinding = real
cmd("keys off")
local ok, k = same(sim.bindings, ORIGINAL)
assert(ok, "restore failed at " .. tostring(k))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_restore_is_idempotent_and_exact(self) -> None:
        out = _run(r"""
cmd("layout compact"); cmd("layout restore"); cmd("layout restore")
assert(kbd().layout == "legacy" and kbd().backup == nil)
fire("PLAYER_ENTERING_WORLD"); fire("PLAYER_ENTERING_WORLD")   -- re-applying changes nothing
cmd("keys off"); cmd("keys off")
local ok, k = same(sim.bindings, ORIGINAL)
assert(ok, "not exact at " .. tostring(k))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_first_backup_survives_a_second_migration(self) -> None:
        out = _run_pure(r"""
local s = K.ensure({})
s.assigned = { ["Wing Clip"] = "H" }
assert(K.migrate(s, "compact"))
assert(K.migrate(s, "legacy"))
assert(K.migrate(s, "compact"))
assert(s.backup.layout == "legacy" and s.backup.assigned["Wing Clip"] == "H", "the parent's starting point is kept")
assert(K.restore(s) and s.layout == "legacy" and s.assigned["Wing Clip"] == "H")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_damaged_backup_is_refused_without_changes(self) -> None:
        out = _run_pure(r"""
local s = K.ensure({}); s.layout = "compact"; s.assigned = { A = "1" }
s.backup = { layout = "evil", assigned = {}, unlocked = {} }
local ok, err = K.restore(s)
assert(ok == false and err, "damaged backup refused")
assert(s.layout == "compact" and s.assigned.A == "1", "nothing was half-applied")
s.backup = { layout = "legacy", assigned = { x = 5 }, unlocked = {} }
assert(K.restore(s) == false)
s.backup = "garbage"
assert(K.restore(s) == false)
print("OK")""")
        self.assertEqual(out, "OK")

    def test_nothing_changes_in_combat_and_applies_after(self) -> None:
        out = _run(r"""
sim.combatLockdown = true
cmd("layout compact")
assert(kbd().layout == "legacy", "layout cannot change in combat")
cmd("keys off")
assert(bound("H"), "no SetBinding in combat")
sim.combatLockdown = false
sim.inCombat = false
fire("PLAYER_REGEN_ENABLED")
local ok, k = same(sim.bindings, ORIGINAL)
assert(ok, "keys-off requested in combat is applied afterwards: " .. tostring(k))
print("OK")""")
        self.assertEqual(out, "OK")


@NEEDS_LUA
class PlayerInitiatedPetCommands(unittest.TestCase):
    SETUP = _kbd.HunterPetCoachingTests.PET_SETUP

    def test_attack_prompt_stays_quiet_right_after_the_child_called_the_pet_back(self) -> None:
        out = _run(self.SETUP + r"""
step(0.25)
assert(shownSuggestion() == "Pet Attack")
sim.time = sim.time + 20
_G.PetFollow()                       -- the child deliberately recalls the pet
step(0.25)
assert(shownSuggestion() ~= "Pet Attack", "do not tell the child to undo what they just did")
sim.time = sim.time + 11
step(0.25)
assert(shownSuggestion() == "Pet Attack", "prompt returns after the quiet window")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_recall_prompt_stays_quiet_right_after_a_manual_attack_but_safety_wins(self) -> None:
        out = _run(self.SETUP + r"""
sim.petTarget = true; sim.petCombat = true; sim.petOnTarget = true
sim.inCombat = false
sim.time = sim.time + 20
_G.PetAttack()
step(0.25)
assert(shownSuggestion() ~= "Pet Follow", "child just sent the pet in")
local kept = {}
for _, n in ipairs(sim.knownSpells) do if n ~= "Mend Pet" then kept[#kept + 1] = n end end
sim.knownSpells = kept; fire("SPELLS_CHANGED")
sim.petHp = 20                       -- the pet is nearly dead: safety prompt is allowed
step(0.25)
assert(shownSuggestion() == "Pet Follow", tostring(shownSuggestion()))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_addon_never_issues_pet_or_spell_commands(self) -> None:
        for name in ("LoganReads_Coach.lua", "LoganReads_Keys.lua", "LoganReads_Prof.lua"):
            raw = (_kbd.ADDON / name).read_text(encoding="utf-8")
            text = "\n".join(ln for ln in raw.splitlines() if not ln.lstrip().startswith("--"))
            for forbidden in ("CastSpellByName(", "UseAction(", "RunMacro(", "TargetUnit(", "AssistUnit(", "DoTradeSkill(", "AutoLootCorpse"):
                self.assertNotIn(forbidden, text, f"{name} must not act for the player ({forbidden})")
            # PetAttack/PetFollow appear only as post-hook names, never as direct calls
            self.assertNotRegex(text, r"(?<![\"'])\bPet(Attack|Follow)\(\)", f"{name} calls a pet command directly")


@NEEDS_LUA
class StaleRecipeColours(unittest.TestCase):
    def test_recipe_colours_are_not_trusted_after_skill_rises(self) -> None:
        out = _prof._run(r"""
cmd("skin craft on")
sim.items["Light Leather"] = 3
fire("TRADE_SKILL_SHOW")                                  -- scanned at Leatherworking 20
step(0.25)
assert(shown() == "Make Light Armor Kit!", tostring(shown()))
sim.skillLines[3].rank = 31                               -- +11: yellow may now be green
fire("SKILL_LINES_CHANGED")
sim.time = sim.time + 700; step(0.25)
assert(LoganReadsProf.pickRecipe() == nil, "stale colours must not drive a suggestion")
assert(shown() == nil)
fire("TRADE_SKILL_SHOW")                                  -- the child reopens the window: fresh evidence
assert(LoganReadsProf.pickRecipe() ~= nil, "fresh scan restores trust")
sim.time = sim.time + 700; step(0.25); sim.time = sim.time + 700; step(0.25)
assert(shown() == "Make Light Armor Kit!", tostring(shown()))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_cache_saved_before_this_fix_is_not_trusted_until_rescanned(self) -> None:
        out = _prof._run(r"""
cmd("skin craft on")
local P = LoganReadsPC.coach.prof
P.recipeCache = { { name = "Light Armor Kit", difficulty = "medium", reagents = { { name = "Light Leather", need = 2 } } } }
P.recipeRank = nil                                         -- written by the version before this fix
sim.items["Light Leather"] = 5
step(0.25)
assert(LoganReadsProf.pickRecipe() == nil, "unknown scan rank: colours are not evidence")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_cache_with_a_recent_scan_rank_is_trusted(self) -> None:
        out = _prof._run(r"""
cmd("skin craft on")
local P = LoganReadsPC.coach.prof
P.recipeCache = { { name = "Light Armor Kit", difficulty = "medium", reagents = { { name = "Light Leather", need = 2 } } } }
P.recipeRank = 20
sim.items["Light Leather"] = 5
step(0.25)
local rec = LoganReadsProf.pickRecipe()
assert(rec and rec.name == "Light Armor Kit")
print("OK")""")
        self.assertEqual(out, "OK")

@NEEDS_LUA
class IntegrationReviewFixes(unittest.TestCase):
    """Defects found in the combined-diff review on current master (lane F)."""

    def test_modifier_and_function_keys_are_not_practice_misses(self) -> None:
        out = _run_pure(r"""
local s = K.ensure({}); s.layout = "compact"
local p = K.practiceNew(s, 7)
K.practiceNext(p)
for _, k in ipairs({ "LSHIFT", "RCTRL", "LALT", "F1", "UP", "CAPSLOCK", "" }) do
	assert(K.practiceInput(s, p, k) == "ignored", k .. " must not count as an attempt")
end
assert(p.misses == 0, "no miss was recorded for non-letter keys")
local wrong = p.target == "1" and "2" or "1"
assert(K.practiceInput(s, p, wrong) == "miss", "a real wrong letter or number is still a miss")
assert(K.practiceInput(s, p, p.target) == "hit")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_number_keys_cannot_be_locked(self) -> None:
        out = _run_pure(r"""
local s = K.ensure({}); s.layout = "compact"
local ok, err = K.lock(s, "3")
assert(ok == false and err, "locking a number key must say it cannot be done")
assert(K.isUnlocked(s, "3", "compact"))
s.unlocked.R = true
assert(K.lock(s, "R") == true)
assert(not s.unlocked.R)
print("OK")""")
        self.assertEqual(out, "OK")


if __name__ == "__main__":
    unittest.main()
