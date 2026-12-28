"""Regression tests for ext-foreign-toplevel-list-v1 and protocol combinations."""
import struct
import unittest
from unittest.mock import Mock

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


class FakeClock:
    def __init__(self, start=200.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, dt):
        self.now += dt


class ExtToplevelListTests(unittest.TestCase):
    def _tracker(self):
        sent = []
        ids = iter(range(20, 500))
        clock = FakeClock(200.0)
        tracker = etl.ExtToplevelListTracker(
            lambda oid, op, payload=b'': (sent.append((oid, op, payload)) or True),
            lambda: next(ids),
            clock=clock,
        )
        return tracker, sent, clock

    def test_partial_updates_staged_until_done_and_titles_ephemeral(self):
        t, sent, clock = self._tracker()
        self.assertTrue(t.bind_manager(2, 10, 3))  # negotiated down to v1
        self.assertEqual(t.manager_version, 1)
        mgr = t.manager_id

        self.assertIsNone(t.dispatch(mgr, etl.LIST_TOPLEVEL, _u(50)))
        self.assertIsNone(t.dispatch(50, etl.TL_IDENTIFIER, _s('tok-abc123')))
        self.assertIsNone(t.dispatch(50, etl.TL_APP_ID, _s('org.demo.Editor')))
        self.assertIsNone(t.dispatch(50, etl.TL_TITLE, _s('Private-Draft.odt')))
        # Not published until done.
        self.assertEqual(t.snapshot.toplevels, ())
        self.assertEqual(t.snapshot.health.state, p.EvidenceState.UNKNOWN)

        snap, delta = t.dispatch(50, etl.TL_DONE, b'')
        self.assertTrue(delta.added)
        # Before post-bind sync roundtrip, enumeration is partial.
        self.assertFalse(snap.initial_complete)
        self.assertEqual(snap.health.state, p.EvidenceState.UNKNOWN)
        self.assertFalse(snap.is_fresh(now=200.5))
        # Post-bind wl_display.sync marks initial enumeration complete.
        snap_sync, _ = t.mark_synced()
        self.assertTrue(snap_sync.initial_complete)
        self.assertEqual(snap_sync.health.state, p.EvidenceState.KNOWN)
        self.assertTrue(snap_sync.is_fresh(now=200.5))
        self.assertEqual(snap_sync.timestamp, 200.0)
        self.assertEqual(len(snap_sync.toplevels), 1)
        entry = snap_sync.toplevels[0]
        self.assertEqual(entry.identifier, 'tok-abc123')
        self.assertEqual(entry.app_id, 'org.demo.Editor')
        self.assertEqual(entry.title, 'Private-Draft.odt')
        self.assertNotIn('Private-Draft.odt', repr(entry))

        # Pending title update must not alter committed entry until done.
        clock.advance(2.0)
        self.assertIsNone(t.dispatch(50, etl.TL_TITLE, _s('Updated-Title')))
        self.assertEqual(t.snapshot.toplevels[0].title, 'Private-Draft.odt')
        snap2, delta2 = t.dispatch(50, etl.TL_DONE, b'')
        self.assertFalse(delta2.added)
        self.assertEqual(snap2.toplevels[0].title, 'Updated-Title')
        self.assertEqual(snap2.timestamp, 202.0)

    def test_duplicate_app_ids_titles_missing_and_duplicate_identifiers(self):
        t, _sent, _clock = self._tracker()
        t.bind_manager(2, 10, 1)
        mgr = t.manager_id

        # Two distinct windows with identical app_id and title, different identifiers.
        for hid, ident in ((50, 'id-1'), (51, 'id-2')):
            t.dispatch(mgr, etl.LIST_TOPLEVEL, _u(hid))
            t.dispatch(hid, etl.TL_IDENTIFIER, _s(ident))
            t.dispatch(hid, etl.TL_APP_ID, _s('org.demo.Browser'))
            t.dispatch(hid, etl.TL_TITLE, _s('Untitled'))
            t.dispatch(hid, etl.TL_DONE, b'')
        self.assertEqual(len(t.snapshot.toplevels), 2)
        self.assertFalse(t.snapshot.toplevels[0].lifetime.matches(t.snapshot.toplevels[1].lifetime))

        # Missing identifier is valid and stored as None.
        t.dispatch(mgr, etl.LIST_TOPLEVEL, _u(52))
        t.dispatch(52, etl.TL_APP_ID, _s('org.demo.Browser'))
        t.dispatch(52, etl.TL_TITLE, _s('Untitled'))
        snap, _ = t.dispatch(52, etl.TL_DONE, b'')
        self.assertEqual(len(snap.toplevels), 3)
        self.assertIsNone(snap.toplevels[2].identifier)

        # Duplicate identifier across two live handles fails closed.
        t.dispatch(mgr, etl.LIST_TOPLEVEL, _u(53))
        snap_dup, delta_dup = t.dispatch(53, etl.TL_IDENTIFIER, _s('id-1'))
        self.assertTrue(delta_dup.disconnected)
        self.assertEqual(delta_dup.reason, 'duplicate_identifier')
        self.assertEqual(snap_dup.health.state, p.EvidenceState.DISCONNECTED)

    def test_reused_object_ids_closed_and_manager_finished(self):
        t, sent, _clock = self._tracker()
        t.bind_manager(2, 10, 1)
        mgr = t.manager_id
        t.dispatch(mgr, etl.LIST_TOPLEVEL, _u(50))
        t.dispatch(50, etl.TL_IDENTIFIER, _s('id-a'))
        snap1, _ = t.dispatch(50, etl.TL_DONE, b'')
        old_life = snap1.toplevels[0].lifetime

        snap_c, delta_c = t.dispatch(50, etl.TL_CLOSED, b'')
        self.assertTrue(delta_c.removed)
        self.assertEqual(snap_c.toplevels, ())
        self.assertIn((50, etl.TL_REQ_DESTROY, b''), sent)

        # Reuse object id 50 with a new identifier.
        t.dispatch(mgr, etl.LIST_TOPLEVEL, _u(50))
        t.dispatch(50, etl.TL_IDENTIFIER, _s('id-b'))
        snap2, _ = t.dispatch(50, etl.TL_DONE, b'')
        self.assertFalse(old_life.matches(snap2.toplevels[0].lifetime))

        # Manager finished sends destroy on live handles + manager and bumps epoch.
        start_epoch = t.epoch
        snap_f, delta_f = t.dispatch(mgr, etl.LIST_FINISHED, b'')
        self.assertTrue(delta_f.disconnected)
        self.assertGreater(snap_f.epoch, start_epoch)
        self.assertIn((mgr, etl.LIST_REQ_DESTROY, b''), sent)

    def test_retired_identifier_reuse_rejected_with_bounded_memory(self):
        t, _sent, _clock = self._tracker()
        t.bind_manager(2, 10, 1)
        t.mark_synced()
        mgr = t.manager_id
        t.dispatch(mgr, etl.LIST_TOPLEVEL, _u(50))
        t.dispatch(50, etl.TL_IDENTIFIER, _s('retired-1'))
        t.dispatch(50, etl.TL_DONE, b'')
        t.dispatch(50, etl.TL_CLOSED, b'')
        # Reusing a retired identifier within the same epoch MUST fail closed.
        t.dispatch(mgr, etl.LIST_TOPLEVEL, _u(51))
        snap_r, delta_r = t.dispatch(51, etl.TL_IDENTIFIER, _s('retired-1'))
        self.assertTrue(delta_r.disconnected)
        self.assertEqual(delta_r.reason, 'identifier_reused')
        self.assertEqual(snap_r.health.state, p.EvidenceState.DISCONNECTED)

        # Bounded ring evicts oldest retired IDs without growing unboundedly.
        t2, _s2, _c2 = self._tracker()
        t2.bind_manager(2, 10, 1)
        for i in range(etl.MAX_RETIRED_IDENTIFIERS + 20):
            t2._retire_identifier(f'r-{i}')
        self.assertEqual(len(t2._retired_idents), etl.MAX_RETIRED_IDENTIFIERS)
        self.assertNotIn('r-0', t2._retired_idents)
        self.assertIn(f'r-{etl.MAX_RETIRED_IDENTIFIERS + 19}', t2._retired_idents)

    def test_null_object_id_rejected(self):
        t, _sent, _clock = self._tracker()
        t.bind_manager(2, 10, 1)
        snap, delta = t.dispatch(t.manager_id, etl.LIST_TOPLEVEL, _u(0))
        self.assertTrue(delta.disconnected)
        self.assertEqual(delta.reason, 'invalid_object_id')
        ws = ew.ExtWorkspaceTracker(lambda *a: True, lambda: 10)
        ws.bind_manager(2, 10, 1)
        ws_snap, ws_delta = ws.dispatch(ws.manager_id, ew.WS_MGR_WORKSPACE, _u(0))
        self.assertTrue(ws_delta.disconnected)
        self.assertEqual(ws_delta.reason, 'invalid_object_id')

    def test_malformed_truncated_and_invalid_identifier_fail_closed(self):
        for event_fn in (
            lambda t: t.dispatch(t.manager_id, etl.LIST_TOPLEVEL, b'\x01'),
            lambda t: (t.dispatch(t.manager_id, etl.LIST_TOPLEVEL, _u(60)),
                       t.dispatch(60, etl.TL_TITLE, struct.pack('<I', 10) + b'ab'))[-1],
            lambda t: (t.dispatch(t.manager_id, etl.LIST_TOPLEVEL, _u(61)),
                       t.dispatch(61, etl.TL_IDENTIFIER, _s('x' * 33)))[-1],
            lambda t: (t.dispatch(t.manager_id, etl.LIST_TOPLEVEL, _u(62)),
                       t.dispatch(62, etl.TL_IDENTIFIER, _s('')))[-1],
            lambda t: (t.dispatch(t.manager_id, etl.LIST_TOPLEVEL, _u(63)),
                       t.dispatch(63, etl.TL_IDENTIFIER, _s('bad\x01id')))[-1],
            lambda t: (t.dispatch(t.manager_id, etl.LIST_TOPLEVEL, _u(64)),
                       t.dispatch(64, etl.TL_IDENTIFIER, _s('one')),
                       t.dispatch(64, etl.TL_IDENTIFIER, _s('two')))[-1],
        ):
            t, _sent, _clock = self._tracker()
            t.bind_manager(2, 10, 1)
            snap, delta = event_fn(t)
            self.assertTrue(delta.disconnected)
            self.assertEqual(snap.health.state, p.EvidenceState.DISCONNECTED)


