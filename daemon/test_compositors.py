import os
import tempfile
from pathlib import Path
"""Compositor adapters and reviewed imported regressions."""
import json
import unittest
from unittest.mock import Mock, patch
from test_daemon import gmd
import compatibility as c
from resolver import Registrar, Registration
from menureader import DbusMenuReader
from native_probe import DBUSMENU, inspect_owner
import time


class FocusProviders(unittest.TestCase):
    def adapter(self, name, reply):
        return patch.multiple(c, focus_provider=Mock(return_value=name),
                              _read_json=Mock(return_value=reply),
                              _start_time=Mock(return_value='12345'),
                              comm=Mock(return_value='native'))

    def test_niri(self):
        with self.adapter('niri', dict(id=5, app_id='editor', pid=42)):
            target = c.focus()
            self.assertEqual(target, (5,'editor',42,'12345'))
            c._read_json.return_value = [dict(id=5,pid=42)]
            self.assertTrue(c.unique_process_window(target))
            c._read_json.return_value.append(dict(id=6,pid=42))
            self.assertFalse(c.unique_process_window(target))

    def test_hyprland(self):
        with self.adapter('hyprland', dict(address='0x10', mapped=True,
                                        pid=42, initialClass='old', **{'class':'editor'})):
            target = c.focus()
            self.assertEqual(target,(16,'editor',42,'12345'))
            c._read_json.return_value = [dict(address='0x10',pid=42)]
            self.assertTrue(c.unique_process_window(target))
            c._read_json.return_value.append(dict(address='0x20',pid=42))
            self.assertFalse(c.unique_process_window(target))

    def test_sway_floating_window_and_pid_reuse(self):
        win = dict(id=8,app_id='editor',pid=42,focused=True)
        tree = dict(nodes=[dict(nodes=[], floating_nodes=[win])])
        with self.adapter('sway',tree):
            target = c.focus()
            self.assertEqual(target,(8,'editor',42,'12345'))
            self.assertTrue(c.unique_process_window(target))
            tree['nodes'][0]['nodes'].append(dict(id=9,app_id='editor',pid=42))
            self.assertFalse(c.unique_process_window(target))
            tree['nodes'][0]['nodes'].clear()
            c._start_time.return_value = '67890'
            self.assertFalse(c.unique_process_window(target))

    def test_missing_start_time_refused(self):
        with self.adapter('hyprland',dict(address='0x10',mapped=True,
                                          pid=42,initialClass='editor')):
            c._start_time.return_value = ''
            self.assertRaises(c.Refused,c.focus)

    def test_unknown_compositor_protocol_only(self):
        with patch.dict(c.os.environ,{},clear=True):
            self.assertIsNone(c.focus())
            self.assertFalse(c.unique_process_window((1,'editor',42,'12345')))

    def test_multiple_sessions_need_explicit_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            niri_sock = os.path.join(tmp, 'niri.sock')
            sway_sock = os.path.join(tmp, 'sway.sock')
            Path(niri_sock).touch()
            Path(sway_sock).touch()
            with patch.dict(c.os.environ, {'NIRI_SOCKET': niri_sock, 'SWAYSOCK': sway_sock}, clear=True):
                self.assertRaises(c.Refused, c.focus_provider)
                c.os.environ['GLOBAL_MENU_FOCUS_PROVIDER'] = 'sway'
                self.assertEqual(c.focus_provider(), 'sway')

    def test_hyprland_xwayland_not_pid_proof(self):
        with self.adapter('hyprland',dict(address='0x10',mapped=True,
                                    pid=42,initialClass='editor',xwayland=True)):
            self.assertIsNone(c.focus())


class ImportedRegressions(unittest.TestCase):
    def test_exact_export_deduplication(self):
        rows = [Registration(1,':1.1','/MenuBar/1'),
                Registration(2,':1.1','/MenuBar/1'),
                Registration(3,':1.1','/MenuBar/2')]
        self.assertEqual(len(Registrar._distinct(rows[:2])),1)
        self.assertEqual(len(Registrar._distinct(rows)),2)

    def test_state_update_without_getlayout(self):
        reader = DbusMenuReader(Mock(),':1.5','/MenuBar/1')
        reader.interface = Mock()
        reader.results = (1,(0,{},[(7,{'label':'Old','enabled':True},[])]))
        reader.collect_entries()
        reader._notify = Mock()
        reader.on_actions_changed([(7,{'enabled':False,'toggle-state':1})],[])
        reader.interface.GetLayout.assert_not_called()
        reader._notify.assert_called_once()
        self.assertFalse(reader.tree.get_node(7).data.enabled)
        self.assertTrue(reader.tree.get_node(7).data.toggle_state)
        reader.schedule_refresh = Mock()
        reader.on_actions_changed([(7,{'label':'New'})],[])
        self.assertTrue(reader.layout_dirty)
        reader.schedule_refresh.assert_called_once()

    def test_removed_properties_block_dispatch_until_refresh(self):
        reader = DbusMenuReader(Mock(),':1.5','/MenuBar/1')
        reader.schedule_refresh = Mock()
        reader.on_actions_changed([],[(7,['enabled'])])
        self.assertTrue(reader.layout_dirty)
        reader.schedule_refresh.assert_called_once()

    def test_failed_owner_does_not_publish_unverified_partial_tree(self):
        import native_probe
        class Failure(Exception):
            def get_dbus_name(self):
                return 'org.freedesktop.DBus.Error.NoReply'
        bus = Mock()
        bus.get_object.return_value.Introspect.side_effect = [
            '<node/>','<node><interface name="%s"/></node>' % DBUSMENU,
            Failure()]
        with patch.object(native_probe.dbus.exceptions,'DBusException',Failure):
            self.assertEqual(inspect_owner(bus,':1.1',time.monotonic()+2,'/MenuBar'),[])
        self.assertTrue(all(call.args[0]==':1.1' for call in bus.get_object.call_args_list))


