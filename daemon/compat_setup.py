"""Generic, reversible per-application compatibility assessment and setup.

Zero hardcoded application names. Never modifies system-owned desktop entries,
never adds --no-sandbox / --disable-setuid-sandbox / unrestricted D-Bus or
filesystem permissions, never executes shell strings, and never silently
terminates applications.
"""
import configparser
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time

import compatibility
import private_state

DESKTOP_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
FLATPAK_ID_RE = re.compile(r'^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2,}$')
MAX_DESKTOP_BYTES = 64 * 1024
MAX_DESKTOP_SCAN = 512
MAX_ENVIRON_BYTES = 128 * 1024
MAX_CMDLINE_BYTES = 16 * 1024
COMPAT_SCHEMA = 1

# Exact flag permitted for Chromium/Electron desktop-entry overrides.
CHROMIUM_A11Y_FLAG = '--force-renderer-accessibility'

# Explicitly forbidden flags/permissions: never introduced by setup.
FORBIDDEN_FLAGS = frozenset({
    '--no-sandbox',
    '--disable-setuid-sandbox',
    '--disable-seccomp-filter-sandbox',
    '--disable-namespace-sandbox',
})

# Generic toolkit markers checked against executable / package contents (never app names).
_ELECTRON_CHROMIUM_EXE_MARKERS = ('chrome', 'chromium', 'electron')
_QT_LIB_MARKERS = ('libQt5', 'libQt6', 'Qt6Widgets', 'Qt5Widgets')
_GTK_LIB_MARKERS = ('libgtk-3', 'libgtk-4')


def _safe_desktop_id(desktop_id):
    if not isinstance(desktop_id, str):
        return None
    name = desktop_id if desktop_id.endswith('.desktop') else desktop_id + '.desktop'
    if not DESKTOP_ID_RE.fullmatch(name) or '..' in name or '/' in name or '\\' in name:
        return None
    return name


def _safe_flatpak_id(app_id):
    if not isinstance(app_id, str) or not FLATPAK_ID_RE.fullmatch(app_id):
        return None
    if '..' in app_id or '/' in app_id:
        return None
    return app_id


def _is_under(path, root):
    try:
        resolved = Path(path).resolve(strict=False)
        base = Path(root).resolve(strict=False)
        resolved.relative_to(base)
        return True
    except (OSError, ValueError):
        return False


def _read_bounded_proc(path, limit):
    try:
        with open(path, 'rb') as fh:
            return fh.read(limit + 1)[:limit]
    except OSError:
        return b''


