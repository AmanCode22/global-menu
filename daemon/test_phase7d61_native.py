"""Level C exporter selection and native dispatch without compositor IPC."""
import os
import unittest
from unittest.mock import Mock, patch

from test_daemon import gmd
import native_probe
import bus_worker


class Signal(object):
    def remove(self):
        pass


class FakeExporter(object):
    def __init__(self, path, kind):
        self.path = path
        self.kind = kind
        self.events = []

    def Introspect(self, **_kwargs):
        if self.path == '/':
            return ('<node><node name="MenuBar"/><node name="org"/>'
                    '<node name="StatusNotifierItem"/><node name="tray"/></node>')
        if self.path == '/MenuBar':
            if self.kind == 'none':
                return '<node/>'
            return '<node><interface name="%s"/></node>' % native_probe.DBUSMENU
        if self.path == '/StatusNotifierItem':
            return '<node><interface name="%s"/></node>' % native_probe.SNI
        if self.path == '/org':
            return '<node><node name="example"/></node>'
        if self.path == '/org/example':
            return '<node><node name="App"/></node>'
        if self.path == '/org/example/App':
            return ('<node><interface name="org.gtk.Actions"/>'
                    '<node name="menus"/></node>')
        if self.path == '/org/example/App/menus':
            return '<node><node name="menubar"/></node>'
        if self.path == '/org/example/App/menus/menubar':
            return '<node><interface name="org.gtk.Menus"/></node>'
        return '<node/>'

    def Get(self, *_args, **_kwargs):
        return '/tray'

    def connect_to_signal(self, *_args, **_kwargs):
        return Signal()

    def GetLayout(self, *_args, **_kwargs):
        return (1, (0, {}, [(1, {'label': 'File', 'children-display': 'submenu'},
                             [(2, {'label': 'Run', 'enabled': 1}, [])])]))

    def Event(self, *args, **_kwargs):
        self.events.append(args)

    def Start(self, groups, **_kwargs):
        return [(0, 0, [{'label': 'File', ':submenu': (0, 1)}]),
                (0, 1, [{'label': 'Run', 'action': 'app.run'}])]

    def End(self, *_args, **_kwargs):
        pass

    def DescribeAll(self, **_kwargs):
        return {'run': (True, None, [])}

    def Activate(self, *args, **_kwargs):
        self.events.append(args)


class OversizedExporter(FakeExporter):
    def Introspect(self, **_kwargs):
        if self.path == '/':
            return '<node>' + ''.join(
                '<node name="child%d"/>' % index for index in range(64)
            ) + '</node>'
        return '<node/>'


class MalformedExporter(FakeExporter):
    def Introspect(self, **_kwargs):
        if self.path == '/':
            return '<node><node/></node>'
        return '<node/>'


class FakeBus(object):
    def __init__(self):
        self.names = [':1.10', ':1.11', ':1.12']
        self.objects = {}
        self.pids = {}

    def get_object(self, name, path, **_kwargs):
        if name == 'org.freedesktop.DBus':
            return self
        return self.objects.setdefault((str(name), str(path)),
                                       FakeExporter(str(path), 'fake'))

    def ListNames(self, **_kwargs):
        return self.names

    def GetConnectionUnixProcessID(self, _name, **_kwargs):
        return self.pids.get(str(_name), os.getpid())


