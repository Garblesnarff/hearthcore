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
}

local function cfg()
	if not LoganReadsPC then return nil end
	LoganReadsPC.coach = LoganReadsPC.coach or {}
	local c = LoganReadsPC.coach
	c.prof = c.prof or {}
	local p = c.prof
	if p.skinning == nil then p.skinning = false end -- parent-controlled opt-in
	p.skinCredits = p.skinCredits or 0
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

function P.getSuggestion(ctx)
	local state, guid = P.evaluateTarget(ctx)
	st.lastState = state
	st.lastGuid = guid
	return ENTRIES[state]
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
	arg = string.lower(arg or "")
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
		if LoganReadsCoach and LoganReadsCoach.refresh then LoganReadsCoach.refresh() end
		msg("dismissed current skinning prompt.")
	elseif arg == "reset" then
		p.skinCredits = 0
		clearTransientState()
		st.skinnedGuids = {}
		st.creditedGuids = {}
		if LoganReadsCoach and LoganReadsCoach.refresh then LoganReadsCoach.refresh() end
		msg("skinning credits and corpse state cleared.")
	elseif arg == "status" or arg == "" then
		msg(statusLine())
	else
		msg("usage: /lr coach skin on|off|status|dismiss|reset")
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
	"UI_ERROR_MESSAGE",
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
		elseif event == "UI_ERROR_MESSAGE" then
			onUIError(a1)
		end
	end)
	if not ok then
		DEFAULT_CHAT_FRAME:AddMessage("LR prof: ERROR: " .. tostring(err))
	end
end)
for _, e in ipairs(EVENTS) do ev:RegisterEvent(e) end
