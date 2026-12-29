"""Unix stream tests for the production reader, without a desktop."""
import os
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import providers as p
import waybridge as w


def u(value):
    return struct.pack('<I', value)


def frame(oid, op, data=b''):
    return u(oid) + u((len(data) + 8) << 16 | op) + data


def advertisement(name, interface, version):
    return frame(2, 0, u(name) + w.WaylandBridge._pack_string(interface) + u(version))


def focus(manager):
    return (frame(manager, w.MGR_TOPLEVEL, u(70))
            + frame(70, w.H_APP_ID, w.WaylandBridge._pack_string('demo'))
            + frame(70, w.H_STATE, u(4) + u(w.STATE_ACTIVATED))
            + frame(70, w.H_DONE))


class Reconnection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / 'display')
        env = patch.dict(os.environ, WAYLAND_DISPLAY=self.path)
        env.start()
        self.addCleanup(env.stop)
        self.b = w.WaylandBridge(on_disconnect=Mock(), on_focus=Mock())
        self.addCleanup(self.b.stop)
        self.b._delay = lambda failures: .05

    def listen(self):
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(self.path)
        server.listen()
        server.settimeout(3)
        self.server = server

    def accept(self):
        conn = self.server.accept()[0]
        self.addCleanup(conn.close)
        conn.settimeout(2)
        data = b''
        while len(data) < 24:
            chunk = conn.recv(24 - len(data))
            self.assertTrue(chunk)
            data += chunk
        self.assertEqual(data, frame(1, 1, u(2)) + frame(1, 0, u(3)))
        return conn

    def until(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail('condition timed out in ' + self.b.state)
            time.sleep(.005)

    def ready(self, version):
        c = self.accept()
        c.sendall(advertisement(8, w.MANAGER_IFACE, version) + frame(3, 0, u(0))
                  + focus(4) + frame(5, 0, u(0)))
        self.until(lambda: self.b.focused_wid == 70)
        self.assertFalse(self.b.has_toplevels())
        self.assertFalse(p.dispatch_permission(self.b.evidence_snapshot()).allowed)
        c.sendall(frame(6, 0, u(0)))
        self.until(self.b.has_toplevels)
        return c

    def test_replacement_reuse_old_events_and_capabilities(self):
        self.listen()
        b = self.b
        b.start()
        reader = b._thread
        c = self.ready(2)
        old, snap = b.focused_window(), b.evidence_snapshot()
        self.assertTrue(b.capabilities()['fullscreen'])
        self.server.close()
        os.unlink(self.path)
        c.close()
        self.until(lambda: b.state == 'retry_scheduled')
        self.assertIsNone(b.focused_window())
        self.assertFalse(p.dispatch_permission(snap).allowed)
        self.listen()
        self.ready(1)
        self.assertIs(b._thread, reader)
        self.assertGreater(b.connection_epoch, 1)
        self.assertFalse(b.capabilities()['fullscreen'])
        self.assertFalse(b.window_action('fullscreen', pinned=b.focused_window()))
        self.assertFalse(b.window_action('close', pinned=old))
        self.assertFalse(old.lifetime.matches(b.focused_window().lifetime))
        b.drain()
        b.on_disconnect.assert_called_once()
        b.on_focus.assert_called_once()
        self.assertTrue(b.has_toplevels())

    def test_bad_handshakes_fatal_display_error_and_list_only(self):
        self.listen()
        b = self.b
        b.start()
        self.accept().close()
        self.accept().sendall(u(1) + u(7 << 16))
        self.ready(2).sendall(frame(1, 0))
        c = self.accept()
        c.sendall(advertisement(10, w.EXT_TOPLEVEL_LIST_IFACE, 1)
                  + frame(3, 0, u(0)) + frame(5, 0, u(0)) + frame(6, 0, u(0)))
        self.until(lambda: b.state == 'ready')
        self.assertTrue(b.capabilities()['toplevelListInitialComplete'])
        for op in p.OperationKind:
            self.assertFalse(p.authorize_operation(op, b.evidence_snapshot()).allowed)
        self.assertFalse(b.window_action('unminimize_all'))
        self.assertGreaterEqual(b.connection_epoch, 4)

    def test_manager_finished_rebind_waits_for_sync(self):
        self.listen()
        b = self.b
        b.start()
        c = self.ready(2)
        old = b.focused_window()
        with patch.object(w.random, 'uniform', return_value=.02):
            c.sendall(advertisement(11, w.EXT_TOPLEVEL_LIST_IFACE, 1)
                      + frame(8, 0, u(0)) + frame(4, w.MGR_FINISHED))
            self.until(lambda: b.manager_id == 9)
        self.assertTrue(b.capabilities()['toplevelList'])
        self.assertFalse(b.has_toplevels())
        c.sendall(focus(9) + frame(10, 0, u(0)))
        self.until(b.has_toplevels)
        self.assertTrue(b.capabilities()['toplevelList'])
        self.assertFalse(old.lifetime.matches(b.focused_window().lifetime))
        self.assertEqual(b.connection_epoch, 1)

    def test_unexpected_reader_error_reconnects(self):
        self.listen()
        b = self.b
        b.start()
        c = self.ready(2)
        first_epoch = b.connection_epoch
        b._dispatch = Mock(side_effect=RuntimeError('synthetic reader failure'))
        c.sendall(frame(4, w.H_DONE))
        self.until(lambda: b.state == 'retry_scheduled')
        b._dispatch = w.WaylandBridge._dispatch.__get__(b, w.WaylandBridge)
        self.ready(1)
        self.assertGreater(b.connection_epoch, first_epoch)
        self.assertTrue(b.has_toplevels())

    def test_repeated_manager_failures_back_off_and_recover_budget_resets(self):
        b = self.b
        b._globals[8] = b'global'
        with patch.object(w.time, 'monotonic', return_value=100.0), \
                patch.object(w.random, 'uniform', return_value=1.0):
            delays = []
            for _ in range(7):
                b._retry_manager(8)
                delays.append(b._recover[8] - 100.0)
            self.assertEqual(delays, [.25, .5, 1., 2., 4., 8., 8.])
        # Sitting disconnected for >30s without synchronized health MUST NOT reset backoff.
        with patch.object(w.time, 'monotonic', return_value=131.0), \
                patch.object(w.random, 'uniform', return_value=1.0):
            b._retry_manager(8)
        self.assertEqual(b._recover[8], 139.0)
        # Actual synchronized health for >=30s DOES reset backoff.
        b._manager_healthy_since[8] = 140.0
        with patch.object(w.time, 'monotonic', return_value=171.0), \
                patch.object(w.random, 'uniform', return_value=1.0):
            b._retry_manager(8)
        self.assertEqual(b._recover[8], 171.25)

    def test_public_snapshots_take_reader_state_lock(self):
        class ObservedLock:
            def __init__(self):
                self.lock = threading.RLock()
                self.entries = 0

            def __enter__(self):
                self.lock.acquire()
                self.entries += 1
                return self

            def __exit__(self, *_):
                self.lock.release()

        b = self.b
        lock = b._lock = ObservedLock()
        for read in (b.focused_window, b.focused_summary, b.capabilities,
                     b.evidence_snapshot, b.window_state, b.any_activated,
                     b.workspace_topology, b.toplevel_list, b.has_toplevels):
            before = lock.entries
            read()
            self.assertGreater(lock.entries, before, read.__name__)

    def test_stop_during_retry_and_handshake(self):
        b = self.b
        b.start()
        self.until(lambda: b.connection_epoch >= 3)
        reader = b._thread
        b.stop()
        self.assertFalse(reader.is_alive())
        self.assertIsNone(b._sock)
        self.assertIsNone(b.get_watch_fd())
        self.assertFalse(b.start())
        self.listen()
        other = w.WaylandBridge()
        self.addCleanup(other.stop)
        other.start()
        c = self.accept()
        start = time.monotonic()
        other.stop()
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(c.recv(1), b'')

    def test_backoff_and_deadline(self):
        with patch.object(w.random, 'uniform', return_value=1):
            self.assertEqual([w.WaylandBridge._delay(i) for i in range(7)],
                             [.25, .5, 1, 2, 4, 8, 8])
        self.b._sync_deadline = 100
        with patch.object(w.time, 'monotonic', side_effect=[99.9, 100.1]):
            self.assertAlmostEqual(self.b._remaining(), .1)
            with self.assertRaises(w.WaylandError):
                self.b._remaining()
