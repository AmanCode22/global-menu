"""Regressions for the final release review of PR #13 (feature/wayland-menu-discovery).

Every test exercises production code paths with the same fixtures the offline
suite already uses. No compositor, session bus or AT-SPI registry is needed.
"""
import json
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from test_daemon import focused_bridge, gmd
import waybridge as wb
import accessible
import bus_worker
import compat_setup as cs
import menureader as mr
import native_probe
import shortcuts
from compatibility import Refused
from hudsearch import HudIndex, shortcut


def _daemon(events):
    with tempfile.TemporaryDirectory() as tmp:
        d = gmd.GlobalMenuDaemon(tmp, '')
    d.out = gmd.StdoutBridge()
    d.out.line = events.append
    d._ready = True
    d.registrar = Mock(owned=True)
    d.store = Mock(mappings={})
    d.fallback = Mock(actions={})
    return d


def _publish(d, tree=None, source='shortcut'):
    d.last_tree = tree if tree is not None else [
        {'label': 'File', 'key': 'File', 'children': [
            {'label': 'New', 'key': 'New', 'enabled': True}]}]
    d.source_name = source
    d.revisions[d.out.tree_seq] = (d.generation, source, {})
    d.emit_current()
    return d.out.tree_seq


class DirectBarControls(unittest.TestCase):
    """The bar's Maximize/Close pills post {cmd: window, windowId, menuId}."""

    def setUp(self):
        self.events = []
        self.d = d = _daemon(self.events)
        focused_bridge(self, d)
        self.queue = []
        timer = patch.object(gmd.GLib, 'timeout_add',
                             side_effect=lambda delay, fn, *a: self.queue.append(lambda: fn(*a)))
        timer.start()
        self.addCleanup(timer.stop)
        focus = patch.object(gmd, 'focus', return_value=None)
        focus.start()
        self.addCleanup(focus.stop)

    def body(self, **extra):
        return dict({'cmd': 'window', 'action': 'maximize', 'windowId': self.d.window.wid,
                     'menuId': self.d.out.tree_seq, 'label': 'Maximize',
                     'requestId': 'bar-1-1'}, **extra)

    def test_widget_body_is_accepted_and_reaches_the_compositor(self):
        d = self.d
        d._publish_capabilities()
        self.assertEqual(self.queue, [])
        revision = _publish(d)
        # The fixture bridge has no compositor socket; observe the request at
        # the wire boundary instead.
        sent = []
        send = patch.object(d.wayland, '_send',
                           side_effect=lambda wid, opcode, *a: sent.append((wid, opcode)) or True)
        send.start()
        self.addCleanup(send.stop)
        self.assertTrue(d.handle_command(self.body()))
        self.assertEqual(len(self.queue), 1, 'a direct control waits for focus proof')
        self.assertEqual(sent, [], 'nothing is sent before the focus wait')
        self.queue.pop(0)()
        self.assertEqual(sent, [(d.window.wid, wb.REQ_SET_MAXIMIZED)])
        self.assertFalse(any(e['type'] == 'command-result' for e in self.events))

    def test_revision_fields_must_all_name_the_live_revision(self):
        d = self.d
        revision = _publish(d)
        stale = dict(self.body(), menuId=revision - 1)
        self.assertFalse(d.handle_command(stale))
        self.assertFalse(d.handle_command(dict(self.body(), id=revision - 1)))
        # A current menuId cannot vouch for a stale id and vice versa.
        self.assertFalse(d.handle_command(dict(self.body(), id=revision - 1, menuId=revision)))
        self.assertFalse(d.handle_command({'cmd': 'window', 'action': 'close',
                                          'windowId': d.window.wid, 'requestId': 'r'}))
        self.assertFalse(d.handle_command(dict(self.body(), menuId=True)))
        self.assertFalse(d.handle_command(dict(self.body(), id=True)))
        self.assertFalse(d.handle_command(dict(self.body(), id=float(revision))))
        self.assertFalse(d.handle_command(dict(self.body(), windowId=d.window.wid + 1)))
        self.assertEqual(self.queue, [])

    def test_panel_close_window_row_keeps_its_id_binding(self):
        d = self.d
        revision = _publish(d)
        d._empty_workspace = False
        row = {'cmd': 'window', 'action': 'close', 'id': revision,
               'windowId': d.window.wid, 'requestId': 'panel-1', 'label': 'Menu action'}
        self.assertTrue(d.handle_command(row))
        self.assertEqual(len(self.queue), 1)
        self.assertFalse(d.handle_command(dict(row, id=revision - 1, requestId='panel-2')))
        self.assertEqual(len(self.queue), 1, 'a stale row dispatches nothing')

    def test_publication_orders_window_state_before_every_menu(self):
        events = []
        d = _daemon(events)
        d.wayland = Mock()
        d.wayland.has_toplevels.return_value = True
        d.wayland.window_state.return_value = {
            'appId': 'org.gnome.TextEditor', 'title': 'Draft', 'maximized': False,
            'minimized': False, 'fullscreen': False}
        d.wayland.toplevels = {14: Mock(minimized=False, activated=True)}
        d.wayland.workspace_provider = None
        d._publish_capabilities = lambda: None
        first = _publish(d)
        self.assertEqual([e['type'] for e in events], ['window', 'menu'])
        self.assertEqual(events[0]['desktop'], False)
        self.assertEqual(events[1]['id'], first)
        # Unchanged occupancy is not republished; a changed window state
        # precedes the next menu instead of trailing it on an idle callback.
        events.clear()
        d.last_snapshot = None
        d.wayland.window_state.return_value['maximized'] = True
        second = _publish(d)
        self.assertEqual([e['type'] for e in events], ['window', 'menu'])
        self.assertTrue(events[0]['state']['maximized'])
        self.assertEqual(events[1]['id'], second)
        self.assertGreater(second, first)
        events.clear()
        d.last_snapshot = None
        _publish(d)
        self.assertEqual([e['type'] for e in events], ['menu'])


