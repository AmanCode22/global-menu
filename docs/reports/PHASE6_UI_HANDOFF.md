# Phase 6 UI Handoff — Mandatory Discovery Shield

Branch: `phase6/discovery-shield`  
Base commit: `b1e740b0ce90df836f870ab63d5f8b0721a7acde` (`origin/feature/wayland-menu-discovery`, PR #13)  
Target runtime: Noctalia Shell v5.8.0 (`plugin_api = 42`), Niri 26.04, Fedora 44 (i3-6100U, 8 GB RAM)

No commits were pushed, merged, or turned into a new PR. Pre-existing local history is preserved on backup branches `backup/phase4-local-b3d8790` and `backup/phase5-pre-rewrite-986d7d2`.

---

## 1. Summary of Changes

Implemented a **mandatory Discovery Shield overlay** that appears automatically whenever `accessible_menus` is enabled and cold accessibility menu discovery (`learn=True`) is actively running. There is **no setting to disable the shield**. Cached menu launches and passive state refreshes never trigger it.

### Daemon & Worker Pipeline
- **`daemon/compatibility.py`**:
  - Added `_niri_request_raw(path, request)` (reused by `_niri_request`).
  - Added `window_placement(target)` returning `(workspace_id, output_name)` via direct Niri Unix socket `Windows` + `Workspaces` IPC (~0.6–0.75 ms per call in live nested testing).
- **`daemon/accessible.py`**:
  - Added optional `on_progress=None` parameter and `_progress(stage, detail, current=None, total=None)` to `Session` (clamps `current` to `[0, total]` and omits counts when indeterminate).
  - Emits real discovery stages during `learn()` and `learn_surfaces()`: `connecting`, `scanning`, `revealing`, `inspecting` (`i/total`), `surfaces` (`i/total`), and `validating`.
- **`daemon/bus_worker.py`**:
  - Added `emit_progress(info)` printing `{"progress": info}\n` flushed to stdout only when `learn=True`.
- **`daemon/supervisor.py`**:
  - Added optional `on_progress=None` to `run()`.
  - Changed stdout pipe framing to `while b'\n' in buffer:` so coalesced `progress`, `guard`, and final result JSON lines in a single read chunk are dispatched cleanly in order.
- **`daemon/globalmenu_daemon.py`**:
  - Tracks active cold discovery in `self._discovery` with `generation`, `app`, `appName`, `windowId` (bound to `WaylandBridge.focused_wid` to match `emit_menu()`'s ID space), `niriWindowId`, `workspaceId`, and `output`.
  - Emits structured `{"type": "discovery", "state": "active"|"done"|"cancelled"|"failed", ...}` events.
  - Added `cancelDiscovery` command: rejects stale, boolean, and non-integer generations; cancels active discovery, increments `generation`, persists `'Cancelled'` cache lock, emits `discovery` `cancelled`, updates status to `'Cancelled'`, and republishes current bar menu.
  - `resolve()` cancels any active discovery with `reason='window_changed'` while preserving the `'Interrupted'` lock.
  - `_access()` verifies live workspace stability inside `guard()` (`live_ws is None or live_ws == expected_ws`, else `Refused('workspace_changed')`) and forwards progress events via `GLib.idle_add`.
  - `_access_done()` clears `self._discovery` and emits terminal `done`, `cancelled`, or `failed` events.
  - `shutdown()` emits `state='cancelled', reason='shutdown'` if a discovery is active.

### Noctalia Frontend (`plugin_api = 42`)
- **`plugin.toml`**:
  - Added `[[layer]]` entry `id = "shield"`, `entry = "entries/shield.luau"`, `layer = "overlay"`, `anchors = ["top", "bottom", "left", "right"]`, `exclusive_zone = 0`, `keyboard = "none"`, `output = "focused"`, `click_through = false`, `visible = false`.
  - Added no disable setting.
- **`entries/service.luau`**:
  - Manages `activeDiscovery`, bounded `dismissedGens` (max 64), `shieldShown`, and `shieldOutput`.
  - Uses official `noctalia.layer.configure(id, { output, layer, keyboard })`, `noctalia.layer.show(id)`, and `noctalia.layer.hide(id)` (guarded so `configure` is only sent when showing or changing output).
  - Ignores `state == "active"` when `accessible_menus ~= true`, when `generation` was already dismissed, or when `generation` is older than the active one.
  - Emits `noctalia.notify("Global Menu", "Menu ready for ...")` on `done` and `noctalia.notifyError(...)` on `failed`.
  - Clears the shield immediately on:
    - focus/window/app change (`closePanelForMenu`)
    - user Cancel (`discoveryCancel` state watch → posts `cancelDiscovery`)
    - workspace switch via `noctalia.compositor.subscribe({ events = { "workspaces" } }, fn)`
    - disabling `accessible_menus` (`onConfigChanged`)
    - daemon restart (`spawnDaemon`), heartbeat loss (`update`), and `onExit`
- **`entries/panel.luau`**:
  - Updated the app-menu `"Cancel discovery"` row (shown while `status == "Setting up"`) to send `{ cmd = "cancelDiscovery", generation = active.generation }` when an active discovery snapshot is present (falling back to `clearMenu` otherwise), matching the shield's own Cancel behavior (`Cancelled` lock + immediate dismissal).
- **`entries/shield.luau`**:
  - Renders via official `layer.render(tree)` and returns the tree from `render()`.
  - Fullscreen translucent backdrop (`fill = "surface/0.72"`) sized explicitly using `noctalia.outputs()` logical `{width, height}` (matching `layer.outputName()` or `active.output`), leaving the TopBar (`exclusive_zone = 0`) visible and usable above the overlay.
  - Opaque centered Noctalia-style card (`fill = "surface"`, `border = "outline/0.35"`, `radius = getRadius(18)`): app icon (`noctalia.appIconPath` with `ui.glyph` fallback), app name, `"Discovering global menu"`, circular `ui.ring`, real stage/detail text, percentage or `"Working"`, `ui.progress` (determinate) or animated sweeping bar (indeterminate), `"Keyboard stays with the app"` hint, and clickable `Cancel` button.
  - Follows dynamic accent color (`highlight_color`: `primary` / `secondary` / `tertiary`) and `shell.corner_radius_scale`.
  - Low-end CPU optimization: update timer runs at `120 ms` only while visible and indeterminate; drops to `1000 ms` during determinate progress (repaints immediately on each incoming progress event) and while hidden.

---

## 2. Official Noctalia v5.8.0 API Findings

Verified directly against installed Noctalia v5.8.0 (`plugin_api = 42`):

| Capability | Verified Behavior |
|---|---|
| `[[layer]]` manifest keys | `id`, `entry`, `layer`, `anchors`, `margins`, `exclusive_zone`, `keyboard`, `output`, `click_through`, `visible` |
| `noctalia.layer` runtime API | `{ configure, hide, show }` only — no `setVisible`; `click_through` and `visible` are manifest-only (passing them to `configure()` throws an unknown property error) |
| Layer entry globals | `layer = { outputName, render, setNeedsFrameTick }`; UI must be pushed via `layer.render(tree)` |
| UI tree container rules | `ui.box` is leaf/spacer only (no children, no `fill`/`background`/`align`/`justify`). Use `ui.column` / `ui.row` for styled containers |
| Compositor events | `noctalia.compositor.subscribe({ events = { "workspaces" } }, fn)` succeeds with zero errors on v5.8.0 + Niri 26.04 |
| Layer sizing | `ui.column({ width = "fill", height = "fill" })` collapses vertically to card height (~210 px); passing explicit logical `width`/`height` from `noctalia.outputs()` stretches the backdrop edge-to-edge and centers the card |
| Compositor blur | `ext_background_effect_manager_v1` (`set_blur_region`) is used internally for Noctalia panels/bars (visibly confirmed blurred behind `notion-panel-live-02.png`), but `[[layer]]` does **not** expose a blur manifest key or runtime API. Visually confirmed: pixels behind the shield are tinted translucent (`surface/0.72`) without compositor blur (fallback path active) |

---

## 3. Automated Test Results

All checks pass on `phase6/discovery-shield`:

| Suite | Result |
|---|---|
| `noctalia plugins lint .` | **0 errors, 0 warnings** |
| `lua tests/overflow.lua` | **PASS** (widget, overflow, Chrome clipping, service debug replay, Discovery Shield lifecycle & rendering) |
| `cd daemon && python3 -m compileall -q .` | **PASS** |
| `cd daemon && python3 test_daemon.py` | **ALL DAEMON TESTS PASSED** |
| `cd daemon && python3 -m unittest discover -s . -q -p 'test_*.py'` | **107 tests OK** (5.90 s) |
| `bash tests/stress.sh` | **PASS** (24 ownership cycles, 80 simulated focus events, 8 AT-SPI sessions, 4 daemon lifetimes) |

New tests added:
- **`tests/overflow.lua`**: `accessible_menus=false` suppression, active shield show + full output dimensions + `120 ms` indeterminate timer, out-of-order generation rejection, determinate `1000 ms` timer switch, Cancel button click → hide + `cancelDiscovery` post, dismissed generation replay rejection, completion toast, failure toast, `compositor.subscribe` workspace change cancel, focus change clear, disabling `accessible_menus` cancel, daemon heartbeat loss clear, `onExit` clear.
- **`daemon/test_protocol.py`**: `test_discovery_progress_clamping`, `test_supervisor_coalesced_progress_lines`, `test_window_placement_niri`, `test_cancel_discovery_and_stale_generation`, `test_resolve_cancels_discovery_preserving_interrupted_lock`.

---

## 4. Live Nested Niri + Noctalia Validation

All live tests ran inside an isolated nested Niri + Noctalia + private D-Bus + private AT-SPI session (primary desktop untouched). Verified `daemon_cmdline` pointed to the symlinked working tree.

Screenshots are saved in `/home/aman/.gemini/antigravity-cli/brain/14ee62c4-6c7a-4502-b276-d863f541b54b/scratch/`:

| Scenario | Result | Screenshot(s) |
|---|---|---|
| Fullscreen indeterminate shield (Notion) | **Visually verified** — full viewport below TopBar covered, dead-center card, Notion icon, sweeping bar, ring spinner, Cancel button | `shield-FULL-00.png` |
| Determinate progress & opaque card polish | **Visually verified** — `"Reading menu 1 of 6"` / `17%`, opaque card with zero ghost text bleed-through | `verify-ok-05.png`, `shield-FULL-02.png` |
| Full 6-menu progress & completion toast | **Visually verified** (prior to opaque card tweak; pre-fullscreen-height comparison kept in `shield-FINAL-06.png`) | `shield-FINAL-06.png`, `shield-FINAL-08.png`, `shield-notion-13.png` |
| Failure toast on timeout | **Visually verified** — shield dismissed cleanly, error toast displayed | `verify-ok-08.png`, `shield-FULL-05.png` |
| Workspace switch during active discovery | **Visually verified** — switched to workspace 2; shield completely gone within 350 ms; discovery stopped safely (`Refresh required` lock preserved) | `shield-ws-before.png`, `shield-ws-after.png` |
| Daemon graceful termination (`SIGTERM` to nested daemon only) | **Visually verified** — shield cleared cleanly within 0.6 s; zero lingering overlay or hang | `shield-kill-before.png`, `shield-kill-after.png` |
| Daemon hard crash (`SIGKILL` to nested daemon, no `shutdown()` handler) | **Visually & log verified** — heartbeat loss detected at `+15.32 s`, `discovery shield cleared (daemon_lost, gen 2)`, stale PID ignored, fresh daemon up at `+15.62 s`; `Interrupted` lock preserved, no rediscovery loop | `shield-sigkill-before.png`, `shield-sigkill-after.png` |
| Dynamic accent color (`tertiary`) | **Visually verified** — mint green accent applied live to ring, sweeping bar, `"Working"` label, and TopBar | `shield-125-tertiary.png`, `shield-125-after.png` |
| Real 125% fractional scaling (`output "winit"`, logical `748x776`) + WordCraft | **Discovery & cached reopen verified** — cold discovery succeeded (`Ready`, `['File']`), cached reopen did **not** trigger `"Setting up"` or shield (`False`) | `shield-wc-125.png`, `shield-wc-125-done.png`, `shield-wc-cached.png` |
| Real 150% fractional scaling (`output "winit"`, logical `623x646`) + Notion | **Visually verified** — crisp layout, fullscreen backdrop edge-to-edge, dead-center opaque card, zero clipping | `shield-150-scale.png`, `shield-150-after.png` |
| Notion full 6-menu discovery, cached reopen & live Noctalia panel | **Discovery, cache & panel verified** — `Ready` with `['File', 'Edit', 'View', 'History', 'Window', 'Help']`; cached reopen did **not** trigger `"Setting up"` or shield (`False`); `noctalia msg panel-open` + `wtype -k Down` navigated cleanly onto `"Load live menu state"` (with compositor blur visible behind panel) | `notion-panel-live-02.png`, `notion-cached-reopen.png` |
| Plugin log hygiene (entire clean nested session) | **0 errors, 0 warnings, 0 `[ui-tree]` warnings** | Verified in nested `noctalia.log` |

Distinct validation levels:
- **Launch & Discovery**: Notion (Flatpak `--a11y-bus`, all 6 menus `Ready`), WordCraft (`WORDCRAFT_WAYLAND=1`).
- **Shield Visual Lifecycle**: Indeterminate, determinate, completion toast, failure toast, workspace switch, graceful `SIGTERM`, hard `SIGKILL` heartbeat recovery, `tertiary` accent, `125%` & `150%` fractional scaling.
- **Noctalia Panel Interaction**: Opened via `noctalia msg panel-open amancode22/global-menu:menu` on Notion; keyboard `Down` arrow verified moving selection past disabled `Ready` row onto `Load live menu state`.
- **Cache Verification**: Both WordCraft and Notion cold `Ready` → relaunch skipped discovery and shield (`Setting up` = `False`).
- **Not re-verified in Phase 6**: Interactive pointer click on the rendered Cancel button (no `wlrctl`/`ydotool` installed in nested environment; Cancel callback path is verified in Lua unit tests and `cancelDiscovery` IPC is verified in Python unit tests). Live Notion submenu action execution from the panel, WorkBuddy activation, Chrome/native app spot checks, and live WordCraft multi-page ribbon switching were not re-run in this UI-focused pass to avoid risking unrelated changes.

---

## 5. Known Limitations & Remaining Backend Work for Codex

1. **Compositor blur on plugin `[[layer]]` surfaces**: Noctalia v5.8.0 does not expose `ext_background_effect_manager_v1` blur control to plugin layers. The shield uses a tinted translucent fallback (`surface/0.72`) with an opaque card (`surface`). If Noctalia later adds a `blur` manifest/runtime option for `[[layer]]`, enable it there.
2. **Intermittent Notion `Timeout` / `Refresh required` during cold discovery**: On dual-core i3-6100U under nested Electron rendering, Notion occasionally stalls inside `Reading menu 1 of 6` (hitting the 5 s `wait_for` or 12 s `Session.end` deadline), after which Notion's hidden Alt-revealed menubar can become stale until Notion is restarted. The Discovery Shield handles failure/dismissal cleanly and respects the lock without retrying; Codex should investigate Notion's detached `File` popup readiness/retry wait when re-evaluating `daemon/accessible.py`.
3. **TopBar label on empty workspace**: In `shield-ws-after.png`, after switching from Notion on workspace 1 to empty workspace 2, the shield disappeared immediately, but the TopBar still displayed `Notion  Window  Session` (pre-existing `WaylandBridge` foreign-toplevel behavior when Niri switches to an empty workspace without transferring focus to another window). Codex should check whether Niri emits an empty-focus update on `focus-workspace` to clear stale bar titles.
4. **System overlay stacking**: In `shield-sigkill-before.png`, Niri's startup `"Important Hotkeys"` overlay rendered above the plugin's `overlay` layer — confirming compositor system overlays remain reachable above the Discovery Shield.
5. **Physical Cancel-button pointer click test**: Add an end-to-end pointer click check if a compositor pointer injector (`ydotool`/`wlrctl`/`dotool`) is available in the test environment; verify `click_through = false` blocks clicks beneath the backdrop from reaching the target app.
6. **Remaining Phase 6 app coverage (not modified here)**:
   - Actual Noctalia panel action execution on Notion (`View` zoom / `File → Print` dialog cancel).
   - WordCraft multi-page ribbon switching and cache reuse across pages.
   - WorkBuddy startup/PID and offline modal activation checks.
   - Chrome and native/shortcut menu spot checks + bar overflow visual check at 100%/125%/150%.
7. **Untracked Phase 5 patch/zip artifacts** in repo root (`global-menu-phase5*.patch*`, `*.zip`) were left untouched and excluded from Phase 6 commits.
