#!/usr/bin/env python3
"""Deterministic Lua 5.1 syntax & simulation tests for LoganReads multi-class Coach (Warrior & Hunter)."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
COACH_LUA = REPO_ROOT / "addons" / "LoganReads" / "LoganReads_Coach.lua"
AUDIO_LUA = REPO_ROOT / "addons" / "LoganReads" / "LoganReads_Coach_Audio.lua"


def _find_lua() -> str | None:
    for cand in ("lua5.1", "luajit", "lua"):
        found = shutil.which(cand)
        if found:
            return found
    return None


LUA_BIN = _find_lua()

HARNESS = r"""
local CLASS_TOKEN = assert(os.getenv("TEST_CLASS"), "TEST_CLASS required")

-- Minimal WoW 3.3.5a API mock
_G.DEFAULT_CHAT_FRAME = { messages = {}, AddMessage = function(self, m) table.insert(self.messages, m) end }
_G.UIParent = {}
_G.TargetFrame = { GetWidth = function() return 100 end, GetHeight = function() return 50 end, SetScale = function() end }
_G.WorldFrame = { GetChildren = function() return end }
_G.date = os.date

local sim = {
	time = 100,
	inCombat = false,
	combatLockdown = false,
	hasTarget = false,
	targetDead = false,
	canAttack = false,
	targetHp = 100,
	targetHpMax = 100,
	playerHp = 100,
	playerHpMax = 100,
	playerPower = 100,
	playerPowerMax = 100,
	creatureType = "Beast",
	stance = 0,
	petExists = false,
	petDead = false,
	petHp = 100,
	petHpMax = 100,
	petBuffs = {},
	playerBuffs = {},
	targetDebuffs = {}, -- list of {name, caster}
	knownSpells = {},   -- ordered list of spell names
	cooldowns = {},     -- spell -> {start, dur}
	usable = {},        -- spell -> bool (default true if known)
	inRange = {},       -- spell -> 1 or 0
	currentSpell = {},  -- spell -> bool
	autoRepeat = {},    -- spell -> bool
	targetTargetingPlayer = false,
	bindings = {},
	bindingSet = 1,
	actionSlots = {},
	cursorSpell = nil,
	sounds = {},
	playedFiles = {},
	frames = {},
	events = {},
}

local function makeWidget(wtype, name)
	local f = {
		_type = wtype,
		_name = name,
		_attrs = {},
		_shown = false,
		_scripts = {},
		_points = {},
		_alpha = 1,
		GetName = function(self) return self._name end,
		SetAttribute = function(self, k, v) self._attrs[k] = v end,
		GetAttribute = function(self, k) return self._attrs[k] end,
		Show = function(self) self._shown = true end,
		Hide = function(self) self._shown = false end,
		IsShown = function(self) return self._shown end,
		SetWidth = function() end,
		SetHeight = function() end,
		SetSize = function() end,
		SetPoint = function(self, ...) self._points = { ... } end,
		SetAllPoints = function() end,
		GetPoint = function(self) return "CENTER", UIParent, "CENTER", 0, 0 end,
		ClearAllPoints = function() end,
		SetFrameStrata = function() end,
		SetFrameLevel = function() end,
		SetMovable = function() end,
		EnableMouse = function() end,
		RegisterForDrag = function() end,
		StartMoving = function() end,
		StopMovingOrSizing = function() end,
		SetClampedToScreen = function() end,
		SetAlpha = function(self, a) self._alpha = a end,
		SetTexture = function() end,
		SetVertexColor = function() end,
		SetTexCoord = function() end,
		SetBlendMode = function() end,
		SetFont = function() end,
		SetText = function(self, t) self._text = t end,
		GetText = function(self) return self._text end,
		SetTextColor = function() end,
		SetJustifyH = function() end,
		SetWordWrap = function() end,
		SetScript = function(self, ev, fn) self._scripts[ev] = fn end,
		RegisterEvent = function(self, ev) sim.events[ev] = self end,
		CreateTexture = function(self) return makeWidget("Texture") end,
		CreateFontString = function(self) return makeWidget("FontString") end,
	}
	if name then _G[name] = f end
	table.insert(sim.frames, f)
	return f
end

_G.CreateFrame = function(wtype, name, parent, template) return makeWidget(wtype, name) end
_G.UnitClass = function() return CLASS_TOKEN, CLASS_TOKEN end
_G.GetTime = function() return sim.time end
_G.UnitAffectingCombat = function() return sim.inCombat end
_G.InCombatLockdown = function() return sim.combatLockdown end
_G.UnitExists = function(u)
	if u == "target" then return sim.hasTarget end
	if u == "pet" then return sim.petExists end
	return true