def _read_regular_file(path, limit=MAX_DESKTOP_BYTES):
    """Read a regular file without following a final symlink."""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        data = bytearray()
        while len(data) < limit + 1:
            chunk = os.read(fd, min(16384, limit + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) > limit:
            return None
        return bytes(data)
    except OSError:
        return None
    finally:
        os.close(fd)


def _user_applications_dir(env=None):
    environ = os.environ if env is None else env
    xdg = environ.get('XDG_DATA_HOME')
    if xdg and os.path.isabs(xdg):
        return Path(xdg) / 'applications'
    home = environ.get('HOME')
    if home and os.path.isabs(home):
        return Path(home) / '.local' / 'share' / 'applications'
    return None


def _application_search_dirs(env=None):
    environ = os.environ if env is None else env
    dirs = []
    user_dir = _user_applications_dir(environ)
    if user_dir is not None:
        dirs.append(('user', user_dir))
    raw_dirs = environ.get('XDG_DATA_DIRS', '/usr/local/share:/usr/share')
    home = environ.get('HOME', '')
    extra = []
    if home and os.path.isabs(home):
        extra.append(os.path.join(home, '.local', 'share', 'flatpak', 'exports', 'share'))
    extra.append('/var/lib/flatpak/exports/share')
    for part in list(raw_dirs.split(':')) + extra:
        if part and os.path.isabs(part):
            p = Path(part) / 'applications'
            if p not in [d for _, d in dirs]:
                dirs.append(('system', p))
    return dirs


def detect_packaging(pid, proc=Path('/proc')):
    """Identify packaging format and sandbox details from /proc/<pid>."""
    info = {
        'packaging': 'unknown',
        'flatpak_id': None,
        'flatpak_commit': None,
        'has_flatpak_atspi_bus': None,
        'appimage_path': None,
        'exe_dir': None,
    }
    if type(pid) is not int or pid <= 0:
        return info
    root = proc / str(pid)
    # 1. Flatpak (via .flatpak-info in mount namespace).
    fp_info = root / 'root' / '.flatpak-info'
    if fp_info.exists():
        cfg = configparser.ConfigParser(interpolation=None)
        try:
            if cfg.read(fp_info):
                raw_name = cfg.get('Application', 'name', fallback='')
                fp_id = _safe_flatpak_id(raw_name)
                if fp_id:
                    info['packaging'] = 'flatpak'
                    info['flatpak_id'] = fp_id
                    commit = cfg.get('Instance', 'app-commit', fallback='')
                    if re.fullmatch(r'[a-f0-9]{64}', commit):
                        info['flatpak_commit'] = commit
                    atspi = root / 'root' / 'run' / 'flatpak' / 'at-spi-bus'
                    try:
                        st = atspi.stat()
                        info['has_flatpak_atspi_bus'] = stat.S_ISSOCK(st.st_mode)
                    except OSError:
                        info['has_flatpak_atspi_bus'] = False
                    return info
        except (OSError, configparser.Error):
            pass

    # 2. AppImage (via APPIMAGE env var or /tmp/.mount_ path).
    environ_raw = _read_bounded_proc(root / 'environ', MAX_ENVIRON_BYTES)
    if environ_raw:
        for entry in environ_raw.split(b'\x00'):
            if entry.startswith(b'APPIMAGE='):
                try:
                    appimage = entry[9:].decode('utf-8')
                    if os.path.isabs(appimage) and '\x00' not in appimage and '\n' not in appimage:
                        info['packaging'] = 'appimage'
                        info['appimage_path'] = appimage
                        return info
                except UnicodeDecodeError:
                    pass

    # 3. Executable path classification.
    try:
        exe = os.readlink(root / 'exe')
    except OSError:
        exe = ''
    if exe:
        info['exe_dir'] = os.path.dirname(exe)
        if exe.startswith('/tmp/.mount_'):
            info['packaging'] = 'appimage'
        elif exe.startswith('/snap/'):
            info['packaging'] = 'snap'
        elif exe.startswith(('/usr/', '/opt/', '/lib/', '/lib64/')):
            info['packaging'] = 'system'
        elif '/.local/' in exe or exe.startswith('/home/'):
            info['packaging'] = 'user'
    return info


def detect_toolkit(pid, proc=Path('/proc'), exe_dir=None):
    """Detect generic UI toolkit family from runtime files and flags (never app names)."""
    if type(pid) is not int or pid <= 0:
        return 'unknown', False
    root = proc / str(pid)
    cmdline_raw = _read_bounded_proc(root / 'cmdline', MAX_CMDLINE_BYTES)
    args = [a.decode('utf-8', errors='replace') for a in cmdline_raw.split(b'\x00') if a]
    has_flag = CHROMIUM_A11Y_FLAG in args

    try:
        exe_name = os.path.basename(os.readlink(root / 'exe')).lower()
    except OSError:
        exe_name = ''
    # Check Chromium/Electron runtime artifacts in exe directory or command line.
    if exe_dir:
        d = Path(exe_dir)
        try:
            if (d / 'resources' / 'app.asar').exists() or (d / 'chrome_crashpad_handler').exists() or (d / 'chrome_sandbox').exists():
                return 'chromium_electron', has_flag
        except OSError:
            pass
    if any(m in exe_name for m in _ELECTRON_CHROMIUM_EXE_MARKERS):
        return 'chromium_electron', has_flag
    if any(a.startswith('--type=') for a in args) or '--ozone-platform=' in ' '.join(args):
        return 'chromium_electron', has_flag

    maps_raw = _read_bounded_proc(root / 'maps', 65536).decode('utf-8', errors='ignore')
    if any(m in maps_raw for m in _GTK_LIB_MARKERS):
        return 'gtk', has_flag
    if any(m in maps_raw for m in _QT_LIB_MARKERS):
        return 'qt', has_flag
    if 'libaccesskit' in maps_raw.lower():
        return 'accesskit', has_flag
    return 'unknown', has_flag


def parse_exec_line(exec_line):
    """Parse a freedesktop Desktop Entry Exec= string into structured tokens.

    Rejects control characters and invalid quoting. Never invokes a shell.
    """
    if not isinstance(exec_line, str) or not exec_line.strip():
        return None
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in exec_line):
        return None
    tokens = []
    cur = []
    in_quote = False
    i = 0
    n = len(exec_line)
    while i < n:
        ch = exec_line[i]
        if in_quote:
            if ch == '\\':
                if i + 1 >= n:
                    return None
                nxt = exec_line[i + 1]
                if nxt in ('"', '`', '$', '\\'):
                    cur.append(nxt)
                    i += 2
                else:
                    cur.append('\\')
                    cur.append(nxt)
                    i += 2
            elif ch == '"':
                in_quote = False
                i += 1
            else:
                cur.append(ch)
                i += 1
        else:
            if ch == '"':
                in_quote = True
                i += 1
            elif ch in (' ', '\t'):
                if cur:
                    tokens.append(''.join(cur))
                    cur = []
                i += 1
            elif ch == '\\':
                if i + 1 >= n:
                    return None
                cur.append(exec_line[i + 1])
                i += 2
            else:
                cur.append(ch)
                i += 1
    if in_quote:
        return None
    if cur:
        tokens.append(''.join(cur))
    if not tokens:
        return None
    return tokens


