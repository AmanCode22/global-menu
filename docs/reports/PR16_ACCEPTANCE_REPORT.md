# PR #16 Live Acceptance Report

- **Repository:** `AmanCode22/global-menu`
- **Branch:** `feature/hud-command-palette`
- **Baseline commit:** `2d69147`
- **Benchmark comparison commit:** `8deb266` (`origin/main`)
- **Plugin API:** `42` (preserved; `plugin.toml` unchanged)
- **Scope:** Final live acceptance in a separate checkout (`feature/hud-command-palette`). Independent source review and hosted CI were already green and were not repeated. Primary desktop was never modified or restarted.

## Test Environment

Isolated headless nested Wayland session backed by `Xvfb :99` (`1280x800x24`), dedicated `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME`, `XDG_DATA_HOME`, `XDG_RUNTIME_DIR=/tmp/pr16-rt2`, and a private `dbus-run-session`:

- **Compositor:** `niri 26.12 (916ab0a)` (nested `winit` X11 backend on `Xvfb :99`, `1280x800 @ 60 Hz`, scale `1`)
- **Shell:** `noctalia v5.8.0 (1da7c40)` (software EGL 1.5; `amancode22/global-menu [local] 1.7.0`, remote plugin sources disabled)
- **Plugin checkout:** separate clone of `feature/hud-command-palette` at `2d69147`
- **Daemon:** `globalmenu_daemon.py` (`toplevels=true`, `fullscreen=true`, `wtype=true`, `registrar=true`, `shortcuts=293`)
- **Input & capture:** `wtype` keyboard injection on nested `wayland-2`; `grim` screenshot capture
- **Applications tested:**
  - `io.github.pr16.AppA` (GTK3 `Gtk.Application` + `GMenu` exporting `File`, `Edit`, `View`, nested `Export › Unicode Sub › Café Résumé`, duplicate `Tools` menus, disabled item `Disabled Item`, stateful checked item `Show Sidebar`, `accel` attributes including `<Control>s`, `<Control><Shift>p`, `<Control>+`, `<Control>t`, `<Control>e`, `<Control><Alt>e`, `<Control>b`, and JSONL action-execution logging)
  - `io.github.pr16.AppB` (distinct `BetaOps` commands: `Launch Rocket`, `Synchronize Now`, `Beta Open File`, `Beta Save Copy`)
  - `org.gnome.TextEditor` (`gnome-text-editor --standalone`, real installed GTK app)

## Live Acceptance Matrix

| Scenario | Baseline (`2d69147`) | Post-Fix | Evidence & Notes |
| --- | --- | --- | --- |
| `/hud` fuzzy abbreviation (`sve`) + `Return` | **PASS** | **PASS** | Matched `File › Save` above `File › Save As...`; executed `save` on `AppA`. |
| `/hud` compact abbreviation (`nwtb`) + `Return` | **PASS** | **PASS** | Matched `File › New Tab`; executed `new_tab` on `AppA`. |
| `/hud` initials (`nt`) + `Return` | **PASS** | **PASS** | Matched `File › New Tab (Control+t)`; executed `new_tab` on `AppA`. |
| `/hud` keyboard navigation (`export` + `Down` + `Return`) | **PASS** | **PASS** | Highlight moved from `Export PNG` to `Export PDF`; executed `export_pdf` on `AppA`. |
| `/hud` shortcut search (`Ctrl+S`) + `Return` | **PASS** | **PASS** | Matched `File › Save (Control+s)`; executed `save`. |
| `/hud` normalized chord (`Shift+Control+P`) + `Return` | **PASS** | **PASS** | Matched `Edit › Command Palette (Control+Shift+p)`; executed `cmd_palette`. |
| `/hud` literal plus chord (`Ctrl++`) + `Return` | **FAIL (fixed)** | **PASS** | Baseline returned `No matching menu item` because `accel_label('<Control>+')` stripped the literal `+`. Post-fix matched `View › Zoom In (Control++)` and executed `zoom_in`. |
| Disabled GTK command excluded (`/hud` and `/menuhud`) | **FAIL (fixed)** | **PASS** | Baseline showed `File › Disabled Item (Control+d)` in both `/hud` and `/menuhud File ›`. Post-fix excludes it in both (`No matching menu item` in `/hud`, absent from `/menuhud File ›`). |
| GTK stateful toggle checkmark (`✓`) | **FAIL (fixed)** | **PASS** | Baseline showed `View › Show Sidebar (Control+b)` without `✓` despite `initial=True`. Post-fix renders `✓ View › Show Sidebar (Control+b)` and toggles state to `False` on `Return`. |
| `/menuhud` root & submenu browsing + `‹ Back` | **PASS** | **PASS** | Root lists `File ›`, `Edit ›`, `View ›`, `Tools ›`, `Tools ›`. `File ›` opens cleanly; `File › Export` scopes results to `Export` submenu; `‹ Back` returns to `File ›`. |
| `/menuhud` deep Unicode submenu (`File › Export › Unicode Sub ›`) + `Return` | **PASS** | **PASS** | Listed `‹ Back` and `Café Résumé`; `Down` + `Return` executed `cafe_resume`. |
| `/menuhud` ambiguous duplicate submenu (`Tools › `) | **PASS** | **PASS** | Guarded browse returned `No matching menu item` and executed nothing instead of guessing between duplicate `Tools` menus. |
| Real installed app (`org.gnome.TextEditor`) | **PASS** | **PASS** | `/hud save` displayed `File › Save (Ctrl+S)` and `File › Save As (Ctrl+Shift+S)`. |
| Stale results during rapid focus changes | **PASS** | **PASS** | Switching `AppA → AppB` while `/hud Save` was open and pressing `Return` executed nothing (`[]`). Rapid `A → B → A → B → A` churn (60 ms intervals) settling on `AppA` rejected Beta-only `Launch Rocket` (`No matching menu item`, `[]`). Earlier churn settling on `AppB` executed `beta_launch` cleanly on `AppB`. |

