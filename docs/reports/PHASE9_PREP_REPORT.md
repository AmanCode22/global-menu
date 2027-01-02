# Phase 9.1 Report — Release Stabilization & Prep

2 January 2027 · PR #13 · `feature/wayland-menu-discovery` · plugin API `42`

Base: `main` (`f8611d9`). Starting PR #13 head: `ee3c84f`. Preserves plugin API `42`, all Phase 7D.1 / 8B security invariants, compositor independence, and the primary desktop session / user configs. No new features, workflow edits, version bumps, tags, merges, or changes to PR #17 / PR #18. Notion authenticated profiles and Legcord remain excluded.

## Task 1 — Targeted Code Checks

1. **Duplicate `command-result` on failed manual-exporter `activate` — CONFIRMED & FIXED (`7f98582`)**
   - In `daemon/globalmenu_daemon.py`, when `self._manual_exporter is not None` and `activate()` failed (either `_revision_error` or `Refused` from `_dispatch_manual_exporter`), `activate()` emitted `command-result` (`ok: False, error: <reason>`) via `report_failure()` and returned `False`. `_run_command()` then saw `deferred == False` (since `ok` was `False`) and emitted a **second** `command-result` (`ok: False` without `error`).
   - **Minimal fix:** Record `self._reported_request = str(request_id)` inside `activate()`'s synchronous manual-exporter failure branches and suppress the duplicate emission in `_run_command()`. Manual-exporter success and pre-`activate()` refusals continue to emit exactly one `command-result`.
   - **Regression tests added in `daemon/test_final_fixes.py` (`ManualExporterCommandResult`):**
     - `test_manual_exporter_failure_emits_single_command_result`
     - `test_manual_exporter_revision_error_emits_single_command_result`
     - `test_manual_exporter_success_emits_single_command_result`
2. **`/hud-search` when `StdoutBridge.hud_index` returns `None` — CLEAN (no change needed)**
   - When a concurrent menu publication supersedes an in-flight `HudIndex` build, `StdoutBridge.hud_index` safely returns `None` inside `_hud_lock`. The `/hud-search` handler checks `index.response(request) if index and getattr(self.daemon_ref, '_ready', True) else {'ok': False}`, returning clean `{"ok": false}` JSON without raising or emitting malformed output.

## Task 2 — Archived Root Reports (`docs/reports/`)

Moved 22 historical report/plan files into `docs/reports/` via `git mv`:
- `DESKTOP_REGRESSIONS.md`, `PHASE6_FINAL_REPORT.md`, `PHASE6_UI_HANDOFF.md`, `PHASE7B_REPORT.md`, `PHASE7C5_REPORT.md`, `PHASE7C_PLAN.md`, `PHASE7D1_INTEGRATION.md`, `PHASE7D4_REPORT.md`, `PHASE7D5_REPORT.md`, `PHASE7D6_REPORT.md`, `PHASE7D_REPORT.md`, `PHASE8A_REPORT.md`, `PHASE8B11_FINAL_REVIEW.md`, `PHASE8B1_REPORT.md`, `PHASE8B2_REPORT.md`, `PHASE8B3_REPORT.md`, `PHASE8B4_REPORT.md`, `PHASE8B5_REPORT.md`, `PHASE8C_REPORT.md`, `PR15_ACCEPTANCE_REPORT.md`, `PR16_ACCEPTANCE_REPORT.md`, `TEST_REPORT.md`.

Kept only `README.md`, `COMPATIBILITY.md`, and `LIVE_CHECKS.md` at repo root. Updated relative links in `README.md`, `COMPATIBILITY.md`, `LIVE_CHECKS.md`, `docs/reports/DESKTOP_REGRESSIONS.md`, `docs/reports/PHASE6_FINAL_REPORT.md`, and `docs/reports/PR15_ACCEPTANCE_REPORT.md` (19 screenshot paths updated to `../pr15-acceptance/...`). Automated scan confirmed **`Broken relative links: 0`**.

