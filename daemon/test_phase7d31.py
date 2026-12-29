"""Regression tests for Phase 7D.3.1 queue saturation, manager retirement and shutdown cleanup."""
import os
import struct
import threading
import time
import unittest
from unittest.mock import Mock, patch

import ext_toplevel_list as tl
import ext_workspace as ws
import providers as p
import waybridge as wb


def _pack_str(s):
    raw = s.encode('utf-8') + b'\x00'
    return struct.pack('<I', len(raw)) + raw + b'\x00' * ((-len(raw)) % 4)


class Phase7D31QueueTests(unittest.TestCase):
    def test_saturated_128_loss_queue_never_drops_disconnects_or_lost(self):
        disc = Mock()
        topo = Mock()
        tlist = Mock()
        b = wb.WaylandBridge(on_disconnect=disc, on_topology=topo, on_toplevel_list=tlist)
        self.addCleanup(b.stop)
        b.connection_epoch = 2

        ws_disc = b._ext_ws.disconnect('ws_lost')
        tl_disc = b._ext_list.disconnect('tl_lost')

        # Pre-fill all 128 slots with 'lost' notifications.
        b._queue = [(1, 'lost', None)] * 128
        b._notify('topology', ws_disc)
        b._notify('toplevel_list', tl_disc)
        b.drain()

        disc.assert_called_once()
        topo.assert_called_once_with(*ws_disc)
        tlist.assert_called_once_with(*tl_disc)

        # Now pre-fill all 128 slots with topology disconnect entries and push 'lost'.
        disc.reset_mock()
        topo.reset_mock()
        b._queue = [(1, 'topology', ws_disc)] * 128
        b._notify('lost', None)
        b.drain()

        disc.assert_called_once()
        self.assertEqual(topo.call_count, 128)

    def test_cross_epoch_coalescing_and_disconnect_before_rebind(self):
        events = []
        b = wb.WaylandBridge(
            on_focus=lambda app, title: events.append(('focus', app, title)),
            on_update=lambda: events.append(('update',)),
            on_topology=lambda snap, delta: events.append(('topology', snap.epoch, delta.disconnected)),
        )
        self.addCleanup(b.stop)

        b.connection_epoch = 1
        b._notify('focus', None)
        b._notify('update', None)

        # Advance epoch without clearing queue; epoch-2 notifications must NOT be coalesced away.
        b.connection_epoch = 2
        b._notify('focus', None)
        b._notify('update', None)
        self.assertEqual(len([e for e in b._queue if e[0] == 2 and e[1] == 'focus']), 1)
        self.assertEqual(len([e for e in b._queue if e[0] == 2 and e[1] == 'update']), 1)

        # Disconnect in ext_ws epoch 2, then immediately rebind & commit epoch 3 before drain().
        b._ext_ws.bind_manager(2, 10, 1)
        disc_pair = b._ext_ws.disconnect('manager_finished', keep_outputs=True)
        b._notify('topology', disc_pair)
        b._ext_ws.bind_manager(2, 11, 1)
        live_pair = b._ext_ws.dispatch(b._ext_ws.manager_id, ws.WS_MGR_DONE, b'')
        b._notify('topology', live_pair)

        b.drain()
        topo_events = [e for e in events if e[0] == 'topology']
        self.assertEqual(len(topo_events), 2)
        self.assertTrue(topo_events[0][2], 'disconnect must fire before rebound live commit')
        self.assertFalse(topo_events[1][2])


