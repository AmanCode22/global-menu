# Phase 8B.1.1 — independent final review

Reviewed 2026-12-30, PR #13, feature/wayland-menu-discovery. Baseline: 28efc5ff9b244645737527e7b805400c7bd87c0a. Last verified code commit: 53bad0c384d24bb8c8243e01b1f6f7777ff496fd. This report records an independent incremental review, not a blanket security certification or real desktop acceptance.

## Scope and method

Read PHASE8B1_REPORT.md, PHASE8A_REPORT.md, PHASE7D6_REPORT.md and PHASE7D1_INTEGRATION.md; compared 83a8b58 with baseline; inspected compatibility setup, daemon authorization, private state, protocol focus evidence and actual Lua panel/service paths. Reviewed existing manual native exporter ownership checks and preserved those paths. All edits were made through the GitHub connector using ordinary fast-forward updates and expected-head checks. No force push, merge, release or primary desktop access. Local checkout was unavailable because the isolated execution environment could not resolve github.com; hosted CI is the execution evidence.

## Findings and implementation

| Severity | Source / defect | Implemented resolution |
|---|---|---|
| Low | Tracked Python bytecode (54 generated files) | Removed; root .gitignore ignores Python/test caches without deleting source assets. |
| High | daemon/compat_setup.py: _read_backup treated corrupt/unreadable journals as absent; write/read limits differed | Fail closed, consistent bounded journal read/write, recovery diagnostics. |
| High | compat_setup.py: restore could re-read a changed configuration without verifying the applied hash | Verify exact applied bytes on the second read and again immediately before mutation. Preserve conflicting user edits. |
| High | globalmenu_daemon.py: compatibility mutations lacked equivalent focus/revision and worker-time authorization | Capture generation, target PID/start time, menu revision, and live protocol evidence; revalidate on queued worker and before mutations; consume approval. |
| High | compat_setup.py: runtime accessibility mutation lacked final authorization | Require explicit session-wide approval and guard immediately before D-Bus Set. |
| Medium | entries/service.luau, entries/panel.luau: stale compatibility state could survive window/menu changes | Bind state to menu ID, app and stream; retire stale state and reject stale approval. |
| Medium | compat_setup.py: failed write/fsync could leave temporary files | Clean up temporary file; preserve recovery journal; fsync private-state parent after deletion. |
| Medium | compat_setup.py: Flatpak valid policy without accessibility key misclassified as malformed | Differentiate absent key from malformed configuration and CLI failure; retain exact original policy bytes and missing-file restoration. |
| Medium | compat_setup.py: packaging probe could block on unsuitable proc metadata or raise PermissionError | Bounded nonblocking regular-file read; inspect Flatpak executable directory inside process mount namespace. Bound legacy Flatpak command output. |
| Medium | compat_setup.py: existing sandbox socket required for any setup; exported symlinks and file forwarding not handled | Read only contained standard Flatpak export symlinks, recognize supported run options, use verified launcher setup when a host accessibility bus exists. |
| Medium | compat_setup.py: launcher rewriting could alter arguments and reject legitimate wrappers/actions | Preserve raw serialized argument tail; insert renderer option in correct position; support narrowly verified system env wrapper with plain assignments and absolute executable; preserve unrelated desktop actions. |
| Medium | compat_setup.py: overlapping aliases could mutate shared configuration concurrently; approval could become stale during writes | Shared bounded compatibility-store lock; authorize at commit point and compare file state after authorization. |
| Medium | compat_setup.py: outdated launcher overrides not detected | Record build/source fingerprint, report update_required, restore safely when current system launcher establishes identity. |

## Compatibility behavior and upstream evidence

Flatpak's filtered accessibility proxy is a distinct mechanism from its ordinary session-bus policy. Upstream explicitly exposes --a11y-bus / --no-a11y-bus; normal access is generally enabled by default. The new verified launcher path places --a11y-bus before the app ID where needed, and --force-renderer-accessibility after the app ID for verified Chromium/Electron applications. It retains file-forwarding arguments, existing metadata and unrelated actions. If the socket is missing, a working host accessibility bus is still required; relaunch is required and the application may still fail to publish useful menus. The new path does not change Flatpak override policy or grant unrestricted D-Bus/filesystem access. Older policy-based setup/restoration remains supported, but org.a11y.Bus=talk is not proof of proxy availability or usable menus. Existing policy overrides are restored byte-for-byte, or removed if originally absent. Existing own policy can be replaced by talk on the legacy path, then restored; semantic effectiveness of that path remains unverified.

AT-SPI status activation affects the session, is explicit, and is not per-app access. Chromium's renderer accessibility switch is documented. Electron's app-owned accessibility APIs are not a universal external activation interface. No app-name hardcoding, --no-sandbox, unrestricted filesystem/D-Bus permissions or global environment modifications were introduced. A completed configuration is not represented as verified menu functionality.

Upstream references:
- https://docs.flatpak.org/en/latest/flatpak-command-reference.html
- https://docs.flatpak.org/en/latest/conventions.html
- https://github.com/flatpak/flatpak/blob/main/app/flatpak-builtins-run.c
- https://github.com/flatpak/flatpak/blob/main/common/flatpak-context.c
- https://specifications.freedesktop.org/desktop-entry/1.4/exec-variables.html
- https://new.chromium.org/developers/accessibility/testing/automated-testing/ax-inspect/
- https://www.electronjs.org/docs/latest/tutorial/accessibility
- https://www.electronjs.org/docs/latest/api/app
- https://github.com/GNOME/at-spi2-core/blob/main/bus/README.md

