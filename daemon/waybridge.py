#!/usr/bin/env python3
"""
waybridge.py - compositor-agnostic window tracking for the Noctalia
global-menu plugin.

Implements a minimal Wayland client for the
zwlr_foreign_toplevel_management_unstable_v1 protocol by hand over the
session Wayland socket where advertised. Optional compositor adapters
supplement workspace occupancy and process-identity proof. The generic
transport itself does not require them.

Wire protocol notes:
  * every message: u32 object id, u32 (size u16 | opcode u16), args
  * string: u32 len (incl. NUL) + bytes + NUL, padded to 4
  * array:  u32 len + raw bytes, padded to 4
  * object ids chosen by the client live in [2, 0xfeffffff]; ids chosen
    by the server are >= 0xff000000
"""

import json
import os
import shutil
import socket
import struct
import subprocess
import threading
import time

MAX_IPC_BYTES = 4 * 1024 * 1024
IPC_TIMEOUT_SEC = 2.0

# Umbriel ignores foreign-toplevel maximize/fullscreen requests (it only
# handles activate, close and minimize), so on Umbriel those two go through
# its own IPC. Its window actions target the workspace's remembered focus
# while a layer surface such as our popup holds the keyboard.
UMBRIEL_GEOMETRY_ACTIONS = {
    'maximize': 'window-toggle-maximize',
    'fullscreen': 'window-toggle-fullscreen',
}


def _target_result(empty, all_windows, visible_windows, target, identity):
    """Return occupancy and uniquely matched target membership, if requested.

    Titles and app IDs are only usable together and must match exactly across
    both protocol views. Ambiguous/missing identity is never authorization.
    """
    if target is None or empty is None:
        return empty
    if not all(isinstance(value, str) and value for value in target):
        return empty, False
    matches = [row for row in all_windows if identity(row) == target]
    return empty, len(matches) == 1 and any(row is matches[0] for row in visible_windows)


def umbriel_desktop(windows, workspaces, target=None):
    """True when the focused workspace shows no window.

    Umbriel knows workspaces, which the foreign-toplevel protocol does not:
    a shell panel taking keyboard focus deactivates the app window without
    leaving its workspace, so "nothing activated" is no proof of an empty
    desktop there. Minimized and scratchpad windows do not count; pinned
    windows count on their output.
    """
    if (not isinstance(windows, list) or not isinstance(workspaces, list) or
            not all(isinstance(row, dict) for row in windows + workspaces)):
        return None
    focused_rows = [w for w in workspaces if w.get('focused') is True]
    focused = focused_rows[0] if len(focused_rows) == 1 else None
    if focused is None:
        return None
    visible = [win for win in windows
               if not win.get('minimized') and not win.get('scratchpad')
               and (win.get('workspace') == focused.get('id') or (
                   win.get('pinned') and win.get('output') == focused.get('output')))]
    return _target_result(not visible, windows, visible, target,
                          lambda row: (row.get('app_id'), row.get('title')))


def _remaining(deadline, label):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError('%s ipc deadline exceeded' % label)
    return left


def query_umbriel_desktop(target=None):
    """umbriel_desktop() from the live IPC; None when it cannot answer.
    Uses one shared end-to-end deadline across both subprocess queries."""
    deadline = time.monotonic() + IPC_TIMEOUT_SEC
    try:
        found = []
        for what in ('windows', 'workspaces'):
            out = subprocess.run(['umbriel', what, '--json'], capture_output=True,
                                 timeout=_remaining(deadline, 'umbriel'),
                                 check=True).stdout
            data = json.loads(out)
            found.append(data.get('data', data) if isinstance(data, dict) else data)
        return umbriel_desktop(*found, target=target)
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return None