class AsynchronousActivationResults(unittest.TestCase):
    def test_busy_worker_reports_failure_instead_of_silent_success(self):
        self.events = []
        d = _daemon(self.events)
        focused_bridge(self, d)
        queue = []
        timer = patch.object(gmd.GLib, 'timeout_add',
                             side_effect=lambda delay, fn, *a: queue.append(lambda: fn(*a)))
        timer.start()
        self.addCleanup(timer.stop)
        focus = patch.object(gmd, 'focus', return_value=None)
        focus.start()
        self.addCleanup(focus.stop)
        d.source_name = 'atspi'
        d.last_tree = [{'label': 'Font', 'key': 'grp', 'enabled': True, 'children': [
            {'label': 'Bold', 'key': 'accessible-Bold', 'enabled': True}]}]
        d.shortcut_actions = {'accessible-Bold': [{'label': 'Bold', 'role': 43}]}
        revision = _publish(d, d.last_tree, 'atspi')
        d.revisions[revision] = (d.generation, 'atspi', d._bindings())
        d.config['accessibleMenus'] = True
        d.access_busy = 'learning'
        d.pending = None
        d._run_command({'cmd': 'activate', 'requestId': 'r-busy', 'id': revision,
                        'menuId': revision, 'key': 'accessible-Bold'})
        self.assertFalse(any(e['type'] == 'command-result' for e in self.events))
        self.assertTrue(queue)
        queue.pop(0)()
        self.assertEqual(self.events[-1]['type'], 'command-result')
        self.assertFalse(self.events[-1]['ok'])
        self.assertEqual(self.events[-1]['error'], 'access_busy')

    def test_preemption_tolerates_a_failed_submission(self):
        self.events = []
        d = _daemon(self.events)
        focused_bridge(self, d)
        d.source_name = 'atspi'
        d.last_tree = [{'label': 'Font', 'key': 'grp', 'children': [
            {'label': 'Bold', 'key': 'accessible-Bold', 'enabled': True}]}]
        d.shortcut_actions = {}
        d.config['accessibleMenus'] = True
        d.access_busy = 'passive'
        d.pending = None
        # Must not raise: no future exists to cancel.
        d.activate('accessible-Bold', 'r-none', 'Menu action')

    def test_refused_worker_outcome_is_reported_with_its_code(self):
        self.events = []
        d = _daemon(self.events)
        revision = _publish(d)
        d.revisions[revision] = (d.generation, 'atspi', {})
        d._access_done(d.generation, None, 'Ambiguous window', None, False,
                       'r-late', 'Ambiguous window')
        self.assertEqual(self.events[-1]['type'], 'command-result')
        self.assertFalse(self.events[-1]['ok'])
        self.assertEqual(self.events[-1]['error'], 'Ambiguous window')
        count = len(self.events)
        d._access_done(d.generation, None, 'Ready', None, False, 'r-ok', 'Ready')
        results = [e for e in self.events[count:] if e['type'] == 'command-result']
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]['ok'])
        d._access_done(d.generation, None, 'Activation unverified', None, False,
                       'r-tab', 'Activation unverified')
        self.assertEqual(self.events[-1]['error'], 'Activation unverified')


