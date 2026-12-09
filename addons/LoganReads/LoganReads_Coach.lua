-- LoganReads coach (version 3 — all ten 3.3.5a classes, Lv 1-80; Death Knight Lv 55-80):
-- Teaches Logan (Warrior), Kaleb (Hunter) and every other class to play and find keys.
-- The key on the screen follows the real action bar: move a spell and the coach shows its new key.
-- Works only while LoganReads is ON (/lr on). Commands: /lr coach ...
-- The coach never auto-casts and never presses a key for them. It shows, speaks, binds optional keys, and counts.
-- Target: WoW 3.3.5a (interface 30300, Lua 5.1).

LoganReadsCoach = {}
local C = LoganReadsCoach

local FONT_PATH = "Fonts\\ARIALN.TTF"
local TEX_WHITE = "Interface\\Buttons\\WHITE8X8"
local TEX_STAR = "Interface\\Cooldown\\star4"
local TEX_TAB = "Interface\\Icons\\Ability_Tracking"
local TEX_FOOD = "Interface\\Icons\\INV_Misc_Food_15"
local TEX_DRINK = "Interface\\Icons\\INV_Drink_07"
local TEX_CLOSER = "Interface\\Icons\\Ability_Rogue_Sprint"
local TEX_STANCE = "Interface\\Icons\\Ability_Warrior_OffensiveStance"
local TEX_POISON = "Interface\\Icons\\Ability_Poisons"
local SND_CHIME = "igMainMenuOptionCheckBoxOn"   -- PlaySound name, used by 3.3.5a FrameXML
local AUDIO_DIR = "Interface\\AddOns\\LoganReads\\audio\\coach\\"
local SKULL = 8                                   -- raid target index for the skull
local BIG_SIZE = 128
local TARGET_SCALE = 1.35
local LEVEL_UP_PRESSES = 20
local VOICE_GAP = 3                               -- at most one prompt voice line every 3 seconds
local PRAISE_GAP = 2.5                            -- separate cooldown so fast presses ALWAYS hear praise!
local MISS_CUE_GAP = 2.5                          -- cooldown between "They dodged!" / "You missed!" vocal cues
local ATTACKER_TTL = 5                            -- seconds to count recent melee attackers from combat log
local BOOKTYPE_SPELL = "spell"                    -- same value as SpellBookFrame.lua
-- binding sets: ACCOUNT_BINDINGS / CHARACTER_BINDINGS live in load-on-demand Blizzard_BindingUI
local ACCOUNT_SET, CHARACTER_SET = 1, 2
local PET_MANUAL_QUIET = 10   -- seconds a pet prompt stays quiet after the child's own opposite pet command
local POISON_LEVEL = 20       -- rogues can buy and apply weapon poisons from level 20
local MAIN_HAND_SLOT = 16     -- INVSLOT_MAINHAND

-- 3.3.5a reads "Mangle (Cat)" as spell "Mangle", rank "Cat". An empty rank at the end keeps the full name.
local function apiName(name)
	if name and string.sub(name, -1) == ")" then return name .. "()" end
	return name
end

