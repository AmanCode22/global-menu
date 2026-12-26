--!nonstrict
-- widget.luau - the bar menu bar for amancode22/global-menu
--
-- Renders the focused application's name plus one label per top-level
-- menu, the way a native macOS menu bar behaves. Clicking the app name
-- opens the application menu (About / window controls / Quit); clicking
-- a label opens (or switches, or closes) the shared popup panel, which
-- reads the selection from the plugin state channel.

local PANEL_ID = "amancode22/global-menu:menu"

-- Corner radii follow the shell's roundness setting (shell.corner_radius_scale,
-- plugin API 26+); the raw pixel value is used if the setting cannot be read.
-- The scale is read once at the start of each render, not once per element, and
-- render() runs again whenever the config reloads, so changes still show up.
local radiusScale = nil

local function refreshRadiusScale()
    local ok, scale = pcall(noctalia.getSetting, "shell.corner_radius_scale")
    radiusScale = (ok and type(scale) == "number") and scale or false
end

local function getRadius(baseRadius)
    if radiusScale == nil then refreshRadiusScale() end
    if radiusScale then return math.floor(baseRadius * radiusScale) end
    return baseRadius
end

-- Highlight appearance comes from two plugin settings; the defaults ("primary",
-- "tint") reproduce the original faint primary tint.
local ACCENT_ROLES = { primary = true, secondary = true, tertiary = true }

local function accentRole()
    local role = noctalia.getConfig("highlight_color")
    if ACCENT_ROLES[role] then return role end
    return "primary"
end

local function isSolid()
    return noctalia.getConfig("highlight_style") == "solid"
end

-- Fill of a lit element: a faint tint (alpha is the tint strength) or the solid role.
local function litFill(alpha)
    local role = accentRole()
    if isSolid() then return role end
    return role .. "/" .. alpha
end

-- Text or glyph colour on a lit element.
local function litForeground()
    local role = accentRole()
    if isSolid() then return "on_" .. role end
    return role
end

-- reserved openMenu labels the popup panel understands
local APP_MENU = "__app__"
local OVERFLOW_MENU = "__overflow__"

local data = noctalia.state.get("menu")
local openMenu = nil    -- what the panel shows: a menu label or a reserved one

-- a close+reopen round in flight (re-anchoring the popup under a newly
-- clicked label); if the reopen gets lost, update() tries once more
local pendingReopenSince = nil
local REOPEN_GRACE_MS = 800
local TICK_MS = 250
local wheelSequence = tonumber(noctalia.state.get("menuScrollSequence")) or 0

-- bar fitting: a bar widget has no width to read, so the strip is
-- budgeted from the output's logical width and the pills are measured
-- with conservative per-character estimates. Labels that would overflow
-- move under a » button instead of being cut off by the bar edge.
local PILL_PAD_H = 7        -- matches the pill padding below
local PILL_GAP = 8          -- matches the row gap below
local CHAR_NARROW = 8.0     -- average px per Latin character
local CHAR_WIDE = 13.0      -- CJK / fullwidth codepoints
local lastOverflowKey = nil

-- ---------------------------------------------------------------- helpers

local function visibleMenus()
    if data == nil or data.tree == nil then return {} end
    local labels = {}
    for _, node in ipairs(data.tree) do
        if type(node) == "table" and node.separator ~= true and
                node.label ~= nil and node.label ~= "" then
            table.insert(labels, node.label)
        end
    end
    return labels
end

local function appName()
    if data == nil then return nil end
    if data.appName ~= nil and data.appName ~= "" then return data.appName end
    if data.app ~= nil and data.app ~= "" then return data.app end
    if data.title ~= nil and data.title ~= "" then return data.title end
    return nil
end

local function pillName()
    local name = appName() or ""
    if data and data.status == "Setting up" then return "Setting up global menu for " .. name .. "…" end
    return name
end