class TabActivationVerification(unittest.TestCase):
    def session(self, selected_after_click):
        state = {'selected': False, 'actions': 0}

        class Session:
            opened = False

            def activate(inner, chain):
                state['actions'] += 1
                state['selected'] = selected_after_click

            def resolve(inner, node):
                return 'tab'

            def state(inner, ref):
                return {23} if state['selected'] else {8, 25, 30}

            def cleanup(inner):
                pass

        return Session(), state

    def run_access(self, selected):
        session, state = self.session(selected)
        guard = {'n': 0}

        def slow_guard():
            guard['n'] += 1
            return True

        sleeps = []
        with patch.object(accessible, 'Session', return_value=session), \
                patch.object(bus_worker, 'guard', side_effect=slow_guard), \
                patch.object(bus_worker.time, 'sleep', side_effect=lambda s: sleeps.append(s)):
            result = bus_worker.access(('', 'demo', 4321, '555'), False,
                                       [{'surface': 'tabs', 'role': 38},
                                        {'label': 'Insert', 'role': 37}])
        return result, state, sleeps

    def test_tab_that_never_reports_selected_is_not_a_success(self):
        with self.assertRaises(Refused) as refused:
            self.run_access(selected=False)
        self.assertEqual(str(refused.exception), 'Activation unverified')
        self.assertIn('Activation unverified', gmd.accessible_reasons)

    def test_tab_that_reports_selected_completes(self):
        result, state, sleeps = self.run_access(selected=True)
        self.assertIsNone(result)
        self.assertEqual(state['actions'], 1)
        self.assertEqual(sleeps, [])


