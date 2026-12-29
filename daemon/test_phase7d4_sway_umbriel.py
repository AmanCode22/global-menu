"""Regression tests for Phase 7D.4 Sway and Umbriel IPC evidence boundaries."""
import unittest

import providers as p


def _tl_snapshot(entries, *, epoch=1, rev=1, ts=100.0, initial_complete=True,
                 connected=True, state=p.EvidenceState.KNOWN):
    prov = p.ProviderId('ext-foreign-toplevel-list', 'wayland-protocol', 1)
    health = p.ConnectionHealth(prov, epoch, rev, connected, state, ts, '')
    return p.ToplevelListSnapshot(
        provider=prov, epoch=epoch, revision=rev, timestamp=ts,
        health=health, toplevels=tuple(entries),
        initial_complete=initial_complete,
    )


def _tl_entry(handle, gen, ident, app_id='org.test.App', title='Dup'):
    prov = p.ProviderId('ext-foreign-toplevel-list', 'wayland-protocol', 1)
    life = p.ObjectLifetime('ext-foreign-toplevel-list', 1, handle, gen)
    return p.ToplevelListEntry(lifetime=life, provider=prov, identifier=ident,
                               app_id=app_id, title=title, timestamp=100.0)


class Phase7D4SwayAndUmbrielTests(unittest.TestCase):
    def test_sway_exact_foreign_toplevel_identifier_join(self):
        e1 = _tl_entry(1, 1, 'ident-a', app_id='foot', title='Same')
        e2 = _tl_entry(2, 2, 'ident-b', app_id='foot', title='Same')
        e_ambig = _tl_entry(3, 3, 'ident-dup', app_id='foot', title='Same')
        e_contra = _tl_entry(4, 4, 'ident-contra', app_id='foot', title='Same')
        tree = {
            'type': 'root',
            'nodes': [{
                'type': 'output',
                'nodes': [{
                    'type': 'workspace',
                    'nodes': [
                        {'type': 'con', 'id': 11, 'app_id': 'foot', 'name': 'Same', 'pid': 401,
                         'foreign_toplevel_identifier': 'ident-b'},
                        {'type': 'con', 'id': 12, 'app_id': 'foot', 'name': 'Same', 'pid': 402,
                         'foreign_toplevel_identifier': 'ident-a'},
                        {'type': 'con', 'id': 13, 'app_id': 'foot', 'name': 'Same', 'pid': 403,
                         'foreign_toplevel_identifier': 'ident-dup'},
                        {'type': 'con', 'id': 14, 'app_id': 'foot', 'name': 'Same', 'pid': 404,
                         'foreign_toplevel_identifier': 'ident-dup'},
                        {'type': 'con', 'id': 15, 'app_id': 'alacritty', 'name': 'Same', 'pid': 405,
                         'foreign_toplevel_identifier': 'ident-contra'},
                        {'type': 'con', 'id': 16, 'app_id': 'foot', 'name': 'Same', 'pid': 406,
                         'foreign_toplevel_identifier': None},
                    ],
                    'floating_nodes': [],
                }],
            }],
            'floating_nodes': [],
        }
        snap = _tl_snapshot([e1, e2, e_ambig, e_contra])
        assocs = p.sway_toplevel_associations(snap, tree, adapter_epoch=3, now=100.5)
        self.assertEqual(len(assocs), 2)
        by_ident = {a.identifier: a for a in assocs}
        self.assertEqual(by_ident['ident-a'].adapter_window_id, 12)
        self.assertEqual(by_ident['ident-a'].pid, 402)
        self.assertEqual(by_ident['ident-b'].adapter_window_id, 11)
        self.assertEqual(by_ident['ident-b'].pid, 401)
        self.assertEqual(p.COMPOSITOR_ASSOCIATION_MATRIX['sway']['wlr_to_ext_join'], 'unknown')

        # Stale or incomplete snapshots produce no associations.
        self.assertEqual(
            p.sway_toplevel_associations(_tl_snapshot([e1], initial_complete=False), tree, adapter_epoch=3, now=100.5),
            (),
        )
        self.assertEqual(
            p.sway_toplevel_associations(_tl_snapshot([e1], ts=10.0), tree, adapter_epoch=3, now=100.5),
            (),
        )

    def test_umbriel_never_fabricates_cross_provider_association(self):
        matrix = p.COMPOSITOR_ASSOCIATION_MATRIX['umbriel']
        self.assertFalse(matrix['protocol_identifier'])
        self.assertEqual(matrix['cross_protocol_join'], 'unknown')
        self.assertEqual(matrix['wlr_to_ext_join'], 'unknown')
        self.assertTrue(matrix['ordered_ipc_events'])
        self.assertEqual(matrix['ipc_window_id_format'], 'internal_hex_unmapped')
        self.assertFalse(p.UmbrielAdapter().supports(p.Capability.PROCESS_IDENTITY))

        # Matching app_id, title and order across wlr + Umbriel must stay UNKNOWN.
        prov_wlr = p.ProviderId('wlr-foreign-toplevel', 'wayland-protocol', 3)
        prov_umb = p.ProviderId('umbriel', 'compositor-adapter', 1)
        life = p.ObjectLifetime('wlr-foreign-toplevel', 1, 5, 1)
        proto = p.EvidenceSnapshot(
            provider=prov_wlr, epoch=1, revision=1, timestamp=100.0, seat=None, serial=None,
            capabilities=frozenset({p.Capability.ACTIVE_WINDOW, p.Capability.WINDOW_ENUMERATION}),
            health=p.ConnectionHealth(prov_wlr, 1, 1, True, p.EvidenceState.KNOWN, 100.0),
            active_window=p.ActiveWindowEvidence(
                p.EvidenceState.KNOWN, prov_wlr, 1, 1, 100.0,
                lifetime=life, app_id='org.test.App', title='Exact Match',
            ),
            process_identity=p.ProcessIdentityEvidence(p.EvidenceState.UNSUPPORTED, prov_wlr, 1, 1, 100.0),
            workspace_occupancy=p.WorkspaceOccupancyEvidence(p.EvidenceState.UNSUPPORTED, prov_wlr, 1, 1, 100.0),
            output_placement=p.OutputPlacementEvidence(p.EvidenceState.UNSUPPORTED, prov_wlr, 1, 1, 100.0),
            window_management=p.WindowManagementEvidence(p.EvidenceState.UNSUPPORTED, prov_wlr, 1, 1, 100.0),
            source_health=((prov_wlr.name, 1, p.ConnectionHealth(prov_wlr, 1, 1, True, p.EvidenceState.KNOWN, 100.0)),),
        )
        adap = p.EvidenceSnapshot(
            provider=prov_umb, epoch=1, revision=1, timestamp=100.0, seat=None, serial=None,
            capabilities=frozenset({p.Capability.PROCESS_IDENTITY}),
            health=p.ConnectionHealth(prov_umb, 1, 1, True, p.EvidenceState.KNOWN, 100.0),
            active_window=p.ActiveWindowEvidence(p.EvidenceState.UNSUPPORTED, prov_umb, 1, 1, 100.0),
            process_identity=p.ProcessIdentityEvidence(
                p.EvidenceState.KNOWN, prov_umb, 1, 1, 100.0,
                window_id=1, app_id='org.test.App', pid=900, start_time='1234', unique_window=True,
            ),
            workspace_occupancy=p.WorkspaceOccupancyEvidence(p.EvidenceState.UNSUPPORTED, prov_umb, 1, 1, 100.0),
            output_placement=p.OutputPlacementEvidence(p.EvidenceState.UNSUPPORTED, prov_umb, 1, 1, 100.0),
            window_management=p.WindowManagementEvidence(p.EvidenceState.UNSUPPORTED, prov_umb, 1, 1, 100.0),
            source_health=((prov_umb.name, 1, p.ConnectionHealth(prov_umb, 1, 1, True, p.EvidenceState.KNOWN, 100.0)),),
        )
        rec = p.reconcile_evidence(proto, adap, now=100.5)
        self.assertEqual(rec.association_state, p.EvidenceState.UNKNOWN)


if __name__ == '__main__':
    unittest.main()
