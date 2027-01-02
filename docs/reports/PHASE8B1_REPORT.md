# Phase 8B.1 Report — Automatic Application Compatibility Setup

30 December 2026 · PR #13 · `feature/wayland-menu-discovery` · plugin API 42

Baseline: `03844eb` (`Phase 8A`). Preserves plugin API `42`, Phase 7D.1
security protections, adaptive probe scheduling, compositor independence,
explicit user mappings, Discovery Shield and your primary desktop session.

## Phase 8B.1.1 independent audit

The review confirmed that the earlier setup path could replace Flatpak denial
with an explicit `--no-talk-name` denial instead of restoring the prior state,
misread permission text by substring, and advertise setup without proving
either sandbox AT-SPI socket access or a live menu. It also found that
application IDs/`StartupWMClass` could locate a launcher without proving its
executable matched the process, setup wrote configuration before durable
backup, restore lacked a live target, and desktop launch parsing accepted
unsupported wrappers.

The current implementation now parses exact Flatpak policy keys; snapshots and
restores exact original override bytes (including an absent file); requires a
live AT-SPI socket and verified Flatpak launcher before offering that setup;
and reports `ready` only after a live menu is observed. Desktop launchers are
verified against `/proc/<pid>/exe`, wrappers and D-Bus-activated launchers
fail closed, and all actions must resolve to the same executable. Schema-2
journals precede writes, writes use descriptor-relative no-follow checks and
per-application locks, stale focus/process authorization is rechecked before
each persistent change, and interrupted or user-modified state is preserved
for recovery. Runtime AT-SPI activation is explicitly described as
session-wide.

## Architecture & supported mechanisms

Implemented a generic, framework-independent backend (`daemon/compat_setup.py`)
with **zero hardcoded application names** and wired it into both the daemon
(`daemon/globalmenu_daemon.py`) and the Noctalia frontend
(`entries/service.luau`, `entries/panel.luau`).

| Mechanism | Automatic vs user-approved | Details & safety guarantees |
| --- | --- | --- |
| **Packaging & toolkit detection** | Automatic (on-demand) | Detects Flatpak (`.flatpak-info`, `run/flatpak/at-spi-bus`), AppImage (`APPIMAGE` env / `/tmp/.mount_*`), Snap, system/user binaries, and generic Chromium/Electron/GTK/Qt/AccessKit markers from `/proc/<pid>` — never from titles or app names |
| **Runtime AT-SPI activation** | Automatic / user-triggered (no restart) | Sets `org.a11y.Status.IsEnabled=True` over D-Bus (`try_runtime_a11y_activation()`), never enables `ScreenReaderEnabled`, never writes permanent gsettings |
| **Chromium / Electron desktop override** | User-approved (`confirmed: true`) | Writes a reversible per-user override under `XDG_DATA_HOME/applications/<id>` adding only `--force-renderer-accessibility`, preserving all existing flags, field codes (`%u`/`%U`/`%f`/`%F`), icons, `MimeType`, `StartupWMClass`, and `Desktop Action` sections; never modifies `/usr/share/applications` |
| **Flatpak accessibility access** | User-approved (`confirmed: true`) | Requires the app's actual `/run/flatpak/at-spi-bus` socket and a verified `flatpak run <app-id>` launcher before offering the user override. Updates only the exact `org.a11y.Bus` session policy, remembers the original override bytes, restores those bytes (or removes a formerly absent override), and still requires a live menu before reporting `ready`. |
| **Safe backup & restore** | User-approved (`confirmed: true`) | Stores private `0600` schema-2 recovery metadata (`<data_dir>/compat/<sha256>.json`) before changing config. Descriptor-relative `O_NOFOLLOW` operations, compare-before-replace, per-app `flock`, exact original bytes and applied hashes make interrupted writes recoverable and preserve detected user edits. |
| **Explicit mappings** | Always higher priority | Preserves explicit user shortcut mappings unchanged |
| **Unsupported apps** | Graceful degradation | Reports accurate `unsupported` status and reason without fabricating menus or claiming false compatibility |

## Security invariants

- **Never adds** `--no-sandbox`, `--disable-setuid-sandbox`,
  `--disable-seccomp-filter-sandbox`, `--disable-namespace-sandbox`,
  unrestricted `--talk-name=*`, or `--filesystem=host`/`home`.
- **Never modifies** system-owned desktop entries, global environment files
  (`~/.profile`, `~/.config/environment.d`), or silently terminates running apps.
- **No shell execution:** uses a strict freedesktop Desktop Entry `Exec=`
  parser/formatter and structured arguments for Flatpak. Unsupported wrappers,
  D-Bus-activated launchers, malformed field codes and actions launching another
  executable are refused.
- **Path & symlink safety:** validates desktop IDs and Flatpak IDs against
  strict allowlist regexes, rejects `..` / `/` / control chars, reads regular
  files with `O_NOFOLLOW`, and rejects pre-existing symlinks in
  `XDG_DATA_HOME/applications`.
- **Process identity safety:** a desktop entry or Flatpak launcher must match
  the live process executable or verified sandbox app ID; app ID and
  `StartupWMClass` are only candidate locators. Setup and restore recheck the
  process start time, focus generation and target authorization immediately
  before persistent changes.
- **Readiness:** configuration changes report restart/verification required;
  only a live menu sets `functionalityVerified` and status `ready`. Session-wide
  accessibility activation is labeled and notified separately from
  per-application setup.
- **Explicit confirmation:** `applyCompatibility` and `restoreCompatibility`
  require `confirmed: true`.