## Confirmed Defects Fixed

1. **GTK action state lookup used `'app.'` instead of `'app'`** (`daemon/menureader.py:404`)
   - **Symptom:** In live GTK apps, disabled menu items appeared enabled in `/hud` and `/menuhud`, stateful toggle items omitted `✓` checkmarks, and `org.gtk.Actions` `Changed` signals never updated the cached action group.
   - **Root cause:** `GtkMenuReader._apply_action` called `self._action_group(prefix + dot)`, while `_actions_path` and `on_gtk_actions_changed` key groups by bare prefix (`'app'`, `'win'`, `'unity'`).
   - **Fix:** Pass `prefix` instead of `prefix + dot` in `GtkMenuReader._apply_action`.
   - **Regression test:** Added `GTK action state lookup OK: disabled excluded, checkmark preserved` in `daemon/test_daemon.py`.

2. **Literal `+` key stripped by `accel_label()`** (`daemon/globalmenu_daemon.py:1168`)
   - **Symptom:** Live `/hud Ctrl++` failed to match `View › Zoom In` when the app exported `<Control>+`.
   - **Root cause:** `accel_label()` unconditionally stripped any trailing `+` after expanding `<Mod>` tags, turning `'<Control>+'` → `'Control++'` → `'Control+'`.
   - **Fix:** Only strip a trailing `+` when the raw string ends with `'>'` (meaning it was synthesized from a trailing modifier tag like `'<Control>'`), preserving literal `+` keys (`'<Control>+'` → `'Control++'`, `'<Control><Shift>+'` → `'Control+Shift++'`).
   - **Regression test:** Added `accel_label` and `HudIndex` assertions for `<Control>+`, `<Control><Shift>+`, and `<Control>` in `daemon/test_daemon.py`.

## Benchmark: `main` (`8deb266`) vs PR #16 (`2d69147`)

Measured in separate Python subprocesses using deterministic synthetic menu trees of 100, 1,000, 5,000, and 10,000 enabled leaf commands (with nested submenus, accelerators, check states, and disabled items). Memory overhead measured with `tracemalloc` (retained after index stays live / peak during build). Search latency measured across 14 query categories (empty, exact, prefix, multi-word, path word, initials, fuzzy abbreviation, multi-word fuzzy, exact shortcut, normalized chord, literal plus chord, submenu empty, submenu filtered, and no-match).

### Construction, Memory & Aggregate Search Latency

| Commands | Main Build med / p95 (ms) | PR #16 Build med / p95 (ms) | Main Mem ret / peak (KiB) | PR #16 Mem ret / peak (KiB) | Main Search med / p95 (ms) | PR #16 Search med / p95 (ms) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 0.232 / 0.287 | 0.736 / 0.958 | 40.7 / 41.8 | 76.7 / 76.8 | 0.1196 / 0.3443 | 0.1221 / 0.2312 |
| 1,000 | 5.663 / 5.803 | 7.188 / 10.842 | 342.7 / 351.5 | 687.9 / 687.9 | 0.4892 / 0.6410 | 1.1789 / 2.7672 |
| 5,000 | 13.467 / 16.949 | 46.634 / 66.580 | 1,703.0 / 1,744.1 | 3,422.2 / 3,422.2 | 2.5036 / 4.3765 | 6.1251 / 15.5475 |
| 10,000 | 28.450 / 40.980 | 94.382 / 139.488 | 3,403.3 / 3,486.7 | 6,841.6 / 6,841.6 | 5.0356 / 7.0289 | 11.4461 / 29.6411 |

