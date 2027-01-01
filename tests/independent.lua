-- Standard-Lua harness for standalone PR #14.
-- It executes production entry callbacks, never real session commands.
local nativeRequire = require
local modules = {}
local manifestEntries = {
    ["entries/widget.luau"] = true,
    ["entries/panel.luau"] = true,
    ["entries/hud.luau"] = true,
    ["entries/menu-hud.luau"] = true,
    ["entries/service.luau"] = true,
}
local function callerSource()
    local info = debug and debug.getinfo and debug.getinfo(3, "S")
    local src = info and info.source or ""
    return (src:gsub("^@", ""):gsub("^%./", ""))
end
function require(name)
    if name:match("^%./") then
        local src = callerSource()
        local base = src:match("^(.*)/[^/]+$") or "."
        local path
        if manifestEntries[src] or base == "." or base == "tests" then
            -- Match Noctalia: manifest entries and tests resolve from plugin root.
            path = name:gsub("^%./", "")
        else
            -- Match Noctalia: required modules resolve relative to their own directory.
            path = base .. "/" .. name:sub(3)
        end
        if modules[path] == nil then modules[path] = assert(loadfile(path))() end
        return modules[path]
    end
    return nativeRequire(name)
end
table.clone = table.clone or function(value)
    local copy = {}
    for k, v in pairs(value) do copy[k] = v end
    return copy
end

local mt = require("./entries/menutree.luau")
local sm = require("./entries/sessionmenu.luau")
local am = require("./entries/appmenu.luau")
local function leaf(label, key, enabled)
    return { label = label, key = key, enabled = enabled ~= false }
