# Phase 7B integration verification

28 December 2026 · PR #13 · plugin API 42

The fetched tip was `2e5e030`. Both `8040ea0` and main's `711ad49` are
ancestors. The local feature branch had diverged, so the work used a fresh
local tracking branch at the fetched tip. The Phase 6 backup remains intact.

## What changed

The 24-file integration introduced the Python HUD index, shell menu composition,
workspace sampling and session controls alongside Phase 6. The registered and
unregistered discovery paths, GTK probe, accessibility supervisor, cache schema,
privacy filters and shield renderer survived the merge. The checks below cover
both new code and older faults exposed during integration testing.

| Commit | Reproduction and correction |
|---|---|
| 9fef37f | A queued command could follow a changed target, and window actions could reselect focus after the guard. Pin the handle, compare the captured identity, reject conflicting workspace evidence and check again inside the keyboard lock or after acquiring the GTK bus. Remove unused separate input timers. Deferred refreshes preserve an empty desktop. |
| 20d3540 | A completed HUD search left obsolete rows visible on a workspace switch. State watchers invalidate replies and replace visible results via launcher.setResults. Verified with a real open launcher. |
| 5c3e6c6 | WordCraft could associate Insert controls with Home or retain the startup File surface. Require live group and child bindings before warm reuse. Recover once from visible chrome if routes disappeared. |
| 5e98c0e | Killing the daemon mid-discovery let a worker print a broken pipe traceback into the service stream. The isolated helper exits on SIGPIPE. Private-bus regression closes the parent pipe. |
| 1934775 | A live retest captured a transient tab strip without its groups. After a tab action a fresh passive session now rechecks selection and existing pages. The final run retained nine headings each for Home and Insert. |

## Environment and evidence

Fedora 44, i3-6100U, 8 GB, Niri 26.04 on a private Xvfb host and Noctalia
5.8.0. The test used its own runtime, Wayland and Niri sockets, session and
accessibility buses, home, XDG paths and application profiles. The primary
desktop was left running and untouched. The isolated shell initially exported
a catalog copy over the staging directory. Application tests started only
after isolating the catalog and checking the staged implementation. The test
copy enabled Accessible Menus and mirrored daemon output for measurements.
No packages were installed. The nested compositor quit after verification.

Times are seconds unless marked otherwise. Cold is launch to observed menu,
including application startup. Warm is a second launch for native fixtures
and workspace refocus for accessibility unless indicated. Observations include
sampling and harness overhead. A dash means unmeasured. Screenshot names refer
to the local evidence bundle. Full profiles, tokens and raw stream logs are
excluded.

| Application | Result | Backend and observed effect | Cold | Warm |
|---|---|---|---:|---:|
| Chrome 159 | PASS discovery, 9/10 effects confirmed | Nine shortcut headings. Five /hud and five /menuhud searches in fresh profiles. Nine second tabs visible after Enter. Run 2 with Notion present showed one tab at capture despite accepted keyboard dispatch. Separate rapid typing opened a tab. See search1–10, tab1–10, typing-tab and overflow. | 1.29–4.67, median 2.03 | — |
| GTK3 demo on Wayland | PASS | Per-process GTK module, D-BusMenu Help → About opened a second window in both runs. gtk-after | 0.93 | 0.86 |
| GTK3 demo on XWayland | PASS | Nested satellite, D-BusMenu About dialog. xgtkafter | 2.91 | — |
| PyQt6 QMainWindow | PASS | D-BusMenu Test Command changed the label and created the fixture marker twice. qt-after | 0.94 | 0.69 |
| GTK GApplication fixture | PASS | Native GTK menu and Gio action changed the label and published a checked state. gmenuafter | 1.22 | — |
| GNOME Text Editor 50.1 | PASS | Seven shortcut headings. New Document created a second blank tab. text-before and text-after | 4.14 | — |
| Notion Flatpak | PASS commands, document zoom NOT TESTED | AT-SPI exposed six headings. App logged zoom_in, zoom_out and notion_print. Print requested an open page. No document was opened or printed. notion-Print and notion-shield3 | ~20.7 including one second before sampling | — |
| WordCraft 0.22 | PASS tested ribbon actions | AT-SPI via AccessKit. Initial File surface, then Home, Insert and Home. Font opened the group flyout with font controls. A font-family choice list remains unverified. word-Font, retry-Insert, retry-Home, warm-retest and startup-retest | 4.84 startup, editor retry ~1.31 | 1.89 editor, 1.81 after relaunch and refocus |
| DeckCraft 0.20 | FAIL full ribbon | AT-SPI exposed Tools and Tools 2, then View in a blank presentation. No verified ribbon tabs or dropdown activation. deck-editor and deck-ready | 4.61 startup | 0.63 cached display, 1.72 editor ready |
| ArtCraft Launcher 0.21 | PASS partial discovery, editor NOT TESTED | AT-SPI exposed four Tools entries. An update dialog was present. No editor command or ribbon effect established. art | 8.33 | 0.54 |
| WorkBuddy AI 5.9 | FAIL | First 13 s run produced no usable target. Extended run with GPU disabled reached the critical-component failure dialog. Fallback only. No application command attempted through the modal. work2 | 17.85 to failure | — |
| Mousepad and FeatherPad | NOT TESTED | Absent from installed inventory. No reinstalls. | — | — |
| Included Tauri fixture | NOT TESTED | Source only. No existing build, WebKit development package absent. Left uncompiled. | — | — |

