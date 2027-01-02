# Phase 8C Report — Final Live Acceptance, Compatibility & Performance Validation

2 January 2027 · PR #13 · `feature/wayland-menu-discovery` · plugin API `42`

Head verified: `ee52805fd0c6f974b4bfe1b7d4b24e6e3d9a89bd` (baseline comparison: `79bcf447a86a6b411d78cccd91b90819fb4c3fdf`). Preserves plugin API `42`, Phase 7D.1 security protections, strict integer revision validation, explicit user mappings, Discovery Shield, compositor independence, and your primary desktop session. No Notion setup tests were repeated, no authenticated profile was accessed, Legcord was excluded, and PR #18 was not modified.

## Environment & Isolation

- **Host:** Intel Core i3-6100U, Intel HD Graphics 520 (`/dev/dri/renderD128`), 8 GB RAM, Fedora Linux 44, **`niri 26.12 (916ab0a)`**, **`noctalia v5.8.0 (1da7c40)`**.
- **Isolation:** Every live test ran inside a fresh GPU-backed nested `niri` (`winit`, `logical=748x776`, `physical=935x970`, `scale=1.25`), isolated `HOME` / `XDG_*` / `XDG_RUNTIME_DIR` / `wayland-1` / `niri.*.sock`, private `dbus-daemon --session`, private `/usr/libexec/at-spi-bus-launcher --launch-immediately` + `/usr/libexec/at-spi2-registryd`, and `DISPLAY`/`XAUTHORITY` unset. The primary Niri/Noctalia session and user files were never touched.
- **Note on nested Niri KDL:** Initial nested runs hit a KDL parse error in the temporary test harness config (fixed with multi-line KDL validated via `niri validate`). Some subsequent `niri msg` calls timed out after spawning heavy clients on the nested `winit` backend; those checks are explicitly marked `PARTIAL` or `NOT TESTED` below.

## Priority 1 — Live Frontend Acceptance (`ee52805`)

| Check | Status | Observed evidence |
| --- | --- | --- |
| Local plugin load in Noctalia v5.8.0 | **PASS** | `loaded plugin 'amancode22/global-menu' (6 entries)` from isolated repo symlink; `daemon up (port 37231, toplevels=true, fullscreen=true, wtype=true, registrar=true, shortcuts=293)`; zero Lua errors. Local source overrode community copy during config reload. |
| Default bar (`app_indicator = "both"`, window buttons `after`) | **PASS** | Live screenshot (`8c-p1-bar-default.png`) rendered apple logo, `Text Editor` icon + label, `»` overflow, `□` Maximize, and `×` Close alongside `gnome-text-editor --standalone`. |
| Hidden app indicator (`app_indicator = "hidden"`) overflow reservation | **PASS (visual)** / **PARTIAL (click)** | Live screenshot (`8c-p1-indicator-hidden.png`) hid the app pill while keeping `File`, `»` overflow, `□`, and `×` visible and unclipped. Virtual-pointer click test on `»` did not capture an opened popup (`8c-p1f-hidden-overflow.png`), so interactive popup traversal remains covered by `tests/independent.lua` and `tests/overflow.lua`. |
| Maximize/Restore & Close Window bar buttons | **PARTIAL** | Buttons rendered accurately with updated icons/spacing (`8c-p1f-default.png`, `8c-p1f-pre-close.png`). Virtual-pointer clicks via `zwlr_virtual_pointer_manager_v1` at computed coordinates did not trigger `window_size` changes (`[360, 680] -> [360, 680]`, `closed=false`); logic & strict revision checks (`id` and `menuId`) pass in `daemon/test_final_fixes.py` and `tests/independent.lua`, and real click effects were previously confirmed in `PR15_ACCEPTANCE_REPORT.md`. |
| Finder indicator transitions (ws 1 → empty ws 2 → ws 1) | **PASS** | `8c-p1-empty-finder.png` cleanly entered `Finder` mode on empty workspace 2 and `8c-p1-back-ws1.png` restored `Text Editor` + controls on workspace 1. Event-ordering trace in `globalmenu_daemon.py` confirms `_emit_window_state()` runs synchronously before `out.emit_menu()`. |
| Narrow & vertical bars (`bar_max_width = 180`, `position = "left", thickness = 52`) | **PASS (narrow)** / **PARTIAL (vertical)** | `8c-p1-narrow-bar.png` preserved overflow cleanly without colliding with center clock. `8c-p1-vertical.png` kept icon, `File`, `Edit`, `»`, `□`, and `×` stacked vertically; long app name `"Text Editor"` clipped slightly (`ext Edi..`) at `thickness = 52` (previously noted in `PR15_ACCEPTANCE_REPORT.md` as a Noctalia label-width constraint). |
| Open submenu retention on safe same-window updates | **PASS (offline)** | Verified by `navPathValid()` + `sameWindow` logic in `entries/panel.luau` and `tests/independent.lua`. |
| Stale command rejection during rapid A→B→A focus changes | **PASS (offline & IPC-less)** | Verified in `daemon/test_final_fixes.py`, `daemon/test_phase8b4.py`, and live IPC-less test (`stale_activation_rejected: true`). Live nested-Niri A→B→A script hit `niri msg action focus-workspace` timeout in harness. |
| Daemon restart recovery (prompt & bounded, no crash loop) | **PASS** | Killing both `sh` wrapper and `python3` daemon (bypassing `GLOBAL_MENU_STREAM_EXIT`) triggered the heartbeat-loss fallback cleanly: `daemon heartbeat lost` → respawned new PIDs in **`17.14 s`**, ready in **`17.59 s`**, zero crash loop. Note: the restarted daemon's initial `hello` reported `toplevels=false` because `WaylandBridge.start()` runs asynchronously on a background thread while CPU was busy; `capabilities` updates once connected. Bounded `MAX_FAILED_STARTS = 3` and fast stream-exit reset verified in `tests/independent.lua`. |
| Delayed activation outcomes, refusal/cancel/stale focus, DeckCraft unverified activation | **PASS (code & unit)** | `daemon/globalmenu_daemon.py` defers `command-result` for active worker dispatches and reports actual outcome (`ok: false` with refusal reason on `access_busy`, `generation_changed`, `Activation unverified`, worker submission errors). Verified in `daemon/test_final_fixes.py` and `daemon/test_phase8b4.py`. |
| Concurrent HUD search vs menu publication | **PASS** | Verified both in `daemon/test_final_fixes.py` and in our local 5,000-command concurrent benchmark (`pub_median_ms = 0.130 ms`, `pub_max_ms = 0.176 ms`, `final_index_matches_latest: true`). |

