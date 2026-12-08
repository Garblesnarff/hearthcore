#!/usr/bin/env python3
"""Lua 5.1 tests for the Paladin, Druid, Mage, Warlock, Priest, Shaman and Death Knight coach profiles.

Evidence level: MOCKED. The real addon Lua runs against the WoW 3.3.5a API mock shared with the other coach tests.
Nothing here proves client behaviour; see docs/lantern/CLIENT_VERIFICATION_CHECKLIST.md.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("_lr_kbd_all", Path(__file__).with_name("test_loganreads_keyboard.py"))
_kbd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_kbd)
_run_pure, LUA_BIN, ADDON = _kbd._run_pure, _kbd.LUA_BIN, _kbd.ADDON

NEEDS_LUA = unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
NEW = ("PALADIN", "DRUID", "MAGE", "WARLOCK", "PRIEST", "SHAMAN", "DEATHKNIGHT")

SETUP = r"""
sim.cp, sim.mana, sim.manaMax, sim.powerType, sim.shards = 0, 100, 100, 0, 0
sim.playerDebuffs, sim.enchant, sim.offhand = {}, true, true
_G.GetComboPoints = function() return sim.cp end
_G.UnitPowerType = function() return sim.powerType end
_G.UnitPower = function(u, t) if t == 0 then return sim.mana end return sim.playerPower end
_G.UnitPowerMax = function(u, t) if t == 0 then return sim.manaMax end return 100 end
_G.UnitCastingInfo = function(u) if sim.casting then return sim.casting, nil, nil, nil, 0, 1, false, 7, sim.shielded end end
_G.GetItemCount = function(id) return id == 6265 and sim.shards or 0 end
_G.GetWeaponEnchantInfo = function() if sim.enchant then return 1 end end
_G.GetInventoryItemLink = function() return "item:1" end
_G.OffhandHasWeapon = function() return sim.offhand end
_G.UnitBuff = function(u, i)
	local b = (u == "pet" and sim.petBuffs or sim.playerBuffs)[i]
	if type(b) == "table" then return b[1], nil, nil, b[2] end
	return b
end
local targetDebuff = _G.UnitDebuff
_G.UnitDebuff = function(u, i) if u == "player" then return sim.playerDebuffs[i] end return targetDebuff(u, i) end
local function learn(...) sim.knownSpells = { ... }; fire("PLAYER_ENTERING_WORLD") end
-- every probe is in range unless told otherwise; sim.interactDist = 1 means close enough to hit
local function fight(inCombat)
	sim.hasTarget, sim.targetDead, sim.canAttack, sim.inCombat = true, false, true, inCombat ~= false
	setmetatable(sim.inRange, { __index = function() return 1 end })
	sim.interactDist = 1
end
local function mine(...)
	sim.targetDebuffs = {}
	for _, n in ipairs({ ... }) do table.insert(sim.targetDebuffs, { name = n, caster = "player" }) end
end
local function busy(...) for _, n in ipairs({ ... }) do sim.cooldowns[n] = { sim.time, 9999 } end end
local function mobs(n)
	for i = 1, n do fire("COMBAT_LOG_EVENT_UNFILTERED", sim.time, "SWING_DAMAGE", "Mob-" .. i, "Wolf", 0, "Player-1", "Me", 0) end
end
local function expect(want, why)
	step(0.25)
	local got = shownSuggestion()
	assert(got == want, (why or "") .. ": expected " .. tostring(want) .. ", got " .. tostring(got)
		.. " / " .. table.concat(_G.DEFAULT_CHAT_FRAME.messages, "|"))
end
local function macro(key, text) assert(btn(key):GetAttribute("macrotext") == text, key .. ": " .. tostring(btn(key):GetAttribute("macrotext"))) end
"""


@NEEDS_LUA
class Rotations(unittest.TestCase):
    def lua(self, cls: str, script: str) -> None:
        self.assertEqual(_kbd._run(SETUP + script + '\nprint("OK")', class_token=cls), "OK")

    def test_paladin(self) -> None:
        self.lua("PALADIN", r"""
learn("Seal of Righteousness", "Holy Light")
fight(false)
expect("Seal of Righteousness", "level 1")
macro("C", "/cast Seal of Righteousness"); macro("T", "/cast [target=player] Holy Light")
sim.playerHp, sim.inCombat = 30, true
expect("Holy Light", "level 1 heal")
learn("Seal of Righteousness", "Seal of Command", "Judgement of Light", "Judgement of Wisdom", "Blessing of Might", "Holy Light",
	"Flash of Light", "Lay on Hands", "Hammer of Justice", "Consecration", "Exorcism", "Hammer of Wrath", "Crusader Strike", "Divine Storm")
