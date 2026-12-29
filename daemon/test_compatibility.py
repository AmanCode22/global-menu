"""Run from daemon/ with python3 test_compatibility.py. No live bus."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

# Reuse the daemon suite's offline dbus and GLib environment.
from test_daemon import gmd
import accessible as a
from compatibility import Cache, Refused, matches
from native_probe import inspect_owner, DBUSMENU, GTK, SNI
from shortcuts import ShortcutStore


def row(name='Print', route=None, role=35, children=None):
    return dict(label=name, route=route or [0,0], role=role, down=1,
                children=children or [])


def tree():
    return [row('File', [0], 33, [row()])]


class Backend(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Cache(tmp.name, 'example')
        d = self.d = gmd.GlobalMenuDaemon(tmp.name, '')
        d.app_id = 'example'
        d.worker = Mock()
        d.emit_current = Mock()
        d.fallback = Mock()
        d.fallback.build_tree.return_value = ([{'label':'Session'}], {})
        d.mapping = None
        d.target = None
        d.config['accessibleMenus'] = True

    def test_version_and_window_isolation(self):
        one = Cache(self.d.data_dir, 'example', 'a' * 64)
        two = Cache(self.d.data_dir, 'example', 'b' * 64)
        one.write('Ready', tree())
        self.assertIsNone(two.read())
        self.assertEqual(one.read()['status'], 'Ready')
        self.d.target = (1, 'example', 42, 'start')
        self.d._remember(one)
        one.write('Ready', [row('Edit')])
        self.assertEqual(self.d._record(one)['menus'], tree())
        self.d.target = (2, 'example', 42, 'start')
        self.assertEqual(self.d._record(one)['menus'][0]['label'], 'Edit')
        one.write('Cancelled')
        self.d.target = (1, 'example', 42, 'start')
        self.assertEqual(self.d._record(one)['status'], 'Cancelled')
        self.assertEqual(two.read()['status'], 'Cancelled')

    def test_private_atomic(self):
        self.cache.write('Ready', tree())
        path = self.cache.path
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        with patch('os.replace', side_effect=OSError):
            self.assertRaises(OSError, self.cache.write, 'Cleared')
        self.assertEqual(self.cache.read()['menus'], tree())
        self.assertRaises(Refused, self.cache.write, 'Ready', ['x'*300000])

    def test_failure_survives_restart(self):
        for status in ('Interrupted','Cancelled','No menubar','Accessibility disabled',
                       'Timeout','Cleared','Discovery failed','Ambiguous window'):
            self.cache.write(status)
            self.d.resolve_fallthrough()
            self.assertEqual(self.d.status, status)
            self.assertEqual(self.d.source_name, 'fallback')
        self.d.worker.submit.assert_not_called()

    def test_retry_clear_and_old_revision(self):
        d = self.d
        d.resolve = Mock()
        d.handle_command(dict(cmd='clearMenu',id=0))
        self.assertEqual(self.cache.read()['status'],'Cleared')
        d.handle_command(dict(cmd='retryMenu',id=2))
        self.assertTrue(self.cache.path.exists())
        d.handle_command(dict(cmd='retryMenu',id=0))
        self.assertIsNone(self.cache.read())

    def test_corrupt(self):
        for raw in ('!', '{}', '{"schema": 3}', '[]'):
            self.cache.path.write_text(raw)
            self.d.resolve_fallthrough()
            self.assertEqual(self.d.status,'Invalid cache')
        self.d.worker.submit.assert_not_called()

    def test_workspace_focus(self):
        d = self.d
        d.resolve = Mock()
        d._discovery = dict(workspaceId=1, output='A')
        d._workspace_event(dict(WorkspacesChanged=dict(workspaces=[
            dict(id=1, output='A', is_focused=True, active_window_id=4),
            dict(id=2, output='B', is_focused=False, active_window_id=None)])))
        d._workspace_event(dict(WorkspaceActivated=dict(id=2, focused=False)))
        d.resolve.assert_not_called()
        d._workspace_event(dict(WorkspaceActivated=dict(id=2, focused=True)))
        self.assertTrue(d._empty_workspace)
        d.resolve.assert_called_once()

    def test_workspace_loss_cancels_worker_and_rejects_late_completion(self):
        d = self.d
        d.out = Mock()
        d.target = (4, 'example', 1, 'start')
        d._workspace_watch = 23
        d._workspace_event(dict(WorkspacesChanged=dict(workspaces=[
            dict(id=1, output='A', is_focused=True, active_window_id=4)])))
        d._accessible_menu()
        self.assertTrue(d.handle_command(dict(cmd='shieldReady', generation=0, output='A')))
        d._workspace_lost()
        d.worker.submit.return_value.cancel.assert_called_once()
        self.assertEqual(d.out.line.call_args.args[0]['state'], 'cancelled')
        self.assertFalse(d.access_busy)
        self.assertIsNone(d._tracked_placement(d.target))
        d._access_done(0, self.cache, 'Ready', tree())
        self.assertEqual(self.cache.read()['status'], 'Interrupted')
        self.assertEqual(d.status, 'Interrupted')
        self.assertFalse(d.handle_command(dict(cmd='shieldReady', generation=0, output='A')))

    def test_workspace_snapshot_deadline_and_bounded_retries(self):
        d = self.d
        with patch.object(gmd.GLib, 'timeout_add', return_value=99) as timer:
            for attempt in range(4):
                sock = d._workspace_socket = Mock()
                d._workspace_retry = 0
                d._workspace_watch = 23
                d._snapshot_expired(Mock())  # abandoned connection
                sock.close.assert_not_called()
                d._snapshot_expired(sock)
                sock.close.assert_called_once()
            delays = [c.args[0] for c in timer.call_args_list]
            self.assertEqual(delays[:3], [500, 2000, 5000])
            self.assertTrue(15000 <= delays[3] <= 20000)
            d._stopping = True
            self.assertFalse(d._watch_workspaces())

    def test_unknown_output(self):
        self.d.resolve_fallthrough()
        self.d.worker.submit.assert_not_called()
        self.assertIsNone(self.cache.read())

    def test_no_ack_expires_without_starting_worker(self):
        d = self.d
        d.out = Mock()
        with patch.object(gmd.GlobalMenuDaemon, '_tracked_placement', return_value=(1, 'winit')), \
                patch.object(gmd.GLib, 'timeout_add') as timeout:
            d._accessible_menu()
        timeout.call_args.args[1]()
        self.assertFalse(d.handle_command(dict(cmd='shieldReady', generation=0, output='winit')))
        d.worker.submit.assert_not_called()
        self.assertEqual(d.out.line.call_args.args[0]['state'], 'failed')

    def test_publication_failure(self):
        d = self.d
        d.out = Mock()
        d.emit_current.side_effect = OSError
        d._discovery = dict(generation=0, app='example', appName='Example')
        d._access_done(0, self.cache, 'Ready', tree())
        self.assertEqual(d.out.line.call_args.args[0]['state'], 'failed')

    def test_failed_commit(self):
        d = self.d
        d.out = Mock()
        d._discovery = dict(generation=0, app='example', appName='Example')
        with patch.object(self.cache, 'write', side_effect=OSError):
            d._access_done(0, self.cache, 'Ready', tree())
        self.assertEqual(d.out.line.call_args.args[0]['state'], 'failed')

    def test_once(self):
        with patch.object(gmd.GlobalMenuDaemon, '_tracked_placement', return_value=(1, 'winit')):
            self.d.resolve_fallthrough()
        self.d.worker.submit.assert_not_called()
        for output in ('wrong', 'winit', 'winit'):
            self.d.handle_command(dict(cmd='shieldReady', generation=0, output=output))
        self.assertEqual(self.d.status,'Setting up')
        self.d.resolve_fallthrough()
        self.d.worker.submit.assert_called_once()
        self.d._access_done(0,self.cache,'Ready',tree())
        self.assertEqual(self.d.source_name,'atspi')

    def test_late_results(self):
        self.d.generation = 2
        self.d._access_done(1,self.cache,'Ready',tree())
        self.d._finish_probe(1,None,('other','/bar'),None)
        self.assertIsNone(self.cache.read())
        self.d.emit_current.assert_not_called()

    def test_mapping_and_blank_priority(self):
        self.cache.write('Ready',tree())
        self.d.mapping = {'blank':True}
        self.d.resolve_fallthrough()
        self.assertEqual(self.d.last_tree,[])
        self.d.store = ShortcutStore('shortcuts/apps',None)
        self.assertGreaterEqual(len(self.d.store.mappings),293)
        self.d.mapping = {'menus':[{'label':'View','items':[
            {'label':'Zoom','accesskit':{'role':43,'name':'Zoom In'}}]}]}
        self.d.resolve_fallthrough()
        self.assertEqual(self.d.source_name,'shortcut')
        self.assertIn('accesskit',next(iter(self.d.shortcut_actions.values())))

    def test_off(self):
        self.d.config.update(accessibleMenus=False,fallbackMenus=False)
        self.d.resolve_fallthrough()
        self.assertEqual(self.d.last_tree,[])
        self.d.worker.submit.assert_not_called()

    def test_native_priority(self):
        import os
        import compatibility
        pid = os.getpid()
        target = (2, 'example', pid, compatibility._start_time(pid))
        self.d.registrar = Mock()
        self.d.registrar._sender_pid.return_value = pid
        for match, gtk, source in [((':1.4','/bar'),{},'dbusmenu'),(None,{'bus_name':':1.4'},'gtk')]:
            with patch.object(gmd,'DbusMenuReader') as db, patch.object(gmd,'GtkMenuReader') as gm, \
                    patch.object(self.d, '_publish_capabilities'):
                self.d.tree_payload = Mock(return_value=tree())
                db.return_value.empty.return_value = gm.return_value.empty.return_value = False
                self.d._finish_probe(self.d.generation,target,match,gtk)
                self.assertEqual(self.d.source_name,source)
                if match:
                    gm.assert_not_called()

    def test_window_change(self):
        d = self.d
        d.window = Mock(activated=True)
        d.wayland = Mock()
        d.wayland.focused_window.return_value = d.window
        with patch.object(gmd,'focus',return_value=(2,'example',3,'4')):
            self.assertRaises(Refused,d._guard,0,(1,'example',3,'4'))
            d._guard(0,(2,'example',3,'4'))
            d.window.activated = False
            self.assertRaises(Refused,d._guard,0,(2,'example',3,'4'))


    def test_native_stale_activation_requires_independent_identity(self):
        d = self.d
        d.window = Mock(activated=False)
        d.wayland = Mock()
        d.wayland.focused_window.return_value = d.window
        target = (2, 'example', 3, '4')
        with patch.object(gmd, 'focus', return_value=target) as live, patch.object(
                gmd, 'comm', return_value='native') as name:
            for source in ('dbusmenu', 'gtk'):
                d.source_name = source
                d._guard(0, target, native_dispatch=True)
                self.assertRaises(Refused, d._guard, 0, target)
            for changed in ((2,'example',3,'5'), (7,'example',3,'4'),
                            (2,'different',3,'4'), (2,'example',8,'4'), None):
                live.return_value = changed
                self.assertRaises(Refused, d._guard, 0, target, native_dispatch=True)
            live.return_value = target
            self.assertRaises(Refused, d._guard, 0, None, native_dispatch=True)
            self.assertRaises(Refused, d._guard, 0, (2,'example',3,''), native_dispatch=True)
            for process in ('xwayland-satellite', 'xdg-dbus-proxy', ''):
                name.return_value = process
                self.assertRaises(Refused, d._guard, 0, target, native_dispatch=True)
            name.return_value = 'native'
            for source in ('shortcut', 'atspi', 'fallback'):
                d.source_name = source
                self.assertRaises(Refused, d._guard, 0, target, native_dispatch=True)
            d.source_name = 'dbusmenu'
            def changed_window():
                d.wayland.focused_window.return_value = Mock(activated=True)
                return target
            live.side_effect = changed_window
            self.assertRaises(Refused, d._guard, 0, target, native_dispatch=True)

    def test_multipage_ribbon_cache(self):
        pages = {f'Tab{i}': tree() for i in range(15)}
        self.cache.write('Ready', tree(), pages=pages)
        data = self.cache.read()
        self.assertEqual(data['schema'], 2)
        self.assertEqual(len(data['pages']), 12)
        self.assertNotIn('Tab0', data['pages'])
        self.assertIn('Tab14', data['pages'])
        # Byte budget is independent of the number of pages. The current
        # menu remains usable when older large pages must be evicted.
        current = tree()
        large = [{'label': 'x' * 100000}]
        self.cache.write('Ready', current, pages={'old': large, 'middle': large, 'new': large})
        data = self.cache.read()
        self.assertEqual(data['menus'], current)
        self.assertEqual(list(data['pages']), ['middle', 'new'])
        self.assertLessEqual(self.cache.path.stat().st_size, 256 * 1024)
        self.cache.write('Ready', current, pages={'oversize': [{'label': 'x' * 300000}]})
        data = self.cache.read()
        self.assertEqual(data['schema'], 1)
        self.assertEqual(data['menus'], current)
        self.assertEqual(data['pages'], {})
        # Corrupt pages must be rejected cleanly
        raw = dict(schema=2, app=self.cache.path.stem, status='Ready', menus=[], pages='bad')
        self.cache.path.write_text(json.dumps(raw))
        self.assertEqual(self.cache.read()['status'], 'Invalid cache')
        # Schema 1 records remain readable with empty pages map
        raw1 = dict(schema=1, app=self.cache.path.stem, status='Ready', menus=tree())
        self.cache.path.write_text(json.dumps(raw1))
        self.assertEqual(self.cache.read()['pages'], {})

    def test_transient_ipc_does_not_lock_cache(self):
        # 1st and 2nd transient failures back off without permanent lock
        self.cache.write('Interrupted')
        self.d._access_done(0, self.cache, 'ipc_unavailable', None)
        self.assertIsNone(self.cache.read())
        self.d._accessible_menu()
        self.d.worker.submit.assert_not_called()
        # Simulate cooldown expiry for 2nd failure
        self.d._ipc_retries[self.d.app_id] = (1, 0.0)
        self.cache.write('Interrupted')
        self.d._access_done(0, self.cache, 'ipc_unavailable', None)
        self.assertIsNone(self.cache.read())
        # 3rd consecutive failure writes a persistent lock
        self.cache.write('Interrupted')
        self.d._access_done(0, self.cache, 'ipc_unavailable', None)
        self.assertEqual(self.cache.read()['status'], 'ipc_unavailable')
        self.assertNotIn(self.d.app_id, self.d._ipc_retries)
        # Real discovery failure locks immediately on 1st attempt
        self.cache.write('Interrupted')
        self.d._access_done(0, self.cache, 'No menubar', None)
        self.assertEqual(self.cache.read()['status'], 'No menubar')

    def test_worker_ipc_timeout_in_subprocess(self):
        import socket, subprocess, sys, threading
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = str(Path(tmp) / 'niri.sock')
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(sock_path)
            server.listen(4)
            stop = threading.Event()
            def serve():
                server.settimeout(0.2)
                while not stop.is_set():
                    try:
                        conn, _ = server.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    with conn:
                        conn.recv(1024)
                        time.sleep(0.75)
                        try:
                            conn.sendall(b'{"Ok":{"FocusedWindow":{"id":1}}}\n')
                        except OSError:
                            pass
            t = threading.Thread(target=serve, daemon=True)
            t.start()
            try:
                code_main = (
                    'import compatibility; '
                    f'compatibility._niri_request({sock_path!r}, "FocusedWindow")'
                )
                r_main = subprocess.run([sys.executable, '-c', code_main],
                                        capture_output=True, text=True, timeout=5)
                self.assertNotEqual(r_main.returncode, 0)
                code_worker = (
                    'import compatibility; compatibility.set_worker_process(True); '
                    f'print(compatibility._niri_request({sock_path!r}, "FocusedWindow")["id"])'
                )
                r_worker = subprocess.run([sys.executable, '-c', code_worker],
                                          capture_output=True, text=True, timeout=5)
                self.assertEqual(r_worker.returncode, 0, r_worker.stderr)
                self.assertEqual(r_worker.stdout.strip(), '1')
            finally:
                stop.set()
                server.close()
                t.join(timeout=2)

    def test_guard_transient_ipc_retry(self):
        d = self.d
        d.window = Mock(activated=True)
        d.wayland = Mock()
        d.wayland.focused_window.return_value = d.window
        target = (2, 'example', 3, '4')
        with patch.object(gmd, 'focus', side_effect=[Refused('ipc_unavailable'), target]), patch('time.sleep'):
            d._guard(0, target)
        with patch.object(gmd, 'focus', side_effect=[Refused('ipc_unavailable'), (9, 'other', 3, '4')]), patch('time.sleep'):
            self.assertRaises(Refused, d._guard, 0, target)


class Protocol(unittest.TestCase):
    def test_native_paths(self):
        bus = Mock()
        def obj(owner,path,**kw):
            self.assertFalse(kw['introspect'])
            children = {'/':['StatusNotifierItem'], '/MenuBar':['0'],
                        '/MenuBar/0':['x','y'], '/org/appmenu/gtk/window':['menus'],
                        '/org/appmenu/gtk/window/menus':['menubar']}
            interface = {'/StatusNotifierItem':SNI,'/MenuBar/0/x':DBUSMENU,
                         '/MenuBar/0/y':DBUSMENU,'/org/appmenu/gtk/window/menus/menubar':GTK}
            o = Mock()
            xml = ''.join(f'<node name="{n}"/>' for n in children.get(path,[]))
            o.Introspect.return_value = f'<node>{xml}<interface name="{interface.get(path)}"/></node>'
            o.Get.return_value = '/MenuBar/0/y'
            return o
        bus.get_object.side_effect = obj
        self.assertCountEqual(inspect_owner(bus,'owner',time.monotonic()+1),
            [('/MenuBar/0/x',DBUSMENU),('/org/appmenu/gtk/window/menus/menubar',GTK)])
        self.assertRaises(Refused,inspect_owner,bus,'owner',0)

    def test_identity(self):
        with patch('compatibility.comm',return_value='xwayland-satell'):
            self.assertFalse(matches('app',1,1))
        names = {1:'app',2:'xdg-dbus-proxy'}
        with patch('compatibility.comm',side_effect=names.get):
            self.assertTrue(matches('app',1,1))
            self.assertFalse(matches('app',1,2))
            with patch('compatibility.sandbox',return_value=('app','instance')), patch('compatibility.proxy_socket',return_value=True):
                self.assertTrue(matches('app',1,2))

    def test_privacy(self):
        for label in ('Alice','/home/name','Recent','file.pdf','name@example.org','Chat','Window 1'):
            self.assertIsNone(a.command(label))
        session = object.__new__(a.Session)
        session.root = ('s','/')
        session.kids = lambda r: [('s','/button')]
        session.role = lambda r: 43
        session.raw_name = Mock()
        self.assertEqual(session.rows(session.root,[]),[])
        session.raw_name.assert_not_called()

    def test_nested_and_duplicates(self):
        menus = tree()
        menus[0]['children'] += [{'separator':True},row('Zoom',[0,2],33,
             [row('Print',[0,2,0],8),row('Print',[0,2,1],45)])]
        actions = {}
        rendered = a.render(menus,actions)
        self.assertEqual(len(actions),3)
        self.assertEqual(rendered[0]['children'][2]['children'][1]['toggleType'],'radio')
        menus[0]['children'][0]['route'] = [2,0]
        self.assertRaises(Refused,a.render,menus,{})

    def test_stale_route(self):
        session = object.__new__(a.Session)
        session.root = ('owner','/')
        session.kids = lambda r: [('owner','/x')]
        session.role = lambda r: 35
        session.name = lambda r: 'Exit'
        self.assertRaises(Refused,session.resolve,row())

    def test_accel(self):
        self.assertEqual(a.accelerator('Copy\tCtrl+C',[]),'<Ctrl>C')
        self.assertEqual(a.accelerator('Copy',[('click','',';;<Control>c')]),'<Control>c')
        self.assertEqual(a.accelerator('Copy\tprivate',[]),'')

    @patch.object(a.dbus, "Int32", int, create=True)
    def test_actions(self):
        s = object.__new__(a.Session)
        s.work = False
        s.app = 'app'
        s.guard = Mock()
        s.state = lambda ref: {8,25,30}
        s.call = Mock(return_value=[('','','')])
        self.assertFalse(s.action('ref'))
        s.call.side_effect = [[('Click','','')],TimeoutError()]
        self.assertRaises(TimeoutError,s.action,'ref')
        self.assertEqual(s.call.call_count,3)
        s.call.side_effect = [[('click','','')]]
        s.state = lambda ref: {25,30}
        self.assertRaises(Refused,s.action,'ref')

    def test_navigation(self):
        s = object.__new__(a.Session)
        s.app, s.work, s.opened = a.NOTION,False,True
        s.resolve = lambda n: n['label']
        s.open = Mock()
        s.key = Mock()
        s.state = Mock(side_effect=[{8},{8,25,30},{8,25,30},{8,25,30,23}])
        with patch('accessible.time.sleep'):
            s.activate([tree()[0],row()])
        self.assertEqual([x.args[0] for x in s.key.call_args_list],['Down','Return'])

    def test_no_enter_after_switch(self):
        s = object.__new__(a.Session)
        s.app, s.work, s.opened = a.NOTION, False, True
        s.resolve = lambda n: n['label']
        s.open = Mock()
        s.keyer = Mock()
        s.guard = Mock(side_effect=[None, Refused('Cancelled')])
        s.state = Mock(side_effect=[{8},{8,25,30},{8,25,30},{8,25,30,23}])
        with patch('accessible.time.sleep'):
            self.assertRaises(Refused, s.activate, [tree()[0],row()])
        s.keyer.send.assert_called_once_with('Down')

    def test_gtk_cycle(self):
        reader = gmd.GtkMenuReader(None, 'app', '/', None, '/bar', None)
        reader.results['/bar'] = {(0,0):[{':section':(0,0)}]}
        reader.build_tree()
        self.assertTrue(reader.empty())

    def test_gtk_disabled(self):
        reader = gmd.GtkMenuReader(None, 'app', '/', None, '/bar', None)
        reader.action_groups['app'] = {'open':(False, [])}
        reader.results['/bar'] = {(0,0):[{'action':'app.open','label':'Open'}]}
        reader.build_tree()
        self.assertFalse(gmd.GlobalMenuDaemon.tree_payload(reader)[0]['enabled'])

    def test_failed_injection(self):
        with patch('keyer.subprocess.run',side_effect=OSError):
            self.assertFalse(gmd.Keyer().send('<Ctrl>c'))


class StateEvents(unittest.TestCase):
    def test_coalescing_ownership_and_overflow(self):
        from state_events import Batch
        batch = Batch(':1.2', ['/a'] + ['/' + str(i) for i in range(200)])
        self.assertFalse(batch.add(':1.3', '/a', 'StateChanged', 'checked', True))
        for i in range(500):
            batch.add(':1.2', '/a', 'StateChanged', 'checked', i % 2)
        self.assertEqual(batch.drain()['changes'], [['/a', 'checked', True]])
        for i in range(200):
            batch.add(':1.2', '/' + str(i), 'ChildrenChanged', 'add', 0)
        result = batch.drain()
        self.assertTrue(result['overflow'])
        self.assertEqual(len(result['changes']), 128)

    def live_menu(self):
        d = gmd.GlobalMenuDaemon('/unused', '')
        d.config['accessibleMenus'] = True
        d.emit_current = Mock()
        menus = tree()
        leaf = menus[0]['children'][0]
        leaf.update(role=45, _state={a.VISIBLE, a.ENABLED}, _ref=[':1.2', '/a'])
        d._show_accessible(menus)
        d.target = (1, 'demo', 1, 'start')
        with patch.object(gmd.state_events, 'Watch') as watcher:
            d._watch_states(menus)
        return d, watcher.return_value, watcher.call_args.args[2]

    def test_document_burst_before_menu_disable(self):
        d, watch, paths = self.live_menu()
        batch = gmd.state_events.Batch(':1.2', paths)
        for i in range(128):
            batch.add(':1.2', f'/document/{i}', 'StateChanged', 'checked', True)
        batch.add(':1.2', '/a', 'StateChanged', 'enabled', False)
        with patch.object(gmd.GLib, 'timeout_add') as timer:
            d._apply_events(0, watch, batch.drain())
            self.assertFalse(d.last_tree[0]['children'][0]['enabled'])
            for i in range(512):
                batch.add(':1.2', f'/document/{i}', 'ChildrenChanged', 'add', 0)
            self.assertEqual(batch.drain(), dict(changes=[], overflow=False))
            timer.assert_not_called()
        d.emit_current.assert_called_once()

    def test_listener_exit_retires_rows_and_bounds_recovery(self):
        d, watch, _ = self.live_menu()
        d._read_states = Mock()
        with patch.object(gmd.GLib, 'timeout_add', return_value=42) as timer:
            d._events_lost(0, Mock())
            timer.assert_not_called()
            for _ in range(3):
                d._events = watch
                d._events_lost(0, watch)
                self.assertFalse(d.last_tree or d.shortcut_actions)
                self.assertEqual(d.status, 'Refresh required')
                if d._event_refresh:
                    timer.call_args.args[1]()
            self.assertEqual(timer.call_count, 2)
            self.assertEqual(d._read_states.call_count, 2)
            # A queued callback from the previous focus must be inert.
            d.generation += 1
            d._read_states.reset_mock()
            timer.call_args.args[1]()
            d._read_states.assert_not_called()

    def test_delta_without_traversal(self):
        d, watch, _ = self.live_menu()
        batch = dict(changes=[['/a', 'enabled', False], ['/a', 'checked', True]], overflow=False)
        d._apply_events(1, watch, batch)
        d._apply_events(0, Mock(), batch)
        d.emit_current.assert_not_called()
        with patch.object(a, 'render', side_effect=AssertionError):
            d._apply_events(0, watch, batch)
        d.emit_current.assert_called_once()
        row = d.last_tree[0]['children'][0]
        self.assertTrue(row['toggleState'])
        self.assertFalse(row['enabled'])
        self.assertNotIn(':1.2', json.dumps(a.persistent([d.shortcut_actions[row['key']][0]])))


if __name__ == '__main__':
    unittest.main()
