-- HearthguardOrders: 2-way WoW 3.3.5a guild crafting work orders addon.
-- Talks directly to the Hearthcore server over LANG_ADDON whispers (prefix "HGOrders"),
-- reading and updating acore_characters.companion_work_orders in real time.

local PREFIX = "HGOrders"
-- The bots collect only mail with exactly this subject (WORK_ORDER_SUBJECT in CompanionMail.cpp). Do not add the number.
local MAIL_SUBJECT = "Guild work order"
local ROWS_VISIBLE = 9
local ROW_HEIGHT = 44

HearthguardOrdersDB = HearthguardOrdersDB or {}

local orders = {}
local incoming = nil
local activeFilter = "ALL" -- "ALL", "MINE", "OPEN"
local scrollOffset = 0
local mainFrame, statusText, toggleBtn
local rowFrames = {}

local function PlayerName()
    return UnitName("player") or ""
end

local function SendServer(payload)
    local me = PlayerName()
    if me == "" then return end
    SendAddonMessage(PREFIX, payload, "WHISPER", me)
end

local function RequestList()
    if statusText then
        statusText:SetText("|cff88ccffRefreshing work orders...|r")
    end
    SendServer("LIST")
end

local function FilteredOrders()
    local me = string.lower(PlayerName())
    local out = {}
    for _, o in ipairs(orders) do
        if activeFilter == "ALL" then
            table.insert(out, o)
        elseif activeFilter == "MINE" then
            if o.status == "claimed" and string.lower(o.crafter or "") == me then
                table.insert(out, o)
            end
        elseif activeFilter == "OPEN" then
            if o.status == "open" then
                table.insert(out, o)
            end
        end
    end
    return out
end

local function SelectTradeSkillForOrder(o)
    if not TradeSkillFrame or not TradeSkillFrame:IsShown() then
        DEFAULT_CHAT_FRAME:AddMessage("|cff33ff99[HGOrders]|r Open your profession window first, then click Craft.")
        return
    end
    local num = GetNumTradeSkills() or 0
    local targetEntry = tonumber(o.itemEntry) or 0
    local targetName = GetItemInfo(targetEntry)
    for i = 1, num do
        local name, skillType = GetTradeSkillInfo(i)
        if skillType ~= "header" then
            local link = GetTradeSkillItemLink(i)
            local matched = false
            if link and targetEntry > 0 then
                local id = tonumber(string.match(link, "item:(%d+)"))
                if id == targetEntry then
                    matched = true
                end
            end
            if not matched and targetName and name and string.lower(name) == string.lower(targetName) then
                matched = true
            end
            if matched then
                TradeSkillFrame_SetSelection(i)
                if TradeSkillFrame_Update then
                    TradeSkillFrame_Update()
                end
                DEFAULT_CHAT_FRAME:AddMessage("|cff33ff99[HGOrders]|r Selected recipe: " .. (link or name or tostring(targetEntry)))
                return
            end
        end
    end
    DEFAULT_CHAT_FRAME:AddMessage("|cffffcc00[HGOrders]|r Recipe not found in the currently open profession window.")
end

local function PrefillMailForOrder(o)
    if not MailFrame or not MailFrame:IsShown() then
        DEFAULT_CHAT_FRAME:AddMessage("|cff33ff99[HGOrders]|r Open a mailbox first, then click Mail to pre-fill " .. (o.requester or "requester") .. ".")
        return
    end
    if MailFrameTab_OnClick then
        MailFrameTab_OnClick(nil, 2)
    end
    if SendMailNameEditBox then
        SendMailNameEditBox:SetText(o.requester or "")
    end
    if SendMailSubjectEditBox then
        SendMailSubjectEditBox:SetText(MAIL_SUBJECT)
    end
    DEFAULT_CHAT_FRAME:AddMessage("|cff33ff99[HGOrders]|r Pre-filled mail to |cffffffff" .. (o.requester or "?") .. "|r for order #" .. tostring(o.id) .. ". Drop item in & click Send, then click Done!")
end