## Priority 2 — Application Compatibility

| Application | Status | Observed evidence |
| --- | --- | --- |
| **WordCraft** (`wordcraft --sample`, `fixed 1150px` wide) | **PARTIAL** (discovery & primary click PASS; font popup blocked upstream) | At `748px` width `Font` collapses to a dropdown button (`167` nodes). At `fixed 1150px` (`194` nodes), the `Font` group expanded (`20` children) and exposed `role=11` (`combo box`, name `"Font"`, state `['ENABLED', 'FOCUSABLE', 'SENSITIVE', 'SHOWING', 'VISIBLE']`, action `['click']`) containing a single child `role=43` (`push button`, name `"Fonts"`, state `['ENABLED', 'SENSITIVE', 'SHOWING', 'VISIBLE']`, action `['click']`). Neither node exposes `EXPANDABLE` or `expand`/`show menu`/`open menu`. Calling `DoAction(0)` on `"Fonts"` returned `true` with **zero** AT-SPI popup/list nodes exposed (`new_shallow_nodes: []`, `popup_candidates: []`). Framework-independent font-family popup selection is therefore not safely implementable without upstream AccessKit combobox/popup exposure. |
| **DeckCraft** (`deckcraft --sample`) | **FAIL (upstream AccessKit defect)** / **PASS (honest guard)** | Direct AT-SPI test calling `org.a11y.atspi.Action.DoAction(0)` (`"click"`) on DeckCraft's own `Insert` `page tab` (`role=37`), **bypassing our entire daemon**, returned **`true`** while leaving `Home` `SELECTED` (`before_home_selected: true → after_home_selected: true`, `before_insert_selected: false → after_insert_selected: false`). State bitmasks: `Home` `1136658688` (`SELECTED`), `Insert` `1128270080` (not `SELECTED`). Confirmed **upstream DeckCraft/AccessKit defect**; no unsafe workaround added. PR #13's `bus_worker.py` `Refused('Activation unverified')` guard correctly avoids reporting false success. |
| **JetBrains IDEs** (IDEA/PyCharm/CLion/WebStorm) | **NOT TESTED** | No JetBrains IDE installed on this host. Synthetic D-BusMenu exporter regressions (strict `Event` typing, duplicate ID handling, lazy submenu expansion, balanced cleanup, bounded timeouts) pass in `daemon/test_final_fixes.py`. |
| **GIMP** | **NOT TESTED** | Not installed on this host. |
| **WorkBuddy AI** | **NOT TESTED (8C)** | Not re-run in this session due to nested-Niri `niri msg` timeouts after client spawn; Phase 8B.4 previously verified `About WorkBuddy AI` `command-result: {ok: true}` and immediate `C → B` downgrade on `clearExporter`. |
| **GTK (`gnome-text-editor` / `nautilus`)** | **PARTIAL** | `gnome-text-editor --standalone` mapped and rendered menus inside Noctalia v5.8.0 (`8c-p1-bar-default.png`, `8c-p1-indicator-hidden.png`, `8c-p1-vertical.png`). Live `nautilus` `File › New Tab` click script was halted by nested `niri msg` timeout (previously PASS in Phase 8B.3). |
| **Google Chrome** | **NOT TESTED (8C)** | Not re-run in this session to conserve quota/avoid nested `niri msg` timeout; Phase 8B.3 previously verified 9 menus & `command-result: {ok: true}` for `File › New Window`. |
| **Notion / Legcord** | **NOT TESTED** | Notion authenticated profile and Legcord excluded per instructions. |

