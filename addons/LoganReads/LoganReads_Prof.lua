-- LoganReads Profession Coach — Phase 1: Skinning & Leatherworking MVP (Issue #152)
-- Educational guidance ONLY: never auto-targets, auto-loots, auto-skins, or auto-moves.
-- Plugs into LoganReadsCoach's shared prompt arbiter, target highlight, voice cooldown, and star credits.
-- Target: WoW 3.3.5a (interface 30300, Lua 5.1).

LoganReadsProf = {}
local P = LoganReadsProf

local TEX_SKIN_READY = "Interface\\Icons\\INV_Misc_Pelt_Wolf_01"
local TEX_SKIN_LOOT  = "Interface\\Icons\\INV_Misc_Bag_08"
local TEX_SKIN_KNIFE = "Interface\\Icons\\INV_Weapon_ShortBlade_01"
local TEX_SKIN_SKILL = "Interface\\Icons\\Trade_LeatherWorking"

local CORPSE_TTL = 45       -- seconds before a tracked kill expires
local DAMAGE_TTL = 30       -- seconds a mob we damaged stays eligible when UNIT_DIED fires
local MAX_SKILL_CAP = 450   -- WotLK Grand Master cap
local TRAIN_REMIND_GAP = 5  -- remind when within 5 points of current tier cap
local OPTIONAL_SHOW = 25    -- seconds an optional prompt (training/crafting) stays on screen
local OPTIONAL_GAP = 600    -- seconds before the same optional prompt may return (no nagging)
local RECIPE_STALE_RANKS = 10 -- recipe colors are only trusted until Leatherworking rises this far past the scan
local MAX_RECIPES = 80      -- recipe cache bound (names + reagent counts only)
local CRAFT_LEVELS = { optimal = 1, medium = 2 } -- orange/yellow recipes can still raise skill; green/grey never suggested
local CRAFT_PROF = "Leatherworking"

-- Known WotLK 3.3.5a tools that allow skinning
local SKINNING_TOOL_IDS = { 7005, 40772, 12709, 19901 } -- Skinning Knife, Gnomish Army Knife, Finkle's Skinner, Zulian Slicer

-- Families that may be skinnable after looting (used ONLY for "Loot the beast!" on our own recent kills,
-- NEVER to claim a corpse is ready to skin — "ready" always requires explicit tooltip confirmation).
local SKINNABLE_FAMILIES = {
	Beast = true,
	Dragonkin = true,
}

local ENTRIES = {
	needs_loot = {
		name = "Loot the beast!",
		key = nil,
		color = { 1.00, 0.82, 0.20 },
		icon = TEX_SKIN_LOOT,
		voice = "skin_loot",
		profState = "needs_loot",
		isProf = true,
	},
	ready = {
		name = "You can skin this beast!",
		key = nil,
		color = { 0.30, 0.95, 0.45 },
		icon = TEX_SKIN_READY,
		voice = "skin_ready",
		profState = "ready",
		isProf = true,
	},
	missing_tool = {
		name = "Need a Skinning Knife!",
		key = nil,
		color = { 1.00, 0.55, 0.20 },
		icon = TEX_SKIN_KNIFE,
		voice = "skin_knife",
		profState = "missing_tool",
		isProf = true,
	},
	insufficient_skill = {
		name = "Need more Skinning skill!",
		key = nil,
		color = { 0.95, 0.30, 0.25 },
		icon = TEX_SKIN_SKILL,
		voice = "skin_skill",
		profState = "insufficient_skill",
		isProf = true,
	},
}

-- ============ runtime state (not saved) ============
local st = {
	skinning = { learned = false, rank = 0, max = 0 },
	leatherworking = { learned = false, rank = 0, max = 0 },
	hasKnife = false,
	damaged = {},           -- guid -> timestamp of last player/pet damage
	recentKills = {},       -- guid -> timestamp of UNIT_DIED for a unit we damaged
	lootOpened = {},        -- guid -> true once LOOT_OPENED seen for this target
	lootPending = {},       -- guid -> true if LOOT_CLOSED left items on corpse
	lootEmptied = {},       -- guid -> true once loot window emptied
	seenSkinnable = {},     -- guid -> timestamp tooltip confirmed "Skinnable"
	insufficientGuids = {}, -- guid -> timestamp UI_ERROR_MESSAGE / red tooltip confirmed skill too low
	skinnedGuids = {},      -- guid -> timestamp completed skinning
	creditedGuids = {},     -- guid -> timestamp learning credit awarded (prevents double credit)
	dismissedGuids = {},    -- guid -> timestamp dismissed by player/parent
	castingSkinGuid = nil,
	castingSkinAt = 0,
	activeLootGuid = nil,
	activeLootRemaining = 0,
	lastState = "unknown",
	lastGuid = nil,
	scanTip = nil,
	optional = {},          -- optional prompt id -> { firstShown =, hiddenUntil = }
	lastOptionalId = nil,
	recipes = nil,          -- cached Leatherworking recipes (names, difficulty, reagent needs)
	hintShown = {},         -- recipe name -> true once the "how to craft" chat hint was printed
}

local function cfg()
	if not LoganReadsPC then return nil end
	LoganReadsPC.coach = LoganReadsPC.coach or {}
	local c = LoganReadsPC.coach
	c.prof = c.prof or {}
	local p = c.prof
	if p.skinning == nil then p.skinning = false end -- parent-controlled opt-in
	p.skinCredits = p.skinCredits or 0
	-- parent-controlled opt-ins, all OFF by default
	if p.training == nil then p.training = false end
	if p.crafting == nil then p.crafting = false end
	p.craftCredits = p.craftCredits or 0
	p.skillUps = p.skillUps or 0
	if p.recipeCache and not st.recipes then st.recipes = p.recipeCache; st.recipesRank = p.recipeRank end
	return p
end

local function msg(text)
	DEFAULT_CHAT_FRAME:AddMessage("LR prof: " .. text)
end

local function enabled()
	local p = cfg()
	return LoganReadsPC and LoganReadsPC.enabled == true
		and LoganReadsPC.coach and LoganReadsPC.coach.on == true
		and p ~= nil and p.skinning == true
end

-- ============ profession & tool scanning (3.3.5a APIs) ============
local function scanSpellbookForProf(spellName)
	if not (GetNumSpellTabs and GetSpellTabInfo and GetSpellName) then return false end
	local tabs = GetNumSpellTabs() or 0
	for t = 1, tabs do
		local _, _, offset, num = GetSpellTabInfo(t)
		for i = (offset or 0) + 1, (offset or 0) + (num or 0) do
			if GetSpellName(i, "spell") == spellName then
				return true
			end
		end
	end
	return false
end

local function refreshProfessions()
	local skin = { learned = false, rank = 0, max = 0 }
	local lw = { learned = false, rank = 0, max = 0 }
	if GetNumSkillLines and GetSkillLineInfo then
		local n = GetNumSkillLines() or 0
		for i = 1, n do
			local name, isHeader, _, rank, _, _, maxRank = GetSkillLineInfo(i)
			if name and not isHeader then
				if name == "Skinning" then
					skin.learned = true
					skin.rank = rank or 0
					skin.max = maxRank or 0
				elseif name == "Leatherworking" then
					lw.learned = true
					lw.rank = rank or 0
					lw.max = maxRank or 0
				end
			end
		end
	end
	if not skin.learned and scanSpellbookForProf("Skinning") then
		skin.learned = true
	end
	if not lw.learned and scanSpellbookForProf("Leatherworking") then
		lw.learned = true
	end
	st.skinning = skin
	st.leatherworking = lw
end

local function refreshTools()
	if GetItemCount then
		for _, id in ipairs(SKINNING_TOOL_IDS) do
			if (GetItemCount(id) or 0) > 0 then
				st.hasKnife = true
				return
			end
		end
	end
	if GetInventoryItemLink then
		for _, slot in ipairs({ 16, 17 }) do
			local link = GetInventoryItemLink("player", slot)
			if link and string.find(link, "Skinning Knife", 1, true) then
				st.hasKnife = true
				return
			end
		end
	end
	if GetContainerNumSlots and GetContainerItemLink then
		for bag = 0, 4 do
			local slots = GetContainerNumSlots(bag) or 0
			for slot = 1, slots do
				local link = GetContainerItemLink(bag, slot)
				if link and string.find(link, "Skinning Knife", 1, true) then
					st.hasKnife = true
					return
				end
			end
		end
	end
	st.hasKnife = false
end

-- ============ hidden scanning tooltip for client-verified skinnability ============
local function ensureScanTooltip()
	if st.scanTip then return st.scanTip end
	if not CreateFrame then return nil end
	local tip = CreateFrame("GameTooltip", "LoganReadsProfScanTooltip", nil, "GameTooltipTemplate")
	if tip and tip.SetOwner then
		tip:SetOwner(WorldFrame, "ANCHOR_NONE")
	end
	st.scanTip = tip
	return tip
end

-- Returns: "skinnable_ok", "insufficient_skill", or nil
local function scanTargetTooltip()
	local tip = ensureScanTooltip()
	if not tip or not tip.SetUnit then return nil end
	tip:SetOwner(WorldFrame, "ANCHOR_NONE")
	tip:ClearLines()
	tip:SetUnit("target")
	local n = tip:NumLines() or 0
	for i = 2, n do
		local fs = _G["LoganReadsProfScanTooltipTextLeft" .. i]
		local txt = fs and fs:GetText()
		if txt and txt ~= "" then
			local low = string.lower(txt)
			if low == "skinnable" or string.find(low, "skinnable", 1, true) or string.find(low, "requires skinning", 1, true) then
				local r, g, b = 1, 1, 1
				if fs.GetTextColor then
					r, g, b = fs:GetTextColor()
				end
				if (r or 0) > 0.8 and (g or 1) < 0.25 and (b or 1) < 0.25 then
					return "insufficient_skill"
				end
				return "skinnable_ok"
			end
		end
	end
	return nil
end

-- ============ corpse tracking & cleanup ============
local function pruneTable(tbl, ttl, now)
	for k, ts in pairs(tbl) do
		if type(ts) == "number" and (now - ts) > ttl then
			tbl[k] = nil
		end
	end
end

local function clearTransientState()
	st.damaged = {}
	st.recentKills = {}
	st.lootOpened = {}
	st.lootPending = {}
	st.lootEmptied = {}
	st.seenSkinnable = {}
	st.insufficientGuids = {}
	st.dismissedGuids = {}
	st.castingSkinGuid = nil
	st.castingSkinAt = 0
	st.activeLootGuid = nil
	st.activeLootRemaining = 0
	st.lastState = "unknown"
	st.lastGuid = nil
end

local function pruneExpired()
	local now = GetTime()
	pruneTable(st.damaged, DAMAGE_TTL, now)
	pruneTable(st.recentKills, CORPSE_TTL, now)
	pruneTable(st.seenSkinnable, CORPSE_TTL, now)
	pruneTable(st.insufficientGuids, CORPSE_TTL, now)
	pruneTable(st.skinnedGuids, CORPSE_TTL * 2, now)
	pruneTable(st.creditedGuids, CORPSE_TTL * 2, now)
end

-- ============ core state evaluation (called by LoganReadsCoach arbiter) ============
function P.evaluateTarget(ctx)
	pruneExpired()
	if not enabled() then return "disabled", nil end
	if not st.skinning.learned then return "unlearned", nil end
	if (ctx and ctx.inCombat) or UnitAffectingCombat("player") or (InCombatLockdown and InCombatLockdown()) then
		return "in_combat", nil
	end
	if not UnitExists("target") then return "no_target", nil end
	if not UnitIsDead("target") then return "alive", nil end

	local guid = UnitGUID("target")
	if not guid then return "unknown", nil end
	if st.dismissedGuids[guid] then return "dismissed", guid end
	if st.skinnedGuids[guid] then return "already_skinned", guid end

	local tipState = scanTargetTooltip()
	local now = GetTime()

	if tipState == "insufficient_skill" or st.insufficientGuids[guid] then
		st.insufficientGuids[guid] = now
		return "insufficient_skill", guid
	end

	if tipState == "skinnable_ok" then
		st.seenSkinnable[guid] = now
		if not st.hasKnife then
			return "missing_tool", guid
		end
		return "ready", guid
	end

	-- Tooltip does NOT show Skinnable:
	if st.seenSkinnable[guid] then
		-- Was previously skinnable and no longer is (already skinned or lost eligibility)
		st.skinnedGuids[guid] = now
		return "already_skinned", guid
	end

	-- Only suggest looting for corpses we actually killed/damaged recently, have loot rights to, and haven't emptied yet.
	if st.recentKills[guid] and not st.lootEmptied[guid] then
		local tappedByOther = UnitIsTapped and UnitIsTapped("target") and UnitIsTappedByPlayer and (not UnitIsTappedByPlayer("target"))
		if not tappedByOther then
			local ctype = UnitCreatureType("target") or ""
			if st.lootPending[guid] or (SKINNABLE_FAMILIES[ctype] and not st.lootOpened[guid]) then
				return "needs_loot", guid
			end
		end
	end

	return "unknown", guid
end

-- ============ shared prompt arbitration: optional providers ============
-- Priority inside this module: (1) a corpse we just earned (skinning), (2) training reminder, (3) crafting idea.
-- All of them rank BELOW combat and safety rules, which the Coach evaluates first (and never calls us in combat).
-- Optional prompts are quiet (no voice), show for OPTIONAL_SHOW seconds, then stay away for OPTIONAL_GAP seconds.
local UI_BUSY_FRAMES = { "QuestFrame", "GossipFrame", "MerchantFrame", "LootFrame", "TradeSkillFrame", "TaxiFrame" }

local function uiBusy()
	for _, n in ipairs(UI_BUSY_FRAMES) do
		local f = _G[n]
		if f and f.IsShown and f:IsShown() then return true end
	end
	return false
end

local function baseOn()
	return LoganReadsPC and LoganReadsPC.enabled == true and LoganReadsPC.coach and LoganReadsPC.coach.on == true
end

local function optionalAllowed(id, ctx)
	local now = GetTime()
	local o = st.optional[id]
	if o and o.hiddenUntil and now < o.hiddenUntil then return false end
	if o and o.firstShown and (now - o.firstShown) > OPTIONAL_SHOW then
		o.firstShown = nil
		o.hiddenUntil = now + OPTIONAL_GAP
		return false
	end
	if ctx and (ctx.inCombat or ctx.hostile) then return false end -- never beside a live enemy
	if UnitAffectingCombat("player") or uiBusy() then return false end
	return true
end

local function markShown(id)
	local o = st.optional[id] or {}
	st.optional[id] = o
	o.firstShown = o.firstShown or GetTime()
	st.lastOptionalId = id
end

local TRAIN_ENTRIES = {}
local function trainEntry(prof)
	if not TRAIN_ENTRIES[prof] then
		TRAIN_ENTRIES[prof] = {
			name = "Visit a " .. prof .. " trainer!",
			key = nil,
			color = { 0.95, 0.80, 0.30 },
			icon = TEX_SKIN_SKILL,
			voice = (prof == "Skinning") and "skin_train" or nil, -- only Skinning has a recorded clip
			profState = "train",
			isOptional = true,
		}
	end
	return TRAIN_ENTRIES[prof]
end

-- Rank within TRAIN_REMIND_GAP of the current tier cap and below the Grand Master cap.
function P.trainingDue(info)
	return info.learned and info.max > 0 and info.max < MAX_SKILL_CAP and info.rank >= (info.max - TRAIN_REMIND_GAP)
end

local function trainingSuggestion(ctx)
	local p = cfg()
	if not (p and p.training and baseOn()) then return nil end
	for _, prof in ipairs({ "Skinning", "Leatherworking" }) do
		local info = (prof == "Skinning") and st.skinning or st.leatherworking
		if P.trainingDue(info) then
			local id = "train_" .. prof .. "_" .. tostring(info.max) -- once per tier
			if optionalAllowed(id, ctx) then
				markShown(id)
				return trainEntry(prof)
			end
		end
	end
	return nil
end

-- ============ Leatherworking recipes (client-visible evidence only) ============
-- The trade-skill window is the only 3.3.5a source of recipe and reagent data, so recipes are cached whenever the
-- player opens it. Only recipes currently listed (expanded headers, active filters) are seen. Names and counts only.
local function scanTradeSkill()
	if not (GetTradeSkillLine and GetNumTradeSkills and GetTradeSkillInfo) then return end
	if GetTradeSkillLine() ~= CRAFT_PROF then return end
	local list = {}
	for i = 1, (GetNumTradeSkills() or 0) do
		local name, kind = GetTradeSkillInfo(i)
		if name and kind ~= "header" then
			local rec = { name = name, difficulty = kind, reagents = {} }
			local n = (GetTradeSkillNumReagents and GetTradeSkillNumReagents(i)) or 0
			for j = 1, n do
				local rn, _, need = GetTradeSkillReagentInfo(i, j)
				if rn then table.insert(rec.reagents, { name = rn, need = need or 1 }) end
			end
			table.insert(list, rec)
			if #list >= MAX_RECIPES then break end
		end
	end
	st.recipes = list
	st.recipesRank = st.leatherworking.rank
	local p = cfg()
	if p then p.recipeCache = list; p.recipeRank = st.recipesRank end
end

-- Owned counts come from the bags right now (not from the cache), so they cannot go stale.
function P.reagentStatus(rec)
	local out, ok = {}, true
	for _, r in ipairs(rec.reagents or {}) do
		local have = (GetItemCount and GetItemCount(r.name)) or 0
		table.insert(out, { name = r.name, need = r.need, have = have, missing = math.max(r.need - have, 0) })
		if have < r.need then ok = false end
	end
	return out, ok
end

-- Best recipe the player can make right now that can still raise skill (orange first, then yellow).
-- Difficulty colors change as skill rises. Past RECIPE_STALE_RANKS the cached colors are no longer evidence.
function P.recipesStale()
	local was, now = st.recipesRank, st.leatherworking.rank
	if not was or not now then return true end -- unknown scan rank: do not trust the colors
	return (now - was) >= RECIPE_STALE_RANKS
end

function P.pickRecipe()
	if P.recipesStale() then return nil end
	local best, bestRank, bestTotal
	for _, rec in ipairs(st.recipes or {}) do
		local rank = CRAFT_LEVELS[rec.difficulty]
		if rank and #(rec.reagents or {}) > 0 then
			local _, ok = P.reagentStatus(rec)
			if ok then
				local total = 0
				for _, r in ipairs(rec.reagents) do total = total + r.need end
				if (not best) or rank < bestRank or (rank == bestRank and total < bestTotal) then
					best, bestRank, bestTotal = rec, rank, total
				end
			end
		end
	end
	return best
end

local function craftSuggestion(ctx)
	local p = cfg()
	if not (p and p.crafting and baseOn() and st.leatherworking.learned and st.recipes) then return nil end
	local rec = P.pickRecipe()
	if not rec then return nil end
	local id = "craft_" .. rec.name
	if not optionalAllowed(id, ctx) then return nil end
	markShown(id)
	if not st.hintShown[rec.name] then
		st.hintShown[rec.name] = true
		msg("you can make " .. rec.name .. ": open your Leatherworking window, click " .. rec.name .. ", press Create.")
	end
	return {
		name = "Make " .. rec.name .. "!",
		key = nil,
		color = { 0.85, 0.65, 0.35 },
		icon = TEX_SKIN_SKILL,
		profState = "craft",
		isOptional = true,
		recipe = rec.name,
	}
end

function P.getSuggestion(ctx)
	local state, guid = P.evaluateTarget(ctx)
	st.lastState = state
	st.lastGuid = guid
	if ENTRIES[state] then
		st.lastOptionalId = nil
		return ENTRIES[state]
	end
	st.lastOptionalId = nil
	return trainingSuggestion(ctx) or craftSuggestion(ctx)
end

function P.getState()
	return st.lastState, st.lastGuid
end

function P.getInfo()
	return {
		skinning = st.skinning,
		leatherworking = st.leatherworking,
		hasKnife = st.hasKnife,
		credits = (cfg() and cfg().skinCredits) or 0,
		enabled = (cfg() and cfg().skinning) or false,
	}
end

-- ============ event handlers ============
local function onCombatLog(timestamp, subEvent, srcGUID, srcName, srcFlags, dstGUID)
	if not enabled() or not subEvent or not dstGUID then return end
	local myGuid = UnitGUID("player")
	if not myGuid then return end
	local petGuid = UnitExists("pet") and UnitGUID("pet") or nil
	local now = GetTime()

	if subEvent == "UNIT_DIED" then
		if st.damaged[dstGUID] and (now - st.damaged[dstGUID]) <= DAMAGE_TTL then
			st.recentKills[dstGUID] = now
		end
		return
	end

	if srcGUID and (srcGUID == myGuid or (petGuid and srcGUID == petGuid)) and dstGUID ~= myGuid and dstGUID ~= petGuid then
		if subEvent == "SWING_DAMAGE" or subEvent == "SPELL_DAMAGE" or subEvent == "RANGE_DAMAGE"
			or subEvent == "SPELL_PERIODIC_DAMAGE" or subEvent == "DAMAGE_SHIELD" then
			st.damaged[dstGUID] = now
		end
	end
end

local function onLootOpened()
	if not enabled() then return end
	local guid = UnitExists("target") and UnitIsDead("target") and UnitGUID("target") or nil
	if not guid then return end
	st.activeLootGuid = guid
	st.lootOpened[guid] = true
	local n = GetNumLootItems and GetNumLootItems() or 0
	st.activeLootRemaining = n
	if n > 0 then
		st.lootPending[guid] = true
		st.lootEmptied[guid] = nil
	else
		st.lootPending[guid] = nil
		st.lootEmptied[guid] = true
	end
end

local function onLootSlotCleared()
	if not st.activeLootGuid then return end
	if st.activeLootRemaining > 0 then
		st.activeLootRemaining = st.activeLootRemaining - 1
	end
end

local function onLootClosed()
	local guid = st.activeLootGuid or (UnitExists("target") and UnitIsDead("target") and UnitGUID("target") or nil)
	local remaining = st.activeLootRemaining or 0
	st.activeLootGuid = nil
	st.activeLootRemaining = 0
	if not guid then return end
	if remaining > 0 then
		st.lootPending[guid] = true
		st.lootEmptied[guid] = nil
	else
		st.lootPending[guid] = nil
		st.lootEmptied[guid] = true
	end
end

local function onSpellStart(unit, spellName)
	if not enabled() or unit ~= "player" or spellName ~= "Skinning" then return end
	local guid = UnitExists("target") and UnitIsDead("target") and UnitGUID("target") or nil
	st.castingSkinGuid = guid
	st.castingSkinAt = GetTime()
end

local function onSpellSucceeded(unit, spellName)
	if not enabled() or unit ~= "player" or spellName ~= "Skinning" then return end
	local guid = st.castingSkinGuid or (UnitExists("target") and UnitIsDead("target") and UnitGUID("target") or nil)
	st.castingSkinGuid = nil
	local now = GetTime()
	local creditKey = guid or ("skin_" .. tostring(math.floor(now * 10)))
	if guid then
		st.skinnedGuids[guid] = now
	end
	if st.creditedGuids[creditKey] then return end -- strictly once per completed skinning action
	st.creditedGuids[creditKey] = now

	local p = cfg()
	if p then
		p.skinCredits = (p.skinCredits or 0) + 1
	end
	if LoganReadsCoach and LoganReadsCoach.awardExternalCredit then
		LoganReadsCoach.awardExternalCredit("Skinning")
	end
end

local function onSpellStopped(unit, spellName)
	if unit == "player" and spellName == "Skinning" then
		st.castingSkinGuid = nil -- an interrupted skinning attempt must not leak onto the next target
	end
end

-- One credit per completed craft of a cached recipe the player chose and pressed Create for.
local function onCraftSucceeded(unit, spellName)
	local p = cfg()
	if unit ~= "player" or not spellName or not (p and p.crafting and baseOn()) then return end
	for _, rec in ipairs(st.recipes or {}) do
		if rec.name == spellName then
			p.craftCredits = (p.craftCredits or 0) + 1
			st.optional["craft_" .. spellName] = { hiddenUntil = GetTime() + OPTIONAL_GAP }
			if LoganReadsCoach and LoganReadsCoach.awardExternalCredit then
				LoganReadsCoach.awardExternalCredit("Crafting")
			end
			return
		end
	end
end

-- "Your skill in Leatherworking has increased to 75." (English client; other locales are not detected)
local function onSkillMessage(text)
	local p = cfg()
	if not (text and p) then return end
	local prof, value = string.match(text, "^Your skill in (.+) has increased to (%d+)%.?$")
	if prof and (prof == "Skinning" or prof == CRAFT_PROF) then
		p.skillUps = (p.skillUps or 0) + 1
		refreshProfessions()
	end
end

local function onUIError(errMsg)
	if not errMsg or not enabled() then return end
	local low = string.lower(errMsg)
	local guid = UnitExists("target") and UnitIsDead("target") and UnitGUID("target") or nil
	if string.find(low, "skinning knife", 1, true) then
		st.hasKnife = false
	elseif guid and (string.find(low, "requires skinning", 1, true) or string.find(low, "skill in skinning", 1, true)) then
		st.insufficientGuids[guid] = GetTime()
	end
end

-- ============ slash commands (/lr coach skin ...) ============
local function statusLine()
	refreshProfessions()
	refreshTools()
	local p = cfg()
	local sk = st.skinning
	local lw = st.leatherworking
	local skStr = sk.learned and (tostring(sk.rank) .. "/" .. tostring(sk.max)) or "not learned"
	local lwStr = lw.learned and (tostring(lw.rank) .. "/" .. tostring(lw.max)) or "not learned"
	local trainNote = ""
	if sk.learned and sk.max > 0 and sk.max < MAX_SKILL_CAP and sk.rank >= (sk.max - TRAIN_REMIND_GAP) then
		trainNote = " (visit a Skinning trainer soon!)"
	end
	return "skinning coach " .. ((p and p.skinning) and "ON" or "OFF")
		.. " | Skinning: " .. skStr .. trainNote
		.. " | Leatherworking: " .. lwStr
		.. " | Knife: " .. (st.hasKnife and "yes" or "MISSING")
		.. " | Credits: " .. tostring((p and p.skinCredits) or 0)
end

function P.command(arg)
	local p = cfg()
	if not p then
		msg("LoganReads is not loaded yet.")
		return
	end
	local word, sub = string.match(string.lower(arg or ""), "^(%S*)%s*(%S*)")
	arg = word or ""
	if arg == "train" or arg == "craft" then
		local key = (arg == "train") and "training" or "crafting"
		if sub == "on" then p[key] = true elseif sub == "off" then p[key] = false end
		if arg == "craft" and sub == "status" then
			local rec = P.pickRecipe()
			if rec then
				local parts = {}
				for _, r in ipairs(P.reagentStatus(rec)) do table.insert(parts, r.name .. " " .. r.have .. "/" .. r.need) end
				msg("can make now: " .. rec.name .. " (" .. table.concat(parts, ", ") .. ")")
			else
				msg("nothing to suggest (open your Leatherworking window once so recipes can be read; "
					.. #(st.recipes or {}) .. " recipes known).")
			end
			return
		end
		msg(arg .. " reminders " .. (p[key] and "ON" or "OFF") .. " (parent setting; /lr coach skin " .. arg .. " on|off)")
		if LoganReadsCoach and LoganReadsCoach.refresh then LoganReadsCoach.refresh() end
		return
	end
	if arg == "on" then
		p.skinning = true
		refreshProfessions()
		refreshTools()
		msg(statusLine())
	elseif arg == "off" then
		p.skinning = false
		clearTransientState()
		if LoganReadsCoach and LoganReadsCoach.refresh then LoganReadsCoach.refresh() end
		msg("skinning coach OFF.")
	elseif arg == "dismiss" then
		local guid = UnitExists("target") and UnitGUID("target") or st.lastGuid
		if guid then
			st.dismissedGuids[guid] = GetTime()
		end
		if st.lastOptionalId then -- also silence the current training/crafting prompt for a long while
			st.optional[st.lastOptionalId] = { hiddenUntil = GetTime() + OPTIONAL_GAP * 6 }
		end
		if LoganReadsCoach and LoganReadsCoach.refresh then LoganReadsCoach.refresh() end
		msg("dismissed current skinning prompt.")
	elseif arg == "reset" then
		p.skinCredits = 0
		p.craftCredits = 0
		p.skillUps = 0
		st.optional = {}
		clearTransientState()
		st.skinnedGuids = {}
		st.creditedGuids = {}
		if LoganReadsCoach and LoganReadsCoach.refresh then LoganReadsCoach.refresh() end
		msg("skinning credits and corpse state cleared.")
	elseif arg == "status" or arg == "" then
		msg(statusLine())
	else
		msg("usage: /lr coach skin on|off|status|dismiss|reset|train on|off|craft on|off|status")
	end
end

-- ============ event frame ============
local ev = CreateFrame("Frame", "LoganReadsProfEvents", UIParent)
local EVENTS = {
	"ADDON_LOADED", "PLAYER_ENTERING_WORLD", "ZONE_CHANGED_NEW_AREA",
	"SKILL_LINES_CHANGED", "SPELLS_CHANGED", "BAG_UPDATE", "PLAYER_EQUIPMENT_CHANGED",
	"PLAYER_REGEN_DISABLED", "COMBAT_LOG_EVENT_UNFILTERED",
	"LOOT_OPENED", "LOOT_SLOT_CLEARED", "LOOT_CLOSED",
	"UNIT_SPELLCAST_SENT", "UNIT_SPELLCAST_START", "UNIT_SPELLCAST_SUCCEEDED",
	"UI_ERROR_MESSAGE", "UNIT_SPELLCAST_INTERRUPTED", "UNIT_SPELLCAST_FAILED", "PLAYER_DEAD",
	"TRADE_SKILL_SHOW", "TRADE_SKILL_UPDATE", "CHAT_MSG_SKILL",
}

ev:SetScript("OnEvent", function(self, event, a1, a2, a3, a4, a5, a6)
	local ok, err = pcall(function()
		if event == "ADDON_LOADED" then
			if a1 ~= "LoganReads" then return end
			cfg()
		elseif event == "PLAYER_ENTERING_WORLD" then
			clearTransientState()
			refreshProfessions()
			refreshTools()
		elseif event == "ZONE_CHANGED_NEW_AREA" then
			clearTransientState()
		elseif event == "SKILL_LINES_CHANGED" or event == "SPELLS_CHANGED" then
			refreshProfessions()
		elseif event == "BAG_UPDATE" or event == "PLAYER_EQUIPMENT_CHANGED" then
			refreshTools()
		elseif event == "PLAYER_REGEN_DISABLED" then
			st.castingSkinGuid = nil
		elseif event == "COMBAT_LOG_EVENT_UNFILTERED" then
			onCombatLog(a1, a2, a3, a4, a5, a6)
		elseif event == "LOOT_OPENED" then
			onLootOpened()
		elseif event == "LOOT_SLOT_CLEARED" then
			onLootSlotCleared()
		elseif event == "LOOT_CLOSED" then
			onLootClosed()
		elseif event == "UNIT_SPELLCAST_SENT" or event == "UNIT_SPELLCAST_START" then
			onSpellStart(a1, a2)
		elseif event == "UNIT_SPELLCAST_SUCCEEDED" then
			onSpellSucceeded(a1, a2)
			onCraftSucceeded(a1, a2)
		elseif event == "UNIT_SPELLCAST_INTERRUPTED" or event == "UNIT_SPELLCAST_FAILED" then
			onSpellStopped(a1, a2)
		elseif event == "PLAYER_DEAD" then
			clearTransientState()
		elseif event == "TRADE_SKILL_SHOW" or event == "TRADE_SKILL_UPDATE" then
			scanTradeSkill()
		elseif event == "CHAT_MSG_SKILL" then
			onSkillMessage(a1)
		elseif event == "UI_ERROR_MESSAGE" then
			onUIError(a1)
		end
	end)
	if not ok then
		DEFAULT_CHAT_FRAME:AddMessage("LR prof: ERROR: " .. tostring(err))
	end
end)
for _, e in ipairs(EVENTS) do ev:RegisterEvent(e) end