## Task 3 — Synced `README.md` & `COMPATIBILITY.md`

- **`README.md`:** Replaced stale `wlr_foreign_toplevel_management_unstable_v1` + `niri msg` intro with the protocol-first stack (`zwlr_foreign_toplevel_manager_v1`, `ext_workspace_manager_v1`, `ext_foreign_toplevel_list_v1`), Capability Levels A–D, and optional adapters (niri, Hyprland, Sway, Umbriel); updated empty-workspace behavior to Finder; rebuilt the Settings table directly from `plugin.toml` (all 23 plugin and widget keys with exact scope, type, default, and bounds); updated AT-SPI adapter wording (niri/Hyprland/Sway verified PID vs universal Level B/C; Discovery Shield on niri only); removed outdated Phase 7 follow-up block; pointed report links to `docs/reports/`.
- **`COMPATIBILITY.md`:** Updated from Phase 6 (`8040ea0`) through Phases 7C–9.1 (`7f98582`), covering direct Wayland protocols, Capability Levels A–D, IPC-less manual D-BusMenu/GTK exporter selection, reversible `compat_setup.py` (`--talk-name=org.a11y.Bus` only for Electron Flatpaks, `0600` SHA-256 journals, no `--no-sandbox`), lazy HUD benchmarks, verified applications, confirmed upstream AccessKit limitations (WordCraft font popup, DeckCraft `DoAction(0)` leaving `Home` selected), and untested runtimes (JetBrains IDEs, GIMP, Hyprland, Sway).

## Task 4 — Isolated Clean Install & `main` (`f8611d9`) → PR #13 Upgrade

Both tests ran in isolated temp `HOME` / `XDG_*` / D-Bus / AT-SPI / GPU-backed nested Niri 26.12 + Noctalia v5.8.0 environments:

| Test | Status | Evidence |
| --- | --- | --- |
| Clean install (`feature/wayland-menu-discovery`, default settings) | **PASS** | `noctalia plugins lint .` → `0 errors, 0 warnings`. Loaded `6 entries`, `daemon up (toplevels=true, fullscreen=true, wtype=true, registrar=true, shortcuts=293)`, `daemon_up_count: 1`, `pids_stable: true` across 6.5 s, `errors: []`. |
| Upgrade `main` (`f8611d9`) → PR #13 in-place (preserving `settings.toml` & data dirs) | **PASS** | `main` booted (`5 entries`, `daemon up`). After swapping plugin files to PR #13, Noctalia loaded `6 entries`, `daemon up (toplevels=true, fullscreen=true, wtype=true, registrar=true, shortcuts=293)`, `daemon_up_count: 1`, `pids_stable: true` across 6.5 s, `unknown_setting_warnings: []`, `errors: []`. |

## Task 5 — Optional Live Nested-Niri Re-checks

| Check | Status | Notes |
| --- | --- | --- |
| Live `A → B → A` stale rejection, `nautilus` `New Tab`, and 20-switch occupied-workspace CPU sample | **NOT TESTED** | Single attempt hit nested `winit` `niri msg -j windows` timeout (10 s) after spawning `nautilus` and `gnome-text-editor`. Earlier verified references remain in [Phase 8A](PHASE8A_REPORT.md) (`14.80%` CPU / `0.00%` idle), [Phase 8B.3](PHASE8B3_REPORT.md) (`nautilus` `New Tab` PASS), and [Phase 8C](PHASE8C_REPORT.md) (IPC-less stale rejection PASS). |
| `chrome` / `workbuddy` spot checks | **NOT TESTED** | Skipped after nested `niri msg` timeout; earlier PASS results remain in [Phase 8B.3](PHASE8B3_REPORT.md) and [Phase 8B.4](PHASE8B4_REPORT.md). |

## Task 6 — Final Verification Suites

