--!nonstrict
-- widget.luau - the bar menu bar for amancode22/global-menu
--
-- Renders the focused application's name plus one label per top-level
-- menu, the way a native macOS menu bar behaves. Clicking the app name
-- opens the application menu (About / window controls / Quit); clicking
-- a label opens (or switches, or closes) the shared popup panel, which
-- reads the selection from the plugin state channel.

-- entry chunks resolve require from the plugin root, not this folder
local AppMenu = require("./entries/appmenu.luau")
local Finder = require("./entries/finder.luau")
local Desktop = require("./entries/desktop.luau")
local MenuTree = require("./entries/menutree.luau")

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

-- The app name takes the highlight_color setting's role; the bar's pills
-- tint on hover only, so the highlight_style setting applies to the popup.
local ACCENT_ROLES = { primary = true, secondary = true, tertiary = true }

local function accentRole()
    local role = noctalia.getConfig("highlight_color")
    if ACCENT_ROLES[role] then return role end
    return "primary"
end

local function litFill(alpha)
    if noctalia.getConfig("highlight_style") == "solid" then return accentRole() end
    return accentRole() .. "/" .. alpha
end

local function litForeground()
    if noctalia.getConfig("highlight_style") == "solid" then return "on_" .. accentRole() end
    return accentRole()
end

-- reserved openMenu labels the popup panel understands
local APP_MENU = "__app__"
local OVERFLOW_MENU = "__overflow__"
local FINDER_MENU = "__finder__"
local LOGO_MENU = "__logo__"

-- bar pill under the pointer (its ui key) and its tint
local hoverKey = nil
local HOVER_FILL = "on_surface/0.12"

local data = nil        -- last published menu snapshot
local openMenu = nil    -- what the panel shows: a menu label or a reserved one

-- "Finder" mode: no window is activated (an empty workspace). Our own popup
-- also deactivates the app, but only while panelOpen is already set, so a
-- desktop edge with the popup closed is trusted at once. After the popup
-- closes the display is kept until the app's reactivation (or a fresh edge)
-- decides; PANEL_CLOSE_GRACE_MS is only a backstop for when none arrives,
-- e.g. Minimize from the popup with no other window to focus
local PANEL_CLOSE_GRACE_MS = 1000
local desktop = false
local panelClosedAt = 0
local finderShown = false

-- a close+reopen round in flight (switching the popup to a newly clicked
-- menu); if the reopen gets lost, update() tries once more
local pendingReopenSince = nil
local REOPEN_GRACE_MS = 800
local TICK_MS = 250
local wheelSequence = tonumber(noctalia.state.get("menuScrollSequence")) or 0

-- bar fitting: a bar widget has no width to read, so the strip is
-- budgeted from the output's logical width and the pills are measured
-- with conservative per-character estimates. Labels that would overflow
-- move under a » button instead of being cut off by the bar edge.
local PILL_PAD_H = 7        -- matches the pill padding below
-- space between pills; the menu_spacing widget setting, default 8
local function pillGap()
    local gap = tonumber(noctalia.getConfig("menu_spacing")) or 8
    return math.max(0, math.min(gap, 40))
end
local CHAR_NARROW = 7.4     -- average px per Latin character
local CHAR_WIDE = 13.0      -- CJK / fullwidth codepoints
local lastOverflowKey = nil

-- ---------------------------------------------------------------- helpers

local function indicatorMode()
    if noctalia.getConfig("show_app_name") == false then return "hidden" end
    local mode = noctalia.getConfig("app_indicator")
    if mode == "name" or mode == "both" or mode == "hidden" then return mode end
    return "icon"
end

local function appearanceOpts()
    local showWindow = noctalia.getConfig("show_fallback_window") == true
    local showSession = noctalia.getConfig("show_fallback_session") == true
    return { showWindow = showWindow, showSession = showSession }
end

