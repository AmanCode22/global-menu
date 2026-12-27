#!/usr/bin/env python3
"""
globalmenu_daemon.py - companion daemon for the Noctalia global-menu
plugin.

The Noctalia v5 plugin runtime cannot speak D-Bus or Wayland, so this
daemon does all of that work and talks to the plugin over two simple
channels:

  daemon -> plugin   JSON lines on stdout, consumed by the plugin's
                     service entry with noctalia.runStream().
  plugin -> daemon   HTTP POST on a loopback-only server; the ephemeral
                     port and a private per-session token are reported
                     in the initial hello line, and every request must
                     present the token in an X-GlobalMenu-Token header.

Menus come from (in order of preference, per focused application):
  1. com.canonical.dbusmenu  (Qt, Electron, Chromium, Firefox apps that
     registered with the AppMenu registrar)
  2. org.gtk.Menus           (GTK applications exporting a menubar)
  3. shortcut mappings       (curated menus whose items activate GTK
                             actions or synthesize keystrokes)
  4. accessibility           (opt-in, niri only)
  5. fallback                (window + session actions)

Window tracking uses wlr-foreign-toplevel-management with additional
focus validation through niri IPC when available.
"""

import argparse
import hashlib
import subprocess
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import dbus
from dbus.mainloop.glib import DBusGMainLoop
try:
    from gi.repository import Gio, GioUnix, GLib
    _DesktopAppInfo = GioUnix.DesktopAppInfo
except ImportError:
    from gi.repository import Gio, GLib
    _DesktopAppInfo = Gio.DesktopAppInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fcntl
from pathlib import Path
import supervisor
import state_events
import compatibility
from concurrent.futures import ThreadPoolExecutor
import accessible
from compatibility import REASONS as accessible_reasons, Cache, Refused, require, focus, comm, unique_process_window, matches
from hudsearch import HudIndex                       # noqa: E402
from fallback import FallbackMenu                 # noqa: E402
from keyer import Keyer                           # noqa: E402
from menureader import DbusMenuReader, GtkMenuReader  # noqa: E402
from resolver import Registrar, GtkProbe          # noqa: E402
from shortcuts import ShortcutStore               # noqa: E402
from waybridge import WaylandBridge, query_workspace_desktop  # noqa: E402

PROTOCOL = 1
HEARTBEAT_MS = 4000
CHUNK_SIZE = 48000
RESEND_AFTER_ACTIVATE_MS = 300


class StdoutBridge(object):
    """Serialises JSON lines to stdout (main thread only)."""

    def __init__(self):
        self._lock = threading.Lock()
        self.tree_seq = 0
        self.hud_index = None

    def line(self, payload):
        try:
            data = json.dumps(payload)
        except (TypeError, ValueError):
            return
        with self._lock:
            sys.stdout.write(data + '\n')
            sys.stdout.flush()

    def emit_menu(self, app_id, title, source, tree, app_name='', status='',
                  window_id=None):
        self.tree_seq += 1
        header = {'type': 'menu', 'app': app_id or '', 'title': title or '',
                  'appName': app_name or '', 'source': source,
                  'windowId': window_id, 'id': self.tree_seq,
                  'status': status}
        self.hud_index = HudIndex(app_id or '', source, window_id, self.tree_seq, tree)
        body = json.dumps(tree)
        if len(body) <= CHUNK_SIZE:
            header['tree'] = tree
            self.line(header)
            return
        chunks = [body[i:i + CHUNK_SIZE]
                  for i in range(0, len(body), CHUNK_SIZE)]
        header['chunks'] = len(chunks)
        for index, chunk in enumerate(chunks):
            part = dict(header)
            part['chunk'] = index
            part['body'] = chunk
            self.line(part)
            if index < len(chunks) - 1:
                # keep part ordering deterministic
                with self._lock:
                    sys.stdout.flush()


class CommandServer(BaseHTTPRequestHandler):
    daemon_ref = None

    def log_message(self, fmt, *args):
        pass

    def _reply(self, payload):
        try:
            data = json.dumps(payload).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (OSError, BrokenPipeError):
            pass

    def _deny(self):
        try:
            self.send_response(403)
            self.send_header('Content-Length', '0')
            self.end_headers()
        except (OSError, BrokenPipeError):
            pass

    def _authorized(self):
        """Only the plugin that spawned this daemon may talk to it.

        A binding to 127.0.0.1 alone does not separate users on a
        multi-user machine, so every request must present the private
        token from the hello line and name the loopback host.
        """
        ref = self.daemon_ref
        if ref is None or not ref.token:
            return False
        supplied = self.headers.get('X-GlobalMenu-Token', '')
        try:
            if not hmac.compare_digest(supplied.encode('utf-8'),
                                       str(ref.token).encode('utf-8')):
                return False
        except (AttributeError, UnicodeEncodeError):
            return False
        host = self.headers.get('Host', '')
        hostname = host.split(':', 1)[0].strip().lower()
        return hostname in ('127.0.0.1', 'localhost')

    def do_GET(self):
        if not self._authorized():
            self._deny()
            return
        if self.path == '/health':
            self._reply({'ok': True, 'source': self.daemon_ref.source_name})
        else:
            self._reply({'ok': False})

    def do_POST(self):
        if not self._authorized():
            self._deny()
            return
        ctype = self.headers.get('Content-Type', '').split(';', 1)[0]
        if self.path not in ('/cmd', '/hud-search') or ctype.strip().lower() != 'application/json':
            self._reply({'ok': False})
            return
        try:
            length = int(self.headers.get('Content-Length', 0))
            if length < 0 or length > 65536:
                self._reply({'ok': False})
                return
            body = self.rfile.read(length) if length else b'{}'
            request = json.loads(body.decode('utf-8'))
        except (ValueError, OSError):
            self._reply({'ok': False})
            return
        if not isinstance(request, dict):
            self._reply({'ok': False})
            return
        if self.path == '/hud-search':
            index = getattr(self.daemon_ref.out, 'hud_index', None)
            self._reply(index.response(request) if index and getattr(self.daemon_ref, '_ready', True)
                        else {'ok': False})
            return
        self.daemon_ref.queue_command(request)
        self._reply({'ok': True})


def enabled_key(tree, key):
    return any((n.get('enabled') or n.get('deferred')) and (n.get('key') == key or
               enabled_key(n.get('children', []), key)) for n in tree)