local function focusedWindowKey(menu)
    if type(menu) ~= "table" then return nil end
    if menu.windowId ~= nil then
        return "window:" .. tostring(menu.windowId)
    end
    local app = tostring(menu.app or "")
    local title = tostring(menu.title or "")
    if app == "" and title == "" then return nil end
    return app .. "\0" .. title
end

local function showAppName()
    if noctalia.getConfig("show_app_name") == false then return false end
    return appName() ~= nil
end

-- text width in logical px; utf8 codepoint aware (CJK reads wider), with
-- a plain byte-count fallback when utf8 is unavailable
local function textWidth(text, bold)
    local w = 0
    local counted = false
    if utf8 ~= nil and utf8.codes ~= nil then
        pcall(function()
            for _, code in utf8.codes(text or "") do
                if code >= 0x2E80 then
                    w = w + CHAR_WIDE
                else
                    w = w + CHAR_NARROW
                end
            end
            counted = true
        end)
    end
    if not counted then w = #(text or "") * CHAR_NARROW end
    if bold then w = w * 1.08 end
    return w
end

local function pillWidth(text, bold, font)
    return PILL_PAD_H * 2 + math.ceil(textWidth(text, bold) * font)
end

-- Noctalia clips the start/end sections at the center section. The widget
-- API exposes logical output size but not the post-layout slot rectangle.
-- Read the effective layout once per config change, never on every tick.
local placements = nil
local function readPlacements()
    local result = {}
    local ok, bars = pcall(noctalia.getSetting, "bar")
    if not ok or type(bars) ~= "table" then return result end
    local gotWidgets, widgets = pcall(noctalia.getSetting, "widget")
    if not gotWidgets or type(widgets) ~= "table" then widgets = {} end
    for _, bar in pairs(bars) do
        if type(bar) == "table" then
            for _, lane in ipairs({"start", "center", "end"}) do
                local members = bar[lane]
                if type(members) == "table" then
                    for _, id in ipairs(members) do
                        local widget = widgets[id] or {}
                        if (widget.type or id) == "amancode22/global-menu:menubar" then
                            table.insert(result, {bar=bar, widget=widget, lane=lane,
                                vertical=bar.position=="left" or bar.position=="right"})
                        end
                    end
                end
            end
        end
    end
    return result
end