class Phase7D31ManagerRetirementTests(unittest.TestCase):
    def test_ext_workspace_stop_destroy_and_retired_inflight_cleanup(self):
        sent = []
        nid = {'v': 10}

        def alloc():
            nid['v'] += 1
            return nid['v']

        t = ws.ExtWorkspaceTracker(lambda oid, op, pl=b'': sent.append((oid, op, pl)) or True, alloc)
        self.assertTrue(t.bind_manager(2, 7, 1))
        mgr1 = t.manager_id
        t.dispatch(mgr1, ws.WS_MGR_WORKSPACE_GROUP, struct.pack('<I', 50))
        t.dispatch(mgr1, ws.WS_MGR_WORKSPACE, struct.pack('<I', 60))

        # Global remove sends destroy on children AND stop on manager (no destroy on manager).
        snap, delta = t.on_global_remove(7)
        self.assertTrue(delta.disconnected)
        self.assertEqual(snap.health.state, p.EvidenceState.DISCONNECTED)
        self.assertIn((50, ws.WS_GRP_REQ_DESTROY, b''), sent)
        self.assertIn((60, ws.WS_REQ_DESTROY, b''), sent)
        self.assertIn((mgr1, ws.WS_MGR_REQ_STOP, b''), sent)

        # In-flight group/workspace on retired manager are destroyed without reviving state.
        sent.clear()
        self.assertTrue(t.dispatch_retired(mgr1, ws.WS_MGR_WORKSPACE_GROUP, struct.pack('<I', 70)))
        self.assertTrue(t.dispatch_retired(mgr1, ws.WS_MGR_WORKSPACE, struct.pack('<I', 71)))
        self.assertIn((70, ws.WS_GRP_REQ_DESTROY, b''), sent)
        self.assertIn((71, ws.WS_REQ_DESTROY, b''), sent)
        self.assertFalse(t.bound)
        # Finished retires the tracking entry.
        self.assertTrue(t.dispatch_retired(mgr1, ws.WS_MGR_FINISHED, b''))
        self.assertFalse(t.dispatch_retired(mgr1, ws.WS_MGR_FINISHED, b''))

        # WS_MGR_FINISHED must NOT send WS_MGR_REQ_STOP on an already-finished manager.
        sent.clear()
        self.assertTrue(t.bind_manager(2, 8, 1))
        mgr2 = t.manager_id
        t.dispatch(mgr2, ws.WS_MGR_WORKSPACE, struct.pack('<I', 80))
        t.dispatch(mgr2, ws.WS_MGR_FINISHED, b'')
        self.assertIn((80, ws.WS_REQ_DESTROY, b''), sent)
        self.assertNotIn((mgr2, ws.WS_MGR_REQ_STOP, b''), sent)

    def test_ext_toplevel_list_global_remove_and_malformed_destroy_objects(self):
        sent = []
        nid = {'v': 20}

        def alloc():
            nid['v'] += 1
            return nid['v']

        t = tl.ExtToplevelListTracker(lambda oid, op, pl=b'': sent.append((oid, op, pl)) or True, alloc)
        self.assertTrue(t.bind_manager(2, 5, 1))
        mgr = t.manager_id
        t.dispatch(mgr, tl.LIST_TOPLEVEL, struct.pack('<I', 100))

        # global_remove must destroy live handle AND list manager.
        _snap, delta = t.on_global_remove(5)
        self.assertTrue(delta.disconnected)
        self.assertIn((100, tl.TL_REQ_DESTROY, b''), sent)
        self.assertIn((mgr, tl.LIST_REQ_DESTROY, b''), sent)

        # In-flight handle after global_remove gets destroyed cleanly.
        sent.clear()
        self.assertTrue(t.dispatch_retired(mgr, tl.LIST_TOPLEVEL, struct.pack('<I', 101)))
        self.assertIn((101, tl.TL_REQ_DESTROY, b''), sent)
        self.assertTrue(t.dispatch_retired(mgr, tl.LIST_FINISHED, b''))

        # Malformed event also destroys live handles and list manager.
        sent.clear()
        self.assertTrue(t.bind_manager(2, 6, 1))
        mgr2 = t.manager_id
        t.dispatch(mgr2, tl.LIST_TOPLEVEL, struct.pack('<I', 102))
        _snap, delta = t.dispatch(102, tl.TL_IDENTIFIER, _pack_str('bad\x01id'))
        self.assertTrue(delta.disconnected)
        self.assertIn((102, tl.TL_REQ_DESTROY, b''), sent)
        self.assertIn((mgr2, tl.LIST_REQ_DESTROY, b''), sent)

    def test_wlr_manager_retirement_stop_and_late_inflight_destroy(self):
        b = wb.WaylandBridge()
        self.addCleanup(b.stop)
        b._sock = Mock()
        sent = []
        b._send = lambda oid, op, pl=b'': sent.append((oid, op, pl)) or True
        b.manager_global = 4
        b.manager_id = 30
        b.manager_version = 2
        b._wlr_sync_id = 31
        b._globals[4] = struct.pack('<I', 4) + _pack_str(wb.MANAGER_IFACE) + struct.pack('<I', 2)
        b.toplevels[40] = wb.Toplevel(40, lifetime=b._lifetimes.register(40))
        b.focused_wid = 40

        b._expire_manager('wlr')
        self.assertIn((40, wb.REQ_DESTROY, b''), sent)
        self.assertIn((30, wb.MGR_REQ_STOP, b''), sent)
        self.assertIsNone(b.manager_id)
        self.assertEqual(b.toplevels, {})

        # Late in-flight toplevel from retired manager is destroyed, not added.
        sent.clear()
        b._dispatch(30, wb.MGR_TOPLEVEL, struct.pack('<I', 41))
        self.assertIn((41, wb.REQ_DESTROY, b''), sent)
        self.assertEqual(b.toplevels, {})
        b._dispatch(30, wb.MGR_FINISHED, b'')
        self.assertNotIn(30, b._retired_wlr_managers)


class Phase7D31ShutdownCleanupTests(unittest.TestCase):
    def test_timed_out_stop_reclaims_pipe_fds_when_reader_exits(self):
        b = wb.WaylandBridge()
        release = threading.Event()
        exited = threading.Event()
        rfd, wfd = b._rfd, b._wfd

        def stuck_run():
            try:
                release.wait(timeout=3.0)
            finally:
                with b._pipe_lock:
                    should_close = b._close_on_exit
                if should_close:
                    with b._lock:
                        if b._thread is threading.current_thread():
                            b._thread = None
                    b._close_pipe()
                exited.set()

        t = threading.Thread(target=stuck_run, daemon=True)
        b._thread = t
        b._running = True
        t.start()

        with patch.object(threading.Thread, 'join', return_value=None):
            b.stop()
        # Reader is still alive after timed-out join; FDs remain open until exit.
        self.assertTrue(b._close_on_exit)
        self.assertIsNotNone(b._rfd)

        release.set()
        self.assertTrue(exited.wait(timeout=2.0))
        t.join(timeout=2.0)

        self.assertIsNone(b._rfd)
        self.assertIsNone(b._wfd)
        self.assertIsNone(b._thread)
        for fd in (rfd, wfd):
            with self.assertRaises(OSError):
                os.fstat(fd)


if __name__ == '__main__':
    unittest.main()
