"""Run only under a fresh dbus-run-session. No desktop or input injection."""
import http.client
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop, threads_init
from gi.repository import GLib

root = Path(__file__).resolve().parents[1] / 'daemon'
sys.path.insert(0, str(root))
from resolver import Registrar, REGISTRAR_NAME, REGISTRAR_PATH

threads_init()
loop = DBusGMainLoop()
context = GLib.MainContext.default()


def supervisor_exit():
    with subprocess.Popen([sys.executable, str(root / 'bus_worker.py')],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as child:
        child.stdout.close()
        child.stdin.write(b'{}\n')
        child.stdin.close()
        assert child.wait(timeout=5) == -signal.SIGPIPE
        assert not child.stderr.read()
    print('Worker exited quietly on loss of its supervisor')


def bus():
    connection = dbus.SessionBus(private=True, mainloop=loop)
    connection.set_exit_on_disconnect(False)
    return connection


def until(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, condition
        context.iteration(False)
        time.sleep(.002)


class External(dbus.service.Object):
    pending = None
    hold = False

    @dbus.service.method(REGISTRAR_NAME, out_signature='a(uso)',
                         async_callbacks=('reply', 'fail'))
    def GetMenus(self, reply, fail):
        self.pending = reply
        if not self.hold:
            reply([(42, self.connection.get_unique_name(), '/MenuBar/test')])


class Menu(dbus.service.Object):
    calls = 0

    @dbus.service.method('com.canonical.dbusmenu', in_signature='isvu')
    def Event(self, item, event, payload, timestamp):
        print(event, item, flush=True)

    @dbus.service.method('com.canonical.dbusmenu', in_signature='iias',
                         out_signature='u(ia{sv}av)')
    def GetLayout(self, parent, depth, fields):
        self.calls += 1
        leaf = dbus.Struct((1, {'label': 'File'}, dbus.Array([], signature='v')),
                           signature='ia{sv}av', variant_level=1)
        return 1, (0, {}, [leaf])


def shared_zero_id():
    """Use three private bus identities, including an unrelated sender."""
    local, first, second, stranger = bus(), bus(), bus(), bus()
    registrar = Registrar(local)

    def call(sender, method, *args):
        obj = sender.get_object(REGISTRAR_NAME, REGISTRAR_PATH, introspect=False)
        replies = []
        getattr(obj, method)(dbus.UInt32(0), *args, dbus_interface=REGISTRAR_NAME,
                             reply_handler=lambda: replies.append(True),
                             error_handler=lambda e: replies.append(e))
        until(lambda: replies)
        assert replies == [True], replies

    try:
        registrar.start()
        assert registrar.owned
        call(first, 'RegisterWindow', dbus.ObjectPath('/first'))
        call(second, 'RegisterWindow', dbus.ObjectPath('/second'))
        assert 0 not in registrar.registrations
        call(stranger, 'UnregisterWindow')
        assert 0 not in registrar.registrations
        call(first, 'UnregisterWindow')
        call(first, 'UnregisterWindow')
        assert registrar.registrations[0].sender == second.get_unique_name()
        call(second, 'UnregisterWindow')
        assert not registrar.registrations and not registrar._claims
    finally:
        registrar.stop()
        for connection in (first, second, stranger, local):
            connection.close()
    print('Shared ID zero and unrelated or delayed unregister passed')


def ownership():
    local = bus()
    registrar = Registrar(local)
    for i in range(24):
        if i % 6 == 0: print("Ownership cycle", i)
        remote = bus()
        external = External(remote, REGISTRAR_PATH)
        assert remote.request_name(REGISTRAR_NAME, 4) == 1
        external.hold = bool(i % 2)
        registrar.start()
        registrar.start()
        assert registrar.external
        until(lambda: external.pending is not None)
        if not external.hold:
            until(lambda: 42 in registrar.registrations)
        if i % 4 == 3:
            # Destroy the owner while the method reply is outstanding.
            external.remove_from_connection()
            remote.close()
            remote = bus()
        else:
            remote.release_name(REGISTRAR_NAME)
        until(lambda: registrar.owned)
        if i % 4 == 1:
            external.pending([(99, remote.get_unique_name(), '/stale')])
        replies = []
        obj = remote.get_object(REGISTRAR_NAME, REGISTRAR_PATH, introspect=False)
        obj.RegisterWindow(dbus.UInt32(7), dbus.ObjectPath('/bar'),
                           dbus_interface=REGISTRAR_NAME, reply_handler=lambda: replies.append(True),
                           error_handler=lambda e: replies.append(False))
        until(lambda: replies)
        assert replies == [True] and set(registrar.registrations) == {7}
        if i % 4 != 3:
            external.remove_from_connection()
        remote.close()
        registrar.stop()
        registrar.stop()
        assert not registrar.registrations
    local.close()
    print('24 ownership cycles including delayed replies passed')


class AccessibilityBus(dbus.service.Object):
    @dbus.service.method('org.freedesktop.DBus.Properties', in_signature='ss', out_signature='v')
    def Get(self, iface, prop):
        assert (iface, prop) == ('org.a11y.Status', 'IsEnabled')
        return dbus.Boolean(True)

    @dbus.service.method('org.a11y.Bus', out_signature='s')
    def GetAddress(self):
        return os.environ['DBUS_SESSION_BUS_ADDRESS']


ACC = 'org.a11y.atspi.Accessible'
ACTION = 'org.a11y.atspi.Action'


class Node(dbus.service.Object):
    calls = 0

    def __init__(self, conn, path, role, child=None):
        super().__init__(conn, path)
        self.role, self.child = role, child

    @dbus.service.method(ACC, out_signature='a(so)')
    def GetChildren(self):
        return [(self.connection.get_unique_name(), self.child)] if self.child else []

    @dbus.service.method(ACC, out_signature='u')
    def GetRole(self):
        return self.role

    @dbus.service.method(ACC, out_signature='au')
    def GetState(self):
        return [(1 << 8) | (1 << 25) | (1 << 30), 0]

    @dbus.service.method('org.freedesktop.DBus.Properties', in_signature='ss', out_signature='v')
    def Get(self, iface, prop):
        return 'Zoom In'

    @dbus.service.method(ACTION, out_signature='a(sss)')
    def GetActions(self):
        return [('click', '', '')]

    @dbus.service.method(ACTION, in_signature='i', out_signature='b')
    def DoAction(self, index):
        self.calls += 1
        return index == 0


class EventRegistry(dbus.service.Object):
    registrations = 0

    @dbus.service.method('org.a11y.atspi.Registry', in_signature='sass')
    def RegisterEvent(self, event, properties, owner):
        assert owner == self.connection.get_unique_name()
        self.registrations += 1


def listener(conn):
    from compatibility import _start_time
    from state_events import Watch
    registry = EventRegistry(conn, '/org/a11y/atspi/registry')
    target = [1, 'Test', os.getpid(), _start_time(os.getpid())]
    received, lost = [], []
    watch = Watch(target, conn.get_unique_name(), {'/button'},
                  lambda _, batch: received.append(batch), lost.append)
    try:
        until(lambda: registry.registrations == 4)
        for path in [f'/document/{i}' for i in range(128)] + ['/button']:
            signal = dbus.lowlevel.SignalMessage(path, 'org.a11y.atspi.Event.Object',
                                                'StateChanged')
            signal.append('enabled', 0, 0, signature='sii')
            conn.send_message(signal)
        until(lambda: received)
        assert received == [dict(changes=[['/button', 'enabled', False]], overflow=False)]
        watch.child.kill()
        until(lambda: lost)
        assert lost == [watch] and watch.child.poll() is not None
    finally:
        watch.close()
        registry.remove_from_connection()
    print('Isolated listener filtered 128 document events, delivered disable and detected exit')


def accessibility():
    from concurrent.futures import ThreadPoolExecutor
    from compatibility import Refused, require
    import supervisor
    conn = bus()
    for name in ('org.a11y.Bus', 'org.a11y.atspi.Registry'):
        assert conn.request_name(name, 4) == 1
    objects = [AccessibilityBus(conn, '/org/a11y/bus'),
               Node(conn, '/org/a11y/atspi/accessible/root', 14, '/app'),
               Node(conn, '/app', 75, '/button'), Node(conn, '/button', 43)]
    request = dict(access=dict(target=[1, 'Test', os.getpid(), 'test'], learn=False,
                               entry=dict(accesskit=dict(role=43, name='Zoom In'))))
    with ThreadPoolExecutor(max_workers=1) as pool:
        for i in range(8):
            def guard():
                require(i % 2 == 0, 'Cancelled')
            result = pool.submit(supervisor.run, request, lambda: True, guard)
            until(result.done)
            if i % 2:
                assert isinstance(result.exception(), Refused)
            else:
                assert result.result()['menus'] is None
            assert objects[-1].calls == 1 + i // 2
    listener(conn)
    for obj in objects:
        obj.remove_from_connection()
    conn.close()
    print('8 AT-SPI fixture sessions, 4 guarded DoAction calls and 4 refusals passed')


def menu_process():
    remote = bus()
    menu = Menu(remote, '/MenuBar/test')
    registrar = remote.get_object(REGISTRAR_NAME, REGISTRAR_PATH, introspect=False)
    registrar.RegisterWindow(dbus.UInt32(123), dbus.ObjectPath('/MenuBar/test'),
                             dbus_interface=REGISTRAR_NAME, timeout=3)
    GLib.MainLoop().run()


def activation(daemon, bridge):
    from waybridge import Toplevel
    window = Toplevel(123, bridge._lifetimes.register(123))
    window.app_id = Path(sys.executable).resolve().name
    window.activated = True
    bridge.toplevels = {123: window}
    bridge.focused_wid = 123
    bridge._enqueue('focus', None)
    bridge.drain()
    with subprocess.Popen([sys.executable, '-u', __file__, '--menu'],
                          stdout=subprocess.PIPE) as app:
        try:
            # The isolated fixture has no compositor. Supply only its IPC
            # observations. D-Bus owner PID and /proc start ticks stay real.
            import compatibility
            from unittest.mock import patch
            target = (123, window.app_id, app.pid, compatibility._start_time(app.pid))
            with patch('globalmenu_daemon.focus', return_value=target), \
                    patch('compatibility.focus_provider', return_value='niri'), \
                    patch('compatibility._read_json', return_value=[dict(id=123, pid=app.pid)]):
                daemon.resolve()
                until(lambda: daemon.source_name == 'dbusmenu' and
                      123 in daemon.registrar.registrations, 8)
                command = daemon.last_tree[0]
                post({'port': daemon._http_port, 'token': daemon.token},
                     cmd='activate', id=daemon.out.tree_seq, key=command['key'])
                until(lambda: select.select([app.stdout], [], [], 0)[0])
            assert app.stdout.readline() == b'clicked 1\n'
        finally:
            app.terminate()
    until(lambda: not daemon.registrar.registrations and daemon.reader is None)
    print('Registered application received Event(clicked) via HTTP, focus guard and reader')


def workspace_disconnect(data):
    import socket
    from globalmenu_daemon import GlobalMenuDaemon
    daemon = GlobalMenuDaemon(str(data), '')
    messages = []
    daemon.out.line = messages.append
    daemon.app_id = 'fixture'
    daemon.target = (17, 'fixture', os.getpid(), 'test')
    snapshot = dict(WorkspacesChanged=dict(workspaces=[
        dict(id=1, is_focused=True, output='A', active_window_id=17)]))
    with socket.socket(socket.AF_UNIX) as server:
        path = str(data / 'niri-test.sock')
        server.bind(path)
        server.listen()
        server.settimeout(2)
        os.environ['NIRI_SOCKET'] = path
        try:
            daemon._watch_workspaces()
            for attempt in range(2):
                with server.accept()[0] as peer:
                    assert peer.recv(64).strip() == b'"EventStream"'
                    assert daemon._tracked_placement(daemon.target) is None
                    peer.sendall((json.dumps(snapshot) + '\n').encode())
                    until(lambda: daemon._tracked_placement(daemon.target))
                    if attempt:
                        assert daemon._discovery is None
                        break
                    daemon._accessible_menu()
                    assert messages[-1]['state'] == 'active'
                until(lambda: daemon._discovery is None)
                assert any(m.get('reason') == 'workspace_tracking_lost' for m in messages)
                until(lambda: daemon._workspace_watch)
        finally:
            os.environ.pop('NIRI_SOCKET')
            daemon.shutdown()
    print('Niri stream hangup cancelled the shield and reconnect required a fresh snapshot')


def focus_changes(data):
    from globalmenu_daemon import GlobalMenuDaemon
    from waybridge import WaylandBridge, Toplevel
    daemon = GlobalMenuDaemon(str(data), str(root / 'shortcuts/apps'))
    daemon.out.line = lambda _msg: None  # never print the handshake
    # Supply synthetic commits on the watched bridge. A live retry worker
    # for the intentionally absent socket would invalidate this fixture.
    from unittest.mock import patch
    with patch.object(WaylandBridge, 'start', return_value=True):
        assert daemon.setup() and daemon.registrar.owned
    bridge = daemon.wayland
    bridge.manager_id = 1
    from providers import EvidenceState
    bridge._health_state = EvidenceState.KNOWN
    bridge._last_health_ts = time.monotonic()
    daemon.debug = True
    try:
        for i in range(80):
            window = Toplevel(i)
            window.activated = True
            window.app_id = 'org.test.Focus' + str(i % 2)
            bridge.toplevels = {i: window}
            bridge.focused_wid = i
            bridge._enqueue('focus', None)
            bridge.drain()
            context.iteration(False)
            time.sleep(.005)
        log = data / 'menu-debug.jsonl'
        until(lambda: any(row['event'] == 'probe_complete' and
                          row['generation'] == daemon.generation for row in
                          map(json.loads, log.read_text().splitlines())), 9)
        assert daemon.window is window and daemon.app_id == window.app_id
        activation(daemon, bridge)
        daemon.resolve()
    finally:
        daemon.shutdown()
        daemon.shutdown()
    print('80 simulated focus events through WaylandBridge and real discovery passed')


def post(hello, **data):
    conn = http.client.HTTPConnection('127.0.0.1', hello['port'], timeout=2)
    try:
        conn.request('POST', '/cmd', json.dumps(data),
                     {'Content-Type': 'application/json', 'X-GlobalMenu-Token': hello['token']})
        assert json.loads(conn.getresponse().read())['ok']
    finally:
        conn.close()


def lifecycle(data):
    remote = bus()
    external = External(remote, REGISTRAR_PATH)
    menu = Menu(remote, '/MenuBar/test')
    assert remote.request_name(REGISTRAR_NAME, 4) == 1
    cmd = [sys.executable, '-X', 'faulthandler', '-u', str(root / 'globalmenu_daemon.py'),
           '--data', str(data), '--shortcuts', str(root / 'shortcuts/apps')]
    log = data / 'menu-debug.jsonl'
    for i in range(4):
        count = menu.calls
        print("Daemon cycle", i)
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=0) as child:
            try:
                assert select.select([child.stdout], [], [], 6)[0]
                hello = json.loads(child.stdout.readline())
                assert hello['type'] == 'hello' and not hello['features']['registrar']
                if not i:
                    post(hello, cmd='debug', enabled=True)
                    until(lambda: log.exists() and 'debug_started' in log.read_text())
                else:
                    assert log.read_text().count('"startup"') == i
                # Phase 7D.6.1: without compositor PID proof, automatic probe must
                # NOT implicitly adopt an unverified exporter. Use explicit Level C
                # discovery + selection to exercise real GetLayout calls across cycles.
                state = {'id': None, 'disc': False, 'sel': False}
                def find_and_select():
                    while select.select([child.stdout], [], [], 0.02)[0]:
                        msg = json.loads(child.stdout.readline())
                        if msg.get('type') == 'menu':
                            state['id'] = msg.get('id', state['id'])
                            if not state['disc'] and state['id'] is not None:
                                state['disc'] = True
                                post(hello, cmd='discoverExporters', id=state['id'])
                        elif msg.get('type') == 'exporters' and msg.get('done'):
                            cands = msg.get('candidates') or []
                            if cands and not state['sel'] and state['id'] is not None:
                                state['sel'] = True
                                post(hello, cmd='selectExporter', id=state['id'],
                                     scan=msg['scan'], exporter=cands[0]['id'])
                    return state['sel']
                until(find_and_select, 6)
                until(lambda: menu.calls > count)
                for _ in range(5):
                    count = menu.calls
                    for _ in range(6):
                        post(hello, cmd='config', accessibleMenus=False)
                    until(lambda: menu.calls > count)
                if not i:
                    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as other:
                        until(lambda: other.poll() is not None, 7)
                        assert other.returncode == 1 and not other.stdout.read()
                    assert (data / 'daemon.pid').read_text() == str(child.pid)
                    pings = []
                    def heartbeat():
                        if select.select([child.stdout], [], [], 0)[0]:
                            if json.loads(child.stdout.readline())['type'] == 'ping':
                                pings.append(time.monotonic())
                        return len(pings) >= 6
                    until(heartbeat, 30)
                post(hello, cmd='config')
                time.sleep(.02)
            except Exception:
                if log.exists():
                    print(log.read_text()[-2200:])
                raise
            finally:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    raise
            assert child.returncode == 0 and not (data / 'daemon.pid').exists()
    assert 'debug_started' in log.read_text()
    assert log.read_text().count('"heartbeat"') >= 6
    menu.remove_from_connection()
    external.remove_from_connection()
    remote.close()
    print('4 daemon lifetimes, real GetLayout calls', menu.calls, 'and 6 heartbeats passed')


if __name__ == '__main__':
    assert os.getenv('GLOBAL_MENU_TEST_BUS') == '1', 'Use the isolated test command'
    if sys.argv[1:] == ['--menu']:
        menu_process()
        sys.exit()
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(HOME=tmp, XDG_RUNTIME_DIR=tmp, WAYLAND_DISPLAY='unavailable')
        os.environ.pop('NIRI_SOCKET', None)
        supervisor_exit()
        ownership()
        shared_zero_id()
        workspace_disconnect(Path(tmp))
        focus_changes(Path(tmp))
        accessibility()
        lifecycle(Path(tmp))
