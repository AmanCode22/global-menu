# Global Menu — Phase 5 validation report

Base: `3e362cfdaa73244715a7d666aa6676b5d4d0d513`.

The following summarizes the supplied contributor report and evidence.
Live tests were performed on Fedora 44, Niri 26.04, Noctalia 5.8.0,
Python 3.14.11, Intel i3-6100U/HD 520, 8 GB RAM, in an isolated
nested Wayland, IPC, D-Bus, AT-SPI and XDG session. These observations
precede the final integration review; they are not independent CI
or live verification of the final integrated revision.

| Application | Discovery | Activation and cache evidence | Remaining limits |
|---|---|---|---|
| Notion 7.49.0 | Six headings; Help/Troubleshooting | Print alert visually confirmed before and after restart; cached route rebound after frame allocation changed; Zoom In/Out/Actual Size dispatched | Login screen ignores visual zoom; actual panel clicks unverified |
| WorkBuddy | Real PID, in-document Edit/Window/Help/About bar and unnamed popups | Help popup visually confirmed, fixture validates discovery and popup revalidation | Offline modal takes focus; live leaf dispatch/cache pending |
| WordCraft 0.22.0 | 13 tabs, 8 command groups, 35+ controls, 4 disabled | Insert/Mailings tab switch; Bold checked state; Home/Insert schema-2 pages reused after restart | Full actual panel activation and dropdown coverage pending |
| DeckCraft 0.20.0 | Two home-screen strips | Earlier zoom/ribbon switching | Update dialog blocked blank presentation |
| ArtCraft launcher | Minimize, Maximize, Close, Settings | Not verified | No separate editor executable installed |
| GNOME Text Editor | 7 shortcut headings | Panel, HUD, overflow, 100%/125%/150% scaling visually verified | Application command effects not verified |
| Chrome | 9 shortcut headings | New Tab and Zoom In visually verified in disposable profile | Zoom Out pending |
| Ptyxis, mpv, Flatseal | Shortcut menus published | Not tested | Activation pending |

## Reported performance

| Operation | Median or reported range |
|---|---|
| Niri direct socket Windows | 0.17 ms (p95 0.22 ms) |
| Niri direct socket FocusedWindow | 0.17 ms (p95 0.21 ms) |
| Niri CLI windows | 15.61 ms (p95 15.90 ms) |
| Niri CLI focused-window | 15.71 ms (p95 16.69 ms) |
| Worker startup | 126.64 ms (p95 134.44 ms) |
| WordCraft cold learn before memoization | 524 ms |
| WordCraft cold learn after memoization | 190.8–292 ms |
| Notion cached dispatch | 250–420 ms |
| Electron popup-associated nested IPC stalls | 1.3–2.0 s |

## Contributor-reported automated validation

- Python compilation and daemon checks passed.
- 101 unittest tests passed.
- Lua overflow harness passed.
- Noctalia plugin lint: zero errors and warnings.
- Stress tests passed.

## Changes and review

- Bounded worker-process IPC timeouts and a single guarded retry.
- Bounded transient IPC backoff (5 s, 30 s, persistent lock after three
  failures) rather than unbounded rediscovery.
- Shallow DOCUMENT_WEB menubar-only traversal, without exposing document
  content; unique newly appeared unnamed popups rechecked at activation.
- Explicit ribbon groups, localization-aware tab checks, disabled
  command display, memoized read-only discovery and restricted transient
  object-disappearance handling.
- Schema-2 cache with schema-1 compatibility, privacy-safe unknown labels
  and selected-page revalidation. Contributor verified two cached pages
  across WordCraft restart.
- Final integration fixes: verified ribbon-group rehydration and
  persistence, tighter generic tab/group privacy recognition, byte-budget
  eviction, recency update, and live disabled-command recovery. These
  fixes have targeted regression coverage; full CI and real-desktop
  verification of the integrated version are separate.

No host compositor was restarted, no other compositor installed, no
Mousepad/FeatherPad reinstallation and no Tauri compilation. Existing
GTK appmenu module hiding should remain explicit opt-in and must not
automatically change global user settings. Notion actual panel clicks,
WorkBuddy leaf actions, DeckCraft editor, ArtCraft editor and complete
live verification of the integration changes remain follow-up work.