local function RefreshUI()
    if not mainFrame or not mainFrame:IsShown() then return end
    local list = FilteredOrders()
    local total = #list
    local maxOffset = math.max(0, total - ROWS_VISIBLE)
    if scrollOffset > maxOffset then scrollOffset = maxOffset end
    if scrollOffset < 0 then scrollOffset = 0 end

    local me = string.lower(PlayerName())
    for idx = 1, ROWS_VISIBLE do
        local rf = rowFrames[idx]
        local o = list[idx + scrollOffset]
        if o then
            rf.order = o
            local itemName, itemLink = GetItemInfo(o.itemEntry)
            local display = itemLink or ("|cff1eff00[Item #" .. tostring(o.itemEntry) .. "]|r")
            rf.title:SetText(string.format("|cffaaaaaa#%d|r %s |cffffffffx%d|r", o.id, display, o.qty))

            local badge
            if o.status == "open" then
                badge = "|cff44ff44OPEN|r"
            elseif string.lower(o.crafter or "") == me then
                badge = "|cffffd200YOURS|r"
            else
                badge = "|cffaaaaaaCLAIMED: " .. (o.crafter or "?") .. "|r"
            end
            local storyShort = o.story or ""
            if string.len(storyShort) > 46 then
                storyShort = string.sub(storyShort, 1, 43) .. "..."
            end
            rf.sub:SetText(string.format("For |cffffffff%s|r  [%s]  |cff999999%s|r", o.requester or "?", badge, storyShort))

            if o.status == "open" then
                rf.claimBtn:SetText("Claim")
                rf.claimBtn:Enable()
            elseif string.lower(o.crafter or "") == me then
                rf.claimBtn:SetText("Drop")
                rf.claimBtn:Enable()
            else
                rf.claimBtn:SetText("Taken")
                rf.claimBtn:Disable()
            end
            if o.status == "open" or string.lower(o.crafter or "") == me then
                rf.doneBtn:Enable()
            else
                rf.doneBtn:Disable()
            end
            rf:Show()
        else
            rf.order = nil
            rf:Hide()
        end
    end

    if statusText then
        statusText:SetText(string.format("Showing %d of %d orders  (Filter: %s)  —  Scroll wheel to browse", total, #orders, activeFilter))
    end
end

local function CreateRow(parent, idx)
    local rf = CreateFrame("Frame", nil, parent)
    rf:SetSize(560, ROW_HEIGHT)
    rf:SetPoint("TOPLEFT", parent, "TOPLEFT", 14, -64 - (idx - 1) * (ROW_HEIGHT + 2))

    local bg = rf:CreateTexture(nil, "BACKGROUND")
    bg:SetAllPoints(rf)
    if (idx % 2) == 0 then
        bg:SetTexture(0.12, 0.14, 0.18, 0.55)
    else
        bg:SetTexture(0.08, 0.09, 0.12, 0.55)
    end

    -- Hoverable item area for tooltip
    local hit = CreateFrame("Button", nil, rf)
    hit:SetPoint("TOPLEFT", rf, "TOPLEFT", 4, -2)
    hit:SetSize(330, ROW_HEIGHT - 4)
    hit:SetScript("OnEnter", function()
        if rf.order and rf.order.itemEntry then
            GameTooltip:SetOwner(hit, "ANCHOR_RIGHT")
            GameTooltip:SetHyperlink("item:" .. tostring(rf.order.itemEntry))
            GameTooltip:Show()
        end
    end)
    hit:SetScript("OnLeave", function() GameTooltip:Hide() end)

    rf.title = rf:CreateFontString(nil, "OVERLAY", "GameFontNormal")
    rf.title:SetPoint("TOPLEFT", rf, "TOPLEFT", 6, -5)
    rf.title:SetWidth(330)
    rf.title:SetJustifyH("LEFT")

    rf.sub = rf:CreateFontString(nil, "OVERLAY", "GameFontHighlightSmall")
    rf.sub:SetPoint("TOPLEFT", rf, "TOPLEFT", 6, -24)
    rf.sub:SetWidth(330)
    rf.sub:SetJustifyH("LEFT")

    local function MakeBtn(label, xOff, w, onClick)
        local b = CreateFrame("Button", nil, rf, "UIPanelButtonTemplate")
        b:SetSize(w, 22)
        b:SetPoint("RIGHT", rf, "RIGHT", xOff, 0)
        b:SetText(label)
        b:SetScript("OnClick", onClick)
        return b
    end

    rf.doneBtn = MakeBtn("Done", -4, 48, function()
        if rf.order then SendServer("DONE|" .. tostring(rf.order.id)) end
    end)
    rf.mailBtn = MakeBtn("Mail", -56, 44, function()
        if rf.order then PrefillMailForOrder(rf.order) end
    end)
    rf.craftBtn = MakeBtn("Craft", -104, 48, function()
        if rf.order then SelectTradeSkillForOrder(rf.order) end
    end)
    rf.claimBtn = MakeBtn("Claim", -156, 54, function()
        if not rf.order then return end
        local me = string.lower(PlayerName())
        if rf.order.status == "open" then
            SendServer("CLAIM|" .. tostring(rf.order.id))
        elseif string.lower(rf.order.crafter or "") == me then
            SendServer("UNCLAIM|" .. tostring(rf.order.id))
        end
    end)

    rf:Hide()
    return rf
end

local function BuildMainFrame()
    if mainFrame then return end
    mainFrame = CreateFrame("Frame", "HearthguardOrdersFrame", UIParent)
    mainFrame:SetSize(590, 510)
    mainFrame:SetPoint("CENTER")
    mainFrame:SetBackdrop({
        bgFile = "Interface\\DialogFrame\\UI-DialogBox-Background",
        edgeFile = "Interface\\DialogFrame\\UI-DialogBox-Border",
        tile = true, tileSize = 32, edgeSize = 24,
        insets = { left = 6, right = 6, top = 6, bottom = 6 },
    })
    mainFrame:SetMovable(true)
    mainFrame:EnableMouse(true)
    mainFrame:EnableMouseWheel(true)
    mainFrame:RegisterForDrag("LeftButton")
    mainFrame:SetScript("OnDragStart", function(self) self:StartMoving() end)
    mainFrame:SetScript("OnDragStop", function(self) self:StopMovingOrSizing() end)
    mainFrame:SetScript("OnMouseWheel", function(_, delta)
        scrollOffset = scrollOffset - delta
        RefreshUI()
    end)
    tinsert(UISpecialFrames, "HearthguardOrdersFrame")

    local header = mainFrame:CreateFontString(nil, "OVERLAY", "GameFontNormalLarge")
    header:SetPoint("TOPLEFT", mainFrame, "TOPLEFT", 16, -14)
    header:SetText("|cffffd200Hearthguard Work Orders|r")

    local closeBtn = CreateFrame("Button", nil, mainFrame, "UIPanelCloseButton")
    closeBtn:SetPoint("TOPRIGHT", mainFrame, "TOPRIGHT", -4, -4)

    local function FilterBtn(label, key, x)
        local b = CreateFrame("Button", nil, mainFrame, "UIPanelButtonTemplate")
        b:SetSize(74, 22)
        b:SetPoint("TOPLEFT", mainFrame, "TOPLEFT", x, -38)
        b:SetText(label)
        b:SetScript("OnClick", function()
            activeFilter = key
            scrollOffset = 0
            RefreshUI()
        end)
        return b
    end
    FilterBtn("All", "ALL", 14)
    FilterBtn("My Claims", "MINE", 92)
    FilterBtn("Open", "OPEN", 170)

    local refBtn = CreateFrame("Button", nil, mainFrame, "UIPanelButtonTemplate")
    refBtn:SetSize(80, 22)
    refBtn:SetPoint("TOPRIGHT", mainFrame, "TOPRIGHT", -16, -38)
    refBtn:SetText("Refresh")
    refBtn:SetScript("OnClick", RequestList)

    for i = 1, ROWS_VISIBLE do
        rowFrames[i] = CreateRow(mainFrame, i)
    end

    statusText = mainFrame:CreateFontString(nil, "OVERLAY", "GameFontHighlightSmall")
    statusText:SetPoint("BOTTOMLEFT", mainFrame, "BOTTOMLEFT", 16, 14)
    statusText:SetText("Click Refresh to load guild work orders.")

    mainFrame:Hide()
end

local function BuildToggleButton()
    if toggleBtn then return end
    toggleBtn = CreateFrame("Button", "HearthguardOrdersToggleBtn", UIParent, "UIPanelButtonTemplate")
    toggleBtn:SetSize(82, 22)
    if HearthguardOrdersDB.btnPoint then
        toggleBtn:SetPoint(unpack(HearthguardOrdersDB.btnPoint))
    else
        toggleBtn:SetPoint("TOPRIGHT", Minimap, "BOTTOMRIGHT", 0, -4)
    end
    toggleBtn:SetText("HG Orders")
    toggleBtn:SetMovable(true)
    toggleBtn:EnableMouse(true)
    toggleBtn:RegisterForDrag("LeftButton")
    toggleBtn:SetScript("OnDragStart", function(self) self:StartMoving() end)
    toggleBtn:SetScript("OnDragStop", function(self)
        self:StopMovingOrSizing()
        local p, _, rp, x, y = self:GetPoint()
        HearthguardOrdersDB.btnPoint = { p, "UIParent", rp, x, y }
    end)
    toggleBtn:SetScript("OnClick", function()
        BuildMainFrame()
        if mainFrame:IsShown() then
            mainFrame:Hide()
        else
            mainFrame:Show()
            RequestList()
        end
    end)
end

local function SplitPipe(msg)
    local parts = {}
    local start = 1
    while true do
        local pos = string.find(msg, "|", start, true)
        if not pos then
            table.insert(parts, string.sub(msg, start))
            break
        end
        table.insert(parts, string.sub(msg, start, pos - 1))
        start = pos + 1
    end
    return parts
end

local evtFrame = CreateFrame("Frame")
evtFrame:RegisterEvent("PLAYER_LOGIN")
evtFrame:RegisterEvent("CHAT_MSG_ADDON")
evtFrame:RegisterEvent("GET_ITEM_INFO_RECEIVED")
evtFrame:SetScript("OnEvent", function(_, event, arg1, arg2)
    if event == "PLAYER_LOGIN" then
        BuildToggleButton()
    elseif event == "GET_ITEM_INFO_RECEIVED" then
        RefreshUI()
    elseif event == "CHAT_MSG_ADDON" and arg1 == PREFIX and type(arg2) == "string" then
        local f = SplitPipe(arg2)
        local kind = f[1]
        if kind == "BEGIN" then
            incoming = {}
        elseif kind == "ROW" and incoming then
            table.insert(incoming, {
                id = tonumber(f[2]) or 0,
                status = f[3] or "open",
                itemEntry = tonumber(f[4]) or 0,
                qty = tonumber(f[5]) or 1,
                requester = f[6] or "",
                crafter = f[7] or "",
                story = f[8] or "",
            })
        elseif kind == "END" and incoming then
            orders = incoming
            incoming = nil
            RefreshUI()
        elseif kind == "ACK" then
            local op, oid, ok, reason = f[2] or "", f[3] or "", f[4] or "", f[5] or ""
            if ok == "ok" then
                DEFAULT_CHAT_FRAME:AddMessage("|cff33ff99[HGOrders]|r Order #" .. oid .. " -> " .. reason .. " (synced with dashboard).")
            else
                DEFAULT_CHAT_FRAME:AddMessage("|cffff5555[HGOrders]|r " .. op .. " #" .. oid .. " failed: " .. reason)
            end
        end
    end
end)

SLASH_HEARTHGUARDORDERS1 = "/orders"
SLASH_HEARTHGUARDORDERS2 = "/hgo"
SlashCmdList["HEARTHGUARDORDERS"] = function()
    BuildMainFrame()
    if mainFrame:IsShown() then
        mainFrame:Hide()
    else
        mainFrame:Show()
        RequestList()
    end
end
