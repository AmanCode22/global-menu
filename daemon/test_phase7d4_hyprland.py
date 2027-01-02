"""Wire-level regression tests for Phase 7D.4 Hyprland hyprland-toplevel-mapping-v1."""
import struct
import unittest

import hyprland_mapping as hm
import providers as p
import waybridge as wb


def _pack_str(s):
    raw = s.encode('utf-8') + b'\x00'
    return struct.pack('<I', len(raw)) + raw + b'\x00' * ((-len(raw)) % 4)


class Phase7D4HyprlandMappingTests(unittest.TestCase):
    def _make_tracker(self, clock_val=100.0):
        sent = []
        nid = {'v': 10}
        now = {'t': clock_val}

        def alloc():
            nid['v'] += 1
            return nid['v']

        t = hm.HyprlandToplevelMappingTracker(
            lambda oid, op, pl=b'': sent.append((oid, op, pl)) or True,
            alloc,
            clock=lambda: now['t'],
        )
        return t, sent, now

    def test_opcodes_64bit_address_and_transitive_ext_wlr_join(self):
        t, sent, _now = self._make_tracker()
        self.assertTrue(t.bind_manager(2, 19, 1))
        mgr = t.manager_id
        self.assertEqual(sent[0][0], 2)
        self.assertEqual(sent[0][1], 0)

        ext_life = p.ObjectLifetime('ext-foreign-toplevel-list', 1, 50, 1)
        wlr_life = p.ObjectLifetime('wlr-foreign-toplevel', 1, 60, 1)

        sent.clear()
        self.assertTrue(t.request_for_ext(50, ext_life))
        self.assertTrue(t.request_for_wlr(60, wlr_life))
        self.assertEqual(sent[0][0], mgr)
        self.assertEqual(sent[0][1], hm.HYPR_MGR_REQ_GET_EXT)
        h_ext, target_ext = struct.unpack('<II', sent[0][2])
        self.assertEqual(target_ext, 50)
        self.assertEqual(sent[1][0], mgr)
        self.assertEqual(sent[1][1], hm.HYPR_MGR_REQ_GET_WLR)
        h_wlr, target_wlr = struct.unpack('<II', sent[1][2])
        self.assertEqual(target_wlr, 60)

        # Resolve both handles to the same 64-bit Hyprland window address.
        hi, lo = 0x55aa, 0x12345678
        expected_addr = (hi << 32) | lo
        sent.clear()
        r_ext = t.dispatch(h_ext, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', hi, lo))
        r_wlr = t.dispatch(h_wlr, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', hi, lo))
        self.assertEqual(r_ext.address, expected_addr)
        self.assertEqual(r_ext.address_hex, '0x55aa12345678')
        self.assertEqual(r_wlr.address, expected_addr)
        # Both mapping handles must be destroyed immediately after resolution.
        self.assertIn((h_ext, hm.HYPR_HANDLE_REQ_DESTROY, b''), sent)
        self.assertIn((h_wlr, hm.HYPR_HANDLE_REQ_DESTROY, b''), sent)

        # Transitive exact ext <-> wlr join succeeds ONLY for matching live address.
        self.assertTrue(t.wlr_for_ext(ext_life).matches(wlr_life))
        self.assertTrue(t.ext_for_wlr(wlr_life).matches(ext_life))

        # IPC join with duplicate classes/titles stays exact by 64-bit address.
        clients = [
            {'address': '0x55aa12345678', 'class': 'kitty', 'title': 'Same', 'pid': 3001, 'workspace': {'id': 2}},
            {'address': '0x55aa87654321', 'class': 'kitty', 'title': 'Same', 'pid': 3002, 'workspace': {'id': 2}},
        ]
        assocs = p.hyprland_window_associations(t.snapshot(), clients, adapter_epoch=7, now=100.5)
        self.assertEqual(len(assocs), 2)
        self.assertTrue(all(a.pid == 3001 and a.adapter_window_id == expected_addr for a in assocs))
        binding = assocs[0].to_identity_binding('55555')
        self.assertIsNotNone(binding)
        self.assertEqual(binding.method, 'hyprland_toplevel_mapping_v1')
        self.assertTrue(binding.is_trustworthy())

    def test_failed_event_retirement_conflicting_address_and_global_remove(self):
        t, sent, _now = self._make_tracker()
        t.bind_manager(2, 19, 1)
        mgr = t.manager_id

        life1 = p.ObjectLifetime('wlr-foreign-toplevel', 1, 70, 1)
        life2 = p.ObjectLifetime('wlr-foreign-toplevel', 1, 71, 2)
        sent.clear()
        t.request_for_wlr(70, life1)
        h1 = struct.unpack('<II', sent[0][2])[0]
        sent.clear()
        self.assertIsNone(t.dispatch(h1, hm.HYPR_HANDLE_FAILED, b''))
        self.assertIn((h1, hm.HYPR_HANDLE_REQ_DESTROY, b''), sent)

        # Conflicting live handles claiming the same address fail closed.
        sent.clear()
        t.request_for_wlr(70, life1)
        h2 = struct.unpack('<II', sent[0][2])[0]
        sent.clear()
        t.request_for_wlr(71, life2)
        h3 = struct.unpack('<II', sent[0][2])[0]
        self.assertIsNotNone(t.dispatch(h2, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', 0x1, 0x22)))
        self.assertIsNone(t.dispatch(h3, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', 0x1, 0x22)))
        self.assertIsNone(t.mapping_for('wlr', life1))
        self.assertIsNone(t.mapping_for('wlr', life2))

        # Pending lookup cancelled & destroyed on handle retirement; global_remove destroys manager.
        sent.clear()
        t.request_for_wlr(70, life1)
        h4 = struct.unpack('<II', sent[0][2])[0]
        sent.clear()
        self.assertTrue(t.retire_handle(life1))
        self.assertIn((h4, hm.HYPR_HANDLE_REQ_DESTROY, b''), sent)
        self.assertTrue(t.dispatch_retired(h4, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', 0x1, 0x99)))
        self.assertIsNone(t.mapping_for('wlr', life1))

        sent.clear()
        self.assertIsNotNone(t.on_global_remove(19))
        self.assertIn((mgr, hm.HYPR_MGR_REQ_DESTROY, b''), sent)
        self.assertFalse(t.bound)
        self.assertFalse(t.snapshot().connected)

    def test_malformed_event_and_waybridge_handle_reuse(self):
        t, sent, _now = self._make_tracker()
        t.bind_manager(2, 19, 1)
        life = p.ObjectLifetime('ext-foreign-toplevel-list', 1, 80, 1)
        sent.clear()
        t.request_for_ext(80, life)
        h = struct.unpack('<II', sent[0][2])[0]
        # Truncated window_address event disconnects and destroys manager cleanly.
        self.assertIsNone(t.dispatch(h, hm.HYPR_HANDLE_WINDOW_ADDRESS, b'\x01\x02'))
        self.assertFalse(t.bound)

        # WayBridge integration: absent manager sends no requests; present manager tracks & retires.
        b = wb.WaylandBridge()
        self.addCleanup(b.stop)
        sent_b = []
        b._send = lambda oid, op, pl=b'': sent_b.append((oid, op, pl)) or True
        b._registry_id = 2
        b._on_global(struct.pack('<I', 19) + _pack_str(hm.HYPR_MAP_MANAGER_IFACE) + struct.pack('<I', 1))
        self.assertTrue(b.capabilities()['hyprlandToplevelMapping'])
        b.manager_id = 5
        b._dispatch(5, wb.MGR_TOPLEVEL, struct.pack('<I', 90))
        self.assertTrue(any(op == hm.HYPR_MGR_REQ_GET_WLR for _, op, _ in sent_b))
        map_h = next(struct.unpack('<II', pl)[0] for _, op, pl in sent_b if op == hm.HYPR_MGR_REQ_GET_WLR)
        b._dispatch(map_h, hm.HYPR_HANDLE_WINDOW_ADDRESS, struct.pack('<II', 0x2, 0x33))
        self.assertEqual(len(b.hyprland_mappings().mappings), 1)
        # Reusing wlr handle 90 immediately retires the old mapping and requests a fresh one.
        sent_b.clear()
        b._dispatch(5, wb.MGR_TOPLEVEL, struct.pack('<I', 90))
        self.assertEqual(len(b.hyprland_mappings().mappings), 0)
        self.assertTrue(any(op == hm.HYPR_MGR_REQ_GET_WLR for _, op, _ in sent_b))


if __name__ == '__main__':
    unittest.main()
