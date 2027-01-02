# Phase 8A Report — Real Desktop Acceptance and Application Compatibility

29 December 2026 · PR #13 · `feature/wayland-menu-discovery` · plugin API 42

Baseline: `6fbb4ad` (`Phase 7D.6.1`). Preserves plugin API `42`, compositor
independence, explicit user mappings, Discovery Shield, adaptive probe
scheduling and all Phase 7D.1 security protections.

## Commits

| Commit | Summary |
| --- | --- |
| `76d1aae` | **P0 fix:** initialize `self.mapping = None` in `GlobalMenuDaemon.__init__()` (fixed immediate startup crash introduced in `6fbb4ad`) |
| `6c718fc` | Normalize `accel_label()` keysyms (preserve literal `+` on `Ctrl++`, `Return`→`Enter`, `ISO_Left_Tab`→`Shift+Tab`), fix indeterminate D-BusMenu `toggle-state = -1`, guard `get_shorcut()`, widen `DbusMenuReader` lazy submenu budget from `0.5 s` to `2.0 s`, add `daemon/test_phase8a.py` |
| `36af9ca` | Expose manual native exporter selector in `buildFinderMenu()` when no focused window exists, allow `manualNative` activation while `finder` is true, and show exporter label in `entries/widget.luau` |
| *(next)* | Update `tests/dbus_stress.py` `lifecycle()` for Phase 7D.6.1's explicit Level C flow + `PHASE8A_REPORT.md` |

## Confirmed defects & fixes

1. **P0 Daemon startup crash on `6fbb4ad` (`daemon/globalmenu_daemon.py`)**:
   - `_features()` referenced `self.mapping` during `setup()` → `_emit_hello()`
     before `resolve()` had ever run, crashing immediately with
     `AttributeError: 'GlobalMenuDaemon' object has no attribute 'mapping'`.
   - Fixed by initializing `self.mapping = None` in `__init__()` and adding a
     fresh-instance regression test in `daemon/test_phase8a.py`.
2. **Manual exporter selector unreachable without a focused window
   (`entries/panel.luau`, `entries/widget.luau`)**:
   - Previously `buildAppMenu()` was the only surface rendering
     "Find native menu exporters", so Level C/D environments with no focused
     application had no way to reach it.
   - Extracted `appendExporterSelection()`, rendered it in both `buildAppMenu()`
     and `buildFinderMenu()`, refreshed `MODE_FINDER` on `nativeExporters`
     updates, permitted `manualNative` activation while `finder` is true, and
     kept the manual exporter name visible in `widget.luau`.
3. **Accelerator keysym display bugs (`daemon/globalmenu_daemon.py`)**:
   - Real GTK4 output (`nautilus`) showed `Ctrl+Return` / `Shift+Return`.
   - `accel_label()` also stripped literal trailing `+` keysyms (`<Ctrl>plus` →
     `Ctrl+` instead of `Ctrl++`).
   - Normalized common X11/GTK/D-BusMenu keysyms (`Return`/`KP_Enter` → `Enter`,
     `BackSpace` → `Backspace`, `Escape` → `Esc`, `ISO_Left_Tab` → `Shift+Tab`,
     punctuation keysyms) while preserving existing `Page Up` expectations.
4. **Indeterminate D-BusMenu toggle state & `shortcut` guard (`daemon/menu_item.py`)**:
   - `update_props()` used `bool(props.get('toggle-state'))`, marking
     indeterminate (`-1`) items as checked. Changed to `== 1`.
   - Guarded `get_shorcut()` against non-list or empty inner sequences `[[]]`.
5. **Truncated lazy Electron submenus (`daemon/menureader.py`)**:
   - Widened overall lazy submenu budget from `0.5 s` to `2.0 s` while keeping
     per-call `CLIENT_TIMEOUT = 0.5 s` and immediate `lazy_guard()` abort.
6. **`tests/dbus_stress.py` `lifecycle()` drift from `6fbb4ad`**:
   - Phase 7D.6.1 intentionally stopped `bus_worker.native()` from implicitly
     adopting an unverified registrar export when `pid is None`. Updated
     `lifecycle()` to use explicit Level C `discoverExporters` → `selectExporter`.