class ProtocolCombinationTests(unittest.TestCase):
    def _bridge(self):
        b = wb.WaylandBridge()
        b._send = Mock(return_value=True)
        return b

    def test_wlr_only_list_only_both_neither_and_workspace_combos(self):
        # Neither
        b0 = self._bridge()
        try:
            self.assertEqual(b0.capabilities()['capabilitySet'], [])
            self.assertFalse(b0.capabilities()['windowManagement'])
        finally:
            b0.stop()

        # List-only (+ workspace topology): enumeration without window controls!
        b1 = self._bridge()
        try:
            b1._on_global(b1._pack_uint(1) + b1._pack_string(wb.EXT_TOPLEVEL_LIST_IFACE) + b1._pack_uint(1))
            b1._on_global(b1._pack_uint(2) + b1._pack_string(wb.EXT_WORKSPACE_IFACE) + b1._pack_uint(1))
            list_id = b1._ext_list.manager_id
            ws_id = b1._ext_ws.manager_id
            b1._dispatch(list_id, etl.LIST_TOPLEVEL, _u(80))
            b1._dispatch(80, etl.TL_IDENTIFIER, _s('tl-1'))
            b1._dispatch(80, etl.TL_APP_ID, _s('org.demo.Term'))
            b1._dispatch(80, etl.TL_DONE, b'')
            synced = b1._ext_list.mark_synced()
            b1._enqueue('toplevel_list', synced)
            b1._dispatch(ws_id, ew.WS_MGR_DONE, b'')
            b1.drain()
            caps = b1.capabilities()
            self.assertFalse(caps['wlrToplevels'])
            self.assertFalse(caps['windowManagement'])
            self.assertTrue(caps['toplevelList'])
            self.assertTrue(caps['workspaceTopology'])
            self.assertEqual(
                set(caps['capabilitySet']),
                {'window_enumeration', 'toplevel_list', 'workspace_topology',
                 'workspace_events', 'connection_health'},
            )
            snap = b1.evidence_snapshot()
            self.assertEqual(snap.provider.name, 'ext-foreign-toplevel-list')
            self.assertEqual(len(snap.windows), 1)
            self.assertEqual(snap.active_window.state, p.EvidenceState.UNSUPPORTED)
            self.assertEqual(snap.window_management.state, p.EvidenceState.UNSUPPORTED)
            self.assertFalse(p.dispatch_permission(snap).allowed)
        finally:
            b1.stop()

        # Both wlr + ext-list + ext-workspace: losing wlr MUST NOT kill ext-list or ext-ws!
        b2 = self._bridge()
        try:
            b2._on_global(b2._pack_uint(1) + b2._pack_string(wb.MANAGER_IFACE) + b2._pack_uint(2))
            b2._on_global(b2._pack_uint(2) + b2._pack_string(wb.EXT_TOPLEVEL_LIST_IFACE) + b2._pack_uint(1))
            b2._on_global(b2._pack_uint(3) + b2._pack_string(wb.EXT_WORKSPACE_IFACE) + b2._pack_uint(1))
            b2._health_state = p.EvidenceState.KNOWN
            b2._dispatch(b2._ext_list.manager_id, etl.LIST_TOPLEVEL, _u(90))
            b2._dispatch(90, etl.TL_APP_ID, _s('org.demo.App'))
            b2._dispatch(90, etl.TL_DONE, b'')
            b2._enqueue('toplevel_list', b2._ext_list.mark_synced())
            b2._dispatch(b2._ext_ws.manager_id, ew.WS_MGR_DONE, b'')
            b2.drain()
            self.assertTrue(b2.capabilities()['wlrToplevels'])
            self.assertTrue(b2.capabilities()['toplevelList'])
            self.assertTrue(b2.capabilities()['workspaceTopology'])

            # Lose wlr manager via global_remove -> ext-list and ext-ws stay KNOWN!
            b2._on_global_remove(_u(1))
            b2.drain()
            caps = b2.capabilities()
            self.assertFalse(caps['wlrToplevels'])
            self.assertFalse(caps['windowManagement'])
            self.assertTrue(caps['toplevelList'])
            self.assertTrue(caps['workspaceTopology'])
            self.assertEqual(caps['health'], 'disconnected')
            self.assertEqual(caps['toplevelListHealth'], 'known')
            self.assertEqual(caps['workspaceTopologyHealth'], 'known')
            # Separate snapshots: wlr loss does not fabricate correlation.
            self.assertEqual(len(b2.toplevel_list().toplevels), 1)
        finally:
            b2.stop()

    def test_ext_list_registry_removal_does_not_disconnect_wlr_or_workspace(self):
        b = self._bridge()
        try:
            b._on_global(b._pack_uint(1) + b._pack_string(wb.MANAGER_IFACE) + b._pack_uint(2))
            b._on_global(b._pack_uint(2) + b._pack_string(wb.EXT_TOPLEVEL_LIST_IFACE) + b._pack_uint(1))
            b._on_global(b._pack_uint(3) + b._pack_string(wb.EXT_WORKSPACE_IFACE) + b._pack_uint(1))
            b._health_state = p.EvidenceState.KNOWN
            b._dispatch(b._ext_ws.manager_id, ew.WS_MGR_DONE, b'')
            b._dispatch(b._ext_list.manager_id, etl.LIST_TOPLEVEL, _u(91))
            b._dispatch(91, etl.TL_DONE, b'')
            b._enqueue('toplevel_list', b._ext_list.mark_synced())
            b.drain()
            b._on_global_remove(_u(2))
            b.drain()
            caps = b.capabilities()
            self.assertTrue(caps['wlrToplevels'])
            self.assertTrue(caps['workspaceTopology'])
            self.assertFalse(caps['toplevelList'])
            self.assertEqual(caps['toplevelListHealth'], 'disconnected')
        finally:
            b.stop()

    def test_simultaneous_workspace_and_toplevel_updates_stay_separate(self):
        b = self._bridge()
        try:
            b._on_global(b._pack_uint(1) + b._pack_string(wb.MANAGER_IFACE) + b._pack_uint(2))
            b._on_global(b._pack_uint(2) + b._pack_string(wb.EXT_TOPLEVEL_LIST_IFACE) + b._pack_uint(1))
            b._on_global(b._pack_uint(3) + b._pack_string(wb.EXT_WORKSPACE_IFACE) + b._pack_uint(1))
            b._health_state = p.EvidenceState.KNOWN
            b._dispatch(b._ext_list.manager_id, etl.LIST_TOPLEVEL, _u(95))
            b._dispatch(95, etl.TL_APP_ID, _s('same.app'))
            b._dispatch(95, etl.TL_TITLE, _s('same title'))
            b._dispatch(95, etl.TL_DONE, b'')
            b._dispatch(b.manager_id, wb.MGR_TOPLEVEL, _u(96))
            b._dispatch(96, wb.H_APP_ID, _s('same.app'))
            b._dispatch(96, wb.H_TITLE, _s('same title'))
            b._dispatch(96, wb.H_STATE, struct.pack('<II', 4, wb.STATE_ACTIVATED))
            b._dispatch(96, wb.H_DONE, b'')
            b._dispatch(b._ext_ws.manager_id, ew.WS_MGR_DONE, b'')
            b.drain()
            # Handles remain strictly separate despite matching app_id and title.
            wlr_life = b.evidence_snapshot().active_window.lifetime
            list_life = b.toplevel_list().toplevels[0].lifetime
            self.assertNotEqual(wlr_life.provider, list_life.provider)
            self.assertFalse(wlr_life.matches(list_life))
        finally:
            b.stop()

    def test_handshake_preserves_buffered_messages_and_partial_frames(self):
        def frame(oid, op, payload=b''):
            return struct.pack('<II', oid, ((len(payload) + 8) << 16) | op) + payload

        b = wb.WaylandBridge()
        try:
            # Build a fake handshake response containing:
            #   1. wl_registry(2).global(name=1, wlr v2) -> binds manager as oid=4
            #   2. wl_callback(3).done
            #   3. Trailing wlr manager(4).toplevel(new_id=50)
            #   4. Split partial frame: first 6 bytes of toplevel(50).title("Hi")
            reg_global = frame(
                2, 0, _u(1) + _s(wb.MANAGER_IFACE) + _u(2))
            cb_done = frame(3, 0, _u(0))
            tl_new = frame(4, wb.MGR_TOPLEVEL, _u(50))
            tl_title = frame(50, wb.H_TITLE, _s('Hi'))
            part1, part2 = tl_title[:6], tl_title[6:]
            tl_done = frame(50, wb.H_DONE)

            fake_sock = Mock()
            fake_sock.recv.side_effect = [reg_global + cb_done + tl_new + part1]
            b._sock = fake_sock
            b._handshake()
            self.assertEqual(b.manager_id, 4)
            self.assertEqual(len(b._initial_messages), 1)
            self.assertEqual(b._initial_buf, part1)

            # _read_loop() must replay the buffered message AND reassemble part1+part2!
            fake_sock.recv.side_effect = [part2 + tl_done, b'']
            b._running = True
            b._read_loop()
            self.assertIn(50, b.toplevels)
            self.assertEqual(b.toplevels[50].title, 'Hi')
        finally:
            b._running = False
            b.stop()

    def test_unrelated_window_updates_do_not_refresh_focus_timestamp(self):
        b = self._bridge()
        try:
            b._on_global(b._pack_uint(1) + b._pack_string(wb.MANAGER_IFACE) + b._pack_uint(2))
            b._health_state = p.EvidenceState.KNOWN
            b._dispatch(b.manager_id, wb.MGR_TOPLEVEL, _u(50))
            b._dispatch(50, wb.H_APP_ID, _s('focused.app'))
            b._dispatch(50, wb.H_STATE, struct.pack('<II', 4, wb.STATE_ACTIVATED))
            b._dispatch(50, wb.H_DONE, b'')
            snap1 = b.evidence_snapshot()
            act_ts1 = snap1.active_window.timestamp
            act_rev1 = snap1.active_window.revision

            # Unrelated background window churns title/done.
            b._dispatch(b.manager_id, wb.MGR_TOPLEVEL, _u(51))
            b._dispatch(51, wb.H_APP_ID, _s('background.app'))
            b._dispatch(51, wb.H_TITLE, _s('tick 1'))
            b._dispatch(51, wb.H_DONE, b'')
            snap2 = b.evidence_snapshot()
            self.assertEqual(snap2.active_window.timestamp, act_ts1)
            self.assertEqual(snap2.active_window.revision, act_rev1)
            self.assertGreater(snap2.health.revision, act_rev1)
            # Only the latest committed snapshot has a live attestation.
            self.assertFalse(p.dispatch_permission(snap1, now=act_ts1 + 1).allowed)
            for op in (p.OperationKind.KEYBOARD_SHORTCUT, p.OperationKind.ACCESSIBILITY_ACTION,
                       p.OperationKind.GTK_ACTION, p.OperationKind.NATIVE_DBUSMENU,
                       p.OperationKind.WINDOW_MANAGEMENT):
                self.assertTrue(p.authorize_operation(
                    op, snap2, expected_lifetime=snap1.active_window.lifetime,
                    now=act_ts1 + 600, max_age=5).allowed)
            b._dispatch(50, wb.H_CLOSED, b'')
            self.assertFalse(p.dispatch_permission(snap2, now=act_ts1 + 1).allowed)
        finally:
            b.stop()


if __name__ == '__main__':
    unittest.main()