def format_exec_token(token):
    """Safely format one token according to the Desktop Entry specification."""
    if not token or any(ch in token for ch in (' ', '\t', '"', "'", '\\', '`', '$', '>', '<', '~', '|', '&', ';', '*', '?', '#', '(', ')')):
        escaped = token.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('`', '\\`')
        return '"' + escaped + '"'
    return token


def inject_exec_flag(exec_line, flag):
    """Insert one safe flag into the primary Exec= line while preserving all
    arguments, field codes (%u/%U/%f/%F/%i/%c/%k), and quotes.

    Refuses forbidden sandbox-weakening flags and malformed Exec= lines.
    """
    if flag != CHROMIUM_A11Y_FLAG or flag in FORBIDDEN_FLAGS:
        raise ValueError('forbidden_flag')
    tokens = parse_exec_line(exec_line)
    if not tokens:
        raise ValueError('malformed_exec')
    if flag in tokens:
        return exec_line, False
    # Insert right after the executable (skipping leading `env` assignments if present).
    insert_at = 1
    if os.path.basename(tokens[0]) == 'env':
        while insert_at < len(tokens) and '=' in tokens[insert_at] and not tokens[insert_at].startswith('-'):
            insert_at += 1
        if insert_at < len(tokens):
            insert_at += 1
    # Never insert before the executable itself or after a field code if unnecessary.
    insert_at = min(insert_at, len(tokens))
    updated = tokens[:insert_at] + [flag] + tokens[insert_at:]
    return ' '.join(format_exec_token(t) for t in updated), True


def rewrite_desktop_entry(raw_bytes, flag):
    """Rewrite only the [Desktop Entry] Exec= line (and desktop action Exec= lines
    launching the same binary) while preserving icons, field codes, MimeType,
    StartupWMClass, comments, and unrelated sections verbatim.
    """
    if not isinstance(raw_bytes, bytes) or len(raw_bytes) > MAX_DESKTOP_BYTES:
        raise ValueError('invalid_desktop_entry')
    text = raw_bytes.decode('utf-8')
    if '\x00' in text:
        raise ValueError('invalid_desktop_entry')
    lines = text.splitlines(keepends=True)
    in_main = False
    saw_main = False
    primary_exec = None
    changed = False
    out = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            in_main = stripped == '[Desktop Entry]'
            if in_main:
                saw_main = True
            out.append(line)
            continue
        if in_main and line.startswith('Exec='):
            ending = '\r\n' if line.endswith('\r\n') else ('\n' if line.endswith('\n') else '')
            body = line[5:].rstrip('\r\n')
            updated_exec, did_change = inject_exec_flag(body, flag)
            primary_exec = updated_exec
            changed = changed or did_change
            out.append('Exec=' + updated_exec + ending)
            continue
        out.append(line)
    if not saw_main or primary_exec is None:
        raise ValueError('missing_desktop_exec')
    return ''.join(out).encode('utf-8'), changed


