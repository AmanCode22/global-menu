"""Phase 7D.6 universal compositor-independent capability & unknown-WM acceptance tests."""
from copy import copy
from dataclasses import replace
import http.client
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from test_daemon import gmd
import providers as p
import waybridge as wb


def _generic_snapshot(provider_name='unknown-smithay-wm', *, epoch=1, rev=1, ts=None,
                      life=None, activated=True, actions=frozenset({'minimize', 'maximize'}),
                      caps=None, pid_known=False, plc_known=False):
    ts = time.monotonic() if ts is None else ts
    prov = p.ProviderId(provider_name, 'wayland-protocol', 2)
    health = p.ConnectionHealth(prov, epoch, rev, True, p.EvidenceState.KNOWN, ts)
    if caps is None:
        base = {p.Capability.WINDOW_ENUMERATION, p.Capability.ACTIVE_WINDOW,
                p.Capability.WINDOW_MANAGEMENT, p.Capability.CONNECTION_HEALTH}
        if pid_known:
            base.add(p.Capability.PROCESS_IDENTITY)
        if plc_known:
            base.add(p.Capability.OUTPUT_PLACEMENT)
        caps = frozenset(base)
    return p.EvidenceSnapshot(
        provider=prov, epoch=epoch, revision=rev, timestamp=ts,
        seat=None, serial=None, capabilities=caps, health=health,
        active_window=p.ActiveWindowEvidence(
            p.EvidenceState.KNOWN if activated else p.EvidenceState.UNKNOWN,
            prov, epoch, rev, ts, lifetime=life, app_id='org.test.App',
            reason='' if activated else 'inactive',
        ),
        process_identity=p.ProcessIdentityEvidence(
            p.EvidenceState.KNOWN if pid_known else p.EvidenceState.UNSUPPORTED,
            prov, epoch, rev, ts, window_id=1 if pid_known else None,
            app_id='org.test.App' if pid_known else None,
            pid=1234 if pid_known else None,
            start_time='99999' if pid_known else '',
            unique_window=True if pid_known else None,
        ),
        workspace_occupancy=p.WorkspaceOccupancyEvidence(p.EvidenceState.UNSUPPORTED, prov, epoch, rev, ts),
        output_placement=p.OutputPlacementEvidence(
            p.EvidenceState.KNOWN if plc_known else p.EvidenceState.UNSUPPORTED,
            prov, epoch, rev, ts, workspace_id=1 if plc_known else None,
            output='DP-1' if plc_known else '',
            window_id=1 if plc_known else None,
            pid=1234 if plc_known else None,
            start_time='99999' if plc_known else '',
            app_id='org.test.App' if plc_known else None,
        ),
        window_management=p.WindowManagementEvidence(
            p.EvidenceState.KNOWN if actions else p.EvidenceState.UNSUPPORTED,
            prov, epoch, rev, ts, lifetime=life, supported_actions=actions,
        ),
        source_health=((prov.name, epoch, health),),
        live_revision=lambda ep, r: ep == epoch and r == rev,
    )


