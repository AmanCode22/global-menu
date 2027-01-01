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
  4. fallback                (window + session actions)

Window tracking uses wlr-foreign-toplevel-management only; the sole
compositor IPC is Umbriel's, for maximize/fullscreen (see waybridge.py).
"""

import argparse
import hmac
import json
import os
import re
import secrets
import signal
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
WINDOW_STATE_COALESCE_MS = 30
DESKTOP_MAX_AGE_SEC = 10.0
DESKTOP_RETRY_DELAYS_MS = (200, 600)
AMBIGUOUS_WORKSPACE_REFRESH_MS = 750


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
        try:
            with self._lock:
                sys.stdout.write(data + '\n')
                sys.stdout.flush()
        except (BrokenPipeError, OSError):
            # the plugin that spawned us is gone (shell restart or crash);
            # an orphan would keep the registrar name and the Wayland
            # connection forever, so shut down through the SIGTERM path
            os.kill(os.getpid(), signal.SIGTERM)

    def emit_menu(self, app_id, title, source, tree, app_name='',
                  window_id=None):
        self.tree_seq += 1
        header = {'type': 'menu', 'app': app_id or '', 'title': title or '',
                  'appName': app_name or '', 'source': source,
                  'windowId': window_id, 'id': self.tree_seq}
        # Publish an immutable search snapshot for the authenticated HTTP worker.
        # The launcher never clones or traverses the full tree to search it.
        self.hud_index = HudIndex(app_id or '', source, window_id, self.tree_seq, tree)
        try:
            body = json.dumps(tree)
        except (TypeError, ValueError):
            body = '[]'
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
            self._reply(index.response(request) if index else {'ok': False})
            return
        self.daemon_ref.queue_command(request)
        self._reply({'ok': True})


class GlobalMenuDaemon(object):

    def __init__(self, data_dir, shortcuts_dir, verbose=False):
        self.data_dir = data_dir
        self.shortcuts_dir = shortcuts_dir
        self.verbose = verbose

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
        self._last_desktop = None
        self._last_desktop_state = None
        self._window_state_id = 0
        self._window_state_rev = 0
        self._desktop_query_gen = 0
        self._desktop_query_time = 0.0
        self._desktop_snapshot = None
        self._desktop_retry_id = 0
        self._desktop_query_result = None
        self._desktop_query_state = 'unknown'   # 'known' | 'unknown' | 'stale' | 'unsupported'
        self._desktop_query_failures = 0
        self._desktop_query_running = False
        self._desktop_query_again = False
        self._ambiguous_workspace_id = 0
        self._retained_dispatch_pending = False

        self.config = {'shortcutMenus': True, 'fallbackMenus': True}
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
            name = re.sub(r'\s*\([^()]*\)\s*$', '', name) or name
        else:
            base = re.sub(r'\.exe$', '', str(app_id), flags=re.IGNORECASE)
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
        DBusGMainLoop(set_as_default=True)
        try:
            self.session = dbus.SessionBus()
        except dbus.exceptions.DBusException as exc:
            self.out.line({'type': 'fatal', 'error':
                           'no session bus: %s' % exc})
            return False

        self._load_config()

        self.registrar = Registrar(self.session, on_change=self.resolve,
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
            self.wayland = None
            self.log('no wayland tracking; menus match by single '
                     'registration only')

        self.fallback = FallbackMenu(self.session, self.wayland)

        self._start_http()
        self._watch_bus_deaths()

        if self.wayland is not None:
            GLib.io_add_watch(self.wayland.get_watch_fd(), GLib.IO_IN,
                              self._on_wayland_watch)

        self._heartbeat_id = GLib.timeout_add(HEARTBEAT_MS, self._heartbeat)
        self._emit_hello()
        # publish the focused window's state (maximized/minimized/...)
        self._emit_window_state()
        self._sync_ambiguous_workspace_refresh()
        # first resolve once things settle
        GLib.timeout_add(600, self.resolve)
        return True

    def _emit_hello(self):
        """The one-time handshake: port + private token for the HTTP API."""
        caps = (self.wayland.capabilities()
                if self.wayland is not None and hasattr(self.wayland, 'capabilities')
                else {})
        self.out.line({
            'type': 'hello', 'protocol': PROTOCOL,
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
        self.session.add_signal_receiver(
                self._bus_name_vanished, 'NameOwnerChanged',
                'org.freedesktop.DBus', 'org.freedesktop.DBus',
                '/org/freedesktop/DBus')

    def _bus_name_vanished(self, name, old, new):
        if name and not new and self.registrar:
            self.registrar.registrations_died(str(name))

    def _on_wayland_watch(self, _fd, _condition):
        if self.wayland:
            self.wayland.drain()
        return True

    def _cancel_desktop_retry(self):
        retry_id = getattr(self, '_desktop_retry_id', 0)
        if retry_id:
            try:
                GLib.source_remove(retry_id)
            except Exception:
                pass
            self._desktop_retry_id = 0

    def _on_wayland_disconnected(self):
        """Immediately invalidate unsafe targets and stale workspace state."""
        self._cancel_desktop_retry()
        self._cancel_ambiguous_workspace_refresh()
        self._window_state_rev = getattr(self, '_window_state_rev', 0) + 1
        self._desktop_query_gen = getattr(self, '_desktop_query_gen', 0) + 1
        self._desktop_query_result = None
        self._desktop_query_state = 'unsupported'
        self._desktop_query_failures = 0
        self._desktop_query_time = 0.0
        self._desktop_snapshot = None
        self._desktop_query_again = False
        if self.reader is not None:
            try:
                self.reader.stop()
            except Exception:
                pass
            self.reader = None
        self.app_id = None
        self.app_title = None
        self.app_name = ''
        self.source_name = 'none'
        self.last_tree = []
        self.shortcut_actions = {}
        self._emit_window_state()
        self.emit_current()

    def _on_focus_changed(self, app_id, title):
        self._window_state_rev = getattr(self, '_window_state_rev', 0) + 1
        self.resolve()

    def _on_windows_changed(self):
        # Bump revision immediately so any in-flight workspace query started
        # before this event is recognized as obsolete before the coalesce fires.
        self._window_state_rev = getattr(self, '_window_state_rev', 0) + 1
        if not self._window_state_id:
            self._window_state_id = GLib.timeout_add(
                    WINDOW_STATE_COALESCE_MS, self._flush_window_state)

    def _workspace_provider(self):
        if self.wayland is None or not self.wayland.has_toplevels():
            return None
        provider = getattr(self.wayland, 'workspace_provider', None)
        if not provider and getattr(self.wayland, 'umbriel', False):
            return 'umbriel'
        return provider

    def _desktop_result_fresh(self):
        if getattr(self, '_desktop_query_result', None) is None:
            return False
        if getattr(self, '_desktop_query_state', None) != 'known':
            return False
        ts = getattr(self, '_desktop_query_time', 0.0)
        snapshot = getattr(self, '_desktop_snapshot', None)
        return (snapshot is not None and
                snapshot[:2] == (self._workspace_provider(), getattr(self, '_window_state_rev', 0))
                and ts > 0 and (time.monotonic() - ts) <= DESKTOP_MAX_AGE_SEC)

    def _workspace_target(self):
        """Capture a unique protocol-side identity; never guess among duplicates."""
        win = self.wayland.focused_window() if self.wayland else None
        if win is None or win.minimized:
            return None
        app_id, title = getattr(win, 'app_id', None), getattr(win, 'title', None)
        if not app_id or not title:
            return None
        # Copy the values: the Wayland reader owns the mutable window objects.
        windows = tuple(self.wayland.toplevels.copy().values())
        if sum((w.app_id, w.title) == (app_id, title) for w in windows) != 1:
            return None
        return win.wid, app_id, title

    def _window_target_verified(self):
        """Active protocol handle or current-revision, unique workspace evidence."""
        if self.wayland is None or not self.wayland.has_toplevels():
            return False
        win = self.wayland.focused_window()
        if win is None or win.minimized:
            return False
        fresh = self._desktop_result_fresh()
        if fresh and self._desktop_query_result is True:
            return False
        if win.activated:
            return True
        target = self._workspace_target()
        snapshot = getattr(self, '_desktop_snapshot', None)
        return bool(fresh and target is not None and snapshot[2] == target
                    and snapshot[3] is True)

    def _flush_window_state(self):
        self._window_state_id = 0
        self._cancel_desktop_retry()
        provider = self._workspace_provider()
        if provider:
            self._refresh_workspace_desktop(provider)
        self._sync_ambiguous_workspace_refresh()
        return self._emit_window_state()

    def _needs_ambiguous_workspace_refresh(self):
        win = self.wayland.focused_window() if self.wayland else None
        return bool(self._workspace_provider() and win is not None and not win.activated)

    def _cancel_ambiguous_workspace_refresh(self):
        timer = getattr(self, '_ambiguous_workspace_id', 0)
        if timer:
            GLib.source_remove(timer)
            self._ambiguous_workspace_id = 0

    def _sync_ambiguous_workspace_refresh(self):
        # Some compositors emit no toplevel event when an overlay keeps focus.
        # Only sample in that ambiguous state, never while an app is active.
        if self._needs_ambiguous_workspace_refresh():
            if not getattr(self, '_ambiguous_workspace_id', 0):
                self._ambiguous_workspace_id = GLib.timeout_add(
                    AMBIGUOUS_WORKSPACE_REFRESH_MS, self._poll_ambiguous_workspace)
        else:
            self._cancel_ambiguous_workspace_refresh()

    def _poll_ambiguous_workspace(self):
        if not self._needs_ambiguous_workspace_refresh():
            self._ambiguous_workspace_id = 0
            return False
        if not self._desktop_query_running and not self._desktop_retry_id:
            self._refresh_workspace_desktop(self._workspace_provider())
        return True

    def _refresh_workspace_desktop(self, provider):
        """Query focused-workspace emptiness off the main loop, bound to the
        active provider generation and window-state revision."""
        if self._desktop_query_running:
            self._desktop_query_again = True
            return
        self._desktop_query_running = True
        self._desktop_query_gen = getattr(self, '_desktop_query_gen', 0) + 1
        gen = self._desktop_query_gen
        rev = getattr(self, '_window_state_rev', 0)
        target = self._workspace_target()

        def work():
            result = query_workspace_desktop(provider, target=target[1:] if target else None)
            GLib.idle_add(self._workspace_desktop_answered, result, gen, rev, provider, target)

        threading.Thread(target=work, name='workspace-desktop', daemon=True).start()

    def _schedule_desktop_retry(self):
        failures = getattr(self, '_desktop_query_failures', 0)
        if failures <= 0 or failures > len(DESKTOP_RETRY_DELAYS_MS):
            return
        if getattr(self, '_desktop_retry_id', 0):
            return
        delay = DESKTOP_RETRY_DELAYS_MS[failures - 1]
        self._desktop_retry_id = GLib.timeout_add(delay, self._run_desktop_retry)

    def _run_desktop_retry(self):
        self._desktop_retry_id = 0
        provider = self._workspace_provider()
        if provider and getattr(self, '_desktop_query_failures', 0) < 3:
            self._refresh_workspace_desktop(provider)
        return False

    def _workspace_desktop_answered(self, result, gen=None, rev=None, provider=None, target=None):
        self._desktop_query_running = False
        cur_provider = self._workspace_provider()
        # Reject obsolete replies arriving after a newer generation, a newer
        # window-state revision (including before coalescing runs), or a
        # provider change/disconnect.
        if (gen is not None and gen != getattr(self, '_desktop_query_gen', 0)) or (
                rev is not None and rev != getattr(self, '_window_state_rev', 0)) or (
                provider is not None and provider != cur_provider):
            if self._desktop_query_again and cur_provider:
                self._desktop_query_again = False
                self._refresh_workspace_desktop(cur_provider)
            return False
        if self._desktop_query_again:
            self._desktop_query_again = False
            if cur_provider:
                self._refresh_workspace_desktop(cur_provider)
            return False
        if result is None:
            # Bounded failure retries (200ms, 600ms) without continuous polling;
            # mark explicitly 'stale' on the 3rd consecutive failure.
            self._desktop_query_failures = getattr(self, '_desktop_query_failures', 0) + 1
            if self._desktop_query_failures >= 3:
                self._cancel_desktop_retry()
                if (self._desktop_query_result is not None or
                        getattr(self, '_desktop_query_state', None) != 'stale'):
                    self._desktop_query_result = None
                    self._desktop_query_state = 'stale'
                    self._desktop_query_time = 0.0
                    self._emit_window_state()
            else:
                self._schedule_desktop_retry()
            return False
        self._cancel_desktop_retry()
        self._desktop_query_failures = 0
        self._desktop_query_state = 'known'
        self._desktop_query_time = time.monotonic()
        empty, verified = result if isinstance(result, tuple) else (result, False)
        self._desktop_snapshot = (cur_provider, getattr(self, '_window_state_rev', 0),
                                  target, verified is True)
        self._desktop_query_result = empty
        self._emit_window_state()
        return False

    def _emit_window_state(self):
        """Push focused-window state and explicit workspace state live."""
        if self.wayland is None:
            return False
        state = self.wayland.window_state()
        provider = self._workspace_provider()
        if not self.wayland.has_toplevels():
            desktop = False
            desktop_state = 'unsupported'
        elif provider and self._desktop_result_fresh():
            # Fresh verified optional workspace-occupancy adapter.
            desktop = self._desktop_query_result
            desktop_state = 'known'
        else:
            # Expire stale adapter result if its freshness window elapsed.
            if (getattr(self, '_desktop_query_state', None) == 'known' and
                    self._desktop_query_result is not None):
                self._desktop_query_result = None
                self._desktop_query_state = 'stale'
                self._desktop_query_time = 0.0
            # Protocol-only fallback: never infer an empty workspace solely
            # because no window holds STATE_ACTIVATED (shell overlays and
            # launchers clear activation on every compositor). Only treat the
            # desktop as empty when zero non-minimized toplevels exist.
            if getattr(self, '_desktop_query_state', None) == 'stale':
                desktop_state = 'stale'
            elif provider:
                desktop_state = 'unknown'
            else:
                desktop_state = 'unsupported'
            toplevels = getattr(self.wayland, 'toplevels', {})
            if self.wayland.any_activated() or any(
                    not getattr(t, 'minimized', False) for t in toplevels.values()):
                desktop = False
            else:
                desktop = True
        if state != self._last_window_state or \
                desktop != self._last_desktop or \
                desktop_state != getattr(self, '_last_desktop_state', None):
            self._last_window_state = dict(state) if state else None
            self._last_desktop = desktop
            self._last_desktop_state = desktop_state
            self.out.line({'type': 'window', 'state': self._last_window_state,
                           'desktop': desktop, 'desktopState': desktop_state})
        return False

    def _heartbeat(self):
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
                                    ('shortcutMenus', 'fallbackMenus')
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

    def _window_scoped_request(self, request):
        cmd = request.get('cmd')
        return (cmd == 'window' and request.get('action') != 'unminimize_all') or (
            cmd == 'activate' and not (getattr(self, 'source_name', None) == 'fallback'
                and str(request.get('key', '')).startswith('Session  »  ')))

    def _run_command(self, request):
        try:
            bridge = getattr(self, 'wayland', None)
            win = bridge.focused_window() if bridge and bridge.has_toplevels() else None
            if self._window_scoped_request(request) and win is not None and not win.activated:
                # Cached membership is not sufficient: a workspace switch behind
                # an overlay may produce no toplevel event at all. Query anew
                # off the main loop, then validate the same target and menu.
                target = self._workspace_target()
                provider = self._workspace_provider()
                if (target is None or provider is None or request.get('windowId') != target[0]
                        or getattr(self, '_retained_dispatch_pending', False)):
                    self._report_command(request, False)
                    return False
                self._retained_dispatch_pending = True
                rev = self._window_state_rev
                menu_id = self.out.tree_seq

                def work():
                    try:
                        result = query_workspace_desktop(provider, target=target[1:])
                    except Exception:
                        result = None
                    GLib.idle_add(self._finish_retained_command, request, bridge,
                                  provider, rev, menu_id, target, result)

                try:
                    threading.Thread(target=work, name='workspace-dispatch', daemon=True).start()
                except Exception:
                    self._retained_dispatch_pending = False
                    raise
                return False
            ok = bool(self.handle_command(request))
        except Exception as exc:      # never die from a bad command
            self.log('command error: %s' % exc)
            ok = False
        self._report_command(request, ok)
        return False

    def _finish_retained_command(self, request, bridge, provider, rev, menu_id, target, result):
        self._retained_dispatch_pending = False
        ok = False
        try:
            if (self.wayland is bridge and self._workspace_provider() == provider
                    and self.out.tree_seq == menu_id and self._workspace_target() == target
                    and result == (False, True)):
                win = bridge.focused_window()
                if win.activated or self._window_state_rev == rev:
                    evidence = (provider, self._window_state_rev, target)
                    ok = bool(self.handle_command(request, retained_evidence=evidence))
        except Exception as exc:
            self.log('workspace dispatch error: %s' % exc)
        self._report_command(request, ok)
        return False

    def _report_command(self, request, ok):
        request_id = request.get('requestId')
        if request_id is not None:
            self.out.line({
                'type': 'command-result',
                'id': str(request_id),
                'label': str(request.get('label') or 'Menu action'),
                'ok': ok,
            })
        return False

    def handle_command(self, request, retained_evidence=None):
        cmd = request.get('cmd')
        is_window_scoped = (cmd == 'window' and request.get('action') != 'unminimize_all')
        is_session_fallback = (
            cmd == 'activate' and self.source_name == 'fallback' and
            str(request.get('key', '')).startswith('Session  »  '))
        if (cmd == 'activate' and not is_session_fallback) or is_window_scoped:
            wid = request.get('windowId')
            if (type(wid) is not int or self.wayland is None or
                    not self.wayland.has_toplevels() or
                    self.wayland.focused_wid != wid or
                    self.wayland.focused_window() is None):
                return False
            # A retained handle is not proof of focus or workspace membership.
            # Never dispatch using occupancy from a previous revision or an
            # unrelated window. An expired snapshot can be refreshed on demand;
            # the user may retry once evidence is available.
            win = self.wayland.focused_window()
            if win.minimized:
                return False
            if not win.activated:
                target = self._workspace_target()
                if (target is None or retained_evidence != (
                        self._workspace_provider(), getattr(self, '_window_state_rev', 0), target)):
                    return False
            elif retained_evidence is None and not self._window_target_verified():
                return False
        if cmd == 'activate':
            revision = request.get('menuId')
            if type(revision) is not int or revision != self.out.tree_seq:
                return False
            key = request.get('key', '')
            if self.source_name == 'fallback' and key in (
                    'Session  »  Suspend', 'Session  »  Restart', 'Session  »  Shut Down'):
                if request.get('confirmed') is not True:
                    return False
            return self.activate(key,
                                 request.get('requestId'),
                                 request.get('label'))
        elif cmd == 'config':
            for key in ('shortcutMenus', 'fallbackMenus'):
                if key in request:
                    self.config[key] = bool(request[key])
            self._save_config()
            self.resolve()
            return True
        elif cmd == 'refresh':
            self.emit_current()
            return True
        elif cmd == 'reloadShortcuts':
            self.store.reload()
            self.resolve()
            return True
        elif cmd == 'window':
            # Direct bar controls bind to the rendered menu revision as well
            # as the focused window; retain compatibility with popup requests.
            if 'menuId' in request and (type(request['menuId']) is not int or
                                       request['menuId'] != self.out.tree_seq):
                return False
            return bool(self.wayland and self.wayland.window_action(
                    request.get('action', '')))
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

    def resolve(self):
        app_id, title = (None, None)
        toplevels_available = False
        if self.wayland:
            toplevels_available = self.wayland.has_toplevels()
            app_id, title = self.wayland.focused_summary()

        match = self.registrar.match(app_id, title, toplevels_available) \
                if self.registrar else None
        if match is None and self.registrar and app_id:
            match = self.registrar.discover_unregistered(app_id)

        source = None
        reader = None

        if match:
            sender, path = match
            reader = DbusMenuReader(self.session, sender, path,
                                    on_changed=self._reader_changed)
            source = 'dbusmenu'
        else:
            probed = self.gtk_probe.discover(app_id) if app_id else None
            if probed:
                reader = GtkMenuReader(
                        self.session, probed['bus_name'], probed['app_path'],
                        probed['win_path'], probed['menubar_path'],
                        probed['appmenu_path'],
                        on_changed=self._reader_changed)
                source = 'gtk'

        if self.reader is not None and self.reader is not reader:
            try:
                self.reader.stop()
            except Exception:
                pass
        self.reader = reader
        self.source_name = source or 'none'
        self.app_id = app_id
        self.app_title = title
        self.app_name = self._display_app_name(app_id)
        self.shortcut_actions = {}
        self.last_tree = []

        if reader is not None:
            try:
                reader.start()
                reader.refresh()
                if not reader.empty():
                    self.last_tree = self.tree_payload(reader)
                    self.emit_current()
                    return False
                # menu source exists but exports nothing yet; give it a
                # short grace period before falling through
                GLib.timeout_add(1200, self._late_check, reader, source)
                return False
            except Exception:
                self.log('reader failed for %s' % app_id)
                try:
                    reader.stop()
                except Exception:
                    pass
                if self.reader is reader:
                    self.reader = None
                self.source_name = 'none'

        if app_id:
            if self.config['shortcutMenus']:
                mapping = self.store.match(self._shortcut_identifiers())
                if mapping and mapping.get('blank'):
                    self.emit_current()
                    return False
                if mapping:
                    tree, actions = self.store.build_tree(mapping)
                    if tree:
                        self.source_name = 'shortcut'
                        self.last_tree = tree
                        self.shortcut_actions = actions
                        self.emit_current()
                        return False
            if self.config['fallbackMenus']:
                tree, actions = self.fallback.build_tree()
                if tree:
                    self.source_name = 'fallback'
                    self.last_tree = tree
                    self.fallback.actions = actions
                    self.emit_current()
                    return False

        self.emit_current()
        return False

    def _late_check(self, reader, source):
        if self.reader is not reader:
            return False
        if reader.empty():
            self.resolve_fallthrough()
        else:
            self.last_tree = self.tree_payload(reader)
            self.emit_current()
        return False

    def resolve_fallthrough(self):
        """The live reader produced nothing; replace it with lower sources."""
        self.app_id, self.app_title = (None, None)
        if self.wayland:
            self.app_id, self.app_title = self.wayland.focused_summary()
        self.app_name = self._display_app_name(self.app_id)
        app_id = self.app_id
        if self.reader is not None:
            try:
                self.reader.stop()
            except Exception:
                pass
            self.reader = None
        if app_id and self.config['shortcutMenus']:
            mapping = self.store.match(self._shortcut_identifiers())
            if mapping and not mapping.get('blank'):
                tree, actions = self.store.build_tree(mapping)
                if tree:
                    self.source_name = 'shortcut'
                    self.last_tree = tree
                    self.shortcut_actions = actions
                    self.emit_current()
                    return False
        if self.config['fallbackMenus']:
            tree, actions = self.fallback.build_tree()
            if tree:
                self.source_name = 'fallback'
                self.last_tree = tree
                self.fallback.actions = actions
                self.emit_current()
                return False
        self.source_name = 'none'
        self.last_tree = []
        self.emit_current()
        return False

    def _shortcut_identifiers(self):
        identifiers = [self.app_id, self.app_title]
        if self.app_id and '.' in self.app_id:
            identifiers.append(self.app_id.rsplit('.', 1)[-1])
        return identifiers

    def _reader_changed(self):
        GLib.idle_add(self._reader_changed_idle)

    def _reader_changed_idle(self):
        if self.reader is not None and not self.reader.empty():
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

    def activate(self, key, request_id=None, label=None):
        key = str(key)
        source = self.source_name

        def report_async_failure(reason):
            if request_id is None:
                return
            self.out.line({
                'type': 'command-result',
                'id': str(request_id),
                'label': str(label or 'Menu action'),
                'ok': False,
                'error': str(reason),
            })

        on_failure = report_async_failure if request_id is not None else None
        if source == 'dbusmenu' or source == 'gtk':
            if self.reader is None or not self.reader.activate(key):
                return False
            GLib.timeout_add(RESEND_AFTER_ACTIVATE_MS,
                             self._reemit_after_activate)
            return True
        elif source == 'shortcut':
            entry = self.shortcut_actions.get(key)
            if not entry:
                return False
            accel = entry.get('accel') or ''
            action = entry.get('action') or ''
            if action and self.app_id and '.' in self.app_id:
                # Activate the application's own action bus after the popup
                # gives focus back to its window; the keyer tries the mapped
                # accelerator if the action bus refuses the request.
                app_path = '/' + self.app_id.replace('.', '/')
                return bool(self.keyer.activate_action(
                        self.app_id, app_path, action,
                        target=entry.get('target'),
                        fallback_accel=accel, delay_ms=250,
                        on_failure=on_failure))
            if accel:
                return bool(self.keyer.send(accel, delay_ms=250,
                                            on_failure=on_failure))
            return False
        elif source == 'fallback':
            action = self.fallback.actions.get(key) if self.fallback else None
            if not action:
                return False
            kind, name = action
            ok = self.fallback.execute(kind, name)
            if ok:
                GLib.timeout_add(RESEND_AFTER_ACTIVATE_MS,
                                 self._reemit_after_activate)
            return bool(ok)
        return False

    def _reemit_after_activate(self):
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
        window_id = self.wayland.focused_wid if self.wayland else None
        self.out.emit_menu(app, title, source, self.last_tree,
                           self.app_name or '', window_id)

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
        self._cancel_desktop_retry()
        self._cancel_ambiguous_workspace_refresh()
        if self._window_state_id:
            GLib.source_remove(self._window_state_id)
            self._window_state_id = 0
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
        # a newer daemon may own the pid file by now; only remove our own
        pid_path = os.path.join(self.data_dir, 'daemon.pid')
        try:
            with open(pid_path) as handle:
                if handle.read().strip() == str(os.getpid()):
                    os.unlink(pid_path)
        except OSError:
            pass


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

    daemon = GlobalMenuDaemon(args.data, args.shortcuts, args.verbose)
    if not daemon.setup():
        return 1

    # pid file so the plugin can stop us on exit
    try:
        os.makedirs(args.data, exist_ok=True)
        with open(os.path.join(args.data, 'daemon.pid'), 'w') as handle:
            handle.write(str(os.getpid()))
    except OSError:
        pass

    daemon.run()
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
    raw_str = str(raw or '')
    out = re.sub(r'<([^<>]*)>', lambda m: m.group(1) + '+', raw_str)
    if raw_str.endswith('>') and out.endswith('+'):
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
