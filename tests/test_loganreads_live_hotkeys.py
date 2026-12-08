#!/usr/bin/env python3
"""Lua 5.1 tests: the coach shows (and says) the key that is really on the action bar.

Evidence level: MOCKED. The mock models GetBindingKey, stance/form bar paging, macros, the cursor and the events that
SetBinding and PlaceAction cause in the client. See docs/lantern/CLIENT_VERIFICATION_CHECKLIST.md for the real client.
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("_lr_kbd_live", Path(__file__).with_name("test_loganreads_keyboard.py"))
_kbd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_kbd)

API = r"""
sim.page, sim.offset, sim.macros, sim.setCalls = 1, 0, {}, 0
_G.GetBonusBarOffset = function() return sim.offset end
_G.GetActionBarPage = function() return sim.page end
_G.GetCursorInfo = function() return sim.drag end
_G.GetMacroSpell = function(id) return sim.macros[id] end
_G.GetBindingKey = function(command)
	local keys = {}
	for k, v in pairs(sim.bindings) do if v == command then keys[#keys + 1] = k end end
	table.sort(keys)
	return unpack(keys)
end
_G.GetActionInfo = function(slot)
	local id = sim.actionSlots[slot]
	if type(id) == "table" then return id[1], id[2] end
	if id then return "spell", id end
end
local rawSet, rawPlace = _G.SetBinding, _G.PlaceAction
_G.SetBinding = function(k, a)
	assert(not sim.combatLockdown, "SetBinding in combat")
	sim.setCalls = sim.setCalls + 1
	rawSet(k, a); fire("UPDATE_BINDINGS")
end
_G.PlaceAction = function(slot)
	assert(not sim.combatLockdown and not sim.drag, "PlaceAction at a bad time")
	assert(sim.actionSlots[slot] == nil, "occupied slot overwritten: " .. slot)
	rawPlace(slot); fire("ACTIONBAR_SLOT_CHANGED", slot)
end
cmd("keys off")
sim.actionSlots = {}; LoganReadsPC.coach.placed = nil
local function id(name) for i, n in ipairs(sim.knownSpells) do if n == name then return i end end error(name) end
local function learn(...) sim.knownSpells = { ... }; fire("PLAYER_ENTERING_WORLD"); step(0.25) end
local function put(slot, name) sim.actionSlots[slot] = name and id(name) or nil; fire("ACTIONBAR_SLOT_CHANGED", slot) end
local function shownKey() return bigFontStrings[1]._text end
local function lit()   -- letters drawn on the mini keyboard in the "lit" (black) text colour
	local out = {}
	for _, fr in ipairs(sim.frames) do if fr._black then out[#out + 1] = fr._text end end
	return table.concat(out, ",")
end
for _, fr in ipairs(sim.frames) do
	if fr._type == "FontString" then fr.SetTextColor = function(self, r) self._black = (r == 0) end end
end
local function clip()
	sim.playedFiles = {}; sim.time = sim.time + 10
	LoganReadsPC.coach.override = 1
	sim.hasTarget = false; sim.inCombat = false; step(0.25)
	sim.hasTarget = true; sim.time = sim.time + 10; step(0.25)
	return string.match(sim.playedFiles[#sim.playedFiles] or "", "([%w_]+)%.mp3")
end
local function show(name, key, why)
	step(0.25)
	assert(shownSuggestion() == name, (why or "") .. " suggestion " .. tostring(shownSuggestion()) .. "/" .. table.concat(_G.DEFAULT_CHAT_FRAME.messages, "|"))
	assert(shownKey() == (key or ""), (why or "") .. " key: expected " .. tostring(key) .. ", got " .. tostring(shownKey()))
end
"""

# Arms warrior in Battle Stance (bonus bar 1 = slots 73-84), next suggestion: Rend.
WARRIOR = API + r"""
sim.offset, sim.stance = 1, 1
sim.hasTarget, sim.canAttack = true, true
sim.inRange = { Charge = 0, Rend = 1 }
sim.playerBuffs = { "Battle Shout" }
sim.usable["Overpower"], sim.usable["Execute"], sim.usable["Victory Rush"] = false, false, false
"""


@unittest.skipUnless(_kbd.LUA_BIN, "lua5.1/lua not installed on runner")
class LiveHotkeys(unittest.TestCase):
    def lua(self, script: str, cls: str = "WARRIOR") -> None:
        self.assertEqual(_kbd._run((WARRIOR if cls == "WARRIOR" else API) + script + '\nprint("OK")', class_token=cls), "OK")

    def test_rend_moved_from_r_to_5(self) -> None:
        self.lua(r"""
learn("Battle Stance", "Rend", "Heroic Strike"); cmd("keys on")
show("Rend", "R", "before"); assert(lit() == "R" and bound("R") and clip() == "L1_rend")
assert(sim.actionSlots[62] == id("Rend"))
put(62, nil); put(77, "Rend")
show("Rend", "5", "after the move, same suggestion"); assert(lit() == "5", lit())
assert(sim.bindings.R == "REPLY", "the old key is given back"); assert(sim.bindings["5"] == "ACTIONBUTTON5")
assert(clip() == "L2_rend", "never say 'Press R'")
assert(sim.actionSlots[62] == nil, "not copied back to the old slot")
put(77, nil); put(62, "Rend")
show("Rend", "R", "moved back"); assert(bound("R") and clip() == "L1_rend")
cmd("keys off"); local ok, k = same(sim.bindings, ORIGINAL); assert(ok, k)""")

    def test_rend_moved_onto_a_key_the_coach_already_holds(self) -> None:
        self.lua(r"""
learn("Battle Stance", "Rend", "Heroic Strike", "Mortal Strike"); cmd("keys on")
assert(bound("5") and sim.actionSlots[77] == id("Mortal Strike"))
put(77, "Rend"); put(62, "Mortal Strike")          -- the child swaps the two icons
show("Rend", "5"); assert(sim.bindings["5"] == "ACTIONBUTTON5" and sim.bindings.R == "REPLY")
-- Mortal Strike lost its key: it goes to an empty button with a plain key (never 3, the Shoot key)
assert(sim.actionSlots[74] == id("Mortal Strike"), "button 2 is the first free one")
sim.targetDebuffs = { { name = "Rend", caster = "player" } }
show("Mortal Strike", "2"); assert(clip() == "L2_mortalstrike")""")

    def test_rebinding_a_bar_slot(self) -> None:
        self.lua(r"""
learn("Battle Stance", "Rend", "Heroic Strike"); cmd("keys on")
for _, case in ipairs({ { "G", "G" }, { "SHIFT-1", "S-1" }, { "CTRL-R", "C-R" }, { "BUTTON4", "M4" } }) do
	SetBinding(case[1], "MULTIACTIONBAR1BUTTON2")
	show("Rend", case[2]); assert(sim.bindings.R == "REPLY" and clip() == "L2_rend")
	SetBinding(case[1]); show("Rend", "R"); assert(bound("R"))
end
-- while the Key Bindings window is open the coach changes nothing itself
_G.KeyBindingFrame = { IsShown = function() return true end }
SetBinding("G", "MULTIACTIONBAR1BUTTON2"); show("Rend", "G"); assert(bound("R"))
_G.KeyBindingFrame = nil; step(0.25); assert(sim.bindings.R == "REPLY")""")

    def test_every_extra_bar_is_mapped(self) -> None:
        self.lua(r"""
learn("Battle Stance", "Rend")
for slot, command in pairs({ [61] = "MULTIACTIONBAR1BUTTON1", [72] = "MULTIACTIONBAR1BUTTON12", [49] = "MULTIACTIONBAR2BUTTON1",
	[60] = "MULTIACTIONBAR2BUTTON12", [25] = "MULTIACTIONBAR3BUTTON1", [36] = "MULTIACTIONBAR3BUTTON12",
	[37] = "MULTIACTIONBAR4BUTTON1", [48] = "MULTIACTIONBAR4BUTTON12" }) do
	SetBinding("G", command); put(slot, "Rend"); show("Rend", "G", command); put(slot, nil); show("Rend", "R")
end""")

    def test_stance_bar_and_page(self) -> None:
        self.lua(r"""
learn("Battle Stance", "Rend")               -- coach keys off: pure display
LoganReadsPC.coach.stage = "A"
put(77, "Rend"); put(86, "Rend"); put(6, "Rend")
show("Rend", "5", "Battle Stance 73-84")
sim.offset = 2; fire("UPDATE_BONUS_ACTIONBAR"); show("Rend", "2", "Defensive Stance 85-96")
sim.offset = 0; fire("UPDATE_BONUS_ACTIONBAR"); show("Rend", "6", "no bonus bar: slots 1-12")
put(15, "Rend"); sim.page = 2; fire("ACTIONBAR_PAGE_CHANGED"); show("Rend", "3", "page 2: slots 13-24")
sim.page, sim.offset = 1, 0; put(6, nil); fire("ACTIONBAR_PAGE_CHANGED"); show("Rend", "R", "not on the visible bar")""")

    def test_macro_and_spell_id(self) -> None:
        self.lua(r"""
learn("Battle Stance", "Rend")
sim.macros[7] = "Rend"; sim.actionSlots[78] = { "macro", 7 }; fire("ACTIONBAR_SLOT_CHANGED", 78)
show("Rend", "6"); assert(clip() == "L2_rend")
sim.actionSlots[78] = { "item", 7 }; fire("ACTIONBAR_SLOT_CHANGED", 78); show("Rend", "R", "items are ignored")
_G.GetSpellInfo = function(i) return i == 47465 and "Rend" or nil end
_G.GetSpellName = function(i) if i > 100 then error("Invalid spell slot") end return sim.knownSpells[i] end
sim.actionSlots[78] = { "spell", 47465 }; fire("ACTIONBAR_SLOT_CHANGED", 78); show("Rend", "6", "global spell id")""")

    def test_combat_shows_the_truth_and_rebinds_later(self) -> None:
        self.lua(r"""
learn("Battle Stance", "Rend", "Heroic Strike", "Mortal Strike"); cmd("keys on")
sim.cooldowns["Mortal Strike"] = { 0, 99999 }
sim.combatLockdown, sim.inCombat = true, true
put(62, nil); put(78, "Rend"); show("Rend", "6", "key 6 is a free bar key"); assert(bound("R"), "release waits")
put(78, nil); put(77, "Rend"); show("Rend", "R", "key 5 still casts Mortal Strike until combat ends")
sim.combatLockdown, sim.inCombat = false, false; fire("PLAYER_REGEN_ENABLED")
show("Rend", "5"); assert(sim.bindings.R == "REPLY" and sim.bindings["5"] == "ACTIONBUTTON5")""")

    def test_dragging_is_never_disturbed_and_nothing_loops(self) -> None:
        self.lua(r"""
learn("Battle Stance", "Rend", "Heroic Strike"); cmd("keys on")
sim.drag = "spell"; put(62, nil); step(0.25); cmd("bars"); assert(sim.actionSlots[62] == nil, "cursor is busy")
sim.drag = nil; put(77, "Rend"); show("Rend", "5")
local n = sim.setCalls
sim.drag = "spell"; put(77, nil); step(0.25); step(0.25)
assert(sim.setCalls == n, "no key changes while a spell is on the cursor")
sim.drag = nil; put(77, "Rend"); show("Rend", "5")
for i = 1, 20 do step(0.25) end
assert(sim.setCalls == n, "the coach must settle, " .. (sim.setCalls - n) .. " extra SetBinding calls")""")

    def test_fallback_when_not_on_any_bound_slot(self) -> None:
        self.lua(r"""
learn("Battle Stance", "Rend", "Heroic Strike"); cmd("keys on")
assert(sim.actionSlots[62] == id("Rend") and _G.GetBindingKey("MULTIACTIONBAR1BUTTON2") == nil)
show("Rend", "R"); assert(bound("R") and bound("1") and clip() == "L1_rend")
assert(sim.actionSlots[73] == id("Heroic Strike"), "Battle Stance bar, the one the child sees")""")

    def test_clicked_ability_with_a_bar_key(self) -> None:
        self.lua(r"""
learn("Battle Stance", "Battle Shout"); sim.playerBuffs = {}
show("Battle Shout", nil); assert(clip() == "L1_battleshout")
put(78, "Battle Shout"); show("Battle Shout", "6"); assert(clip() == "L2_battleshout", "not 'Click'")""")

    def test_layout_change_is_not_mistaken_for_a_player_move(self) -> None:
        self.lua(r"""
learn("Arcane Shot", "Kill Shot", "Serpent Sting", "Auto Shot"); cmd("keys on")
assert(sim.actionSlots[4] == id("Kill Shot"))
cmd("layout compact"); step(0.25)
assert(bound("4") and btn("4"):GetAttribute("macrotext") == "/cast Serpent Sting", "our own leftover icon does not win")
put(4, nil); step(0.25); put(4, "Kill Shot"); step(0.25)
assert(not bound("4") and sim.bindings["4"] == "ACTIONBUTTON4", "a real move does")""", "HUNTER")

    # The version before live hotkeys never called GetBindingKey, so running without it recreates its saved state.
    UPGRADE = r"""
local realGetBindingKey = _G.GetBindingKey
_G.GetBindingKey = nil
fire("PLAYER_ENTERING_WORLD"); cmd("keys on"); step(0.25)
local before, macros, n = snapshot(), {}, sim.setCalls
for k in pairs(before) do macros[k] = btn(k) and btn(k):GetAttribute("macrotext") end
for _, k in ipairs(HELD) do assert(bound(k), "old version holds " .. k) end
_G.GetBindingKey = realGetBindingKey
LoganReadsPC.coach.placed = nil
fire("PLAYER_ENTERING_WORLD")
for i = 1, 20 do step(0.25) end
local ok, k = same(before, sim.bindings); assert(ok, "learned key moved on upgrade: " .. tostring(k))
for key, m in pairs(macros) do assert(btn(key):GetAttribute("macrotext") == m, key) end
"""

    def test_upgrade_keeps_learned_keys_when_icons_disagree(self) -> None:
        with self.subTest("rogue starter bar"):
            self.lua(r"""
sim.knownSpells = { "Attack", "Sinister Strike", "Eviscerate", "Slice and Dice", "Rupture" }
sim.actionSlots = { [1] = 1, [2] = 2, [3] = 3 }
local HELD = { "1", "2", "3", "4" }
""" + self.UPGRADE, "ROGUE")
        with self.subTest("warrior, then a real move"):
            self.lua(r"""
sim.knownSpells = { "Battle Stance", "Heroic Strike", "Overpower", "Rend", "Mortal Strike" }
sim.actionSlots = { [74] = 2 }                     -- Heroic Strike icon on button 2, the Overpower key
local HELD = { "1", "2", "5", "R" }
""" + self.UPGRADE + r"""
put(62, nil); put(77, "Rend"); show("Rend", "5", "a move after the upgrade counts")
assert(sim.bindings.R == "REPLY" and sim.bindings["5"] == "ACTIONBUTTON5")""")

    def test_key_of_a_hidden_home_bar_is_not_shown(self) -> None:
        self.lua(r"""
learn("Battle Stance", "Rend", "Heroic Strike"); cmd("keys on"); LoganReadsPC.coach.stage = "A"
put(62, nil); put(77, "Rend"); show("Rend", "5")
sim.offset = 2; fire("UPDATE_BONUS_ACTIONBAR"); show("Rend", nil, "5 does nothing on this bar and R was given back")""")

    def test_fresh_rogue_default_bar(self) -> None:
        # the game starts a rogue with Attack 1, Sinister Strike 2, Eviscerate 3
        self.lua(r"""
sim.knownSpells = { "Attack", "Sinister Strike", "Eviscerate", "Slice and Dice", "Rupture" }
sim.actionSlots = { [1] = 1, [2] = 2, [3] = 3 }
fire("PLAYER_ENTERING_WORLD"); cmd("keys on"); step(0.25); step(0.25)
assert(sim.bindings["2"] == "ACTIONBUTTON2" and sim.bindings["3"] == "ACTIONBUTTON3" and sim.bindings["1"] == "ACTIONBUTTON1")
assert(bound("4") and sim.actionSlots[4] == id("Rupture"))
assert(sim.actionSlots[5] == id("Slice and Dice"), "Slice and Dice still gets a key")
_G.GetComboPoints = function() return 0 end
sim.hasTarget, sim.canAttack, sim.inRange = true, true, { ["Sinister Strike"] = 1 }
show("Sinister Strike", "2")""", "ROGUE")

    def test_druid_forms_keep_their_keys_in_combat(self) -> None:
        self.lua(r"""
_G.UnitPowerType = function() return sim.offset == 1 and 3 or 0 end
_G.GetComboPoints = function() return 0 end
learn("Cat Form", "Claw", "Rake", "Rejuvenation"); cmd("keys on")
assert(sim.actionSlots[1] == nil, "cat spells are not put on the caster bar")
sim.offset, sim.stance = 1, 3; fire("UPDATE_BONUS_ACTIONBAR"); step(0.25)
assert(sim.actionSlots[73] == id("Claw") and sim.actionSlots[75] == id("Rake"), "the cat bar is filled")
put(75, nil); put(77, "Rake"); step(0.25)
assert(not bound("3") and sim.bindings["5"] == "ACTIONBUTTON5")
local n = sim.setCalls
sim.offset, sim.stance = 0, 0; fire("UPDATE_BONUS_ACTIONBAR"); step(0.25)
assert(sim.setCalls == n, "shifting out does not move any key")
sim.combatLockdown, sim.inCombat, sim.offset, sim.stance = true, true, 1, 3; fire("UPDATE_BONUS_ACTIONBAR")
sim.hasTarget, sim.canAttack, sim.inRange = true, true, { Claw = 1 }
show("Rake", "5")""", "DRUID")


if __name__ == "__main__":
    unittest.main()
