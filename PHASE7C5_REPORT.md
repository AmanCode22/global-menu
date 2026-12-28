# Phase 7C.5 verification

28 December 2026 · PR #13 · plugin API 42

Fetched and verified `8bef8c2` on `feature/wayland-menu-discovery`.

| Commit | Change |
|---|---|
| `940d6c6` | Preserve event-driven activation while the reader attests the exact current revision. Keep original timestamps and bound one-shot IPC observations by age. Recheck authorization for deferred input and window commands. |
| `bf06267` | Run connection attempts and synchronization on one reader. Retire lifetimes on loss, bound pending notifications and recover individual managers. |
| `7e5159f` | Publish changing capabilities to Luau, cancel detached work, clear live variants and restart workspace tracking after a long outage. Exercise real snapshot authorization in dispatch tests. |

## Confirmed failures

- On the fetched branch, Chrome New Tab, a GTK GApplication Test action and
  WordCraft Back all produced `stale_snapshot` at 15, 30, 60 and 120 seconds.
  Each series started after focus settled. Requests at prior checkpoints
  were the only test interactions. The transport accepted requests before
  dispatch refused them. None of the twelve commands took effect.
- The original reader stopped on EOF and the daemon discarded the bridge
  on startup failure. The old handshake used a wall clock and a per-read
  timeout. The normal reader ignored display errors. These were source
  findings. Stream and socket tests exercise the replacement.
- The first real compositor restart restored GTK but exhausted the separate
  Niri workspace retries during a 17-second outage. WordCraft reported
  Shield placement unavailable. The daemon now attempts the stream again
  on a newly synchronized connection. A fresh ordered snapshot remains
  necessary. The second restart restored discovery on output winit.

## Recovery behavior

A socket failure invalidates WLR permissions and clears pending objects
before GLib drains the pipe. GLib cancels discovery, dismisses the shield,
retires bindings and replaces the menu and HUD index. A single reader
closes and replaces its socket. It waits 75–100% of a doubling interval
from 250 ms to 8 s. Only 30 seconds of readiness resets the retry budget.
Shutdown interrupts socket reads and backoff. The connection epoch counts
attempts independently of manager lifetimes.

A registry round trip and post-bind synchronization precede readiness.
WLR and list synchronization use distinct callback IDs. Workspace topology
requires manager done. A finished manager can bind again while its global
is present. A removed global must be advertised again. Fatal display errors
restart the transport. Detached snapshots cannot claim ongoing focus and
list-only connections supply no action authority. The existing popup
exception for native activation still requires live compositor and process
proof. Bring All to Front checks the synchronized manager and live minimized
handles without requiring an active window on an empty desktop.

## Isolated desktop results

Private Xvfb, Niri and Noctalia instances used separate homes, storage,
runtime directories, Wayland sockets, session and accessibility buses.
The repository daemon ran separately from the installed shell. The harness
used its authenticated command endpoint and an isolated GTK layer-shell
cover for discovery acknowledgement. Production Luau shield behavior was
tested with the shell harness. No live primary session configuration was used.

| Application | Integrated result |
|---|---|
| Chrome | Sent New Tab at all four checkpoints. Screenshots showed a second tab and increasing tab count, including after reconnect. The Noctalia welcome panel obscured part of the tab strip, so an exact count at every checkpoint is unverified. |
| GTK GApplication | Five callback markers for four checkpoints and a post-reconnect click. A separate complete Niri restart produced one callback before shutdown and one from a relaunched fixture after recovery, with the same daemon. |
| WordCraft | Back restored the editor from the startup File surface. After the full restart, Insert, Home, Insert and Home at 15, 30, 60 and 120 seconds produced alternating live Pages/Tables and Clipboard/Font groups. Back was needed to leave File before the first ribbon command. |
| Notion | Not rerun. The user Flatpak profile was outside the private test home. |

The first nested host terminated before the initial WordCraft series
finished. The replacement harness tracked its own process group. A later
complete series supplied the ribbon results. A real restart terminates
Wayland clients, so separate relay tests interrupted only the bridge socket
while existing clients stayed open. For full restarts the harness maintained
a private stable Niri IPC symlink as the compositor PID changed. A changed
socket path without an updated endpoint remains unsupported.

## Measurements

- Relay interruption to observed ready, including polling, was 271 ms
  for Chrome and 240 ms for GTK. The respective menu times were 280 ms
  and 1.828 s. One sample each. Daemon RSS stayed at 46,960 and 46,744
  KiB respectively. Both returned to 16 descriptors and five threads.
- During the second full restart the daemon reached connection epoch 7.
  Over a 10-second retry sample CPU grew by 0.01 s (about 0.1% of one
  core at tick resolution). RSS stayed at 51,716 KiB and descriptors
  went from 16 to 14 and back to 16. Five threads throughout. The first
  17-second sample cost 0.02 CPU seconds with unchanged 51,944 KiB RSS.
  These are short observations. No long-duration leak claim is implied.
- With gtk3-demo and the GTK fixture on separate occupied workspaces,
  20 alternating switches took 10.312 s including one second to settle.
  Daemon plus reaped child CPU rose 5.24 s (51% of one core), RSS rose
  128 KiB, and descriptor and thread counts were unchanged. Phase 7B
  measured 5.881 s, 2.43 CPU seconds (41%) and +24 KiB. This run used
  230 ms sleeps plus CLI overhead with other nested sessions running.
  The higher cost warrants follow-up. The differing cadence and load
  prevent attributing the difference to reconnect code alone.
- The private daemon PID file disappeared on shutdown. Four remaining
  test helpers (three relays and an accessibility registry) were stopped
  and a repeat check found no processes matching the private homes and
  runtime directories. Test logs, profiles and authentication tokens are
  excluded from the repository.

## Local verification

185 tests passed on each of Python 3.11.16, 3.12.14, 3.13.15 and 3.14.11.
Python 3.11 was provisioned temporarily under /tmp. Both workflow-equivalent
checks passed, including compilation, standalone daemon checks, TOML,
translations, shortcut archive validation, Lua 5.4 syntax, independent and
overflow harnesses. Noctalia plugins lint reported zero errors and warnings.
Whitespace checks passed.

Private D-Bus stress passed 24 ownership cycles, 80 focus events, HTTP
click delivery, eight AT-SPI sessions with four guarded actions and four
refusals, listener filtering, workspace hangup, supervisor pipe closure,
four daemon lifetimes, 24 layouts and six heartbeats. Socket tests cover
replacement, partial handshake failure, fatal errors, reused IDs, reduced
capabilities, manager termination, delayed drains, retries and shutdown.
Real desktop runs preceded the final fixture and transport hardening edits.
The full application matrix and extended performance work remain for 7D.
