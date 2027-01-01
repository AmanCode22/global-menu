#!/usr/bin/env python3
"""Offline test of the daemon: chunked emission, tree serialization,
loopback HTTP authentication, and login1 session actions."""

import io
import json
import sys
import threading
import types

sys.path.insert(0, '.')

# stub dbus/gi so the daemon module imports without a session bus
dbus_stub = types.ModuleType('dbus')
dbus_stub.exceptions = types.SimpleNamespace(DBusException=Exception)
dbus_service = types.ModuleType('dbus.service')
dbus_service.Object = object
dbus_service.BusName = lambda *a, **kw: None
dbus_service.method = lambda *a, **kw: (lambda fn: fn)
dbus_service.signal = lambda *a, **kw: (lambda fn: fn)
sys.modules['dbus.service'] = dbus_service
dbus_stub.service = dbus_service
dbus_stub.SessionBus = lambda: None
dbus_stub.Array = None
dbus_stub.Dictionary = None
dbus_stub.Struct = None
dbus_stub.UInt32 = None
dbus_stub.String = None
dbus_stub.Boolean = bool
dbus_stub.ObjectPath = None
dbus_stub.Interface = None
sys.modules['dbus'] = dbus_stub
glib_mainloop = types.ModuleType('dbus.mainloop.glib')
glib_mainloop.DBusGMainLoop = lambda **kw: None
sys.modules['dbus.mainloop'] = types.ModuleType('dbus.mainloop')
sys.modules['dbus.mainloop.glib'] = glib_mainloop
gi = types.ModuleType('gi')
repository = types.ModuleType('gi.repository')


class _GLib(object):
    @staticmethod
    def idle_add(fn, *a, **kw):
        return 0

    @staticmethod
    def timeout_add(*a, **kw):
        return 0

    @staticmethod
    def io_add_watch(*a, **kw):
        return 0

    @staticmethod
    def source_remove(*a):
        pass

    MainLoop = lambda self=None: types.SimpleNamespace(run=lambda: None,
                                                       quit=lambda: None)


class _DesktopAppInfo(object):
    @staticmethod
    def new(name):
        return None


repository.GLib = _GLib
repository.Gio = types.SimpleNamespace(DesktopAppInfo=_DesktopAppInfo)
repository.GioUnix = types.SimpleNamespace(DesktopAppInfo=_DesktopAppInfo)
gi.repository = repository
sys.modules['gi'] = gi
sys.modules['gi.repository'] = repository

import importlib.util
spec = importlib.util.spec_from_file_location('gmd', 'globalmenu_daemon.py')
gmd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gmd)

# --- chunked emission ------------------------------------------------------
captured = io.StringIO()
real_stdout = sys.stdout
sys.stdout = captured
out = gmd.StdoutBridge()
big = [{'label': 'Item %d' % i, 'key': 'k%d' % i,
        'children': [{'label': 'x' * 200}]} for i in range(400)]
out.emit_menu('org.test.App', 'App', 'dbusmenu', big, window_id=77)
out.emit_menu('small.app', 'Small', 'fallback', [{'label': 'Session'}])
sys.stdout = real_stdout

lines = [line for line in captured.getvalue().splitlines() if line]
parsed = [json.loads(line) for line in lines]
first = parsed[0]
assert first['windowId'] == 77, first
assert first['chunks'] > 1, 'expected chunking'
body = ''.join(p['body'] for p in parsed[:first['chunks']])
tree = json.loads(body)
assert len(tree) == len(big), 'tree must reassemble'
assert parsed[first['chunks']]['tree'], 'small menu must be unchunked'
print('chunking OK: %d parts, reassembled %d items, small unchunked'
      % (first['chunks'], len(tree)))

# --- node dict conversion ---------------------------------------------------
from treelib import Tree
from menu_item import DbusAppMenuItem

t = Tree()
root_item = DbusAppMenuItem([0, {}, []], [])
t.create_node('', 'rootnode', data=root_item)
file_item = DbusAppMenuItem([1, {'label': 'File'}, []], [])
t.create_node('File', 1, 'rootnode', data=file_item)
open_item = DbusAppMenuItem([2, {'label': 'Open', 'enabled': 1,
                                 'shortcut': [['ctrl'], 'o']}, []], ['File'])
t.create_node('Open', 2, 1, data=open_item)
sep_item = DbusAppMenuItem([3, {'type': 'separator'}, []], ['File'])
sep_item.separator = True
t.create_node('', 3, 1, data=sep_item)
quit_item = DbusAppMenuItem([4, {'label': 'Quit'}, []], ['File'])
t.create_node('Quit', 4, 1, data=quit_item)

payload = gmd.GlobalMenuDaemon.tree_payload(types.SimpleNamespace(tree=t))
assert payload[0]['label'] == 'File', payload
assert payload[0]['key'] == 'File'
kids = payload[0]['children']
assert kids[0]['label'] == 'Open' and kids[0]['accel'], kids
assert {'separator': True} in kids
assert kids[-1]['label'] == 'Quit'
assert kids[-1]['key'].startswith('File'), kids[-1]
print('tree payload OK:', json.dumps(payload)[:120], '...')

# mnemonic markers are stripped from labels; keys stay raw for activation
t = Tree()
t.create_node('', 'rootnode', data=DbusAppMenuItem([0, {}, []], []))
edit_item = DbusAppMenuItem([1, {'label': '_Edit'}, []], [])
t.create_node('_Edit', 1, 'rootnode', data=edit_item)
amp_item = DbusAppMenuItem([2, {'label': 'Save & Close',
                                'shortcut': [['Control', 'Shift', 's']]}, []],
                           ['_Edit'])
t.create_node('Save & Close', 2, 1, data=amp_item)
under_item = DbusAppMenuItem([3, {'label': 'snake__case'}, []], ['_Edit'])
t.create_node('snake__case', 3, 1, data=under_item)
payload = gmd.GlobalMenuDaemon.tree_payload(types.SimpleNamespace(tree=t))
assert payload[0]['label'] == 'Edit', payload
assert payload[0]['key'] == '_Edit', 'activation key must stay raw'
kids = payload[0]['children']
assert kids[0]['label'] == 'Save & Close', 'a literal & must survive'
assert kids[1]['label'] == 'snake_case', kids[1]
gmd._add_accel_labels(payload)
assert kids[0]['accelLabel'] == 'Control+Shift+s', kids[0]
assert 'accelLabel' not in kids[1]
assert gmd.accel_label('<Primary>Page_Up') == 'Primary+Page Up'
assert gmd.accel_label('<Control>+') == 'Control++'
assert gmd.accel_label('<Control><Shift>+') == 'Control+Shift++'
assert gmd.accel_label('<Control>') == 'Control'
print('label cleanup + accelLabel OK')

# --- wayland self-pipe drain must never block ------------------------------
from waybridge import WaylandBridge, Toplevel

bridge = WaylandBridge()
bridge._enqueue('update', None)
done = threading.Event()


def _drain():
    bridge.drain()
    done.set()


threading.Thread(target=_drain, daemon=True).start()
assert done.wait(1.0), 'WaylandBridge.drain() blocked on the self-pipe'
assert bridge._queue == [], 'drain must consume queued events'

# losing activation must not clear focus: the plugin popup steals it
win = Toplevel(7)
bridge.focused_wid = 7
win.activated = False
bridge._maybe_focus(win)
assert bridge.focused_wid == 7, 'deactivation must keep the last focused app'
print('non-blocking wayland drain + focus persistence OK')