end
local nativeZoom = leaf("Zoom", "native-zoom")
local nativeMinimize = leaf("Minimize", "native-min")
local source = {
    { label = "File", children = { nativeMinimize } },
    { label = "Window", children = { nativeZoom } },
    { label = "Help", children = { leaf("About", "about") } },
}
local composed = mt.withWindow(source, {toplevels=true, fullscreenSupported=true, source="gtk"})
assert(composed[1].children[1] == nativeMinimize, "File action must survive")
assert(composed[2].children[1].label == "Window Controls")
assert(composed[2].children[3] == nativeZoom, "native Zoom must survive")
assert(source[2].children[1] == nativeZoom, "do not mutate source")
local fallback = mt.withWindow({
    { label="Window", children={
        leaf("Minimize", "Window  »  Minimize"),
        leaf("Close Window", "Window  »  Close Window"),
    }},
}, {toplevels=true, source="fallback"})
assert(#fallback[1].children == 5 and fallback[1].children[5].label == "Close Window")
local visible = mt.visible({
    { separator=true }, leaf("Disabled", "d", false),
    { label="Empty", children={leaf("No", "n", false)} },
    leaf("Save", "s"), { separator=true },
}, true)
assert(#visible == 1 and visible[1].key == "s")
assert(am.displayLabel({appMenu=true}, {app="demo",appName="Demo"}) == "Demo")
assert(not am.isAppMenu({label="A-B"},{appName="AB"}))
local guarded = sm.protectFallback({leaf("Restart", "Session  »  Restart")}, "fallback")
assert(guarded[1].children[1].back == true)
assert(guarded[1].children[3].action.confirmed == true)
assert(not sm.isFallbackPower("Session  »  Restart", "gtk"))
print("menu composition, fallback deduplication and confirmation models OK")

local store, watchers = {}, {}
local cfg = {max_menus=1,bar_max_width=1000,show_app_name=true,highlight_style="solid",
    show_fallback_window=true,show_fallback_session=true,app_indicator="name"}
local posted, ran, errors = {}, {}, {}
local clock = 20000
local widgetTree, panelTree, panelEnv
local function set(key,value)
    if store[key] == value then return end
    store[key] = value
    for _, cb in ipairs(watchers[key] or {}) do cb(value) end
end
noctalia = {
    state = {
        get=function(key) return store[key] end,
        set=set,
        watch=function(key,cb)
            watchers[key] = watchers[key] or {}
            table.insert(watchers[key],cb)
        end,
    },
    getConfig=function(key) return cfg[key] end,
    getSetting=function() return nil end,
    nowMs=function() clock=clock+1;return clock end,
    outputs=function() return {{name="eDP-1",width=1920,height=1080}} end,
    setUpdateInterval=function() end,
    appIconPath=function() return nil end,
    getenv=function(key) return key=="USER" and "tester" or "/home/tester" end,
    log=function() end,
    notifyError=function(_,msg) errors[#errors+1]=msg end,
    json={encode=function(v) return v end,decode=function(v) return v end},
    string={trim=function(s) return (s:gsub("^%s+",""):gsub("%s+$","")) end},
    http=function(req,cb) posted[#posted+1]=req.body;cb({ok=true});return true end,
    runAsync=function(argv) ran[#ran+1]=argv;return true end,
    togglePanel=function()
        if store.panelOpen then panelEnv.onClose() else panelEnv.onOpen({}) end
    end,
}
ui = setmetatable({}, {__index=function(_,kind)
    return function(props,children)
        return {kind=kind,props=props or {},children=children or {}}
    end
end})
local function byKey(node,key)
    if type(node) ~= "table" then return nil end
    if node.props and node.props.key == key then return node end
    for _, child in ipairs(node.children or {}) do
        local found = byKey(child,key);if found then return found end
    end
end
local function hasText(node,label)
    if type(node) ~= "table" then return false end
    if node.props and node.props.text == label then return true end
    for _, child in ipairs(node.children or {}) do
        if hasText(child,label) then return true end
    end
    return false
end
local function row(node,label)
    if type(node) ~= "table" then return nil end
    if node.kind=="row" and node.props and node.props.onClick then
        for _, child in ipairs(node.children or {}) do
            if child.kind=="label" and child.props.text==label then return node end
        end
    end
    for _, child in ipairs(node.children or {}) do
        local found=row(child,label);if found then return found end
    end
end
local function click(node,label)
    local found=assert(row(node,label),"missing row "..label)
    found.props.onClick()
end
local function snapshot(id,sourceName,tree)
    return {id=id,windowId=23,epoch=1,app="demo",appName="Demo",source=sourceName,tree=tree}
end
store.menu = snapshot(8,"gtk",{
    {label="File",children={{label="Save",key="save",enabled=true,accelLabel="Ctrl+S"}}},
    {label="Edit",children={leaf("Copy","copy")}},
    {label="Help",children={leaf("About","about")}},
    {label="",appMenu=true,children={leaf("Preferences","prefs")}},
})
store.features={toplevels=true,fullscreen=true}
store.window={}
store.openMenu="__app__"
store.port=12345
store.token="fixture"
store.desktop=false

panelEnv=setmetatable({panel={
    render=function(tree) panelTree=tree end,
    setNeedsFrameTick=function() end,
    close=function() panelEnv.onClose() end,
}}, {__index=_G})
assert(loadfile("entries/panel.luau","t",panelEnv))()
local widgetEnv=setmetatable({barWidget={
    render=function(tree) widgetTree=tree end,
    isVertical=function() return false end,
    outputName=function() return "eDP-1" end,
    setVisible=function() end,
}}, {__index=_G})
assert(loadfile("entries/widget.luau","t",widgetEnv))()
assert(byKey(widgetTree,"menu-more"),"cap must create overflow")
assert(table.concat(store.overflow,",")=="Edit,Window,Help", "no capped menus disappear")
click(widgetTree,"File")
assert(store.panelOpen and hasText(panelTree,"Save") and hasText(panelTree,"Ctrl+S"))
assert(byKey(widgetTree,"menu-1-File").props.fill=="primary","active solid highlight")
click(panelTree,"Save")
assert(#posted==1 and posted[1].windowId==23 and posted[1].menuId==8)
assert(store.panelOpen==false)
click(widgetTree,"File")
local stale=assert(row(panelTree,"Save")).props.onClick
set("menu",snapshot(9,"gtk",{{label="File",children={leaf("Open","open")}}}))
stale()
assert(#posted==1,"stale row may not dispatch")
set("openMenu","Missing")
assert(not hasText(panelTree,"Open"),"missing selection must not fall back to File")
panelEnv.onClose()

-- Appearance modes, menu provenance and guarded direct window controls.
cfg.show_fallback_window=false
cfg.show_fallback_session=false
local fallbackSnapshot=snapshot(90,"fallback",{
    {label="Window",key="Window",children={leaf("Minimize","Window  »  Minimize")}},
    {label="Session",key="Session",children={leaf("Lock Screen","Session  »  Lock Screen")}},
})
assert(#mt.forApp(fallbackSnapshot,{toplevels=true},{},false)==0)
assert(#mt.forApp(snapshot(91,"gtk",source),{toplevels=true},{},false)==3)
assert(mt.forApp(snapshot(91,"gtk",source),{toplevels=true},{},false)[2].children[1]==nativeZoom)
cfg.app_indicator="icon"
set("configRev",101)
assert(byKey(widgetTree,"app-name") and not hasText(widgetTree,"Demo"))
cfg.app_indicator="both"
set("configRev",102)
assert(hasText(widgetTree,"Demo"))
cfg.app_indicator="hidden"
set("configRev",103)
assert(not byKey(widgetTree,"app-name"))
cfg.app_indicator="name"
cfg.show_window_buttons=true
-- Old saved minimize settings must not restore the removed bar button.
cfg.window_button_minimize=true
set("configRev",104)
assert(not byKey(widgetTree,"window-minimize"),"Minimize must not appear as a direct bar control")
assert(byKey(widgetTree,"window-maximize"),"Maximize / Restore remains available")
local oldClose=assert(byKey(widgetTree,"window-close")).props.onClick
set("menu",snapshot(92,"gtk",{{label="File",children={leaf("Open","open")}}}))
oldClose()
assert(#posted==1,"stale direct control must not dispatch")
local closeButton=assert(byKey(widgetTree,"window-close"))
closeButton.props.onClick()
assert(#posted==2 and posted[2].action=="close" and posted[2].windowId==23 and posted[2].menuId==92)
table.remove(posted)
cfg.show_window_buttons=false
cfg.show_fallback_window=true
cfg.show_fallback_session=true
set("configRev",105)
assert(not byKey(widgetTree,"window-close"))

-- Live fallback appearance sync across widget/panel without toggling from widget.
assert(store.appearanceConfig.showFallbackWindow==true and store.appearanceConfig.showFallbackSession==true)
set("menu",snapshot(93,"gtk",source))
set("openMenu","Window")
panelEnv.onOpen({})
assert(hasText(panelTree,"Window Controls") and hasText(panelTree,"Zoom"))
cfg.show_fallback_window=false
set("configRev",106)
assert(store.appearanceConfig.showFallbackWindow==false)
assert(store.panelOpen==true and not hasText(panelTree,"Window Controls") and hasText(panelTree,"Zoom"))
cfg.show_fallback_window=true
set("configRev",107)
assert(store.panelOpen==true and hasText(panelTree,"Window Controls") and hasText(panelTree,"Zoom"))
-- Fallback-only Window menu closes cleanly via panel.close() when hidden.
set("menu",fallbackSnapshot)
set("openMenu","Window")
panelEnv.onOpen({})
assert(store.panelOpen==true)
cfg.show_fallback_window=false
set("configRev",108)
assert(store.panelOpen==false)
cfg.show_fallback_window=true
cfg.show_fallback_session=true
set("configRev",109)

-- Explicit bar_max_width clamps to a safe share of narrow output widths.
local origOutputs, origBarMax = noctalia.outputs, cfg.bar_max_width
noctalia.outputs=function() return {{name="eDP-1",width=748,height=776}} end
cfg.bar_max_width=600
cfg.max_menus=0
cfg.app_indicator="both"
cfg.show_window_buttons=true
set("menu",snapshot(94,"gtk",{
    {label="File",children={leaf("New","n")}},
    {label="Edit",children={leaf("Copy","c")}},
    {label="Search",children={leaf("Find","f")}},
    {label="View",children={leaf("Zoom","z")}},
    {label="Go",children={leaf("Line","l")}},
    {label="Help",children={leaf("About","a")}},
}))
set("configRev",110)
assert(byKey(widgetTree,"menu-more"),"oversized bar_max_width must clamp and overflow on narrow output")
noctalia.outputs=origOutputs
cfg.bar_max_width=origBarMax
cfg.max_menus=1
cfg.app_indicator="name"
cfg.show_window_buttons=false
set("menu",snapshot(9,"gtk",{{label="File",children={leaf("Open","open")}}}))
set("configRev",111)

-- Vertical bar stacks app indicator icon and label in a column.
local origVert=widgetEnv.barWidget.isVertical
widgetEnv.barWidget.isVertical=function() return true end
cfg.app_indicator="both"
set("configRev",112)
local appPill=assert(byKey(widgetTree,"app-name"))
assert(appPill.children[1].kind=="column","vertical both-mode must stack icon and label")
widgetEnv.barWidget.isVertical=origVert
cfg.app_indicator="name"
set("configRev",113)

-- Periodic icon refresh picks up system icon theme changes without configRev.
local iconReads=0
local origIcon=noctalia.appIconPath
local origNow=noctalia.nowMs
noctalia.appIconPath=function()
    iconReads=iconReads+1
    return iconReads==1 and "/theme-a/demo.png" or "/theme-b/demo.png"
end
noctalia.nowMs=function() return clock end
cfg.app_indicator="icon"
set("configRev",114)
assert(widgetTree.children[2].children[1].children[1].props.path=="/theme-a/demo.png")
clock=clock+2500
widgetEnv.update()
assert(widgetTree.children[2].children[1].children[1].props.path=="/theme-b/demo.png","icon theme change must refresh bar icon")
noctalia.appIconPath=origIcon
noctalia.nowMs=origNow
cfg.app_indicator="name"
set("configRev",115)

-- A system action is inert until a distinct confirmation row is clicked.
assert(byKey(widgetTree,"logo")).props.onClick()
click(panelTree,"Restart...")
assert(#ran==0 and hasText(panelTree,"Confirm Restart"))
panelEnv.onKey("Return",true)
assert(#ran==0,"no default destructive selection")
click(panelTree,"Cancel")
assert(#ran==0 and hasText(panelTree,"Restart..."))
click(panelTree,"Restart...")
click(panelTree,"Confirm Restart")
assert(#ran==1 and ran[1][4]=="reboot")

-- Fallback power has the same confirmation path.
set("menu",snapshot(10,"fallback",{{label="Session",children={
    leaf("Restart","Session  »  Restart"),leaf("Lock Screen","Session  »  Lock Screen"),
}}}))
set("openMenu","Session")
panelEnv.onOpen({})
click(panelTree,"Restart")
assert(#posted==1)
click(panelTree,"Confirm Restart")
assert(#posted==2 and posted[2].confirmed==true and posted[2].menuId==10)

-- HUD rows are tied to the original daemon epoch, window and revision.
local hud=require("./entries/hudlib.luau")
assert(not hud.usable(leaf("Restart","Session  »  Restart")))
set("menu",snapshot(11,"gtk",{{label="File",children={leaf("Save","save")}}}))
local item={label="Save",key="save",path="File"}
local old=hud.leafRow(store.menu,item,true).id
set("menu",snapshot(12,"gtk",{{label="File",children={leaf("Save","save")}}}))
hud.activate(old)
assert(#posted==2)
hud.activate(hud.leafRow(store.menu,item,true).id)
assert(#posted==3 and posted[3].menuId==12 and posted[3].windowId==23)
set("finder",true)
hud.activate(hud.leafRow(store.menu,item,true).id)
assert(#posted==3,"Finder must never dispatch to the previous app")
-- Regression: hud.search() must stay fast up to 1000 nodes, never clone state.menu
-- per node, invalidate on any menu/state change, and refuse stale activations.
set("finder",false)
local function makeLargeMenu(count, id, wid, epoch, toggleState, accel, enabled)
    local tree = {}
    for m = 1, 10 do
        local ch = {}
        local per = math.floor(count / 10)
        for i = 1, per do
            local idx = (m - 1) * per + i
            ch[i] = {
                label = "Action " .. idx,
                key = "act-" .. idx,
                enabled = (enabled ~= false) and (idx ~= 9),
                accelLabel = accel or ((idx == 42) and "Ctrl+K" or ""),
                toggleType = (idx == 42) and "check" or "",
                toggleState = (idx == 42) and (toggleState == true) or false,
            }
        end
        tree[m] = { label = "Group " .. m, children = ch }
    end
    return { app = "bench", appName = "Bench", source = "dbusmenu",
             epoch = epoch or 1, windowId = wid or 23, id = id, tree = tree }
end
local hudRows = nil
launcher = { setResults = function(_, rows) hudRows = rows end }
local menuReads = 0
local origGet = noctalia.state.get
noctalia.state.get = function(k)
    if k == "menu" then menuReads = menuReads + 1 end
    return origGet(k)
end
for _, size in ipairs({100, 250, 500, 1000}) do
    local snap = makeLargeMenu(size, 20 + size, 23, 1, false, "Ctrl+K", true)
    set("menu", snap)
    local m = hud.currentMenu("action 42")
    assert(m ~= nil)
    menuReads = 0
    local t0 = os.clock()
    hud.search("action 42", m, m.tree, {}, "action 42")
    local coldMs = (os.clock() - t0) * 1000
    t0 = os.clock()
    hud.search("action 42", m, m.tree, {}, "action 42")
    local warmMs = (os.clock() - t0) * 1000
    assert(menuReads == 0, "hud.search must not call state.get('menu') (got " .. menuReads .. ")")
    assert(type(hudRows) == "table" and #hudRows >= 1 and hudRows[1].title:find("Action 42", 1, true))
    assert(coldMs < 50 and warmMs < 20, string.format("HUD slow at %d nodes: cold=%.2fms warm=%.2fms", size, coldMs, warmMs))
end
-- Cache invalidation across checked, accel, enabled, windowId, revision, epoch.
local base = makeLargeMenu(100, 2001, 23, 1, false, "Ctrl+K", true)
set("menu", base)
hud.search("action 42", hud.currentMenu("q"), base.tree, {}, "action 42")
assert(not hudRows[1].title:find("✓", 1, true))
local checkedSnap = makeLargeMenu(100, 2001, 23, 1, true, "Ctrl+Alt+K", true)
set("menu", checkedSnap)
hud.search("action 42", hud.currentMenu("q"), checkedSnap.tree, {}, "action 42")
assert(hudRows[1].title:find("✓", 1, true) and hudRows[1].title:find("Ctrl+Alt+K", 1, true),
    "watch invalidation must refresh checked state and accelerator")
local disabledSnap = makeLargeMenu(100, 2001, 23, 1, true, "Ctrl+Alt+K", false)
set("menu", disabledSnap)
hud.search("action 42", hud.currentMenu("q"), disabledSnap.tree, {}, "action 42")
assert(hudRows[1].title == "No matching menu item", "disabled items must vanish on invalidation")
-- Stale row IDs must never activate across revision/window/epoch changes.
local sentBefore = #posted
set("menu", makeLargeMenu(100, 3001, 23, 1, false))
local staleRev = hud.leafRow(store.menu, { label = "Action 1", key = "act-1", path = "Group 1" }, true).id
set("menu", makeLargeMenu(100, 3002, 23, 1, false))
hud.activate(staleRev)
assert(#posted == sentBefore, "stale revision row must be rejected")
set("menu", makeLargeMenu(100, 3002, 99, 1, false))
hud.activate(staleRev)
assert(#posted == sentBefore, "stale windowId row must be rejected")
set("menu", makeLargeMenu(100, 3002, 99, 2, false))
hud.activate(staleRev)
assert(#posted == sentBefore, "stale epoch row must be rejected")
-- HUD watcher failure must NOT latch watchReady or serve stale frozen state.
hud.invalidateCache()
local origWatch = noctalia.state.watch
local failMenuWatch = true
local failFinderWatch = false
noctalia.state.watch = function(key, cb)
    if key == "menu" and failMenuWatch then error("watch failed") end
    if key == "finder" and failFinderWatch then error("watch failed") end
    return origWatch(key, cb)
end
set("finder", false)
set("menu", makeLargeMenu(100, 4001, 23, 1, false))
assert(hud.currentMenu("q").id == 4001)
-- Menu changed while menu watcher failed: must read live host state!
set("menu", makeLargeMenu(100, 4002, 23, 1, false))
assert(hud.currentMenu("q").id == 4002, "failed menu watch must fall back to live state.get")
-- Once watch succeeds, caching engages normally.
failMenuWatch = false
set("menu", makeLargeMenu(100, 4003, 23, 1, false))
assert(hud.currentMenu("q").id == 4003)
noctalia.state.watch = origWatch

-- Real HUD callback must send a small request and ignore stale responses.
local origHttp = noctalia.http
local callbacks = {}
local requests = {}
set("hudContext", { epoch=1, id=4003, windowId=23, source="gtk", appName="Demo" })
noctalia.http = function(req, cb)
    requests[#requests+1] = req
    callbacks[#callbacks+1] = cb
    return true
end
local hudEnv = setmetatable({}, {__index=_G})
assert(loadfile("entries/hud.luau", "t", hudEnv))()
menuReads = 0
hudEnv.onQuery("first")
hudEnv.onQuery("second")
assert(menuReads == 0 and #requests == 2)
assert(requests[2].url:find("/hud-search", 1, true) and requests[2].body.query == "second")
-- Noctalia's noctalia.http requires headers as an array of "Name: Value" strings.
assert(type(requests[2].headers) == "table" and #requests[2].headers == 2
    and requests[2].headers[1] == "Content-Type: application/json"
    and requests[2].headers[2]:match("^X%-GlobalMenu%-Token: "),
    "noctalia.http headers must be an array of strings")
callbacks[1]({ok=true,body={ok=true,menuId=4003,windowId=23,rows={{id="old",title="Old"}}}})
assert(hudRows[1].title ~= "Old")
callbacks[2]({ok=true,body={ok=true,menuId=4003,windowId=23,rows={{id="new",title="New"}}}})
assert(hudRows[1].title == "New")
hudEnv.onQuery("third")
set("hudContext", {epoch=1,id=4004,windowId=23,source="gtk"})
callbacks[3]({ok=true,body={ok=true,menuId=4003,windowId=23,rows={{id="stale",title="Stale"}}}})
assert(hudRows[1].title ~= "Stale")
noctalia.http = origHttp

-- Service must propagate explicit desktopState and normalize invalid values.
local svcStream = nil
local origRunStream = noctalia.runStream
local origPluginDir = noctalia.pluginDir
local origDataDir = noctalia.pluginDataDir
local origReadFile = noctalia.readFile
local origDecode = noctalia.json.decode
noctalia.pluginDir = function() return "/plugin" end
noctalia.pluginDataDir = function() return "/data" end
noctalia.readFile = function() return nil end
noctalia.json.decode = function(x) return x end
noctalia.runStream = function(_, cb) svcStream = cb; return true end
local svcEnv = setmetatable({ noctalia = noctalia }, { __index = _G })
assert(loadfile("entries/service.luau", "t", svcEnv))()
svcStream({ type = "hello", port = 77, token = "tok", features = { toplevels = true } })
assert(store.desktopState == "unknown")
svcStream({ type = "window", state = { appId = "a" }, desktop = false, desktopState = "known" })
assert(store.desktopState == "known" and store.desktop == false)
svcStream({ type = "window", state = { appId = "a" }, desktop = false, desktopState = "stale" })
assert(store.desktopState == "stale")
svcStream({ type = "window", state = nil, desktop = false, desktopState = "bogus" })
assert(store.desktopState == "unknown")
svcStream({ type = "window", state = nil, desktop = false, desktopState = "unsupported" })
assert(store.desktopState == "unsupported" and store.desktop == false)
noctalia.runStream = origRunStream
noctalia.pluginDir = origPluginDir
noctalia.pluginDataDir = origDataDir
noctalia.readFile = origReadFile
noctalia.json.decode = origDecode

noctalia.state.get = origGet
local desktop = require("./entries/desktop.luau")
local finder = require("./entries/finder.luau")
local raw = "desktop-config-test"
local previousDecode = noctalia.json.decode
local previousPluginDir = noctalia.pluginDir
noctalia.pluginDir = function() return "/plugin" end
cfg.desktop_customization = raw
local definition = {
    menus = {
        { name = "Developer", icon = "code", items = {
            { label = "Terminal", action = { type = "argv", value = {"terminal", "--title", "a; b"} } },
            { separator = true },
            { label = "Projects", items = {{ label = "Home", action = { type = "directory", value = "/home/tester" } }} },
        }},
        { name = "Editor only", apps = {"demo"}, items = {
            { label = "Website", action = { type = "url", value = "https://example.org" } },
        }},
        { name = "File", items = {{ label = "Collision", action = { type = "argv", value = {"false"} } }} },
    },
    system = {{ label = "Monitor", action = { type = "application", value = "org.example.Monitor.desktop" } }},
    systemTools = { terminal = { type = "argv", value = {"terminal"} } },
    hidden = {"Edit"}, placement = "before",
    finderPreferences = {"file-manager", "--preferences"},
}
noctalia.json.decode = function(v) if v == raw then return definition end error("invalid JSON") end
assert(desktop.validate({menus={{name="__logo__",items={}}}}) == nil)
assert(desktop.validate({menus={{name="X",items={{label="Bad",action={type="argv",value="sh -c x"}}}}}}) == nil)
assert(desktop.validate({menus={{name="X",items={{label="Bad",action={type="url",value="file:///tmp/x"}}}}}}) == nil)
assert(desktop.validate({menus={{name="X",items={{label="Bad",action={type="directory",value="relative"}}}}}}) == nil)
local tree = desktop.compose({{label="File"}, {label="Edit"}}, {app="demo"}, false)
assert(#tree == 3 and tree[1].label == "Developer" and tree[2].label == "Editor only" and tree[3].label == "File")
assert(#desktop.compose({{label="File"}}, {app="other"}, false) == 2)
assert(desktop.menuGlyph(tree[1]) == "code")
assert(desktop.config().tools[1].label == "Terminal")
assert(desktop.validate({menus={{name="Only separator",items={{separator=true}}}}}).menus[1] == nil)
local action = tree[1].children[1]
assert(desktop.isLocal(action) and desktop.command(action)[3] == "a; b")
assert(not desktop.isLocal({label="Terminal",run={"terminal"}}))
assert(desktop.command({label="Terminal",run={"terminal"}}) == nil)
cfg.show_finder_go = true
local f = finder.getMenus()
assert(f[4].label == "Go" and desktop.command(f[4].children[2])[4] == "documents")
assert(desktop.command(f[1].children[1])[3] == "file-manager")
assert(desktop.command(f[1].children[5])[2] == "--preferences")
cfg.app_indicator="name"
cfg.max_menus=1
set("finder",false)
set("menu",snapshot(400,"gtk",{{label="File",children={leaf("Save","save")}}}))
set("configRev",400)
assert(byKey(widgetTree,"menu-1-Developer"))
assert(table.concat(store.overflow,","):find("Editor only",1,true))
local beforeRan, beforePost = #ran, #posted
set("openMenu","Developer")
panelEnv.onOpen({})
click(panelTree,"Terminal")
assert(#ran == beforeRan + 1 and ran[#ran][3] == "a; b" and #posted == beforePost)
cfg.desktop_customization = "bad"
assert(desktop.command(action) == nil)
assert(#desktop.config().menus == 0)
-- Recent items are lazy and disabled until explicit opt-in.
local oldRun = noctalia.runAsync
local recentCallback
local recentReads = 0
noctalia.runAsync = function(args, cb)
    if args[2] == "/plugin/daemon/recent_documents.py" then
        recentReads = recentReads + 1
        recentCallback = cb
    end
    return true
end
noctalia.json.decode = function(v)
    if v == "recent-result" then return {{label="Example.txt",uri="file:///tmp/Example.txt"}} end
    error("invalid JSON")
end
cfg.show_recent_items = false
set("configRev",401)
set("openMenu","__logo__")
panelEnv.onOpen({})
assert(not hasText(panelTree,"Recent Items") and recentReads == 0)
panelEnv.onClose()
cfg.show_recent_items = true
set("configRev",402)
panelEnv.onOpen({})
assert(hasText(panelTree,"Recent Items") and recentReads == 0)
click(panelTree,"Recent Items")
assert(recentReads == 1)
recentCallback({exitCode=0,stdout="recent-result"})
assert(hasText(panelTree,"Example.txt"))
local staleRecent = assert(row(panelTree,"Example.txt")).props.onClick
cfg.show_recent_items = false
set("configRev",403)
staleRecent()
assert(not hasText(panelTree,"Example.txt"))
panelEnv.onClose()
noctalia.runAsync = oldRun
noctalia.json.decode = previousDecode
noctalia.pluginDir = previousPluginDir
print("desktop configuration, Finder scope, custom execution and overflow OK")
assert(#errors==0,table.concat(errors,"; "))
print("widget overflow, panel actions, session confirmation, stale rows and HUD guards OK")