- **Zero idle polling:** compatibility assessment runs only on demand on the
  existing worker thread (`self.worker`), preserving `0.00%` idle CPU.

## Earlier Phase 8B baseline observations

The following table is historical evidence from the pre-audit implementation;
it is **not** validation of the Phase 8B.1.1 changes or current desktop
acceptance. The audit intentionally requires stronger executable, AT-SPI socket
and live-menu evidence than was required when these observations were made.

Tested on HP Pavilion x360 (Intel i3-6100U, 8 GB RAM, Fedora 44) without
modifying your primary desktop or user Flatpak overrides:

| Application | Packaging | Detected toolkit | Assessment | Isolated override apply & restore |
| --- | --- | --- | --- | --- |
| `google-chrome` | `system` | `chromium_electron` | `setup_available` (`desktop_entry`) | `applied` → verified `--force-renderer-accessibility`, no `--no-sandbox` → `restored` |
| `workbuddyai` | `system` | `chromium_electron` | `setup_available` (`desktop_entry`) | `applied` → verified `--force-renderer-accessibility`, no `--no-sandbox` → `restored` |
| `org.gnome.TextEditor` | `system` | `gtk` | Desktop entry located & parseable | Not rewritten unnecessarily (GTK supports runtime AT-SPI) |
| `org.gnome.Nautilus` | `system` | `gtk` | Desktop entry located & parseable | Not rewritten unnecessarily (GTK supports runtime AT-SPI) |
| `org.mozilla.firefox` | `system` | Gecko | Desktop entry located & parseable | Not rewritten unnecessarily |
| `dev.zed.Zed` | `user` | GPUI | Desktop entry located & parseable | User override untouched |
| `com.notion.app.desktop.notion` | `flatpak` | Electron Flatpak | Read-only `flatpak override --user --show` succeeded (`has_a11y: false`) | **NOT mutated** on primary user account |
| `app.zen_browser.zen` | `flatpak` | Gecko Flatpak | Read-only `flatpak override --user --show` succeeded (`has_a11y: false`) | **NOT mutated** on primary user account |
| `com.github.tchx84.Flatseal` | `flatpak` | GTK4 Flatpak | Read-only `flatpak override --user --show` succeeded (`has_a11y: false`) | **NOT mutated** on primary user account |

## Noctalia frontend integration

- **`entries/service.luau`:** clears `"compatibility"` in `retireMenu()`,
  publishes `kind == "compatibility"` state, and displays user notifications
  for session-wide activation, `restartRequired`, restore, user edits and
  unavailable Flatpak AT-SPI access.
- **`entries/panel.luau`:** renders **Compatibility Setup** inside
  `buildAppMenu()` with status/reason, `"Enable runtime accessibility"`,
  `"Enable compatibility"`, `"Restart application to apply"`,
  `"Retry compatibility check"`, `"Restore original configuration"`, and
  `"Modified by user — restore skipped"` warning when edited externally.
- Watches `"compatibility"` state updates to refresh `MODE_APP` immediately.

## Verification

- **Unit & regression tests (`daemon/test_phase8b1.py`):**
  - `Exec=` parsing, flag injection, idempotency, forbidden-flag & malformed
    input rejection.
  - Desktop override preserving icons, `MimeType`, `StartupWMClass`,
    `Desktop Action` sections, system entry untouched, user-edit protection
    (`user_modified`), and clean restore.
  - Symlink / path-traversal / stale-PID rejection and launcher/process
    identity checks.
  - Exact Flatpak policy parsing and byte-for-byte restoration for both an
    existing denial policy and a previously absent override; missing AT-SPI
    socket degrades to unsupported.
  - Failed backup/write recovery, stale authorization, concurrent setup
    serialization, wrapper/D-Bus-activation/action rejection.
  - Daemon `confirmed: true` requirement.
  - AppImage detection & runtime `org.a11y.Status.IsEnabled` activation.
- **Full suites:**
  - Python 3.12 (`compileall`, `test_daemon.py`,
    `unittest discover -p 'test_*.py'`) — **291 tests OK** (2 opt-in live
    tests skipped during discovery).
  - Lua 5.4 syntax, `tests/independent.lua`, and `tests/overflow.lua` — passed
    in an isolated Ubuntu 24.04 container.
  - Isolated D-Bus stress (`bash tests/stress.sh`) — **passed** (`4 daemon
    lifetimes, real GetLayout calls 49 and 6 heartbeats passed`).
  - Plugin API 42 metadata, translations, `apps.zip` and `git diff --check` —
    **OK**.
  - Hosted workflows on the updated commit remain to be checked after push.

## Remaining limitations

- **Primary Flatpak account untouched:** `com.notion.app.desktop.notion` was
  inspected read-only in the earlier baseline; end-to-end Flatpak socket,
  permission, relaunch and live-menu behavior remains unverified on a real
  desktop. No user configuration was changed during this audit.
- **Chromium/Electron runtime restart:** Chromium/Electron apps generally
  require a restart after adding `--force-renderer-accessibility` when runtime
  AT-SPI activation does not trigger tree publication.
- **AppImage launcher integration:** AppImages detected via `APPIMAGE` env var
  are reported accurately; modifying an AppImage without a desktop entry is
  intentionally refused rather than fabricating a launcher.
- **Desktop acceptance:** this code/test work does not replace validation on
  the supported desktop session. Python 3.11, 3.13 and 3.14 matrix runs are
  delegated to hosted PR workflows.
