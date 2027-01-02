"""API 42 safety regressions. Uses only synthetic identities and private state."""
import io
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from test_daemon import focused_bridge, gmd
from test_reconnect import u
import compatibility
import menureader as m
import private_state as state
import providers
import resolver
import stop_daemon
import supervisor
import waybridge as w


class Safety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.d = d = gmd.GlobalMenuDaemon(tmp.name, '')
        self.addCleanup(d.shutdown)
        d.out.line = Mock()
        self.b = b = focused_bridge(self, d)
        b._send = Mock(return_value=True)
        d.app_id = d.window.app_id = 'demo'
        self.target = (14, 'demo', 123, '456')

    def activate_window(self, wid, active=True):
        self.b._dispatch(wid, w.H_STATE, u(4) + u(w.STATE_ACTIVATED) if active else u(0))
        self.b._dispatch(wid, w.H_DONE, b'')

    def test_staged_identity_revokes_before_commit_and_drain(self):
        d, b = self.d, self.b
        old = d.window
        b.on_focus = Mock()
        rev = b._epochs.revision
        b._dispatch(14, w.H_APP_ID, b._pack_string('other'))
        self.assertFalse(b._current_revision(b._epochs.epoch, rev))
        self.assertFalse(b.window_action('close', pinned=old))
        self.assertEqual(old.app_id, 'demo')
        b._dispatch(14, w.H_APP_ID, b._pack_string('demo'))
        b._dispatch(14, w.H_DONE, b'')
        self.assertIsNot(b.focused_window(), old)
        with self.assertRaises(gmd.Refused):
            d._guard(d.generation, None)
        b.on_focus.assert_not_called()
        b._send.assert_not_called()
        b.drain()
        b.on_focus.assert_called_once()

    def test_same_app_aba_rejects_delayed_close(self):
        d, b = self.d, self.b
        with patch.object(gmd.GLib, 'timeout_add') as schedule:
            self.assertTrue(d.handle_command(dict(cmd='window', action='close',
                                                  id=d.out.tree_seq, windowId=14)))
        _, callback, retries = schedule.call_args.args
        b._dispatch(5, w.MGR_TOPLEVEL, u(15))
        b._dispatch(15, w.H_APP_ID, b._pack_string('demo'))
        self.activate_window(14, False)
        self.activate_window(15)
        self.activate_window(15, False)
        self.activate_window(14)
        self.assertIsNot(b.focused_window(), d.window)
        callback(retries)
        b._send.assert_not_called()
        self.assertFalse(b.window_action('close', pinned=d.window))
        self.assertFalse(b.window_action('quit', pinned=b.focused_window()))
        self.assertTrue(b.window_action('close', pinned=b.focused_window()))
        b._send.assert_called_once_with(14, w.REQ_CLOSE)

    def test_pending_deactivation_blocks_dispatch_before_done(self):
        b = self.b
        before = b.evidence_snapshot()
        b._dispatch(14, w.H_STATE, u(0))
        self.assertFalse(b.window_action('close', pinned=self.d.window))
        self.assertFalse(providers.dispatch_permission(before).allowed)
        self.assertFalse(providers.dispatch_permission(b.evidence_snapshot()).allowed)
        b._send.assert_not_called()
        # The displayed handle survives a shell popup. A fresh activation
        # commit can authorize the same object again.
        b._dispatch(14, w.H_DONE, b'')
        self.activate_window(14)
        self.assertTrue(b.window_action('close', pinned=self.d.window))

    def test_new_activation_blocks_old_owner_before_done(self):
        b = self.b
        b._dispatch(5, w.MGR_TOPLEVEL, u(15))
        before = b.evidence_snapshot()
        b._dispatch(15, w.H_STATE, u(4) + u(w.STATE_ACTIVATED))
        self.assertFalse(b.window_action('close', pinned=self.d.window))
        self.assertFalse(providers.dispatch_permission(before).allowed)
        with self.assertRaises(gmd.Refused):
            self.d._authorize_reconciled(providers.OperationKind.KEYBOARD_SHORTCUT)
        b._send.assert_not_called()

    def test_popup_deactivation_preserves_pin_but_blocks_close(self):
        self.activate_window(14, False)
        self.assertTrue(self.b.focused_window().lifetime.matches(self.d.window.lifetime))
        self.assertFalse(self.b.focused_window().activated)
        self.assertFalse(self.b.window_action('close', pinned=self.d.window))
        self.activate_window(14)
        self.assertTrue(self.b.focused_window().lifetime.matches(self.d.window.lifetime))
        self.assertTrue(self.b.focused_window().activated)

    def test_sender_death_and_late_unregistration(self):
        r = gmd.Registrar(None)
        service = Mock(owner=r)
        r.register_window(0, '/a', ':1.1')
        r.register_window(0, '/b', ':1.2')
        self.assertNotIn(0, r.registrations)
        r.registrations_died(':1.1')
        for sender in (None, ':1.1', ':1.3'):
            resolver._RegistrarService.UnregisterWindow(service, 0, sender=sender)
            self.assertEqual(r.registrations[0].sender, ':1.2')
        r.register_window(0, '/replacement', ':1.2')
        self.assertEqual(r.registrations[0].menu_path, '/replacement')
        r.registrations_died(':1.2')
        self.assertFalse(r._claims)
        self.assertFalse(r.registrations)

    def test_native_single_window_is_not_exporter_proof(self):
        d = self.d
        d.reader = Mock(sender=':1.9')
        d.source_name = 'dbusmenu'
        d.registrar = gmd.Registrar(Mock())
        d.registrar._pid_cache[':1.9'] = 123
        get_pid = d.registrar.session.get_object.return_value.GetConnectionUnixProcessID
        get_pid.return_value = 222
        for d.target in (None, self.target):
            with self.assertRaises(gmd.Refused):
                d._dispatch('key')
        get_pid.assert_called_once()
        d.reader.activate.assert_not_called()

    def test_unverified_probe_preserves_mapping(self):
        d = self.d
        d.mapping = {'identifiers': ['demo']}
        d.resolve_fallthrough = Mock()
        d._finish_probe(d.generation, None, (':1.2', '/menu'), None)
        d.resolve_fallthrough.assert_called_once()
        self.assertIsNone(d.reader)

    def test_second_window_before_action(self):
        d = self.d
        d._guard = Mock()
        d._authorize_reconciled = Mock()
        effect = Mock()

        def worker(request, current, guard, **kw):
            guard()
            effect()
            return dict(menus=None)

        with patch.object(gmd, 'unique_process_window', side_effect=[True, False]) as unique, \
                patch.object(supervisor, 'run', side_effect=worker) as run, \
                patch.object(gmd.GLib, 'idle_add'):
            d._access(d.generation, self.target, None, dict(action='test'))
        run.assert_called_once()
        self.assertEqual(unique.call_count, 2)
        effect.assert_not_called()

    def test_cancel_during_open_balances_once(self):
        r = m.DbusMenuReader(None, ':1.4', '/menu')
        iface = r.interface = Mock()
        iface.Event.side_effect = lambda i, kind, *a, **k: r.stop() if kind == 'opened' else None
        # Use a real root with a lazy child; root refresh is intentionally skipped.
        r.results = (1, (0, {}, [(7, {'label': 'Tools', 'children-display': 'submenu'}, [])]))
        r._count_ids(r.results[1])
        r.lazy_until = time.monotonic() + 1
        with patch.object(m.dbus, 'Int32', Mock(), create=True), patch.object(m.dbus, 'UInt32', Mock()):
            r.collect_entries()
        self.assertEqual([c.args[1] for c in iface.Event.call_args_list], ['opened', 'closed'])
        iface.GetLayout.assert_not_called()
        self.assertFalse(r.actions)

    def test_log_and_result_redaction(self):
        d = self.d
        d.debug = d.verbose = d._ready = True
        canary = 'Private-Command-Canary'
        d.handle_command = Mock(side_effect=ValueError(canary))
        err = io.StringIO()
        with redirect_stderr(err):
            d._run_command(dict(requestId='7', label=canary))
            d.log(canary)
            gmd._report_unhandled(ValueError, ValueError(canary), None)
            d.trace('dispatch_error', error=canary, label=canary, count=3)
        data = (self.root / 'menu-debug.jsonl').read_text()
        self.assertIn('dispatch_error', data)
        self.assertNotIn(canary, data + err.getvalue() + str(d.out.line.call_args_list))

    def test_state_symlinks_and_unsafe_ancestor(self):
        victim = self.root / 'victim'
        victim.write_bytes(b'original')
        for name in ('config.json', 'daemon.pid', 'daemon.lock', 'menu-debug.jsonl'):
            path = self.root / name
            path.symlink_to(victim)
            for operation in (lambda: state.read(path, 32), lambda: state.replace(path, b'bad'),
                              lambda: state.remove(path)):
                with self.assertRaises(OSError):
                    operation()
            with self.assertRaises(OSError), state.stream(path, 'a'):
                self.fail('opened symlink')
        self.d._save_config()
        self.assertEqual(victim.read_bytes(), b'original')
        dest = self.root / 'outside'
        dest.mkdir(mode=0o755)
        mode = dest.stat().st_mode
        (self.root / 'accessible').symlink_to(dest)
        with self.assertRaises(OSError):
            compatibility.Cache(self.root, 'demo')
        self.assertEqual(dest.stat().st_mode, mode)
        self.assertFalse(list(dest.iterdir()))
        dest.chmod(0o777)
        with self.assertRaises(OSError):
            state.replace(dest / 'subdir/file', b'bad')

    def test_private_mode_hardlinks_fifo(self):
        path = self.root / 'state'
        state.replace(path, b'ok')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        os.link(path, self.root / 'link')
        with self.assertRaises(OSError):
            state.replace(path, b'changed')
        fifo = self.root / 'pipe'
        os.mkfifo(fifo)
        with self.assertRaises(OSError):
            state.read(fifo, 4)

    def test_pidfd_start_ticks_and_escalation(self):
        pid = os.getpid()
        state.replace(self.root / 'daemon.pid', str(pid).encode())
        argv = b'python3\0' + os.fsencode(Path(stop_daemon.__file__).with_name(
            'globalmenu_daemon.py')) + b'\0--data\0' + os.fsencode(self.root) + b'\0'
        real_read = Path.read_bytes
        read = lambda p: argv if p.name == 'cmdline' else real_read(p)
        with patch.object(Path, 'read_bytes', read), \
                patch.object(stop_daemon.os, 'pidfd_open', side_effect=lambda p: os.open('/dev/null', 0)), \
                patch.object(stop_daemon.signal, 'pidfd_send_signal') as send, \
                patch.object(stop_daemon.select, 'select', return_value=([], [], [])):
            self.assertFalse(stop_daemon.stop(str(self.root), pid, '0'))
            send.assert_not_called()
            self.assertTrue(stop_daemon.stop(str(self.root), pid, compatibility._start_time(pid)))
            self.assertEqual(send.call_count, 2)
            self.assertEqual(send.call_args_list[0].args[0], send.call_args_list[1].args[0])

    def test_ipc_only_outage_coalesces_and_stops(self):
        d = self.d
        d._emit_window_state = d._refresh_workspace_sample = Mock()
        delays = []
        with patch.object(gmd.GLib, 'timeout_add', side_effect=lambda delay, cb: delays.append(delay) or 1), \
                patch.object(compatibility, 'focus_provider', return_value='niri'), \
                patch.dict(os.environ, NIRI_SOCKET='/fixture/niri.sock'), \
                patch.object(socket, 'socket', side_effect=FileNotFoundError):
            for _ in range(11):
                d._watch_workspaces()
                d._workspace_lost()
            self.assertEqual(delays[:3], [500, 2000, 5000])
            self.assertEqual(len(delays), 11)
            self.assertTrue(all(15000 <= ms <= 20000 for ms in delays[3:]))
            self.assertIsNone(d._workspace_event_snapshot())
            d._workspace_since = time.monotonic() - 31
            d._watch_workspaces()
            self.assertEqual(delays[-1], 500)
            d.shutdown()
            d._watch_workspaces()
            self.assertEqual(len(delays), 12)

    def test_command_queue_backpressure(self):
        d = self.d
        callbacks = []
        d._run_command = Mock(return_value=False)
        with patch.object(gmd.GLib, 'idle_add', side_effect=callbacks.append):
            for _ in range(64):
                self.assertTrue(d.queue_command({}))
            self.assertFalse(d.queue_command({}))
            callbacks.pop()()
            self.assertTrue(d.queue_command({}))

    def test_http_slots_and_partial_request_deadline(self):
        with gmd.LocalHTTPServer(('127.0.0.1', 0), gmd.CommandServer) as server:
            server.connection_seconds = .08
            for _ in range(12):
                self.assertTrue(server.slots.acquire(False))
            with patch.object(server, 'shutdown_request') as refused:
                server.process_request(Mock(), None)
                refused.assert_called_once()
            server.slots.release()
            with socket.create_connection(server.server_address, timeout=2) as peer:
                peer.sendall(b'POST /cmd HTTP/1.0\r\n')
                server.handle_request()
                self.assertEqual(peer.recv(1), b'')
            self.assertTrue(server.slots.acquire(timeout=1))

    def test_gtk_shared_sections_and_cycles_bounded(self):
        for link in ((0, 0), (0, 1)):
            r = m.GtkMenuReader(None, ':1.4', '/app', '/win', '/bar', None)
            r.results['/bar'] = {(0, 0): [{':section': link}] * 4,
                                 (0, 1): [{'label': 'a'}, {'label': 'b'}]}
            with patch.object(m, 'MAX_NODES', 5):
                r.build_tree()
            self.assertTrue(r.stopped)
            self.assertFalse(r.actions)
            self.assertTrue(r.empty())

    def test_dbus_oversized_layout_drops_old_actions(self):
        r = m.DbusMenuReader(None, ':1.4', '/menu')
        r.actions['old'] = 5
        r.interface = Mock()
        r.interface.GetLayout.return_value = (1, (0, {}, [(1, {'label': 'x' * 1025}, [])]))
        r.refresh()
        self.assertFalse(r.actions)
        self.assertTrue(r.empty())

    def test_child_output_limits(self):
        argv = [sys.executable, '-c', 'print("a"*65536)']
        with self.assertRaises(providers.Refused):
            providers.bounded_output(argv, 3, limit=64)
        popen = subprocess.Popen
        with patch.object(supervisor, 'MAX_FRAME', 64), \
                patch.object(subprocess, 'Popen', side_effect=lambda cmd, **kw: popen(argv, **kw)), \
                self.assertRaises(gmd.Refused):
            supervisor.run({}, lambda: True)

    def test_probe_rejects_reused_pid_before_reader_start(self):
        d = self.d
        d.resolve_fallthrough = Mock()
        d.registrar = Mock()
        d.registrar._sender_pid.return_value = 123
        with patch.object(compatibility, '_start_time', return_value='789'), \
                patch.object(gmd, 'DbusMenuReader') as reader:
            d._finish_probe(d.generation, self.target, (':1.2', '/bar'), None)
            reader.assert_not_called()
            d.resolve_fallthrough.assert_called_once()

    def test_pending_registrar_change_denies_dispatch(self):
        d = self.d
        d.target = self.target
        d.registrar = Mock()
        d.registrar._sender_pid.return_value = 123
        d._resolve_id = 8
        with patch.object(compatibility, 'comm', return_value='editor'), self.assertRaises(gmd.Refused):
            d._verify_owner(':1.2')
        d._resolve_id = 0

    def test_fresh_guard_after_accessible_verification(self):
        import accessible as a
        s = Mock()
        s.call.return_value = [('click', '', '')]
        s.state.return_value = {a.ENABLED, a.SHOWING, a.VISIBLE}
        s.guard.side_effect = [None, gmd.Refused('Ambiguous window')]
        verify = Mock()
        with self.assertRaises(gmd.Refused):
            a.Session.action(s, 'fixture', verify=verify)
        verify.assert_called_once()
        self.assertEqual([c.args[1] for c in s.call.call_args_list], ['GetActions'])

    def test_partial_close_retires_before_failed_destroy(self):
        b = self.b
        del b._send
        b._running = True
        b._sock = Mock()
        b._sock.send.return_value = 3
        b._dispatch(14, w.H_CLOSED, b'')
        self.assertIsNone(b.focused_window())
        b._sock.shutdown.assert_called_once()
        self.assertFalse(b.window_action('close', pinned=self.d.window))
        b._running = False
        b._sock = None

    def test_retry_cleanup_after_cache_directory_replacement(self):
        d = self.d
        cache = compatibility.Cache(self.root, 'demo')
        outside = self.root / 'other'
        cache.path.parent.rename(outside)
        cache.path.parent.symlink_to(outside)
        victim = outside / cache.path.name
        victim.write_bytes(b'keep')
        with patch.object(cache, 'read', return_value={'status': 'Interrupted'}):
            d._access_done(d.generation, cache, 'ipc_unavailable', None)
        self.assertEqual(victim.read_bytes(), b'keep')