def niri_desktop(windows, workspaces, target=None):
    """True when Niri's focused workspace shows no window.

    Layer-shell overlays such as Noctalia's launcher clear toplevel activation
    without leaving the workspace, so "nothing activated" must not switch the
    bar to Finder or disable /hud while a window is still on that workspace.
    """
    if (not isinstance(windows, list) or not isinstance(workspaces, list) or
            not all(isinstance(row, dict) for row in windows + workspaces)):
        return None
    focused_rows = [w for w in workspaces if w.get('is_focused') is True]
    focused = focused_rows[0] if len(focused_rows) == 1 else None
    if focused is None:
        return None
    ws_id = focused.get('id')
    visible = [win for win in windows if win.get('workspace_id') == ws_id]
    return _target_result(not visible, windows, visible, target,
                          lambda row: (row.get('app_id'), row.get('title')))


def _niri_ipc(path, request, deadline=None):
    if deadline is None:
        deadline = time.monotonic() + IPC_TIMEOUT_SEC
    buf = bytearray()

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(_remaining(deadline, 'niri'))
        sock.connect(path)
        sock.settimeout(_remaining(deadline, 'niri'))
        sock.sendall(json.dumps(request).encode('utf-8') + b'\n')
        while b'\n' not in buf:
            if len(buf) >= MAX_IPC_BYTES:
                raise ValueError('niri ipc response too large')
            sock.settimeout(_remaining(deadline, 'niri'))
            chunk = sock.recv(min(65536, MAX_IPC_BYTES - len(buf)))
            if not chunk:
                break
            buf.extend(chunk)
    raw = bytes(buf).split(b'\n', 1)[0]
    if not raw:
        return None
    reply = json.loads(raw)
    if not isinstance(reply, dict) or 'Ok' not in reply:
        return None
    ok = reply['Ok']
    if isinstance(ok, dict) and request in ok:
        return ok[request]
    return ok


def query_niri_desktop(target=None):
    """niri_desktop() using one shared end-to-end deadline; None when unavailable."""
    path = os.environ.get('NIRI_SOCKET')
    if not path:
        return None
    deadline = time.monotonic() + IPC_TIMEOUT_SEC
    try:
        windows = _niri_ipc(path, 'Windows', deadline=deadline)
        workspaces = _niri_ipc(path, 'Workspaces', deadline=deadline)
        return niri_desktop(windows, workspaces, target=target)
    except (OSError, ValueError, TypeError):
        return None


def _node_children(node):
    nodes = node.get('nodes')
    floating = node.get('floating_nodes')
    out = []
    if isinstance(nodes, list):
        out.extend(nodes)
    if isinstance(floating, list):
        out.extend(floating)
    return out


def sway_desktop(tree, target=None):
    """True when Sway/i3's focused workspace has no tiled or floating windows."""
    if not isinstance(tree, dict):
        return None
    focused_ws = []

    def _node_has_focus(node):
        if not isinstance(node, dict):
            return False
        if node.get('focused') is True:
            return True
        return any(_node_has_focus(c) for c in _node_children(node))

    def walk(node):
        if not isinstance(node, dict):
            return
        if node.get('type') == 'workspace':
            if node.get('focused') is True or any(_node_has_focus(c) for c in _node_children(node)):
                focused_ws.append(node)
            return
        for child in _node_children(node):
            walk(child)

    walk(tree)
    if len(focused_ws) != 1:
        return None
    empty = not _node_children(focused_ws[0])
    if target is None:
        return empty

    def leaves(node):
        if not isinstance(node, dict):
            return []
        children = _node_children(node)
        if children:
            return [leaf for child in children for leaf in leaves(child)]
        return [node] if node.get('type') in ('con', 'floating_con') else []

    return _target_result(empty, leaves(tree), leaves(focused_ws[0]), target,
                          lambda row: (row.get('app_id'), row.get('name')))