# --- desktop flag: explicit capability states (unknown WM / deactivation) -----
bridge.toplevels = {7: win}
sent = []
probe = object.__new__(gmd.GlobalMenuDaemon)
probe.wayland = bridge
probe.out = types.SimpleNamespace(line=sent.append)
probe._last_window_state = None
probe._last_desktop = None
probe._last_desktop_state = None
probe._desktop_query_result = None
probe._desktop_query_state = 'unknown'
probe._desktop_query_failures = 0
bridge.umbriel = False   # protocol-only unknown compositor
bridge.workspace_provider = None
bridge.has_toplevels = lambda: True
# Deactivation alone (e.g. launcher/overlay focus) must NOT report empty desktop
win.activated = False
win.minimized = False
probe._emit_window_state()
assert sent[-1]['desktop'] is False and sent[-1]['desktopState'] == 'unsupported', sent
# Zero non-minimized toplevels on unknown compositor -> safe empty desktop
win.minimized = True
probe._emit_window_state()
assert sent[-1]['desktop'] is True and sent[-1]['desktopState'] == 'unsupported', sent
win.minimized = False
bridge.toplevels = {}
probe._emit_window_state()
assert sent[-1]['desktop'] is True and sent[-1]['desktopState'] == 'unsupported', sent
# Restore window and verify unchanged state is not re-sent
bridge.toplevels = {7: win}
win.activated = True
probe._emit_window_state()
assert sent[-1]['desktop'] is False, sent
count_before = len(sent)
probe._emit_window_state()
assert len(sent) == count_before, 'unchanged state must not be re-sent'
# Missing foreign-toplevel protocol degrades gracefully to unsupported
bridge.has_toplevels = lambda: False
probe._emit_window_state()
assert sent[-1]['desktop'] is False and sent[-1]['desktopState'] == 'unsupported', sent
bridge.has_toplevels = lambda: True
print('desktop flag OK')

# Universal workspace-provider helpers: panel/launcher focus is not an empty desktop
from waybridge import hyprland_desktop, niri_desktop, sway_desktop, umbriel_desktop, query_workspace_desktop
ws = [{'id': 'eDP-1:1', 'output': 'eDP-1', 'focused': True},
      {'id': 'eDP-1:2', 'output': 'eDP-1', 'focused': False}]
foot = {'workspace': 'eDP-1:1', 'output': 'eDP-1', 'minimized': False}
elsewhere = {'workspace': 'eDP-1:2', 'output': 'eDP-1', 'minimized': False}
assert umbriel_desktop([foot, elsewhere], ws) is False
assert umbriel_desktop([elsewhere], ws) is True, 'empty focused workspace'
assert umbriel_desktop([dict(foot, minimized=True), elsewhere], ws) is True, \
    'all minimized counts as empty'
assert umbriel_desktop([dict(foot, workspace='', scratchpad='term')], ws) is True
assert umbriel_desktop([{'workspace': '', 'output': 'eDP-1', 'pinned': True}], ws) is False
assert umbriel_desktop([foot], []) is None, 'no focused workspace: no answer'
assert umbriel_desktop({}, ws) is None
assert umbriel_desktop([foot], [None]) is None
assert umbriel_desktop([foot], [ws[0], ws[0]]) is None
# Niri workspace check
assert niri_desktop([{'workspace_id': 1}], [{'id': 1, 'is_focused': True}]) is False
assert niri_desktop([{'workspace_id': 2}], [{'id': 1, 'is_focused': True}]) is True
assert niri_desktop([{'workspace_id': 1}], []) is None
# Sway/i3 workspace check
assert sway_desktop({'type': 'root', 'nodes': [{'type': 'workspace', 'focused': True, 'nodes': [{'type': 'con'}]}]}) is False
assert sway_desktop({'type': 'root', 'nodes': [{'type': 'workspace', 'focused': True, 'nodes': [], 'floating_nodes': []}]}) is True
assert sway_desktop({'type': 'root', 'nodes': [{'type': 'workspace', 'focused': False, 'nodes': []}]}) is None
# Hyprland workspace check
assert hyprland_desktop({'id': 1}, [{'workspace': {'id': 1}, 'mapped': True, 'hidden': False}]) is False
assert hyprland_desktop({'id': 1}, [{'workspace': {'id': 1}, 'mapped': True, 'hidden': True}]) is True
assert hyprland_desktop({'id': 1}, [{'workspace': {'id': 2}, 'mapped': True}]) is True
assert hyprland_desktop({}, []) is None
assert query_workspace_desktop('unknown-wm') is None
# Adapter identity is exact and unique across the entire window listing.
identity = ('demo', 'Demo')
a = {'app_id': 'demo', 'title': 'Demo', 'workspace_id': 1}
b = {'app_id': 'other', 'title': 'Other', 'workspace_id': 2}
focused1 = [{'id': 1, 'is_focused': True}]
focused2 = [{'id': 2, 'is_focused': True}]
assert niri_desktop([a, b], focused1, identity) == (False, True)
assert niri_desktop([a, b], focused2, identity) == (False, False)
assert niri_desktop([a, dict(a, workspace_id=2)], focused1, identity) == (False, False)
assert niri_desktop([a], focused1, ('demo', 'Wrong')) == (False, False)
assert hyprland_desktop({'id': 1}, [{'class': 'demo', 'title': 'Demo', 'workspace': {'id': 1}}], identity) == (False, True)
assert umbriel_desktop([dict(foot, app_id='demo', title='Demo')], ws, identity) == (False, True)
assert sway_desktop({'type': 'workspace', 'focused': True, 'nodes': [
    {'type': 'con', 'app_id': 'demo', 'name': 'Demo'}]}, identity) == (False, True)
# the daemon prefers any active workspace provider's answer over "nothing activated"
for prov in ('umbriel', 'niri', 'sway', 'hyprland'):
    probe._last_desktop = None
    probe._desktop_query_result = False
    bridge.workspace_provider = prov
    win.activated = False
    probe._emit_window_state()
    assert sent[-1]['desktop'] is False, f'overlay focus is not a desktop on {prov}'
# transient IPC failures (None) retain state briefly, then expire to fallback
probe._desktop_query_result = False
probe._desktop_query_failures = 0
bridge.workspace_provider = 'niri'
probe._desktop_query_running = False
probe._desktop_query_again = False
probe._last_desktop = False
probe._workspace_desktop_answered(None)
assert probe._desktop_query_result is False, 'first transient None keeps prior answer'
probe._workspace_desktop_answered(None)
assert probe._desktop_query_result is False, 'second transient None keeps prior answer'
win.activated = False
win.minimized = False
probe._workspace_desktop_answered(None)
assert probe._desktop_query_result is None and probe._desktop_query_state == 'stale', \
    'third failure marks workspace state stale'
assert sent[-1]['desktopState'] == 'stale' and sent[-1]['desktop'] is False, \
    'stale fallback must not infer empty desktop solely from deactivation'
# zero toplevels while stale -> empty desktop
bridge.toplevels = {}
probe._emit_window_state()
assert sent[-1]['desktop'] is True and sent[-1]['desktopState'] == 'stale'
bridge.toplevels = {7: win}
probe._workspace_desktop_answered(False)
assert probe._desktop_query_result is False and probe._desktop_query_state == 'known'
assert probe._desktop_query_failures == 0

