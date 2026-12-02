#!/usr/bin/env python3
"""Lua 5.1 tests: compact keyboard progression, reversible migration, key practice and hunter pet coaching.

Evidence level: MOCKED. These tests run the real addon Lua files against a small WoW 3.3.5a API mock. They do not
prove behaviour in the actual game client; see docs/lantern/CLIENT_VERIFICATION_CHECKLIST.md.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ADDON = REPO_ROOT / "addons" / "LoganReads"
KEYS_LUA = ADDON / "LoganReads_Keys.lua"
COACH_LUA = ADDON / "LoganReads_Coach.lua"
AUDIO_LUA = ADDON / "LoganReads_Coach_Audio.lua"


def _find_lua() -> str | None:
    for cand in ("lua5.1", "luajit", "lua"):
        found = shutil.which(cand)
        if found:
            return found
    return None


LUA_BIN = _find_lua()

# Reuse the existing mock harness (everything before the class-specific scenarios) instead of copying it.
_spec = importlib.util.spec_from_file_location("_lr_hunter_base", Path(__file__).with_name("test_loganreads_hunter_coach.py"))
_base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_base)
PRELUDE = _base.HARNESS.split('if CLASS_TOKEN == "HUNTER" then')[0]

EXTRAS = r"""
-- extra WoW API used by the keyboard / pet features
local origCF = _G.CreateFrame
_G.CreateFrame = function(...)
	local w = origCF(...)
	w._hooks = {}
	w.HookScript = function(self, ev, fn) self._hooks[ev] = fn end
	w.EnableKeyboard = function(self, on) self._kb = on end
	return w
end
sim.petTarget = false
sim.petOnTarget = false
sim.petCombat = false
sim.petHappiness = 3
sim.targetLevel = 5
sim.petLevel = 5
sim.targetClass = "normal"
sim.targetIsPlayer = false
local origExists = _G.UnitExists
_G.UnitExists = function(u)
	if u == "pettarget" then return sim.petTarget end
	return origExists(u)
end
local origAffecting = _G.UnitAffectingCombat
_G.UnitAffectingCombat = function(u)
	if u == "pet" then return sim.petCombat end
	return origAffecting(u)
end
local origIsUnit = _G.UnitIsUnit
_G.UnitIsUnit = function(a, b)
	if a == "pettarget" and b == "target" then return sim.petOnTarget end
	return origIsUnit(a, b)
end
_G.UnitLevel = function(u) if u == "pet" then return sim.petLevel end return sim.targetLevel end
_G.UnitClassification = function() return sim.targetClass end
_G.UnitIsPlayer = function() return sim.targetIsPlayer end
_G.GetPetHappiness = function() return sim.petHappiness end
_G.IsMounted = function() return false end
_G.PetAttack = function() end
_G.PetFollow = function() end
_G.CastPetAction = function() end
sim.petActions = { [1] = { "PET_ACTION_ATTACK", true }, [2] = { "PET_ACTION_FOLLOW", true } }
_G.IsPetAttackAction = function(i) return i == 1 end
_G.GetPetActionInfo = function(i) local a = sim.petActions[i]; return a and a[1], nil, nil, a and a[2] end
_G.hooksecurefunc = function(name, fn)
	local orig = _G[name]
	_G[name] = function(...) orig(...); fn(...) end
end
-- Load audio manifest & coach
dofile(os.getenv("KEYS_LUA"))
"""

SETUP = r"""
local function snapshot() local t = {} for k, v in pairs(sim.bindings) do t[k] = v end return t end
local function norm(v) if v == nil or v == "" then return "" end return v end
local function same(a, b)
	for k, v in pairs(a) do if norm(v) ~= norm(b[k]) then return false, k end end
	for k, v in pairs(b) do if norm(v) ~= norm(a[k]) then return false, k end end
	return true
