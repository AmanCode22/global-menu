# Phase 7D.6 Report — Universal Compositor-Independent Global Menu

29 December 2026 · PR #13 · `feature/wayland-menu-discovery` · plugin API 42

Baseline: `b97acfa` (`Phase 7D.5`). Preserves plugin API `42`, Phase 7D.1
safety protections, explicit user mappings, Discovery Shield, native menu
support, privacy protections and adaptive probe scheduling.

## Removed compositor & WLR assumptions

1. **`GlobalMenuDaemon._authorize_reconciled()`** (`daemon/globalmenu_daemon.py`):
   - Removed the hardcoded `snap.provider.name == 'wlr-foreign-toplevel'` and
     `snap.provider.kind == 'wayland-protocol'` check.
   - Replaced object-identity comparison (`self.window is bridge.focused_window()`)
     with verified lifetime comparison (`self._same_window(...)`) for
     copy-on-write snapshots.
   - Now validates purely on `snap.health.connected`,
     `snap.health.state is EvidenceState.KNOWN`, `ObjectLifetime` epoch/match,
     `Capability.ACTIVE_WINDOW`, and (for actions) `Capability.WINDOW_MANAGEMENT`
     + `action in snap.window_management.supported_actions`.
2. **`EvidenceSnapshot.component_fresh()`** (`daemon/providers.py`):
   - Removed the hardcoded `ev.provider.name == 'wlr-foreign-toplevel'` check
     that broke `live_revision` attestation for any unknown Wayland protocol
     provider. Now checks `ev.provider.name == self.provider.name`.
3. **Copy-on-write window identity checks** (`daemon/globalmenu_daemon.py`):
   - Replaced `self.window is not self.wayland.focused_window()` in HUD
     activation validation, `pin is self.window` / `pin is self.wayland.focused_window()`
     in `still_bound`, and `self.window is requested_window` in fallback
     `maximize`/`minimize` with `self._same_window(...)`.

## Universal capability architecture & progressive levels

Added `CapabilityLevel` (`A`/`B`/`C`/`D`), `CAPABILITY_LEVEL_MODES`, and
pure compositor-name-free `classify_capability_level()` in
`daemon/providers.py`. Both `WaylandBridge.capabilities()` and
`GlobalMenuDaemon._features()` now emit `capabilityLevel`, `capabilityMode`,
`discoverySupported`, `windowControlsSupported`, and `manualSelection`.

| Level | Mode | Requirements | Available features |
| --- | --- | --- | --- |
| **A** | `full` | Active window + PID proof + output placement + window management | Automatic native/shortcut/accessible menus, Discovery Shield, HUD, window controls |
| **B** | `protocol` | Active window + (window management or enumeration), no compositor IPC needed | Automatic protocol menus, supported window controls, HUD search; cold discovery disabled |
| **C** | `manual` | Explicit user-selected unique D-Bus exporter (or accessible-only focus) | Native menus from explicitly selected exporter; clearly marked `manualSelection: true`; no seat-level keyboard injection or cold discovery |
| **D** | `system` | No automatic focus identity or selected exporter | System menus, Finder/HUD and capability diagnostics; no stale commands |

Explicit manual exporter tracking (`self._manual_exporter`) clears immediately
when its unique sender vanishes in `_bus_name_vanished()`.

## Protocol combination compatibility matrix

| Environment / Protocol set | Level | Enumeration | Focus | Native menus | Window controls | Cold discovery / Shield |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| WLR + `ext_list` + `ext_ws` + verified IPC/placement | **A** | Yes | Yes | Yes | Yes | Yes |
| WLR only (unknown compositor, no IPC) | **B** | Yes | Yes | Fallback / explicit mappings | Yes | No |
| WLR + `ext_list` + `ext_ws` (no IPC) | **B** | Yes | Yes | Fallback / explicit mappings | Yes | No |
| `ext_list` only (no WLR, no IPC) | **D** | Yes | No | No (until manual Level C) | No | No |
| `ext_list` + explicit manual exporter | **C** | Yes | Manual | Yes (selected sender) | No | No |
| No foreign-toplevel protocols | **D** | No | No | No | No | No |
| XWayland window | **B/D** | Protocol-only | Protocol-only | Fallback / explicit mappings | Yes (if WLR) | No (never uses X11 PID proof) |

Optional future desktop integrations (KDE KWin, GNOME Mutter, COSMIC) remain
strictly optional capability providers and are distinct from Noctalia host
shell compatibility (we do not claim support on desktops where Noctalia itself
cannot operate).

## Actual unknown-compositor acceptance test

Ran `GM_LIVE_UNKNOWN_7D6=1 python3 -m unittest -v test_phase7d6_universal` on
an isolated Xvfb (`:97`) + nested Niri 26.04 session with:

- `NIRI_SOCKET`, `SWAYSOCK`, `HYPRLAND_INSTANCE_SIGNATURE`, and
  `GLOBAL_MENU_FOCUS_PROVIDER` all **unset**
- `XDG_CURRENT_DESKTOP='unknown-wm'`
- Daemon spawned with an **empty `PATH`** (no `niri`, `swaymsg`, `hyprctl`,
  or `umbriel` CLI reachable; GTK apps kept system `PATH` for `glycin-svg`
  `bwrap`)
- Two live GTK3 windows with identical title (`DupUnknown`) and `app_id`

Results (**4/4 passed, 2.993 s**):

- Reported `capabilityLevel == 'B'`, `capabilityMode == 'protocol'`,
  `discoverySupported == False`, `windowControlsSupported == True`,
  `workspaceAdapter == None`.
