# Phase 8B.1 Report — Automatic Application Compatibility Setup

30 December 2026 · PR #13 · `feature/wayland-menu-discovery` · plugin API 42

Baseline: `03844eb` (`Phase 8A`). Preserves plugin API `42`, Phase 7D.1
security protections, adaptive probe scheduling, compositor independence,
explicit user mappings, Discovery Shield and your primary desktop session.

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
| **Flatpak accessibility access** | User-approved (`confirmed: true`) | Checks `flatpak override --user --show <id>` first and applies only the minimal `--talk-name=org.a11y.Bus` permission (never `--filesystem=host`, `--socket=session-bus`, or `--no-sandbox`) |
| **Safe backup & restore** | User-approved (`confirmed: true`) | Stores private `0600` backup metadata (`<data_dir>/compat/<sha256>.json`, `O_NOFOLLOW`, atomic replace) with `appliedSha256`. Repeated setup is idempotent. Restore refuses to overwrite unrelated user edits (`user_modified`) |
| **Explicit mappings** | Always higher priority | Preserves explicit user shortcut mappings unchanged |
| **Unsupported apps** | Graceful degradation | Reports accurate `unsupported` status and reason without fabricating menus or claiming false compatibility |

## Security invariants

- **Never adds** `--no-sandbox`, `--disable-setuid-sandbox`,
  `--disable-seccomp-filter-sandbox`, `--disable-namespace-sandbox`,
  unrestricted `--talk-name=*`, or `--filesystem=host`/`home`.
- **Never modifies** system-owned desktop entries, global environment files
  (`~/.profile`, `~/.config/environment.d`), or silently terminates running apps.
- **No shell execution:** uses a strict freedesktop Desktop Entry `Exec=`
  parser/formatter and structured argv lists for `flatpak`.
- **Path & symlink safety:** validates desktop IDs and Flatpak IDs against
  strict allowlist regexes, rejects `..` / `/` / control chars, reads regular
  files with `O_NOFOLLOW`, and rejects pre-existing symlinks in
  `XDG_DATA_HOME/applications`.
- **Process identity safety:** refuses `assess_compatibility()` and
  `apply_setup()` when `/proc/<pid>/stat` start time mismatches verified
  `target[3]`.
- **Explicit confirmation:** `applyCompatibility` and `restoreCompatibility`
  require `confirmed: true`.
- **Zero idle polling:** compatibility assessment runs only on demand on the
  existing worker thread (`self.worker`), preserving `0.00%` idle CPU.

## Real application verification (read-only + isolated temp overrides)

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
  for `compatibility-result` (`restartRequired`, `restored`, `user_modified`).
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
  - Symlink / path-traversal / stale-PID rejection.
  - Minimal Flatpak `--talk-name=org.a11y.Bus` override & restore (never
    grants broad access).
  - Daemon `confirmed: true` requirement.
  - AppImage detection & runtime `org.a11y.Status.IsEnabled` activation.
- **Full suites:**
  - Lua 5.4 syntax, `tests/independent.lua`, `tests/overflow.lua`,
    `noctalia plugins lint .` — **0 errors, 0 warnings**.
  - Python 3.14 & Python 3.13 (`compileall`, `test_daemon.py`,
    `unittest discover -p 'test_*.py'`) — **288 tests OK** on each interpreter
    (2 opt-in live tests skipped during discovery).
  - Isolated D-Bus stress (`bash tests/stress.sh`) — **passed** (`4 daemon
    lifetimes, real GetLayout calls 49 and 6 heartbeats passed`).
  - `git diff --check`, `plugin.toml` (`plugin_api = 42`), translations,
    `apps.zip` — **OK**.

## Remaining limitations

- **Primary Flatpak account untouched:** `com.notion.app.desktop.notion` was
  inspected read-only (`has_a11y: false`); end-to-end live Notion Flatpak
  override + relaunch + menu effect was not executed against your primary user
  account to preserve your desktop untouched.
- **Chromium/Electron runtime restart:** Chromium/Electron apps generally
  require a restart after adding `--force-renderer-accessibility` when runtime
  AT-SPI activation does not trigger tree publication.
- **AppImage launcher integration:** AppImages detected via `APPIMAGE` env var
  are reported accurately; modifying an AppImage without a desktop entry is
  intentionally refused rather than fabricating a launcher.
- **Python 3.11 & 3.12:** covered by hosted PR workflows.
