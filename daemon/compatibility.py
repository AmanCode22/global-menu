"""Window proof and private, crash-locked discovery records."""
import configparser
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import threading
import time


class Refused(Exception):
    """Only fixed, non-sensitive reason strings belong here."""


def require(condition, reason='Refresh required'):
    if not condition:
        raise Refused(reason)


# Focus providers are supplementary to the standard foreign-toplevel
# bridge. Select one session, never mix window IDs from two compositors.
PROVIDERS = {'niri':'NIRI_SOCKET', 'hyprland':'HYPRLAND_INSTANCE_SIGNATURE',
             'sway':'SWAYSOCK'}


def focus_provider():
    requested = os.getenv('GLOBAL_MENU_FOCUS_PROVIDER')
    if requested:
        require(requested in PROVIDERS and os.getenv(PROVIDERS[requested]),
                'ipc_unavailable')
        return requested
    active = [name for name, var in PROVIDERS.items() if os.getenv(var)]
    require(len(active) <= 1, 'ipc_unavailable')
    return active[0] if active else None


_WORKER_PROCESS = False


def set_worker_process(enabled=True):
    """Mark a dedicated helper subprocess as allowed the worker IPC budget."""
    global _WORKER_PROCESS
    _WORKER_PROCESS = bool(enabled)


def _niri_ipc_timeout():
    if _WORKER_PROCESS or threading.current_thread() is not threading.main_thread():
        return 3.0
    return .35


def _niri_request_raw(path, request):
    """Bound both total wall time and bytes; return raw Ok payload dict."""
    deadline = time.monotonic() + _niri_ipc_timeout()
    limit = 4 * 1024 * 1024
    reply = bytearray()

    def remaining():
        left = deadline - time.monotonic()
        require(left > 0, 'ipc_unavailable')
        return left

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(remaining())
        client.connect(path)
        client.settimeout(remaining())
        client.sendall((json.dumps(request) + '\n').encode())
        while b'\n' not in reply:
            require(len(reply) < limit, 'ipc_unavailable')
            client.settimeout(remaining())
            chunk = client.recv(min(65536, limit - len(reply)))
            require(chunk, 'ipc_unavailable')
            reply.extend(chunk)
    value = json.loads(reply.split(b'\n', 1)[0])
    require(isinstance(value, dict) and isinstance(value.get('Ok'), dict)
            and request in value['Ok'], 'ipc_unavailable')
    return value['Ok'][request]


def _niri_request(path, request):
    return _niri_request_raw(path, request)


def window_placement(target):
    """Return (workspace_id, output_name) for a proven target window, or (None, '')."""
    if not target:
        return None, ''
    try:
        provider = focus_provider()
        if provider == 'niri' and os.getenv('NIRI_SOCKET'):
            path = os.getenv('NIRI_SOCKET')
            wins = _niri_request_raw(path, 'Windows')
            if not isinstance(wins, list):
                return None, ''
            win = next((w for w in wins if isinstance(w, dict) and w.get('id') == target[0]), None)
            if not win or win.get('is_focused') is not True or (
                    win.get('app_id'), win.get('pid')) != tuple(target[1:3]):
                return None, ''
            ws_id = win.get('workspace_id')
            output = ''
            if type(ws_id) is int:
                workspaces = _niri_request_raw(path, 'Workspaces')
                if isinstance(workspaces, list):
                    ws = next((w for w in workspaces if isinstance(w, dict) and w.get('id') == ws_id), None)
                    if ws and ws.get('is_focused') is True and isinstance(ws.get('output'), str):
                        output = ws['output']
            return (ws_id if type(ws_id) is int else None), output
    except (Refused, OSError, ValueError, TypeError):
        pass
    return None, ''


def _read_json(argv):
    # Missing tools leave the protocol-only path available. A broken IPC
    # connection is different: don't substitute a different compositor.
    path = os.getenv('NIRI_SOCKET') if argv[:3] == ['niri', 'msg', '-j'] else None
    try:
        if path:
            request = {'focused-window': 'FocusedWindow', 'windows': 'Windows'}.get(argv[3])
            require(request, 'ipc_unavailable')
            return _niri_request(path, request)
        raw = subprocess.check_output(argv, timeout=.35, stderr=subprocess.DEVNULL)
        return json.loads(raw)
    except FileNotFoundError:
        require(not path, 'ipc_unavailable')
        return None
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Refused('ipc_unavailable')


def _start_time(pid):
    try:
        value = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
        return value if value.isdecimal() else ''
    except (OSError, IndexError, ValueError):
        return ''


def _identity(key, app, pid):
    require(type(key) is int and key > 0 and isinstance(app, str) and app.strip()
            and type(pid) is int and pid > 0, 'No focused application')
    started = _start_time(pid)
    require(started, 'process_changed')
    return key, app, pid, started


