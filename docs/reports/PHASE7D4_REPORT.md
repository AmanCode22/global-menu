# Phase 7D.3.1 & 7D.4 Report — Correctness Hardening and Exact Compositor Identity Associations

29 December 2026 · PR #13 · `feature/wayland-menu-discovery` · plugin API 42

Builds on Phase 7D.3 (`12ea774`). Each correctness pass and compositor
integration is committed separately.

## Phase 7D.3.1 — Correctness pass

Commit: `35cac80`

- **Saturated notification queue & cross-epoch coalescing** (`daemon/waybridge.py`):
  - Separated overflow-protected loss delivery (`_lost_pending`, `_disconnect_events`)
    when all 128 queue entries already contain loss notifications, so neither
    `'lost'` revocations nor `topology`/`toplevel_list` disconnects can be dropped.
  - Coalesced `'update'`, `'focus'` and non-disconnect snapshot events per
    `connection_epoch` so stale-epoch entries never suppress new-epoch events,
    and filtered `drain()` callbacks against `connection_epoch`.
  - Delivered disconnect notifications before rebound live commits even when
    the tracker epoch already advanced before GLib drained.
- **Official XML manager retirement** (`daemon/ext_workspace.py`,
  `daemon/ext_toplevel_list.py`, `daemon/waybridge.py`):
  - `ext_workspace_manager_v1`: send child `destroy` only on `WS_MGR_FINISHED`
    (never `stop` after `finished`); send `WS_MGR_REQ_STOP` + child `destroy`
    on `global_remove`, `sync_timeout` and malformed events; destroy in-flight
    children emitted by retired managers in a bounded `_retired_managers` table
    (max 32).
  - `ext_foreign_toplevel_list_v1`: send `TL_REQ_DESTROY` and `LIST_REQ_DESTROY`
    on `global_remove` and malformed events (in addition to `LIST_FINISHED`) and
    destroy in-flight handles on retired managers.
  - `zwlr_foreign_toplevel_manager_v1`: send `MGR_REQ_STOP` (0) + handle
    `REQ_DESTROY` (7) on `global_remove` and `sync_timeout` (never `stop` after
    `MGR_FINISHED`) and destroy in-flight `MGR_TOPLEVEL` handles on retired
    managers without reviving state.
- **Bounded shutdown cleanup** (`daemon/waybridge.py`):
  - Added `_close_on_exit` under `_pipe_lock` so if `stop()`'s `join(1.5)`
    times out, the reader thread closes `_rfd`/`_wfd` and clears `_thread` as
    soon as it unwinds (zero permanent FD leak).
- **Regression tests:** `daemon/test_phase7d31.py`. Adaptive probe scheduling
  from Phase 7D.3 is preserved unchanged.

## Phase 7D.4 — Exact compositor identity associations

### Capability & association matrix

| Compositor | `ext` identifier | `ext` ↔ IPC join | `wlr` ↔ `ext` join | Source / verification |
| --- | --- | --- | --- | --- |
| **Niri** (`0768abc`) | Yes (decimal `Window.id`) | `ext_foreign_toplevel_identifier` | `unknown` | Live-verified on Niri 26.04 with duplicate titles & `app_id`s |
| **Hyprland** (`bf3e65b`) | No | `hyprland_toplevel_mapping_v1` (64-bit address) | `hyprland_toplevel_mapping_v1` | Official `hyprland-toplevel-mapping-v1.xml`; wire-level tests |
| **Sway** | Yes (`foreign_toplevel_identifier` in `GET_TREE`) | `ext_foreign_toplevel_identifier` | `unknown` | Official `sway/ipc-json.c` & `sway-ipc.7.scd`; unit tests |
| **Umbriel** | No | `unknown` (internal 32-hex IPC `id` unmapped) | `unknown` | `noctalia-dev/umbriel` protocol list & IPC docs; unit tests |

### Details

- **Niri** (`daemon/providers.py`, `daemon/test_phase7d4_niri.py`):
  - `parse_niri_toplevel_identifier()` accepts only canonical unsigned decimal
    integers (rejecting leading zeros, whitespace, hex, signs, non-ASCII).
  - `niri_toplevel_associations()` and `NiriAdapter.query_toplevel_associations()`
    require a fresh, `initial_complete=True` snapshot, unique IDs on both sides,
    and matching `app_id` when both are present (contradictions fail closed).
  - Never matches on title, `app_id`, geometry, or enumeration order.
  - Verified live inside an isolated Xvfb + nested Niri 26.04 session with two
    GTK3 windows sharing identical title and `app_id`, including closing one
    window while retaining the survivor's exact association.
- **Hyprland** (`daemon/hyprland_mapping.py`, `daemon/waybridge.py`,
  `daemon/providers.py`, `daemon/test_phase7d4_hyprland.py`):
  - Implemented `hyprland_toplevel_mapping_manager_v1` v1 (`get_window_for_toplevel`
    opcode 0, `get_window_for_toplevel_wlr` opcode 1, `destroy` opcode 2) and
    `hyprland_toplevel_window_mapping_handle_v1` v1 (`destroy` request 0,
    `window_address(hi, lo)` event 0, `failed` event 1).
  - Destroys mapping handles immediately upon resolution, failure, handle
    retirement, `global_remove`, malformed event, or disconnect.
  - Fails closed on conflicting live handles claiming the same 64-bit address
    and provides transitive `ext` ↔ `wlr` lookup only when both resolve to the
    exact same live address in the same epoch.
  - Wired into `WaylandBridge` with zero requests sent when the protocol is
    absent. Added `hyprland_window_associations()` matching exact 64-bit
    addresses against `j/clients`.
- **Sway & Umbriel** (`daemon/providers.py`, `daemon/test_phase7d4_sway_umbriel.py`):
  - Added `sway_toplevel_associations()` and
    `SwayAdapter.query_toplevel_associations()` matching exact unique
    `foreign_toplevel_identifier` values from `GET_TREE`.
  - Umbriel supports `wlr-foreign-toplevel-management` and ordered IPC event
    subscriptions (`umbriel subscribe`), but exposes no foreign-toplevel
    identifier or mapping protocol; cross-provider identity stays `UNKNOWN`.

## Remaining limitations

- `Hyprland`, `sway` and `umbriel` binaries are not installed on this host, so
  those three compositors are verified by official specs/source and wire/unit
  tests rather than live nested sessions.
- Niri and Sway expose no `wlr` ↔ `ext` handle-mapping protocol, so that join
  remains `unknown` (never inferred).
- Umbriel exposes no handle mapping between `zwlr_foreign_toplevel_handle_v1`
  and its internal 32-hex IPC window ID; `reconcile_evidence()` keeps it
  `UNKNOWN`.
- Python 3.11 and 3.12 are not installed locally; hosted PR workflows cover
  those interpreters.