class HandleGuard(unittest.TestCase):
    def test_window_request_pinned_to_live_active_handle(self):
        from waybridge import WaylandBridge, Toplevel
        bridge = WaylandBridge()
        self.addCleanup(bridge.stop)
        bridge.manager_id = 5
        bridge._send = Mock()
        bridge.focused_window = Mock()
        win = Toplevel(42)
        bridge.toplevels = {42: win}
        bridge.focused_window.return_value = win
        send = lambda: WaylandBridge.window_action(bridge, 'maximize', expected=win)
        self.assertFalse(send())
        win.activated = True
        bridge.focused_window.return_value = Toplevel(43)
        self.assertFalse(WaylandBridge.window_action(bridge, "close", pinned=win))
        self.assertFalse(send())
        bridge.focused_window.return_value = win
        bridge.toplevels.clear()
        self.assertFalse(send())
        bridge._send.assert_not_called()
        bridge.toplevels[42] = win
        self.assertFalse(WaylandBridge.window_action(bridge, 'close', expected=win))
        bridge._send.return_value = True
        self.assertTrue(send())
        bridge._send.assert_called_once()
        bridge._send.return_value = False
        self.assertFalse(send())


class WorkspaceCapabilities(unittest.TestCase):
    def test_registry_records_capabilities_without_binding_unsupported_protocols(self):
        from waybridge import WaylandBridge, EXT_WORKSPACE_IFACE, EXT_TOPLEVEL_LIST_IFACE
        bridge = WaylandBridge()
        try:
            bridge._send = Mock(return_value=True)
            for i, protocol in enumerate((EXT_WORKSPACE_IFACE, EXT_TOPLEVEL_LIST_IFACE), 1):
                bridge._on_global(bridge._pack_uint(i) + bridge._pack_string(protocol) + bridge._pack_uint(1))
            self.assertTrue(bridge.capabilities()['extWorkspace'])
            self.assertTrue(bridge.capabilities()['extToplevelList'])
            # Phase 7C.3 binds both ext_workspace_manager_v1 (v1) and
            # ext_foreign_toplevel_list_v1 (v1) independently.
            self.assertEqual(bridge._send.call_count, 2)
            payloads = b' '.join(call.args[2] for call in bridge._send.call_args_list)
            self.assertIn(EXT_WORKSPACE_IFACE.encode(), payloads)
            self.assertIn(EXT_TOPLEVEL_LIST_IFACE.encode(), payloads)
            self.assertFalse(bridge.capabilities()['workspaceTopology'])
            self.assertFalse(bridge.capabilities()['toplevelList'])
            self.assertFalse(bridge.capabilities()['windowManagement'])
            bridge._enqueue('lost', None)
            bridge.drain()
            self.assertFalse(bridge.capabilities()['extWorkspace'])
            self.assertFalse(bridge.capabilities()['extToplevelList'])
            self.assertFalse(bridge.capabilities()['workspaceTopology'])
            self.assertFalse(bridge.capabilities()['toplevelList'])
        finally:
            bridge.stop()

    def test_occupancy_adapter_retains_separate_target_evidence(self):
        from waybridge import niri_desktop
        windows = [dict(app_id='demo', title='Demo', workspace_id=1),
                   dict(app_id='other', title='Other', workspace_id=2)]
        target = ('demo', 'Demo')
        self.assertEqual(niri_desktop(windows, [dict(id=1,is_focused=True)], target), (False, True))
        self.assertEqual(niri_desktop(windows, [dict(id=2,is_focused=True)], target), (False, False))

class NativeIPC(unittest.TestCase):
    def test_socket_reply_and_errors(self):
        with patch.dict(c.os.environ, {'NIRI_SOCKET': '/test'}), patch.object(
                c.socket, 'socket') as factory:
            client = factory.return_value.__enter__.return_value
            argv = ['niri', 'msg', '-j', 'windows']
            for reply in (b'{"Err":"busy"}\n', b'{}\n', b''):
                client.recv.side_effect = None
                client.recv.return_value = reply
                self.assertRaises(c.Refused, c._read_json, argv)
            client.recv.side_effect = [b'{"Ok":', b'{"Windows":[]}}\n']
            self.assertEqual(c._read_json(argv), [])
            client.connect.assert_called_with('/test')
            client.sendall.assert_called_with(b'"Windows"\n')
            client.recv.side_effect = TimeoutError()
            self.assertRaises(c.Refused, c._read_json, argv)
            client.connect.side_effect = FileNotFoundError()
            self.assertRaises(c.Refused, c._read_json, argv)

    def test_null_socket_focus_is_not_keyboard_permission(self):
        with patch.dict(c.os.environ, {'NIRI_SOCKET': '/test'}), patch.object(
                c, 'focus_provider', return_value='niri'), patch.object(
                c, '_read_json', return_value=None):
            self.assertRaises(c.Refused, c.focus)


if __name__ == '__main__':
    unittest.main()