- Automatically published the generic `fallback` window menu.
- Authenticated `/hud-search` succeeded (`{'ok': True}`).
- Generic `Window  »  Maximize` executed with zero compositor IPC (`{'ok': True}`).
- Unknown-provider `_authorize_reconciled()`, copy-on-write snapshot updates,
  unsupported-action refusal, reused-lifetime refusal, Levels A–D, and manual
  exporter vanish cleanup all passed.

## Verification

- **Python 3.14 (host):** `compileall`, `test_daemon.py`,
  `unittest discover -p 'test_*.py'` — **267 tests OK** (2 opt-in live tests
  skipped during discovery; both passed separately).
- **Python 3.13 (host):** `compileall`, `test_daemon.py`,
  `unittest discover -p 'test_*.py'` — **267 tests OK** (2 opt-in live tests
  skipped during discovery).
- **Lua / Noctalia / metadata:** `luac -p entries/*.luau`,
  `tests/independent.lua`, `tests/overflow.lua`, `noctalia plugins lint .`
  (**0 errors, 0 warnings**), `plugin.toml` (`plugin_api = 42`), translations,
  `apps.zip`, `git diff --check` — **OK**.
- **Isolated D-Bus stress (`bash tests/stress.sh`):** **passed**.

## Performance (solo 230 ms occupied-workspace burst, nested Niri 26.04)

| Phase | Elapsed (s) | CPU (s) | CPU (% of 1 core) | Idle CPU | HUD median / p95 (ms) | RSS Δ (KiB) | Threads | FDs | Single-window discovery (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: |
| 7D.2 baseline | 6.711 | 4.98 | **74.20%** | 0.00% | 1.95 / 2.84 | +128 | 5→5 | 17→17 | — |
| 7D.3 mean (3 runs) | 6.263 | 1.12 | **17.85%** | 0.00%–0.33% | 1.37–2.06 / 1.93–2.77 | +116–+128 | 5→5 | 17→17 | 339.6 |
| 7D.5 solo | 6.322 | 1.15 | **18.19%** | 0.00% | 1.89 / 2.60 | +44 | 5→5 | 17→17 | 505.5 |
| 7D.6 solo | 6.300 | 1.13 | **17.94%** | 0.00% | 1.69 / 1.94 | +56 | 5→5 | 17→17 | 365.6 |

Phase 7D.6 has zero performance regression against Phase 7D.5 and maintains
**−75.8% CPU % / −77.3% CPU time** vs the Phase 7D.2 baseline.

## Remaining fundamental Wayland limitations

- Without compositor IPC or a protocol providing host PID / output placement,
  pure protocol environments stay at **Level B**: cold AT-SPI discovery,
  Discovery Shield placement verification, and PID-scoped automatic native
  D-BusMenu ownership cannot be verified safely and remain intentionally
  disabled.
- `ext-foreign-toplevel-list-v1` alone provides enumeration only (no active
  window or actions).
- AT-SPI focus is distinct from Wayland seat focus and never authorizes
  arbitrary keyboard injection on its own.
- KDE KWin, GNOME Mutter, and COSMIC do not currently have optional adapters
  in this repository; compatibility depends on Noctalia host support and
  advertised Wayland protocols.
- Python 3.11 and 3.12 remain covered by hosted PR workflows.

## Phase 7D.6.1 — Level C native exporter completion

The app-name menu now provides an explicit native-exporter scan, candidate
selection and clear-selection action. Candidates identify the exact unique
D-Bus sender and object path; duplicate exporters remain independent choices.
The daemon revalidates the sender PID and process start time before installing
the production D-BusMenu or GTK reader and again before each command. A replaced
sender, stale menu revision, disabled command or GTK window-scoped action
without verified window ownership is rejected.
Explicit mappings, including intentional blanks, remain higher priority.
When one is active, the UI explains that it blocks manual exporter selection
instead of presenting a selection action that the daemon must reject.

When compositor-specific IPC cannot prove a focused process, automatic
exporter-to-window matching remains disabled: app IDs, titles, window counts
and enumeration order are not identity evidence. Explicitly selected app-scope
menus work without compositor IPC. Selection persists through provider
disconnection while the selected sender/process remains live, and can be
cleared explicitly; clearing also republishes capability state. Level C is
reported as a usable native menu only while its reader is active and nonempty.

Production-path regression tests exercise D-BusMenu and GTK discovery, real
reader activation through fake D-Bus surfaces, duplicate exporters, tray
exclusion, malformed/oversized-owner isolation, sender replacement, stale
selection, provider disconnection, empty-menu fallback, reader recovery and
panel activation without a compositor window ID. Capability updates now track
both native-reader availability and empty-menu fallback; an empty selected
menu clears its active selection before falling back, so unusable native
commands are not left advertised. These tests establish daemon and panel
behavior, not acceptance on a real desktop.

### Phase 7D.6.1 validation

- **Python:** `compileall`, `test_daemon.py`, and
  `unittest discover -p 'test_*.py'` — **279 tests passed; 2 opt-in tests
  skipped**. The Independent workflow's daemon and metadata/archive checks
  also passed locally.
- **Frontend:** `luac5.4 -p entries/*.luau`,
  `tests/overflow.lua`, and `tests/independent.lua` — passed.
- **Fedora 44 live-bus stress:** not run. The container could not resolve the
  Fedora mirror hostnames needed to install dependencies. This is an
  environment limitation, not a passing stress result.
- **Desktop acceptance:** actual application exporter discovery and command
  execution remain to be confirmed in a desktop session. No merge or release
  is requested.
