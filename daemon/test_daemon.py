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
assert kids[0]['accelLabel'] == 'Ctrl+Shift+s', kids[0]
assert 'accelLabel' not in kids[1]
assert gmd.accel_label('<Primary>Page_Up') == 'Ctrl+Page Up'
assert gmd.accel_label('<Control>+') == 'Ctrl++'
assert gmd.accel_label('<Control><Shift>+') == 'Ctrl+Shift++'
assert gmd.accel_label('<Control>') == 'Ctrl'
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

# --- registrar ownership must fall back to adopting an existing owner ------
import resolver

class FakeSession(object):
    def add_signal_receiver(self, *args, **kwargs):
        pass

    def request_name(self, name, flags):
        return 3

    def get_name_owner(self, name):
        return ':1.42'

    def get_object(self, *args, **kwargs):
        return types.SimpleNamespace(GetMenus=lambda **kw: kw['reply_handler']([]))


registrar = resolver.Registrar(FakeSession())
assert not registrar.external
registrar.start()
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
    'type': 'command-result', 'id': 'test-1', 'label': 'Menu action', 'ok': False}], \
    command_results
print('failed activation result reporting OK')

command_results.clear()
command_daemon.handle_command = lambda request: (_ for _ in ()).throw(
        RuntimeError('synthetic command failure'))
command_daemon._run_command({
    'cmd': 'activate', 'requestId': 'test-2', 'label': 'Save'})
assert command_results == [{
    'type': 'command-result', 'id': 'test-2', 'label': 'Menu action', 'ok': False}], \
    command_results
print('command exception reporting OK')

# --- failed synthesized keystrokes report failure without raw child output ---------------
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
assert len(failed_keystrokes) == 1 and 'synthetic failure' not in \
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
# Direct bar requests reject stale or invalid revisions before using a compositor.
direct = object.__new__(gmd.GlobalMenuDaemon)
direct.out = types.SimpleNamespace(tree_seq=42)
assert direct.handle_command({'cmd': 'window', 'action': 'close', 'menuId': 41}) is False
assert direct.handle_command({'cmd': 'window', 'action': 'maximize', 'menuId': True}) is False
from hudsearch import HudIndex
index = HudIndex('demo', 'atspi', 7, 42, [
    {'label': 'File', 'children': [
        {'label': 'Deferred', 'key': 'deferred', 'enabled': False, 'deferred': True},
        {'label': 'Disabled', 'key': 'disabled', 'enabled': False}]}])
req = {'epoch': 2, 'windowId': 7, 'menuId': 42, 'mode': 'search', 'query': 'deferred'}
rows = index.response(req)['rows']
assert len(rows) == 1 and rows[0]['title'].endswith('(Verify on use)')
assert rows[0]['id'] == '\x01action:2:7:42:deferred'
assert not index.response(dict(req, menuId=41))['ok']
assert index.response(dict(req, query='disabled'))['rows'] == []
for count in (100, 250, 500, 1000):
    tree = [{'label': 'File', 'children': [
        {'label': 'Action %d' % i, 'key': 'k%d' % i,
         'toggleState': i == 42, 'toggleType': 'check', 'accelLabel': 'Ctrl+K'}
        for i in range(count)]}]
    large_index = HudIndex('demo', 'gtk', 7, 42, tree)
    result = large_index.response(dict(req, query='action 42'))
    assert result['rows'][0]['title'] == '✓ File › Action 42   (Ctrl+K)'
    assert len(large_index.response(dict(req, query='action'))['rows']) <= 80
    assert large_index.response(dict(req, mode='browse', query=''))['rows'][0]['id'] == '\x01open:File'
power_index = HudIndex('demo', 'fallback', 7, 42, [{'label': 'Restart', 'key': 'Session  »  Restart'}])
assert power_index.response(dict(req, query='restart'))['rows'] == []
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
assert len(large_index.response(dict(req, query=''))['rows']) == 80

assert index.response(dict(req, query='deferred'))['rows'][0]['title'].endswith('(Verify on use)')
daemon.out.hud_index = index
daemon._ready = True
search_body = json.dumps(req).encode()
assert ' 403 ' in raw_request('POST', '/hud-search',
    [('Host', '127.0.0.1:%d' % port), ('Content-Type', 'application/json')], search_body)
assert ' 200 ' in raw_request('POST', '/hud-search',
    [('Host', '127.0.0.1:%d' % port), ('Content-Type', 'application/json'),
     ('X-GlobalMenu-Token', daemon.token)], search_body)
assert len(received) == 1
daemon._http.shutdown()
daemon._http.server_close()
print('loopback HTTP auth OK: unauthenticated repro rejected, '
      'tokenized request accepted')

# --- session power actions must use the system-bus login1 API ----------------
import fallback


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
original_which = fallback.shutil.which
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
fallback.shutil.which = original_which
print('login1 session actions OK: system bus, correct methods/signatures')

# --- GTK probe: app ids that are not valid object paths as they stand --------
class GtkBus(object):
    def __init__(self):
        self.paths = []

    def get_object(self, service, path, introspect=True):
        if service != "org.freedesktop.DBus":
            assert not introspect, "GTK probe must not trigger automatic introspection"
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

print('ALL DAEMON TESTS PASSED')


def focused_bridge(case, daemon):
    """Install a committed WLR fixture for command dispatch tests."""
    import time
    bridge = daemon.wayland = WaylandBridge(on_disconnect=daemon._on_wayland_disconnected)
    case.addCleanup(bridge.stop)
    bridge.manager_id = 5
    bridge.manager_version = 2
    bridge._health_state = gmd.EvidenceState.KNOWN
    bridge._last_health_ts = time.monotonic()
    daemon.window = Toplevel(14, bridge._lifetimes.register(14))
    daemon.window.activated = True
    bridge.toplevels[14] = daemon.window
    bridge.focused_wid = 14
    return bridge
