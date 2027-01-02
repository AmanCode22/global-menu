# Fedora 44, niri and Noctalia regression checks

Mousepad and Chrome showed commands but did not execute them. Overflow
also failed on the reported desktop. The following checks distinguish
possible causes. No desktop success is assumed.

## Update the existing local checkout

```bash
cd ~/noctalia-plugins/global-menu &&
git switch feature/wayland-menu-discovery &&
git pull --ff-only origin feature/wayland-menu-discovery
```

Restart Noctalia to reload both the Luau entries and Python process.
This leaves plugin settings, custom mappings and accessible records in place.
Do not clear the cache or reset Git. If the fast-forward fails check
`git status` for local edits. Leave inner menus visible during testing.

## Reproduce the isolation test

On Fedora 44, check for the system bindings and test runner. The script
installs nothing. The CI job installs python3, python3-dbus,
python3-gobject-base, dbus-daemon and dbus-tools in a Fedora 44 container.

```bash
cd ~/noctalia-plugins/global-menu
python3 -c 'import sys, dbus, gi; print(sys.version, dbus.__version__)'
command -v dbus-run-session
bash tests/stress.sh
```

The script creates a disposable session bus and temporary home, disables
desktop targeting in the test processes and uses Python allocator checks,
fatal GLib criticals and faulthandler. Run it as your normal user. Never
run the Python fixture directly on your desktop bus. For a longer run use
`for i in {1..10}; do bash tests/stress.sh || break; done` in Bash.

One run cycles the registrar 24 times including stale replies and connection
loss, simulates 80 focus events through the bridge, and checks a separate
application process receives a native click. A fixture provides real D-Bus
AT-SPI interfaces for four accepted and four refused actions. Four daemon
starts exercise debug persistence, repeated discovery, duplicate launch,
six heartbeats in the first process and TERM during work.
One "global-menu already running" rejection is intentional. No real
compositor, user application or keyboard injection participates.

## Validate the desktop before testing hiding

Restart Noctalia after updating. Confirm the loaded checkout in the shell
log. Enable diagnostics below, then monitor the data directory for two
minutes in a second Bash terminal. Adjust the directory if your installation
uses another state root. You can locate it with
`find "${XDG_STATE_HOME:-$HOME/.local/state}/noctalia" -path '*/global-menu/daemon.pid'`.

```bash
data="${XDG_STATE_HOME:-$HOME/.local/state}/noctalia/plugins/data/amancode22/global-menu"
pid=$(cat "$data/daemon.pid") &&
for i in {1..30}; do
    test "$(cat "$data/daemon.pid")" = "$pid" && kill -0 "$pid" || break
    ps -p "$pid" -o pid,etimes,rss
    sleep 4
done
grep -E '"event": "(startup|ready|heartbeat|shutdown|bus_disconnected|probe_failed)"' "$data/menu-debug.jsonl" | tail -35
```

First leave accessibility off. Alternate between Mousepad and Chrome,
open and dismiss panels, use the HUD and change focus mid-request.
Expect one PID, advancing elapsed time and heartbeats about four seconds
apart. Check that the shell reports no allocator errors or heartbeat loss.
Reload the plugin three times separately. Expect one replacement PID per
reload and no duplicate registrar errors. Repeat with accessibility on,
then try previously cached menus. Do not clear locks to make the test pass.

The watchdog stops after three consecutive short failures. Reload after
collecting diagnostics. If IPC cannot reach startup, create the marker in
the actual plugin data directory with `touch "$data/debug.enabled"` and
reload. Remove it with debug-off or, while stopped, with
`rm -f "$data/debug.enabled"`. Noctalia's IPC acknowledgement alone
does not prove that the daemon processed the command.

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

Logging is opt-in and stays enabled across restarts until debug-off.
The private file rotates by truncation at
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
The latest normal launches had always-show-inner-menu false and the
module was absent from both process environments and memory maps. A profile
script on disk does not establish inheritance. Treat this separately from
the D-Bus lifecycle failure. The earlier test set the preference true. This keeps the inside menu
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
and [the remaining desktop checks](../../LIVE_CHECKS.md).


## Nested Niri / Noctalia test follow-up (user-provided report)