# detect_workspace_provider ignores stale sockets, rejects conflicts, honors override
import os
from waybridge import (
    detect_workspace_provider, _niri_ipc, _sway_ipc,
    EXT_WORKSPACE_IFACE, EXT_TOPLEVEL_LIST_IFACE, MANAGER_IFACE,
)
old_env = dict(os.environ)
try:
    os.environ.pop('GLOBAL_MENU_FOCUS_PROVIDER', None)
    os.environ.pop('HYPRLAND_INSTANCE_SIGNATURE', None)
    os.environ['NIRI_SOCKET'] = '/nonexistent/stale.sock'
    os.environ['SWAYSOCK'] = '/live/sway.sock'
    assert detect_workspace_provider(exists=lambda p: p == '/live/sway.sock') == 'sway'
    # Conflicting live sockets without explicit override -> safe None fallback
    os.environ['NIRI_SOCKET'] = '/live/niri.sock'
    assert detect_workspace_provider(exists=lambda p: p.startswith('/live/')) is None
    # Explicit override selects one unambiguously
    os.environ['GLOBAL_MENU_FOCUS_PROVIDER'] = 'niri'
    assert detect_workspace_provider(exists=lambda p: False) == 'niri'
    os.environ['GLOBAL_MENU_FOCUS_PROVIDER'] = 'unknown'
    assert detect_workspace_provider(exists=lambda p: True) is None
finally:
    os.environ.clear()
    os.environ.update(old_env)

# dynamic registry capability discovery (protocol-first, no WM name assumptions)
bridge.protocols = {}
bridge._send = lambda *a, **k: None
bridge._on_global(bridge._pack_uint(1) + bridge._pack_string(MANAGER_IFACE) + bridge._pack_uint(1))
bridge._on_global(bridge._pack_uint(2) + bridge._pack_string(EXT_WORKSPACE_IFACE) + bridge._pack_uint(1))
bridge._on_global(bridge._pack_uint(3) + bridge._pack_string(EXT_TOPLEVEL_LIST_IFACE) + bridge._pack_uint(1))
caps = bridge.capabilities()
assert caps['toplevels'] is True and caps['fullscreen'] is False, caps
assert caps['extWorkspace'] is True and caps['extToplevelList'] is True, caps

# malformed/non-list sway nodes and hyprland pinned multi-monitor window
assert sway_desktop({'type': 'root', 'nodes': 'bad'}) is None
assert sway_desktop({'type': 'root', 'nodes': [
    {'type': 'output', 'nodes': [
        {'type': 'workspace', 'focused': False, 'nodes': [{'type': 'con', 'focused': True}]}
    ]}
]}) is False
assert hyprland_desktop(
    {'id': 2, 'monitorID': 1},
    [{'workspace': {'id': 9}, 'monitor': 1, 'pinned': True, 'mapped': True, 'hidden': False}],
) is False

# real Unix socket framing: partial/empty/malformed replies never crash
import socket as _sock, tempfile as _tf, time as _tm
with _tf.TemporaryDirectory() as _d:
    _sp = os.path.join(_d, 'bad.sock')
    _srv = _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM)
    _srv.bind(_sp)
    _srv.listen(4)
    def _serve_bad():
        # 1) truncated i3-ipc header
        c, _ = _srv.accept(); c.recv(64); c.sendall(b'i3-ip'); c.close()
        # 2) oversized i3-ipc payload length
        import struct as _st
        c, _ = _srv.accept(); c.recv(64); c.sendall(b'i3-ipc' + _st.pack('<II', 99 * 1024 * 1024, 4)); c.close()
        # 3) malformed JSON on niri socket
        c, _ = _srv.accept(); c.recv(64); c.sendall(b'{bad json\n'); c.close()
        # 4) fragmented valid niri reply
        c, _ = _srv.accept(); c.recv(64); c.sendall(b'{"Ok":{"Win'); _tm.sleep(0.02); c.sendall(b'dows":[]}}\n'); c.close()
    _t = threading.Thread(target=_serve_bad, daemon=True); _t.start()
    assert _sway_ipc(_sp, 4) is None
    try:
        _sway_ipc(_sp, 4)
        raise AssertionError('oversized sway frame must raise ValueError')
    except ValueError:
        pass
    try:
        _niri_ipc(_sp, 'Windows')
        raise AssertionError('bad json must raise ValueError')
    except ValueError:
        pass
    assert _niri_ipc(_sp, 'Windows') == []
    _t.join(timeout=1)
    _srv.close()

bridge.workspace_provider = None
bridge.umbriel = False
# --- Review pass: freshness, bounded retries, gen/rev binding, shared deadline,
# --- activation safety on empty workspace, and disconnect invalidation --------
import time as _t2
timers = []
orig_timeout_add = gmd.GLib.timeout_add
orig_source_remove = gmd.GLib.source_remove
gmd.GLib.timeout_add = lambda ms, fn, *a: (timers.append((ms, fn, a)) or len(timers))
gmd.GLib.source_remove = lambda tid: True
try:
    probe._desktop_query_result = False
    probe._desktop_query_state = 'known'
    probe._desktop_query_time = _t2.monotonic()
    probe._desktop_query_failures = 0
    probe._desktop_retry_id = 0
    probe._desktop_query_gen = 5
    probe._window_state_rev = 10
    probe._desktop_query_running = False
    probe._desktop_query_again = False
    probe._last_desktop = False
    probe._last_desktop_state = 'known'
    bridge.workspace_provider = 'niri'
    bridge.toplevels = {7: win}
    bridge.focused_wid = 7
    win.activated = False
    win.minimized = False
    timers.clear()
    # 1) Bounded failure retries scheduled at 200ms then 600ms, stale on 3rd
    probe._workspace_desktop_answered(None, gen=5, rev=10, provider='niri')
    assert len(timers) == 1 and timers[0][0] == 200 and probe._desktop_query_state == 'known'
    probe._desktop_retry_id = 0
    probe._workspace_desktop_answered(None, gen=5, rev=10, provider='niri')
    assert len(timers) == 2 and timers[1][0] == 600 and probe._desktop_query_state == 'known'
    probe._desktop_retry_id = 0
    probe._workspace_desktop_answered(None, gen=5, rev=10, provider='niri')
    assert probe._desktop_query_state == 'stale' and probe._desktop_query_result is None
    assert len(timers) == 2, 'no more retries after marking stale'
    # 2) Time-based freshness expiration without any failure event
    probe._desktop_query_failures = 0
    probe._desktop_query_result = False
    probe._desktop_query_state = 'known'
    probe._desktop_query_time = _t2.monotonic() - (gmd.DESKTOP_MAX_AGE_SEC + 1.0)
    probe._emit_window_state()
    assert probe._desktop_query_state == 'stale' and probe._desktop_query_result is None
    # 3) Delayed/obsolete (gen, rev, provider) replies are rejected
    probe._desktop_query_gen = 8
    probe._window_state_rev = 14
    probe._desktop_query_state = 'unknown'
    probe._workspace_desktop_answered(True, gen=7, rev=14, provider='niri')
    assert probe._desktop_query_result is None, 'stale gen rejected'
    probe._workspace_desktop_answered(True, gen=8, rev=13, provider='niri')
    assert probe._desktop_query_result is None, 'stale rev rejected (pre-coalesce event)'
    probe._workspace_desktop_answered(True, gen=8, rev=14, provider='sway')
    assert probe._desktop_query_result is None, 'mismatched provider rejected'
    probe._workspace_desktop_answered(True, gen=8, rev=14, provider='niri')
    assert probe._desktop_query_result is True and probe._desktop_query_state == 'known'
