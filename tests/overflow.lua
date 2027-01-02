-- Load the real widget, panel and HUD in isolated environments.
local state, watchers, config, bar, popup, request = {port=123,token="test"}, {}, {}, nil,nil,nil
config.logo_icon = ""
-- Retain the original appearance mode for historical overflow assertions.
config.app_indicator = "name"
config.show_fallback_window = true
config.show_fallback_session = true
state.features = {toplevels=true, fullscreen=true}
state.window = {}
local vertical, width, height = false, 1000, 252
local function set(k,v)
    state[k]=v
    for _,f in ipairs(watchers[k] or {}) do f(v) end
end
local function watch(k,f)
    watchers[k]=watchers[k] or {}
    table.insert(watchers[k], f)
end
local function noop() end
local ui=setmetatable({}, {__index=function(_,kind)
    return function(t,c) t.kind=kind; t.children=c or {}; return t end
end})
local panelEnv
local settings = {bar={main={start={"amancode22/global-menu:menubar"}, capsule_padding=0}}}
local outputScale = 2
local api={
    state={get=function(k) return state[k] end,set=set,watch=watch},
    getConfig=function(k) return config[k] end,getSetting=function(key)return settings[key] end,nowMs=function() return 123 end,
    outputs=function() return {{name="other",width=30},{name="here",width=width,height=height,scale=outputScale}} end,
    setUpdateInterval=noop, json={encode=function(x)return x end},
    togglePanel=function() panelEnv.onOpen() end,
    http=function(req) request=req.body return true end
}
local modules = {}
local function localRequire(name)
    local path = name:gsub("^%./", "")
    if modules[path] == nil then modules[path] = assert(loadfile(path))() end
    return modules[path]
end
local function entry(name)
    local env=setmetatable({noctalia=api,ui=ui,require=localRequire,
        panel={render=function(x)popup=x end,setNeedsFrameTick=noop,close=function()
            assert(request, "panel closed before submitting command")
            panelEnv.onClose()
        end},
        barWidget={isVertical=function()return vertical end,outputName=function()return "here" end,
            setVisible=noop, render=function(x) bar=x end}}, {__index=_G})
    local fn=assert(loadfile("entries/"..name..".luau","t",env))
    return env,fn()
end
local w=entry("widget")
panelEnv=entry("panel")
local function menu(id)
    local t={}
    for i,label in ipairs({"File","Edit","View","Tools","Window","Help"}) do
        t[i]={label=label,key=label,enabled=true,children={{label="Sub",children={{label="Cmd",key="key"..i,enabled=true}}}}}
    end
    set("menu",{app="app",appName="Test",source="shortcut",tree=t,id=id,windowId=7,epoch=1})
end
local function arrow()
    for _,v in ipairs(bar.children) do if v.key=="menu-more" then return v end end
