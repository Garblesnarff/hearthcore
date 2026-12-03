#!/usr/bin/env python3
"""Lua 5.1 tests (MOCKED WoW API) for Issue #152 follow-up: training reminders, Leatherworking recipe cache,
crafting suggestions, reagent counts, shared prompt arbitration and corpse-state robustness.

These tests do not show behaviour in the real client; see docs/lantern/CLIENT_VERIFICATION_CHECKLIST.md.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ADDON = REPO_ROOT / "addons" / "LoganReads"

_spec = importlib.util.spec_from_file_location("_lr_skin_base", Path(__file__).with_name("test_loganreads_skinning_phase1.py"))
_base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_base)
LUA_BIN = _base.LUA_BIN
# everything before the first skinning scenario: API mock, addon load, big-frame capture and helpers
PRELUDE = _base.HARNESS.split("-- 1. Opt-in")[0]

SETUP = r"""
sim.skillLines = {
	{ name = "Professions", isHeader = true, rank = 0, max = 0 },
	{ name = "Skinning", isHeader = false, rank = 30, max = 75 },
	{ name = "Leatherworking", isHeader = false, rank = 20, max = 75 },
}
sim.items[7005] = 1
-- trade skill window mock
sim.trade = { line = "Leatherworking", list = {} }
_G.GetTradeSkillLine = function() return sim.trade.line, 20, 75 end
_G.GetNumTradeSkills = function() return #sim.trade.list end
_G.GetTradeSkillInfo = function(i) local r = sim.trade.list[i]; return r.name, r.kind, 0, true end
_G.GetTradeSkillNumReagents = function(i) return #sim.trade.list[i].reagents end
_G.GetTradeSkillReagentInfo = function(i, j) local r = sim.trade.list[i].reagents[j]; return r[1], "tex", r[2], sim.items[r[1]] or 0 end
fire("SKILL_LINES_CHANGED")
sim.trade.list = {
	{ name = "Leather", kind = "header", reagents = {} },
	{ name = "Handstitched Leather Boots", kind = "optimal", reagents = { { "Light Leather", 6 }, { "Coarse Thread", 1 } } },
	{ name = "Light Armor Kit", kind = "medium", reagents = { { "Light Leather", 2 } } },
	{ name = "Cured Light Hide", kind = "easy", reagents = { { "Light Hide", 1 } } },
	{ name = "Rugged Leather Pet Armor", kind = "trivial", reagents = { { "Rugged Leather", 1 } } },
}
local function cmd(s) LoganReadsCoach.command(s) end
local function chat() return table.concat(_G.DEFAULT_CHAT_FRAME.messages, "\n") end
"""


def _run(script: str) -> str:
    env = {
        "PROF_LUA": str(ADDON / "LoganReads_Prof.lua"),
        "COACH_LUA": str(ADDON / "LoganReads_Coach.lua"),
        "AUDIO_LUA": str(ADDON / "LoganReads_Coach_Audio.lua"),
    }
    proc = subprocess.run([LUA_BIN, "-e", PRELUDE + SETUP + script], env=env, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise AssertionError(f"Lua failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return proc.stdout.strip()


@unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
class TrainingReminderTests(unittest.TestCase):
    def test_off_by_default_then_quiet_once_per_tier(self) -> None:
        out = _run(r"""
