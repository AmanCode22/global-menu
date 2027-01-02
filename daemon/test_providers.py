"""Regression tests for Phase 7C.1 unified provider architecture."""
from dataclasses import FrozenInstanceError
import json
import os
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from test_daemon import gmd
import compatibility as c
import providers as p
import waybridge as wb


def _unix_server(reply_fn):
    """Run a single-shot or multi-connection fake Unix socket server."""
    tmp = tempfile.TemporaryDirectory()
    path = os.path.join(tmp.name, 'sock')
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(4)
    stop = threading.Event()

    def loop():
        srv.settimeout(0.1)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(0.5)
                try:
                    data = conn.recv(4096)
                except OSError:
                    data = b''
                reply_fn(conn, data)

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()

    def cleanup():
        stop.set()
        srv.close()
        thread.join(timeout=2)
        tmp.cleanup()

    return tmp.name, path, cleanup


class AmbiguousProviders(unittest.TestCase):
    def test_multiple_live_sockets_refused_or_none(self):
        env = {'NIRI_SOCKET': '/n', 'SWAYSOCK': '/s'}
        with self.assertRaises(p.Refused):
            p.select_adapter(p.Capability.PROCESS_IDENTITY, env=env, strict=True)
        self.assertIsNone(
            p.select_adapter(p.Capability.WORKSPACE_OCCUPANCY, env=env,
                             exists=lambda _: True, require_exists=True, strict=False))
        env_override = dict(env, GLOBAL_MENU_FOCUS_PROVIDER='sway')
        self.assertEqual(
            p.select_adapter(p.Capability.PROCESS_IDENTITY, env=env_override, strict=True),
            'sway')
        self.assertEqual(
            p.select_adapter(p.Capability.WORKSPACE_OCCUPANCY, env=env_override,
                             exists=lambda _: True, require_exists=True, strict=False),
            'sway')

    def test_umbriel_cannot_satisfy_process_identity(self):
        env = {'XDG_CURRENT_DESKTOP': 'umbriel', 'GLOBAL_MENU_FOCUS_PROVIDER': 'umbriel'}
        with self.assertRaises(p.Refused):
            p.select_adapter(p.Capability.PROCESS_IDENTITY, env=env, strict=True)
        self.assertEqual(
            p.select_adapter(p.Capability.WORKSPACE_OCCUPANCY, env=env,
                             strict=False, require_present_on_override=False),
            'umbriel')

    def test_niri_and_umbriel_conflict_for_occupancy(self):
        env = {'NIRI_SOCKET': '/n', 'XDG_CURRENT_DESKTOP': 'umbriel'}
        with patch.object(p.shutil, 'which', return_value='/usr/bin/umbriel'):
            self.assertIsNone(
                p.select_adapter(p.Capability.WORKSPACE_OCCUPANCY, env=env,
                                 exists=lambda x: x == '/n', require_exists=True, strict=False))
            with patch.dict(os.environ, env, clear=True):
                self.assertIsNone(wb.detect_workspace_provider(exists=lambda x: x == '/n'))

    def test_compatibility_and_waybridge_share_selection_and_hypr_path(self):
        env = {'HYPRLAND_INSTANCE_SIGNATURE': 'sig1', 'XDG_RUNTIME_DIR': '/run/user/1'}
        expected = '/run/user/1/hypr/sig1/.socket.sock'
        self.assertEqual(p.hyprland_socket_path(env=env, exists=lambda x: x == expected), expected)
        fallback = '/tmp/hypr/sig1/.socket.sock'
        self.assertEqual(p.hyprland_socket_path(env=env, exists=lambda x: x == fallback), fallback)
        with tempfile.TemporaryDirectory() as tmp:
            sock_dir = Path(tmp) / 'hypr' / 'sig1'
            sock_dir.mkdir(parents=True)
            sock_file = sock_dir / '.socket.sock'
            sock_file.touch()
            live_env = {'HYPRLAND_INSTANCE_SIGNATURE': 'sig1', 'XDG_RUNTIME_DIR': tmp}
            with patch.dict(os.environ, live_env, clear=True):
                self.assertEqual(c.focus_provider(), 'hyprland')
            sock_file.unlink()
            with patch.dict(os.environ, live_env, clear=True):
                self.assertRaises(p.Refused, c.focus_provider)
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(wb.detect_workspace_provider(exists=lambda x: x == expected), 'hyprland')
            self.assertIsNone(wb.detect_workspace_provider(exists=lambda _: False))

    def test_invalid_override_rejected(self):
        env = {'GLOBAL_MENU_FOCUS_PROVIDER': 'unknown-wm', 'NIRI_SOCKET': '/n'}
        with self.assertRaises(p.Refused):
            p.select_adapter(p.Capability.PROCESS_IDENTITY, env=env, strict=True)
        self.assertIsNone(
            p.select_adapter(p.Capability.WORKSPACE_OCCUPANCY, env=env,
                             exists=lambda _: True, require_exists=True, strict=False))


