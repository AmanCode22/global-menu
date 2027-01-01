"""Offline API 42 regressions. No compositor, keyboard or real commands."""
import time
import unittest
from unittest.mock import Mock
import providers as p
import waybridge as w
from test_reconnect import u
from ext_workspace import WS_MGR_DONE
from hudsearch import HudIndex


class Independent(unittest.TestCase):
    def setUp(self):
        b = self.b = w.WaylandBridge(on_focus=Mock())
        self.addCleanup(b.stop)
        b._send = Mock(return_value=True)

    def bind(self, name, interface):
        self.b._on_global(u(name) + self.b._pack_string(interface) + u(1))

    def setup_window(self):
        b = self.b
        self.bind(8, w.MANAGER_IFACE)
        b._health_state = p.EvidenceState.KNOWN
        b._dispatch(b.manager_id, w.MGR_TOPLEVEL, u(70))
        b._dispatch(70, w.H_APP_ID, b._pack_string('demo'))
        b._dispatch(70, w.H_STATE, u(4) + u(w.STATE_ACTIVATED))
        b._dispatch(70, w.H_DONE, b'')
        b.drain()
        b._send.reset_mock()
        b.on_focus.reset_mock()

    def test_close_finalizes_once(self):
        self.setup_window()
        self.b._dispatch(70, w.H_CLOSED, b'')
        self.b._dispatch(70, w.H_CLOSED, b'')
        self.b._send.assert_called_once_with(70, 7)

    def test_same_handle_changed_app(self):
        self.setup_window()
        b = self.b
        b._dispatch(70, w.H_APP_ID, b._pack_string('replacement'))
        b._dispatch(70, w.H_DONE, b'')
        b.drain()
        b.on_focus.assert_called_once_with('replacement', b.focused_window().title)

    def test_ambiguous_quit_refused(self):
        self.setup_window()
        b = self.b
        b._dispatch(b.manager_id, w.MGR_TOPLEVEL, u(71))
        b._dispatch(71, w.H_APP_ID, b._pack_string('demo'))
        b._dispatch(71, w.H_DONE, b'')
        self.assertFalse(b.window_action('quit', pinned=b.focused_window()))
        b._send.assert_not_called()

    def test_idle_live_and_retired_ext(self):
        b = self.b
        self.bind(9, w.EXT_TOPLEVEL_LIST_IFACE)
        self.bind(10, w.EXT_WORKSPACE_IFACE)
        b.connection_epoch = 1
        b.state = 'ready'
        b._running = True
        b._enqueue('toplevel_list', b._ext_list.mark_synced())
        b._dispatch(b._ext_ws.manager_id, WS_MGR_DONE, b'')
        tl, ws = b.toplevel_list(), b.workspace_topology()
        ts = (tl.timestamp, ws.timestamp)
        later = time.monotonic() + 120
        view = p.reconcile_all(toplevel_list=tl, workspace_topology=ws, now=later)
        self.assertIn(p.Capability.TOPLEVEL_LIST, view.capabilities)
        self.assertIn(p.Capability.WORKSPACE_TOPOLOGY, view.capabilities)
        self.assertFalse(p.dispatch_permission(view.evidence, now=later).allowed)
        self.assertEqual(ts, (tl.timestamp, ws.timestamp))
        b._on_global_remove(u(9))
        self.assertFalse(tl.is_fresh())
        self.assertTrue(ws.is_fresh(later))
        b._invalidate('test')
        self.assertFalse(ws.is_fresh())

    def test_blank_query_is_stable(self):
        tree = [dict(label='Action %d' % i, key=str(i)) for i in range(150)]
        index = HudIndex('demo', 'gtk', 2, 3, tree)
        rows = index.response(dict(mode='search', query='  ', windowId=2,
                                   menuId=3, epoch=4))['rows']
        self.assertEqual([r['title'] for r in rows], [n['label'] for n in tree[:80]])

    def test_bad_desktop_info_does_not_abort_focus(self):
        from test_daemon import gmd
        from unittest.mock import patch
        bad, good = Mock(), Mock()
        bad.get_startup_wm_class.side_effect = TypeError('unbound GI method')
        good.get_startup_wm_class.return_value = 'Demo'
        good.get_display_name.return_value = 'Good'
        with patch.object(gmd.Gio, 'AppInfo', Mock(get_all=Mock(return_value=[bad, good])), create=True):
            d = Mock(_wm_classes=None)
            self.assertEqual(gmd.GlobalMenuDaemon._wm_class_names(d), {'demo': 'Good'})

    def test_registrar_sender_owns_id(self):
        from test_daemon import gmd
        r = gmd.Registrar(None)
        r.register_window(7, '/first', ':1.2')
        r.register_window(7, '/other', ':1.3')
        self.assertNotIn(7, r.registrations)
        self.assertEqual(r._claims[7][':1.2'].menu_path, '/first')
        r.unregister_window(7, ':1.3')
        self.assertIn(7, r.registrations)
        r.unregister_window(7, ':1.2')
        self.assertNotIn(7, r.registrations)

    def test_lazy_layout_failure_balances_open(self):
        from test_daemon import gmd
        from unittest.mock import patch
        import menureader as m
        r = gmd.DbusMenuReader(None, ':1.4', '/menu')
        r.interface = Mock()
        r.interface.GetLayout.side_effect = m.dbus.exceptions.DBusException('failed')
        # Use a real root with a lazy child; root refresh is intentionally skipped.
        r.results = (1, (0, {}, [(7, {'label': 'Tools', 'children-display': 'submenu'}, [])]))
        r._count_ids(r.results[1])
        r.lazy_until = time.monotonic() + 1
        with patch.object(m.dbus, 'Int32', Mock(), create=True), patch.object(m.dbus, 'UInt32', Mock()):
            r.collect_entries()
        self.assertEqual([c.args[1] for c in r.interface.Event.call_args_list], ['opened', 'closed'])
        self.assertFalse(r.actions)

    def test_bad_wire_strings_and_extra_bytes(self):
        from ext_workspace import parse_wl_args
        for payload in (u(4) + b'ABCD', u(4) + b'A\0B\0', u(2) + b'A\0',
                        u(4) + b'abc\0' + u(7), u(4) + b'\xffbc\0'):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                parse_wl_args('s', payload)
        self.assertEqual(parse_wl_args('s', u(2) + b'A\0xy'), ['A'])

    def test_wlr_cannot_shadow_a_manager(self):
        self.bind(8, w.MANAGER_IFACE)
        self.bind(9, w.EXT_TOPLEVEL_LIST_IFACE)
        for oid in (1, self.b.manager_id, self.b._ext_list.manager_id):
            with self.subTest(oid=oid), self.assertRaises(ValueError):
                self.b._dispatch(self.b.manager_id, w.MGR_TOPLEVEL, u(oid))
