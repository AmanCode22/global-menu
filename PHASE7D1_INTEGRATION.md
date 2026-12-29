# Phase 7D.1 integration verification

29 December 2026 · PR #13 · plugin API 42

Reviewed the Work agent's cumulative patch, implementation report and
verification ledger against fetched head `56a2c36`. The patch applied without
conflict on `codex/phase7d1-integration`. The original patch is isolated in
`0b05e36`. No new runtime dependency or compositor feature was added.

## Additional finding

On the patched tree, two wire tests still sent Close Window to the old
handle between a WLR state event and its done event. Both current-handle
deactivation and competing activation reproduced the problem. Commit
`159e601` suspends dispatch and invalidates captured evidence immediately
while properties remain staged. A committed popup deactivation retains
the presentation handle. The two regression tests passed after the fix.

Commit `054a0e1` exercises the production panel's choice of native Quit
or pinned Close Window and adds a real private-bus test for two exporters
claiming ID zero, an unrelated unregister and a delayed unregister.

## Local results

- Baseline 189, supplied patch 222, final 224 tests passed per interpreter
  on Python 3.11.16, 3.12.14, 3.13.15 and 3.14.11. Python 3.11 was installed
  in a temporary directory. Both workflow-equivalent suites passed with
  compilation, standalone daemon assertions, manifest, translations,
  shortcut archive, Lua 5.4 syntax, independent and overflow harnesses.
  Noctalia lint reported zero errors and zero warnings.
- The sandbox mapped root-owned /tmp to nobody. The private state checks
  correctly rejected those ancestors. Host runs used the real ownership,
  unchanged filesystem checks and Unix sockets. No transport substitution
  was needed for the suites.
- Private D-Bus stress passed 24 ownership cycles, shared ID zero,
  delayed replies, 80 focus changes, an HTTP-triggered native click,
  eight AT-SPI sessions, four actions and four refusals, listener filtering,
  workspace loss and supervisor shutdown. Four daemon lifetimes produced
  24 layouts and six heartbeats. Compositor evidence for the bus-only click
  was simulated. The exporter PID and start ticks were real.
- Tests also covered oversized worker output, HTTP saturation and partial
  requests, native tree limits, ownership changes, stale identities,
  access guards, diagnostic canaries, unsafe files and pidfd validation.

## Desktop effects and limits

Two private Xvfb sessions ran installed Niri and Noctalia with isolated
homes, storage, Wayland sockets and session buses. The repository daemon ran
separately, driven through authenticated HTTP. Relays interrupted only the
test daemon's connections. The production panel was exercised in Lua.

- Both same-app fallback windows survived a rejected Quit. Close Window
  removed only the selected fixture. On the final tree a rapid focus
  round trip during delayed Close and a replay of the old menu revision
  left both windows alive.
- A GTK GApplication callback fired before and after each Wayland interruption
  and again after IPC recovery. Observed display recovery took about 0.21 s
  on the supplied patch and 0.31 s on the final tree. Each is a single sample.
- The supplied patch recovered the ordered Niri stream about 5.3 s after a
  90-second IPC-only outage. The final run used a shorter outage and confirmed
  a queued activation was rejected without a callback while IPC was unavailable.
  A fresh activation succeeded after stream recovery. Both pidfd shutdown
  checks exited cleanly and removed the daemon PID file.
- These checks did not cover a full live plugin reload, a full compositor
  restart in this phase, real Flatpak proxy replacement, XWayland satellite,
  conflicting GTK exporter paths or a broad desktop accessibility matrix.
  Socket replacement and restart are covered by wire fixtures. A remote
  application can still change focus after the last local check. Hosted
  workflow results are separate from local verification.