class SnapshotsAndEvidence(unittest.TestCase):
    def _proto_snapshot(self, *, ts=100.0, epoch=1, rev=3, app_id='org.demo.App',
                        activated=True, lifetime=None, version=2):
        prov = p.ProviderId('wlr-foreign-toplevel', 'wayland-protocol', version)
        life = lifetime or p.ObjectLifetime(prov.name, epoch, 10, 1)
        caps = {p.Capability.WINDOW_ENUMERATION, p.Capability.ACTIVE_WINDOW,
                p.Capability.WINDOW_MANAGEMENT, p.Capability.CONNECTION_HEALTH}
        if version >= 2:
            caps.add(p.Capability.FULLSCREEN)
        return p.EvidenceSnapshot(
            provider=prov, epoch=epoch, revision=rev, timestamp=ts,
            seat=None, serial=None, capabilities=frozenset(caps),
            health=p.ConnectionHealth(prov, epoch, rev, True, p.EvidenceState.KNOWN, ts),
            active_window=p.ActiveWindowEvidence(
                p.EvidenceState.KNOWN if activated else p.EvidenceState.UNKNOWN,
                prov, epoch, rev, ts, lifetime=life, app_id=app_id, title='Secret Document'),
            process_identity=p.ProcessIdentityEvidence(
                p.EvidenceState.UNSUPPORTED, prov, epoch, rev, ts),
            workspace_occupancy=p.WorkspaceOccupancyEvidence(
                p.EvidenceState.UNSUPPORTED, prov, epoch, rev, ts),
            output_placement=p.OutputPlacementEvidence(
                p.EvidenceState.UNSUPPORTED, prov, epoch, rev, ts),
            window_management=p.WindowManagementEvidence(
                p.EvidenceState.KNOWN, prov, epoch, rev, ts,
                lifetime=life, supported_actions=frozenset({'minimize', 'maximize', 'close'})),
            windows=(p.WindowRecord(life, prov, app_id=app_id, title='Secret Document',
                                    activated=activated),),
        )

    def _adapter_snapshot(self, *, ts=100.0, epoch=1, rev=1, app_id='org.demo.App',
                          wid=7, pid=42, start='999', unique=True, empty=False,
                          ws_id=2, output='eDP-1', active_state=p.EvidenceState.UNKNOWN):
        prov = p.ProviderId('niri', 'compositor-adapter', 1)
        caps = {p.Capability.PROCESS_IDENTITY, p.Capability.WORKSPACE_OCCUPANCY,
                p.Capability.CONNECTION_HEALTH}
        if ws_id is not None and output:
            caps.add(p.Capability.OUTPUT_PLACEMENT)
        return p.EvidenceSnapshot(
            provider=prov, epoch=epoch, revision=rev, timestamp=ts,
            seat=None, serial=None, capabilities=frozenset(caps),
            health=p.ConnectionHealth(prov, epoch, rev, True, p.EvidenceState.KNOWN, ts),
            active_window=p.ActiveWindowEvidence(
                active_state, prov, epoch, rev, ts, app_id=app_id if active_state is p.EvidenceState.KNOWN else None),
            process_identity=p.ProcessIdentityEvidence(
                p.EvidenceState.KNOWN if pid else p.EvidenceState.UNKNOWN,
                prov, epoch, rev, ts, window_id=wid, app_id=app_id,
                pid=pid, start_time=start, unique_window=unique),
            workspace_occupancy=p.WorkspaceOccupancyEvidence(
                p.EvidenceState.KNOWN if empty is not None else p.EvidenceState.UNKNOWN,
                prov, epoch, rev, ts, empty=empty, workspace_id=ws_id, output=output),
            output_placement=p.OutputPlacementEvidence(
                p.EvidenceState.KNOWN if (ws_id is not None and output) else p.EvidenceState.UNKNOWN,
                prov, epoch, rev, ts, workspace_id=ws_id, output=output, window_id=wid),
            window_management=p.WindowManagementEvidence(
                p.EvidenceState.UNSUPPORTED, prov, epoch, rev, ts),
        )

    def test_snapshots_are_immutable_and_hide_titles_in_repr(self):
        snap = self._proto_snapshot()
        with self.assertRaises(FrozenInstanceError):
            snap.epoch = 99
        self.assertNotIn('Secret Document', repr(snap.active_window))
        self.assertNotIn('Secret Document', repr(snap.windows[0]))

    def test_stale_evidence_and_epoch_revision_rejected(self):
        snap = self._proto_snapshot(ts=10.0, epoch=2, rev=5)
        self.assertFalse(snap.is_fresh(now=30.0, max_age=10.0))
        perm = p.dispatch_permission(snap, now=30.0, max_age=10.0)
        self.assertFalse(perm.allowed)
        self.assertEqual(perm.state, p.EvidenceState.STALE)
        self.assertFalse(p.dispatch_permission(snap, expected_epoch=1, now=11.0).allowed)
        self.assertFalse(p.dispatch_permission(snap, expected_epoch=2, expected_revision=4, now=11.0).allowed)
        reconciled = p.reconcile_evidence(snap, now=30.0, max_age=10.0)
        self.assertEqual(reconciled.health.state, p.EvidenceState.STALE)
        self.assertEqual(reconciled.capabilities, frozenset())

    def test_missing_capabilities_not_fabricated(self):
        proto = self._proto_snapshot(version=1)
        self.assertNotIn(p.Capability.FULLSCREEN, proto.capabilities)
        self.assertNotIn(p.Capability.PROCESS_IDENTITY, proto.capabilities)
        self.assertNotIn(p.Capability.WORKSPACE_OCCUPANCY, proto.capabilities)
        self.assertNotIn(p.Capability.OUTPUT_PLACEMENT, proto.capabilities)
        self.assertEqual(proto.process_identity.state, p.EvidenceState.UNSUPPORTED)
        self.assertEqual(proto.output_placement.state, p.EvidenceState.UNSUPPORTED)
        self.assertIsNone(proto.seat)
        self.assertIsNone(proto.serial)
        # Without PID/placement, cold discovery and target-pinned dispatch are denied.
        perm = p.dispatch_permission(proto, now=101.0)
        self.assertTrue(perm.allowed)
        self.assertFalse(perm.can_discover_cold)
        self.assertTrue(perm.can_manage_window)
        self.assertFalse(p.dispatch_permission(
            proto, expected_target=(7, 'org.demo.App', 42, '999'), now=101.0).allowed)
        # Missing placement even with PID proof denies cold discovery.
        adap_no_plc = self._adapter_snapshot(ws_id=None, output='')
        rec = p.reconcile_evidence(proto, adap_no_plc, now=101.0)
        self.assertNotIn(p.Capability.OUTPUT_PLACEMENT, rec.capabilities)
        self.assertFalse(p.dispatch_permission(rec, now=101.0).can_discover_cold)

    def test_conflicting_focus_and_process_mismatch_denied(self):
        proto = self._proto_snapshot(app_id='org.demo.A')
        adap_focus_conflict = self._adapter_snapshot(
            app_id='org.demo.B', active_state=p.EvidenceState.KNOWN)
        rec = p.reconcile_evidence(proto, adap_focus_conflict, now=101.0)
        self.assertEqual(rec.active_window.state, p.EvidenceState.CONFLICT)
        self.assertEqual(rec.process_identity.state, p.EvidenceState.CONFLICT)
        perm = p.dispatch_permission(rec, now=101.0)
        self.assertFalse(perm.allowed)
        self.assertEqual(perm.state, p.EvidenceState.CONFLICT)

        # Even with adapter active_window UNKNOWN, mismatched PID app_id conflicts.
        adap_pid_mismatch = self._adapter_snapshot(app_id='org.demo.B')
        rec2 = p.reconcile_evidence(proto, adap_pid_mismatch, now=101.0)
        self.assertEqual(rec2.process_identity.state, p.EvidenceState.CONFLICT)
        self.assertEqual(rec2.process_identity.reason, 'process_app_mismatch')
        self.assertFalse(p.dispatch_permission(rec2, now=101.0).allowed)

    def test_empty_workspace_denies_dispatch_even_when_handle_activated(self):
        proto = self._proto_snapshot(activated=True)
        adap = self._adapter_snapshot(empty=True)
        rec = p.reconcile_evidence(proto, adap, now=101.0)
        perm = p.dispatch_permission(rec, now=101.0)
        self.assertFalse(perm.allowed)
        self.assertEqual(perm.reason, 'empty_workspace')

    def test_no_verified_join_from_matching_app_id_or_title_alone(self):
        proto = self._proto_snapshot(app_id='org.demo.App', activated=True)
        adap = self._adapter_snapshot(app_id='org.demo.App', wid=7, pid=42, start='999', unique=True)
        # Without explicit IdentityBinding, reconciliation MUST NOT treat
        # matching app_id/title as a verified cross-provider association.
        rec = p.reconcile_evidence(proto, adap, now=101.0)
        self.assertEqual(rec.association_state, p.EvidenceState.UNKNOWN)
        perm = p.dispatch_permission(
            rec, expected_lifetime=proto.active_window.lifetime,
            expected_target=(7, 'org.demo.App', 42, '999'), now=101.0)
        self.assertFalse(perm.allowed)
        self.assertEqual(perm.reason, 'unverified_cross_provider_join')
        self.assertFalse(p.dispatch_permission(rec, now=101.0).can_discover_cold)

        # Untrustworthy binding method ('app_id_and_title') must be rejected.
        bad_binding = p.IdentityBinding(
            proto.active_window.lifetime, 'niri', 1, 7, 42, '999', 'app_id_and_title')
        rec_bad = p.reconcile_evidence(proto, adap, binding=bad_binding, now=101.0)
        self.assertEqual(rec_bad.association_state, p.EvidenceState.UNKNOWN)

        # Explicit trustworthy IdentityBinding allows combining evidence.
        good_binding = p.IdentityBinding(
            proto.active_window.lifetime, 'niri', 1, 7, 42, '999', 'compositor_window_id')
        rec_ok = p.reconcile_evidence(proto, adap, binding=good_binding, now=101.0)
        self.assertEqual(rec_ok.association_state, p.EvidenceState.KNOWN)
        perm_ok = p.dispatch_permission(
            rec_ok, expected_lifetime=proto.active_window.lifetime,
            expected_target=(7, 'org.demo.App', 42, '999'), now=101.0)
        self.assertTrue(perm_ok.allowed)
        self.assertTrue(perm_ok.can_discover_cold)

        # Arbitrary nonempty method strings are rejected (allowlist, not blacklist).
        arb_binding = p.IdentityBinding(
            proto.active_window.lifetime, 'niri', 1, 7, 42, '999', 'arbitrary_guess')
        self.assertFalse(arb_binding.is_trustworthy())
        rec_arb = p.reconcile_evidence(proto, adap, binding=arb_binding, now=101.0)
        self.assertEqual(rec_arb.association_state, p.EvidenceState.UNKNOWN)

    def test_source_healthy_fails_closed_and_validates_epoch_revision(self):
        proto = self._proto_snapshot(epoch=1, rev=3, ts=100.0)
        adap = self._adapter_snapshot(epoch=1, rev=2, ts=100.0)
        binding = p.IdentityBinding(
            proto.active_window.lifetime, 'niri', 1, 7, 42, '999', 'compositor_window_id')
        rec = p.reconcile_evidence(proto, adap, binding=binding, now=101.0)
        # Missing provider-specific health record on reconciled snapshot fails closed.
        missing_health = p.EvidenceSnapshot(
            provider=rec.provider, epoch=rec.epoch, revision=rec.revision,
            timestamp=rec.timestamp, seat=None, serial=None,
            capabilities=rec.capabilities, health=rec.health,
            active_window=rec.active_window, process_identity=rec.process_identity,
            workspace_occupancy=rec.workspace_occupancy, output_placement=rec.output_placement,
            window_management=rec.window_management, windows=rec.windows,
            association_state=rec.association_state, association_method=rec.association_method,
            source_health=(),
        )
        self.assertFalse(p.dispatch_permission(
            missing_health, expected_target=(7, 'org.demo.App', 42, '999'), now=101.0).allowed)

        # Forged component revision exceeding provider health revision fails closed.
        bad_pid = p.ProcessIdentityEvidence(
            p.EvidenceState.KNOWN, adap.provider, 1, 99, 100.0,
            window_id=7, app_id='org.demo.App', pid=42, start_time='999', unique_window=True)
        forged = p.EvidenceSnapshot(
            provider=rec.provider, epoch=rec.epoch, revision=rec.revision,
            timestamp=rec.timestamp, seat=None, serial=None,
            capabilities=rec.capabilities, health=rec.health,
            active_window=rec.active_window, process_identity=bad_pid,
            workspace_occupancy=rec.workspace_occupancy, output_placement=rec.output_placement,
            window_management=rec.window_management, windows=rec.windows,
            association_state=rec.association_state, association_method=rec.association_method,
            source_health=rec.source_health,
        )
        self.assertFalse(p.dispatch_permission(
            forged, expected_target=(7, 'org.demo.App', 42, '999'), now=101.0).allowed)

    def test_allow_native_stale_activation_cannot_bypass_required_association(self):
        proto = self._proto_snapshot(app_id='org.demo.App', activated=False, ts=100.0)
        adap = self._adapter_snapshot(app_id='org.demo.App', wid=7, pid=42, start='999', ts=100.0)
        rec = p.reconcile_evidence(proto, adap, now=101.0)
        self.assertEqual(rec.association_state, p.EvidenceState.UNKNOWN)
        perm = p.dispatch_permission(
            rec,
            expected_lifetime=proto.active_window.lifetime,
            expected_target=(7, 'org.demo.App', 42, '999'),
            allow_native_stale_activation=True,
            now=101.0,
        )
        self.assertFalse(perm.allowed)
        self.assertFalse(perm.can_activate_native)

    def test_stale_component_revision_rejected_without_attestation(self):
        proto = self._proto_snapshot(epoch=1, rev=5, ts=100.0)
        old_act = p.ActiveWindowEvidence(
            p.EvidenceState.KNOWN, proto.provider, 1, 2, 100.0,
            lifetime=proto.active_window.lifetime, app_id='org.demo.App',
        )
        stale_rev_snap = p.EvidenceSnapshot(
            provider=proto.provider, epoch=1, revision=5, timestamp=100.0,
            seat=None, serial=None, capabilities=proto.capabilities,
            health=proto.health, active_window=old_act,
            process_identity=proto.process_identity,
            workspace_occupancy=proto.workspace_occupancy,
            output_placement=proto.output_placement,
            window_management=proto.window_management,
            windows=proto.windows,
            source_health=((proto.provider.name, 1, proto.health),),
            authoritative_revisions=(),
        )
        self.assertFalse(p.authorize_operation(
            p.OperationKind.KEYBOARD_SHORTCUT, stale_rev_snap, now=101.0).allowed)
        # Explicit attestation permits unchanged component at health.revision.
        attested = p.EvidenceSnapshot(
            provider=stale_rev_snap.provider, epoch=1, revision=5, timestamp=100.0,
            seat=None, serial=None, capabilities=stale_rev_snap.capabilities,
            health=stale_rev_snap.health, active_window=old_act,
            process_identity=stale_rev_snap.process_identity,
            workspace_occupancy=stale_rev_snap.workspace_occupancy,
            output_placement=stale_rev_snap.output_placement,
            window_management=stale_rev_snap.window_management,
            windows=stale_rev_snap.windows,
            source_health=stale_rev_snap.source_health,
            authoritative_revisions=((proto.provider.name, 1, 'active_window', 2),),
        )
        self.assertTrue(p.authorize_operation(
            p.OperationKind.KEYBOARD_SHORTCUT, attested, now=101.0).allowed)

    def test_reconcile_all_and_operation_authorization_boundaries(self):
        proto = self._proto_snapshot(epoch=1, rev=3, ts=100.0)
        adap = self._adapter_snapshot(epoch=2, rev=4, ts=100.0)
        tl_prov = p.ProviderId('ext-foreign-toplevel-list', 'wayland-protocol', 1)
        tl_snap = p.ToplevelListSnapshot(
            provider=tl_prov, epoch=3, revision=1, timestamp=100.0,
            health=p.ConnectionHealth(tl_prov, 3, 1, True, p.EvidenceState.KNOWN, 100.0),
            toplevels=(p.ToplevelListEntry(
                p.ObjectLifetime('ext-foreign-toplevel-list', 3, 50, 1),
                tl_prov, identifier='id-1', app_id='org.demo.App', title='Secret'),),
            initial_complete=True,
        )
        ws_prov = p.ProviderId('ext-workspace', 'wayland-protocol', 1)
        ws_snap = p.WorkspaceTopologySnapshot(
            provider=ws_prov, epoch=4, revision=2, timestamp=100.0,
            health=p.ConnectionHealth(ws_prov, 4, 2, True, p.EvidenceState.KNOWN, 100.0),
        )
        view = p.reconcile_all(
            proto, toplevel_list=tl_snap, workspace_topology=ws_snap,
            adapter_snapshot=adap, now=101.0,
        )
        # Mixed provider epochs preserved; no cross-provider join without IdentityBinding.
        self.assertEqual(view.association_state, p.EvidenceState.UNKNOWN)
        self.assertEqual(view.toplevel_list.epoch, 3)
        self.assertEqual(view.workspace_topology.epoch, 4)
        self.assertIn(p.Capability.TOPLEVEL_LIST, view.capabilities)
        self.assertIn(p.Capability.WORKSPACE_TOPOLOGY, view.capabilities)
        self.assertFalse(p.authorize_operation(
            p.OperationKind.COLD_DISCOVERY, view.evidence, now=101.0).allowed)
        self.assertFalse(p.authorize_operation(
            p.OperationKind.KEYBOARD_SHORTCUT, view.evidence,
            expected_target=(7, 'org.demo.App', 42, '999'), now=101.0).allowed)
        # List-only snapshot never authorizes any input, window mgmt, or cold discovery.
        list_only = p.EvidenceSnapshot(
            provider=tl_prov, epoch=3, revision=1, timestamp=100.0,
            seat=None, serial=None,
            capabilities=frozenset({p.Capability.WINDOW_ENUMERATION, p.Capability.TOPLEVEL_LIST}),
            health=tl_snap.health,
            active_window=p.ActiveWindowEvidence(p.EvidenceState.UNSUPPORTED, tl_prov, 3, 1, 100.0),
            process_identity=p.ProcessIdentityEvidence(p.EvidenceState.UNSUPPORTED, tl_prov, 3, 1, 100.0),
            workspace_occupancy=p.WorkspaceOccupancyEvidence(p.EvidenceState.UNSUPPORTED, tl_prov, 3, 1, 100.0),
            output_placement=p.OutputPlacementEvidence(p.EvidenceState.UNSUPPORTED, tl_prov, 3, 1, 100.0),
            window_management=p.WindowManagementEvidence(p.EvidenceState.UNSUPPORTED, tl_prov, 3, 1, 100.0),
        )
        for op in p.OperationKind:
            self.assertFalse(p.authorize_operation(op, list_only, now=101.0).allowed)
        self.assertEqual(p.COMPOSITOR_ASSOCIATION_MATRIX['niri']['adapter_internal_join'],
                         'compositor_window_id')
        self.assertEqual(p.COMPOSITOR_ASSOCIATION_MATRIX['niri']['cross_protocol_join'],
                         'ext_foreign_toplevel_identifier')
        self.assertEqual(p.COMPOSITOR_ASSOCIATION_MATRIX['niri']['wlr_to_ext_join'], 'unknown')

    def test_original_timestamps_preserved_across_reconciliation(self):
        proto = self._proto_snapshot(ts=100.0)
        adap = self._adapter_snapshot(ts=92.0)
        rec = p.reconcile_evidence(proto, adap, now=101.0)
        self.assertEqual(rec.timestamp, 92.0)
        self.assertEqual(rec.active_window.timestamp, 100.0)
        self.assertEqual(rec.process_identity.timestamp, 92.0)
        self.assertEqual(rec.workspace_occupancy.timestamp, 92.0)
        self.assertEqual(rec.output_placement.timestamp, 92.0)
        # When adapter evidence ages past max_age, dispatch_permission refuses
        # cold discovery & target proof even though protocol snapshot is fresh.
        perm = p.dispatch_permission(rec, now=105.0, max_age=10.0)
        self.assertFalse(perm.allowed)
        self.assertEqual(perm.state, p.EvidenceState.STALE)

    def test_placement_target_and_workspace_conflict_fail_closed(self):
        proto = self._proto_snapshot(app_id='org.demo.App', activated=True)
        prov = p.ProviderId('niri', 'compositor-adapter', 1)
        adap_bad_plc = p.EvidenceSnapshot(
            provider=prov, epoch=1, revision=1, timestamp=100.0,
            seat=None, serial=None,
            capabilities=frozenset({p.Capability.PROCESS_IDENTITY, p.Capability.OUTPUT_PLACEMENT,
                                    p.Capability.WORKSPACE_OCCUPANCY, p.Capability.CONNECTION_HEALTH}),
            health=p.ConnectionHealth(prov, 1, 1, True, p.EvidenceState.KNOWN, 100.0),
            active_window=p.ActiveWindowEvidence(p.EvidenceState.UNKNOWN, prov, 1, 1, 100.0),
            process_identity=p.ProcessIdentityEvidence(
                p.EvidenceState.KNOWN, prov, 1, 1, 100.0,
                window_id=7, app_id='org.demo.App', pid=42, start_time='999', unique_window=True),
            workspace_occupancy=p.WorkspaceOccupancyEvidence(
                p.EvidenceState.KNOWN, prov, 1, 1, 100.0, empty=False, workspace_id=2, output='eDP-1'),
            output_placement=p.OutputPlacementEvidence(
                p.EvidenceState.KNOWN, prov, 1, 1, 100.0, workspace_id=2, output='eDP-1',
                window_id=999, pid=42, start_time='999', app_id='org.demo.App'),
            window_management=p.WindowManagementEvidence(p.EvidenceState.UNSUPPORTED, prov, 1, 1, 100.0),
        )
        rec = p.reconcile_evidence(proto, adap_bad_plc, now=101.0)
        self.assertEqual(rec.output_placement.state, p.EvidenceState.CONFLICT)
        self.assertEqual(rec.output_placement.reason, 'placement_window_mismatch')
        self.assertFalse(p.dispatch_permission(rec, now=101.0).allowed)

        # Conflicting workspace_id between occupancy and placement also fails closed.
        adap_ws_conflict = p.EvidenceSnapshot(
            provider=prov, epoch=1, revision=1, timestamp=100.0,
            seat=None, serial=None,
            capabilities=adap_bad_plc.capabilities,
            health=adap_bad_plc.health,
            active_window=adap_bad_plc.active_window,
            process_identity=adap_bad_plc.process_identity,
            workspace_occupancy=p.WorkspaceOccupancyEvidence(
                p.EvidenceState.KNOWN, prov, 1, 1, 100.0, empty=False, workspace_id=5, output='DP-1'),
            output_placement=p.OutputPlacementEvidence(
                p.EvidenceState.KNOWN, prov, 1, 1, 100.0, workspace_id=2, output='eDP-1',
                window_id=7, pid=42, start_time='999', app_id='org.demo.App'),
            window_management=adap_bad_plc.window_management,
        )
        rec2 = p.reconcile_evidence(proto, adap_ws_conflict, now=101.0)
        self.assertEqual(rec2.workspace_occupancy.state, p.EvidenceState.CONFLICT)
        self.assertEqual(rec2.output_placement.state, p.EvidenceState.CONFLICT)
        self.assertFalse(p.dispatch_permission(rec2, now=101.0).allowed)

    def test_cached_target_alone_never_marks_adapter_health_known(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d.target = (7, 'org.demo.App', 42, '999')
            d._target_observed_at = time.monotonic()
            d.wayland = Mock(evidence_snapshot=Mock(return_value=p.EvidenceSnapshot.unknown(
                p.ProviderId('wlr-foreign-toplevel', 'wayland-protocol', 2), epoch=1, revision=1,
                health_state=p.EvidenceState.KNOWN, connected=True, timestamp=time.monotonic())))
            snap = d.evidence_snapshot()
            adap_entries = [h for name, _ep, h in snap.source_health if name != 'wlr-foreign-toplevel']
            self.assertEqual(len(adap_entries), 1)
            self.assertFalse(adap_entries[0].connected)
            self.assertEqual(adap_entries[0].state, p.EvidenceState.UNKNOWN)

    def test_matching_app_and_title_alone_never_proves_pid(self):
        proto = self._proto_snapshot(app_id='org.demo.App', activated=True)
        # Adapter snapshot with no PID cannot authorize cold discovery or target proof.
        adap = self._adapter_snapshot(app_id='org.demo.App', pid=None, start='', unique=None)
        rec = p.reconcile_evidence(proto, adap, now=101.0)
        self.assertNotIn(p.Capability.PROCESS_IDENTITY, rec.capabilities)
        self.assertFalse(p.dispatch_permission(rec, now=101.0).can_discover_cold)
        self.assertFalse(p.dispatch_permission(
            rec, expected_target=(7, 'org.demo.App', 42, '999'), now=101.0).allowed)


class ReusedHandlesAndDisconnect(unittest.TestCase):
    def test_lifetime_table_and_waybridge_reused_id(self):
        bridge = wb.WaylandBridge()
        try:
            bridge.manager_id = 5
            bridge.manager_version = 2
            bridge._health_state = p.EvidenceState.KNOWN
            bridge._last_snapshot_ts = time.monotonic()
            bridge._dispatch(5, wb.MGR_TOPLEVEL, struct.pack('<I', 42))
            first = bridge.toplevels[42]
            first_life = first.lifetime
            bridge._dispatch(42, wb.H_APP_ID, bridge._pack_string('demo'))
            bridge._dispatch(42, wb.H_STATE,
                             struct.pack('<II', 4, wb.STATE_ACTIVATED))
            # Staged until H_DONE: not yet published or focused.
            self.assertEqual(first.app_id, '')
            self.assertFalse(first.activated)
            self.assertIsNone(bridge.focused_window())
            bridge._dispatch(42, wb.H_DONE, b'')
            committed_first = bridge.focused_window()
            # Copy-on-write: pre-done reference remains immutable.
            self.assertEqual(first.app_id, '')
            self.assertFalse(first.activated)
            self.assertTrue(committed_first.lifetime.matches(first_life))
            self.assertEqual(committed_first.app_id, 'demo')
            self.assertTrue(committed_first.activated)
            # Close and reuse numeric handle 42.
            bridge._dispatch(42, wb.H_CLOSED, b'')
            self.assertFalse(bridge._lifetimes.is_live(first_life))
            bridge._dispatch(5, wb.MGR_TOPLEVEL, struct.pack('<I', 42))
            second = bridge.toplevels[42]
            bridge._dispatch(42, wb.H_APP_ID, bridge._pack_string('demo'))
            bridge._dispatch(42, wb.H_STATE,
                             struct.pack('<II', 4, wb.STATE_ACTIVATED))
            bridge._dispatch(42, wb.H_DONE, b'')
            self.assertFalse(first_life.matches(second.lifetime))
            snap = bridge.evidence_snapshot()
            self.assertFalse(p.dispatch_permission(
                snap, expected_lifetime=first_life).allowed)
            self.assertTrue(p.dispatch_permission(
                snap, expected_lifetime=second.lifetime).allowed)
            bridge._send = Mock(return_value=True)
            self.assertFalse(bridge.window_action('maximize', expected=first))
            self.assertTrue(bridge.window_action('maximize', expected=second))
        finally:
            bridge.stop()

    def test_manager_finished_disconnects_and_bumps_epoch(self):
        bridge = wb.WaylandBridge()
        try:
            bridge.manager_id = 5
            bridge.manager_version = 2
            bridge._health_state = p.EvidenceState.KNOWN
            bridge._last_snapshot_ts = time.monotonic()
            start_epoch = bridge.capabilities()['epoch']
            bridge._dispatch(5, wb.MGR_TOPLEVEL, struct.pack('<I', 42))
            old_life = bridge.toplevels[42].lifetime
            bridge._dispatch(5, wb.MGR_FINISHED, b'')
            bridge.drain()
            caps = bridge.capabilities()
            self.assertGreater(caps['epoch'], start_epoch)
            self.assertEqual(caps['health'], 'disconnected')
            self.assertFalse(caps['toplevels'])
            self.assertFalse(bridge._lifetimes.is_live(old_life))
            snap = bridge.evidence_snapshot()
            self.assertEqual(snap.health.state, p.EvidenceState.DISCONNECTED)
            self.assertFalse(p.dispatch_permission(snap).allowed)
        finally:
            bridge.stop()

    def test_malformed_wayland_frames_rejected(self):
        with self.assertRaises(ValueError):
            wb.WaylandBridge._split_messages(struct.pack('<II', 1, (9 << 16) | 0))
        with self.assertRaises(ValueError):
            wb.WaylandBridge._parse_args('s', struct.pack('<I', 0))
        with self.assertRaises(ValueError):
            wb.WaylandBridge._parse_args('s', struct.pack('<I', 10) + b'abc')
        with self.assertRaises(ValueError):
            wb.WaylandBridge._parse_args('a', struct.pack('<I', 8) + b'1234')
        bridge = wb.WaylandBridge()
        try:
            bridge.manager_id = 5
            with self.assertRaises(ValueError):
                bridge._dispatch(5, wb.MGR_TOPLEVEL, b'\x01\x02')
            bridge._dispatch(5, wb.MGR_TOPLEVEL, struct.pack('<I', 42))
            with self.assertRaises(ValueError):
                bridge._dispatch(42, wb.H_STATE, struct.pack('<I', 3) + b'abc\x00')
        finally:
            bridge.stop()

    def test_guard_rejects_reused_handle_lifetime(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            life1 = p.ObjectLifetime('wlr-foreign-toplevel', 1, 7, 1)
            life2 = p.ObjectLifetime('wlr-foreign-toplevel', 1, 7, 2)
            w1 = wb.Toplevel(7, lifetime=life1)
            w1.activated = True
            d.window = w1
            d.wayland = Mock()
            d.wayland.focused_window.return_value = w1
            with patch.object(gmd, 'focus', return_value=None):
                d._guard(0, None)
                # Mutate live object lifetime to simulate handle reuse.
                w1.lifetime = life2
                d.window = wb.Toplevel(7, lifetime=life1)
                d.window.activated = True
                self.assertRaises(p.Refused, d._guard, 0, None)


class MalformedIPCResponses(unittest.TestCase):
    def test_niri_malformed_envelopes(self):
        for payload in (
            b'{"Err":"nope"}\n',
            b'{"Ok":[]}\n',
            b'{"Ok":{"Other":1}}\n',
            b'not-json\n',
            b'{"Ok":{"Windows":[]}}',  # missing trailing newline
            b'',
        ):
            _, sock_path, cleanup = _unix_server(lambda conn, _, b=payload: conn.sendall(b))
            try:
                with self.assertRaises(p.Refused):
                    p.niri_ipc_request(sock_path, 'Windows', deadline=time.monotonic() + 1)
            finally:
                cleanup()

    def test_sway_malformed_binary_frames(self):
        bad_header = b'badmag' + struct.pack('<II', 2, 4) + b'{}'
        oversize = b'i3-ipc' + struct.pack('<II', p.MAX_IPC_BYTES + 1, 4)
        truncated = b'i3-ipc' + struct.pack('<II', 10, 4) + b'{}'
        bad_json = b'i3-ipc' + struct.pack('<II', 3, 4) + b'{!}'
        for payload in (bad_header, oversize, truncated, bad_json, b'short'):
            _, sock_path, cleanup = _unix_server(lambda conn, _, b=payload: conn.sendall(b))
            try:
                with self.assertRaises((p.Refused, ValueError)):
                    p.sway_ipc_request(sock_path, 4, deadline=time.monotonic() + 1)
            finally:
                cleanup()

    def test_hyprland_malformed_and_direct_socket_read(self):
        for payload in (b'', b'{bad json'):
            _, sock_path, cleanup = _unix_server(lambda conn, _, b=payload: conn.sendall(b))
            try:
                with self.assertRaises((p.Refused, ValueError)):
                    p.hyprland_ipc_request(sock_path, 'j/activewindow', deadline=time.monotonic() + 1)
            finally:
                cleanup()

        # Verify compatibility._read_json uses direct Unix socket for Sway and Hyprland.
        tree = {'type': 'root', 'nodes': [{'id': 9, 'app_id': 'term', 'pid': 77, 'focused': True}]}
        sway_frame = b'i3-ipc' + struct.pack('<II', len(json.dumps(tree)), 4) + json.dumps(tree).encode()
        _, sway_sock, sway_cleanup = _unix_server(lambda conn, _: conn.sendall(sway_frame))
        try:
            with patch.dict(os.environ, {'SWAYSOCK': sway_sock}, clear=True), \
                    patch.object(c, 'bounded_output', side_effect=AssertionError('forked!')):
                self.assertEqual(c._read_json(['swaymsg', '-r', '-t', 'get_tree']), tree)
        finally:
            sway_cleanup()

    def test_umbriel_malformed_output_returns_none(self):
        with patch.object(p, 'bounded_output', return_value=b'not-json'):
            self.assertIsNone(p.UmbrielAdapter().query_occupancy())
        with patch.object(p, 'bounded_output', return_value=b'{"data": "bad"}'):
            self.assertIsNone(p.UmbrielAdapter().query_occupancy())

    def test_window_placement_shares_deadline(self):
        deadlines = []

        def fake_raw(path, req):
            deadlines.append(p.current_deadline())
            if req == 'Windows':
                return [{'id': 7, 'app_id': 'demo', 'pid': 42, 'is_focused': True, 'workspace_id': 3}]
            if req == 'Workspaces':
                return [{'id': 3, 'is_focused': True, 'output': 'eDP-1'}]
            return []

        with patch.object(c, 'focus_provider', return_value='niri'), \
                patch.dict(os.environ, {'NIRI_SOCKET': '/fake'}), \
                patch.object(c, '_niri_request_raw', side_effect=fake_raw):
            self.assertEqual(c.window_placement((7, 'demo', 42, 't')), (3, 'eDP-1'))
        self.assertEqual(len(deadlines), 2)
        self.assertEqual(deadlines[0], deadlines[1])


class ProbeCoalescing(unittest.TestCase):
    def test_rapid_focus_changes_invalidate_immediately_and_coalesce_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d.worker = Mock()
            d.registrar = Mock(registrations={}, snapshot=Mock(return_value={'caches': {}, 'registrations': []}))
            d.emit_current = Mock()
            d.fallback = Mock()
            d.fallback.build_tree.return_value = ([], {})
            d.store = Mock(match=Mock(return_value=None))
            wins = [wb.Toplevel(i) for i in range(5)]
            for i, w in enumerate(wins):
                w.app_id = f'org.test.App{i}'
                w.activated = True
            current = {'w': wins[0]}
            d.wayland = Mock(
                focused_window=lambda: current['w'],
                focused_summary=lambda: (current['w'].app_id, ''),
            )

            scheduled = []
            removed = []
            next_id = {'n': 1}

            def fake_timeout(ms, fn, *args):
                tid = next_id['n']
                next_id['n'] += 1
                scheduled.append((tid, ms, fn, args))
                return tid

            with patch.object(gmd.GLib, 'timeout_add', side_effect=fake_timeout), \
                    patch.object(gmd.GLib, 'source_remove', side_effect=removed.append):
                d.target = (1, 'old', 99, 't0')
                d.revisions[1] = (0, 'dbusmenu', {})
                for w in wins:
                    current['w'] = w
                    d.resolve()
                    # Immediately invalidated on every focus change.
                    self.assertIsNone(d.target)
                    self.assertEqual(d.revisions, {})
                self.assertEqual(d.generation, 5)
                d.worker.submit.assert_not_called()
                # First 4 timers were cancelled; only the latest remains.
                self.assertEqual(len(removed), 4)
                # Executing stale callbacks is a no-op.
                for tid, ms, fn, args in scheduled[:-1]:
                    fn(*args)
                d.worker.submit.assert_not_called()
                # Executing the latest settled callback runs exactly one probe.
                # 5 rapid focus changes in the same burst adaptively scale up
                # from 35 ms to PROBE_BURST_COALESCE_MS (350 ms).
                _, ms, fn, args = scheduled[-1]
                self.assertEqual(ms, gmd.PROBE_BURST_COALESCE_MS)
                fn(*args)
                d.worker.submit.assert_called_once()
                self.assertEqual(d.worker.submit.call_args.args[1], d.generation)
                self.assertEqual(d.worker.submit.call_args.args[2], 'org.test.App4')

    def test_workspace_lost_bumps_epoch_and_clears_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d.out = Mock()
            d.emit_current = Mock()
            start_epoch = d._workspace_epoch
            d._workspace_rev = 7
            d._workspace_lost()
            self.assertGreater(d._workspace_epoch, start_epoch)
            self.assertEqual(d._workspace_rev, 0)


if __name__ == '__main__':
    unittest.main()