def hyprland_desktop(active_ws, clients, target=None):
    """True when Hyprland's active workspace has no mapped, unhidden clients."""
    if not isinstance(active_ws, dict) or not isinstance(active_ws.get('id'), int):
        return None
    if not isinstance(clients, list) or not all(isinstance(c, dict) for c in clients):
        return None
    ws_id = active_ws['id']
    monitor_id = active_ws.get('monitorID')
    visible = []
    for client in clients:
        if client.get('mapped', True) is False or client.get('hidden', False) is True:
            continue
        if client.get('pinned') is True and monitor_id is not None and client.get('monitor') == monitor_id:
            visible.append(client)
            continue
        ws = client.get('workspace')
        if isinstance(ws, dict) and ws.get('id') == ws_id:
            visible.append(client)
    return _target_result(not visible, clients, visible, target,
                          lambda row: (row.get('class'), row.get('title')))


def _sway_ipc(path, msg_type, deadline=None):
    if deadline is None:
        deadline = time.monotonic() + IPC_TIMEOUT_SEC
    header = b'i3-ipc' + struct.pack('<II', 0, msg_type)

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(_remaining(deadline, 'sway'))
        sock.connect(path)
        sock.settimeout(_remaining(deadline, 'sway'))
        sock.sendall(header)
        resp_hdr = bytearray()
        while len(resp_hdr) < 14:
            sock.settimeout(_remaining(deadline, 'sway'))
            chunk = sock.recv(14 - len(resp_hdr))
            if not chunk:
                return None
            resp_hdr.extend(chunk)
        if not bytes(resp_hdr).startswith(b'i3-ipc'):
            return None
        length = struct.unpack_from('<I', resp_hdr, 6)[0]
        if length > MAX_IPC_BYTES:
            raise ValueError('sway ipc response too large')
        body = bytearray()
        while len(body) < length:
            sock.settimeout(_remaining(deadline, 'sway'))
            chunk = sock.recv(min(65536, length - len(body)))
            if not chunk:
                return None
            body.extend(chunk)
    return json.loads(bytes(body))


def query_sway_desktop(target=None):
    """sway_desktop() from Sway/i3's direct Unix socket IPC; None when unavailable."""
    path = os.environ.get('SWAYSOCK')
    if not path:
        return None
    try:
        return sway_desktop(_sway_ipc(path, 4, deadline=time.monotonic() + IPC_TIMEOUT_SEC), target=target)
    except (OSError, ValueError, TypeError, struct.error):
        return None


def _hyprland_ipc(path, request, deadline=None):
    if deadline is None:
        deadline = time.monotonic() + IPC_TIMEOUT_SEC
    buf = bytearray()

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(_remaining(deadline, 'hyprland'))
        sock.connect(path)
        sock.settimeout(_remaining(deadline, 'hyprland'))
        sock.sendall(request.encode('utf-8'))
        while True:
            if len(buf) >= MAX_IPC_BYTES:
                raise ValueError('hyprland ipc response too large')
            sock.settimeout(_remaining(deadline, 'hyprland'))
            chunk = sock.recv(min(65536, MAX_IPC_BYTES - len(buf)))
            if not chunk:
                break
            buf.extend(chunk)
    if not buf:
        return None
    return json.loads(bytes(buf))


def query_hyprland_desktop(target=None):
    """hyprland_desktop() using one shared end-to-end deadline; None when unavailable."""
    sig = os.environ.get('HYPRLAND_INSTANCE_SIGNATURE')
    if not sig:
        return None
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    candidates = []
    if runtime:
        candidates.append(os.path.join(runtime, 'hypr', sig, '.socket.sock'))
    candidates.append(os.path.join('/tmp', 'hypr', sig, '.socket.sock'))
    path = next((p for p in candidates if os.path.exists(p)), None)
    if not path:
        return None
    deadline = time.monotonic() + IPC_TIMEOUT_SEC
    try:
        active_ws = _hyprland_ipc(path, 'j/activeworkspace', deadline=deadline)
        clients = _hyprland_ipc(path, 'j/clients', deadline=deadline)
        return hyprland_desktop(active_ws, clients, target=target)
    except (OSError, ValueError, TypeError):
        return None


def is_umbriel():
    desktops = os.environ.get('XDG_CURRENT_DESKTOP', '').lower().split(':')
    return 'umbriel' in desktops and shutil.which('umbriel') is not None


