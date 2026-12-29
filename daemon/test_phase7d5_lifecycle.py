"""Additional Phase 7D.5 lifecycle, wrap-around, PID reuse and long-lived association tests."""
import struct
import unittest
from unittest.mock import Mock

import ext_workspace as ws
import providers as p
import waybridge as wb


class Phase7D5LifecycleTests(unittest.TestCase):
    def test_alloc_id_skips_live_objects_across_wraparound(self):
        b = wb.WaylandBridge()
        self.addCleanup(b.stop)
        b._registry_id = 2
        b.manager_id = 3
        b.toplevels[4] = wb.Toplevel(4, lifetime=b._lifetimes.register(4))
        b._next_id = 0xfeffffff
        self.assertEqual(b._alloc_id(), 0xfeffffff)
        # Next call wraps to 2, skips 2/3/4, and returns 5.
        self.assertEqual(b._alloc_id(), 5)

    def test_stale_connection_epoch_disconnect_suppressed(self):
        seen = []
        b = wb.WaylandBridge(on_topology=lambda snap, delta: seen.append((snap.epoch, delta.disconnected)))
        self.addCleanup(b.stop)
        b.connection_epoch = 1
        old_disc = b._ext_ws.disconnect('old_conn')
        b._queue.append((1, 'topology', old_disc))
        b._disconnect_events['toplevel_list'] = (1, b._ext_list.disconnect('old_conn'))
        # Advance connection epoch; stale epoch-1 disconnects must NOT fire in epoch 2.
        b.connection_epoch = 2
        b.drain()
        self.assertEqual(seen, [])

    def test_retired_manager_table_bounded_and_never_revives_state(self):
        t = ws.ExtWorkspaceTracker(lambda oid, op, pl=b'': True, iter(range(10, 5000)).__next__)
        first_mgr = None
        for i in range(40):
            self.assertTrue(t.bind_manager(2, 100 + i, 1))
            if first_mgr is None:
                first_mgr = t.manager_id
            t.on_global_remove(100 + i)
        self.assertLessEqual(len(t._retired_managers), ws.MAX_RETIRED_MANAGERS)
        self.assertFalse(t.bound)
        # Evicted old manager still cannot revive state.
        self.assertIsNone(t.dispatch(first_mgr, ws.WS_MGR_DONE, b''))
        self.assertFalse(t.bound)

    def test_multiple_windows_same_pid_distinguished_and_pid_reuse_rejected(self):
        prov = p.ProviderId('ext-foreign-toplevel-list', 'wayland-protocol', 1)
        l1 = p.ObjectLifetime('ext-foreign-toplevel-list', 1, 10, 1)
        l2 = p.ObjectLifetime('ext-foreign-toplevel-list', 1, 11, 2)
        snap = p.ToplevelListSnapshot(
            provider=prov, epoch=1, revision=1, timestamp=100.0,
            health=p.ConnectionHealth(prov, 1, 1, True, p.EvidenceState.KNOWN, 100.0),
            toplevels=(
                p.ToplevelListEntry(l1, prov, '2', 'org.test.Multi', 'Win', 100.0),
                p.ToplevelListEntry(l2, prov, '3', 'org.test.Multi', 'Win', 100.0),
            ),
            initial_complete=True,
            live_revision=lambda ep, rev: True,
        )
        # Same PID 7000 owning two distinct windows.
        wins = [
            {'id': 2, 'app_id': 'org.test.Multi', 'title': 'Win', 'pid': 7000},
            {'id': 3, 'app_id': 'org.test.Multi', 'title': 'Win', 'pid': 7000},
        ]
        for age in (15, 30, 60, 120, 300):
            assocs = p.niri_toplevel_associations(snap, wins, adapter_epoch=1, now=100.0 + age)
            self.assertEqual({a.adapter_window_id for a in assocs}, {2, 3})
            self.assertEqual({a.pid for a in assocs}, {7000})

        # PID reuse detection: mismatched start_time fails _binding_matches().
        b_old = assocs[0].to_identity_binding('11111')
        pid_ev_reused = p.ProcessIdentityEvidence(
            p.EvidenceState.KNOWN, p.ProviderId('niri', 'compositor-adapter', 1),
            1, 1, 100.0, window_id=2, app_id='org.test.Multi', pid=7000, start_time='22222',
        )
        act_ev = p.ActiveWindowEvidence(
            p.EvidenceState.KNOWN, prov, 1, 1, 100.0, lifetime=l1, app_id='org.test.Multi',
        )
        self.assertFalse(p._binding_matches(b_old, act_ev, pid_ev_reused))

    def test_aba_focus_transition_invalidates_prior_pin(self):
        b = wb.WaylandBridge()
        self.addCleanup(b.stop)
        l_a = b._lifetimes.register(10)
        l_b = b._lifetimes.register(11)
        win_a = wb.Toplevel(10, lifetime=l_a)
        win_a.app_id = 'org.test.A'
        win_a.activated = True
        win_b = wb.Toplevel(11, lifetime=l_b)
        win_b.app_id = 'org.test.B'
        win_b.activated = True
        b.toplevels = {10: win_a, 11: win_b}
        b.focused_wid = 10
        old_pin = b.toplevels[10]
        # A -> B -> A must renew A's lifetime so old_pin never matches again.
        b._maybe_focus(win_b)
        b._maybe_focus(win_a)
        self.assertFalse(old_pin.lifetime.matches(b.toplevels[10].lifetime))


if __name__ == '__main__':
    unittest.main()