macro("C", "/cast Seal of Command"); macro("T", "/cast [target=player] Flash of Light")
sim.playerHp = 10; expect("Lay on Hands")
sim.playerHp = 40; expect("Flash of Light")
sim.playerHp = 100; expect("Blessing of Might")
sim.playerBuffs = { "Blessing of Might" }; expect("Seal of Command", "replaces Righteousness")
sim.playerBuffs = { "Blessing of Might", "Seal of Command" }
sim.casting = "Fireball"; expect("Hammer of Justice"); sim.casting = nil
expect("Judgement of Light")
sim.mana = 35; expect("Judgement of Wisdom"); sim.mana = 100
busy("Judgement of Light", "Judgement of Wisdom")
expect("Crusader Strike", "melee works although ranged spells are in range too")
mobs(2); expect("Divine Storm", "two enemies")
busy("Crusader Strike", "Divine Storm"); expect("Consecration")
table.insert(sim.playerBuffs, "The Art of War"); expect("Exorcism", "instant proc")
sim.targetHp = 15; expect("Hammer of Wrath")
sim.targetHp, sim.playerBuffs, sim.inRange["Crusader Strike"] = 100, { "Blessing of Might", "Seal of Command" }, 0
expect("Move closer!")
sim.inCombat, sim.hasTarget, sim.mana = false, false, 10; expect("Drink!")""")

    def test_druid_before_cat_form(self) -> None:
        self.lua("DRUID", r"""
learn("Wrath", "Mark of the Wild", "Rejuvenation", "Moonfire")
fight(false); sim.interactDist = 0
expect("Mark of the Wild")
sim.playerBuffs = { "Mark of the Wild" }; expect("Moonfire")
mine("Moonfire"); expect("Wrath")
macro("1", "/cast Wrath"); macro("3", "/cast Moonfire")
sim.interactDist = 1; expect("Wrath", "still Wrath when the enemy arrives")
sim.inCombat, sim.playerHp = true, 30; expect("Rejuvenation")
sim.playerHp = 100
sim.inRange.Wrath, sim.inRange.Moonfire = 0, 0; expect("Move closer!")
sim.inRange.Wrath = 1
sim.stance, sim.usable.Wrath = 1, false
expect("Wrath", "levels 10-19 in Bear Form: never a silent coach")""")

    def test_druid_cat(self) -> None:
        self.lua("DRUID", r"""
learn("Wrath", "Moonfire", "Mark of the Wild", "Rejuvenation", "Cat Form", "Claw", "Rip")
fight(); expect("Cat Form")
macro("C", "/cast !Cat Form"); macro("1", "/startattack\n/cast Claw"); macro("3", "/cast Moonfire")
sim.powerType, sim.stance = 3, 3
expect("Claw", "level 20")
sim.cp = 4; expect("Rip"); mine("Rip"); sim.cp = 5; expect("Claw", "no other finisher yet")
learn("Wrath", "Moonfire", "Rejuvenation", "Cat Form", "Claw", "Rip", "Mangle (Cat)", "Rake", "Ferocious Bite", "Savage Roar",
	"Tiger's Fury", "Swipe (Cat)", "Faerie Fire (Feral)", "Barkskin")
-- 3.3.5a needs the empty rank, or "(Cat)" is read as a rank
macro("1", "/startattack\n/cast Mangle (Cat)()"); macro("R", "/cast Faerie Fire (Feral)()"); macro("3", "/startattack\n/cast Rake")
mine(); sim.cp = 0
expect("Faerie Fire", "short name on the screen")
mine("Faerie Fire (Feral)"); expect("Rake")
mine("Faerie Fire (Feral)", "Rake"); expect("Mangle")
local s0 = LoganReadsPC.coach.starsTotal
fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Mangle (Cat)")
assert(LoganReadsPC.coach.starsTotal == s0 + 1, "star for Mangle")
sim.cp = 1; expect("Savage Roar")
sim.playerBuffs = { "Savage Roar" }; expect("Mangle")
sim.cp = 5; expect("Rip")
mine("Faerie Fire (Feral)", "Rake", "Rip"); expect("Ferocious Bite")
sim.playerPower = 20; expect("Tiger's Fury"); sim.playerPower = 100
mobs(3); expect("Swipe")
sim.playerHp = 45; expect("Barkskin"); busy("Barkskin")
sim.playerHp, sim.usable.Rejuvenation = 30, false; expect("Rejuvenation", "from Cat Form")""")

    def test_mage(self) -> None:
        self.lua("MAGE", r"""
