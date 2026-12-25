# Fedora 44, niri and Noctalia regression checks

Mousepad and Chrome showed commands but did not execute them. Overflow
also failed on the reported desktop. The following checks distinguish
possible causes. No desktop success is assumed.

## Update the existing local checkout

```bash
cd "${XDG_DATA_HOME:-$HOME/.local/share}/noctalia/plugins/global-menu" &&
git switch feature/wayland-menu-discovery &&
git pull --ff-only origin feature/wayland-menu-discovery
```

Restart Noctalia to reload both the Luau entries and Python process.
This leaves plugin settings, custom mappings and accessible records in place.
Do not clear the cache or reset Git. If the fast-forward fails check
`git status` for local edits. Leave inner menus visible during testing.

## Collect one short trace

```bash
noctalia msg plugin amancode22/global-menu:service all debug-on
log="${XDG_STATE_HOME:-$HOME/.local/state}/noctalia/plugins/data/amancode22/global-menu/menu-debug.jsonl"
tail -n 20 -F "$log"
```

Focus Mousepad, click File → New on a blank document, then try Chrome →
New Tab. Use a small bar width budget such as 180 logical pixels to test
the arrow. Repeat using the HUD and with Accessible menus both off and on.
Press Ctrl+C in the terminal after testing and stop logging.

```bash
noctalia msg plugin amancode22/global-menu:service all debug-off
tail -n 60 "$log"
```

The private file is opt-in per daemon run and rotates by truncation at
roughly 1 MiB. It uses an app ID digest, backend, counts, sequence numbers,
flags and reason codes. It excludes tokens, titles, action labels, keystrokes,
object paths, process lists and raw exception strings. Debug-off stops
collection and retains the file for inspection. Delete it when finished.

| Trace | Interpretation |
|---|---|
| No debug_started | Check the active plugin source, restart Noctalia, and confirm the service IPC target. |
| publish but no received | Check panel or launcher delivery. Verify the updated frontend and daemon both loaded. |
| expired_revision, backend_changed, action_replaced or disabled_or_hidden | The displayed binding was absent or no longer safe. Compare the adjacent generation and revision numbers. |
| focus_wait / focus_timeout | Check inactive wlr window, niri IPC availability, or probe timing. The daemon checks the original toplevel again after panel close. |
| niri_window_changed, process_changed, native_owner_mismatch | The compositor identity or native owner changed. No input should be sent. |
| native_request | D-BusMenu or GTK method result. InvalidArgs suggests a wire-type issue. A timeout does not justify a second dispatch. |
| keyboard_request | Shortcut mapping and wtype exit result. If false check wtype in Noctalia's PATH and virtual keyboard support. |
| layout | Budget, used extent before the arrow, visible and overflow counts and orientation. Change the widget width to trigger a new measurement. |
| access_result or access_rejected | Accessible learning or replay outcome. Native and mapped apps should take priority. |

An accepted request or zero exit status does not establish a visual effect.
Record app versions, source, observed effect, focus changes and whether the
fault also occurs with accessibility disabled. Never upload raw environment
dumps or private menu trees.

## What changed

- The feature branch closed the panel before starting HTTP. The handler now
  captures the row revision and submits first. It waits for focus restoration
  and restores the mapping delay used on main. Missing niri CLI or socket
  permits active wlr tracking for ordinary menus. A previously proven niri
  identity must still match, including process start time. Accessibility
  still requires niri. Probe identity is published before slower bus scans.
- Exact revision equality rejected even title and status updates. The last
  eight revisions are compared by generation, source and action binding.
  Commands are checked again after the delay. A real focus switch invalidates
  requests. A pending D-BusMenu layout update waits for its signal-driven
  rebuild. Clicking no longer rebuilds the entire reader before dispatch.
- Turning off automatic D-Bus introspection removed type inference from
  interface XML. D-BusMenu Event now supplies an explicit variant and unsigned
  timestamp for the required isvu signature. GTK retains typed targets.
- The old layout discarded headings beyond max_menus, ignored the arrow's
  width, always kept the first heading and reset the overflow selection on
  update. The panel now navigates original nested nodes from the matching
  revision. The budget uses logical width or vertical height without dividing
  by scale again. The host does not expose exact remaining space between
  neighboring widgets. The default is half the output, with an explicit
  bar_max_width override. Test resize, vertical orientation, application
  switching, a long application name and the cap set to zero and one.

## Mousepad and GTK-backed Tauri applications

From the plugin checkout run this and focus a normally launched Mousepad
within four seconds. Save work and quit old instances before comparing starts.

```bash
python3 tools/check-desktop.py
gsettings list-recursively org.appmenu.gtk-module.wayland
```

The helper reads selected flags and checks the loaded shared object. If
niri reports the XWayland satellite, use the actual GTK process instead,
for example `python3 tools/check-desktop.py --pid "$(pgrep -n -x mousepad)"`.
It cannot determine the backend from the shared object alone. Match its
app digest with publish or inspect the application menu's About view.
A shortcut or accessibility source cannot establish native GTK export.

The optional Terra appmenu-gtk-module-wayland package supplies a session
script. Inspect it with `cat /etc/profile.d/appmenu-gtk-module-wayland.sh`.
If installed, log out and back in before checking a normal launcher start.
A terminal exporting variables cannot change a running shell's environment.
If the launcher does not read profile.d, set the following in the existing
niri environment block in ~/.config/niri/config.kdl for future launches.
Preserve any existing GTK_MODULES entries by appending the module with a
colon. Do not add it twice. This is an optional session-wide change.

```kdl
environment {
    GTK_MODULES "appmenu-gtk-module-wayland"
    UBUNTU_MENUPROXY "1"
}
```

Run `niri validate`, log out and in, restart the application normally and
check the loaded module again. A systemd or D-Bus activated launcher can
inherit a separate environment. Inspect the actual process using the helper.
Check run-on-wayland for native GTK, module lists and any explicit
UBUNTU_MENUPROXY=0 override. The prior ExcaliApp test used XWayland.
Module support varies by toolkit and app. Chrome, GTK4 and arbitrary web
menus cannot be hidden using this GTK3 procedure.

**Keep always-show-inner-menu true until native commands work reliably.**
It was intentionally set true in earlier tests. This keeps the inside menu
visible even when the module exports one. Only after verifying native
activation for affected apps, optionally allow the module to hide menus
when a registrar exists. This is a shared preference, not a per-app check.

```bash
gsettings set org.appmenu.gtk-module.wayland always-show-inner-menu false
```

Restore immediately if necessary and restart affected applications.

```bash
gsettings set org.appmenu.gtk-module.wayland always-show-inner-menu true
```

See [module settings](https://github.com/guiodic/appmenu-gtk-module-wayland#gsettings)
and [the remaining desktop checks](LIVE_CHECKS.md).
