"""Phase 8B.1 regression tests: compatibility assessment, safe overrides and restore."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import compat_setup as cs
from test_daemon import gmd


def _make_fake_proc(base, pid, *, flatpak=None, has_atspi=False, appimage=None,
                    exe_target='/usr/bin/example-browser', cmdline=b'example-browser\x00',
                    maps=b'', asar=False):
    root = Path(base) / str(pid)
    root.mkdir(parents=True, exist_ok=True)
    if flatpak:
        fp = root / 'root' / '.flatpak-info'
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(f'[Application]\nname={flatpak}\n[Instance]\napp-commit={"a"*64}\n')
        if has_atspi:
            # Cannot mknod socket easily in temp dir; create marker and test stat separately.
            (root / 'root' / 'run' / 'flatpak').mkdir(parents=True, exist_ok=True)
    env_bytes = f'APPIMAGE={appimage}\x00'.encode() if appimage else b'PATH=/usr/bin\x00'
    (root / 'environ').write_bytes(env_bytes)
    (root / 'cmdline').write_bytes(cmdline)
    (root / 'maps').write_bytes(maps)
    exe_link = root / 'exe'
    exe_link.symlink_to(exe_target)
    if asar:
        asar_path = Path(exe_target).parent / 'resources' / 'app.asar'
        asar_path.parent.mkdir(parents=True, exist_ok=True)
        asar_path.write_bytes(b'asar')
    return Path(base)


class Phase8B1CompatSetupTests(unittest.TestCase):
    def test_exec_parsing_flag_injection_and_forbidden_flags(self):
        out, changed = cs.inject_exec_flag(
            '"/opt/My App/bin" --existing=1 %U', cs.CHROMIUM_A11Y_FLAG)
        self.assertTrue(changed)
        self.assertIn(cs.CHROMIUM_A11Y_FLAG, out)
        self.assertIn('"/opt/My App/bin"', out)
        self.assertIn('%U', out)
        self.assertIn('--existing=1', out)
        # Idempotent: injecting twice does not duplicate flag.
        out2, changed2 = cs.inject_exec_flag(out, cs.CHROMIUM_A11Y_FLAG)
        self.assertFalse(changed2)
        self.assertEqual(out2, out)
        # Forbidden flags always refused.
        for bad in cs.FORBIDDEN_FLAGS:
            with self.assertRaises(ValueError):
                cs.inject_exec_flag('/usr/bin/app %U', bad)
        # Malformed quoting / control chars refused.
        with self.assertRaises(ValueError):
            cs.inject_exec_flag('"/unclosed', cs.CHROMIUM_A11Y_FLAG)
        with self.assertRaises(ValueError):
            cs.inject_exec_flag('/usr/bin/app\nrm -rf /', cs.CHROMIUM_A11Y_FLAG)

    def test_desktop_override_preserves_metadata_idempotent_and_safe_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            sys_apps = tmp_p / 'sys' / 'applications'
            user_data = tmp_p / 'user_data'
            data_dir = tmp_p / 'plugin_data'
            sys_apps.mkdir(parents=True)
            user_data.mkdir(parents=True)
            data_dir.mkdir(parents=True)
            sys_entry = sys_apps / 'org.example.Browser.desktop'
            original_sys = (
                '[Desktop Entry]\n'
                'Name=Example Browser\n'
                'Icon=example-browser\n'
                'MimeType=text/html;\n'
                'StartupWMClass=org.example.Browser\n'
                'Exec=/opt/example/chrome-app --enable-features=Foo %U\n'
                'Actions=NewWindow;\n\n'
                '[Desktop Action NewWindow]\n'
                'Name=New Window\n'
                'Exec=/opt/example/chrome-app --new-window\n'
            )
            sys_entry.write_text(original_sys)
            fake_exe = tmp_p / 'opt' / 'example' / 'chrome-app'
            fake_exe.parent.mkdir(parents=True)
            fake_exe.write_bytes(b'bin')
            proc = _make_fake_proc(tmp_p / 'proc', 1234, exe_target=str(fake_exe), asar=True)
            env = {'XDG_DATA_HOME': str(user_data), 'XDG_DATA_DIRS': str(tmp_p / 'sys')}
            target = (1, 'org.example.Browser', 1234, '55555')

            with patch.object(cs.compatibility, '_start_time', return_value='55555'):
                # Assess reports setup_available.
                a = cs.assess_compatibility(data_dir, target, env=env, proc=proc)
                self.assertEqual(a['status'], 'setup_available')
                self.assertEqual(a['setupMethod'], 'desktop_entry')
                self.assertEqual(a['toolkit'], 'chromium_electron')

                # Apply creates user override only, leaves system entry untouched.
                res1 = cs.apply_setup(data_dir, target, env=env, proc=proc)
                self.assertTrue(res1['ok'])
                self.assertEqual(res1['status'], 'applied')
                self.assertTrue(res1['restartRequired'])
                self.assertEqual(sys_entry.read_text(), original_sys)
                override = user_data / 'applications' / 'org.example.Browser.desktop'
                text = override.read_text()
                self.assertIn(cs.CHROMIUM_A11Y_FLAG, text)
                self.assertIn('Icon=example-browser', text)
                self.assertIn('MimeType=text/html;', text)
                self.assertIn('[Desktop Action NewWindow]', text)
                self.assertNotIn('--no-sandbox', text)

                # Repeated setup is idempotent.
                res2 = cs.apply_setup(data_dir, target, env=env, proc=proc)
                self.assertTrue(res2['ok'])
                self.assertEqual(res2['status'], 'already_applied')
                self.assertEqual(text.count(cs.CHROMIUM_A11Y_FLAG), 1)

                # User edit blocks both overwrite and destructive restore.
                override.write_text(text + '# user custom comment\n')
                self.assertEqual(cs.apply_setup(data_dir, target, env=env, proc=proc)['error'], 'user_modified')
                self.assertEqual(cs.restore_setup(data_dir, 'org.example.Browser', env=env)['error'], 'user_modified')
                self.assertIn('# user custom comment', override.read_text())

                # Restore works cleanly when file matches our applied hash.
                override.write_text(text)
                res_r = cs.restore_setup(data_dir, 'org.example.Browser', env=env)
                self.assertTrue(res_r['ok'])
                self.assertEqual(res_r['status'], 'restored')
                self.assertFalse(override.exists())

    def test_symlink_traversal_and_stale_pid_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            user_apps = tmp_p / 'user_data' / 'applications'
            sys_apps = tmp_p / 'sys' / 'applications'
            data_dir = tmp_p / 'plugin_data'
            user_apps.mkdir(parents=True)
            sys_apps.mkdir(parents=True)
            data_dir.mkdir(parents=True)
            self.assertIsNone(cs._safe_desktop_id('../evil.desktop'))
            self.assertIsNone(cs._safe_desktop_id('sub/evil.desktop'))
            self.assertIsNone(cs._safe_flatpak_id('../bad'))

            # Pre-existing symlink target in user_apps must be refused.
            victim = tmp_p / 'victim.desktop'
            victim.write_text('[Desktop Entry]\nExec=/usr/bin/chrome-app\n')
            (sys_apps / 'org.example.Link.desktop').write_text('[Desktop Entry]\nExec=/usr/bin/chrome-app\n')
            (user_apps / 'org.example.Link.desktop').symlink_to(victim)
            proc = _make_fake_proc(tmp_p / 'proc', 2222, exe_target='/usr/bin/chrome-app')
            env = {'XDG_DATA_HOME': str(tmp_p / 'user_data'), 'XDG_DATA_DIRS': str(tmp_p / 'sys')}
            target = (2, 'org.example.Link', 2222, '77777')

            with patch.object(cs.compatibility, '_start_time', return_value='77777'):
                res = cs.apply_setup(data_dir, target, env=env, proc=proc)
                self.assertFalse(res['ok'])
                self.assertIn(res['error'], ('unsafe_path', 'unsafe_symlink'))

            # Stale PID start_time refused.
            with patch.object(cs.compatibility, '_start_time', return_value='99999'):
                self.assertEqual(cs.apply_setup(data_dir, target, env=env, proc=proc)['error'], 'process_changed')
                self.assertEqual(cs.assess_compatibility(data_dir, target, env=env, proc=proc)['status'], 'unknown')

    def test_flatpak_minimal_override_and_restore_never_grants_broad_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            data_dir = tmp_p / 'plugin_data'
            data_dir.mkdir()
            proc = _make_fake_proc(tmp_p / 'proc', 3333, flatpak='org.example.ElectronApp', has_atspi=False)
            target = (3, 'org.example.ElectronApp', 3333, '12345')
            calls = []

            def fake_runner(argv):
                calls.append(argv)
                return subprocess.CompletedProcess(argv, 0, stdout=b'', stderr=b'')

            with patch.object(cs.compatibility, '_start_time', return_value='12345'):
                res = cs.apply_setup(data_dir, target, proc=proc, flatpak_runner=fake_runner)
                self.assertTrue(res['ok'])
                self.assertEqual(res['method'], 'flatpak_override')
                self.assertEqual(calls[0], ['flatpak', 'override', '--user', '--show', 'org.example.ElectronApp'])
                self.assertEqual(calls[1], ['flatpak', 'override', '--user', '--talk-name=org.a11y.Bus', 'org.example.ElectronApp'])
                self.assertFalse(any('--filesystem=' in a or '--no-sandbox' in a for cmd in calls for a in cmd))

                res_r = cs.restore_setup(data_dir, 'org.example.ElectronApp', flatpak_runner=fake_runner)
                self.assertTrue(res_r['ok'])
                self.assertEqual(calls[2], ['flatpak', 'override', '--user', '--no-talk-name=org.a11y.Bus', 'org.example.ElectronApp'])

    def test_daemon_requires_explicit_confirmation_for_setup_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d.out = gmd.StdoutBridge()
            d.target = (1, 'org.example.App', os.getpid(), '123')
            self.assertFalse(d.handle_command({'cmd': 'applyCompatibility', 'id': d.out.tree_seq}))
            self.assertFalse(d.handle_command({'cmd': 'restoreCompatibility', 'id': d.out.tree_seq}))

    def test_appimage_detection_and_runtime_a11y_activation(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _make_fake_proc(tmp, 4444, appimage='/home/user/AppImages/example.AppImage')
            info = cs.detect_packaging(4444, proc=proc)
            self.assertEqual(info['packaging'], 'appimage')
            self.assertEqual(info['appimage_path'], '/home/user/AppImages/example.AppImage')

        mock_bus = Mock()
        mock_obj = Mock()
        mock_obj.Get.return_value = True
        mock_bus.get_object.return_value = mock_obj
        with patch('dbus.Interface', return_value=mock_obj), \
                patch('dbus.Boolean', side_effect=bool, create=True):
            res = cs.try_runtime_a11y_activation(mock_bus)
            self.assertTrue(res['ok'])
            mock_obj.Set.assert_called_once()
            self.assertEqual(mock_obj.Set.call_args.args[:2], ('org.a11y.Status', 'IsEnabled'))


if __name__ == '__main__':
    unittest.main()
