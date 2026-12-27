# PR 13 implementation and evidence matrix

Implemented means the code path exists and has been inspected or exercised
offline. Partial means a requirement has a known scope or coverage gap.
Missing means the capability or evidence has not been delivered. No row
implies live desktop validation. See [manual checks](LIVE_CHECKS.md) and the [Phase 6 live report](PHASE6_FINAL_REPORT.md).

| Specification area | Status | Implementation and remaining work |
|---|---|---|
| 1. Registered and unregistered D-BusMenu → GTK → mapping → cache → discovery → fallback | Implemented | Daemon resolves lower sources during native probing. Blank mappings stop fallthrough. |
| 1. User overrides, settings and application mappings | Implemented | Existing archive retained. 293 mappings loaded offline. No silent install, session setting change, sandbox override or forced X11. |
| 1–2. Orbit 716011c and fc2150e | Partial | PID probing, timeout, negative cache, immediate fallback, duplicate snapshot suppression and stale generation rejection adapted. Real switching and flicker remain untested. |
| 3. Focus identity and process reuse | Partial | niri window ID, app ID, PID and start time plus wlr activation. No PID proof on wlr alone. Title is not activation proof. |
| 3. Same-ID native windows | Partial | Independent process windows use focused PID and unique owner. Shared-process GTK app actions and explicit active groups supported. No universal XID-to-niri mapping for ambiguous shared-process D-BusMenu. |
| 3. Flatpak and XWayland | Partial | Exact PID or verified proxy listener and sandbox socket. Different parents and mount roots tested with synthetic procfs. Satellite is excluded from exact PID proof. Restricted procfs can prevent a match. |
| 3. Export discovery and tray exclusion | Partial | Bounded introspection of MenuBar, GTK module and registered paths. Resolve well-known owners and exclude exact SNI Menu references found on inspected paths. Nonstandard deeply nested notifier paths and changing tray references require further coverage. |
| 3. Native protocol | Partial | GetLayout, AboutToShow, group subscriptions, properties, toggles and GTK actions supported. Some reader calls remain synchronous in the companion. No general guarantee on late unregistered exports without a new resolve. |
| 4. AT-SPI bus and traversal | Implemented | Explicit opt-in, IsEnabled, private bus, numeric roles, two-word states, bounded walk, owner checks and cancellation. Unsupported Cache.GetItems is never called. |
| 4. Generic and translated commands | Partial | Menu ancestry and matching popup ownership. Generic labels rehydrated from salted fingerprints. Dynamic groups and risky labels filtered. Some localized or ambiguous content omitted. |
| 4. Cache privacy and storage | Partial | Atomic 0600 records, 0700 directory, schema, size cap, restricted verbatim vocabulary, no persisted live state or addresses. Heuristics cannot classify arbitrary sensitive labels perfectly. |
| 5. Setup, cancel, clear, source and retry | Implemented | Opt-in plugin setting, widget setup text, app panel actions and About source. Clear retains a lock. Show app name must be enabled for controls. |
| 5. Failure locks and concurrency | Implemented | Interruption lock precedes learning. Invalid, failed and cancelled records block automatic relearning. Pending work cancelled and stale completions ignored. |
| 5. Discovery and cleanup | Partial | Alt limited to Notion. Menu roles, expandable and has-popup states support generic lazy learning. Focus guard blocks cleanup on a changed window. Unprovable detached associations are refused. |
| 6. Structural replay, routes and stale variants | Partial | Validate menu bar, ancestors, role, label, owner, popup and current leaf. One record per app with optional build fingerprint, bounded process/window variants in RAM, and selected-page checks. Unknown builds cannot invalidate automatically. |
| 6. Enabled, checked and radio states | Partial | Live reads on learn, focus, manual load and after dispatch. Named lazy commands validate on use. Fingerprint-only hidden labels still need a live read. Isolated per-owner listener batches known object changes. Closed popup objects can disappear. |
| 6. Accelerators and named actions | Partial | Space, tab and GetActions hints parsed. Verified Notion Actual Size accelerator, named direct actions and narrowly scoped unnamed actions. Other accelerator hints are display-only. |
| 6. Guided navigation | Partial | Bounded Down batches, focus guards and selected/focused, enabled, visible and showing target check before Enter. No blind second dispatch. Keyboard layout, focus races and desktop timing remain unverified. |
| 6. AccessKit / generic command surfaces | Partial | Explicit selectors plus automatic visible toolbar, nested group, zoom-pair, standard command-panel and verified ribbon-tab discovery. Explicit tab selection reads the next surface; no automatic tab cycling. Uncertain content is refused. WordCraft Home and Insert verified. Font combo accepted focus only. |
| 7. Notion and WorkBuddy | Partial | Exact WorkBuddy label and shared-branch route fixtures, synthetic nested Chromium popups, verified cleanup between headings and batched navigation covered. Notion logged Print and three View commands. WorkBuddy startup failed before a safe leaf command was available. |
| 7. WordCraft, DeckCraft, ArtCraft and LocalSend | Partial | Framework-independent visible command discovery and optional selectors, proxy handling. WordCraft panel tab switching, live changes and cache reuse verified in nested Niri. DeckCraft and ArtCraft activation remain unverified. |
| 7. ExcaliApp and inner menu | Partial | GTK module discovery, per-process launch and recovery documented. Inner hiding left to supported module settings. Native Wayland Tauri unverified. |
| 7. FeatherPad, Mousepad, GNOME Text Editor, Ptyxis, Zed and mpv | Missing | No new live regression evidence for these apps. Existing backends and mappings retained. |
| 8. Offline suites and CI | Implemented | Original daemon script plus unittest discovery, Python 3.11–3.14. Fedora 44 integration runs dbus-run-session, GLib, dbus-python and fixture applications. Tests use production resolver, cache, menu reader, dispatch, protocol and focus code. |
| 8. Shell runtime integration | Partial | Production widget, panel and HUD callbacks exercised in a Lua harness with simulated host APIs. Chrome New Tab and overflow verified in nested Niri. No new Mousepad run. |
| 8. Desktop benchmarks | Partial | Local idle CPU and RSS plus two crash dismissal measurements. No p95 or sustained-load study. |
| 8. Documentation and rollback | Implemented | README, LIVE_CHECKS, matrix and draft PR. No merge. |