class GlobalMenuDaemon(object):

    def __init__(self, data_dir, shortcuts_dir, verbose=False):
        self.data_dir = data_dir
        self.shortcuts_dir = shortcuts_dir
        self.verbose = verbose
        self.debug_flag = Path(data_dir) / 'debug.enabled'
        self.debug = self.debug_flag.is_file()
        self._stopping = self._ready = False
        self._initial_id = self._watch_id = self._resolve_id = 0
        self._death_watch = None
        self._departed = None
        self.revisions = {}
        self.target = self.window = None

        self.out = StdoutBridge()
        self.token = secrets.token_hex(32)
        self.session = None
        self.registrar = None
        self.gtk_probe = None
        self.store = None
        self.keyer = Keyer(self.log)
        self.wayland = None
        self.fallback = None

        self.reader = None
        self.source_name = 'none'
        self.app_id = None
        self.app_title = None
        self.app_name = ''
        self.shortcut_actions = {}
        self.last_tree = []
        self._app_names = {}
        self._wm_classes = None
        self._last_window_state = None
        self._last_desktop_state = None
        self._workspace_sample = None
        self._workspace_sample_rev = 0
        self._workspace_sample_running = False
        self._workspace_sample_timer = 0

        self.generation = 0
        self.status = ''
        self.last_snapshot = None
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.pending = None
        self.access_busy = False
        self._variants = {}
        self._events = None
        self._event_failures = 0
        self._event_refresh = 0
        self._workspace_socket = None
        self._workspaces = {}
        self._focused_space = None
        self._workspace_watch = 0
        self._workspace_timeout = self._workspace_retry = 0
        self._workspace_attempts = 0
        self._workspace_since = None
        self._empty_workspace = False
        self._discovery = None  # active cold-discovery metadata for the shield
        self._ipc_retries = {}
        self.config = {'accessibleMenus': False, 'shortcutMenus': True, 'fallbackMenus': True}
        self._http = None
        self._heartbeat_id = 0
        self._resolving = False

    # ------------------------------------------------------------- logging

    def log(self, message):
        if self.verbose:
            sys.stderr.write('[global-menu-daemon] %s\n' % message)
            sys.stderr.flush()

    # ---------------------------------------------------------------- setup

    def _display_app_name(self, app_id):
        """Human name for an app id ("org.gnome.Nautilus" -> "Files")."""
        if not app_id:
            return ''
        cached = self._app_names.get(app_id)
        if cached is not None:
            return cached
        name = ''
        for candidate in (app_id + '.desktop', app_id):
            try:
                info = _DesktopAppInfo.new(candidate)
            except Exception:
                info = None
            if info is not None:
                name = info.get_display_name() or info.get_name() or ''
                if name:
                    break
        if not name:
            # Wine/Xwayland apps ("robloxstudiobeta.exe") match no desktop id;
            # their .desktop file names the window class in StartupWMClass
            name = self._wm_class_names().get(str(app_id).lower(), '')
        if name:
            # "Roblox Studio (Vinegar)" -> "Roblox Studio": a trailing
            # parenthetical names the packaging, not the app
            name = re.sub(r'\s*\([^()]*\)\s*    def setup(self):
        from dbus.mainloop.glib import threads_init
        threads_init()
        self.trace('startup')
        try:
            self.session = dbus.SessionBus(private=True, mainloop=DBusGMainLoop())
            self.session.set_exit_on_disconnect(False)
            self.session.call_on_disconnection(self._disconnected)
        except dbus.exceptions.DBusException as exc:
            self.out.line({'type': 'fatal', 'error':
                           'no session bus: %s' % exc})
            return False

        self._load_config()
        # Wait for the current shell configuration before touching AT-SPI.
        self.config['accessibleMenus'] = False

        self.registrar = Registrar(self.session, on_change=self._schedule_resolve,
                                   log=self.log)
        self.gtk_probe = GtkProbe(self.session, log=self.log)

        user_shortcuts = os.path.expanduser(
                '~/.config/noctalia/global-menu/shortcuts/apps')
        self.store = ShortcutStore(self.shortcuts_dir, user_shortcuts,
                                   log=self.log)

        self.wayland = WaylandBridge(on_focus=self._on_focus_changed,
                                     on_update=self._on_windows_changed,
                                     on_disconnect=self._on_wayland_disconnected,
                                     log=self.log)
        if not self.wayland.start():
            self.wayland.stop()
            self.wayland = None
            self.log('no wayland tracking; menus match by single '
                     'registration only')

        self.fallback = FallbackMenu(self.session, self.wayland)

        self._start_http()
        self._watch_bus_deaths()
        self._watch_workspaces()

        if self.wayland is not None:
            self._watch_id = GLib.io_add_watch(self.wayland.get_watch_fd(), GLib.IO_IN,
                              self._on_wayland_watch)

        self._heartbeat_id = GLib.timeout_add(HEARTBEAT_MS, self._heartbeat)
        self.registrar.start()
        self._ready = True
        self.trace('ready', registrar=self.registrar.owned)
        self._emit_hello()
        # publish the focused window's state (maximized/minimized/...)
        self._emit_window_state()
        self._refresh_workspace_sample()
        # first resolve once things settle
        self._initial_id = GLib.timeout_add(600, self._initial_resolve)
        return True

    def _disconnected(self, _connection):
        if self._ready:
            self.trace("bus_disconnected")
            os.kill(os.getpid(), signal.SIGTERM)

    def _schedule_resolve(self):
        if self._ready and not self._resolve_id:
            self._resolve_id = GLib.idle_add(self._deferred_resolve)

    def _deferred_resolve(self):
        self._resolve_id = 0
        if self._ready:
            self._empty_workspace = False
            self.resolve()
        return False

    def _initial_resolve(self):
        self._initial_id = 0
        if not self.generation:
            self.resolve()
        return False

    def _emit_hello(self):
        """The one-time handshake: port + private token for the HTTP API."""
        caps = self.wayland.capabilities() if self.wayland is not None else {}
        self.out.line({
            'type': 'hello', 'protocol': PROTOCOL, 'debug': self.debug,
            'port': self._http_port,
            'token': self.token,
            'features': {
                'toplevels': self.wayland is not None,
                'fullscreen': (self.wayland is not None and
                               self.wayland.has_toplevels() and
                               self.wayland.manager_version >= 2),
                'extWorkspace': bool(caps.get('extWorkspace')),
                'extToplevelList': bool(caps.get('extToplevelList')),
                'workspaceAdapter': caps.get('workspaceAdapter'),
                'wtype': self.keyer.available(),
                'registrar': self.registrar.owned,
                'shortcuts': len(self.store.mappings),
            },
        })

    def _start_http(self):
        CommandServer.daemon_ref = self
        server = ThreadingHTTPServer(('127.0.0.1', 0), CommandServer)
        self._http = server
        self._http_port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  name='globalmenu-http')
        thread.daemon = True
        thread.start()

    def _watch_bus_deaths(self):
        self._death_watch = self.session.add_signal_receiver(
                self._bus_name_vanished, 'NameOwnerChanged',
                'org.freedesktop.DBus', 'org.freedesktop.DBus',
                '/org/freedesktop/DBus')

    def _bus_name_vanished(self, name, old, new):
        if self._ready and name and not new and self.registrar:
            if self._departed is not None:
                self._departed.add(str(name))
            self.registrar.registrations_died(str(name))
            if self.reader and name in (getattr(self.reader, 'sender', None),
                                        getattr(self.reader, 'bus_name', None)):
                self._schedule_resolve()

    def _watch_workspaces(self):
        self._workspace_retry = 0
        if self._stopping or self._workspace_watch:
            return False
        try:
            if compatibility.focus_provider() != 'niri':
                return False
            sock = self._workspace_socket = socket.socket(socket.AF_UNIX)
            sock.settimeout(.35)
            sock.connect(os.environ['NIRI_SOCKET'])
            sock.sendall(b'"EventStream"\n')
            sock.setblocking(False)
            self._workspace_buffer = bytearray()
            flags = GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR | GLib.IO_NVAL
            self._workspace_watch = GLib.io_add_watch(sock.fileno(), flags, self._workspace_events)
            self._workspace_timeout = GLib.timeout_add(2000, self._snapshot_expired, sock)
        except (OSError, Refused):
            self._workspace_lost()
        return False

    def _snapshot_expired(self, sock):
        if sock is self._workspace_socket and self._workspace_since is None:
            self._workspace_timeout = 0
            self._workspace_lost()
        return False

    def _workspace_lost(self):
        for source in (self._workspace_watch, self._workspace_timeout):
            if source:
                GLib.source_remove(source)
        self._workspace_watch = self._workspace_timeout = 0
        if self._workspace_socket:
            self._workspace_socket.close()
            self._workspace_socket = None
        self._workspaces.clear()
        self._focused_space = None
        self._workspace_sample = None
        self._workspace_sample_rev += 1
        self._emit_window_state()
        self._refresh_workspace_sample()
        if self._discovery is not None:
            self._cancel_discovery('workspace_tracking_lost')
            self.status = 'Interrupted'
            self.emit_current()
        # A flapping socket cannot reset its budget just by connecting.
        if self._workspace_since is not None and time.monotonic() - self._workspace_since >= 30:
            self._workspace_attempts = 0
        self._workspace_since = None
        delays = (500, 2000, 5000)
        if not self._stopping and not self._workspace_retry and self._workspace_attempts < len(delays):
            delay = delays[self._workspace_attempts]
            self._workspace_attempts += 1
            self._workspace_retry = GLib.timeout_add(delay, self._watch_workspaces)

    def _workspace_events(self, _fd, condition):
        try:
            require(not condition & (GLib.IO_HUP | GLib.IO_ERR | GLib.IO_NVAL))
            data = self._workspace_socket.recv(65536)
            require(data)
            self._workspace_buffer.extend(data)
            require(len(self._workspace_buffer) <= 4 * 1024 * 1024)
            while b'\n' in self._workspace_buffer:
                raw, _, self._workspace_buffer = self._workspace_buffer.partition(b'\n')
                event = json.loads(raw)
                require(isinstance(event, dict) and 'Err' not in event)
                self._workspace_event(event)
            return True
        except BlockingIOError:
            return True
        except (OSError, ValueError, Refused, KeyError, TypeError, AttributeError):
            self._workspace_watch = 0  # Returning False removes this source.
            self._workspace_lost()
            return False

    def _workspace_event(self, event):
        # Consume the atomic initial snapshot and ordered Niri deltas. Do
        # not block the UI loop on another compositor round trip per event.
        if 'WorkspacesChanged' in event:
            rows = event['WorkspacesChanged']['workspaces']
            require(isinstance(rows, list) and all(isinstance(w, dict)
                    and type(w.get('id')) is int and type(w.get('is_focused')) is bool
                    and 'active_window_id' in w and 'output' in w for w in rows))
            require(sum(w['is_focused'] for w in rows) <= 1)
            if self._workspace_timeout:
                GLib.source_remove(self._workspace_timeout)
                self._workspace_timeout = 0
            if self._workspace_since is None:
                self._workspace_since = time.monotonic()
            self._workspaces = {w['id']: w for w in rows}
            self._focused_space = next((w['id'] for w in rows if w['is_focused']), None)
        elif 'WorkspaceActiveWindowChanged' in event:
            change = event['WorkspaceActiveWindowChanged']
            ws = self._workspaces.get(change['workspace_id'])
            if ws:
                ws['active_window_id'] = change['active_window_id']
            if change['workspace_id'] != self._focused_space:
                return
        elif event.get('WorkspaceActivated', {}).get('focused') is True:
            self._focused_space = event['WorkspaceActivated']['id']
        else:
            return
        ws = self._workspaces.get(self._focused_space)
        if ws is None:
            require(self._discovery is None)
            return
        self._workspace_sample = None
        self._workspace_sample_rev += 1
        self._cancel_workspace_sample_timer()
        empty = ws['active_window_id'] is None
        moved = self._discovery and (
            ws['id'] != self._discovery['workspaceId'] or
            ws['output'] != self._discovery['output'] or
            ws['active_window_id'] != self._discovery.get('niriWindowId', ws['active_window_id']))
        if empty != self._empty_workspace or moved:
            self._empty_workspace = empty
            self.resolve()
        elif self.status == 'Shield placement unavailable' and self._tracked_placement(self.target):
            self._schedule_resolve()
        self._emit_window_state()

    def _tracked_placement(self, target):
        ws = self._workspaces.get(self._focused_space)
        if (self._workspace_watch and target and ws and ws['active_window_id'] == target[0]
                and isinstance(ws['output'], str) and ws['output']):
            return ws['id'], ws['output']
        return None

    def _on_wayland_watch(self, _fd, _condition):
        if self.wayland:
            self.wayland.drain()
        return True

    def _on_focus_changed(self, app_id, title):
        if self._ready:
            self._workspace_sample_rev += 1
            self._workspace_sample = None
            self._empty_workspace = False
            self.resolve()
            self._refresh_workspace_sample()

    def _on_wayland_disconnected(self):
        # Resolve clears the Phase 6 generation, cancels discovery and retires
        # readers. Never keep a detached handle as an action target.
        self._workspace_sample_rev += 1
        self._workspace_sample = None
        self._cancel_workspace_sample_timer()
        self._empty_workspace = True
        if self._ready:
            self.resolve()
            self._emit_window_state()

    def _on_windows_changed(self):
        self._workspace_sample_rev += 1
        self._workspace_sample = None
        GLib.idle_add(self._emit_window_state)
        self._refresh_workspace_sample()

    def _workspace_event_snapshot(self):
        if not getattr(self, '_workspace_watch', 0):
            return None
        return self._workspaces.get(self._focused_space)

    def _cancel_workspace_sample_timer(self):
        timer = getattr(self, '_workspace_sample_timer', 0)
        if timer:
            GLib.source_remove(timer)
            self._workspace_sample_timer = 0

    def _sample_provider(self):
        bridge = self.wayland
        if (not bridge or not bridge.has_toplevels() or self._workspace_event_snapshot() is not None):
            return None
        return getattr(bridge, 'workspace_provider', None)

    def _refresh_workspace_sample(self):
        # Phase 6's ordered workspace event stream wins when available.
        # Optional occupancy queries supplement other compositors without
        # replacing process/focus proof or touching the accessibility worker.
        if getattr(self, '_stopping', False) or not getattr(self, '_ready', False):
            return
        provider = self._sample_provider()
        if not provider:
            self._cancel_workspace_sample_timer()
            return
        win = self.wayland.focused_window()
        if win is not None and not win.activated:
            if not self._workspace_sample_timer:
                self._workspace_sample_timer = GLib.timeout_add(750, self._workspace_sample_tick)
        else:
            self._cancel_workspace_sample_timer()
        if self._workspace_sample_running:
            return
        self._workspace_sample_running = True
        rev = self._workspace_sample_rev
        bridge = self.wayland

        def work():
            try:
                result = query_workspace_desktop(provider)
            except Exception:
                result = None
            GLib.idle_add(self._workspace_sample_answered, bridge, provider, rev, result)

        threading.Thread(target=work, name='workspace-occupancy', daemon=True).start()

    def _workspace_sample_tick(self):
        win = self.wayland.focused_window() if self.wayland else None
        if not self._sample_provider() or win is None or win.activated:
            self._workspace_sample_timer = 0
            return False
        self._refresh_workspace_sample()
        return True

    def _workspace_sample_answered(self, bridge, provider, rev, result):
        self._workspace_sample_running = False
        if not self._ready or self._stopping or self.wayland is not bridge:
            return False
        if provider != self._sample_provider():
            return False
        if rev != self._workspace_sample_rev:
            self._refresh_workspace_sample()
            return False
        self._workspace_sample = (provider, rev, result, time.monotonic())
        if type(result) is bool and result != self._empty_workspace:
            self._empty_workspace = result
            self.resolve()
        self._emit_window_state()
        return False

    def _emit_window_state(self):
        """Publish explicit occupancy reliability separately from window state."""
        if self.wayland is None:
            return False
        state = self.wayland.window_state()
        event = self._workspace_event_snapshot()
        sample = getattr(self, '_workspace_sample', None)
        if not self.wayland.has_toplevels():
            state, desktop, reliability = None, False, 'unsupported'
        elif event is not None:
            desktop, reliability = event['active_window_id'] is None, 'known'
        elif (sample is not None and sample[:2] == (self._sample_provider(), self._workspace_sample_rev)
              and type(sample[2]) is bool and time.monotonic() - sample[3] <= 10):
            desktop, reliability = sample[2], 'known'
        else:
            windows = tuple(self.wayland.toplevels.copy().values())
            desktop = not any(not w.minimized or w.activated for w in windows)
            reliability = 'stale' if sample else ('unknown' if self._sample_provider() else 'unsupported')
        occupancy = (desktop, reliability)
        if state != self._last_window_state or occupancy != getattr(self, '_last_desktop_state', None):
            self._last_window_state = dict(state) if state else None
            self._last_desktop_state = occupancy
            self.out.line({'type': 'window', 'state': self._last_window_state,
                           'desktop': desktop, 'desktopState': reliability})
        return False

    def _heartbeat(self):
        self.trace('heartbeat', registrar=self.registrar.owned)
        self.out.line({'type': 'ping', 't': int(time.time() * 1000)})
        return True

    # --------------------------------------------------------------- config

    def _config_path(self):
        return os.path.join(self.data_dir, 'config.json')

    def _load_config(self):
        try:
            with open(self._config_path(), encoding='utf-8') as handle:
                stored = json.load(handle)
            if isinstance(stored, dict):
                self.config.update({k: bool(stored[k]) for k in
                                    ('shortcutMenus', 'fallbackMenus', 'accessibleMenus')
                                    if k in stored})
        except (OSError, ValueError):
            pass

    def _save_config(self):
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            with open(self._config_path(), 'w', encoding='utf-8') as handle:
                json.dump(self.config, handle)
        except OSError:
            pass

    # ------------------------------------------------------------- commands

    def queue_command(self, request):
        GLib.idle_add(self._run_command, request)

    def _run_command(self, request):
        if not getattr(self, '_ready', True):
            ok = False
        else:
            try:
                ok = bool(self.handle_command(request))
            except Exception as exc:      # never die from a bad command
                self.log('command error: %s' % exc)
        request_id = request.get('requestId')
        if request_id is not None:
            self.out.line({
                'type': 'command-result',
                'id': str(request_id),
                'label': str(request.get('label') or 'Menu action'),
                'ok': ok,
            })
        return False

    def handle_command(self, request):
        cmd = request.get('cmd')
        if cmd == 'debug':
            self.debug = request.get('enabled') is True
            try:
                if self.debug:
                    self.debug_flag.touch(mode=0o600)
                else:
                    self.debug_flag.unlink(missing_ok=True)
            except OSError as exc:
                self.out.line(dict(type='diagnostic', error='debug_flag', errno=exc.errno))
            self.trace('debug_started', socket=bool(os.getenv('NIRI_SOCKET')),
                       niri_cli=bool(shutil.which('niri')),
                       hyprland=bool(os.getenv('HYPRLAND_INSTANCE_SIGNATURE')),
                       sway=bool(os.getenv('SWAYSOCK')),
                       wtype=self.keyer.available(), accessible=self.config['accessibleMenus'])
            return True
        if cmd == 'layout':
            self.trace('layout', **{k:request[k] for k in ('budget','used','visible','overflow','vertical')
                                    if type(request.get(k)) in (int,float,bool)})
            return True
        if cmd == 'activate':
            if self.source_name == 'fallback' and request.get('key') in (
                    'Session  »  Suspend', 'Session  »  Restart', 'Session  »  Shut Down'):
                if request.get('confirmed') is not True:
                    return False
            if request.get('hud') is True:
                wid = request.get('windowId')
                if (type(wid) is not int or self.wayland is None or
                        self.wayland.focused_wid != wid or
                        self.window is not self.wayland.focused_window()):
                    return False
                if self.source_name == 'fallback' and request.get('key') in (
                        'Session  »  Suspend', 'Session  »  Restart', 'Session  »  Shut Down'):
                    return False
            revision = request.get('id')
            if not self.revisions:
                self.trace('no_published_menu')
                return False
            if type(revision) is float and revision.is_integer():
                revision = int(revision)
            self.trace('received', requested=revision if type(revision) is int else -1)
            if not isinstance(request.get('key'), str) or type(revision) is not int:
                self.trace('invalid_request')
                return False
            reason = self._revision_error(revision, request.get('key'))
            if reason:
                self.trace(reason)
                return False
        if cmd in ('cancelDiscovery', 'shieldReady'):
            requested_gen = request.get('generation')
            active = self._discovery
            if active is None:
                return False
            if type(requested_gen) is not int or requested_gen != active['generation']:
                return False
            if cmd == 'shieldReady':
                if active.get('started') or request.get('output') != active['output']:
                    return False
                try:
                    self.pending = self.worker.submit(self._access, requested_gen, self.target,
                                                      active['cache'], None)
                except RuntimeError:
                    self._access_done(requested_gen, active['cache'], 'Discovery failed', None)
                    return False
                active['started'] = True
                return True
            self._cancel_discovery('Cancelled')
            return True
        if cmd in ('retryMenu', 'clearMenu', 'window', 'session', 'readMenu') and request.get('id') != self.out.tree_seq:
            return False
        if cmd in ('retryMenu', 'clearMenu') and self.app_id:
            cache = self._cache()
            self._variants.clear()
            if cmd == 'retryMenu':
                self._ipc_retries.pop(self.app_id, None)
                cache.path.unlink(missing_ok=True)
            else:
                cache.write('Cleared')
            self.resolve()
            return True
        elif cmd == 'readMenu' and self.source_name == 'atspi':
            self._read_states(True)
            return True
        elif cmd == 'activate':
            return self.activate(request.get('key', ''),
                                 request.get('requestId'),
                                 request.get('label'))
        elif cmd == 'config':
            for key in ('shortcutMenus', 'fallbackMenus', 'accessibleMenus'):
                if key in request:
                    self.config[key] = bool(request[key])
            self._save_config()
            self.resolve()
            return True
        elif cmd == 'refresh':
            self.last_snapshot = None
            self.emit_current()
            return True
        elif cmd == 'reloadShortcuts':
            self.store.reload()
            self.resolve()
            return True
        elif cmd == 'window':
            if self.wayland is None or not self.wayland.has_toplevels():
                return False
            action = request.get('action', '')
            if action == 'unminimize_all':
                return bool(self.wayland.window_action(action))
            window = self.window
            if (window is None or window is not self.wayland.focused_window()
                    or request.get('windowId') != window.wid):
                return False
            token = self.generation
            target = self.target

            def restored(remaining):
                if token != self.generation or window is not self.window:
                    return False
                try:
                    self._guard(token, target)
                    if action in ('minimize', 'maximize'):
                        require(self.wayland.window_action(action, expected=window), 'window_changed')
                    else:
                        require(self.wayland.window_action(action), 'window_action_failed')
                except (Refused, OSError, ValueError, subprocess.SubprocessError) as exc:
                    if remaining and str(exc) in ('inactive', 'No focused application', 'probe_pending', 'ipc_unavailable'):
                        GLib.timeout_add(50, restored, remaining - 1)
                    elif request.get('requestId') is not None:
                        self.out.line({'type': 'command-result', 'id': str(request['requestId']),
                                       'label': request.get('label', 'Window action'), 'ok': False})
                return False

            GLib.timeout_add(80, restored, 20)
            return True
        elif cmd == 'session':
            action = request.get('action', '')
            if action != 'lock' and request.get('confirmed') is not True:
                return False
            return bool(self.fallback and self.fallback.execute('session', action))
        elif cmd == 'ping':
            self.out.line({'type': 'pong'})
            return True
        else:
            self.log('unknown command: %r' % cmd)
            return False

    # -------------------------------------------------------------- resolve

    def _emit_discovery(self, state, meta, stage='', detail='', current=None, total=None, reason=''):
        payload = {
            'type': 'discovery',
            'state': state,
            'generation': meta['generation'],
            'app': meta['app'],
            'appName': meta['appName'],
            'windowId': meta.get('windowId'),
            'workspaceId': meta.get('workspaceId'),
            'output': meta.get('output', ''),
            'stage': stage,
            'detail': detail,
            'reason': reason,
        }
        if type(current) is int and type(total) is int and total > 0:
            payload['current'] = current
            payload['total'] = total
        self.out.line(payload)

    def _cancel_discovery(self, reason='Cancelled'):
        active = self._discovery
        if active is None:
            return
        self._discovery = None
        self.generation += 1
        if self.pending is not None:
            self.pending.cancel()
        self.access_busy = False
        if active.get('app') and reason == 'Cancelled':
            try:
                Cache(self.data_dir, active['app']).write('Cancelled')
            except Exception:
                pass
        self._emit_discovery('cancelled', active, stage='cancelled',
                             detail='Discovery cancelled', reason=reason)
        if reason == 'Cancelled':
            self.status = 'Cancelled'
            self.emit_current()

    def resolve(self):
        self._stop_events()
        self._event_failures = 0
        empty = self._empty_workspace
        if self._discovery is not None:
            self._cancel_discovery('window_changed')
        self.generation += 1
        self.trace('resolve', registrations=len(self.registrar.registrations))
        self.revisions.clear()
        if self.pending is not None:
            self.pending.cancel()
        self.access_busy = False
        self.last_snapshot = None
        token = self.generation
        if self.reader:
            self.reader.stop()
        self.reader = None
        self.target = None
        self.status = ''
        self.app_id, self.app_title = (self.wayland.focused_summary()
                                       if self.wayland and not empty else (None, None))
        self.window = self.wayland.focused_window() if self.wayland and not empty else None
        self.app_name = self._display_app_name(self.app_id)
        self.mapping = (self.store.match(self._shortcut_identifiers())
                        if self.app_id and self.config['shortcutMenus'] else None)
        self.resolve_fallthrough(pending=True)
        self._departed = None
        if self.app_id or not self.wayland:
            self._departed = set()
            self.pending = self.worker.submit(self._probe, token, self.app_id,
                               self.registrar.snapshot(), bool(self.wayland))
        return False

    def _probe(self, token, app, snapshot, tracked):
        if token != self.generation:
            return
        target = match = gtk = None
        try:
            for attempt in range(6):
                if token != self.generation:
                    return
                try:
                    target = focus()
                    break
                except Refused:
                    if attempt == 5:
                        raise
                    time.sleep(.05)
                except (OSError, subprocess.SubprocessError, ValueError) as exc:
                    self.trace('probe_ipc_failed', error=type(exc).__name__)
                    break
            require(not target or target[1] == app, 'probe_app_changed')
            GLib.idle_add(self._bind_focus, token, target)
            pid = target[2] if target else None
            if pid and comm(pid).startswith('xwayland-satell'):
                pid = None
            result = supervisor.run(dict(native=dict(app=app, pid=pid, tracked=tracked,
                                                     snapshot=snapshot)),
                                    lambda: token == self.generation)
            match, gtk = result['match'], result['gtk']
            GLib.idle_add(self._cache_probe, token, result['caches'])
        except supervisor.WorkerError as exc:
            self.trace('probe_failed', **exc.details)
        except Exception as exc:
            if token != self.generation:
                return
            self.trace('probe_failed', error=type(exc).__name__)
            match = gtk = None
        GLib.idle_add(self._finish_probe, token, target, match, gtk)

    def _bind_focus(self, token, target):
        if token == self.generation and target and target[1] == self.app_id:
            self.target = target
        return False

    def _cache_probe(self, token, caches):
        if token == self.generation:
            self.registrar.restore_caches(caches)
            # A snapshot can predate NameOwnerChanged, including the helper's
            # own exit. Never resurrect its PID, negative or positive hits.
            for name in self._departed or ():
                self.registrar.registrations_died(name)
        return False

    def _finish_probe(self, token, target, match, gtk):
        if token != self.generation:
            return False
        departed, self._departed = self._departed or (), None
        if match and match[0] in departed:
            match = None
        if gtk and gtk['bus_name'] in departed:
            gtk = None
        self.trace('probe_complete', compositor_pid=bool(target), registered_or_exported=bool(match), gtk=bool(gtk))
        self.target = target
        if target and target[1] != self.app_id:
            self.target = None
            return self.resolve_fallthrough()
        reader = None
        if match:
            reader = DbusMenuReader(self.session, *match, on_changed=self._reader_changed)
        elif gtk:
            reader = GtkMenuReader(self.session, **gtk, on_changed=self._reader_changed)
        if reader:
            self.reader = reader
            self.native_source = 'dbusmenu' if match else 'gtk'
            try:
                reader.start()
                reader.refresh()
                if not reader.empty():
                    return self._reader_changed_idle()
                GLib.timeout_add(1200, self._late_check, reader)
                return False
            except Exception as exc:
                self.trace('reader_failed', error=type(exc).__name__)
                reader.stop()
                self.reader = None
        return self.resolve_fallthrough()

    def _late_check(self, reader):
        if reader is self.reader and reader.empty():
            return self.resolve_fallthrough()
        return False

    def resolve_fallthrough(self, pending=False):
        self.last_tree, self.shortcut_actions = [], {}
        self.source_name = 'none'
        if self.mapping:
            if not self.mapping.get('blank'):
                self.last_tree, self.shortcut_actions = self.store.build_tree(self.mapping)
                self.source_name = 'shortcut'
        elif self.app_id:
            if self.config['fallbackMenus']:
                self.last_tree, self.fallback.actions = self.fallback.build_tree()
                self.source_name = 'fallback'
            if not pending and self.config['accessibleMenus']:
                self._accessible_menu()
        self.emit_current()
        return False

    def _cache(self):
        return Cache(self.data_dir, self.app_id, compatibility.application_build(self.target))

    def _record(self, cache):
        # Disk locks always take precedence over a live window variant.
        record = cache.read()
        if record and record['status'] == 'Ready' and self.target:
            return self._variants.get((tuple(self.target), cache.build), record)
        return record

    def _remember(self, cache):
        if not self.target or not self.target[3]:
            return
        record = cache.read()
        if not record or record['status'] != 'Ready':
            return
        key = (tuple(self.target), cache.build)
        self._variants.pop(key, None)
        self._variants[key] = record
        while len(self._variants) > 8 or sum(len(json.dumps(v)) for v in
                self._variants.values()) > compatibility.LIMIT:
            self._variants.pop(next(iter(self._variants)))

    def _accessible_menu(self):
        try:
            cache = self._cache()
            record = self._record(cache)
            self.trace('cache_lookup', hit=record is not None)
            if record is None:
                retries, retry_at = self._ipc_retries.get(self.app_id, (0, 0.0))
                if retries and time.monotonic() < retry_at:
                    self.status = 'ipc_unavailable'
                    return
                placement = self._tracked_placement(self.target)
                if not placement:
                    self.status = 'Shield placement unavailable'
                    return
                ws_id, output = placement
                cache.write('Interrupted')
                self.status = 'Setting up'
                self.access_busy = 'learning'
                meta = {
                    'cache': cache,
                    'generation': self.generation,
                    'app': self.app_id or '',
                    'appName': self.app_name or self.app_id or 'Application',
                    # Match emit_menu()'s WaylandBridge windowId space so the
                    # frontend does not self-dismiss on its own "Setting up" update.
                    'windowId': getattr(self.wayland, 'focused_wid', None),
                    'niriWindowId': self.target[0] if self.target else None,
                    'workspaceId': ws_id,
                    'output': output,
                }
                self._discovery = meta
                self._emit_discovery('active', meta, stage='starting',
                                     detail='Preparing menu discovery')
                def expire():
                    if self._discovery is meta and not meta.get('started'):
                        self._access_done(meta['generation'], cache, 'Discovery failed', None)
                    return False
                GLib.timeout_add(3000, expire)
            else:
                self.status = record['status']
                if self.status == 'Ready':
                    self._show_accessible(record['menus'])
                    self._read_states(False, pages=record.get('pages'))
        except Exception:
            self.status = 'Refresh required'

    def _show_accessible(self, menus):
        actions = {}
        tree = accessible.render(menus, actions)
        require(tree)
        self.last_tree, self.shortcut_actions = tree, actions
        self.source_name = 'atspi'
        if any(any(not n.get('label') for n in chain) for chain in actions.values()):
            self.status = 'Load live menu state'

    def _stop_events(self):
        self._objects, self._containers = {}, set()
        if self._events:
            self._events.close()
            self._events = None
        if self._event_refresh:
            GLib.source_remove(self._event_refresh)
            self._event_refresh = 0

    def _watch_states(self, menus):
        self._stop_events()
        if not self.target or not menus or not self.config['accessibleMenus']:
            return
        owner = None

        def index(nodes, tree):
            nonlocal owner
            for node, row in zip(nodes, tree):
                if node.get('separator'):
                    continue
                for field in ('_ref', '_parent'):
                    ref = node.get(field)
                    if ref and len(ref) == 2:
                        owner = owner or ref[0]
                        require(owner == ref[0])
                        if field == '_ref':
                            self._objects[ref[1]] = node, row
                        else:
                            self._containers.add(ref[1])
                index(node['children'], row['children'])

        index(menus, self.last_tree)
        paths = self._objects.keys() | self._containers
        if owner and len(paths) <= 4096 and all(len(path) <= 256 for path in paths):
            token = self.generation
            try:
                self._events = state_events.Watch(self.target, owner, paths,
                    lambda watch, batch: self._apply_events(token, watch, batch),
                    lambda watch: self._events_lost(token, watch))
            except OSError:
                self._events_lost(token, None)

    def _events_lost(self, token, watch):
        if (token != self.generation or self._stopping or watch is not self._events
                or self.source_name != 'atspi' or not self.config['accessibleMenus']):
            return
        self._stop_events()
        self.trace('events_unavailable')
        self._event_failures += 1
        # The last snapshot may have missed a disable or a replacement.
        # Keep the app menu available for explicit recovery, retire old keys.
        self.last_tree, self.shortcut_actions = [], {}
        self.revisions.clear()
        self.status = 'Refresh required'
        self.emit_current()
        if self._event_failures > 2 or self.access_busy:
            return

        def retry():
            if token != self.generation or self._stopping or self._events is not None:
                return False
            self._event_refresh = 0
            if self.source_name == 'atspi' and not self.access_busy:
                try:
                    # Reprove the owner and re-read known routes before
                    # attaching another listener. Never replay an action.
                    self._read_states(False)
                except (OSError, Refused):
                    self.trace('events_unavailable')
            return False

        delay = (500, 2000)[self._event_failures - 1]
        self._event_refresh = GLib.timeout_add(delay, retry)

    def _apply_events(self, token, watch, batch):
        if (watch is not self._events or token != self.generation or
                self.source_name != 'atspi' or not self.config['accessibleMenus']):
            return
        # Only indexed objects enter the helper's bounded batch.
        structural = batch['overflow']
        changed = False
        for path, field, value in batch['changes']:
            if field == 'structure':
                structural |= path in self._containers or path in self._objects
                continue
            if path not in self._objects or field not in state_events.BITS:
                continue
            node, row = self._objects[path]
            bit = state_events.BITS[field]
            state = node.get('_state')
            if state is None or (bit in state) == value:
                continue
            (state.add if value else state.discard)(bit)
            changed = True
            if node['role'] == 37 and field == 'selected':
                structural = True
            if node.get('control_disabled') and field == 'enabled' and value:
                structural = True
            row['enabled'] = bool(node.get('label') and not node.get('control_disabled')
                                  and (row['children'] or row['key'] in self.shortcut_actions)
                                  and {accessible.VISIBLE, accessible.ENABLED} <= state
                                  and ('control_action' not in node or accessible.SHOWING in state))
            if row['toggleType']:
                row['toggleState'] = (accessible.SELECTED if node['role'] == 37 else 4) in state
        if changed:
            self.last_snapshot = None
            self.emit_current()
        if structural and not self._event_refresh:
            def refresh():
                if token != self.generation or watch is not self._events:
                    self._event_refresh = 0
                    return False
                if self.access_busy:
                    return True
                self._event_refresh = 0
                try:
                    self._read_states(False, structural=True)
                except Refused:
                    self.status = 'Refresh required'
                    self.emit_current()
                return False
            self._event_refresh = GLib.timeout_add(450, refresh)

    def _read_states(self, reveal, pages=None, structural=False):
        if self.access_busy or not self.config['accessibleMenus']:
            return
        record = self._record(self._cache())
        require(record and record['status'] == 'Ready')
        self.access_busy = True if reveal else 'passive'
        payload = dict(refresh=record['menus'], reveal=reveal)
        if structural:
            payload['structural'] = True
        cached_pages = pages if pages is not None else record.get('pages')
        if cached_pages:
            payload['pages'] = cached_pages
        self.pending = self.worker.submit(self._access, self.generation, self.target,
                                          None, payload)

    def _guard(self, token, target, native_dispatch=False):
        require(token == self.generation, 'generation_changed')
        window = self.window
        require(window and window is self.wayland.focused_window() and not self._empty_workspace, 'window_changed')
        # A popup can leave the foreign-toplevel activation bit stale.
        # Only an explicitly requested native D-Bus dispatch can use
        # independent compositor identity instead. Discovery and all
        # keyboard input retain the original activation requirement.
        source = self.source_name
        native_identity = False
        if native_dispatch and source in ('dbusmenu', 'gtk') and target and target[3]:
            name = comm(target[2])
            native_identity = bool(name and not name.startswith(
                ('xwayland-satell', 'xdg-dbus-proxy')))
        require(window.activated or native_identity, 'inactive')
        try:
            live = focus()
        except Refused as exc:
            if str(exc) != 'ipc_unavailable':
                raise
            # Single bounded retry on a transient compositor stall; never
            # relax identity matching.
            time.sleep(.08)
            live = focus()
        if target is None:
            require(live is None, 'probe_pending')
        else:
            require(live is not None, 'ipc_unavailable')
            require(live[0] == target[0], 'compositor_window_changed')
            require(live[1] == target[1], 'app_changed')
            require(live[2:] == target[2:], 'process_changed')
        require(token == self.generation and window is self.window
                and window is self.wayland.focused_window()
                and (window.activated or (native_identity and source == self.source_name)),
                'focus_changed')

    def _access(self, token, target, cache, entry):
        discovery_meta = self._discovery if (cache and self._discovery and self._discovery['generation'] == token) else None
        expected_ws = discovery_meta.get('workspaceId') if discovery_meta else None

        def guard():
            self._guard(token, target)
            if expected_ws is not None:
                require(self._tracked_placement(target) == (expected_ws, discovery_meta['output'])
                        and self._discovery is discovery_meta, 'workspace_changed')

        def on_progress(info):
            if token != self.generation or not discovery_meta:
                return
            def push():
                if token == self.generation and self._discovery is discovery_meta:
                    self._emit_discovery(
                        'active', discovery_meta,
                        stage=str(info.get('stage') or 'scanning'),
                        detail=str(info.get('detail') or ''),
                        current=info.get('current'),
                        total=info.get('total'),
                    )
                return False
            GLib.idle_add(push)

        status, menus = 'Discovery failed', None
        try:
            for _ in range(10):
                if self.window and self.window.activated:
                    break
                time.sleep(.04)
            guard()
            require(target and unique_process_window(target), 'Ambiguous window')
            request = dict(access=dict(target=target, learn=bool(cache), entry=entry))
            menus = supervisor.run(request, lambda: token == self.generation, guard,
                                   on_progress=on_progress if discovery_meta else None)['menus']
            if cache:
                accessible.render(menus, {})
            if menus is not None:
                guard()
            status = 'Ready'
        except Refused as exc:
            self.trace('access_rejected', reason=str(exc))
            status = str(exc) if str(exc) in accessible_reasons else 'Cancelled'
        except Exception as exc:
            self.trace('access_error', error=type(exc).__name__)
            status = 'Discovery failed' if cache else 'Refresh required'
        replace_surface = False
        if not cache and menus and entry:
            if isinstance(entry, (list, tuple)):
                # render() retains tuples until the worker's JSON boundary.
                replace_surface = entry[0].get('surface') in ('tabs', 'strip')
            elif isinstance(entry, dict) and entry.get('refresh'):
                page = accessible.active_ribbon_tab(menus)
                replace_surface = bool(entry.get('structural') or
                    (entry.get('reveal') and any(n.get('surface') for n in menus)) or
                    (page and page not in entry.get('pages', {})))
        GLib.idle_add(self._access_done, token, cache, status, menus, replace_surface)

    def _access_done(self, token, cache, status, menus, replace_surface=False):
        if token != self.generation:
            return False
        discovery_meta = self._discovery if (self._discovery and self._discovery['generation'] == token) else None
        if discovery_meta is not None:
            self._discovery = None
        self.access_busy = False
        self.status = status
        self.trace('access_result', learning=bool(cache), status=status)
        try:
            if cache:
                if status == 'Ready':
                    require(menus and accessible.render(menus, {}))
                if status == 'ipc_unavailable':
                    # Bound transient compositor-stall retries with backoff, then
                    # lock permanently so degraded IPC cannot spin in rediscovery.
                    retries = self._ipc_retries.get(self.app_id, (0, 0.0))[0] + 1
                    if retries >= 3:
                        self._ipc_retries.pop(self.app_id, None)
                        cache.write('ipc_unavailable')
                    else:
                        cooldown = 5.0 if retries == 1 else 30.0
                        self._ipc_retries[self.app_id] = (retries, time.monotonic() + cooldown)
                        if (existing := cache.read()) and existing.get('status') == 'Interrupted':
                            cache.path.unlink(missing_ok=True)
                else:
                    if status == 'Ready':
                        self._ipc_retries.pop(self.app_id, None)
                    saved = accessible.persistent(menus) if status == 'Ready' else None
                    pages = None
                    if status == 'Ready':
                        tab_key = accessible.active_ribbon_tab(menus)
                        if tab_key:
                            pages = {tab_key: saved}
                    cache.write(status, saved, pages=pages)
            if menus and status == 'Ready':
                if replace_surface:
                    accessible.render(menus, {})
                    saved = accessible.persistent(menus)
                    c = self._cache()
                    existing = self._record(c)
                    pages = dict(existing.get('pages', {})) if existing and existing.get('status') == 'Ready' else {}
                    tab_key = accessible.active_ribbon_tab(menus)
                    if tab_key:
                        # Replacing an existing dict entry does not move it to
                        # the end; explicitly update recency for LRU eviction.
                        pages.pop(tab_key, None)
                        pages[tab_key] = saved
                    c.write('Ready', saved, pages=pages or None)
                if cache:
                    self._remember(cache)
                elif replace_surface:
                    self._remember(c)
                self._show_accessible(menus)
                self._watch_states(menus)
            elif not cache and self.source_name == 'atspi' and status == 'Ready':
                self._read_states(False)
        except Exception:
            self.status = 'Refresh required'
        try:
            self.emit_current()
        except Exception:
            self.status = 'Refresh required'
            self.last_snapshot = None
        if discovery_meta is not None:
            state = {'Ready': 'done', 'Cancelled': 'cancelled'}.get(self.status, 'failed')
            self._emit_discovery(state, discovery_meta, stage=state,
                                 detail=self.status, reason='' if state == 'done' else self.status)
        return False

    def _shortcut_identifiers(self):
        identifiers = [self.app_id, self.app_title]
        if self.app_id and '.' in self.app_id:
            identifiers.append(self.app_id.rsplit('.', 1)[-1])
        return identifiers

    def _reader_changed(self):
        reader = self.reader

        def publish():
            if not self._stopping and reader is self.reader:
                self._reader_changed_idle()
            return False

        GLib.idle_add(publish)

    def _reader_changed_idle(self):
        if self.reader is not None and self.reader.empty() and self.source_name in ('dbusmenu','gtk'):
            return self.resolve_fallthrough()
        if self.reader is not None and not self.reader.empty():
            if self.source_name != self.native_source:
                self._stop_events()
                self._cancel_discovery('native_menu')
                self.generation += 1
                self.access_busy = False
                self.status = ''
            self.source_name = self.native_source
            self.last_tree = self.tree_payload(self.reader)
            self.emit_current()
        return False

    @staticmethod
    def tree_payload(reader):
        tree = reader.tree
        if tree.root is None:
            return []
        return _node_to_dict_children(tree, tree[tree.root])

    # ------------------------------------------------------------- activate

    def trace(self, event, **fields):
        """Only internal codes and counts. Never request data, titles or keys."""
        if not self.debug:
            return
        identity = hashlib.sha256((self.app_id or '').encode()).hexdigest()[:10]
        record = dict(time=int(time.time()), monotonic_ms=round(time.monotonic()*1000),
                      event=event, app=identity,
                      backend=self.source_name, generation=self.generation,
                      revision=self.out.tree_seq, **fields)
        try:
            path = os.path.join(self.data_dir, 'menu-debug.jsonl')
            fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'a') as stream:
                if os.fstat(fd).st_size > 1024 * 1024:
                    stream.seek(0)
                    stream.truncate()
                stream.write(json.dumps(record) + '\n')
        except OSError as exc:
            self.debug = False
            self.out.line(dict(type='diagnostic', error='debug_write', errno=exc.errno))

    def _bindings(self):
        """Compare command identity across display-only changes."""
        if self.source_name in ('gtk', 'dbusmenu') and self.reader:
            reader = self.reader
            owner = (getattr(reader, 'sender', None), getattr(reader, 'menu_path', None),
                     getattr(reader, 'bus_name', None), getattr(reader, 'win_path', None))
            return {key: (owner, value, getattr(reader, 'targets', {}).get(key))
                    for key, value in reader.actions.items()}
        if self.source_name == 'fallback':
            return dict(self.fallback.actions)
        if self.source_name == 'atspi':
            return {key: tuple((n.get('role'), n.get('label'), n.get('digest'), n.get('_page'), n.get('control_action'))
                               for n in chain)
                    for key, chain in self.shortcut_actions.items()}
        return dict(self.shortcut_actions)

    def _revision_error(self, revision, key):
        previous = self.revisions.get(revision)
        if not previous:
            return None if revision == self.out.tree_seq == 0 else 'expired_revision'
        generation, source, bindings = previous
        if generation != self.generation:
            return 'generation_changed'
        if source != self.source_name:
            return 'backend_changed'
        if key not in bindings:
            return 'unknown_key'
        if bindings[key] != self._bindings().get(key):
            return 'action_replaced'
        if not enabled_key(self.last_tree, key):
            return 'disabled_or_hidden'
        return None

    def activate(self, key, request_id=None, label=None):
        def report_failure(reason):
            if request_id is None:
                return
            self.out.line({
                'type': 'command-result',
                'id': str(request_id),
                'label': str(label or 'Menu action'),
                'ok': False,
                'error': str(reason),
            })

        if self.source_name == 'atspi' and self.access_busy == 'passive' and enabled_key(self.last_tree, key):
            self.generation += 1
            self.pending.cancel()
            self.access_busy = False
            self.revisions.clear()
            self.revisions[self.out.tree_seq] = (self.generation, self.source_name, self._bindings())
        token, revision = self.generation, self.out.tree_seq
        requested_window = self.window

        def restored(remaining):
            if token != self.generation:
                self.trace('generation_changed')
                return False
            if isinstance(self.reader, DbusMenuReader) and self.reader.layout_dirty:
                self.trace('layout_pending' if remaining else 'layout_timeout')
                if remaining:
                    GLib.timeout_add(50, restored, remaining-1)
                else:
                    report_failure('layout_timeout')
                return False
            reason = self._revision_error(revision, key)
            if reason:
                self.trace(reason)
                report_failure(reason)
                return False
            try:
                # Only reversible window requests may address the captured
                # Wayland handle while an application probe is pending.
                # Never use this path for keys, application actions or close.
                if self.source_name == 'fallback' and self.target is None:
                    action = self.fallback.actions.get(key)
                    if action in (('window', 'maximize'), ('window', 'minimize')):
                        require(requested_window is not None and self.window is requested_window,
                                'window_changed')
                        require(requested_window.activated, 'inactive')
                        require(self.wayland.window_action(action[1], expected=requested_window),
                                'window_changed')
                        return False
                self._guard(token, self.target,
                            native_dispatch=self.source_name in ('dbusmenu', 'gtk'))
            except (Refused, OSError, subprocess.SubprocessError, ValueError) as exc:
                reason = str(exc) if isinstance(exc, Refused) else 'ipc_unavailable'
                self.trace('focus_wait' if remaining else 'focus_timeout', reason=reason)
                if remaining and reason in ('inactive', 'No focused application', 'probe_pending', 'ipc_unavailable'):
                    GLib.timeout_add(50, restored, remaining-1)
                else:
                    report_failure(reason)
                return False
            self.trace('focus_restored', niri=bool(self.target))
            try:
                self._dispatch(str(key))
            except Refused as exc:
                self.trace('rejected', reason=str(exc))
                report_failure(str(exc))
            except Exception as exc:
                self.trace('dispatch_error', error=type(exc).__name__)
                report_failure(type(exc).__name__)
            return False

        # Nested Niri can take a full second to return activation after
        # the popup closes. Wait for proof, never retry a dispatched command.
        GLib.timeout_add(250 if self.source_name == 'shortcut' else 80, restored,
                         36 if self.source_name in ('shortcut', 'atspi') else 14)
        return True

    def _dispatch(self, key):
        source = self.source_name
        if source in ('dbusmenu', 'gtk'):
            reader = self.reader
            same_app = sum(w.app_id == self.app_id for w in list(
                self.wayland.toplevels.values()))
            if self.target and not comm(self.target[2]).startswith('xwayland-satell'):
                owner = reader.sender if source == 'dbusmenu' else reader.bus_name
                require(matches(self.app_id, self.target[2], self.registrar._sender_pid(owner)),
                        'native_owner_mismatch')
                if not unique_process_window(self.target):
                    require(source == 'gtk', 'Ambiguous window')
                    action = reader.actions.get(key, '')
                    require(action.startswith('app.') or (
                        action.startswith('win.') and reader.win_path and
                        self.gtk_probe._find_window_path(owner, reader.app_path) == reader.win_path),
                        'Ambiguous window')
            else:
                require(same_app == 1, 'Ambiguous window')
            self.trace('owner_validated', windows=same_app)
            old = reader.actions.get(key)
            require(old is not None, 'missing_native_action')
            require(enabled_key(self.tree_payload(reader), key), 'native_disabled')
            self.trace('action_resolved')
            self._guard(self.generation, self.target, native_dispatch=True)
            accepted = reader.activate(key)
            self.trace('native_request', accepted=bool(accepted),
                       error=None if accepted else getattr(reader, 'dispatch_error', 'rejected'))
            require(accepted, 'native_rejected')
            if accepted:
                GLib.timeout_add(RESEND_AFTER_ACTIVATE_MS, self._reemit_after_activate)
        elif source in ('shortcut', 'atspi'):
            entry = self.shortcut_actions.get(key)
            require(entry, 'missing_mapping')
            self.trace('action_resolved')
            if source == 'atspi':
                require(enabled_key(self.last_tree, key))
            if source == 'atspi' or 'accesskit' in entry:
                require(self.config['accessibleMenus'], 'accessibility_disabled')
                if self.access_busy:
                    self.trace('access_busy')
                    return
                if source == 'shortcut':
                    require(self.app_id.lower() in {str(i).lower() for i in self.mapping.get('identifiers', [])})
                self.access_busy = True
                self.pending = self.worker.submit(self._access, self.generation, self.target, None, entry)
            elif entry.get('action') and '.' in self.app_id:
                accepted = self.keyer.activate_action(self.app_id, '/' + self.app_id.replace('.', '/'),
                                           entry['action'], target=entry.get('target'))
                self.trace('gtk_mapping_request', accepted=bool(accepted))
            elif entry.get('accel'):
                sent = self.keyer.send(entry['accel'])
                self.trace('keyboard_request', sent=sent)
                if not sent:
                    self.status = self.keyer.last_error or 'Keyboard input failed'
                    self.emit_current()
                require(sent, 'keyboard_failed')
        elif source == 'fallback':
            action = self.fallback.actions.get(key)
            if action:
                self.fallback.execute(*action)
                GLib.timeout_add(RESEND_AFTER_ACTIVATE_MS, self._reemit_after_activate)
    def _reemit_after_activate(self):
        if self._stopping:
            return False
        if self.reader is not None:
            try:
                self.reader.refresh()
            except Exception:
                pass
            if not self.reader.empty():
                self.last_tree = self.tree_payload(self.reader)
        self.emit_current()
        return False

    # ----------------------------------------------------------------- emit

    def emit_current(self):
        app = self.app_id or ''
        title = self.app_title or ''
        source = self.source_name if self.last_tree else 'none'
        _add_accel_labels(self.last_tree)
        window_id = getattr(self.wayland, 'focused_wid', None)
        snapshot = (app, title, source, self.status, window_id, json.dumps(self.last_tree))
        if snapshot == self.last_snapshot:
            return
        self.last_snapshot = snapshot
        self.revisions[self.out.tree_seq + 1] = (self.generation, source, self._bindings())
        if len(self.revisions) > 8:
            del self.revisions[next(iter(self.revisions))]
        self.trace('publish', status=self.status, headings=len(self.last_tree),
                   published=self.out.tree_seq+1)
        self.out.emit_menu(app, title, source, self.last_tree,
                           self.app_name or '', self.status, window_id)

    # ------------------------------------------------------------------ run

    def run(self):
        loop = GLib.MainLoop()

        def stop(_signum, _frame):
            GLib.idle_add(loop.quit)

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)

        try:
            loop.run()
        finally:
            self.shutdown()

    def shutdown(self):
        if self._stopping:
            return
        self._stopping = True
        self._cancel_workspace_sample_timer()
        self._stop_events()
        self._ready = False
        if self._discovery is not None:
            self._emit_discovery('cancelled', self._discovery, stage='cancelled',
                                 detail='Menu service stopped', reason='shutdown')
            self._discovery = None
        self.trace('shutdown')
        self.generation += 1
        self.worker.shutdown(wait=True, cancel_futures=True)
        if self._workspace_socket:
            self._workspace_socket.close()
        for source in (self._workspace_watch, self._workspace_retry, self._workspace_timeout,
                       self._heartbeat_id, self._initial_id, self._watch_id, self._resolve_id):
            if source:
                GLib.source_remove(source)
        if self._death_watch is not None and self.session.get_is_connected():
            self._death_watch.remove()
        if self.reader is not None:
            try:
                self.reader.stop()
            except Exception:
                pass
        if self.wayland is not None:
            self.wayland.stop()
        if self._http is not None:
            self._http.shutdown()
            self._http.server_close()
            self._http = None
            CommandServer.daemon_ref = None
        self.reader = None
        if self.registrar:
            self.registrar.stop()
        if self.session and self.session.get_is_connected():
            self.session.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', required=True,
                        help='persistent data directory')
    parser.add_argument('--shortcuts', required=True,
                        help='directory with built-in shortcut mappings')
    parser.add_argument('--plugin', default='amancode22/global-menu',
                        help='plugin marker used for pkill cleanup')
    parser.add_argument('--verbose', action='store_true')
    args = parser.parse_args()

    data = Path(args.data)
    data.mkdir(parents=True, exist_ok=True)
    with (data / 'daemon.lock').open('a') as lock:
        # Noctalia sends TERM asynchronously and allows three seconds to exit.
        for attempt in range(41):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if attempt == 40:
                    print('global-menu already running', file=sys.stderr)
                    return 1
                time.sleep(.1)
        pid = data / 'daemon.pid'
        daemon = GlobalMenuDaemon(args.data, args.shortcuts, args.verbose)
        pid.write_text(str(os.getpid()))
        try:
            if not daemon.setup():
                return 1
            daemon.run()
        finally:
            try:
                daemon.shutdown()
            finally:
                pid.unlink(missing_ok=True)
    return 0