local function publishAppearanceConfig()
    local opts = appearanceOpts()
    local cur = noctalia.state.get("appearanceConfig")
    if type(cur) ~= "table" or cur.showFallbackWindow ~= opts.showWindow or
            cur.showFallbackSession ~= opts.showSession then
        noctalia.state.set("appearanceConfig", {
            showFallbackWindow = opts.showWindow,
            showFallbackSession = opts.showSession,
        })
    end
end

local customGlyphs = {}
local function visibleMenus()
    customGlyphs = {}
    -- the decorative Finder menus stay even with "Available menus only" on
    local tree = finderShown and Finder.getMenus()
            or MenuTree.forApp(data, noctalia.state.get("features"),
                               noctalia.state.get("window"),
                               noctalia.getConfig("available_menus_only") == true,
                               appearanceOpts())
    tree = Desktop.compose(tree, finderShown and {} or data, finderShown)
    if tree == nil then return {} end
    if finderShown then
        local labels = {}
        for _, node in ipairs(tree) do
            labels[#labels + 1] = node.label
            customGlyphs[node.label] = Desktop.menuGlyph(node)
        end
        return labels
    end
    local labels = {}
    -- the app's own menu lives under the app-name pill; it stays a bar
    -- label only when that pill is hidden
    local mergeAppMenu = indicatorMode() ~= "hidden"
    for _, node in ipairs(tree) do
        if type(node) == "table" and node.separator ~= true and
                not (mergeAppMenu and AppMenu.isAppMenu(node, data)) then
            local label = AppMenu.displayLabel(node, data)
            if label ~= "" then
                table.insert(labels, label)
                customGlyphs[label] = Desktop.menuGlyph(node)
            end
        end
    end
    return labels
end

local function appName()
    if finderShown then return Desktop.name() end
    if data == nil then return nil end
    if data.appName ~= nil and data.appName ~= "" then return data.appName end
    if data.app ~= nil and data.app ~= "" then return data.app end
    if data.title ~= nil and data.title ~= "" then return data.title end
    return nil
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

-- icon_scale widget setting: the logo glyph or image relative to the default
-- glyph size, like the taskbar's Icon Scale. The bar's content scale is
-- applied by the shell on top of the logical px returned here
local LOGO_BASE_SIZE = 16   -- Noctalia's Style::baseGlyphSize
local function logoSize()
    local scale = math.max(0.1, math.min(2, tonumber(noctalia.getConfig("icon_scale")) or 1))
    return math.max(1, math.floor(LOGO_BASE_SIZE * scale + 0.5))
end

-- the logo_icon widget setting; an empty value hides the logo
local function logoIcon()
    local name = noctalia.getConfig("logo_icon")
    if name == nil then return "brand-apple-filled" end
    name = tostring(name)
    return name ~= "" and name or "menu-2"
end

-- the logo_image widget setting: a picture that replaces the glyph
local function logoImage()
    local path = noctalia.getConfig("logo_image")
    if path == nil or tostring(path) == "" then return nil end
    return tostring(path)
end

local function showAppName()
    return indicatorMode() ~= "hidden" and appName() ~= nil
end

local function indicatorSize()
    return math.max(12, math.min(32, math.floor(tonumber(noctalia.getConfig("app_icon_size")) or 16)))
end

-- Shell icon resolution respects desktop IDs and the active icon theme.
-- One-entry cache bounds memory and avoids a lookup on every hover render;
-- update() periodically re-checks so system icon theme changes propagate.
local ICON_REFRESH_MS = 2000
local cachedIconKey, cachedIconPath, cachedIconAt = nil, nil, 0
local function indicatorIcon(forceRefresh)
    if finderShown or not data or not data.app or data.app == "" then return nil end
    local key = tostring(data.app) .. ":" .. tostring(indicatorSize())
    local now = noctalia.nowMs()
    if forceRefresh or key ~= cachedIconKey or now - cachedIconAt >= ICON_REFRESH_MS then
        local ok, path = pcall(noctalia.appIconPath, tostring(data.app), indicatorSize())
        cachedIconKey = key
        cachedIconAt = now
        cachedIconPath = ok and type(path) == "string" and path ~= "" and path or nil
    end
    return cachedIconPath
end

local function windowButtons()
    if noctalia.getConfig("show_window_buttons") ~= true or finderShown or
            noctalia.state.get("desktop") == true or not data or data.windowId == nil or
            (data.app or "") == "" then return {} end
    local feats = noctalia.state.get("features") or {}
    local win = noctalia.state.get("window")
    if feats.toplevels ~= true or type(win) ~= "table" or win.minimized == true then return {} end
    local buttons = {}
    if noctalia.getConfig("window_button_maximize") ~= false then
        buttons[#buttons + 1] = { action = "maximize", glyph = win.maximized and "copy" or "square",
            label = win.maximized and "Restore" or "Maximize" }
    end
    if noctalia.getConfig("window_button_close") ~= false then
        buttons[#buttons + 1] = { action = "close", glyph = "x", label = "Close Window" }
    end
    return buttons
end

local controlSequence = 0
local function dispatchWindowButton(button, rendered)
    local live = noctalia.state.get("menu")
    if not live or not rendered or live.windowId ~= rendered.windowId or
            live.id ~= rendered.id or live.epoch ~= rendered.epoch or data ~= rendered or
            noctalia.state.get("finder") == true then return end
    local allowed = false
    for _, current in ipairs(windowButtons()) do
        if current.action == button.action and current.label == button.label then allowed = true end
    end
    if not allowed then return end
    local port = tonumber(noctalia.state.get("port"))
    local token = noctalia.state.get("token")
    if not port or type(token) ~= "string" or token == "" then return end
    controlSequence = controlSequence + 1
    local body = { cmd = "window", action = button.action, windowId = rendered.windowId,
        menuId = rendered.id, label = button.label,
        requestId = "bar-" .. tostring(noctalia.nowMs()) .. "-" .. tostring(controlSequence) }
    local function failed()
        noctalia.notifyError("Global Menu", button.label .. " could not be sent to the menu service.")
    end
    local accepted = noctalia.http({
        url = "http://127.0.0.1:" .. tostring(port) .. "/cmd", method = "POST",
        headers = { "Content-Type: application/json", "X-GlobalMenu-Token: " .. token },
        body = noctalia.json.encode(body),
    }, function(response) if not response or response.ok ~= true then failed() end end)
    if not accepted then failed() end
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

local function pillWidth(text, bold)
    return PILL_PAD_H * 2 + textWidth(text, bold)
end

-- the width the menu strip may occupy: an explicit bar_max_width wins;
-- otherwise half of this bar's output width in logical px
local function barBudget()
    if barWidget.isVertical() then return nil end
    local cfg = tonumber(noctalia.getConfig("bar_max_width")) or 0

    local logical = nil
    local outName = nil
    pcall(function() outName = barWidget.outputName() end)
    local outputs = nil
    pcall(function() outputs = noctalia.outputs() end)
    if type(outputs) == "table" then
        for _, output in ipairs(outputs) do
            if type(output) == "table" and output.width ~= nil and
                    (outName == nil or output.name == outName) then
                logical = tonumber(output.width) or 0
                break
            end
        end
    end
    if cfg > 0 then
        if logical ~= nil and logical > 0 then
            return math.min(cfg, math.max(120, math.floor(logical * 0.65)))
        end
        return cfg
    end
    if logical == nil or logical <= 0 then return 640 end
    return logical * 0.5
end

-- split the menus into labels that fit and labels that overflow
local function layoutLabels()
    local menus = visibleMenus()
    local budget = barBudget() or math.huge
    local cap = math.max(0, math.floor(tonumber(noctalia.getConfig("max_menus")) or 0))
    local used = 0
    if logoIcon() ~= nil or logoImage() ~= nil then
        used = PILL_PAD_H * 2 + logoSize() + pillGap()
    end
    if showAppName() and appName() ~= nil then
        local mode = indicatorMode()
        local width = PILL_PAD_H * 2
        if mode == "name" or mode == "both" then width = width + textWidth(appName(), true) end
        if mode == "icon" or mode == "both" then width = width + indicatorSize() end
        if mode == "both" then width = width + 5 end
        used = used + width + pillGap()
    end

    used = used + #windowButtons() * (2 * PILL_PAD_H + 14 + pillGap())
    local visible, overflow = {}, {}
    local total = used
    local function labelWidth(label)
        local iconWidth = customGlyphs[label] and noctalia.getConfig("show_menu_icons") ~= false and 18 or 0
        return pillWidth(label, false) + pillGap() + iconWidth
    end
    for _, label in ipairs(menus) do total = total + labelWidth(label) end
    local needsOverflow = total > budget or (cap > 0 and #menus > cap)
    if needsOverflow then used = used + 2 * PILL_PAD_H + 14 + pillGap() end
    for index, label in ipairs(menus) do
        local width = labelWidth(label)
        if (cap > 0 and #visible >= cap) or used + width > budget then
            for tail = index, #menus do overflow[#overflow + 1] = menus[tail] end
            break
        end
        used = used + width
        visible[#visible + 1] = label
    end
    return visible, overflow
end

-- The popup's height fits its rows, and the shell sizes it from the tree the
-- panel script rendered last. Opened straight away it would show the previous
-- menu's height and then animate to the new one, so the panel renders the
-- requested menu first (prepareMenu) and acknowledges (panelPrepared); only
-- then is the popup opened. Before the panel script has ever run there is no
-- one to answer, so the very first open goes ahead at once.
local PREPARE_TIMEOUT_MS = 200
local prepareSeq = 0
local pendingOpen = nil   -- { seq, since } while waiting for panelPrepared

local function toggleMenuPanel()
    noctalia.togglePanel(PANEL_ID)
end

local function openPrepared()
    if pendingOpen == nil then return end
    pendingOpen = nil
    if noctalia.state.get("panelOpen") ~= true then
        toggleMenuPanel()
        return
    end
    pendingReopenSince = noctalia.nowMs()
    noctalia.togglePanel(PANEL_ID)     -- close it where it stands...
    toggleMenuPanel()                   -- ...and reopen for the newly selected menu
end

-- point the popup at a menu and make sure it is open. When it is already
-- open, close and reopen it so the panel refreshes its content.
local function showMenu(label)
    openMenu = label
    noctalia.state.set("openMenu", label)
    if pendingReopenSince ~= nil then
        -- a reopen is still in flight; it will land showing this menu
        return
    end
    pendingOpen = { since = noctalia.nowMs() }
    if noctalia.state.get("panelReady") ~= true then
        openPrepared()
        return
    end
    -- unique across widget instances (one per bar) and widget rebuilds
    prepareSeq = prepareSeq + 1
    local ok, output = pcall(function() return barWidget.outputName() end)
    pendingOpen.token = tostring(ok and output or "") .. "-" ..
        tostring(noctalia.nowMs()) .. "-" .. tostring(prepareSeq)
    noctalia.state.set("prepareMenu", pendingOpen.token)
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
    local target = finderShown and FINDER_MENU or APP_MENU
    local panelOpen = noctalia.state.get("panelOpen") == true
    if panelOpen and openMenu == target then
        noctalia.togglePanel(PANEL_ID)          -- closes the popup
        return
    end
    showMenu(target)
end

-- returns true when the Finder state flipped; fresh = desktop just turned on
local function updateFinder(fresh)
    local was = finderShown
    if not desktop then
        finderShown = false
    elseif data ~= nil and (data.app == nil or data.app == "") then
        -- no focused window at all (its last window closed): no ambiguity
        finderShown = true
    elseif noctalia.state.get("panelOpen") ~= true and (fresh or
            noctalia.nowMs() - panelClosedAt >= PANEL_CLOSE_GRACE_MS) then
        finderShown = true
    end
    if was ~= finderShown then
        -- Invalidate pending popup preparation from the previous surface.
        pendingOpen = nil
        pendingReopenSince = nil
        noctalia.state.set("finder", finderShown)
    end
    return was ~= finderShown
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
    local logo = logoIcon()
    local logoImg = logoImage()
    if logo == nil and logoImg == nil and not showAppName() and #visibleMenus() == 0 and #windowButtons() == 0 then
        barWidget.setVisible(false)
        pendingReopenSince = nil
        pendingOpen = nil
        if openMenu ~= APP_MENU then
            openMenu = APP_MENU
            noctalia.state.set("openMenu", APP_MENU)
        end
        return
    end

    local container = barWidget.isVertical() and ui.column or ui.row
    local visible, overflow = layoutLabels()
    local children = {}

    -- a bar pill: hover tints its background like macOS; opening a menu
    -- changes nothing, so text keeps its normal color
    local function pill(key, onClick, tooltip, child, active, hoverMenu)
        return ui.row({
            key = key,
            gap = 0,
            align = "center",
            paddingH = PILL_PAD_H,
            radius = getRadius(6),
            fill = active and litFill("0.16")
                    or (hoverKey == key and HOVER_FILL or nil),
            onClick = onClick,
            onHover = function(state)
                if state == "true" then
                    hoverKey = key
                    if hoverMenu ~= nil then onMenuHover(hoverMenu) end
                elseif hoverKey == key then
                    hoverKey = nil
                else
                    return
                end
                render()
            end,
            tooltip = tooltip,
        }, { child })
    end

    local panelOpen = noctalia.state.get("panelOpen") == true

    if logo ~= nil or logoImg ~= nil then
        -- the system menu (About This PC), like the Apple menu on macOS;
        -- a custom image wins over the glyph
        local mark = logoImg ~= nil
                and ui.image({ path = logoImg, width = logoSize(), height = logoSize(),
                               fit = "contain" })
                or ui.glyph({ name = logo, size = logoSize(), color = "on_surface" })
        table.insert(children, pill("logo", function() onMenuClick(LOGO_MENU) end,
                "About This PC", mark))
    end

    if showAppName() then
        local tooltip = not finderShown and data ~= nil and data.title or nil
        if tooltip == nil or tooltip == "" then tooltip = name end
        local appActive = panelOpen and
                (openMenu == APP_MENU or openMenu == FINDER_MENU or
                 openMenu == "__about__")
        if noctalia.getConfig("app_indicator_tooltip") == false then tooltip = nil end
        local mode = indicatorMode()
        local marks = {}
        if mode == "icon" or mode == "both" then
            local path = indicatorIcon()
            marks[#marks + 1] = path and ui.image({ path = path, width = indicatorSize(),
                height = indicatorSize(), fit = "contain" }) or ui.glyph({
                name = finderShown and "folder" or "apps", size = indicatorSize(),
                color = appActive and litForeground() or accentRole() })
        end
        if mode == "name" or mode == "both" then
            marks[#marks + 1] = ui.label({ text = name, fontWeight = "bold",
                color = appActive and litForeground() or accentRole() })
        end
        local indicatorContainer = barWidget.isVertical()
                and ui.column({ gap = 2, align = "center" }, marks)
                or ui.row({ gap = 5, align = "center" }, marks)
        table.insert(children, pill("app-name", function() openOrToggle() end, tooltip,
                indicatorContainer,
                appActive, finderShown and FINDER_MENU or APP_MENU))
    end

    local function appendWindowButtons()
        local rendered = data
        for _, button in ipairs(windowButtons()) do
            local target = button
            table.insert(children, pill("window-" .. target.action,
                function() dispatchWindowButton(target, rendered) end, target.label,
                ui.glyph({ name = target.glyph, size = 14, color = "on_surface" })))
        end
    end
    local controlsBefore = noctalia.getConfig("window_buttons_position") == "before"
    if controlsBefore then appendWindowButtons() end

    for index, label in ipairs(visible) do
        local active = panelOpen and openMenu == label
        local key = "menu-" .. tostring(index) .. "-" .. label
        local color = active and litForeground() or "on_surface"
        local mark = ui.label({ text = label, color = color })
        if customGlyphs[label] and noctalia.getConfig("show_menu_icons") ~= false then
            local layout = barWidget.isVertical() and ui.column or ui.row
            mark = layout({ gap = 4, align = "center" }, {
                ui.glyph({ name = customGlyphs[label], size = 14, color = color }), mark })
        end
        table.insert(children, pill(key, function() onMenuClick(label) end, label, mark, active, label))
    end

    if #overflow > 0 then
        -- everything that did not fit stays reachable under »
        table.insert(children, pill("menu-more", function() onMenuClick(OVERFLOW_MENU) end,
                "More menus",
                ui.glyph({ name = "chevrons-right", size = 14, color = "on_surface/0.6" })))
    end

    if not controlsBefore then appendWindowButtons() end

    -- publish the overflowed labels for the panel's » surface
    local overflowKey = table.concat(overflow, "\n")
    if overflowKey ~= lastOverflowKey then
        lastOverflowKey = overflowKey
        noctalia.state.set("overflow", #overflow > 0 and overflow or nil)
    end

    barWidget.setVisible(true)
    barWidget.render(container({ gap = pillGap(), align = "center" }, children))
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
    end
    updateFinder()   -- an emptied focus (last window closed) means Finder
    if data ~= nil then
        -- A refreshed tree for the same window may remove its selected menu.
        if openMenu == nil or openMenu:sub(1, 2) ~= "__" then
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
    else
        panelClosedAt = noctalia.nowMs()
    end
    render()
end)

-- a plugin setting changed (the service bumps this): re-render with it
noctalia.state.watch("configRev", function(_value)
    cachedIconKey, cachedIconPath, cachedIconAt = nil, nil, 0
    publishAppearanceConfig()
    render()
end)

noctalia.state.watch("window", function(_value) render() end)
noctalia.state.watch("features", function(_value) render() end)

noctalia.state.watch("desktop", function(value)
    local now = value == true
    local fresh = now and not desktop
    desktop = now
    if updateFinder(fresh) then render() end
end)

-- the panel rendered the requested menu: open it now at its final height
noctalia.state.watch("panelPrepared", function(value)
    if pendingOpen ~= nil and pendingOpen.token ~= nil and value == pendingOpen.token then
        openPrepared()
    end
end)

-- self-healing for the close+reopen round: if the reopen request was lost
-- the popup would stay closed, so try exactly once more after a grace period
function update()
    if desktop ~= finderShown and updateFinder() then render() end
    -- Re-check resolved app icon periodically so icon theme changes propagate.
    if showAppName() and not finderShown and data ~= nil and (data.app or "") ~= "" then
        local mode = indicatorMode()
        if (mode == "icon" or mode == "both") and
                noctalia.nowMs() - cachedIconAt >= ICON_REFRESH_MS then
            local previous = cachedIconPath
            if indicatorIcon(true) ~= previous then render() end
        end
    end
    -- backstop for a lost panelPrepared: open anyway rather than never
    if pendingOpen ~= nil and noctalia.nowMs() - pendingOpen.since > PREPARE_TIMEOUT_MS then
        openPrepared()
    end
    if pendingReopenSince == nil then return end
    if appName() == nil and #visibleMenus() == 0 and
            logoIcon() == nil and logoImage() == nil then
        pendingReopenSince = nil
        return
    end
    if noctalia.state.get("panelOpen") == true then
        pendingReopenSince = nil
        return
    end
    if noctalia.nowMs() - pendingReopenSince > REOPEN_GRACE_MS then
        pendingReopenSince = nil
        toggleMenuPanel()
    end
end

noctalia.setUpdateInterval(TICK_MS)

-- state.watch only reports later changes, and the shell rebuilds this
-- widget on every settings change; start from what the service already
-- published so the bar does not go blank until the next focus change
data = noctalia.state.get("menu")
openMenu = noctalia.state.get("openMenu")
desktop = noctalia.state.get("desktop") == true
updateFinder(desktop)
publishAppearanceConfig()
noctalia.state.set("finder", finderShown)
render()
