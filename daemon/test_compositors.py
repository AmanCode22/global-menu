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
        with patch.dict(c.os.environ,{'NIRI_SOCKET':'n','SWAYSOCK':'s'},clear=True):
            self.assertRaises(c.Refused,c.focus_provider)
            c.os.environ['GLOBAL_MENU_FOCUS_PROVIDER']='sway'
            self.assertEqual(c.focus_provider(),'sway')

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


if __name__ == '__main__':
    unittest.main()