def _address(row):
    try:
        address = row.get('address', '')
        return int(address, 16) if isinstance(address, str) and address.startswith('0x') else None
    except ValueError:
        return None


def _sway_nodes(tree):
    require(isinstance(tree, dict), 'ipc_unavailable')
    stack = [tree]
    seen = 0
    while stack:
        row = stack.pop()
        require(isinstance(row, dict), 'ipc_unavailable')
        seen += 1
        require(seen <= 10000, 'ipc_unavailable')
        yield row
        for field in ('nodes', 'floating_nodes'):
            children = row.get(field, [])
            require(isinstance(children, list), 'ipc_unavailable')
            stack.extend(children)


def focus():
    """Return (window ID, app ID, host PID, process start time).

    Only supported, explicitly selected compositor IPC can supply PID proof.
    The foreign-toplevel protocol alone intentionally returns no PID.
    """
    provider = focus_provider()
    if provider == 'niri':
        win = _read_json(['niri', 'msg', '-j', 'focused-window'])
        if win is None:
            # An actual socket reply of null means no focused application.
            # Do not convert that into permission to inject keyboard input.
            require(not os.getenv('NIRI_SOCKET'), 'No focused application')
            return None
        require(isinstance(win, dict), 'No focused application')
        return _identity(win.get('id'), win.get('app_id'), win.get('pid'))
    if provider == 'hyprland':
        win = _read_json(['hyprctl', '-j', 'activewindow'])
        if win is None:
            return None
        require(isinstance(win, dict) and win.get('mapped') and not win.get('hidden'),
                'No focused application')
        if win.get('xwayland'):
            # X11 class/PID metadata is not native client identity proof.
            return None
        return _identity(_address(win), win.get('class') or win.get('initialClass'),
                         win.get('pid'))
    if provider == 'sway':
        tree = _read_json(['swaymsg', '-r', '-t', 'get_tree'])
        if tree is None:
            return None
        rows = [row for row in _sway_nodes(tree) if row.get('focused') is True]
        require(len(rows) == 1, 'No focused application')
        win = rows[0]
        if not win.get('app_id') and win.get('window_properties'):
            return None  # XWayland: retain the protocol-only backend.
        return _identity(win.get('id'), win.get('app_id'), win.get('pid'))
    return None


def comm(pid):
    try:
        return Path(f'/proc/{pid}/comm').read_text().strip()
    except OSError:
        return ''


def sandbox(pid):
    info = configparser.ConfigParser(interpolation=None)
    info.read(f'/proc/{pid}/root/.flatpak-info')
    return (info.get('Application', 'name', fallback=''),
            info.get('Instance', 'instance-id', fallback=''))


def matches(app, pid, owner):
    if not pid or not owner:
        return False
    name = comm(pid)
    if not name or name.startswith(('xwayland-satell', 'xdg-dbus-proxy')):
        return False
    if owner == pid:
        return True
    if comm(owner) == 'xdg-dbus-proxy':
        identity = sandbox(pid)
        return identity[0] == app and bool(identity[1]) and proxy_socket(pid, owner)
    return False


LIMIT = 256 * 1024
MAX_PAGES = 12


def _valid_pages(pages):
    if not isinstance(pages, dict) or len(pages) > MAX_PAGES:
        return False
    return all(isinstance(k, str) and 0 < len(k) <= 64 and k.isprintable()
               and isinstance(v, list) for k, v in pages.items())


def application_build(target):
    """Best-effort immutable deployment or executable identity. Never store paths."""
    if not target or not target[3] or _start_time(target[2]) != target[3]:
        return None
    pid = target[2]
    try:
        info = configparser.ConfigParser(interpolation=None)
        if info.read(f'/proc/{pid}/root/.flatpak-info'):
            commit = info.get('Instance', 'app-commit', fallback='')
            if not re.fullmatch('[a-f0-9]{64}', commit):
                return None
            value = 'flatpak:' + commit
        else:
            exe = Path(f'/proc/{pid}/exe')
            if re.match(r'^(python|bash|sh$|java$|node$|electron)', exe.readlink().name):
                return None
            stat = exe.stat()
            value = f'exe:{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}'
        if _start_time(pid) == target[3]:
            return hashlib.sha256(value.encode()).hexdigest()
    except (OSError, ValueError, configparser.Error):
        pass
    return None


