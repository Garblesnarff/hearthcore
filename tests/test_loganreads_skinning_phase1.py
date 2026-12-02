#!/usr/bin/env python3
"""Deterministic Lua 5.1 tests for Issue #152 Phase 1: LoganReads Skinning & Leatherworking Coach."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PROF_LUA = REPO_ROOT / "addons" / "LoganReads" / "LoganReads_Prof.lua"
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
-- Minimal WoW 3.3.5a API mock for LoganReads_Prof + LoganReads_Coach arbiter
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
	targetGuid = nil,
	canAttack = false,
	creatureType = "Beast",
	playerHp = 100,
	playerHpMax = 100,
	skillLines = {}, -- list of {name, isHeader, rank, max}
	items = {},      -- itemID -> count
	tooltipLines = {}, -- list of {text, r, g, b}
	lootCount = 0,
	frames = {},
	events = {}, -- event -> list of frames
	sounds = {},
	playedFiles = {},
}

local function makeWidget(wtype, name)
	local f = {
		_type = wtype,
		_name = name,
		_attrs = {},
		_shown = false,
		_scripts = {},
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
		SetPoint = function() end,
		SetAllPoints = function() end,
		GetPoint = function() return "CENTER", UIParent, "CENTER", 0, 0 end,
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
		RegisterEvent = function(self, ev)
			sim.events[ev] = sim.events[ev] or {}
			table.insert(sim.events[ev], self)
		end,
		CreateTexture = function() return makeWidget("Texture") end,
		CreateFontString = function() return makeWidget("FontString") end,
		-- Tooltip methods
		SetOwner = function() end,
		ClearLines = function(self) self._lines = {} end,
		SetUnit = function(self, u)
			self._lines = sim.tooltipLines
			for i = 1, 10 do
				local line = self._lines[i]
				if line then
					_G[self._name .. "TextLeft" .. i] = {
						GetText = function() return line.text end,
						GetTextColor = function() return line.r or 1, line.g or 1, line.b or 1 end,
					}
				else
					_G[self._name .. "TextLeft" .. i] = nil
				end
			end
		end,
		NumLines = function(self) return #(self._lines or {}) end,
	}
	if name then _G[name] = f end
	table.insert(sim.frames, f)
	return f
end

_G.CreateFrame = function(wtype, name) return makeWidget(wtype, name) end
_G.UnitClass = function() return "HUNTER", "HUNTER" end
_G.GetTime = function() return sim.time end
_G.UnitAffectingCombat = function() return sim.inCombat end
_G.InCombatLockdown = function() return sim.combatLockdown end
_G.UnitExists = function(u)
	if u == "target" then return sim.hasTarget end
	if u == "pet" then return false end
	return true
end
_G.UnitIsDead = function(u)
	if u == "target" then return sim.targetDead end
	return false
end
_G.UnitCanAttack = function() return sim.canAttack end
_G.UnitIsTapped = function() return sim.tapped or false end
_G.UnitIsTappedByPlayer = function() return sim.tappedByPlayer ~= false end
_G.UnitHealth = function() return sim.playerHp end
_G.UnitHealthMax = function() return sim.playerHpMax end
_G.UnitPower = function() return 100 end
_G.UnitPowerMax = function() return 100 end
_G.UnitCreatureType = function() return sim.creatureType end
_G.GetShapeshiftForm = function() return 0 end
_G.UnitGUID = function(u)
	if u == "player" then return "Player-1" end
	if u == "target" and sim.hasTarget then return sim.targetGuid end
	return nil
end
_G.UnitIsUnit = function() return false end
_G.UnitBuff = function() return nil end
_G.UnitDebuff = function() return nil end
_G.GetNumSpellTabs = function() return 0 end
_G.GetSpellTabInfo = function() return "General", nil, 0, 0 end
_G.GetSpellName = function() return nil end
_G.GetSpellInfo = function(n) return n, "", "Interface\\Icons\\Temp" end
_G.GetSpellTexture = function() return "Interface\\Icons\\Temp" end
_G.GetSpellCooldown = function() return 0, 0, 1 end
_G.IsUsableSpell = function() return 1, nil end
_G.IsSpellInRange = function() return 0 end
_G.CheckInteractDistance = function() return 0 end
_G.IsCurrentSpell = function() return false end
_G.IsAutoRepeatSpell = function() return false end
_G.GetNumSkillLines = function() return #sim.skillLines end
_G.GetSkillLineInfo = function(i)
	local s = sim.skillLines[i]
	if not s then return nil end
	return s.name, s.isHeader, true, s.rank, 0, 0, s.max
end
_G.GetItemCount = function(id) return sim.items[id] or 0 end
_G.GetNumLootItems = function() return sim.lootCount end
_G.GetBindingAction = function() return "" end
_G.SetBinding = function() end
_G.GetCurrentBindingSet = function() return 1 end
_G.LoadBindings = function() end
_G.SaveBindings = function() end
_G.GetActionInfo = function() return nil end
_G.PlaySound = function(s) table.insert(sim.sounds, s) end
_G.PlaySoundFile = function(f) table.insert(sim.playedFiles, f) end
_G.GetRaidTargetIndex = function() return nil end
_G.SetRaidTarget = function() end
_G.GetCVarBool = function() return false end
_G.SetCVar = function() end

dofile(os.getenv("AUDIO_LUA"))
dofile(os.getenv("PROF_LUA"))
dofile(os.getenv("COACH_LUA"))

_G.LoganReadsPC = { enabled = true, coach = { on = true, stage = "B", keys = false } }

local function fire(ev, ...)
	local list = sim.events[ev] or {}
	for _, f in ipairs(list) do
		if f._scripts.OnEvent then
			f._scripts.OnEvent(f, ev, ...)
		end
	end
end

local function step(dt)
	sim.time = sim.time + (dt or 0.25)
	local drv = _G.LoganReadsCoachDriver
	drv._scripts.OnUpdate(drv, dt or 0.25)
end

fire("ADDON_LOADED", "LoganReads")
fire("PLAYER_ENTERING_WORLD")

-- Capture big.name FontString
local bigFrame = _G.LoganReadsCoachFrame
local bigIdx
for i, fr in ipairs(sim.frames) do
	if fr == bigFrame then bigIdx = i break end
end
local bigFS = {}
for i = bigIdx + 1, #sim.frames do
	if sim.frames[i]._type == "FontString" then table.insert(bigFS, sim.frames[i]) end
	if #bigFS >= 2 then break end
end
local bigNameFS = bigFS[2]
local function shown()
	return bigFrame:IsShown() and bigNameFS._text or nil
end

-- 1. Opt-in: disabled by default even if Skinning is learned
sim.skillLines = {
	{ name = "Professions", isHeader = true, rank = 0, max = 0 },
	{ name = "Skinning", isHeader = false, rank = 72, max = 75 },
	{ name = "Leatherworking", isHeader = false, rank = 10, max = 75 },
}
sim.items[7005] = 1 -- Skinning Knife
fire("SKILL_LINES_CHANGED")
fire("BAG_UPDATE")

sim.hasTarget = true
sim.targetDead = true
sim.targetGuid = "Mob-Beast-1"
sim.tooltipLines = { { text = "Young Nightsaber" }, { text = "Skinnable", r = 1, g = 0.5, b = 0.25 } }
step(0.25)
assert(shown() == nil, "Skinning coach must be opt-in (OFF by default)")

-- Turn skinning ON via /lr coach skin on (also prints trainer reminder since 72/75!)
LoganReadsCoach.command("skin on")
local lastChat = _G.DEFAULT_CHAT_FRAME.messages[#_G.DEFAULT_CHAT_FRAME.messages]
assert(string.find(lastChat, "Skinning: 72/75", 1, true), "Expected Skinning rank in status: " .. tostring(lastChat))
assert(string.find(lastChat, "Leatherworking: 10/75", 1, true), "Expected Leatherworking rank in status")
assert(string.find(lastChat, "trainer", 1, true), "Expected trainer reminder near skill cap")

-- 2. Ready to skin (tooltip Skinnable non-red + knife) -> prompt; TargetFrame highlight respects c.frame!
step(0.25)
assert(shown() == "You can skin this beast!", "Expected ready prompt, got " .. tostring(shown()))
assert(not _G.LoganReadsTargetGlow:IsShown(), "TargetFrame highlight must stay hidden when frame is OFF")
LoganReadsCoach.command("frame on")
step(0.25)
assert(_G.LoganReadsTargetGlow:IsShown(), "TargetFrame highlight should show when frame is ON")

-- 3. Missing Skinning Knife -> missing_tool
sim.items[7005] = 0
fire("BAG_UPDATE")
step(0.25)
assert(shown() == "Need a Skinning Knife!", "Expected missing tool prompt, got " .. tostring(shown()))
sim.items[7005] = 1
fire("BAG_UPDATE")

-- 4. Insufficient skill (red Skinnable tooltip) -> insufficient_skill
sim.tooltipLines = { { text = "Elder Bear" }, { text = "Skinnable", r = 1.0, g = 0.1, b = 0.1 } }
step(0.25)
assert(shown() == "Need more Skinning skill!", "Expected insufficient skill prompt, got " .. tostring(shown()))

-- 5. Unrelated dead corpse (never damaged by us, no Skinnable line) -> unknown (no prompt!)
sim.targetGuid = "Mob-Unrelated-99"
sim.tooltipLines = { { text = "Random Dead Wolf" } }
step(0.25)
assert(shown() == nil, "Unrelated dead corpse must NOT prompt, got " .. tostring(shown()))

-- 6. Kill -> Loot -> Skin -> Exactly-once credit flow
sim.targetGuid = "Mob-Kill-2"
fire("COMBAT_LOG_EVENT_UNFILTERED", sim.time, "RANGE_DAMAGE", "Player-1", "Kaleb", 0, "Mob-Kill-2", "Nightsaber", 0)
fire("COMBAT_LOG_EVENT_UNFILTERED", sim.time, "UNIT_DIED", nil, nil, 0, "Mob-Kill-2", "Nightsaber", 0)
sim.tooltipLines = { { text = "Nightsaber" } } -- still has loot, so no Skinnable line yet
step(0.25)
assert(shown() == "Loot the beast!", "Expected Loot the beast! on our fresh kill, got " .. tostring(shown()))

-- Combat suppression: entering combat hides skinning prompt!
sim.inCombat = true
step(0.25)
assert(shown() ~= "Loot the beast!", "Skinning prompt must be suppressed in combat")
sim.inCombat = false

-- Corpse tapped by another player -> must NOT prompt Loot the beast!
sim.tapped = true
sim.tappedByPlayer = false
step(0.25)
assert(shown() == nil, "Other player's tapped corpse must NOT prompt Loot the beast!, got " .. tostring(shown()))
sim.tapped = false
sim.tappedByPlayer = true
step(0.25)
assert(shown() == "Loot the beast!", "Expected Loot the beast! once tapped by player, got " .. tostring(shown()))

-- Player opens loot with 2 items, takes only 1, and closes -> still needs_loot!
sim.lootCount = 2
fire("LOOT_OPENED")
fire("LOOT_SLOT_CLEARED", 1)
sim.lootCount = 0 -- 3.3.5a GetNumLootItems() returns 0 at LOOT_CLOSED
fire("LOOT_CLOSED")
step(0.25)
assert(shown() == "Loot the beast!", "Closing loot with 1 item remaining must keep Loot the beast!, got " .. tostring(shown()))

-- Player re-opens loot, takes last item, and closes -> emptied; tooltip now shows Skinnable -> ready!
sim.lootCount = 1
fire("LOOT_OPENED")
fire("LOOT_SLOT_CLEARED", 1)
sim.lootCount = 0
fire("LOOT_CLOSED")
sim.tooltipLines = { { text = "Nightsaber" }, { text = "Skinnable", r = 1, g = 1, b = 0 } }
step(0.25)
assert(shown() == "You can skin this beast!", "Expected ready after looting, got " .. tostring(shown()))

-- Player manually casts Skinning -> 1 credit awarded, prompt cleared!
local starsBefore = LoganReadsPC.coach.starsTotal
fire("UNIT_SPELLCAST_START", "player", "Skinning")
fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Skinning")
assert(LoganReadsProf.getInfo().credits == 1, "Expected 1 skinning credit")
assert(LoganReadsPC.coach.starsTotal == starsBefore + 1, "Expected 1 star awarded")
assert(shown() == nil, "Prompt should clear immediately after Skinning succeeds")

-- Duplicate SUCCEEDED event on same corpse -> strictly no double credit!
fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Skinning")
assert(LoganReadsProf.getInfo().credits == 1, "Must NOT double-credit same corpse")

-- 7. Dismiss & Zone change & TTL expiry & Unlearned
sim.targetGuid = "Mob-Dismiss-3"
sim.tooltipLines = { { text = "Boar" }, { text = "Skinnable", r = 0.25, g = 0.75, b = 0.25 } }
step(0.25)
assert(shown() == "You can skin this beast!", "Expected ready before dismiss")
LoganReadsCoach.command("skin dismiss")
step(0.25)
assert(shown() == nil, "Dismiss should hide prompt for this corpse")

-- Unlearned Skinning -> never prompts
sim.skillLines = {}
fire("SKILL_LINES_CHANGED")
sim.targetGuid = "Mob-Unlearned-4"
step(0.25)
assert(shown() == nil, "Unlearned Skinning must never prompt")

-- Reset & Disable
LoganReadsCoach.command("skin reset")
assert(LoganReadsProf.getInfo().credits == 0, "Reset must clear credits")
LoganReadsCoach.command("skin off")
assert(LoganReadsProf.getInfo().enabled == false, "skin off must disable")

print("SKINNING_PHASE1_OK")
"""


class TestLoganReadsSkinningPhase1(unittest.TestCase):
    def test_lua51_syntax_compile(self) -> None:
        luac = shutil.which("luac5.1") or shutil.which("luac")
        if luac:
            for path in (PROF_LUA, COACH_LUA, AUDIO_LUA):
                proc = subprocess.run([luac, "-p", str(path)], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, f"Syntax error in {path}: {proc.stderr}")

    @unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
    def test_phase1_skinning_scenarios(self) -> None:
        env = {
            "PROF_LUA": str(PROF_LUA),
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
            self.fail(f"Lua simulation failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertEqual(proc.stdout.strip(), "SKINNING_PHASE1_OK")

    def test_skinning_audio_manifest_entries(self) -> None:
        audio_src = AUDIO_LUA.read_text(encoding="utf-8")
        for key in ("skin_loot", "skin_ready", "skin_knife", "skin_skill", "skin_train"):
            self.assertIn(f'["{key}"] = true', audio_src, f"Missing {key} in audio manifest")


if __name__ == "__main__":
    unittest.main()