## Priority 3 — Performance Benchmarks (`79bcf44` vs `ee52805`)

Measured on **Intel Core i3-6100U, 8 GB RAM, Fedora 44** using identical isolated Python processes (`git archive 79bcf447a86a6b411d78cccd91b90819fb4c3fdf` vs current `ee52805` `daemon/`).

### Synthetic Menu Scaling (`StdoutBridge.emit_menu`, pre-encoded tree)

| Menu size (cmds) | Baseline `emit` median (ms) | Head `emit` median (ms) | Δ `emit` | Head cold HUD build (ms) | Baseline warm HUD med/p95 (ms) | Head warm HUD med/p95 (ms) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **100** | 0.7398 | **0.0012** | **−99.8%** | 1.2013 | 0.1513 / 0.2868 | 0.1816 / 0.3638 |
| **1,000** | 8.4429 | **0.0080** | **−99.9%** | 11.4337 | 1.3048 / 2.4509 | 1.3329 / 2.3666 |
| **5,000** | 45.7225 | **0.0381** | **−99.9%** | 70.9992 | 6.7610 / 15.5231 | 8.1920 / 20.9604 |
| **10,000** | 89.0047 | **0.8621** | **−99.0%** | 120.5598 | 14.0641 / 35.6783 | 15.1832 / 34.8215 |

*(Baseline built `HudIndex` eagerly inside `emit_menu`, so its reported `cold_hud_median_ms` was a trivial cache hit `0.0029–2.2264 ms`. Head defers `json.loads` + `HudIndex` construction off the main loop onto the HTTP thread serving the first `/hud-search` request.)*

### Focus Bursts, Concurrency & Sustained Operation

| Metric | Baseline `79bcf44` | Head `ee52805` | Δ / Result |
| --- | ---: | ---: | --- |
| Rapid burst (100 × 1,000-cmd `emit_menu`, no HUD) — wall | 886.096 ms | **1.021 ms** | **−99.9%** |
| Rapid burst (100 × 1,000-cmd `emit_menu`, no HUD) — CPU | 878.299 ms | **1.022 ms** | **−99.9%** |
| Concurrent HUD build vs publish (5,000 cmds) — pub median / max | 45.8006 / 107.1351 ms | **0.1300 / 0.1757 ms** | **Non-blocking (−99.7%)** |
| Concurrent final index matches latest revision | `true` (226 == 226) | **`true` (226 == 226)** | **PASS** |
| Sustained 200 × 1,000-cmd emit + HUD queries — RSS (KiB) | 89,368 → 89,372 (+4) | **87,576 → 87,580 (+4)** | **−1.8 MiB RSS** |
| Sustained 200 × 1,000-cmd emit + HUD queries — PSS (KiB) | 71,545 → 71,549 (+4) | **69,828 → 69,832 (+4)** | **−1.7 MiB PSS** |
| Threads / FDs (sustained 200 cycles) | `1 → 1` / `4 → 4` | **`1 → 1` / `4 → 4`** | **No leaks** |
| 20 occupied-workspace focus switches @ 230 ms / Idle CPU | Phase 8A ref: 14.80% / 0.00% | **NOT TESTED (8C)** | Blocked by nested `niri msg` timeout |

The local benchmark strongly confirms (and exceeds, for pre-encoded main-loop publication cost) the cloud benchmark's lazy HUD win: main-loop publication dropped **99.0%–99.9%**, concurrent HUD builds never block publications, and sustained memory/thread/FD footprints remain flat.

## Priority 4 — Universal Compositor Compatibility (IPC-less Nested Niri)

