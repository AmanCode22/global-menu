# PR #15 Desktop Acceptance Report

- **Repository:** `AmanCode22/global-menu`
- **Branch:** `feat/customizable-menu-appearance`
- **Baseline commit:** `bccc131`
- **Plugin API:** `42` (preserved)
- **Hosted CI baseline:** all five jobs passed
- **Scope:** PR #15 only (PR #13 and #16 untouched; primary desktop never modified or restarted)

## Test Environment

Isolated GPU-backed nested Wayland session with dedicated `XDG_RUNTIME_DIR`, `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME`, `XDG_DATA_HOME`, and private `dbus-run-session`:

- **Compositor:** `niri 26.12 (916ab0a)` (nested `winit` backend, render node `/dev/dri/renderD128`)
- **Shell:** `noctalia v5.8.0 (1da7c40)` on OpenGL ES 3.2 (`Mesa Intel(R) HD Graphics 520 (SKL GT2)`)
- **Output:** `935x970 @ 60 Hz`, logical `748x776`, fractional scale `1.25`
- **Plugin source:** symlinked directly to `/home/aman/Documents/global-menu`
- **Daemon:** `globalmenu_daemon.py` running in isolated session (`toplevels=true`, `fullscreen=true`, `wtype=true`, `registrar=true`, `shortcuts=293`)
- **Input automation:** `zwlr_virtual_pointer_manager_v1` virtual pointer helper on the nested socket
- **Installed apps tested:**
  - Native: `org.gnome.Ptyxis` (`ptyxis -s`), `org.gnome.TextEditor` (`gnome-text-editor --standalone`), `gtk3-demo`, plus a temporary GTK3 `Gtk.Application` + `GMenu` app (`pr15.native`) exporting native `File`, `Window` (`Zoom`), and `Help` menus
  - Flatpak: `com.github.tchx84.Flatseal`
  - AppImage: `audioshare-companion` (`/home/aman/AppImages/audioshare_companion.appimage` with `Icon=/home/aman/AppImages/.icons/audioshare_companion`)
  - Missing icon: `pr15.noicon` (`.desktop` referencing `Icon=pr15-definitely-missing-icon-xyz-999` in isolated `XDG_DATA_DIRS`)

## Acceptance Matrix

