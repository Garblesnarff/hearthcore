#!/usr/bin/env python3
"""Lua 5.1 tests for the LoganReads Combat Rogue coach profile (Lv 1-80).

Evidence level: MOCKED. The real addon Lua runs against the small WoW 3.3.5a API mock shared with the hunter,
keyboard and skinning tests. Nothing here proves client behaviour; see docs/lantern/CLIENT_VERIFICATION_CHECKLIST.md.

Covers: every rogue rule (tab, eat, poison reminder, move closer, Kick/Gouge interrupts, Evasion, Cheap Shot from
Stealth, Blade Flurry, Riposte, Adrenaline Rush, Killing Spree, Slice and Dice, Rupture, Eviscerate, Sinister
Strike), combo point logic, macro texts (no auto-attack before Cheap Shot or Gouge), keys bound only once learned,
movement/essential keys untouched, the compact keyboard progression, voice truthfulness and the profession arbiter.
"""

from __future__ import annotations

import importlib.util
import subprocess
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("_lr_kbd_rogue", Path(__file__).with_name("test_loganreads_keyboard.py"))
_kbd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_kbd)
_run_pure, LUA_BIN, ADDON = _kbd._run_pure, _kbd.LUA_BIN, _kbd.ADDON

_skin_spec = importlib.util.spec_from_file_location(
    "_lr_skin_rogue", Path(__file__).with_name("test_loganreads_skinning_phase1.py")
)
_skin = importlib.util.module_from_spec(_skin_spec)
_skin_spec.loader.exec_module(_skin)

NEEDS_LUA = unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")

ROGUE_SETUP = r"""
-- rogue-only WoW 3.3.5a API mock
sim.playerLevel = 80
sim.cp = 0
sim.stealthed = false
sim.casting = nil        -- { spellName, notInterruptible }
sim.channel = nil
sim.mhEnchant = false
sim.mhWeapon = true
sim.bagItems = {}
_G.UnitLevel = function(u)
	if u == "player" then return sim.playerLevel end
	if u == "pet" then return sim.petLevel end
	return sim.targetLevel
end
_G.GetComboPoints = function(unit, target) return sim.cp end
_G.IsStealthed = function() return sim.stealthed end
_G.UnitCastingInfo = function(u)
	local c = sim.casting
	if u == "target" and c then return c[1], nil, nil, nil, 0, 1000, false, 7, c[2] end
	return nil
end
_G.UnitChannelInfo = function(u)
	local c = sim.channel
	if u == "target" and c then return c[1], nil, nil, nil, 0, 1000, false, c[2] end
	return nil
end
_G.GetWeaponEnchantInfo = function()
	if sim.mhEnchant then return 1, 3600000, 0, nil, nil, nil end
	return nil, nil, nil, nil, nil, nil
end
_G.GetInventoryItemLink = function(unit, slot)
	if unit == "player" and slot == 16 and sim.mhWeapon then return "|cffffffff|Hitem:2092:0:0:0:0:0:0:0|h[Worn Dagger]|h|r" end
	return nil
end
_G.GetItemCount = function(name) return sim.bagItems[name] or 0 end

local ROGUE_ALL = { "Sinister Strike", "Eviscerate", "Stealth", "Gouge", "Evasion", "Slice and Dice", "Kick", "Sprint",
	"Rupture", "Cheap Shot", "Riposte", "Blade Flurry", "Adrenaline Rush", "Killing Spree", "Poisons" }
local function learn(list) sim.knownSpells = list; fire("PLAYER_ENTERING_WORLD") end
local function idxOf(name) for i, n in ipairs(sim.knownSpells) do if n == name then return i end end return nil end
local function fight(hp)
	sim.hasTarget = true; sim.targetDead = false; sim.canAttack = true; sim.inCombat = true
	sim.targetHp = hp or 100; sim.targetHpMax = 100
	sim.inRange = { ["Sinister Strike"] = 1 }
	sim.interactDist = 0
end
local function quiet()   -- isolate the rotation: no parry proc, big cooldowns busy
	sim.usable["Riposte"] = false
	sim.cooldowns["Adrenaline Rush"] = { sim.time, 300 }
	sim.cooldowns["Killing Spree"] = { sim.time, 120 }
	sim.cooldowns["Blade Flurry"] = { sim.time, 120 }
end
local function expect(want, why)
	step(0.25)
	local got = shownSuggestion()
	assert(got == want, (why or "") .. ": expected " .. tostring(want) .. ", got " .. tostring(got))
end
local function stars() return LoganReadsPC.coach.starsTotal end
"""