## Original offline fixture coverage

The kit's 25 suggested cases are represented by production-facing tests
instead of an adapter. This mapping describes scope, not 25 additional passes.

| Fixture group | Coverage |
|---|---|
| Nine priority and lock cases | Backend tests cover native choice, blank and configured mappings, cache, disabled settings, first attempt, interruption and lock handling. Native probing is independent of accessibility locks. |
| Three native filtering cases | Protocol.test_native_paths exercises a tray reference beside genuine D-BusMenu and GTK objects and rejects nodes without menu interfaces. |
| Six activation guards | Window changes, stale routes, disabled and hidden states, mismatched owner and positive dispatch are exercised through the live-code paths. |
| Three retry cases | No implicit second dispatch on timeout or acceptance. Guided input is allowed after no suitable action was found before dispatch. |
| Four identity cases | Exact PID, satellite rejection and unverified or verified proxy checks. Socket fixture uses synthetic listener and app mount paths. |

## Orbit upstream check (2026-12-26)

The upstream default branch's latest commits remain [fc2150e (#35)](https://github.com/Unmade760/orbit-global-menu/commit/fc2150e6e4c3275dbcb05cab4a428566f4faf62e) and [716011c (#36)](https://github.com/Unmade760/orbit-global-menu/commit/716011cd208014728d19df7751f5a574bae559a2), dated December 15. Their applicable discovery/fallback ideas are already adapted above; no new upstream commits were found. GNOME-specific UI code is not copied into Noctalia.

## Cross-compositor identity follow-up

- niri, Hyprland and Sway: bounded IPC identity providers; live PID start-time and single-window proof. New providers have offline fixture tests only.
- Other compositors exposing wlr foreign-toplevel management: native menus and explicit mappings remain available subject to existing identity and keyboard guards; PID-dependent AT-SPI refuses without a provider.
- Compositors lacking focus/foreign-toplevel capability: no full compatibility claim. KDE/GNOME need additional compositor-side integration.
- Imported native export deduplication is limited to identical owner/path; competing same-tier exports are refused. State-only D-BusMenu updates republish without GetLayout; removed or key/structure-changing properties rebuild first. Hung or inaccessible owners discard incomplete results to avoid tray misclassification.

## Phase 6 placement and internal menus

Cold AT-SPI learning requires a proven Niri workspace, target window and
named Noctalia output. The other identity providers do not implement shield
placement. On those providers native menus and shortcut mappings retain
their existing guards. No separate shield switch or blur API is used.

Keep the application's original menu until equivalent actions have been
tested. The plugin changes no global GTK settings and implements no forced
hiding. Framework support varies.

| Framework | Reversible approach and limits |
|---|---|
| GTK 3 using the installed Wayland appmenu module | The installed org.appmenu.gtk-module.wayland schema exposes always-show-inner-menu, whitelist and blacklist. Registrar presence alone cannot prove action parity. For an isolated launch use a dedicated profile with the inner menu kept visible during testing. Only opt into module-controlled hiding after parity checks. Restart without the per-process module override to undo that launch choice. No shared dconf keys were changed. |
| Qt | An application can use QMenuBar native integration. The platform plugin and app control export and fallback. The test fixture exported to D-BusMenu. There is no verified plugin-side switch for arbitrary running Qt applications. |
| Electron and Chromium | Only use an app's own supported menu visibility setting if available. Hiding an AT-SPI source can remove the objects needed for activation. Notion's temporary Alt reveal remains guarded. |
| AccessKit, custom ribbons, GTK 4 and libadwaita | No verified general hiding mechanism. Keep command ribbons, header bars and application menus available. |