learn("Fireball", "Frost Armor")
fight(false); expect("Frost Armor")
sim.playerBuffs = { "Frost Armor" }; expect("Fireball", "level 1"); macro("1", "/cast Fireball")
learn("Fireball", "Frost Armor", "Frostbolt", "Arcane Intellect", "Ice Armor", "Fire Blast", "Ice Lance", "Cone of Cold", "Frost Nova",
	"Icy Veins", "Summon Water Elemental", "Counterspell", "Ice Barrier", "Blink", "Polymorph", "Evocation")
macro("1", "/cast Frostbolt")
sim.playerBuffs = {}; expect("Arcane Intellect")
sim.playerBuffs = { "Arcane Intellect" }; expect("Ice Armor")
sim.playerBuffs = { "Arcane Intellect", "Ice Armor" }; sim.interactDist = 0
expect("Frostbolt", "pull")
sim.inCombat = true; expect("Ice Barrier")
table.insert(sim.playerBuffs, "Ice Barrier"); expect("Summon Water Elemental")
sim.petExists = true; expect("Icy Veins"); busy("Icy Veins"); expect("Frostbolt")
sim.casting = "Heal"; expect("Counterspell"); sim.shielded = true; expect("Frostbolt"); sim.casting = nil
sim.interactDist, sim.targetTargetingPlayer = 1, true; expect("Frost Nova")
mine("Frost Nova"); expect("Blink"); busy("Blink", "Frost Nova"); expect("Ice Lance")
mine(); expect("Cone of Cold"); busy("Cone of Cold"); expect("Fire Blast")
sim.interactDist, sim.targetTargetingPlayer = 0, false
mobs(2); expect("Polymorph"); mine("Polymorph"); expect("Find a foe!", "leave the sheep alone")
mine(); sim.targetHp, sim.mana = 50, 10; expect("Evocation")""")

    def test_warlock(self) -> None:
        self.lua("WARLOCK", r"""
learn("Shadow Bolt", "Immolate", "Summon Imp")
expect("Summon Imp", "level 1")
learn("Shadow Bolt", "Immolate", "Summon Imp", "Summon Voidwalker", "Summon Felguard", "Corruption", "Curse of Agony", "Drain Life",
	"Death Coil", "Soul Fire", "Drain Soul", "Fear", "Life Tap", "Incinerate", "Demon Armor", "Fel Armor")
expect("Summon Imp", "no Soul Shard")
sim.shards = 3; expect("Summon Felguard"); busy("Summon Felguard"); expect("Summon Voidwalker")
sim.petExists = true; fight(); sim.interactDist = 0
expect("Fel Armor"); sim.playerBuffs = { "Fel Armor" }
expect("Corruption"); mine("Corruption"); expect("Curse of Agony"); mine("Corruption", "Curse of Agony"); expect("Immolate")
mine("Corruption", "Curse of Agony", "Immolate"); expect("Shadow Bolt")
sim.playerBuffs = { "Fel Armor", "Molten Core" }; expect("Incinerate")
sim.playerBuffs = { "Fel Armor", "Decimation" }; expect("Soul Fire"); sim.playerBuffs = { "Fel Armor" }
sim.mana = 20; expect("Life Tap"); sim.mana = 100
sim.playerHp, sim.targetTargetingPlayer = 30, true
expect("Death Coil"); busy("Death Coil"); expect("Fear"); mine("Fear"); expect("Drain Life")
sim.playerHp, sim.targetHp, sim.shards = 100, 20, 1; expect("Drain Soul")
sim.inRange["Shadow Bolt"] = 0; expect("Move closer!")""")

    def test_priest(self) -> None:
        self.lua("PRIEST", r"""
learn("Smite", "Lesser Heal")
fight(false); sim.interactDist = 0; sim.inRange.Smite = 1
expect("Smite", "level 1"); macro("1", "/cast Smite")
sim.inCombat, sim.playerHp = true, 30; expect("Lesser Heal"); sim.playerHp = 100
learn("Smite", "Lesser Heal", "Flash Heal", "Renew", "Power Word: Fortitude", "Power Word: Shield", "Shadowform", "Vampiric Touch",
	"Shadow Word: Pain", "Devouring Plague", "Mind Blast", "Mind Flay", "Shadow Word: Death", "Psychic Scream")
