"""Production reconciliation tests for Phase 7D.5 Hyprland mapping integration."""
import tempfile
import unittest
from unittest.mock import Mock

from test_daemon import gmd
import hyprland_mapping as hm
import providers as p
import waybridge as wb


class Phase7D5HyprlandProductionTests(unittest.TestCase):
    def _setup(self, *, addr=0x55aa12345678, target_addr=0x55aa12345678,
               connected=True, conflicted=0, proto_ts=100.0, target_ts=100.0):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = gmd.GlobalMenuDaemon(tmp.name, '')
        prov_wlr = p.ProviderId('wlr-foreign-toplevel', 'wayland-protocol', 3)
        life = p.ObjectLifetime('wlr-foreign-toplevel', 1, 60, 1)
        win = wb.Toplevel(60, lifetime=life)
        win.app_id = 'kitty'
        win.title = 'Dup'
        win.activated = True
        d.window = win
        d.target = (target_addr, 'kitty', 4001, '77777')
        d._target_observed_at = target_ts

        rec = hm.HyprlandMappingRecord('wlr', life, addr, 1, proto_ts)
        map_snap = hm.HyprlandMappingSnapshot(
            epoch=1, revision=2, connected=connected,
            state=p.EvidenceState.KNOWN if connected else p.EvidenceState.DISCONNECTED,
            mappings=(rec,) if addr else (),
            conflicted_count=conflicted,
            live_revision=(lambda ep, rev: True) if connected else None,
        )
        health = p.ConnectionHealth(prov_wlr, 1, 1, True, p.EvidenceState.KNOWN, proto_ts)
        proto_snap = p.EvidenceSnapshot(
            provider=prov_wlr, epoch=1, revision=1, timestamp=proto_ts,
            seat=None, serial=None,
            capabilities=frozenset({p.Capability.ACTIVE_WINDOW, p.Capability.WINDOW_ENUMERATION}),
            health=health,
            active_window=p.ActiveWindowEvidence(
                p.EvidenceState.KNOWN, prov_wlr, 1, 1, proto_ts,
                lifetime=life, app_id='kitty', title='Dup',
            ),
            process_identity=p.ProcessIdentityEvidence(p.EvidenceState.UNSUPPORTED, prov_wlr, 1, 1, proto_ts),
            workspace_occupancy=p.WorkspaceOccupancyEvidence(p.EvidenceState.UNSUPPORTED, prov_wlr, 1, 1, proto_ts),
            output_placement=p.OutputPlacementEvidence(p.EvidenceState.UNSUPPORTED, prov_wlr, 1, 1, proto_ts),
            window_management=p.WindowManagementEvidence(p.EvidenceState.UNSUPPORTED, prov_wlr, 1, 1, proto_ts),
            source_health=((prov_wlr.name, 1, health),),
            live_revision=lambda ep, rev: True,
        )
        bridge = Mock()
        bridge.has_toplevels.return_value = True
        bridge.workspace_provider = 'hyprland'
        bridge.evidence_snapshot.return_value = proto_snap
        bridge.hyprland_mappings.return_value = map_snap
        bridge.toplevel_list.return_value = None
        bridge.workspace_topology.return_value = None
        d.wayland = bridge
        return d, life

    def test_exact_64bit_mapping_produces_verified_production_binding(self):
        d, life = self._setup()
        binding = d._hyprland_wlr_binding(now=100.5)
        self.assertIsNotNone(binding)
        self.assertEqual(binding.adapter_window_id, 0x55aa12345678)
        self.assertEqual(binding.method, 'hyprland_toplevel_mapping_v1')
        self.assertTrue(binding.protocol_lifetime.matches(life))
        self.assertTrue(binding.is_trustworthy())

        view = d.reconciled_view(now=100.5)
        self.assertIsNotNone(view.verified_binding)
        self.assertEqual(view.verified_binding.adapter_window_id, 0x55aa12345678)

        # Long-lived mapping stays valid at 15, 30, 60, 120, 300 seconds.
        for age in (15, 30, 60, 120, 300):
            self.assertIsNotNone(d._hyprland_wlr_binding(now=100.0 + age))

    def test_mismatch_conflict_and_disconnect_refuse_binding(self):
        # Mismatched 64-bit address (even with matching app_id & title) refused.
        d_bad, _ = self._setup(addr=0x55aa12345678, target_addr=0x55aa99999999)
        self.assertIsNone(d_bad._hyprland_wlr_binding(now=100.5))

        # Conflicted tracker refused.
        d_conf, _ = self._setup(conflicted=1)
        self.assertIsNone(d_conf._hyprland_wlr_binding(now=100.5))

        # Disconnected mapping manager refused.
        d_disc, _ = self._setup(connected=False)
        self.assertIsNone(d_disc._hyprland_wlr_binding(now=100.5))


if __name__ == '__main__':
    unittest.main()
