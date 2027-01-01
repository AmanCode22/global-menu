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
    app_indicator="name",show_fallback_window=true,show_fallback_session=true}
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
store.features={toplevels=true,fullscreen=true,windowControlsSupported=true}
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
assert(table.concat(store.overflow.labels,",")=="Edit,Window,Help", "no capped menus disappear")
click(widgetTree,"File")
assert(store.panelOpen and hasText(panelTree,"Save") and hasText(panelTree,"Ctrl+S"))
assert(byKey(widgetTree,"menu-1-File").props.fill=="primary","active solid highlight")
click(panelTree,"Save")
assert(#posted==1 and posted[1].windowId==23 and posted[1].menuId==8)
assert(store.panelOpen==false)
set("features",{toplevels=false,nativeExporterSelectionAvailable=false,
    nativeExporterSelectionBlocked=true})
set("openMenu","__app__")
panelEnv.onOpen({})
assert(hasText(panelTree,"Explicit menu mapping takes priority"))
assert(not hasText(panelTree,"Find native menu exporters"))
set("features",{toplevels=false,nativeExporterSelectionAvailable=true,manualSelection=true})
set("menu",{id=12,windowId=nil,epoch=1,app="",appName="Native exporter :1.30",
    title="/MenuBar",source="dbusmenu",tree={
        {label="File",children={leaf("Run","File  »  Run")}},
    }})
set("openMenu","File")
panelEnv.onOpen({})
click(panelTree,"Run")
assert(#posted==2 and posted[2].id==12 and posted[2].menuId==12 and
    posted[2].windowId==nil,"explicit native menu activation must not require compositor window ID")
set("features",{toplevels=false,nativeExporterSelectionAvailable=true,manualSelection=false})
set("menu",{id=13,windowId=nil,epoch=1,app="",appName="Demo",title="",
    source="fallback",tree={
        {label="File",children={leaf("Run","File  »  Run")}},
    }})
set("openMenu","File")
panelEnv.onOpen({})
click(panelTree,"Run")
assert(#posted==2,"unbound fallback action must still require a compositor window ID")
set("menu",snapshot(8,"gtk",{
    {label="File",children={{label="Save",key="save",enabled=true,accelLabel="Ctrl+S"}}},
    {label="Edit",children={leaf("Copy","copy")}},
    {label="Help",children={leaf("About","about")}},
    {label="",appMenu=true,children={leaf("Preferences","prefs")}},
}))
set("openMenu","File")
panelEnv.onOpen({})
local stale=assert(row(panelTree,"Save")).props.onClick
set("menu",snapshot(9,"gtk",{{label="File",children={leaf("Open","open")}}}))
stale()
assert(#posted==2,"stale row may not dispatch")
set("openMenu","Missing")
assert(not hasText(panelTree,"Open"),"missing selection must not fall back to File")
panelEnv.onClose()

-- Test the new appearance defaults and direct bar controls, restoring the
-- original fixture settings and posted-command count afterward.
local priorMenu, priorFeatures = store.menu, store.features
cfg.show_fallback_window=false
cfg.show_fallback_session=false
cfg.app_indicator="icon"
cfg.show_window_buttons=true
cfg.window_button_minimize=true
set("features",{toplevels=true,windowControlsSupported=true,fullscreen=true})
local generated=snapshot(90,"fallback",{
    {label="Window",key="Window",children={leaf("Minimize","Window  »  Minimize")}},
    {label="Session",key="Session",children={leaf("Lock Screen","Session  »  Lock Screen")}},
})
set("menu",generated)
set("configRev",101)
assert(not byKey(widgetTree,"menu-1-Window"))
assert(not byKey(widgetTree,"window-minimize"))
assert(byKey(widgetTree,"app-name") and byKey(widgetTree,"window-maximize"))
local directClose=assert(byKey(widgetTree,"window-close")).props.onClick
set("menu",snapshot(91,"gtk",source))
local countBefore=#posted
directClose()
assert(#posted==countBefore,"stale direct control rejected")
assert(byKey(widgetTree,"window-close")).props.onClick()
assert(#posted==countBefore+1 and posted[#posted].action=="close"
    and posted[#posted].menuId==91 and posted[#posted].windowId==23)
table.remove(posted)
set("features",{toplevels=true,windowControlsSupported=false})
assert(not byKey(widgetTree,"window-close"))
cfg.show_window_buttons=false
cfg.show_fallback_window=true
cfg.show_fallback_session=true
cfg.app_indicator="name"
set("menu",priorMenu)
set("features",priorFeatures)
set("configRev",102)

-- Hidden indicator: the application menu (compatibility, exporters, About,
-- Quit) must stay reachable under » while menu labels keep their places.
do
    local indicator, buttons = cfg.app_indicator, cfg.show_window_buttons
    local priorFeats, priorOverflow = store.features, store.overflow
    cfg.app_indicator, cfg.show_window_buttons = "hidden", false
    set("features",{toplevels=true,fullscreen=true,windowControlsSupported=true,
        compatibilitySetupSupported=true})
    set("menu",{id=92,windowId=23,epoch=1,app="demo",appName="Demo",source="fallback",
        tree={{label="Window",children={leaf("Minimize","Window  »  Minimize")}},
              {label="Session",children={leaf("Lock Screen","Session  »  Lock Screen")}}}})
    set("configRev",103)
    assert(not byKey(widgetTree,"app-name"),"hidden indicator shows no pill")
    assert(byKey(widgetTree,"menu-more"),"hidden indicator keeps » for the application menu")
    assert(store.overflow.labels[1]=="__app__","the application menu heads the overflow")
    assert(byKey(widgetTree,"menu-1-Window"),"menus that fit stay on the bar")
    set("openMenu","__overflow__")
    panelEnv.onOpen({})
    click(panelTree,"Demo")
    assert(store.openMenu=="__app__" and hasText(panelTree,"About Demo") and
        hasText(panelTree,"Compatibility setup…"),"overflow must open the application menu")
    panelEnv.onClose()
    -- icon-only indicators keep the pill itself; the overflow no longer
    -- carries the application menu (capped menus may still overflow here)
    cfg.app_indicator = "icon"
    set("configRev",104)
    assert(byKey(widgetTree,"app-name") and store.overflow.labels[1]~="__app__")
    cfg.app_indicator, cfg.show_window_buttons = indicator, buttons
    set("menu",priorMenu); set("features",priorFeats); set("overflow",priorOverflow)
    set("configRev",105)
    -- Direct bar controls carry the revision under both field names the
    -- daemon accepts; the panel's Close Window row keeps sending "id".
    cfg.show_window_buttons, cfg.app_indicator = true, "icon"
    set("features",{toplevels=true,windowControlsSupported=true,fullscreen=true})
    set("menu",snapshot(93,"gtk",source))
    set("configRev",106)
    local before = #posted
    assert(byKey(widgetTree,"window-close")).props.onClick()
    assert(#posted==before+1 and posted[#posted].menuId==93 and posted[#posted].id==93)
    table.remove(posted)
    cfg.show_window_buttons, cfg.app_indicator = false, indicator
    set("menu",priorMenu); set("features",priorFeats); set("configRev",107)
end

-- A re-published tree for the same window keeps the open submenu; a changed
-- path falls back to the top level.
do
    local function menu(id, tree) return snapshot(id, "gtk", tree) end
    local nested = {{label="File",children={
        {label="Sub",key="Sub",children={leaf("Deep item","deep")}},
        {label="Save",key="save",enabled=true,accelLabel="Ctrl+S"}}}}
    set("menu",menu(120,nested))
    set("openMenu","File")
    panelEnv.onOpen({})
    click(panelTree,"Sub")
    assert(hasText(panelTree,"Deep item"))
    set("menu",menu(121,nested))
    assert(hasText(panelTree,"Deep item") and not hasText(panelTree,"Save"),
        "a same-window re-publish must keep the open submenu")
    set("menu",menu(122,{{label="File",children={
        {label="Other",key="Other",children={leaf("Deep item","deep2")}},
        {label="Save",key="save",enabled=true,accelLabel="Ctrl+S"}}}}))
    assert(not hasText(panelTree,"Deep item") and hasText(panelTree,"Other"),
        "a changed path must return to the top level")
    panelEnv.onClose()
    set("openMenu","__app__"); set("menu",priorMenu)
end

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
assert(#posted==2)
click(panelTree,"Confirm Restart")
assert(#posted==3 and posted[3].confirmed==true and posted[3].menuId==10)

-- Both launcher providers use the production daemon HTTP contract. No menu
-- tree reads are allowed during search. Rendered IDs are epoch/window/revision bound.
local hud=require("./entries/hudlib.luau")
local hudRows
launcher={setResults=function(_,rows) hudRows=rows end}
local origGet=noctalia.state.get
local menuReads=0
noctalia.state.get=function(k)
    if k=="menu" then menuReads=menuReads+1 end
    return origGet(k)
end
set("finder",false)
set("hudContext",{epoch=1,id=10,windowId=23,source="fallback",appName="Demo"})
local sentBefore=#posted
hud.activate("\1action:0:23:10:old")
hud.activate("\1action:1:99:10:old")
hud.activate("\1action:1:23:9:old")
assert(#posted==sentBefore)
hud.activate("\1action:1:23:10:save")
assert(#posted==sentBefore+1 and posted[#posted].id==10 and posted[#posted].windowId==23)
set("finder",true)
hud.activate("\1action:1:23:10:save")
assert(#posted==sentBefore+1)
set("finder",false)
local origHttp=noctalia.http
local callbacks,requests={},{}
noctalia.http=function(req,cb)
    requests[#requests+1]=req
    callbacks[#callbacks+1]=cb
    return true
end
local hudEnv=setmetatable({}, {__index=_G})
assert(loadfile("entries/hud.luau","t",hudEnv))()
menuReads=0
hudEnv.onQuery("first")
hudEnv.onQuery("second")
assert(menuReads==0 and #requests==2)
assert(requests[2].url:find("/hud-search",1,true) and requests[2].body.query=="second")
assert(#requests[2].headers==2 and requests[2].headers[1]=="Content-Type: application/json"
    and requests[2].headers[2]:match("^X%-GlobalMenu%-Token: "))
callbacks[1]({ok=true,body={ok=true,menuId=10,windowId=23,rows={{id="old",title="Old"}}}})
assert(hudRows[1].title~="Old")
callbacks[2]({ok=true,body={ok=true,menuId=10,windowId=23,rows={{id="new",title="New"}}}})
assert(hudRows[1].title=="New")
set("finder",true)
assert(hudRows[1].id=="" and hudRows[1].title~="New")
set("finder",false)
hudEnv.onQuery("third")
set("hudContext",{epoch=1,id=11,windowId=23,source="gtk"})
callbacks[3]({ok=true,body={ok=true,menuId=10,windowId=23,rows={{id="stale",title="Stale"}}}})
assert(hudRows[1].title~="Stale")
noctalia.http=origHttp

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
assert(#errors==0,table.concat(errors,"; "))
print("widget overflow, panel actions, session confirmation, stale rows and HUD guards OK")