def strip_mnemonics(label):
    """'_File' -> 'File', '__' -> '_'.

    dbusmenu and GTK menus mark mnemonics with '_'. Qt converts its own
    '&' markers to '_' when it exports a menu over dbusmenu (and '&&' to
    a plain '&'), so a '&' that reaches us is a literal ampersand and is
    left alone."""
    return label.replace('__', '\0').replace('_', '').replace('\0', '_')


def accel_label(raw):
    """'<Ctrl><Shift>c' -> 'Ctrl+Shift+c': the accelerator as the panel
    and the HUD display it."""
    modifiers = {'primary':'Ctrl','control':'Ctrl','ctrl':'Ctrl',
                 'shift':'Shift','alt':'Alt','super':'Super','meta':'Meta'}
    out = re.sub(r'<([^<>]*)>', lambda m: modifiers.get(
        m.group(1).lower(), m.group(1)) + '+', str(raw or ''))
    if out.endswith('+'):
        out = out[:-1]
    return out.replace('_', ' ')


def _add_accel_labels(nodes):
    """Give every item that has an accelerator a display-ready
    'accelLabel', whatever source built the tree."""
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        if node.get('accel'):
            label = accel_label(node['accel'])
            if label:
                node['accelLabel'] = label
        _add_accel_labels(node.get('children'))


def _node_to_dict_children(tree, node):
    out = []
    current_section = None
    for child in tree.children(node.identifier):
        data = child.data
        if not getattr(data, 'visible', True):
            continue
        if getattr(data, 'separator', False):
            out.append({'separator': True})
            continue
        section = getattr(data, 'section', None)
        if current_section is not None and section != current_section:
            out.append({'separator': True})
        current_section = section

        d = _node_to_dict(tree, child)
        if not d['label'] and 'children' not in d:
            continue
        out.append(d)
    return out


def _node_to_dict(tree, node):
    data = node.data
    d = {
        # display text without mnemonic markers; 'key' keeps the raw
        # path because activation looks items up by it
        'label': strip_mnemonics(str(getattr(data, 'label', '') or
                                     node.tag or '')),
        'key': str(getattr(data, 'text', '') or node.tag or ''),
        'enabled': bool(getattr(data, 'enabled', True)),
        'toggleType': str(getattr(data, 'toggle_type', '') or ''),
        'toggleState': bool(getattr(data, 'toggle_state', False)),
    }
    accel = str(getattr(data, 'accel', '') or '')
    if accel:
        d['accel'] = accel
    if getattr(data, 'app_menu', False):
        d['appMenu'] = True
    children = _node_to_dict_children(tree, node)
    if children:
        d['children'] = children
    return d


if __name__ == '__main__':
    sys.exit(main())