class HudIndexAndAccelerators(unittest.TestCase):
    def test_hud_index_is_built_lazily_per_publication(self):
        out = gmd.StdoutBridge()
        tree = [{'label': 'File', 'children': [
            {'label': 'Save', 'key': 's', 'enabled': True, 'accelLabel': 'Ctrl+S'}]}]
        built = []
        real = HudIndex

        class Counting(real):
            def __init__(inner, *args):
                built.append(args[3])
                super().__init__(*args)

        with patch.object(gmd, 'HudIndex', Counting):
            out.line = lambda payload: None
            self.assertIsNone(out.hud_index)
            out.emit_menu('demo', 'Demo', 'gtk', tree, window_id=7)
            self.assertEqual(built, [], 'publication must not build the index')
            index = out.hud_index
            self.assertEqual(built, [1])
            self.assertIs(out.hud_index, index)
            out.emit_menu('demo', 'Demo', 'gtk', tree, window_id=7)
            self.assertEqual(built, [1])
            self.assertIsNot(out.hud_index, index)
            self.assertEqual(built, [1, 2])
            out.hud_index = 'fixture'
            self.assertEqual(out.hud_index, 'fixture')

    def test_publication_does_not_wait_for_old_hud_build(self):
        import threading
        started, release, published = threading.Event(), threading.Event(), threading.Event()
        out = gmd.StdoutBridge()
        out.line = lambda payload: None
        tree = [{'label': 'File', 'children': [
            {'label': 'Save', 'key': 's', 'enabled': True}]}]
        out.emit_menu('demo', 'Demo', 'gtk', tree, window_id=7)
        real = HudIndex

        def slow(*args):
            started.set()
            if not release.wait(3):
                raise RuntimeError('index build timed out')
            return real(*args)

        results = []
        def publish():
            out.emit_menu('other', 'Other', 'gtk', tree, window_id=8)
            published.set()

        with patch.object(gmd, 'HudIndex', side_effect=slow):
            reader = threading.Thread(target=lambda: results.append(out.hud_index))
            writer = threading.Thread(target=publish)
            reader.start()
            try:
                self.assertTrue(started.wait(1))
                writer.start()
                self.assertTrue(published.wait(1), 'publication blocked on HUD construction')
            finally:
                release.set()
                reader.join(4)
                if writer.ident is not None:
                    writer.join(4)
        self.assertEqual(results, [None])
        self.assertEqual(out.hud_index.window_id, 8)

    def test_accelerator_labels_and_chords_are_normalized(self):
        label = gmd.accel_label
        self.assertEqual(label('<Control>Page_Up'), 'Ctrl+PgUp')
        self.assertEqual(label('<Control>Prior'), 'Ctrl+PgUp')
        self.assertEqual(label('<Control>Page_Down'), label('<Control>Next'))
        self.assertEqual(label('<Control>s'), 'Ctrl+S')
        self.assertEqual(label('Ctrl+t'), 'Ctrl+T')
        self.assertEqual(label('<Shift>ISO_Left_Tab'), 'Shift+Tab')
        self.assertEqual(label('<Control><Shift>ISO_Left_Tab'), 'Ctrl+Shift+Tab')
        self.assertEqual(label('<Control>ISO_Left_Tab'), 'Ctrl+Shift+Tab')
        self.assertEqual(label('<Control>+'), 'Ctrl++')
        self.assertEqual(label('<Control><Shift>+'), 'Ctrl+Shift++')
        self.assertEqual(label('<Control>'), 'Ctrl')
        self.assertEqual(label('<Control>plus'), 'Ctrl++')
        self.assertEqual(label('<Control>F1'), 'Ctrl+F1')
        for text in ('Ctrl+PgUp', 'Ctrl+Page Up', 'Ctrl+PageUp', 'Ctrl+Prior'):
            self.assertEqual(shortcut(text), 'ctrl+pgup', text)
        self.assertEqual(shortcut('Ctrl+Page Down'), shortcut('Ctrl+PgDn'))
        self.assertEqual(shortcut('Ctrl+Esc'), shortcut('Ctrl+Escape'))
        self.assertEqual(shortcut('Ctrl+Return'), shortcut('Ctrl+Enter'))
        self.assertEqual(shortcut('Ctrl+Delete'), shortcut('Ctrl+Del'))
        self.assertEqual(shortcut('Primary+S'), shortcut('Ctrl+S'))
        self.assertEqual(shortcut('Ctrl++'), 'ctrl++')
        self.assertEqual(shortcut('Ctrl+Shift+S'), 'ctrl+shift+s')


class _Typed(int):
    variant_level = 0

    def __new__(cls, value=0, variant_level=0):
        inner = int.__new__(cls, value)
        inner.variant_level = variant_level
        return inner


class _Int32(_Typed):
    pass


class _UInt32(_Typed):
    pass


class _Str(str):
    variant_level = 0

    def __new__(cls, value='', variant_level=0):
        inner = str.__new__(cls, value)
        inner.variant_level = variant_level
        return inner


class _Array(list):
    def __init__(self, iterable=(), signature=None):
        super().__init__(iterable)
        self.signature = signature


class _DBusException(Exception):
    def __init__(self, *args, name='org.freedesktop.DBus.Error.Failed', **kwargs):
        super().__init__(*args)
        self._name = name

    def get_dbus_name(self):
        return self._name


def _fake_dbus():
    return types.SimpleNamespace(Int32=_Int32, UInt32=_UInt32, String=_Str, Array=_Array,
                                 Interface=lambda obj, iface=None: obj,
                                 exceptions=types.SimpleNamespace(DBusException=_DBusException))


def _item(item_id, props, children=()):
    return (_Int32(item_id), props, list(children))


def _menu(item_id, label, children=()):
    return _item(item_id, {'label': label, 'children-display': 'submenu'}, children)


def _leaf(item_id, label):
    return _item(item_id, {'label': label})


