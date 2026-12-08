-- LoganReads keyboard progression (Project Lantern) — pure logic, no WoW frames, no protected calls.
-- Decides WHICH key an ability may use and WHEN a new key is introduced. The Coach applies the result.
-- Target: WoW 3.3.5a (interface 30300, Lua 5.1).
--
-- Rules (see docs/lantern/KEYBOARD_PROGRESSION.md):
--   * Stage 1 = number keys 1-6 (1-4 matter most). Stage 2 = R F Z X C then Q. Stage 3 = T G V.
--   * New keys are introduced ONE at a time, only ADDITIVELY. A key that is already bound is never moved.
--   * Q replaces strafe-left, so it needs explicit parent approval (K.approveQ).
--   * Movement and essential keys are never used. No modifier keys are ever required.
--   * Switching layouts is an explicit migration with a backup; K.restore() undoes it.
--   * Keyboard familiarity (this file) is kept apart from ability mastery (coach levels).
--   * A key press is evidence ONLY when the binding itself was invoked or the practice window saw the key.
--     A successful spellcast says nothing about which physical key was used and is never counted here.

LoganReadsKeys = {}
local K = LoganReadsKeys

K.VERSION = 2   -- v2: new keys are introduced by a parent by default (v1 saved data is reset to manual once)

K.STAGE_KEYS = {
	[1] = { "1", "2", "3", "4", "5", "6" },
	[2] = { "R", "F", "Z", "X", "C", "Q" },
	[3] = { "T", "G", "V" },
}
-- Order in which the single letter keys are introduced. Q is last and never automatic.
K.INTRO_ORDER = { "R", "F", "Z", "X", "C", "T", "G", "V" }
K.NEEDS_APPROVAL = { Q = true }

-- Never bound by the coach. Q is added to this set until a parent approves it.
K.ESSENTIAL = {
	W = true, A = true, S = true, D = true, E = true, B = true, M = true,
	SPACE = true, ESCAPE = true, ENTER = true, TAB = true,
}

K.INTRO_SCORE = 8          -- presses + practice hits on the previous new key before the next one is offered
K.STAGE3_AFTER = 3         -- stage-2 letters introduced before stage 3 opens
K.PRACTICE_ROUNDS = 6
K.PRACTICE_TIMEOUT = 45    -- seconds; the practice window closes itself