finally:
    gmd.GLib.timeout_add = orig_timeout_add
    gmd.GLib.source_remove = orig_source_remove

# 4) Shared end-to-end deadline across multi-request queries
from waybridge import query_niri_desktop, query_hyprland_desktop, query_umbriel_desktop
import waybridge as _wb
seen_deadlines = []
orig_niri = _wb._niri_ipc
orig_hypr = _wb._hyprland_ipc
orig_sub = _wb.subprocess.run
orig_exists = _wb.os.path.exists
try:
    os.environ['NIRI_SOCKET'] = '/fake/niri.sock'
    def _fake_niri(path, req, deadline=None):
        seen_deadlines.append(deadline)
        return []
    _wb._niri_ipc = _fake_niri
    query_niri_desktop()
    assert len(seen_deadlines) == 2 and seen_deadlines[0] is not None and seen_deadlines[0] == seen_deadlines[1]
    seen_deadlines.clear()
    os.environ['HYPRLAND_INSTANCE_SIGNATURE'] = 'sig'
    os.environ['XDG_RUNTIME_DIR'] = '/fake'
    _wb.os.path.exists = lambda p: True
    def _fake_hypr(path, req, deadline=None):
        seen_deadlines.append(deadline)
        return {'id': 1} if req == 'j/activeworkspace' else []
    _wb._hyprland_ipc = _fake_hypr
    query_hyprland_desktop()
    assert len(seen_deadlines) == 2 and seen_deadlines[0] is not None and seen_deadlines[0] == seen_deadlines[1]
    sub_timeouts = []
    def _fake_run(argv, capture_output=True, timeout=None, check=True):
        sub_timeouts.append(timeout)
        _t2.sleep(0.05)
        return types.SimpleNamespace(stdout=b'[]')
    _wb.subprocess.run = _fake_run
    query_umbriel_desktop()
    assert len(sub_timeouts) == 2 and sub_timeouts[1] < sub_timeouts[0], sub_timeouts
finally:
    _wb._niri_ipc = orig_niri
    _wb._hyprland_ipc = orig_hypr
    _wb.subprocess.run = orig_sub
    _wb.os.path.exists = orig_exists
    os.environ.pop('NIRI_SOCKET', None)
    os.environ.pop('HYPRLAND_INSTANCE_SIGNATURE', None)

# 5) Daemon dispatch rejects stale window/HUD/panel/shortcut actions on empty workspace
#    while still allowing them behind a Noctalia overlay on an occupied workspace
probe.out = types.SimpleNamespace(tree_seq=42, line=sent.append)
probe.source_name = 'shortcut'
probe.activate = lambda key, req_id=None, label=None: True
probe.wayland = bridge
bridge.toplevels = {7: win}
bridge.focused_wid = 7
bridge.window_action = lambda act: True
bridge.has_toplevels = lambda: True
bridge.workspace_provider = 'niri'
win.app_id, win.title = 'demo', 'Demo'
win.activated = False
probe._window_state_rev = 20
probe._desktop_query_gen = 20
probe._desktop_query_running = False
probe._desktop_query_again = False
target = (7, 'demo', 'Demo')
activation = {'cmd': 'activate', 'windowId': 7, 'menuId': 42, 'key': 'File'}
close_window = {'cmd': 'window', 'windowId': 7, 'action': 'close'}
probe._workspace_desktop_answered((True, False), gen=20, rev=20, provider='niri', target=target)
assert probe.handle_command(activation) is False
assert probe.handle_command(close_window) is False
assert probe.handle_command({'cmd': 'window', 'action': 'unminimize_all'}) is True
# An occupied workspace is insufficient unless it contains the unique target.
probe._workspace_desktop_answered((False, False), gen=20, rev=20, provider='niri', target=target)
assert probe.handle_command(activation) is False
probe._workspace_desktop_answered((False, True), gen=20, rev=20, provider='niri', target=target)
assert probe.handle_command(activation) is False, 'cached occupancy cannot authorize a silent switch'
assert probe.handle_command(close_window) is False
evidence = ('niri', 20, target)
assert probe.handle_command(activation, retained_evidence=evidence) is True
assert probe.handle_command(close_window, retained_evidence=evidence) is True
# Dispatch completion must reject an empty workspace even with unchanged revision.
reported = []
probe._report_command = lambda request, ok: reported.append(ok)
probe._finish_retained_command(activation, bridge, 'niri', 20, 42, target, (True, False))
assert reported == [False]
probe._finish_retained_command(activation, bridge, 'niri', 20, 42, target, (False, True))
assert reported == [False, True]
assert probe._needs_ambiguous_workspace_refresh()
win.activated = True
assert not probe._needs_ambiguous_workspace_refresh()
win.activated = False
# Switching workspaces while the new reply is delayed invalidates old evidence.
probe._window_state_rev += 1
probe._desktop_query_running = True
assert probe.handle_command(activation) is False
assert probe.handle_command(close_window) is False
probe._workspace_desktop_answered((False, True), gen=20, rev=20, provider='niri', target=target)
assert not probe._desktop_result_fresh()
probe._workspace_desktop_answered((True, False), gen=20, rev=21, provider='niri', target=target)
assert probe.handle_command(activation) is False
# A currently active window is safe even without an optional adapter.
bridge.workspace_provider = None
win.activated = True
assert probe.handle_command(activation) is True
win.activated = False
assert probe.handle_command(activation) is False
# Confirmed fallback session action works even on empty workspace
probe.source_name = 'fallback'
probe.fallback = types.SimpleNamespace(actions={'Session  »  Restart': ('session', 'reboot')}, execute=lambda k, a: True)
probe._desktop_query_result = True
assert probe.handle_command({'cmd': 'activate', 'windowId': 7, 'menuId': 42, 'key': 'Session  »  Restart', 'confirmed': False}) is False
assert probe.handle_command({'cmd': 'activate', 'windowId': 7, 'menuId': 42, 'key': 'Session  »  Restart', 'confirmed': True}) is True

# 6) Disconnect immediately clears capabilities, targets, and menu state
disconn_calls = []
probe.reader = types.SimpleNamespace(stop=lambda: disconn_calls.append('reader_stop'))
probe.app_id = 'demo'
probe.app_title = 'Demo'
probe.app_name = 'Demo'
probe.source_name = 'dbusmenu'
probe.last_tree = [{'label': 'File'}]
probe.emit_current = lambda: disconn_calls.append('emit_current')
bridge.has_toplevels = types.MethodType(WaylandBridge.has_toplevels, bridge)
bridge.protocols = {'zwlr_foreign_toplevel_manager_v1': 2, 'ext_workspace_manager_v1': 1}
bridge.manager_id = 5
bridge.manager_version = 2
bridge.on_disconnect = probe._on_wayland_disconnected
bridge._enqueue('lost', None)
bridge.drain()
assert bridge.protocols == {} and bridge.manager_id is None and bridge.manager_version == 0
assert bridge.toplevels == {} and bridge.focused_wid is None
assert probe.source_name == 'none' and probe.last_tree == [] and probe.reader is None
assert 'reader_stop' in disconn_calls and 'emit_current' in disconn_calls
assert sent[-1]['desktopState'] == 'unsupported' and sent[-1]['state'] is None
# Restore shared bridge fixture for the remaining standalone tests below.
bridge.toplevels = {7: win}
bridge.focused_wid = 7
bridge.on_disconnect = None
bridge.window_action = types.MethodType(WaylandBridge.window_action, bridge)
print('freshness, deadlines, generations, empty-workspace dispatch guard and disconnect OK')