## Installed application inventory (HP Pavilion x360, Fedora 44)

- **Installed RPM / local binaries:** `google-chrome-stable`, `wordcraft`,
  `deckcraft`, `artcraft-launcher`, `workbuddyai` (`/opt/WorkBuddy AI`),
  `gnome-text-editor`, `firefox`, `zed`, `nautilus`, `loupe`, `mpv`,
  `onlyoffice-desktopeditors` (`/opt/onlyoffice`), `qoder`, `zcode`.
- **AppImages:** `audioshare_companion.appimage`, `legcord.AppImage`,
  `anythingllm.appimage`, `arduino_ide.appimage`, `freebuff.appimage`,
  `vysetv.appimage`, `ExcaliApp`.
- **Flatpaks:** `Zen`, `Flatseal`, `Mimic`, `BoxBuddy`, `EngPlayer`,
  `Warehouse`, `Varia`, `Notejot`, `Gear Lever`, `LocalSend`, `PolyMC`,
  `PPSSPP`, `Junction`.
- **Not installed:** `mousepad`, `notion`, `featherpad`, `libreoffice`,
  `geany`, `kate`, `code`.

## Per-application compatibility matrix (isolated nested Niri 26.04)

All live runs used private Xvfb (`:98`), nested Niri 26.04 (`pixman`), private
`dbus-run-session`, isolated `HOME`/`XDG_*`, and never touched the primary
desktop.

| Application | Toolkit / Backend | Status | Result & evidence |
| --- | --- | --- | --- |
| **GNOME Text Editor** | GTK4 (`shortcut`) | **PASS** | `org.gnome.TextEditor`, 7 menus (`File..Help`), `hud_ok: true`, `Ctrl+T/O/K/S/Shift+S`, `F9` |
| **Nautilus** | GTK4 (`shortcut`) | **PASS** | `org.gnome.Nautilus`, 6 menus (`File..Help`), `hud_ok: true`; surfaced `Ctrl+Return` accel fix |
| **Loupe** | GTK4 (`shortcut`) | **PASS** | `org.gnome.Loupe`, 5 menus (`File..Help`), `hud_ok: true` |
| **Firefox** | Gecko (`shortcut`) | **PASS** | `org.mozilla.firefox`, Level A (`full`), 9 menus (`File..Help`), `hud_ok: true` |
| **Google Chrome** | Chromium (`shortcut`) | **PASS** | With `--password-store=basic`: `google-chrome`, 9 menus (`File..Help`), `hud_ok: true` (without flag, `gcr-prompter` stole focus in keyring-less session) |
| **Zed** | GPUI (`shortcut`) | **PASS** | `dev.zed.Zed`, 6 menus (`File..Window`), `hud_ok: true` |
| **WorkBuddy AI** | Electron (`dbusmenu`) | **PARTIAL** | Real `com.canonical.dbusmenu` exporter detected at `:1.3` `/com/canonical/menu/400003` via `discoverExporters`; window remained unmapped inside 12 s under software `pixman` |
| **WordCraft** | Rust / AccessKit | **BLOCKED** | Booted command board on `llvmpipe` Vulkan, did not present a Wayland window inside 10 s under headless Xvfb/`pixman` |
| **DeckCraft** | Rust / AccessKit | **BLOCKED** | Booted command board on `llvmpipe` Vulkan, did not present a Wayland window inside 10 s under headless Xvfb/`pixman` |
| **OnlyOffice Desktop Editors** | Qt / X11 | **BLOCKED** | Did not map a native Wayland window inside 9 s under headless Xvfb/`pixman` (VA-API / GTK locale warnings) |
| **ArtCraft / Legcord / Audio Share / Flatpaks** | Various | **NOT TESTED** | Not probed interactively inside this headless run; verify on real GPU session |
| **Mousepad / Notion / FeatherPad / LibreOffice / Geany / Kate / VS Code** | Various | **NOT TESTED** | Not installed on this host |

## Universal backend & Level C acceptance (zero Wayland / zero compositor IPC)