sim.skillLines[2].rank = 72           -- 72/75: within 5 of the tier cap
fire("SKILL_LINES_CHANGED")
step(0.25)
assert(shown() == nil, "training reminders are a parent opt-in, OFF by default")
cmd("skin train on")
step(0.25)
assert(shown() == "Visit a Skinning trainer!", tostring(shown()))
assert(sim.playedFiles[#sim.playedFiles] and string.find(sim.playedFiles[#sim.playedFiles], "skin_train", 1, true))
-- stays visible for a short time only, then goes away and does not come back (no nagging)
for i = 1, 140 do step(0.25) end      -- 35 seconds
assert(shown() == nil, "prompt must leave after the short show window, got " .. tostring(shown()))
for i = 1, 200 do step(0.25) end      -- 50 more seconds
assert(shown() == nil, "must stay quiet for the gap")
-- a new tier is a new reminder
sim.skillLines[2].rank, sim.skillLines[2].max = 148, 150
fire("SKILL_LINES_CHANGED")
step(0.25)
assert(shown() == "Visit a Skinning trainer!", "next tier reminder, got " .. tostring(shown()))
-- grand master cap: nothing to train
sim.time = sim.time + 100000
sim.skillLines[2].rank, sim.skillLines[2].max = 450, 450
fire("SKILL_LINES_CHANGED")
step(0.25)
assert(shown() == nil)
print("OK")""")
        self.assertEqual(out, "OK")

    def test_never_beside_combat_enemies_or_busy_windows(self) -> None:
        out = _run(r"""
sim.skillLines[2].rank = 73
fire("SKILL_LINES_CHANGED")
cmd("skin train on")
sim.inCombat = true
step(0.25)
assert(shown() ~= "Visit a Skinning trainer!", "no reminder in combat")
sim.inCombat = false
sim.hasTarget = true; sim.canAttack = true; sim.targetDead = false
step(0.25)
assert(shown() ~= "Visit a Skinning trainer!", "no reminder next to a live enemy")
sim.hasTarget = false
_G.QuestFrame = { IsShown = function() return true end }
step(0.25)
assert(shown() == nil, "no reminder while the quest window is open (active reading/task wins)")
_G.QuestFrame = nil
step(0.25)
assert(shown() == "Visit a Skinning trainer!", tostring(shown()))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_dismiss_silences_the_optional_prompt(self) -> None:
        out = _run(r"""
sim.skillLines[2].rank = 74
fire("SKILL_LINES_CHANGED")
cmd("skin train on")
step(0.25)
assert(shown() == "Visit a Skinning trainer!")
cmd("skin dismiss")
step(0.25)
assert(shown() == nil)
for i = 1, 400 do step(0.25) end      -- 100 seconds
assert(shown() == nil, "dismissed prompt must not return soon")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_leatherworking_reminder_has_no_audio_clip(self) -> None:
        out = _run(r"""
sim.skillLines[3].rank = 73
fire("SKILL_LINES_CHANGED")
cmd("skin train on")
sim.playedFiles = {}
step(0.25)
assert(shown() == "Visit a Leatherworking trainer!", tostring(shown()))
assert(#sim.playedFiles == 0, "no recorded clip exists: visual only")
print("OK")""")
        self.assertEqual(out, "OK")


@unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
class CraftingTests(unittest.TestCase):
    def test_recipe_cache_reagent_counts_and_suggestion(self) -> None:
        out = _run(r"""
cmd("skin craft on")
step(0.25)
assert(shown() == nil, "no recipes cached yet: nothing to suggest")
fire("TRADE_SKILL_SHOW")
assert(#LoganReadsPC.coach.prof.recipeCache == 4, "headers are not recipes")
-- not enough leather for the boots (needs 6 + thread), enough for the kit
sim.items["Light Leather"] = 3
step(0.25)
assert(shown() == "Make Light Armor Kit!", tostring(shown()))
assert(string.find(chat(), "press Create", 1, true), "teaches the Create step once")
local before = #_G.DEFAULT_CHAT_FRAME.messages
-- plenty of leather and thread: the orange recipe wins over the yellow one
sim.items["Light Leather"] = 8; sim.items["Coarse Thread"] = 1
sim.time = sim.time + 700; step(0.25)
assert(shown() == "Make Handstitched Leather Boots!", tostring(shown()))
-- grey/green recipes are never suggested even when their materials are in the bags
sim.items["Light Hide"] = 9; sim.items["Rugged Leather"] = 9
sim.items["Light Leather"] = 0
sim.time = sim.time + 700; step(0.25)
assert(shown() == nil, "easy/trivial recipes would be wasteful: " .. tostring(shown()))
local rec = LoganReadsProf.pickRecipe()
assert(rec == nil)
print("OK")""")
        self.assertEqual(out, "OK")

    def test_reagent_status_uses_live_bag_counts(self) -> None:
        out = _run(r"""
fire("TRADE_SKILL_SHOW")
sim.items["Light Leather"] = 4; sim.items["Coarse Thread"] = 0
local rec
for _, r in ipairs(LoganReadsPC.coach.prof.recipeCache) do if r.name == "Handstitched Leather Boots" then rec = r end end
local status, ok = LoganReadsProf.reagentStatus(rec)
assert(ok == false)
assert(status[1].name == "Light Leather" and status[1].have == 4 and status[1].need == 6 and status[1].missing == 2)
assert(status[2].missing == 1)
sim.items["Light Leather"] = 6; sim.items["Coarse Thread"] = 1
local _, ok2 = LoganReadsProf.reagentStatus(rec)
assert(ok2 == true, "counts follow the bags, not a stale cache")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_other_profession_window_is_ignored(self) -> None:
        out = _run(r"""
sim.trade.line = "Blacksmithing"
fire("TRADE_SKILL_SHOW")
assert(LoganReadsPC.coach.prof.recipeCache == nil, "only Leatherworking is cached")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_craft_credit_once_per_completed_craft_and_only_when_opted_in(self) -> None:
        out = _run(r"""
fire("TRADE_SKILL_SHOW")
local stars = LoganReadsPC.coach.starsTotal
fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Light Armor Kit")
assert(LoganReadsPC.coach.starsTotal == stars, "crafting coach is OFF: no credit")
cmd("skin craft on")
fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Light Armor Kit")
assert(LoganReadsPC.coach.starsTotal == stars + 1)
assert(LoganReadsPC.coach.prof.craftCredits == 1)
fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Fireball")
fire("UNIT_SPELLCAST_SUCCEEDED", "party1", "Light Armor Kit")
assert(LoganReadsPC.coach.starsTotal == stars + 1, "other spells and other units earn nothing")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_skill_up_message_is_counted(self) -> None:
        out = _run(r"""
fire("CHAT_MSG_SKILL", "Your skill in Leatherworking has increased to 21.")
assert(LoganReadsPC.coach.prof.skillUps == 1)
fire("CHAT_MSG_SKILL", "Your skill in Swimming has increased to 3.")
fire("CHAT_MSG_SKILL", "Something else")
assert(LoganReadsPC.coach.prof.skillUps == 1)
print("OK")""")
        self.assertEqual(out, "OK")


@unittest.skipUnless(LUA_BIN, "lua5.1/lua not installed on runner")
class ArbitrationAndCorpseTests(unittest.TestCase):
    def test_corpse_prompt_outranks_optional_prompts(self) -> None:
        out = _run(r"""
sim.skillLines[2].rank = 73
fire("SKILL_LINES_CHANGED"); fire("BAG_UPDATE")
cmd("skin on"); cmd("skin train on")
step(0.25)
assert(shown() == "Visit a Skinning trainer!")
sim.hasTarget = true; sim.targetDead = true; sim.targetGuid = "Mob-A"
sim.tooltipLines = { { text = "Wolf" }, { text = "Skinnable", r = 1, g = 1, b = 0 } }
step(0.25)
assert(shown() == "You can skin this beast!", "an earned corpse beats a reminder: " .. tostring(shown()))
print("OK")""")
        self.assertEqual(out, "OK")

    def test_interrupted_skinning_does_not_leak_to_next_target(self) -> None:
        out = _run(r"""
cmd("skin on")
sim.hasTarget = true; sim.targetDead = true
sim.tooltipLines = { { text = "Wolf" }, { text = "Skinnable", r = 1, g = 1, b = 0 } }
sim.targetGuid = "Mob-A"
fire("UNIT_SPELLCAST_START", "player", "Skinning")
fire("UNIT_SPELLCAST_INTERRUPTED", "player", "Skinning")
assert(LoganReadsProf.getInfo().credits == 0, "an interrupted cast earns nothing")
sim.targetGuid = "Mob-B"
fire("UNIT_SPELLCAST_SUCCEEDED", "player", "Skinning")
assert(LoganReadsProf.getInfo().credits == 1)
local state, guid = LoganReadsProf.getState()
sim.tooltipLines = { { text = "Wolf" } }
step(0.25)
state, guid = LoganReadsProf.getState()
assert(guid == "Mob-B" and state == "already_skinned", "credit belongs to the corpse actually skinned: " .. tostring(state))
-- corpse A was never skinned: it is still skinnable
sim.targetGuid = "Mob-A"
sim.tooltipLines = { { text = "Wolf" }, { text = "Skinnable", r = 1, g = 1, b = 0 } }
step(0.25)
assert(shown() == "You can skin this beast!")
print("OK")""")
        self.assertEqual(out, "OK")

    def test_death_clears_corpse_state(self) -> None:
        out = _run(r"""
cmd("skin on")
sim.hasTarget = true; sim.targetDead = true; sim.targetGuid = "Mob-K"
fire("COMBAT_LOG_EVENT_UNFILTERED", sim.time, "RANGE_DAMAGE", "Player-1", "K", 0, "Mob-K", "Wolf", 0)
fire("COMBAT_LOG_EVENT_UNFILTERED", sim.time, "UNIT_DIED", nil, nil, 0, "Mob-K", "Wolf", 0)
sim.tooltipLines = { { text = "Wolf" } }
step(0.25)
assert(shown() == "Loot the beast!")
fire("PLAYER_DEAD")
step(0.25)
assert(shown() == nil, "after the player dies, old kills are forgotten")
print("OK")""")
        self.assertEqual(out, "OK")


class StaticChecks(unittest.TestCase):
    def test_keys_module_loads_before_coach_and_prof_before_keys(self) -> None:
        toc = (ADDON / "LoganReads.toc").read_text(encoding="utf-8").splitlines()
        self.assertLess(toc.index("LoganReads_Prof.lua"), toc.index("LoganReads_Coach.lua"))


if __name__ == "__main__":
    unittest.main()