end
_G.UnitIsDead = function(u)
	if u == "target" then return sim.targetDead end
	if u == "pet" then return sim.petDead end
	return false
end
_G.UnitCanAttack = function() return sim.canAttack end
_G.UnitHealth = function(u)
	if u == "target" then return sim.targetHp end
	if u == "pet" then return sim.petHp end
	return sim.playerHp
end
_G.UnitHealthMax = function(u)
	if u == "target" then return sim.targetHpMax end
	if u == "pet" then return sim.petHpMax end
	return sim.playerHpMax
end
_G.UnitPower = function() return sim.playerPower end
_G.UnitPowerMax = function() return sim.playerPowerMax end
_G.UnitCreatureType = function() return sim.creatureType end
_G.GetShapeshiftForm = function() return sim.stance end
_G.UnitGUID = function(u)
	if u == "player" then return "Player-1" end
	if u == "pet" and sim.petExists then return "Pet-1" end
	return nil
end
_G.UnitIsUnit = function(a, b)
	if a == "targettarget" and b == "player" then return sim.targetTargetingPlayer end
	return a == b
end
_G.UnitBuff = function(u, i)
	local list = (u == "pet") and sim.petBuffs or sim.playerBuffs
	return list[i]
end
_G.UnitDebuff = function(u, i)
	local d = sim.targetDebuffs[i]
	if not d then return nil end
	return d.name, nil, nil, nil, nil, nil, nil, d.caster
end
_G.GetNumSpellTabs = function() return 1 end
_G.GetSpellTabInfo = function() return "General", nil, 0, #sim.knownSpells end
_G.GetSpellName = function(i) return sim.knownSpells[i] end
_G.GetSpellInfo = function(name) return name, "", "Interface\\Icons\\Temp" end
_G.GetSpellTexture = function(name) return "Interface\\Icons\\Temp" end
_G.GetSpellCooldown = function(name)
	local cd = sim.cooldowns[name]
	if cd then return cd[1], cd[2], 1 end
	return 0, 0, 1
end
_G.IsUsableSpell = function(name)
	if sim.usable[name] == false then return nil, true end
	return 1, nil
end
_G.IsSpellInRange = function(name) return sim.inRange[name] end
_G.CheckInteractDistance = function() return sim.interactDist or 0 end
_G.IsCurrentSpell = function(name) return sim.currentSpell[name] == true end
_G.IsAutoRepeatSpell = function(name) return sim.autoRepeat[name] == true end
_G.GetBindingAction = function(k) return sim.bindings[k] or "" end
_G.SetBinding = function(k, act) sim.bindings[k] = act or "" end
_G.GetCurrentBindingSet = function() return sim.bindingSet end
_G.LoadBindings = function(s) sim.bindingSet = s end
_G.SaveBindings = function(s) sim.bindingSet = s end
_G.GetActionInfo = function(slot)
	local id = sim.actionSlots[slot]
	if id then return "spell", id end
	return nil
end
_G.ClearCursor = function() sim.cursorSpell = nil end
_G.PickupSpell = function(idx) sim.cursorSpell = idx end
_G.PlaceAction = function(slot) sim.actionSlots[slot] = sim.cursorSpell end
_G.PlaySound = function(s) table.insert(sim.sounds, s) end
_G.PlaySoundFile = function(f) table.insert(sim.playedFiles, f) end
_G.GetRaidTargetIndex = function() return nil end
_G.SetRaidTarget = function() end
_G.GetCVarBool = function() return false end
_G.SetCVar = function() end

-- Load audio manifest & coach
dofile(os.getenv("AUDIO_LUA"))
dofile(os.getenv("COACH_LUA"))

_G.LoganReadsPC = { enabled = true, coach = { on = true, stage = "B", keys = false } }

local function fire(ev, ...)
	local f = sim.events[ev]
	assert(f and f._scripts.OnEvent, "missing handler for " .. ev)
	f._scripts.OnEvent(f, ev, ...)
end

local function step(dt)
	sim.time = sim.time + (dt or 0.25)
	local drv = _G.LoganReadsCoachDriver
	drv._scripts.OnUpdate(drv, dt or 0.25)
end

local function currentShownName()
	local f = _G.LoganReadsCoachBig
	if not f or not f:IsShown() then return nil end
	for _, fr in ipairs(sim.frames) do
		if fr._type == "FontString" and fr._text and fr._text ~= "" then
			-- handled via big.name below
		end
	end
	return _G.LoganReadsCoachBigName
end