A nested Niri 26.04 / Noctalia 5.8.0 session used private Wayland,
IPC, D-Bus and XDG directories. Starting the private accessibility
registry after enabling accessibility allowed Mousepad enumeration
(331 objects, exact PID, no traversal errors). Two ATK warnings remained.
Mousepad's native menu was displayed and a Line Numbers toggle was
visually observed after keyboard selection and a focus-guard adjustment.
The report does not isolate whether refocusing the nested window or
the code change was decisive. Chrome's mapped Zoom In was submitted
but its visual effect was not verified. Craft apps, Notion and FeatherPad
published fallback menus; WorkBuddy publication timed out. No full
compatibility claim is warranted. Tauri compilation was blocked by
missing WebKitGTK development dependencies. No new median or p95
activation measurement was established.

The reviewed guard adjustment is intentionally narrower than the
submitted local patch. Only explicit native D-Bus dispatch may bypass
a stale activation bit, with exact live compositor window/app/PID/start
identity and normal native owner/action checks. Discovery, keyboard
input, XWayland satellite identity and protocol-only targets cannot
use this exception. Tests cover identity changes, missing IPC, stale
or absent process identity, and window switching.


## Phase 3 nested desktop follow-up (supplied test report)

Base: 87e178055473ff528b69e6252a38a6fec4cab5d1. On the nested
Niri 26.04 session, the submitted patch enabled status-bar zoom-pair
discovery and anonymous shallow command strips. WordCraft Zoom In/Out
and Insert and DeckCraft zoom and Insert had visible effects through
normal authenticated service dispatch; this skips panel navigation.
Mousepad File/New created a visible tab via the panel, and Chrome
New Tab changed the title four times. FeatherPad RPM and Geany
exported native D-BusMenu; FeatherPad action effect was unverified.
GNOME Text Editor used mappings. ArtCraft partially discovered tools
and settings, then IPC failed; Notion had no menubar on retry;
WorkBuddy had a traversal error and IPC failure. No full compatibility
claim. Tauri build remained blocked by missing WebKitGTK development
files. Cache reuse was observed after a shell restart, not comprehensively
after application restart. The final timeout changes were not live-tested.

Ten Niri Windows IPC requests per method on the loaded laptop:
CLI median 115.31 ms, p95 998.78 ms; direct socket median 15.67 ms,
p95 30.31 ms. Chrome service New Tab to title-change median 667 ms,
p95 3015 ms (four samples). These are not whole-menu speedups or
independent validation of the reviewed revision.

The imported changes have additional bounded socket reads, explicit
no-focused-window refusal, distinct visible command-strip evidence
and reversible window requests pinned to the captured active handle.
The weakly typed strip recognizer remains vocabulary-dependent;
localized and arbitrary custom controls are not universally supported.
The frontend harness now uses portable bounds and a successful queue
stub. Repeat real panel interaction, overflow, restart and multi-window
tests before merging.


## Phase 4 Notion discovery follow-up (user-reported nested tests)

The submitted three-commit patch based on be85c46 corrected the IPC
mock, pruned document bodies during chrome discovery, recognized
retained hidden Notion menubars and controller-only popup relations,
and recognized wrapped Electron headings and detached frames.
The agent reported an exact Flatpak proxy match, discovery of all six
Notion headings in 2.84 seconds including Help/Troubleshooting,
and reopening a saved View route under a new process. These were
direct daemon accessibility-code tests, not complete panel tests.
Zoom activation remained unverified after Niri IPC timed out; the
nested session ended during the Print test. WorkBuddy startup failed
and the compositor reported PID 0; safe dispatch remains unavailable
in that case. ArtCraft, full panel interaction, and comprehensive
cache refresh across restarts remain open.

Reviewed integration adds active detached-frame validation at popup
recheck, and rebinds descendant routes within a verified changed
frame for this invocation only. Unknown or ambiguous structure still
refuses; no PID or keyboard focus check was relaxed. The supported
wrapper shape is specific structural evidence, not universal
recognition of arbitrary custom Electron menus.


## Phase 5 live validation and fixes (base: 3e362cf)