class Phase7D61NativeTests(unittest.TestCase):
    def test_production_exporter_scan_keeps_duplicates_and_excludes_tray(self):
        bus = FakeBus()
        # Two independent registered-style exporters have the same menu path;
        # both remain choices and neither is implicitly selected.
        bus.names = [':1.10', ':1.11', ':1.12']
        for owner in bus.names:
            bus.objects[(owner, '/')] = FakeExporter('/', 'fake')
            bus.objects[(owner, '/MenuBar')] = FakeExporter('/MenuBar', 'fake')
        # The third owner also exports a status-notifier menu; it is excluded.
        bus.objects[(':1.12', '/')] = FakeExporter('/', 'fake')
        bus.objects[(':1.12', '/MenuBar')] = FakeExporter('/MenuBar', 'none')
        bus.objects[(':1.12', '/StatusNotifierItem')] = FakeExporter('/StatusNotifierItem', 'fake')
        bus.objects[(':1.12', '/tray')] = FakeExporter('/MenuBar', 'fake')

        with patch.object(native_probe, '_start_time', return_value='123'):
            candidates = native_probe.discover_exporters(bus)
        dbus_candidates = [c for c in candidates if c['kind'] == 'dbusmenu']
        self.assertEqual(len(dbus_candidates), 2)
        self.assertEqual({c['sender'] for c in dbus_candidates}, {':1.10', ':1.11'})
        self.assertEqual(len({c['id'] for c in dbus_candidates}), 2)
        self.assertFalse(any(c['sender'] == ':1.12' and c['kind'] == 'dbusmenu'
                             for c in candidates))

    def test_production_scan_finds_gtk_menus_and_action_group(self):
        bus = FakeBus()
        bus.names = [':1.20']
        with patch.object(native_probe, '_start_time', return_value='123'):
            candidates = native_probe.discover_exporters(bus)
        gtk = [c for c in candidates if c['kind'] == 'gtk']
        self.assertEqual(len(gtk), 1)
        self.assertEqual(gtk[0]['sender'], ':1.20')
        self.assertEqual(gtk[0]['menu_path'], '/org/example/App/menus/menubar')
        self.assertEqual(gtk[0]['app_path'], '/org/example/App')

    def test_bad_owner_does_not_abort_later_exporter_scan(self):
        bus = FakeBus()
        bus.names = [':1.10', ':1.11', ':1.12']
        bus.objects[(':1.10', '/')] = MalformedExporter('/', 'fake')
        bus.objects[(':1.11', '/')] = OversizedExporter('/', 'fake')
        bus.objects[(':1.12', '/')] = FakeExporter('/', 'fake')

        with patch.object(native_probe, '_start_time', return_value='123'):
            candidates = native_probe.discover_exporters(bus)

        self.assertTrue(candidates)
        self.assertEqual({candidate['sender'] for candidate in candidates}, {':1.12'})

    def test_selected_owner_lifetime_is_revalidated(self):
        bus = FakeBus()
        bus.names = [':1.22']
        bus.objects[(':1.22', '/')] = FakeExporter('/', 'fake')
        bus.objects[(':1.22', '/MenuBar')] = FakeExporter('/MenuBar', 'fake')
        with patch.object(native_probe, '_start_time', return_value='123'):
            candidates = native_probe.discover_exporters(bus)
            candidate = next(c for c in candidates if c['kind'] == 'dbusmenu')
            self.assertEqual(native_probe.validate_exporter(bus, candidate), candidate)
            bus.pids[':1.22'] = os.getpid() + 1
            self.assertIsNone(native_probe.validate_exporter(bus, candidate))

    def _daemon(self, candidate, bus):
        daemon = gmd.GlobalMenuDaemon('/tmp', '')
        daemon.session = bus
        daemon.registrar = Mock()
        daemon.registrar._sender_pid.return_value = os.getpid()
        daemon._publish_capabilities = Mock()
        daemon._exporter_candidates = {candidate['id']: candidate}
        daemon._manual_exporter = None
        daemon.reader = None
        daemon.wayland = None
        daemon.mapping = None
        daemon.app_id = ''
        daemon.app_title = ''
        daemon.app_name = ''
        daemon.out = gmd.StdoutBridge()
        return daemon

    def test_real_dbusmenu_reader_dispatch_is_explicit_and_provider_independent(self):
        candidate = dict(id='dbus-export', kind='dbusmenu', sender=':1.30',
                         menu_path='/MenuBar', pid=os.getpid(), start_time='123')
        bus = FakeBus()
        menu = FakeExporter('/MenuBar', 'dbusmenu')
        bus.objects[(candidate['sender'], candidate['menu_path'])] = menu
        daemon = self._daemon(candidate, bus)
        daemon._exporter_scan_id = 4
        daemon._exporter_selection_id = 1
        with patch.object(gmd.dbus, 'Interface', side_effect=lambda obj, *_a, **_kw: obj), \
                patch.object(gmd.dbus, 'Array', side_effect=lambda values=(), **_kw: list(values)), \
                patch.object(gmd.dbus, 'Int32', side_effect=lambda n, **_kw: n, create=True), \
                patch.object(gmd.dbus, 'UInt32', side_effect=lambda n, **_kw: n, create=True), \
                patch.object(gmd.compatibility, '_start_time', return_value='123'), \
                patch.object(gmd.supervisor, 'run', return_value={'candidate': candidate}), \
                patch.object(gmd.GLib, 'idle_add', side_effect=lambda fn, *args: fn(*args)):
            daemon._validate_exporter(4, 1, candidate)
            self.assertEqual(daemon._manual_exporter, candidate)
            # Manual action is gated by the explicitly selected live sender,
            # not by a compositor adapter that is disconnected/unavailable.
            daemon.wayland = Mock()
            daemon.wayland.focused_window.return_value = None
            key = next(k for k in daemon.reader.actions if k.endswith('Run'))
            result = daemon.handle_command({'cmd': 'activate', 'id': daemon.out.tree_seq,
                                            'key': key})
            self.assertTrue(result)
            self.assertTrue(menu.events)
            # A vanished/replaced sender and a stale exporter selection fail closed.
            daemon.registrar._sender_pid.return_value = os.getpid() + 1
            self.assertFalse(daemon.handle_command({'cmd': 'activate', 'id': daemon.out.tree_seq,
                                                    'key': key}))
            daemon.registrar._sender_pid.return_value = os.getpid()
            daemon._ready = True
            daemon._schedule_resolve = Mock()
            daemon._bus_name_vanished(candidate['sender'], candidate['sender'], '')
            self.assertIsNone(daemon._manual_exporter)
            self.assertIsNone(daemon.reader)
            self.assertFalse(daemon.last_tree)

    def test_real_gtk_reader_dispatches_only_scoped_app_actions(self):
        candidate = dict(id='gtk-export', kind='gtk', sender=':1.40',
                         menu_path='/org/example/App/menus/menubar',
                         app_path='/org/example/App', pid=os.getpid(), start_time='123')
        bus = FakeBus()
        daemon = self._daemon(candidate, bus)
        with patch.object(gmd.dbus, 'Interface', side_effect=lambda obj, *_a, **_kw: obj), \
                patch.object(gmd.dbus, 'Array', side_effect=lambda values=(), **_kw: list(values)), \
                patch.object(gmd.dbus, 'Dictionary', side_effect=lambda *args, **_kw: dict(*args)), \
                patch.object(gmd.compatibility, '_start_time', return_value='123'):
            self.assertTrue(daemon._install_manual_exporter(candidate))
            key = next(k for k in daemon.reader.actions if k.endswith('Run'))
            self.assertTrue(daemon.handle_command({'cmd': 'activate', 'id': daemon.out.tree_seq,
                                                   'key': key}))
            app_group = bus.objects[(candidate['sender'], candidate['app_path'])]
            self.assertTrue(app_group.events)
            daemon._exporter_candidates.clear()
            daemon._exporter_scan_id = 2
            self.assertFalse(daemon.handle_command({
                'cmd': 'selectExporter', 'id': daemon.out.tree_seq,
                'scan': 1, 'exporter': candidate['id'],
            }))

    def test_automatic_probe_does_not_match_app_labels_without_pid_proof(self):
        with patch.object(bus_worker, 'Registrar') as registrar:
            registrar.return_value.caches.return_value = [dict(), dict(), []]
            result = bus_worker.native(
                FakeBus(), app='org.example.App', pid=None, tracked=True,
                snapshot={'caches': [dict(), dict(), []], 'registrations': []},
            )
        self.assertIsNone(result['match'])
        self.assertIsNone(result['gtk'])

    def test_explicit_exporter_survives_provider_disconnect(self):
        candidate = dict(id='dbus-export', kind='dbusmenu', sender=':1.30',
                         menu_path='/MenuBar', pid=os.getpid(), start_time='123')
        daemon = self._daemon(candidate, FakeBus())
        daemon.registrar.registrations = []
        daemon._manual_exporter = candidate
        daemon.reader = Mock(stopped=False)
        daemon.wayland = Mock()
        daemon.wayland.focused_window.return_value = None
        daemon.wayland.has_toplevels.return_value = False
        daemon.resolve_fallthrough = Mock()
        daemon._schedule_probe = Mock()
        daemon._install_manual_exporter = Mock(return_value=True)

        daemon.resolve()

        daemon._install_manual_exporter.assert_called_once_with(candidate)
        self.assertEqual(daemon._manual_exporter, candidate)

    def test_clearing_exporter_republishes_capabilities(self):
        candidate = dict(id='dbus-export', kind='dbusmenu', sender=':1.30',
                         menu_path='/MenuBar', pid=os.getpid(), start_time='123')
        daemon = self._daemon(candidate, FakeBus())
        daemon._ready = True
        daemon._manual_exporter = candidate
        daemon.reader = Mock(stopped=False)
        daemon.resolve = Mock()

        self.assertTrue(daemon.handle_command({
            'cmd': 'clearExporter', 'id': daemon.out.tree_seq,
        }))

        daemon.resolve.assert_called_once_with()
        daemon._publish_capabilities.assert_called_once_with()
        self.assertIsNone(daemon._manual_exporter)

    def test_explicit_mapping_blocks_exporter_selection_capability(self):
        daemon = self._daemon({'id': 'native-export'}, FakeBus())
        daemon._ready = True
        daemon.store = Mock(mappings={})
        daemon.keyer = Mock(available=Mock(return_value=False))
        daemon.mapping = {'blank': True}

        features = daemon._features()

        self.assertFalse(features['nativeExporterSelectionAvailable'])
        self.assertTrue(features['nativeExporterSelectionBlocked'])

    def test_empty_selected_exporter_clears_and_refreshes_capabilities(self):
        candidate = dict(id='dbus-export', kind='dbusmenu', sender=':1.30',
                         menu_path='/MenuBar', pid=os.getpid(), start_time='123')
        daemon = self._daemon(candidate, FakeBus())
        reader = Mock(stopped=False)
        reader.empty.return_value = True
        daemon.reader = reader
        daemon._manual_exporter = candidate
        daemon.source_name = 'dbusmenu'
        daemon.resolve_fallthrough = Mock(return_value=False)

        daemon._reader_changed_idle()

        reader.stop.assert_called_once_with()
        daemon.resolve_fallthrough.assert_called_once_with()
        daemon._publish_capabilities.assert_called_once_with()
        self.assertIsNone(daemon._manual_exporter)

    def test_native_reader_becoming_available_refreshes_capabilities(self):
        daemon = self._daemon({'id': 'native-reader'}, FakeBus())
        reader = Mock(stopped=False)
        reader.empty.return_value = False
        daemon.reader = reader
        daemon.source_name = 'none'
        daemon.native_source = 'dbusmenu'
        daemon.tree_payload = Mock(return_value=[{'label': 'Run'}])
        daemon.emit_current = Mock()
        daemon._stop_events = Mock()
        daemon._cancel_discovery = Mock()

        daemon._reader_changed_idle()

        self.assertEqual(daemon.source_name, 'dbusmenu')
        daemon.emit_current.assert_called_once_with()
        daemon._publish_capabilities.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