| Requirement | Result | Evidence & Notes |
| --- | --- | --- |
| Generated Window and Session menus hidden by default | **PASS** | `org.gnome.Ptyxis` (`01`), `gtk3-demo`, `com.github.tchx84.Flatseal` (`08`), and `audioshare-companion` (`09`) hide generated `Window` and `Session` menus when `show_fallback_window=false` and `show_fallback_session=false`. |
| Native menus preserved | **PASS** | `pr15.native` exports native `File`, `Window` (`Zoom`), and `Help`. With `show_fallback_window=false`, `Window` shows `Zoom` only (`12`). With `show_fallback_window=true`, `Window Controls >` is added alongside `Zoom` without replacing it (`13`). |
| Correct icons for native, Flatpak, and AppImage apps | **PASS** | Verified crisp real app icons for native (`01`, `07`), Flatpak (`08`), and AppImage (`09`). |
| Icon, name, both, and hidden modes | **PASS** | Verified `icon` (`01`), `name` (`02`), `both` (`03`), and `hidden` (`04`) modes live in the bar. |
| Icon theme changes and missing-icon fallback | **PASS (fixed)** | Missing-icon app renders the fallback `apps` glyph (`11`). After fixing cache refresh (Defect #2), switching `Adwaita` → `Papirus-Dark` → `breeze-dark` → `Papirus` updates the bar icon and popup cache automatically without plugin reload (`19`, `17`, `18`). |
| Maximize/Restore and Close Window buttons with observed effects | **PASS** | Verified placement `after` (`05`) and `before` (`06`). On `Flatseal`, clicking Maximize changed geometry `[362.4, 726.4]` → `[748.0, 742.4]` and toggled the glyph/tooltip to `Restore` (`10`); clicking Restore returned `[362.4, 726.4]`. Clicking Close on `audioshare-companion` closed window 7 and returned focus to window 6. Niri ignored the Minimize request; the new direct Minimize button has been removed in the follow-up. |
| Unsupported window operations hidden or disabled | **PASS** | Verified in `tests/independent.lua` and `widget.luau`/`menutree.luau`: bar buttons disappear when `toplevels ~= true`, `desktop == true`, `finderShown`, or `win.minimized == true`; `Fullscreen` is disabled when `features.fullscreen ~= true`. |
| Rapid A→B→A focus changes and stale button rejection | **PASS** | Rapid focus cycling (`4 → 6 → 4 → 5 → 7 → 4 → 6 → 4` at 80 ms intervals) settled cleanly on `Text Editor` with matching icon and menus. Stale `menuId` / `windowId` / `epoch` button dispatches are rejected in both frontend and daemon (`test_daemon.py` + `tests/independent.lua`). One live `Maximize` click on `audioshare-companion` immediately after focus change also exercised the daemon rejection toast (`Maximize could not be activated.`); retry succeeded and maximized. |
| Narrow and vertical bars, fractional scaling, and overflow | **PASS (fixed)** | Fixed vertical `both`-mode stacking (`14`) and explicit `bar_max_width` clamping on narrow outputs (`15`). Verified overflow under `»` on narrow/capped bars (`02`, `03`, `15`) and crisp rendering at `1.25×` output scale × `1.25×` bar scale (`19`). |
| Settings changes while menus are open | **PASS (fixed)** | Fixed live `show_fallback_window` / `show_fallback_session` sync across `noctalia msg config-reload` without restarting the plugin (`12` → `13` → `false`). Replaced per-monitor `togglePanel` close with `panel.close()` inside `panel.luau` so multi-monitor setups cannot double-toggle. |
| Finder and HUD behavior | **PASS** | Switching to empty workspace 2 enters Finder mode; clicking Finder opens `New Finder Window`, `Preferences...`, and `Open Trash` (`16`). `/hud` (`17`) lists flattened app menu items (`File › New Document`, `File › Quit`, `Window › Zoom`, `Help › About`); `/menuhud` (`18`) browses top-level menus (`File ›`, `Window ›`, `Help ›`). |

## Defects Found & Fixed

1. **Stale `show_fallback_window` / `show_fallback_session` across `config-reload` + plugin lint warnings** (`entries/menutree.luau`, `entries/service.luau`, `entries/widget.luau`, `entries/panel.luau`):
   - **Defect:** `entries/menutree.luau` read `show_fallback_window` and `show_fallback_session` directly, causing `noctalia plugins lint` warnings and leaving `entries/panel.luau` with stale values after `noctalia msg config-reload` (reproduced live: `Window Controls` failed to appear on `false → true` and stayed visible on `true → false` until plugin disable/enable). Additionally, `widget.luau` called `noctalia.togglePanel(PANEL_ID)` in its `configRev` watcher, which can cancel itself across multiple monitors.
   - **Fix:** `MenuTree.forApp` accepts an optional `opts` table (`{ showWindow, showSession }`), preserving 4-argument compatibility. `widget.luau` and `service.luau` explicitly read both settings and publish `appearanceConfig` to plugin state; `panel.luau` reads `appearanceConfig` (falling back to `noctalia.getConfig`), watches both `configRev` and `appearanceConfig`, and calls `panel.close()` directly if the open top-level menu disappears. Removed `togglePanel` from `widget.luau`'s `configRev` watcher.
   - **Result:** `noctalia plugins lint .` now passes with **0 errors, 0 warnings**; live `false → true → false` transitions work immediately on `config-reload` without restarting the plugin.

2. **Stale app icon cache on system icon theme change** (`entries/widget.luau`, `entries/panel.luau`):
   - **Defect:** `widget.luau` only cleared its one-entry icon cache on `configRev`, and `panel.luau`'s `iconCache` was never cleared. When Noctalia logged `system icons changed; refreshing icon consumers`, `/hud` updated immediately while the bar pill kept the old icon path.
   - **Fix:** Added a bounded periodic re-check (`ICON_REFRESH_MS = 2000`) in `widget.luau`'s `update()` that re-renders only when `noctalia.appIconPath(...)` returns a different path (preserving the zero-lookup hover cache). Cleared `panel.luau`'s `iconCache` on `onOpen`, `prepareMenu`, and config changes.

3. **Vertical bar `app_indicator = "both"` clipped the app icon** (`entries/widget.luau`):
   - **Defect:** Rendering `[icon, label]` inside `ui.row` on a narrow vertical bar pushed the icon off-screen and clipped the label.
   - **Fix:** Use `ui.column({ gap = 2, align = "center" }, marks)` when `barWidget.isVertical()` is true so the icon stacks cleanly above the label (`14`).

4. **Oversized explicit `bar_max_width` overlapped right-side bar widgets** (`entries/widget.luau`):
   - **Defect:** Setting `bar_max_width = 600` on a `748px` logical bar allowed window buttons to collide behind the clock widget.
   - **Fix:** Clamp explicit `bar_max_width` to `math.min(cfg, math.max(120, math.floor(logical * 0.65)))` when `noctalia.outputs()` reports the output width (`15`), keeping `logical * 0.5` when `bar_max_width == 0`.

## Notes & Limitations

- Nested `niri` `winit` inherits the host output scale (`1.25×`) and ignores output-scale changes in `niri.kdl`; fractional scaling was verified at `1.25×` output scale and combined `1.25×` Noctalia bar scale (`19`).
- On narrow vertical bars (`thickness = 52`), long app names and menu labels still rely on Noctalia's label width constraints (`14`); the indicator icon itself is no longer clipped.
- Niri did not minimize the window in the live test. The follow-up removes the new direct Minimize button and its setting; existing application menu and HUD actions remain unchanged for compatibility with other compositors. Screenshots below document the earlier live acceptance build and may still show the removed button. The follow-up adds an offline regression assertion; live acceptance of the follow-up has not yet been repeated.

## Verification Commands

- `noctalia plugins lint .` → `0 errors, 0 warnings`
- `python3 -m compileall -q daemon && (cd daemon && python3 test_daemon.py)` → `ALL DAEMON TESTS PASSED`
- `lua tests/independent.lua` → all assertions passed (including new tests for live `appearanceConfig` sync, `panel.close()`, `bar_max_width` clamping, vertical `both` stacking, and periodic icon theme refresh)

## Screenshots

| # | Description | Preview |
| --- | --- | --- |
| 01 | Default (`icon` mode, generated Window/Session hidden) — `org.gnome.Ptyxis` | ![Default icon mode](docs/pr15-acceptance/01-default-icon-fallback-hidden.png) |
| 02 | `app_indicator = "name"` with overflow `»` | ![Name mode](docs/pr15-acceptance/02-mode-name.png) |
| 03 | `app_indicator = "both"` (`18px` icon) with overflow `»` | ![Both mode](docs/pr15-acceptance/03-mode-both.png) |
| 04 | `app_indicator = "hidden"` | ![Hidden mode](docs/pr15-acceptance/04-mode-hidden.png) |
| 05 | Window buttons positioned `after` menus | ![Window buttons after](docs/pr15-acceptance/05-window-buttons-after.png) |
| 06 | Window buttons positioned `before` menus | ![Window buttons before](docs/pr15-acceptance/06-window-buttons-before.png) |
| 07 | Native app icon & default width — `org.gnome.TextEditor` | ![Text Editor](docs/pr15-acceptance/07-native-text-editor.png) |
| 08 | Flatpak app icon — `com.github.tchx84.Flatseal` | ![Flatseal](docs/pr15-acceptance/08-flatpak-flatseal.png) |
| 09 | AppImage app icon — `audioshare-companion` | ![AudioShare Companion](docs/pr15-acceptance/09-appimage-audioshare.png) |
| 10 | Observed Maximize effect + `Restore` glyph/tooltip — `Flatseal` | ![Flatseal maximized](docs/pr15-acceptance/10-flatseal-maximized.png) |
| 11 | Missing-icon fallback glyph — `pr15.noicon` | ![Missing icon fallback](docs/pr15-acceptance/11-missing-icon-fallback.png) |
| 12 | Native `Window` menu preserved (`show_fallback_window = false`) | ![Native Window default](docs/pr15-acceptance/12-native-window-default.png) |
| 13 | `Window Controls >` added live after `config-reload` (`show_fallback_window = true`) | ![Native Window controls](docs/pr15-acceptance/13-native-window-controls-reloaded.png) |
| 14 | Vertical bar with stacked icon+label (`both` mode) and window buttons | ![Vertical bar fixed](docs/pr15-acceptance/14-vertical-bar-stacked.png) |
| 15 | Explicit `bar_max_width = 600` clamped on `748px` output (no overlap) | ![Clamped bar width](docs/pr15-acceptance/15-bar-max-width-clamped.png) |
| 16 | Finder mode on empty workspace 2 with Finder menu open | ![Finder menu](docs/pr15-acceptance/16-finder-menu.png) |
| 17 | `/hud` flattened menu search | ![HUD search](docs/pr15-acceptance/17-hud-search.png) |
| 18 | `/menuhud` tree browser | ![Menu HUD browse](docs/pr15-acceptance/18-menuhud-browse.png) |
| 19 | Fractional scaling (`1.25×` output × `1.25×` bar scale) | ![Fractional scale 1.25](docs/pr15-acceptance/19-fractional-scale-1.25.png) |