def detect_workspace_provider(exists=os.path.exists):
    """Return the single active optional workspace adapter, or None.

    Global Menu never requires a compositor-specific adapter. When no adapter
    is available — or when two live adapter sockets conflict without an
    explicit GLOBAL_MENU_FOCUS_PROVIDER override — callers fall back to
    universal Wayland protocol capabilities and explicit state reporting.
    """
    requested = os.environ.get('GLOBAL_MENU_FOCUS_PROVIDER')
    if requested:
        if requested in WORKSPACE_PROVIDERS:
            return requested
        return None
    live = []
    niri = os.environ.get('NIRI_SOCKET')
    if niri and exists(niri):
        live.append('niri')
    sway = os.environ.get('SWAYSOCK')
    if sway and exists(sway):
        live.append('sway')
    sig = os.environ.get('HYPRLAND_INSTANCE_SIGNATURE')
    if sig:
        runtime = os.environ.get('XDG_RUNTIME_DIR')
        paths = ([os.path.join(runtime, 'hypr', sig, '.socket.sock')] if runtime else []) + [
            os.path.join('/tmp', 'hypr', sig, '.socket.sock')
        ]
        if any(exists(p) for p in paths):
            live.append('hyprland')
    if is_umbriel():
        live.append('umbriel')
    # Never mix workspace state from conflicting live compositor sockets.
    if len(live) != 1:
        return None
    return live[0]


# Common optional-adapter contract: each returns True (empty workspace),
# False (occupied workspace), or None (unknown/unavailable).
WORKSPACE_PROVIDERS = {
    'niri': query_niri_desktop,
    'sway': query_sway_desktop,
    'hyprland': query_hyprland_desktop,
    'umbriel': query_umbriel_desktop,
}


def query_workspace_desktop(provider, target=None):
    """Query occupancy and optionally target membership via an optional adapter."""
    fn = WORKSPACE_PROVIDERS.get(provider)
    if fn is None:
        return None
    return fn(target=target)


EXT_WORKSPACE_IFACE = 'ext_workspace_manager_v1'
EXT_TOPLEVEL_LIST_IFACE = 'ext_foreign_toplevel_list_v1'
MANAGER_IFACE = 'zwlr_foreign_toplevel_manager_v1'

# zwlr_foreign_toplevel_manager_v1 events
MGR_TOPLEVEL = 0
MGR_FINISHED = 1

# zwlr_foreign_toplevel_handle_v1 events
H_TITLE = 0
H_APP_ID = 1
H_OUTPUT_ENTER = 2
H_OUTPUT_LEAVE = 3
H_STATE = 4
H_DONE = 5
H_CLOSED = 6

# zwlr_foreign_toplevel_handle_v1 requests
REQ_SET_MAXIMIZED = 0
REQ_UNSET_MAXIMIZED = 1
REQ_SET_MINIMIZED = 2
REQ_UNSET_MINIMIZED = 3
REQ_ACTIVATE = 4
REQ_CLOSE = 5
REQ_SET_FULLSCREEN = 8
REQ_UNSET_FULLSCREEN = 9

# state enum values
STATE_MAXIMIZED = 0
STATE_MINIMIZED = 1
STATE_ACTIVATED = 2
STATE_FULLSCREEN = 3

# event argument signatures (after the 8-byte header).
# o = object, n = new id, s = string, u = uint, a = array, f = fixed, i = int
MGR_EVENTS = {MGR_TOPLEVEL: 'n', MGR_FINISHED: ''}
HANDLE_EVENTS = {
    H_TITLE: 's', H_APP_ID: 's', H_OUTPUT_ENTER: 'o', H_OUTPUT_LEAVE: 'o',
    H_STATE: 'a', H_DONE: '', H_CLOSED: '',
}


def socket_path():
    display = os.environ.get('WAYLAND_DISPLAY', 'wayland-0')
    if display.startswith('/'):
        return display
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if not runtime:
        return None
    return os.path.join(runtime, display)