## Interaction and safety checks

- PASS for Finder, logo and About This PC via nested virtual pointer, Chrome
  overflow, /menuhud File navigation, accelerators and typing at 20 ms per
  character. No Luau CPU budget failures appeared in the shell log. Animation
  smoothness was not benchmarked.
- PASS for a live workspace change with launcher focus. The retained rows
  were replaced, the application title cleared and Finder appeared. See
  workspace. The second workspace was empty. Occupied-workspace conflicts,
  identical identities, changed handles, stale revisions, delayed IPC,
  disconnected trackers and out-of-order HTTP callbacks have automated
  coverage. Physical multi-monitor output removal remains untested.
- PASS for shield acknowledgement gating, progress, cancellation, workspace
  switching, window close, daemon SIGKILL and restart. Notion reported completed
  counts 0 through 5 of 6 before validation. WordCraft discovery completed
  at output scale 1.25. After SIGKILL the shield cleared on stream exit and
  was absent at the 0.8 s capture. The daemon restarted about 20 s later.
  Retrying then closing the application cleared the second discovery. Cached
  refocus needed no shield. See fractional, crash-after and close-after.
- Native Window merging, app-name merging, disabled filtering, settings,
  deferred verification, check/radio/selection events, restart epochs,
  unregistered discovery and power confirmations have regression coverage.
  Destructive actions were mocked only. The live D-BusMenu fixtures establish
  backend and effect, without distinguishing registration from introspection.
- Privacy constraints remain in effect. No document traversal, speculative
  dropdown click or blind retry was introduced. Existing legacy special
  cases remain. This pass added no application-specific mappings.

## Measurements

| Measurement | Observation |
|---|---|
| Idle | Empty-desktop combined baseline before code changes, same daemon PID for 300.016 s. CPU including reaped children 0.04 s or 0.013% of a core. Final RSS/PSS 52,400/35,015 KiB. The isolated catalog changed settings during setup, so this is a baseline sample, not a five-minute final-build listener measurement. |
| WordCraft peak sampled RSS/PSS | Daemon 51,608/32,804 KiB, worker 33,252/17,487 KiB, listener 32,564/16,740 KiB. Samples at about 90 ms during discovery, switching and refocus. Separate maxima, not a simultaneous sum. |
| Rapid workspace changes | 20 changes in 5.881 s including one second to settle. Daemon plus reaped child CPU 2.43 s, about 41% of one core. RSS grew 24 KiB. This is a short burst with repeated native probes and accessibility reads. |
| HUD HTTP | Chrome first New Tab query 18.04 ms, next 20 median 2.83 ms. File browse 2.36/3.75 ms, Zoom 5.96/4.02 ms. Includes local harness lookup of stream metadata. |
| Synthetic 1,000 commands | Median index build 6.36 ms, query 1.43 ms, query p95 3.58 ms. Daemon result cap 80. |
| Native activation | D-BusMenu receive to request 84–88 ms. Qt marker 108–110 ms. GTK demo second window 202–347 ms. GApplication callback 161 ms. |
| Accessibility activation | WordCraft dispatch to observed heading change 2.09 s Insert and 2.80 s Home including the fresh passive read. |
| Cache | 201 local reads per Ready file, excluding build lookup. Median/p95 WordCraft 0.89/1.37 ms, Notion 0.50/0.78 ms. |
| IPC | 251 recorded daemon pings with 4.004 s median spacing across runs. Ordered workspace events suppress adapter polling. Optional inactive-handle occupancy sampling uses 750 ms ticks with one query in flight. Full IPC call counts were not instrumented. |
| Cleanup | No application windows or daemon children remained at teardown. Nested Niri logged an explicit quit. Its remaining private AT-SPI registry was stopped. |

## Verification

129 tests passed per interpreter on Python 3.12.14, 3.13.15 and 3.14.11.
Compilation, standalone daemon checks, TOML, translation and shortcut archive
validation, Lua 5.4 syntax for every entry, both Lua harnesses, Noctalia lint
and whitespace checks passed. Fedora 44 private-bus stress passed 24 ownership
cycles, an HTTP click, 80 focus changes, eight AT-SPI sessions, four guarded
actions and four refusals, four daemon lifetimes, 24 layouts, six heartbeats,
listener overflow, workspace loss and the closed supervisor pipe. Python 3.11
was unavailable locally. Check the PR workflows for hosted results.

See [the provider plan](PHASE7C_PLAN.md) for protocol limitations and next steps.