macro("1", "/cast Mind Flay"); macro("C", "/cast [target=player] Power Word: Shield")
expect("Power Word: Fortitude"); sim.playerBuffs = { "Power Word: Fortitude" }
sim.playerHp = 70; expect("Power Word: Shield"); sim.playerDebuffs = { "Weakened Soul" }; expect("Shadowform")
sim.playerHp = 55; expect("Renew"); sim.playerHp = 30; expect("Flash Heal")
sim.stance = 1; expect("Vampiric Touch", "no holy heals in Shadowform")
sim.interactDist = 1; expect("Psychic Scream"); sim.playerHp, sim.interactDist = 100, 0
mine("Vampiric Touch"); expect("Shadow Word: Pain")
mine("Vampiric Touch", "Shadow Word: Pain"); expect("Devouring Plague")
mine("Vampiric Touch", "Shadow Word: Pain", "Devouring Plague"); expect("Mind Blast"); busy("Mind Blast"); expect("Mind Flay")
sim.targetHp = 10; expect("Shadow Word: Death")""")

    def test_shaman(self) -> None:
        self.lua("SHAMAN", r"""
learn("Lightning Bolt", "Healing Wave", "Rockbiter Weapon")
fight(false); sim.enchant = false; expect("Rockbiter Weapon"); sim.enchant = true
expect("Lightning Bolt", "level 1, also up close")
learn("Lightning Bolt", "Healing Wave", "Rockbiter Weapon", "Flametongue Weapon", "Windfury Weapon", "Lesser Healing Wave", "Earth Shock",
	"Flame Shock", "Lightning Shield", "Water Shield", "Stormstrike", "Lava Lash", "Feral Spirit", "Shamanistic Rage", "Wind Shear")
sim.enchant = false; expect("Windfury Weapon"); sim.enchant = true
expect("Lightning Shield"); sim.playerBuffs = { "Lightning Shield" }
sim.inRange.Stormstrike = 0; expect("Lightning Bolt", "pull"); sim.inCombat = true; expect("Move closer!")
sim.inRange.Stormstrike = 1; expect("Feral Spirit"); busy("Feral Spirit")
expect("Stormstrike"); busy("Stormstrike"); expect("Flame Shock"); mine("Flame Shock"); expect("Earth Shock")
busy("Earth Shock"); expect("Lava Lash"); sim.offhand = false; expect(nil, "no Lava Lash with a shield")
sim.playerBuffs = { "Lightning Shield", { "Maelstrom Weapon", 4 } }; expect(nil)
sim.playerBuffs = { "Lightning Shield", { "Maelstrom Weapon", 5 } }; expect("Lightning Bolt")
sim.casting = "Heal"; expect("Wind Shear"); sim.casting = nil; sim.playerBuffs = { "Lightning Shield" }
sim.mana = 30; expect("Water Shield"); sim.playerBuffs = { "Water Shield" }; expect("Shamanistic Rage")
sim.playerHp = 30; expect("Lesser Healing Wave")""")

    def test_death_knight(self) -> None:
        self.lua("DEATHKNIGHT", r"""
learn("Blood Presence", "Death Grip", "Icy Touch", "Plague Strike", "Blood Strike", "Death Coil")
sim.usable["Rune Strike"] = false
sim.stance = 2; fight(); expect("Blood Presence"); sim.stance = 1
sim.inRange["Plague Strike"] = 0; expect("Death Grip"); busy("Death Grip"); expect("Move closer!"); sim.inRange["Plague Strike"] = 1
expect("Icy Touch"); mine("Frost Fever"); expect("Plague Strike"); mine("Frost Fever", "Blood Plague"); expect("Blood Strike", "level 55")
macro("5", "/startattack\n/cast Blood Strike")
busy("Blood Strike"); expect("Death Coil")
learn("Blood Presence", "Horn of Winter", "Death Grip", "Icy Touch", "Plague Strike", "Blood Strike", "Heart Strike", "Death Strike", "Death Coil",
	"Pestilence", "Mind Freeze", "Rune Strike", "Icebound Fortitude", "Vampiric Blood")