, '', name) or name
        else:
            base = re.sub(r'\.exe    def setup(self):
        from dbus.mainloop.glib import threads_init
        threads_init()
        self.trace('startup')
        try:
            self.session = dbus.SessionBus(private=True, mainloop=DBusGMainLoop())
            self.session.set_exit_on_disconnect(False)
            self.session.call_on_disconnection(self._disconnected)
        except dbus.exceptions.DBusException as exc:
            self.out.line({'type': 'fatal', 'error':
                           'no session bus: %s' % exc})
            return False

        self._load_config()
        # Wait for the current shell configuration before touching AT-SPI.
        self.config['accessibleMenus'] = False

        self.registrar = Registrar(self.session, on_change=self._schedule_resolve,
                                   log=self.log)
        self.gtk_probe = GtkProbe(self.session, log=self.log)

        user_shortcuts = os.path.expanduser(
                '~/.config/noctalia/global-menu/shortcuts/apps')
        self.store = ShortcutStore(self.shortcuts_dir, user_shortcuts,
                                   log=self.log)

        self.wayland = WaylandBridge(on_focus=self._on_focus_changed,
                                     on_update=self._on_windows_changed,
                                     on_disconnect=self._on_wayland_disconnected,
                                     log=self.log)
        if not self.wayland.start():
            self.wayland.stop()
            self.wayland = None
            self.log('no wayland tracking; menus match by single '
                     'registration only')

        self.fallback = FallbackMenu(self.session, self.wayland)

        self._start_http()
        self._watch_bus_deaths()
        self._watch_workspaces()

        if self.wayland is not None:
            self._watch_id = GLib.io_add_watch(self.wayland.get_watch_fd(), GLib.IO_IN,
                              self._on_wayland_watch)

        self._heartbeat_id = GLib.timeout_add(HEARTBEAT_MS, self._heartbeat)
        self.registrar.start()
        self._ready = True
        self.trace('ready', registrar=self.registrar.owned)
        self._emit_hello()
        # publish the focused window's state (maximized/minimized/...)
        self._emit_window_state()
        self._refresh_workspace_sample()
        # first resolve once things settle
        self._initial_id = GLib.timeout_add(600, self._initial_resolve)
        return True

    def _disconnected(self, _connection):
        if self._ready:
            self.trace("bus_disconnected")
            os.kill(os.getpid(), signal.SIGTERM)

    def _schedule_resolve(self):
        if self._ready and not self._resolve_id:
            self._resolve_id = GLib.idle_add(self._deferred_resolve)

    def _deferred_resolve(self):
        self._resolve_id = 0
        if self._ready:
            self._empty_workspace = False
            self.resolve()
        return False

    def _initial_resolve(self):
        self._initial_id = 0
        if not self.generation:
            self.resolve()
        return False

    def _emit_hello(self):
        """The one-time handshake: port + private token for the HTTP API."""
        caps = self.wayland.capabilities() if self.wayland is not None else {}
        self.out.line({
            'type': 'hello', 'protocol': PROTOCOL, 'debug': self.debug,
            'port': self._http_port,
            'token': self.token,
            'features': {
                'toplevels': self.wayland is not None,
                'fullscreen': (self.wayland is not None and
                               self.wayland.has_toplevels() and
                               self.wayland.manager_version >= 2),
                'extWorkspace': bool(caps.get('extWorkspace')),
                'extToplevelList': bool(caps.get('extToplevelList')),
                'workspaceAdapter': caps.get('workspaceAdapter'),
                'wtype': self.keyer.available(),
                'registrar': self.registrar.owned,
                'shortcuts': len(self.store.mappings),
            },
        })

    def _start_http(self):
        CommandServer.daemon_ref = self
        server = ThreadingHTTPServer(('127.0.0.1', 0), CommandServer)
        self._http = server
        self._http_port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  name='globalmenu-http')
        thread.daemon = True
        thread.start()

    def _watch_bus_deaths(self):
        self._death_watch = self.session.add_signal_receiver(
                self._bus_name_vanished, 'NameOwnerChanged',
                'org.freedesktop.DBus', 'org.freedesktop.DBus',
                '/org/freedesktop/DBus')

    def _bus_name_vanished(self, name, old, new):
        if self._ready and name and not new and self.registrar:
            if self._departed is not None:
                self._departed.add(str(name))
            self.registrar.registrations_died(str(name))
            if self.reader and name in (getattr(self.reader, 'sender', None),
                                        getattr(self.reader, 'bus_name', None)):
                self._schedule_resolve()

    def _watch_workspaces(self):
        self._workspace_retry = 0
        if self._stopping or self._workspace_watch:
            return False
        try:
            if compatibility.focus_provider() != 'niri':
                return False
            sock = self._workspace_socket = socket.socket(socket.AF_UNIX)
            sock.settimeout(.35)
            sock.connect(os.environ['NIRI_SOCKET'])
            sock.sendall(b'"EventStream"\n')
            sock.setblocking(False)
            self._workspace_buffer = bytearray()
            flags = GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR | GLib.IO_NVAL
            self._workspace_watch = GLib.io_add_watch(sock.fileno(), flags, self._workspace_events)
            self._workspace_timeout = GLib.timeout_add(2000, self._snapshot_expired, sock)
        except (OSError, Refused):
            self._workspace_lost()
        return False

    def _snapshot_expired(self, sock):
        if sock is self._workspace_socket and self._workspace_since is None:
            self._workspace_timeout = 0
            self._workspace_lost()
        return False

    def _workspace_lost(self):
        for source in (self._workspace_watch, self._workspace_timeout):
            if source:
                GLib.source_remove(source)
        self._workspace_watch = self._workspace_timeout = 0
        if self._workspace_socket:
            self._workspace_socket.close()
            self._workspace_socket = None
        self._workspaces.clear()
        self._focused_space = None
        self._workspace_sample = None
        self._workspace_sample_rev += 1
        self._emit_window_state()
        self._refresh_workspace_sample()
        if self._discovery is not None:
            self._cancel_discovery('workspace_tracking_lost')
            self.status = 'Interrupted'
            self.emit_current()
        # A flapping socket cannot reset its budget just by connecting.
        if self._workspace_since is not None and time.monotonic() - self._workspace_since >= 30:
            self._workspace_attempts = 0
        self._workspace_since = None
        delays = (500, 2000, 5000)
        if not self._stopping and not self._workspace_retry and self._workspace_attempts < len(delays):
            delay = delays[self._workspace_attempts]
            self._workspace_attempts += 1
            self._workspace_retry = GLib.timeout_add(delay, self._watch_workspaces)

    def _workspace_events(self, _fd, condition):
        try:
            require(not condition & (GLib.IO_HUP | GLib.IO_ERR | GLib.IO_NVAL))
            data = self._workspace_socket.recv(65536)
            require(data)
            self._workspace_buffer.extend(data)
            require(len(self._workspace_buffer) <= 4 * 1024 * 1024)
            while b'\n' in self._workspace_buffer:
                raw, _, self._workspace_buffer = self._workspace_buffer.partition(b'\n')
                event = json.loads(raw)
                require(isinstance(event, dict) and 'Err' not in event)
                self._workspace_event(event)
            return True
        except BlockingIOError:
            return True
        except (OSError, ValueError, Refused, KeyError, TypeError, AttributeError):
            self._workspace_watch = 0  # Returning False removes this source.
            self._workspace_lost()
            return False

    def _workspace_event(self, event):
        # Consume the atomic initial snapshot and ordered Niri deltas. Do
        # not block the UI loop on another compositor round trip per event.
        if 'WorkspacesChanged' in event:
            rows = event['WorkspacesChanged']['workspaces']
            require(isinstance(rows, list) and all(isinstance(w, dict)
                    and type(w.get('id')) is int and type(w.get('is_focused')) is bool
                    and 'active_window_id' in w and 'output' in w for w in rows))
            require(sum(w['is_focused'] for w in rows) <= 1)
            if self._workspace_timeout:
                GLib.source_remove(self._workspace_timeout)
                self._workspace_timeout = 0
            if self._workspace_since is None:
                self._workspace_since = time.monotonic()
            self._workspaces = {w['id']: w for w in rows}
            self._focused_space = next((w['id'] for w in rows if w['is_focused']), None)
        elif 'WorkspaceActiveWindowChanged' in event:
            change = event['WorkspaceActiveWindowChanged']
            ws = self._workspaces.get(change['workspace_id'])
            if ws:
                ws['active_window_id'] = change['active_window_id']
            if change['workspace_id'] != self._focused_space:
                return
        elif event.get('WorkspaceActivated', {}).get('focused') is True:
            self._focused_space = event['WorkspaceActivated']['id']
        else:
            return
        ws = self._workspaces.get(self._focused_space)
        if ws is None:
            require(self._discovery is None)
            return
        self._workspace_sample = None
        self._workspace_sample_rev += 1
        self._cancel_workspace_sample_timer()
        empty = ws['active_window_id'] is None
        moved = self._discovery and (
            ws['id'] != self._discovery['workspaceId'] or
            ws['output'] != self._discovery['output'] or
            ws['active_window_id'] != self._discovery.get('niriWindowId', ws['active_window_id']))
        if empty != self._empty_workspace or moved:
            self._empty_workspace = empty
            self.resolve()
        elif self.status == 'Shield placement unavailable' and self._tracked_placement(self.target):
            self._schedule_resolve()
        self._emit_window_state()

    def _tracked_placement(self, target):
        ws = self._workspaces.get(self._focused_space)
        if (self._workspace_watch and target and ws and ws['active_window_id'] == target[0]
                and isinstance(ws['output'], str) and ws['output']):
            return ws['id'], ws['output']
        return None

    def _on_wayland_watch(self, _fd, _condition):
        if self.wayland:
            self.wayland.drain()
        return True

    def _on_focus_changed(self, app_id, title):
        if self._ready:
            self._workspace_sample_rev += 1
            self._workspace_sample = None
            self._empty_workspace = False
            self.resolve()
            self._refresh_workspace_sample()

    def _on_wayland_disconnected(self):
        # Resolve clears the Phase 6 generation, cancels discovery and retires
        # readers. Never keep a detached handle as an action target.
        self._workspace_sample_rev += 1
        self._workspace_sample = None
        self._cancel_workspace_sample_timer()
        self._empty_workspace = True
        if self._ready:
            self.resolve()
            self._emit_window_state()

    def _on_windows_changed(self):
        self._workspace_sample_rev += 1
        self._workspace_sample = None
        GLib.idle_add(self._emit_window_state)
        self._refresh_workspace_sample()

    def _workspace_event_snapshot(self):
        if not getattr(self, '_workspace_watch', 0):
            return None
        return self._workspaces.get(self._focused_space)

    def _cancel_workspace_sample_timer(self):
        timer = getattr(self, '_workspace_sample_timer', 0)
        if timer:
            GLib.source_remove(timer)
            self._workspace_sample_timer = 0

    def _sample_provider(self):
        bridge = self.wayland
        if (not bridge or not bridge.has_toplevels() or self._workspace_event_snapshot() is not None):
            return None
        return getattr(bridge, 'workspace_provider', None)

    def _refresh_workspace_sample(self):
        # Phase 6's ordered workspace event stream wins when available.
        # Optional occupancy queries supplement other compositors without
        # replacing process/focus proof or touching the accessibility worker.
        if getattr(self, '_stopping', False) or not getattr(self, '_ready', False):
            return
        provider = self._sample_provider()
        if not provider:
            self._cancel_workspace_sample_timer()
            return
        win = self.wayland.focused_window()
        if win is not None and not win.activated:
            if not self._workspace_sample_timer:
                self._workspace_sample_timer = GLib.timeout_add(750, self._workspace_sample_tick)
        else:
            self._cancel_workspace_sample_timer()
        if self._workspace_sample_running:
            return
        self._workspace_sample_running = True
        rev = self._workspace_sample_rev
        bridge = self.wayland

        def work():
            try:
                result = query_workspace_desktop(provider)
            except Exception:
                result = None
            GLib.idle_add(self._workspace_sample_answered, bridge, provider, rev, result)

        threading.Thread(target=work, name='workspace-occupancy', daemon=True).start()

    def _workspace_sample_tick(self):
        win = self.wayland.focused_window() if self.wayland else None
        if not self._sample_provider() or win is None or win.activated:
            self._workspace_sample_timer = 0
            return False
        self._refresh_workspace_sample()
        return True

    def _workspace_sample_answered(self, bridge, provider, rev, result):
        self._workspace_sample_running = False
        if not self._ready or self._stopping or self.wayland is not bridge:
            return False
        if provider != self._sample_provider():
            return False
        if rev != self._workspace_sample_rev:
            self._refresh_workspace_sample()
            return False
        self._workspace_sample = (provider, rev, result, time.monotonic())
        if type(result) is bool and result != self._empty_workspace:
            self._empty_workspace = result
            self.resolve()
        self._emit_window_state()
        return False

    def _emit_window_state(self):
        """Publish explicit occupancy reliability separately from window state."""
        if self.wayland is None:
            return False
        state = self.wayland.window_state()
        event = self._workspace_event_snapshot()
        sample = getattr(self, '_workspace_sample', None)
        if not self.wayland.has_toplevels():
            state, desktop, reliability = None, False, 'unsupported'
        elif event is not None:
            desktop, reliability = event['active_window_id'] is None, 'known'
        elif (sample is not None and sample[:2] == (self._sample_provider(), self._workspace_sample_rev)
              and type(sample[2]) is bool and time.monotonic() - sample[3] <= 10):
            desktop, reliability = sample[2], 'known'
        else:
            windows = tuple(self.wayland.toplevels.copy().values())
            desktop = not any(not w.minimized or w.activated for w in windows)
            reliability = 'stale' if sample else ('unknown' if self._sample_provider() else 'unsupported')
        occupancy = (desktop, reliability)
        if state != self._last_window_state or occupancy != getattr(self, '_last_desktop_state', None):
            self._last_window_state = dict(state) if state else None
            self._last_desktop_state = occupancy
            self.out.line({'type': 'window', 'state': self._last_window_state,
                           'desktop': desktop, 'desktopState': reliability})
        return False

    def _heartbeat(self):
        self.trace('heartbeat', registrar=self.registrar.owned)
        self.out.line({'type': 'ping', 't': int(time.time() * 1000)})
        return True

    # --------------------------------------------------------------- config

    def _config_path(self):
        return os.path.join(self.data_dir, 'config.json')

    def _load_config(self):
        try:
            with open(self._config_path(), encoding='utf-8') as handle:
                stored = json.load(handle)
            if isinstance(stored, dict):
                self.config.update({k: bool(stored[k]) for k in
                                    ('shortcutMenus', 'fallbackMenus', 'accessibleMenus')
                                    if k in stored})
        except (OSError, ValueError):
            pass

    def _save_config(self):
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            with open(self._config_path(), 'w', encoding='utf-8') as handle:
                json.dump(self.config, handle)
        except OSError:
            pass

    # ------------------------------------------------------------- commands

    def queue_command(self, request):
        GLib.idle_add(self._run_command, request)

    def _run_command(self, request):
        if not getattr(self, '_ready', True):
            ok = False
        else:
            try:
                ok = bool(self.handle_command(request))
            except Exception as exc:      # never die from a bad command
                self.log('command error: %s' % exc)
        request_id = request.get('requestId')
        if request_id is not None:
            self.out.line({
                'type': 'command-result',
                'id': str(request_id),
                'label': str(request.get('label') or 'Menu action'),
                'ok': ok,
            })
        return False

    def handle_command(self, request):
        cmd = request.get('cmd')
        if cmd == 'debug':
            self.debug = request.get('enabled') is True
            try:
                if self.debug:
                    self.debug_flag.touch(mode=0o600)
                else:
                    self.debug_flag.unlink(missing_ok=True)
            except OSError as exc:
                self.out.line(dict(type='diagnostic', error='debug_flag', errno=exc.errno))
            self.trace('debug_started', socket=bool(os.getenv('NIRI_SOCKET')),
                       niri_cli=bool(shutil.which('niri')),
                       hyprland=bool(os.getenv('HYPRLAND_INSTANCE_SIGNATURE')),
                       sway=bool(os.getenv('SWAYSOCK')),
                       wtype=self.keyer.available(), accessible=self.config['accessibleMenus'])
            return True
        if cmd == 'layout':
            self.trace('layout', **{k:request[k] for k in ('budget','used','visible','overflow','vertical')
                                    if type(request.get(k)) in (int,float,bool)})
            return True
        if cmd == 'activate':
            if self.source_name == 'fallback' and request.get('key') in (
                    'Session  »  Suspend', 'Session  »  Restart', 'Session  »  Shut Down'):
                if request.get('confirmed') is not True:
                    return False
            if request.get('hud') is True:
                wid = request.get('windowId')
                if (type(wid) is not int or self.wayland is None or
                        self.wayland.focused_wid != wid or
                        self.window is not self.wayland.focused_window()):
                    return False
                if self.source_name == 'fallback' and request.get('key') in (
                        'Session  »  Suspend', 'Session  »  Restart', 'Session  »  Shut Down'):
                    return False
            revision = request.get('id')
            if not self.revisions:
                self.trace('no_published_menu')
                return False
            if type(revision) is float and revision.is_integer():
                revision = int(revision)
            self.trace('received', requested=revision if type(revision) is int else -1)
            if not isinstance(request.get('key'), str) or type(revision) is not int:
                self.trace('invalid_request')
                return False
            reason = self._revision_error(revision, request.get('key'))
            if reason:
                self.trace(reason)
                return False
        if cmd in ('cancelDiscovery', 'shieldReady'):
            requested_gen = request.get('generation')
            active = self._discovery
            if active is None:
                return False
            if type(requested_gen) is not int or requested_gen != active['generation']:
                return False
            if cmd == 'shieldReady':
                if active.get('started') or request.get('output') != active['output']:
                    return False
                try:
                    self.pending = self.worker.submit(self._access, requested_gen, self.target,
                                                      active['cache'], None)
                except RuntimeError:
                    self._access_done(requested_gen, active['cache'], 'Discovery failed', None)
                    return False
                active['started'] = True
                return True
            self._cancel_discovery('Cancelled')
            return True
        if cmd in ('retryMenu', 'clearMenu', 'window', 'session', 'readMenu') and request.get('id') != self.out.tree_seq:
            return False
        if cmd in ('retryMenu', 'clearMenu') and self.app_id:
            cache = self._cache()
            self._variants.clear()
            if cmd == 'retryMenu':
                self._ipc_retries.pop(self.app_id, None)
                cache.path.unlink(missing_ok=True)
            else:
                cache.write('Cleared')
            self.resolve()
            return True
        elif cmd == 'readMenu' and self.source_name == 'atspi':
            self._read_states(True)
            return True
        elif cmd == 'activate':
            return self.activate(request.get('key', ''),
                                 request.get('requestId'),
                                 request.get('label'))
        elif cmd == 'config':
            for key in ('shortcutMenus', 'fallbackMenus', 'accessibleMenus'):
                if key in request:
                    self.config[key] = bool(request[key])
            self._save_config()
            self.resolve()
            return True
        elif cmd == 'refresh':
            self.last_snapshot = None
            self.emit_current()
            return True
        elif cmd == 'reloadShortcuts':
            self.store.reload()
            self.resolve()
            return True
        elif cmd == 'window':
            if self.wayland is None or not self.wayland.has_toplevels():
                return False
            action = request.get('action', '')
            if action == 'unminimize_all':
                return bool(self.wayland.window_action(action))
            window = self.window
            if (window is None or window is not self.wayland.focused_window()
                    or request.get('windowId') != window.wid):
                return False
            token = self.generation
            target = self.target

            def restored(remaining):
                if token != self.generation or window is not self.window:
                    return False
                try:
                    self._guard(token, target)
                    if action in ('minimize', 'maximize'):
                        require(self.wayland.window_action(action, expected=window), 'window_changed')
                    else:
                        require(self.wayland.window_action(action), 'window_action_failed')
                except (Refused, OSError, ValueError, subprocess.SubprocessError) as exc:
                    if remaining and str(exc) in ('inactive', 'No focused application', 'probe_pending', 'ipc_unavailable'):
                        GLib.timeout_add(50, restored, remaining - 1)
                    elif request.get('requestId') is not None:
                        self.out.line({'type': 'command-result', 'id': str(request['requestId']),
                                       'label': request.get('label', 'Window action'), 'ok': False})
                return False

            GLib.timeout_add(80, restored, 20)
            return True
        elif cmd == 'session':
            action = request.get('action', '')
            if action != 'lock' and request.get('confirmed') is not True:
                return False
            return bool(self.fallback and self.fallback.execute('session', action))
        elif cmd == 'ping':
            self.out.line({'type': 'pong'})
            return True
        else:
            self.log('unknown command: %r' % cmd)
            return False

    # -------------------------------------------------------------- resolve

    def _emit_discovery(self, state, meta, stage='', detail='', current=None, total=None, reason=''):
        payload = {
            'type': 'discovery',
            'state': state,
            'generation': meta['generation'],
            'app': meta['app'],
            'appName': meta['appName'],
            'windowId': meta.get('windowId'),
            'workspaceId': meta.get('workspaceId'),
            'output': meta.get('output', ''),
            'stage': stage,
            'detail': detail,
            'reason': reason,
        }
        if type(current) is int and type(total) is int and total > 0:
            payload['current'] = current
            payload['total'] = total
        self.out.line(payload)

    def _cancel_discovery(self, reason='Cancelled'):
        active = self._discovery
        if active is None:
            return
        self._discovery = None
        self.generation += 1
        if self.pending is not None:
            self.pending.cancel()
        self.access_busy = False
        if active.get('app') and reason == 'Cancelled':
            try:
                Cache(self.data_dir, active['app']).write('Cancelled')
            except Exception:
                pass
        self._emit_discovery('cancelled', active, stage='cancelled',
                             detail='Discovery cancelled', reason=reason)
        if reason == 'Cancelled':
            self.status = 'Cancelled'
            self.emit_current()

    def resolve(self):
        self._stop_events()
        self._event_failures = 0
        empty = self._empty_workspace
        if self._discovery is not None:
            self._cancel_discovery('window_changed')
        self.generation += 1
        self.trace('resolve', registrations=len(self.registrar.registrations))
        self.revisions.clear()
        if self.pending is not None:
            self.pending.cancel()
        self.access_busy = False
        self.last_snapshot = None
        token = self.generation
        if self.reader:
            self.reader.stop()
        self.reader = None
        self.target = None
        self.status = ''
        self.app_id, self.app_title = (self.wayland.focused_summary()
                                       if self.wayland and not empty else (None, None))
        self.window = self.wayland.focused_window() if self.wayland and not empty else None
        self.app_name = self._display_app_name(self.app_id)
        self.mapping = (self.store.match(self._shortcut_identifiers())
                        if self.app_id and self.config['shortcutMenus'] else None)
        self.resolve_fallthrough(pending=True)
        self._departed = None
        if self.app_id or not self.wayland:
            self._departed = set()
            self.pending = self.worker.submit(self._probe, token, self.app_id,
                               self.registrar.snapshot(), bool(self.wayland))
        return False

    def _probe(self, token, app, snapshot, tracked):
        if token != self.generation:
            return
        target = match = gtk = None
        try:
            for attempt in range(6):
                if token != self.generation:
                    return
                try:
                    target = focus()
                    break
                except Refused:
                    if attempt == 5:
                        raise
                    time.sleep(.05)
                except (OSError, subprocess.SubprocessError, ValueError) as exc:
                    self.trace('probe_ipc_failed', error=type(exc).__name__)
                    break
            require(not target or target[1] == app, 'probe_app_changed')
            GLib.idle_add(self._bind_focus, token, target)
            pid = target[2] if target else None
            if pid and comm(pid).startswith('xwayland-satell'):
                pid = None
            result = supervisor.run(dict(native=dict(app=app, pid=pid, tracked=tracked,
                                                     snapshot=snapshot)),
                                    lambda: token == self.generation)
            match, gtk = result['match'], result['gtk']
            GLib.idle_add(self._cache_probe, token, result['caches'])
        except supervisor.WorkerError as exc:
            self.trace('probe_failed', **exc.details)
        except Exception as exc:
            if token != self.generation:
                return
            self.trace('probe_failed', error=type(exc).__name__)
            match = gtk = None
        GLib.idle_add(self._finish_probe, token, target, match, gtk)

    def _bind_focus(self, token, target):
        if token == self.generation and target and target[1] == self.app_id:
            self.target = target
        return False

    def _cache_probe(self, token, caches):
        if token == self.generation:
            self.registrar.restore_caches(caches)
            # A snapshot can predate NameOwnerChanged, including the helper's
            # own exit. Never resurrect its PID, negative or positive hits.
            for name in self._departed or ():
                self.registrar.registrations_died(name)
        return False

    def _finish_probe(self, token, target, match, gtk):
        if token != self.generation:
            return False
        departed, self._departed = self._departed or (), None
        if match and match[0] in departed:
            match = None
        if gtk and gtk['bus_name'] in departed:
            gtk = None
        self.trace('probe_complete', compositor_pid=bool(target), registered_or_exported=bool(match), gtk=bool(gtk))
        self.target = target
        if target and target[1] != self.app_id:
            self.target = None
            return self.resolve_fallthrough()
        reader = None
        if match:
            reader = DbusMenuReader(self.session, *match, on_changed=self._reader_changed)
        elif gtk:
            reader = GtkMenuReader(self.session, **gtk, on_changed=self._reader_changed)
        if reader:
            self.reader = reader
            self.native_source = 'dbusmenu' if match else 'gtk'
            try:
                reader.start()
                reader.refresh()
                if not reader.empty():
                    return self._reader_changed_idle()
                GLib.timeout_add(1200, self._late_check, reader)
                return False
            except Exception as exc:
                self.trace('reader_failed', error=type(exc).__name__)
                reader.stop()
                self.reader = None
        return self.resolve_fallthrough()

    def _late_check(self, reader):
        if reader is self.reader and reader.empty():
            return self.resolve_fallthrough()
        return False

    def resolve_fallthrough(self, pending=False):
        self.last_tree, self.shortcut_actions = [], {}
        self.source_name = 'none'
        if self.mapping:
            if not self.mapping.get('blank'):
                self.last_tree, self.shortcut_actions = self.store.build_tree(self.mapping)
                self.source_name = 'shortcut'
        elif self.app_id:
            if self.config['fallbackMenus']:
                self.last_tree, self.fallback.actions = self.fallback.build_tree()
                self.source_name = 'fallback'
            if not pending and self.config['accessibleMenus']:
                self._accessible_menu()
        self.emit_current()
        return False

    def _cache(self):
        return Cache(self.data_dir, self.app_id, compatibility.application_build(self.target))

    def _record(self, cache):
        # Disk locks always take precedence over a live window variant.
        record = cache.read()
        if record and record['status'] == 'Ready' and self.target:
            return self._variants.get((tuple(self.target), cache.build), record)
        return record

    def _remember(self, cache):
        if not self.target or not self.target[3]:
            return
        record = cache.read()
        if not record or record['status'] != 'Ready':
            return
        key = (tuple(self.target), cache.build)
        self._variants.pop(key, None)
        self._variants[key] = record
        while len(self._variants) > 8 or sum(len(json.dumps(v)) for v in
                self._variants.values()) > compatibility.LIMIT:
            self._variants.pop(next(iter(self._variants)))

    def _accessible_menu(self):
        try:
            cache = self._cache()
            record = self._record(cache)
            self.trace('cache_lookup', hit=record is not None)
            if record is None:
                retries, retry_at = self._ipc_retries.get(self.app_id, (0, 0.0))
                if retries and time.monotonic() < retry_at:
                    self.status = 'ipc_unavailable'
                    return
                placement = self._tracked_placement(self.target)
                if not placement:
                    self.status = 'Shield placement unavailable'
                    return
                ws_id, output = placement
                cache.write('Interrupted')
                self.status = 'Setting up'
                self.access_busy = 'learning'
                meta = {
                    'cache': cache,
                    'generation': self.generation,
                    'app': self.app_id or '',
                    'appName': self.app_name or self.app_id or 'Application',
                    # Match emit_menu()'s WaylandBridge windowId space so the
                    # frontend does not self-dismiss on its own "Setting up" update.
                    'windowId': getattr(self.wayland, 'focused_wid', None),
                    'niriWindowId': self.target[0] if self.target else None,
                    'workspaceId': ws_id,
                    'output': output,
                }
                self._discovery = meta
                self._emit_discovery('active', meta, stage='starting',
                                     detail='Preparing menu discovery')
                def expire():
                    if self._discovery is meta and not meta.get('started'):
                        self._access_done(meta['generation'], cache, 'Discovery failed', None)
                    return False
                GLib.timeout_add(3000, expire)
            else:
                self.status = record['status']
                if self.status == 'Ready':
                    self._show_accessible(record['menus'])
                    self._read_states(False, pages=record.get('pages'))
        except Exception:
            self.status = 'Refresh required'

    def _show_accessible(self, menus):
        actions = {}
        tree = accessible.render(menus, actions)
        require(tree)
        self.last_tree, self.shortcut_actions = tree, actions
        self.source_name = 'atspi'
        if any(any(not n.get('label') for n in chain) for chain in actions.values()):
            self.status = 'Load live menu state'

    def _stop_events(self):
        self._objects, self._containers = {}, set()
        if self._events:
            self._events.close()
            self._events = None
        if self._event_refresh:
            GLib.source_remove(self._event_refresh)
            self._event_refresh = 0

    def _watch_states(self, menus):
        self._stop_events()
        if not self.target or not menus or not self.config['accessibleMenus']:
            return
        owner = None

        def index(nodes, tree):
            nonlocal owner
            for node, row in zip(nodes, tree):
                if node.get('separator'):
                    continue
                for field in ('_ref', '_parent'):
                    ref = node.get(field)
                    if ref and len(ref) == 2:
                        owner = owner or ref[0]
                        require(owner == ref[0])
                        if field == '_ref':
                            self._objects[ref[1]] = node, row
                        else:
                            self._containers.add(ref[1])
                index(node['children'], row['children'])

        index(menus, self.last_tree)
        paths = self._objects.keys() | self._containers
        if owner and len(paths) <= 4096 and all(len(path) <= 256 for path in paths):
            token = self.generation
            try:
                self._events = state_events.Watch(self.target, owner, paths,
                    lambda watch, batch: self._apply_events(token, watch, batch),
                    lambda watch: self._events_lost(token, watch))
            except OSError:
                self._events_lost(token, None)

    def _events_lost(self, token, watch):
        if (token != self.generation or self._stopping or watch is not self._events
                or self.source_name != 'atspi' or not self.config['accessibleMenus']):
            return
        self._stop_events()
        self.trace('events_unavailable')
        self._event_failures += 1
        # The last snapshot may have missed a disable or a replacement.
        # Keep the app menu available for explicit recovery, retire old keys.
        self.last_tree, self.shortcut_actions = [], {}
        self.revisions.clear()
        self.status = 'Refresh required'
        self.emit_current()
        if self._event_failures > 2 or self.access_busy:
            return

        def retry():
            if token != self.generation or self._stopping or self._events is not None:
                return False
            self._event_refresh = 0
            if self.source_name == 'atspi' and not self.access_busy:
                try:
                    # Reprove the owner and re-read known routes before
                    # attaching another listener. Never replay an action.
                    self._read_states(False)
                except (OSError, Refused):
                    self.trace('events_unavailable')
            return False

        delay = (500, 2000)[self._event_failures - 1]
        self._event_refresh = GLib.timeout_add(delay, retry)

    def _apply_events(self, token, watch, batch):
        if (watch is not self._events or token != self.generation or
                self.source_name != 'atspi' or not self.config['accessibleMenus']):
            return
        # Only indexed objects enter the helper's bounded batch.
        structural = batch['overflow']
        changed = False
        for path, field, value in batch['changes']:
            if field == 'structure':
                structural |= path in self._containers or path in self._objects
                continue
            if path not in self._objects or field not in state_events.BITS:
                continue
            node, row = self._objects[path]
            bit = state_events.BITS[field]
            state = node.get('_state')
            if state is None or (bit in state) == value:
                continue
            (state.add if value else state.discard)(bit)
            changed = True
            if node['role'] == 37 and field == 'selected':
                structural = True
            if node.get('control_disabled') and field == 'enabled' and value:
                structural = True
            row['enabled'] = bool(node.get('label') and not node.get('control_disabled')
                                  and (row['children'] or row['key'] in self.shortcut_actions)
                                  and {accessible.VISIBLE, accessible.ENABLED} <= state
                                  and ('control_action' not in node or accessible.SHOWING in state))
            if row['toggleType']:
                row['toggleState'] = (accessible.SELECTED if node['role'] == 37 else 4) in state
        if changed:
            self.last_snapshot = None
            self.emit_current()
        if structural and not self._event_refresh:
            def refresh():
                if token != self.generation or watch is not self._events:
                    self._event_refresh = 0
                    return False
                if self.access_busy:
                    return True
                self._event_refresh = 0
                try:
                    self._read_states(False, structural=True)
                except Refused:
                    self.status = 'Refresh required'
                    self.emit_current()
                return False
            self._event_refresh = GLib.timeout_add(450, refresh)

    def _read_states(self, reveal, pages=None, structural=False):
        if self.access_busy or not self.config['accessibleMenus']:
            return
        record = self._record(self._cache())
        require(record and record['status'] == 'Ready')
        self.access_busy = True if reveal else 'passive'
        payload = dict(refresh=record['menus'], reveal=reveal)
        if structural:
            payload['structural'] = True
        cached_pages = pages if pages is not None else record.get('pages')
        if cached_pages:
            payload['pages'] = cached_pages
        self.pending = self.worker.submit(self._access, self.generation, self.target,
                                          None, payload)

    def _guard(self, token, target, native_dispatch=False):
        require(token == self.generation, 'generation_changed')
        window = self.window
        require(window and window is self.wayland.focused_window() and not self._empty_workspace, 'window_changed')
        # A popup can leave the foreign-toplevel activation bit stale.
        # Only an explicitly requested native D-Bus dispatch can use
        # independent compositor identity instead. Discovery and all
        # keyboard input retain the original activation requirement.
        source = self.source_name
        native_identity = False
        if native_dispatch and source in ('dbusmenu', 'gtk') and target and target[3]:
            name = comm(target[2])
            native_identity = bool(name and not name.startswith(
                ('xwayland-satell', 'xdg-dbus-proxy')))
        require(window.activated or native_identity, 'inactive')
        try:
            live = focus()
        except Refused as exc:
            if str(exc) != 'ipc_unavailable':
                raise
            # Single bounded retry on a transient compositor stall; never
            # relax identity matching.
            time.sleep(.08)
            live = focus()
        if target is None:
            require(live is None, 'probe_pending')
        else:
            require(live is not None, 'ipc_unavailable')
            require(live[0] == target[0], 'compositor_window_changed')
            require(live[1] == target[1], 'app_changed')
            require(live[2:] == target[2:], 'process_changed')
        require(token == self.generation and window is self.window
                and window is self.wayland.focused_window()
                and (window.activated or (native_identity and source == self.source_name)),
                'focus_changed')

    def _access(self, token, target, cache, entry):
        discovery_meta = self._discovery if (cache and self._discovery and self._discovery['generation'] == token) else None
        expected_ws = discovery_meta.get('workspaceId') if discovery_meta else None

        def guard():
            self._guard(token, target)
            if expected_ws is not None:
                require(self._tracked_placement(target) == (expected_ws, discovery_meta['output'])
                        and self._discovery is discovery_meta, 'workspace_changed')

        def on_progress(info):
            if token != self.generation or not discovery_meta:
                return
            def push():
                if token == self.generation and self._discovery is discovery_meta:
                    self._emit_discovery(
                        'active', discovery_meta,
                        stage=str(info.get('stage') or 'scanning'),
                        detail=str(info.get('detail') or ''),
                        current=info.get('current'),
                        total=info.get('total'),
                    )
                return False
            GLib.idle_add(push)

        status, menus = 'Discovery failed', None
        try:
            for _ in range(10):
                if self.window and self.window.activated:
                    break
                time.sleep(.04)
            guard()
            require(target and unique_process_window(target), 'Ambiguous window')
            request = dict(access=dict(target=target, learn=bool(cache), entry=entry))
            menus = supervisor.run(request, lambda: token == self.generation, guard,
                                   on_progress=on_progress if discovery_meta else None)['menus']
            if cache:
                accessible.render(menus, {})
            if menus is not None:
                guard()
            status = 'Ready'
        except Refused as exc:
            self.trace('access_rejected', reason=str(exc))
            status = str(exc) if str(exc) in accessible_reasons else 'Cancelled'
        except Exception as exc:
            self.trace('access_error', error=type(exc).__name__)
            status = 'Discovery failed' if cache else 'Refresh required'
        replace_surface = False
        if not cache and menus and entry:
            if isinstance(entry, (list, tuple)):
                # render() retains tuples until the worker's JSON boundary.
                replace_surface = entry[0].get('surface') in ('tabs', 'strip')
            elif isinstance(entry, dict) and entry.get('refresh'):
                page = accessible.active_ribbon_tab(menus)
                replace_surface = bool(entry.get('structural') or
                    (entry.get('reveal') and any(n.get('surface') for n in menus)) or
                    (page and page not in entry.get('pages', {})))
        GLib.idle_add(self._access_done, token, cache, status, menus, replace_surface)

    def _access_done(self, token, cache, status, menus, replace_surface=False):
        if token != self.generation:
            return False
        discovery_meta = self._discovery if (self._discovery and self._discovery['generation'] == token) else None
        if discovery_meta is not None:
            self._discovery = None
        self.access_busy = False
        self.status = status
        self.trace('access_result', learning=bool(cache), status=status)
        try:
            if cache:
                if status == 'Ready':
                    require(menus and accessible.render(menus, {}))
                if status == 'ipc_unavailable':
                    # Bound transient compositor-stall retries with backoff, then
                    # lock permanently so degraded IPC cannot spin in rediscovery.
                    retries = self._ipc_retries.get(self.app_id, (0, 0.0))[0] + 1
                    if retries >= 3:
                        self._ipc_retries.pop(self.app_id, None)
                        cache.write('ipc_unavailable')
                    else:
                        cooldown = 5.0 if retries == 1 else 30.0
                        self._ipc_retries[self.app_id] = (retries, time.monotonic() + cooldown)
                        if (existing := cache.read()) and existing.get('status') == 'Interrupted':
                            cache.path.unlink(missing_ok=True)
                else:
                    if status == 'Ready':
                        self._ipc_retries.pop(self.app_id, None)
                    saved = accessible.persistent(menus) if status == 'Ready' else None
                    pages = None
                    if status == 'Ready':
                        tab_key = accessible.active_ribbon_tab(menus)
                        if tab_key:
                            pages = {tab_key: saved}
                    cache.write(status, saved, pages=pages)
            if menus and status == 'Ready':
                if replace_surface:
                    accessible.render(menus, {})
                    saved = accessible.persistent(menus)
                    c = self._cache()
                    existing = self._record(c)
                    pages = dict(existing.get('pages', {})) if existing and existing.get('status') == 'Ready' else {}
                    tab_key = accessible.active_ribbon_tab(menus)
                    if tab_key:
                        # Replacing an existing dict entry does not move it to
                        # the end; explicitly update recency for LRU eviction.
                        pages.pop(tab_key, None)
                        pages[tab_key] = saved
                    c.write('Ready', saved, pages=pages or None)
                if cache:
                    self._remember(cache)
                elif replace_surface:
                    self._remember(c)
                self._show_accessible(menus)
                self._watch_states(menus)
            elif not cache and self.source_name == 'atspi' and status == 'Ready':
                self._read_states(False)
        except Exception:
            self.status = 'Refresh required'
        try:
            self.emit_current()
        except Exception:
            self.status = 'Refresh required'
            self.last_snapshot = None
        if discovery_meta is not None:
            state = {'Ready': 'done', 'Cancelled': 'cancelled'}.get(self.status, 'failed')
            self._emit_discovery(state, discovery_meta, stage=state,
                                 detail=self.status, reason='' if state == 'done' else self.status)
        return False

    def _shortcut_identifiers(self):
        identifiers = [self.app_id, self.app_title]
        if self.app_id and '.' in self.app_id:
            identifiers.append(self.app_id.rsplit('.', 1)[-1])
        return identifiers

    def _reader_changed(self):
        reader = self.reader

        def publish():
            if not self._stopping and reader is self.reader:
                self._reader_changed_idle()
            return False

        GLib.idle_add(publish)

    def _reader_changed_idle(self):
        if self.reader is not None and self.reader.empty() and self.source_name in ('dbusmenu','gtk'):
            return self.resolve_fallthrough()
        if self.reader is not None and not self.reader.empty():
            if self.source_name != self.native_source:
                self._stop_events()
                self._cancel_discovery('native_menu')
                self.generation += 1
                self.access_busy = False
                self.status = ''
            self.source_name = self.native_source
            self.last_tree = self.tree_payload(self.reader)
            self.emit_current()
        return False

    @staticmethod
    def tree_payload(reader):
        tree = reader.tree
        if tree.root is None:
            return []
        return _node_to_dict_children(tree, tree[tree.root])

    # ------------------------------------------------------------- activate

    def trace(self, event, **fields):
        """Only internal codes and counts. Never request data, titles or keys."""
        if not self.debug:
            return
        identity = hashlib.sha256((self.app_id or '').encode()).hexdigest()[:10]
        record = dict(time=int(time.time()), monotonic_ms=round(time.monotonic()*1000),
                      event=event, app=identity,
                      backend=self.source_name, generation=self.generation,
                      revision=self.out.tree_seq, **fields)
        try:
            path = os.path.join(self.data_dir, 'menu-debug.jsonl')
            fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'a') as stream:
                if os.fstat(fd).st_size > 1024 * 1024:
                    stream.seek(0)
                    stream.truncate()
                stream.write(json.dumps(record) + '\n')
        except OSError as exc:
            self.debug = False
            self.out.line(dict(type='diagnostic', error='debug_write', errno=exc.errno))

    def _bindings(self):
        """Compare command identity across display-only changes."""
        if self.source_name in ('gtk', 'dbusmenu') and self.reader:
            reader = self.reader
            owner = (getattr(reader, 'sender', None), getattr(reader, 'menu_path', None),
                     getattr(reader, 'bus_name', None), getattr(reader, 'win_path', None))
            return {key: (owner, value, getattr(reader, 'targets', {}).get(key))
                    for key, value in reader.actions.items()}
        if self.source_name == 'fallback':
            return dict(self.fallback.actions)
        if self.source_name == 'atspi':
            return {key: tuple((n.get('role'), n.get('label'), n.get('digest'), n.get('_page'), n.get('control_action'))
                               for n in chain)
                    for key, chain in self.shortcut_actions.items()}
        return dict(self.shortcut_actions)

    def _revision_error(self, revision, key):
        previous = self.revisions.get(revision)
        if not previous:
            return None if revision == self.out.tree_seq == 0 else 'expired_revision'
        generation, source, bindings = previous
        if generation != self.generation:
            return 'generation_changed'
        if source != self.source_name:
            return 'backend_changed'
        if key not in bindings:
            return 'unknown_key'
        if bindings[key] != self._bindings().get(key):
            return 'action_replaced'
        if not enabled_key(self.last_tree, key):
            return 'disabled_or_hidden'
        return None

    def activate(self, key, request_id=None, label=None):
        def report_failure(reason):
            if request_id is None:
                return
            self.out.line({
                'type': 'command-result',
                'id': str(request_id),
                'label': str(label or 'Menu action'),
                'ok': False,
                'error': str(reason),
            })

        if self.source_name == 'atspi' and self.access_busy == 'passive' and enabled_key(self.last_tree, key):
            self.generation += 1
            self.pending.cancel()
            self.access_busy = False
            self.revisions.clear()
            self.revisions[self.out.tree_seq] = (self.generation, self.source_name, self._bindings())
        token, revision = self.generation, self.out.tree_seq
        requested_window = self.window

        def restored(remaining):
            if token != self.generation:
                self.trace('generation_changed')
                return False
            if isinstance(self.reader, DbusMenuReader) and self.reader.layout_dirty:
                self.trace('layout_pending' if remaining else 'layout_timeout')
                if remaining:
                    GLib.timeout_add(50, restored, remaining-1)
                else:
                    report_failure('layout_timeout')
                return False
            reason = self._revision_error(revision, key)
            if reason:
                self.trace(reason)
                report_failure(reason)
                return False
            try:
                # Only reversible window requests may address the captured
                # Wayland handle while an application probe is pending.
                # Never use this path for keys, application actions or close.
                if self.source_name == 'fallback' and self.target is None:
                    action = self.fallback.actions.get(key)
                    if action in (('window', 'maximize'), ('window', 'minimize')):
                        require(requested_window is not None and self.window is requested_window,
                                'window_changed')
                        require(requested_window.activated, 'inactive')
                        require(self.wayland.window_action(action[1], expected=requested_window),
                                'window_changed')
                        return False
                self._guard(token, self.target,
                            native_dispatch=self.source_name in ('dbusmenu', 'gtk'))
            except (Refused, OSError, subprocess.SubprocessError, ValueError) as exc:
                reason = str(exc) if isinstance(exc, Refused) else 'ipc_unavailable'
                self.trace('focus_wait' if remaining else 'focus_timeout', reason=reason)
                if remaining and reason in ('inactive', 'No focused application', 'probe_pending', 'ipc_unavailable'):
                    GLib.timeout_add(50, restored, remaining-1)
                else:
                    report_failure(reason)
                return False
            self.trace('focus_restored', niri=bool(self.target))
            try:
                self._dispatch(str(key))
            except Refused as exc:
                self.trace('rejected', reason=str(exc))
                report_failure(str(exc))
            except Exception as exc:
                self.trace('dispatch_error', error=type(exc).__name__)
                report_failure(type(exc).__name__)
            return False

        # Nested Niri can take a full second to return activation after
        # the popup closes. Wait for proof, never retry a dispatched command.
        GLib.timeout_add(250 if self.source_name == 'shortcut' else 80, restored,
                         36 if self.source_name in ('shortcut', 'atspi') else 14)
        return True

    def _dispatch(self, key):
        source = self.source_name
        if source in ('dbusmenu', 'gtk'):
            reader = self.reader
            same_app = sum(w.app_id == self.app_id for w in list(
                self.wayland.toplevels.values()))
            if self.target and not comm(self.target[2]).startswith('xwayland-satell'):
                owner = reader.sender if source == 'dbusmenu' else reader.bus_name
                require(matches(self.app_id, self.target[2], self.registrar._sender_pid(owner)),
                        'native_owner_mismatch')
                if not unique_process_window(self.target):
                    require(source == 'gtk', 'Ambiguous window')
                    action = reader.actions.get(key, '')
                    require(action.startswith('app.') or (
                        action.startswith('win.') and reader.win_path and
                        self.gtk_probe._find_window_path(owner, reader.app_path) == reader.win_path),
                        'Ambiguous window')
            else:
                require(same_app == 1, 'Ambiguous window')
            self.trace('owner_validated', windows=same_app)
            old = reader.actions.get(key)
            require(old is not None, 'missing_native_action')
            require(enabled_key(self.tree_payload(reader), key), 'native_disabled')
            self.trace('action_resolved')
            self._guard(self.generation, self.target, native_dispatch=True)
            accepted = reader.activate(key)
            self.trace('native_request', accepted=bool(accepted),
                       error=None if accepted else getattr(reader, 'dispatch_error', 'rejected'))
            require(accepted, 'native_rejected')
            if accepted:
                GLib.timeout_add(RESEND_AFTER_ACTIVATE_MS, self._reemit_after_activate)
        elif source in ('shortcut', 'atspi'):
            entry = self.shortcut_actions.get(key)
            require(entry, 'missing_mapping')
            self.trace('action_resolved')
            if source == 'atspi':
                require(enabled_key(self.last_tree, key))
            if source == 'atspi' or 'accesskit' in entry:
                require(self.config['accessibleMenus'], 'accessibility_disabled')
                if self.access_busy:
                    self.trace('access_busy')
                    return
                if source == 'shortcut':
                    require(self.app_id.lower() in {str(i).lower() for i in self.mapping.get('identifiers', [])})
                self.access_busy = True
                self.pending = self.worker.submit(self._access, self.generation, self.target, None, entry)
            elif entry.get('action') and '.' in self.app_id:
                accepted = self.keyer.activate_action(self.app_id, '/' + self.app_id.replace('.', '/'),
                                           entry['action'], target=entry.get('target'))
                self.trace('gtk_mapping_request', accepted=bool(accepted))
            elif entry.get('accel'):
                sent = self.keyer.send(entry['accel'])
                self.trace('keyboard_request', sent=sent)
                if not sent:
                    self.status = self.keyer.last_error or 'Keyboard input failed'
                    self.emit_current()
                require(sent, 'keyboard_failed')
        elif source == 'fallback':
            action = self.fallback.actions.get(key)
            if action:
                self.fallback.execute(*action)
                GLib.timeout_add(RESEND_AFTER_ACTIVATE_MS, self._reemit_after_activate)
    def _reemit_after_activate(self):
        if self._stopping:
            return False
        if self.reader is not None:
            try:
                self.reader.refresh()
            except Exception:
                pass
            if not self.reader.empty():
                self.last_tree = self.tree_payload(self.reader)
        self.emit_current()
        return False

    # ----------------------------------------------------------------- emit

    def emit_current(self):
        app = self.app_id or ''
        title = self.app_title or ''
        source = self.source_name if self.last_tree else 'none'
        _add_accel_labels(self.last_tree)
        window_id = getattr(self.wayland, 'focused_wid', None)
        snapshot = (app, title, source, self.status, window_id, json.dumps(self.last_tree))
        if snapshot == self.last_snapshot:
            return
        self.last_snapshot = snapshot
        self.revisions[self.out.tree_seq + 1] = (self.generation, source, self._bindings())
        if len(self.revisions) > 8:
            del self.revisions[next(iter(self.revisions))]
        self.trace('publish', status=self.status, headings=len(self.last_tree),
                   published=self.out.tree_seq+1)
        self.out.emit_menu(app, title, source, self.last_tree,
                           self.app_name or '', self.status, window_id)

    # ------------------------------------------------------------------ run

    def run(self):
        loop = GLib.MainLoop()

        def stop(_signum, _frame):
            GLib.idle_add(loop.quit)

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)

        try:
            loop.run()
        finally:
            self.shutdown()

    def shutdown(self):
        if self._stopping:
            return
        self._stopping = True
        self._cancel_workspace_sample_timer()
        self._stop_events()
        self._ready = False
        if self._discovery is not None:
            self._emit_discovery('cancelled', self._discovery, stage='cancelled',
                                 detail='Menu service stopped', reason='shutdown')
            self._discovery = None
        self.trace('shutdown')
        self.generation += 1
        self.worker.shutdown(wait=True, cancel_futures=True)
        if self._workspace_socket:
            self._workspace_socket.close()
        for source in (self._workspace_watch, self._workspace_retry, self._workspace_timeout,
                       self._heartbeat_id, self._initial_id, self._watch_id, self._resolve_id):
            if source:
                GLib.source_remove(source)
        if self._death_watch is not None and self.session.get_is_connected():
            self._death_watch.remove()
        if self.reader is not None:
            try:
                self.reader.stop()
            except Exception:
                pass
        if self.wayland is not None:
            self.wayland.stop()
        if self._http is not None:
            self._http.shutdown()
            self._http.server_close()
            self._http = None
            CommandServer.daemon_ref = None
        self.reader = None
        if self.registrar:
            self.registrar.stop()
        if self.session and self.session.get_is_connected():
            self.session.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', required=True,
                        help='persistent data directory')
    parser.add_argument('--shortcuts', required=True,
                        help='directory with built-in shortcut mappings')
    parser.add_argument('--plugin', default='amancode22/global-menu',
                        help='plugin marker used for pkill cleanup')
    parser.add_argument('--verbose', action='store_true')
    args = parser.parse_args()

    data = Path(args.data)
    data.mkdir(parents=True, exist_ok=True)
    with (data / 'daemon.lock').open('a') as lock:
        # Noctalia sends TERM asynchronously and allows three seconds to exit.
        for attempt in range(41):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if attempt == 40:
                    print('global-menu already running', file=sys.stderr)
                    return 1
                time.sleep(.1)
        pid = data / 'daemon.pid'
        daemon = GlobalMenuDaemon(args.data, args.shortcuts, args.verbose)
        pid.write_text(str(os.getpid()))
        try:
            if not daemon.setup():
                return 1
            daemon.run()
        finally:
            try:
                daemon.shutdown()
            finally:
                pid.unlink(missing_ok=True)
    return 0