def find_desktop_entry(app_id, env=None):
    """Locate the effective desktop entry for app_id (user override takes priority).

    Returns (scope, desktop_id, path, raw_bytes) or None.
    """
    if not isinstance(app_id, str) or not app_id.strip():
        return None
    dirs = _application_search_dirs(env)
    candidate_names = []
    for raw in (app_id, app_id.lower()):
        safe = _safe_desktop_id(raw)
        if safe and safe not in candidate_names:
            candidate_names.append(safe)
    for name in candidate_names:
        for scope, directory in dirs:
            path = directory / name
            if not _is_under(path, directory):
                continue
            data = _read_regular_file(path)
            if data is not None:
                return scope, name, path, data
    # Fallback: match StartupWMClass (bounded scan, no symlinks).
    needle = app_id.lower()
    scanned = 0
    for scope, directory in dirs:
        if not directory.is_dir():
            continue
        try:
            entries = sorted(os.listdir(directory))
        except OSError:
            continue
        for entry in entries:
            if not entry.endswith('.desktop'):
                continue
            safe = _safe_desktop_id(entry)
            if not safe:
                continue
            scanned += 1
            if scanned > MAX_DESKTOP_SCAN:
                return None
            path = directory / safe
            if not _is_under(path, directory):
                continue
            data = _read_regular_file(path)
            if data is None:
                continue
            try:
                text = data.decode('utf-8')
            except UnicodeDecodeError:
                continue
            for line in text.splitlines():
                if line.startswith('StartupWMClass='):
                    if line[15:].strip().lower() == needle:
                        return scope, safe, path, data
                    break
    return None


def _backup_path(data_dir, app_id):
    folder = Path(data_dir) / 'compat'
    with private_state.folder(folder) as fd:
        os.fchmod(fd, 0o700)
    key = hashlib.sha256(app_id.encode('utf-8')).hexdigest() + '.json'
    return folder / key


def _read_backup(data_dir, app_id):
    path = _backup_path(data_dir, app_id)
    try:
        with private_state.stream(path) as stream:
            raw = stream.read(MAX_DESKTOP_BYTES * 2)
        data = json.loads(raw)
        if isinstance(data, dict) and data.get('schema') == COMPAT_SCHEMA and data.get('appId') == app_id:
            return data
    except (FileNotFoundError, OSError, ValueError, TypeError):
        pass
    return None


def _write_backup(data_dir, app_id, record):
    path = _backup_path(data_dir, app_id)
    raw = json.dumps(record).encode('utf-8')
    if len(raw) > MAX_DESKTOP_BYTES * 2:
        raise ValueError('backup_too_large')
    private_state.replace(path, raw)


def _remove_backup(data_dir, app_id):
    try:
        private_state.remove(_backup_path(data_dir, app_id))
    except OSError:
        pass


def _a11y_status(session_bus):
    """Query AT-SPI bus availability and IsEnabled without mutating anything."""
    if session_bus is None:
        return False, None
    try:
        a11y = session_bus.get_object('org.a11y.Bus', '/org/a11y/bus', introspect=False)
        props = session_bus.get_object('org.a11y.Bus', '/org/a11y/bus', introspect=False)
        import dbus
        addr = dbus.Interface(a11y, 'org.a11y.Bus').GetAddress(timeout=.35)
        if not addr:
            return False, None
        enabled = bool(dbus.Interface(props, 'org.freedesktop.DBus.Properties').Get(
            'org.a11y.Status', 'IsEnabled', timeout=.35))
        return True, enabled
    except Exception:
        return False, None


def try_runtime_a11y_activation(session_bus):
    """Safely request org.a11y.Status.IsEnabled=True on the session AT-SPI bus.

    Never enables ScreenReaderEnabled and never modifies disk configuration.
    """
    if session_bus is None:
        return {'ok': False, 'error': 'bus_unavailable'}
    try:
        import dbus
        props = session_bus.get_object('org.a11y.Bus', '/org/a11y/bus', introspect=False)
        iface = dbus.Interface(props, 'org.freedesktop.DBus.Properties')
        iface.Set('org.a11y.Status', 'IsEnabled', dbus.Boolean(True), timeout=.5)
        enabled = bool(iface.Get('org.a11y.Status', 'IsEnabled', timeout=.35))
        return {'ok': enabled, 'a11yEnabled': enabled}
    except Exception:
        return {'ok': False, 'error': 'a11y_activation_failed'}