-- Helper: read displayed suggestion name via last played voice or coach big frame text
-- Since big.name is local, expose via FontString capture on LoganReadsCoachBig:
local bigTexts = {}
local origCreate = _G.LoganReadsCoachEvents
fire("ADDON_LOADED", "LoganReads")

-- Capture big.name (the 2nd FontString created on LoganReadsCoachFrame: key, name)
local bigFrame = _G.LoganReadsCoachFrame
assert(bigFrame, "LoganReadsCoachFrame not created; chat=" .. table.concat(_G.DEFAULT_CHAT_FRAME.messages, " | "))
assert(not bigFrame:IsShown(), "LoganReadsCoachFrame must be hidden on startup")

-- Find the FontString that receives ability names by inspecting sim.frames created right after bigFrame
local bigIdx
for i, fr in ipairs(sim.frames) do
	if fr == bigFrame then bigIdx = i break end
end
local bigFontStrings = {}
for i = bigIdx + 1, #sim.frames do
	if sim.frames[i]._type == "FontString" then
		table.insert(bigFontStrings, sim.frames[i])
	end
	if #bigFontStrings >= 2 then break end
end
local bigNameFS = bigFontStrings[2]

local function shownSuggestion()
	if not bigFrame:IsShown() then return nil end
	return bigNameFS._text
end