Ran a live standalone private `dbus-run-session` test with
`WAYLAND_DISPLAY='nonexistent-wayland-8a'`, all compositor IPC env vars unset,
and a real `com.canonical.dbusmenu` service exporting `/MenuBar`:

- `discoverExporters` → `{"ok": true}` (found the exporter)
- `selectExporter` → `{"ok": true}` (promoted capability level to **`C`**)
- `activate` (`File  »  TriggerEffect`) → `{"ok": true}`
- **Observed application effect:** `[{"id": 2, "event": "clicked"}]` logged
  inside the exporting process itself
- `clearExporter` → `{"ok": true}` (restored capability level to **`D`**)

## Verification suites

- **Python 3.14 (host):** `compileall`, `test_daemon.py`,
  `unittest discover -p 'test_*.py'` — **282 tests OK** (2 opt-in live tests
  skipped during discovery).
- **Python 3.13 (host):** `compileall`, `test_daemon.py`,
  `unittest discover -p 'test_*.py'` — **282 tests OK** (2 opt-in live tests
  skipped during discovery).
- **Lua / Noctalia:** `luac -p entries/*.luau`, `tests/independent.lua`,
  `tests/overflow.lua`, `noctalia plugins lint .` — **0 errors, 0 warnings**.
- **Isolated D-Bus stress (`bash tests/stress.sh`):** **passed** (`4 daemon
  lifetimes, real GetLayout calls 49 and 6 heartbeats passed`).

## Performance (solo 230 ms occupied-workspace burst, nested Niri 26.04)

| Phase | Elapsed (s) | CPU (s) | CPU (% of 1 core) | Idle CPU | HUD median / p95 (ms) | RSS Δ (KiB) | Threads | FDs | Single-window discovery (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: |
| 7D.2 baseline | 6.711 | 4.98 | **74.20%** | 0.00% | 1.95 / 2.84 | +128 | 5→5 | 17→17 | — |
| 7D.3 mean (3 runs) | 6.263 | 1.12 | **17.85%** | 0.00%–0.33% | 1.37–2.06 / 1.93–2.77 | +116–+128 | 5→5 | 17→17 | 339.6 |
| 7D.5 solo | 6.322 | 1.15 | **18.19%** | 0.00% | 1.89 / 2.60 | +44 | 5→5 | 17→17 | 505.5 |
| 7D.6 solo | 6.300 | 1.13 | **17.94%** | 0.00% | 1.69 / 1.94 | +56 | 5→5 | 17→17 | 365.6 |
| **8A solo** | **6.147** | **0.91** | **14.80%** | **0.00%** | **1.54 / 1.86** | **+52** | **5→5** | **17→17** | **356.7** |

Phase 8A achieves **−80.1% CPU % / −81.7% CPU time** vs the Phase 7D.2 baseline,
with `0.00%` idle CPU, `1.54 ms` warm HUD median (`1.86 ms` p95), `+52 KiB`
RSS delta, stable threads (`5→5`) and FDs (`17→17`), and `probe_complete: 1`.

## Remaining limitations & release blockers

- **Fixed blocker:** `6fbb4ad` crashed on startup (`self.mapping`
  uninitialized); resolved in `76d1aae`.
- **Headless Vulkan / X11 limits:** `wordcraft`, `deckcraft`, `onlyoffice`,
  and `workbuddy` window presentation could not complete inside software
  `pixman`/`llvmpipe` Xvfb timeouts; interactive verification of WordCraft
  ribbon/font dropdowns, DeckCraft surfaces, and live Noctalia visual plugin
  screenshots on real Intel HD 520 hardware remains recommended.
- **Uninstalled apps:** `mousepad`, `notion`, `featherpad`, `libreoffice`,
  `geany`, `kate`, and `code` are not installed on this host.
- **No `wlr` ↔ `ext` mapping on Niri/Sway** and no mapping protocol on
  Umbriel; Hyprland/Sway/Umbriel binaries are not installed locally.
- **Python 3.11 & 3.12:** covered by hosted PR workflows.
- **PR status:** Keep PR #13 open for hosted CI and real-GPU verification of
  Craft/WorkBuddy UI surfaces. No force-push, merge, or release performed.