def _run(script: str) -> str:
    return _kbd._run(ROGUE_SETUP + script, class_token="ROGUE")


@NEEDS_LUA
class RogueKeysAndBars(unittest.TestCase):
    def test_keys_bind_only_once_learned_and_macros_are_safe(self) -> None:
        out = _run(r"""
sim.playerLevel = 1
learn({ "Sinister Strike", "Eviscerate", "Stealth" })
assert(bound("1") and bound("2"), "Sinister Strike and Eviscerate are bound at level 1")
for _, k in ipairs({ "3", "4", "5", "6", "C", "R", "T", "V", "H" }) do
	assert(not bound(k), "unlearned key " .. k .. " must stay unbound")
end
assert(sim.bindings.R == "REPLY" and sim.bindings.C == "TOGGLECHARACTER0" and sim.bindings.V == "NAMEPLATES")
assert(sim.bindings.Q == "STRAFELEFT", "Q (strafe-left) is never touched by default")
for _, k in ipairs({ "W", "A", "S", "D", "Q", "E", "B", "M" }) do assert(btn(k) == nil, "no key button for " .. k) end
local want = {
	["1"] = "/startattack\n/cast Sinister Strike",
	["2"] = "/startattack\n/cast Eviscerate",
	["3"] = "/cast Slice and Dice",
	["4"] = "/startattack\n/cast Rupture",
	["5"] = "/startattack\n/cast Riposte",
	["6"] = "/cast Adrenaline Rush",
	R = "/startattack\n/cast Kick",
	T = "/cast Gouge",
	V = "/cast Evasion",
	H = "/cast Sprint",
	C = "/cast [nostealth] Stealth; Cheap Shot",
}
for k, m in pairs(want) do
	assert(btn(k):GetAttribute("macrotext") == m, "macro for " .. k .. ": " .. tostring(btn(k):GetAttribute("macrotext")))
end
assert(not string.find(btn("C"):GetAttribute("macrotext"), "startattack", 1, true), "auto-attack would break Stealth")
assert(not string.find(btn("T"):GetAttribute("macrotext"), "startattack", 1, true), "auto-attack would break Gouge")
-- level 80: every rogue key is bound, movement keys still untouched
sim.playerLevel = 80
learn(ROGUE_ALL)
for _, k in ipairs({ "1", "2", "3", "4", "5", "6", "C", "R", "T", "V", "H" }) do assert(bound(k), "key " .. k .. " bound at 80") end
assert(sim.bindings.Q == "STRAFELEFT")
-- action bars: Bar 1 holds 1-6, bottom-left holds the letters and the clicked talents
local slots = { [1] = "Sinister Strike", [2] = "Eviscerate", [3] = "Slice and Dice", [4] = "Rupture", [5] = "Riposte",
	[6] = "Adrenaline Rush", [61] = "Cheap Shot", [62] = "Kick", [63] = "Gouge", [64] = "Evasion", [65] = "Sprint",
	[70] = "Blade Flurry", [71] = "Killing Spree" }
for slot, name in pairs(slots) do
	assert(sim.actionSlots[slot] == idxOf(name), name .. " should be on slot " .. slot)
end
print("OK")""")
        self.assertEqual(out, "OK")

    def test_stealth_page_is_never_filled(self) -> None:
        out = _run(r"""
learn(ROGUE_ALL)
sim.actionSlots = {}
sim.stealthed = true
cmd("bars")
for n = 1, 6 do assert(sim.actionSlots[n] == nil, "Bar 1 slot " .. n .. " must wait while Stealth pages the bar") end
assert(sim.actionSlots[62] == idxOf("Kick"), "bottom-left bar is not paged by Stealth")
sim.stealthed = false
cmd("bars")
assert(sim.actionSlots[1] == idxOf("Sinister Strike") and sim.actionSlots[6] == idxOf("Adrenaline Rush"))
print("OK")""")
        self.assertEqual(out, "OK")


