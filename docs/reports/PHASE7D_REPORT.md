# Phase 7D.2 & 7D.3 Report — Recovery Hardening and Adaptive Performance

29 December 2026 · PR #13 · `feature/wayland-menu-discovery` · plugin API 42

Builds on Phase 7D.1 (`a46b39e`). No new runtime dependencies and no
additional compositor protocols were added. All Phase 7D.1 security checks,
explicit identity mappings, Discovery Shield requirements, native activation
guards and compositor independence are preserved.

## Phase 7D.2 — Recovery hardening

Commits: `f96333d`, `92cba19`

- **Protocol destruction & namespace collisions** (`daemon/ext_workspace.py`,
  `daemon/ext_toplevel_list.py`, `daemon/waybridge.py`):
  - Added cross-namespace object-ID collision callbacks (`id_in_use`) across
    `ext_workspace`, `ext_toplevel_list` and `waybridge` (`_shared_reserved_ids`).
  - Destroy live child/handle objects on `WS_MGR_FINISHED`, `global_remove`,
    malformed events and `wlr` `MGR_FINISHED` / sync timeout (`send_destroy=True`),
    preserving `wl_output` bindings on manager-only loss (`release_outputs=False`).
- **Independent manager recovery deadlines** (`daemon/waybridge.py`):
  - Replaced the shared manager deadline with per-role `_manager_deadlines`
    (`wlr`, `ext_list`, `ext_ws`) and `_expire_manager(role)` so a stalled
    manager retries only itself without tearing down healthy Wayland managers.
- **Health-based backoff reset** (`daemon/waybridge.py`):
  - Tracked `_manager_healthy_since` and `_connection_healthy_since`; backoff
    resets only after ≥30 s of synchronized health rather than elapsed downtime.
- **Immutable snapshots & timestamps** (`daemon/waybridge.py`,
  `daemon/ext_toplevel_list.py`, `daemon/globalmenu_daemon.py`):
  - Copy-on-write `Toplevel` publication (`copy(win)`) at `H_DONE` and skipped
    timestamp refresh / republish on empty `H_DONE` / `TL_DONE`.
  - `_same_window()` compares verified `ObjectLifetime` instances via
    `.matches()` so immutable copy-on-write title updates never break pinned
    actions while handle retirement, `_renew_pin` and `app_id` changes still
    invalidate.
- **Bounded shutdown & notification queues** (`daemon/waybridge.py`):
  - Bounded `stop()` thread join (`timeout=1.5`) with `_pipe_lock` guarding
    wakeup pipe close/write.
  - Coalesced non-disconnect `topology` / `toplevel_list` notifications and
    capped the queue at 128 without raising overflow errors or dropping
    disconnect transitions.
- **Regression tests** (`daemon/test_phase7d2.py`, `daemon/test_reconnect.py`,
  `daemon/test_phase7d1.py`, `daemon/test_providers.py`): 231/231 tests passed
  on Python 3.14 and 3.13; Lua harnesses, Noctalia lint and `tests/stress.sh`
  passed.

## Phase 7D.3 — Profiling & adaptive performance optimization

### Root cause found on HP Pavilion x360 (Intel i3-6100U, 8 GB RAM)

During occupied-workspace switching at 180–230 ms cadence, the fixed
`PROBE_COALESCE_MS = 35` timer launched a `bus_worker.py` subprocess on nearly
every switch. `pending.cancel()` only cancels queued futures, so already-started
interpreters burned ~200–250 ms CPU importing Python/`dbus`/`accessible` before
being terminated. `emit_current()` also serialized the menu tree to JSON twice,
and `bus_worker.py` unconditionally imported `accessible.py` during native
menu probes.

### Changes

- `daemon/globalmenu_daemon.py`:
  - Added adaptive probe coalescing (`_adaptive_probe_delay()` using a 1.0 s
    sliding `deque(maxlen=12)`): ≤2 resolves → `35 ms` (`PROBE_COALESCE_MS`),
    3–4 → `150 ms` (`PROBE_MODERATE_COALESCE_MS`), ≥5 → `350 ms`
    (`PROBE_BURST_COALESCE_MS`).
  - **Authorization revocation remains 100% synchronous** inside `resolve()`
    and is never debounced.
  - Added late token/`self._resolve_id` cancellation checks in `_launch_probe()`
    and `_probe()` before and during `supervisor.run()`.
  - Eliminated double `json.dumps(self.last_tree)` via
    `StdoutBridge.emit_menu(..., encoded_tree=...)` and skipped
    `_add_accel_labels()` when `self.last_tree` is empty.
- `daemon/bus_worker.py`: Moved `import accessible` into `access()` so native
  probes avoid importing `accessible.py`.