class JetBrainsStyleExporter:
    """com.canonical.dbusmenu exporter with the JetBrains plugin's quirks.

    * Its introspection names com.canonical.Dbusmenu, so a client cannot learn
      the Event signature: every Event must arrive as isvu with variant data.
    * Item ids are hashes of the action, so several rows share one id.
    * Opening the root refreshes the whole bar (slow) and is refused here;
      an 'opened' event may be applied without a reply in time.
    """

    def __init__(self):
        self.calls = []
        self.about_to_show = []
        self.hung_replies = set()
        self.lazy = {20: [_leaf(51, 'Recent Project A'), _leaf(51, 'Recent Project B'),
                          _leaf(52, 'Save')]}
        self.layout = _menu(0, 'DBusMenuRoot', [
            _item(10, {'label': '_File', 'children-display': 'submenu'},
                  [_menu(20, 'Open Recent'), _leaf(60, 'Quit')]),
            _menu(30, '_Help', [_leaf(40, 'About')]),
        ])

    def get_object(self, sender, path, introspect=False):
        assert not introspect
        return self

    def connect_to_signal(self, signal, handler):
        return Mock()

    def GetLayout(self, item_id, depth, props, timeout=None):
        assert type(item_id) is int or type(item_id) is _Int32
        assert depth == -1 and type(props) is _Array
        if int(item_id) == 0:
            return (0, self.layout)
        assert int(item_id) == 20 and type(item_id) is _Int32, 'lazy ids are typed Int32'
        return (0, _menu(20, 'Open Recent', self.lazy[20]))

    def AboutToShow(self, item_id, timeout=None):
        assert type(item_id) is _Int32
        self.about_to_show.append(int(item_id))
        return True

    def Event(self, item_id, event, data, timestamp, timeout=None):
        signature = ''.join(type(value).__name__ for value in (item_id, data, timestamp))
        if not (type(item_id) is _Int32 and type(data) in (_Int32, _Str) and
                getattr(data, 'variant_level', 0) >= 1 and type(timestamp) is _UInt32):
            # strict: anything but isvu with a variant data argument is refused
            raise _DBusException('invalid Event signature ' + signature,
                                 name='org.freedesktop.DBus.Error.InvalidArgs')
        self.calls.append((int(item_id), event))
        if int(item_id) == 0:
            raise _DBusException('root refresh refused',
                                 name='org.freedesktop.DBus.Error.InvalidArgs')
        if (int(item_id), event) in self.hung_replies:
            self.hung_replies.discard((int(item_id), event))
            # delivered, but the reply did not arrive in time
            raise _DBusException('no reply', name='org.freedesktop.DBus.Error.NoReply')


def _reader(exporter, **attrs):
    reader = mr.DbusMenuReader(Mock(get_object=lambda *a, **k: exporter), ':1.9', '/MenuBar')
    for key, value in attrs.items():
        setattr(reader, key, value)
    reader.start()
    return reader


def _recent_rows(reader):
    """File › Open Recent children as the panel receives them."""
    return gmd.GlobalMenuDaemon.tree_payload(reader)[0]['children'][0]['children']