- **Niri IPC / `wtype` stall root cause**: On the nested Niri 26.04 winit
  backend (Intel i3-6100U / HD 520), opening detached Electron popups
  stalled Niri's IPC and `wtype` roundtrips for 1.3–2.0 s (idle socket
  latency is 0.17 ms median). Worker-thread `_niri_request` timeout was
  raised from 1.25 s to 3.0 s (main thread remains 0.35 s), `Keyer.down()`
  from 1 s to 4 s, and detached `close_level()` from 1.25 s to 2.5 s.
  `_guard()` retries once on transient `ipc_unavailable` without relaxing
  identity checks. Transient `ipc_unavailable` during cold learning no
  longer writes a permanent failure lock to cache.
- **Notion 7.49.0 (Flatpak, Electron 45.3.1)**: Live discovery of all six
  headings (`File`, `Edit`, `View`, `History`, `Window`, `Help`) including
  `Help -> Troubleshooting` (15 children) reproduced. Cached activation
  succeeded for `View -> Zoom In` (420 ms), `View -> Zoom Out` (337 ms),
  `View -> Actual Size` (250 ms), and `File -> Print` (406 ms, visibly
  opened Notion's Print alert dialog). Across a fresh Notion process with
  `Help` opened first (shifting `Help` from `[7,0,0,1,0]` to `[2,0,0,1,0]`),
  cached `File -> Print` dynamically rebound and executed in 350 ms without
  mutating the cached routes.
- **WorkBuddy AI**: Launched directly in the nested compositor environment
  with a real PID (no PID 0). Its real `role=34` menubar (`Edit(E)`,
  `Window(W)`, `Help(H)`, `About(A)`) sits two levels inside `role=95`
  (`DOCUMENT_WEB`) and spawns unnamed `role=33` sibling popups without
  AT-SPI relations. Added a bounded shallow menubar-only probe inside
  `role=95` (max depth 3, max 24 nodes, yields only `role=34`; never
  exposes document text or surfaces) and unique newly-appeared unnamed
  `role=33` popup association gated on `EXPANDED(10)`, zero pre-existing
  popups, and zero conflicting relations.
- **Structural ribbon discovery & multi-page cache**: WordCraft blank
  document exposes an explicit `role=38` `Ribbon` with 13 tabs and a
  sibling active-page panel containing 8 named command groups (including
  combo boxes and disabled controls). Added structural `ribbon_group`
  recognition (no English group/control allowlist required inside a
  verified ribbon page), `role=11` combo box support, read-only disabled
  control representation (`control_disabled=True`), per-`learn_surfaces()`
  read memoization, `UnknownObject` resilience during live tab switches,
  and schema-2 persistent multi-page caching (up to 12 pages, 256 KiB cap,
  privacy-hashed non-standard tab keys, schema-1 backward compatible).
  WordCraft discovery improved from 524 ms (4 surfaces, 6 controls) to
  190.8–292.0 ms (10 surfaces, all 13 tabs, 35+ controls including 4
  disabled commands).
- **Noctalia panel UI**: Live nested panel verified on GNOME Text Editor
  (7 headings, overflow arrow, launcher HUD search, and scaling at
  100%, 125%, 150% on output `winit`). Ptyxis (5 headings), mpv (7 headings),
  and Flatseal (4 headings) also detected via `shortcut` backend.
- **Review fixes**: Dynamic ribbon tab revalidation on
  `refresh()`/`activate()`, strict `_wait_popup()` revalidation on unnamed
  WorkBuddy popups, `live_ribbon_tab()` multi-page cache reuse verified
  across WordCraft restart, salted BLAKE2b fingerprinting for unknown
  `ribbon_group` names, restricted `_is_vanished()` handling,
  explicit subprocess IPC timeout and bounded transient IPC backoff.
  Chrome disposable profile verified (shortcut backend, New Tab and Zoom In).
  101 tests passed in the contributor's original environment.



Integration follow-up: accept rehydrated ribbon-group labels only after
fingerprint verification, redact them again on save, require explicit
ribbon semantics for unknown groups, evict oldest pages to meet the
cache byte budget, and revalidate disabled controls before adding an
action. Added regression coverage. The stricter discovery and follow-up
fixes still require live desktop validation. See TEST_REPORT.md.