if CLASS_TOKEN == "HUNTER" then
	-- 1. Verify Kaleb Lv 4 spells
	sim.knownSpells = { "Aspect of the Monkey", "Serpent Sting", "Auto Shot", "Raptor Strike" }
	fire("PLAYER_ENTERING_WORLD")

	-- Check macros on secure buttons
	assert(_G.LoganReadsCoachKey3:GetAttribute("macrotext") == "/cast !Auto Shot", "Auto Shot macro mismatch")
	assert(_G.LoganReadsCoachKey2:GetAttribute("macrotext") == "/startattack\n/cast Raptor Strike", "Raptor Strike macro mismatch")
	assert(_G.LoganReadsCoachKeyR:GetAttribute("macrotext") == "/cast Serpent Sting", "Serpent Sting macro mismatch")

	-- Check action bar placement with Aspect active (stance == 2 MUST NOT skip or shift to slot 73+!)
	sim.stance = 2
	LoganReadsCoach.command("bars")
	assert(sim.actionSlots[2] == 4, "Raptor Strike should be placed on Bar 1 slot 2 even when Aspect form==2")
	assert(sim.actionSlots[3] == 3, "Auto Shot should be placed on Bar 1 slot 3 even when Aspect form==2")
	assert(sim.actionSlots[62] == 2, "Serpent Sting should be on BottomLeft slot 62")
	assert(sim.actionSlots[72] == 1, "Aspect of the Monkey should be on BottomLeft slot 72")

	-- Out of range (>35 yd) -> Move closer!
	-- Even if WoW 3.3.5a reports IsSpellInRange("Raptor Strike") == 1 (on-next-melee has no target range!),
	-- CheckInteractDistance(target, 3) is 0 at >35 yd, so it MUST suggest Move closer!, NOT Raptor Strike!
	sim.hasTarget = true
	sim.canAttack = true
	sim.playerBuffs = { "Aspect of the Monkey" }
	sim.inRange = { ["Auto Shot"] = 0, ["Raptor Strike"] = 1 }
	sim.interactDist = 0
	step(0.25)
	assert(shownSuggestion() == "Move closer!", "Expected Move closer! when >35yd, got " .. tostring(shownSuggestion()))

	-- Ranged (5-35 yd), no Aspect -> Aspect of the Monkey
	sim.playerBuffs = {}
	sim.inRange = { ["Auto Shot"] = 1, ["Raptor Strike"] = 0 }
	step(0.25)
	assert(shownSuggestion() == "Aspect of the Monkey", "Expected Aspect of the Monkey, got " .. tostring(shownSuggestion()))

	-- Ranged, has Aspect, no Sting -> Serpent Sting
	sim.playerBuffs = { "Aspect of the Monkey" }
	step(0.25)
	assert(shownSuggestion() == "Serpent Sting", "Expected Serpent Sting, got " .. tostring(shownSuggestion()))

	-- Cast Serpent Sting -> Auto Shot
	sim.targetDebuffs = { { name = "Serpent Sting", caster = "player" } }
	step(0.25)
	assert(shownSuggestion() == "Auto Shot", "Expected Auto Shot, got " .. tostring(shownSuggestion()))

	-- Start Auto Shot -> credits star!
	local starsBefore = LoganReadsPC.coach.starsTotal
	sim.autoRepeat["Auto Shot"] = true
	fire("START_AUTOREPEAT_SPELL")
	assert(LoganReadsPC.coach.starsTotal == starsBefore + 1, "START_AUTOREPEAT_SPELL should credit Auto Shot")

	-- Regression: at 6-9 yd (ranged!), IsSpellInRange("Raptor Strike") is nil in 3.3.5a and
	-- CheckInteractDistance(target, 3) is 1 (~9.9 yd), while Auto Shot is in range (1).
	-- Must NOT suggest Raptor Strike while at ranged distance!
	sim.inRange = { ["Auto Shot"] = 1, ["Raptor Strike"] = nil }
	sim.interactDist = 1
	step(0.25)
	assert(shownSuggestion() == nil, "Must NOT suggest Raptor Strike at 6-9yd ranged distance, got " .. tostring(shownSuggestion()))

	-- Mob closes into true melee (<5 yd: Auto Shot out of min range (0), CheckInteractDistance == 1) -> Raptor Strike!
	sim.inRange = { ["Auto Shot"] = 0, ["Raptor Strike"] = nil }
	sim.interactDist = 1
	step(0.25)
	assert(shownSuggestion() == "Raptor Strike", "Expected Raptor Strike in melee (<5yd), got " .. tostring(shownSuggestion()))
	sim.interactDist = 0

	-- Queue Raptor Strike -> credits star & clears!
	starsBefore = LoganReadsPC.coach.starsTotal
	sim.currentSpell["Raptor Strike"] = true
	fire("CURRENT_SPELL_CAST_CHANGED")
	assert(LoganReadsPC.coach.starsTotal == starsBefore + 1, "Queueing Raptor Strike should credit star")

	-- Now test Lv 80 Hunter with pet, Aspects, Multi-Shot (attackers hitting pet!), Viper, Mend Pet, Revive Pet
	sim.knownSpells = {
		"Aspect of the Monkey", "Aspect of the Hawk", "Aspect of the Viper",
		"Hunter's Mark", "Serpent Sting", "Concussive Shot", "Arcane Shot",
		"Auto Shot", "Multi-Shot", "Steady Shot", "Kill Shot",
		"Mend Pet", "Revive Pet", "Bestial Wrath", "Wing Clip", "Raptor Strike"
	}
	fire("SPELLS_CHANGED")
	sim.inRange = { ["Auto Shot"] = 1, ["Raptor Strike"] = 0 }
	sim.currentSpell = {}
	sim.targetDebuffs = {}
	sim.playerBuffs = { "Aspect of the Hawk" }
	sim.petExists = true
	sim.petDead = false
	sim.petHp = 50
	sim.petHpMax = 100
	step(0.25)
	assert(shownSuggestion() == "Mend Pet", "Expected Mend Pet at 50% pet HP, got " .. tostring(shownSuggestion()))

	-- Pet healthy, low mana (<25%) -> Aspect of the Viper
	sim.petHp = 100
	sim.playerPower = 20
	sim.playerPowerMax = 100
	step(0.25)
	assert(shownSuggestion() == "Aspect of the Viper", "Expected Aspect of the Viper at 20% mana, got " .. tostring(shownSuggestion()))

	-- Mana recovered to 90% with Viper up -> Aspect of the Hawk
	sim.playerBuffs = { "Aspect of the Viper" }
	sim.playerPower = 90
	step(0.25)
	assert(shownSuggestion() == "Aspect of the Hawk", "Expected Aspect of the Hawk at 90% mana, got " .. tostring(shownSuggestion()))

	-- 2 attackers hitting PET -> Multi-Shot (with Mark + Sting + BW on CD)
	sim.playerBuffs = { "Aspect of the Hawk" }
	sim.inCombat = true
	sim.targetDebuffs = {
		{ name = "Hunter's Mark", caster = "player" },
		{ name = "Serpent Sting", caster = "player" },
	}
	sim.cooldowns["Bestial Wrath"] = { sim.time, 120 }
	sim.usable["Kill Shot"] = false
	fire("COMBAT_LOG_EVENT_UNFILTERED", sim.time, "SWING_DAMAGE", "Mob-1", "Wolf", 0, "Pet-1", "Cat", 0)
	fire("COMBAT_LOG_EVENT_UNFILTERED", sim.time, "SWING_DAMAGE", "Mob-2", "Wolf", 0, "Pet-1", "Cat", 0)
	step(0.25)
	assert(shownSuggestion() == "Multi-Shot", "Expected Multi-Shot on 2 pet attackers, got " .. tostring(shownSuggestion()))

	-- Out of ammo (Auto Shot unusable) -> does NOT nag Auto Shot forever
	sim.autoRepeat["Auto Shot"] = false
	sim.usable["Auto Shot"] = false
	step(0.25)
	assert(shownSuggestion() ~= "Auto Shot", "Should not suggest Auto Shot when unusable (out of ammo)")
	sim.usable["Auto Shot"] = true

	-- Out of combat, pet died and despawned (UnitExists("pet") == false) -> still suggests Revive Pet!
	sim.inCombat = false
	sim.hasTarget = false
	sim.petDead = false
	fire("COMBAT_LOG_EVENT_UNFILTERED", sim.time, "UNIT_DIED", nil, nil, 0, "Pet-1", "Cat", 0)
	sim.petExists = false
	step(0.25)
	assert(shownSuggestion() == "Revive Pet", "Expected Revive Pet after pet UNIT_DIED + despawn, got " .. tostring(shownSuggestion()))

	-- Revive Pet succeeds -> clears petDied!
	fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Revive Pet")
	step(0.25)
	assert(shownSuggestion() == nil, "Expected Revive Pet prompt to clear after cast succeeds, got " .. tostring(shownSuggestion()))

	print("HUNTER_OK")

