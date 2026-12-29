"""Production integration tests for Phase 7D.5 Sway identifier associations."""
import tempfile
import unittest
from unittest.mock import Mock

from test_daemon import gmd
import ext_toplevel_list as tl
import providers as p


class Phase7D5SwayProductionTests(unittest.TestCase):
    def test_sway_associations_flow_into_reconciled_view_and_clear_on_disconnect(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d._ready = True
            d._workspace_epoch = 2
            d.target = (12, 'foot', 402, '88888')
            prov = p.ProviderId('ext-foreign-toplevel-list', 'wayland-protocol', 1)
            life1 = p.ObjectLifetime('ext-foreign-toplevel-list', 1, 1, 1)
            life2 = p.ObjectLifetime('ext-foreign-toplevel-list', 1, 2, 2)
            snap = p.ToplevelListSnapshot(
                provider=prov, epoch=1, revision=1, timestamp=100.0,
                health=p.ConnectionHealth(prov, 1, 1, True, p.EvidenceState.KNOWN, 100.0),
                toplevels=(
                    p.ToplevelListEntry(life1, prov, 'id-a', 'foot', 'Dup', 100.0),
                    p.ToplevelListEntry(life2, prov, 'id-b', 'foot', 'Dup', 100.0),
                ),
                initial_complete=True,
                live_revision=lambda ep, rev: True,
            )
            bridge = Mock()
            bridge.toplevel_list.return_value = snap
            bridge.workspace_topology.return_value = None
            bridge.evidence_snapshot.return_value = p.EvidenceSnapshot.unknown(timestamp=100.0)
            bridge.has_toplevels.return_value = False
            bridge.workspace_provider = 'sway'
            bridge.hyprland_mappings.return_value = None
            d.wayland = bridge

            tree = {'type': 'root', 'nodes': [
                {'type': 'con', 'id': 11, 'app_id': 'foot', 'name': 'Dup', 'pid': 401,
                 'foreign_toplevel_identifier': 'id-b'},
                {'type': 'con', 'id': 12, 'app_id': 'foot', 'name': 'Dup', 'pid': 402,
                 'foreign_toplevel_identifier': 'id-a'},
            ], 'floating_nodes': []}

            assocs = d._refresh_sway_associations(tree, now=100.5)
            self.assertEqual(len(assocs), 2)
            view = d.reconciled_view(now=120.0)
            self.assertEqual(len(view.toplevel_associations), 2)
            self.assertIsNotNone(view.verified_binding)
            self.assertEqual(view.verified_binding.adapter_window_id, 12)
            self.assertEqual(view.verified_binding.pid, 402)
            self.assertEqual(view.verified_binding.method, 'ext_foreign_toplevel_identifier')
            # WLR-to-ext remains explicitly UNKNOWN on Sway.
            self.assertEqual(view.association_state, p.EvidenceState.UNKNOWN)

            # ext_list disconnect immediately clears Sway associations.
            d._on_toplevel_list(snap, tl.ToplevelListDelta(changed=True, removed=True, disconnected=True))
            self.assertEqual(d._sway_associations, ())
            self.assertIsNone(d._sway_ext_binding())


if __name__ == '__main__':
    unittest.main()