-- ============ PART 1: Class profiles (one leveling spec per class) ============
-- Uses 1-6 number row + C/R/T/V/H letters.
-- NEVER touches W A S D Q E (movement), B (Bags), or M (World Map).
-- Warrior also reserves 3 (Logan's Shoot key).
-- barButton = ActionButtonN (main bar); fixedSlot = MultiBarBottomLeft slot (61-72).
-- upgradeTo = a better spell that takes over the same key once learned (Claw -> Mangle). selfCast = always on the player.
-- form = "cat" / "caster": which druid Bar 1 the spell belongs on. label = short on-screen name.
-- Keys and bar slots are only applied once the character actually learns the ability in their spellbook.

local TAB_ENTRY    = { name = "Find a foe!",  key = "TAB", color = { 1.00, 1.00, 1.00 }, icon = TEX_TAB,    voice = "tab" }
local EAT_ENTRY    = { name = "Eat!",         key = nil,   color = { 0.40, 1.00, 0.40 }, icon = TEX_FOOD,   voice = "eat" }
local CLOSER_ENTRY = { name = "Move closer!", key = nil,   color = { 1.00, 0.78, 0.25 }, icon = TEX_CLOSER, voice = "closer" }
local STANCE_ENTRY = { name = "Battle Stance!", key = nil, color = { 0.95, 0.65, 0.25 }, icon = TEX_STANCE, voice = "stance" }
local POISON_ENTRY = { name = "Poison your weapon!", key = nil, color = { 0.35, 0.95, 0.35 }, icon = TEX_POISON, voice = "poison" }
local DRINK_ENTRY  = { name = "Drink!",       key = nil,   color = { 0.35, 0.65, 1.00 }, icon = TEX_DRINK,  voice = "drink" }

local STAGE_RANK = { A = 1, B = 2, C = 3, D = 4 }

local PROFILES = {
	WARRIOR = {
		label = "Arms Warrior",
		usesStanceBar = true,
		stageBDesc = " (keys + Tab + Eat + Move Closer + Battle Stance)",
		barsNote = "; slot 3 Shoot untouched",
		forbiddenKeys = { W = true, A = true, S = true, D = true, Q = true, E = true, ["3"] = true, B = true, M = true },
		bindAll = { "C", "R", "T", "V", "H", "1", "2", "4", "5", "6" },
		-- Only true 5-yd targeted melee spells (NEVER on-next-melee spells like Heroic Strike!)
		meleeProbes = { "Rend", "Hamstring", "Overpower", "Mortal Strike", "Victory Rush" },
		rangedProbes = {},
		queuedSpell = "Heroic Strike",
		abilities = {
			{ name = "Charge",        key = "C", color = { 1.00, 0.55, 0.10 }, slug = "charge",       melee = false, startAttackAfter = true, fixedSlot = 61 },
			{ name = "Rend",          key = "R", color = { 0.90, 0.20, 0.20 }, slug = "rend",         melee = true,  fixedSlot = 62 },
			{ name = "Thunder Clap",  key = "T", color = { 0.70, 0.35, 1.00 }, slug = "thunderclap",  melee = true,  fixedSlot = 63 },
			{ name = "Victory Rush",  key = "V", color = { 0.30, 0.90, 0.35 }, slug = "victoryrush",  melee = true,  fixedSlot = 64 },
			{ name = "Hamstring",     key = "H", color = { 0.95, 0.55, 0.85 }, slug = "hamstring",    melee = true,  fixedSlot = 65 },
			{ name = "Heroic Strike", key = "1", color = { 1.00, 0.90, 0.25 }, slug = "heroicstrike", melee = true,  queued = true, barButton = 1 },
			{ name = "Overpower",     key = "2", color = { 1.00, 0.72, 0.15 }, slug = "overpower",    melee = true,  barButton = 2 },
			-- Key 3 / ActionButton3 is reserved for Logan's Shoot!
			{ name = "Execute",       key = "4", color = { 1.00, 0.18, 0.18 }, slug = "execute",      melee = true,  barButton = 4 },
			{ name = "Mortal Strike", key = "5", color = { 0.95, 0.32, 0.12 }, slug = "mortalstrike", melee = true,  barButton = 5 },
			{ name = "Bladestorm",    key = "6", color = { 0.25, 0.88, 1.00 }, slug = "bladestorm",   melee = true,  barButton = 6 },
			{ name = "Battle Shout",  key = nil, color = { 0.30, 0.60, 1.00 }, slug = "battleshout",  melee = false, fixedSlot = 72 }, -- clicked
		},
		rules = {
			-- 1. Combat target acquisition & out-of-combat recovery (Stage B)
			{ id = "tab", stage = 2, needTarget = false, entry = TAB_ENTRY,
			  test = function(x) return x.inCombat and not x.hasTarget end },
			{ id = "eat", stage = 2, needTarget = false, entry = EAT_ENTRY,
			  test = function(x) return (not x.inCombat) and x.pHealth < 0.55 and (not x.eating) end },

			-- 2. Arms Warrior stance check (Battle Stance = form 1; prevents silent coach if he accidentally swaps stance!)
			{ id = "stance", stage = 2, needTarget = true, entry = STANCE_ENTRY,
			  test = function(x)
				return x.hostile and x.knowsBattleStance and x.stance ~= 1 and x.stance ~= 0
			  end },

			-- 3. Charge opener (8-25 yd) — IsUsableSpell automatically supports Juggernaut in-combat Charge at Lv 40+!
			{ id = "charge", stage = 1, needTarget = true, ab = "Charge",
			  test = function(x)
				return x.hostile and IsSpellInRange("Charge", "target") == 1
					and x.ready("Charge") and x.res("Charge")
			  end },

			-- 4. Battle Shout (+AP buff, keep active when fighting)
			{ id = "battleshout", stage = 1, needTarget = true, ab = "Battle Shout",
			  test = function(x)
				return x.hostile and (not x.hasBuffPlayer("Battle Shout")) and x.ready("Battle Shout") and x.res("Battle Shout")
			  end },

			-- 5. Out of melee range & cannot Charge -> tell him to move closer instead of falsely suggesting melee spells!
			{ id = "closer", stage = 2, needTarget = true, entry = CLOSER_ENTRY,
			  test = function(x) return x.hostile and (not x.inMelee) end },

			-- 6. Victory Rush (free massive hit after a kill — always use before it expires!)
			{ id = "victoryrush", stage = 1, needTarget = true, ab = "Victory Rush",
			  test = function(x) return x.hostile and x.inMelee and x.ready("Victory Rush") and x.res("Victory Rush") end },

			-- 7. Bladestorm (Lv 60 iconic Arms cooldown — AoE 2+ mobs or healthy enemy!)
			{ id = "bladestorm", stage = 1, needTarget = true, ab = "Bladestorm",
			  test = function(x)
				return x.hostile and x.inMelee and x.inCombat and x.ready("Bladestorm") and x.res("Bladestorm")
					and (x.attackers >= 2 or x.tHealth > 0.65)
			  end },

			-- 8. Execute (Lv 24+ finisher at <=20% HP OR Sudden Death proc!)
			{ id = "execute", stage = 1, needTarget = true, ab = "Execute",
			  test = function(x) return x.hostile and x.inMelee and x.ready("Execute") and x.res("Execute") end },

			-- 9. Overpower (Lv 12+ huge Arms proc on dodge or Taste for Blood — 5 rage, +50% crit!)
			{ id = "overpower", stage = 1, needTarget = true, ab = "Overpower",
			  test = function(x) return x.hostile and x.inMelee and x.ready("Overpower") and x.res("Overpower") end },

			-- 10. Hamstring (slow Humanoid runners before they flee at ~15-20% HP and pull extra mobs!)
			{ id = "hamstring", stage = 1, needTarget = true, ab = "Hamstring",
			  test = function(x)
				return x.hostile and x.inMelee and x.inCombat and x.creatureType == "Humanoid"
					and x.tHealth <= 0.40 and x.tHealth > 0.08
					and (not x.targetHasDebuff("Hamstring"))
					and x.ready("Hamstring") and x.res("Hamstring")
			  end },

			-- 11. Rend (core Arms bleed & Taste for Blood engine — uses unitCaster == "player"!)
			{ id = "rend", stage = 1, needTarget = true, ab = "Rend",
			  test = function(x)
				return x.hostile and x.inMelee and (not x.myDebuffTarget("Rend"))
					and x.ready("Rend") and x.res("Rend") and x.tHealth > 0.25
			  end },

			-- 12. Mortal Strike (Lv 40+ signature Arms strike on 6s CD)
			{ id = "mortalstrike", stage = 1, needTarget = true, ab = "Mortal Strike",
			  test = function(x) return x.hostile and x.inMelee and x.ready("Mortal Strike") and x.res("Mortal Strike") end },

			-- 13. Thunder Clap (AoE 2+ attackers tracked via combat log, OR defensive slow when Logan HP < 75%)
			{ id = "thunderclap", stage = 1, needTarget = true, ab = "Thunder Clap",
			  test = function(x)
				return x.hostile and x.inMelee and x.inCombat and x.ready("Thunder Clap") and x.res("Thunder Clap")
					and (not x.targetHasDebuff("Thunder Clap"))
					and (x.attackers >= 2 or x.pHealth < 0.75)
			  end },

			-- 14. Heroic Strike (on-next-melee rage dump — checks IsCurrentSpell so it never sticks when already queued!)
			{ id = "heroicstrike", stage = 1, needTarget = true, ab = "Heroic Strike",
			  test = function(x)
				if not (x.hostile and x.inMelee and x.res("Heroic Strike")) then return false end
				if IsCurrentSpell("Heroic Strike") then return false end
				-- Conserve rage for Mortal Strike (30 rage) once learned at Lv 40; before Lv 40 dump freely!
				if x.knowsMortalStrike and x.rage < 45 then return false end
				return true
			  end },
		},
	},

	HUNTER = {
		label = "Hunter",
		usesStanceBar = false,
		stageBDesc = " (keys + Tab + Eat + Move Closer)",
		barsNote = "",
		forbiddenKeys = { W = true, A = true, S = true, D = true, Q = true, E = true, B = true, M = true },
		bindAll = { "C", "R", "T", "V", "H", "1", "2", "3", "4", "5", "6" },
		-- Only true 5-yd targeted melee spells (NEVER Raptor Strike, which is on-next-melee and has no target range check!)
		meleeProbes = { "Wing Clip", "Mongoose Bite" },
		rangedHasMinRange = true,       -- shots need 5 yd: "in shot range" means "not in melee"
		rangedProbes = { "Auto Shot", "Arcane Shot", "Serpent Sting", "Concussive Shot", "Steady Shot" },
		queuedSpell = "Raptor Strike",
		abilities = {
			{ name = "Concussive Shot",      key = "C", color = { 0.35, 0.75, 1.00 }, slug = "concussiveshot", melee = false, fixedSlot = 61 },
			{ name = "Serpent Sting",        key = "R", color = { 0.30, 0.90, 0.30 }, slug = "serpentsting",   melee = false, fixedSlot = 62 },
			{ name = "Hunter's Mark",        key = "T", color = { 1.00, 0.28, 0.28 }, slug = "huntersmark",    melee = false, fixedSlot = 63 },
			{ name = "Mend Pet",             key = "V", color = { 0.35, 0.95, 0.55 }, slug = "mendpet",        melee = false, fixedSlot = 64 },
			{ name = "Wing Clip",            key = "H", color = { 0.95, 0.55, 0.85 }, slug = "wingclip",       melee = true,  fixedSlot = 65 },
			{ name = "Arcane Shot",          key = "1", color = { 0.72, 0.40, 1.00 }, slug = "arcaneshot",     melee = false, barButton = 1 },
			{ name = "Raptor Strike",        key = "2", color = { 1.00, 0.78, 0.20 }, slug = "raptorstrike",   melee = true,  queued = true, barButton = 2 },
			{ name = "Auto Shot",            key = "3", color = { 1.00, 0.92, 0.30 }, slug = "autoshot",       melee = false, autoRepeat = true, barButton = 3 },
			{ name = "Kill Shot",            key = "4", color = { 1.00, 0.18, 0.18 }, slug = "killshot",       melee = false, barButton = 4 },
			{ name = "Steady Shot",          key = "5", color = { 0.95, 0.55, 0.15 }, slug = "steadyshot",     melee = false, barButton = 5 },
			{ name = "Multi-Shot",           key = "6", color = { 0.25, 0.88, 1.00 }, slug = "multishot",      melee = false, barButton = 6 },
			{ name = "Revive Pet",           key = nil, color = { 0.45, 0.95, 0.75 }, slug = "revivepet",      melee = false, fixedSlot = 68 }, -- clicked
			{ name = "Aspect of the Viper",  key = nil, color = { 0.30, 0.55, 1.00 }, slug = "aspectviper",    melee = false, fixedSlot = 69 }, -- clicked
			{ name = "Bestial Wrath",        key = nil, color = { 1.00, 0.25, 0.15 }, slug = "bestialwrath",   melee = false, fixedSlot = 70 }, -- clicked
			{ name = "Aspect of the Hawk",   key = nil, color = { 0.95, 0.72, 0.20 }, slug = "aspecthawk",     melee = false, fixedSlot = 71 }, -- clicked
			{ name = "Aspect of the Monkey", key = nil, color = { 0.85, 0.65, 0.35 }, slug = "aspectmonkey",   melee = false, fixedSlot = 72 }, -- clicked
			-- Pet education (no recorded voice clips yet: visual prompt only; no "slug" so the audio-manifest test stays honest)
			{ name = "Call Pet",   key = nil, color = { 0.55, 0.85, 1.00 }, cmd = "callpet",   melee = false, fixedSlot = 66,
			  macro = "/cast [nopet] Call Pet; [target=pet,dead] Revive Pet" },
			{ name = "Feed Pet",   key = nil, color = { 0.90, 0.70, 0.40 }, cmd = "feedpet",   melee = false, fixedSlot = 67, compactBarButton = 12 },
			{ name = "Pet Attack", key = nil, color = { 1.00, 0.45, 0.25 }, cmd = "petattack", melee = false, compactOnly = true, macro = "/petattack" },
			{ name = "Pet Follow", key = nil, color = { 0.50, 0.90, 0.50 }, cmd = "petfollow", melee = false, compactOnly = true, macro = "/petfollow" },
		},
		rules = {
			-- 1. Combat target acquisition & out-of-combat recovery (Stage B)
			{ id = "tab", stage = 2, needTarget = false, entry = TAB_ENTRY,
			  test = function(x) return x.inCombat and not x.hasTarget end },
			{ id = "eat", stage = 2, needTarget = false, entry = EAT_ENTRY,
			  test = function(x) return (not x.inCombat) and x.pHealth < 0.55 and (not x.eating) end },

			-- 2. Pet care (Lv 10+ once Kaleb has a pet)
			{ id = "revivepet", stage = 1, needTarget = false, ab = "Revive Pet",
			  test = function(x)
				return (not x.inCombat) and x.petDead and x.ready("Revive Pet") and x.res("Revive Pet")
			  end },
			{ id = "mendpet", stage = 1, needTarget = false, ab = "Mend Pet",
			  test = function(x)
				return x.petAlive and x.petHealth < 0.65 and (not x.petHasBuff("Mend Pet"))
					and x.ready("Mend Pet") and x.res("Mend Pet")
			  end },

			-- 2b. Pet education. Prompts only; the child presses every key. Pet Attack/Follow need the compact layout.
			{ id = "callpet", stage = 1, needTarget = false, ab = "Call Pet",
			  test = function(x)
				return (not x.inCombat) and (not x.petExists) and (not x.petDead) and (not x.mounted)
					and x.ready("Call Pet") and x.res("Call Pet")
			  end },
			{ id = "feedpet", stage = 1, needTarget = false, ab = "Feed Pet",
			  test = function(x)
				return (not x.inCombat) and x.petAlive and x.petHappiness == 1
					and (not x.petHasBuff("Feed Pet Effect")) and x.ready("Feed Pet") and x.res("Feed Pet")
			  end },
			{ id = "petfollow", stage = 1, needTarget = false, ab = "Pet Follow",
			  test = function(x)
				-- pull a hurt pet back, or recall a pet that is still fighting after the fight is over
				if not (x.petAlive and x.petFighting) then return false end
				if x.petHealth < 0.35 then return true end                 -- safety prompt always allowed
				return (not x.inCombat) and x.sinceManualAttack > PET_MANUAL_QUIET
			  end },
			{ id = "petattack", stage = 1, needTarget = true, ab = "Pet Attack",
			  test = function(x)
				return x.hostile and x.inCombat and x.petAlive and (not x.petOnTarget)
					and x.petHealth >= 0.35 and x.petEngageSafe
					and x.sinceManualFollow > PET_MANUAL_QUIET     -- the child just called the pet back on purpose
			  end },

			-- 3. Aspect management: Viper when low mana (<25%), Hawk (Lv 10+) or Monkey (Lv 4-9) otherwise
			{ id = "aspectviper", stage = 1, needTarget = true, ab = "Aspect of the Viper",
			  test = function(x)
				return x.hostile and x.manaPct < 0.25 and (not x.hasBuffPlayer("Aspect of the Viper"))
					and x.ready("Aspect of the Viper") and x.res("Aspect of the Viper")
			  end },
			{ id = "aspecthawk", stage = 1, needTarget = true, ab = "Aspect of the Hawk",
			  test = function(x)
				if not x.hostile then return false end
				if x.hasBuffPlayer("Aspect of the Hawk") or x.hasBuffPlayer("Aspect of the Dragonhawk") then return false end
				if x.hasBuffPlayer("Aspect of the Viper") and x.manaPct < 0.85 then return false end
				return x.ready("Aspect of the Hawk") and x.res("Aspect of the Hawk")
			  end },
			{ id = "aspectmonkey", stage = 1, needTarget = true, ab = "Aspect of the Monkey",
			  test = function(x)
				if not x.hostile or x.knowsAspectHawk then return false end
				return (not x.hasBuffPlayer("Aspect of the Monkey"))
					and x.ready("Aspect of the Monkey") and x.res("Aspect of the Monkey")
			  end },

			-- 4. Target too far (>35 yd, neither ranged nor melee) -> Move closer! (Stage B)
			{ id = "closer", stage = 2, needTarget = true, entry = CLOSER_ENTRY,
			  test = function(x) return x.hostile and (not x.inRanged) and (not x.inMelee) end },

			-- 5. Hunter's Mark opener on healthy target
			{ id = "huntersmark", stage = 1, needTarget = true, ab = "Hunter's Mark",
			  test = function(x)
				return x.hostile and x.inRanged and (not x.targetHasDebuff("Hunter's Mark"))
					and x.tHealth > 0.40 and x.ready("Hunter's Mark") and x.res("Hunter's Mark")
			  end },

			-- 6. Bestial Wrath (Lv 40 BM cooldown on 2+ mobs or healthy target when pet is alive)
			{ id = "bestialwrath", stage = 1, needTarget = true, ab = "Bestial Wrath",
			  test = function(x)
				return x.hostile and x.inCombat and x.petAlive
					and (x.attackers >= 2 or x.tHealth > 0.65)
					and x.ready("Bestial Wrath") and x.res("Bestial Wrath")
			  end },

			-- 7. Kill Shot (Lv 71+ finisher at <=20% HP)
			{ id = "killshot", stage = 1, needTarget = true, ab = "Kill Shot",
			  test = function(x) return x.hostile and x.inRanged and x.ready("Kill Shot") and x.res("Kill Shot") end },

			-- 8. Concussive Shot (slow approaching enemy when fighting without a pet or mob targets player)
			{ id = "concussiveshot", stage = 1, needTarget = true, ab = "Concussive Shot",
			  test = function(x)
				return x.hostile and x.inRanged and x.inCombat
					and ((not x.petAlive) or x.targetTargetingPlayer)
					and (not x.targetHasDebuff("Concussive Shot"))
					and x.tHealth > 0.25 and x.ready("Concussive Shot") and x.res("Concussive Shot")
			  end },

			-- 9. Serpent Sting (core DoT on healthy target)
			{ id = "serpentsting", stage = 1, needTarget = true, ab = "Serpent Sting",
			  test = function(x)
				return x.hostile and x.inRanged and (not x.myDebuffTarget("Serpent Sting"))
					and x.tHealth > 0.25 and x.ready("Serpent Sting") and x.res("Serpent Sting")
			  end },

			-- 10. Multi-Shot (Lv 18+ AoE on 2+ attackers)
			{ id = "multishot", stage = 1, needTarget = true, ab = "Multi-Shot",
			  test = function(x)
				return x.hostile and x.inRanged and x.inCombat and x.attackers >= 2
					and x.ready("Multi-Shot") and x.res("Multi-Shot")
			  end },

			-- 11. Arcane Shot (instant ranged damage on 6s CD)
			{ id = "arcaneshot", stage = 1, needTarget = true, ab = "Arcane Shot",
			  test = function(x) return x.hostile and x.inRanged and x.ready("Arcane Shot") and x.res("Arcane Shot") end },

			-- 12. Auto Shot (make sure ranged auto-shooting is active and usable — skips if out of ammo!)
			{ id = "autoshot", stage = 1, needTarget = true, ab = "Auto Shot",
			  test = function(x)
				return x.hostile and x.inRanged and (not x.autoShooting)
					and x.ready("Auto Shot") and x.res("Auto Shot")
			  end },

			-- 13. Steady Shot (Lv 50+ filler between Arcane Shot CDs)
			{ id = "steadyshot", stage = 1, needTarget = true, ab = "Steady Shot",
			  test = function(x)
				return x.hostile and x.inRanged and x.autoShooting
					and x.ready("Steady Shot") and x.res("Steady Shot")
			  end },

			-- 14. Melee fallback: Wing Clip (slow) then Raptor Strike (on-next-melee strike)
			-- Never suggest melee abilities while target is in ranged distance (>= 5 yd).
			{ id = "wingclip", stage = 1, needTarget = true, ab = "Wing Clip",
			  test = function(x)
				return x.hostile and x.inMelee and (not x.inRanged) and x.inCombat
					and (not x.targetHasDebuff("Wing Clip"))
					and x.tHealth > 0.20 and x.ready("Wing Clip") and x.res("Wing Clip")
			  end },
			{ id = "raptorstrike", stage = 1, needTarget = true, ab = "Raptor Strike",
			  test = function(x)
				if not (x.hostile and x.inMelee and (not x.inRanged) and x.ready("Raptor Strike") and x.res("Raptor Strike")) then return false end
				if IsCurrentSpell("Raptor Strike") then return false end
				return true
			  end },
		},
	},

	PALADIN = {
		label = "Retribution Paladin",
		usesStanceBar = false,
		stageBDesc = " (keys + Tab + Eat + Drink + Move Closer)",
		barsNote = "",
		forbiddenKeys = { W = true, A = true, S = true, D = true, Q = true, E = true, B = true, M = true },
		bindAll = { "C", "R", "T", "V", "H", "1", "2", "3", "4", "5", "6" },
		meleeProbes = { "Crusader Strike" },
		rangedProbes = { "Judgement of Light", "Exorcism", "Hammer of Justice" },
		queuedSpell = nil,
		abilities = {
			{ name = "Judgement of Light", key = "1", color = { 1.00, 0.90, 0.25 }, slug = "judgementoflight", melee = true, barButton = 1 },
			{ name = "Crusader Strike", key = "2", color = { 1.00, 0.45, 0.20 }, slug = "crusaderstrike", melee = true, barButton = 2 },
			{ name = "Divine Storm", key = "3", color = { 0.95, 0.65, 0.15 }, slug = "divinestorm", melee = true, barButton = 3 },
			{ name = "Hammer of Wrath", key = "4", color = { 1.00, 0.20, 0.20 }, slug = "hammerofwrath", melee = false, barButton = 4 },
			{ name = "Consecration", key = "5", color = { 0.75, 0.45, 1.00 }, slug = "consecration", melee = true, barButton = 5 },
			{ name = "Exorcism", key = "6", color = { 0.25, 0.88, 1.00 }, slug = "exorcism", melee = false, barButton = 6 },
			{ name = "Seal of Righteousness", key = "C", color = { 0.95, 0.75, 0.20 }, slug = "sealofrighteousness", melee = false, fixedSlot = 61, upgradeTo = "Seal of Command" },
			{ name = "Seal of Command", key = "C", color = { 0.30, 0.75, 1.00 }, slug = "sealofcommand", melee = false, fixedSlot = 61 },
			{ name = "Hammer of Justice", key = "R", color = { 0.40, 0.95, 0.55 }, slug = "hammerofjustice", melee = false, fixedSlot = 62 },
			{ name = "Holy Light", key = "T", color = { 0.35, 0.95, 0.85 }, slug = "holylight", melee = false, fixedSlot = 63, selfCast = true, upgradeTo = "Flash of Light" },
			{ name = "Flash of Light", key = "T", color = { 0.95, 0.55, 0.85 }, slug = "flashoflight", melee = false, fixedSlot = 63, selfCast = true },
			{ name = "Lay on Hands", key = "V", color = { 0.55, 0.70, 1.00 }, slug = "layonhands", melee = false, fixedSlot = 64, selfCast = true },
			{ name = "Judgement of Wisdom", key = "H", color = { 1.00, 0.90, 0.25 }, slug = "judgementofwisdom", melee = true, fixedSlot = 65 },
			{ name = "Blessing of Might", key = nil, color = { 1.00, 0.45, 0.20 }, slug = "blessingofmight", melee = false, fixedSlot = 72, selfCast = true }, -- clicked
		},
		rules = {
			{ id = "tab", stage = 2, needTarget = false, entry = TAB_ENTRY,
			  test = function(x) return x.inCombat and not x.hasTarget end },
			-- Stay alive first
			{ id = "layonhands", stage = 1, needTarget = false, ab = "Lay on Hands",
			  test = function(x) return x.inCombat and x.pHealth < 0.20 and x.can("Lay on Hands") end },
			{ id = "flashoflight", stage = 1, needTarget = false, ab = "Flash of Light",
			  test = function(x) return x.inCombat and x.pHealth < 0.45 and x.can("Flash of Light") end },
			-- Lv 1-19: Holy Light on the same key
			{ id = "holylight", stage = 1, needTarget = false, ab = "Holy Light",
			  test = function(x) return x.inCombat and x.pHealth < 0.45 and x.can("Holy Light") end },
			{ id = "eat", stage = 2, needTarget = false, entry = EAT_ENTRY,
			  test = function(x) return (not x.inCombat) and x.pHealth < 0.55 and (not x.eating) end },
			{ id = "drink", stage = 2, needTarget = false, entry = DRINK_ENTRY,
			  test = function(x) return (not x.inCombat) and x.manaPct < 0.30 and (not x.eating) end },
			-- Buff and seal before the fight (a seal is needed for every Judgement)
			{ id = "blessingofmight", stage = 1, needTarget = true, ab = "Blessing of Might",
			  test = function(x) return x.hostile and not (x.hasBuffPlayer("Blessing of Might") or x.hasBuffPlayer("Greater Blessing of Might") or x.hasBuffPlayer("Battle Shout")) and x.can("Blessing of Might") end },
			{ id = "sealofcommand", stage = 1, needTarget = true, ab = "Seal of Command",
			  test = function(x) return x.hostile and (not x.hasBuffPlayer("Seal of Command")) and x.can("Seal of Command") end },
			{ id = "sealofrighteousness", stage = 1, needTarget = true, ab = "Seal of Righteousness",
			  test = function(x) return x.hostile and (not x.hasBuffPlayer("Seal of Righteousness")) and x.can("Seal of Righteousness") end },
			-- Stun a caster, or any enemy when badly hurt (10 yd)
			{ id = "hammerofjustice", stage = 1, needTarget = true, ab = "Hammer of Justice",
			  test = function(x) return x.hostile and x.inRanged and x.inCombat and (x.targetCasting or x.pHealth < 0.35) and IsSpellInRange("Hammer of Justice", "target") == 1 and x.can("Hammer of Justice") end },
			-- Lv 44 finisher (30 yd)
			{ id = "hammerofwrath", stage = 1, needTarget = true, ab = "Hammer of Wrath",
			  test = function(x) return x.hostile and IsSpellInRange("Hammer of Wrath", "target") == 1 and x.tHealth <= 0.20 and x.can("Hammer of Wrath") end },
			-- Low mana: Wisdom. Otherwise Light. (10 yd, shared cooldown)
			{ id = "judgementofwisdom", stage = 1, needTarget = true, ab = "Judgement of Wisdom",
			  test = function(x) return x.hostile and x.manaPct < 0.40 and IsSpellInRange("Judgement of Wisdom", "target") == 1 and x.can("Judgement of Wisdom") end },
			{ id = "judgementoflight", stage = 1, needTarget = true, ab = "Judgement of Light",
			  test = function(x) return x.hostile and IsSpellInRange("Judgement of Light", "target") == 1 and x.can("Judgement of Light") end },
			-- Art of War makes Exorcism instant
			{ id = "exorcism", stage = 1, needTarget = true, ab = "Exorcism",
			  test = function(x) return x.hostile and x.hasBuffPlayer("The Art of War") and IsSpellInRange("Exorcism", "target") == 1 and x.can("Exorcism") end },
			-- Exorcism also pulls from far away
			{ id = "exorcismpull", stage = 1, needTarget = true, ab = "Exorcism",
			  test = function(x) return x.hostile and (not x.inMelee) and (not x.inCombat) and IsSpellInRange("Exorcism", "target") == 1 and x.can("Exorcism") end },
			-- Too far away: never suggest something that cannot reach
			{ id = "closer", stage = 2, needTarget = true, entry = CLOSER_ENTRY,
			  test = function(x) return x.hostile and (not x.inMelee) end },
			{ id = "divinestormaoe", stage = 1, needTarget = true, ab = "Divine Storm",
			  test = function(x) return x.hostile and x.inMelee and x.attackers >= 2 and x.can("Divine Storm") end },
			{ id = "crusaderstrike", stage = 1, needTarget = true, ab = "Crusader Strike",
			  test = function(x) return x.hostile and x.inMelee and x.can("Crusader Strike") end },
			{ id = "divinestorm", stage = 1, needTarget = true, ab = "Divine Storm",
			  test = function(x) return x.hostile and x.inMelee and x.can("Divine Storm") end },
			{ id = "consecration", stage = 1, needTarget = true, ab = "Consecration",
			  test = function(x) return x.hostile and x.inMelee and x.inCombat and x.manaPct > 0.40 and (x.attackers >= 2 or x.tHealth > 0.50) and x.can("Consecration") end },
		},
	},

	DRUID = {
		label = "Feral Druid",
		usesStanceBar = false,
		fillFormBar = true,             -- Cat Form shows its own Bar 1 (slots 73-84): fill its empty slots after a shift
		stageBDesc = " (keys + Tab + Eat + Drink + Move Closer)",
		barsNote = "",
		forbiddenKeys = { W = true, A = true, S = true, D = true, Q = true, E = true, B = true, M = true },
		bindAll = { "C", "R", "T", "V", "H", "1", "2", "3", "4", "5", "6" },
		meleeProbes = { "Claw", "Mangle (Cat)", "Rake", "Rip", "Ferocious Bite" },
		rangedProbes = { "Wrath", "Moonfire" },
		queuedSpell = nil,
		abilities = {
			{ name = "Wrath", key = "1", color = { 1.00, 0.90, 0.25 }, slug = "wrath", melee = false, barButton = 1, form = "caster", upgradeTo = "Claw" },
			{ name = "Claw", key = "1", color = { 1.00, 0.45, 0.20 }, slug = "claw", melee = true, barButton = 1, form = "cat", upgradeTo = "Mangle (Cat)" },
			{ name = "Mangle (Cat)", key = "1", color = { 0.95, 0.65, 0.15 }, slug = "mangle", melee = true, barButton = 1, label = "Mangle", form = "cat" },
			{ name = "Ferocious Bite", key = "2", color = { 1.00, 0.20, 0.20 }, slug = "ferociousbite", melee = true, barButton = 2, form = "cat" },
			{ name = "Moonfire", key = "3", color = { 0.75, 0.45, 1.00 }, slug = "moonfire", melee = false, barButton = 3, form = "caster", upgradeTo = "Rake" },
			{ name = "Rake", key = "3", color = { 0.25, 0.88, 1.00 }, slug = "rake", melee = true, barButton = 3, form = "cat" },
			{ name = "Rip", key = "4", color = { 0.95, 0.75, 0.20 }, slug = "rip", melee = true, barButton = 4, form = "cat" },
			{ name = "Savage Roar", key = "5", color = { 0.30, 0.75, 1.00 }, slug = "savageroar", melee = false, barButton = 5, form = "cat" },
			{ name = "Tiger's Fury", key = "6", color = { 0.40, 0.95, 0.55 }, slug = "tigersfury", melee = false, barButton = 6, form = "cat" },
			{ name = "Cat Form", key = "C", color = { 0.35, 0.95, 0.85 }, slug = "catform", melee = false, fixedSlot = 61, macro = "/cast !Cat Form" },
			{ name = "Faerie Fire (Feral)", key = "R", color = { 0.95, 0.55, 0.85 }, slug = "faeriefire", melee = false, fixedSlot = 62, label = "Faerie Fire" },
			{ name = "Rejuvenation", key = "T", color = { 0.55, 0.70, 1.00 }, slug = "rejuvenation", melee = false, fixedSlot = 63, selfCast = true },
			{ name = "Barkskin", key = "V", color = { 1.00, 0.90, 0.25 }, slug = "barkskin", melee = false, fixedSlot = 64 },
			{ name = "Swipe (Cat)", key = "H", color = { 1.00, 0.45, 0.20 }, slug = "swipe", melee = true, fixedSlot = 65, label = "Swipe" },
			{ name = "Mark of the Wild", key = nil, color = { 0.95, 0.65, 0.15 }, slug = "markofthewild", melee = false, fixedSlot = 72, selfCast = true }, -- clicked
		},
		rules = {
			{ id = "tab", stage = 2, needTarget = false, entry = TAB_ENTRY,
			  test = function(x) return x.inCombat and not x.hasTarget end },
			-- Stay alive first. Barkskin works in every form
			{ id = "barkskin", stage = 1, needTarget = false, ab = "Barkskin",
			  test = function(x) return x.inCombat and x.pHealth < 0.50 and x.can("Barkskin") end },
			-- From Cat Form the client shifts out by itself
			{ id = "rejuvenation", stage = 1, needTarget = false, ab = "Rejuvenation",
			  test = function(x) return x.inCombat and x.pHealth < 0.40 and (not x.hasBuffPlayer("Rejuvenation")) and x.canUnshifted("Rejuvenation") end },
			{ id = "eat", stage = 2, needTarget = false, entry = EAT_ENTRY,
			  test = function(x) return (not x.inCombat) and x.pHealth < 0.55 and (not x.eating) end },
			{ id = "drink", stage = 2, needTarget = false, entry = DRINK_ENTRY,
			  test = function(x) return (not x.inCombat) and x.manaPct < 0.30 and (not x.eating) end },
			{ id = "markofthewild", stage = 1, needTarget = true, ab = "Mark of the Wild",
			  test = function(x) return x.hostile and (not x.inCombat) and (not x.formed) and not (x.hasBuffPlayer("Mark of the Wild") or x.hasBuffPlayer("Gift of the Wild")) and x.can("Mark of the Wild") end },
			-- Lv 20+: fight as a cat
			{ id = "catform", stage = 1, needTarget = true, ab = "Cat Form",
			  test = function(x) return x.hostile and x.canCat and (not x.cat) and x.can("Cat Form") end },
			-- Lv 1-19: Moonfire, then Wrath
			{ id = "moonfire", stage = 1, needTarget = true, ab = "Moonfire",
			  test = function(x) return (not x.canCat) and x.hostile and x.inRanged and x.tHealth > 0.30 and (not x.myDebuffTarget("Moonfire")) and x.canUnshifted("Moonfire") end },
			{ id = "wrath", stage = 1, needTarget = true, ab = "Wrath",
			  test = function(x) return (not x.canCat) and x.hostile and x.inRanged and x.canUnshifted("Wrath") end },
			-- Costs nothing and pulls from far away
			{ id = "faeriefire", stage = 1, needTarget = true, ab = "Faerie Fire (Feral)",
			  test = function(x) return x.hostile and x.cat and x.tHealth > 0.50 and IsSpellInRange(apiName("Faerie Fire (Feral)"), "target") == 1 and not (x.targetHasDebuff("Faerie Fire (Feral)") or x.targetHasDebuff("Faerie Fire")) and x.can("Faerie Fire (Feral)") end },
			-- Too far away: never suggest something that cannot reach
			{ id = "closer", stage = 2, needTarget = true, entry = CLOSER_ENTRY,
			  test = function(x) return x.hostile and ((x.canCat and not x.inMelee) or ((not x.canCat) and not x.inRanged)) end },
			{ id = "tigersfury", stage = 1, needTarget = true, ab = "Tiger's Fury",
			  test = function(x) return x.hostile and x.inMelee and x.cat and x.inCombat and x.power < 40 and x.can("Tiger's Fury") end },
			{ id = "swipe", stage = 1, needTarget = true, ab = "Swipe (Cat)",
			  test = function(x) return x.hostile and x.inMelee and x.cat and x.attackers >= 3 and x.can("Swipe (Cat)") end },
			{ id = "savageroar", stage = 1, needTarget = true, ab = "Savage Roar",
			  test = function(x) return x.hostile and x.inMelee and x.cat and x.cp >= 1 and x.tHealth > 0.35 and (not x.hasBuffPlayer("Savage Roar")) and x.can("Savage Roar") end },
			{ id = "rake", stage = 1, needTarget = true, ab = "Rake",
			  test = function(x) return x.hostile and x.inMelee and x.cat and x.cp < 5 and x.tHealth > 0.30 and (not x.myDebuffTarget("Rake")) and x.can("Rake") end },
			-- Long fights: Rip. Otherwise Ferocious Bite
			{ id = "rip", stage = 1, needTarget = true, ab = "Rip",
			  test = function(x) return x.hostile and x.inMelee and x.cat and x.cp >= 4 and x.tHealth > 0.50 and (not x.myDebuffTarget("Rip")) and x.can("Rip") end },
			{ id = "ferociousbite", stage = 1, needTarget = true, ab = "Ferocious Bite",
			  test = function(x) return x.hostile and x.inMelee and x.cat and (x.cp >= 4 or (x.cp >= 2 and x.tHealth < 0.35)) and x.can("Ferocious Bite") end },
			-- Lv 20-31: Rip is the only finisher
			{ id = "ripearly", stage = 1, needTarget = true, ab = "Rip",
			  test = function(x) return x.hostile and x.inMelee and x.cat and x.cp >= 4 and (not x.knowsBite) and (not x.myDebuffTarget("Rip")) and x.can("Rip") end },
			{ id = "mangle", stage = 1, needTarget = true, ab = "Mangle (Cat)",
			  test = function(x) return x.hostile and x.inMelee and x.cat and (x.cp < 5 or not x.knowsBite) and x.can("Mangle (Cat)") end },
			{ id = "claw", stage = 1, needTarget = true, ab = "Claw",
			  test = function(x) return x.hostile and x.inMelee and x.cat and (x.cp < 5 or not x.knowsBite) and x.can("Claw") end },
		},
	},

	MAGE = {
		label = "Frost Mage",
		usesStanceBar = false,
		stageBDesc = " (keys + Tab + Eat + Drink + Move Closer)",
		barsNote = "",
		forbiddenKeys = { W = true, A = true, S = true, D = true, Q = true, E = true, B = true, M = true },
		bindAll = { "C", "R", "T", "V", "H", "1", "2", "3", "4", "5", "6" },
		meleeProbes = {},
		rangedProbes = { "Frostbolt", "Fireball" },
		queuedSpell = nil,
		abilities = {
			{ name = "Fireball", key = "1", color = { 1.00, 0.90, 0.25 }, slug = "fireball", melee = false, barButton = 1, upgradeTo = "Frostbolt" },
			{ name = "Frostbolt", key = "1", color = { 1.00, 0.45, 0.20 }, slug = "frostbolt", melee = false, barButton = 1 },
			{ name = "Fire Blast", key = "2", color = { 0.95, 0.65, 0.15 }, slug = "fireblast", melee = false, barButton = 2 },
			{ name = "Ice Lance", key = "3", color = { 1.00, 0.20, 0.20 }, slug = "icelance", melee = false, barButton = 3 },
			{ name = "Cone of Cold", key = "4", color = { 0.75, 0.45, 1.00 }, slug = "coneofcold", melee = false, barButton = 4 },
			{ name = "Frost Nova", key = "5", color = { 0.25, 0.88, 1.00 }, slug = "frostnova", melee = false, barButton = 5 },
			{ name = "Icy Veins", key = "6", color = { 0.95, 0.75, 0.20 }, slug = "icyveins", melee = false, barButton = 6 },
			{ name = "Summon Water Elemental", key = "C", color = { 0.30, 0.75, 1.00 }, slug = "summonwaterelemental", melee = false, fixedSlot = 61 },
			{ name = "Counterspell", key = "R", color = { 0.40, 0.95, 0.55 }, slug = "counterspell", melee = false, fixedSlot = 62 },
			{ name = "Ice Barrier", key = "T", color = { 0.35, 0.95, 0.85 }, slug = "icebarrier", melee = false, fixedSlot = 63 },
			{ name = "Blink", key = "V", color = { 0.95, 0.55, 0.85 }, slug = "blink", melee = false, fixedSlot = 64 },
			{ name = "Polymorph", key = "H", color = { 0.55, 0.70, 1.00 }, slug = "polymorph", melee = false, fixedSlot = 65 },
			{ name = "Evocation", key = nil, color = { 1.00, 0.90, 0.25 }, slug = "evocation", melee = false, fixedSlot = 68 }, -- clicked
			{ name = "Frost Armor", key = nil, color = { 1.00, 0.45, 0.20 }, slug = "frostarmor", melee = false, fixedSlot = 69, upgradeTo = "Ice Armor" }, -- clicked
			{ name = "Ice Armor", key = nil, color = { 0.95, 0.65, 0.15 }, slug = "icearmor", melee = false, fixedSlot = 70 }, -- clicked
			{ name = "Arcane Intellect", key = nil, color = { 1.00, 0.20, 0.20 }, slug = "arcaneintellect", melee = false, fixedSlot = 72, selfCast = true }, -- clicked
		},
		rules = {
			{ id = "tab", stage = 2, needTarget = false, entry = TAB_ENTRY,
			  test = function(x) return x.inCombat and not x.hasTarget end },
			{ id = "eat", stage = 2, needTarget = false, entry = EAT_ENTRY,
			  test = function(x) return (not x.inCombat) and x.pHealth < 0.55 and (not x.eating) end },
			{ id = "drink", stage = 2, needTarget = false, entry = DRINK_ENTRY,
			  test = function(x) return (not x.inCombat) and x.manaPct < 0.30 and (not x.eating) end },
			{ id = "arcaneintellect", stage = 1, needTarget = true, ab = "Arcane Intellect",
			  test = function(x) return x.hostile and not (x.hasBuffPlayer("Arcane Intellect") or x.hasBuffPlayer("Arcane Brilliance") or x.hasBuffPlayer("Dalaran Intellect") or x.hasBuffPlayer("Dalaran Brilliance")) and x.can("Arcane Intellect") end },
			{ id = "icearmor", stage = 1, needTarget = true, ab = "Ice Armor",
			  test = function(x) return x.hostile and (not x.hasArmor) and x.can("Ice Armor") end },
			{ id = "frostarmor", stage = 1, needTarget = true, ab = "Frost Armor",
			  test = function(x) return x.hostile and (not x.hasArmor) and x.can("Frost Armor") end },
			{ id = "counterspell", stage = 1, needTarget = true, ab = "Counterspell",
			  test = function(x) return x.hostile and x.inRanged and x.targetCasting and x.can("Counterspell") end },
			-- Do not hit the sheep: find the other enemy
			{ id = "sheep", stage = 2, needTarget = true, entry = TAB_ENTRY,
			  test = function(x) return x.inCombat and x.attackers >= 2 and x.targetHasDebuff("Polymorph") end },
			-- Two enemies: turn the fresh one into a sheep
			{ id = "polymorph", stage = 1, needTarget = true, ab = "Polymorph",
			  test = function(x) return x.hostile and x.inRanged and x.inCombat and x.attackers >= 2 and x.tHealth > 0.95 and (x.creatureType == "Beast" or x.creatureType == "Humanoid") and (not x.targetHasDebuff("Polymorph")) and x.can("Polymorph") end },
			{ id = "icebarrier", stage = 1, needTarget = true, ab = "Ice Barrier",
			  test = function(x) return x.hostile and x.inCombat and (not x.hasBuffPlayer("Ice Barrier")) and x.can("Ice Barrier") end },
			-- Enemy too close: freeze it, then Blink away
			{ id = "frostnova", stage = 1, needTarget = true, ab = "Frost Nova",
			  test = function(x) return x.hostile and x.inMelee and x.inCombat and x.targetTargetingPlayer and (not x.frozen) and x.can("Frost Nova") end },
			{ id = "blink", stage = 1, needTarget = true, ab = "Blink",
			  test = function(x) return x.hostile and x.inMelee and x.inCombat and x.frozen and x.targetTargetingPlayer and x.can("Blink") end },
			{ id = "evocation", stage = 1, needTarget = false, ab = "Evocation",
			  test = function(x) return x.inCombat and x.manaPct < 0.15 and (x.frozen or not x.inMelee) and x.can("Evocation") end },
			-- Too far away: never suggest something that cannot reach
			{ id = "closer", stage = 2, needTarget = true, entry = CLOSER_ENTRY,
			  test = function(x) return x.hostile and (not x.inRanged) end },
			{ id = "summonwaterelemental", stage = 1, needTarget = true, ab = "Summon Water Elemental",
			  test = function(x) return x.hostile and x.inRanged and x.inCombat and (not x.petAlive) and (x.attackers >= 2 or x.tHealth > 0.50) and x.can("Summon Water Elemental") end },
			{ id = "icyveins", stage = 1, needTarget = true, ab = "Icy Veins",
			  test = function(x) return x.hostile and x.inRanged and x.inCombat and (x.attackers >= 2 or x.tHealth > 0.65) and x.can("Icy Veins") end },
			-- Triple damage on a frozen enemy
			{ id = "icelance", stage = 1, needTarget = true, ab = "Ice Lance",
			  test = function(x) return x.hostile and x.inRanged and (x.frozen or x.hasBuffPlayer("Fingers of Frost")) and x.can("Ice Lance") end },
			{ id = "coneofcold", stage = 1, needTarget = true, ab = "Cone of Cold",
			  test = function(x) return x.hostile and x.inMelee and x.inCombat and x.can("Cone of Cold") end },
			{ id = "fireblast", stage = 1, needTarget = true, ab = "Fire Blast",
			  test = function(x) return x.hostile and x.inRanged and x.inCombat and (x.tHealth < 0.25 or x.inMelee) and IsSpellInRange("Fire Blast", "target") == 1 and x.can("Fire Blast") end },
			{ id = "frostbolt", stage = 1, needTarget = true, ab = "Frostbolt",
			  test = function(x) return x.hostile and x.inRanged and x.can("Frostbolt") end },
			-- Lv 1-3: Fireball on the same key
			{ id = "fireball", stage = 1, needTarget = true, ab = "Fireball",
			  test = function(x) return x.hostile and x.inRanged and x.can("Fireball") end },
		},
	},

	WARLOCK = {
		label = "Demonology Warlock",
		usesStanceBar = false,
		stageBDesc = " (keys + Tab + Eat + Drink + Move Closer)",
		barsNote = "",
		forbiddenKeys = { W = true, A = true, S = true, D = true, Q = true, E = true, B = true, M = true },
		bindAll = { "C", "R", "T", "V", "H", "1", "2", "3", "4", "5", "6" },
		meleeProbes = {},
		rangedProbes = { "Shadow Bolt", "Corruption", "Immolate" },
		queuedSpell = nil,
		abilities = {
			{ name = "Shadow Bolt", key = "1", color = { 1.00, 0.90, 0.25 }, slug = "shadowbolt", melee = false, barButton = 1 },
			{ name = "Corruption", key = "2", color = { 1.00, 0.45, 0.20 }, slug = "corruption", melee = false, barButton = 2 },
			{ name = "Curse of Agony", key = "3", color = { 0.95, 0.65, 0.15 }, slug = "curseofagony", melee = false, barButton = 3 },
			{ name = "Immolate", key = "4", color = { 1.00, 0.20, 0.20 }, slug = "immolate", melee = false, barButton = 4 },
			{ name = "Drain Life", key = "5", color = { 0.75, 0.45, 1.00 }, slug = "drainlife", melee = false, barButton = 5 },
			{ name = "Death Coil", key = "6", color = { 0.25, 0.88, 1.00 }, slug = "deathcoil", melee = false, barButton = 6 },
			{ name = "Soul Fire", key = "C", color = { 0.95, 0.75, 0.20 }, slug = "soulfire", melee = false, fixedSlot = 61 },
			{ name = "Drain Soul", key = "R", color = { 0.30, 0.75, 1.00 }, slug = "drainsoul", melee = false, fixedSlot = 62 },
			{ name = "Fear", key = "T", color = { 0.40, 0.95, 0.55 }, slug = "fear", melee = false, fixedSlot = 63 },
			{ name = "Life Tap", key = "V", color = { 0.35, 0.95, 0.85 }, slug = "lifetap", melee = false, fixedSlot = 64 },
			{ name = "Incinerate", key = "H", color = { 0.95, 0.55, 0.85 }, slug = "incinerate", melee = false, fixedSlot = 65 },
			{ name = "Summon Felguard", key = nil, color = { 0.55, 0.70, 1.00 }, slug = "summonfelguard", melee = false, fixedSlot = 68 }, -- clicked
			{ name = "Summon Voidwalker", key = nil, color = { 1.00, 0.90, 0.25 }, slug = "summonvoidwalker", melee = false, fixedSlot = 69 }, -- clicked
			{ name = "Summon Imp", key = nil, color = { 1.00, 0.45, 0.20 }, slug = "summonimp", melee = false, fixedSlot = 70 }, -- clicked
			{ name = "Demon Armor", key = nil, color = { 0.95, 0.65, 0.15 }, slug = "demonarmor", melee = false, fixedSlot = 71, upgradeTo = "Fel Armor" }, -- clicked
			{ name = "Fel Armor", key = nil, color = { 1.00, 0.20, 0.20 }, slug = "felarmor", melee = false, fixedSlot = 72 }, -- clicked
		},
		rules = {
			{ id = "tab", stage = 2, needTarget = false, entry = TAB_ENTRY,
			  test = function(x) return x.inCombat and not x.hasTarget end },
			{ id = "eat", stage = 2, needTarget = false, entry = EAT_ENTRY,
			  test = function(x) return (not x.inCombat) and x.pHealth < 0.55 and (not x.eating) end },
			{ id = "drink", stage = 2, needTarget = false, entry = DRINK_ENTRY,
			  test = function(x) return (not x.inCombat) and x.manaPct < 0.30 and (not x.eating) end },
			-- Bring a pet (the big ones need a Soul Shard)
			{ id = "summonfelguard", stage = 1, needTarget = false, ab = "Summon Felguard",
			  test = function(x) return (not x.inCombat) and (not x.petAlive) and (not x.mounted) and x.shards > 0 and x.can("Summon Felguard") end },
			{ id = "summonvoidwalker", stage = 1, needTarget = false, ab = "Summon Voidwalker",
			  test = function(x) return (not x.inCombat) and (not x.petAlive) and (not x.mounted) and x.shards > 0 and x.can("Summon Voidwalker") end },
			{ id = "summonimp", stage = 1, needTarget = false, ab = "Summon Imp",
			  test = function(x) return (not x.inCombat) and (not x.petAlive) and (not x.mounted) and x.can("Summon Imp") end },
			{ id = "felarmor", stage = 1, needTarget = true, ab = "Fel Armor",
			  test = function(x) return x.hostile and not (x.hasBuffPlayer("Fel Armor") or x.hasBuffPlayer("Demon Armor")) and x.can("Fel Armor") end },
			{ id = "demonarmor", stage = 1, needTarget = true, ab = "Demon Armor",
			  test = function(x) return x.hostile and (not x.hasBuffPlayer("Demon Armor")) and x.can("Demon Armor") end },
			-- Stay alive: Death Coil, Fear, Drain Life
			{ id = "deathcoil", stage = 1, needTarget = true, ab = "Death Coil",
			  test = function(x) return x.hostile and x.inRanged and x.inCombat and x.pHealth < 0.45 and x.can("Death Coil") end },
			{ id = "fear", stage = 1, needTarget = true, ab = "Fear",
			  test = function(x) return x.hostile and x.inRanged and x.inCombat and x.pHealth < 0.35 and x.targetTargetingPlayer and (not x.targetHasDebuff("Fear")) and IsSpellInRange("Fear", "target") == 1 and x.can("Fear") end },
			{ id = "drainlife", stage = 1, needTarget = true, ab = "Drain Life",
			  test = function(x) return x.hostile and x.inRanged and x.inCombat and x.pHealth < 0.55 and IsSpellInRange("Drain Life", "target") == 1 and x.can("Drain Life") end },
			{ id = "lifetap", stage = 1, needTarget = true, ab = "Life Tap",
			  test = function(x) return x.hostile and x.manaPct < 0.30 and x.pHealth > 0.60 and x.can("Life Tap") end },
			-- Too far away: never suggest something that cannot reach
			{ id = "closer", stage = 2, needTarget = true, entry = CLOSER_ENTRY,
			  test = function(x) return x.hostile and (not x.inRanged) end },
			-- Keep three Soul Shards
			{ id = "drainsoul", stage = 1, needTarget = true, ab = "Drain Soul",
			  test = function(x) return x.hostile and x.inRanged and x.inCombat and x.tHealth < 0.25 and x.shards < 3 and IsSpellInRange("Drain Soul", "target") == 1 and x.can("Drain Soul") end },
			-- Demonology procs: Decimation and Molten Core
			{ id = "soulfire", stage = 1, needTarget = true, ab = "Soul Fire",
			  test = function(x) return x.hostile and x.inRanged and x.hasBuffPlayer("Decimation") and x.can("Soul Fire") end },
			{ id = "incinerate", stage = 1, needTarget = true, ab = "Incinerate",
			  test = function(x) return x.hostile and x.inRanged and x.hasBuffPlayer("Molten Core") and x.can("Incinerate") end },
			{ id = "corruption", stage = 1, needTarget = true, ab = "Corruption",
			  test = function(x) return x.hostile and x.inRanged and x.tHealth > 0.30 and (not x.myDebuffTarget("Corruption")) and x.can("Corruption") end },
			{ id = "curseofagony", stage = 1, needTarget = true, ab = "Curse of Agony",
			  test = function(x) return x.hostile and x.inRanged and x.tHealth > 0.40 and (not x.myDebuffTarget("Curse of Agony")) and x.can("Curse of Agony") end },
			{ id = "immolate", stage = 1, needTarget = true, ab = "Immolate",
			  test = function(x) return x.hostile and x.inRanged and x.tHealth > 0.40 and (not x.myDebuffTarget("Immolate")) and x.can("Immolate") end },
			{ id = "shadowbolt", stage = 1, needTarget = true, ab = "Shadow Bolt",
			  test = function(x) return x.hostile and x.inRanged and x.can("Shadow Bolt") end },
		},
	},

	PRIEST = {
		label = "Shadow Priest",
		usesStanceBar = false,
		fillFormBar = true,             -- Shadowform may show its own Bar 1
		stageBDesc = " (keys + Tab + Eat + Drink + Move Closer)",
		barsNote = "",
		forbiddenKeys = { W = true, A = true, S = true, D = true, Q = true, E = true, B = true, M = true },
		bindAll = { "C", "R", "T", "V", "1", "2", "3", "4", "5", "6" },
		meleeProbes = {},
		rangedProbes = { "Shadow Word: Pain", "Mind Blast", "Smite" },
		queuedSpell = nil,
		abilities = {
			{ name = "Smite", key = "1", color = { 1.00, 0.90, 0.25 }, slug = "smite", melee = false, barButton = 1, upgradeTo = "Mind Flay" },
			{ name = "Mind Flay", key = "1", color = { 1.00, 0.45, 0.20 }, slug = "mindflay", melee = false, barButton = 1 },
			{ name = "Shadow Word: Pain", key = "2", color = { 0.95, 0.65, 0.15 }, slug = "shadowwordpain", melee = false, barButton = 2 },
			{ name = "Mind Blast", key = "3", color = { 1.00, 0.20, 0.20 }, slug = "mindblast", melee = false, barButton = 3 },
			{ name = "Vampiric Touch", key = "4", color = { 0.75, 0.45, 1.00 }, slug = "vampirictouch", melee = false, barButton = 4 },
			{ name = "Devouring Plague", key = "5", color = { 0.25, 0.88, 1.00 }, slug = "devouringplague", melee = false, barButton = 5 },
			{ name = "Shadow Word: Death", key = "6", color = { 0.95, 0.75, 0.20 }, slug = "shadowworddeath", melee = false, barButton = 6 },
			{ name = "Power Word: Shield", key = "C", color = { 0.30, 0.75, 1.00 }, slug = "powerwordshield", melee = false, fixedSlot = 61, selfCast = true },
			{ name = "Psychic Scream", key = "R", color = { 0.40, 0.95, 0.55 }, slug = "psychicscream", melee = false, fixedSlot = 62 },
			{ name = "Lesser Heal", key = "T", color = { 0.35, 0.95, 0.85 }, slug = "lesserheal", melee = false, fixedSlot = 63, selfCast = true, upgradeTo = "Flash Heal" },
			{ name = "Flash Heal", key = "T", color = { 0.95, 0.55, 0.85 }, slug = "flashheal", melee = false, fixedSlot = 63, selfCast = true },
			{ name = "Renew", key = "V", color = { 0.55, 0.70, 1.00 }, slug = "renew", melee = false, fixedSlot = 64, selfCast = true },
			{ name = "Shadowform", key = nil, color = { 1.00, 0.90, 0.25 }, slug = "shadowform", melee = false, fixedSlot = 71 }, -- clicked
			{ name = "Power Word: Fortitude", key = nil, color = { 1.00, 0.45, 0.20 }, slug = "powerwordfortitude", melee = false, fixedSlot = 72, selfCast = true }, -- clicked
		},
		rules = {
			{ id = "tab", stage = 2, needTarget = false, entry = TAB_ENTRY,
			  test = function(x) return x.inCombat and not x.hasTarget end },
			-- Stay alive. Shadowform cannot cast the holy heals
			{ id = "powerwordshield", stage = 1, needTarget = false, ab = "Power Word: Shield",
			  test = function(x) return x.inCombat and x.pHealth < 0.80 and (not x.hasBuffPlayer("Power Word: Shield")) and (not x.weakenedSoul) and x.can("Power Word: Shield") end },
			{ id = "psychicscream", stage = 1, needTarget = true, ab = "Psychic Scream",
			  test = function(x) return x.hostile and x.inMelee and x.inCombat and (x.pHealth < 0.35 or x.attackers >= 3) and x.can("Psychic Scream") end },
			{ id = "flashheal", stage = 1, needTarget = false, ab = "Flash Heal",
			  test = function(x) return x.inCombat and x.pHealth < 0.40 and (not x.shadow) and x.can("Flash Heal") end },
			{ id = "lesserheal", stage = 1, needTarget = false, ab = "Lesser Heal",
			  test = function(x) return x.inCombat and x.pHealth < 0.40 and (not x.shadow) and x.can("Lesser Heal") end },
			{ id = "renew", stage = 1, needTarget = false, ab = "Renew",
			  test = function(x) return x.inCombat and x.pHealth < 0.60 and (not x.shadow) and (not x.hasBuffPlayer("Renew")) and x.can("Renew") end },
			{ id = "eat", stage = 2, needTarget = false, entry = EAT_ENTRY,
			  test = function(x) return (not x.inCombat) and x.pHealth < 0.55 and (not x.eating) end },
			{ id = "drink", stage = 2, needTarget = false, entry = DRINK_ENTRY,
			  test = function(x) return (not x.inCombat) and x.manaPct < 0.30 and (not x.eating) end },
			{ id = "powerwordfortitude", stage = 1, needTarget = true, ab = "Power Word: Fortitude",
			  test = function(x) return x.hostile and not (x.hasBuffPlayer("Power Word: Fortitude") or x.hasBuffPlayer("Prayer of Fortitude")) and x.can("Power Word: Fortitude") end },
			{ id = "shadowform", stage = 1, needTarget = true, ab = "Shadowform",
			  test = function(x) return x.hostile and (not x.shadow) and x.can("Shadowform") end },
			-- Too far away: never suggest something that cannot reach
			{ id = "closer", stage = 2, needTarget = true, entry = CLOSER_ENTRY,
			  test = function(x) return x.hostile and (not x.inRanged) end },
			-- Finisher: hurts the priest too, so only when healthy
			{ id = "shadowworddeath", stage = 1, needTarget = true, ab = "Shadow Word: Death",
			  test = function(x) return x.hostile and x.inRanged and x.tHealth < 0.20 and x.pHealth > 0.50 and x.can("Shadow Word: Death") end },
			{ id = "vampirictouch", stage = 1, needTarget = true, ab = "Vampiric Touch",
			  test = function(x) return x.hostile and x.inRanged and x.tHealth > 0.40 and (not x.myDebuffTarget("Vampiric Touch")) and x.can("Vampiric Touch") end },
			{ id = "shadowwordpain", stage = 1, needTarget = true, ab = "Shadow Word: Pain",
			  test = function(x) return x.hostile and x.inRanged and x.tHealth > 0.30 and (not x.myDebuffTarget("Shadow Word: Pain")) and x.can("Shadow Word: Pain") end },
			{ id = "devouringplague", stage = 1, needTarget = true, ab = "Devouring Plague",
			  test = function(x) return x.hostile and x.inRanged and x.tHealth > 0.50 and (not x.myDebuffTarget("Devouring Plague")) and x.can("Devouring Plague") end },
			{ id = "mindblast", stage = 1, needTarget = true, ab = "Mind Blast",
			  test = function(x) return x.hostile and x.inRanged and x.can("Mind Blast") end },
			{ id = "mindflay", stage = 1, needTarget = true, ab = "Mind Flay",
			  test = function(x) return x.hostile and x.inRanged and IsSpellInRange("Mind Flay", "target") ~= 0 and x.can("Mind Flay") end },
			-- Before Mind Flay: Smite on the same key
			{ id = "smite", stage = 1, needTarget = true, ab = "Smite",
			  test = function(x) return x.hostile and x.inRanged and (not x.shadow) and x.can("Smite") end },
		},
	},

	SHAMAN = {
		label = "Enhancement Shaman",
		usesStanceBar = false,
		stageBDesc = " (keys + Tab + Eat + Drink + Move Closer)",
		barsNote = "",
		forbiddenKeys = { W = true, A = true, S = true, D = true, Q = true, E = true, B = true, M = true },
		bindAll = { "C", "R", "T", "1", "2", "3", "4", "5", "6" },
		meleeProbes = { "Stormstrike", "Lava Lash" },
		rangedProbes = { "Lightning Bolt" },
		queuedSpell = nil,
		abilities = {
			{ name = "Lightning Bolt", key = "1", color = { 1.00, 0.90, 0.25 }, slug = "lightningbolt", melee = false, barButton = 1 },
			{ name = "Stormstrike", key = "2", color = { 1.00, 0.45, 0.20 }, slug = "stormstrike", melee = true, barButton = 2 },
			{ name = "Lava Lash", key = "3", color = { 0.95, 0.65, 0.15 }, slug = "lavalash", melee = true, barButton = 3 },
			{ name = "Earth Shock", key = "4", color = { 1.00, 0.20, 0.20 }, slug = "earthshock", melee = true, barButton = 4 },
			{ name = "Flame Shock", key = "5", color = { 0.75, 0.45, 1.00 }, slug = "flameshock", melee = true, barButton = 5 },
			{ name = "Feral Spirit", key = "6", color = { 0.25, 0.88, 1.00 }, slug = "feralspirit", melee = false, barButton = 6 },
			{ name = "Shamanistic Rage", key = "C", color = { 0.95, 0.75, 0.20 }, slug = "shamanisticrage", melee = false, fixedSlot = 61 },
			{ name = "Wind Shear", key = "R", color = { 0.30, 0.75, 1.00 }, slug = "windshear", melee = false, fixedSlot = 62 },
			{ name = "Healing Wave", key = "T", color = { 0.40, 0.95, 0.55 }, slug = "healingwave", melee = false, fixedSlot = 63, selfCast = true, upgradeTo = "Lesser Healing Wave" },
			{ name = "Lesser Healing Wave", key = "T", color = { 0.35, 0.95, 0.85 }, slug = "lesserhealingwave", melee = false, fixedSlot = 63, selfCast = true },
			{ name = "Rockbiter Weapon", key = nil, color = { 0.95, 0.55, 0.85 }, slug = "rockbiterweapon", melee = false, fixedSlot = 68, upgradeTo = "Flametongue Weapon" }, -- clicked
			{ name = "Flametongue Weapon", key = nil, color = { 0.55, 0.70, 1.00 }, slug = "flametongueweapon", melee = false, fixedSlot = 69, upgradeTo = "Windfury Weapon" }, -- clicked
			{ name = "Windfury Weapon", key = nil, color = { 1.00, 0.90, 0.25 }, slug = "windfuryweapon", melee = false, fixedSlot = 70 }, -- clicked
			{ name = "Water Shield", key = nil, color = { 1.00, 0.45, 0.20 }, slug = "watershield", melee = false, fixedSlot = 71 }, -- clicked
			{ name = "Lightning Shield", key = nil, color = { 0.95, 0.65, 0.15 }, slug = "lightningshield", melee = false, fixedSlot = 72 }, -- clicked
		},
		rules = {
			{ id = "tab", stage = 2, needTarget = false, entry = TAB_ENTRY,
			  test = function(x) return x.inCombat and not x.hasTarget end },
			-- Stay alive first
			{ id = "lesserhealingwave", stage = 1, needTarget = false, ab = "Lesser Healing Wave",
			  test = function(x) return x.inCombat and x.pHealth < 0.40 and x.can("Lesser Healing Wave") end },
			{ id = "healingwave", stage = 1, needTarget = false, ab = "Healing Wave",
			  test = function(x) return x.inCombat and x.pHealth < 0.40 and x.can("Healing Wave") end },
			{ id = "eat", stage = 2, needTarget = false, entry = EAT_ENTRY,
			  test = function(x) return (not x.inCombat) and x.pHealth < 0.55 and (not x.eating) end },
			{ id = "drink", stage = 2, needTarget = false, entry = DRINK_ENTRY,
			  test = function(x) return (not x.inCombat) and x.manaPct < 0.30 and (not x.eating) end },
			-- Weapon magic: Windfury, or the best one learned so far
			{ id = "windfuryweapon", stage = 1, needTarget = true, ab = "Windfury Weapon",
			  test = function(x) return x.hostile and (not x.inCombat) and x.hasMainHandWeapon and (not x.hasMainHandEnchant) and x.can("Windfury Weapon") end },
			{ id = "flametongueweapon", stage = 1, needTarget = true, ab = "Flametongue Weapon",
			  test = function(x) return x.hostile and (not x.inCombat) and x.hasMainHandWeapon and (not x.hasMainHandEnchant) and x.can("Flametongue Weapon") end },
			{ id = "rockbiterweapon", stage = 1, needTarget = true, ab = "Rockbiter Weapon",
			  test = function(x) return x.hostile and (not x.inCombat) and x.hasMainHandWeapon and (not x.hasMainHandEnchant) and x.can("Rockbiter Weapon") end },
			-- Low mana: Water Shield until mana is back. Otherwise Lightning Shield
			{ id = "watershield", stage = 1, needTarget = true, ab = "Water Shield",
			  test = function(x) return x.hostile and x.manaPct < 0.35 and (not x.hasBuffPlayer("Water Shield")) and x.can("Water Shield") end },
			{ id = "lightningshield", stage = 1, needTarget = true, ab = "Lightning Shield",
			  test = function(x) return x.hostile and (not x.hasBuffPlayer("Lightning Shield")) and not (x.hasBuffPlayer("Water Shield") and x.manaPct < 0.80) and x.can("Lightning Shield") end },
			{ id = "windshear", stage = 1, needTarget = true, ab = "Wind Shear",
			  test = function(x) return x.hostile and x.targetCasting and IsSpellInRange("Wind Shear", "target") == 1 and x.can("Wind Shear") end },
			-- Five Maelstrom Weapon stacks: instant Lightning Bolt
			{ id = "maelstrombolt", stage = 1, needTarget = true, ab = "Lightning Bolt",
			  test = function(x) return x.hostile and x.inRanged and x.maelstrom >= 5 and x.can("Lightning Bolt") end },
			-- Pull from far away
			{ id = "boltpull", stage = 1, needTarget = true, ab = "Lightning Bolt",
			  test = function(x) return x.hostile and x.inRanged and (not x.inCombat) and (not x.inMelee) and x.can("Lightning Bolt") end },
			-- Too far away: never suggest something that cannot reach
			{ id = "closer", stage = 2, needTarget = true, entry = CLOSER_ENTRY,
			  test = function(x) return x.hostile and (not x.inMelee) end },
			{ id = "shamanisticrage", stage = 1, needTarget = true, ab = "Shamanistic Rage",
			  test = function(x) return x.hostile and x.inMelee and x.inCombat and (x.manaPct < 0.40 or x.pHealth < 0.50) and x.can("Shamanistic Rage") end },
			{ id = "feralspirit", stage = 1, needTarget = true, ab = "Feral Spirit",
			  test = function(x) return x.hostile and x.inMelee and x.inCombat and (x.attackers >= 2 or x.tHealth > 0.65) and x.can("Feral Spirit") end },
			{ id = "stormstrike", stage = 1, needTarget = true, ab = "Stormstrike",
			  test = function(x) return x.hostile and x.inMelee and x.can("Stormstrike") end },
			{ id = "flameshock", stage = 1, needTarget = true, ab = "Flame Shock",
			  test = function(x) return x.hostile and x.inMelee and x.tHealth > 0.50 and (not x.myDebuffTarget("Flame Shock")) and x.can("Flame Shock") end },
			{ id = "earthshock", stage = 1, needTarget = true, ab = "Earth Shock",
			  test = function(x) return x.hostile and x.inMelee and x.can("Earth Shock") end },
			{ id = "lavalash", stage = 1, needTarget = true, ab = "Lava Lash",
			  test = function(x) return x.hostile and x.inMelee and x.hasOffHandWeapon and x.can("Lava Lash") end },
			-- Lv 1-3: the only spell
			{ id = "lightningbolt", stage = 1, needTarget = true, ab = "Lightning Bolt",
			  test = function(x) return x.hostile and x.inMelee and (not x.knowsEarthShock) and x.can("Lightning Bolt") end },
		},
	},

	DEATHKNIGHT = {
		label = "Blood Death Knight",
		usesStanceBar = false,
		stageBDesc = " (keys + Tab + Eat + Move Closer)",
		barsNote = "",
		forbiddenKeys = { W = true, A = true, S = true, D = true, Q = true, E = true, B = true, M = true },
		bindAll = { "C", "R", "T", "V", "H", "1", "2", "3", "4", "5", "6" },
		meleeProbes = { "Plague Strike", "Blood Strike", "Death Strike", "Heart Strike" },
		rangedProbes = { "Death Grip", "Death Coil" },
		queuedSpell = "Rune Strike",
		abilities = {
			{ name = "Death Strike", key = "1", color = { 1.00, 0.90, 0.25 }, slug = "deathstrike", melee = true, barButton = 1 },
			{ name = "Death Grip", key = "2", color = { 1.00, 0.45, 0.20 }, slug = "deathgrip", melee = false, barButton = 2 },
			{ name = "Icy Touch", key = "3", color = { 0.95, 0.65, 0.15 }, slug = "icytouch", melee = true, barButton = 3 },
			{ name = "Plague Strike", key = "4", color = { 1.00, 0.20, 0.20 }, slug = "plaguestrike", melee = true, barButton = 4 },
			{ name = "Blood Strike", key = "5", color = { 0.75, 0.45, 1.00 }, slug = "bloodstrike", melee = true, barButton = 5, upgradeTo = "Heart Strike" },
			{ name = "Heart Strike", key = "5", color = { 0.25, 0.88, 1.00 }, slug = "heartstrike", melee = true, barButton = 5 },
			{ name = "Death Coil", key = "6", color = { 0.95, 0.75, 0.20 }, slug = "deathcoil", melee = false, barButton = 6 },
			{ name = "Pestilence", key = "C", color = { 0.30, 0.75, 1.00 }, slug = "pestilence", melee = true, fixedSlot = 61 },
			{ name = "Mind Freeze", key = "R", color = { 0.40, 0.95, 0.55 }, slug = "mindfreeze", melee = false, fixedSlot = 62 },
			{ name = "Rune Strike", key = "T", color = { 0.35, 0.95, 0.85 }, slug = "runestrike", melee = true, fixedSlot = 63, queued = true },
			{ name = "Icebound Fortitude", key = "V", color = { 0.95, 0.55, 0.85 }, slug = "iceboundfortitude", melee = false, fixedSlot = 64 },
			{ name = "Vampiric Blood", key = "H", color = { 0.55, 0.70, 1.00 }, slug = "vampiricblood", melee = false, fixedSlot = 65 },
			{ name = "Horn of Winter", key = nil, color = { 1.00, 0.90, 0.25 }, slug = "hornofwinter", melee = false, fixedSlot = 71 }, -- clicked
			{ name = "Blood Presence", key = nil, color = { 1.00, 0.45, 0.20 }, slug = "bloodpresence", melee = false, fixedSlot = 72 }, -- clicked
		},
		rules = {
			{ id = "tab", stage = 2, needTarget = false, entry = TAB_ENTRY,
			  test = function(x) return x.inCombat and not x.hasTarget end },
			{ id = "eat", stage = 2, needTarget = false, entry = EAT_ENTRY,
			  test = function(x) return (not x.inCombat) and x.pHealth < 0.55 and (not x.eating) end },
			{ id = "bloodpresence", stage = 1, needTarget = true, ab = "Blood Presence",
			  test = function(x) return x.hostile and x.stance ~= 1 and (not x.hasBuffPlayer("Blood Presence")) and x.can("Blood Presence") end },
			{ id = "hornofwinter", stage = 1, needTarget = true, ab = "Horn of Winter",
			  test = function(x) return x.hostile and not (x.hasBuffPlayer("Horn of Winter") or x.hasBuffPlayer("Strength of Earth")) and x.can("Horn of Winter") end },
			-- Stay alive first
			{ id = "iceboundfortitude", stage = 1, needTarget = false, ab = "Icebound Fortitude",
			  test = function(x) return x.inCombat and x.pHealth < 0.40 and x.can("Icebound Fortitude") end },
			{ id = "vampiricblood", stage = 1, needTarget = false, ab = "Vampiric Blood",
			  test = function(x) return x.inCombat and x.pHealth < 0.50 and x.can("Vampiric Blood") end },
			{ id = "mindfreeze", stage = 1, needTarget = true, ab = "Mind Freeze",
			  test = function(x) return x.hostile and x.inMelee and x.targetCasting and x.can("Mind Freeze") end },
			-- Pull the enemy here (it is on the starting bar)
			{ id = "deathgrip", stage = 1, needTarget = true, ab = "Death Grip",
			  test = function(x) return x.hostile and (not x.inMelee) and IsSpellInRange("Death Grip", "target") == 1 and x.can("Death Grip") end },
			-- Too far away: never suggest something that cannot reach
			{ id = "closer", stage = 2, needTarget = true, entry = CLOSER_ENTRY,
			  test = function(x) return x.hostile and (not x.inMelee) end },
			-- Usable only after a dodge or parry; queued on the next swing
			{ id = "runestrike", stage = 1, needTarget = true, ab = "Rune Strike",
			  test = function(x) return x.hostile and x.inMelee and (not IsCurrentSpell("Rune Strike")) and x.can("Rune Strike") end },
			{ id = "deathstrikeheal", stage = 1, needTarget = true, ab = "Death Strike",
			  test = function(x) return x.hostile and x.inMelee and x.pHealth < 0.50 and x.targetHasDebuff("Frost Fever") and x.can("Death Strike") end },
			-- Two diseases first
			{ id = "icytouch", stage = 1, needTarget = true, ab = "Icy Touch",
			  test = function(x) return x.hostile and x.inMelee and (not x.myDebuffTarget("Frost Fever")) and x.can("Icy Touch") end },
			{ id = "plaguestrike", stage = 1, needTarget = true, ab = "Plague Strike",
			  test = function(x) return x.hostile and x.inMelee and (not x.myDebuffTarget("Blood Plague")) and x.can("Plague Strike") end },
			-- Spread both diseases to the other enemies, once per disease
			{ id = "pestilence", stage = 1, needTarget = true, ab = "Pestilence",
			  test = function(x) return x.hostile and x.inMelee and x.attackers >= 2 and x.myDebuffTarget("Frost Fever") and x.myDebuffTarget("Blood Plague") and x.sinceCast("Pestilence") > 12 and x.can("Pestilence") end },
			{ id = "deathstrike", stage = 1, needTarget = true, ab = "Death Strike",
			  test = function(x) return x.hostile and x.inMelee and x.can("Death Strike") end },
			{ id = "heartstrike", stage = 1, needTarget = true, ab = "Heart Strike",
			  test = function(x) return x.hostile and x.inMelee and x.can("Heart Strike") end },
			{ id = "bloodstrike", stage = 1, needTarget = true, ab = "Blood Strike",
			  test = function(x) return x.hostile and x.inMelee and x.can("Blood Strike") end },
			-- Spend Runic Power
			{ id = "deathcoil", stage = 1, needTarget = true, ab = "Death Coil",
			  test = function(x) return x.hostile and IsSpellInRange("Death Coil", "target") == 1 and x.can("Death Coil") end },
		},
	},

	ROGUE = {
		label = "Combat Rogue",
		usesStanceBar = false,
		mainBarUnstealthedOnly = true,  -- Stealth pages the main bar (slots 73-84): only place spells on Bar 1 unstealthed
		stageBDesc = " (keys + Tab + Eat + Poison + Move Closer)",
		barsNote = "",
		forbiddenKeys = { W = true, A = true, S = true, D = true, Q = true, E = true, B = true, M = true },
		bindAll = { "C", "R", "T", "V", "H", "1", "2", "3", "4", "5", "6" },
		-- Only true 5-yd targeted melee spells
		meleeProbes = { "Sinister Strike", "Eviscerate", "Gouge", "Kick", "Rupture" },
		rangedProbes = {},
		queuedSpell = nil,
		-- Only Sinister Strike, Eviscerate, Rupture, Riposte and Kick start auto-attack.
		-- Cheap Shot and Gouge must NEVER /startattack (the swing would break Stealth or the Gouge incapacitate).
		abilities = {
			{ name = "Cheap Shot",      key = "C", color = { 0.95, 0.75, 0.20 }, slug = "cheapshot",      melee = false, fixedSlot = 61,
			  macro = "/cast [nostealth] Stealth; Cheap Shot" },   -- C: sneak first, then the stun opener
			{ name = "Kick",            key = "R", color = { 0.30, 0.75, 1.00 }, slug = "kick",           melee = true,  fixedSlot = 62 },
			{ name = "Gouge",           key = "T", color = { 0.95, 0.45, 0.85 }, slug = "gouge",          melee = false, fixedSlot = 63 },
			{ name = "Evasion",         key = "V", color = { 0.40, 0.95, 0.55 }, slug = "evasion",        melee = false, fixedSlot = 64 },
			{ name = "Sprint",          key = "H", color = { 1.00, 0.85, 0.35 }, melee = false, fixedSlot = 65 }, -- key only, no prompt
			{ name = "Sinister Strike", key = "1", color = { 1.00, 0.90, 0.25 }, slug = "sinisterstrike", melee = true,  barButton = 1 },
			{ name = "Eviscerate",      key = "2", color = { 1.00, 0.30, 0.20 }, slug = "eviscerate",     melee = true,  barButton = 2 },
			{ name = "Slice and Dice",  key = "3", color = { 1.00, 0.65, 0.15 }, slug = "sliceanddice",   melee = false, barButton = 3 },
			{ name = "Rupture",         key = "4", color = { 0.85, 0.15, 0.15 }, slug = "rupture",        melee = true,  barButton = 4 },
			{ name = "Riposte",         key = "5", color = { 0.75, 0.75, 1.00 }, slug = "riposte",        melee = true,  barButton = 5 },
			{ name = "Adrenaline Rush", key = "6", color = { 1.00, 0.55, 0.10 }, slug = "adrenalinerush", melee = false, barButton = 6 },
			-- one ability per key: the later talents of the same lesson are clicked (or get a key in the compact layout)
			{ name = "Blade Flurry",    key = nil, color = { 0.25, 0.88, 1.00 }, slug = "bladeflurry",    melee = false, fixedSlot = 70 }, -- clicked
			{ name = "Killing Spree",   key = nil, color = { 0.85, 0.30, 1.00 }, slug = "killingspree",   melee = false, fixedSlot = 71 }, -- clicked
		},
		rules = {
			-- 1. Combat target acquisition & out-of-combat recovery (Stage B)
			{ id = "tab", stage = 2, needTarget = false, entry = TAB_ENTRY,
			  test = function(x) return x.inCombat and not x.hasTarget end },
			{ id = "eat", stage = 2, needTarget = false, entry = EAT_ENTRY,
			  test = function(x) return (not x.inCombat) and x.pHealth < 0.55 and (not x.eating) end },

			-- 2. Poison reminder (Lv 20+, out of combat, nothing targeted, so loot/skin prompts on a corpse still win)
			{ id = "poison", stage = 2, needTarget = false, entry = POISON_ENTRY,
			  test = function(x)
				return (not x.inCombat) and (not x.targetExists) and (not x.eating) and (not x.stealthed) and (not x.mounted)
					and x.level >= POISON_LEVEL and x.knowsPoisons and x.hasPoisonItem
					and x.hasMainHandWeapon and (not x.hasMainHandPoison)
			  end },

			-- 3. Out of melee range -> move closer (never suggest melee strikes from afar)
			{ id = "closer", stage = 2, needTarget = true, entry = CLOSER_ENTRY,
			  test = function(x) return x.hostile and (not x.inMelee) end },

			-- 4. Kick (Lv 12) stops an enemy spell; Gouge (Lv 6) is the backup when Kick is not ready or not learned
			{ id = "kick", stage = 1, needTarget = true, ab = "Kick",
			  test = function(x)
				return x.hostile and x.inMelee and x.targetCasting and x.ready("Kick") and x.res("Kick")
			  end },
			{ id = "gouge", stage = 1, needTarget = true, ab = "Gouge",
			  test = function(x)
				return x.hostile and x.inMelee and x.targetCasting and (not x.stealthed)
					and not (x.knowsKick and x.ready("Kick"))
					and x.ready("Gouge") and x.res("Gouge")
			  end },

			-- 5. Evasion (Lv 8): low health or two or more enemies hitting us
			{ id = "evasion", stage = 1, needTarget = false, ab = "Evasion",
			  test = function(x)
				return x.inCombat and (x.pHealth < 0.45 or x.attackers >= 2)
					and (not x.hasBuffPlayer("Evasion")) and x.ready("Evasion") and x.res("Evasion")
			  end },

			-- 6. Cheap Shot (Lv 26) opener from Stealth
			{ id = "cheapshot", stage = 1, needTarget = true, ab = "Cheap Shot",
			  test = function(x)
				return x.hostile and x.inMelee and x.stealthed and x.ready("Cheap Shot") and x.res("Cheap Shot")
			  end },

			-- 7. Blade Flurry (Combat talent, Lv 30): two or more enemies
			{ id = "bladeflurry", stage = 1, needTarget = true, ab = "Blade Flurry",
			  test = function(x)
				return x.hostile and x.inMelee and x.inCombat and x.attackers >= 2
					and (not x.hasBuffPlayer("Blade Flurry")) and x.ready("Blade Flurry") and x.res("Blade Flurry")
			  end },

			-- 8. Riposte (Combat talent, Lv 20): IsUsableSpell is only true right after a parry
			{ id = "riposte", stage = 1, needTarget = true, ab = "Riposte",
			  test = function(x) return x.hostile and x.inMelee and x.ready("Riposte") and x.res("Riposte") end },

			-- 9. Big Combat cooldowns (Lv 40 / Lv 60): healthy target or two or more enemies
			{ id = "adrenalinerush", stage = 1, needTarget = true, ab = "Adrenaline Rush",
			  test = function(x)
				return x.hostile and x.inMelee and x.inCombat and (x.attackers >= 2 or x.tHealth > 0.65)
					and (not x.hasBuffPlayer("Adrenaline Rush")) and x.ready("Adrenaline Rush") and x.res("Adrenaline Rush")
			  end },
			{ id = "killingspree", stage = 1, needTarget = true, ab = "Killing Spree",
			  test = function(x)
				return x.hostile and x.inMelee and x.inCombat and (x.attackers >= 2 or x.tHealth > 0.65)
					and x.ready("Killing Spree") and x.res("Killing Spree")
			  end },

			-- 10. Slice and Dice (Lv 10): keep the attack-speed buff up on enemies worth it
			{ id = "sliceanddice", stage = 1, needTarget = true, ab = "Slice and Dice",
			  test = function(x)
				return x.hostile and x.inMelee and x.cp >= 1 and x.tHealth > 0.35
					and (not x.hasBuffPlayer("Slice and Dice")) and x.ready("Slice and Dice") and x.res("Slice and Dice")
			  end },

			-- 11. Rupture (Lv 20) BEFORE Eviscerate: its test is strictly narrower, so Eviscerate keeps every other case
			{ id = "rupture", stage = 1, needTarget = true, ab = "Rupture",
			  test = function(x)
				return x.hostile and x.inMelee and x.cp >= 4 and x.hasBuffPlayer("Slice and Dice") and x.tHealth > 0.50
					and (not x.myDebuffTarget("Rupture")) and x.ready("Rupture") and x.res("Rupture")
			  end },

			-- 12. Eviscerate (Lv 1): 4+ combo points, or 2+ when the enemy is almost beaten
			{ id = "eviscerate", stage = 1, needTarget = true, ab = "Eviscerate",
			  test = function(x)
				return x.hostile and x.inMelee and (x.cp >= 4 or (x.cp >= 2 and x.tHealth < 0.35))
					and x.ready("Eviscerate") and x.res("Eviscerate")
			  end },

			-- 13. Sinister Strike (Lv 1): builds combo points (not at 5: those would be wasted)
			{ id = "sinisterstrike", stage = 1, needTarget = true, ab = "Sinister Strike",
			  test = function(x)
				return x.hostile and x.inMelee and x.cp < 5 and x.ready("Sinister Strike") and x.res("Sinister Strike")
			  end },
		},
	},
}

local EMPTY_PROFILE = {
	label = "Unsupported Class",
	usesStanceBar = false,
	stageBDesc = "",
	barsNote = "",
	forbiddenKeys = { W = true, A = true, S = true, D = true, Q = true, E = true, B = true, M = true },
	bindAll = {},
	meleeProbes = {},
	rangedProbes = {},
	queuedSpell = nil,
	abilities = {},
	rules = {},
}

local _, PLAYER_CLASS = UnitClass("player")
local ACTIVE_PROFILE = PROFILES[PLAYER_CLASS] or EMPTY_PROFILE
local ABILITIES = ACTIVE_PROFILE.abilities
local RULES = ACTIVE_PROFILE.rules
local FORBIDDEN_KEYS = ACTIVE_PROFILE.forbiddenKeys
local BIND_ALL = ACTIVE_PROFILE.bindAll
local MELEE_PROBES = ACTIVE_PROFILE.meleeProbes
local RANGED_PROBES = ACTIVE_PROFILE.rangedProbes

local BY_NAME, BY_KEY = {}, {}
local LEGACY_BY_KEY = {}       -- legacy layout: key -> ability name (also what the recorded "Press X!" clips say)
local KEYS = LoganReadsKeys    -- optional keyboard-progression module (nil = legacy behaviour only)
for _, ab in ipairs(ABILITIES) do
	BY_NAME[ab.name] = ab
	ab.legacyKey = ab.key
	if ab.key then
		BY_KEY[ab.key] = ab
		LEGACY_BY_KEY[ab.key] = ab.name
		if FORBIDDEN_KEYS[ab.key] then
			DEFAULT_CHAT_FRAME:AddMessage("LR coach: forbidden key in table for " .. ab.name)
		end
	end
end

-- ============ runtime state (not saved) ============
local st = {
	known = {},            -- spell name -> true, from spellbook
	knownIndex = {},       -- spell name -> highest-rank spellbook slot index (for PickupSpell)
	suggestion = nil,      -- current entry
	pending = nil,         -- { name = , t0 = } key suggestion waiting for press
	lastVoiceAt = -100,
	lastPraiseAt = -100,
	lastMissCueAt = -100,
	stars = 0,             -- stars this fight
	starFlash = 0,
	summaryLeft = 0,
	tickT = 0,
	markedByUs = false,
	moving = false,
	pendingKeys = false,
	pendingBars = false,
	pendingScale = false,
	scaled = false,
	newLeft = 0,
	attackers = {},        -- srcGUID -> GetTime() of last hostile swing/hit on player/pet
	lastPetGuid = nil,     -- last seen live pet GUID (to detect UNIT_DIED even after corpse despawns)
	petDied = false,       -- true if pet died and hasn't been revived yet
	petCmdAt = { attack = -100, follow = -100 }, -- last time a MANUAL pet command was observed (key/macro hook)
	practice = nil,        -- active keyboard practice, if any
	lastCast = {},         -- spell name -> GetTime() of our last successful cast
	liveOwner = {},        -- key -> ability that this key really casts through the action bar right now
	hotkeysDirty = false,  -- bars or bindings changed: rescan on the next frame
	rebindWanted = false,  -- the player's bar asks for other coach bindings (applied when it is safe)
	fillBars = false,      -- a form change showed another Bar 1 (druid, priest)
	claimSig = "",         -- the bar arrangement the current coach bindings were made for
}

-- ============ spells that replace each other on one key (Wrath -> Claw -> Mangle) ============
local function chainEnd(ab)
	while ab.upgradeTo and BY_NAME[ab.upgradeTo] do ab = BY_NAME[ab.upgradeTo] end
	return ab
end

-- A better spell of the same chain is known.
local function superseded(ab)
	local up = ab.upgradeTo and BY_NAME[ab.upgradeTo]
	while up do
		if st.known[up.name] then return true end
		up = up.upgradeTo and BY_NAME[up.upgradeTo]
	end
	return false
end

-- Exactly one spell of a chain owns the key: the best known one (or the last one when none is known yet).
local function ownsChain(ab)
	if superseded(ab) then return false end
	if st.known[ab.name] then return true end
	if ab.upgradeTo then return false end
	for _, other in ipairs(ABILITIES) do
		if other ~= ab and st.known[other.name] and chainEnd(other) == ab then return false end
	end
	return true
end

-- The compact layout lists only the last spell of a chain. Any known spell of the chain makes that key available.
local function knownForKeys()
	local out = {}
	for name in pairs(st.known) do out[name] = true end
	for _, ab in ipairs(ABILITIES) do
		if ab.upgradeTo and st.known[ab.name] then out[chainEnd(ab).name] = true end
	end
	return out
end

local big, kb, tg, sumText, newPanel, arrows = {}, {}, {}, nil, nil, {}
local driver

-- ============ saved data helpers ============
local function cfg()
	if not LoganReadsPC then return nil end
	LoganReadsPC.coach = LoganReadsPC.coach or {}
	local c = LoganReadsPC.coach
	if c.on == nil then c.on = false end
	if c.keys == nil then c.keys = false end
	if c.frame == nil then c.frame = false end
	if not c.v2CleanFrame then
		c.frame = false
		c.v2CleanFrame = true
	end
	if c.scaleFrame == nil then c.scaleFrame = false end -- taint-free red glow ON by default; TargetFrame scaling opt-in
	if c.arrows == nil then c.arrows = false end
	if c.marks == nil then c.marks = false end
	if c.missCues == nil then c.missCues = true end
	c.stage = c.stage or "A"
	c.levels = c.levels or {}
	c.seen = c.seen or {}
	c.starsTotal = c.starsTotal or 0
	if KEYS then KEYS.ensure(c) end
	return c
end

local function msg(text)
	DEFAULT_CHAT_FRAME:AddMessage("LR coach: " .. text)
end

local function lrOn()
	return LoganReadsPC and LoganReadsPC.enabled == true
end

local function coachOn()
	local c = cfg()
	return lrOn() and c ~= nil and c.on == true
end

-- ============ voice (separate praise channel so fast presses ALWAYS get praised!) ============
local function say(name, isPraise)
	if not name then return end
	local have = LoganReads_Coach_Audio or {}
	if not have[name] then return end
	local t = GetTime()
	if isPraise then
		if t - st.lastPraiseAt < PRAISE_GAP then return end
		st.lastPraiseAt = t
	else
		if t - st.lastVoiceAt < VOICE_GAP then return end
		st.lastVoiceAt = t
	end
	pcall(PlaySoundFile, AUDIO_DIR .. name .. ".mp3")
end

-- Vocal cue when a mob dodges or Logan misses ("They dodged!" / "You missed!").
-- Nudges the prompt voice cooldown slightly so an instant Overpower prompt doesn't talk over "They dodged!"
-- (the big Overpower icon & key still light up immediately on the next tick).
local function sayMissCue(name)
	if not name or not coachOn() then return end
	local c = cfg()
	if not (c and c.missCues) then return end
	local have = LoganReads_Coach_Audio or {}
	if not have[name] then return end
	local t = GetTime()
	if t - st.lastMissCueAt < MISS_CUE_GAP then return end
	st.lastMissCueAt = t
	local minVoiceAt = t - VOICE_GAP + 1.2
	if st.lastVoiceAt < minVoiceAt then
		st.lastVoiceAt = minVoiceAt
	end
	pcall(PlaySoundFile, AUDIO_DIR .. name .. ".mp3")
end

local function effectiveLevel(name)
	local c = cfg()
	if c.override then return c.override end
	local L = c.levels[name]
	return (L and L.level) or 1
end

local keyWorks -- forward declaration: is a key really usable for this ability right now?

-- The key the child should press, everywhere on the screen. The live action-bar key always wins. A coach key that the
-- bar uses for another ability is never shown.
local function displayKey(entry)
	if entry.liveKey then return entry.liveKey end
	local key = entry.shownKey or entry.key
	local owner = key and st.liveOwner[key]
	if owner and owner ~= entry then return nil end
	return key
end

local function voiceFor(entry)
	if entry.voice then return entry.voice end
	if not entry.slug then return nil end              -- no recorded clip (e.g. pet commands): visual prompt only
	local lvl = effectiveLevel(entry.name)
	if lvl == 1 then
		-- Recorded level-1 clips say a fixed key ("Press H! Wing Clip!"). Say it only when that is the real binding.
		-- A "Click ...!" clip is wrong too once the spell has a live bar key.
		local spoken = entry.legacyKey and { [entry.legacyKey] = entry.name } or {}
		if (entry.liveKey and entry.liveKey ~= entry.legacyKey)
			or (KEYS and not KEYS.spokenKeyValid(spoken, entry.name, displayKey(entry), keyWorks(entry))) then
			return "L2_" .. entry.slug                -- "Wing Clip!" (the screen shows the real key)
		end
		return "L1_" .. entry.slug                      -- "Press C! Charge!"
	end
	if lvl == 2 then return "L2_" .. entry.slug end   -- "Charge!"
	return nil                                        -- level 3: icon + keyboard only (no voice)
end

-- ============ spellbook: which warrior abilities he knows (and highest-rank slot index) ============
local function scanKnown()
	local known, idx = {}, {}
	local tabs = GetNumSpellTabs() or 0
	for t = 1, tabs do
		local _, _, offset, num = GetSpellTabInfo(t)
		for i = (offset or 0) + 1, (offset or 0) + (num or 0) do
			local name = GetSpellName(i, BOOKTYPE_SPELL)
			if name then
				known[name] = true
				idx[name] = i -- later slot = highest rank in 3.3.5a spellbook
			end
		end
	end
	return known, idx
end

-- ============ the stats log (account-wide) ============
local function logKeyResult(name, secs)
	LoganReadsCoachLog = LoganReadsCoachLog or {}
	local rec = { date = date("%Y-%m-%d %H:%M:%S"), ability = name }
	if secs then
		rec.secs = math.floor(secs * 10 + 0.5) / 10
	else
		rec.secs = "missed"
	end
	table.insert(LoganReadsCoachLog, rec)
end

-- ============ PART 5: stage, level progress ============
local function progress(name)
	local c = cfg()
	c.levels[name] = c.levels[name] or { level = 1, presses = 0 }
	local L = c.levels[name]
	L.presses = L.presses + 1
	if L.presses >= LEVEL_UP_PRESSES and L.level < 3 then
		L.level = L.level + 1
		L.presses = 0
	end
end

-- ============ PART 2: the rules, evaluated from live state ============
local function pct(unit)
	local m = UnitHealthMax(unit)
	if not m or m == 0 then return 1 end
	return UnitHealth(unit) / m
end

local function readyNow(name)
	local start, dur = GetSpellCooldown(apiName(name))
	if not start or start == 0 then return true end
	if dur and dur <= 1.5 then return true end     -- only the global cooldown is running
	return (start + dur - GetTime()) <= 0
end

-- In 3.3.5a, IsUsableSpell returns (1, nil) when usable (including procs like Overpower/Victory Rush/Execute).
local function haveRage(name)
	local usable, noMana = IsUsableSpell(apiName(name))
	return (usable and not noMana) and true or false
end

local function unitHasBuff(unit, name)
	for i = 1, 40 do
		local n = UnitBuff(unit, i)
		if not n then return false end
		if n == name then return true end
	end
	return false
end

local function playerHasBuff(name)
	return unitHasBuff("player", name)
end

local function petHasBuff(name)
	return UnitExists("pet") and unitHasBuff("pet", name) or false
end

-- 3.3.5a UnitDebuff 8th return is unitCaster ("player", "party1", etc.), NOT a boolean!
local function myDebuffOnTarget(name)
	for i = 1, 40 do
		local n, _, _, _, _, _, _, unitCaster = UnitDebuff("target", i)
		if not n then return false end
		if n == name and unitCaster == "player" then return true end
	end
	return false
end

local function targetHasDebuff(name)
	for i = 1, 40 do
		local n = UnitDebuff("target", i)
		if not n then return false end
		if n == name then return true end
	end
	return false
end

local function inRangedRange()
	for _, sp in ipairs(RANGED_PROBES) do
		if st.known[sp] then
			local r = IsSpellInRange(apiName(sp), "target")
			if r == 1 then return true end
			if r == 0 then return false end
		end
	end
	return false
end

local function inMeleeRange()
	-- For ranged classes (Hunter), ranged shots have a 5-yd minimum range in 3.3.5a:
	-- if a ranged probe reports in-range (1), the target is >= 5 yd away and NOT in melee!
	if ACTIVE_PROFILE.rangedHasMinRange and inRangedRange() then
		return false
	end
	for _, sp in ipairs(MELEE_PROBES) do
		if st.known[sp] then
			local r = IsSpellInRange(apiName(sp), "target")
			if r == 1 then return true end
			if r == 0 then return false end
		end
	end
	return CheckInteractDistance("target", 3) == 1
end

local function pctMana(unit)
	local m = UnitPowerMax(unit, 0)
	if not m or m == 0 then return 1 end
	return (UnitPower(unit, 0) or 0) / m
end

local function countAttackers()
	local now = GetTime()
	local cnt = 0
	for guid, ts in pairs(st.attackers) do
		if now - ts > ATTACKER_TTL then
			st.attackers[guid] = nil
		else
			cnt = cnt + 1
		end
	end
	return cnt
end

-- Safe pet engagement: only hostile creatures a pet can reasonably fight. Never players, skulls, elites/bosses
-- or creatures another player already tagged. Missing information means "not safe" (no prompt).
local function petEngageSafe()
	if not (UnitLevel and UnitClassification and UnitIsPlayer) then return false end
	if UnitIsPlayer("target") then return false end
	local lvl, plvl = UnitLevel("target") or 0, UnitLevel("pet") or 0
	if lvl <= 0 or plvl <= 0 or lvl > plvl + 3 then return false end
	local cls = UnitClassification("target")
	if cls == "elite" or cls == "rareelite" or cls == "worldboss" then return false end
	if UnitIsTapped and UnitIsTappedByPlayer and UnitIsTapped("target") and not UnitIsTappedByPlayer("target") then
		return false
	end
	return true
end

-- ============ rogue-only state (computed only for rogues; every API is guarded) ============
-- 3.3.5a: UnitCastingInfo returns notInterruptible as the 9th value, UnitChannelInfo as the 8th. nil = interruptible.
local function targetCastingInterruptible()
	if UnitCastingInfo then
		local name, _, _, _, _, _, _, _, notInterruptible = UnitCastingInfo("target")
		if name then return not notInterruptible end
	end
	if UnitChannelInfo then
		local name, _, _, _, _, _, _, notInterruptible = UnitChannelInfo("target")
		if name then return not notInterruptible end
	end
	return false
end

local POISON_NAMES = { "Instant Poison", "Deadly Poison", "Wound Poison", "Crippling Poison", "Mind-numbing Poison", "Anesthetic Poison" }
local POISON_RANKS = { "", " II", " III", " IV", " V", " VI", " VII", " VIII", " IX" }

-- Is there a weapon poison in the bags? (GetItemCount by name only sees items the client knows: bags count.)
local function hasPoisonItem()
	if not GetItemCount then return false end
	for _, base in ipairs(POISON_NAMES) do
		for _, rank in ipairs(POISON_RANKS) do
			if (GetItemCount(base .. rank) or 0) > 0 then return true end
		end
	end
	return false
end

local function playerHasDebuff(name)
	for i = 1, 40 do
		local n = UnitDebuff("player", i)
		if not n then return false end
		if n == name then return true end
	end
	return false
end

-- ============ state for paladin, druid, mage, warlock, priest, shaman and death knight ============
local SOUL_SHARD = 6265
local POWER_ENERGY = 3
local MAGE_ARMORS = { "Frost Armor", "Ice Armor", "Mage Armor", "Molten Armor" }
local FROZEN = { "Frost Nova", "Frostbite", "Freeze", "Deep Freeze" }
local CLASS_CTX = {
	DRUID = function(x)
		-- energy = Cat Form. The form NUMBER depends on which forms are learned, so it is not used.
		x.cat = UnitPowerType ~= nil and UnitPowerType("player") == POWER_ENERGY
		x.formed = x.stance ~= 0
		x.canCat = st.known["Cat Form"] == true and (st.known["Claw"] or st.known["Mangle (Cat)"]) and true or false
		x.knowsBite = st.known["Ferocious Bite"] == true
		x.cp = (GetComboPoints and x.hasTarget) and (GetComboPoints("player", "target") or 0) or 0
		-- Caster spells in a form: the client may report "not usable" although casting shifts out first. Check mana instead.
		x.canUnshifted = function(name)
			if x.formed then return readyNow(name) and x.manaPct > 0.25 end
			return x.can(name)
		end
	end,
	MAGE = function(x)
		x.hasArmor = false
		for _, n in ipairs(MAGE_ARMORS) do x.hasArmor = x.hasArmor or playerHasBuff(n) end
		x.frozen = false
		for _, n in ipairs(FROZEN) do x.frozen = x.frozen or (x.hasTarget and targetHasDebuff(n)) end
	end,
	WARLOCK = function(x)
		x.shards = GetItemCount and GetItemCount(SOUL_SHARD) or 0
	end,
	PRIEST = function(x)
		x.shadow = x.stance ~= 0 or playerHasBuff("Shadowform")
		x.weakenedSoul = playerHasDebuff("Weakened Soul")
	end,
	SHAMAN = function(x)
		x.knowsEarthShock = st.known["Earth Shock"] == true
		x.hasMainHandEnchant = (GetWeaponEnchantInfo and GetWeaponEnchantInfo()) and true or false
		x.hasMainHandWeapon = (GetInventoryItemLink and GetInventoryItemLink("player", MAIN_HAND_SLOT)) and true or false
		-- Lava Lash needs a real off-hand weapon: OffhandHasWeapon() is false for a shield
		x.hasOffHandWeapon = (OffhandHasWeapon and OffhandHasWeapon()) and true or false
		x.maelstrom = 0
		for i = 1, 40 do
			local n, _, _, count = UnitBuff("player", i)
			if not n then break end
			if n == "Maelstrom Weapon" then x.maelstrom = count or 0 end
		end
	end,
}

local function addRogueCtx(x)
	x.level = (UnitLevel and UnitLevel("player")) or 1
	x.cp = (GetComboPoints and x.hasTarget) and (GetComboPoints("player", "target") or 0) or 0
	x.stealthed = (IsStealthed and IsStealthed()) and true or false
	x.targetCasting = x.hostile and targetCastingInterruptible() or false
	x.hasMainHandPoison = false
	if GetWeaponEnchantInfo then
		x.hasMainHandPoison = GetWeaponEnchantInfo() and true or false
	end
	x.hasMainHandWeapon = (GetInventoryItemLink and GetInventoryItemLink("player", MAIN_HAND_SLOT)) and true or false
	x.knowsKick = st.known["Kick"] == true
	-- bag scan only when every cheaper poison-reminder condition already holds
	x.hasPoisonItem = false
	if (not x.inCombat) and (not x.targetExists) and x.level >= POISON_LEVEL
		and x.hasMainHandWeapon and (not x.hasMainHandPoison) then
		x.hasPoisonItem = hasPoisonItem()
	end
	x.knowsPoisons = st.known["Poisons"] == true or x.hasPoisonItem
end

local function buildCtx()
	local x = {}
	x.inCombat = UnitAffectingCombat("player") and true or false
	x.hasTarget = (UnitExists("target") and not UnitIsDead("target")) and true or false
	x.hostile = x.hasTarget and UnitCanAttack("player", "target") and true or false
	x.inMelee = x.hostile and inMeleeRange() or false
	x.inRanged = x.hostile and inRangedRange() or false
	x.tHealth = x.hasTarget and pct("target") or 1
	x.pHealth = pct("player")
	x.creatureType = x.hasTarget and UnitCreatureType("target") or ""
	x.rage = UnitPower("player") or 0
	x.manaPct = pctMana("player")
	x.stance = GetShapeshiftForm() or 0
	x.knowsBattleStance = st.known["Battle Stance"] == true
	x.knowsMortalStrike = st.known["Mortal Strike"] == true
	x.knowsAspectHawk = st.known["Aspect of the Hawk"] == true
	x.petExists = UnitExists("pet") and true or false
	x.petDead = (x.petExists and UnitIsDead("pet") and true or false) or ((not x.petExists) and st.petDied)
	x.petAlive = x.petExists and (not UnitIsDead("pet"))
	if x.petAlive then
		st.lastPetGuid = UnitGUID("pet")
		st.petDied = false
	end
	x.petHealth = x.petAlive and pct("pet") or 1
	x.mounted = (IsMounted and IsMounted()) and true or false
	x.petHappiness = (x.petAlive and GetPetHappiness) and GetPetHappiness() or nil
	x.petFighting = x.petAlive and UnitExists("pettarget") and UnitAffectingCombat("pet") and true or false
	x.petOnTarget = x.hasTarget and x.petFighting and UnitIsUnit and UnitIsUnit("pettarget", "target") and true or false
	x.petEngageSafe = x.hostile and x.petAlive and petEngageSafe() or false
	-- seconds since the child's own pet commands (key, macro, pet bar). Prompts never contradict a fresh one.
	x.sinceManualAttack = GetTime() - (st.petCmdAt.attack or -100)
	x.sinceManualFollow = GetTime() - (st.petCmdAt.follow or -100)
	x.autoShooting = (IsAutoRepeatSpell and IsAutoRepeatSpell("Auto Shot")) and true or false
	x.targetTargetingPlayer = x.hasTarget and UnitIsUnit and UnitIsUnit("targettarget", "player") and true or false
	x.eating = playerHasBuff("Food") or playerHasBuff("Drink") or playerHasBuff("Refreshment")
	x.attackers = x.inCombat and countAttackers() or 0
	x.ready = readyNow
	x.res = haveRage
	x.hasBuffPlayer = playerHasBuff
	x.petHasBuff = petHasBuff
	x.myDebuffTarget = myDebuffOnTarget
	x.targetHasDebuff = targetHasDebuff
	x.targetExists = UnitExists("target") and true or false   -- also true for a corpse (hasTarget is not)
	x.power = x.rage
	x.can = function(name) return readyNow(name) and haveRage(name) end
	x.sinceCast = function(name) return GetTime() - (st.lastCast[name] or -100) end
	if PLAYER_CLASS == "ROGUE" then
		addRogueCtx(x)
	else
		x.targetCasting = x.hostile and targetCastingInterruptible() or false
		if CLASS_CTX[PLAYER_CLASS] then CLASS_CTX[PLAYER_CLASS](x) end
	end
	return x
end

local function chooseSuggestion()
	local x = buildCtx()
	local c = cfg()
	local stage = STAGE_RANK[c.stage] or 1
	-- Shared prompt arbiter: immediate safety & combat rules ALWAYS outrank optional gathering/professions.
	for _, r in ipairs(RULES) do
		local ok = r.enabled ~= false and stage >= r.stage and (not r.needTarget or x.hasTarget)
		if ok and r.ab and (not st.known[r.ab] or superseded(BY_NAME[r.ab])) then ok = false end
		if ok and r.test(x) then
			return r.entry or BY_NAME[r.ab]
		end
	end
	if (not x.inCombat) and LoganReadsProf and LoganReadsProf.getSuggestion then
		local profEntry = LoganReadsProf.getSuggestion(x)
		if profEntry then return profEntry end
	end
	return nil
end

-- ============ keys & action bars (PART 1): changes run out of combat only ============
-- Leaves B (Bags), M (World Map), and W/A/S/D/Q/E completely untouched (and 3 on Warrior)!
local COMPACT_LETTER_SLOT = { R = 61, F = 62, Z = 63, X = 64, C = 65, Q = 66, V = 67 }

local function compactLayoutActive()
	local c = cfg()
	return (KEYS and c and c.kbd and c.kbd.layout == "compact" and KEYS.COMPACT[PLAYER_CLASS] ~= nil) and true or false
end

-- Which action slot does main button n show? 3.3.5a (ActionButton_CalculateAction): the bonus bar of a stance or form
-- replaces page 1 only; ACTIONBUTTONn then presses BonusActionButtonn.
local function pagedSlot(n, offset, page)
	if page == 1 and offset > 0 then return (6 + offset - 1) * 12 + n end
	return (page - 1) * 12 + n
end

local function barState()
	return GetBonusBarOffset and GetBonusBarOffset() or 0, GetActionBarPage and GetActionBarPage() or 1
end

-- Main-bar slot to FILL for this ability, or nil while another page or the wrong form's bar is showing.
local function fillableMainSlot(ab, n)
	local offset, page = barState()
	if page ~= 1 then return nil end
	if ab.form == "cat" and offset ~= 1 then return nil end
	if ab.form == "caster" and offset ~= 0 then return nil end
	return pagedSlot(n, offset, page)
end

local function mainBarSlot(n, ab)
	if GetBonusBarOffset or ab.form then return fillableMainSlot(ab, n) end
	local btn = _G["ActionButton" .. n]
	if btn and btn.action and btn.action > 0 then return btn.action end
	return n
end

-- Rogue: Stealth pages the main bar to its stealth page, so Bar 1 slots are only filled while unstealthed.
local function mainBarPaged()
	return ACTIVE_PROFILE.mainBarUnstealthedOnly and IsStealthed and IsStealthed() and true or false
end

local function resolveActionSlot(ab)
	if compactLayoutActive() then
		-- Compact layout: the bar mirrors the keys (number key N = main bar button N). Abilities without a key
		-- are not auto-placed, except the clicked ones that already own slots 68-72, and Feed Pet.
		if ab.compactOnly then return nil end
		if ab.key then
			local d = tonumber(ab.key)
			if d then
				if mainBarPaged() then return nil end
				return mainBarSlot(d, ab)
			end
			return COMPACT_LETTER_SLOT[ab.key]
		end
		if ab.compactBarButton then
			if mainBarPaged() then return nil end
			return mainBarSlot(ab.compactBarButton, ab)
		end
		if ab.fixedSlot and ab.fixedSlot >= 68 and ab.fixedSlot <= 72 then return ab.fixedSlot end
		return nil
	end
	if ab.barButton then
		if ACTIVE_PROFILE.usesStanceBar then
			-- Warrior: only touch main Bar 1 slots when in Battle Stance (form 1) or unstanced (0)
			local form = GetShapeshiftForm() or 0
			if form ~= 0 and form ~= 1 then return nil end
			if GetBonusBarOffset then return fillableMainSlot(ab, ab.barButton) end
			local btn = _G["ActionButton" .. ab.barButton]
			if btn and btn.action and btn.action > 0 then
				return btn.action
			end
			return (form == 1 and 72 or 0) + ab.barButton
		end
		-- Non-stance classes (e.g. Hunter, where Aspects are shapeshift forms that do NOT page Bar 1)
		if mainBarPaged() then return nil end
		return mainBarSlot(ab.barButton, ab)
	end
	return ab.fixedSlot
end

local function slotAlreadyHasSpell(slot, wantName)
	local aType, aId = GetActionInfo(slot)
	if aType ~= "spell" or not aId then return false end
	-- In 3.3.5a, GetActionInfo returns either a spellbook index or global spellID depending on version;
	-- check GetSpellName(aId, "spell") first and fall back to GetSpellInfo(aId).
	local nm = GetSpellName(aId, BOOKTYPE_SPELL)
	if nm == wantName then return true end
	local nm2 = GetSpellInfo and GetSpellInfo(aId) or nil
	return nm2 == wantName
end

-- ============ live action-bar hotkeys ============
-- Two questions, two answers:
--   liveKey  = which key casts this ability through the bar RIGHT NOW (screen and voice; also refreshed in combat).
--   claimKey = which key the player's bar arrangement gives this ability once the coach lets go of that key. The coach
--              has usually taken 1-6 itself, so GetBindingKey("ACTIONBUTTON5") is empty although the child sees "5" there.
local MULTI_BARS = { { 60, "MULTIACTIONBAR1BUTTON" }, { 48, "MULTIACTIONBAR2BUTTON" }, { 24, "MULTIACTIONBAR3BUTTON" }, { 36, "MULTIACTIONBAR4BUTTON" } }

-- Is this key still the coach's own binding (and not changed by the player since)?
local function coachHolds(key)
	local c = cfg()
	if not (c and c.kbd and c.kbd.bound and c.kbd.bound[key]) then return false end
	return string.find(GetBindingAction(key) or "", "^CLICK LoganReadsCoachKey") ~= nil
end

local function slotSpell(slot)
	local aType, aId = GetActionInfo(slot)
	if not aId then return nil end
	local name
	if aType == "spell" then
		local ok, n = pcall(GetSpellName, aId, BOOKTYPE_SPELL)   -- errors on an index outside the spellbook
		name = ok and n or (GetSpellInfo and GetSpellInfo(aId)) or nil
	elseif aType == "macro" and GetMacroSpell then
		name = GetMacroSpell(aId)
	end
	return type(name) == "string" and name or nil
end

-- binding command -> keys. Keys the coach took come first (they are what the child reads on that button).
local function keysOf(command, heldBy)
	local out = {}
	for _, key in ipairs(heldBy[command] or {}) do out[#out + 1] = { key = key, held = true } end
	local first = GetBindingKey(command)
	if first and first ~= "" then
		out[#out + 1] = { key = KEYS and KEYS.formatKey(first) or first, plain = string.find(first, "^%w$") ~= nil }
	end
	return out
end

local function heldCommands()
	local c, out = cfg(), {}
	if not (c and c.savedBindings and c.kbd) then return out end
	for _, key in ipairs(KEYS and KEYS.sortedKeys(c.kbd.bound) or {}) do
		local command = c.savedBindings[key]
		if command and command ~= "" and coachHolds(key) then
			out[command] = out[command] or {}
			table.insert(out[command], key)
		end
	end
	return out
end

-- Which Bar 1 decides about a key for this ability? It must not flip with every stance or form change, because keys
-- cannot be changed in combat. nil = only the extra bars count.
local function homeOffset(ab)
	if ab.form == "cat" then return 1 end
	if ab.form == "caster" then return 0 end
	if PLAYER_CLASS == "WARRIOR" then return 1 end   -- Battle Stance
	if PLAYER_CLASS == "ROGUE" then return 0 end
	if PLAYER_CLASS == "DRUID" then
		if st.known["Cat Form"] then return nil end  -- used in and out of forms
		return 0
	end
	local offset = barState()
	if PLAYER_CLASS == "PRIEST" then
		local c = cfg()
		if c and offset == 1 then c.shadowBar = true end
		if c and c.shadowBar and st.known["Shadowform"] then return 1 end
	end
	return offset
end

-- Best key for an ability among the slots it sits on: the coach's own key, then a plain key, then bar order.
local function bestKey(list, own)
	local best, bestScore
	for i, cand in ipairs(list) do
		local score = i + (cand.key == own and 0 or (cand.held or cand.plain) and 1000 or 2000)
		if not best or score < bestScore then best, bestScore = cand.key, score end
	end
	return best
end

local function eachBarSlot(offset, page, fn)
	if offset then
		for n = 1, 12 do fn(pagedSlot(n, offset, page), "ACTIONBUTTON" .. n) end
	end
	for _, bar in ipairs(MULTI_BARS) do
		for n = 1, 12 do fn(bar[1] + n, bar[2] .. n) end
	end
end

-- What the keys do right now. Returns true when any shown key changed.
local function scanLive()
	if not GetBindingKey then return false end
	local lists, heldBy = {}, heldCommands()
	local offset, page = barState()
	eachBarSlot(offset, page, function(slot, command)
		local ab = BY_NAME[slotSpell(slot) or ""]
		if not ab then return end
		for _, cand in ipairs(keysOf(command, heldBy)) do
			if not cand.held or BY_KEY[cand.key] == ab then   -- a key the coach uses for another spell does not cast this one
				lists[ab] = lists[ab] or {}
				table.insert(lists[ab], cand)
			end
		end
	end)
	local changed = false
	st.liveOwner = {}
	for _, ab in ipairs(ABILITIES) do
		local key = lists[ab] and bestKey(lists[ab], ab.key or ab.legacyKey) or nil
		if ab.liveKey ~= key then changed = true end
		ab.liveKey = key
		for _, cand in ipairs(lists[ab] or {}) do st.liveOwner[cand.key] = ab end
	end
	return changed
end

-- The coach remembers the main-bar slots it filled itself. After a layout change those leftovers are not "the player
-- moved a spell". Set up once per character: a spell on its standard button counts as ours.
local function coachPlaced(c)
	if not c.placed then
		c.placed = {}
		for _, ab in ipairs(ABILITIES) do
			local offset = ab.barButton and homeOffset(ab)
			if offset then
				local slot = pagedSlot(ab.barButton, offset, 1)
				if slotSpell(slot) == ab.name then c.placed[slot] = ab.name end
			end
		end
		-- Upgrade with coach keys already on: a learned key must not move at login, whatever the icons say. Every coached
		-- icon is the starting point; only a spell moved after this can take a key the coach is using.
		if c.savedBindings and c.kbd and next(c.kbd.bound) then
			for slot = 1, 120 do
				local name = slotSpell(slot)
				if name and BY_NAME[name] then c.placed[slot] = name end
			end
		end
	end
	for slot, name in pairs(c.placed) do
		if slotSpell(slot) ~= name then c.placed[slot] = nil end
	end
	return c.placed
end

-- What the player's bars ask for. base: key -> ability from the coach layout. Returns ability -> key, and a signature.
local function scanClaims(base)
	local claims, sig = {}, {}
	local c = cfg()
	if not (GetBindingKey and c and next(st.known)) then return claims, "" end
	local placed, heldBy, ownKey = coachPlaced(c), heldCommands(), {}
	for key, ab in pairs(base) do ownKey[ab] = key end
	for _, ab in ipairs(ABILITIES) do
		if st.known[ab.name] and ownsChain(ab) then
			local list = {}
			eachBarSlot(homeOffset(ab), 1, function(slot, command)
				if slotSpell(slot) ~= ab.name then return end
				for _, cand in ipairs(keysOf(command, heldBy)) do
					local other = base[cand.key]
					if not (placed[slot] == ab.name and other and other ~= ab) then list[#list + 1] = cand end
				end
			end)
			local key = bestKey(list, ownKey[ab])
			if key then
				claims[ab] = key
				sig[#sig + 1] = ab.name .. "=" .. key
			end
		end
	end
	return claims, table.concat(sig, ";")
end

-- Is anything (spell, item, macro, ...) on this action slot? HasAction exists in 3.3.5a; the fallback is GetActionInfo.
local function slotOccupied(slot)
	if HasAction then return HasAction(slot) and true or false end
	return GetActionInfo(slot) ~= nil
end

-- The addon only ever fills EMPTY slots. Something the player (or the default UI) already put on a slot is never
-- replaced, even by the same ability's older rank. A skipped ability is still reachable through its key binding.
local function syncActionBars()
	-- never touch the cursor while the child is dragging a spell
	if InCombatLockdown() or (GetCursorInfo and GetCursorInfo()) then
		st.pendingBars = true
		return 0
	end
	st.pendingBars = false
	if not (PickupSpell and PlaceAction and ClearCursor) then return 0 end
	local moved = 0
	st.barConflicts = {}
	local c = cfg()
	local function place(sIdx, slot)
		ClearCursor()
		PickupSpell(sIdx, BOOKTYPE_SPELL)
		PlaceAction(slot)
		ClearCursor()
		moved = moved + 1
	end
	for _, ab in ipairs(ABILITIES) do
		local sIdx = ownsChain(ab) and st.knownIndex[ab.name] or nil
		-- a spell the player keeps on another key is not copied back to its old slot
		local slot = sIdx and not ab.claimKey and not ab.displaced and resolveActionSlot(ab) or nil
		if sIdx and slot and not slotAlreadyHasSpell(slot, ab.name) then
			if slotOccupied(slot) then
				st.barConflicts[#st.barConflicts + 1] = ab.name .. " (slot " .. tostring(slot) .. ")"
			else
				place(sIdx, slot)
				if c and c.placed then c.placed[slot] = ab.name end
			end
		end
	end
	-- An ability whose coach key now belongs to another spell on the bar gets the first EMPTY main button with a plain,
	-- unused key. From then on that button is its live key like any other.
	if GetBindingKey then
		for _, ab in ipairs(ABILITIES) do
			local sIdx = ab.displaced and st.knownIndex[ab.name]
			for n = 1, sIdx and 12 or 0 do
				local slot = not mainBarPaged() and fillableMainSlot(ab, n)
				local key = GetBindingKey("ACTIONBUTTON" .. n)
				if slot and homeOffset(ab) == (barState()) and not slotOccupied(slot)
					and key and string.find(key, "^%w$") and not FORBIDDEN_KEYS[key] then
					place(sIdx, slot)
					ab.displaced = nil
					st.hotkeysDirty = true
					break
				end
			end
		end
	end
	return moved
end

-- keyWorks: can the child really press this key for this ability right now?
local function keyWorksImpl(ab)
	if ab.liveKey then return true end
	local key = ab.key
	if not key then return false end
	if coachHolds(key) then return true end
	if GetBindingKey then return false end   -- the live scan already looked at every bar key
	-- number keys also work through the real action bar when the spell sits on that button
	local d = tonumber(key)
	if d and ab.barButton == d then
		local slot = resolveActionSlot(ab)
		return slot ~= nil and slotAlreadyHasSpell(slot, ab.name)
	end
	return false
end
keyWorks = keyWorksImpl

-- Decide which key each known ability uses and update ab.key. Returns key -> ability.
-- commit=true remembers the choice (frozen: a learned binding is never rearranged by a later change).
local function layoutKeys(commit, assign)
	local c = cfg()
	local desired = {}
	if compactLayoutActive() then
		local map = KEYS.desired(c.kbd, PLAYER_CLASS, LEGACY_BY_KEY, knownForKeys())
		if commit then KEYS.commit(c.kbd, map) end
		if assign then for _, ab in ipairs(ABILITIES) do ab.key = nil; ab.shownKey = nil end end
		for key, name in pairs(map) do
			for _, ab in ipairs(ABILITIES) do
				if chainEnd(ab).name == name and ownsChain(ab) then
					desired[key] = ab
					if assign then ab.key = key end
				end
			end
		end
		local call, revive = BY_NAME["Call Pet"], BY_NAME["Revive Pet"]
		if assign and call and revive and call.key then revive.shownKey = call.key end -- V also revives (macro)
	else
		for _, ab in ipairs(ABILITIES) do
			local key = ownsChain(ab) and ab.legacyKey or nil
			if assign then ab.key = key; ab.shownKey = nil end
			if key and st.known[ab.name] then desired[key] = ab end
		end
	end
	return desired
end

local function resolveKeys(commit)
	local desired = layoutKeys(commit, true)
	-- The player's bar wins: let go of the old key of a spell that was moved, and of the key it now uses.
	local claims, sig = scanClaims(desired)
	st.claimSig = sig
	for _, ab in ipairs(ABILITIES) do ab.claimKey = nil; ab.displaced = nil end
	local taken = {}
	for ab, key in pairs(claims) do
		if desired[key] ~= ab then
			ab.claimKey = key
			taken[key] = ab
		end
	end
	for _, ab in ipairs(ABILITIES) do
		local key = ab.key
		if key and (ab.claimKey or taken[key]) then
			if desired[key] == ab then
				desired[key] = nil
				if not ab.claimKey then ab.displaced = true end
			end
			ab.key = nil
		end
		if ab.claimKey then ab.shownKey = nil end
	end
	local call, revive = BY_NAME["Call Pet"], BY_NAME["Revive Pet"]
	if revive and not (call and call.key) then revive.shownKey = nil end   -- the shared V macro is not bound
	BY_KEY = {}
	for _, ab in ipairs(ABILITIES) do
		if ab.key then BY_KEY[ab.key] = ab end
	end
	return desired
end

local function macroFor(ab)
	if ab.macro then return ab.macro end
	if ab.autoRepeat then return "/cast !" .. ab.name end
	if ab.selfCast then return "/cast [target=player] " .. ab.name end
	if ab.melee then return "/startattack\n/cast " .. apiName(ab.name) end
	if ab.startAttackAfter then return "/cast " .. ab.name .. "\n/startattack" end
	return "/cast " .. apiName(ab.name)
end

local function updateKeyButtons()
	if InCombatLockdown() then
		st.pendingKeys = true
		return
	end
	for _, ab in ipairs(ABILITIES) do
		local b = ab.key and _G["LoganReadsCoachKey" .. ab.key]
		if b then b:SetAttribute("macrotext", macroFor(ab)) end
	end
end

-- Give a key back to its original action. If the player changed the key since we bound it (it is no longer our
-- CLICK binding), the player's choice wins and we only forget our saved copy. Returns true if the key was changed.
local function isOurBinding(k)
	local cur = GetBindingAction(k) or ""
	return string.find(cur, "^CLICK LoganReadsCoachKey") ~= nil
end

local function restoreKey(c, k)
	local old = c.savedBindings and c.savedBindings[k]
	if old == nil then return false end
	if not isOurBinding(k) then
		c.savedBindings[k] = nil
		return false
	end
	if old ~= "" then SetBinding(k, old) else SetBinding(k) end
	return true
end

local function applyKeys()
	if InCombatLockdown() then
		st.pendingKeys = true
		return
	end
	st.pendingKeys = false
	local c = cfg()
	if not c then return end
	local want = coachOn() and c.keys == true
	local desired = resolveKeys(want)
	updateKeyButtons()
	local kbd = c.kbd

	if want then
		-- 1. remember old bindings once (and top up any newly added keys if upgraded)
		if not c.savedBindings then
			c.savedBindings = {}
			c.origSet = GetCurrentBindingSet()
		end
		local function save(k)
			-- a key we do not hold now: what it does today is what must come back later
			if c.savedBindings[k] == nil or not isOurBinding(k) then c.savedBindings[k] = GetBindingAction(k) or "" end
		end
		if not compactLayoutActive() then
			for _, k in ipairs(BIND_ALL) do save(k) end
		end
		for k in pairs(desired) do save(k) end
		-- 2. switch to character-specific bindings so only this character changes
		if GetCurrentBindingSet() ~= CHARACTER_SET then
			LoadBindings(CHARACTER_SET)
		end
		-- 3. give back keys we bound earlier that this layout no longer wants (explicit migration / lock / revoke)
		if KEYS and kbd then
			for _, k in ipairs(KEYS.staleBindings(kbd, desired)) do
				restoreKey(c, k)
				kbd.bound[k] = nil
			end
		end
		-- 4. bind ONLY known abilities that have a key (unlearned abilities stay on the default action bar!)
		for key, ab in pairs(desired) do
			local b = _G["LoganReadsCoachKey" .. key]
			if b then
				local okSet = SetBinding(key, "CLICK " .. b:GetName() .. ":LeftButton")
				if okSet == false then
					-- the client refused: do not claim the key is bound, and keep the original (still in savedBindings)
					if kbd then kbd.bound[key] = nil end
					st.bindFailed = st.bindFailed or {}
					st.bindFailed[key] = true
				elseif kbd then
					kbd.bound[key] = true
				end
			end
		end
		SaveBindings(CHARACTER_SET)
		-- 5. place known abilities visually onto their matching bar slots
		syncActionBars()
		scanLive()
		return
	end

	-- keys OFF: put back every saved binding cleanly
	if c.savedBindings then
		for k in pairs(c.savedBindings) do restoreKey(c, k) end
		local cur = GetCurrentBindingSet()
		SaveBindings(cur)
		if c.origSet and c.origSet ~= cur then
			LoadBindings(c.origSet)
		end
		c.savedBindings = nil
		c.origSet = nil
	end
	if kbd then kbd.bound = {} end
	scanLive()
end

-- A key press is evidence only when the BINDING ran (secure button PreClick). Never inferred from spellcasts.
local function onBindingInvoked(key)
	local c = cfg()
	if not (KEYS and c and c.kbd and coachOn()) then return end
	KEYS.recordPress(c.kbd, key, GetTime())
	local ab = BY_KEY[key]
	if ab and ab.cmd == "petattack" then st.petCmdAt.attack = GetTime() end
end

local function ensureKeyButton(key)
	local name = "LoganReadsCoachKey" .. key
	if _G[name] then return _G[name] end
	local b = CreateFrame("Button", name, UIParent, "SecureActionButtonTemplate")
	b:SetAttribute("type", "macro")
	if b.HookScript then
		b:HookScript("PreClick", function() onBindingInvoked(key) end)
	end
	b:Hide()
	return b
end

-- secure key buttons exist for every key any layout of this class may use (macro text is set out of combat only)
local function makeKeyButtons()
	for _, ab in ipairs(ABILITIES) do
		if ab.legacyKey then ensureKeyButton(ab.legacyKey) end
	end
	local compact = KEYS and KEYS.COMPACT[PLAYER_CLASS]
	if compact then
		for key in pairs(compact) do ensureKeyButton(key) end
	end
	resolveKeys(false)
	updateKeyButtons()
end

-- ============ the big icon (PART 2) ============
local function savePos(frame)
	local c = cfg()
	local p, _, rp, x, y = frame:GetPoint()
	c.pos = { p, rp, x, y }
end

local function edgeTextures(frame, thick)
	local e = {}
	e.top = frame:CreateTexture(nil, "OVERLAY")
	e.top:SetTexture(TEX_WHITE)
	e.top:SetPoint("TOPLEFT", frame, "TOPLEFT", 0, 0)
	e.top:SetPoint("TOPRIGHT", frame, "TOPRIGHT", 0, 0)
	e.top:SetHeight(thick)
	e.bottom = frame:CreateTexture(nil, "OVERLAY")
	e.bottom:SetTexture(TEX_WHITE)
	e.bottom:SetPoint("BOTTOMLEFT", frame, "BOTTOMLEFT", 0, 0)
	e.bottom:SetPoint("BOTTOMRIGHT", frame, "BOTTOMRIGHT", 0, 0)
	e.bottom:SetHeight(thick)
	e.left = frame:CreateTexture(nil, "OVERLAY")
	e.left:SetTexture(TEX_WHITE)
	e.left:SetPoint("TOPLEFT", frame, "TOPLEFT", 0, 0)
	e.left:SetPoint("BOTTOMLEFT", frame, "BOTTOMLEFT", 0, 0)
	e.left:SetWidth(thick)
	e.right = frame:CreateTexture(nil, "OVERLAY")
	e.right:SetTexture(TEX_WHITE)
	e.right:SetPoint("TOPRIGHT", frame, "TOPRIGHT", 0, 0)
	e.right:SetPoint("BOTTOMRIGHT", frame, "BOTTOMRIGHT", 0, 0)
	e.right:SetWidth(thick)
	return e
end

local function setEdgeColor(e, r, g, b, a)
	for _, side in ipairs({ "top", "bottom", "left", "right" }) do
		e[side]:SetVertexColor(r, g, b, a or 1)
	end
end

-- keyboard picture: 1-6 number row + 3 letter rows + Tab; the suggested key is lit!
local KB_ROWS = {
	{ 30, { "1", "2", "3", "4", "5", "6" } },
	{ 44, { "Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P" } },
	{ 58, { "A", "S", "D", "F", "G", "H", "J", "K", "L" } },
	{ 74, { "Z", "X", "C", "V", "B", "N", "M" } },
}
local KEY_STEP, KEY_SIZE = 29, 26

local function buildKeyboard(parent)
	kb.frame = CreateFrame("Frame", "LoganReadsCoachKeyboard", parent)
	kb.frame:SetWidth(336)
	kb.frame:SetHeight(124)
	kb.frame:SetPoint("LEFT", parent, "RIGHT", 16, 0)
	kb.keys = {}
	local function key(letter, x, y, w)
		local t = kb.frame:CreateTexture(nil, "BACKGROUND")
		t:SetTexture(TEX_WHITE)
		t:SetWidth(w)
		t:SetHeight(KEY_SIZE)
		t:SetPoint("TOPLEFT", kb.frame, "TOPLEFT", x, -y)
		local fs = kb.frame:CreateFontString(nil, "OVERLAY")
		fs:SetFont(FONT_PATH, 14, "OUTLINE")
		fs:SetPoint("CENTER", t, "CENTER", 0, 0)
		fs:SetText(letter)
		kb.keys[letter] = { tex = t, fs = fs }
	end
	key("TAB", 0, 4 + (KEY_SIZE + 4), 40) -- aligns TAB with the Q-W-E row (row 2)
	local y = 4
	for r, row in ipairs(KB_ROWS) do
		local x0 = row[1]
		y = 4 + (r - 1) * (KEY_SIZE + 4)
		for i, letter in ipairs(row[2]) do
			key(letter, x0 + (i - 1) * KEY_STEP, y, KEY_SIZE)
		end
	end
end

local function updateKeyboard(entry)
	if not kb.keys then return end
	local lit = entry and displayKey(entry)
	for letter, k in pairs(kb.keys) do
		if letter == lit then
			local col = entry.color
			k.tex:SetVertexColor(col[1], col[2], col[3], 1)
			k.fs:SetTextColor(0, 0, 0, 1)
		else
			k.tex:SetVertexColor(0.25, 0.25, 0.30, 0.9)
			k.fs:SetTextColor(0.8, 0.8, 0.8, 1)
		end
	end
end

local function buildBig()
	local f = CreateFrame("Frame", "LoganReadsCoachFrame", UIParent)
	f:SetWidth(BIG_SIZE)
	f:SetHeight(BIG_SIZE)
	f:SetFrameStrata("MEDIUM")
	f:SetClampedToScreen(true)
	f:SetMovable(true)
	f:EnableMouse(false)
	f:RegisterForDrag("LeftButton")
	f:SetScript("OnDragStart", function(self)
		if st.moving then self:StartMoving() end
	end)
	f:SetScript("OnDragStop", function(self)
		self:StopMovingOrSizing()
		savePos(self)
	end)
	local c = cfg()
	f:ClearAllPoints()
	if c and c.pos then
		f:SetPoint(c.pos[1], UIParent, c.pos[2], c.pos[3], c.pos[4])
	else
		f:SetPoint("BOTTOM", UIParent, "BOTTOM", 0, 170)
	end
	big.frame = f

	big.icon = f:CreateTexture(nil, "ARTWORK")
	big.icon:SetPoint("TOPLEFT", f, "TOPLEFT", 8, -8)
	big.icon:SetPoint("BOTTOMRIGHT", f, "BOTTOMRIGHT", -8, 8)
	big.icon:SetTexCoord(0.07, 0.93, 0.07, 0.93)

	big.edge = edgeTextures(f, 8)

	big.star = f:CreateTexture(nil, "OVERLAY")
	big.star:SetTexture(TEX_STAR)
	big.star:SetBlendMode("ADD")
	big.star:SetWidth(96)
	big.star:SetHeight(96)
	big.star:SetPoint("CENTER", f, "CENTER", 0, 0)
	big.star:SetAlpha(0)

	big.letter = f:CreateFontString(nil, "OVERLAY")
	big.letter:SetFont(FONT_PATH, 72, "OUTLINE")
	big.letter:SetPoint("CENTER", f, "CENTER", 0, 0)
	big.letter:SetTextColor(1, 1, 1, 1)

	big.name = f:CreateFontString(nil, "OVERLAY")
	big.name:SetFont(FONT_PATH, 20, "OUTLINE")
	big.name:SetPoint("TOP", f, "BOTTOM", 0, -6)
	big.name:SetTextColor(1, 1, 1, 1)

	buildKeyboard(f)
	f:Hide()
end

local function showBig(entry)
	if not big.frame then return end
	local moving = st.moving
	if not entry and not moving then
		big.frame:Hide()
		return
	end
	big.frame:Show()
	if not entry then
		big.icon:SetTexture(TEX_WHITE)
		big.icon:SetVertexColor(0.2, 0.2, 0.2, 0.6)
		big.letter:SetText("")
		big.name:SetText("Drag me (/lr coach move)")
		setEdgeColor(big.edge, 0.6, 0.6, 0.6, 0.8)
		updateKeyboard(nil)
		return
	end
	big.icon:SetVertexColor(1, 1, 1, 1)
	big.icon:SetTexture(entry.icon or GetSpellTexture(apiName(entry.name)) or TEX_WHITE)
	local shown = displayKey(entry)
	if shown and #shown >= 2 then   -- TAB, or a live key such as S-1 or M4
		big.letter:SetFont(FONT_PATH, 40, "OUTLINE")
	else
		big.letter:SetFont(FONT_PATH, 72, "OUTLINE")
	end
	big.letter:SetText(shown or "")
	big.name:SetText(entry.label or entry.name)
	setEdgeColor(big.edge, entry.color[1], entry.color[2], entry.color[3], 1)
	updateKeyboard(entry)
end

-- ============ "N stars!" after combat, and the star flash ============
local function buildSummary()
	local f = CreateFrame("Frame", "LoganReadsCoachSummary", UIParent)
	f:SetWidth(400)
	f:SetHeight(60)
	f:SetPoint("CENTER", UIParent, "CENTER", 0, 150)
	sumText = f:CreateFontString(nil, "OVERLAY")
	sumText:SetFont(FONT_PATH, 40, "OUTLINE")
	sumText:SetPoint("CENTER", f, "CENTER", 0, 0)
	sumText:SetTextColor(1, 0.9, 0.2, 1)
	f:Hide()
	sumText.frame = f
end

local function showSummary(n)
	if not sumText or n <= 0 then return end
	sumText:SetText(n .. (n == 1 and " star!" or " stars!"))
	sumText.frame:Show()
	st.summaryLeft = 3
end

-- ============ the one-time "New power!" panel ============
local function buildNewPanel()
	local f = CreateFrame("Button", "LoganReadsCoachNewPower", UIParent)
	f:SetWidth(340)
	f:SetHeight(110)
	f:SetPoint("CENTER", UIParent, "CENTER", 0, 60)
	f:SetFrameStrata("DIALOG")
	f:SetScript("OnClick", function(self) self:Hide() end)
	newPanel = f
	f.bg = f:CreateTexture(nil, "BACKGROUND")
	f.bg:SetAllPoints(f)
	f.bg:SetTexture(TEX_WHITE)
	f.bg:SetVertexColor(0.06, 0.08, 0.12, 0.92)
	f.icon = f:CreateTexture(nil, "ARTWORK")
	f.icon:SetWidth(64)
	f.icon:SetHeight(64)
	f.icon:SetPoint("LEFT", f, "LEFT", 12, 0)
	f.edge = edgeTextures(f, 4)
	f.title = f:CreateFontString(nil, "OVERLAY")
	f.title:SetFont(FONT_PATH, 26, "OUTLINE")
	f.title:SetPoint("TOPLEFT", f.icon, "TOPRIGHT", 14, -8)
	f.title:SetText("New power!")
	f.letter = f:CreateFontString(nil, "OVERLAY")
	f.letter:SetFont(FONT_PATH, 22, "OUTLINE")
	f.letter:SetPoint("TOPLEFT", f.title, "BOTTOMLEFT", 0, -6)
	f:Hide()
end

local function setNewPanelText()
	local ab = newPanel and newPanel.ab
	if not ab then return end
	local key, name = displayKey(ab), ab.label or ab.name
	newPanel.letter:SetText(key and ("Press " .. key .. " for " .. name) or ("Click " .. name))
end

local function showNewPanel(ab)
	if not newPanel then return end
	newPanel.icon:SetTexture(GetSpellTexture(apiName(ab.name)) or TEX_WHITE)
	setEdgeColor(newPanel.edge, ab.color[1], ab.color[2], ab.color[3], 1)
	newPanel.ab = ab
	setNewPanelText()
	newPanel.letter:SetTextColor(ab.color[1], ab.color[2], ab.color[3], 1)
	newPanel:Show()
	st.newLeft = 8
	say("newpower", true)
end

-- ============ learn detection: SPELLS_CHANGED / LEARNED_SPELL_IN_TAB ============
-- Pet Attack / Pet Follow are pet-bar commands, not spells. They count as "known" once this hunter has had a pet.
local function addVirtualKnown(known)
	if PLAYER_CLASS ~= "HUNTER" or not compactLayoutActive() then return end
	if UnitExists("pet") or (HasPetUI and HasPetUI()) then st.petSeen = true end
	if st.petSeen then
		known["Pet Attack"] = true
		known["Pet Follow"] = true
	end
end

local function refreshKnown(silent)
	local fresh, freshIdx = scanKnown()
	addVirtualKnown(fresh)
	local c = cfg()
	local learned = {}
	for _, ab in ipairs(ABILITIES) do
		if fresh[ab.name] and not st.known[ab.name] and not ab.compactOnly then table.insert(learned, ab) end
	end
	st.known = fresh
	st.knownIndex = freshIdx
	if not c then return end
	if silent then
		for _, ab in ipairs(ABILITIES) do
			if fresh[ab.name] then c.seen[ab.name] = true end
		end
		return
	end
	local announce = {}
	for _, ab in ipairs(learned) do
		if not c.seen[ab.name] then
			c.seen[ab.name] = true
			if coachOn() and not superseded(ab) then announce[#announce + 1] = ab end
		end
	end
	if #learned > 0 then applyKeys() end
	for _, ab in ipairs(announce) do showNewPanel(ab) end   -- after applyKeys: the panel names the real key
end

-- ============ live hotkeys: one rescan per frame after any bar or binding event ============
-- Events only set a flag. Our own SetBinding/PlaceAction calls fire the same events, so nothing here may loop:
-- keys are re-applied only when the player's arrangement (claimSig) really changed.
local function updateHotkeys()
	if st.hotkeysDirty then
		st.hotkeysDirty = false
		if scanLive() then
			if st.suggestion then showBig(st.suggestion) end
			setNewPanelText()
		end
		st.rebindWanted = true
	end
	if not (st.rebindWanted or st.fillBars) then return end
	local c = cfg()
	if not (c and c.keys == true and coachOn()) then
		st.rebindWanted, st.fillBars = false, false
		return
	end
	if InCombatLockdown() then
		st.pendingKeys = true                  -- PLAYER_REGEN_ENABLED applies it
		st.rebindWanted = false
		return
	end
	-- wait until a dragged spell is dropped and the Key Bindings window is closed
	if GetCursorInfo and GetCursorInfo() then return end
	if KeyBindingFrame and KeyBindingFrame:IsShown() then return end
	local fill = st.fillBars and ACTIVE_PROFILE.fillFormBar
	st.rebindWanted, st.fillBars = false, false
	local _, sig = scanClaims(layoutKeys(false))
	if sig ~= st.claimSig then
		applyKeys()
		if st.suggestion then showBig(st.suggestion) end
		setNewPanelText()
	elseif fill or st.pendingBars then
		syncActionBars()
	end
end

-- ============ PART 4a: target frame glow (taint-free) & optional scale ============
local function buildTargetGlow()
	if not TargetFrame then return end
	tg.frame = CreateFrame("Frame", "LoganReadsTargetGlow", TargetFrame)
	tg.frame:SetPoint("TOPLEFT", TargetFrame, "TOPLEFT", -6, 6)
	tg.frame:SetPoint("BOTTOMRIGHT", TargetFrame, "BOTTOMRIGHT", 6, -6)
	tg.frame:Hide()
	tg.edge = edgeTextures(tg.frame, 3)
end

local function setTargetScale(on)
	if not TargetFrame then return end
	local c = cfg()
	if not (c and c.scaleFrame) then
		on = false
	end
	if InCombatLockdown() then
		st.pendingScale = true
		return
	end
	st.pendingScale = false
	if st.scaled ~= on then
		TargetFrame:SetScale(on and TARGET_SCALE or 1)
		st.scaled = on
	end
end

local function updateTargetHighlight()
	if not tg.frame then return end
	local c = cfg()
	-- Profession target-frame highlight (e.g. lootable/skinnable dead corpse, respects c.frame, taint-free border only)
	if coachOn() and c.frame and st.suggestion and st.suggestion.isProf and UnitExists("target") and UnitIsDead("target") then
		local col = st.suggestion.color or { 0.30, 0.95, 0.45 }
		setEdgeColor(tg.edge, col[1], col[2], col[3], 0.95)
		tg.frame:Show()
		setTargetScale(false)
		return
	end
	local active = coachOn() and c.frame and UnitExists("target") and not UnitIsDead("target")
	if not active then
		tg.frame:Hide()
		setTargetScale(false)
		return
	end
	local hostile = UnitCanAttack("player", "target") and true or false
	local inRange = inMeleeRange() or inRangedRange()
	if hostile and inRange then
		setEdgeColor(tg.edge, 1.0, 0.25, 0.25, 0.9)
	else
		setEdgeColor(tg.edge, 0.55, 0.55, 0.55, 0.9)   -- friendly or out of range: grey
	end
	tg.frame:Show()
	setTargetScale(hostile)
end

-- ============ PART 4b: skull mark on hostile mob ============
local function markTest()
	if not UnitExists("target") then
		msg("mark test: select a mob first, then type /lr coach mark test.")
		return
	end
	local before = GetRaidTargetIndex("target")
	local ok, err = pcall(SetRaidTarget, "target", SKULL)
	local after = GetRaidTargetIndex("target")
	msg("mark test: before=" .. tostring(before) .. " call=" .. (ok and "ok" or ("error " .. tostring(err)))
		.. " after=" .. tostring(after) .. " (skull is 8; check the skull over the mob)")
	local t0 = GetTime()
	st.delayed = { at = t0 + 0.5, fn = function()
		msg("mark test (later): raid target now=" .. tostring(GetRaidTargetIndex("target")))
	end }
end

local function updateMark()
	local c = cfg()
	if not (coachOn() and c.marks) then return end
	if not (UnitExists("target") and UnitCanAttack("player", "target")) or UnitIsPlayer("target") then
		st.markedByUs = false
		return
	end
	if UnitIsDead("target") then
		if st.markedByUs and GetRaidTargetIndex("target") == SKULL then
			pcall(SetRaidTarget, "target", 0)
		end
		st.markedByUs = false
		return
	end
	if GetRaidTargetIndex("target") ~= SKULL then
		local ok = pcall(SetRaidTarget, "target", SKULL)
		st.markedByUs = ok
	end
end

-- ============ PART 4c: nameplate arrows (works in 1v1 and multi-mob fights!) ============
local function buildArrows()
	local f = CreateFrame("Frame", "LoganReadsArrows", UIParent)
	f:SetFrameStrata("HIGH")
	f:Hide()
	arrows.frame = f
	arrows.left = f:CreateFontString(nil, "OVERLAY")
	arrows.left:SetFont(FONT_PATH, 28, "OUTLINE")
	arrows.left:SetTextColor(1, 0.9, 0.2, 1)
	arrows.left:SetText("<")
	arrows.right = f:CreateFontString(nil, "OVERLAY")
	arrows.right:SetFont(FONT_PATH, 28, "OUTLINE")
	arrows.right:SetTextColor(1, 0.9, 0.2, 1)
	arrows.right:SetText(">")
	arrows.edge = edgeTextures(f, 2)
	f:SetScript("OnUpdate", function(self)
		if not arrows.bar then return end
		local off = math.sin(GetTime() * 6) * 4
		arrows.left:ClearAllPoints()
		arrows.left:SetPoint("RIGHT", arrows.bar, "LEFT", -6 - off, 0)
		arrows.right:ClearAllPoints()
		arrows.right:SetPoint("LEFT", arrows.bar, "RIGHT", 6 + off, 0)
	end)
end

-- The target's plate is the one at full alpha (works in both 1v1 and multi-mob fights).
local function findTargetBar()
	if not UnitExists("target") or not WorldFrame then return nil end
	local fullBar, fullCount = nil, 0
	for _, f in ipairs({ WorldFrame:GetChildren() }) do
		if f:IsShown() and not f:GetName() then
			local bar
			for _, ch in ipairs({ f:GetChildren() }) do
				if ch:GetObjectType() == "StatusBar" then bar = ch break end
			end
			if bar and f:GetAlpha() >= 0.99 then
				fullBar, fullCount = bar, fullCount + 1
			end
		end
	end
	if fullCount == 1 then return fullBar end
	return nil
end

local function updateArrows()
	local c = cfg()
	if not c or not arrows.frame then return end
	if not (coachOn() and c.arrows) then
		if arrows.frame then arrows.frame:Hide() end
		arrows.bar = nil
		return
	end
	local bar = findTargetBar()
	if not bar then
		if arrows.frame then arrows.frame:Hide() end
		arrows.bar = nil
		return
	end
	arrows.bar = bar
	arrows.frame:ClearAllPoints()
	arrows.frame:SetPoint("TOPLEFT", bar, "TOPLEFT", -2, 2)
	arrows.frame:SetPoint("BOTTOMRIGHT", bar, "BOTTOMRIGHT", 2, -2)
	setEdgeColor(arrows.edge, 1, 0.9, 0.2, 1)
	arrows.frame:Show()
end

local function setNameplateCVar(on)
	local c = cfg()
	if on then
		if c.prevNameplate == nil then
			c.prevNameplate = GetCVarBool("nameplateShowEnemies") and "1" or "0"
		end
		SetCVar("nameplateShowEnemies", "1")
	else
		if c.prevNameplate ~= nil then
			SetCVar("nameplateShowEnemies", c.prevNameplate)
			c.prevNameplate = nil
		end
	end
end

-- ============ suggestion changes: voice, log, big icon ============
local function refreshSuggestion()
	local new = nil
	if coachOn() then new = chooseSuggestion() end
	local newName = new and new.name or nil
	local oldName = st.suggestion and st.suggestion.name or nil
	if newName == oldName then return end

	-- the old key suggestion did not get pressed first: "missed"
	if st.pending and st.pending.name ~= newName then
		logKeyResult(st.pending.name, nil)
	end
	st.pending = nil
	st.suggestion = new
	if new then
		if new.slug or new.cmd then
			st.pending = { name = new.name, t0 = GetTime() }
		end
		local kc = cfg()
		if KEYS and kc and kc.kbd then KEYS.recordShown(kc.kbd, displayKey(new)) end
		local line = voiceFor(new)
		say(line, false)
	end
	showBig(new)
end

-- ============ correct press: he cast (or queued Heroic Strike!) the suggested spell ============
local function creditSuggestion(spellName)
	local s = st.suggestion
	if not s or not (s.slug or s.cmd) or spellName ~= s.name then return end
	local secs = 0
	if st.pending and st.pending.name == s.name then
		secs = GetTime() - st.pending.t0
	else
		return -- already credited for this suggestion
	end
	st.pending = nil
	logKeyResult(s.name, secs)
	progress(s.name)
	st.stars = st.stars + 1
	local c = cfg()
	c.starsTotal = c.starsTotal + 1
	st.starFlash = 0.6
	pcall(PlaySound, SND_CHIME)
	say("praise" .. tostring(math.random(1, 3)), true)
end

local function onSpellSucceeded(unit, spellName)
	if unit ~= "player" or not spellName then return end
	st.lastCast[spellName] = GetTime()
	if spellName == "Revive Pet" then st.petDied = false end
	if not coachOn() then return end
	creditSuggestion(spellName)
end

local function onCurrentSpellChanged()
	if not coachOn() then return end
	local q = ACTIVE_PROFILE.queuedSpell
	if q and st.pending and st.pending.name == q and IsCurrentSpell(q) then
		creditSuggestion(q)
		refreshSuggestion()
	end
end

local function onStartAutoRepeat()
	if not coachOn() then return end
	if st.pending and st.pending.name == "Auto Shot" then
		creditSuggestion("Auto Shot")
		refreshSuggestion()
	end
end

-- ============ pet command credit: ONLY for commands the child gave (key/macro/slash), never for pet AI ============
-- PetAttack()/PetFollow() are called by the /petattack and /petfollow macros that our keys use. A post-hook
-- stamps the time. PET_ATTACK_START alone is NOT credited: an aggressive pet starts attacking by itself.
local PET_CMD_WINDOW = 2.0
local function onPetAttackStarted()
	st.petAttackStartAt = GetTime()
end

local function checkPetCredits()
	local p = st.pending
	if not (p and coachOn()) then return end
	if p.name == "Pet Attack" then
		local cmd, started = st.petCmdAt.attack, st.petAttackStartAt or -100
		if cmd >= p.t0 and started >= cmd and started - cmd <= PET_CMD_WINDOW then
			creditSuggestion("Pet Attack")
		end
	elseif p.name == "Pet Follow" then
		if st.petCmdAt.follow >= p.t0 then creditSuggestion("Pet Follow") end
	end
end

-- ============ introduction of new keys (one at a time, additive, parent can switch it off) ============
local function maybeIntroduceKey()
	local c = cfg()
	if not (KEYS and c and c.kbd and c.keys == true and coachOn()) then return end
	if InCombatLockdown() or UnitAffectingCombat("player") then return end
	local key = KEYS.nextIntroduction(c.kbd, PLAYER_CLASS, knownForKeys())
	if not key then
		-- Default (manual): a new key is only PROPOSED to the parent, once, in chat. Nothing is unlocked or rebound.
		local prop = KEYS.proposal(c.kbd, PLAYER_CLASS, knownForKeys())
		if prop and st.proposedKey ~= prop then
			st.proposedKey = prop
			local ab0 = BY_NAME[KEYS.COMPACT[PLAYER_CLASS][prop]]
			msg("ready for a new key: " .. prop .. (ab0 and (" for " .. ab0.name) or "")
				.. ". Parent: /lr coach keys unlock " .. prop .. " (nothing changes until you do).")
		end
		return
	end
	local ok = KEYS.unlock(c.kbd, key, PLAYER_CLASS)
	if not ok then return end
	applyKeys()
	local ab = BY_KEY[key]
	msg("new key " .. key .. (ab and (" for " .. ab.name) or "") .. " (parent: /lr coach keys lock " .. key .. " undoes this).")
	if ab and newPanel then showNewPanel(ab) end
end

-- ============ keyboard practice: short, optional, outside combat, closes itself ============
local practiceUI
local function closePractice()
	st.practice = nil
	if practiceUI then
		practiceUI.frame:EnableKeyboard(false)
		practiceUI.frame:Hide()
	end
end

local function drawPractice()
	local p = st.practice
	if not (p and practiceUI) then return end
	if p.done then
		practiceUI.big:SetText("")
		practiceUI.info:SetText("Great typing! " .. p.hits .. " keys found. (Esc closes)")
		practiceUI.closeAt = GetTime() + 4
	else
		practiceUI.big:SetText(p.target or "")
		practiceUI.info:SetText("Find this key!  " .. p.hits .. " / " .. KEYS.PRACTICE_ROUNDS)
	end
end

local function buildPractice()
	if practiceUI then return end
	local f = CreateFrame("Frame", "LoganReadsKeyPractice", UIParent)
	f:SetWidth(320)
	f:SetHeight(170)
	f:SetPoint("CENTER", UIParent, "CENTER", 0, 120)
	f:SetFrameStrata("DIALOG")
	f.bg = f:CreateTexture(nil, "BACKGROUND")
	f.bg:SetAllPoints(f)
	f.bg:SetTexture(TEX_WHITE)
	f.bg:SetVertexColor(0.06, 0.08, 0.12, 0.92)
	practiceUI = { frame = f }
	practiceUI.big = f:CreateFontString(nil, "OVERLAY")
	practiceUI.big:SetFont(FONT_PATH, 80, "OUTLINE")
	practiceUI.big:SetPoint("CENTER", f, "CENTER", 0, 14)
	practiceUI.info = f:CreateFontString(nil, "OVERLAY")
	practiceUI.info:SetFont(FONT_PATH, 16, "OUTLINE")
	practiceUI.info:SetPoint("BOTTOM", f, "BOTTOM", 0, 12)
	f:SetScript("OnKeyDown", function(self, key)
		local p = st.practice
		local c = cfg()
		if not (p and c and c.kbd) then return end
		if key == "ESCAPE" then closePractice() return end
		local r = KEYS.practiceInput(c.kbd, p, key)
		if r == "hit" then pcall(PlaySound, SND_CHIME) end
		drawPractice()
	end)
	f:SetScript("OnUpdate", function(self)
		if not st.practice then return end
		local now = GetTime()
		if now >= (practiceUI.expireAt or 0) or (practiceUI.closeAt and now >= practiceUI.closeAt) then
			closePractice()
		end
	end)
	f:Hide()
end

local function startPractice()
	local c = cfg()
	if not (KEYS and c and c.kbd) then msg("keyboard practice is not available.") return end
	if InCombatLockdown() or UnitAffectingCombat("player") then
		msg("practice only works outside combat.")
		return
	end
	buildPractice()
	st.practice = KEYS.practiceNew(c.kbd, math.floor(GetTime() * 1000))
	KEYS.practiceNext(st.practice)
	practiceUI.expireAt = GetTime() + KEYS.PRACTICE_TIMEOUT
	practiceUI.closeAt = nil
	practiceUI.frame:EnableKeyboard(true)
	practiceUI.frame:Show()
	drawPractice()
	msg("practice: press the key you see. Esc stops it. It closes by itself in " .. KEYS.PRACTICE_TIMEOUT .. " seconds.")
end

-- Track hostile mobs swinging at Logan (for AoE rules) AND vocal cues when a mob dodges or Logan misses!
-- WoW 3.3.5a COMBAT_LOG_EVENT_UNFILTERED prefix has 8 args; payload starts at arg9:
--   SWING_MISSED: arg9 = missType
--   SPELL_MISSED / RANGE_MISSED: arg9 = spellId, arg10 = spellName, arg11 = spellSchool, arg12 = missType
local function onCombatLog(timestamp, subEvent, srcGUID, srcName, srcFlags, dstGUID, dstName, dstFlags, arg9, arg10, arg11, arg12)
	if not subEvent or not dstGUID then return end
	local myGuid = UnitGUID("player")
	if not myGuid then return end
	local petGuid = (UnitExists("pet") and UnitGUID("pet")) or st.lastPetGuid
	if subEvent == "UNIT_DIED" and petGuid and dstGUID == petGuid then
		st.petDied = true
		return
	end
	if not srcGUID then return end
	local hitUs = (dstGUID == myGuid) or (petGuid and dstGUID == petGuid)
	if hitUs and srcGUID ~= myGuid and srcGUID ~= petGuid then
		if subEvent == "SWING_DAMAGE" or subEvent == "SWING_MISSED"
			or subEvent == "SPELL_DAMAGE" or subEvent == "SPELL_MISSED"
			or subEvent == "RANGE_DAMAGE" or subEvent == "RANGE_MISSED" then
			st.attackers[srcGUID] = GetTime()
		end
		return
	end
	if srcGUID == myGuid and dstGUID ~= myGuid then
		local missType = nil
		if subEvent == "SWING_MISSED" then
			missType = arg9
		elseif subEvent == "SPELL_MISSED" or subEvent == "RANGE_MISSED" then
			missType = arg12
		end
		if missType == "DODGE" then
			sayMissCue("dodged")
		elseif missType == "MISS" then
			sayMissCue("missed")
		end
	end
end

-- ============ time-based visuals ============
local function timers(elapsed)
	if st.summaryLeft > 0 then
		st.summaryLeft = st.summaryLeft - elapsed
		if st.summaryLeft <= 0 and sumText then sumText.frame:Hide() end
	end
	if st.newLeft > 0 then
		st.newLeft = st.newLeft - elapsed
		if st.newLeft <= 0 and newPanel then newPanel:Hide() end
	end
	if st.starFlash > 0 then
		st.starFlash = st.starFlash - elapsed
		if big.star then big.star:SetAlpha(math.max(st.starFlash, 0) / 0.6) end
	end
	if big.edge and st.suggestion and big.frame and big.frame:IsShown() then
		local a = 0.6 + 0.4 * math.abs(math.sin(GetTime() * 3))
		setEdgeColor(big.edge, st.suggestion.color[1], st.suggestion.color[2], st.suggestion.color[3], a)
	end
	if st.delayed and GetTime() >= st.delayed.at then
		local f = st.delayed.fn
		st.delayed = nil
		f()
	end
end

local function tick()
	local c = cfg()
	if not c then return end
	if not coachOn() then
		if big.frame and not st.moving then big.frame:Hide() end
		if st.suggestion then
			if st.pending then logKeyResult(st.pending.name, nil) end
			st.pending = nil
			st.suggestion = nil
		end
		updateTargetHighlight()
		updateArrows()
		return
	end
	checkPetCredits()
	refreshSuggestion()
	st.introT = (st.introT or 0) + 0.2
	if st.introT >= 5 then
		st.introT = 0
		maybeIntroduceKey()
	end
	if st.moving and not st.suggestion then showBig(nil) end
	updateTargetHighlight()
	updateMark()
	updateArrows()
end

-- ============ events ============
local ev = CreateFrame("Frame", "LoganReadsCoachEvents", UIParent)
local EVENTS = {
	"ADDON_LOADED", "PLAYER_ENTERING_WORLD", "SPELLS_CHANGED", "LEARNED_SPELL_IN_TAB",
	"PLAYER_TARGET_CHANGED", "PLAYER_REGEN_DISABLED", "PLAYER_REGEN_ENABLED",
	"UNIT_SPELLCAST_SUCCEEDED", "CURRENT_SPELL_CAST_CHANGED", "START_AUTOREPEAT_SPELL",
	"COMBAT_LOG_EVENT_UNFILTERED", "PET_ATTACK_START", "UNIT_PET",
	"ACTIONBAR_SLOT_CHANGED", "ACTIONBAR_PAGE_CHANGED", "UPDATE_BONUS_ACTIONBAR", "UPDATE_BINDINGS",
}
local HOTKEY_EVENTS = {
	ACTIONBAR_SLOT_CHANGED = true, ACTIONBAR_PAGE_CHANGED = true, UPDATE_BONUS_ACTIONBAR = true, UPDATE_BINDINGS = true,
	SPELLS_CHANGED = true, PLAYER_ENTERING_WORLD = true,
}

ev:SetScript("OnEvent", function(self, event, a1, a2, a3, a4, a5, a6, a7, a8, a9, a10, a11, a12)
	if HOTKEY_EVENTS[event] then st.hotkeysDirty = true end
	if event == "UPDATE_BONUS_ACTIONBAR" then st.fillBars = true end
	local ok, err = pcall(function()
		if event == "ADDON_LOADED" then
			if a1 ~= "LoganReads" then return end
			cfg()
			makeKeyButtons()
			buildBig()
			buildSummary()
			buildNewPanel()
			buildTargetGlow()
			buildArrows()
			if hooksecurefunc then
				-- post-hooks: they only stamp the time of a command the child (or their key) issued
				pcall(hooksecurefunc, "PetAttack", function() st.petCmdAt.attack = GetTime() end)
				pcall(hooksecurefunc, "PetFollow", function() st.petCmdAt.follow = GetTime() end)
				-- pet bar clicks run CastPetAction(id) (FrameXML 3.3.5 PetActionBarFrame.lua)
				pcall(hooksecurefunc, "CastPetAction", function(id)
					if IsPetAttackAction and IsPetAttackAction(id) then
						st.petCmdAt.attack = GetTime()
					elseif GetPetActionInfo then
						local name, _, _, isToken = GetPetActionInfo(id)
						if isToken and name == "PET_ACTION_FOLLOW" then st.petCmdAt.follow = GetTime() end
					end
				end)
			end
		elseif event == "PLAYER_ENTERING_WORLD" then
			refreshKnown(true)
			applyKeys()
			updateTargetHighlight()
		elseif event == "SPELLS_CHANGED" or event == "LEARNED_SPELL_IN_TAB" then
			refreshKnown(false)
		elseif event == "PLAYER_TARGET_CHANGED" then
			st.markedByUs = false
		elseif event == "PET_ATTACK_START" then
			onPetAttackStarted()
		elseif event == "UNIT_PET" then
			if a1 == "player" and compactLayoutActive() then
				local before = st.petSeen
				refreshKnown(true)
				if st.petSeen and not before then applyKeys() end
			end
		elseif event == "PLAYER_REGEN_DISABLED" then
			if st.practice then closePractice() end
			st.stars = 0
			st.attackers = {}
		elseif event == "PLAYER_REGEN_ENABLED" then
			st.attackers = {}
			if coachOn() then showSummary(st.stars) end
			if st.pendingKeys then applyKeys() end
			if st.pendingBars then syncActionBars() end
			if st.pendingScale then updateTargetHighlight() end
		elseif event == "UNIT_SPELLCAST_SUCCEEDED" then
			onSpellSucceeded(a1, a2)
		elseif event == "CURRENT_SPELL_CAST_CHANGED" then
			onCurrentSpellChanged()
		elseif event == "START_AUTOREPEAT_SPELL" then
			onStartAutoRepeat()
		elseif event == "COMBAT_LOG_EVENT_UNFILTERED" then
			onCombatLog(a1, a2, a3, a4, a5, a6, a7, a8, a9, a10, a11, a12)
		end
	end)
	if not ok then
		DEFAULT_CHAT_FRAME:AddMessage("LR coach: ERROR: " .. tostring(err))
	end
end)
for _, e in ipairs(EVENTS) do ev:RegisterEvent(e) end

driver = CreateFrame("Frame", "LoganReadsCoachDriver", UIParent)
driver:SetScript("OnUpdate", function(self, elapsed)
	timers(elapsed)
	if st.hotkeysDirty or st.rebindWanted or st.fillBars then
		local okKeys, errKeys = pcall(updateHotkeys)
		if not okKeys and not st.errShown then
			st.errShown = true
			DEFAULT_CHAT_FRAME:AddMessage("LR coach: ERROR: " .. tostring(errKeys))
		end
	end
	st.tickT = st.tickT + elapsed
	if st.tickT >= 0.2 then
		st.tickT = 0
		local ok, err = pcall(tick)
		if not ok and not st.errShown then
			st.errShown = true
			DEFAULT_CHAT_FRAME:AddMessage("LR coach: ERROR: " .. tostring(err))
		end
	end
end)

-- Shared star/chime/praise credit for external providers (e.g. LoganReadsProf Skinning MVP)
function C.awardExternalCredit(label)
	if not coachOn() then return end
	local c = cfg()
	if c then
		c.starsTotal = (c.starsTotal or 0) + 1
	end
	st.stars = st.stars + 1
	st.starFlash = 0.6
	pcall(PlaySound, SND_CHIME)
	say("praise" .. tostring(math.random(1, 3)), true)
	refreshSuggestion()
	updateTargetHighlight()
end

-- ============ called by LoganReads.lua after /lr on and /lr off ============
function C.refresh()
	cfg()
	applyKeys()
	if not coachOn() and st.suggestion then
		st.suggestion = nil
		st.pending = nil
	end
	if big.frame and not coachOn() and not st.moving then big.frame:Hide() end
	updateTargetHighlight()
	updateArrows()
end

-- ============ commands: /lr coach ... ============
local function levelLine()
	local parts = {}
	for _, ab in ipairs(ABILITIES) do
		if st.known[ab.name] then
			local L = cfg().levels[ab.name]
			local presses = L and L.presses or 0
			local kLabel = displayKey(ab) or "click"
			table.insert(parts, ab.name .. "(" .. kLabel .. ") L" .. effectiveLevel(ab.name) .. " " .. presses .. "/" .. LEVEL_UP_PRESSES)
		end
	end
	return table.concat(parts, "; ")
end

local HELP = "/lr coach on|off, keys on|off|status|practice|unlock K|lock K|approve Q|revoke Q, layout status|compact|legacy|restore, bars, move, level <1|2|3|auto>, stage <A|B>, skin on|off|status|dismiss|reset, misses on|off, mark test|on|off, arrows on|off, frame on|off, status, reset"

function C.command(rest)
	local c = cfg()
	if not c then
		msg("LoganReads is not loaded yet.")
		return
	end
	local cmd, arg, arg2 = string.match(rest or "", "^(%S*)%s*(%S*)%s*(%S*)")
	cmd, arg, arg2 = cmd or "", arg or "", arg2 or ""

	if cmd == "on" then
		c.on = true
		if not lrOn() then msg("the coach is ON, but LoganReads is OFF. Type /lr on.") end
		C.refresh()
		msg("coach ON" .. (lrOn() and "" or " (waiting for /lr on)"))
	elseif cmd == "off" then
		c.on = false
		C.refresh()
		msg("coach OFF.")
	elseif cmd == "keys" then
		local kbd = c.kbd
		local a = string.lower(arg)
		if a == "on" or a == "off" then
			c.keys = (a == "on")
			applyKeys()
			msg("keys " .. (c.keys and "ON" or "OFF") .. (InCombatLockdown() and " (will change after combat)" or ""))
		elseif a == "status" and KEYS and kbd then
			local parts = {}
			for _, k in ipairs(KEYS.sortedKeys(kbd.bound)) do parts[#parts + 1] = k end
			msg("layout " .. kbd.layout .. "; keys bound: " .. (#parts > 0 and table.concat(parts, " ") or "none")
				.. "; Q " .. (kbd.approvedQ and "approved" or "not approved") .. "; new keys " .. (kbd.autoIntro and "added one at a time" or "added only by a parent"))
			local fl = {}
			for _, k in ipairs(KEYS.sortedKeys(kbd.familiarity)) do
				fl[#fl + 1] = k .. "=" .. KEYS.score(kbd, k)
			end
			msg("key practice score (presses + practice): " .. (#fl > 0 and table.concat(fl, " ") or "none yet"))
		elseif a == "practice" then
			startPractice()
		elseif (a == "unlock" or a == "lock") and KEYS and kbd then
			local key = string.upper(arg2)
			if a == "unlock" then
				local ok, err = KEYS.unlock(kbd, key, PLAYER_CLASS)
				if not ok then msg(err) return end
			else
				local okLock, errLock = KEYS.lock(kbd, key)
				if not okLock then msg(errLock) return end
			end
			applyKeys()
			msg("key " .. key .. (a == "unlock" and " unlocked" or " locked") .. (InCombatLockdown() and " (changes after combat)" or "."))
		elseif a == "approve" and KEYS and kbd then
			if string.upper(arg2) ~= "Q" then msg("only Q needs approval: /lr coach keys approve Q") return end
			msg(KEYS.approveQ(kbd))
			applyKeys()
		elseif a == "revoke" and KEYS and kbd then
			if string.upper(arg2) ~= "Q" then msg("/lr coach keys revoke Q") return end
			KEYS.revokeQ(kbd)
			applyKeys()
			msg("Q approval removed. Strafe-left on Q is back" .. (InCombatLockdown() and " after combat." or "."))
		elseif a == "auto" and KEYS and kbd then
			local v = string.lower(arg2)
			if v ~= "on" and v ~= "off" then
				msg("new keys are " .. (kbd.autoIntro and "added one at a time as the child gets familiar." or "added only by a parent (/lr coach keys unlock <key>).")
					.. " Change with /lr coach keys auto on|off.")
				return
			end
			kbd.autoIntro = (v == "on")
			msg("new keys are " .. (kbd.autoIntro and "added one at a time as the child gets familiar (parent chose automatic)." or "added only by a parent (/lr coach keys unlock <key>)."))
		else
			msg("keys is " .. (c.keys and "ON" or "OFF") .. ". Use /lr coach keys on|off|status|practice|unlock K|lock K|approve Q|revoke Q|auto on|off.")
		end
	elseif cmd == "layout" then
		local kbd = c.kbd
		local a = string.lower(arg)
		if not (KEYS and kbd) then msg("keyboard layouts are not available.") return end
		if a == "" or a == "status" then
			msg("layout " .. kbd.layout .. (KEYS.COMPACT[PLAYER_CLASS] and "; compact is available for this class" or "; this class has only the legacy layout")
				.. (kbd.backup and ("; backup of '" .. kbd.backup.layout .. "' kept (/lr coach layout restore)") or ""))
			return
		end
		if InCombatLockdown() then msg("change the layout after combat.") return end
		local ok, err
		if a == "restore" then
			ok, err = KEYS.restore(kbd)
		elseif a == "compact" or a == "legacy" then
			if a == "compact" and not KEYS.COMPACT[PLAYER_CLASS] then
				msg("this class has only the legacy layout.")
				return
			end
			ok, err = KEYS.migrate(kbd, a)
		else
			msg("/lr coach layout status|compact|legacy|restore")
			return
		end
		if not ok then msg(err) return end
		refreshKnown(true)
		applyKeys()
		msg("layout is now " .. kbd.layout .. ". Old keys go back to their original use. /lr coach layout restore undoes this change.")
	elseif cmd == "bars" then
		refreshKnown(true)
		local n = syncActionBars()
		if InCombatLockdown() then
			msg("bars will arrange as soon as combat ends.")
		else
			msg("arranged action bars (" .. tostring(n) .. " slot" .. (n == 1 and "" or "s") .. " updated" .. ACTIVE_PROFILE.barsNote .. ").")
			if st.barConflicts and #st.barConflicts > 0 then
				msg("left alone (the slot already holds something): " .. table.concat(st.barConflicts, ", ") .. ". The key still works.")
			end
		end
	elseif cmd == "move" then
		st.moving = not st.moving
		if big.frame then
			big.frame:EnableMouse(st.moving)
			big.frame:Show()
		end
		if not st.moving and big.frame then
			big.frame:EnableMouse(false)
			savePos(big.frame)
			C.refresh()
		end
		msg(st.moving and "drag the icon, then type /lr coach move again to lock it." or "icon locked and saved.")
	elseif cmd == "level" then
		if arg == "auto" then
			c.override = nil
		elseif arg == "1" or arg == "2" or arg == "3" then
			c.override = tonumber(arg)
		else
			msg("level is " .. (c.override and tostring(c.override) or "auto") .. ". Use /lr coach level 1|2|3|auto.")
			return
		end
		msg("levels: " .. levelLine())
	elseif cmd == "stage" then
		local s = string.upper(arg)
		if s == "A" or s == "B" then
			c.stage = s
			msg("stage " .. s .. (s == "A" and " (keys only)" or ACTIVE_PROFILE.stageBDesc))
		elseif s == "C" or s == "D" then
			c.stage = s
			msg("stage " .. s .. " behaves like stage B for now.")
		else
			msg("stage is " .. c.stage .. ". Use /lr coach stage A|B.")
			return
		end
		C.refresh()
	elseif cmd == "mark" then
		if arg == "test" then
			markTest()
		elseif arg == "on" then
			c.marks = true
			msg("skull on hostile mobs is ON (only after 'mark test' works in game).")
		elseif arg == "off" then
			c.marks = false
			msg("skull marks OFF.")
		else
			msg("mark test | mark on | mark off")
		end
	elseif cmd == "arrows" then
		if arg == "on" then
			c.arrows = true
			setNameplateCVar(true)
		elseif arg == "off" then
			c.arrows = false
			setNameplateCVar(false)
		else
			msg("arrows is " .. (c.arrows and "ON" or "OFF") .. ". Use /lr coach arrows on|off.")
			return
		end
		msg("arrows " .. (c.arrows and "ON" or "OFF") .. " (nameplates are switched on/off with it).")
	elseif cmd == "skin" then
		if LoganReadsProf and LoganReadsProf.command then
			LoganReadsProf.command(arg .. " " .. arg2)
		else
			msg("profession module not loaded.")
		end
	elseif cmd == "misses" then
		if arg == "on" then
			c.missCues = true
		elseif arg == "off" then
			c.missCues = false
		else
			msg("miss/dodge voice cues are " .. (c.missCues and "ON" or "OFF") .. ". Use /lr coach misses on|off.")
			return
		end
		msg("miss/dodge voice cues " .. (c.missCues and "ON" or "OFF") .. ".")
	elseif cmd == "frame" then
		if arg == "on" then
			c.frame = true
		elseif arg == "off" then
			c.frame = false
		else
			msg("frame is " .. (c.frame and "ON" or "OFF") .. ". Use /lr coach frame on|off.")
			return
		end
		C.refresh()
		msg("target frame highlight " .. (c.frame and "ON" or "OFF") .. ".")
	elseif cmd == "status" or cmd == "" then
		msg("coach [" .. ACTIVE_PROFILE.label .. "] " .. (c.on and "ON" or "OFF") .. ", LoganReads " .. (lrOn() and "ON" or "OFF")
			.. ", keys " .. (c.keys and "ON" or "OFF") .. ", stage " .. c.stage
			.. ", frame " .. (c.frame and "ON" or "OFF") .. ", arrows " .. (c.arrows and "ON" or "OFF")
			.. ", marks " .. (c.marks and "ON" or "OFF") .. ", misses " .. (c.missCues and "ON" or "OFF")
			.. ", stars total " .. c.starsTotal)
		msg("known: " .. levelLine())
		if cmd == "" then msg(HELP) end
	elseif cmd == "reset" then
		c.levels = {}
		c.override = nil
		c.starsTotal = 0
		st.stars = 0
		msg("star and level data cleared.")
	else
		msg(HELP)
	end
end
