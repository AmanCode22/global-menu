"""Regression tests for Phase 7D.4 Niri exact ext-foreign-toplevel <-> IPC associations."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import providers as p
import waybridge as wb


def _tl_snapshot(entries, *, epoch=1, rev=1, ts=100.0, connected=True,
                 state=p.EvidenceState.KNOWN, initial_complete=True):
    prov = p.ProviderId('ext-foreign-toplevel-list', 'wayland-protocol', 1)
    health = p.ConnectionHealth(prov, epoch, rev, connected, state, ts, '')
    return p.ToplevelListSnapshot(
        provider=prov, epoch=epoch, revision=rev, timestamp=ts,
        health=health, toplevels=tuple(entries),
        initial_complete=initial_complete,
    )


def _tl_entry(handle, gen, ident, app_id='org.test.App', title='Dup', ts=100.0, epoch=1):
    prov = p.ProviderId('ext-foreign-toplevel-list', 'wayland-protocol', 1)
    life = p.ObjectLifetime('ext-foreign-toplevel-list', epoch, handle, gen)
    return p.ToplevelListEntry(lifetime=life, provider=prov, identifier=ident,
                               app_id=app_id, title=title, timestamp=ts)


class Phase7D4NiriUnitTests(unittest.TestCase):
    def test_parse_niri_toplevel_identifier_strict(self):
        self.assertEqual(p.parse_niri_toplevel_identifier('0'), 0)
        self.assertEqual(p.parse_niri_toplevel_identifier('2'), 2)
        self.assertEqual(p.parse_niri_toplevel_identifier('4294967297'), 4294967297)
        for bad in ('', ' ', ' 2', '2 ', '02', '0x2', '+2', '-2', 'abc', '2.0', None, 2):
            self.assertIsNone(p.parse_niri_toplevel_identifier(bad), f'should reject {bad!r}')

    def test_duplicate_titles_and_app_ids_associate_by_exact_id(self):
        e1 = _tl_entry(10, 1, '2', app_id='org.test.Same', title='Same')
        e2 = _tl_entry(11, 2, '3', app_id='org.test.Same', title='Same')
        snap = _tl_snapshot([e1, e2])
        niri_wins = [
            {'id': 3, 'app_id': 'org.test.Same', 'title': 'Same', 'pid': 2002, 'workspace_id': 1},
            {'id': 2, 'app_id': 'org.test.Same', 'title': 'Same', 'pid': 2001, 'workspace_id': 2},
        ]
        assocs = p.niri_toplevel_associations(snap, niri_wins, adapter_epoch=5, now=100.5)
        self.assertEqual(len(assocs), 2)
        by_id = {a.adapter_window_id: a for a in assocs}
        self.assertEqual(by_id[2].pid, 2001)
        self.assertEqual(by_id[2].workspace_id, 2)
        self.assertTrue(by_id[2].protocol_lifetime.matches(e1.lifetime))
        self.assertEqual(by_id[3].pid, 2002)
        self.assertEqual(by_id[3].workspace_id, 1)
        self.assertTrue(by_id[3].protocol_lifetime.matches(e2.lifetime))
        binding = by_id[2].to_identity_binding('98765')
        self.assertIsNotNone(binding)
        self.assertEqual(binding.method, 'ext_foreign_toplevel_identifier')
        self.assertTrue(binding.is_trustworthy())

    def test_ambiguous_ids_contradictions_and_stale_snapshots_fail_closed(self):
        e1 = _tl_entry(10, 1, '2', app_id='org.test.A')
        e2 = _tl_entry(11, 2, '2', app_id='org.test.A')  # duplicate ident
        e3 = _tl_entry(12, 3, '4', app_id='org.test.A')
        e4 = _tl_entry(13, 4, '5', app_id='org.test.A')  # contradicts ipc app_id
        snap = _tl_snapshot([e1, e2, e3, e4])
        wins = [
            {'id': 2, 'app_id': 'org.test.A', 'pid': 100},
            {'id': 4, 'app_id': 'org.test.A', 'pid': 101},
            {'id': 4, 'app_id': 'org.test.A', 'pid': 102},  # duplicate IPC id
            {'id': 5, 'app_id': 'org.test.B', 'pid': 103},  # app_id contradiction
            {'id': True, 'app_id': 'org.test.A', 'pid': 104},  # bool id ignored
        ]
        self.assertEqual(p.niri_toplevel_associations(snap, wins, adapter_epoch=1, now=100.5), ())

        # Incomplete initial enumeration / stale / disconnected snapshots fail closed.
        valid = _tl_snapshot([_tl_entry(10, 1, '2', app_id='org.test.A')], initial_complete=False)
        self.assertEqual(p.niri_toplevel_associations(valid, wins[:1], adapter_epoch=1, now=100.5), ())
        stale = _tl_snapshot([_tl_entry(10, 1, '2', app_id='org.test.A')], ts=10.0)
        self.assertEqual(p.niri_toplevel_associations(stale, wins[:1], adapter_epoch=1, now=100.0), ())
        disc = _tl_snapshot([_tl_entry(10, 1, '2', app_id='org.test.A')],
                            connected=False, state=p.EvidenceState.DISCONNECTED)
        self.assertEqual(p.niri_toplevel_associations(disc, wins[:1], adapter_epoch=1, now=100.5), ())

    def test_handle_reuse_and_compositor_restart_invalidate_prior_epoch(self):
        e_old = _tl_entry(10, 1, '2', epoch=1)
        e_new = _tl_entry(10, 2, '2', epoch=2)
        wins = [{'id': 2, 'app_id': 'org.test.App', 'pid': 555}]
        a_old = p.niri_toplevel_associations(_tl_snapshot([e_old], epoch=1), wins, adapter_epoch=1, now=100.5)[0]
        a_new = p.niri_toplevel_associations(_tl_snapshot([e_new], epoch=2), wins, adapter_epoch=2, now=100.5)[0]
        self.assertFalse(a_old.protocol_lifetime.matches(a_new.protocol_lifetime))
        self.assertNotEqual(a_old.adapter_epoch, a_new.adapter_epoch)
        self.assertEqual(p.COMPOSITOR_ASSOCIATION_MATRIX['niri']['wlr_to_ext_join'], 'unknown')

    def test_live_nested_niri_exact_association_duplicate_titles(self):
        if os.environ.get('GM_LIVE_NIRI_7D4') != '1':
            self.skipTest('set GM_LIVE_NIRI_7D4=1 to run isolated nested Niri check')
        if not shutil.which('niri') or not shutil.which('Xvfb'):
            self.skipTest('niri/Xvfb unavailable')
        tmp = tempfile.mkdtemp(prefix='gm-7d4-niri-')
        run = os.path.join(tmp, 'run')
        os.makedirs(run, mode=0o700)
        cfg = os.path.join(tmp, 'niri.kdl')
        Path(cfg).write_text('animations { off; }\n')
        env = dict(os.environ)
        for k in ('WAYLAND_DISPLAY', 'NIRI_SOCKET'):
            env.pop(k, None)
        env.update(XDG_RUNTIME_DIR=run, DISPLAY=':96',
                   LIBGL_ALWAYS_SOFTWARE='1', WLR_RENDERER='pixman', GDK_BACKEND='wayland')
        xvfb = niri = app1 = app2 = bridge = None
        old_xdg, old_wl = os.environ.get('XDG_RUNTIME_DIR'), os.environ.get('WAYLAND_DISPLAY')
        try:
            xvfb = subprocess.Popen(['Xvfb', ':96', '-screen', '0', '800x600x24', '-nolisten', 'tcp'],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.5)
            niri = subprocess.Popen(['niri', '-c', cfg], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            socks = wls = []
            for _ in range(50):
                socks = list(Path(run).glob('niri.*.sock'))
                wls = [x for x in Path(run).glob('wayland-*') if not x.name.endswith('.lock')]
                if socks and wls:
                    break
                time.sleep(0.1)
            self.assertTrue(socks and wls)
            env['NIRI_SOCKET'] = str(socks[0])
            env['WAYLAND_DISPLAY'] = wls[0].name
            os.environ['XDG_RUNTIME_DIR'] = run
            os.environ['WAYLAND_DISPLAY'] = wls[0].name
            bridge = wb.WaylandBridge()
            self.assertTrue(bridge.start())
            time.sleep(0.5)
            script = "import gi; gi.require_version('Gtk','3.0'); from gi.repository import Gtk; w=Gtk.Window(title='Dup7D4'); w.show_all(); Gtk.main()"
            app1 = subprocess.Popen([sys.executable, '-c', script], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            app2 = subprocess.Popen([sys.executable, '-c', script], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.2)
            bridge.drain()
            adapter = p.NiriAdapter(env=env)
            assocs = adapter.query_toplevel_associations(bridge.toplevel_list(), adapter_epoch=1)
            self.assertEqual(len(assocs), 2)
            self.assertEqual(len({a.adapter_window_id for a in assocs}), 2)
            self.assertEqual(len({a.pid for a in assocs}), 2)
            self.assertIn(app1.pid, {a.pid for a in assocs})
            self.assertIn(app2.pid, {a.pid for a in assocs})

            # Close one duplicate window; surviving association stays exact.
            keep_pid = app2.pid
            app1.terminate()
            app1.wait(timeout=3)
            time.sleep(0.6)
            bridge.drain()
            after = adapter.query_toplevel_associations(bridge.toplevel_list(), adapter_epoch=1)
            self.assertEqual(len(after), 1)
            self.assertEqual(after[0].pid, keep_pid)
        finally:
            if bridge is not None:
                bridge.stop()
            for k, v in (('XDG_RUNTIME_DIR', old_xdg), ('WAYLAND_DISPLAY', old_wl)):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            for proc in (app1, app2, niri, xvfb):
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