def strip_mnemonics(label):
    """'_File' -> 'File', '__' -> '_'.

    dbusmenu and GTK menus mark mnemonics with '_'. Qt converts its own
    '&' markers to '_' when it exports a menu over dbusmenu (and '&&' to
    a plain '&'), so a '&' that reaches us is a literal ampersand and is
    left alone."""
    return label.replace('__', '\0').replace('_', '').replace('\0', '_')


def accel_label(raw):
    """'<Ctrl><Shift>c' -> 'Ctrl+Shift+c': the accelerator as the panel
    and the HUD display it."""
    modifiers = {'primary':'Ctrl','control':'Ctrl','ctrl':'Ctrl',
                 'shift':'Shift','alt':'Alt','super':'Super','meta':'Meta'}
    out = re.sub(r'<([^<>]*)>', lambda m: modifiers.get(
        m.group(1).lower(), m.group(1)) + '+', str(raw or ''))
    if out.endswith('+'):
        out = out[:-1]
    return out.replace('_', ' ')


def _add_accel_labels(nodes):
    """Give every item that has an accelerator a display-ready
    'accelLabel', whatever source built the tree."""
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        if node.get('accel'):
            label = accel_label(node['accel'])
            if label:
                node['accelLabel'] = label
        _add_accel_labels(node.get('children'))


