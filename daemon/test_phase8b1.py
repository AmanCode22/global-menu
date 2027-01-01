"""Phase 8B.1 regression tests: compatibility assessment, safe overrides and restore."""
import os
from pathlib import Path
import socket
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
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
            socket_path = root / 'root' / 'run' / 'flatpak' / 'at-spi-bus'
            socket_path.parent.mkdir(parents=True, exist_ok=True)
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(socket_path))
            listener.close()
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
    def test_exec_injection_preserves_raw_argument_tail(self):
        line = r'"/opt/My App/chrome" "" "literal\\\\backslash" -- %U'
        out, changed = cs.inject_exec_flag(line, cs.CHROMIUM_A11Y_FLAG)
        self.assertTrue(changed)
        self.assertEqual(out, line.replace(
            '"/opt/My App/chrome"', '"/opt/My App/chrome" ' + cs.CHROMIUM_A11Y_FLAG, 1))

    def test_flatpak_launcher_inserts_options_in_correct_argument_domain(self):
        app_id = 'org.example.App'
        raw = (
            b'[Desktop Entry]\nExec=/usr/bin/flatpak run --branch=stable --command=app '
            b'--file-forwarding org.example.App @@u %U @@\n'
            b'[Desktop Action Other]\nExec=/usr/bin/flatpak run --command=helper '
            b'org.example.App %U\n')
        with patch.object(cs.shutil, 'which', return_value='/usr/bin/flatpak'):
            rewritten, changed = cs.rewrite_flatpak_desktop_entry(
                raw, app_id, enable_bus=True, renderer=True)
            self.assertTrue(changed)
            self.assertIn(b'--file-forwarding --a11y-bus --talk-name=org.a11y.Bus '
                          b'org.example.App --force-renderer-accessibility @@u %U @@', rewritten)
            self.assertIn(b'--command=helper --a11y-bus org.example.App %U', rewritten)
            again, changed = cs.rewrite_flatpak_desktop_entry(
                rewritten, app_id, enable_bus=True, renderer=True)
            self.assertFalse(changed)
            self.assertEqual(again, rewritten)

    def test_flatpak_export_symlink_is_read_only_and_contained(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'flatpak'
            exports = root / 'exports' / 'share' / 'applications'
            exports.mkdir(parents=True)
            app = 'org.example.App'
            deployment = (root / 'app' / app / 'x86_64' / 'stable' / 'commit'
                          / 'export' / 'share' / 'applications')
            deployment.mkdir(parents=True)
            source = deployment / (app + '.desktop')
            raw = b'[Desktop Entry]\nExec=/usr/bin/flatpak run org.example.App\n'
            source.write_bytes(raw)
            link = exports / source.name
            link.symlink_to(source)
            self.assertEqual(cs._read_desktop_candidate(link, exports, 'system'), raw)
            self.assertIsNone(cs._read_desktop_candidate(link, exports, 'user'))
            link.unlink()
            outside = Path(tmp) / source.name
            outside.write_bytes(raw)
            link.symlink_to(outside)
            self.assertIsNone(cs._read_desktop_candidate(link, exports, 'system'))

    def test_flatpak_missing_socket_can_use_verified_launcher_with_host_bus(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user_data = root / 'user'
            system_apps = root / 'system' / 'applications'
            system_apps.mkdir(parents=True)
            data_dir = root / 'plugin'
            app = 'org.example.App'
            source = system_apps / (app + '.desktop')
            raw = b'[Desktop Entry]\nExec=/usr/bin/flatpak run --file-forwarding org.example.App @@u %U @@\n'
            source.write_bytes(raw)
            target = (1, app, 123, '42')
            proc = _make_fake_proc(root / 'proc', 123, flatpak=app, has_atspi=False)
            env = {'XDG_DATA_HOME': str(user_data), 'XDG_DATA_DIRS': str(root / 'system')}
            with patch.object(cs.compatibility, '_start_time', return_value='42'), \
                    patch.object(cs.shutil, 'which', return_value='/usr/bin/flatpak'), \
                    patch.object(cs, '_a11y_status', return_value=(True, True)), \
                    patch.object(cs, 'detect_toolkit', return_value=('chromium_electron', False)):
                state = cs.assess_compatibility(data_dir, target, env=env, proc=proc)
                self.assertTrue(state['setupSupported'])
                self.assertFalse(state['functionalityVerified'])
                self.assertEqual(state['setupMethod'], 'desktop_entry')
                applied = cs.apply_setup(data_dir, target, env=env, proc=proc)
                self.assertTrue(applied['ok'], applied)
                override = user_data / 'applications' / source.name
                self.assertIn(b'--a11y-bus --talk-name=org.a11y.Bus org.example.App '
                              b'--force-renderer-accessibility',
                              override.read_bytes())
                self.assertFalse((user_data / 'flatpak').exists())
                self.assertEqual(source.read_bytes(), raw)
                restored = cs.restore_setup(data_dir, target, env=env, proc=proc)
                self.assertTrue(restored['ok'], restored)
                self.assertFalse(override.exists())

    def test_flatpak_policy_without_a11y_key_is_valid(self):
        def runner(argv):
            return subprocess.CompletedProcess(argv, 0, stdout=b'[Context]\nshared=network;\n')
        self.assertIsNone(cs._flatpak_show_policy(runner, 'org.example.App'))
        def malformed(argv):
            return subprocess.CompletedProcess(argv, 0, stdout=b'[invalid')
        with self.assertRaises(ValueError):
            cs._flatpak_show_policy(malformed, 'org.example.App')

    def test_flatpak_exported_file_forwarding_launcher(self):
        with patch.object(cs.shutil, 'which', return_value='/usr/bin/flatpak'):
            self.assertEqual(cs._flatpak_run_app([
                '/usr/bin/flatpak', 'run', '--branch=stable', '--arch=x86_64',
                '--command=app', '--file-forwarding', 'org.example.App',
                '@@u', '%U', '@@']), 'org.example.App')
            self.assertIsNone(cs._flatpak_run_app([
                '/usr/bin/flatpak', 'run', '--no-talk-name', 'org.example.App']))

    def test_corrupt_backup_is_not_treated_as_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = cs._backup_path(tmp, 'org.example.App')
            path.write_bytes(b'{bad')
            path.chmod(0o600)
            with self.assertRaises(ValueError):
                cs._read_backup(tmp, 'org.example.App')
            self.assertEqual(path.read_bytes(), b'{bad')

    def test_final_config_mutations_revalidate_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'override'
            path.write_bytes(b'original')
            path.chmod(0o600)
            with self.assertRaisesRegex(PermissionError, 'stale_request'):
                cs._replace_if_unchanged(path, b'new', b'original',
                                         authorize=lambda: False)
            self.assertEqual(path.read_bytes(), b'original')
            self.assertEqual(list(Path(tmp).iterdir()), [path])
            with self.assertRaisesRegex(PermissionError, 'stale_request'):
                cs._remove_if_unchanged(path, b'original', authorize=lambda: False)
            self.assertEqual(path.read_bytes(), b'original')

    def test_edit_during_final_approval_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'override'
            path.write_bytes(b'original')
            path.chmod(0o600)
            def approval():
                path.write_bytes(b'user edit')
                return True
            with self.assertRaisesRegex(PermissionError, 'user_modified'):
                cs._replace_if_unchanged(path, b'new', b'original', authorize=approval)
            self.assertEqual(path.read_bytes(), b'user edit')
            path.write_bytes(b'original')
            with self.assertRaisesRegex(PermissionError, 'user_modified'):
                cs._remove_if_unchanged(path, b'original', authorize=approval)
            self.assertEqual(path.read_bytes(), b'user edit')

    def test_compatibility_lock_serializes_aliases_and_times_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            with cs._setup_lock(tmp, 'org.example.One'):
                with patch.object(cs.time, 'monotonic', side_effect=[0.0, 2.0]):
                    with self.assertRaisesRegex(TimeoutError, 'setup_busy'):
                        with cs._setup_lock(tmp, 'org.example.Alias'):
                            self.fail('overlapping compatibility transaction')

    def test_failed_config_fsync_cleans_temporary_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'override'
            with patch.object(cs.os, 'fsync', side_effect=OSError('failed')):
                with self.assertRaises(OSError):
                    cs._replace_if_unchanged(path, b'new', None)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_packaging_probe_handles_unreadable_proc_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            with patch.object(cs.os, 'open', side_effect=PermissionError('denied')):
                result = cs.detect_packaging(123, proc=proc)
            self.assertEqual(result['packaging'], 'unknown')

    def test_restore_checks_hash_of_second_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / 'plugin'
            user_data = root / 'user'
            app_id = 'org.example.App'
            path = user_data / 'applications' / (app_id + '.desktop')
            path.parent.mkdir(parents=True, mode=0o700)
            user_data.chmod(0o700)
            path.write_bytes(b'new user edit')
            path.chmod(0o600)
            target = (1, app_id, 123, '42')
            record = {
                'schema': cs.COMPAT_SCHEMA, 'appId': app_id, 'method': 'desktop_entry',
                'desktopId': path.name, 'originalExists': False,
                'appliedSha256': cs.hashlib.sha256(b'old applied file').hexdigest(),
            }
            cs._write_backup(data_dir, app_id, record)
            with patch.object(cs.compatibility, '_start_time', return_value='42'), \
                    patch.object(cs, 'detect_packaging', return_value={'packaging': 'system'}), \
                    patch.object(cs, '_launcher_for_target', return_value=(
                        'user', path.name, path, b'old applied file', '/opt/chrome')), \
                    patch.object(cs, '_backup_file_state', return_value=(True, False, path)), \
                    patch.object(cs, '_private_file_state', return_value=(True, b'new user edit')), \
                    patch.object(cs, '_remove_if_unchanged') as remove:
                result = cs.restore_setup(data_dir, target, env={'XDG_DATA_HOME': str(user_data)})
                remove.assert_not_called()
            self.assertEqual(result['error'], 'user_modified')
            self.assertEqual(path.read_bytes(), b'new user edit')
            self.assertIsNotNone(cs._read_backup(data_dir, app_id))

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
        escaped, _ = cs.inject_exec_flag(
            r'/opt/My\ App/chrome --profile-directory=Default',
            cs.CHROMIUM_A11Y_FLAG)
        self.assertEqual(cs.parse_exec_line(escaped)[:2],
                         ['/opt/My App/chrome', cs.CHROMIUM_A11Y_FLAG])
        # Forbidden flags always refused.
        for bad in cs.FORBIDDEN_FLAGS:
            with self.assertRaises(ValueError):
                cs.inject_exec_flag('/usr/bin/app %U', bad)
        # Malformed quoting / control chars refused.
        with self.assertRaises(ValueError):
            cs.inject_exec_flag('"/unclosed', cs.CHROMIUM_A11Y_FLAG)
        with self.assertRaises(ValueError):
            cs.inject_exec_flag('/usr/bin/app\nrm -rf /', cs.CHROMIUM_A11Y_FLAG)
        with self.assertRaises(ValueError):
            cs.inject_exec_flag('/usr/bin/app %Z', cs.CHROMIUM_A11Y_FLAG)

    def test_desktop_override_preserves_metadata_idempotent_and_safe_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            sys_apps = tmp_p / 'sys' / 'applications'
            user_data = tmp_p / 'user_data'
            data_dir = tmp_p / 'plugin_data'
            sys_apps.mkdir(parents=True)
            user_data.mkdir(parents=True)
            user_data.chmod(0o700)
            data_dir.mkdir(parents=True)
            data_dir.chmod(0o700)
            sys_entry = sys_apps / 'org.example.Browser.desktop'
            original_sys = (
                '[Desktop Entry]\n'
                'Name=Example Browser\n'
                'Icon=example-browser\n'
                'MimeType=text/html;\n'
                'StartupWMClass=org.example.Browser\n'
                f'Exec={tmp_p}/opt/example/chrome-app --enable-features=Foo %U\n'
                'Actions=NewWindow;\n\n'
                '[Desktop Action NewWindow]\n'
                'Name=New Window\n'
                f'Exec={tmp_p}/opt/example/chrome-app --new-window\n'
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
                applied_state = cs.assess_compatibility(
                    data_dir, target, env=env, proc=proc)
                self.assertEqual(applied_state['status'], 'restart_required')
                self.assertTrue(applied_state['restartRequired'])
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
                self.assertEqual(text.count('Exec=' + str(fake_exe) + ' '
                                            + cs.CHROMIUM_A11Y_FLAG), 2)

                # User edit blocks both overwrite and destructive restore.
                override.write_text(text + '# user custom comment\n')
                self.assertEqual(cs.apply_setup(data_dir, target, env=env, proc=proc)['error'], 'user_modified')
                self.assertEqual(cs.restore_setup(
                    data_dir, target, env=env, proc=proc)['error'], 'user_modified')
                self.assertIn('# user custom comment', override.read_text())

                # Restore works cleanly when file matches our applied hash.
                override.write_text(text)
                res_r = cs.restore_setup(data_dir, target, env=env, proc=proc)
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
            (tmp_p / 'user_data').chmod(0o700)
            data_dir.mkdir(parents=True)
            data_dir.chmod(0o700)
            self.assertIsNone(cs._safe_desktop_id('../evil.desktop'))
            self.assertIsNone(cs._safe_desktop_id('sub/evil.desktop'))
            self.assertIsNone(cs._safe_flatpak_id('../bad'))

            # Pre-existing symlink target in user_apps must be refused.
            victim = tmp_p / 'victim.desktop'
            victim.write_text('[Desktop Entry]\nExec=/usr/bin/chrome-app\n')
            fake_exe = tmp_p / 'chrome-app'
            fake_exe.write_bytes(b'bin')
            (sys_apps / 'org.example.Link.desktop').write_text(
                f'[Desktop Entry]\nExec={fake_exe}\n')
            (user_apps / 'org.example.Link.desktop').symlink_to(victim)
            proc = _make_fake_proc(tmp_p / 'proc', 2222, exe_target=str(fake_exe))
            env = {'XDG_DATA_HOME': str(tmp_p / 'user_data'), 'XDG_DATA_DIRS': str(tmp_p / 'sys')}
            target = (2, 'org.example.Link', 2222, '77777')

            with patch.object(cs.compatibility, '_start_time', return_value='77777'):
                other_exe = tmp_p / 'different-chrome'
                other_exe.write_bytes(b'other')
                other_proc = _make_fake_proc(
                    tmp_p / 'proc', 2223, exe_target=str(other_exe))
                with patch.object(cs.compatibility, '_start_time', return_value='77778'):
                    mismatch = cs.apply_setup(
                        data_dir, (2, 'org.example.Link', 2223, '77778'),
                        env=env, proc=other_proc)
                self.assertEqual(mismatch['error'], 'launcher_identity_unverified')
                res = cs.apply_setup(data_dir, target, env=env, proc=proc)
                self.assertFalse(res['ok'])
                self.assertIn(res['error'], ('unsafe_path', 'unsafe_symlink'))

            # Stale PID start_time refused.
            with patch.object(cs.compatibility, '_start_time', return_value='99999'):
                self.assertIn(cs.apply_setup(data_dir, target, env=env, proc=proc)['error'],
                              ('process_changed', 'no_verified_target'))
                self.assertEqual(cs.assess_compatibility(data_dir, target, env=env, proc=proc)['status'], 'unknown')

    def test_flatpak_minimal_override_and_restore_never_grants_broad_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            user_data = tmp_p / 'user_data'
            user_apps = user_data / 'applications'
            user_apps.mkdir(parents=True)
            user_data.chmod(0o700)
            data_dir = tmp_p / 'plugin_data'
            data_dir.mkdir()
            data_dir.chmod(0o700)
            flatpak_bin = tmp_p / 'bin' / 'flatpak'
            flatpak_bin.parent.mkdir()
            flatpak_bin.write_bytes(b'fake flatpak')
            (user_apps / 'org.example.ElectronApp.desktop').write_text(
                f'[Desktop Entry]\nExec={flatpak_bin} run org.example.ElectronApp %U\n')
            proc = _make_fake_proc(tmp_p / 'proc', 3333, flatpak='org.example.ElectronApp', has_atspi=True)
            target = (3, 'org.example.ElectronApp', 3333, '12345')
            calls = []
            override = user_data / 'flatpak' / 'overrides' / 'org.example.ElectronApp'
            original = (
                b'[Context]\nshared=network;\n\n'
                b'[Session Bus Policy]\norg.a11y.Bus=none\n')
            override.parent.mkdir(parents=True)
            override.parent.parent.chmod(0o700)
            override.parent.chmod(0o700)
            override.write_bytes(original)
            override.chmod(0o600)

            def fake_runner(argv):
                calls.append(argv)
                output = override.read_bytes() if override.exists() else b''
                return subprocess.CompletedProcess(argv, 0, stdout=output, stderr=b'')

            with patch.object(cs.compatibility, '_start_time', return_value='12345'):
                with patch.object(cs.shutil, 'which', return_value=str(flatpak_bin)):
                    res = cs.apply_setup(
                        data_dir, target,
                        env={'XDG_DATA_HOME': str(user_data),
                             'PATH': str(flatpak_bin.parent)},
                        proc=proc, flatpak_runner=fake_runner)
                self.assertTrue(res['ok'])
                self.assertEqual(res['method'], 'flatpak_override')
                self.assertTrue(res['restartRequired'])
                self.assertEqual(calls[0], ['flatpak', 'override', '--user', '--show', 'org.example.ElectronApp'])
                self.assertEqual(cs._parse_flatpak_policy(override.read_text()),
                                 'talk')
                self.assertTrue(all('--talk-name=org.a11y.Bus' not in cmd for cmd in calls))
                self.assertFalse(any('--filesystem=' in a or '--no-sandbox' in a for cmd in calls for a in cmd))

                with patch.object(cs.shutil, 'which', return_value=str(flatpak_bin)):
                    res_r = cs.restore_setup(
                        data_dir, target,
                        env={'XDG_DATA_HOME': str(user_data),
                             'PATH': str(flatpak_bin.parent)}, proc=proc)
                self.assertTrue(res_r['ok'])
                self.assertEqual(override.read_bytes(), original)
                override.unlink()
                with patch.object(cs.shutil, 'which', return_value=str(flatpak_bin)):
                    applied = cs.apply_setup(
                        data_dir, target,
                        env={'XDG_DATA_HOME': str(user_data),
                             'PATH': str(flatpak_bin.parent)},
                        proc=proc, flatpak_runner=fake_runner)
                    restored = cs.restore_setup(
                        data_dir, target,
                        env={'XDG_DATA_HOME': str(user_data),
                             'PATH': str(flatpak_bin.parent)}, proc=proc)
                self.assertTrue(applied['ok'])
                self.assertTrue(restored['ok'])
                self.assertFalse(override.exists())
                own_policy = b'[Session Bus Policy]\norg.a11y.Bus=own\n'
                override.write_bytes(own_policy)
                override.chmod(0o600)
                with patch.object(cs.shutil, 'which', return_value=str(flatpak_bin)):
                    applied = cs.apply_setup(
                        data_dir, target,
                        env={'XDG_DATA_HOME': str(user_data),
                             'PATH': str(flatpak_bin.parent)},
                        proc=proc, flatpak_runner=fake_runner)
                self.assertTrue(applied['ok'])
                self.assertEqual(cs._parse_flatpak_policy(override.read_text()),
                                 'talk')
                with patch.object(cs.shutil, 'which', return_value=str(flatpak_bin)):
                    restored = cs.restore_setup(
                        data_dir, target,
                        env={'XDG_DATA_HOME': str(user_data),
                             'PATH': str(flatpak_bin.parent)}, proc=proc)
                self.assertTrue(restored['ok'])
                self.assertEqual(override.read_bytes(), own_policy)

                (Path(proc) / str(target[2]) / 'root' / 'run' / 'flatpak'
                 / 'at-spi-bus').unlink()
                assessment = cs.assess_compatibility(
                    data_dir, target, env={'XDG_DATA_HOME': str(user_data),
                                            'PATH': str(flatpak_bin.parent)},
                    proc=proc)
                self.assertEqual(assessment['status'], 'unsupported')
                self.assertFalse(assessment['setupSupported'])
                with patch.object(cs.shutil, 'which', return_value=str(flatpak_bin)):
                    blocked = cs.apply_setup(
                        data_dir, target,
                        env={'XDG_DATA_HOME': str(user_data),
                             'PATH': str(flatpak_bin.parent)},
                        proc=proc, flatpak_runner=fake_runner)
                self.assertEqual(blocked['error'], 'flatpak_atspi_unavailable')

    def test_flatpak_policy_parser_requires_exact_key(self):
        self.assertEqual(cs._parse_flatpak_policy(
            '[Session Bus Policy]\norg.a11y.Bus=talk\n'), 'talk')
        self.assertEqual(cs._parse_flatpak_policy(
            '[Session Bus Policy]\norg.a11y.Bus=none\n'), 'none')
        self.assertIsNone(cs._parse_flatpak_policy(
            '[Session Bus Policy]\norg.a11y.Bus.extra=talk\n'))
        self.assertIsNone(cs._parse_flatpak_policy(
            '[Context]\nshared=org.a11y.Bus=talk\n'))

    def test_exec_setup_refuses_unverified_wrappers_and_dbus_activation(self):
        with self.assertRaises(ValueError):
            cs.rewrite_desktop_entry(
                b'[Desktop Entry]\nExec=/usr/bin/env APP=1 /usr/bin/chrome\n',
                cs.CHROMIUM_A11Y_FLAG)
        with self.assertRaises(ValueError):
            cs.rewrite_desktop_entry(
                b'[Desktop Entry]\nDBusActivatable=true\nExec=/usr/bin/chrome\n',
                cs.CHROMIUM_A11Y_FLAG)
        with self.assertRaises(ValueError):
            cs.rewrite_desktop_entry(
                b'[Desktop Entry]\nDBusActivatable=maybe\nExec=/usr/bin/chrome\n',
                cs.CHROMIUM_A11Y_FLAG)
        rewritten, changed = cs.rewrite_desktop_entry(
            b'[Desktop Entry]\nExec=/usr/bin/chrome\nActions=Other;\n'
            b'[Desktop Action Other]\nName=Other\nExec=/usr/bin/other\n',
            cs.CHROMIUM_A11Y_FLAG)
        self.assertTrue(changed)
        self.assertIn(b'Exec=/usr/bin/other\n', rewritten)
        self.assertEqual(rewritten.count(cs.CHROMIUM_A11Y_FLAG.encode()), 1)

    def test_verified_env_launcher_preserves_assignments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            executable = root / 'chrome'
            executable.write_bytes(b'fake')
            proc = _make_fake_proc(root / 'proc', 123, exe_target=str(executable))
            raw = (f'[Desktop Entry]\nExec=/usr/bin/env APP=1 {executable} %U\n'
                   f'[Desktop Action Other]\nExec=/usr/bin/env APP=2 {executable} --new-window\n'
                   '[Desktop Action Helper]\nExec=/usr/bin/other\n').encode()
            target = (1, 'org.example.App', 123, '42')
            self.assertEqual(cs._desktop_launcher_identity(
                raw, target, {'packaging': 'system'}, proc), str(executable))
            updated, changed = cs.rewrite_desktop_entry(
                raw, cs.CHROMIUM_A11Y_FLAG, allow_env=True)
            self.assertTrue(changed)
            self.assertIn(f'APP=1 {executable} --force-renderer-accessibility %U'.encode(), updated)
            self.assertIn(f'APP=2 {executable} --force-renderer-accessibility --new-window'.encode(), updated)
            self.assertIn(b'Exec=/usr/bin/other\n', updated)
            self.assertIsNone(cs._exec_program(
                ['/usr/bin/env', '-S', '/usr/bin/chrome'], allow_env=True))

    def test_system_launcher_update_is_detected_without_overwriting_user_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps = root / 'system' / 'applications'
            apps.mkdir(parents=True)
            app = 'org.example.App'
            entry = apps / (app + '.desktop')
            old = b'[Desktop Entry]\nExec=/opt/chrome %U\n'
            entry.write_bytes(old)
            backup = {'method': 'desktop_entry', 'desktopId': entry.name,
                      'sourceScope': 'system', 'sourceSha256': cs.hashlib.sha256(old).hexdigest(),
                      'build': 'old'}
            env = {'XDG_DATA_HOME': str(root / 'user'), 'XDG_DATA_DIRS': str(root / 'system')}
            self.assertFalse(cs._outdated_launcher(backup, 'old', env))
            entry.write_bytes(old + b'Name=Updated\n')
            self.assertTrue(cs._outdated_launcher(backup, 'old', env))
            self.assertTrue(cs._outdated_launcher(backup, 'new', env))
            self.assertFalse((root / 'user').exists())

    def test_desktop_setup_recovers_failed_writes_rechecks_authorization_and_serializes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            system_apps = root / 'system' / 'applications'
            user_data = root / 'user_data'
            system_apps.mkdir(parents=True)
            user_data.mkdir()
            user_data.chmod(0o700)
            data_dir = root / 'plugin_data'
            data_dir.mkdir()
            data_dir.chmod(0o700)
            executable = root / 'chrome'
            executable.write_bytes(b'chrome')
            (system_apps / 'org.example.Browser.desktop').write_text(
                f'[Desktop Entry]\nExec={executable} %U\n')
            proc = _make_fake_proc(root / 'proc', 5555, exe_target=str(executable),
                                   asar=True)
            env = {'XDG_DATA_HOME': str(user_data),
                   'XDG_DATA_DIRS': str(root / 'system')}
            target = (1, 'org.example.Browser', 5555, '88888')
            override = user_data / 'applications' / 'org.example.Browser.desktop'

            with patch.object(cs.compatibility, '_start_time', return_value='88888'):
                with patch.object(cs, '_write_backup', side_effect=OSError('backup failed')):
                    failed = cs.apply_setup(data_dir, target, env=env, proc=proc)
                self.assertFalse(failed['ok'])
                self.assertFalse(override.exists())

                with patch.object(cs, '_replace_if_unchanged',
                                  side_effect=OSError('write failed')):
                    failed_write = cs.apply_setup(
                        data_dir, target, env=env, proc=proc)
                self.assertEqual(failed_write['error'], 'write_failed')
                self.assertFalse(override.exists())
                self.assertIsNone(cs._read_backup(data_dir, target[1]))

                original_write = cs._write_backup
                calls = []
                def fail_applied_record(*args):
                    calls.append(args)
                    if len(calls) == 2:
                        raise OSError('post-write backup failure')
                    return original_write(*args)
                with patch.object(cs, '_write_backup', side_effect=fail_applied_record):
                    interrupted = cs.apply_setup(data_dir, target, env=env, proc=proc)
                self.assertEqual(interrupted['error'], 'recovery_required')
                self.assertTrue(override.exists())
                self.assertEqual(cs._read_backup(data_dir, target[1])['state'], 'prepared')
                recovered = cs.restore_setup(data_dir, target, env=env, proc=proc)
                self.assertTrue(recovered['ok'])
                self.assertFalse(override.exists())

                auth_calls = []
                def stale_before_write():
                    auth_calls.append(True)
                    return len(auth_calls) < 4
                stale = cs.apply_setup(
                    data_dir, target, env=env, proc=proc,
                    authorize=stale_before_write)
                self.assertEqual(stale['error'], 'stale_request')
                self.assertFalse(override.exists())
                self.assertIsNone(cs._read_backup(data_dir, target[1]))

                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(
                        lambda _: cs.apply_setup(data_dir, target, env=env, proc=proc),
                        range(2)))
                self.assertCountEqual(
                    [item.get('status') for item in results],
                    ['applied', 'already_applied'])
                changed_bytes = override.read_bytes()
                restore_calls = []
                def stale_restore():
                    restore_calls.append(True)
                    return len(restore_calls) < 3
                stale_result = cs.restore_setup(
                    data_dir, target, env=env, proc=proc,
                    authorize=stale_restore)
                self.assertEqual(stale_result['error'], 'stale_request')
                self.assertEqual(override.read_bytes(), changed_bytes)
                restored = cs.restore_setup(data_dir, target, env=env, proc=proc)
                self.assertTrue(restored['ok'])
                self.assertFalse(override.exists())

    def test_compatibility_approval_expires_on_protocol_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d.out = gmd.StdoutBridge()
            d.target = (1, 'org.example.App', os.getpid(), '123')
            d.window = Mock()
            d.wayland = Mock()
            d.wayland.focused_window.return_value = d.window
            evidence = Mock()
            evidence.is_fresh.return_value = True
            d.wayland.evidence_snapshot.return_value = evidence
            with patch.object(cs.compatibility, '_start_time', return_value='123'):
                context = d._capture_compatibility_context()
                self.assertIsNotNone(context)
                evidence.is_fresh.return_value = False
                self.assertFalse(d._compatibility_current(context))
                d._compat_context = context
                d._compat_state = {'setupSupported': True, 'runtimeActivatable': True}
                for cmd in ('applyCompatibility', 'activateRuntimeA11y'):
                    self.assertFalse(d.handle_command({
                        'cmd': cmd, 'id': d.out.tree_seq, 'confirmed': True}))
            d.worker.shutdown()

    def test_daemon_requires_explicit_confirmation_for_setup_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d.out = gmd.StdoutBridge()
            d.target = (1, 'org.example.App', os.getpid(), '123')
            self.assertFalse(d.handle_command({'cmd': 'applyCompatibility', 'id': d.out.tree_seq}))
            self.assertFalse(d.handle_command({'cmd': 'restoreCompatibility', 'id': d.out.tree_seq}))
            self.assertFalse(d.handle_command({'cmd': 'activateRuntimeA11y', 'id': d.out.tree_seq}))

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
            self.assertEqual(mock_obj.Set.call_args.kwargs.get('signature'), 'ssv')

    def test_flatpak_rejects_arbitrary_talk_name(self):
        with patch.object(cs.shutil, 'which', return_value='/usr/bin/flatpak'):
            self.assertIsNone(cs._flatpak_run_app_index([
                '/usr/bin/flatpak', 'run', '--talk-name=*', 'org.example.App']))
            self.assertIsNone(cs._flatpak_run_app_index([
                '/usr/bin/flatpak', 'run', '--talk-name=org.freedesktop.Flatpak', 'org.example.App']))
            self.assertEqual(cs._flatpak_run_app_index([
                '/usr/bin/flatpak', 'run', '--talk-name=org.a11y.Bus', 'org.example.App']), 3)

    def test_detect_toolkit_space_joined_argv0_and_double_dash(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _make_fake_proc(
                tmp, 5555,
                exe_target='/usr/bin/chrome-fake',
                cmdline=b'/app/lib/example/App --force-renderer-accessibility\x00',
            )
            toolkit, has_flag = cs.detect_toolkit(5555, proc=proc)
            self.assertEqual(toolkit, 'chromium_electron')
            self.assertTrue(has_flag)

            proc2 = _make_fake_proc(
                tmp, 5556,
                exe_target='/usr/bin/chrome-fake',
                cmdline=b'/app/lib/example/App -- --force-renderer-accessibility\x00',
            )
            _, has_flag2 = cs.detect_toolkit(5556, proc=proc2)
            self.assertFalse(has_flag2)

            proc3 = _make_fake_proc(
                tmp, 5557,
                exe_target='/usr/bin/chrome-fake',
                cmdline=b'/app/lib/example/App --force-renderer-accessibility=false\x00',
            )
            _, has_flag3 = cs.detect_toolkit(5557, proc=proc3)
            self.assertFalse(has_flag3)


if __name__ == '__main__':
    unittest.main()