# --- Umbriel: maximize/fullscreen go through its IPC, the rest stay wire ---
ipc, wire = [], []
bridge.umbriel = True
bridge._umbriel_msg = lambda action: (ipc.append(action) or True)
bridge._send = lambda wid, opcode, payload=b'': wire.append(opcode)
bridge.focused_wid = 7
win.maximized, win.fullscreen = True, True
assert bridge.window_action('restore') is True
assert ipc == ['window-toggle-maximize', 'window-toggle-fullscreen'], ipc
win.maximized, win.fullscreen = False, False
ipc.clear()
assert bridge.window_action('restore') is False and ipc == [], ipc
assert bridge.window_action('fullscreen') is True
assert ipc == ['window-toggle-fullscreen'] and wire == [], (ipc, wire)
bridge.window_action('minimize')
assert wire == [2], 'minimize must stay on foreign-toplevel'
bridge._umbriel_msg = lambda action: False
assert bridge.window_action('fullscreen') is False, 'failed IPC spawn is not success'
print('umbriel geometry routing OK')

# Bring All to Front: un-minimize every minimized window, no focus needed
sent_ids = []
bridge._send = lambda wid, opcode, payload=b'': sent_ids.append((wid, opcode))
bridge.focused_wid = None
a_win, b_win, c_win = Toplevel(11), Toplevel(12), Toplevel(13)
a_win.minimized, b_win.minimized, c_win.minimized = True, False, True
bridge.toplevels = {11: a_win, 12: b_win, 13: c_win}
from waybridge import REQ_UNSET_MINIMIZED
assert bridge.window_action('unminimize_all') is True
assert sorted(sent_ids) == [(11, REQ_UNSET_MINIMIZED), (13, REQ_UNSET_MINIMIZED)], sent_ids
sent_ids.clear()
a_win.minimized = c_win.minimized = False
assert bridge.window_action('unminimize_all') is False and sent_ids == []
print('bring all to front OK')

# The new panel and HUD always identify the window and rendered menu.
guarded = object.__new__(gmd.GlobalMenuDaemon)
guarded.out = types.SimpleNamespace(tree_seq=8)
guarded.source_name = 'shortcut'
dispatched = []
guarded_win = types.SimpleNamespace(wid=23, activated=True, minimized=False)
guarded.wayland = types.SimpleNamespace(
    focused_wid=23,
    toplevels={23: guarded_win},
    has_toplevels=lambda: True,
    focused_window=lambda: guarded_win,
    any_activated=lambda: True,
    window_action=lambda action: (dispatched.append(action) or True))
guarded.activate = lambda key, *args: (dispatched.append(key) or True)
request = {'cmd': 'activate', 'key': 'save', 'windowId': 23, 'menuId': 8}
assert guarded.handle_command(request) is True
for change in ({'windowId': 24}, {'menuId': 7}, {'windowId': True},
               {'menuId': None}, {'menuId': True}):
    assert guarded.handle_command(dict(request, **change)) is False
assert dispatched == ['save'], dispatched
assert guarded.handle_command({'cmd': 'window', 'action': 'minimize', 'windowId': 22}) is False
assert guarded.handle_command({'cmd': 'window', 'action': 'minimize', 'windowId': 23}) is True
guarded.source_name = 'fallback'
power = dict(request, key='Session  »  Restart')
assert guarded.handle_command(power) is False
assert guarded.handle_command(dict(power, confirmed=1)) is False
assert guarded.handle_command(dict(power, confirmed=True)) is True
assert dispatched == ['save', 'minimize', 'Session  »  Restart'], dispatched
print('window/revision guards and fallback confirmation OK')

# --- registrar ownership must fall back to adopting an existing owner ------
import resolver

class FakeSession(object):
    def add_signal_receiver(self, *args, **kwargs):
        pass

    def get_object(self, *args, **kwargs):
        return types.SimpleNamespace(GetMenus=lambda timeout=2: {})


class NameTaken(Exception):
    pass


def _busy(*args, **kwargs):
    raise NameTaken('name already owned')


original = resolver.dbus.service.BusName
resolver.dbus.service.BusName = _busy
try:
    registrar = resolver.Registrar(FakeSession())
finally:
    resolver.dbus.service.BusName = original
assert registrar.owned is False and registrar.external is True, \
    'must adopt an external registrar instead of aborting setup'
print('registrar adoption OK')

# --- identity matching: whole app id first, last segment as fallback -------
assert resolver.Registrar._wanted('org.kde.dolphin') == \
    ({'orgkdedolphin'}, {'dolphin'})
assert resolver.Registrar._wanted('foot') == ({'foot'}, set())
assert resolver.Registrar._wanted('org.example.App') == \
    ({'orgexampleapp'}, set()), 'generic last segments must not match'


def _reg(window_id, sender, identities):
    reg = resolver.Registration(window_id, sender, '/MenuBar/1')
    reg.identities = set(identities)
    return reg


registrar.registrations = {
    1: _reg(1, ':1.1', {'firefox'}),              # last-segment match
    2: _reg(2, ':1.2', {'orgmozillafirefox'}),    # exact match
}
assert registrar.match('org.mozilla.firefox', '', True) == \
    (':1.2', '/MenuBar/1'), 'an exact match must win over the last segment'
registrar.registrations = {1: _reg(1, ':1.1', {'firefox'})}
assert registrar.match('org.mozilla.firefox', '', True) == \
    (':1.1', '/MenuBar/1'), 'the last segment must still match alone'
registrar.registrations = {1: _reg(1, ':1.1', {'app'})}
assert registrar.match('org.example.App', '', True) is None
registrar.registrations = {}
print('identity matching order OK')

# --- unregistered menubars: tiering, positive cache, pruning ---------------
list_calls = []


class ListSession(object):
    def get_object(self, *args, **kwargs):
        return types.SimpleNamespace(
            ListNames=lambda **kw: list_calls.append(1) or
            [':1.7', ':1.8', 'org.example.Name'])


registrar.session = ListSession()
registrar._sender_pid = lambda name: {':1.7': 70, ':1.8': 80}.get(name)
registrar._identity_for_pid = lambda pid: {70: {'hydrogen'},
                                           80: {'orghydrogenmusichydrogen'}}[pid]
registrar._menubar_paths = lambda name: ['/MenuBar/4']
registrar._top_level_count = lambda name, path: {':1.7': 9, ':1.8': 2}[name]
registrar._pid_cache[':1.8'] = 80

hit = registrar.discover_unregistered('org.hydrogenmusic.Hydrogen')
assert hit == (':1.8', '/MenuBar/4'), \
    'an exact identity must win even with fewer menus: %r' % (hit,)
assert registrar.discover_unregistered('org.hydrogenmusic.Hydrogen') == hit
assert len(list_calls) == 1, 'a refocus must reuse the cached hit'
registrar.registrations_died(':1.8')
assert 'org.hydrogenmusic.Hydrogen' not in registrar._discovered
assert ':1.8' not in registrar._pid_cache, 'caches must be pruned'
registrar.discover_unregistered('org.hydrogenmusic.Hydrogen')
assert len(list_calls) == 2, 'a vanished sender must force a new probe'
print('unregistered menubar discovery OK: tiering, cache, pruning')