- `daemon/test_phase7d3.py`: Regression coverage for adaptive scaling/reset,
  **1,000 randomized focus transitions with 0 stale activations**, and
  single-pass `StdoutBridge.emit_menu()` serialization.
- Updated `daemon/test_protocol.py` (patch `accessible.Session` directly) and
  `daemon/test_providers.py` (expect `PROBE_BURST_COALESCE_MS` on 5 rapid
  switches).

### Measured results (isolated Xvfb + nested Niri 26.04 + 2 GTK3 menu windows)

Private `dbus-run-session`, `NO_AT_BRIDGE=1`, 20 alternating occupied-workspace
switches + 1.0 s settle + 3.0 s idle sample + 50 `/hud-search` queries.
Primary desktop session was untouched.

| Run | Cadence | Elapsed (s) | CPU (s) | CPU (% of 1 core) | Idle CPU | HUD median / p95 (ms) | RSS start→end (KiB) | Threads | FDs | Single-window discovery (ms) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: |
| 7D.2 baseline | 230 ms | 6.711 | 4.98 | **74.20%** | 0.00% | 1.95 / 2.84 | 53152→53280 (+128) | 5→5 | 17→17 | — |
| 7D.3 run 1 | 230 ms | 6.200 | 1.01 | **16.29%** | 0.33% | 1.71 / 1.94 | 53264→53384 (+120) | 5→5 | 17→17 | — |
| 7D.3 run 2 | 230 ms | 6.440 | 1.29 | **20.03%** | 0.33% | 2.06 / 2.77 | 53152→53280 (+128) | 5→5 | 17→17 | — |
| 7D.3 run 3 (with pre-warmed GTK menu) | 230 ms | 6.150 | 1.06 | **17.23%** | 0.00% | 1.37 / 1.93 | 53172→53288 (+116) | 5→5 | 17→17 | **339.6** |
| 7D.3 run 4 (faster burst) | 180 ms | 5.361 | 0.63 | **11.75%** | 0.00% | 1.94 / 2.88 | 53340→53448 (+108) | 6→5 | 17→17 | — |

Target summary:

- **Combined CPU reduction (230 ms occupied-workspace workload):** mean
  `17.85%` (`1.12 s`) vs `74.20%` (`4.98 s`) → **−75.9% CPU % / −77.5% CPU time**
  (target: ≥30%).
- **Idle CPU:** `0.00%–0.33%` of one core (target: <0.5%).
- **Warm HUD queries:** `1.37–2.06 ms` median, `1.93–2.88 ms` p95 (target: <5 ms).
- **Stale activations:** `0` across 1,000 randomized focus transitions in
  `test_phase7d3.py`.
- **Bounds:** RSS delta `+108` to `+128 KiB`, threads `5→5` (`6→5`), FDs `17→17`,
  only `probe_complete: 1` per settled burst.
- **Single-window discovery:** `339.6 ms` measured on a pre-warmed isolated
  workspace switch (delay remains `35 ms`).

## Verification

- **Python 3.14 & Python 3.13 (host):** `compileall`, `test_daemon.py`, and
  `unittest discover -p 'test_*.py'` — **234/234 passed** on each interpreter.
- **Lua / Noctalia:** `luac -p entries/*.luau`, `tests/independent.lua`,
  `tests/overflow.lua`, `noctalia plugins lint .` — passed with 0 errors,
  0 warnings.
- **Isolated D-Bus stress (`bash tests/stress.sh`):** passed (24 ownership
  cycles, shared ID zero, Niri stream hangup, HTTP native click, 80 focus
  events, listener filtering, 8 AT-SPI sessions, 4 daemon lifetimes).
- **Metadata:** `plugin.toml` (`plugin_api = 42`), `translations/*.json`,
  `daemon/shortcuts/apps.zip`, and `git diff --check` passed.

## Remaining limitations

- Python 3.11 and 3.12 are not installed locally on this host; compatibility
  for those interpreters is verified by the hosted PR workflows.
- `single_discovery_ms` was measured after pre-warming the first GTK menu
  export; an identical baseline single-window measurement was not captured
  before 7D.3 edits, though the isolated switch delay (`35 ms`) is unchanged.
- Standard sandbox remaps root-owned `/tmp` to `nobody`, so `private_state`
  host checks were executed outside the sandbox with unchanged ownership
  validation (matching `PHASE7D1_INTEGRATION.md`).
- No full live Noctalia plugin reload, compositor restart, or broad multi-app
  accessibility matrix was repeated in Phase 7D.2/7D.3; recovery paths are
  covered by wire and unit regression tests.