class DbusMenuJetBrainsFixture(unittest.TestCase):
    def setUp(self):
        self.exporter = JetBrainsStyleExporter()
        self.patch = patch.object(mr, 'dbus', _fake_dbus())
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_event_data_is_typed_variant_and_items_activate(self):
        exporter = self.exporter
        reader = _reader(exporter, lazy_guard=lambda: True)
        reader.allow_lazy = True
        reader.refresh()
        self.assertEqual([c[1] for c in exporter.calls], ['opened', 'closed'])
        self.assertEqual(exporter.about_to_show, [20], 'the root is never refreshed')
        rows = gmd.GlobalMenuDaemon.tree_payload(reader)
        self.assertEqual([r['label'] for r in rows], ['File', 'Help'])
        save = next(r for r in _recent_rows(reader) if r['label'] == 'Save')
        self.assertTrue(reader.activate(save['key']))
        self.assertEqual(exporter.calls[-1], (52, 'clicked'))
        self.assertEqual(exporter.calls[-2][1], 'closed')

    def test_lazy_submenu_is_still_read_after_a_hung_opened_event(self):
        exporter = self.exporter
        exporter.hung_replies.add((20, 'opened'))
        reader = _reader(exporter, lazy_guard=lambda: True)
        reader.refresh()
        # 'opened' was recorded before the exporter dropped the reply, and the
        # attempt is still balanced with 'closed'.
        self.assertEqual(exporter.calls[:2], [(20, 'opened'), (20, 'closed')])
        labels = [r['label'] for r in _recent_rows(reader)]
        self.assertIn('Save', labels, 'a timed-out open must not drop the submenu')
        self.assertEqual(exporter.about_to_show, [20])

    def test_reused_ids_stay_visible_disabled_and_never_activate(self):
        exporter = self.exporter
        reader = _reader(exporter, lazy_guard=lambda: True)
        reader.refresh()
        tree = gmd.GlobalMenuDaemon.tree_payload(reader)
        recent = next(n for n in tree[0]['children'] if n['label'] == 'Open Recent')
        projects = [n for n in recent['children'] if n['label'].startswith('Recent Project')]
        self.assertEqual(len(projects), 2, 'both rows stay visible')
        self.assertTrue(all(n['enabled'] is False for n in projects))
        self.assertEqual(projects[0]['key'], '_File  »  Open Recent  »  Recent Project A')
        self.assertEqual(projects[1]['key'], '_File  »  Open Recent  »  Recent Project B')
        for node in projects:
            self.assertNotIn(node['key'], reader.actions)
            self.assertFalse(reader.activate(node['key']))
        self.assertNotIn(51, set(reader.actions.values()))
        self.assertFalse(gmd.enabled_key(tree, projects[0]['key']))
        self.assertNotIn((51, 'clicked'), exporter.calls)
        # The distinct item after the reused ids still works.
        save = next(n for n in recent['children'] if n['label'] == 'Save')
        self.assertTrue(reader.activate(save['key']))
        # A property update cannot revive an ambiguous row.
        reader.on_actions_changed([(51, {'enabled': True})], [])
        self.assertFalse(gmd.enabled_key(gmd.GlobalMenuDaemon.tree_payload(reader), projects[0]['key']))
        hud = HudIndex('demo', 'dbusmenu', 7, 1, tree)
        self.assertEqual(hud.response({'epoch': 1, 'windowId': 7, 'menuId': 1, 'mode': 'search',
                                        'query': 'Recent Project'})['rows'], [])

    def test_root_and_unresolved_submenu_collisions_never_dispatch(self):
        exporter = self.exporter
        exporter.layout = _menu(0, 'DBusMenuRoot', [
            _menu(10, 'File', [
                _leaf(0, 'Root collision'), _leaf(20, 'Shared ID'),
                _menu(20, 'Unresolved submenu'), _leaf(42, 'Safe')])])
        reader = _reader(exporter)
        reader.refresh()
        self.assertNotIn(0, reader.actions.values())
        self.assertNotIn(20, reader.actions.values())
        self.assertNotIn(20, exporter.about_to_show)
        self.assertFalse(reader.activate('File  »  Shared ID'))
        self.assertIn(42, reader.actions.values())

    def test_guards_and_bounds_are_preserved(self):
        exporter = self.exporter
        # Without a lazy guard nothing is opened at all.
        reader = _reader(exporter, lazy_guard=lambda: False)
        reader.refresh()
        self.assertEqual(exporter.calls, [])
        self.assertEqual(exporter.about_to_show, [])
        # A guard that fails after AboutToShow stops before any Event.
        exporter = JetBrainsStyleExporter()
        toggles = iter([True, False])
        reader = _reader(exporter, lazy_guard=lambda: next(toggles, False))
        reader.refresh()
        self.assertEqual(exporter.calls, [])
        # A refused (not hung) open event still drops only that submenu.
        exporter = JetBrainsStyleExporter()
        exporter.hung_replies.add((20, 'opened'))
        exporter.Event = _refusing_open(exporter)
        reader = _reader(exporter, lazy_guard=lambda: True)
        reader.refresh()
        rows = gmd.GlobalMenuDaemon.tree_payload(reader)
        self.assertEqual([r['label'] for r in rows], ['File', 'Help'])
        self.assertFalse(any(n['label'] == 'Open Recent' for n in rows[0]['children']),
                         'an unresolved submenu is never exposed as a leaf command')
        # Lazy expansion is a privilege of the reader's configuration.
        exporter = JetBrainsStyleExporter()
        reader = _reader(exporter, lazy_guard=lambda: True)
        reader.allow_lazy = False
        reader.refresh()
        self.assertEqual(exporter.calls, [])
        self.assertEqual(exporter.about_to_show, [])
        rows = gmd.GlobalMenuDaemon.tree_payload(reader)
        self.assertFalse(any(n['label'] == 'Open Recent' for n in rows[0]['children']))


