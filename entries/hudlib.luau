--!nonstrict
-- hudlib.luau - shared by the two HUD launcher providers (hud.luau and
-- menu-hud.luau): reads the focused application's menu tree from the
-- "menu" state key, flattens and searches it, formats result rows and
-- sends activations to the daemon.
--
-- Labels arrive without mnemonic markers and accelerators arrive
-- formatted (accelLabel), so the HUD and the panel always agree.

local M = {}
local SessionMenu = require("./sessionmenu.luau")

M.SEP = " › "
local MAX_RESULTS = 200
local ACTION = "\1action:"

local function postCommand(body)
    local port = tonumber(noctalia.state.get("port"))
    if port == nil then return end
    noctalia.http({
        url = "http://127.0.0.1:" .. tostring(port) .. "/cmd",
        method = "POST",
        headers = {
            "Content-Type: application/json",
            "X-GlobalMenu-Token: " .. tostring(noctalia.state.get("token") or ""),
        },
        body = noctalia.json.encode(body),
    }, function() end)
end

local function trim(text)
    local s = tostring(text or "")
    local len = #s
    if len == 0 then return s end
    local first, last = s:byte(1), s:byte(len)
    if first > 32 and last > 32 then return s end
    return (s:match("^%s*(.-)%s*$"))
end

function M.label(node)
    return trim(node.label)
end

-- a node the HUD can show: not a separator, not disabled, has a label
-- or children. Callers walking a tree should pass menu.source once so we
-- do not clone the entire menu snapshot from host state per node.
function M.usable(node, source)
    if source == nil then
        local menu = noctalia.state.get("menu")
        source = menu and menu.source or ""
    end
    return type(node) == "table" and node.separator ~= true and
            node.enabled ~= false and not SessionMenu.isFallbackPower(node.key, source)
end

function M.hasChildren(node)
    return type(node.children) == "table" and #node.children > 0
end

-- every enabled leaf below nodes, in menu order (avoids per-node table.clone
-- and precomputes lowercase search strings once outside per-keystroke scoring)
local function flatten(nodes, path, out, source)
    for _, node in ipairs(nodes or {}) do
        if M.usable(node, source) then
            local label = M.label(node)
            if M.hasChildren(node) then
                local depth = #path
                if label ~= "" then path[depth + 1] = label end
                flatten(node.children, path, out, source)
                if label ~= "" then path[depth + 1] = nil end
            elseif label ~= "" then
                local p = #path > 0 and table.concat(path, M.SEP) or ""
                local labelLower = label:lower()
                table.insert(out, {
                    label = label,
                    labelLower = labelLower,
                    path = p,
                    hay = p ~= "" and (labelLower .. " " .. p:lower()) or labelLower,
                    key = tostring(node.key or node.label or ""),
                    accel = node.accelLabel,
                    checked = node.toggleState == true and
                            node.toggleType ~= nil and node.toggleType ~= "",
                })
            end
        end
    end
    return out
end