end
local function btn(key) return _G["LoganReadsCoachKey" .. key] end
local function bound(key) return sim.bindings[key] == "CLICK LoganReadsCoachKey" .. key .. ":LeftButton" end
local function cmd(s) LoganReadsCoach.command(s) end
local function kbd() return LoganReadsPC.coach.kbd end
local function press(key) local b = btn(key); b._hooks.PreClick(b, "LeftButton") end

sim.bindings = { ["4"] = "ACTIONBUTTON4", ["5"] = "ACTIONBUTTON5", ["H"] = "", X = "SITORSTAND", Z = "", F = "",
	R = "REPLY", C = "TOGGLECHARACTER0", Q = "STRAFELEFT", T = "", G = "", V = "NAMEPLATES",
	["1"] = "ACTIONBUTTON1", ["2"] = "ACTIONBUTTON2", ["3"] = "ACTIONBUTTON3", ["6"] = "ACTIONBUTTON6" }
local ORIGINAL = snapshot()
sim.knownSpells = { "Raptor Strike", "Serpent Sting", "Auto Shot", "Arcane Shot", "Hunter's Mark", "Concussive Shot",
	"Wing Clip", "Mend Pet", "Multi-Shot", "Kill Shot", "Steady Shot", "Bestial Wrath", "Call Pet", "Revive Pet",
	"Feed Pet", "Aspect of the Hawk" }
LoganReadsPC.coach.keys = true
fire("PLAYER_ENTERING_WORLD")
"""


def _run(script: str, *, class_token: str = "HUNTER") -> str:
    env = {
        "TEST_CLASS": class_token,
        "COACH_LUA": str(COACH_LUA),
        "AUDIO_LUA": str(AUDIO_LUA),
        "KEYS_LUA": str(KEYS_LUA),
    }
    prelude = PRELUDE.replace("-- Load audio manifest & coach", EXTRAS)
    proc = subprocess.run([LUA_BIN, "-e", prelude + SETUP + script], env=env, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise AssertionError(f"Lua failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return proc.stdout.strip()


def _run_pure(script: str) -> str:
    code = f'dofile(os.getenv("KEYS_LUA"))\nlocal K = LoganReadsKeys\n{script}'
    proc = subprocess.run([LUA_BIN, "-e", code], env={"KEYS_LUA": str(KEYS_LUA)}, capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        raise AssertionError(f"Lua failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return proc.stdout.strip()


@unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
class KeysModuleTests(unittest.TestCase):
    """Pure logic of LoganReads_Keys.lua (no WoW mock needed)."""

    def test_compact_layout_is_valid_and_staged(self) -> None:
        out = _run_pure(r"""
