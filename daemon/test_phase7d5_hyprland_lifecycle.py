"""Regression tests for Phase 7D.5 Hyprland mapping lifecycle correctness."""
import struct
import unittest

import hyprland_mapping as hm
import providers as p


class Phase7D5HyprlandLifecycleTests(unittest.TestCase):
    def _make(self, t=100.0, timeout=5.0):
        sent = []
        nid = {'v': 10}
        now = {'t': t}

        def alloc():
            nid['v'] += 1
            return nid['v']

        tr = hm.HyprlandToplevelMappingTracker(
            lambda oid, op, pl=b'': sent.append((oid, op, pl)) or True,
            alloc,
            clock=lambda: now['t'],
            mapping_timeout=timeout,
        )
        return tr, sent, now

    def test_pending_request_deadline_and_late_response_ignored(self):
        tr, sent, now = self._make(t=10.0, timeout=5.0)
        tr.bind_manager(2, 19, 1)
        life = p.ObjectLifetime('wlr-foreign-toplevel', 1, 50, 1)
        sent.clear()
        self.assertTrue(tr.request_for_wlr(50, life))
        hid = struct.unpack('<II', sent[0][2])[0]
        self.assertEqual(tr.next_deadline(), 15.0)

        now['t'] = 14.9
        self.assertEqual(tr.expire_pending(), 0)
        now['t'] = 15.0
        sent.clear()
        self.assertEqual(tr.expire_pending(), 1)
        self.assertIn((hid, hm.HYPR_HANDLE_REQ_DESTROY, b''), sent)
        self.assertEqual(tr.snapshot().pending_count, 0)

        # Late response after expiry must be dropped without creating a mapping.
        self.assertIsNone(tr.dispatch(hid, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', 1, 2)))
        self.assertEqual(tr.snapshot().mappings, ())

    def test_long_lived_mapping_valid_at_15_30_60_120_300_seconds(self):
        tr, sent, now = self._make(t=100.0)
        tr.bind_manager(2, 19, 1)
        life = p.ObjectLifetime('wlr-foreign-toplevel', 1, 50, 1)
        sent.clear()
        tr.request_for_wlr(50, life)
        hid = struct.unpack('<II', sent[0][2])[0]
        rec = tr.dispatch(hid, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', 0x55, 0x77))
        self.assertEqual(rec.timestamp, 100.0)

        def live(ep, rev):
            return tr.bound and tr.epoch == ep and tr.snapshot().revision == rev

        snap = tr.snapshot(live_revision=live)
        clients = [{'address': '0x5500000077', 'class': 'kitty', 'pid': 1234, 'workspace': {'id': 1}}]
        for age in (15, 30, 60, 120, 300):
            assocs = p.hyprland_window_associations(snap, clients, adapter_epoch=1, now=100.0 + age)
            self.assertEqual(len(assocs), 1, f'long-lived mapping expired at {age}s')
            self.assertEqual(assocs[0].timestamp, 100.0)  # original timestamp never rewritten

        # Detached snapshot without live_revision still expires strictly after max_age.
        detached = tr.snapshot()
        self.assertEqual(p.hyprland_window_associations(detached, clients, adapter_epoch=1, now=115.0), ())

    def test_conflict_stays_unusable_until_all_claimants_retire_then_allows_reuse(self):
        tr, sent, now = self._make()
        tr.bind_manager(2, 19, 1)
        l1 = p.ObjectLifetime('wlr-foreign-toplevel', 1, 50, 1)
        l2 = p.ObjectLifetime('wlr-foreign-toplevel', 1, 51, 2)
        l3 = p.ObjectLifetime('wlr-foreign-toplevel', 1, 52, 3)

        sent.clear()
        tr.request_for_wlr(50, l1)
        h1 = struct.unpack('<II', sent[0][2])[0]
        sent.clear()
        tr.request_for_wlr(51, l2)
        h2 = struct.unpack('<II', sent[0][2])[0]
        tr.dispatch(h1, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', 0x1, 0x99))
        self.assertIsNone(tr.dispatch(h2, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', 0x1, 0x99)))
        self.assertEqual(tr.snapshot().conflicted_count, 1)

        # Even retiring just one claimant keeps the address blocked.
        tr.retire_handle(l1)
        self.assertEqual(tr.snapshot().conflicted_count, 1)
        sent.clear()
        tr.request_for_wlr(52, l3)
        h3 = struct.unpack('<II', sent[0][2])[0]
        self.assertIsNone(tr.dispatch(h3, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', 0x1, 0x99)))

        # Once ALL conflicting claimants retire, clean address reuse succeeds.
        tr.retire_handle(l2)
        tr.retire_handle(l3)
        self.assertEqual(tr.snapshot().conflicted_count, 0)
        l4 = p.ObjectLifetime('wlr-foreign-toplevel', 1, 53, 4)
        sent.clear()
        tr.request_for_wlr(53, l4)
        h4 = struct.unpack('<II', sent[0][2])[0]
        rec = tr.dispatch(h4, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', 0x1, 0x99))
        self.assertIsNotNone(rec)
        self.assertTrue(rec.protocol_lifetime.matches(l4))


if __name__ == '__main__':
    unittest.main()
