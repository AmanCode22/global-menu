# Phase 7C provider plan

## Current boundaries

- The Wayland registry in `daemon/waybridge.py` records both ext globals.
  Both were advertised in the nested test. Neither is bound today.
  The optional wlr foreign-toplevel manager supplies handles, app identity,
  activation and window requests. Fullscreen needs version 2. The virtual
  keyboard path also requires compositor support and wtype.
- D-BusMenu, GTK actions, AT-SPI, AccessKit bridges, the Python HUD and shell
  rendering have no inherent Niri dependency. Discovery and dispatch still
  need adequate evidence that a menu belongs to the target. Generic foreign
  handles alone do not prove a PID. A layer taking keyboard focus can leave
  a retained handle inactive.
- The identity adapters in `compatibility.py` support Niri, Sway and Hyprland.
  The occupancy adapters in `waybridge.py` also cover Umbriel. These paths
  duplicate provider selection and some socket parsing. Umbriel geometry
  requests use its own optional IPC. Occupancy alone grants no action rights.
- The ordered Niri workspace stream in `globalmenu_daemon.py` currently
  supplies the focused workspace, active window and output proof needed
  for mandatory shield placement. Consequently cold inspection remains
  unavailable without that proof. No compositor blur or fabricated output
  selection is required.

## Implementation order

1. **Normalize provider evidence.** Define one connection epoch and immutable
   snapshots with provider, seat, serial, object lifetime, capability set and
   explicit unknown values. Keep desktop occupancy, focused handle, identity,
   window management, process proof and shield placement separate. Move
   adapter selection and bounded socket readers behind a common interface.
2. **Bind ext-workspace-v1.** Negotiate the supported version, track groups,
   output membership, workspace IDs, activation state and removals. Publish
   changes only on manager done. Multiple active workspaces across outputs
   do not identify a focused seat or a particular window. Preserve unknown
   when no independent evidence resolves that ambiguity.
3. **Bind ext-foreign-toplevel-list-v1.** Track initial enumeration, identifier,
   title and app ID updates through done and closed. Retire handles at close.
   Treat this as a list. It does not authorize activation, supply a PID or
   map a window to a workspace. Keep raw titles ephemeral and out of caches
   and diagnostics.
4. **Reconcile independent sources.** Discover capabilities at registry
   add/remove and version changes. Prefer committed generic protocol evidence
   for each supported fact. Fill missing facts through optional adapters only
   when a verified identity joins the records. Never join on title and app ID
   alone. Refuse conflicting focus, reused IDs, ambiguous processes and stale
   snapshots. Keep presentation during a shell overlay separate from dispatch.
5. **Reconnect safely.** On socket loss, manager finished or global removal,
   invalidate affected epochs immediately, cancel unsafe workers, dismiss
   shields and clear actionable rows. Rebind with bounded backoff and jitter.
   Require a new coherent snapshot before enabling actions. Reset retry
   budgets only after sustained health. Prefer events over occupancy polling.
6. **Validate the matrix.** Add fake registry and wire fixtures for ext only,
   wlr only, both, neither, adapter failure and reconnect. Include two outputs,
   multiple seats, fractional scaling, renamed and empty workspaces, duplicate
   titles, recycled handles and stale IPC replies. Repeat nested smoke tests
   without adapter variables. Require no cross-window input, no cold discovery
   without placement and no periodic tree scans. Compare worker launches and
   CPU during rapid focus changes against the Phase 7B baseline. Coalesce
   redundant probes only after immediately invalidating old permissions.

Unknown compositors should retain verified read-only presentation and supported
native operations. Hide unavailable controls, expose a precise reason when
identity or placement is missing and leave application menus usable.