local map = K.COMPACT.HUNTER
assert(#K.validateLayout(map) == 0, table.concat(K.validateLayout(map), ";"))
-- stage 1 is the number row 1-6, all present
for _, k in ipairs(K.STAGE_KEYS[1]) do assert(map[k], "missing stage 1 key " .. k) end
-- every other key belongs to stage 2 or 3
local allowed = {}
for s = 1, 3 do for _, k in ipairs(K.STAGE_KEYS[s]) do allowed[k] = true end end
for k in pairs(map) do assert(allowed[k], "key outside the progression: " .. k) end
-- no movement / essential keys, no modifiers
for _, bad in ipairs({ "W", "A", "S", "D", "E", "B", "M", "SPACE", "ESCAPE", "TAB" }) do assert(not map[bad]) end
local probs = K.validateLayout({ ["SHIFT-1"] = "X" })
assert(#probs >= 1, "modifier keys must be rejected")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_q_needs_approval_and_is_never_automatic(self) -> None:
        out = _run_pure(r"""
local c = {}
local s = K.ensure(c)
s.layout = "compact"
local ok, err = K.unlock(s, "Q", "HUNTER")
assert(not ok and string.find(err, "approve"), "Q must be refused without approval")
local known = { ["Bestial Wrath"] = true, ["Multi-Shot"] = true }
local d = K.desired(s, "HUNTER", {}, known)
assert(d.Q == nil, "Q must not be bound before approval")
-- Q is never offered by automatic introduction, however familiar the child is
for _, k in ipairs({ "1", "2", "3", "4", "5", "6" }) do s.familiarity[k] = { pressed = 50, practiced = 0 } end
for i = 1, 20 do
	local nk = K.nextIntroduction(s, "HUNTER", known)
	if not nk then break end
	assert(nk ~= "Q", "automatic introduction offered Q")
	K.unlock(s, nk, "HUNTER"); s.familiarity[nk] = { pressed = 50 }
end
K.approveQ(s)
d = K.desired(s, "HUNTER", {}, known)
assert(d.Q == "Bestial Wrath", "approved Q should carry Bestial Wrath")
K.revokeQ(s)
d = K.desired(s, "HUNTER", {}, known)
assert(d.Q == nil and s.assigned["Bestial Wrath"] == nil)
print("OK")""")
        self.assertEqual(out, "OK")

    def test_one_new_key_at_a_time_after_familiarity(self) -> None:
        out = _run_pure(r"""
local s = K.ensure({})
s.layout = "compact"
s.autoIntro = true   -- a parent opted in (the default is manual since lantern maintenance)
local known = {}
for _, n in pairs(K.COMPACT.HUNTER) do known[n] = true end
assert(K.nextIntroduction(s, "HUNTER", known) == nil, "nothing is introduced before the number keys are familiar")
s.familiarity["1"] = { pressed = 8 }
assert(K.nextIntroduction(s, "HUNTER", known) == nil, "one familiar number key is not enough")
s.familiarity["2"] = { practiced = 8 }
assert(K.nextIntroduction(s, "HUNTER", known) == "R")
K.unlock(s, "R", "HUNTER")
assert(K.nextIntroduction(s, "HUNTER", known) == nil, "the next key waits until R is familiar")
s.familiarity.R = { pressed = 4, practiced = 4 }
assert(K.nextIntroduction(s, "HUNTER", known) == "F")
local order = { "R" }
local cur = "F"
while cur do
	K.unlock(s, cur, "HUNTER"); order[#order + 1] = cur
	s.familiarity[cur] = { pressed = 9 }
	cur = K.nextIntroduction(s, "HUNTER", known)
end
assert(table.concat(order, "") == "RFZXCTGV", table.concat(order, ""))
-- parent can switch automatic introduction off
local s2 = K.ensure({}); s2.layout = "compact"; s2.autoIntro = false
s2.familiarity["1"] = { pressed = 9 }; s2.familiarity["2"] = { pressed = 9 }
assert(K.nextIntroduction(s2, "HUNTER", known) == nil)
-- stage 3 waits for three stage-2 letters
local s3 = K.ensure({}); s3.layout = "compact"; s3.autoIntro = true
s3.unlocked = { R = true, F = true }
s3.familiarity = { ["1"] = { pressed = 9 }, ["2"] = { pressed = 9 }, F = { pressed = 9 } }
local limited = { ["Pet Attack"] = true }
assert(K.nextIntroduction(s3, "HUNTER", limited) == nil, "T must wait until three stage-2 letters are introduced")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_learned_assignment_is_never_rearranged(self) -> None:
        out = _run_pure(r"""
local s = K.ensure({}); s.layout = "compact"
local known = { ["Serpent Sting"] = true, ["Arcane Shot"] = true }
local d = K.desired(s, "HUNTER", {}, known); K.commit(s, d)
assert(d["4"] == "Serpent Sting" and d["1"] == "Arcane Shot")
-- a later addon version moves Serpent Sting to key 6: the learned binding must not move by itself
K.COMPACT.HUNTER["4"], K.COMPACT.HUNTER["6"] = "Kill Shot", "Serpent Sting"
local d2 = K.desired(s, "HUNTER", {}, known)
assert(d2["4"] == "Serpent Sting" and d2["6"] == nil, "learned binding moved without a migration")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_migration_is_reversible(self) -> None:
        out = _run_pure(r"""
local s = K.ensure({})
s.assigned = { ["Wing Clip"] = "H" }
s.unlocked = { R = true }
s.bound = { H = true }
local before = K.copy(s)
assert(K.migrate(s, "compact") == true)
assert(s.layout == "compact" and next(s.assigned) == nil and s.backup)
local stale = K.staleBindings(s, {})
assert(stale[1] == "H", "H must be handed back")
assert(K.restore(s) == true)
assert(s.layout == "legacy" and s.assigned["Wing Clip"] == "H" and s.unlocked.R == true and s.backup == nil)
local ok, err = K.migrate(s, "legacy")
assert(ok == false, "migrating to the layout already in use must be refused")
local ok2 = K.restore(s)
assert(ok2 == false, "no backup left")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_spoken_key_must_match_real_binding(self) -> None:
        out = _run_pure(r"""
local legacy = { H = "Wing Clip", ["1"] = "Arcane Shot" }
assert(K.spokenKeyValid(legacy, "Wing Clip", "X", true) == false, "clip says H, key is X")
assert(K.spokenKeyValid(legacy, "Wing Clip", "H", false) == false, "H is not bound")
assert(K.spokenKeyValid(legacy, "Wing Clip", "H", true) == true)
assert(K.spokenKeyValid(legacy, "Revive Pet", nil, false) == true, "clip names no key")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_practice_is_deterministic_and_separate_from_ability_mastery(self) -> None:
        out = _run_pure(r"""
local function run()
	local s = K.ensure({}); s.assigned = { A = "1", B = "2", C = "R" }
	s.assigned = { ["Arcane Shot"] = "1", ["Raptor Strike"] = "2", ["Multi-Shot"] = "R" }
	local p = K.practiceNew(s, 42)
	local seq = {}
	local t = K.practiceNext(p)
	while t do
		seq[#seq + 1] = t
		assert(K.practiceInput(s, p, "W") == "ignored" or true)
		local r = K.practiceInput(s, p, t)
		assert(r == "hit")
		t = p.target
	end
	assert(p.done and p.hits == K.PRACTICE_ROUNDS)
	return table.concat(seq, ","), s
end
local a, s = run()
local b = run()
assert(a == b, "same seed must give the same practice")
assert(s.familiarity["1"].practiced + s.familiarity["2"].practiced + s.familiarity.R.practiced == K.PRACTICE_ROUNDS)
assert(s.familiarity["1"].pressed == 0, "practice never counts as an in-game press")
-- a wrong key is a miss, essential keys are ignored
local s2 = K.ensure({}); local p2 = K.practiceNew(s2, 7); K.practiceNext(p2)
local wrong = (p2.target == "1") and "2" or "1"
assert(K.practiceInput(s2, p2, wrong) == "miss")
assert(K.practiceInput(s2, p2, "w") == "ignored")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_press_debounce(self) -> None:
        out = _run_pure(r"""
local s = K.ensure({})
assert(K.recordPress(s, "4", 10.00) == true)
assert(K.recordPress(s, "4", 10.10) == false, "key-up of the same press")
assert(K.recordPress(s, "4", 10.50) == true)
assert(s.familiarity["4"].pressed == 2)
print("OK")""")
        self.assertEqual(out, "OK")


@unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
class CoachCompactLayoutTests(unittest.TestCase):
    """Coach + keys module together against the WoW API mock (hunter)."""

    def test_default_stays_legacy_and_unchanged(self) -> None:
        out = _run(r"""
assert(kbd().layout == "legacy", "existing players must keep today's keys until a parent migrates")
assert(bound("H") and bound("1") and bound("R"), "legacy keys are bound")
assert(btn("H"):GetAttribute("macrotext") == "/startattack\n/cast Wing Clip")
assert(not bound("X") and not bound("F"))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_migration_to_compact_and_exact_restore(self) -> None:
        out = _run(r"""
cmd("layout compact")
assert(kbd().layout == "compact")
-- stage 1: number row only. Letters wait to be introduced.
assert(bound("1") and bound("2") and bound("3") and bound("4") and bound("5") and bound("6"))
assert(btn("4"):GetAttribute("macrotext") == "/cast Serpent Sting")
assert(btn("5"):GetAttribute("macrotext") == "/cast Hunter's Mark")
assert(btn("6"):GetAttribute("macrotext") == "/cast Concussive Shot")
-- the old scattered letters were handed back to their original use
assert(not bound("H"), "H must no longer be Wing Clip")
assert(sim.bindings.R == "REPLY" and sim.bindings.C == "TOGGLECHARACTER0" and sim.bindings.V == "NAMEPLATES")
assert(sim.bindings.X == "SITORSTAND" and sim.bindings.Q == "STRAFELEFT", "untouched keys stay untouched")
-- action bar mirrors the keys
assert(sim.actionSlots[4] ~= nil, "Serpent Sting is on main bar button 4")
-- reversible
cmd("layout restore")
assert(kbd().layout == "legacy")
assert(bound("H") and bound("R") and bound("V"), "legacy layout is back")
-- keys off puts every original binding back exactly
cmd("keys off")
local ok, k = same(sim.bindings, ORIGINAL)
assert(ok, "binding not restored: " .. tostring(k))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_new_key_only_after_unlock_and_original_binding_is_saved(self) -> None:
        out = _run(r"""
cmd("layout compact")
assert(not bound("X"), "X is not introduced yet")
cmd("keys unlock X")
assert(bound("X") and btn("X"):GetAttribute("macrotext") == "/startattack\n/cast Wing Clip")
assert(LoganReadsPC.coach.savedBindings.X == "SITORSTAND")
cmd("keys lock X")
assert(sim.bindings.X == "SITORSTAND", "locking gives the key back")
cmd("keys off")
assert((select(1, same(sim.bindings, ORIGINAL))))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_q_requires_parent_approval_before_replacing_movement(self) -> None:
        out = _run(r"""
cmd("layout compact")
cmd("keys unlock Q")
assert(sim.bindings.Q == "STRAFELEFT", "Q must not replace movement without approval")
cmd("keys approve Q")
assert(bound("Q") and btn("Q"):GetAttribute("macrotext") == "/cast Bestial Wrath")
assert(LoganReadsPC.coach.savedBindings.Q == "STRAFELEFT")
cmd("keys revoke Q")
assert(sim.bindings.Q == "STRAFELEFT", "strafe-left is back after revoke")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_learned_bindings_do_not_move_when_keys_are_introduced(self) -> None:
        out = _run(r"""
cmd("layout compact")
local before = {}
for _, k in ipairs({ "1", "2", "3", "4", "5", "6" }) do before[k] = btn(k):GetAttribute("macrotext") end
cmd("keys unlock R"); cmd("keys unlock F"); cmd("keys unlock Z")
for k, v in pairs(before) do assert(btn(k):GetAttribute("macrotext") == v, "key " .. k .. " moved") end
assert(btn("R"):GetAttribute("macrotext") == "/cast Multi-Shot")
assert(btn("F"):GetAttribute("macrotext") == "/cast Kill Shot")
assert(btn("Z"):GetAttribute("macrotext") == "/cast Mend Pet")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_voice_matches_real_binding(self) -> None:
        out = _run(r"""
local function played() return sim.playedFiles[#sim.playedFiles] end
LoganReadsPC.coach.override = 1   -- level 1: "Press <key>! <Ability>!" clips
sim.hasTarget = true; sim.canAttack = true; sim.inCombat = true
sim.interactDist = 1
sim.playerBuffs = { "Aspect of the Hawk" }
sim.inRange = { ["Auto Shot"] = 0 }
cmd("layout compact")             -- Wing Clip would be on X, which is not introduced yet
sim.playedFiles = {}; sim.time = sim.time + 10
step(0.25)
assert(shownSuggestion() == "Wing Clip", tostring(shownSuggestion()))
local f = played()
assert(f and string.find(f, "L2_wingclip", 1, true), "must not say 'Press H' (or any key): " .. tostring(f))
-- Arcane Shot stays on key 1: the recorded "Press 1" clip is true
sim.inRange = { ["Auto Shot"] = 1 }
sim.interactDist = 0
sim.targetDebuffs = { { name = "Hunter's Mark", caster = "player" }, { name = "Serpent Sting", caster = "player" } }
sim.usable["Kill Shot"] = false
sim.cooldowns["Concussive Shot"] = { sim.time + 10, 60 }
sim.playedFiles = {}; sim.time = sim.time + 10
step(0.25)
assert(shownSuggestion() == "Arcane Shot", tostring(shownSuggestion()))
f = played()
assert(f and string.find(f, "L1_arcaneshot", 1, true), "key 1 is bound, so 'Press 1' is true: " .. tostring(f))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_key_familiarity_comes_from_the_binding_not_from_spellcasts(self) -> None:
        out = _run(r"""
cmd("layout compact")
local k = kbd()
fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Serpent Sting")
assert((k.familiarity["4"] or {}).pressed == nil or k.familiarity["4"].pressed == 0, "a cast must not count as a key press")
press("4")
assert(k.familiarity["4"].pressed == 1)
-- ability mastery is a different record
assert(LoganReadsPC.coach.levels["Serpent Sting"] == nil or LoganReadsPC.coach.levels["Serpent Sting"].presses == 0)
print("OK")""")
        self.assertEqual(out, "OK")

    def test_new_keys_are_introduced_one_at_a_time_when_familiar(self) -> None:
        out = _run(r"""
cmd("layout compact")
local k = kbd()
k.autoIntro = true   -- parent opted in to automatic introduction
-- the child has used keys 1 and 2 a lot (via the bindings)
for i = 1, 9 do sim.time = sim.time + 1; press("1"); sim.time = sim.time + 1; press("2") end
for i = 1, 30 do step(0.2) end   -- ~6 seconds out of combat
assert(k.unlocked.R and bound("R"), "R should be introduced after familiarity")
assert(not k.unlocked.F, "only one key at a time")
for i = 1, 30 do step(0.2) end
assert(not k.unlocked.F, "F waits until R is familiar")
for i = 1, 9 do sim.time = sim.time + 1; press("R") end
for i = 1, 30 do step(0.2) end
assert(k.unlocked.F and bound("F"))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_practice_window_is_safe_and_counts_separately(self) -> None:
        out = _run(r"""
cmd("layout compact")
sim.inCombat = true
cmd("keys practice")
assert(_G.LoganReadsKeyPractice == nil or not _G.LoganReadsKeyPractice:IsShown(), "no practice in combat")
sim.inCombat = false
cmd("keys practice")
local f = _G.LoganReadsKeyPractice
assert(f and f:IsShown() and f._kb == true, "practice captures the keyboard only while shown")
local keyDown = f._scripts.OnKeyDown
local p = nil
for i = 1, 6 do
	-- find the target by reading the info text through the module state
	local target = nil
	for _, fr in ipairs(sim.frames) do
		if fr._type == "FontString" and fr._text and #fr._text == 1 and string.find(fr._text, "^[%w]$") then target = fr._text end
	end
	keyDown(f, target)
end
local total = 0
for _, v in pairs(kbd().familiarity) do total = total + (v.practiced or 0) end
assert(total == 6, "six practice hits, got " .. total)
-- combat closes it at once
cmd("keys practice")
f = _G.LoganReadsKeyPractice
assert(f:IsShown())
fire("PLAYER_REGEN_DISABLED")
assert(not f:IsShown() and f._kb == false, "combat must close the practice window and release the keyboard")
print("OK")""")
        self.assertEqual(out, "OK")


@unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
class HunterPetCoachingTests(unittest.TestCase):
    PET_SETUP = r"""
cmd("layout compact")
sim.petExists = true; sim.petDead = false; sim.petHp = 100; sim.petHpMax = 100
fire("UNIT_PET", "player")
cmd("keys unlock T"); cmd("keys unlock G")
sim.hasTarget = true; sim.canAttack = true; sim.inCombat = true
sim.inRange = { ["Auto Shot"] = 1 }
sim.playerBuffs = { "Aspect of the Hawk" }
sim.targetDebuffs = { { name = "Hunter's Mark", caster = "player" }, { name = "Serpent Sting", caster = "player" } }
"""

    def test_pet_attack_prompt_and_manual_only_credit(self) -> None:
        out = _run(self.PET_SETUP + r"""
step(0.25)
assert(shownSuggestion() == "Pet Attack", tostring(shownSuggestion()))
local stars = LoganReadsPC.coach.starsTotal
-- the pet starts attacking on its own (aggressive stance): NO credit
fire("PET_ATTACK_START")
step(0.25)
assert(LoganReadsPC.coach.starsTotal == stars, "autonomous pet attack must not be credited")
-- the child presses T (the /petattack macro runs PetAttack) and the pet attacks: credit once
sim.time = sim.time + 1
_G.PetAttack()
fire("PET_ATTACK_START")
step(0.25)
assert(LoganReadsPC.coach.starsTotal == stars + 1, "manual pet attack earns credit")
step(0.25)
assert(LoganReadsPC.coach.starsTotal == stars + 1, "exactly once")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_pet_bar_clicks_count_as_manual_commands(self) -> None:
        out = _run(self.PET_SETUP + r"""
step(0.25)
assert(shownSuggestion() == "Pet Attack")
local stars = LoganReadsPC.coach.starsTotal
sim.time = sim.time + 1
_G.CastPetAction(1)           -- the child clicks the pet bar's Attack button
fire("PET_ATTACK_START")
step(0.25)
assert(LoganReadsPC.coach.starsTotal == stars + 1)
-- clicking another pet bar button (Follow) is not an attack command
sim.time = sim.time + 1
local before = LoganReadsPC.coach.starsTotal
_G.CastPetAction(2)
step(0.25)
assert(LoganReadsPC.coach.starsTotal == before)
print("OK")""")
        self.assertEqual(out, "OK")

    def test_pet_attack_key_is_a_pet_macro(self) -> None:
        out = _run(self.PET_SETUP + r"""
assert(bound("T") and btn("T"):GetAttribute("macrotext") == "/petattack")
assert(bound("G") and btn("G"):GetAttribute("macrotext") == "/petfollow")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_unsafe_targets_never_get_a_pet_prompt(self) -> None:
        out = _run(self.PET_SETUP + r"""
for _, case in ipairs({
	{ "elite", 5, false }, { "worldboss", 5, false }, { "normal", 9, false }, { "normal", 5, true } }) do
	sim.targetClass, sim.targetLevel, sim.targetIsPlayer = case[1], case[2], case[3]
	step(0.25)
	assert(shownSuggestion() ~= "Pet Attack", "unsafe target " .. case[1] .. " " .. case[2])
end
sim.targetClass, sim.targetLevel, sim.targetIsPlayer = "normal", 5, false
step(0.25)
assert(shownSuggestion() == "Pet Attack")
-- pet already on the target: nothing to teach
sim.petTarget, sim.petOnTarget, sim.petCombat = true, true, true
step(0.25)
assert(shownSuggestion() ~= "Pet Attack")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_hurt_pet_is_called_back(self) -> None:
        out = _run(self.PET_SETUP + r"""
sim.petTarget, sim.petOnTarget, sim.petCombat = true, true, true
sim.petHp = 20
sim.cooldowns["Mend Pet"] = { sim.time, 15 }   -- Mend Pet is on cooldown: the safe lesson is "call it back"
step(0.25)
assert(shownSuggestion() == "Pet Follow", tostring(shownSuggestion()))
local stars = LoganReadsPC.coach.starsTotal
_G.PetFollow()
step(0.25)
assert(LoganReadsPC.coach.starsTotal == stars + 1)
print("OK")""")
        self.assertEqual(out, "OK")

    def test_call_pet_feed_pet_and_revive(self) -> None:
        out = _run(r"""
cmd("layout compact")
sim.inCombat = false; sim.hasTarget = false
sim.petExists = false; sim.petDead = false
step(0.25)
assert(shownSuggestion() == "Call Pet", tostring(shownSuggestion()))
assert(bound("V") == false, "V is introduced later; before that it is a click")
sim.petExists = true; sim.petHp = 100; sim.petHpMax = 100; sim.petHappiness = 1
step(0.25)
assert(shownSuggestion() == "Feed Pet", tostring(shownSuggestion()))
sim.petBuffs = { "Feed Pet Effect" }
step(0.25)
assert(shownSuggestion() ~= "Feed Pet", "already feeding")
sim.petBuffs = {}; sim.petHappiness = 3
step(0.25)
assert(shownSuggestion() == nil, "a happy pet needs no prompt")
-- pet died and despawned: Revive Pet is prompted; the V key macro handles both Call Pet and Revive Pet
cmd("keys unlock V")
assert(bound("V") and btn("V"):GetAttribute("macrotext") == "/cast [nopet] Call Pet; [target=pet,dead] Revive Pet")
sim.petHappiness = 3
fire("COMBAT_LOG_EVENT_UNFILTERED", sim.time, "UNIT_DIED", nil, nil, 0, "Pet-1", "Cat", 0)
sim.petExists = false
sim.time = sim.time + 5
step(0.25)
assert(shownSuggestion() == "Revive Pet", tostring(shownSuggestion()))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_legacy_layout_has_no_pet_attack_or_follow(self) -> None:
        out = _run(r"""
sim.petExists = true; sim.petHp = 100; sim.petHpMax = 100
sim.hasTarget = true; sim.canAttack = true; sim.inCombat = true
sim.inRange = { ["Auto Shot"] = 1 }
sim.targetDebuffs = { { name = "Hunter's Mark", caster = "player" }, { name = "Serpent Sting", caster = "player" } }
step(0.25)
assert(shownSuggestion() ~= "Pet Attack" and shownSuggestion() ~= "Pet Follow")
assert(btn("T"):GetAttribute("macrotext") == "/cast Hunter's Mark", "legacy T is unchanged")
print("OK")""")
        self.assertEqual(out, "OK")


@unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
class WarriorLegacyLayoutTests(unittest.TestCase):
    def test_warrior_keeps_legacy_layout_and_cannot_migrate(self) -> None:
        out = _run(
            r"""
sim.knownSpells = { "Charge", "Rend", "Heroic Strike", "Hamstring" }
LoganReadsPC.coach.keys = true
fire("PLAYER_ENTERING_WORLD")
cmd("layout compact")
assert(kbd().layout == "legacy", "warriors have only the legacy layout")
assert(bound("H") and bound("C") and bound("R") and bound("1"))
assert(btn("3") == nil, "key 3 stays reserved on the warrior")
print("OK")""",
            class_token="WARRIOR",
        )
        self.assertEqual(out, "OK")


class StaticChecks(unittest.TestCase):
    def test_missing_audio_manifest_is_current(self) -> None:
        tool = ADDON / "tools" / "missing_audio_manifest.py"
        proc = subprocess.run(["python3", "-I", str(tool), "--check"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, "run: python3 addons/LoganReads/tools/missing_audio_manifest.py")

    def test_keys_file_is_in_the_toc_before_the_coach(self) -> None:
        toc = (ADDON / "LoganReads.toc").read_text(encoding="utf-8").splitlines()
        self.assertIn("LoganReads_Keys.lua", toc)
        self.assertLess(toc.index("LoganReads_Keys.lua"), toc.index("LoganReads_Coach.lua"))

    def test_no_modifier_or_movement_keys_in_the_coach_tables(self) -> None:
        text = COACH_LUA.read_text(encoding="utf-8")
        self.assertNotIn("SHIFT-", text)
        self.assertNotIn("CTRL-", text)
        self.assertNotIn("ALT-", text)


if __name__ == "__main__":
    unittest.main()
