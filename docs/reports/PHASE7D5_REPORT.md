# Phase 7D.5 Report — Production Identity Integration and Correctness

29 December 2026 · PR #13 · `feature/wayland-menu-discovery` · plugin API 42

Baseline: `270bf59` (`Phase 7D.4`). No new runtime dependencies or additional
compositor protocols were added. All Phase 7D.1 protections, explicit user
mappings, Discovery Shield, native activation guards, privacy protections and
compositor independence are preserved.

## Commits

| Deliverable | Commit | Summary |
| --- | --- | --- |
| 1. Mapping lifecycle correctness | `8da5323` | Bounded Hyprland mapping deadlines, `live_revision` for long-lived mappings, latched conflict tracking until all claimants retire |
| 2. Production Niri integration | `82a3d68` | Ordered Niri `EventStream` window tracking, exact `ext-foreign-toplevel` bindings in `reconciled_view()`, synchronous revocation & `_guard()` verification |
| 3. Production Hyprland integration | `2c44fad` | Exact 64-bit `hyprland-toplevel-mapping-v1` binding in `evidence_snapshot()` and `reconciled_view()` |
| 4. Production Sway integration | `afbce57` | Exact `GET_TREE` `foreign_toplevel_identifier` associations wired into `reconciled_view()`, cleared on disconnect/`resolve()` |
| 5. Additional lifecycle fixes & tests | `903e895` | `_alloc_id()` wrap-around collision guard, stale connection-epoch disconnect filtering, bounded retired-manager, A→B→A, PID-reuse and long-lived tests |
| 6. Verification documentation | *(this commit)* | `PHASE7D5_REPORT.md` |

## Previously missing production integration

Phase 7D.4 delivered pure helpers (`niri_toplevel_associations`,
`hyprland_window_associations`, `sway_toplevel_associations`) and wire tracking
(`hyprland_mapping.py`), but `GlobalMenuDaemon` did not yet consume them:

- `reconcile_evidence()` in `evidence_snapshot()` always passed `binding=None`.
- `reconciled_view()` did not expose verified `toplevel_associations` or
  `verified_binding`.
- Niri's `EventStream` handler dropped window events (`WindowsChanged`,
  `WindowOpenedOrChanged`, `WindowClosed`, `WindowFocusChanged`).
- `hyprland_mapping.py` had no pending-request timeout expiry, no
  `live_revision` attestation (causing long-lived mappings to expire after
  10 s), and cleared conflicted addresses immediately when one of two live
  claimants failed.
- `WaylandBridge._alloc_id()` could return a live object ID after wrap-around,
  and `drain()` could forward stale connection-epoch disconnect entries.

## New authorization & evidence flow

- **Niri:** `_workspace_event()` maintains bounded `self._niri_windows` from the
  ordered `EventStream` (zero polling IPC). `WindowClosed` and
  `(app_id, pid)` changes on `WindowOpenedOrChanged` synchronously invoke
  `self.resolve()`. `_guard()` verifies `self._niri_windows[target[0]]` matches
  `(app_id, pid)` before dispatch. `reconciled_view()` attaches exact
  `ext_foreign_toplevel_identifier` associations and `verified_binding` while
  keeping `wlr` ↔ `ext` explicitly `UNKNOWN`.
- **Hyprland:** `_hyprland_wlr_binding()` builds an `IdentityBinding`
  (`method='hyprland_toplevel_mapping_v1'`) only when the mapping manager is
  advertised, bound, healthy, non-conflicted (`conflicted_count == 0`), and its
  exact 64-bit address matches `self.target[0]`. Wired into both
  `evidence_snapshot()` and `reconciled_view()`.
- **Sway:** `_refresh_sway_associations()` extracts exact unique
  `foreign_toplevel_identifier` matches from an already-fetched `GET_TREE`
  (zero periodic polling). Cleared immediately on `resolve()` and `ext_list`
  disconnect. `wlr` ↔ `ext` remains `UNKNOWN`.
- **Umbriel:** No foreign-toplevel identifier or handle-mapping protocol exists;
  cross-provider identity stays strictly `UNKNOWN`. Ordered IPC events
  (`umbriel subscribe`) remain a potential future enhancement for occupancy /
  workspace evidence only.

## Confirmed defects fixed

1. **Hyprland pending request leak** (`daemon/hyprland_mapping.py`,
   `daemon/waybridge.py`): Added `DEFAULT_MAPPING_TIMEOUT_SEC = 5.0`,
   `next_deadline()`, and `expire_pending()` driven by `WaylandBridge._read_loop()`
   so unanswered lookup handles are destroyed and retired cleanly.
2. **Long-lived mapping expiration** (`daemon/hyprland_mapping.py`,
   `daemon/providers.py`, `daemon/waybridge.py`): Added `live_revision`
   attestation on `HyprlandMappingSnapshot` so event-driven mappings stay valid
   at 15, 30, 60, 120 and 300+ seconds without rewriting original timestamps.