class Cache:
    def __init__(self, directory, app, build=None):
        self.build = build
        folder = Path(directory) / 'accessible'
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.chmod(0o700)
        self.path = folder / (hashlib.sha256(app.encode()).hexdigest() + '.json')

    def read(self):
        try:
            with self.path.open('rb') as stream:
                raw = stream.read(LIMIT + 1)
                require(len(raw) <= LIMIT)
                data = json.loads(raw)
            require(data['schema'] in (1, 2) and data['app'] == self.path.stem)
            require(data['status'] in REASONS and isinstance(data['menus'], list))
            pages = data.get('pages', {})
            require(_valid_pages(pages))
            if 'build' in data:
                require(isinstance(data['build'], str) and re.fullmatch('[a-f0-9]{64}', data['build']))
                if self.build and data['status'] == 'Ready' and self.build != data['build']:
                    return None
            if 'pages' not in data:
                data['pages'] = {}
            return data
        except FileNotFoundError:
            return None
        except Exception:
            return dict(status='Invalid cache', menus=[], pages={})

    def write(self, status, menus=None, pages=None):
        require(status in REASONS)
        saved_pages = {}
        if pages is not None:
            require(isinstance(pages, dict))
            # Retain the most recent MAX_PAGES verified pages only.
            items = list(pages.items())[-MAX_PAGES:]
            saved_pages = {k: v for k, v in items}
            require(_valid_pages(saved_pages))
        # The current menu is mandatory; optional older pages must not make
        # an otherwise valid menu fail the byte budget. Evict in LRU order.
        payload = dict(schema=1, app=self.path.stem, status=status, menus=menus or [])
        if self.build and status == 'Ready':
            payload['build'] = self.build
        raw = json.dumps(payload).encode()
        require(len(raw) <= LIMIT, 'Menu too large')
        while saved_pages:
            candidate = dict(payload, schema=2, pages=saved_pages)
            encoded = json.dumps(candidate).encode()
            if len(encoded) <= LIMIT:
                raw = encoded
                break
            del saved_pages[next(iter(saved_pages))]
        fd, path = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(path, self.path)
        finally:
            Path(path).unlink(missing_ok=True)


REASONS = {'ipc_unavailable', 'probe_pending', 'inactive', 'process_changed',
           'No accessible root', 'Interrupted', 'Cancelled', 'Discovery failed', 'Accessibility disabled',
           'Ambiguous window', 'No menubar', 'Timeout', 'Menu too large',
           'Refresh required', 'Ready', 'Cleared', 'No focused application'}


def proxy_socket(pid, owner, proc=Path('/proc')):
    """Join an actual listening FD to a bind-mounted Flatpak bus socket.

    The kernel socket inode used by /proc/net/unix is distinct from the
    filesystem inode. Compare the latter through the two mount namespaces.
    """
    import stat
    app = proc / str(pid) / 'root'
    proxy = proc / str(owner)
    try:
        sockets = set()
        for path in ('run/flatpak/at-spi-bus', 'run/flatpak/bus'):
            try:
                info = (app / path).stat()
            except FileNotFoundError:
                continue
            if stat.S_ISSOCK(info.st_mode):
                sockets.add((info.st_dev, info.st_ino))
        if not sockets:
            return False
        owned = set()
        for fd in (proxy / 'fd').iterdir():
            try:
                owned.add(os.readlink(fd))
            except FileNotFoundError:
                continue
        with (proxy / 'net/unix').open() as stream:
            for line in stream:
                fields = line.strip().split(None, 7)
                if len(fields) != 8 or fields[3:6] != ['00010000','0001','01']:
                    continue
                if f'socket:[{fields[6]}]' not in owned:
                    continue
                path = Path(fields[7])
                if not path.is_absolute() or '..' in path.parts:
                    continue
                try:
                    bound = (proxy / 'root' / path.relative_to('/')).stat()
                except FileNotFoundError:
                    continue
                if (bound.st_dev, bound.st_ino) in sockets:
                    return True
    except (OSError, ValueError):
        return False
    return False


def unique_process_window(target):
    """Prove that one live compositor window belongs to the target PID."""
    if not target or not target[3] or comm(target[2]).startswith('xwayland-satell'):
        return False
    if _start_time(target[2]) != target[3]:
        return False
    provider = focus_provider()
    if provider == 'niri':
        rows = _read_json(['niri', 'msg', '-j', 'windows'])
        if not isinstance(rows, list):
            return False
        keys = [row.get('id') for row in rows if isinstance(row, dict)
                and row.get('pid') == target[2]]
    elif provider == 'hyprland':
        rows = _read_json(['hyprctl', '-j', 'clients'])
        if not isinstance(rows, list):
            return False
        keys = [_address(row) for row in rows if isinstance(row, dict)
                and row.get('pid') == target[2]]
    elif provider == 'sway':
        tree = _read_json(['swaymsg', '-r', '-t', 'get_tree'])
        if tree is None:
            return False
        keys = [row.get('id') for row in _sway_nodes(tree)
                if row.get('pid') == target[2] and
                (row.get('app_id') or row.get('window_properties'))]
    else:
        return False
    return keys == [target[0]] and _start_time(target[2]) == target[3]
