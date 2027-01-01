# Phase 8B.5 — Corrected independent release patch

Baseline: 79bcf447a86a6b411d78cccd91b90819fb4c3fdf. The submitted Z.ai patch was applied against exact original hunk contexts using the GitHub connector. The submitted reports' tests (332 OK, two skipped on Python 3.12/3.13) and offline benchmark measurements describe the original patch, not this corrected tree.

Independent integration adjustments:
- HUD index construction outside the publication lock, using immutable serialized menu snapshots and discarding superseded indexes. Concurrent publication/search regression.
- Reserve hidden app overflow space before layout of direct controls.
- Report delayed activation outcomes, not scheduling success; clear busy state on worker submission errors and refuse stale generations. Successful native dispatch means transport acceptance, not verified application effect.
- Strict integer revision validation.
- Preserve compatibility transaction journals when the applied bytes cannot be established, rather than assuming mode/link changes prove that an edit preceded the write. The proposed journal-deletion change was deliberately omitted; consent wording retained.
- Count D-BusMenu IDs before lazy expansion, including root and unresolved branches, and refuse ambiguous IDs. Added collision regression.
- Retain all other validated patch changes and regression tests.

The container could not resolve github.com; full offline suite and desktop validation were not independently executed during integration. Hosted CI and subsequent isolated live desktop testing are required. No merge, release, version bump, or changes to PR #18.
