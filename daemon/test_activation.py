"""Exercise emitted snapshots through HTTP command handling and delayed dispatch."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock

from test_daemon import focused_bridge, gmd
from shortcuts import ShortcutStore


class Activation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        d = self.d = gmd.GlobalMenuDaemon(temp.name, 'shortcuts/apps')
        d.out.line = Mock()
        focused_bridge(self, d)
        d.store = ShortcutStore('shortcuts/apps',None)
        d.app_title = 'Private-title'
        self.queue = []
        self.timer = lambda delay,fn,*args:self.queue.append(lambda:fn(*args))
        def stub(mod,name,**kw):
            obj = patch.object(mod,name,**kw)
            self.addCleanup(obj.stop)
            return obj.start()
        stub(gmd.GLib,'timeout_add',new=self.timer)
        self.focus = stub(gmd,'focus',return_value=None)
        self.run = stub(gmd.subprocess,'run',return_value=SimpleNamespace(returncode=0))
        stub(gmd.Keyer,'_find_wtype',return_value=None)
        d.debug = True

    def test_owner_exit_during_snapshot(self):
        d = self.d
        d.registrar = gmd.Registrar(None)
        d.registrar._pid_cache[':1.4'] = 123
        d.registrar._discovered[('app', 123)] = (1, (':1.4', '/bar'))
        snapshot = json.loads(json.dumps(d.registrar.snapshot()))
        d._ready = True
        d._departed = set()
        d._bus_name_vanished(':1.4', ':1.4', '')
        d._cache_probe(d.generation, snapshot['caches'])
        self.assertEqual(d.registrar._pid_cache, {})
        self.assertEqual(d.registrar._discovered, {})
        d.mapping = None
        d._finish_probe(d.generation, None, [':1.4', '/bar'], None)
        self.assertIsNone(d.reader)

    def test_debug_survives_restart_until_disabled(self):
        d = self.d
        d.handle_command(dict(cmd='debug', enabled=True))
        other = gmd.GlobalMenuDaemon(d.data_dir, '')
        self.assertTrue(other.debug)
        other.handle_command(dict(cmd='debug', enabled=False))
        self.assertFalse(d.debug_flag.exists())
        other.shutdown()

    def mapped(self, app):
        d = self.d
        d.app_id = d.window.app_id = app
        d.mapping = d.store.match([app])
        d.resolve_fallthrough()
        return d.last_tree[0]['children'][0]['key']

    def click(self,key,revision=None):
        self.d.handle_command(dict(cmd='activate',key=key,id=revision or self.d.out.tree_seq))

    def test_chrome_mousepad_with_both_settings(self):
        for active in (True,False):
            self.d.config['accessibleMenus'] = active
            for app,key in [('google-chrome','t'),('org.xfce.mousepad','n')]:
                self.run.reset_mock()
                command = self.mapped(app)
                self.click(command)
                self.d.window.activated = False
                self.queue.pop(0)()
                self.run.assert_not_called()
                self.d.window.activated = True
                self.queue.pop(0)()
                self.run.assert_called_once()
                self.assertEqual(self.run.call_args.args[0],['wtype','-M','ctrl','-P',key,'-p',key,'-m','ctrl'])

    def test_harmless_updates_before_and_after_request(self):
        key = self.mapped('google-chrome')
        self.d.app_title = 'Second title'
        self.d.emit_current()
        self.click(key,1)
        self.d.status = 'Ready'
        self.d.emit_current()
        self.queue.pop(0)()
        self.run.assert_called_once()

    def test_new_process_or_window_or_backend(self):
        d = self.d
        key = self.mapped('google-chrome')
        d.target = (2,'google-chrome',12,'301')
        for other in [(2,'google-chrome',12,'302'),(5,'google-chrome',12,'301')]:
            self.focus.return_value = other
            self.click(key)
            self.queue.pop(0)()
        self.focus.return_value = d.target
        self.click(key)
        d.source_name = 'atspi'
        self.queue.pop(0)()
        d.source_name = 'shortcut'
        self.click(key)
        d.generation += 1
        self.queue.pop(0)()
        self.run.assert_not_called()

    def test_logs_exclude_private_inputs(self):
        key = self.mapped('google-chrome')
        self.click(key)
        self.queue.pop(0)()
        log = (Path(self.d.data_dir)/'menu-debug.jsonl').read_text()
        for value in [key,'Private-title',self.d.token]:
            self.assertNotIn(value,log)
        self.assertIn('keyboard_request',log)

    def verified_exporter(self):
        d = self.d
        d.target = self.focus.return_value = (14, d.app_id, 42, '123')
        d.registrar = Mock()
        d.registrar._sender_pid.return_value = 42
        for binding in (patch('compatibility.comm', return_value='editor'),
                        patch.object(gmd, 'unique_process_window', return_value=True)):
            binding.start()
            self.addCleanup(binding.stop)

    def native(self):
        d = self.d
        d.app_id = d.window.app_id = 'org.xfce.mousepad'
        self.verified_exporter()
        d.source_name = 'dbusmenu'
        r = d.reader = gmd.DbusMenuReader(None,':1.123','/MenuBar/1')
        r.interface = Mock()
        r.results = (1,(0,{},[(1,{'label':'_File'},[(7,{'label':'_New'},[])])]))
        r.collect_entries()
        d.last_tree = d.tree_payload(r)
        d.emit_current()
        return next(iter(r.actions))

    def test_native_event_and_no_rebuild(self):
        key = self.native()
        self.click(key)
        with patch.object(gmd.dbus,'Int32',create=True,side_effect=lambda i,**kw:('i',i,kw)), patch.object(
                gmd.dbus,'UInt32',create=True,side_effect=lambda i:('u',i)):
            self.queue.pop(0)()
        iface = self.d.reader.interface
        iface.GetLayout.assert_not_called()
        iface.Event.assert_called_once_with(('i',7,{}),'clicked',('i',0,{'variant_level':1}),('u',0),timeout=.5)

    def test_layout_signal_waits_then_revalidates(self):
        key = self.native()
        self.click(key)
        self.d.reader.layout_dirty = True
        self.queue.pop(0)()
        self.d.reader.interface.Event.assert_not_called()
        self.d.reader.layout_dirty = False
        self.d.status = 'Ready'
        self.d.emit_current()
        with patch.object(gmd.dbus,'Int32',create=True), patch.object(gmd.dbus,'UInt32'):
            self.queue.pop(0)()
            self.d.reader.interface.Event.assert_called_once()

    def test_missing_cli_uses_active_wlr_only(self):
        import compatibility
        with patch.dict(compatibility.os.environ, {'NIRI_SOCKET': ''}), patch.object(
                compatibility,'focus_provider',return_value='niri'), patch.object(
                compatibility,'bounded_output',side_effect=FileNotFoundError):
            self.assertIsNone(compatibility.focus())
            self.focus.side_effect = compatibility.focus
            key = self.mapped('google-chrome')
            self.click(key)
            self.queue.pop(0)()
            self.run.assert_called_once()

    def test_replaced_native_id(self):
        key = self.native()
        self.click(key)
        self.d.reader.actions[key] = 8
        self.queue.pop(0)()
        self.d.reader.interface.Event.assert_not_called()

    def test_gtk_activate(self):
        d = self.d
        d.source_name = 'gtk'
        d.app_id = d.window.app_id = 'org.xfce.mousepad'
        self.verified_exporter()
        r = d.reader = gmd.GtkMenuReader(Mock(),':1.90','/app','/app/window/3','/bar',None)
        r.results['/bar'] = {(0,0):[{'label':'File',':submenu':(0,1)}],
                             (0,1):[{'label':'New','action':'win.new'}]}
        r.action_groups['win'] = {'new':(True,[])}
        r.build_tree()
        d.last_tree = d.tree_payload(r)
        d.emit_current()
        self.click(next(iter(r.actions)))
        with patch.object(gmd.dbus,'Interface') as iface, patch.object(gmd.dbus,'Array'), patch.object(gmd.dbus,'Dictionary'):
            self.queue.pop(0)()
            iface.return_value.Activate.assert_called_once()
            self.assertEqual(iface.return_value.Activate.call_args.args[0],'new')

    def test_delayed_input_cannot_follow_another_same_app_target(self):
        d = self.d
        key = self.mapped('google-chrome')
        d.target = (2, d.app_id, 12, '301')
        self.click(key)
        d.target = self.focus.return_value = (3, d.app_id, 12, '301')
        self.queue.pop(0)()
        self.run.assert_not_called()

    def test_focus_changes_inside_keyboard_lock(self):
        d = self.d
        key = self.mapped('google-chrome')
        d.target = (2, d.app_id, 12, '301')
        self.focus.side_effect = [d.target, (3, d.app_id, 12, '301')]
        self.click(key)
        self.queue.pop(0)()
        self.run.assert_not_called()

    def test_disconnect_inside_input_guard_and_cold_discovery(self):
        d = self.d
        bridge = d.wayland
        key = self.mapped('google-chrome')
        self.click(key)
        calls = []

        def live():
            calls.append(True)
            if len(calls) == 2:
                bridge._enqueue('lost', None)

        self.focus.side_effect = live
        self.queue.pop(0)()
        self.assertEqual(len(calls), 2)
        self.run.assert_not_called()

        # GLib has yet to drain the loss. Active discovery must be cancelled
        # and a delayed worker result cannot overwrite the empty menu.
        d.registrar = Mock(registrations={})
        d._ready = True
        d._wayland_ready_epoch = 1
        token = d.generation
        pending = d.pending = Mock()
        d._discovery = dict(generation=token, app=d.app_id, appName='Chrome',
                            windowId=14, workspaceId=9, output='winit')
        bridge.drain()
        pending.cancel.assert_called()
        self.assertIsNone(d._discovery)
        self.assertIsNone(d.window)
        self.assertTrue(any(c.args[0].get('state') == 'cancelled'
                            for c in d.out.line.call_args_list))
        index = d.out.hud_index
        self.assertFalse(d.last_tree)
        self.assertFalse(d._access_done(token, None, 'Ready', [{'label': 'Late'}]))
        self.assertIs(index, d.out.hud_index)

    def test_recovered_display_retries_exhausted_workspace_stream_once(self):
        d = self.d
        d._workspace_attempts = 3
        d._watch_workspaces = Mock()
        d._features = Mock(return_value=dict(connectionState='ready', connectionEpoch=5))
        d._publish_capabilities()
        d._publish_capabilities()
        d._watch_workspaces.assert_called_once()
        self.assertEqual(d._workspace_attempts, 3)
        self.assertEqual(d.out.line.call_args.args[0]['type'], 'capabilities')

    def test_stale_workspace_sample_retries_current_provider(self):
        d = self.d
        bridge = d.wayland
        d._ready = True
        d._workspace_sample_running = True
        d._sample_provider = Mock(return_value='hyprland')
        d._refresh_workspace_sample = Mock()

        d._workspace_sample_answered(bridge, 'sway', 0, True)

        self.assertFalse(d._workspace_sample_running)
        self.assertIsNone(d._workspace_sample)
        d._refresh_workspace_sample.assert_called_once()

    def test_occupied_workspace_does_not_authorize_retained_handle(self):
        d = self.d
        key = self.mapped('google-chrome')
        d.target = self.focus.return_value = (2, d.app_id, 12, '301')
        d._workspace_watch = 1
        d._focused_space = 9
        d._workspaces[9] = dict(active_window_id=7)
        self.click(key)
        self.queue.pop(0)()
        self.run.assert_not_called()

    def test_deferred_refresh_preserves_empty_workspace(self):
        d = self.d
        d._ready = d._empty_workspace = True
        d.resolve = Mock()
        d._deferred_resolve()
        self.assertTrue(d._empty_workspace)

    def test_session_confirmation_is_exact(self):
        d = self.d
        d.fallback = Mock()
        for action in ('suspend', 'poweroff', 'reboot'):
            for invalid in (None, False, 1, 'yes'):
                self.assertFalse(d.handle_command(dict(cmd='session', action=action,
                    confirmed=invalid, id=d.out.tree_seq)))
            d.fallback.execute.assert_not_called()
            d.handle_command(dict(cmd='session', action=action, confirmed=True, id=d.out.tree_seq))
            d.fallback.execute.assert_called_once_with('session', action)
            d.fallback.reset_mock()