## Commits and hosted execution

| Commit | Focus | Independent menu checks / Offline menu regression |
|---|---|---|
| 28efc5f | Initial baseline | 52784856632 / 52784856323 — success |
| 6af64fa | Remove bytecode and ignore generated files | 52795818729 / 52795818727 — success |
| 0fc071c | Journal, policy parser, restore race, argument preservation | 52796234825 success / 52796234815 failure (Python 3.11 new test) |
| a14a2ce | Focus-bound approval and frontend state | 52796578105 success / 52796578042 failure (same fixture) |
| a0d8dcc | Test fixture permissions | 52796762952 success / 52796763037 failure (same fixture persisted) |
| 7741537 | Bounded proc metadata and deterministic restore regression | 52797357261 / 52797357190 — success |
| 6308a99 | Verified Flatpak launcher accessibility setup | 52797947835 / 52797947830 — success |
| 74fa113 | Shared lock, commit-point authorization, UI diagnostics | 52798442298 / 52798442293 — success |
| c13658c | Compare after final approval, bounded subprocess output, durable removal | 52798794220 / 52798794245 — success |
| 53bad0c | Verified env wrappers, action preservation, outdated launcher detection | 52799134327 / 52799134428 — success |

The intermediate Python 3.11 failures were inspected: the new restoration regression encountered unsafe_path before reaching the intended hash check. The fixture mode correction alone did not resolve it. The subsequent bounded proc read and deterministic fixture addressed the issue without weakening production safety checks. Final offline jobs for Python 3.11, 3.12, 3.13, 3.14, frontend and live-bus all completed successfully. Python 3.11 log explicitly records 307 tests, OK (skipped=2), versus 291 tests on the prior reported baseline. Regression additions cover journal corruption, missing policy keys, restore second-read edit, stale authorization and menu identity, packaging read failures, Flatpak export containment and argument order, missing socket with working host bus, exact launcher restoration, alias locking, edits during final authorization, verified env wrappers, unrelated desktop actions and source fingerprint changes.

Final code runs:
- https://github.com/AmanCode22/global-menu/actions/runs/52799134327
- https://github.com/AmanCode22/global-menu/actions/runs/52799134428

The documentation-only commit containing this report is not included in the above code validation.

## Remaining limitations and release blockers

- Real GPU desktop tests were not performed. Neither Notion-like Flatpak menus nor application-side flag handling are verified. A missing sandbox AT-SPI socket can have causes other than launch flags; a filtered proxy alone may not fix it.
- Generic shell-script wrappers, PATH-dependent commands, complex env options and D-Bus-activated desktop entries (whose Exec may be ignored) are not automatically rewritten. Runtime activation may help; no universal safe launcher transformation is claimed. AppImage without a verifiable launcher, or launcher identity differing from the mounted binary, remains unsupported for persistent setup.
- Desktop Entry escaping is preserved for existing argument tails; this is not a complete implementation of every valid freedesktop Exec escape or executable form.
- Shared locking is local to the compatibility state store. External writers do not honor it. The final comparison and rename/unlink are not an atomic compare-and-swap against arbitrary same-UID writers. Descriptor-relative no-follow access reduces symlink hazards but does not eliminate all concurrent parent-directory replacement/detached inode races.
- Recovery records preserve original bytes, not necessarily all original file metadata. Existing journals lacking new fingerprints cannot establish historical source versions. Application updates still need a verifiable current launcher and may require manual restoration/reconfiguration. Existing application_build metadata reads elsewhere were not comprehensively hardened in this review.
- The legacy Flatpak policy path's efficacy is unproven; no claim that org.a11y.Bus=talk enables renderer accessibility. Verify it does not unnecessarily change existing effective access.
- Full proof of native menu safety on every compositor, real A→B→A transitions and popup focus behavior remains beyond hosted tests. Strict revision binding can intentionally decline commands when evidence changes. No new compositor-specific dependencies or API version changes were introduced; manual native export, explicit user mappings, Discovery Shield, adaptive scheduling, and existing dispatch protections remain in place.

## Phase 8B.2 desktop acceptance (isolated session only)

1. On Fedora with installed Noctalia API 42 and nested Niri, launch GTK/Qt/native exporters and mapped apps normally. Verify native action dispatch, manual exporter selection, HUD, no compatibility prompt when menus already work, Discovery Shield and performance.
2. Launch a Notion-like Electron Flatpak normally; capture host AT-SPI status, sandbox socket presence and launcher identity. Approve setup only if offered, inspect copied launcher and exact Flatpak policy before/after; close and relaunch normally from desktop. Verify socket, accessibility tree, menu hierarchy and actual command effect. Verify restart guidance and no false success if still unavailable.
3. Test Chromium/Electron native absolute executable, verified env wrapper, shell wrapper (unsupported safely), Flatpak file forwarding (%U/%F), separate desktop actions, D-Bus activation and AppImage. Confirm original launch functionality and no broad permissions.
4. Test exact restore of existing/absent Flatpak override, existing user launcher bytes, interrupted transactions, application update/reconfigure, external edits, symlink/unsafe path rejection and concurrent setup/restore.
5. Test A→B→A, two windows of same app, focus changes before worker and during confirmation, PID reuse, process exit/restart, daemon reload, popup focus changes; stale approval and native command activation must not affect another target.
6. Verify per-app setup does not silently enable session-wide accessibility, and explicit runtime activation is explained. Record real before/after menu actions, not merely successful configuration. Keep PR draft/unmerged until desktop acceptance.

