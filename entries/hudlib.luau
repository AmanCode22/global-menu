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
    return (tostring(text or ""):match("^%s*(.-)%s*$"))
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

-- every enabled leaf below nodes, in menu order (avoids per-node table.clone)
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
                table.insert(out, {
                    label = label,
                    path = table.concat(path, M.SEP),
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
    local label = item.label:lower()
    local hay = label .. " " .. item.path:lower()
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

-- the focused app's menu snapshot, or nil after showing why there is none
function M.currentMenu(query)
    local menu = noctalia.state.get("menu")
    local app = type(menu) == "table" and (menu.appName or menu.app) or nil
    -- on an empty desktop the bar widget shows Finder ("finder" state) while
    -- the snapshot still holds the last app's menu: never activate into it
    if noctalia.state.get("finder") == true or type(menu) ~= "table" or
            type(menu.tree) ~= "table" or menu.source == nil or
            menu.source == "none" then
        M.message(query, "No menu for this window", app)
        return nil
    end
    return menu
end

local flatCacheKey, flatCacheItems = nil, nil

local function getFlattened(menu, nodes, basePath, source)
    local isRoot = nodes == menu.tree and (basePath == nil or #basePath == 0)
    if isRoot then
        local cacheKey = tostring(menu.epoch or "") .. ":" ..
                tostring(menu.windowId or "") .. ":" ..
                tostring(menu.id or "") .. ":" .. source
        if cacheKey == flatCacheKey and flatCacheItems ~= nil then
            return flatCacheItems
        end
        local items = flatten(nodes, {}, {}, source)
        flatCacheKey, flatCacheItems = cacheKey, items
        return items
    end
    local path = basePath and table.clone(basePath) or {}
    return flatten(nodes, path, {}, source)
end

-- the search results for text over nodes (whose own path is basePath),
-- best match first; shows a message when nothing matches
function M.search(query, menu, nodes, basePath, text)
    text = trim(text):lower()
    local words = {}
    for word in text:gmatch("%S+") do table.insert(words, word) end

    local source = menu.source or ""
    local matches = {}
    for index, item in ipairs(getFlattened(menu, nodes, basePath, source)) do
        local s = score(item, words, text)
        if s ~= nil then
            table.insert(matches, { item = item, score = s, order = index })
        end
    end
    -- stable: best score first, then menu order; empty query is already ordered
    if text ~= "" then
        table.sort(matches, function(a, b)
            if a.score ~= b.score then return a.score > b.score end
            return a.order < b.order
        end)
    end

    local rows = {}
    for i, match in ipairs(matches) do
        if i > MAX_RESULTS then break end
        table.insert(rows, M.leafRow(menu, match.item, true))
    end
    if #rows == 0 then
        M.message(query, "No matching menu item", menu.appName or menu.app)
        return
    end
    launcher.setResults(query, rows)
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