-- Compact layouts (key -> ability). Hunter pet commands are macro entries, not spells.
-- Rogue: keys 1-6 and R C match the legacy rogue keys, so the recorded "Press <key>!" clips stay true.
-- The other classes follow the same pattern (1-6, R and C as in legacy; legacy T V H become F Z X). Where a spell is
-- replaced by a better one on the same key (Claw -> Mangle), only the last one is listed here.
K.COMPACT = {
	HUNTER = {
		["1"] = "Arcane Shot",
		["2"] = "Raptor Strike",
		["3"] = "Auto Shot",
		["4"] = "Serpent Sting",
		["5"] = "Hunter's Mark",
		["6"] = "Concussive Shot",
		R = "Multi-Shot",
		F = "Kill Shot",
		Z = "Mend Pet",
		X = "Wing Clip",
		C = "Steady Shot",
		Q = "Bestial Wrath",
		T = "Pet Attack",
		G = "Pet Follow",
		V = "Call Pet",
	},
	ROGUE = {
		["1"] = "Sinister Strike",
		["2"] = "Eviscerate",
		["3"] = "Slice and Dice",
		["4"] = "Rupture",
		["5"] = "Riposte",
		["6"] = "Adrenaline Rush",
		R = "Kick",
		F = "Evasion",
		Z = "Gouge",
		X = "Blade Flurry",
		C = "Cheap Shot",
		V = "Sprint",   -- no Q for the rogue, even if approved: Killing Spree stays clicked on slot 71
	},
	PALADIN = {
		["1"] = "Judgement of Light",
		["2"] = "Crusader Strike",
		["3"] = "Divine Storm",
		["4"] = "Hammer of Wrath",
		["5"] = "Consecration",
		["6"] = "Exorcism",
		R = "Hammer of Justice",
		F = "Flash of Light",
		Z = "Lay on Hands",
		X = "Judgement of Wisdom",
		C = "Seal of Command",
	},
	DRUID = {
		["1"] = "Mangle (Cat)",
		["2"] = "Ferocious Bite",
		["3"] = "Rake",
		["4"] = "Rip",
		["5"] = "Savage Roar",
		["6"] = "Tiger's Fury",
		R = "Faerie Fire (Feral)",
		F = "Rejuvenation",
		Z = "Barkskin",
		X = "Swipe (Cat)",
		C = "Cat Form",
	},
	MAGE = {
		["1"] = "Frostbolt",
		["2"] = "Fire Blast",
		["3"] = "Ice Lance",
		["4"] = "Cone of Cold",
		["5"] = "Frost Nova",
		["6"] = "Icy Veins",
		R = "Counterspell",
		F = "Ice Barrier",
		Z = "Blink",
		X = "Polymorph",
		C = "Summon Water Elemental",
	},
	WARLOCK = {
		["1"] = "Shadow Bolt",
		["2"] = "Corruption",
		["3"] = "Curse of Agony",
		["4"] = "Immolate",
		["5"] = "Drain Life",
		["6"] = "Death Coil",
		R = "Drain Soul",
		F = "Fear",
		Z = "Life Tap",
		X = "Incinerate",
		C = "Soul Fire",
	},
	PRIEST = {
		["1"] = "Mind Flay",
		["2"] = "Shadow Word: Pain",
		["3"] = "Mind Blast",
		["4"] = "Vampiric Touch",
		["5"] = "Devouring Plague",
		["6"] = "Shadow Word: Death",
		R = "Psychic Scream",
		F = "Flash Heal",
		Z = "Renew",
		C = "Power Word: Shield",
	},
	SHAMAN = {
		["1"] = "Lightning Bolt",
		["2"] = "Stormstrike",
		["3"] = "Lava Lash",
		["4"] = "Earth Shock",
		["5"] = "Flame Shock",
		["6"] = "Feral Spirit",
		R = "Wind Shear",
		F = "Lesser Healing Wave",
		C = "Shamanistic Rage",
	},
	DEATHKNIGHT = {
		["1"] = "Death Strike",
		["2"] = "Death Grip",
		["3"] = "Icy Touch",
		["4"] = "Plague Strike",
		["5"] = "Heart Strike",
		["6"] = "Death Coil",
		R = "Mind Freeze",
		F = "Rune Strike",
		Z = "Icebound Fortitude",
		X = "Vampiric Blood",
		C = "Pestilence",
	},
}