class WaylandError(Exception):
    pass


class Toplevel(object):
    __slots__ = ('wid', 'app_id', 'title', 'maximized', 'minimized',
                 'fullscreen', 'activated')

    def __init__(self, wid):
        self.wid = wid
        self.app_id = ''
        self.title = ''
        self.maximized = False
        self.minimized = False
        self.fullscreen = False
        self.activated = False

    def summary(self):
        return {
            'app_id': self.app_id,
            'title': self.title,
            'maximized': self.maximized,
            'minimized': self.minimized,
        }


class WaylandBridge(object):
    """Tracks toplevels and the focused window over wlr-foreign-toplevel.

    Events are marshalled onto the GLib main loop with a self-pipe so the
    reader thread never touches shared state directly.
    """

    def __init__(self, on_focus=None, on_update=None, log=None, on_disconnect=None):
        self.on_focus = on_focus          # cb(app_id, title)
        self.on_update = on_update        # cb() any toplevel list change
        self.on_disconnect = on_disconnect  # cb() compositor socket died
        self._log = log or (lambda msg: None)

        self._sock = None
        self._lock = threading.Lock()
        self._next_id = 2
        self._running = False
        self._thread = None

        self.toplevels = {}          # object id -> Toplevel
        self.focused_wid = None
        self.manager_id = None
        self.manager_version = 0
        self.protocols = {}          # advertised Wayland protocol -> max version
        self.workspace_provider = detect_workspace_provider()
        self.umbriel = is_umbriel()

        self._rfd, self._wfd = os.pipe()
        # drain() is called from the GLib main loop and must never block:
        # a blocking read here would stall heartbeats and SIGTERM handling.
        os.set_blocking(self._rfd, False)
        os.set_blocking(self._wfd, False)
        self._queue = []
        self._queue_lock = threading.Lock()

    # ------------------------------------------------------------------ pipe

    def get_watch_fd(self):
        """File descriptor that becomes readable when events are pending."""
        return self._rfd

    def drain(self):
        """Called from the GLib loop when the watch fd is readable."""
        try:
            while True:
                if not os.read(self._rfd, 4096):
                    break
        except (BlockingIOError, InterruptedError):
            pass
        except OSError:
            pass

        with self._queue_lock:
            events, self._queue = self._queue, []

        focus_changed = False
        changed = False
        disconnected = False
        for kind, payload in events:
            if kind == 'focus':
                focus_changed = True
            elif kind == 'update':
                changed = True
            elif kind == 'lost':
                # compositor socket died: immediately drop unsafe targets
                # and stale advertised capabilities
                disconnected = True
                self.protocols.clear()
                self.manager_id = None
                self.manager_version = 0
                self.toplevels.clear()
                changed = True
                if self.focused_wid is not None:
                    self.focused_wid = None
                    focus_changed = True
        if disconnected and self.on_disconnect:
            self.on_disconnect()
        if focus_changed and self.on_focus:
            self.on_focus(*self.focused_summary())
        if changed and self.on_update:
            self.on_update()

    def focused_summary(self):
        win = self.toplevels.get(self.focused_wid)
        if win is None:
            return None, None
        return win.app_id, win.title

    def focused_window(self):
        return self.toplevels.get(self.focused_wid)

    # ----------------------------------------------------------------- start

    def start(self):
        if self._running:
            return True
        path = socket_path()
        if not path or not os.path.exists(path):
            self._log('wayland socket not found (%s)' % path)
            return False
        try:
            self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._sock.connect(path)
            # bind the manager before returning so callers know whether
            # toplevel tracking is actually available (and startup cannot
            # race the first resolve)
            self._handshake()
        except (OSError, WaylandError, ValueError, struct.error) as exc:
            self._log('wayland setup failed: %s' % exc)
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
            return False

        self._running = True
        self._thread = threading.Thread(target=self._run, name='wayland-bridge')
        self._thread.daemon = True
        self._thread.start()
        return True

    def stop(self):
        self._running = False
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._sock.close()
        if self._thread is not None:
            self._thread.join()
            self._thread = None
        self._sock = None
        if self._rfd is not None:
            os.close(self._rfd)
            os.close(self._wfd)
            self._rfd = self._wfd = None

    # ------------------------------------------------------------------ wire

    def _alloc_id(self):
        with self._lock:
            wid = self._next_id
            self._next_id += 1
            if self._next_id > 0xfeffffff:
                self._next_id = 2
        return wid

    def _send(self, obj_id, opcode, payload=b''):
        header = struct.pack('<II', obj_id, (len(payload) + 8) << 16 | opcode)
        with self._lock:
            try:
                self._sock.sendall(header + payload)
                return True
            except (OSError, AttributeError):
                self._log('wayland send failed')
                return False

    @staticmethod
    def _pack_string(text):
        raw = text.encode('utf-8') + b'\x00'
        pad = (-len(raw)) % 4
        return struct.pack('<I', len(raw)) + raw + b'\x00' * pad

    @staticmethod
    def _pack_uint(value):
        return struct.pack('<I', value)

    # ------------------------------------------------------ reader thread

    def _run(self):
        try:
            self._read_loop()
        except (OSError, ValueError, struct.error) as exc:
            self._log('wayland socket error: %s' % exc)
        finally:
            self.toplevels.clear()
            self.manager_id = None
            self._enqueue('lost', None)

    def _handshake(self):
        registry = self._alloc_id()
        self._send(1, 1, self._pack_uint(registry))            # get_registry
        callback = self._alloc_id()
        self._send(1, 0, self._pack_uint(callback))            # sync

        # block until the sync callback fires; collect globals meanwhile
        buf = b''
        deadline = 5.0
        import time
        start = time.time()
        # a blocking recv with no events would otherwise never reach the
        # deadline; a timeout lets us fail cleanly on compositors without
        # the protocol
        self._sock.settimeout(deadline)
        try:
            while time.time() - start < deadline:
                try:
                    chunk = self._sock.recv(65536)
                except socket.timeout:
                    break
                if not chunk:
                    raise WaylandError('connection closed during handshake')
                buf += chunk
                messages, buf = self._split_messages(buf)
                for obj_id, opcode, payload in messages:
                    if obj_id == 1 and opcode == 1:               # delete_id
                        continue
                    if obj_id == 1 and opcode == 0:               # display error
                        raise WaylandError('display error during handshake')
                    if obj_id == 2 and opcode == 0:               # registry.global
                        self._on_global(payload)
                    elif obj_id == callback and opcode == 0:      # callback.done
                        if self.manager_id is not None:
                            return
        finally:
            self._sock.settimeout(None)
        raise WaylandError('no foreign toplevel manager advertised')

    @staticmethod
    def _split_messages(buf):
        messages = []
        while len(buf) >= 8:
            obj_id, word = struct.unpack_from('<II', buf, 0)
            size = word >> 16
            opcode = word & 0xffff
            if size < 8 or len(buf) < size:
                break
            messages.append((obj_id, opcode, buf[8:size]))
            buf = buf[size:]
        return messages, buf

    def _on_global(self, payload):
        # wl_registry.global(name: uint, interface: string, version: uint)
        name, interface, version = self._parse_args('usu', payload)
        if interface in (MANAGER_IFACE, EXT_WORKSPACE_IFACE, EXT_TOPLEVEL_LIST_IFACE):
            prev = self.protocols.get(interface, 0)
            if version > prev:
                self.protocols[interface] = version
        if interface != MANAGER_IFACE:
            return
        self.manager_version = min(version, 2)
        wid = self._alloc_id()
        self.manager_id = wid
        payload = (self._pack_uint(name) + self._pack_string(MANAGER_IFACE) +
                   self._pack_uint(self.manager_version) + self._pack_uint(wid))
        self._send(2, 0, payload)                             # registry.bind
        self._log('bound %s v%d' % (MANAGER_IFACE, self.manager_version))

    def capabilities(self):
        """Explicit protocol-first capability report for the active session."""
        protos = getattr(self, 'protocols', {})
        return {
            'toplevels': self.has_toplevels(),
            'fullscreen': self.has_toplevels() and self.manager_version >= 2,
            'extWorkspace': EXT_WORKSPACE_IFACE in protos,
            'extToplevelList': EXT_TOPLEVEL_LIST_IFACE in protos,
            'protocols': dict(protos),
            'workspaceAdapter': getattr(self, 'workspace_provider', None),
        }

    def _read_loop(self):
        buf = b''
        while self._running:
            try:
                chunk = self._sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            messages, buf = self._split_messages(buf)
            for obj_id, opcode, payload in messages:
                self._dispatch(obj_id, opcode, payload)
        self._log('wayland reader stopped')

    def _dispatch(self, obj_id, opcode, payload):
        if obj_id == 1:
            # wl_display: 0 = error, 1 = delete_id (safe to ignore ids)
            return
        if obj_id == self.manager_id:
            if opcode == MGR_TOPLEVEL:
                new_id = struct.unpack_from('<I', payload, 0)[0]
                self.toplevels[new_id] = Toplevel(new_id)
                self._enqueue('update', None)
            return
        win = self.toplevels.get(obj_id)
        if win is None:
            return
        if opcode == H_TITLE:
            win.title = self._parse_args('s', payload)[0]
        elif opcode == H_APP_ID:
            win.app_id = self._parse_args('s', payload)[0]
            self._maybe_focus(win)
        elif opcode == H_STATE:
            states = self._parse_args('a', payload)[0]
            values = struct.unpack('<%dI' % (len(states) // 4), states) if states else ()
            win.maximized = STATE_MAXIMIZED in values
            win.minimized = STATE_MINIMIZED in values
            win.fullscreen = STATE_FULLSCREEN in values
            was = win.activated
            win.activated = STATE_ACTIVATED in values
            if win.activated != was:
                self._maybe_focus(win)
        elif opcode == H_DONE:
            self._enqueue('update', None)
        elif opcode == H_CLOSED:
            self._enqueue('update', None)
            if self.focused_wid == obj_id:
                self.focused_wid = None
                self._enqueue('focus', None)
            self.toplevels.pop(obj_id, None)

    def _maybe_focus(self, win):
        # Only follow activation. Opening the plugin's own popup takes
        # keyboard focus away from the app, so clearing focus on
        # deactivation would hide the menus while the user is using them.
        if win.activated and self.focused_wid != win.wid:
            self.focused_wid = win.wid
            self._enqueue('focus', None)

    # ------------------------------------------------------------- helpers

    @staticmethod
    def _parse_args(signature, payload):
        values = []
        offset = 0
        for kind in signature:
            if kind in 'ounfi':
                (raw,) = struct.unpack_from('<I', payload, offset)
                values.append(raw)
                offset += 4
            elif kind == 's':
                (length,) = struct.unpack_from('<I', payload, offset)
                offset += 4
                values.append(payload[offset:offset + length - 1].decode('utf-8', 'replace'))
                offset += length
                offset += (-offset) % 4
            elif kind == 'a':
                (length,) = struct.unpack_from('<I', payload, offset)
                offset += 4
                values.append(payload[offset:offset + length])
                offset += length
                offset += (-offset) % 4
        return values

    def _enqueue(self, kind, payload):
        with self._queue_lock:
            self._queue.append((kind, payload))
        try:
            os.write(self._wfd, b'\x01')
        except OSError:
            pass

    # ------------------------------------------------------ window actions

    def _focused_id(self):
        return self.focused_wid

    def window_state(self):
        """Snapshot of the focused window's live state, or None."""
        win = self.focused_window()
        if win is None:
            return None
        return {'appId': win.app_id, 'title': win.title,
                'maximized': win.maximized, 'minimized': win.minimized,
                'fullscreen': win.fullscreen}

    def any_activated(self):
        """False when no toplevel holds activation (e.g. an empty workspace)."""
        return any(t.activated for t in self.toplevels.values())

    def window_action(self, action, expected=None, *, pinned=None):
        if expected is not None:
            win = self.focused_window()
            if (action not in ('maximize', 'minimize') or win is not expected
                    or not win.activated or self.toplevels.get(win.wid) is not win):
                return False
            # Preserve Phase 6's pinned reversible action path.
            opcode = (REQ_SET_MINIMIZED if action == 'minimize' else
                      REQ_UNSET_MAXIMIZED if win.maximized else REQ_SET_MAXIMIZED)
            return bool(self._send(win.wid, opcode))
        if action == 'unminimize_all':
            # "Bring All to Front": needs no focused window (an empty desktop
            # has none); every compositor speaking the protocol restores them
            restored = False
            for other_id, other in list(self.toplevels.items()):
                if other.minimized:
                    restored = bool(self._send(other_id, REQ_UNSET_MINIMIZED)) or restored
            return restored
        win = self.focused_window()
        if win is None or (pinned is not None and
                           (win is not pinned or not win.activated)):
            return False
        wid = win.wid
        if self.umbriel:
            toggles = {
                'maximize': ['maximize'],
                'unmaximize': ['maximize'] if win.maximized else [],
                'fullscreen': ['fullscreen'],
                'unset_fullscreen': ['fullscreen'] if win.fullscreen else [],
                'restore': ((['maximize'] if win.maximized else []) +
                            (['fullscreen'] if win.fullscreen else [])),
            }.get(action)
            if toggles is not None:
                return bool(toggles) and all(
                    self._umbriel_msg(UMBRIEL_GEOMETRY_ACTIONS[toggle])
                    for toggle in toggles)
        if action == 'minimize':
            self._send(wid, REQ_SET_MINIMIZED)
        elif action == 'unminimize':
            self._send(wid, REQ_UNSET_MINIMIZED)
        elif action == 'maximize':
            self._send(wid, REQ_UNSET_MAXIMIZED if win.maximized else REQ_SET_MAXIMIZED)
        elif action == 'unmaximize':
            self._send(wid, REQ_UNSET_MAXIMIZED)
        elif action == 'fullscreen':
            # fullscreen requests exist since protocol version 2; sending
            # them to a v1-only compositor would kill the connection
            if self.manager_version < 2:
                return False
            if win.fullscreen:
                self._send(wid, REQ_UNSET_FULLSCREEN)
            else:
                # null wl_output object: fullscreen on the current output
                self._send(wid, REQ_SET_FULLSCREEN, self._pack_uint(0))
        elif action == 'unset_fullscreen':
            if self.manager_version < 2:
                return False
            self._send(wid, REQ_UNSET_FULLSCREEN)
        elif action == 'restore':
            self._send(wid, REQ_UNSET_MAXIMIZED)
            if self.manager_version >= 2:
                self._send(wid, REQ_UNSET_FULLSCREEN)
        elif action == 'close':
            self._send(wid, REQ_CLOSE)
        elif action == 'quit':
            # macOS-style Quit: close every window of the focused app,
            # not just the one in front
            return self._quit_app(win.app_id)
        else:
            return False
        return True

    def _umbriel_msg(self, action):
        # fire-and-forget: this runs on the GLib loop and must not block;
        # finished children are reaped by the next Popen
        try:
            subprocess.Popen(['umbriel', 'msg', action],
                             stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return True
        except OSError as exc:
            self._log('umbriel msg %s failed: %s' % (action, exc))
            return False

    def _quit_app(self, app_id):
        if not app_id:
            return False
        closed = False
        for other_id, other in list(self.toplevels.items()):
            if other.app_id == app_id:
                closed = bool(self._send(other_id, REQ_CLOSE)) or closed
        return closed

    def has_toplevels(self):
        return self.manager_id is not None