-- every word of the query must appear in the label or the path; matches
-- in the label rank above matches only in the path
local function score(item, words, query)
    local label = item.labelLower or item.label:lower()
    local hay = item.hay or (label .. " " .. item.path:lower())
    for _, word in ipairs(words) do
        if hay:find(word, 1, true) == nil then return nil end
    end
    if query == "" then return 0 end
    if label:sub(1, #query) == query then return 3 end
    if label:find(query, 1, true) then return 2 end
    if label:find(words[1], 1, true) then return 1 end
    return 0
end

-- one launcher row for a leaf; the activation key itself is the row id,
-- so a re-query while the launcher is open can never shift which item
-- runs. showPath: prefix the menu path ("File › Export   (Ctrl+E)")
function M.leafRow(menu, item, showPath)
    local title = item.label
    if showPath and item.path ~= "" then
        title = item.path .. M.SEP .. item.label
    end
    if item.checked then title = "✓ " .. title end
    if item.accel ~= nil and item.accel ~= "" then
        title = title .. "   (" .. item.accel .. ")"
    end
    local id = ""
    if type(menu.epoch) == "number" and type(menu.id) == "number" and
            type(menu.windowId) == "number" then
        id = ACTION .. string.format("%d:%d:%d:", menu.epoch, menu.windowId, menu.id) .. item.key
    end
    return { id = id, title = title, icon = menu.app, glyph = "menu-2" }
end

-- the leaf item record for a single tree node
function M.leaf(node, path, source)
    return flatten({ node }, path, {}, source)[1]
end

function M.message(query, title, subtitle)
    launcher.setResults(query, { {
        id = "", title = title, subtitle = subtitle, glyph = "menu-2",
    } })
end

-- Cache the last published menu snapshot via state.watch so onQuery never
-- has to deep-clone menu.tree from host state on every keystroke. Activation
-- always re-reads live host state so cached rows cannot dispatch stale actions.
local flatCacheKey, flatCacheItems, flatCacheTree = nil, nil, nil
local watchedMenu, watchedFinder = nil, nil
local menuWatchOk, finderWatchOk = false, false

local function invalidateFlatCache()
    flatCacheKey, flatCacheItems, flatCacheTree = nil, nil, nil
end

local function ensureWatches()
    if noctalia == nil or noctalia.state == nil or noctalia.state.watch == nil then
        menuWatchOk, finderWatchOk = false, false
        return
    end
    if not menuWatchOk then
        local ok = pcall(noctalia.state.watch, "menu", function(value)
            watchedMenu = value
            invalidateFlatCache()
        end)
        if ok then
            menuWatchOk = true
            watchedMenu = noctalia.state.get("menu")
        end
    end
    if not finderWatchOk then
        local ok = pcall(noctalia.state.watch, "finder", function(value)
            watchedFinder = value == true
        end)
        if ok then
            finderWatchOk = true
            watchedFinder = noctalia.state.get("finder") == true
        end
    end
end

-- the focused app's menu snapshot, or nil after showing why there is none
function M.currentMenu(query)
    ensureWatches()
    local menu = menuWatchOk and watchedMenu or noctalia.state.get("menu")
    local finder = finderWatchOk and watchedFinder or (noctalia.state.get("finder") == true)
    if menuWatchOk and menu == nil and noctalia.state ~= nil and noctalia.state.get ~= nil then
        -- Fallback when a host or test never fired state.watch.
        menu = noctalia.state.get("menu")
        watchedMenu = menu
    end
    local app = type(menu) == "table" and (menu.appName or menu.app) or nil
    -- on an empty desktop the bar widget shows Finder ("finder" state) while
    -- the snapshot still holds the last app's menu: never activate into it
    if finder == true or type(menu) ~= "table" or
            type(menu.tree) ~= "table" or menu.source == nil or
            menu.source == "none" then
        M.message(query, "No menu for this window", app)
        return nil
    end
    return menu
end

-- Public helper for tests/maintenance when a menu snapshot is replaced.
function M.invalidateCache()
    invalidateFlatCache()
    watchedMenu = nil
    watchedFinder = nil
    menuWatchOk = false
    finderWatchOk = false
end

local function getFlattened(menu, nodes, basePath, source)
    local isRoot = nodes == menu.tree and (basePath == nil or #basePath == 0)
    if isRoot then
        local cacheKey = tostring(menu.epoch or "") .. ":" ..
                tostring(menu.windowId or "") .. ":" ..
                tostring(menu.id or "") .. ":" .. source
        -- Invalidate if either metadata or table identity changed.
        if cacheKey == flatCacheKey and flatCacheTree == nodes and flatCacheItems ~= nil then
            return flatCacheItems
        end
        local items = flatten(nodes, {}, {}, source)
        flatCacheKey, flatCacheItems, flatCacheTree = cacheKey, items, nodes
        return items
    end
    local path = basePath and table.clone(basePath) or {}
    return flatten(nodes, path, {}, source)
end

-- the search results for text over nodes (whose own path is basePath),
-- best match first; shows a message when nothing matches
function M.search(query, menu, nodes, basePath, text)
    text = trim(text):lower()
    local source = menu.source or ""
    local items = getFlattened(menu, nodes, basePath, source)

    if text == "" then
        local rows = {}
        local limit = math.min(#items, MAX_RESULTS)
        for i = 1, limit do
            rows[i] = M.leafRow(menu, items[i], true)
        end
        if #rows == 0 then
            M.message(query, "No matching menu item", menu.appName or menu.app)
            return
        end
        launcher.setResults(query, rows)
        return
    end

    local words = {}
    for word in text:gmatch("%S+") do table.insert(words, word) end

    local matches = {}
    for index, item in ipairs(items) do
        local s = score(item, words, text)
        if s ~= nil then
            table.insert(matches, { item = item, score = s, order = index })
        end
    end
    -- stable: best score first, then menu order
    table.sort(matches, function(a, b)
        if a.score ~= b.score then return a.score > b.score end
        return a.order < b.order
    end)

    local rows = {}
    local limit = math.min(#matches, MAX_RESULTS)
    for i = 1, limit do
        rows[i] = M.leafRow(menu, matches[i].item, true)
    end
    if #rows == 0 then
        M.message(query, "No matching menu item", menu.appName or menu.app)
        return
    end
    launcher.setResults(query, rows)
end

-- The real launcher providers use the daemon's immutable index. Keep search
-- and tree browsing out of Luau callbacks, including cold first queries.
local querySerial = 0
function M.remoteQuery(query, mode)
    querySerial = querySerial + 1
    local serial = querySerial
    local ctx = noctalia.state.get("hudContext")
    local port = tonumber(noctalia.state.get("port"))
    local token = noctalia.state.get("token")
    if noctalia.state.get("finder") == true or type(ctx) ~= "table" or
            type(ctx.id) ~= "number" or type(ctx.windowId) ~= "number" or
            type(ctx.epoch) ~= "number" or ctx.source == "none" or not port or not token then
        M.message(query, "No menu for this window", ctx and ctx.appName)
        return
    end
    M.message(query, "Searching menu…", ctx.appName)
    local accepted = noctalia.http({
        url = "http://127.0.0.1:" .. tostring(port) .. "/hud-search",
        method = "POST",
        headers = {
            "Content-Type: application/json",
            "X-GlobalMenu-Token: " .. tostring(token),
        },
        body = noctalia.json.encode({
            query = query, mode = mode, epoch = ctx.epoch, menuId = ctx.id, windowId = ctx.windowId,
        }),
    }, function(res)
        if serial ~= querySerial then return end
        local live = noctalia.state.get("hudContext")
        if type(live) ~= "table" or live.epoch ~= ctx.epoch or live.id ~= ctx.id or
                live.windowId ~= ctx.windowId or noctalia.state.get("finder") == true or
                noctalia.state.get("token") ~= token then
            M.message(query, "Menu changed — search again")
            return
        end
        local ok, data = pcall(noctalia.json.decode, res and res.body or "")
        if not res or res.ok ~= true or not ok or type(data) ~= "table" or
                data.ok ~= true or data.menuId ~= ctx.id or data.windowId ~= ctx.windowId or
                type(data.rows) ~= "table" then
            M.message(query, "Menu search unavailable", ctx.appName)
        elseif #data.rows == 0 then
            M.message(query, "No matching menu item", ctx.appName)
        else
            launcher.setResults(query, data.rows)
        end
    end)
    if not accepted and serial == querySerial then
        M.message(query, "Menu search unavailable", ctx.appName)
    end
end

function M.activate(id)
    if type(id) ~= "string" then return end
    local epoch, wid, revision, key = id:match("^" .. ACTION .. "(%d+):(%d+):(%d+):(.*)$")
    local menu = noctalia.state.get("menu")
    if key == nil or key == "" or menu == nil or
            noctalia.state.get("finder") == true or
            tonumber(epoch) ~= menu.epoch or tonumber(wid) ~= menu.windowId or
            tonumber(revision) ~= menu.id or
            SessionMenu.isFallbackPower(key, menu.source) then return end
    postCommand({ cmd = "activate", key = key, windowId = menu.windowId, menuId = menu.id })
end

return M
