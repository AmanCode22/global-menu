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

import os
import socket
import struct
import subprocess
import threading
import time

from ext_toplevel_list import (
    EXT_TOPLEVEL_LIST_IFACE,
    ExtToplevelListTracker,
)
from ext_workspace import (
    EXT_WORKSPACE_MANAGER_IFACE,
    WL_OUTPUT_IFACE,
    ExtWorkspaceTracker,
    parse_wl_args,
)
from providers import (
    ActiveWindowEvidence,
    Capability,
    ConnectionHealth,
    EpochTracker,
    EvidenceSnapshot,
    EvidenceState,
    HyprlandAdapter,
    IPC_TIMEOUT_SEC,
    LifetimeTable,
    MAX_IPC_BYTES,
    NiriAdapter,
    OutputPlacementEvidence,
    ProcessIdentityEvidence,
    ProviderId,
    SwayAdapter,
    ToplevelListSnapshot,
    UmbrielAdapter,
    WindowManagementEvidence,
    WindowRecord,
    WorkspaceOccupancyEvidence,
    WorkspaceTopologySnapshot,
    hyprland_desktop,
    is_umbriel as _is_umbriel,
    niri_desktop,
    query_workspace_desktop,
    select_adapter,
    sway_desktop,
    umbriel_desktop,
)

# Umbriel ignores foreign-toplevel maximize/fullscreen requests (it only
# handles activate, close and minimize), so on Umbriel those two go through
# its own IPC. Its window actions target the workspace's remembered focus
# while a layer surface such as our popup holds the keyboard.
UMBRIEL_GEOMETRY_ACTIONS = {
    'maximize': 'window-toggle-maximize',
    'fullscreen': 'window-toggle-fullscreen',
}


def query_umbriel_desktop(target=None):
    return UmbrielAdapter().query_occupancy(target=target)


def query_niri_desktop(target=None):
    return NiriAdapter().query_occupancy(target=target)


def query_sway_desktop(target=None):
    return SwayAdapter().query_occupancy(target=target)


def query_hyprland_desktop(target=None):
    return HyprlandAdapter().query_occupancy(target=target)


def is_umbriel():
    return _is_umbriel()


def detect_workspace_provider(exists=os.path.exists):
    """Return the single active optional workspace adapter, or None.

    Delegates to providers.select_adapter() so focus proof and workspace
    occupancy share one conflict-aware provider selection path.
    """
    return select_adapter(
        capability=Capability.WORKSPACE_OCCUPANCY,
        exists=exists,
        require_exists=True,
        strict=False,
        require_present_on_override=False,
    )