def assess_compatibility(data_dir, target, *, has_native_menu=False,
                         session_bus=None, env=None, proc=Path('/proc')):
    """Assess packaging, toolkit, sandbox, runtime activation & setup options.

    Requires verified target=(window_id, app_id, pid, start_time). Never
    identifies processes solely by title or name.
    """
    if not target or len(target) != 4 or not target[3]:
        return {
            'status': 'unknown',
            'reason': 'No verified focused application',
            'packaging': 'unknown',
            'toolkit': 'unknown',
            'nativeMenuAvailable': bool(has_native_menu),
            'a11yBusAvailable': False,
            'a11yEnabled': None,
            'sandboxBlocked': False,
            'runtimeActivatable': False,
            'setupSupported': False,
            'setupMethod': 'none',
            'setupApplied': False,
            'restartRequired': False,
            'userModified': False,
        }
    _wid, app_id, pid, start_time = target
    if compatibility._start_time(pid) != start_time:
        return {'status': 'unknown', 'reason': 'Process changed', 'setupSupported': False,
                'setupApplied': False, 'restartRequired': False, 'userModified': False}

    build = compatibility.application_build(target)
    pkg = detect_packaging(pid, proc=proc)
    toolkit, has_flag = detect_toolkit(pid, proc=proc, exe_dir=pkg.get('exe_dir'))
    a11y_bus, a11y_enabled = _a11y_status(session_bus)
    backup = _read_backup(data_dir, app_id) if data_dir else None
    desktop = find_desktop_entry(app_id, env=env)
    sandbox_blocked = (pkg['packaging'] == 'flatpak' and pkg.get('has_flatpak_atspi_bus') is False)

    user_modified = False
    setup_applied = False
    if backup is not None:
        setup_applied = True
        if backup.get('method') == 'desktop_entry' and backup.get('desktopId'):
            user_dir = _user_applications_dir(env)
            if user_dir is not None:
                override_path = user_dir / backup['desktopId']
                curr = _read_regular_file(override_path)
                if curr is None:
                    user_modified = True
                else:
                    user_modified = (hashlib.sha256(curr).hexdigest() != backup.get('appliedSha256'))

    runtime_activatable = bool(
        not has_native_menu and a11y_bus and a11y_enabled is False and not sandbox_blocked
    )
    setup_method = 'none'
    setup_supported = False
    if sandbox_blocked and pkg.get('flatpak_id') and shutil.which('flatpak'):
        setup_method = 'flatpak_override'
        setup_supported = True
    elif toolkit == 'chromium_electron' and desktop is not None:
        setup_method = 'desktop_entry'
        setup_supported = True

    restart_required = False
    if has_native_menu:
        status, reason = 'ready', 'Native menu is active'
    elif setup_applied and toolkit == 'chromium_electron' and not has_flag:
        status, reason = 'restart_required', 'Restart application to enable menu compatibility'
        restart_required = True
    elif setup_applied and sandbox_blocked:
        status, reason = 'restart_required', 'Restart Flatpak application to apply accessibility access'
        restart_required = True
    elif setup_applied:
        status, reason = 'ready', 'Compatibility setup is applied'
    elif runtime_activatable:
        status, reason = 'runtime_available', 'Accessibility can be enabled without restarting'
    elif setup_supported and setup_method == 'flatpak_override':
        status, reason = 'setup_available', 'Flatpak lacks accessibility bus access'
    elif setup_supported and setup_method == 'desktop_entry':
        status, reason = 'setup_available', 'Add accessibility flag to user launcher override'
    else:
        status, reason = 'unsupported', 'No automatic compatibility setup available'

    return {
        'appId': app_id,
        'build': build or '',
        'packaging': pkg['packaging'],
        'toolkit': toolkit,
        'nativeMenuAvailable': bool(has_native_menu),
        'a11yBusAvailable': a11y_bus,
        'a11yEnabled': a11y_enabled,
        'sandboxBlocked': sandbox_blocked,
        'runtimeActivatable': runtime_activatable,
        'setupSupported': setup_supported,
        'setupMethod': setup_method,
        'setupApplied': setup_applied,
        'restartRequired': restart_required,
        'userModified': user_modified,
        'status': status,
        'reason': reason,
    }