def _node_to_dict_children(tree, node):
    out = []
    current_section = None
    for child in tree.children(node.identifier):
        data = child.data
        if not getattr(data, 'visible', True):
            continue
        if getattr(data, 'separator', False):
            out.append({'separator': True})
            continue
        section = getattr(data, 'section', None)
        if current_section is not None and section != current_section:
            out.append({'separator': True})
        current_section = section

        d = _node_to_dict(tree, child)
        if not d['label'] and 'children' not in d:
            continue
        out.append(d)
    return out


def _node_to_dict(tree, node):
    data = node.data
    d = {
        # display text without mnemonic markers; 'key' keeps the raw
        # path because activation looks items up by it
        'label': strip_mnemonics(str(getattr(data, 'label', '') or
                                     node.tag or '')),
        'key': str(getattr(data, 'text', '') or node.tag or ''),
        'enabled': bool(getattr(data, 'enabled', True)),
        'toggleType': str(getattr(data, 'toggle_type', '') or ''),
        'toggleState': bool(getattr(data, 'toggle_state', False)),
    }
    accel = str(getattr(data, 'accel', '') or '')
    if accel:
        d['accel'] = accel
    if getattr(data, 'app_menu', False):
        d['appMenu'] = True
    children = _node_to_dict_children(tree, node)
    if children:
        d['children'] = children
    return d


if __name__ == '__main__':
    sys.exit(main())