# Common optional-adapter contract: each returns True (empty workspace),
# False (occupied workspace), or None (unknown/unavailable).
WORKSPACE_PROVIDERS = {
    'niri': query_niri_desktop,
    'sway': query_sway_desktop,
    'hyprland': query_hyprland_desktop,
    'umbriel': query_umbriel_desktop,
}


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
                 'fullscreen', 'activated', 'lifetime',
                 'identity_ts', 'activation_ts', 'state_ts', 'observed_ts',
                 'activation_rev', 'wm_rev')

    def __init__(self, wid, lifetime=None):
        self.wid = wid
        self.app_id = ''
        self.title = ''
        self.maximized = False
        self.minimized = False
        self.fullscreen = False
        self.activated = False
        self.lifetime = lifetime
        self.identity_ts = 0.0
        self.activation_ts = 0.0
        self.state_ts = 0.0
        self.observed_ts = 0.0
        self.activation_rev = 0
        self.wm_rev = 0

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

    def __init__(self, on_focus=None, on_update=None, log=None, on_disconnect=None,
                 on_topology=None, on_toplevel_list=None):
        self.on_focus = on_focus          # cb(app_id, title)
        self.on_update = on_update        # cb() any toplevel list change
        self.on_disconnect = on_disconnect  # cb() compositor socket died
        self.on_topology = on_topology    # cb(snapshot, delta) ext-workspace-v1 commit/loss
        self.on_toplevel_list = on_toplevel_list  # cb(snapshot, delta) ext-foreign-toplevel-list-v1
        self._log = log or (lambda msg: None)

        self._sock = None
        self._lock = threading.Lock()
        self._next_id = 2
        self._registry_id = None
        self._list_sync_id = None
        self._running = False
        self._thread = None

        self.toplevels = {}          # object id -> committed Toplevel
        self._pending = {}           # object id -> staged property dict until H_DONE
        self.focused_wid = None
        self.manager_global = None
        self.manager_id = None
        self.manager_version = 0
        self.protocols = {}          # advertised Wayland protocol -> max version
        self.workspace_provider = detect_workspace_provider()
        self.umbriel = is_umbriel()
        self._epochs = EpochTracker(initial_epoch=1)
        self._lifetimes = LifetimeTable('wlr-foreign-toplevel', epoch=self._epochs.epoch)
        self._health_state = EvidenceState.UNKNOWN
        self._health_reason = ''
        self._last_snapshot_ts = 0.0
        self._last_health_ts = 0.0
        self._last_wm_ts = 0.0
        self._initial_messages = []
        self._initial_buf = b''
        self._ext_ws = ExtWorkspaceTracker(
            lambda oid, op, payload=b'': self._send(oid, op, payload),
            self._alloc_id,
        )
        self._ext_list = ExtToplevelListTracker(
            lambda oid, op, payload=b'': self._send(oid, op, payload),
            self._alloc_id,
        )
        self._topology_snapshot = self._ext_ws.snapshot
        self._toplevel_list_snapshot = self._ext_list.snapshot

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
        topology_events = []
        list_events = []
        for kind, payload in events:
            if kind == 'focus':
                focus_changed = True
            elif kind == 'update':
                changed = True
            elif kind == 'topology':
                snap, delta = payload
                self._topology_snapshot = snap
                topology_events.append((snap, delta))
            elif kind == 'toplevel_list':
                snap, delta = payload
                self._toplevel_list_snapshot = snap
                list_events.append((snap, delta))
            elif kind == 'wlr_lost':
                # Only the wlr manager failed; do not disconnect unrelated
                # healthy ext-workspace or ext-foreign-toplevel-list managers.
                disconnected = True
                new_epoch = self._epochs.next_epoch()
                self._lifetimes.reset(new_epoch)
                self._pending.clear()
                self._health_state = EvidenceState.DISCONNECTED
                self._health_reason = str(payload or 'manager_finished')
                now_ts = time.monotonic()
                self._last_snapshot_ts = now_ts
                self._last_health_ts = now_ts
                self.protocols.pop(MANAGER_IFACE, None)
                self.manager_global = None
                self.manager_id = None
                self.manager_version = 0
                self.toplevels.clear()
                changed = True
                if self.focused_wid is not None:
                    self.focused_wid = None
                    focus_changed = True
            elif kind == 'lost':
                # compositor socket died: immediately drop ALL managers,
                # bump epochs, retire all handles, and drop stale capabilities
                disconnected = True
                new_epoch = self._epochs.next_epoch()
                self._lifetimes.reset(new_epoch)
                self._pending.clear()
                self._health_state = EvidenceState.DISCONNECTED
                self._health_reason = str(payload or 'socket_lost')
                now_ts = time.monotonic()
                self._last_snapshot_ts = now_ts
                self._last_health_ts = now_ts
                self._initial_messages.clear()
                self._initial_buf = b''
                self.protocols.clear()
                self.manager_global = None
                self.manager_id = None
                self.manager_version = 0
                self.toplevels.clear()
                ws_snap, ws_delta = self._ext_ws.disconnect(self._health_reason)
                self._topology_snapshot = ws_snap
                topology_events.append((ws_snap, ws_delta))
                tl_snap, tl_delta = self._ext_list.disconnect(self._health_reason)
                self._toplevel_list_snapshot = tl_snap
                list_events.append((tl_snap, tl_delta))
                changed = True
                if self.focused_wid is not None:
                    self.focused_wid = None
                    focus_changed = True
        if disconnected and self.on_disconnect:
            self.on_disconnect()
        if self.on_topology:
            for snap, delta in topology_events:
                self.on_topology(snap, delta)
        if self.on_toplevel_list:
            for snap, delta in list_events:
                self.on_toplevel_list(snap, delta)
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

        if self.manager_id is not None:
            self._health_state = EvidenceState.KNOWN
            self._health_reason = ''
            self._epochs.next_revision()
            now_ts = time.monotonic()
            self._last_snapshot_ts = now_ts
            self._last_health_ts = now_ts
            self._last_wm_ts = now_ts
        self._running = True
        self._thread = threading.Thread(target=self._run, name='wayland-bridge')
        self._thread.daemon = True
        self._thread.start()
        return True

    def stop(self):
        if self._running:
            try:
                self._ext_ws.stop()
            except Exception:
                pass
            try:
                self._ext_list.stop()
            except Exception:
                pass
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
        self._registry_id = registry
        self._send(1, 1, self._pack_uint(registry))            # get_registry
        callback = self._alloc_id()
        self._send(1, 0, self._pack_uint(callback))            # sync

        # block until the sync callback fires; collect globals meanwhile
        self._initial_messages = []
        self._initial_buf = b''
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
                for idx, (obj_id, opcode, payload) in enumerate(messages):
                    if obj_id == 1 and opcode == 1:               # delete_id
                        continue
                    if obj_id == 1 and opcode == 0:               # display error
                        raise WaylandError('display error during handshake')
                    if self._list_sync_id is not None and obj_id == self._list_sync_id and opcode == 0:
                        self._list_sync_id = None
                        synced = self._ext_list.mark_synced()
                        if synced is not None:
                            self._toplevel_list_snapshot = synced[0]
                            self._enqueue('topology' if False else 'toplevel_list', synced)
                        continue
                    if obj_id == self._registry_id and opcode == 0:  # registry.global
                        self._on_global(payload)
                    elif obj_id == self._registry_id and opcode == 1:  # registry.global_remove
                        self._on_global_remove(payload)
                    elif self._ext_ws.owns_object(obj_id):
                        committed = self._ext_ws.dispatch(obj_id, opcode, payload)
                        if committed is not None:
                            self._topology_snapshot = committed[0]
                            self._enqueue('topology', committed)
                    elif self._ext_list.owns_object(obj_id):
                        committed = self._ext_list.dispatch(obj_id, opcode, payload)
                        if committed is not None:
                            self._toplevel_list_snapshot = committed[0]
                            self._enqueue('toplevel_list', committed)
                    elif obj_id == callback and opcode == 0:      # callback.done
                        if (self.manager_id is not None
                                or self._ext_list.bound
                                or self._ext_ws.bound):
                            if self._ext_list.bound:
                                sync2 = self._alloc_id()
                                self._list_sync_id = sync2
                                self._send(1, 0, self._pack_uint(sync2))
                            # Preserve every message following sync and any
                            # trailing partial frame bytes for _read_loop().
                            self._initial_messages = list(messages[idx + 1:])
                            self._initial_buf = buf
                            return
                    else:
                        # Dispatch valid wlr manager/toplevel events during handshake.
                        self._dispatch(obj_id, opcode, payload)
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
            if size < 8 or size % 4 != 0:
                raise ValueError('malformed wayland message header')
            if len(buf) < size:
                break
            messages.append((obj_id, opcode, buf[8:size]))
            buf = buf[size:]
        return messages, buf

    def _bind_registry_id(self):
        return self._registry_id if self._registry_id is not None else 2

    def _on_global(self, payload):
        # wl_registry.global(name: uint, interface: string, version: uint)
        name, interface, version = self._parse_args('usu', payload)
        if interface in (MANAGER_IFACE, EXT_WORKSPACE_IFACE, EXT_TOPLEVEL_LIST_IFACE):
            prev = self.protocols.get(interface, 0)
            if version > prev:
                self.protocols[interface] = version
        reg_id = self._bind_registry_id()
        if interface == WL_OUTPUT_IFACE:
            self._ext_ws.bind_output(reg_id, name, version)
            return
        if interface == EXT_WORKSPACE_MANAGER_IFACE:
            if self._ext_ws.bind_manager(reg_id, name, version):
                self._log('bound %s v%d' % (EXT_WORKSPACE_MANAGER_IFACE, self._ext_ws.manager_version))
            return
        if interface == EXT_TOPLEVEL_LIST_IFACE:
            if self._ext_list.bind_manager(reg_id, name, version):
                self._log('bound %s v%d' % (EXT_TOPLEVEL_LIST_IFACE, self._ext_list.manager_version))
            return
        if interface != MANAGER_IFACE:
            return
        self.manager_global = name
        self.manager_version = min(version, 2)
        wid = self._alloc_id()
        self.manager_id = wid
        payload = (self._pack_uint(name) + self._pack_string(MANAGER_IFACE) +
                   self._pack_uint(self.manager_version) + self._pack_uint(wid))
        self._send(reg_id, 0, payload)                        # registry.bind
        self._log('bound %s v%d' % (MANAGER_IFACE, self.manager_version))

    def _on_global_remove(self, payload):
        (name,) = self._parse_args('u', payload)
        if self.manager_global is not None and name == self.manager_global:
            self.manager_global = None
            self.manager_id = None
            self.manager_version = 0
            self._pending.clear()
            self._enqueue('wlr_lost', 'toplevel_global_removed')
            return
        tl_result = self._ext_list.on_global_remove(name)
        if tl_result is not None:
            self.protocols.pop(EXT_TOPLEVEL_LIST_IFACE, None)
            self._enqueue('toplevel_list', tl_result)
            return
        result = self._ext_ws.on_global_remove(name)
        if result is not None:
            if result[1].disconnected:
                self.protocols.pop(EXT_WORKSPACE_IFACE, None)
            self._enqueue('topology', result)

    def _capability_set(self):
        caps = set()
        if self.has_toplevels():
            caps.update((
                Capability.WINDOW_ENUMERATION,
                Capability.ACTIVE_WINDOW,
                Capability.WINDOW_MANAGEMENT,
                Capability.CONNECTION_HEALTH,
            ))
            if self.manager_version >= 2:
                caps.add(Capability.FULLSCREEN)
        if (self._ext_list.bound
                and self._ext_list.health_state is EvidenceState.KNOWN):
            # ext-foreign-toplevel-list-v1 supplies enumeration ONLY.
            caps.update((
                Capability.WINDOW_ENUMERATION,
                Capability.TOPLEVEL_LIST,
                Capability.CONNECTION_HEALTH,
            ))
        if (self._ext_ws.bound
                and self._ext_ws.health_state is EvidenceState.KNOWN):
            # ext-workspace-v1 supplies topology and events ONLY. Never
            # advertise WORKSPACE_OCCUPANCY or OUTPUT_PLACEMENT from it.
            caps.update((
                Capability.WORKSPACE_TOPOLOGY,
                Capability.WORKSPACE_EVENTS,
                Capability.CONNECTION_HEALTH,
            ))
        return frozenset(caps)

    def _supported_window_actions(self):
        if not self.has_toplevels():
            return frozenset()
        actions = {'minimize', 'unminimize', 'maximize', 'unmaximize',
                   'close', 'quit', 'unminimize_all', 'restore'}
        if self.manager_version >= 2:
            actions.update(('fullscreen', 'unset_fullscreen'))
        return frozenset(actions)

    def workspace_topology(self):
        """Return the latest atomically committed ext-workspace-v1 snapshot."""
        return self._topology_snapshot

    def toplevel_list(self):
        """Return the independent ext-foreign-toplevel-list-v1 snapshot."""
        return self._toplevel_list_snapshot

    def capabilities(self):
        """Explicit protocol-first capability report for the active session."""
        protos = getattr(self, 'protocols', {})
        cap_set = self._capability_set()
        ws_snap = self._topology_snapshot
        tl_snap = self._toplevel_list_snapshot
        tl_known = (self._ext_list.bound
                    and self._ext_list.health_state is EvidenceState.KNOWN)
        return {
            'toplevels': self.has_toplevels(),
            'wlrToplevels': self.has_toplevels(),
            'windowManagement': self.has_toplevels(),
            'fullscreen': self.has_toplevels() and self.manager_version >= 2,
            'extWorkspace': EXT_WORKSPACE_IFACE in protos,
            'extToplevelList': EXT_TOPLEVEL_LIST_IFACE in protos,
            'toplevelList': tl_known,
            'toplevelListInitialComplete': bool(tl_snap.initial_complete),
            'toplevelListHealth': tl_snap.health.state.value,
            'toplevelListEpoch': tl_snap.epoch,
            'workspaceTopology': (self._ext_ws.bound
                                  and self._ext_ws.health_state is EvidenceState.KNOWN),
            'workspaceTopologyHealth': ws_snap.health.state.value,
            'workspaceTopologyEpoch': ws_snap.epoch,
            'protocols': dict(protos),
            'workspaceAdapter': getattr(self, 'workspace_provider', None),
            'capabilitySet': sorted(c.value for c in cap_set),
            'epoch': self._epochs.epoch,
            'revision': self._epochs.revision,
            'health': self._health_state.value,
        }

    def _current_revision(self, epoch, revision):
        return (self.has_toplevels() and self._health_state is EvidenceState.KNOWN
                and self._epochs.epoch == epoch and self._epochs.revision == revision)

    def evidence_snapshot(self, now=None):
        """Build an immutable EvidenceSnapshot for wlr-foreign-toplevel only.

        Does not fabricate PID proof, workspace occupancy, or output placement.
        """
        health_ts = self._last_health_ts if self._last_health_ts > 0 else (
            self._last_snapshot_ts if self._last_snapshot_ts > 0 else (0.0 if now is None else float(now))
        )
        epoch = self._epochs.epoch
        revision = self._epochs.revision
        connected = self.has_toplevels() and self._health_state is EvidenceState.KNOWN
        provider = ProviderId('wlr-foreign-toplevel', 'wayland-protocol', self.manager_version)
        health_state = (self._health_state if self._health_state is EvidenceState.DISCONNECTED
                        else (EvidenceState.KNOWN if connected else EvidenceState.UNKNOWN))
        health = ConnectionHealth(provider, epoch, revision, connected, health_state,
                                  health_ts, self._health_reason)
        if not connected:
            # In list-only environments, expose verified enumeration WITHOUT
            # claiming active window, PID, occupancy, placement, or actions.
            tl_snap = self._toplevel_list_snapshot
            if (tl_snap is not None and tl_snap.health.connected
                    and tl_snap.health.state is EvidenceState.KNOWN):
                records = tuple(
                    WindowRecord(
                        lifetime=entry.lifetime,
                        provider=entry.provider,
                        app_id=entry.app_id,
                        title=entry.title,
                        activated=None,
                        maximized=None,
                        minimized=None,
                        fullscreen=None,
                        outputs=frozenset(),
                        output_state=EvidenceState.UNSUPPORTED,
                        timestamp=entry.timestamp,
                    )
                    for entry in tl_snap.toplevels
                )
                return EvidenceSnapshot(
                    provider=tl_snap.provider,
                    epoch=tl_snap.epoch,
                    revision=tl_snap.revision,
                    timestamp=tl_snap.timestamp,
                    seat=None,
                    serial=None,
                    capabilities=self._capability_set(),
                    health=tl_snap.health,
                    active_window=ActiveWindowEvidence(
                        EvidenceState.UNSUPPORTED, tl_snap.provider,
                        tl_snap.epoch, tl_snap.revision, tl_snap.timestamp,
                        reason='list_has_no_activation',
                    ),
                    process_identity=ProcessIdentityEvidence(
                        EvidenceState.UNSUPPORTED, tl_snap.provider,
                        tl_snap.epoch, tl_snap.revision, tl_snap.timestamp,
                        reason='protocol_has_no_pid',
                    ),
                    workspace_occupancy=WorkspaceOccupancyEvidence(
                        EvidenceState.UNSUPPORTED, tl_snap.provider,
                        tl_snap.epoch, tl_snap.revision, tl_snap.timestamp,
                        reason='protocol_has_no_workspace',
                    ),
                    output_placement=OutputPlacementEvidence(
                        EvidenceState.UNSUPPORTED, tl_snap.provider,
                        tl_snap.epoch, tl_snap.revision, tl_snap.timestamp,
                        reason='protocol_has_no_placement',
                    ),
                    window_management=WindowManagementEvidence(
                        EvidenceState.UNSUPPORTED, tl_snap.provider,
                        tl_snap.epoch, tl_snap.revision, tl_snap.timestamp,
                        reason='list_has_no_window_management',
                    ),
                    windows=records,
                    source_health=((tl_snap.provider.name, tl_snap.epoch, tl_snap.health),),
                )
            return EvidenceSnapshot.unknown(
                provider=provider,
                epoch=epoch,
                revision=revision,
                health_state=health_state,
                connected=False,
                capabilities=frozenset(),
                reason=self._health_reason or 'no_toplevel_manager',
                timestamp=health_ts,
            )
        win = self.focused_window()
        auth_revs = []
        if any(other.activated and other is not win for other in self.toplevels.copy().values()):
            active = ActiveWindowEvidence(EvidenceState.CONFLICT, provider, epoch, revision,
                                          health_ts, reason='focus_conflict')
        elif win is not None and win.activated:
            act_ts = win.activation_ts or win.observed_ts or health_ts
            act_rev = win.activation_rev if win.activation_rev > 0 else revision
            active = ActiveWindowEvidence(
                EvidenceState.KNOWN, provider, epoch, act_rev, act_ts,
                lifetime=win.lifetime, app_id=win.app_id or None, title=win.title or None,
            )
            auth_revs.append((provider.name, epoch, 'active_window', act_rev))
        else:
            act_ts = (win.activation_ts or win.observed_ts) if win is not None else health_ts
            active = ActiveWindowEvidence(
                EvidenceState.UNKNOWN, provider, epoch, revision, act_ts,
                lifetime=win.lifetime if win is not None else None,
                app_id=win.app_id or None if win is not None else None,
                reason='inactive' if win is not None else 'no_focused_window',
            )
        actions = self._supported_window_actions()
        wm_ts = (win.observed_ts if (win is not None and win.observed_ts > 0)
                 else (self._last_wm_ts or health_ts))
        wm_rev = (win.wm_rev if (win is not None and win.wm_rev > 0) else revision)
        wm = WindowManagementEvidence(
            EvidenceState.KNOWN if (win is not None and actions) else EvidenceState.UNKNOWN,
            provider, epoch, wm_rev, wm_ts,
            lifetime=win.lifetime if win is not None else None,
            supported_actions=actions,
        )
        if win is not None and actions:
            auth_revs.append((provider.name, epoch, 'window_management', wm_rev))
        records = tuple(
            WindowRecord(
                lifetime=t.lifetime,
                provider=provider,
                app_id=t.app_id or None,
                title=t.title or None,
                activated=bool(t.activated),
                maximized=bool(t.maximized),
                minimized=bool(t.minimized),
                fullscreen=bool(t.fullscreen) if self.manager_version >= 2 else None,
                outputs=frozenset(),
                output_state=EvidenceState.UNKNOWN,
                timestamp=t.observed_ts or health_ts,
            )
            for t in list(self.toplevels.values())
            if t.lifetime is not None
        )
        return EvidenceSnapshot(
            provider=provider,
            epoch=epoch,
            revision=revision,
            timestamp=active.timestamp if active.timestamp > 0 else health_ts,
            seat=None,
            serial=None,
            capabilities=self._capability_set(),
            health=health,
            active_window=active,
            process_identity=ProcessIdentityEvidence(
                EvidenceState.UNSUPPORTED, provider, epoch, revision, health_ts,
                reason='protocol_has_no_pid',
            ),
            workspace_occupancy=WorkspaceOccupancyEvidence(
                EvidenceState.UNSUPPORTED, provider, epoch, revision, health_ts,
                reason='protocol_has_no_workspace',
            ),
            output_placement=OutputPlacementEvidence(
                EvidenceState.UNSUPPORTED, provider, epoch, revision, health_ts,
                reason='protocol_has_no_placement',
            ),
            window_management=wm,
            windows=records,
            source_health=((provider.name, epoch, health),),
            authoritative_revisions=tuple(auth_revs),
            live_revision=self._current_revision,
        )

    def _read_loop(self):
        pending_msgs, self._initial_messages = self._initial_messages, []
        buf, self._initial_buf = self._initial_buf, b''
        for obj_id, opcode, payload in pending_msgs:
            self._dispatch(obj_id, opcode, payload)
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
        if self._list_sync_id is not None and obj_id == self._list_sync_id and opcode == 0:
            self._list_sync_id = None
            synced = self._ext_list.mark_synced()
            if synced is not None:
                self._enqueue('toplevel_list', synced)
            return
        if self._registry_id is not None and obj_id == self._registry_id:
            if opcode == 0:
                self._on_global(payload)
            elif opcode == 1:
                self._on_global_remove(payload)
            return
        if self._ext_ws.owns_object(obj_id):
            result = self._ext_ws.dispatch(obj_id, opcode, payload)
            if result is not None:
                if result[1].disconnected:
                    self.protocols.pop(EXT_WORKSPACE_IFACE, None)
                self._enqueue('topology', result)
            return
        if self._ext_list.owns_object(obj_id):
            result = self._ext_list.dispatch(obj_id, opcode, payload)
            if result is not None:
                if result[1].disconnected:
                    self.protocols.pop(EXT_TOPLEVEL_LIST_IFACE, None)
                self._enqueue('toplevel_list', result)
            return
        if obj_id == self.manager_id:
            if opcode == MGR_TOPLEVEL:
                if len(payload) < 4:
                    raise ValueError('truncated toplevel event')
                new_id = struct.unpack_from('<I', payload, 0)[0]
                if new_id == 0:
                    raise ValueError('invalid_object_id')
                self._pending.pop(new_id, None)
                if new_id in self.toplevels:
                    self._lifetimes.retire(new_id)
                    if self.focused_wid == new_id:
                        self.focused_wid = None
                        self._enqueue('focus', None)
                lifetime = self._lifetimes.register(new_id)
                self.toplevels[new_id] = Toplevel(new_id, lifetime=lifetime)
                self._epochs.next_revision()
                now_ts = time.monotonic()
                self._last_snapshot_ts = now_ts
                self._last_health_ts = now_ts
                self._enqueue('update', None)
            elif opcode == MGR_FINISHED:
                self.manager_global = None
                self.manager_id = None
                self.manager_version = 0
                self._pending.clear()
                self._enqueue('wlr_lost', 'manager_finished')
            return
        win = self.toplevels.get(obj_id)
        if win is None:
            return
        staged = self._pending.setdefault(obj_id, {})
        if opcode == H_TITLE:
            staged['title'] = self._parse_args('s', payload)[0]
        elif opcode == H_APP_ID:
            staged['app_id'] = self._parse_args('s', payload)[0]
        elif opcode == H_STATE:
            states = self._parse_args('a', payload)[0]
            if len(states) % 4 != 0:
                raise ValueError('malformed state array')
            values = struct.unpack('<%dI' % (len(states) // 4), states) if states else ()
            staged['maximized'] = STATE_MAXIMIZED in values
            staged['minimized'] = STATE_MINIMIZED in values
            staged['fullscreen'] = STATE_FULLSCREEN in values
            staged['activated'] = STATE_ACTIVATED in values
        elif opcode == H_DONE:
            # Publish staged properties coherently only on H_DONE with
            # independent per-evidence observation timestamps.
            staged = self._pending.pop(obj_id, {})
            was_activated = win.activated
            was_app_id = win.app_id
            was_state = (win.maximized, win.minimized, win.fullscreen)
            for attr, val in staged.items():
                setattr(win, attr, val)
            _ep, rev = self._epochs.next_revision()
            now_ts = time.monotonic()
            win.observed_ts = now_ts
            win.wm_rev = rev
            if win.app_id != was_app_id or ('app_id' in staged and win.identity_ts == 0.0):
                win.identity_ts = now_ts
            if win.activated != was_activated or ('activated' in staged and win.activation_ts == 0.0):
                win.activation_ts = now_ts
                win.activation_rev = rev
            elif win.activation_rev == 0:
                win.activation_rev = rev
            if (win.maximized, win.minimized, win.fullscreen) != was_state or win.state_ts == 0.0:
                win.state_ts = now_ts
            self._last_snapshot_ts = now_ts
            self._last_health_ts = now_ts
            if win.activated and (not was_activated or self.focused_wid != win.wid):
                self._maybe_focus(win)
            self._enqueue('update', None)
        elif opcode == H_CLOSED:
            # Immediately invalidate and retire handle on closure; never wait for H_DONE.
            self._pending.pop(obj_id, None)
            self._lifetimes.retire(obj_id)
            self._epochs.next_revision()
            now_ts = time.monotonic()
            self._last_snapshot_ts = now_ts
            self._last_health_ts = now_ts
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
        return parse_wl_args(signature, payload)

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
        def _same_lifetime(live, ref):
            ref_life = getattr(ref, 'lifetime', None)
            if ref_life is None:
                return True
            live_life = getattr(live, 'lifetime', None)
            return live_life is not None and live_life.matches(ref_life)

        if expected is not None:
            win = self.focused_window()
            if (action not in ('maximize', 'minimize') or win is not expected
                    or not _same_lifetime(win, expected)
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
                           (win is not pinned or not _same_lifetime(win, pinned)
                            or not win.activated)):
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