def apply_setup(data_dir, target, *, env=None, proc=Path('/proc'), flatpak_runner=None):
    """Apply minimal, reversible, user-approved per-application compatibility setup."""
    if not target or len(target) != 4 or not target[3]:
        return {'ok': False, 'error': 'no_verified_target'}
    _wid, app_id, pid, start_time = target
    if compatibility._start_time(pid) != start_time:
        return {'ok': False, 'error': 'process_changed'}

    build = compatibility.application_build(target) or ''
    pkg = detect_packaging(pid, proc=proc)
    toolkit, _has_flag = detect_toolkit(pid, proc=proc, exe_dir=pkg.get('exe_dir'))

    # Case 1: Flatpak missing org.a11y.Bus — minimal talk-name override ONLY.
    if pkg['packaging'] == 'flatpak' and pkg.get('has_flatpak_atspi_bus') is False:
        fp_id = pkg.get('flatpak_id')
        if not fp_id:
            return {'ok': False, 'error': 'invalid_flatpak_id'}
        runner = flatpak_runner or (lambda argv: subprocess.run(
            argv, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5.0))
        existing = _read_backup(data_dir, app_id)
        if existing and existing.get('method') == 'flatpak_override':
            return {'ok': True, 'status': 'already_applied', 'method': 'flatpak_override',
                    'restartRequired': True}
        try:
            shown = runner(['flatpak', 'override', '--user', '--show', fp_id])
            prior_text = (shown.stdout.decode('utf-8', errors='replace')
                          if hasattr(shown, 'stdout') and isinstance(shown.stdout, (bytes, bytearray))
                          else str(getattr(shown, 'stdout', '') or ''))
            had_talk = 'org.a11y.Bus=talk' in prior_text or 'org.a11y.Bus' in prior_text
            if had_talk:
                return {'ok': True, 'status': 'already_present', 'method': 'flatpak_override',
                        'restartRequired': False}
            runner(['flatpak', 'override', '--user', '--talk-name=org.a11y.Bus', fp_id])
        except (OSError, subprocess.SubprocessError):
            return {'ok': False, 'error': 'flatpak_override_failed'}
        _write_backup(data_dir, app_id, {
            'schema': COMPAT_SCHEMA,
            'appId': app_id,
            'build': build,
            'method': 'flatpak_override',
            'flatpakId': fp_id,
            'appliedAt': int(time.time()),
        })
        return {'ok': True, 'status': 'applied', 'method': 'flatpak_override',
                'restartRequired': True}

    # Case 2: Chromium/Electron user desktop-entry override.
    if toolkit != 'chromium_electron':
        return {'ok': False, 'error': 'setup_unsupported'}
    found = find_desktop_entry(app_id, env=env)
    if found is None:
        return {'ok': False, 'error': 'desktop_entry_not_found'}
    scope, desktop_id, src_path, raw_bytes = found
    user_dir = _user_applications_dir(env)
    if user_dir is None:
        return {'ok': False, 'error': 'missing_user_data_dir'}
    if not _is_under(user_dir / desktop_id, user_dir):
        return {'ok': False, 'error': 'unsafe_path'}

    existing_backup = _read_backup(data_dir, app_id)
    override_path = user_dir / desktop_id
    if existing_backup and existing_backup.get('method') == 'desktop_entry':
        curr = _read_regular_file(override_path)
        if curr is not None and hashlib.sha256(curr).hexdigest() == existing_backup.get('appliedSha256'):
            return {'ok': True, 'status': 'already_applied', 'method': 'desktop_entry',
                    'restartRequired': True}
        # Refuse silently overwriting a user-edited override.
        if curr is not None:
            return {'ok': False, 'error': 'user_modified'}

    try:
        rewritten, changed = rewrite_desktop_entry(raw_bytes, CHROMIUM_A11Y_FLAG)
    except ValueError as exc:
        return {'ok': False, 'error': str(exc)}
    if not changed:
        return {'ok': True, 'status': 'already_present', 'method': 'desktop_entry',
                'restartRequired': False}

    # Refuse writing through a symlink in ~/.local/share/applications.
    if override_path.is_symlink():
        return {'ok': False, 'error': 'unsafe_symlink'}
    existed_before = (scope == 'user')
    original_bytes = raw_bytes if existed_before else None

    os.makedirs(user_dir, mode=0o700, exist_ok=True)
    # Atomic write using private temp file in same directory (O_NOFOLLOW).
    tmp_path = user_dir / ('.' + desktop_id + '.gm-tmp')
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    try:
        try:
            os.unlink(tmp_path)
        except FileNotFoundError:
            pass
        fd = os.open(tmp_path, flags, 0o600)
        try:
            os.write(fd, rewritten)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, override_path)
    except OSError:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        return {'ok': False, 'error': 'write_failed'}

    _write_backup(data_dir, app_id, {
        'schema': COMPAT_SCHEMA,
        'appId': app_id,
        'build': build,
        'method': 'desktop_entry',
        'desktopId': desktop_id,
        'existedBefore': existed_before,
        'originalText': original_bytes.decode('utf-8') if original_bytes is not None else None,
        'appliedSha256': hashlib.sha256(rewritten).hexdigest(),
        'appliedAt': int(time.time()),
    })
    return {'ok': True, 'status': 'applied', 'method': 'desktop_entry',
            'restartRequired': True}