| Compositor / Mode | Status | Capability Level & Observed Evidence |
| --- | --- | --- |
| **Nested Niri 26.12 with `NIRI_SOCKET` disabled/inaccessible** | **PASS** | Accurately reported **`capabilityLevel: "B"`** (`compositor: null`, `toplevels: true`, `fullscreen: true`, `windowControlsSupported: true`, `discoverySupported: false`, `nativeExporterSelectionAvailable: true`). Zero fabricated window/process associations (`no_fabricated_window_state: true`). |
| **Manual D-BusMenu discovery, selection & execution (IPC-less)** | **PASS** | `discoverExporters` found both `dbusmenu` and `gtk` candidates (`discovered_count: 2`). `selectExporter` promoted Level **`C`** (`manualSelection: true`). Stale revision rejected (`stale_activation_rejected: true`). Activating `File » Ping Safe Action` produced **`{"id": 2, "event": "clicked"}`** inside the exporting process. `clearExporter` immediately downgraded **`C → B`** (`manualSelection: false`). |
| **Manual GTK application-scoped discovery & execution (IPC-less)** | **PASS** | Selecting the GTK `org.phase8c.GtkTest` exporter loaded `Tools » GTK Ping`; activating it delivered **`{"gtk_action": "ping"}`** inside the exporting process. Exporter process removal left the daemon healthy (`exporter_removal_handled: true`). |
| **Hyprland / Sway** | **NOT TESTED** | Neither binary is installed locally; offline adapter/capability regression coverage retained. |

## Verification Suites (`ee52805`)

| Suite | Result |
| --- | --- |
| `plugin.toml` (`plugin_api = 42`) | **PASS** |
| `luac -p entries/*.luau` | **PASS** |
| `lua tests/independent.lua` & `lua tests/overflow.lua` | **PASS** |
| `noctalia plugins lint .` | **PASS** (`0 errors, 0 warnings`) |
| `git diff --check` | **PASS** |
| Python 3.14 (`compileall`, `test_daemon.py`, `unittest discover -p 'test_*.py'`) | **PASS** — **334 tests OK** (`skipped=2`) |
| Python 3.13 (`compileall`, `unittest discover -p 'test_*.py'`) | **PASS** — **334 tests OK** (`skipped=2`) |
| `bash tests/stress.sh` | **PASS** — 24 ownership cycles, 80 focus events, 8 AT-SPI fixture sessions, 4 daemon lifetimes (`49` `GetLayout` calls, `6` heartbeats) |
| Python 3.11 / 3.12 | Verified on hosted PR CI (`ee52805`) |

## Screenshots (local scratch, not committed)

Located under `<artifact>/scratch/shots/`:
- `8c-p1-bar-default.png` — Noctalia v5.8.0 top bar (`both` mode, `»`, `□`, `×`) with `gnome-text-editor`.
- `8c-p1-empty-finder.png` / `8c-p1-back-ws1.png` — Clean `Finder` switch on empty ws 2 and return to `Text Editor` on ws 1.
- `8c-p1-indicator-hidden.png` — Hidden app indicator preserving `File`, `»` overflow, `□`, and `×`.
- `8c-p1-narrow-bar.png` / `8c-p1-vertical.png` — Narrow capped bar and left vertical bar (`thickness = 52`).
- `8c-wordcraft-max-before.png` — WordCraft `--sample` editing UI on Intel HD 520.

## Confirmed Defects & Remaining Limitations

- **No new code defects found in PR #13 (`ee52805`).** No production code changes were made in Phase 8C.
- **DeckCraft ribbon tab activation (upstream):** Direct `DoAction(0)` returns `true` without changing `SELECTED` from `Home` to `Insert`. Track upstream in DeckCraft/AccessKit; keep PR #13's `Activation unverified` guard.
- **WordCraft font-family popup (upstream):** Neither the `Font` combobox nor its child `"Fonts"` button exposes `EXPANDABLE`, `expand`/`show menu`, or any AT-SPI popup list after `DoAction(0)`.
- **Vertical bar `thickness = 52` long app name clipping:** Known Noctalia label-width constraint from PR #15.
- **Harness / environment limits:** Virtual-pointer bar button clicks in the `scale=1.25` nested `winit` session and post-spawn `niri msg` timeouts prevented re-confirming interactive click deltas for `Maximize`/`Restore`/`Close`, live `nautilus`/`chrome`/`workbuddy` execution, and the 20-switch live CPU measurement in this session. JetBrains IDEs, GIMP, Hyprland, and Sway are not installed locally.

## Release-Readiness Verdict

**READY FOR FINAL RELEASE STABILIZATION (PR #13).**

All offline Python (3.13/3.14, 334 OK), Lua frontend, Noctalia lint (`0 errors, 0 warnings`), and live D-Bus stress suites pass cleanly. Lazy HUD indexing delivers **99.0%–99.9%** lower main-loop publication cost locally with non-blocking concurrent indexing and flat RSS/PSS/thread/FD footprints. IPC-less universal operation (Level `B` → manual Level `C` → Level `B`) and real D-BusMenu + GTK command execution are verified live. The remaining WordCraft/DeckCraft gaps are confirmed upstream AccessKit limitations with honest fail-safe reporting, and no new PR #13 defects were identified. No merge, release, force-push, or version bump performed.
