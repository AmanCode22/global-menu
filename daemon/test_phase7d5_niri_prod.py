"""Production integration tests for Phase 7D.5 Niri exact identity associations."""
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_daemon import gmd
import providers as p
import waybridge as wb


def _tl_snapshot(entries, *, epoch=1, rev=1, ts=100.0, initial_complete=True, live_rev=None):
    prov = p.ProviderId('ext-foreign-toplevel-list', 'wayland-protocol', 1)
    health = p.ConnectionHealth(prov, epoch, rev, True, p.EvidenceState.KNOWN, ts, '')
    return p.ToplevelListSnapshot(
        provider=prov, epoch=epoch, revision=rev, timestamp=ts,
        health=health, toplevels=tuple(entries),
        initial_complete=initial_complete, live_revision=live_rev,
    )


def _tl_entry(handle, gen, ident, app_id='org.test.Dup', title='Dup', ts=100.0, epoch=1):
    prov = p.ProviderId('ext-foreign-toplevel-list', 'wayland-protocol', 1)
    life = p.ObjectLifetime('ext-foreign-toplevel-list', epoch, handle, gen)
    return p.ToplevelListEntry(lifetime=life, provider=prov, identifier=ident,
                               app_id=app_id, title=title, timestamp=ts)


class Phase7D5NiriProductionTests(unittest.TestCase):
    def test_event_stream_drives_exact_associations_and_revokes_on_close_or_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d.resolve = Mock()
            d._workspace_watch = 1
            d._workspace_since = 90.0
            d._workspace_epoch = 3
            d._workspaces = {1: {'id': 1, 'is_focused': True, 'active_window_id': 2, 'output': 'eDP-1'}}
            d._focused_space = 1
            d.target = (2, 'org.test.Dup', 2001, '11111')
            d._target_observed_at = 100.0

            e1 = _tl_entry(10, 1, '2')
            e2 = _tl_entry(11, 2, '3')
            live_flag = {'ok': True}
            tl_snap = _tl_snapshot([e1, e2], live_rev=lambda ep, rev: live_flag['ok'])
            bridge = Mock(spec=wb.WaylandBridge)
            bridge.toplevel_list.return_value = tl_snap
            bridge.workspace_topology.return_value = None
            bridge.evidence_snapshot.return_value = p.EvidenceSnapshot.unknown(timestamp=100.0)
            d.wayland = bridge

            # Feed ordered Niri EventStream WindowsChanged (no polling IPC).
            d._workspace_event({'WindowsChanged': {'windows': [
                {'id': 2, 'app_id': 'org.test.Dup', 'title': 'Dup', 'pid': 2001, 'workspace_id': 1, 'is_focused': True},
                {'id': 3, 'app_id': 'org.test.Dup', 'title': 'Dup', 'pid': 2002, 'workspace_id': 1, 'is_focused': False},
            ]}})
            d.resolve.assert_not_called()

            # Production reconciled_view() surfaces exact Niri ext binding while
            # keeping WLR cross-protocol join explicitly UNKNOWN.
            view = d.reconciled_view(now=120.0)
            self.assertEqual(len(view.toplevel_associations), 2)
            self.assertIsNotNone(view.verified_binding)
            self.assertEqual(view.verified_binding.adapter_window_id, 2)
            self.assertEqual(view.verified_binding.pid, 2001)
            self.assertEqual(view.verified_binding.method, 'ext_foreign_toplevel_identifier')
            self.assertEqual(view.association_state, p.EvidenceState.UNKNOWN)

            # Long-lived event-driven association remains valid at 300s.
            view300 = d.reconciled_view(now=400.0)
            self.assertIsNotNone(view300.verified_binding)

            # PID change on WindowOpenedOrChanged revokes synchronously.
            d._workspace_event({'WindowOpenedOrChanged': {'window': {
                'id': 2, 'app_id': 'org.test.Dup', 'title': 'Dup', 'pid': 9999, 'workspace_id': 1, 'is_focused': True,
            }}})
            d.resolve.assert_called_once()
            d.resolve.reset_mock()

            # WindowClosed removes association and revokes synchronously.
            d._workspace_event({'WindowClosed': {'id': 2}})
            d.resolve.assert_called_once()
            self.assertNotIn(2, d._niri_windows)
            self.assertIsNone(d._verified_ext_binding(now=120.0))

    def test_guard_rejects_pid_mismatch_in_live_niri_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d._workspace_watch = 1
            d._workspace_since = 90.0
            d._workspaces = {1: {'id': 1, 'is_focused': True, 'active_window_id': 2, 'output': 'eDP-1'}}
            d._focused_space = 1
            d._niri_windows = {2: {'id': 2, 'app_id': 'org.test.App', 'pid': 9999}}
            life = p.ObjectLifetime('wlr-foreign-toplevel', 1, 10, 1)
            win = wb.Toplevel(10, lifetime=life)
            win.app_id = 'org.test.App'
            win.activated = True
            d.window = win
            bridge = Mock()
            bridge.focused_window.return_value = win
            d.wayland = bridge
            with self.assertRaises(p.Refused) as ctx:
                d._guard(d.generation, (2, 'org.test.App', 2001, '11111'))
            self.assertEqual(str(ctx.exception), 'process_changed')


if __name__ == '__main__':
    unittest.main()