# --- friendly application names -------------------------------------------
daemon = object.__new__(gmd.GlobalMenuDaemon)
daemon._app_names = {}
daemon._wm_classes = None
assert daemon._display_app_name('org.gnome.Nautilus') == 'Nautilus'
assert daemon._display_app_name('google-chrome') == 'Google Chrome'
assert daemon._display_app_name(None) == ''
print('app display names OK')

# Wine/Xwayland: app id matches no desktop id, but a StartupWMClass does
class _FakeApp(object):
    def get_startup_wm_class(self):
        return 'robloxstudiobeta.exe'

    def get_display_name(self):
        return 'Roblox Studio (Vinegar)'

    def get_name(self):
        return 'Roblox Studio (Vinegar)'


original_gio = gmd.Gio
gmd.Gio = types.SimpleNamespace(AppInfo=types.SimpleNamespace(get_all=lambda: [_FakeApp()]))
try:
    daemon = object.__new__(gmd.GlobalMenuDaemon)
    daemon._app_names = {}
    daemon._wm_classes = None
    assert daemon._display_app_name('robloxstudiobeta.exe') == 'Roblox Studio'
    assert daemon._display_app_name('RobloxStudioBeta.exe') == 'Roblox Studio'
    assert daemon._display_app_name('notepad.exe') == 'Notepad'
finally:
    gmd.Gio = original_gio
print('wm-class app names OK')

# --- hello carries a private token ------------------------------------------
import re

daemon = gmd.GlobalMenuDaemon('/nonexistent/noctalia-test-data',
                              '/nonexistent/noctalia-test-shortcuts')
assert re.fullmatch(r'[0-9a-f]{64}', daemon.token), \
    'the HTTP token must be 64 hex chars from secrets.token_hex(32)'

captured_hello = []
daemon.out = types.SimpleNamespace(
    line=lambda payload: captured_hello.append(payload))
daemon.wayland = None
daemon.keyer = types.SimpleNamespace(available=lambda: False)
daemon.registrar = types.SimpleNamespace(owned=True)
daemon.store = types.SimpleNamespace(mappings={})
daemon._http_port = 0
daemon._emit_hello()
hello = captured_hello[0]
assert hello['type'] == 'hello' and hello['port'] == 0, hello
assert hello['token'] == daemon.token, 'hello must carry the private token'
print('hello token OK (%d hex chars)' % len(daemon.token))

# --- action failures are returned to the plugin for visible reporting --------
command_results = []
command_daemon = object.__new__(gmd.GlobalMenuDaemon)
command_daemon.handle_command = lambda request: False
command_daemon.out = types.SimpleNamespace(
        line=lambda payload: command_results.append(payload))
command_daemon.log = lambda message: None
command_daemon._run_command({
    'cmd': 'activate', 'requestId': 'test-1', 'label': 'Save'})
assert command_results == [{
    'type': 'command-result', 'id': 'test-1', 'label': 'Save', 'ok': False}], \
    command_results
print('failed activation result reporting OK')

# The daemon search index covers cold large trees, stable ranking, browsing and
# safety exclusions without invoking Luau or copying a host menu.
from hudsearch import HudIndex
large = [{'label': 'File', 'children': [
    {'label': 'Action %d' % i, 'key': 'k%d' % i} for i in range(1000)] +
    [{'label': 'Save', 'key': 'save', 'toggleState': True, 'toggleType': 'check', 'accelLabel': 'Ctrl+S'},
     {'label': 'Disabled', 'key': 'disabled', 'enabled': False},
     {'label': 'Restart', 'key': 'Session  »  Restart'}]}]
index = HudIndex('demo', 'fallback', 7, 42, large)
req = {'epoch': 2, 'windowId': 7, 'menuId': 42, 'mode': 'search', 'query': 'save'}
rows = index.response(req)['rows']
assert len(rows) == 1 and rows[0]['title'] == '✓ File › Save   (Ctrl+S)'
assert rows[0]['id'] == '\x01action:2:7:42:save'
assert index.response(dict(req, query='restart'))['rows'] == []
assert index.response(dict(req, query='disabled'))['rows'] == []
assert len(index.response(dict(req, query='action'))['rows']) == 80
assert index.response(dict(req, mode='browse', query=''))['rows'][0]['id'] == '\x01open:File'
assert index.response(dict(req, mode='browse', query='File › save'))['rows'][0]['id'].endswith(':save')
assert not index.response(dict(req, menuId=41))['ok']
assert not index.response(dict(req, windowId=8))['ok']
# Command-palette ranking: exact, prefix, path, abbreviations and chords.
palette = HudIndex('demo', 'fallback', 7, 42, [
    {'label': 'File', 'children': [
        {'label': 'Save As', 'key': 'save-as', 'accelLabel': 'Ctrl+Shift+S'},
        {'label': 'Save', 'key': 'save', 'accelLabel': 'Ctrl+S'},
        {'label': 'New Tab', 'key': 'new-tab', 'accelLabel': 'Ctrl+T'},
        {'label': 'Developer Tools', 'key': 'devtools'},
        {'label': 'Restart', 'key': 'Session  »  Restart'},
        {'label': 'Disabled Command', 'key': 'disabled', 'enabled': False},
    ]},
    {'label': 'Edit', 'children': [
        {'label': 'Save Selection', 'key': 'selection'},
        {'label': 'Café', 'key': 'cafe'},
        {'label': 'Zoom In', 'key': 'zoom-in', 'accelLabel': 'Ctrl++'},
        {'label': 'Double  Space', 'key': 'double-space'},
        {'label': 'Network Tools', 'key': 'network-tools'},
        {'label': 'New Template', 'key': 'new-template'},
    ]},
])

def palette_keys(query, mode='search'):
    return [row['id'].split(':', 4)[-1] for row in
            palette.response(dict(req, query=query, mode=mode))['rows']]

assert palette_keys('save')[:3] == ['save', 'save-as', 'selection']
assert palette_keys('  SAVE   AS ') == ['save-as']
assert palette_keys('file save') == ['save-as', 'save']
assert palette_keys('sv') == []
assert palette_keys('sve')[:2] == ['save', 'save-as']
assert palette_keys('nt') == ['new-tab', 'new-template', 'network-tools']
assert palette_keys('nwtb') == ['new-tab']
assert palette_keys('dt') == ['devtools']
assert palette_keys('file dt') == ['devtools']
assert palette_keys('Ctrl + Shift + S') == ['save-as']
assert palette_keys('ctrl+s') == ['save']
assert palette_keys('CAFÉ') == ['cafe']
assert palette_keys('CAFE\u0301') == ['cafe']
assert palette_keys('double space') == ['double-space']
assert palette_keys('shift + CONTROL + s') == ['save-as']
assert palette_keys('Control + +') == ['zoom-in']
plus_idx = HudIndex('demo', 'gtk', 7, 42, [{'label': 'View', 'children': [
    {'label': 'Zoom In', 'key': 'zoom-in', 'accelLabel': gmd.accel_label('<Control>+')}]}])
