-- Load the real widget, panel and HUD in isolated environments.
local state, watchers, config, bar, popup, request = {port=123,token="test"}, {}, {}, nil,nil,nil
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
local function entry(name)
    local env=setmetatable({noctalia=api,ui=ui,
        panel={render=function(x)popup=x end,close=function()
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
    set("menu",{app="app",appName="Test",source="shortcut",tree=t,id=id})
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
assert(arrow() and state.overflow.total==6)
config.bar_max_width=0
vertical=true
w.update()
assert(arrow() and state.overflow.total==3)
height=800
w.update()
assert(not arrow() and state.overflow.total==0)
local _,hud=entry("hudlib")
local result=hud.leafRow(state.menu,{label="Example",key="Menu:sub",path=""},true)
hud.activate(result.id)
assert(request.id==2 and request.key=="Menu:sub")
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
set("menu",{app="google-chrome",appName="Google Chrome",source="shortcut",tree=headings,id=3})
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
