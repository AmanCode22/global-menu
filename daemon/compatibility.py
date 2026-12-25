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
    win = json.loads(subprocess.check_output(
        ['niri', 'msg', '-j', 'focused-window'], timeout=.35,
        stderr=subprocess.DEVNULL))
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
        return identity[0] == app and bool(identity[1]) and sandbox(owner) == identity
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
