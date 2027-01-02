# Phase 6 verification for PR 13

27 December 2026 · Local branch `phase6/discovery-shield` · Fedora 44

The cumulative series starts after `b1e740b0ce90df836f870ab63d5f8b0721a7acde`.
It retains Antigravity's `d9b61eb`, `2ea80f4`, `385c658` and `d975796`.
No push, merge or PR creation. The companion archive contains the format
patches, this report, regression output, selected event records and 23
screenshots. Numbers below refer to the screenshot filenames.

## Implementation

- The service owns shield visibility. The renderer acknowledges a successful
  render on the requested output. The daemon refuses unknown placement and
  expires an unanswered request after three seconds without launching a worker.
  Layer errors cancel or block work. Failed hides stay pending for retry.
  The acknowledgement proves a successful API call, not physical scanout.
- Each daemon stream has its own generation history. Cancel requires an
  exact integer generation. Progress counts completed work, and validation
  has no premature percentage. Success follows validation, atomic cache
  write and publication. A shell exit marker dismisses independently of
  heartbeat restart timing. Niri workspace snapshots and focused activation
  deltas distinguish an empty focused workspace from another output changing.
- A focused application with live menu objects can have one separate AT-SPI
  event process. It verifies process start and the unique accessibility owner.
  It batches up to 128 path and property pairs every 200 ms during bursts.
  The daemon checks the watcher and generation, updates known state in place
  and coalesces structural refreshes with a 450 ms timer. Ordinary state
  changes still publish a menu snapshot. Hidden or destroyed popup objects
  may need a user-requested live read. No periodic tree scan was added.
- Optional Flatpak deployment or native executable metadata digests invalidate
  changed Ready records only when both identities are known. Interpreter
  builds and untagged legacy records can lack this proof. Schema 1 and 2
  remain readable. Failure locks, atomic replacement, private permissions,
  salted label fingerprints and the 256 KiB record budget remain in effect.
  Up to eight sanitized window records share a separate 256 KiB serialized
  memory budget keyed by compositor identity, process start and build.
  Shared-process ambiguity still blocks AT-SPI. Variants do not survive restart.
- Ribbon dispatch checks selected page, role, group ancestry, recorded
  siblings, live command and named action. Page selection is checked again
  after the input guard. The parent now recognizes tuple chains before
  serialization, fixing observed loss of the second WordCraft page.
  Localized ribbon names, nested groups and combo expansion are bounded by
  accessibility evidence. No Craft command list was added.
- Cold inspection has a 20 s session and 24 s supervisor ceiling. The
  worker waits for populated detached popup rows after a single opening
  action. Guards use live focus plus ordered workspace state. Command
  dispatch waits longer for panel focus to return. No uncertain action
  is automatically repeated.

## Automated verification

The final code was checked with Python 3.14.11. See
`reports/regression.log` in the archive. Other CI Python versions were
not run locally.

| Check | Result |
|---|---|
| Noctalia plugin lint | 0 errors and 0 warnings |
| Lua overflow, widget, panel, HUD, lifecycle and renderer harness | Passed |
| Python compileall and standalone daemon checks | Passed |
| Python unittest discovery | 120 passed in 9.260 s |
| Isolated D-Bus stress | 24 ownership cycles, real HTTP click, 80 simulated focus events, 8 AT-SPI sessions, 4 daemon lifetimes, 24 GetLayout calls and 6 heartbeats passed |
| Whitespace check | Passed |

The stress harness verified that a second daemon was refused.

### Final reliability review

- A private D-Bus fixture sent 128 unrelated document events followed by
  a menu disable. The isolated listener delivered the disable. Filtering
  against known menu paths and parents happens before batching, so unrelated
  traffic neither fills the buffer nor triggers a tree scan.
- The fixture also forced listener exit. The daemon retires stale actions
  and rows and allows two passive recovery reads per focus generation.
  Unit tests cover retry limits and callbacks from obsolete sessions.