, '', str(app_id), flags=re.IGNORECASE)
            tail = base.rsplit('.', 1)[-1]
            name = re.sub(r'[-_]+', ' ', tail).strip().title()
        self._app_names[app_id] = name
        return name

    def _wm_class_names(self):
        """StartupWMClass (lowercased) -> display name, built once.

        shortcut: apps installed after the daemon started are not indexed
        until the plugin reloads; rebuild on a miss if that matters.
        """
        if self._wm_classes is None:
            self._wm_classes = {}
            try:
                apps = Gio.AppInfo.get_all()
            except Exception:
                apps = []
            for info in apps:
                get_class = getattr(info, 'get_startup_wm_class', None)
                wm_class = get_class() if get_class else None
                if wm_class:
                    label = info.get_display_name() or info.get_name() or ''
                    if label:
                        self._wm_classes.setdefault(wm_class.lower(), label)
        return self._wm_classes

    def setup(self):
        from dbus.mainloop.glib import threads_init
        threads_init()
        self.trace('startup')
        try:
            self.session = dbus.SessionBus(private=True, mainloop=DBusGMainLoop())
            self.session.set_exit_on_disconnect(False)
            self.session.call_on_disconnection(self._disconnected)
        except dbus.exceptions.DBusException as exc:
            self.out.line({'type': 'fatal', 'error':
                           'no session bus: %s' % exc})
            return False

        self._load_config()
        # Wait for the current shell configuration before touching AT-SPI.
        self.config['accessibleMenus'] = False

        self.registrar = Registrar(self.session, on_change=self._schedule_resolve,
                                   log=self.log)
        self.gtk_probe = GtkProbe(self.session, log=self.log)

        user_shortcuts = os.path.expanduser(
                '~/.config/noctalia/global-menu/shortcuts/apps')
        self.store = ShortcutStore(self.shortcuts_dir, user_shortcuts,
                                   log=self.log)

        self.wayland = WaylandBridge(on_focus=self._on_focus_changed,
                                     on_update=self._on_windows_changed,
                                     on_disconnect=self._on_wayland_disconnected,
                                     log=self.log)
        if not self.wayland.start():
            self.wayland.stop()
            self.wayland = None
            self.log('no wayland tracking; menus match by single '
                     'registration only')

        self.fallback = FallbackMenu(self.session, self.wayland)

        self._start_http()
        self._watch_bus_deaths()
        self._watch_workspaces()

        if self.wayland is not None:
            self._watch_id = GLib.io_add_watch(self.wayland.get_watch_fd(), GLib.IO_IN,
                              self._on_wayland_watch)

        self._heartbeat_id = GLib.timeout_add(HEARTBEAT_MS, self._heartbeat)
        self.registrar.start()
        self._ready = True
        self.trace('ready', registrar=self.registrar.owned)
        self._emit_hello()
        # publish the focused window's state (maximized/minimized/...)
        self._emit_window_state()
        self._refresh_workspace_sample()
        # first resolve once things settle
        self._initial_id = GLib.timeout_add(600, self._initial_resolve)
        return True

    def _disconnected(self, _connection):
        if self._ready:
            self.trace("bus_disconnected")
            os.kill(os.getpid(), signal.SIGTERM)

    def _schedule_resolve(self):
        if self._ready and not self._resolve_id:
            self._resolve_id = GLib.idle_add(self._deferred_resolve)

    def _deferred_resolve(self):
        self._resolve_id = 0
        if self._ready:
            self._empty_workspace = False
            self.resolve()
        return False

    def _initial_resolve(self):
        self._initial_id = 0
        if not self.generation:
            self.resolve()
        return False

    def _emit_hello(self):
        """The one-time handshake: port + private token for the HTTP API."""
        caps = self.wayland.capabilities() if self.wayland is not None else {}
        self.out.line({
            'type': 'hello', 'protocol': PROTOCOL, 'debug': self.debug,
            'port': self._http_port,
            'token': self.token,
            'features': {
                'toplevels': self.wayland is not None,
                'fullscreen': (self.wayland is not None and
                               self.wayland.has_toplevels() and
                               self.wayland.manager_version >= 2),
                'extWorkspace': bool(caps.get('extWorkspace')),
                'extToplevelList': bool(caps.get('extToplevelList')),
                'workspaceAdapter': caps.get('workspaceAdapter'),
                'wtype': self.keyer.available(),
                'registrar': self.registrar.owned,
                'shortcuts': len(self.store.mappings),
            },
        })

    def _start_http(self):
        CommandServer.daemon_ref = self
        server = ThreadingHTTPServer(('127.0.0.1', 0), CommandServer)
        self._http = server
        self._http_port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  name='globalmenu-http')
        thread.daemon = True
        thread.start()

    def _watch_bus_deaths(self):
        self._death_watch = self.session.add_signal_receiver(
                self._bus_name_vanished, 'NameOwnerChanged',
                'org.freedesktop.DBus', 'org.freedesktop.DBus',
                '/org/freedesktop/DBus')

    def _bus_name_vanished(self, name, old, new):
        if self._ready and name and not new and self.registrar:
            if self._departed is not None:
                self._departed.add(str(name))
            self.registrar.registrations_died(str(name))
            if self.reader and name in (getattr(self.reader, 'sender', None),
                                        getattr(self.reader, 'bus_name', None)):
                self._schedule_resolve()

    def _watch_workspaces(self):
        self._workspace_retry = 0
        if self._stopping or self._workspace_watch:
            return False
        try:
            if compatibility.focus_provider() != 'niri':
                return False
            sock = self._workspace_socket = socket.socket(socket.AF_UNIX)
            sock.settimeout(.35)
            sock.connect(os.environ['NIRI_SOCKET'])
            sock.sendall(b'"EventStream"\n')
            sock.setblocking(False)
            self._workspace_buffer = bytearray()
            flags = GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR | GLib.IO_NVAL
            self._workspace_watch = GLib.io_add_watch(sock.fileno(), flags, self._workspace_events)
            self._workspace_timeout = GLib.timeout_add(2000, self._snapshot_expired, sock)
        except (OSError, Refused):
            self._workspace_lost()
        return False

    def _snapshot_expired(self, sock):
        if sock is self._workspace_socket and self._workspace_since is None:
            self._workspace_timeout = 0
            self._workspace_lost()
        return False

    def _workspace_lost(self):
        for source in (self._workspace_watch, self._workspace_timeout):
            if source:
                GLib.source_remove(source)
        self._workspace_watch = self._workspace_timeout = 0
        if self._workspace_socket:
            self._workspace_socket.close()
            self._workspace_socket = None
        self._workspaces.clear()
        self._focused_space = None
        self._workspace_sample = None
        self._workspace_sample_rev += 1
        self._emit_window_state()
        self._refresh_workspace_sample()
        if self._discovery is not None:
            self._cancel_discovery('workspace_tracking_lost')
            self.status = 'Interrupted'
            self.emit_current()
        # A flapping socket cannot reset its budget just by connecting.
        if self._workspace_since is not None and time.monotonic() - self._workspace_since >= 30:
            self._workspace_attempts = 0
        self._workspace_since = None
        delays = (500, 2000, 5000)
        if not self._stopping and not self._workspace_retry and self._workspace_attempts < len(delays):
            delay = delays[self._workspace_attempts]
            self._workspace_attempts += 1
            self._workspace_retry = GLib.timeout_add(delay, self._watch_workspaces)

    def _workspace_events(self, _fd, condition):
        try:
            require(not condition & (GLib.IO_HUP | GLib.IO_ERR | GLib.IO_NVAL))
            data = self._workspace_socket.recv(65536)
            require(data)
            self._workspace_buffer.extend(data)
            require(len(self._workspace_buffer) <= 4 * 1024 * 1024)
            while b'\n' in self._workspace_buffer:
                raw, _, self._workspace_buffer = self._workspace_buffer.partition(b'\n')
                event = json.loads(raw)
                require(isinstance(event, dict) and 'Err' not in event)
                self._workspace_event(event)
            return True
        except BlockingIOError:
            return True
        except (OSError, ValueError, Refused, KeyError, TypeError, AttributeError):
            self._workspace_watch = 0  # Returning False removes this source.
            self._workspace_lost()
            return False

    def _workspace_event(self, event):
        # Consume the atomic initial snapshot and ordered Niri deltas. Do
        # not block the UI loop on another compositor round trip per event.
        if 'WorkspacesChanged' in event:
            rows = event['WorkspacesChanged']['workspaces']
            require(isinstance(rows, list) and all(isinstance(w, dict)
                    and type(w.get('id')) is int and type(w.get('is_focused')) is bool
                    and 'active_window_id' in w and 'output' in w for w in rows))
            require(sum(w['is_focused'] for w in rows) <= 1)
            if self._workspace_timeout:
                GLib.source_remove(self._workspace_timeout)
                self._workspace_timeout = 0
            if self._workspace_since is None:
                self._workspace_since = time.monotonic()
            self._workspaces = {w['id']: w for w in rows}
            self._focused_space = next((w['id'] for w in rows if w['is_focused']), None)
        elif 'WorkspaceActiveWindowChanged' in event:
            change = event['WorkspaceActiveWindowChanged']
            ws = self._workspaces.get(change['workspace_id'])
            if ws:
                ws['active_window_id'] = change['active_window_id']
            if change['workspace_id'] != self._focused_space:
                return
        elif event.get('WorkspaceActivated', {}).get('focused') is True:
            self._focused_space = event['WorkspaceActivated']['id']
        else:
            return
        ws = self._workspaces.get(self._focused_space)
        if ws is None:
            require(self._discovery is None)
            return
        self._workspace_sample = None
        self._workspace_sample_rev += 1
        self._cancel_workspace_sample_timer()
        empty = ws['active_window_id'] is None
        moved = self._discovery and (
            ws['id'] != self._discovery['workspaceId'] or
            ws['output'] != self._discovery['output'] or
            ws['active_window_id'] != self._discovery.get('niriWindowId', ws['active_window_id']))
        if empty != self._empty_workspace or moved:
            self._empty_workspace = empty
            self.resolve()
        elif self.status == 'Shield placement unavailable' and self._tracked_placement(self.target):
            self._schedule_resolve()
        self._emit_window_state()

    def _tracked_placement(self, target):
        ws = self._workspaces.get(self._focused_space)
        if (self._workspace_watch and target and ws and ws['active_window_id'] == target[0]
                and isinstance(ws['output'], str) and ws['output']):
            return ws['id'], ws['output']
        return None

    def _on_wayland_watch(self, _fd, _condition):
        if self.wayland:
            self.wayland.drain()
        return True

    def _on_focus_changed(self, app_id, title):
        if self._ready:
            self._workspace_sample_rev += 1
            self._workspace_sample = None
            self._empty_workspace = False
            self.resolve()
            self._refresh_workspace_sample()

    def _on_wayland_disconnected(self):
        # Resolve clears the Phase 6 generation, cancels discovery and retires
        # readers. Never keep a detached handle as an action target.
        self._workspace_sample_rev += 1
        self._workspace_sample = None
        self._cancel_workspace_sample_timer()
        self._empty_workspace = True
        if self._ready:
            self.resolve()
            self._emit_window_state()

    def _on_windows_changed(self):
        self._workspace_sample_rev += 1
        self._workspace_sample = None
        GLib.idle_add(self._emit_window_state)
        self._refresh_workspace_sample()

    def _workspace_event_snapshot(self):
        if not getattr(self, '_workspace_watch', 0):
            return None
        return self._workspaces.get(self._focused_space)

    def _cancel_workspace_sample_timer(self):
        timer = getattr(self, '_workspace_sample_timer', 0)
        if timer:
            GLib.source_remove(timer)
            self._workspace_sample_timer = 0

    def _sample_provider(self):
        bridge = self.wayland
        if (not bridge or not bridge.has_toplevels() or self._workspace_event_snapshot() is not None):
            return None
        return getattr(bridge, 'workspace_provider', None)

    def _refresh_workspace_sample(self):
        # Phase 6's ordered workspace event stream wins when available.
        # Optional occupancy queries supplement other compositors without
        # replacing process/focus proof or touching the accessibility worker.
        if getattr(self, '_stopping', False) or not getattr(self, '_ready', False):
            return
        provider = self._sample_provider()
        if not provider:
            self._cancel_workspace_sample_timer()
            return
        win = self.wayland.focused_window()
        if win is not None and not win.activated:
            if not self._workspace_sample_timer:
                self._workspace_sample_timer = GLib.timeout_add(750, self._workspace_sample_tick)
        else:
            self._cancel_workspace_sample_timer()
        if self._workspace_sample_running:
            return
        self._workspace_sample_running = True
        rev = self._workspace_sample_rev
        bridge = self.wayland

        def work():
            try:
                result = query_workspace_desktop(provider)
            except Exception:
                result = None
            GLib.idle_add(self._workspace_sample_answered, bridge, provider, rev, result)

        threading.Thread(target=work, name='workspace-occupancy', daemon=True).start()

    def _workspace_sample_tick(self):
        win = self.wayland.focused_window() if self.wayland else None
        if not self._sample_provider() or win is None or win.activated:
            self._workspace_sample_timer = 0
            return False
        self._refresh_workspace_sample()
        return True

    def _workspace_sample_answered(self, bridge, provider, rev, result):
        self._workspace_sample_running = False
        if not self._ready or self._stopping or self.wayland is not bridge:
            return False
        if provider != self._sample_provider():
            return False
        if rev != self._workspace_sample_rev:
            self._refresh_workspace_sample()
            return False
        self._workspace_sample = (provider, rev, result, time.monotonic())
        if type(result) is bool and result != self._empty_workspace:
            self._empty_workspace = result
            self.resolve()
        self._emit_window_state()
        return False

    def _emit_window_state(self):
        """Publish explicit occupancy reliability separately from window state."""
        if self.wayland is None:
            return False
        state = self.wayland.window_state()
        event = self._workspace_event_snapshot()
        sample = getattr(self, '_workspace_sample', None)
        if not self.wayland.has_toplevels():
            state, desktop, reliability = None, False, 'unsupported'
        elif event is not None:
            desktop, reliability = event['active_window_id'] is None, 'known'
        elif (sample is not None and sample[:2] == (self._sample_provider(), self._workspace_sample_rev)
              and type(sample[2]) is bool and time.monotonic() - sample[3] <= 10):
            desktop, reliability = sample[2], 'known'
        else:
            windows = tuple(self.wayland.toplevels.copy().values())
            desktop = not any(not w.minimized or w.activated for w in windows)
            reliability = 'stale' if sample else ('unknown' if self._sample_provider() else 'unsupported')
        occupancy = (desktop, reliability)
        if state != self._last_window_state or occupancy != getattr(self, '_last_desktop_state', None):
            self._last_window_state = dict(state) if state else None
            self._last_desktop_state = occupancy
            self.out.line({'type': 'window', 'state': self._last_window_state,
                           'desktop': desktop, 'desktopState': reliability})
        return False

    def _heartbeat(self):
        self.trace('heartbeat', registrar=self.registrar.owned)
        self.out.line({'type': 'ping', 't': int(time.time() * 1000)})
        return True

    # --------------------------------------------------------------- config

    def _config_path(self):
        return os.path.join(self.data_dir, 'config.json')

    def _load_config(self):
        try:
            with open(self._config_path(), encoding='utf-8') as handle:
                stored = json.load(handle)
            if isinstance(stored, dict):
                self.config.update({k: bool(stored[k]) for k in
                                    ('shortcutMenus', 'fallbackMenus', 'accessibleMenus')
                                    if k in stored})
        except (OSError, ValueError):
            pass

    def _save_config(self):
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            with open(self._config_path(), 'w', encoding='utf-8') as handle:
                json.dump(self.config, handle)
        except OSError:
            pass

    # ------------------------------------------------------------- commands

    def queue_command(self, request):
        GLib.idle_add(self._run_command, request)

    def _run_command(self, request):
        if not getattr(self, '_ready', True):
            ok = False
        else:
            try:
                ok = bool(self.handle_command(request))
            except Exception as exc:      # never die from a bad command
                self.log('command error: %s' % exc)
        request_id = request.get('requestId')
        if request_id is not None:
            self.out.line({
                'type': 'command-result',
                'id': str(request_id),
                'label': str(request.get('label') or 'Menu action'),
                'ok': ok,
            })
        return False

    def handle_command(self, request):
        cmd = request.get('cmd')
        if cmd == 'debug':
            self.debug = request.get('enabled') is True
            try:
                if self.debug:
                    self.debug_flag.touch(mode=0o600)
                else:
                    self.debug_flag.unlink(missing_ok=True)
            except OSError as exc:
                self.out.line(dict(type='diagnostic', error='debug_flag', errno=exc.errno))
            self.trace('debug_started', socket=bool(os.getenv('NIRI_SOCKET')),
                       niri_cli=bool(shutil.which('niri')),
                       hyprland=bool(os.getenv('HYPRLAND_INSTANCE_SIGNATURE')),
                       sway=bool(os.getenv('SWAYSOCK')),
                       wtype=self.keyer.available(), accessible=self.config['accessibleMenus'])
            return True
        if cmd == 'layout':
            self.trace('layout', **{k:request[k] for k in ('budget','used','visible','overflow','vertical')
                                    if type(request.get(k)) in (int,float,bool)})
            return True
        if cmd == 'activate':
            if self.source_name == 'fallback' and request.get('key') in (
                    'Session  »  Suspend', 'Session  »  Restart', 'Session  »  Shut Down'):
                if request.get('confirmed') is not True:
                    return False
            if request.get('hud') is True:
                wid = request.get('windowId')
                if (type(wid) is not int or self.wayland is None or
                        self.wayland.focused_wid != wid or
                        self.window is not self.wayland.focused_window()):
                    return False
                if self.source_name == 'fallback' and request.get('key') in (
                        'Session  »  Suspend', 'Session  »  Restart', 'Session  »  Shut Down'):
                    return False
            revision = request.get('id')
            if not self.revisions:
                self.trace('no_published_menu')
                return False
            if type(revision) is float and revision.is_integer():
                revision = int(revision)
            self.trace('received', requested=revision if type(revision) is int else -1)
            if not isinstance(request.get('key'), str) or type(revision) is not int:
                self.trace('invalid_request')
                return False
            reason = self._revision_error(revision, request.get('key'))
            if reason:
                self.trace(reason)
                return False
        if cmd in ('cancelDiscovery', 'shieldReady'):
            requested_gen = request.get('generation')
            active = self._discovery
            if active is None:
                return False
            if type(requested_gen) is not int or requested_gen != active['generation']:
                return False
            if cmd == 'shieldReady':
                if active.get('started') or request.get('output') != active['output']:
                    return False
                try:
                    self.pending = self.worker.submit(self._access, requested_gen, self.target,
                                                      active['cache'], None)
                except RuntimeError:
                    self._access_done(requested_gen, active['cache'], 'Discovery failed', None)
                    return False
                active['started'] = True
                return True
            self._cancel_discovery('Cancelled')
            return True
        if cmd in ('retryMenu', 'clearMenu', 'window', 'session', 'readMenu') and request.get('id') != self.out.tree_seq:
            return False
        if cmd in ('retryMenu', 'clearMenu') and self.app_id:
            cache = self._cache()
            self._variants.clear()
            if cmd == 'retryMenu':
                self._ipc_retries.pop(self.app_id, None)
                cache.path.unlink(missing_ok=True)
            else:
                cache.write('Cleared')
            self.resolve()
            return True
        elif cmd == 'readMenu' and self.source_name == 'atspi':
            self._read_states(True)
            return True
        elif cmd == 'activate':
            return self.activate(request.get('key', ''),
                                 request.get('requestId'),
                                 request.get('label'))
        elif cmd == 'config':
            for key in ('shortcutMenus', 'fallbackMenus', 'accessibleMenus'):
                if key in request:
                    self.config[key] = bool(request[key])
            self._save_config()
            self.resolve()
            return True
        elif cmd == 'refresh':
            self.last_snapshot = None
            self.emit_current()
            return True
        elif cmd == 'reloadShortcuts':
            self.store.reload()
            self.resolve()
            return True
        elif cmd == 'window':
            if self.wayland is None or not self.wayland.has_toplevels():
                return False
            action = request.get('action', '')
            if action == 'unminimize_all':
                return bool(self.wayland.window_action(action))
            window = self.window
            if (window is None or window is not self.wayland.focused_window()
                    or request.get('windowId') != window.wid):
                return False
            token = self.generation
            target = self.target

            def restored(remaining):
                if token != self.generation or window is not self.window:
                    return False
                try:
                    self._guard(token, target)
                    if action in ('minimize', 'maximize'):
                        require(self.wayland.window_action(action, expected=window), 'window_changed')
                    else:
                        require(self.wayland.window_action(action), 'window_action_failed')
                except (Refused, OSError, ValueError, subprocess.SubprocessError) as exc:
                    if remaining and str(exc) in ('inactive', 'No focused application', 'probe_pending', 'ipc_unavailable'):
                        GLib.timeout_add(50, restored, remaining - 1)
                    elif request.get('requestId') is not None:
                        self.out.line({'type': 'command-result', 'id': str(request['requestId']),
                                       'label': request.get('label', 'Window action'), 'ok': False})
                return False

            GLib.timeout_add(80, restored, 20)
            return True
        elif cmd == 'session':
            action = request.get('action', '')
            if action != 'lock' and request.get('confirmed') is not True:
                return False
            return bool(self.fallback and self.fallback.execute('session', action))
        elif cmd == 'ping':
            self.out.line({'type': 'pong'})
            return True
        else:
            self.log('unknown command: %r' % cmd)
            return False

    # -------------------------------------------------------------- resolve

    def _emit_discovery(self, state, meta, stage='', detail='', current=None, total=None, reason=''):
        payload = {
            'type': 'discovery',
            'state': state,
            'generation': meta['generation'],
            'app': meta['app'],
            'appName': meta['appName'],
            'windowId': meta.get('windowId'),
            'workspaceId': meta.get('workspaceId'),
            'output': meta.get('output', ''),
            'stage': stage,
            'detail': detail,
            'reason': reason,
        }
        if type(current) is int and type(total) is int and total > 0:
            payload['current'] = current
            payload['total'] = total
        self.out.line(payload)

    def _cancel_discovery(self, reason='Cancelled'):
        active = self._discovery
        if active is None:
            return
        self._discovery = None
        self.generation += 1
        if self.pending is not None:
            self.pending.cancel()
        self.access_busy = False
        if active.get('app') and reason == 'Cancelled':
            try:
                Cache(self.data_dir, active['app']).write('Cancelled')
            except Exception:
                pass
        self._emit_discovery('cancelled', active, stage='cancelled',
                             detail='Discovery cancelled', reason=reason)
        if reason == 'Cancelled':
            self.status = 'Cancelled'
            self.emit_current()

    def resolve(self):
        self._stop_events()
        self._event_failures = 0
        empty = self._empty_workspace
        if self._discovery is not None:
            self._cancel_discovery('window_changed')
        self.generation += 1
        self.trace('resolve', registrations=len(self.registrar.registrations))
        self.revisions.clear()
        if self.pending is not None:
            self.pending.cancel()
        self.access_busy = False
        self.last_snapshot = None
        token = self.generation
        if self.reader:
            self.reader.stop()
        self.reader = None
        self.target = None
        self.status = ''
        self.app_id, self.app_title = (self.wayland.focused_summary()
                                       if self.wayland and not empty else (None, None))
        self.window = self.wayland.focused_window() if self.wayland and not empty else None
        self.app_name = self._display_app_name(self.app_id)
        self.mapping = (self.store.match(self._shortcut_identifiers())
                        if self.app_id and self.config['shortcutMenus'] else None)
        self.resolve_fallthrough(pending=True)
        self._departed = None
        if self.app_id or not self.wayland:
            self._departed = set()
            self.pending = self.worker.submit(self._probe, token, self.app_id,
                               self.registrar.snapshot(), bool(self.wayland))
        return False

    def _probe(self, token, app, snapshot, tracked):
        if token != self.generation:
            return
        target = match = gtk = None
        try:
            for attempt in range(6):
                if token != self.generation:
                    return
                try:
                    target = focus()
                    break
                except Refused:
                    if attempt == 5:
                        raise
                    time.sleep(.05)
                except (OSError, subprocess.SubprocessError, ValueError) as exc:
                    self.trace('probe_ipc_failed', error=type(exc).__name__)
                    break
            require(not target or target[1] == app, 'probe_app_changed')
            GLib.idle_add(self._bind_focus, token, target)
            pid = target[2] if target else None
            if pid and comm(pid).startswith('xwayland-satell'):
                pid = None
            result = supervisor.run(dict(native=dict(app=app, pid=pid, tracked=tracked,
                                                     snapshot=snapshot)),
                                    lambda: token == self.generation)
            match, gtk = result['match'], result['gtk']
            GLib.idle_add(self._cache_probe, token, result['caches'])
        except supervisor.WorkerError as exc:
            self.trace('probe_failed', **exc.details)
        except Exception as exc:
            if token != self.generation:
                return
            self.trace('probe_failed', error=type(exc).__name__)
            match = gtk = None
        GLib.idle_add(self._finish_probe, token, target, match, gtk)

    def _bind_focus(self, token, target):
        if token == self.generation and target and target[1] == self.app_id:
            self.target = target
        return False

    def _cache_probe(self, token, caches):
        if token == self.generation:
            self.registrar.restore_caches(caches)
            # A snapshot can predate NameOwnerChanged, including the helper's
            # own exit. Never resurrect its PID, negative or positive hits.
            for name in self._departed or ():
                self.registrar.registrations_died(name)
        return False

    def _finish_probe(self, token, target, match, gtk):
        if token != self.generation:
            return False
        departed, self._departed = self._departed or (), None
        if match and match[0] in departed:
            match = None
        if gtk and gtk['bus_name'] in departed:
            gtk = None
        self.trace('probe_complete', compositor_pid=bool(target), registered_or_exported=bool(match), gtk=bool(gtk))
        self.target = target
        if target and target[1] != self.app_id:
            self.target = None
            return self.resolve_fallthrough()
        reader = None
        if match:
            reader = DbusMenuReader(self.session, *match, on_changed=self._reader_changed)
        elif gtk:
            reader = GtkMenuReader(self.session, **gtk, on_changed=self._reader_changed)
        if reader:
            self.reader = reader
            self.native_source = 'dbusmenu' if match else 'gtk'
            try:
                reader.start()
                reader.refresh()
                if not reader.empty():
                    return self._reader_changed_idle()
                GLib.timeout_add(1200, self._late_check, reader)
                return False
            except Exception as exc:
                self.trace('reader_failed', error=type(exc).__name__)
                reader.stop()
                self.reader = None
        return self.resolve_fallthrough()

    def _late_check(self, reader):
        if reader is self.reader and reader.empty():
            return self.resolve_fallthrough()
        return False

    def resolve_fallthrough(self, pending=False):
        self.last_tree, self.shortcut_actions = [], {}
        self.source_name = 'none'
        if self.mapping:
            if not self.mapping.get('blank'):
                self.last_tree, self.shortcut_actions = self.store.build_tree(self.mapping)
                self.source_name = 'shortcut'
        elif self.app_id:
            if self.config['fallbackMenus']:
                self.last_tree, self.fallback.actions = self.fallback.build_tree()
                self.source_name = 'fallback'
            if not pending and self.config['accessibleMenus']:
                self._accessible_menu()
        self.emit_current()
        return False

    def _cache(self):
        return Cache(self.data_dir, self.app_id, compatibility.application_build(self.target))

    def _record(self, cache):
        # Disk locks always take precedence over a live window variant.
        record = cache.read()
        if record and record['status'] == 'Ready' and self.target:
            return self._variants.get((tuple(self.target), cache.build), record)
        return record

    def _remember(self, cache):
        if not self.target or not self.target[3]:
            return
        record = cache.read()
        if not record or record['status'] != 'Ready':
            return
        key = (tuple(self.target), cache.build)
        self._variants.pop(key, None)
        self._variants[key] = record
        while len(self._variants) > 8 or sum(len(json.dumps(v)) for v in
                self._variants.values()) > compatibility.LIMIT:
            self._variants.pop(next(iter(self._variants)))

    def _accessible_menu(self):
        try:
            cache = self._cache()
            record = self._record(cache)
            self.trace('cache_lookup', hit=record is not None)
            if record is None:
                retries, retry_at = self._ipc_retries.get(self.app_id, (0, 0.0))
                if retries and time.monotonic() < retry_at:
                    self.status = 'ipc_unavailable'
                    return
                placement = self._tracked_placement(self.target)
                if not placement:
                    self.status = 'Shield placement unavailable'
                    return
                ws_id, output = placement
                cache.write('Interrupted')
                self.status = 'Setting up'
                self.access_busy = 'learning'
                meta = {
                    'cache': cache,
                    'generation': self.generation,
                    'app': self.app_id or '',
                    'appName': self.app_name or self.app_id or 'Application',
                    # Match emit_menu()'s WaylandBridge windowId space so the
                    # frontend does not self-dismiss on its own "Setting up" update.
                    'windowId': getattr(self.wayland, 'focused_wid', None),
                    'niriWindowId': self.target[0] if self.target else None,
                    'workspaceId': ws_id,
                    'output': output,
                }
                self._discovery = meta
                self._emit_discovery('active', meta, stage='starting',
                                     detail='Preparing menu discovery')
                def expire():
                    if self._discovery is meta and not meta.get('started'):
                        self._access_done(meta['generation'], cache, 'Discovery failed', None)
                    return False
                GLib.timeout_add(3000, expire)
            else:
                self.status = record['status']
                if self.status == 'Ready':
                    self._show_accessible(record['menus'])
                    self._read_states(False, pages=record.get('pages'))
        except Exception:
            self.status = 'Refresh required'

    def _show_accessible(self, menus):
        actions = {}
        tree = accessible.render(menus, actions)
        require(tree)
        self.last_tree, self.shortcut_actions = tree, actions
        self.source_name = 'atspi'
        if any(any(not n.get('label') for n in chain) for chain in actions.values()):
            self.status = 'Load live menu state'

    def _stop_events(self):
        self._objects, self._containers = {}, set()
        if self._events:
            self._events.close()
            self._events = None
        if self._event_refresh:
            GLib.source_remove(self._event_refresh)
            self._event_refresh = 0

    def _watch_states(self, menus):
        self._stop_events()
        if not self.target or not menus or not self.config['accessibleMenus']:
            return
        owner = None

        def index(nodes, tree):
            nonlocal owner
            for node, row in zip(nodes, tree):
                if node.get('separator'):
                    continue
                for field in ('_ref', '_parent'):
                    ref = node.get(field)
                    if ref and len(ref) == 2:
                        owner = owner or ref[0]
                        require(owner == ref[0])
                        if field == '_ref':
                            self._objects[ref[1]] = node, row
                        else:
                            self._containers.add(ref[1])
                index(node['children'], row['children'])

        index(menus, self.last_tree)
        paths = self._objects.keys() | self._containers
        if owner and len(paths) <= 4096 and all(len(path) <= 256 for path in paths):
            token = self.generation
            try:
                self._events = state_events.Watch(self.target, owner, paths,
                    lambda watch, batch: self._apply_events(token, watch, batch),
                    lambda watch: self._events_lost(token, watch))
            except OSError:
                self._events_lost(token, None)

    def _events_lost(self, token, watch):
        if (token != self.generation or self._stopping or watch is not self._events
                or self.source_name != 'atspi' or not self.config['accessibleMenus']):
            return
        self._stop_events()
        self.trace('events_unavailable')
        self._event_failures += 1
        # The last snapshot may have missed a disable or a replacement.
        # Keep the app menu available for explicit recovery, retire old keys.
        self.last_tree, self.shortcut_actions = [], {}
        self.revisions.clear()
        self.status = 'Refresh required'
        self.emit_current()
        if self._event_failures > 2 or self.access_busy:
            return

        def retry():
            if token != self.generation or self._stopping or self._events is not None:
                return False
            self._event_refresh = 0
            if self.source_name == 'atspi' and not self.access_busy:
                try:
                    # Reprove the owner and re-read known routes before
                    # attaching another listener. Never replay an action.
                    self._read_states(False)
                except (OSError, Refused):
                    self.trace('events_unavailable')
            return False

        delay = (500, 2000)[self._event_failures - 1]
        self._event_refresh = GLib.timeout_add(delay, retry)

    def _apply_events(self, token, watch, batch):
        if (watch is not self._events or token != self.generation or
                self.source_name != 'atspi' or not self.config['accessibleMenus']):
            return
        # Only indexed objects enter the helper's bounded batch.
        structural = batch['overflow']
        changed = False
        for path, field, value in batch['changes']:
            if field == 'structure':
                structural |= path in self._containers or path in self._objects
                continue
            if path not in self._objects or field not in state_events.BITS:
                continue
            node, row = self._objects[path]
            bit = state_events.BITS[field]
            state = node.get('_state')
            if state is None or (bit in state) == value:
                continue
            (state.add if value else state.discard)(bit)
            changed = True
            if node['role'] == 37 and field == 'selected':
                structural = True
            if node.get('control_disabled') and field == 'enabled' and value:
                structural = True
            row['enabled'] = bool(node.get('label') and not node.get('control_disabled')
                                  and (row['children'] or row['key'] in self.shortcut_actions)
                                  and {accessible.VISIBLE, accessible.ENABLED} <= state
                                  and ('control_action' not in node or accessible.SHOWING in state))
            if row['toggleType']:
                row['toggleState'] = (accessible.SELECTED if node['role'] == 37 else 4) in state
        if changed:
            self.last_snapshot = None
            self.emit_current()
        if structural and not self._event_refresh:
            def refresh():
                if token != self.generation or watch is not self._events:
                    self._event_refresh = 0
                    return False
                if self.access_busy:
                    return True
                self._event_refresh = 0
                try:
                    self._read_states(False, structural=True)
                except Refused:
                    self.status = 'Refresh required'
                    self.emit_current()
                return False
            self._event_refresh = GLib.timeout_add(450, refresh)

    def _read_states(self, reveal, pages=None, structural=False):
        if self.access_busy or not self.config['accessibleMenus']:
            return
        record = self._record(self._cache())
        require(record and record['status'] == 'Ready')
        self.access_busy = True if reveal else 'passive'
        payload = dict(refresh=record['menus'], reveal=reveal)
        if structural:
            payload['structural'] = True
        cached_pages = pages if pages is not None else record.get('pages')
        if cached_pages:
            payload['pages'] = cached_pages
        self.pending = self.worker.submit(self._access, self.generation, self.target,
                                          None, payload)

    def _guard(self, token, target, native_dispatch=False):
        require(token == self.generation, 'generation_changed')
        window = self.window
        require(window and window is self.wayland.focused_window() and not self._empty_workspace, 'window_changed')
        # A popup can leave the foreign-toplevel activation bit stale.
        # Only an explicitly requested native D-Bus dispatch can use
        # independent compositor identity instead. Discovery and all
        # keyboard input retain the original activation requirement.
        source = self.source_name
        native_identity = False
        if native_dispatch and source in ('dbusmenu', 'gtk') and target and target[3]:
            name = comm(target[2])
            native_identity = bool(name and not name.startswith(
                ('xwayland-satell', 'xdg-dbus-proxy')))
        require(window.activated or native_identity, 'inactive')
        try:
            live = focus()
        except Refused as exc:
            if str(exc) != 'ipc_unavailable':
                raise
            # Single bounded retry on a transient compositor stall; never
            # relax identity matching.
            time.sleep(.08)
            live = focus()
        if target is None:
            require(live is None, 'probe_pending')
        else:
            require(live is not None, 'ipc_unavailable')
            require(live[0] == target[0], 'compositor_window_changed')
            require(live[1] == target[1], 'app_changed')
            require(live[2:] == target[2:], 'process_changed')
        require(token == self.generation and window is self.window
                and window is self.wayland.focused_window()
                and (window.activated or (native_identity and source == self.source_name)),
                'focus_changed')

    def _access(self, token, target, cache, entry):
        discovery_meta = self._discovery if (cache and self._discovery and self._discovery['generation'] == token) else None
        expected_ws = discovery_meta.get('workspaceId') if discovery_meta else None

        def guard():
            self._guard(token, target)
            if expected_ws is not None:
                require(self._tracked_placement(target) == (expected_ws, discovery_meta['output'])
                        and self._discovery is discovery_meta, 'workspace_changed')

        def on_progress(info):
            if token != self.generation or not discovery_meta:
                return
            def push():
                if token == self.generation and self._discovery is discovery_meta:
                    self._emit_discovery(
                        'active', discovery_meta,
                        stage=str(info.get('stage') or 'scanning'),
                        detail=str(info.get('detail') or ''),
                        current=info.get('current'),
                        total=info.get('total'),
                    )
                return False
            GLib.idle_add(push)

        status, menus = 'Discovery failed', None
        try:
            for _ in range(10):
                if self.window and self.window.activated:
                    break
                time.sleep(.04)
            guard()
            require(target and unique_process_window(target), 'Ambiguous window')
            request = dict(access=dict(target=target, learn=bool(cache), entry=entry))
            menus = supervisor.run(request, lambda: token == self.generation, guard,
                                   on_progress=on_progress if discovery_meta else None)['menus']
            if cache:
                accessible.render(menus, {})
            if menus is not None:
                guard()
            status = 'Ready'
        except Refused as exc:
            self.trace('access_rejected', reason=str(exc))
            status = str(exc) if str(exc) in accessible_reasons else 'Cancelled'
        except Exception as exc:
            self.trace('access_error', error=type(exc).__name__)
            status = 'Discovery failed' if cache else 'Refresh required'
        replace_surface = False
        if not cache and menus and entry:
            if isinstance(entry, (list, tuple)):
                # render() retains tuples until the worker's JSON boundary.
                replace_surface = entry[0].get('surface') in ('tabs', 'strip')
            elif isinstance(entry, dict) and entry.get('refresh'):
                page = accessible.active_ribbon_tab(menus)
                replace_surface = bool(entry.get('structural') or
                    (entry.get('reveal') and any(n.get('surface') for n in menus)) or
                    (page and page not in entry.get('pages', {})))
        GLib.idle_add(self._access_done, token, cache, status, menus, replace_surface)

    def _access_done(self, token, cache, status, menus, replace_surface=False):
        if token != self.generation:
            return False
        discovery_meta = self._discovery if (self._discovery and self._discovery['generation'] == token) else None
        if discovery_meta is not None:
            self._discovery = None
        self.access_busy = False
        self.status = status
        self.trace('access_result', learning=bool(cache), status=status)
        try:
            if cache:
                if status == 'Ready':
                    require(menus and accessible.render(menus, {}))
                if status == 'ipc_unavailable':
                    # Bound transient compositor-stall retries with backoff, then
                    # lock permanently so degraded IPC cannot spin in rediscovery.
                    retries = self._ipc_retries.get(self.app_id, (0, 0.0))[0] + 1
                    if retries >= 3:
                        self._ipc_retries.pop(self.app_id, None)
                        cache.write('ipc_unavailable')
                    else:
                        cooldown = 5.0 if retries == 1 else 30.0
                        self._ipc_retries[self.app_id] = (retries, time.monotonic() + cooldown)
                        if (existing := cache.read()) and existing.get('status') == 'Interrupted':
                            cache.path.unlink(missing_ok=True)
                else:
                    if status == 'Ready':
                        self._ipc_retries.pop(self.app_id, None)
                    saved = accessible.persistent(menus) if status == 'Ready' else None
                    pages = None
                    if status == 'Ready':
                        tab_key = accessible.active_ribbon_tab(menus)
                        if tab_key:
                            pages = {tab_key: saved}
                    cache.write(status, saved, pages=pages)
            if menus and status == 'Ready':
                if replace_surface:
                    accessible.render(menus, {})
                    saved = accessible.persistent(menus)
                    c = self._cache()
                    existing = self._record(c)
                    pages = dict(existing.get('pages', {})) if existing and existing.get('status') == 'Ready' else {}
                    tab_key = accessible.active_ribbon_tab(menus)
                    if tab_key:
                        # Replacing an existing dict entry does not move it to
                        # the end; explicitly update recency for LRU eviction.
                        pages.pop(tab_key, None)
                        pages[tab_key] = saved
                    c.write('Ready', saved, pages=pages or None)
                if cache:
                    self._remember(cache)
                elif replace_surface:
                    self._remember(c)
                self._show_accessible(menus)
                self._watch_states(menus)
            elif not cache and self.source_name == 'atspi' and status == 'Ready':
                self._read_states(False)
        except Exception:
            self.status = 'Refresh required'
        try:
            self.emit_current()
        except Exception:
            self.status = 'Refresh required'
            self.last_snapshot = None
        if discovery_meta is not None:
            state = {'Ready': 'done', 'Cancelled': 'cancelled'}.get(self.status, 'failed')
            self._emit_discovery(state, discovery_meta, stage=state,
                                 detail=self.status, reason='' if state == 'done' else self.status)
        return False

    def _shortcut_identifiers(self):
        identifiers = [self.app_id, self.app_title]
        if self.app_id and '.' in self.app_id:
            identifiers.append(self.app_id.rsplit('.', 1)[-1])
        return identifiers

    def _reader_changed(self):
        reader = self.reader

        def publish():
            if not self._stopping and reader is self.reader:
                self._reader_changed_idle()
            return False

        GLib.idle_add(publish)

    def _reader_changed_idle(self):
        if self.reader is not None and self.reader.empty() and self.source_name in ('dbusmenu','gtk'):
            return self.resolve_fallthrough()
        if self.reader is not None and not self.reader.empty():
            if self.source_name != self.native_source:
                self._stop_events()
                self._cancel_discovery('native_menu')
                self.generation += 1
                self.access_busy = False
                self.status = ''
            self.source_name = self.native_source
            self.last_tree = self.tree_payload(self.reader)
            self.emit_current()
        return False

    @staticmethod
    def tree_payload(reader):
        tree = reader.tree
        if tree.root is None:
            return []
        return _node_to_dict_children(tree, tree[tree.root])

    # ------------------------------------------------------------- activate

    def trace(self, event, **fields):
        """Only internal codes and counts. Never request data, titles or keys."""
        if not self.debug:
            return
        identity = hashlib.sha256((self.app_id or '').encode()).hexdigest()[:10]
        record = dict(time=int(time.time()), monotonic_ms=round(time.monotonic()*1000),
                      event=event, app=identity,
                      backend=self.source_name, generation=self.generation,
                      revision=self.out.tree_seq, **fields)
        try:
            path = os.path.join(self.data_dir, 'menu-debug.jsonl')
            fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'a') as stream:
                if os.fstat(fd).st_size > 1024 * 1024:
                    stream.seek(0)
                    stream.truncate()
                stream.write(json.dumps(record) + '\n')
        except OSError as exc:
            self.debug = False
            self.out.line(dict(type='diagnostic', error='debug_write', errno=exc.errno))

    def _bindings(self):
        """Compare command identity across display-only changes."""
        if self.source_name in ('gtk', 'dbusmenu') and self.reader:
            reader = self.reader
            owner = (getattr(reader, 'sender', None), getattr(reader, 'menu_path', None),
                     getattr(reader, 'bus_name', None), getattr(reader, 'win_path', None))
            return {key: (owner, value, getattr(reader, 'targets', {}).get(key))
                    for key, value in reader.actions.items()}
        if self.source_name == 'fallback':
            return dict(self.fallback.actions)
        if self.source_name == 'atspi':
            return {key: tuple((n.get('role'), n.get('label'), n.get('digest'), n.get('_page'), n.get('control_action'))
                               for n in chain)
                    for key, chain in self.shortcut_actions.items()}
        return dict(self.shortcut_actions)

    def _revision_error(self, revision, key):
        previous = self.revisions.get(revision)
        if not previous:
            return None if revision == self.out.tree_seq == 0 else 'expired_revision'
        generation, source, bindings = previous
        if generation != self.generation:
            return 'generation_changed'
        if source != self.source_name:
            return 'backend_changed'
        if key not in bindings:
            return 'unknown_key'
        if bindings[key] != self._bindings().get(key):
            return 'action_replaced'
        if not enabled_key(self.last_tree, key):
            return 'disabled_or_hidden'
        return None

    def activate(self, key, request_id=None, label=None):
        def report_failure(reason):
            if request_id is None:
                return
            self.out.line({
                'type': 'command-result',
                'id': str(request_id),
                'label': str(label or 'Menu action'),
                'ok': False,
                'error': str(reason),
            })

        if self.source_name == 'atspi' and self.access_busy == 'passive' and enabled_key(self.last_tree, key):
            self.generation += 1
            self.pending.cancel()
            self.access_busy = False
            self.revisions.clear()
            self.revisions[self.out.tree_seq] = (self.generation, self.source_name, self._bindings())
        token, revision = self.generation, self.out.tree_seq
        requested_window = self.window

        def restored(remaining):
            if token != self.generation:
                self.trace('generation_changed')
                return False
            if isinstance(self.reader, DbusMenuReader) and self.reader.layout_dirty:
                self.trace('layout_pending' if remaining else 'layout_timeout')
                if remaining:
                    GLib.timeout_add(50, restored, remaining-1)
                else:
                    report_failure('layout_timeout')
                return False
            reason = self._revision_error(revision, key)
            if reason:
                self.trace(reason)
                report_failure(reason)
                return False
            try:
                # Only reversible window requests may address the captured
                # Wayland handle while an application probe is pending.
                # Never use this path for keys, application actions or close.
                if self.source_name == 'fallback' and self.target is None:
                    action = self.fallback.actions.get(key)
                    if action in (('window', 'maximize'), ('window', 'minimize')):
                        require(requested_window is not None and self.window is requested_window,
                                'window_changed')
                        require(requested_window.activated, 'inactive')
                        require(self.wayland.window_action(action[1], expected=requested_window),
                                'window_changed')
                        return False
                self._guard(token, self.target,
                            native_dispatch=self.source_name in ('dbusmenu', 'gtk'))
            except (Refused, OSError, subprocess.SubprocessError, ValueError) as exc:
                reason = str(exc) if isinstance(exc, Refused) else 'ipc_unavailable'
                self.trace('focus_wait' if remaining else 'focus_timeout', reason=reason)
                if remaining and reason in ('inactive', 'No focused application', 'probe_pending', 'ipc_unavailable'):
                    GLib.timeout_add(50, restored, remaining-1)
                else:
                    report_failure(reason)
                return False
            self.trace('focus_restored', niri=bool(self.target))
            try:
                self._dispatch(str(key))
            except Refused as exc:
                self.trace('rejected', reason=str(exc))
                report_failure(str(exc))
            except Exception as exc:
                self.trace('dispatch_error', error=type(exc).__name__)
                report_failure(type(exc).__name__)
            return False

        # Nested Niri can take a full second to return activation after
        # the popup closes. Wait for proof, never retry a dispatched command.
        GLib.timeout_add(250 if self.source_name == 'shortcut' else 80, restored,
                         36 if self.source_name in ('shortcut', 'atspi') else 14)
        return True

    def _dispatch(self, key):
        source = self.source_name
        if source in ('dbusmenu', 'gtk'):
            reader = self.reader
            same_app = sum(w.app_id == self.app_id for w in list(
                self.wayland.toplevels.values()))
            if self.target and not comm(self.target[2]).startswith('xwayland-satell'):
                owner = reader.sender if source == 'dbusmenu' else reader.bus_name
                require(matches(self.app_id, self.target[2], self.registrar._sender_pid(owner)),
                        'native_owner_mismatch')
                if not unique_process_window(self.target):
                    require(source == 'gtk', 'Ambiguous window')
                    action = reader.actions.get(key, '')
                    require(action.startswith('app.') or (
                        action.startswith('win.') and reader.win_path and
                        self.gtk_probe._find_window_path(owner, reader.app_path) == reader.win_path),
                        'Ambiguous window')
            else:
                require(same_app == 1, 'Ambiguous window')
            self.trace('owner_validated', windows=same_app)
            old = reader.actions.get(key)
            require(old is not None, 'missing_native_action')
            require(enabled_key(self.tree_payload(reader), key), 'native_disabled')
            self.trace('action_resolved')
            self._guard(self.generation, self.target, native_dispatch=True)
            accepted = reader.activate(key)
            self.trace('native_request', accepted=bool(accepted),
                       error=None if accepted else getattr(reader, 'dispatch_error', 'rejected'))
            require(accepted, 'native_rejected')
            if accepted:
                GLib.timeout_add(RESEND_AFTER_ACTIVATE_MS, self._reemit_after_activate)
        elif source in ('shortcut', 'atspi'):
            entry = self.shortcut_actions.get(key)
            require(entry, 'missing_mapping')
            self.trace('action_resolved')
            if source == 'atspi':
                require(enabled_key(self.last_tree, key))
            if source == 'atspi' or 'accesskit' in entry:
                require(self.config['accessibleMenus'], 'accessibility_disabled')
                if self.access_busy:
                    self.trace('access_busy')
                    return
                if source == 'shortcut':
                    require(self.app_id.lower() in {str(i).lower() for i in self.mapping.get('identifiers', [])})
                self.access_busy = True
                self.pending = self.worker.submit(self._access, self.generation, self.target, None, entry)
            elif entry.get('action') and '.' in self.app_id:
                accepted = self.keyer.activate_action(self.app_id, '/' + self.app_id.replace('.', '/'),
                                           entry['action'], target=entry.get('target'))
                self.trace('gtk_mapping_request', accepted=bool(accepted))
            elif entry.get('accel'):
                sent = self.keyer.send(entry['accel'])
                self.trace('keyboard_request', sent=sent)
                if not sent:
                    self.status = self.keyer.last_error or 'Keyboard input failed'
                    self.emit_current()
                require(sent, 'keyboard_failed')
        elif source == 'fallback':
            action = self.fallback.actions.get(key)
            if action:
                self.fallback.execute(*action)
                GLib.timeout_add(RESEND_AFTER_ACTIVATE_MS, self._reemit_after_activate)
    def _reemit_after_activate(self):
        if self._stopping:
            return False
        if self.reader is not None:
            try:
                self.reader.refresh()
            except Exception:
                pass
            if not self.reader.empty():
                self.last_tree = self.tree_payload(self.reader)
        self.emit_current()
        return False

    # ----------------------------------------------------------------- emit

    def emit_current(self):
        app = self.app_id or ''
        title = self.app_title or ''
        source = self.source_name if self.last_tree else 'none'
        _add_accel_labels(self.last_tree)
        window_id = getattr(self.wayland, 'focused_wid', None)
        snapshot = (app, title, source, self.status, window_id, json.dumps(self.last_tree))
        if snapshot == self.last_snapshot:
            return
        self.last_snapshot = snapshot
        self.revisions[self.out.tree_seq + 1] = (self.generation, source, self._bindings())
        if len(self.revisions) > 8:
            del self.revisions[next(iter(self.revisions))]
        self.trace('publish', status=self.status, headings=len(self.last_tree),
                   published=self.out.tree_seq+1)
        self.out.emit_menu(app, title, source, self.last_tree,
                           self.app_name or '', self.status, window_id)

    # ------------------------------------------------------------------ run

    def run(self):
        loop = GLib.MainLoop()

        def stop(_signum, _frame):
            GLib.idle_add(loop.quit)

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)

        try:
            loop.run()
        finally:
            self.shutdown()

    def shutdown(self):
        if self._stopping:
            return
        self._stopping = True
        self._cancel_workspace_sample_timer()
        self._stop_events()
        self._ready = False
        if self._discovery is not None:
            self._emit_discovery('cancelled', self._discovery, stage='cancelled',
                                 detail='Menu service stopped', reason='shutdown')
            self._discovery = None
        self.trace('shutdown')
        self.generation += 1
        self.worker.shutdown(wait=True, cancel_futures=True)
        if self._workspace_socket:
            self._workspace_socket.close()
        for source in (self._workspace_watch, self._workspace_retry, self._workspace_timeout,
                       self._heartbeat_id, self._initial_id, self._watch_id, self._resolve_id):
            if source:
                GLib.source_remove(source)
        if self._death_watch is not None and self.session.get_is_connected():
            self._death_watch.remove()
        if self.reader is not None:
            try:
                self.reader.stop()
            except Exception:
                pass
        if self.wayland is not None:
            self.wayland.stop()
        if self._http is not None:
            self._http.shutdown()
            self._http.server_close()
            self._http = None
            CommandServer.daemon_ref = None
        self.reader = None
        if self.registrar:
            self.registrar.stop()
        if self.session and self.session.get_is_connected():
            self.session.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', required=True,
                        help='persistent data directory')
    parser.add_argument('--shortcuts', required=True,
                        help='directory with built-in shortcut mappings')
    parser.add_argument('--plugin', default='amancode22/global-menu',
                        help='plugin marker used for pkill cleanup')
    parser.add_argument('--verbose', action='store_true')
    args = parser.parse_args()

    data = Path(args.data)
    data.mkdir(parents=True, exist_ok=True)
    with (data / 'daemon.lock').open('a') as lock:
        # Noctalia sends TERM asynchronously and allows three seconds to exit.
        for attempt in range(41):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if attempt == 40:
                    print('global-menu already running', file=sys.stderr)
                    return 1
                time.sleep(.1)
        pid = data / 'daemon.pid'
        daemon = GlobalMenuDaemon(args.data, args.shortcuts, args.verbose)
        pid.write_text(str(os.getpid()))
        try:
            if not daemon.setup():
                return 1
            daemon.run()
        finally:
            try:
                daemon.shutdown()
            finally:
                pid.unlink(missing_ok=True)
    return 0


