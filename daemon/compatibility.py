"""Window proof and private, crash-locked discovery records."""
import configparser
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


class Refused(Exception):
    """Only fixed, non-sensitive reason strings belong here."""


def require(condition, reason='Refresh required'):
    if not condition:
        raise Refused(reason)


def focus():
    if not os.getenv('NIRI_SOCKET'):
        return None
    try:
        raw = subprocess.check_output(['niri', 'msg', '-j', 'focused-window'],
                                      timeout=.35, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        # A shell service may inherit the socket without the CLI in PATH.
        return None
    win = json.loads(raw)
    require(win and win.get('pid') and win.get('app_id'), 'No focused application')
    pid = int(win['pid'])
    start = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
    return win['id'], win['app_id'], pid, start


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


class Cache:
    def __init__(self, directory, app):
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
            require(data['schema'] == 1 and data['app'] == self.path.stem)
            require(data['status'] in REASONS and isinstance(data['menus'], list))
            return data
        except FileNotFoundError:
            return None
        except Exception:
            return dict(status='Invalid cache', menus=[])

    def write(self, status, menus=None):
        require(status in REASONS)
        raw = json.dumps(dict(schema=1, app=self.path.stem, status=status,
                              menus=menus or [])).encode()
        require(len(raw) <= LIMIT, 'Menu too large')
        fd, path = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(path, self.path)
        finally:
            Path(path).unlink(missing_ok=True)


REASONS = {'Interrupted', 'Cancelled', 'Discovery failed', 'Accessibility disabled',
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
    """Only use a PID-scoped export if niri ties it to one window."""
    if not target or comm(target[2]).startswith('xwayland-satell'):
        return False
    windows = json.loads(subprocess.check_output(
        ['niri', 'msg', '-j', 'windows'], timeout=.35, stderr=subprocess.DEVNULL))
    return [w['id'] for w in windows if w.get('pid') == target[2]] == [target[0]]