def _refusing_open(exporter):
    original = exporter.Event

    def event(item_id, name, data, timestamp, timeout=None):
        if name == 'opened':
            exporter.calls.append((int(item_id), name))
            raise _DBusException('refused', name='org.freedesktop.DBus.Error.InvalidArgs')
        return original(item_id, name, data, timestamp, timeout)
    return event


class GtkActionGroupRetry(unittest.TestCase):
    def reader(self):
        bus = types.SimpleNamespace(**_fake_dbus().__dict__)
        session = Mock()
        described = Mock()
        described.DescribeAll.side_effect = _DBusException(
            'busy', name='org.freedesktop.DBus.Error.NoReply')
        session.get_object.return_value = types.SimpleNamespace(described=described)

        def interface(obj, dbus_interface=None):
            return described if dbus_interface == 'org.gtk.Actions' else obj
        bus.Interface = interface
        stub = patch.object(mr, 'dbus', bus)
        stub.start()
        self.addCleanup(stub.stop)
        reader = mr.GtkMenuReader(session, ':1.5', '/org/app', '/org/app/window',
                                  '/org/app/menubar', None)
        return reader, described

    def test_transient_describe_all_failure_does_not_disable_items_forever(self):
        reader, described = self.reader()
        item = mr.DbusGtkMenuItem({'action': 'app.new', 'label': 'New'}, [])
        reader._apply_action(item)
        self.assertFalse(item.enabled)
        reader._apply_action(item)
        self.assertEqual(described.DescribeAll.call_count, 1, 'no spin on a stalled app')
        described.DescribeAll.side_effect = None
        described.DescribeAll.return_value = {'new': (True, 'b', [])}
        reader._action_retry['app'] = 0.0  # the pause has elapsed
        reader._apply_action(item)
        self.assertTrue(item.enabled)
        self.assertEqual(described.DescribeAll.call_count, 2)


class ShortcutAndProbeRegressions(unittest.TestCase):
    def test_duplicate_shortcut_rows_keep_their_own_commands(self):
        store = shortcuts.ShortcutStore('shortcuts/apps', None)
        mapping = store.match(['gnome.gnote', 'gnote'])
        self.assertIsNotNone(mapping)
        tree, actions = store.build_tree(mapping)
        rows = [c for top in tree for c in top.get('children', [])
                if c.get('label') == 'Open Actions Menu']
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({r['key'] for r in rows}), 2)
        self.assertEqual([actions[r['key']]['accel'] for r in rows], ['F10', '<Ctrl>comma'])

    def test_introspection_without_a_child_name_does_not_fail_the_probe(self):
        class Object:
            def Introspect(self, dbus_interface=None, timeout=None):
                return ('<node><interface name="com.canonical.dbusmenu"/>'
                        '<node/><node name="/bad"/></node>')
        bus = Mock()
        bus.get_object.return_value = Object()
        deadline = time.monotonic() + 1
        paths = native_probe.inspect_owner(bus, ':1.4', deadline, registered='/MenuBar/7')
        self.assertEqual(paths, [('/MenuBar/7', native_probe.DBUSMENU)])