assert plus_idx.response(dict(req, query='Ctrl++'))['rows'][0]['id'].endswith(':zoom-in')
assert palette_keys('ctrl+ctrl+s') == []
assert palette_keys('File › Save') == ['save-as', 'save']
assert palette_keys('Missing › Save', 'browse') == []
assert palette_keys('File › Save', 'browse') == ['save', 'save-as']
assert palette_keys('Edit › Save', 'browse') == ['selection']
assert len(palette.spans) == 3
# Realistic larger-menu collisions: prefer whole path words and exact
# initials over accidental substrings, even if the latter come first.
collisions = HudIndex('demo', 'gtk', 7, 42, [
    {'label': 'Edit', 'children': [
        {'label': 'Save Profile 161', 'key': 'profile'},
        {'label': 'Open Document 0', 'key': 'document'},
    ]},
    {'label': 'File', 'children': [
        {'label': 'New Tab', 'key': 'tab'},
        {'label': 'Save', 'key': 'save'},
    ]},
])
assert collisions.response(dict(req, query='file save'))['rows'][0]['id'].endswith(':save')
assert collisions.response(dict(req, query='nt'))['rows'][0]['id'].endswith(':tab')
assert collisions.response(dict(req, query='open doc'))['rows'][0]['id'].endswith(':document')
# Repeated submenus reuse the immutable leaf index, including the result cap.
before = palette.items
for _ in range(10):
    assert palette_keys('File › nt', 'browse') == ['new-tab']
assert palette.items is before
duplicate = HudIndex('demo', 'gtk', 7, 42, [
    {'label': 'File', 'children': [{'label': 'Open', 'key': 'open-a'}]},
    {'label': 'File', 'children': [{'label': 'Open', 'key': 'open-b'}]},
])
assert duplicate.response(dict(req, mode='browse', query='File › open'))['rows'] == []
assert palette_keys('File › nt', 'browse') == ['new-tab']
assert palette_keys('Edit › nt', 'browse') == ['new-template', 'network-tools']
assert palette_keys('restart') == []
assert palette_keys('disabled') == []
assert palette_keys('zzzz') == []
assert not palette.response(dict(req, query='a' * 2049))['ok']
assert len(index.response(dict(req, query=''))['rows']) == 80

print('daemon HUD search index OK')

# --- failed synthesized keystrokes surface their actual error ---------------
import keyer as keyer_module

failed_keystrokes = []
original_run = keyer_module.subprocess.run
keyer_module.subprocess.run = lambda *args, **kwargs: types.SimpleNamespace(
        returncode=1, stderr=b'synthetic failure')
try:
    assert keyer_module.Keyer().send(
            '<Ctrl>x', on_failure=failed_keystrokes.append) is False
finally:
    keyer_module.subprocess.run = original_run
assert len(failed_keystrokes) == 1 and 'synthetic failure' in \
        failed_keystrokes[0], failed_keystrokes
print('keystroke failure reporting OK')

# --- loopback HTTP server must reject unauthenticated callers ----------------
import socket

received = []
daemon.queue_command = lambda request: received.append(request)
daemon._start_http()
port = daemon._http_port


def raw_request(method, path, headers, body=b''):
    request = '%s %s HTTP/1.1\r\n' % (method, path)
    for name, value in headers:
        request += '%s: %s\r\n' % (name, value)
    request += 'Content-Length: %d\r\nConnection: close\r\n\r\n' % len(body)
    with socket.create_connection(('127.0.0.1', port), timeout=5) as client:
        client.sendall(request.encode('utf-8') + body)
        data = b''
        while True:
            part = client.recv(65536)
            if not part:
                break
            data += part
    return data.split(b'\r\n', 1)[0].decode('ascii')


attack_body = b'{"cmd":"window","action":"quit"}'
# the isolated repro: no credentials, foreign Host, text/plain
status = raw_request('POST', '/cmd',
                     [('Host', 'evil.example'),
                      ('Content-Type', 'text/plain')], attack_body)
assert ' 403 ' in status and received == [], status
# wrong token -> 403
status = raw_request('POST', '/cmd',
                     [('Host', '127.0.0.1:%d' % port),
                      ('Content-Type', 'application/json'),
                      ('X-GlobalMenu-Token', 'ab' * 32)], attack_body)
assert ' 403 ' in status and received == [], status
# valid token but foreign Host -> 403
status = raw_request('POST', '/cmd',
                     [('Host', 'evil.example'),
                      ('Content-Type', 'application/json'),
                      ('X-GlobalMenu-Token', daemon.token)], attack_body)
assert ' 403 ' in status and received == [], status
# the exact request shape the plugin sends -> accepted and dispatched
status = raw_request('POST', '/cmd',
                     [('Host', '127.0.0.1:%d' % port),
                      ('Content-Type', 'application/json'),
                      ('X-GlobalMenu-Token', daemon.token)], attack_body)
assert ' 200 ' in status, status
assert received == [{'cmd': 'window', 'action': 'quit'}], received
# /health is token-gated too
status = raw_request('GET', '/health', [('Host', '127.0.0.1:%d' % port)])
assert ' 403 ' in status, status
status = raw_request('GET', '/health',
                     [('Host', '127.0.0.1:%d' % port),
                      ('X-GlobalMenu-Token', daemon.token)])
assert ' 200 ' in status, status
# Search uses the same token gate, not the command queue.
daemon.out.hud_index = index
search_body = json.dumps(req).encode()
assert ' 403 ' in raw_request('POST', '/hud-search',
    [('Host', '127.0.0.1:%d' % port), ('Content-Type', 'application/json')], search_body)
assert ' 200 ' in raw_request('POST', '/hud-search',
    [('Host', '127.0.0.1:%d' % port), ('Content-Type', 'application/json'),
     ('X-GlobalMenu-Token', daemon.token)], search_body)
assert len(received) == 1, 'search must never enqueue a command'
daemon._http.shutdown()
daemon._http.server_close()
print('loopback HTTP auth OK: unauthenticated repro rejected, '
      'tokenized request accepted')

# --- session power actions must use the system-bus login1 API ----------------
import fallback

assert fallback.FallbackMenu(None, types.SimpleNamespace(
    window_action=lambda action: False)).execute('window', 'minimize') is False


class DBusException(Exception):
    pass


class RecObj(object):
    def __init__(self, kind, service, path):
        self.kind, self.service, self.path = kind, service, path

    def get_dbus_method(self, name, iface=None):
        def call(*args, **kwargs):
            calls.append(('call', self.kind, self.service, name,
                          args, sorted(kwargs.items())))
            if self.service != 'org.freedesktop.login1':
                # ScreenSaver services are absent on this fake bus
                raise DBusException('no such service')
        return call


class RecBus(object):
    def __init__(self, kind):
        self.kind = kind

    def get_object(self, service, path):
        calls.append(('bus', self.kind, service, path))
        return RecObj(self.kind, service, path)


class RecInterface(object):
    def __init__(self, obj, iface):
        calls.append(('interface', iface))

    def __getattr__(self, name):
        def call(*args, **kwargs):
            calls.append(('manager', name, args, sorted(kwargs.items())))
        return call


class FakeSession(object):
    def get_object(self, service, path):
        return RecObj('session', service, path)


recording_dbus = types.SimpleNamespace(
    SystemBus=lambda: RecBus('system'),
    Interface=RecInterface,
    exceptions=types.SimpleNamespace(DBusException=DBusException))
original_dbus = fallback.dbus