def strip_mnemonics(label):
    """'_File' -> 'File', '__' -> '_'.

    dbusmenu and GTK menus mark mnemonics with '_'. Qt converts its own
    '&' markers to '_' when it exports a menu over dbusmenu (and '&&' to
    a plain '&'), so a '&' that reaches us is a literal ampersand and is
    left alone."""
    return label.replace('__', '\0').replace('_', '').replace('\0', '_')


def accel_label(raw):
    """'<Ctrl><Shift>c' -> 'Ctrl+Shift+c': the accelerator as the panel
    and the HUD display it."""
    modifiers = {'primary':'Ctrl','control':'Ctrl','ctrl':'Ctrl',
                 'shift':'Shift','alt':'Alt','super':'Super','meta':'Meta'}
    out = re.sub(r'<([^<>]*)>', lambda m: modifiers.get(
        m.group(1).lower(), m.group(1)) + '+', str(raw or ''))
    if out.endswith('+'):
        out = out[:-1]
    return out.replace('_', ' ')


def _add_accel_labels(nodes):
    """Give every item that has an accelerator a display-ready
    'accelLabel', whatever source built the tree."""
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        if node.get('accel'):
            label = accel_label(node['accel'])
            if label:
                node['accelLabel'] = label
        _add_accel_labels(node.get('children'))


def _node_to_dict_children(tree, node):
    out = []
    current_section = None
    for child in tree.children(node.identifier):
        data = child.data
        if not getattr(data, 'visible', True):
            continue
        if getattr(data, 'separator', False):
            out.append({'separator': True})
            continue
        section = getattr(data, 'section', None)
        if current_section is not None and section != current_section:
            out.append({'separator': True})
        current_section = section

        d = _node_to_dict(tree, child)
        if not d['label'] and 'children' not in d:
            continue
        out.append(d)
    return out


def _node_to_dict(tree, node):
    data = node.data
    d = {
        # display text without mnemonic markers; 'key' keeps the raw
        # path because activation looks items up by it
        'label': strip_mnemonics(str(getattr(data, 'label', '') or
                                     node.tag or '')),
        'key': str(getattr(data, 'text', '') or node.tag or ''),
        'enabled': bool(getattr(data, 'enabled', True)),
        'toggleType': str(getattr(data, 'toggle_type', '') or ''),
        'toggleState': bool(getattr(data, 'toggle_state', False)),
    }
    accel = str(getattr(data, 'accel', '') or '')
    if accel:
        d['accel'] = accel
    if getattr(data, 'app_menu', False):
        d['appMenu'] = True
    children = _node_to_dict_children(tree, node)
    if children:
        d['children'] = children
    return d


if __name__ == '__main__':
    sys.exit(main())
