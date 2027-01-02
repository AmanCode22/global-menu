"""Regression tests for Phase 7D.2 recovery hardening."""
import struct
import threading
import time
import unittest
from unittest.mock import Mock, patch

import ext_toplevel_list as etl
import ext_workspace as ew
import providers as p
import waybridge as wb


def _s(text):
    raw = text.encode('utf-8') + b'\x00'
    pad = (-len(raw)) % 4
    return struct.pack('<I', len(raw)) + raw + b'\x00' * pad


def _u(val):
    return struct.pack('<I', val)


class Phase7D2RecoveryTests(unittest.TestCase):
    def _bridge(self):
        b = wb.WaylandBridge()
        b._send = Mock(return_value=True)
        self.addCleanup(b.stop)
        return b

    def test_ext_workspace_finished_destroys_children_and_rejects_collisions(self):
        sent = []
        ids = iter(range(10, 200))
        ws = ew.ExtWorkspaceTracker(
            lambda oid, op, payload=b'': (sent.append((oid, op, payload)) or True),
            lambda: next(ids),
            id_in_use=lambda oid: oid == 999,
        )
        ws.bind_manager(2, 10, 1)
        mgr = ws.manager_id
        ws.dispatch(mgr, ew.WS_MGR_WORKSPACE_GROUP, _u(50))
        ws.dispatch(mgr, ew.WS_MGR_WORKSPACE, _u(60))
        # Collision with external object ID 999 must fail closed.
        snap, delta = ws.dispatch(mgr, ew.WS_MGR_WORKSPACE, _u(999))
        self.assertTrue(delta.disconnected)
        self.assertEqual(delta.reason, 'invalid_object_id')
        self.assertIn((50, ew.WS_GRP_REQ_DESTROY, b''), sent)
        self.assertIn((60, ew.WS_REQ_DESTROY, b''), sent)

        # Collision between group and existing workspace ID fails closed too.
        sent.clear()
        ws.bind_manager(2, 11, 1)
        mgr2 = ws.manager_id
        ws.dispatch(mgr2, ew.WS_MGR_WORKSPACE, _u(70))
        snap2, delta2 = ws.dispatch(mgr2, ew.WS_MGR_WORKSPACE_GROUP, _u(70))
        self.assertTrue(delta2.disconnected)
        self.assertEqual(delta2.reason, 'invalid_object_id')
        self.assertIn((70, ew.WS_REQ_DESTROY, b''), sent)

        # WS_MGR_FINISHED destroys live child handles cleanly.
        sent.clear()
        ws.bind_manager(2, 12, 1)
        mgr3 = ws.manager_id
        ws.dispatch(mgr3, ew.WS_MGR_WORKSPACE_GROUP, _u(80))
        ws.dispatch(mgr3, ew.WS_MGR_WORKSPACE, _u(81))
        ws.dispatch(mgr3, ew.WS_MGR_FINISHED, b'')
        self.assertIn((80, ew.WS_GRP_REQ_DESTROY, b''), sent)
        self.assertIn((81, ew.WS_REQ_DESTROY, b''), sent)

    def test_ext_list_rejects_cross_namespace_collision_and_empty_done(self):
        clock = {'t': 100.0}
        tl = etl.ExtToplevelListTracker(
            lambda *a: True, lambda: 10,
            clock=lambda: clock['t'],
            id_in_use=lambda oid: oid == 555,
        )
        tl.bind_manager(2, 10, 1)
        tl.mark_synced()
        mgr = tl.manager_id
        tl.dispatch(mgr, etl.LIST_TOPLEVEL, _u(50))
        tl.dispatch(50, etl.TL_APP_ID, _s('demo'))
        snap1, _ = tl.dispatch(50, etl.TL_DONE, b'')
        # Empty TL_DONE later MUST NOT artificially refresh observation timestamp.
        clock['t'] = 150.0
        self.assertIsNone(tl.dispatch(50, etl.TL_DONE, b''))
        self.assertEqual(tl.snapshot.toplevels[0].timestamp, snap1.toplevels[0].timestamp)
        # External ID collision fails closed.
        snap_c, delta_c = tl.dispatch(mgr, etl.LIST_TOPLEVEL, _u(555))
        self.assertTrue(delta_c.disconnected)
        self.assertEqual(delta_c.reason, 'invalid_object_id')

    def test_independent_manager_recovery_deadlines(self):
        b = self._bridge()
        b._running = True
        b.state = 'ready'
        b._sock = Mock()
        b._on_global(b._pack_uint(1) + b._pack_string(wb.MANAGER_IFACE) + b._pack_uint(2))
        b._on_global(b._pack_uint(2) + b._pack_string(wb.EXT_TOPLEVEL_LIST_IFACE) + b._pack_uint(1))
        b._on_global(b._pack_uint(3) + b._pack_string(wb.EXT_WORKSPACE_IFACE) + b._pack_uint(1))
        # Complete wlr sync so wlr is healthy; leave ext_list stalled.
        b._dispatch(b._wlr_sync_id, 0, _u(0))
        self.assertTrue(b.has_toplevels())
        self.assertIn('ext_list', b._manager_deadlines)
        self.assertIn('ext_ws', b._manager_deadlines)
        # Expire ONLY ext_list -> wlr stays healthy and ext_ws stays pending!
        b._expire_manager('ext_list')
        self.assertTrue(b.has_toplevels())
        self.assertFalse(b._ext_list.bound)
        self.assertIn(2, b._recover)
        self.assertIn('ext_ws', b._manager_deadlines)
        # Expire ONLY ext_ws -> wlr still healthy!
        b._expire_manager('ext_ws')
        self.assertTrue(b.has_toplevels())
        self.assertFalse(b._ext_ws.bound)
        self.assertIn(3, b._recover)

    def test_immutable_copy_on_write_toplevel_and_empty_done_timestamp(self):
        b = self._bridge()
        b._health_state = p.EvidenceState.KNOWN
        b._on_global(b._pack_uint(1) + b._pack_string(wb.MANAGER_IFACE) + b._pack_uint(2))
        b._dispatch(b.manager_id, wb.MGR_TOPLEVEL, _u(50))
        with patch.object(wb.time, 'monotonic', return_value=10.0):
            b._dispatch(50, wb.H_APP_ID, _s('demo'))
            b._dispatch(50, wb.H_TITLE, _s('First Title'))
            b._dispatch(50, wb.H_STATE, struct.pack('<II', 4, wb.STATE_ACTIVATED))
            b._dispatch(50, wb.H_DONE, b'')
        snap1 = b.focused_window()
        self.assertEqual(snap1.title, 'First Title')
        self.assertEqual(snap1.activation_ts, 10.0)
        # Subsequent title commit replaces dict entry; snap1 stays immutable!
        with patch.object(wb.time, 'monotonic', return_value=20.0):
            b._dispatch(50, wb.H_TITLE, _s('Second Title'))
            b._dispatch(50, wb.H_DONE, b'')
        snap2 = b.focused_window()
        self.assertIsNot(snap1, snap2)
        self.assertEqual(snap1.title, 'First Title')
        self.assertEqual(snap2.title, 'Second Title')
        self.assertTrue(snap1.lifetime.matches(snap2.lifetime))
        self.assertEqual(snap2.activation_ts, 10.0)
        # Empty H_DONE must NOT touch observed_ts.
        with patch.object(wb.time, 'monotonic', return_value=99.0):
            b._dispatch(50, wb.H_DONE, b'')
        self.assertIs(b.focused_window(), snap2)
        self.assertEqual(b.focused_window().observed_ts, 20.0)
        # Harmless title update keeps lifetime-pinned window_action working!
        self.assertTrue(b.window_action('maximize', expected=snap1))

    def test_notification_queue_coalesces_bursts_without_throwing(self):
        b = self._bridge()
        b.connection_epoch = 1
        ws_prov = p.ProviderId('ext-workspace', 'wayland-protocol', 1)
        for rev in range(1, 301):
            snap = p.WorkspaceTopologySnapshot(
                ws_prov, 1, rev, float(rev),
                p.ConnectionHealth(ws_prov, 1, rev, True, p.EvidenceState.KNOWN, float(rev)),
            )
            delta = ew.TopologyDelta(False, True, True, False, False)
            b._notify('topology', (snap, delta))
        self.assertLessEqual(len(b._queue), 128)
        # Latest snapshot preserved.
        self.assertEqual(b._topology_snapshot.revision, 300)
        # Disconnect transition is NEVER swallowed by coalescing.
        d_snap = p.WorkspaceTopologySnapshot.unknown(
            ws_prov, epoch=2, revision=0, health_state=p.EvidenceState.DISCONNECTED,
            timestamp=301.0,
        )
        d_delta = ew.TopologyDelta(False, True, True, True, True, disconnected=True, reason='lost')
        b._notify('topology', (d_snap, d_delta))
        self.assertTrue(any(k == 'topology' and pl[1].disconnected for _, k, pl in b._queue))

    def test_stop_join_is_bounded(self):
        b = wb.WaylandBridge()
        stuck = threading.Event()

        def hang():
            stuck.wait(timeout=10.0)

        t = threading.Thread(target=hang, daemon=True)
        t.start()
        b._thread = t
        b._running = True
        start = time.monotonic()
        b.stop()
        elapsed = time.monotonic() - start
        stuck.set()
        t.join(timeout=2)
        self.assertLess(elapsed, 2.5)

    def test_wlr_finished_destroys_live_handles(self):
        b = self._bridge()
        b._health_state = p.EvidenceState.KNOWN
        b._sock = Mock()
        b._on_global(b._pack_uint(1) + b._pack_string(wb.MANAGER_IFACE) + b._pack_uint(2))
        b._dispatch(b.manager_id, wb.MGR_TOPLEVEL, _u(70))
        b._dispatch(b.manager_id, wb.MGR_TOPLEVEL, _u(71))
        b._dispatch(b.manager_id, wb.MGR_FINISHED, b'')
        sent_ops = [(c.args[0], c.args[1]) for c in b._send.call_args_list]
        self.assertIn((70, wb.REQ_DESTROY), sent_ops)
        self.assertIn((71, wb.REQ_DESTROY), sent_ops)


if __name__ == '__main__':
    unittest.main()
