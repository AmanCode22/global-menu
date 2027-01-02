# Phase 8B.3 Report — Final Integrated Desktop Acceptance

1 January 2027 · PR #13 · `feature/wayland-menu-discovery` · plugin API `42`

Baseline: `83b210c2519f86da01c587322fe9d08fd80b5c7a` (PR #15 appearance controls & window buttons + PR #16 keyboard-first HUD command palette integrated into PR #13). Preserves plugin API `42`, Phase 7D.1 security protections, adaptive probe scheduling, compositor independence, explicit user mappings, Discovery Shield, and your primary desktop session.

## Commits

| Commit | Summary |
| --- | --- |
| `7e71d2b` | `compat_setup`: allow and emit narrow `--talk-name=org.a11y.Bus` alongside `--force-renderer-accessibility` for Chromium/Electron Flatpaks (still rejects `--talk-name=*` and all other bus names); updated & added regressions in `daemon/test_phase8b1.py`. |
| *(this commit)* | `PHASE8B3_REPORT.md` documenting integrated GPU desktop acceptance, root-cause findings, screenshots, verification suites, and remaining limitations. |

## Environment & isolation

- **Host:** HP Pavilion x360, Intel Core i3-6100U, Intel HD 520 (`/dev/dri/renderD128`), 8 GB RAM, Fedora 44, **`niri 26.12 (916ab0a)`**, **`noctalia v5.8.0 (1da7c40)`**, Flatpak `1.18.6`.
- **Isolation:** Every live test ran inside a fresh GPU-backed nested Niri (`winit` on outer `wayland-1` with isolated `XDG_RUNTIME_DIR`, `niri.*.sock`, `wayland-1`), private `dbus-run-session`, private `/usr/libexec/at-spi-bus-launcher --launch-immediately` + `/usr/libexec/at-spi2-registryd` (preserving `DBUS_SESSION_BUS_ADDRESS` and exporting `AT_SPI_BUS_ADDRESS`), isolated `HOME` / `XDG_*` / plugin `data` dirs, and `DISPLAY`/`XAUTHORITY` unset (except explicit WorkBuddy XWayland checks targeting nested Niri's own `xwayland-satellite` display).
- **Primary desktop & user config untouched:** Verified SHA-256/existence before and after Notion Flatpak tests (`primary_user_untouched: true`). Primary `~/.local/share/applications`, `~/.local/share/flatpak/overrides`, and `~/.local/state/noctalia` were never modified.
- **Legcord:** Excluded per instructions (`NOT TESTED`). **Mousepad:** Not installed on this host (`NOT TESTED`).

## 1. Confirmed defect & fix (`7e71d2b`)

- **Chromium/Electron Flatpak did not register on AT-SPI without `--talk-name=org.a11y.Bus` (`daemon/compat_setup.py`)**
  - **Root cause verified live on `com.notion.app.desktop.notion`:** Inside Flatpak, `/run/flatpak/at-spi-bus` was mounted and `AT_SPI_BUS_ADDRESS=unix:path=/run/flatpak/at-spi-bus` was set, yet `org.a11y.Bus` on the filtered session bus returned `ServiceUnknown`. With `IsEnabled=True` + `--force-renderer-accessibility` alone, Notion **never** registered in `at-spi2-registryd`. Adding only the narrow `--talk-name=org.a11y.Bus` caused Notion to register immediately (`{"name": "Notion", "toolkit": "Chromium", "children": 1}`).
  - **Fix:** Added `FLATPAK_A11Y_TALK = '--talk-name=org.a11y.Bus'`, allowed **only** that exact token in `_flatpak_run_app_index()` (all other `--talk-name` values including `--talk-name=*` and `--talk-name=org.freedesktop.Flatpak` remain rejected), and inserted it before `app_id` when `renderer=True` (keeping `--a11y-bus` when the proxy socket is absent and `--force-renderer-accessibility` after `app_id`).
  - **Regression coverage:** Added `test_flatpak_rejects_arbitrary_talk_name` and updated Flatpak rewrite assertions in `daemon/test_phase8b1.py`.

## 2. Notion Flatpak (`com.notion.app.desktop.notion`) end-to-end

Executed with `FLATPAK_USER_DIR` read-only at the installed user Flatpak and `XDG_DATA_HOME` / `HOME` strictly inside a temp dir, with both `at-spi-bus-launcher` and `at-spi2-registryd` active.

| Stage | Status | Evidence |
| --- | --- | --- |
| Normal launch (no flags) | **PASS** | Mapped on GPU; `has_flatpak_atspi_bus: true`, `toolkit: ["chromium_electron", false]`, `a11yBusAvailable: true`, `a11yEnabled: false`, `runtimeActivatable: true`, `setupSupported: true`, `setupMethod: "desktop_entry"`. `atspi_apps` contained only `xdg-desktop-portal-gtk` (`Notion` absent). |
| Runtime a11y activation (`activateRuntimeA11y`) | **PASS** | Returned `{"type": "compatibility-result", "ok": true, "a11yEnabled": true, "scope": "session"}` (Phase 8B.2 `64d70ad` `'ssv'` fix verified end-to-end through the daemon). |
| Compatibility Setup (`applyCompatibility`) | **PASS** | Wrote strictly to `<tmp>/home/.local/share/applications/com.notion.app.desktop.notion.desktop`: `/usr/bin/flatpak run --branch=stable --arch=x86_64 --command=electron-wrapper --file-forwarding --talk-name=org.a11y.Bus com.notion.app.desktop.notion --force-renderer-accessibility @@u %u @@`. Returned `status: "applied"`, `restartRequired: true`, `functionalityVerified: false`. |
| Relaunch via rewritten `Exec=` | **PASS** | `toolkit: ["chromium_electron", true]` (space-joined `argv[0]` fix verified live). **`atspi_apps` now included `{"name": "Notion", "pid": 67255, "toolkit": "Chromium", "children": 1}`!** Frame dump showed `application "Notion" → frame "Log in" → panel → Close / Minimize / Maximize / Restore / webview`. Post-relaunch assessment honestly remained `status: "verification_required"`, `functionalityVerified: false` (never claimed `ready` without a verified workspace menu). |
| Authenticated workspace menu & command execution | **NOT TESTED** | Login-gated inside isolated `HOME`; primary Notion profile intentionally not accessed. |
| Exact restore (`restoreCompatibility`) | **PASS** | Returned `status: "restored"`; temp override removed; `leftover_backups: []`. |
| Pre-existing override & external edit protection | **PASS** | Pre-existing user override restored byte-for-byte (`restored_exact_bytes: true`); externally edited override rejected (`user_modified`). |
| Primary user untouched | **PASS** | `primary_user_untouched: true`. |

## 3. Application compatibility matrix (real GPU nested Niri 26.12)

| Application | Backend / Packaging | Status | Observed evidence & command effects |
| --- | --- | --- | --- |
| **Notion** (`com.notion.app.desktop.notion`) | Flatpak / Wayland | **PASS (login)** / **NOT TESTED (workspace)** | Full Compatibility Setup → relaunch registered `Notion` (`Chromium`, `children: 1`) on AT-SPI; `verification_required` honestly preserved; exact restore & user-edit protection verified. |
| **WordCraft** (`ai.storyteller.wordcraft --sample`) | AccessKit / Wayland | **PASS (discovery)** / **PARTIAL (execution)** | Rendered crisp full editing UI (`8b3-wordcraft-sample.png`). Generic AT-SPI discovery succeeded with **zero hardcoded names**: `source: "atspi"`, `status: "Ready"`, **10 menus** (`Tabs` [7, `Home` checked], `View` [2], `Clipboard`, `Font`, `Paragraph`, `Paragraph Tools`, `Styles`, `Editing` [3], `Voice` [disabled], `Editor`), **29 items**, `checked: 1`, `disabled: 1`. Discovery Shield progressed `22/30 → 30/30 → Ready`. At tiled width WordCraft collapsed `Clipboard/Font/Paragraph/Styles` into single dropdown buttons; ribbon switching & font expansion not executed in this pass. |
| **DeckCraft** (`deckcraft --sample`) | AccessKit / Wayland | **PASS (discovery & cache)** / **FAIL (activation)** | Rendered crisp full editing UI (`8b3-deckcraft-sample.png`). Generic AT-SPI discovery succeeded: `source: "atspi"`, `status: "Ready"`, **10 menus** (`Tabs` [11, `Home` checked], `View` [2], `Clipboard` [4], `Slides` [4], **`Font` [15]**, `Paragraph` [14], `Picture`, `Drawing` [7], `Editing` [4 incl. `Replace Fonts…`], `Design Ideas`), **73 items**, `checked: 1`, `disabled: 35`. **Structural cache reuse passed on restart** (`reopen`: `source: "atspi"`, `top_count: 10`, `discovery_events: 0`, disk cache `accessible/<sha256>.json`). However, activating `Tabs › Insert` and `View › Zoom In` returned `command-result: {ok: false}` with `before_checked == after_checked == ["Home"]` and unchanged screenshot pixels (`e4be6ac244a4`). |
| **ArtCraft Launcher** (`ai.storyteller.artcraft-launcher`) | AccessKit / Wayland | **PASS (discovery)** | Generic AT-SPI discovery succeeded: `source: "atspi"`, `status: "Ready"`, **1 menu** (`Tools`: `Minimize`, `Maximize`, `Close`, `Settings`), Discovery Shield progressed `1/5 → 5/5 → Ready`. Command execution not tested. |
| **WorkBuddy AI** (`/opt/WorkBuddy AI/workbuddyai`) | D-BusMenu / isolated `xwayland-satellite` | **PASS (manual Level C)** | Auto-adopt stayed off (`auto_source: "none"`, `pid: null`). Explicit `discoverExporters` found `dbusmenu` at `:1.3` `/com/canonical/menu/400004`. `selectExporter` promoted **Capability Level `C`** (`status: "Manual native exporter"`) and loaded all **5 real menus** (`WorkBuddy AI` [11], `Edit` [7], `View` [5], `Window` [5], `Help` [5]). Stale activation (`wb-stale`) was rejected (`command-result: {ok: false}`). `clearExporter` reset `source: "none"` (note: `capabilities` event remained `"C"` until next resolve). Native command click effect not executed. |
| **Nautilus** (`org.gnome.Nautilus`) | Shortcut / Wayland | **PASS** | `File › New Tab (Ctrl+T)` → `command-result: {ok: true}`, **`pixels_changed: true`**. |
| **Firefox** (`org.mozilla.firefox`) | Shortcut / Wayland | **PASS** | `File › New Window (Ctrl+N)` → `command-result: {ok: true}`, **`wins_changed: true`** (`[] → [[2, "Mozilla Firefox"]]`). |
| **Google Chrome** (`google-chrome-stable`) | Shortcut / Wayland | **PARTIAL** | `File › New Window (Ctrl+n)` → `command-result: {ok: true}` (9 menus loaded); `niri msg` window list returned `[]` during that capture so visual/window-count delta was unconfirmed. |
| **GNOME Text Editor** (`org.gnome.TextEditor`) | Shortcut / Wayland | **PARTIAL** | Loaded 7 menus cleanly in live runs and inside Noctalia v5.8.0 (`8b3-noc-02-both-controls.png`); test target labels did not match `New Tab`/`Sidebar` and later run timed out before menu emit. |
| **Mousepad** | — | **NOT TESTED** | Not installed on this host. |
| **Legcord** | — | **NOT TESTED** | Excluded per instructions. |

## 4. Integrated Noctalia v5.8.0 frontend

- **Plugin loading:** Isolated `noctalia v5.8.0 (1da7c40)` on GPU nested Niri 26.12 (`settings.toml` validated via `noctalia config validate` → `✓ Config is valid`) reported `amancode22/global-menu [local-8b3] 1.7.0 enabled` and `loaded plugin 'amancode22/global-menu' (6 entries)` with zero Lua errors.
- **Live screenshots captured locally** (under `<artifact>/scratch/shots/`, not committed):
  - `8b3-wordcraft-sample.png` — WordCraft editing ribbon & document on Intel HD 520.
  - `8b3-deckcraft-sample.png` — DeckCraft editing ribbon & slide canvas on Intel HD 520.
  - `8b3-noc-02-both-controls.png` — Live Noctalia v5.8.0 top bar rendering Global Menu (`apple` glyph, folder icon, `File`, `»` overflow) alongside `org.gnome.TextEditor`.
  - `8b3-noc-05-empty-finder.png` — Empty workspace 2 on Noctalia v5.8.0 showing Finder menu bar.
- **Note on CLI config/launcher hooks:** `noctalia msg launcher` is not a valid subcommand in `v5.8.0`, and `[plugins.config]` logged `unknown setting` (warning only). Existing PR #15 & #16 screenshot sets (`docs/pr15-acceptance/`, `PR15_ACCEPTANCE_REPORT.md`, `PR16_ACCEPTANCE_REPORT.md`) plus `tests/independent.lua` / `tests/overflow.lua` cover icon modes, window buttons, vertical/narrow bars, fractional scale `1.25×`, `/hud` fuzzy/initials/shortcut search, `/menuhud` submenu browsing, and deferred `"Verify on use"` rendering.
- **Minor polish observed:** In `8b3-noc-02-both-controls.png`, the app indicator showed the folder icon (`Finder`) while `org.gnome.TextEditor` was open (likely still awaiting initial window match or focus handoff from dismissed `gcr-prompter`), and `clearExporter` did not immediately re-emit `capabilities` with level downgraded from `C`.

## 5. Verification suites

| Suite | Result |
| --- | --- |
| `plugin.toml` metadata | **PASS** — `plugin_api = 42` |
| `luac -p entries/*.luau` | **PASS** |
| `lua tests/independent.lua` & `lua tests/overflow.lua` | **PASS** |
| `noctalia plugins lint .` | **PASS** — `0 errors, 0 warnings` |
| `git diff --check` | **PASS** |
| Python 3.14 (`compileall`, `test_daemon.py`, `unittest discover -p 'test_*.py'`) | **PASS** — **309 tests OK** (`skipped=2`) |
| Python 3.13 (`compileall`, `unittest discover -p 'test_*.py'`) | **PASS** — **309 tests OK** (`skipped=2`) |
| `bash tests/stress.sh` | **PASS** — 24 ownership cycles, 80 simulated focus events, 8 AT-SPI fixture sessions, 4 daemon lifetimes (`49` `GetLayout` calls, `6` heartbeats) |
| Python 3.11 / 3.12 | Delegated to hosted PR workflows after push |

## 6. Remaining limitations & follow-ups

1. **DeckCraft AccessKit activation (`command-result: {ok: false}`):** Generic discovery and structural cache reuse work cleanly (`73` items, `10` menus), and `Tabs › Insert` / `View › Zoom In` returned `command-result: {ok: false}` with no trace line written after `publish` — investigate the exact rejection inside `handle_command` / `restored()` (likely `self._revision_error` or `self._tracked_placement` timing after `niri` focus/AT-SPI events) in a targeted follow-up.
2. **Authenticated Notion workspace menus:** Login-gated inside isolated `HOME`; verify live workspace menus and command execution once tested in an authenticated profile.
3. **WorkBuddy AI live menu action click** & immediate `capabilities` re-emission on `clearExporter`.
4. **WordCraft maximized font dropdown expansion** (tiled width collapsed `Font` into a single dropdown button).
5. **Minor polish:** Normalize Chrome shortcut JSON lowercase letters (`Ctrl+t` vs `Ctrl+T`); note `mousepad` is not installed locally and `legcord` was excluded.
