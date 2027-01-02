# Phase 8B.2 Report — Real GPU Desktop Acceptance and Zero-Configuration Validation

31 December 2026 · PR #13 · `feature/wayland-menu-discovery` · plugin API `42`

Baseline: `a53bf694f24391fb387bcdbf701e0bb28e9bac4e` (Phase 8B.1.1 independent review). Preserves plugin API `42`, Phase 7D.1 security protections, adaptive probe scheduling, compositor independence, explicit user mappings, Discovery Shield, and your primary desktop session.

## Commits

| Commit | Summary |
| --- | --- |
| `64d70ad` | `compat_setup`: fix `org.a11y.Status.IsEnabled` `Properties.Set` D-Bus wire signature (`variant_level=1`, `signature='ssv'`) and detect `--force-renderer-accessibility` when Electron/zypak space-joins `argv[0]` (respecting `--` and rejecting substring matches); targeted regressions in `daemon/test_phase8b1.py`. |
| *(this commit)* | `PHASE8B2_REPORT.md` documenting real GPU nested Niri acceptance, Notion Flatpak lifecycle, confirmed fixes, suite results, and remaining items. |

## Environment & isolation

- **Host:** HP Pavilion x360, Intel Core i3-6100U, Intel HD 520 (`/dev/dri/renderD128`), 8 GB RAM, Fedora 44, Niri 26.04, Noctalia (API `42`), Flatpak `1.18.6`.
- **Isolation:** Every live test used a fresh GPU-backed nested Niri (`winit` on outer `wayland-1` with isolated `XDG_RUNTIME_DIR`, `niri.*.sock`, and `wayland-1`), private `dbus-run-session`, private `/usr/libexec/at-spi-bus-launcher --launch-immediately` + `/usr/libexec/at-spi2-registryd`, isolated `HOME` / `XDG_*` / plugin `data` dir, and `DISPLAY`/`XAUTHORITY` unset (except explicit `--nested-x11` runs targeting nested Niri's own isolated `xwayland-satellite` socket).
- **Primary desktop & user config untouched:** Verified SHA-256/existence before and after Notion Flatpak tests (`primary_user_untouched: true`). No `flatpak override --user` or `~/.local/share/applications` writes outside temp directories.

## 1. Confirmed real-desktop defects & fixes (`64d70ad`)

1. **`try_runtime_a11y_activation()` failed on real Fedora 44 `at-spi-bus-launcher` (`daemon/compat_setup.py`)**
   - **Observed failure:** During live Notion Flatpak Stage 2 (`activateRuntimeA11y`), `python-dbus` called `Properties.Set('org.a11y.Status', 'IsEnabled', dbus.Boolean(True))` with `introspect=False`, inferring wire signature `'ssb'` instead of `'ssv'`. GDBus rejected it with `org.freedesktop.DBus.Error.UnknownMethod: No such interface "org.freedesktop.DBus.Properties" on object at path /org/a11y/bus`.
   - **Fix:** Construct `dbus.Boolean(True, variant_level=1)` (with `TypeError` fallback for mocked `bool`) and pass `signature='ssv'`.
   - **Live verification:** Re-tested directly against Fedora 44 `/usr/libexec/at-spi-bus-launcher --launch-immediately`: returned `{'ok': True, 'a11yEnabled': True, 'scope': 'session'}`.
2. **`detect_toolkit()` missed `--force-renderer-accessibility` in space-joined `argv[0]` (`daemon/compat_setup.py`)**
   - **Observed failure:** After relaunching Notion Flatpak via the rewritten desktop entry, `/proc/<pid>/cmdline` contained a single NUL-terminated entry `"/app/lib/com.notion.app.desktop.notion/Notion --force-renderer-accessibility"`. `CHROMIUM_A11Y_FLAG in args` returned `False`, risking a false persistent `restart_required` state.
   - **Fix:** Added `_has_renderer_a11y_flag(args)` to inspect whitespace-delimited tokens across `args`, stop at `--`, and reject substring/value forms such as `--force-renderer-accessibility=false`.
   - **Regression coverage:** Added `test_detect_toolkit_space_joined_argv0_and_double_dash` and `signature='ssv'` assertion in `daemon/test_phase8b1.py`.

## 2. Notion Flatpak (`com.notion.app.desktop.notion`) acceptance

Executed end-to-end on real Intel HD 520 GPU nested Niri with `FLATPAK_USER_DIR` pointing read-only at the installed user Flatpak and `XDG_DATA_HOME` / `HOME` strictly inside a temp dir.

| Stage | Status | Evidence |
| --- | --- | --- |
| Desktop entry discovery | **PASS** | Located `('system', 'com.notion.app.desktop.notion.desktop', ...)` through contained Flatpak export symlink; `electron-wrapper` executes `zypak-wrapper "Notion" "$@"`. |
| Stage 1: Normal launch (no flags) | **PARTIAL** | Window mapped on GPU (`app_id: "com.notion.app.desktop.notion"`, isolated login screen `notion-before.png`); `has_flatpak_atspi_bus: true`, `toolkit: ["chromium_electron", false]`, `a11yBusAvailable: true`, `a11yEnabled: false`, `runtimeActivatable: true`, `setupSupported: true`, `setupMethod: "desktop_entry"`. Menu fell back to `fallback` (2 menus: `Window`, `Session`); no account logged in inside isolated `HOME`. |
| Stage 2: Runtime a11y activation | **FAIL → FIXED** | On baseline `a53bf69`, returned `a11y_activation_failed` due to the `'ssb'` vs `'ssv'` bug above. Fixed in `64d70ad` and live-verified against Fedora 44 `at-spi-bus-launcher`. |
| Stage 3: Compatibility Setup write | **PASS** | Wrote override strictly to `<tmp>/home/.local/share/applications/com.notion.app.desktop.notion.desktop`. Preserved CRLF, `--branch`, `--arch`, `--command=electron-wrapper`, `--file-forwarding`, `@@u %u @@`, `Icon=`, `MimeType=`, `X-Flatpak=`. Correctly omitted `--a11y-bus` because `/run/flatpak/at-spi-bus` was already present, and placed `--force-renderer-accessibility` after `com.notion.app.desktop.notion`. Unit check with `enable_bus=True` confirmed `--a11y-bus` is placed before the app ID and idempotency returns `changed=False`. |
| Stage 4: Relaunch via rewritten `Exec=` | **PARTIAL** | Window mapped on GPU (`notion-after.png`) with `"/app/lib/com.notion.app.desktop.notion/Notion --force-renderer-accessibility"` in `/proc/<pid>/cmdline`; `hud_ok: true`. Post-apply assessment correctly reported `setupApplied: true`, `functionalityVerified: false`, `status: "verification_required"` (never falsely claimed `ready`). AT-SPI tree was empty during this pre-fix run because `at-spi2-registryd` was not yet started in that harness and `IsEnabled` remained `false`. |
| Stage 5: Exact restore | **PASS** | `restoreCompatibility` returned `{'ok': True, 'status': 'restored', 'method': 'desktop_entry'}`; temp override deleted; `leftover_backups: []`. |
| Stage 6: Edge cases | **PASS** | Pre-existing user override restored byte-for-byte (`restored_exact_bytes: true`); externally edited override rejected (`mod_restore: {'ok': False, 'error': 'user_modified'}`, `mod_assess_status: 'user_modified'`, `mod_assess_user_modified: true`). |
| Primary user untouched | **PASS** | `primary_user_untouched: true` (real `~/.local/share/applications` and `~/.local/share/flatpak/overrides` unchanged). |

## 3. Real GPU-backed application compatibility matrix

All apps below ran on Intel HD 520 GPU nested Niri 26.04 with private D-Bus and private AT-SPI bus + `at-spi2-registryd` (`org.a11y.Status.IsEnabled=True`).

| Application | Display / Packaging | Status | Observed evidence |
| --- | --- | --- | --- |
| **Notion** (`com.notion.app.desktop.notion`) | Wayland / Flatpak | **PARTIAL** | Mapped cleanly (`notion-before.png`, `notion-after.png`, isolated login screen); setup/relaunch/restore/user-edit protection verified; login-gated workspace menus not tested. |
| **WordCraft** (`ai.storyteller.wordcraft`) | Wayland / System | **PARTIAL** | Mapped natively on Wayland GPU (`wordcraft.png`, crisp Backstage screen) once `DISPLAY` was unset so it did not fall back to outer X11. Live AccessKit AT-SPI tree verified (`wordcraft` → `frame` `""` → `panel` `"Document1 - WordCraft"` → `panel` `"File"` / template panel). Menu stayed `fallback` on Backstage screen; in-document ribbon/font dropdown activation not completed due to time. |
| **DeckCraft** (`ai.storyteller.deckcraft`) | Wayland / System | **PARTIAL** | Mapped natively on Wayland GPU (`deckcraft.png`, crisp Home screen), `hud_ok: true`. Menu stayed `fallback` on Home screen; slide-editor ribbon/command execution not tested. |
| **ArtCraft Launcher** (`ai.storyteller.artcraft-launcher`) | Wayland / System | **PARTIAL** | Mapped natively on Wayland GPU (`artcraft.png`), `hud_ok: true`, live AccessKit AT-SPI frame (`4` children). Menu stayed `fallback`; launcher commands not executed. |
| **WorkBuddy AI** (`/opt/WorkBuddy AI/workbuddyai`) | Wayland / XWayland | **PARTIAL** | With `--ozone-platform=wayland`, registered live AT-SPI frame (`WorkBuddy AI`). On isolated nested `xwayland-satellite`, mapped (`WorkBuddy AI`, `hud_ok: true`), registered AT-SPI frame, and **exported a real `com.canonical.dbusmenu` at `:1.7` `/com/canonical/menu/400004`**! Manual selection/command effect not executed in this run. |
| **Google Chrome** (`google-chrome-stable`) | Wayland / System | **PASS** | Mapped in ~2 s (`google-chrome`, `shortcut`, 9 menus `File..Help`, `hud_ok: true`, live AT-SPI frame `"New Tab - Google Chrome"`). Minor observation: Chrome shortcut JSON uses lowercase letters (`Ctrl+t`) while GTK menus use uppercase (`Ctrl+T`). |
| **GNOME Text Editor** (`org.gnome.TextEditor`) | Wayland / System | **PASS** | Mapped (`shortcut`, 7 menus `File..Help`, `Ctrl+T/O/K/S/Shift+S`, `F9`, `hud_ok: true`). |
| **Nautilus** (`org.gnome.Nautilus`) | Wayland / System | **PASS** | Mapped (`shortcut`, 6 menus `File..Help`, `Ctrl+Enter`/`Shift+Enter`, `hud_ok: true`, live AT-SPI frame `"Home"`, `nautilus.png`). |
| **Firefox** (`org.mozilla.firefox`) | Wayland / System | **PASS** | Mapped at **Capability Level `A`** (`shortcut`, 9 menus `File..Help`, `Ctrl+T/N/Shift+P/L/Alt+D/O/W/Shift+W`, `hud_ok: true`, live AT-SPI frame with `31` children). |
| **Audio Share Companion** (`audioshare_companion.appimage`) | Wayland / AppImage | **PARTIAL** | Mapped (`audioshare-companion`, `audioshare.png`, `hud_ok: true`, live AT-SPI frame with `2` children); menu `fallback`. |
| **OnlyOffice** (`onlyoffice-desktopeditors`) | XWayland / System | **PARTIAL** | Requires X11 (`QXcbConnection` error with `DISPLAY` unset). On nested Niri's isolated `xwayland-satellite`, mapped as `ONLYOFFICE` (`shortcut`, 6 menus `File..Tools`, `Ctrl+N/O/S/P/W`, `F12`, `Alt+F4`, `Ctrl+Z`, `hud_ok: true`), AT-SPI `DesktopEditors` (`0` children). |
| **Legcord** | — | **NOT TESTED** | Excluded at user request (do not test further). |
| **Zed / Flatseal / other Flatpaks** | — | **NOT TESTED** | Deferred to keep session concise per user request. |

## 4. Test & harness notes

- **Isolated X11 leak prevention:** WordCraft auto-selected X11 when `DISPLAY` was inherited; unsetting `DISPLAY`/`XAUTHORITY` forced native Wayland inside nested Niri. X11-only apps (OnlyOffice) and XWayland D-BusMenu checks (WorkBuddy) used only nested Niri's own `xwayland-satellite` display.
- **Fedora 44 isolated AT-SPI:** Running `dbus-run-session` alone failed systemd activation of `org.a11y.Bus` and `org.a11y.atspi.Registry`. Spawning `/usr/libexec/at-spi-bus-launcher --launch-immediately` followed by `/usr/libexec/at-spi2-registryd` (keeping `DBUS_SESSION_BUS_ADDRESS` and exporting `AT_SPI_BUS_ADDRESS`) produced a fully isolated, working AT-SPI bus.
- **Nested Niri `stderr` pipe & `niri msg` timeouts:** Replacing `stderr=subprocess.PIPE` with a log file eliminated the Chrome IPC stall. Heavy apps (WordCraft, OnlyOffice, WorkBuddy, Firefox) occasionally caused a 3 s `niri msg` timeout right after heavy AT-SPI/frame activity on this dual-core i3-6100U.
- **Representative screenshots captured locally** (under `<artifact>/scratch/shots/`, not committed to repo): `notion-before.png`, `notion-after.png`, `wordcraft.png`, `deckcraft.png`, `artcraft.png`, `audioshare.png`, `nautilus.png`, `gnome-text-editor.png`.

## 5. Verification suites

| Suite | Result |
| --- | --- |
| Live `try_runtime_a11y_activation()` on Fedora 44 `at-spi-bus-launcher` | **PASS** — `{'ok': True, 'a11yEnabled': True, 'scope': 'session'}` |
| `plugin.toml` metadata | **PASS** — `plugin_api = 42` |
| `luac -p entries/*.luau` | **PASS** |
| `lua tests/independent.lua` & `lua tests/overflow.lua` | **PASS** |
| `noctalia plugins lint .` | **PASS** — `0 errors, 0 warnings` |
| `git diff --check` | **PASS** |
| Python 3.14 (`compileall`, `test_daemon.py`, `unittest discover -p 'test_*.py'`) | **PASS** — **308 tests OK** (`skipped=2`) |
| Python 3.13 (`compileall`, `unittest discover -p 'test_*.py'`) | **PASS** — **308 tests OK** (`skipped=2`) |
| `bash tests/stress.sh` | **PASS** — 24 ownership cycles, 80 simulated focus events, 8 AT-SPI fixture sessions, 4 daemon lifetimes (`49` `GetLayout` calls, `6` heartbeats) |
| Python 3.11 / 3.12 | Delegated to hosted PR workflows after push |

## 6. Deferred items & remaining release blockers

Due to session time constraints, the following Phase 8B.2 items were **NOT TESTED** in this pass and should remain tracked before merging PR #13:

- **Authenticated Notion workspace menu discovery & command execution** after `64d70ad` (login-gated in isolated `HOME`).
- **WordCraft / DeckCraft in-document ribbon & font dropdown discovery and real command execution** (Backstage/Home screens only were captured).
- **Live WorkBuddy AI D-BusMenu manual selection & command execution** (`:1.7` `/com/canonical/menu/400004` discovered, not yet activated interactively).
- **Live Noctalia visual frontend screenshots** (panel Compatibility Setup UI, native exporter selector, overflow menus, HUD, Discovery Shield, fractional scaling, A→B→A compat clearing) — covered by Lua harnesses & lint only in this pass.
- **IPC-less universal mode re-run** on live WorkBuddy D-BusMenu / GTK exporters (covered by unit/offline tests in `test_phase7d6_universal.py` and Phase 8A live fixture).
- **Controlled 230 ms occupied-workspace benchmark re-run** and Electron/AccessKit CPU/RSS profiling (Phase 8A solo baseline remains `14.80%` CPU, `0.00%` idle, `1.54/1.86 ms` HUD).
- **Minor polish:** Normalize Chrome shortcut JSON lowercase accelerator letters (`Ctrl+t` vs `Ctrl+T`) for visual consistency with GTK apps.