class Phase7D6UniversalTests(unittest.TestCase):
    @patch('providers.time.monotonic', return_value=400.0)
    def test_authorize_reconciled_accepts_unknown_provider_and_cow_snapshots(self, _clock):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            life = p.ObjectLifetime('unknown-smithay-wm', 1, 42, 1)
            win_old = wb.Toplevel(42, lifetime=life)
            win_old.app_id = 'org.test.App'
            win_old.activated = True
            # Copy-on-write snapshot: distinct Python object, identical ObjectLifetime.
            win_new = copy(win_old)
            win_new.title = 'Updated Title'
            self.assertIsNot(win_old, win_new)

            d.window = win_old
            snap = _generic_snapshot('unknown-smithay-wm', life=life, ts=100.0)
            bridge = Mock()
            bridge.evidence_snapshot.return_value = snap
            bridge.focused_window.return_value = win_new
            d.wayland = bridge

            # Zero compositor-name or WLR branding required.
            d._authorize_reconciled(p.OperationKind.WINDOW_MANAGEMENT, 'maximize')

            # The 300-second-old observation is valid only while its exact
            # live revision is attested, independent of runner uptime.
            bridge.evidence_snapshot.return_value = replace(
                snap, live_revision=lambda _ep, _rev: False)
            with self.assertRaisesRegex(p.Refused, '^stale_snapshot$'):
                d._authorize_reconciled(p.OperationKind.WINDOW_MANAGEMENT, 'maximize')
            bridge.evidence_snapshot.return_value = snap

            # Unsupported action still fails closed.
            with self.assertRaises(p.Refused) as ctx:
                d._authorize_reconciled(p.OperationKind.WINDOW_MANAGEMENT, 'fullscreen')
            self.assertEqual(str(ctx.exception), 'unsupported_action')

            # Cold discovery without PID/placement still fails closed.
            with self.assertRaises(p.Refused):
                d._authorize_reconciled(p.OperationKind.COLD_DISCOVERY)

            # Retired/different lifetime fails closed even for same numeric handle.
            win_reused = wb.Toplevel(42, lifetime=p.ObjectLifetime('unknown-smithay-wm', 1, 42, 2))
            bridge.focused_window.return_value = win_reused
            with self.assertRaises(p.Refused) as ctx2:
                d._authorize_reconciled(p.OperationKind.WINDOW_MANAGEMENT, 'maximize')
            self.assertEqual(str(ctx2.exception), 'window_changed')

    def test_progressive_capability_levels_a_b_c_d(self):
        # Level A: full automatic (focus + PID + placement + WM).
        self.assertEqual(
            p.classify_capability_level({
                p.Capability.ACTIVE_WINDOW, p.Capability.WINDOW_MANAGEMENT,
                p.Capability.PROCESS_IDENTITY, p.Capability.OUTPUT_PLACEMENT,
            }),
            p.CapabilityLevel.A,
        )
        # Level B: WLR-only unknown compositor (no IPC/PID/placement).
        self.assertEqual(
            p.classify_capability_level({
                p.Capability.ACTIVE_WINDOW, p.Capability.WINDOW_MANAGEMENT,
                p.Capability.WINDOW_ENUMERATION,
            }),
            p.CapabilityLevel.B,
        )
        # Level D: ext-foreign-toplevel-list only (no active focus, no manual exporter).
        self.assertEqual(
            p.classify_capability_level({
                p.Capability.WINDOW_ENUMERATION, p.Capability.TOPLEVEL_LIST,
            }),
            p.CapabilityLevel.D,
        )
        # Level C: explicit manual exporter or accessible-only focus.
        self.assertEqual(
            p.classify_capability_level({p.Capability.TOPLEVEL_LIST}, has_manual_exporter=True),
            p.CapabilityLevel.C,
        )
        self.assertEqual(
            p.classify_capability_level((), has_accessible_focus=True),
            p.CapabilityLevel.C,
        )
        # Level D: no protocols at all.
        self.assertEqual(p.classify_capability_level(()), p.CapabilityLevel.D)

    def test_features_report_level_b_and_clear_manual_exporter_on_vanish(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d._ready = True
            d.registrar = Mock(owned=True)
            d.store = Mock(mappings={})
            d.keyer = Mock(available=Mock(return_value=False))
            bridge = Mock()
            bridge.has_toplevels.return_value = True
            bridge.manager_version = 2
            bridge.capabilities.return_value = {
                'connectionState': 'ready',
                'connectionEpoch': 1,
                'capabilitySet': ['active_window', 'window_enumeration', 'window_management'],
                'workspaceAdapter': None,
                'epoch': 1,
                'health': 'known',
            }
            d.wayland = bridge

            feats = d._features()
            self.assertEqual(feats['capabilityLevel'], 'B')
            self.assertEqual(feats['capabilityMode'], 'protocol')
            self.assertFalse(feats['discoverySupported'])
            self.assertTrue(feats['windowControlsSupported'])
            self.assertFalse(feats['manualSelection'])

            # Simulate Level C manual exporter vanishing from D-Bus.
            d._manual_exporter = {'sender': ':1.42', 'menu_path': '/com/canonical/menu', 'app_id': 'org.test.App'}
            d.reader = Mock(stopped=False)
            d.reader.empty.return_value = False
            bridge.capabilities.return_value['capabilitySet'] = ['toplevel_list']
            bridge.has_toplevels.return_value = False
            self.assertEqual(d._features()['capabilityLevel'], 'C')
            self.assertTrue(d._features()['manualSelection'])
            d._publish_capabilities = Mock()
            d._bus_name_vanished(':1.42', ':1.42', '')
            self.assertIsNone(d._manual_exporter)
            self.assertEqual(d._features()['capabilityLevel'], 'D')

    def test_live_nested_niri_as_unknown_ipc_less_compositor(self):
        if os.environ.get('GM_LIVE_UNKNOWN_7D6') != '1':
            self.skipTest('set GM_LIVE_UNKNOWN_7D6=1 to run IPC-less unknown-compositor check')
        if not shutil.which('niri') or not shutil.which('Xvfb'):
            self.skipTest('niri/Xvfb unavailable')
        tmp = tempfile.mkdtemp(prefix='gm-7d6-unknown-')
        run = os.path.join(tmp, 'run')
        home = os.path.join(tmp, 'home')
        data = os.path.join(tmp, 'data')
        empty_bin = os.path.join(tmp, 'empty-bin')
        for folder in (run, home, data, empty_bin):
            os.makedirs(folder, mode=0o700)
        cfg = os.path.join(tmp, 'niri.kdl')
        Path(cfg).write_text('animations { off; }\n')

        env = dict(os.environ)
        for k in ('WAYLAND_DISPLAY', 'NIRI_SOCKET', 'SWAYSOCK', 'HYPRLAND_INSTANCE_SIGNATURE',
                  'DBUS_SESSION_BUS_ADDRESS', 'AT_SPI_BUS_ADDRESS', 'GLOBAL_MENU_FOCUS_PROVIDER'):
            env.pop(k, None)
        env.update(
            HOME=home, XDG_RUNTIME_DIR=run,
            XDG_CONFIG_HOME=os.path.join(home, '.config'),
            XDG_DATA_HOME=os.path.join(home, '.local/share'),
            XDG_CACHE_HOME=os.path.join(home, '.cache'),
            DISPLAY=':97', LIBGL_ALWAYS_SOFTWARE='1', WLR_RENDERER='pixman',
            XDG_CURRENT_DESKTOP='unknown-wm', GDK_BACKEND='wayland', NO_AT_BRIDGE='1',
        )
        repo = Path(__file__).resolve().parent.parent
        xvfb = niri = None
        try:
            xvfb = subprocess.Popen(['Xvfb', ':97', '-screen', '0', '1024x768x24', '-nolisten', 'tcp'],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.5)
            niri = subprocess.Popen(['niri', '-c', cfg], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            wls = []
            for _ in range(50):
                wls = [x for x in Path(run).glob('wayland-*') if not x.name.endswith('.lock')]
                if wls:
                    break
                time.sleep(0.1)
            self.assertTrue(wls)

            # Strip ALL compositor IPC env vars from the whole session and hide
            # compositor CLIs specifically from the daemon process PATH.
            dbus_bin = shutil.which('dbus-run-session')
            self.assertIsNotNone(dbus_bin)
            daemon_env = dict(env)
            daemon_env['WAYLAND_DISPLAY'] = wls[0].name
            app_path = env.get('PATH', '')
            inner = r'''
import http.client, json, os, select, subprocess, sys, threading, time
from pathlib import Path

repo, data, empty_bin, app_path = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
def post(port, token, path, body):
    c = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        c.request('POST', path, json.dumps(body), {'Content-Type':'application/json','X-GlobalMenu-Token':token})
        return json.loads(c.getresponse().read())
    finally:
        c.close()

d_env = dict(os.environ, PATH=empty_bin)
a_env = dict(os.environ, PATH=app_path)
daemon = subprocess.Popen(
    [sys.executable, '-u', str(Path(repo, 'daemon/globalmenu_daemon.py')),
     '--data', data, '--shortcuts', str(Path(repo, 'daemon/shortcuts/apps'))],
    env=d_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
)
app1 = app2 = None
try:
    assert select.select([daemon.stdout], [], [], 8)[0]
    hello = json.loads(daemon.stdout.readline())
    port, token = hello['port'], hello['token']
    latest = {'caps': hello.get('features', {}), 'menu': {}}
    stop = threading.Event()
    def drain():
        while not stop.is_set():
            if not select.select([daemon.stdout], [], [], 0.05)[0]:
                continue
            line = daemon.stdout.readline()
            if not line: break
            try:
                m = json.loads(line)
                if m.get('type') == 'capabilities': latest['caps'] = m.get('features', {})
                elif m.get('type') == 'menu': latest['menu'] = m
            except ValueError: pass
    threading.Thread(target=drain, daemon=True).start()

    script = "import gi; gi.require_version('Gtk','3.0'); from gi.repository import Gtk; w=Gtk.Window(title='DupUnknown'); w.set_default_size(400,260); w.show_all(); Gtk.main()"
    app1 = subprocess.Popen([sys.executable, '-c', script], env=a_env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    app2 = subprocess.Popen([sys.executable, '-c', script], env=a_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.monotonic() + 8.0
    while time.monotonic() < end and (latest['caps'].get('capabilityLevel') != 'B' or not latest['menu'].get('windowId') or latest['menu'].get('source') != 'fallback'):
        time.sleep(0.05)
    caps = latest['caps']
    assert caps.get('capabilityLevel') == 'B', caps
    assert caps.get('capabilityMode') == 'protocol', caps
    assert caps.get('discoverySupported') is False, caps
    assert caps.get('windowControlsSupported') is True, caps
    assert caps.get('workspaceAdapter') is None, caps
    # HUD search works without compositor IPC.
    hud = post(port, token, '/hud-search', {
        'query': 'maximize', 'epoch': 1, 'mode': 'search',
        'windowId': latest['menu'].get('windowId'), 'menuId': latest['menu'].get('id'),
    })
    assert hud.get('ok') is True, (hud, latest['menu'], app1.poll(), daemon.poll())
    # Generic fallback window control executes with zero compositor IPC.
    win_cmd = post(port, token, '/cmd', {
        'cmd': 'activate', 'id': latest['menu'].get('id'),
        'key': 'Window  »  Maximize',
    })
    assert win_cmd.get('ok') is True, (win_cmd, latest['menu'].get('id'))
    stop.set()
    print(json.dumps({'ok': True, 'level': caps['capabilityLevel'], 'mode': caps['capabilityMode'], 'source': latest['menu'].get('source'), 'hud_ok': hud.get('ok'), 'win_cmd_ok': win_cmd.get('ok')}))
finally:
    for proc in (app1, app2, daemon):
        if proc and proc.poll() is None:
            proc.terminate()
            try: proc.wait(timeout=3)
            except subprocess.TimeoutExpired: proc.kill()
'''
            res = subprocess.run(
                [dbus_bin, '--', sys.executable, '-c', inner, str(repo), data, empty_bin, app_path],
                env=daemon_env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            payload = json.loads(res.stdout.strip().splitlines()[-1])
            self.assertTrue(payload['ok'])
            self.assertEqual(payload['level'], 'B')
            self.assertEqual(payload['mode'], 'protocol')
            self.assertEqual(payload['source'], 'fallback')
            self.assertTrue(payload['hud_ok'])
        finally:
            for proc in (niri, xvfb):
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