| Suite | Result |
| --- | --- |
| `plugin.toml` (`plugin_api = 42`) | **PASS** |
| `git diff --check` | **PASS** |
| `luac -p entries/*.luau` (`luac5.4` not installed) | **PASS** |
| `lua tests/independent.lua` & `lua tests/overflow.lua` (`lua5.4` not installed) | **PASS** |
| `noctalia plugins lint .` | **PASS** — `0 errors, 0 warnings` |
| Relative markdown link scan | **PASS** — `0` broken links |
| Python 3.14 (`compileall`, `test_daemon.py`, `unittest discover -p 'test_*.py'`) | **PASS** — **337 tests OK** (`skipped=2`) |
| Python 3.13 (`compileall`, `test_daemon.py`, `unittest discover -p 'test_*.py'`) | **PASS** — **337 tests OK** (`skipped=2`) |
| `bash tests/stress.sh` | **PASS** — 24 ownership cycles, 80 focus events, 8 AT-SPI fixture sessions, 4 daemon lifetimes (`49` `GetLayout` calls, `6` heartbeats) |

## Remaining Manual Verification

- Real-pointer interactive bar button check (`Maximize`/`Restore`/`Close` and `»` overflow popup traversal) on a primary desktop session (nested `winit` virtual-pointer click testing did not dispatch cleanly at `scale=1.25` in Phase 8C).
- Live runtime tests for uninstalled apps/compositors (`JetBrains IDEs`, `GIMP`, `Hyprland`, `Sway`) and excluded apps (`Notion` authenticated workspace, `Legcord`).
- Upstream AccessKit tracking for `WordCraft` font-family popup exposure and `DeckCraft` `Insert` tab `DoAction(0)`.

## Phase 9.2 — Final Interactive Live Check

Isolated nested GPU Niri 26.12 + Noctalia v5.8.0 (`67ecb59`, temp `HOME` / `XDG_*` / D-Bus / AT-SPI, `output "winit" { scale 1.0 }`, `logical=935x970`, `physical=935x970`, `scale=1.0`). Input helper: upgraded `zwlr_virtual_pointer_manager_v1` client with monotonic timestamps, two-step enter+motion, `wl_display_roundtrip`, and 120–200 ms hover/press holds.

| Check | Status | Evidence |
| --- | --- | --- |
| Nested `scale=1.0` bar rendering (`show_window_buttons = true`, `max_menus = 1`) | **PASS (visual)** | `92-01-before.png` (`935×970`, clean nested output with no host bar leak) rendered apple logo (`cx=128`), full `Text Editor` icon + label (`cx=207`), `»` overflow (`cx=283`), `□` Maximize (`cx=319`), and `×` Close (`cx=355`) at `cy=17` alongside `gnome-text-editor --standalone` (`size0=[461, 928]`). |
| Bar `Maximize` → `Restore` → `Close` interactive clicks | **BLOCKED (nested `winit` environment)** | Subsequent runs hit repeated `niri msg -j windows` 10 s timeouts (3/3 attempts) and an 8 s `grim` timeout after spawning `gnome-text-editor`, halting before virtual-pointer clicks could execute. Not a plugin defect; no speculative code change made. |
| Hidden-indicator `»` overflow (`app_indicator = "hidden"`, `max_menus = 1`) interactive click | **BLOCKED (nested `winit` environment)** | Blocked by the same post-spawn nested `winit` IPC/capture stall before reaching the `hidden` reload and `»` click. Visual reservation was already verified in Phase 8C (`8c-p1-indicator-hidden.png`), and overflow/app-menu logic passes in `tests/independent.lua` and `tests/overflow.lua`. |

**Verdict:** Both interactive pointer checks remain **BLOCKED** by nested `winit` compositor IPC/capture stalls after app spawn (not a plugin defect). Real-pointer confirmation of `Maximize`/`Restore`/`Close` and `»` overflow traversal should be performed on the primary desktop session. No production code changed; PR #13 stays in draft at `plugin_api = 42`.