local function sectionBudget(span, placement)
    local bar, widget, lane = placement.bar, placement.widget, placement.lane
    local margin = tonumber(bar.margin_ends) or 0
    local percent = tostring(bar.margin_ends):match("^(%d+)%%$")
    if percent then margin = span * tonumber(percent) / 100 end
    local inner = span - 2 * (margin + (tonumber(bar.padding) or 0))
    local scale = tonumber(bar.scale) or 1
    local spacing = tonumber(bar.widget_spacing) or 6
    -- A neighboring widget typically occupies at least an icon capsule.
    -- Reserve extra space for a centered clock or another text widget.
    local cell = (tonumber(bar.thickness) or 34) * scale + spacing
    local center = #(bar.center or {})
    local peers = #bar[lane] - 1
    local space = inner / 2
    if lane == "center" then
        space = math.min(space, inner - 2 * cell * math.max(#(bar.start or {}), #(bar["end"] or {})))
    elseif center > 0 then
        space = space - (center + 1) * cell / 2
    else
        local opposite = lane == "start" and "end" or "start"
        space = math.min(space, inner - cell * #(bar[opposite] or {}))
    end
    local padding = tonumber(widget.capsule_padding) or tonumber(bar.capsule_padding) or 6
    return space - peers * cell - 2 * padding * scale - spacing
end

local function barBudget()
    local vertical = barWidget.isVertical()
    local cfg = tonumber(noctalia.getConfig("bar_max_width")) or 0
    if placements == nil then placements = readPlacements() end
    local span = nil
    local outName = barWidget.outputName()
    local ok, outputs = pcall(noctalia.outputs)
    if ok and type(outputs) == "table" then
        for _, output in ipairs(outputs) do
            if type(output) == "table" and (outName == nil or output.name == outName) then
                span = tonumber(vertical and output.height or output.width)
                break
            end
        end
    end
    local available, scale, font = nil, 0, 0
    for _, placement in ipairs(placements) do
        if placement.vertical == vertical then
            local b, w = placement.bar, placement.widget
            scale = math.max(scale, (tonumber(b.scale) or 1) * (tonumber(w.scale) or 1))
            font = math.max(font, (tonumber(b.font_scale) or 1) * (tonumber(w.font_scale) or 1))
            if span and span > 0 then
                available = math.min(available or span, sectionBudget(span, placement))
            end
        end
    end
    -- On hosts without placement data leave room for both adjacent groups.
    local fallback = span and span > 0 and span / (vertical and 2 or 3) or 480
    return math.max(1, cfg > 0 and cfg or available or fallback),
        scale > 0 and scale or 1, font > 0 and font or 1
end

-- split the menus into labels that fit and labels that overflow
local lastGeometry = nil
local function geometry()
    local budget, scale, font = barBudget()
    return table.concat({ tostring(budget), tostring(scale), tostring(font),
        tostring(barWidget.outputName()), tostring(barWidget.isVertical()),
        tostring(noctalia.getConfig("max_menus")), tostring(showAppName()) }, "|")
end

local function layoutLabels()
    local menus = visibleMenus()
    local budget, scale, font = barBudget()
    local extentBudget = budget / scale
    local vertical = barWidget.isVertical()
    local cap = tonumber(noctalia.getConfig("max_menus")) or 0
    local arrow = vertical and 14 or 14 + 2 * PILL_PAD_H
    local room = extentBudget - arrow - PILL_GAP - 2 * PILL_PAD_H
    local line = math.ceil(20 * font)
    local fitsName = vertical and extentBudget >= line + PILL_GAP + arrow or (not vertical and room >= 1)
    local showName = showAppName() and (#menus == 0 or fitsName)
    local limit = math.max(1, #menus > 0 and room or extentBudget - 2 * PILL_PAD_H)
    local used = 0
    if showName then
        used = vertical and line or math.min(pillWidth(pillName(), true, font), limit + 2 * PILL_PAD_H)
    end
    local visible, overflow = {}, {}
    for index, label in ipairs(menus) do
        local extent = vertical and line or pillWidth(label, false, font)
        local nextSize = used + (used > 0 and PILL_GAP or 0) + extent
        local reserve = index < #menus and (arrow + PILL_GAP) or 0
        if #overflow > 0 or (cap > 0 and index > cap) or nextSize + reserve > extentBudget then
            table.insert(overflow, label)
        else
            used = nextSize
            table.insert(visible, label)
        end
    end
    return visible, overflow, limit, budget, used * scale, showName
end

-- point the popup at a menu and make sure it is open. When it is already
-- open we close it and reopen right away, so the shell re-anchors it under
-- the freshly clicked label instead of leaving it where it was standing
local function showMenu(label)
    if pendingReopenSince ~= nil then
        -- a reopen is still in flight; it will land showing this menu
        openMenu = label
        noctalia.state.set("openMenu", label)
        return
    end
    local panelOpen = noctalia.state.get("panelOpen") == true
    openMenu = label
    noctalia.state.set("openMenu", label)
    if not panelOpen then
        noctalia.togglePanel(PANEL_ID)
        return
    end
    pendingReopenSince = noctalia.nowMs()
    noctalia.togglePanel(PANEL_ID)     -- close it where it stands...
    noctalia.togglePanel(PANEL_ID)     -- ...and reopen anchored at this click
end

-- clicking a label: open the panel, switch its menu, or close it again
local function onMenuClick(label)
    local panelOpen = noctalia.state.get("panelOpen") == true
    if panelOpen and openMenu == label then
        noctalia.togglePanel(PANEL_ID)          -- closes the popup
        return
    end
    showMenu(label)
end

-- Like KDE's appmenu widget, moving across the top-level labels changes the
-- open menu without closing the popup. This also makes hover navigation work
-- while the panel is already open.
local function onMenuHover(label)
    if noctalia.getConfig("hover_navigation") == false or
            noctalia.state.get("panelOpen") ~= true or openMenu == label then
        return
    end
    openMenu = label
    pendingReopenSince = nil
    noctalia.state.set("openMenu", label)
end

-- clicking the app name behaves like macOS: it opens the application's
-- own menu (About, Minimize, Maximize, Resize, Quit), or closes the popup
-- when that menu is already showing
local function openOrToggle()
    local panelOpen = noctalia.state.get("panelOpen") == true
    if panelOpen and openMenu == APP_MENU then
        noctalia.togglePanel(PANEL_ID)          -- closes the popup
        return
    end
    showMenu(APP_MENU)
end

function onClick()
    openOrToggle()
end

-- Let the bar widget's wheel move through the open menu just like its Up/Down
-- keys. The panel owns selection and reveals each newly selected row.
function onScroll(axis, steps, _startsGesture)
    if (axis ~= "vertical" and axis ~= "horizontal") or
            noctalia.state.get("panelOpen") ~= true then
        return
    end
    local count = math.floor(tonumber(steps) or 0)
    if count == 0 then return end
    local publishedSequence =
            tonumber(noctalia.state.get("menuScrollSequence")) or 0
    wheelSequence = math.max(wheelSequence, publishedSequence) + 1
    noctalia.state.set("menuScrollSequence", wheelSequence)
    noctalia.state.set("menuScroll", {
        sequence = wheelSequence,
        steps = count,
    })
end

-- ----------------------------------------------------------------- render

local function render()
    refreshRadiusScale()
    local name = appName()
    if data == nil or (name == nil and #visibleMenus() == 0) then
        barWidget.setVisible(false)
        pendingReopenSince = nil
        if openMenu ~= APP_MENU then
            openMenu = APP_MENU
            noctalia.state.set("openMenu", APP_MENU)
        end
        return
    end

    local container = barWidget.isVertical() and ui.column or ui.row
    local panelOpen = noctalia.state.get("panelOpen") == true
    lastGeometry = geometry()
    local visible, overflow, limit, budget, used, showName = layoutLabels()
    if panelOpen and openMenu == OVERFLOW_MENU and #overflow == 0 then
        local active = noctalia.state.get("overflow")
        if active and active.output == (barWidget.outputName() or "") then
            openMenu = APP_MENU
            noctalia.state.set("openMenu", APP_MENU)
        end
    end
    local output = barWidget.outputName() or ""
    local snapshot = { id = data.id, count = #visible, total = #overflow, output = output }
    local function publishOverflow()
        noctalia.state.set("overflow", snapshot)
    end
    local children = {}

    if showName then
        local tooltip = (data.title or name or "") .. " · " .. (data.source or "none")
        if tooltip == nil or tooltip == "" then tooltip = name end
        -- The app name lights up while its own menu (or the About view) is open.
        local appActive = panelOpen and
                (openMenu == APP_MENU or openMenu == "__about__")
        table.insert(children, ui.row({
            key = "app-name",
            gap = 0,
            align = "center",
            paddingH = PILL_PAD_H,
            radius = getRadius(6),
            fill = appActive and litFill("0.16") or nil,
            onClick = function() openOrToggle() end,
            onHover = function(state)
                if state == "true" then onMenuHover(APP_MENU) end
            end,
            tooltip = tooltip,
        }, {
            ui.label({
                text = pillName(), maxLines = 1, maxWidth = limit,
                fontWeight = "bold",
                color = appActive and litForeground() or accentRole(),
            }),
        }))
    end

    for index, label in ipairs(visible) do
        -- the menu whose popup is open gets its own lit pill, so the bar
        -- always shows which dropdown belongs to which label
        local active = panelOpen and openMenu == label
        table.insert(children, ui.row({
            key = "menu-" .. tostring(index) .. "-" .. label,
            gap = 0,
            align = "center",
            paddingH = PILL_PAD_H,
            radius = getRadius(6),
            fill = active and litFill("0.16") or nil,
            onClick = function() onMenuClick(label) end,
            onHover = function(state)
                if state == "true" then onMenuHover(label) end
            end,
            tooltip = label,
        }, {
            ui.label({ text = label,
                       color = active and litForeground() or nil }),
        }))
    end

    if #overflow > 0 then
        -- everything that did not fit stays reachable under »
        local moreActive = panelOpen and openMenu == OVERFLOW_MENU
        table.insert(children, ui.row({
            key = "menu-more",
            gap = 0,
            align = "center",
            paddingH = PILL_PAD_H,
            radius = getRadius(6),
            fill = moreActive and litFill("0.16") or nil,
            onClick = function()
                if data and snapshot.id == data.id then
                    publishOverflow()
                    onMenuClick(OVERFLOW_MENU)
                end
            end,
            tooltip = "More menus",
        }, {
            ui.glyph({
                name = "chevrons-right", size = 14,
                color = moreActive and litForeground() or "on_surface/0.6",
            }),
        }))
    end

    local overflowKey = tostring(data.id) .. "|" .. lastGeometry .. "|" .. tostring(#visible)
    if overflowKey ~= lastOverflowKey then
        lastOverflowKey = overflowKey
        local active = noctalia.state.get("overflow")
        if not panelOpen or openMenu ~= OVERFLOW_MENU or not active or active.output == output then
            publishOverflow()
        end
        if noctalia.state.get("menuDebug") then
            noctalia.state.set("layoutDebug", {cmd="layout", budget=budget, used=used,
                visible=#visible, overflow=#overflow, vertical=barWidget.isVertical()})
        end
    end

    barWidget.setVisible(true)
    barWidget.render(container({ gap = PILL_GAP, align = "center" }, children))
end

-- ------------------------------------------------------------- wiring

noctalia.state.watch("menu", function(value)
    local previousWindow = focusedWindowKey(data)
    local nextWindow = focusedWindowKey(value)
    data = value
    if previousWindow ~= nextWindow then
        -- A selection belongs to the window that created it. Do not carry it
        -- into another window, even if both applications have a menu named File.
        pendingReopenSince = nil
        if openMenu ~= APP_MENU then
            openMenu = APP_MENU
            noctalia.state.set("openMenu", APP_MENU)
        end
    elseif data ~= nil then
        -- A refreshed tree for the same window may remove its selected menu.
        if openMenu ~= APP_MENU and openMenu ~= OVERFLOW_MENU and
                openMenu ~= "__about__" then
            local known = false
            for _, label in ipairs(visibleMenus()) do
                if label == openMenu then
                    known = true
                    break
                end
            end
            if not known then
                openMenu = APP_MENU
                noctalia.state.set("openMenu", APP_MENU)
            end
        end
    end
    render()
end)

noctalia.state.watch("openMenu", function(value)
    if value ~= nil then openMenu = value end
    -- re-render so the lit pill follows what the popup now shows
    render()
end)

-- opening/closing the popup lights or dims the active label's pill; the
-- open event also settles a close+reopen round
noctalia.state.watch("panelOpen", function(value)
    if value == true then
        pendingReopenSince = nil
    end
    render()
end)

-- self-healing for the close+reopen round: if the reopen request was lost
-- the popup would stay closed, so try exactly once more after a grace period
function onConfigChanged()
    placements = nil
    lastOverflowKey = nil
    render()
end

noctalia.state.watch("menuDebug", function()
    lastOverflowKey = nil
    render()
end)

function update()
    if data and lastGeometry ~= geometry() then render() end
    if pendingReopenSince == nil then return end
    if data == nil or (appName() == nil and #visibleMenus() == 0) then
        pendingReopenSince = nil
        return
    end
    if noctalia.state.get("panelOpen") == true then
        pendingReopenSince = nil
        return
    end
    if noctalia.nowMs() - pendingReopenSince > REOPEN_GRACE_MS then
        pendingReopenSince = nil
        noctalia.togglePanel(PANEL_ID)
    end
end

noctalia.setUpdateInterval(TICK_MS)

render()