end
local function rows()return popup.children[#popup.children].children end
menu(1)
assert(not arrow(), "outputs already use logical pixels")
width=400
w.update()
assert(arrow() and state.overflow.total==4, "reserve arrow space")
config.max_menus=1
w.onConfigChanged()
assert(state.overflow.total==5)
arrow().onClick()
assert(#rows()==5)
menu(2)
assert(state.openMenu=="__overflow__" and #rows()==5)
rows()[5].onClick()
rows()[1].onClick()
rows()[1].onClick()
assert(request.id==2 and request.key=="key6" and request.cmd=="activate")
config.max_menus=0
config.bar_max_width=40
w.onConfigChanged()
assert(arrow() and state.overflow.total==7 and state.overflow.labels[1]=="__app__",
    "clipped application menu remains accessible through overflow")
config.bar_max_width=0
vertical=true
w.update()
assert(arrow() and state.overflow.total==3)
height=800
w.update()
assert(not arrow() and state.overflow.total==0)
local _,hud=entry("hudlib")
set("hudContext",{epoch=1,id=2,windowId=7,source="shortcut"})
hud.activate("\1action:1:7:2:Menu:sub")
assert(request.id==2 and request.windowId==7 and request.key=="Menu:sub" and request.hud==true)
local previous=request
hud.activate("\1action:0:7:2:Menu:sub")
assert(request==previous, "stale HUD epoch must be refused")
print("Widget, overflow, panel and HUD callbacks passed")

-- Fedora 44, niri, 1920x1080 at 125%. The screenshot has three icons
-- before Chrome and a center section clipping the strip near logical x=688.
vertical, width, height, outputScale=false,1536,864,1.25
settings.bar.main={start={"launcher","files","chat","gm"},center={"clock"},
                   padding=14,thickness=34,widget_spacing=6}
settings.widget={gm={type="amancode22/global-menu:menubar"}}
w.onConfigChanged()
set("menuDebug",true)
local labels={"File","Edit","View","Navigate","Bookmarks","Tabs","Tab Groups","Window","Help"}
local headings={}
for i,label in ipairs(labels) do
    headings[i]={label=label,children={{label="Child",children={{label="Action",key="chrome"..i,enabled=true}}}}}
end
set("menu",{app="google-chrome",appName="Google Chrome",source="shortcut",tree=headings,id=3,windowId=7,epoch=1})
assert(arrow() and state.overflow.count==6 and state.overflow.total==3)
assert(state.layoutDebug.used+36<=state.layoutDebug.budget and state.layoutDebug.budget<=576)
arrow().onClick()
assert(#rows()==3)
rows()[1].onClick()
rows()[1].onClick()
rows()[1].onClick()
assert(request.id==3 and request.key=="chrome7")
settings.bar.main.font_scale=1.3
w.onConfigChanged()
assert(state.overflow.total>3)
settings.bar.main.font_scale=1
settings.bar.main.margin_ends="10%"
w.onConfigChanged()
assert(state.overflow.total>3)
settings.bar=nil
w.onConfigChanged()
assert(arrow() and state.layoutDebug.budget==512)
arrow().onClick()
width=3000
w.update()
assert(not arrow() and state.openMenu~="__overflow__")
config.bar_max_width=480
w.onConfigChanged()
assert(arrow() and state.layoutDebug.budget==480)
print("Chrome clipping, layout changes and overflow activation passed")

-- Only a real native export can supply the synthetic application Quit.
local function applicationAction(source, enabled)
    set("menu",{app="app",appName="Test",source=source,id=4,windowId=7,epoch=1,
        tree={{label="File",key="File",children={{label="Quit",key="exit",enabled=enabled}}}}})
    set("openMenu","__app__")
    panelEnv.onOpen()
    request=nil
    rows()[#rows()].onClick()
    assert(request.id==4 and request.windowId==7)
    return request
end
for _,source in ipairs({"fallback","shortcut","atspi"}) do
    local cmd=applicationAction(source,true)
    assert(cmd.cmd=="window" and cmd.action=="close")
end
for _,source in ipairs({"dbusmenu","gtk"}) do
    local cmd=applicationAction(source,true)
    assert(cmd.cmd=="activate" and cmd.key=="exit")
    assert(applicationAction(source,false).action=="close")
end

-- The service must not lose pre-hello debug requests or trust stale streams.
local now, streams, sent, errors = 1, {}, {}, 0
api.nowMs=function() return now end
api.pluginDir=function() return "/plugin" end
api.pluginDataDir=function() return "/data" end
api.readFile=noop
api.log=noop
api.notifyError=function() errors=errors+1 end
api.runStream=function(_,cb) table.insert(streams,cb); return true end
api.json.decode=function(x) return x end
api.http=function(r) table.insert(sent,r.body) end
local service=entry("service")
service.onIpc("debug-on")
assert(#sent==0)
for i=1,3 do
    streams[i]({type="hello",port=i,token="test"})
    assert(state.port==i and sent[#sent-1].cmd=="debug" and sent[#sent-1].enabled)
    if i>1 then
        streams[i-1]({type="hello",port=999})
        assert(state.port==i)
    end
    now=now+18000
    service.update()
end
assert(#streams==3 and errors==1 and state.port==nil)
print("Service debug replay and bounded restart passed")

-- Discovery Shield lifecycle in service.luau and rendering in shield.luau.
local sState, sWatchers, sCfg, sSent, sNotifs, sErrs = {menu={windowId=1,app="app",appName="App",tree={{label="File"}}}}, {}, {accessible_menus=false, highlight_color="primary"}, {}, {}, {}
local sStreams, sLayerCalls, sLayerShown, sSubCb = {}, {}, false, nil
local sNow = 1000
local function sSet(k,v)
    sState[k]=v
    for _,f in ipairs(sWatchers[k] or {}) do f(v) end
end
local function sWatch(k,f)
    sWatchers[k]=sWatchers[k] or {}
    table.insert(sWatchers[k], f)
end
local sApi = {
    state={get=function(k) return sState[k] end, set=sSet, watch=sWatch},
    getConfig=function(k) return sCfg[k] end,
    getSetting=function() return nil end,
    nowMs=function() return sNow end,
    pluginDir=function() return "/plugin" end,
    pluginDataDir=function() return "/data" end,
    readFile=noop, log=noop,
    outputs=function() return {{name="winit", width=960, height=720, scale=1.25}} end,
    appIconPath=function() return "/icon.png" end,
    setUpdateInterval=noop,
    notify=function(t,m) table.insert(sNotifs, {t,m}) end,
    notifyError=function(t,m) table.insert(sErrs, {t,m}) end,
    json={encode=function(x) return x end, decode=function(x) return x end},
    runStream=function(_,cb) table.insert(sStreams, cb); return true end,
    runAsync=noop,
    http=function(r) table.insert(sSent, r.body); return true end,
    togglePanel=noop,
    layer={
        configure=function(id, props) table.insert(sLayerCalls, {"cfg", id, props}) end,
        show=function(id) sLayerShown=true; table.insert(sLayerCalls, {"show", id}) end,
        hide=function(id) sLayerShown=false; table.insert(sLayerCalls, {"hide", id}) end,
    },
    compositor={
        subscribe=function(opts, cb)
            assert(type(opts)=="table" and type(opts.events)=="table" and #opts.events>0)
            sSubCb=cb
            return true
        end,
    },
}
local shieldTree, shieldInterval = nil, nil
local sApiShield = setmetatable({
    setUpdateInterval=function(ms) shieldInterval=ms end,
}, {__index=sApi})
local function sEntry(name, extraApi)
    local env = setmetatable({
        noctalia=extraApi or sApi,
        ui=ui,
        layer={
            render=function(t) shieldTree=t end,
            outputName=function() return "winit" end,
        },
    }, {__index=_G})
    local fn = assert(loadfile("entries/"..name..".luau","t",env))
    return env, fn()
end

local svc = sEntry("service")
local shd = sEntry("shield", sApiShield)
assert(shieldInterval==1000 and not sLayerShown)
local stream = sStreams[1]
stream({type="hello", port=42, token="tok"})

-- accessible_menus=false must ignore active discovery events.
stream({type="discovery", state="active", generation=1, app="notion", appName="Notion", windowId=1, workspaceId=1, output="winit", stage="starting", detail="Preparing"})
assert(not sLayerShown and sState.discovery==nil)

-- Enable accessible_menus and emit indeterminate then determinate progress.
sCfg.accessible_menus = true
sCfg.highlight_color = "secondary"
stream({type="discovery", state="active", generation=2, app="notion", appName="Notion", windowId=1, workspaceId=1, output="winit", stage="starting", detail="Preparing"})
assert(sLayerShown and sState.discovery.generation==2 and shieldInterval==120)
assert(shieldTree.width==960 and shieldTree.height==720, "shield root must use full output dimensions")

-- Out-of-order older generation must be ignored.
stream({type="discovery", state="active", generation=1, app="other", appName="Other", windowId=1, workspaceId=1, output="winit"})
assert(sState.discovery.generation==2 and sState.discovery.app=="notion")

-- Determinate event drops idle animation polling to 1000ms.
stream({type="discovery", state="active", generation=2, app="notion", appName="Notion", windowId=1, workspaceId=1, output="winit", stage="inspecting", detail="Reading menu 3 of 6", current=3, total=6})
assert(shieldInterval==1000 and sState.discovery.current==3 and sState.discovery.total==6)

-- Find Cancel button on rendered card and verify accent propagation.
local function findKey(node, key)
    if type(node)~="table" then return nil end
    if node.key==key then return node end
    for _,ch in ipairs(node.children or {}) do
        local hit = findKey(ch, key)
        if hit then return hit end
    end
end
assert(shieldTree.fill=="secondary/0.24")
local originalOutputs = sApi.outputs
sApi.outputs = function() return {{name="winit",width=244,height=224}} end
shd.render()
assert(findKey(shieldTree, "shield-card").width==228)
sApi.outputs = originalOutputs
local cancelBtn = findKey(shieldTree, "shield-cancel")
assert(cancelBtn and type(cancelBtn.onClick)=="function", "Cancel button must be clickable")
-- Click Cancel -> hides shield, marks gen 2 dismissed, posts cancelDiscovery.
cancelBtn.onClick()
assert(not sLayerShown and sState.discovery==nil)
assert(sSent[#sSent].cmd=="cancelDiscovery" and sSent[#sSent].generation==2)

-- Stale/dismissed generation 2 must NOT reopen shield.
stream({type="discovery", state="active", generation=2, app="notion", appName="Notion", windowId=1, workspaceId=1, output="winit", stage="inspecting", detail="Late", current=4, total=6})
assert(not sLayerShown and sState.discovery==nil)

-- Completion toast for active gen 3.
stream({type="discovery", state="active", generation=3, app="notion", appName="Notion", windowId=1, workspaceId=1, output="winit", stage="scanning", detail="Scan"})
assert(sLayerShown)
stream({type="discovery", state="done", generation=3, app="notion", appName="Notion"})
assert(not sLayerShown and #sNotifs==1 and sNotifs[1][2]:find("Notion", 1, true))

-- Failure toast for active gen 4.
stream({type="discovery", state="active", generation=4, app="notion", appName="Notion", windowId=1, workspaceId=1, output="winit", stage="scanning", detail="Scan"})
stream({type="discovery", state="failed", generation=4, app="notion", appName="Notion", reason="Timeout"})
assert(not sLayerShown and #sErrs==1 and sErrs[1][2]:find("Timeout", 1, true))

stream({type="command-result",ok=false,label="PRIVATE_CANARY",error="PRIVATE_CANARY"})
assert(#sErrs==2 and not sErrs[2][2]:find("PRIVATE_CANARY",1,true))

-- Unrelated workspace notifications require daemon-side focus proof.

stream({type="discovery", state="active", generation=5, app="notion", appName="Notion", windowId=1, workspaceId=1, output="winit", stage="scanning", detail="Scan"})
assert(sLayerShown)
assert(sSubCb == nil)
stream({type="discovery", state="cancelled", generation=5})

-- Focus change clears active gen 6.
stream({type="discovery", state="active", generation=6, app="notion", appName="Notion", windowId=1, workspaceId=1, output="winit", stage="scanning", detail="Scan"})
assert(sLayerShown)
stream({type="menu", windowId=99, app="other", appName="Other", source="fallback", tree={{label="Window"}}, id=7})
assert(not sLayerShown and sState.discovery==nil)

-- Disabling accessible_menus clears active gen 7 and cancels daemon.
stream({type="discovery", state="active", generation=7, app="other", appName="Other", windowId=99, workspaceId=1, output="winit", stage="scanning", detail="Scan"})
assert(sLayerShown)
sCfg.accessible_menus = false
svc.onConfigChanged()
assert(not sLayerShown and sSent[#sSent-1].cmd=="cancelDiscovery" and sSent[#sSent-1].generation==7)

-- Daemon heartbeat loss clears active gen 8.
sCfg.accessible_menus = true
stream({type="discovery", state="active", generation=8, app="other", appName="Other", windowId=99, workspaceId=1, output="winit", stage="scanning", detail="Scan"})
assert(sLayerShown)
sNow = sNow + 20000
svc.update()
assert(not sLayerShown and sState.discovery==nil)

-- A restarted stream can reuse gen 2. Old progress and clicks are inert.
local fresh = sStreams[#sStreams]
fresh({type="hello",port=43,token="new"})
local reused = {type="discovery",state="active",generation=2,workspaceId=1,output="winit"}
fresh(reused)
assert(sLayerShown and sSent[#sSent].cmd=="shieldReady")
stream({type="discovery",state="done",generation=2})
cancelBtn.onClick()
assert(sLayerShown)
local hide = sApi.layer.hide
sApi.layer.hide = function() return false end
fresh({type="discovery",state="done",generation=2})
assert(sLayerShown)
sApi.layer.hide = hide
svc.update()
assert(not sLayerShown)
local show = sApi.layer.show
sApi.layer.show = function() error("unavailable") end
fresh({type="discovery",state="active",generation=3,workspaceId=1,output="winit"})
assert(not sLayerShown and sSent[#sSent].cmd=="cancelDiscovery")
sApi.layer.show = show
fresh({type="discovery",state="active",generation=4,workspaceId=1,output="missing"})
assert(not sLayerShown and sSent[#sSent].cmd=="cancelDiscovery")
fresh({type="discovery",state="active",generation=5,workspaceId=1,output="winit"})
assert(sLayerShown)
fresh("GLOBAL_MENU_STREAM_EXIT")
assert(not sLayerShown and sState.port==nil)
fresh({type="discovery",state="active",generation=6,workspaceId=1,output="winit"})
assert(not sLayerShown)
-- A daemon that delivered its hello and then exited is respawned at the very
-- next update tick, without waiting out the 15 s heartbeat silence window.
local streamsBeforeExit = #sStreams
sNow = sNow + 1000
svc.update()
assert(#sStreams == streamsBeforeExit + 1 and sState.port == nil,
    "a started daemon's exit must respawn at the next tick")
-- onExit clears active gen 9.
sStreams[#sStreams]({type="discovery", state="active", generation=9, app="other", appName="Other", windowId=99, workspaceId=1, output="winit", stage="scanning", detail="Scan"})
assert(sLayerShown)
svc.onExit(nil, "shutdown")
assert(not sLayerShown and sState.discovery==nil)


-- Fresh service init must unconditionally hide any stale Discovery Shield from a prior instance,
-- and retry on update() if that initial hide fails.
do
    local initHides = 0
    local initFail = true
    local initLogs = {}
    local initHttpCalls = 0
    local initHttpFail = true
    local initStreams = {}
    local initState = {}
    local initApi = {
        pluginDataDir = function() return "/tmp/gm-init" end,
        pluginDir = function() return "/tmp/plugin" end,
        log = function(m) initLogs[#initLogs+1] = m end,
        notifyError = function() end,
        nowMs = function() return 1000 end,
        setUpdateInterval = function() end,
        getConfig = function(k) return k == "accessible_menus" end,
        outputs = function() return {{name="winit", width=1280, height=720}} end,
        json = {
            encode = function(t) return t end,
            decode = function(v) return v end,
        },
        state = {
            get = function(k) return initState[k] end,
            set = function(k, v) initState[k] = v end,
            watch = function() end,
        },
        layer = {
            configure = function() return true end,
            show = function() return true end,
            hide = function(name)
                if name == "shield" then
                    initHides = initHides + 1
                    if initFail then return false end
                end
                return true
            end,
        },
        runStream = function(_cmd, cb)
            initStreams[#initStreams+1] = cb
            return #initStreams
        end,
        runAsync = function() end,
        http = function(_req, cb)
            initHttpCalls = initHttpCalls + 1
            if cb then cb({ ok = not initHttpFail, status = initHttpFail and 503 or 200 }) end
            return true
        end,
    }
    local initEnv = setmetatable({ noctalia = initApi }, { __index = _G })
    assert(loadfile("entries/service.luau", "t", initEnv))()
    assert(initHides >= 1, "fresh service init must unconditionally attempt to hide stale shield")
    local beforeRetry = initHides
    initFail = false
    initEnv.update()
    assert(initHides == beforeRetry + 1, "failed initial shield hide must retry on update()")
    initEnv.update()
    assert(initHides == beforeRetry + 1, "cleared shield must not keep retrying on update()")
    -- Verify cancelDiscovery retries once on HTTP failure and logs when exhausted.
    initStreams[1]({ type = "hello", port = 5555, token = "tok" })
    initHttpCalls = 0
    initStreams[1]({ type = "discovery", state = "active", generation = 1, workspaceId = 1, output = "missing" })
    assert(initHttpCalls == 2, "cancelDiscovery should retry once on HTTP failure")
    assert(initLogs[#initLogs] and initLogs[#initLogs]:find("cancelDiscovery failed", 1, true),
        "exhausted cancelDiscovery retry must log failure")
end

print("Discovery Shield lifecycle and rendering passed")