macro("5", "/startattack\n/cast Heart Strike")
expect("Horn of Winter"); sim.playerBuffs = { "Horn of Winter" }
expect("Death Strike"); busy("Death Strike"); expect("Heart Strike")
mobs(2); expect("Pestilence"); fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Pestilence"); expect("Heart Strike", "spread only once")
sim.usable["Rune Strike"] = nil; expect("Rune Strike")
sim.currentSpell["Rune Strike"] = true; fire("CURRENT_SPELL_CAST_CHANGED"); expect("Heart Strike", "queued")
sim.casting = "Heal"; expect("Mind Freeze"); sim.casting = nil
sim.playerHp = 45; expect("Vampiric Blood"); sim.playerHp = 35; expect("Icebound Fortitude")""")


@NEEDS_LUA
class KeysAndLayouts(unittest.TestCase):
    def test_compact_layouts_are_valid(self) -> None:
        for cls in NEW:
            with self.subTest(cls):
                self.assertEqual(_run_pure(f'local map = K.COMPACT.{cls}' + r"""
assert(#K.validateLayout(map) == 0, table.concat(K.validateLayout(map), ";"))
for _, k in ipairs(K.STAGE_KEYS[1]) do assert(map[k], "missing " .. k) end
local allowed = {}
for s = 1, 3 do for _, k in ipairs(K.STAGE_KEYS[s]) do allowed[k] = true end end
for k in pairs(map) do assert(allowed[k] and k ~= "Q", k) end
print("OK")"""), "OK")

    def test_bind_migrate_and_restore_exactly(self) -> None:
        coach = (ADDON / "LoganReads_Coach.lua").read_text(encoding="utf-8")
        for cls in NEW:
            block = profile(coach, cls)
            names = ", ".join(f'"{n}"' for n in re.findall(r'\{ name = "([^"]+)"', block))
            with self.subTest(cls):
                self.assertEqual(_kbd._run(SETUP + f"local ALL = {{ {names} }}\n" + r"""
learn(unpack(ALL))
for n = 1, 6 do assert(bound(tostring(n)), "key " .. n) end
for _, k in ipairs({ "W", "A", "S", "D", "Q", "E", "B", "M" }) do assert(btn(k) == nil, k) end
cmd("layout compact"); assert(kbd().layout == "compact" and sim.bindings.R == "REPLY")
cmd("keys unlock R"); assert(bound("R"))
cmd("layout restore"); cmd("keys off")
local ok, k = same(sim.bindings, ORIGINAL); assert(ok, "not restored: " .. tostring(k))
print("OK")""", class_token=cls), "OK")

    def test_compact_key_works_for_the_early_spell_of_a_chain(self) -> None:
        self.assertEqual(_kbd._run(SETUP + r"""
learn("Wrath", "Moonfire"); cmd("layout compact")
assert(bound("1") and bound("3")); macro("1", "/cast Wrath"); macro("3", "/cast Moonfire")
learn("Wrath", "Moonfire", "Cat Form", "Claw"); macro("1", "/startattack\n/cast Claw")
print("OK")""", class_token="DRUID"), "OK")


def profile(coach: str, cls: str) -> str:
    start = coach.index(f"\t{cls} = {{\n\t\tlabel")
    return coach[start:coach.index("\n\t},\n", start)]


class StaticChecks(unittest.TestCase):
    def test_audio_lines_name_the_legacy_key(self) -> None:
        coach = (ADDON / "LoganReads_Coach.lua").read_text(encoding="utf-8")
        audio = (ADDON / "LoganReads_Coach_Audio.lua").read_text(encoding="utf-8")
        tree = ast.parse((ADDON / "tools" / "make_coach_audio.py").read_text(encoding="utf-8"))
        lines = next(ast.literal_eval(n.value) for n in tree.body
                     if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "LINES")
        total = 0
        for cls in NEW:
            block = profile(coach, cls)
            rows = re.findall(r'\{ name = "([^"]+)", key = (nil|"(\w)").*?slug = "(\w+)"', block)
            known = {r[0] for r in rows}
            for name, _, key, slug in rows:
                spoken = re.sub(r" \((Cat|Feral)\)$", "", name)
                self.assertEqual(lines["L1_" + slug], f"Press {key}! {spoken}!" if key else f"Click {spoken}!")
                self.assertEqual(lines["L2_" + slug], f"{spoken}!")
                self.assertIn(f'["L1_{slug}"] = true', audio)
                self.assertIn(f'["L2_{slug}"] = true', audio)
                self.assertNotIn(key, set("WASDQEBM"))
                total += 1
            # every ability is prompted by a rule, and every rule names a real ability
            self.assertEqual(set(re.findall(r'\bab = "([^"]+)"', block)), known, cls)
        self.assertEqual(total, 104)
        self.assertEqual(lines["drink"], "Drink!")
        self.assertIn('["drink"] = true', audio)


if __name__ == "__main__":
    unittest.main()