# the noctalia route: `noctalia msg session <action>`, never run for real
spawned = []
original_which, original_popen = fallback.shutil.which, fallback.subprocess.Popen
fallback.shutil.which = lambda name: '/usr/bin/' + name
fallback.subprocess.Popen = lambda argv, **kw: spawned.append(argv)
try:
    menu = fallback.FallbackMenu(FakeSession(), None)
    for action in ('lock', 'suspend', 'reboot', 'poweroff'):
        assert menu._session_action(action) is True
finally:
    fallback.subprocess.Popen = original_popen
assert [argv[-1] for argv in spawned] == \
    ['lock', 'suspend', 'reboot', 'shutdown'], spawned
assert spawned[0][:3] == ['noctalia', 'msg', 'session'], spawned
print('noctalia session route OK')
# without noctalia on PATH the login1 D-Bus fallback below is exercised
fallback.shutil.which = lambda name: None

# suspend: system bus + the mandatory boolean argument
calls = []
fallback.dbus = recording_dbus
try:
    menu = fallback.FallbackMenu(FakeSession(), None)
    assert menu._session_action('suspend') is True
finally:
    fallback.dbus = original_dbus
assert [c[1] for c in calls if c[0] == 'bus'] == ['system'], calls
assert [c for c in calls if c[0] == 'manager'] == \
    [('manager', 'Suspend', (False,), [('timeout', 10)])], calls

# lock: ScreenSaver misses on the session bus, then LockSessions() (the
# Manager has no Lock member) on the system bus
calls = []
fallback.dbus = recording_dbus
try:
    menu = fallback.FallbackMenu(FakeSession(), None)
    assert menu._session_action('lock') is True
finally:
    fallback.dbus = original_dbus
assert [c for c in calls if c[0] == 'call' and c[3] == 'LockSessions'] == \
    [('call', 'system', 'org.freedesktop.login1', 'LockSessions',
      (), [('timeout', 5)])], calls
assert len([c for c in calls if c[0] == 'call' and c[1] == 'session']) == 2, calls

# reboot / poweroff keep their boolean and go to the system bus too
calls = []
fallback.dbus = recording_dbus
try:
    menu = fallback.FallbackMenu(FakeSession(), None)
    assert menu._session_action('reboot') is True
    assert menu._session_action('poweroff') is True
finally:
    fallback.dbus = original_dbus
assert [c[1] for c in calls if c[0] == 'manager'] == ['Reboot', 'PowerOff'], calls
assert [c[1] for c in calls if c[0] == 'bus'] == ['system', 'system'], calls
print('login1 session actions OK: system bus, correct methods/signatures')
fallback.shutil.which = original_which

# --- GTK probe: app ids that are not valid object paths as they stand --------
class GtkBus(object):
    def __init__(self):
        self.paths = []

    def get_object(self, service, path):
        if '-' in path:
            raise ValueError('Invalid object path %r' % path)
        self.paths.append(path)
        return types.SimpleNamespace(NameHasOwner=lambda name, **kw: True)


gtk_dbus = types.SimpleNamespace(
    Interface=lambda obj, iface: types.SimpleNamespace(
        Introspect=lambda **kw: '<node/>'),
    exceptions=types.SimpleNamespace(DBusException=DBusException))
original_dbus = resolver.dbus
resolver.dbus = gtk_dbus
try:
    bus = GtkBus()
    probe = resolver.GtkProbe(bus)
    assert probe.discover('org.kde.polkit-kde-authentication-agent-1') is None
    assert '/org/kde/polkit_kde_authentication_agent_1' in bus.paths, bus.paths
    assert probe._introspect('org.test.App', '/org/test/in-valid') is None
finally:
    resolver.dbus = original_dbus
print('GTK probe OK: hyphenated app id, invalid object path')

# GtkMenuReader._apply_action must look up groups by bare prefix ('app'),
# not 'app.', so disabled items stay excluded and checkmarks appear.
from menureader import GtkMenuReader
from menu_item import DbusGtkMenuItem
gtk_reader = GtkMenuReader.__new__(GtkMenuReader)
gtk_reader.app_path = '/org/example/App'
gtk_reader.win_path = None
gtk_reader.menubar_path = None
gtk_reader.action_groups = {
    'app': {
        'disabled': (False, []),
        'checked': (True, [True]),
    },
}
disabled_item = DbusGtkMenuItem({'label': 'Disabled', 'action': 'app.disabled'}, ['File'])
checked_item = DbusGtkMenuItem({'label': 'Sidebar', 'action': 'app.checked'}, ['View'])
gtk_reader._apply_action(disabled_item)
gtk_reader._apply_action(checked_item)
assert disabled_item.enabled is False, disabled_item.enabled
assert checked_item.enabled is True and checked_item.toggle_type == 'checkmark' and checked_item.toggle_state is True
print('GTK action state lookup OK: disabled excluded, checkmark preserved')

from desktop_actions import dispatch as desktop_dispatch
from tempfile import TemporaryDirectory
from pathlib import Path
opened = []
class FakeAppInfo:
    @staticmethod
    def launch_default_for_uri(uri, context):
        opened.append(uri)
        return True
    @staticmethod
    def get_default_for_type(kind, supported):
        assert kind == 'inode/directory'
        return types.SimpleNamespace(launch=lambda files, context: True)
fake_gio = types.SimpleNamespace(AppInfo=FakeAppInfo)
with TemporaryDirectory() as folder:
    fake_glib = types.SimpleNamespace(get_home_dir=lambda: folder)
    assert desktop_dispatch('special', 'home', fake_gio, fake_glib)
    assert opened[-1] == Path(folder).as_uri()
    assert not desktop_dispatch('directory', 'relative', fake_gio, fake_glib)
    assert desktop_dispatch('trash', '', fake_gio, fake_glib)
    assert opened[-1] == 'trash:///'
    assert desktop_dispatch('file-manager', '', fake_gio, fake_glib)
    assert not desktop_dispatch('url', 'file:///tmp/test', fake_gio, fake_glib)
    assert desktop_dispatch('url', 'https://example.org', fake_gio, fake_glib)
    assert not desktop_dispatch('unknown', 'echo x', fake_gio, fake_glib)
print('Desktop action isolation and typed dispatch OK')
from recent_documents import parse as parse_recent, safe_document, MAX_BYTES
from xml.sax.saxutils import quoteattr
with TemporaryDirectory() as folder:
    doc = Path(folder) / 'test document.txt'
    doc.write_text('test')
    launcher = Path(folder) / 'not-a-document.desktop'
    launcher.write_text('[Desktop Entry]')
    xml = ('<xbel><bookmark href=' + quoteattr(doc.as_uri()) + ' modified="2025-01-01T00:00:00Z"/>'
           '<bookmark href=' + quoteattr(launcher.as_uri()) + '/>'
           '<bookmark href="https://example.org"/>'
           '<bookmark href=' + quoteattr(doc.as_uri()) + '/></xbel>').encode()
    assert parse_recent(xml, 10) == [{'label': doc.name, 'uri': doc.as_uri()}]
    assert not safe_document(launcher.as_uri())
    doc.chmod(0o755)
    assert not parse_recent(xml, 10)
    assert not parse_recent(b'<!DOCTYPE xbel [<!ENTITY a "x">]><xbel/>', 10)
    assert not parse_recent(b'x' * (MAX_BYTES + 1), 10)
    assert not parse_recent(b'<broken', 10)
print('Recent documents: bounds, duplicate suppression and executable rejection OK')
print('ALL DAEMON TESTS PASSED')
