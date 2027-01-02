"""Wire-level and state-machine regression tests for ext-workspace-v1."""
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_daemon import gmd
import ext_workspace as ew
import providers as p
import waybridge as wb


def _s(text):
    raw = text.encode('utf-8') + b'\x00'
    pad = (-len(raw)) % 4
    return struct.pack('<I', len(raw)) + raw + b'\x00' * pad


def _u(val):
    return struct.pack('<I', val)


def _i(val):
    return struct.pack('<i', val)


def _coords(*vals):
    arr = struct.pack('<%dI' % len(vals), *vals) if vals else b''
    return struct.pack('<I', len(arr)) + arr


class FakeClock:
    def __init__(self, start=100.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, dt):
        self.now += dt


class ExtWorkspaceWireTests(unittest.TestCase):
    def _tracker(self):
        sent = []
        ids = iter(range(10, 500))
        clock = FakeClock(100.0)
        tracker = ew.ExtWorkspaceTracker(
            lambda oid, op, payload=b'': (sent.append((oid, op, payload)) or True),
            lambda: next(ids),
            clock=clock,
        )
        return tracker, sent, clock

    def test_protocol_absent_and_capability_boundaries(self):
        bridge = wb.WaylandBridge()
        try:
            bridge._send = Mock(return_value=True)
            bridge._on_global(bridge._pack_uint(1) + bridge._pack_string(wb.MANAGER_IFACE) + bridge._pack_uint(2))
            self.assertFalse(bridge.capabilities()['extWorkspace'])
            self.assertFalse(bridge.capabilities()['workspaceTopology'])
            self.assertNotIn('workspace_topology', bridge.capabilities()['capabilitySet'])
            self.assertNotIn('workspace_occupancy', bridge.capabilities()['capabilitySet'])
        finally:
            bridge.stop()

    def test_staging_before_done_and_atomic_commit(self):
        t, sent, clock = self._tracker()
        self.assertTrue(t.bind_output(2, 100, 4))
        self.assertTrue(t.bind_manager(2, 101, 2))  # negotiated down to v1
        self.assertEqual(t.manager_version, 1)
        mgr_id = t.manager_id
        out_id = next(iter(t._outputs))

        # Bind output metadata (staged until wl_output.done)
        self.assertIsNone(t.dispatch(out_id, ew.OUT_NAME, _s('eDP-1')))
        self.assertIsNone(t.dispatch(out_id, ew.OUT_SCALE, _i(2)))
        self.assertIsNone(t.dispatch(out_id, ew.OUT_DONE, b''))

        # Manager events before done must NOT publish a partial snapshot.
        self.assertIsNone(t.dispatch(mgr_id, ew.WS_MGR_WORKSPACE_GROUP, _u(50)))
        self.assertIsNone(t.dispatch(50, ew.WS_GRP_OUTPUT_ENTER, _u(out_id)))
        self.assertIsNone(t.dispatch(mgr_id, ew.WS_MGR_WORKSPACE, _u(60)))
        self.assertIsNone(t.dispatch(60, ew.WS_ID, _s('ws-a')))
        self.assertIsNone(t.dispatch(60, ew.WS_NAME, _s('1')))
        self.assertIsNone(t.dispatch(60, ew.WS_COORDINATES, _coords(0, 1)))
        self.assertIsNone(t.dispatch(60, ew.WS_STATE, _u(ew.WS_STATE_ACTIVE)))
        self.assertIsNone(t.dispatch(60, ew.WS_CAPABILITIES, _u(ew.WS_CAP_ACTIVATE)))
        self.assertIsNone(t.dispatch(50, ew.WS_GRP_WORKSPACE_ENTER, _u(60)))
        self.assertEqual(t.snapshot.health.state, p.EvidenceState.UNKNOWN)
        self.assertEqual(t.snapshot.workspaces, ())

        # Atomic publication on manager.done
        snap, delta = t.dispatch(mgr_id, ew.WS_MGR_DONE, b'')
        self.assertTrue(delta.initial)
        self.assertFalse(delta.active_set_changed)
        self.assertEqual(snap.health.state, p.EvidenceState.KNOWN)
        self.assertEqual(snap.timestamp, 100.0)
        self.assertEqual(len(snap.outputs), 1)
        self.assertEqual(snap.outputs[0].name, 'eDP-1')
        self.assertEqual(snap.outputs[0].scale, 2)
        self.assertEqual(len(snap.workspaces), 1)
        self.assertEqual(snap.workspaces[0].coordinates, (0, 1))
        self.assertTrue(snap.workspaces[0].active)

        # Ensure generic workspace protocol does NOT advertise occupancy/placement.
        bridge = wb.WaylandBridge()
        try:
            bridge._ext_ws = t
            caps = bridge.capabilities()
            self.assertTrue(caps['workspaceTopology'])
            self.assertIn('workspace_topology', caps['capabilitySet'])
            self.assertIn('workspace_events', caps['capabilitySet'])
            self.assertNotIn('workspace_occupancy', caps['capabilitySet'])
            self.assertNotIn('output_placement', caps['capabilitySet'])
            self.assertNotIn('process_identity', caps['capabilitySet'])
        finally:
            bridge.stop()

    def test_two_outputs_multiple_active_and_duplicate_names(self):
        t, _sent, clock = self._tracker()
        t.bind_output(2, 1, 4)
        t.bind_output(2, 2, 4)
        t.bind_manager(2, 3, 1)
        o1, o2 = sorted(t._outputs)
        t.dispatch(o1, ew.OUT_NAME, _s('eDP-1'))
        t.dispatch(o1, ew.OUT_DONE, b'')
        t.dispatch(o2, ew.OUT_NAME, _s('HDMI-A-1'))
        t.dispatch(o2, ew.OUT_DONE, b'')

        mgr = t.manager_id
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE_GROUP, _u(50))
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE_GROUP, _u(51))
        t.dispatch(50, ew.WS_GRP_OUTPUT_ENTER, _u(o1))
        t.dispatch(51, ew.WS_GRP_OUTPUT_ENTER, _u(o2))
        # Both outputs have a workspace named "1", both simultaneously active!
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE, _u(60))
        t.dispatch(60, ew.WS_NAME, _s('1'))
        t.dispatch(60, ew.WS_STATE, _u(ew.WS_STATE_ACTIVE))
        t.dispatch(50, ew.WS_GRP_WORKSPACE_ENTER, _u(60))

        t.dispatch(mgr, ew.WS_MGR_WORKSPACE, _u(61))
        t.dispatch(61, ew.WS_NAME, _s('1'))
        t.dispatch(61, ew.WS_STATE, _u(ew.WS_STATE_ACTIVE))
        t.dispatch(51, ew.WS_GRP_WORKSPACE_ENTER, _u(61))

        snap, _delta = t.dispatch(mgr, ew.WS_MGR_DONE, b'')
        self.assertEqual(len(snap.active_workspaces), 2)
        self.assertEqual(set(snap.active_by_output), {'eDP-1', 'HDMI-A-1'})
        self.assertEqual(len(snap.active_by_output['eDP-1']), 1)
        self.assertEqual(len(snap.active_by_output['HDMI-A-1']), 1)
        self.assertFalse(
            snap.active_by_output['eDP-1'][0].lifetime.matches(
                snap.active_by_output['HDMI-A-1'][0].lifetime))

        # Switching active workspace on HDMI-A-1 triggers active_set_changed.
        clock.advance(1.5)
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE, _u(62))
        t.dispatch(62, ew.WS_NAME, _s('2'))
        t.dispatch(62, ew.WS_STATE, _u(ew.WS_STATE_ACTIVE))
        t.dispatch(61, ew.WS_STATE, _u(0))
        t.dispatch(51, ew.WS_GRP_WORKSPACE_ENTER, _u(62))
        snap2, delta2 = t.dispatch(mgr, ew.WS_MGR_DONE, b'')
        self.assertTrue(delta2.active_set_changed)
        self.assertEqual(snap2.timestamp, 101.5)
        self.assertEqual([w.name for w in snap2.active_by_output['HDMI-A-1']], ['2'])
        self.assertEqual([w.name for w in snap2.active_by_output['eDP-1']], ['1'])

    def test_workspace_group_output_removal_and_reused_object_ids(self):
        t, sent, _clock = self._tracker()
        t.bind_output(2, 10, 4)
        t.bind_manager(2, 20, 1)
        oid = next(iter(t._outputs))
        t.dispatch(oid, ew.OUT_NAME, _s('DP-1'))
        t.dispatch(oid, ew.OUT_DONE, b'')
        mgr = t.manager_id
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE_GROUP, _u(50))
        t.dispatch(50, ew.WS_GRP_OUTPUT_ENTER, _u(oid))
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE, _u(60))
        t.dispatch(60, ew.WS_NAME, _s('work'))
        t.dispatch(60, ew.WS_STATE, _u(ew.WS_STATE_ACTIVE))
        t.dispatch(50, ew.WS_GRP_WORKSPACE_ENTER, _u(60))
        snap1, _ = t.dispatch(mgr, ew.WS_MGR_DONE, b'')
        old_life = snap1.workspaces[0].lifetime

        # Remove workspace and reuse numeric object id 60.
        t.dispatch(60, ew.WS_REMOVED, b'')
        self.assertIn((60, ew.WS_REQ_DESTROY, b''), sent)
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE, _u(60))
        t.dispatch(60, ew.WS_NAME, _s('new-work'))
        t.dispatch(60, ew.WS_STATE, _u(ew.WS_STATE_ACTIVE))
        t.dispatch(50, ew.WS_GRP_WORKSPACE_ENTER, _u(60))
        snap2, delta2 = t.dispatch(mgr, ew.WS_MGR_DONE, b'')
        new_life = snap2.workspaces[0].lifetime
        self.assertFalse(old_life.matches(new_life))
        self.assertTrue(delta2.active_set_changed)

        # Output removal releases v4 output and commits updated group immediately.
        res = t.on_global_remove(10)
        self.assertIsNotNone(res)
        snap3, delta3 = res
        self.assertTrue(delta3.outputs_changed)
        self.assertEqual(snap3.outputs, ())
        self.assertEqual(snap3.groups[0].outputs, ())
        self.assertIn((oid, ew.OUT_REQ_RELEASE, b''), sent)

        # Group removal destroys handle and clears group membership.
        t.dispatch(50, ew.WS_GRP_REMOVED, b'')
        self.assertIn((50, ew.WS_GRP_REQ_DESTROY, b''), sent)
        snap4, delta4 = t.dispatch(mgr, ew.WS_MGR_DONE, b'')
        self.assertTrue(delta4.groups_changed)
        self.assertEqual(snap4.groups, ())
        self.assertIsNone(snap4.workspaces[0].group_lifetime)

    def test_malformed_truncated_events_and_id_mutation_disconnect(self):
        t, _sent, _clock = self._tracker()
        t.bind_manager(2, 1, 1)
        mgr = t.manager_id
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE, _u(60))
        t.dispatch(60, ew.WS_ID, _s('stable-1'))
        # Changing workspace id during its lifetime is a protocol violation.
        snap, delta = t.dispatch(60, ew.WS_ID, _s('stable-2'))
        self.assertTrue(delta.disconnected)
        self.assertEqual(snap.health.state, p.EvidenceState.DISCONNECTED)
        self.assertFalse(t.bound)

        # Truncated / misaligned coordinates also fail closed to DISCONNECTED.
        t2, _s2, _c2 = self._tracker()
        t2.bind_manager(2, 1, 1)
        t2.dispatch(t2.manager_id, ew.WS_MGR_WORKSPACE, _u(70))
        snap2, delta2 = t2.dispatch(70, ew.WS_COORDINATES, struct.pack('<I', 3) + b'abc\x00')
        self.assertTrue(delta2.disconnected)
        self.assertEqual(snap2.health.state, p.EvidenceState.DISCONNECTED)

    def test_manager_finished_and_global_remove_invalidate(self):
        t, _sent, _clock = self._tracker()
        t.bind_manager(2, 99, 1)
        mgr = t.manager_id
        start_epoch = t.epoch
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE, _u(60))
        t.dispatch(mgr, ew.WS_MGR_DONE, b'')
        snap, delta = t.dispatch(mgr, ew.WS_MGR_FINISHED, b'')
        self.assertTrue(delta.disconnected)
        self.assertGreater(snap.epoch, start_epoch)
        self.assertFalse(t.bound)

        # Registry global_remove of manager also disconnects cleanly.
        t2, _s2, _c2 = self._tracker()
        t2.bind_manager(2, 77, 1)
        t2.dispatch(t2.manager_id, ew.WS_MGR_DONE, b'')
        snap2, delta2 = t2.on_global_remove(77)
        self.assertTrue(delta2.disconnected)
        self.assertEqual(delta2.reason, 'global_removed')
        self.assertFalse(t2.bound)

    def test_silent_workspace_transition_while_launcher_holds_focus(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d._ready = True
            d.resolve = Mock()
            d._emit_window_state = Mock()
            d._refresh_workspace_sample = Mock()
            # No ordered Niri EventStream; only generic ext-workspace-v1 + inactive handle.
            d.wayland = Mock(
                has_toplevels=Mock(return_value=True),
                focused_window=Mock(return_value=wb.Toplevel(7)),
                workspace_topology=Mock(return_value=p.WorkspaceTopologySnapshot(
                    p.ProviderId('ext-workspace', 'wayland-protocol', 1), 1, 1, 100.0,
                    p.ConnectionHealth(p.ProviderId('ext-workspace', 'wayland-protocol', 1),
                                       1, 1, True, p.EvidenceState.KNOWN, 100.0),
                )),
            )
            # Initial commit must NOT trigger duplicate startup resolve().
            init_delta = ew.TopologyDelta(True, True, False, True, True)
            d._on_workspace_topology(d.wayland.workspace_topology(), init_delta)
            d.resolve.assert_not_called()

            # Active workspace switch while launcher holds focus MUST invalidate immediately.
            switch_delta = ew.TopologyDelta(False, True, True, False, False)
            old_rev = d._workspace_sample_rev
            d._on_workspace_topology(d.wayland.workspace_topology(), switch_delta)
            self.assertGreater(d._workspace_sample_rev, old_rev)
            d.resolve.assert_called_once()

            # Periodic 750ms polling timer is suppressed when healthy topology is active.
            d._sample_provider = Mock(return_value='sway')
            with patch.object(gmd.GLib, 'timeout_add') as timer:
                d._refresh_workspace_sample()
                timer.assert_not_called()

            # Group-membership change with unchanged active set MUST still invalidate.
            d.resolve.reset_mock()
            group_delta = ew.TopologyDelta(False, True, False, True, False)
            d._on_workspace_topology(d.wayland.workspace_topology(), group_delta)
            d.resolve.assert_called_once()

    def test_output_events_do_not_leak_pending_workspace_state_before_done(self):
        t, _sent, _clock = self._tracker()
        t.bind_output(2, 10, 4)
        t.bind_manager(2, 20, 1)
        oid = next(iter(t._outputs))
        mgr = t.manager_id
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE_GROUP, _u(50))
        t.dispatch(50, ew.WS_GRP_OUTPUT_ENTER, _u(oid))
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE, _u(60))
        t.dispatch(60, ew.WS_NAME, _s('one'))
        t.dispatch(60, ew.WS_STATE, _u(ew.WS_STATE_ACTIVE))
        t.dispatch(50, ew.WS_GRP_WORKSPACE_ENTER, _u(60))
        snap1, _ = t.dispatch(mgr, ew.WS_MGR_DONE, b'')
        self.assertEqual([w.name for w in snap1.workspaces], ['one'])

        # Stage a brand-new pending workspace WITHOUT manager.done yet.
        t.dispatch(mgr, ew.WS_MGR_WORKSPACE, _u(61))
        t.dispatch(61, ew.WS_NAME, _s('uncommitted'))
        t.dispatch(61, ew.WS_STATE, _u(ew.WS_STATE_ACTIVE))

        # wl_output.done updates ONLY the committed output name — NOT workspace 'uncommitted'.
        t.dispatch(oid, ew.OUT_NAME, _s('eDP-1'))
        snap_out, _ = t.dispatch(oid, ew.OUT_DONE, b'')
        self.assertEqual(snap_out.outputs[0].name, 'eDP-1')
        self.assertEqual([w.name for w in snap_out.workspaces], ['one'])

        # output removal also patches ONLY committed snapshot — NOT workspace 'uncommitted'.
        snap_rm, delta_rm = t.on_global_remove(10)
        self.assertTrue(delta_rm.outputs_changed)
        self.assertTrue(delta_rm.groups_changed)
        self.assertEqual(snap_rm.outputs, ())
        self.assertEqual([w.name for w in snap_rm.workspaces], ['one'])

        # Only manager.done publishes 'uncommitted'.
        snap_final, _ = t.dispatch(mgr, ew.WS_MGR_DONE, b'')
        self.assertEqual([w.name for w in snap_final.workspaces], ['one', 'uncommitted'])


if __name__ == '__main__':
    unittest.main()