elseif CLASS_TOKEN == "WARRIOR" then
	sim.knownSpells = { "Battle Stance", "Charge", "Rend", "Heroic Strike", "Battle Shout" }
	fire("PLAYER_ENTERING_WORLD")
	assert(_G.LoganReadsCoachKey3 == nil, "Warrior must NOT create a key button for 3 (reserved for Shoot)")
	assert(_G.LoganReadsCoachKey1:GetAttribute("macrotext") == "/startattack\n/cast Heroic Strike")

	sim.hasTarget = true
	sim.canAttack = true
	sim.stance = 1
	sim.inRange = { ["Charge"] = 1, ["Rend"] = 0 }
	step(0.25)
	assert(shownSuggestion() == "Charge", "Expected Charge opener, got " .. tostring(shownSuggestion()))

	sim.inRange = { ["Charge"] = 0, ["Rend"] = 1 }
	sim.playerBuffs = { "Battle Shout" }
	step(0.25)
	assert(shownSuggestion() == "Rend", "Expected Rend in melee, got " .. tostring(shownSuggestion()))

	print("WARRIOR_OK")

elseif CLASS_TOKEN == "MAGE" then
	sim.knownSpells = { "Fireball" }
	fire("PLAYER_ENTERING_WORLD")
	sim.hasTarget = true
	sim.canAttack = true
	step(0.25)
	assert(shownSuggestion() == nil, "Unsupported class should suggest nothing")
	print("MAGE_OK")
end
"""


class TestLoganReadsHunterCoach(unittest.TestCase):
    def _run_lua(self, class_token: str) -> str:
        env = {
            "TEST_CLASS": class_token,
            "COACH_LUA": str(COACH_LUA),
            "AUDIO_LUA": str(AUDIO_LUA),
        }
        proc = subprocess.run(
            [LUA_BIN, "-e", HARNESS],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0:
            self.fail(f"Lua simulation failed for {class_token}:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return proc.stdout.strip()

    def test_lua51_syntax_compile(self) -> None:
        luac = shutil.which("luac5.1") or shutil.which("luac")
        if luac:
            for path in (COACH_LUA, AUDIO_LUA):
                proc = subprocess.run([luac, "-p", str(path)], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, f"Syntax error in {path}: {proc.stderr}")

    @unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
    def test_hunter_simulation(self) -> None:
        self.assertEqual(self._run_lua("HUNTER"), "HUNTER_OK")

    @unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
    def test_warrior_regression(self) -> None:
        self.assertEqual(self._run_lua("WARRIOR"), "WARRIOR_OK")

    @unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
    def test_unsupported_class_graceful(self) -> None:
        self.assertEqual(self._run_lua("MAGE"), "MAGE_OK")

    def test_audio_manifest_covers_all_hunter_and_warrior_slugs(self) -> None:
        audio_src = AUDIO_LUA.read_text(encoding="utf-8")
        coach_src = COACH_LUA.read_text(encoding="utf-8")
        import re

        slugs = set(re.findall(r'slug\s*=\s*"([a-z0-9_]+)"', coach_src))
        self.assertGreaterEqual(len(slugs), 27)
        for slug in sorted(slugs):
            self.assertIn(f'["L1_{slug}"] = true', audio_src, f"Missing L1_{slug} in audio manifest")
            self.assertIn(f'["L2_{slug}"] = true', audio_src, f"Missing L2_{slug} in audio manifest")


if __name__ == "__main__":
    unittest.main()