### Per-Query Detail at 10,000 Commands

| Query | Main med / p95 (ms, rows) | PR #16 med / p95 (ms, rows) | PR #16 Top Result |
| --- | ---: | ---: | --- |
| `""` (empty) | 5.2294 / 6.7375 (80) | 0.0941 / 0.1172 (80) | `File › New Tab   (Ctrl+T)` |
| `Save` (exact) | 5.5529 / 7.0747 (80) | 15.3496 / 22.0545 (80) | `File › Save   (Ctrl+S)` |
| `Export` (prefix) | 5.3833 / 7.8819 (80) | 13.4180 / 31.0295 (80) | `File › Export PNG   (Ctrl+E)` |
| `export pdf` (multi-word) | 5.0442 / 5.7766 (1) | 24.7062 / 34.3832 (1) | `File › Export PDF   (Ctrl+Alt+E)` |
| `file save` (path word) | 5.2720 / 9.1483 (41) | 24.2790 / 30.5132 (80) | `Edit › Save Profile 161   (Shift+Alt+=)` |
| `nt` (initials) | 5.5391 / 7.1988 (80) | 8.7769 / 9.4177 (80) | `✓ File › Group 0 › Open Document 0   (Ctrl+A)` |
| `sve` (fuzzy abbrev) | 5.1307 / 6.4054 (0) | 15.1845 / 32.1298 (80) | `File › Save   (Ctrl+S)` |
| `nwtb` (fuzzy multi) | 4.9316 / 7.1376 (0) | 14.3044 / 21.0423 (1) | `File › New Tab   (Ctrl+T)` |
| `Ctrl+S` (shortcut) | 4.9532 / 5.5414 (0) | 6.3614 / 10.2035 (7) | `File › Save   (Ctrl+S)` |
| `Shift+Control+P` (norm chord) | 4.8483 / 7.1245 (0) | 5.9073 / 6.1972 (7) | `Edit › Command Palette   (Ctrl+Shift+P)` |
| `Ctrl++` (literal plus chord) | 4.7711 / 5.5837 (0) | 5.7945 / 6.3133 (6) | `File › Group 0 › Open Archive 8400   (Ctrl++)` |
| `File › ` (submenu empty) | 0.0122 / 0.0199 (10) | 0.0158 / 0.0194 (10) | `‹ Back` |
| `File › Group 0 › export` | 0.4276 / 0.7425 (25) | 0.3335 / 0.3539 (25) | `File › Group 0 › Export Archive 210   (Ctrl+F)` |
| `zzzzquantumnotfound` | 4.6350 / 4.9257 (0) | 12.6392 / 15.5952 (0) | — |

### Performance & Ranking Notes

- **Interactive latency:** Up to 1,000 commands, PR #16 stays at ~1.2 ms median / ~2.8 ms p95. At 10,000 commands, aggregate search is 11.4 ms median / 29.6 ms p95 (worst category: `multi_word` at 24.7 ms median / 34.4 ms p95). Empty search is ~55× faster (`0.094 ms` vs `5.23 ms`) and cached submenu search is ~22% faster (`0.33 ms` vs `0.43 ms`).
- **Memory & build overhead:** Precomputed tokens, initials, and canonical chords roughly double retained memory (`6.84 MiB` vs `3.40 MiB` at 10,000 commands, `+352 B/command`) and increase index build time ~3.3× (`94.4 ms` vs `28.5 ms` median at 10,000 commands).
- **Non-defect ranking observations at 10k synthetic scale:**
  - `file save` matched `Edit › Save Profile 161` ahead of `File › Save` because `file` is a substring of `Profile` (both query words appear in the label, ranking above path+label per the documented ranking order).
  - `nt` matched `Open Document 0` ahead of `New Tab` because `nt` is a substring of `Document` (substring match ranks above initials per the documented ranking order).

## Follow-up ranking refinement

The benchmark above describes the earlier `2d69147` index. A subsequent
targeted change prioritizes complete menu-path words followed by a command
prefix, and exact initials over incidental internal substrings. Regression
assertions cover both synthetic collisions noted above. The live benchmark
has not been repeated after this change; the reported timings remain the
original measurements.

## Verification Commands

- `noctalia plugins lint .` → `0 errors, 0 warnings`
- `python3 -m compileall -q daemon && (cd daemon && python3 test_daemon.py)` → `ALL DAEMON TESTS PASSED`
- `lua tests/independent.lua` → all assertions passed