@NEEDS_LUA
class RogueRotation(unittest.TestCase):
    def test_combo_points_slice_and_dice_rupture_eviscerate(self) -> None:
        out = _run(r"""
learn(ROGUE_ALL); quiet(); fight(100)
sim.cp = 0
expect("Sinister Strike", "no combo points: build")
local s0 = stars()
fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Sinister Strike")
assert(stars() == s0 + 1, "pressing the suggested strike earns a star")
sim.cp = 1
expect("Slice and Dice", "1 combo point and no Slice and Dice")
sim.playerBuffs = { "Slice and Dice" }
expect("Sinister Strike", "Slice and Dice up, 1 point: keep building")
sim.cp = 4
expect("Rupture", "4 points, Slice and Dice up, healthy enemy")
sim.targetDebuffs = { { name = "Rupture", caster = "player" } }
expect("Eviscerate", "our Rupture is already ticking")
sim.targetDebuffs = { { name = "Rupture", caster = "party1" } }
expect("Rupture", "another player's Rupture does not count")
sim.targetDebuffs = {}
sim.targetHp = 45
expect("Eviscerate", "under half health: no Rupture")
sim.playerBuffs = {}
sim.cp = 4; sim.targetHp = 100
expect("Slice and Dice", "Slice and Dice comes before any finisher")
sim.cp = 2; sim.targetHp = 30
expect("Eviscerate", "2 points on an almost beaten enemy (no Slice and Dice under 35%)")
sim.playerBuffs = { "Slice and Dice" }
sim.targetHp = 80
expect("Sinister Strike", "2 points on a healthy enemy: keep building")
sim.cp = 5
sim.usable["Rupture"] = false; sim.usable["Eviscerate"] = false
expect(nil, "5 points and no energy for a finisher: wait, never waste points")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_riposte_and_big_cooldowns(self) -> None:
        out = _run(r"""
learn(ROGUE_ALL); quiet(); fight(100)
sim.playerBuffs = { "Slice and Dice" }
sim.usable["Riposte"] = nil
expect("Riposte", "usable right after a parry")
sim.usable["Riposte"] = false
sim.cooldowns["Adrenaline Rush"] = nil
expect("Adrenaline Rush", "healthy enemy")
sim.playerBuffs = { "Slice and Dice", "Adrenaline Rush" }
expect("Sinister Strike", "Adrenaline Rush already running")
sim.playerBuffs = { "Slice and Dice" }
sim.cooldowns["Adrenaline Rush"] = { sim.time, 300 }
sim.cooldowns["Killing Spree"] = nil
expect("Killing Spree", "Adrenaline Rush busy, Killing Spree ready")
sim.targetHp = 50
expect("Sinister Strike", "one half-beaten enemy: save the big cooldowns")
sim.inCombat = false
sim.targetHp = 100
expect("Sinister Strike", "big cooldowns only in combat")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_two_attackers_evasion_then_blade_flurry(self) -> None:
        out = _run(r"""
learn(ROGUE_ALL); quiet(); fight(50)
sim.playerBuffs = { "Slice and Dice" }
fire("PLAYER_REGEN_DISABLED")
fire("COMBAT_LOG_EVENT_UNFILTERED", sim.time, "SWING_DAMAGE", "Mob-1", "Wolf", 0, "Player-1", "Me", 0)
fire("COMBAT_LOG_EVENT_UNFILTERED", sim.time, "SWING_DAMAGE", "Mob-2", "Wolf", 0, "Player-1", "Me", 0)
expect("Evasion", "two enemies hitting us")
sim.playerBuffs = { "Slice and Dice", "Evasion" }
sim.cooldowns["Blade Flurry"] = nil
expect("Blade Flurry", "two enemies: hit them both")
sim.playerBuffs = { "Slice and Dice", "Evasion", "Blade Flurry" }
sim.cooldowns["Adrenaline Rush"] = nil
expect("Adrenaline Rush", "two enemies, even on a half-beaten target")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_low_health_evasion(self) -> None:
        out = _run(r"""
learn(ROGUE_ALL); quiet(); fight(100)
sim.playerBuffs = { "Slice and Dice" }
sim.playerHp = 40
expect("Evasion", "low health")
sim.playerBuffs = { "Slice and Dice", "Evasion" }
expect("Sinister Strike", "Evasion already up")
sim.playerBuffs = { "Slice and Dice" }
sim.cooldowns["Evasion"] = { sim.time, 300 }
expect("Sinister Strike", "Evasion busy")
sim.playerHp = 50
sim.cooldowns["Evasion"] = nil
expect("Sinister Strike", "45% is the line")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_kick_and_gouge_interrupts(self) -> None:
        out = _run(r"""
learn(ROGUE_ALL); quiet(); fight(100)
sim.playerBuffs = { "Slice and Dice" }
sim.casting = { "Fireball", false }
expect("Kick", "an enemy spell can be stopped")
local s0 = stars()
fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Kick")
assert(stars() == s0 + 1)
sim.casting = { "Fireball", true }
expect("Sinister Strike", "a spell that cannot be stopped is ignored")
sim.casting = nil
sim.channel = { "Mind Flay", nil }
expect("Kick", "channelled spells can be kicked too")
sim.cooldowns["Kick"] = { sim.time, 10 }
expect("Gouge", "Kick busy: Gouge stops the spell")
sim.channel = nil
expect("Sinister Strike", "nothing to stop")
-- levels 6-11: Gouge is the only interrupt
learn({ "Sinister Strike", "Eviscerate", "Stealth", "Gouge", "Evasion" })
sim.cooldowns["Kick"] = nil
sim.casting = { "Heal", nil }
expect("Gouge", "Kick not learned yet")
sim.casting = nil
-- out of reach: move closer, never a melee prompt
sim.casting = { "Fireball", false }
sim.inRange = { ["Sinister Strike"] = 0 }
expect("Move closer!", "too far to interrupt")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_stealth_opener_cheap_shot(self) -> None:
        out = _run(r"""
learn(ROGUE_ALL); quiet(); fight(100)
sim.inCombat = false
sim.stealthed = true
expect("Cheap Shot", "sneaking and in reach")
local s0 = stars()
fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Cheap Shot")
assert(stars() == s0 + 1, "the opener earns a star")
sim.inRange = { ["Sinister Strike"] = 0 }
expect("Move closer!", "sneaking but too far")
sim.inRange = { ["Sinister Strike"] = 1 }
sim.stealthed = false
expect("Sinister Strike", "no opener without Stealth")
-- before level 26 there is no Cheap Shot: sneaking still gets a normal strike
learn({ "Sinister Strike", "Eviscerate", "Stealth" })
sim.stealthed = true
expect("Sinister Strike", "Cheap Shot not learned")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_tab_and_eat(self) -> None:
        out = _run(r"""
learn(ROGUE_ALL)
sim.inCombat = true; sim.hasTarget = false
expect("Find a foe!", "fighting with nothing targeted")
sim.inCombat = false; sim.playerHp = 40
expect("Eat!", "hurt after the fight")
sim.playerHp = 100
sim.mhEnchant = true
expect(nil, "nothing to do")
print("OK")""")
        self.assertEqual(out, "OK")


@NEEDS_LUA
class RoguePoisonReminder(unittest.TestCase):
    def test_poison_reminder_conditions_and_voice(self) -> None:
        out = _run(r"""
learn(ROGUE_ALL)
sim.inCombat = false; sim.hasTarget = false; sim.targetDead = false
sim.playerLevel = 20
sim.bagItems["Instant Poison"] = 5
sim.playedFiles = {}
expect("Poison your weapon!", "level 20, poison in the bags, bare blade")
local f = sim.playedFiles[#sim.playedFiles]
assert(f and string.find(f, "poison.mp3", 1, true), "poison voice line: " .. tostring(f))
sim.mhEnchant = true
expect(nil, "poison already on the blade")
sim.mhEnchant = false
sim.playerLevel = 19
expect(nil, "too young for poisons")
sim.playerLevel = 20
sim.bagItems = {}
expect(nil, "nothing to put on the blade")
sim.bagItems["Deadly Poison II"] = 1
expect("Poison your weapon!", "any poison rank counts")
sim.stealthed = true
expect(nil, "not while sneaking")
sim.stealthed = false
sim.mhWeapon = false
expect(nil, "no weapon in the main hand")
sim.mhWeapon = true
sim.playerBuffs = { "Food" }
expect(nil, "not while eating")
sim.playerBuffs = {}
sim.inCombat = true
expect("Find a foe!", "never in combat")
sim.inCombat = false
sim.hasTarget = true; sim.targetDead = true
expect(nil, "a targeted corpse keeps the screen free for loot and skinning")
sim.targetDead = false; sim.canAttack = true; sim.inRange = { ["Sinister Strike"] = 0 }
expect("Move closer!", "a live enemy outranks the reminder")
print("OK")""")
        self.assertEqual(out, "OK")


@NEEDS_LUA
class RogueProfessionArbiter(unittest.TestCase):
    def test_skin_prompt_on_a_corpse_wins_over_the_poison_reminder(self) -> None:
        prelude = _skin.HARNESS.split("-- 1. Opt-in")[0]
        self.assertIn('return "HUNTER", "HUNTER"', prelude)
        prelude = prelude.replace('return "HUNTER", "HUNTER"', 'return "ROGUE", "ROGUE"')
        script = r"""
_G.UnitLevel = function() return 20 end
_G.GetWeaponEnchantInfo = function() return nil end
_G.GetInventoryItemLink = function(unit, slot) if slot == 16 then return "item:2092" end return nil end
sim.items["Instant Poison"] = 3
sim.skillLines = {
	{ name = "Professions", isHeader = true, rank = 0, max = 0 },
	{ name = "Skinning", isHeader = false, rank = 30, max = 75 },
}
sim.items[7005] = 1
fire("SKILL_LINES_CHANGED")
fire("BAG_UPDATE")
LoganReadsCoach.command("skin on")
sim.hasTarget = true
sim.targetDead = true
sim.targetGuid = "Mob-Beast-1"
sim.tooltipLines = { { text = "Young Nightsaber" }, { text = "Skinnable", r = 1, g = 0.5, b = 0.25 } }
step(0.25)
assert(shown() == "You can skin this beast!", "corpse prompt must win, got " .. tostring(shown()))
sim.hasTarget = false; sim.targetDead = false; sim.targetGuid = nil
step(0.25)
assert(shown() == "Poison your weapon!", "reminder after the corpse is gone, got " .. tostring(shown()))
print("OK")"""
        env = {
            "PROF_LUA": str(ADDON / "LoganReads_Prof.lua"),
            "COACH_LUA": str(ADDON / "LoganReads_Coach.lua"),
            "AUDIO_LUA": str(ADDON / "LoganReads_Coach_Audio.lua"),
        }
        proc = subprocess.run([LUA_BIN, "-e", prelude + script], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertEqual(proc.stdout.strip(), "OK")


@NEEDS_LUA
class RogueCompactLayout(unittest.TestCase):
    def test_compact_rogue_layout_is_valid_and_staged(self) -> None:
        out = _run_pure(r"""
local map = K.COMPACT.ROGUE
assert(map, "rogue compact layout exists")
assert(#K.validateLayout(map) == 0, table.concat(K.validateLayout(map), ";"))
for _, k in ipairs(K.STAGE_KEYS[1]) do assert(map[k], "missing stage 1 key " .. k) end
local allowed = {}
for s = 1, 3 do for _, k in ipairs(K.STAGE_KEYS[s]) do allowed[k] = true end end
for k in pairs(map) do assert(allowed[k], "key outside the progression: " .. k) end
for _, bad in ipairs({ "W", "A", "S", "D", "Q", "E", "B", "M", "H", "SPACE", "ESCAPE", "TAB" }) do assert(not map[bad], bad) end
-- the rogue never uses Q, even after a parent approves Q
local s = K.ensure({}); s.layout = "compact"
local known = { ["Killing Spree"] = true }
for _, n in pairs(map) do known[n] = true end
local d = K.desired(s, "ROGUE", {}, known)
assert(d.Q == nil and d.R == nil, "letters wait; Q is never used")
assert(d["1"] == "Sinister Strike" and d["2"] == "Eviscerate" and d["3"] == "Slice and Dice" and d["4"] == "Rupture")
local ok = K.unlock(s, "Q", "ROGUE")
assert(not ok, "Q is refused")
K.approveQ(s)
assert(K.desired(s, "ROGUE", {}, known).Q == nil, "rogue never binds Q, even approved")
-- manual by default: a READY key is only proposed
local s2 = K.ensure({}); s2.layout = "compact"
s2.familiarity["1"] = { pressed = 9 }; s2.familiarity["2"] = { pressed = 9 }
assert(K.proposal(s2, "ROGUE", known) == "R")
assert(K.nextIntroduction(s2, "ROGUE", known) == nil, "nothing unlocks without a parent")
-- a young rogue (Lv 8) is offered Evasion first: unlearned letters are skipped
local young = { ["Sinister Strike"] = true, ["Eviscerate"] = true, ["Gouge"] = true, ["Evasion"] = true }
assert(K.proposal(s2, "ROGUE", young) == "F")
-- number keys can never be locked
assert(select(1, K.lock(s2, "1")) == false)
print("OK")""")
        self.assertEqual(out, "OK")

    def test_migration_unlock_and_exact_restore(self) -> None:
        out = _run(r"""
learn(ROGUE_ALL)
cmd("layout compact")
assert(kbd().layout == "compact")
for _, k in ipairs({ "1", "2", "3", "4", "5", "6" }) do assert(bound(k), "number key " .. k) end
assert(btn("4"):GetAttribute("macrotext") == "/startattack\n/cast Rupture")
assert(btn("6"):GetAttribute("macrotext") == "/cast Adrenaline Rush")
-- legacy letters go back to their original use until a parent unlocks them
assert(sim.bindings.R == "REPLY" and sim.bindings.C == "TOGGLECHARACTER0" and sim.bindings.V == "NAMEPLATES")
assert(not bound("H") and not bound("T"))
cmd("keys unlock R"); assert(bound("R") and btn("R"):GetAttribute("macrotext") == "/startattack\n/cast Kick")
cmd("keys unlock F"); assert(bound("F") and btn("F"):GetAttribute("macrotext") == "/cast Evasion")
cmd("keys unlock Z"); assert(bound("Z") and btn("Z"):GetAttribute("macrotext") == "/cast Gouge")
cmd("keys unlock X"); assert(bound("X") and btn("X"):GetAttribute("macrotext") == "/cast Blade Flurry")
assert(LoganReadsPC.coach.savedBindings.X == "SITORSTAND")
cmd("keys unlock C"); assert(bound("C") and btn("C"):GetAttribute("macrotext") == "/cast [nostealth] Stealth; Cheap Shot")
cmd("keys unlock Q"); assert(sim.bindings.Q == "STRAFELEFT", "Q is refused")
cmd("keys approve Q"); assert(sim.bindings.Q == "STRAFELEFT", "the rogue never takes strafe-left, even approved")
cmd("keys revoke Q")
cmd("keys lock 1"); assert(bound("1"), "number keys cannot be locked")
cmd("keys lock X"); assert(sim.bindings.X == "SITORSTAND", "locking gives X back")
cmd("layout restore")
assert(kbd().layout == "legacy")
assert(bound("H") and bound("T") and bound("V") and bound("R") and bound("C"), "legacy rogue keys are back")
assert(not bound("F") and not bound("Z"))
cmd("keys off")
local ok, k = same(sim.bindings, ORIGINAL)
assert(ok, "binding not restored: " .. tostring(k))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_voice_matches_real_binding(self) -> None:
        out = _run(r"""
learn(ROGUE_ALL)
LoganReadsPC.coach.override = 1   -- level 1 clips: "Press <key>! <Ability>!"
cmd("layout compact")              -- Evasion moves to F, which is not introduced yet
quiet(); fight(100)
sim.playerBuffs = { "Slice and Dice" }
sim.playerHp = 40
sim.playedFiles = {}; sim.time = sim.time + 10
step(0.25)
assert(shownSuggestion() == "Evasion", tostring(shownSuggestion()))
local f = sim.playedFiles[#sim.playedFiles]
assert(f and string.find(f, "L2_evasion", 1, true), "must not say 'Press V': " .. tostring(f))
sim.playerHp = 100
sim.playedFiles = {}; sim.time = sim.time + 10
step(0.25)
assert(shownSuggestion() == "Sinister Strike", tostring(shownSuggestion()))
f = sim.playedFiles[#sim.playedFiles]
assert(f and string.find(f, "L1_sinisterstrike", 1, true), "key 1 is bound, 'Press 1' is true: " .. tostring(f))
print("OK")""")
        self.assertEqual(out, "OK")


class RogueStaticChecks(unittest.TestCase):
    def test_every_rogue_slug_has_both_clips_and_a_generator_line(self) -> None:
        import ast
        import re

        coach = (ADDON / "LoganReads_Coach.lua").read_text(encoding="utf-8")
        audio = (ADDON / "LoganReads_Coach_Audio.lua").read_text(encoding="utf-8")
        tree = ast.parse((ADDON / "tools" / "make_coach_audio.py").read_text(encoding="utf-8"))
        lines = next(ast.literal_eval(n.value) for n in tree.body
                     if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "LINES")
        rogue = coach[coach.index("\tROGUE = {"):coach.index("local EMPTY_PROFILE")]
        slugs = set(re.findall(r'slug\s*=\s*"([a-z0-9_]+)"', rogue))
        self.assertGreaterEqual(len(slugs), 12)
        for slug in sorted(slugs):
            for lvl in ("L1_", "L2_"):
                self.assertIn(f'["{lvl}{slug}"] = true', audio)
                self.assertIn(lvl + slug, lines)
        self.assertIn('["poison"] = true', audio)
        self.assertEqual(lines["poison"], "Poison your weapon!")

    def test_rogue_profile_never_lists_movement_or_reserved_keys(self) -> None:
        import re

        coach = (ADDON / "LoganReads_Coach.lua").read_text(encoding="utf-8")
        rogue = coach[coach.index("\tROGUE = {"):coach.index("local EMPTY_PROFILE")]
        keys = re.findall(r'key\s*=\s*"([^"]+)"', rogue)
        self.assertEqual(sorted(keys), sorted(["C", "R", "T", "V", "H", "1", "2", "3", "4", "5", "6"]))
        for bad in ("W", "A", "S", "D", "Q", "E", "B", "M"):
            self.assertNotIn(bad, keys)


if __name__ == "__main__":
    unittest.main()