local function sortedKeys(t)
	local out = {}
	for k in pairs(t) do out[#out + 1] = k end
	table.sort(out)
	return out
end
K.sortedKeys = sortedKeys

local function copy(t)
	local out = {}
	for k, v in pairs(t or {}) do
		if type(v) == "table" then out[k] = copy(v) else out[k] = v end
	end
	return out
end
K.copy = copy

-- ============ state ============
function K.ensure(c)
	c.kbd = c.kbd or {}
	local s = c.kbd
	local oldV = s.v
	s.v = K.VERSION
	-- v1 turned automatic introduction ON by default. The parent never chose that, so reset it once to manual.
	if oldV and oldV < 2 then s.autoIntro = false end
	s.layout = s.layout or "legacy"      -- explicit migration only: existing players keep today's keys
	s.unlocked = s.unlocked or {}
	s.assigned = s.assigned or {}
	s.bound = s.bound or {}
	s.familiarity = s.familiarity or {}
	if s.autoIntro == nil then s.autoIntro = false end   -- manual parent approval is the default; auto is opt-in
	if s.approvedQ == nil then s.approvedQ = false end
	return s
end

local function fam(s, key)
	s.familiarity[key] = s.familiarity[key] or { shown = 0, pressed = 0, practiced = 0, missed = 0 }
	return s.familiarity[key]
end

function K.score(s, key)
	local f = s.familiarity[key]
	if not f then return 0 end
	return (f.pressed or 0) + (f.practiced or 0)
end

function K.recordShown(s, key)
	if key then fam(s, key).shown = fam(s, key).shown + 1 end
end

-- Only call this from the secure button's PreClick (the binding was invoked) or from practice input.
function K.recordPress(s, key, now)
	if not key then return false end
	local f = fam(s, key)
	if now and f.lastPressAt and now - f.lastPressAt < 0.25 then return false end -- key down + key up
	f.lastPressAt = now
	f.pressed = f.pressed + 1
	return true
end

-- ============ layouts ============
function K.isStageOne(key)
	for _, k in ipairs(K.STAGE_KEYS[1]) do if k == key then return true end end
	return false
end

function K.layoutMap(layout, class, legacyMap)
	if layout == "compact" and K.COMPACT[class] then return K.COMPACT[class] end
	return legacyMap or {}
end

function K.isForbidden(s, key)
	if K.ESSENTIAL[key] then return true end
	if K.NEEDS_APPROVAL[key] and not (s and s.approvedQ) then return true end
	return false
end

-- Problems in a layout map (empty list = fine). Used by tests and by migration.
function K.validateLayout(map, allowQ)
	local problems, seen = {}, {}
	for _, key in ipairs(sortedKeys(map)) do
		local name = map[key]
		if not string.find(key, "^[%w]$") then
			problems[#problems + 1] = "key '" .. key .. "' is not a single plain key (modifiers are not allowed)"
		end
		if K.ESSENTIAL[key] then problems[#problems + 1] = "key " .. key .. " is essential" end
		if key == "Q" and not allowQ then
			-- allowed in the table only because use is gated by approval; flag nothing
		end
		if seen[name] then problems[#problems + 1] = name .. " is on two keys" end
		seen[name] = true
	end
	return problems
end

function K.isUnlocked(s, key, layout)
	if layout == "legacy" then return true end
	if K.isForbidden(s, key) then return false end
	if K.isStageOne(key) then return true end
	return s.unlocked[key] == true
end

-- key -> ability for the abilities that are known and whose key is available now.
-- Existing assignments win: a learned binding is never rearranged by a later change.
function K.desired(s, class, legacyMap, known)
	local layout = s.layout
	local map = K.layoutMap(layout, class, legacyMap)
	local result, taken = {}, {}
	for _, name in ipairs(sortedKeys(s.assigned)) do
		local key = s.assigned[name]
		if known[name] and not result[key] and not K.isForbidden(s, key) then
			result[key] = name
			taken[name] = true
		end
	end
	for _, key in ipairs(sortedKeys(map)) do
		local name = map[key]
		if known[name] and not taken[name] and not result[key] and K.isUnlocked(s, key, layout) then
			result[key] = name
			taken[name] = true
		end
	end
	return result
end

function K.commit(s, desired)
	for key, name in pairs(desired) do
		s.assigned[name] = key
	end
end

-- ============ introduction of new keys (one at a time, additive) ============
local function unlockedLetters(s)
	local n = 0
	for _, k in ipairs(K.STAGE_KEYS[2]) do
		if k ~= "Q" and s.unlocked[k] then n = n + 1 end
	end
	return n
end

-- Returns the key that is READY to be introduced, or nil. Never returns Q. Only for the compact layout.
-- This ignores autoIntro: it is what a parent is shown as a proposal. Nothing is unlocked by calling it.
function K.proposal(s, class, known)
	if s.layout ~= "compact" then return nil end
	local map = K.COMPACT[class]
	if not map then return nil end
	-- the previously introduced letter must be familiar first
	local last
	for _, k in ipairs(K.INTRO_ORDER) do
		if s.unlocked[k] then last = k end
	end
	if last and K.score(s, last) < K.INTRO_SCORE then return nil end
	if not last then
		local familiar = 0
		for _, k in ipairs(K.STAGE_KEYS[1]) do
			if K.score(s, k) >= K.INTRO_SCORE then familiar = familiar + 1 end
		end
		if familiar < 2 then return nil end
	end
	for _, k in ipairs(K.INTRO_ORDER) do
		if not s.unlocked[k] then
			local stage3 = (k == "T" or k == "G" or k == "V")
			if stage3 and unlockedLetters(s) < K.STAGE3_AFTER then return nil end
			if known[map[k]] and not K.isForbidden(s, k) then return k end
		end
	end
	return nil
end

-- The key to unlock WITHOUT asking: only when a parent has opted in to automatic introduction.
function K.nextIntroduction(s, class, known)
	if not s.autoIntro then return nil end
	return K.proposal(s, class, known)
end

function K.unlock(s, key, class)
	key = string.upper(key or "")
	if not (K.COMPACT[class] and K.COMPACT[class][key]) then return false, "no such key in the compact layout" end
	if K.NEEDS_APPROVAL[key] and not s.approvedQ then
		return false, "Q replaces strafe-left. A parent must approve it first: /lr coach keys approve Q"
	end
	if K.ESSENTIAL[key] then return false, "essential key" end
	s.unlocked[key] = true
	return true
end

function K.lock(s, key)
	key = string.upper(key or "")
	-- Number keys 1-6 are always part of the compact layout. Say so instead of pretending to lock them.
	if K.isStageOne(key) then return false, "keys 1-6 are always available and cannot be locked" end
	s.unlocked[key] = nil
	for name, k in pairs(s.assigned) do
		if k == key then s.assigned[name] = nil end   -- a parent lock also frees the remembered assignment
	end
	return true
end

function K.approveQ(s)
	s.approvedQ = true
	s.unlocked.Q = true
	return "Q approved: it now replaces strafe-left (A and D still turn). Undo with /lr coach keys revoke Q."
end

function K.revokeQ(s)
	s.approvedQ = false
	s.unlocked.Q = nil
	for name, key in pairs(s.assigned) do
		if key == "Q" then s.assigned[name] = nil end
	end
	return true
end

-- ============ explicit, reversible migration ============
function K.migrate(s, toLayout)
	if toLayout ~= "legacy" and toLayout ~= "compact" then return false, "unknown layout" end
	if s.layout == toLayout then return false, "already using " .. toLayout end
	-- keep the FIRST backup: compact -> legacy -> compact must still restore to what the parent started with
	s.backup = s.backup or {
		layout = s.layout,
		assigned = copy(s.assigned),
		unlocked = copy(s.unlocked),
		approvedQ = s.approvedQ,
	}
	s.layout = toLayout
	s.assigned = {}
	if toLayout == "legacy" then s.unlocked = {}; s.approvedQ = false end
	return true
end

-- A backup is only trusted if it has the exact shape migrate() wrote. A damaged one is refused, never half-applied.
function K.backupValid(b)
	if type(b) ~= "table" then return false end
	if b.layout ~= "legacy" and b.layout ~= "compact" then return false end
	if type(b.assigned) ~= "table" or type(b.unlocked) ~= "table" then return false end
	for name, key in pairs(b.assigned) do
		if type(name) ~= "string" or type(key) ~= "string" then return false end
	end
	for key, v in pairs(b.unlocked) do
		if type(key) ~= "string" or v ~= true then return false end
	end
	return true
end

function K.restore(s)
	local b = s.backup
	if not b then return false, "nothing to restore" end
	if not K.backupValid(b) then return false, "the saved backup is damaged; nothing was changed" end
	s.layout = b.layout
	s.assigned = copy(b.assigned)
	s.unlocked = copy(b.unlocked)
	s.approvedQ = (b.approvedQ == true)
	s.backup = nil
	return true
end

-- Keys the addon bound earlier that are no longer wanted: they must be given back to the original binding.
function K.staleBindings(s, desired)
	local stale = {}
	for _, key in ipairs(sortedKeys(s.bound)) do
		if not desired[key] then stale[#stale + 1] = key end
	end
	return stale
end

-- ============ live action-bar hotkeys: short text for the screen ============
-- "5" stays "5"; modifiers and mouse buttons become short: SHIFT-1 -> S-1, CTRL-R -> C-R, BUTTON4 -> M4.
local SHORT_KEY = { MOUSEWHEELUP = "MWU", MOUSEWHEELDOWN = "MWD", SPACE = "SP", ESCAPE = "ESC", BACKSPACE = "BS",
	INSERT = "INS", DELETE = "DEL", PAGEUP = "PU", PAGEDOWN = "PD", CAPSLOCK = "CAP" }
function K.formatKey(raw)
	if not raw or raw == "" then return nil end
	local mods, key = "", string.upper(raw)
	for _, m in ipairs({ { "ALT-", "A-" }, { "CTRL-", "C-" }, { "SHIFT-", "S-" } }) do
		if string.sub(key, 1, #m[1]) == m[1] and #key > #m[1] then
			mods = mods .. m[2]
			key = string.sub(key, #m[1] + 1)
		end
	end
	key = SHORT_KEY[key] or key
	key = string.gsub(key, "^BUTTON(%d+)$", "M%1")
	key = string.gsub(key, "^NUMPAD", "N")
	return mods .. key
end

function K.isPlainKey(key)
	return key ~= nil and string.find(key, "^[%w]$") ~= nil
end

-- ============ voice truthfulness ============
-- Recorded "Level 1" clips speak a fixed key ("Press H! Wing Clip!"). Play one only if that is the real key
-- AND the key is really bound right now. Otherwise the ability-only clip is used and the screen shows the key.
function K.spokenKeyValid(legacyMap, abilityName, actualKey, keyIsBound)
	local spoken
	for key, name in pairs(legacyMap or {}) do
		if name == abilityName then spoken = key end
	end
	if not spoken then return true end          -- the clip names no key ("Click Revive Pet!")
	return keyIsBound == true and actualKey == spoken
end

-- ============ short keyboard practice (pure state; the Coach shows the window) ============
function K.practiceNew(s, seed)
	local inv, pool = {}, {}
	for _, key in pairs(s.assigned or {}) do inv[key] = true end
	for _, key in ipairs(sortedKeys(inv)) do pool[#pool + 1] = key end
	if #pool == 0 then
		for _, k in ipairs(K.STAGE_KEYS[1]) do pool[#pool + 1] = k end
	end
	return { pool = pool, round = 0, hits = 0, misses = 0, seed = seed or 1, target = nil, done = false }
end

local function nextRand(p)
	p.seed = (p.seed * 1103515245 + 12345) % 2147483648
	return p.seed
end

function K.practiceNext(p)
	if p.round >= K.PRACTICE_ROUNDS then p.done = true; p.target = nil; return nil end
	p.round = p.round + 1
	local pick = (nextRand(p) % #p.pool) + 1
	if #p.pool > 1 and p.pool[pick] == p.target then pick = (pick % #p.pool) + 1 end
	p.target = p.pool[pick]
	return p.target
end

-- Returns "hit", "miss", or "ignored". Only the practice window calls this.
function K.practiceInput(s, p, key)
	if p.done or not p.target then return "ignored" end
	key = string.upper(key or "")
	if K.ESSENTIAL[key] then return "ignored" end
	-- Shift, Ctrl, Alt, F-keys, arrows and other non-letter/number keys are not attempts, so never a "miss".
	if not string.find(key, "^[%w]$") then return "ignored" end
	if key == p.target then
		p.hits = p.hits + 1
		fam(s, key).practiced = fam(s, key).practiced + 1
		K.practiceNext(p)
		return "hit"
	end
	p.misses = p.misses + 1
	fam(s, p.target).missed = fam(s, p.target).missed + 1
	return "miss"
end

return K