def restore_setup(data_dir, app_id, *, env=None, flatpak_runner=None):
    """Safely restore the original per-application configuration without
    clobbering unrelated user edits."""
    if not isinstance(app_id, str) or not app_id.strip():
        return {'ok': False, 'error': 'invalid_app_id'}
    backup = _read_backup(data_dir, app_id)
    if backup is None:
        return {'ok': False, 'error': 'no_backup'}

    method = backup.get('method')
    if method == 'flatpak_override':
        fp_id = _safe_flatpak_id(backup.get('flatpakId'))
        if not fp_id:
            return {'ok': False, 'error': 'invalid_flatpak_id'}
        runner = flatpak_runner or (lambda argv: subprocess.run(
            argv, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5.0))
        try:
            runner(['flatpak', 'override', '--user', '--no-talk-name=org.a11y.Bus', fp_id])
        except (OSError, subprocess.SubprocessError):
            return {'ok': False, 'error': 'flatpak_restore_failed'}
        _remove_backup(data_dir, app_id)
        return {'ok': True, 'status': 'restored', 'method': 'flatpak_override'}

    if method == 'desktop_entry':
        desktop_id = _safe_desktop_id(backup.get('desktopId'))
        user_dir = _user_applications_dir(env)
        if not desktop_id or user_dir is None:
            return {'ok': False, 'error': 'unsafe_path'}
        override_path = user_dir / desktop_id
        if override_path.is_symlink():
            return {'ok': False, 'error': 'unsafe_symlink'}
        curr = _read_regular_file(override_path)
        if curr is None:
            _remove_backup(data_dir, app_id)
            return {'ok': True, 'status': 'already_removed', 'method': 'desktop_entry'}
        if hashlib.sha256(curr).hexdigest() != backup.get('appliedSha256'):
            return {'ok': False, 'error': 'user_modified'}
        if backup.get('existedBefore') and isinstance(backup.get('originalText'), str):
            raw = backup['originalText'].encode('utf-8')
            tmp_path = user_dir / ('.' + desktop_id + '.gm-restore')
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
            try:
                try:
                    os.unlink(tmp_path)
                except FileNotFoundError:
                    pass
                fd = os.open(tmp_path, flags, 0o600)
                try:
                    os.write(fd, raw)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.replace(tmp_path, override_path)
            except OSError:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                return {'ok': False, 'error': 'restore_failed'}
        else:
            try:
                os.unlink(override_path)
            except FileNotFoundError:
                pass
        _remove_backup(data_dir, app_id)
        return {'ok': True, 'status': 'restored', 'method': 'desktop_entry'}

    return {'ok': False, 'error': 'unknown_method'}