3. **Premature conflict clearing** (`daemon/hyprland_mapping.py`): Latched
   contested `(source_kind, address)` entries in `_conflicted_addrs` until
   **every** conflicting claimant retires, then allowed clean address reuse.
4. **`_alloc_id()` wrap-around collision** (`daemon/waybridge.py`): Skips all
   currently live object IDs across `reserved`, `toplevels`, `_ext_ws`,
   `_ext_list`, and `_hypr_map`.
5. **Stale connection-epoch disconnect forwarding** (`daemon/waybridge.py`):
   `drain()` now checks `epoch == current_epoch` for both `_disconnect_events`
   and `_queue` entries while still firing same-connection manager rebind
   disconnects before rebound live commits.

## Regression tests & verification

- **Python 3.14 (host):** `compileall`, `test_daemon.py`,
  `unittest discover -p 'test_*.py'` — **263 tests OK** (1 opt-in live test
  skipped during discovery).
- **Python 3.13 (host):** `compileall`, `test_daemon.py`,
  `unittest discover -p 'test_*.py'` — **263 tests OK** (1 opt-in live test
  skipped during discovery).
- **New Phase 7D.5 test modules:**
  - `daemon/test_phase7d5_hyprland_lifecycle.py`
  - `daemon/test_phase7d5_niri_prod.py`
  - `daemon/test_phase7d5_hyprland_prod.py`
  - `daemon/test_phase7d5_sway_prod.py`
  - `daemon/test_phase7d5_lifecycle.py`
- **Lua / Noctalia / metadata:** `luac -p entries/*.luau`,
  `tests/independent.lua`, `tests/overflow.lua`, `noctalia plugins lint .`
  (**0 errors, 0 warnings**), `plugin.toml` (`plugin_api = 42`), translations,
  `apps.zip`, `git diff --check` — **OK**.
- **Isolated D-Bus stress (`bash tests/stress.sh`):** **passed**.

## Actual desktop verification (HP Pavilion x360, i3-6100U, 8 GB RAM, Fedora 44)

- Isolated nested Niri 26.04 (`GM_LIVE_NIRI_7D4=1 python3 -m unittest -v test_phase7d4_niri`):
  **5/5 passed** (3.155 s). Two GTK3 windows sharing identical title and
  `app_id` produced two exact distinct associations with distinct IPC window
  IDs and PIDs; closing one removed only its association.
- Primary desktop session was untouched.

## Performance comparison (230 ms occupied-workspace burst, nested Niri 26.04)

| Phase | Elapsed (s) | CPU (s) | CPU (% of 1 core) | Idle CPU | HUD median / p95 (ms) | RSS Δ (KiB) | Threads | FDs | Single-window discovery (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: |
| 7D.2 baseline | 6.711 | 4.98 | **74.20%** | 0.00% | 1.95 / 2.84 | +128 | 5→5 | 17→17 | — |
| 7D.3 mean (3 runs) | 6.263 | 1.12 | **17.85%** | 0.00%–0.33% | 1.37–2.06 / 1.93–2.77 | +116–+128 | 5→5 | 17→17 | 339.6 |
| 7D.5 solo | 6.322 | 1.15 | **18.19%** | 0.00% | 1.89 / 2.60 | +44 | 5→5 | 17→17 | 505.5 |

Phase 7D.5 preserves **−75.5% CPU % / −76.9% CPU time** vs the Phase 7D.2
baseline with `0.00%` idle CPU, `1.89 ms` warm HUD median, `+44 KiB` RSS delta,
stable threads (`5→5`) and FDs (`17→17`), and `probe_complete: 1` per settled
burst.

*(Note: an earlier run overlapped with 6 concurrent test jobs on the dual-core
i3-6100U reported 16.90% CPU / 7.68 ms HUD median / 957.8 ms single discovery;
the solo numbers above reflect uncontended execution.)*

## Remaining compatibility limitations & release blockers

- **No local Hyprland, Sway or Umbriel binaries:** Those integrations are
  verified by official XML/source specifications and wire/unit tests rather
  than live nested sessions. Live compositor verification on Hyprland and Sway
  remains recommended before declaring full multi-compositor release readiness.
- **No `wlr` ↔ `ext` join on Niri or Sway:** Neither compositor exposes a
  handle-mapping protocol linking `zwlr_foreign_toplevel_handle_v1` to
  `ext_foreign_toplevel_handle_v1`.
- **Umbriel cross-provider identity:** Remains `UNKNOWN` until Umbriel exposes
  a foreign-toplevel identifier or handle-mapping protocol.
- **Python 3.11 & 3.12:** Not installed locally on this host; covered by hosted
  PR workflows.
- **Release status:** PR #13 should remain open for hosted CI checks and live
  verification on Hyprland/Sway if desired; no release blocker was introduced
  on Niri.