- An isolated socket fixture drove Niri events through GLib. A hangup
  interrupted discovery and invalidated its generation. Cold discovery
  requires a live stream and a matching focused workspace snapshot.
  Each connection has two seconds to supply its initial snapshot. Reconnect
  delays are 0.5, 2 and 5 seconds, with the budget restored after 30 seconds
  of healthy tracking.
- This pass reused the earlier desktop evidence below. The disconnect
  tests used fixtures without restarting any desktop session.

## Desktop evidence

Private Niri 26.04, Noctalia 5.8.0, session bus, accessibility bus,
runtime and home directories used the working checkout. The original
nested harness was adapted for windowed Wayland, then a private Xvfb host
for Niri's winit backend to avoid background throttling. The application
clients still used nested Wayland. The primary sessions were left running.
Pointer input used the nested compositor's virtual pointer protocol.
No hardware pointer, actual dual-output setup or new fractional scaling
run was used. Earlier scaling evidence is in PHASE6_UI_HANDOFF.md.
Desktop checks ran during development. Final render-error and failure-path
hardening was covered by the subsequent automated run.

| Case | Observation |
|---|---|
| Crash and second discovery, 01–04 | Two verified nested daemon SIGKILL runs logged shield dismissal after about 66 and 51 ms, sampled every 50 ms. Those are log observations, not frame timings. The Interrupted lock survived. After archiving only the test lock, a second cold shield appeared and switching to an empty workspace cleared the shield and title. Exact same-generation reuse and old callback replay were exercised in Lua. |
| Pointer, 05–06 | A backdrop click left WordCraft Home unchanged. A separate click on Cancel logged user cancellation, published Cancelled and rejected the obsolete worker. No subsequent reopen was observed. |
| Notion, 07–10 and 23 | A pre-fix run timed out with Help still open. A later run reached six headings in about 9.3 s. File → Print produced Notion's prompt to open a page first. It was dismissed without printing. View → Zoom In, Zoom Out and Actual Size all produced application menu events. The login screen did not establish document zoom. Ctrl-minus had given no confirming app event, so Zoom Out now uses verified selection. |
| WordCraft, 11–17 | Panel Tabs → Insert changed the page. Switching internally to Home caused a state publication and passive structural update. The corrected cache held Home and Insert. Refocusing Insert reused the cache with no cold shield. Font → Font focused the field without a visible dropdown list. |
| Chrome, 18–19 | Nine shortcut headings, six visible and three overflow entries. The overflow panel showed Tab Groups, Window and Help. File → New Tab opened a second tab in a disposable profile. |
| GTK and Qt, 20–21 | GTK 3 demo application Help → About opened its dialog. A small PyQt6 QMainWindow fixture changed its label on File → Test Command. Both exported via D-BusMenu. The GTK module was scoped to the test launch. |
| WorkBuddy, 22 | A critical-component startup dialog took focus. The log also reported an invalid Wayland export role. Discovery failed. No safe application command was available. |

The Notion log excerpts in `reports/desktop-observations.txt` show
`notion_print`, `zoom_in`, `zoom_out` and `reset_zoom`. The event logs
omit titles, credentials and full application output.

On the i3-6100U laptop, one ten-second idle sample with Notion ready
measured 0.1% of one core and 50.9 MiB RSS for the daemon, 0.0% at the
sample resolution and 31.2 MiB RSS for its listener. RSS includes shared
pages. These figures exclude Noctalia, compositor and transient workers.
They do not establish peak CPU, unique memory or sustained-load behavior.

## Freebuff follow-up

1. Retest WorkBuddy when its actual main window is available. Preserve
   modal and unique-owner refusals. Do not automate through startup errors.
2. Investigate WordCraft combo focus versus expansion. Require an observed
   expanded state or owned list before exposing choices. Test additional
   languages and complex nested ribbon groups.
3. Measure sustained event bursts, cold CPU peaks and proportional memory.
   Check a real second monitor, output removal, high scaling and hardware
   input. Recheck slow Notion startup and interruption cleanup under load.
4. Internal menubar hiding remains application-controlled. See
   [compatibility notes](../../COMPATIBILITY.md). No global GTK preferences
   were changed and no automatic menu removal was introduced.