class CompatJournalRecovery(unittest.TestCase):
    def _apply_with_user_edit(self, mode):
        from test_phase8b1 import _make_fake_proc
        root = Path(self.temp.name)
        system_apps = root / 'system' / 'applications'
        user_data = root / 'user_data'
        system_apps.mkdir(parents=True)
        user_data.mkdir()
        user_data.chmod(0o700)
        data_dir = root / 'plugin_data'
        data_dir.mkdir()
        data_dir.chmod(0o700)
        executable = root / 'chrome'
        executable.write_bytes(b'chrome')
        (system_apps / 'org.example.Browser.desktop').write_text(
            f'[Desktop Entry]\nExec={executable} %U\n')
        proc = _make_fake_proc(root / 'proc', 5555, exe_target=str(executable), asar=True)
        env = {'XDG_DATA_HOME': str(user_data), 'XDG_DATA_DIRS': str(root / 'system')}
        target = (1, 'org.example.Browser', 5555, '88888')
        override = user_data / 'applications' / 'org.example.Browser.desktop'
        edited = b'[Desktop Entry]\nExec=/somewhere/else\n'

        def user_edits_first(*args, **kwargs):
            # The user saves their own launcher inside the apply window; the
            # plugin's replace then finds neither original nor applied bytes.
            override.parent.mkdir(parents=True, exist_ok=True)
            override.write_bytes(edited)
            override.chmod(mode)
            raise PermissionError('user_modified')

        with patch.object(cs.compatibility, '_start_time', return_value='88888'):
            with patch.object(cs, '_replace_if_unchanged', side_effect=user_edits_first):
                result = cs.apply_setup(data_dir, target, env=env, proc=proc)
            self.assertFalse(result['ok'])
            self.assertEqual(override.read_bytes(), edited, 'the user edit is preserved')
            self.assertIsNotNone(cs._read_backup(data_dir, target[1]),
                                 'uncertain transactions must retain the recovery journal')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def test_user_edit_before_the_write_preserves_the_prepared_journal(self):
        self._apply_with_user_edit(0o600)

    def test_group_writable_user_edit_preserves_the_prepared_journal(self):
        # A refused read is not proof that our applied bytes are absent.
        self._apply_with_user_edit(0o664)


class ManualExporterCommandResult(unittest.TestCase):
    def _manual_daemon(self):
        events = []
        d = _daemon(events)
        d._manual_exporter = {
            'kind': 'dbusmenu', 'sender': ':1.9', 'menu_path': '/MenuBar',
            'pid': 1234, 'start_time': '999',
        }
        d.source_name = 'dbusmenu'
        d.reader = Mock(actions={'File  »  Ping': 2})
        tree = [{'label': 'File', 'key': 'File', 'enabled': True, 'children': [
            {'label': 'Ping', 'key': 'File  »  Ping', 'enabled': True}]}]
        revision = _publish(d, tree, 'dbusmenu')
        d.revisions[revision] = (d.generation, 'dbusmenu', d._bindings())
        return d, events, revision

    def test_manual_exporter_failure_emits_single_command_result(self):
        d, events, revision = self._manual_daemon()
        with patch.object(d, '_dispatch_manual_exporter', side_effect=Refused('native_rejected')):
            d._run_command({
                'cmd': 'activate', 'requestId': 'man-refused',
                'id': revision, 'menuId': revision, 'key': 'File  »  Ping',
            })
        results = [e for e in events if e.get('type') == 'command-result']
        self.assertEqual(results, [{
            'type': 'command-result', 'id': 'man-refused',
            'label': 'Menu action', 'ok': False, 'error': 'native_rejected',
        }])

    def test_manual_exporter_revision_error_emits_single_command_result(self):
        d, events, revision = self._manual_daemon()
        with patch.object(d, '_revision_error', side_effect=[None, 'unknown_key']):
            d._run_command({
                'cmd': 'activate', 'requestId': 'man-rev',
                'id': revision, 'menuId': revision, 'key': 'File  »  Ping',
            })
        results = [e for e in events if e.get('type') == 'command-result']
        self.assertEqual(results, [{
            'type': 'command-result', 'id': 'man-rev',
            'label': 'Menu action', 'ok': False, 'error': 'unknown_key',
        }])

    def test_manual_exporter_success_emits_single_command_result(self):
        d, events, revision = self._manual_daemon()
        with patch.object(d, '_dispatch_manual_exporter', return_value=None):
            d._run_command({
                'cmd': 'activate', 'requestId': 'man-ok',
                'id': revision, 'menuId': revision, 'key': 'File  »  Ping',
            })
        results = [e for e in events if e.get('type') == 'command-result']
        self.assertEqual(results, [{
            'type': 'command-result', 'id': 'man-ok',
            'label': 'Menu action', 'ok': True,
        }])


if __name__ == '__main__':
    unittest.main()
