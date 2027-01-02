# Phase 8B.4 Report — Targeted Activation Correctness

1 January 2027 · PR #13 · `feature/wayland-menu-discovery` · plugin API `42`

Baseline: `5a1691ee14e7b1833b6354520815ea8fdee84785` (Phase 8B.3). Preserves plugin API `42`, all revision/focus/ownership/identity security guards, adaptive probe scheduling, compositor independence, explicit user mappings, Discovery Shield, and your primary desktop session. No Notion setup tests were repeated, no authenticated profile was accessed, and Legcord was excluded.

## Summary of findings (harness vs production vs app)

| Area | Classification | Root cause & verified outcome |
| --- | --- | --- |
| **DeckCraft `Tabs › Insert` & `View › Zoom In` returning `ok: false` in 8B.3** | **Harness defect (8B.3)** | Re-tested with the exact `entries/panel.luau` activation contract (`requestId`, `label`, `id`, `menuId`, `windowId`, `key`) and full `menu-debug.jsonl` tracing (`diag_deckcraft_8b4.py`). Both commands **passed every daemon guard** (`received` → `focus_restored` → `action_resolved` → `access_result`, `command-result: {ok: true}`). `View › Zoom In` visibly changed DeckCraft pixels (`e4be6ac244a4 → 84a6f81e6bf0`). `Font › Font` was **correctly refused** (`unknown_key`, `enabled: false` because no slide text was selected). |
| **DeckCraft `Tabs › Insert` tab stayed `Home` after `access_result`** | **App / AccessKit behavior** | Despite passing every guard and completing `accessible.activate()` with no `access_rejected` or `access_error`, DeckCraft kept `Home` checked (`pixels_changed: false`). By contrast, the exact same daemon and `accessible.py` code switched **WordCraft** cleanly from `Home` to `Insert` (`before_checked: ["Home"]` → `after_checked: ["Insert"]`). |
| **WordCraft `--sample` ribbon, zoom & expanded `Font` combobox** | **PASS (verified visually)** | At `fixed 1000` width, WordCraft expanded to **13 tabs**, **5 `Clipboard` items**, and **19 `Font` commands** (`Font`, `Font Size`, `Increase/Decrease Font Size`, `Change Case`, `Clear All Formatting`, `Phonetic Guide`, `Bold`, …). Activating `Tabs › Insert` switched the ribbon (`8b4-wordcraft-max-insert-after.png`: `Pages`, `Table`, `Illustrations`, `Links`, `Comment`, `Header & Footer`, `Text`, `Symbols`). Activating `View › Zoom In` changed status bar **`100%` → `110%`** (`8b4-wordcraft-max-zoom-after.png`, `pixels_changed: true`). Activating `Font › Font` focused and selected **`"Inter"`** inside the Font combobox (`8b4-wordcraft-font-font-after.png`, `pixels_changed: true`). Popup list expansion/font selection requires opening the combobox popup button rather than primary `DoAction(0)`. |
| **WorkBuddy AI manual D-BusMenu action & stale Level `C`** | **PASS / Harness defect (8B.3)** | Discovered 26 live D-BusMenu items across `WorkBuddy AI`, `Edit`, `View`, `Window`, `Help` (incl. `Ctrl+,`, `Ctrl+z`, `Ctrl+Shift+z`, `Ctrl+Shift+=`, `Ctrl+-`, `Ctrl+f`, `Ctrl+m`, `Ctrl+w`). Activating harmless `WorkBuddy AI › About WorkBuddy AI` returned **`command-result: {ok: true}`** (`wb-act-1`); `grim` timed out on `xwayland-satellite` so pixel change was unconfirmed. Tracing every `capabilities` event proved `_clear_manual_exporter()` **immediately downgraded `C → B`** (`manualSelection: false`, `nativeMenuAvailable: false`) — the stale `C` in 8B.3 was a timing issue in the earlier probe script. |
| **Finder indicator while GNOME Text Editor was focused (`8b3-noc-02`)** | **Real minor daemon bug + test-script mismatch** | Live event tracing on `niri 26.12` proved (1) `daemon` emits `desktop: false, desktopState: "known"` properly for `gnome-text-editor`, (2) the 8B.3 harness checked `'texteditor'` instead of `'gnome-text-editor'` so it did not re-focus Text Editor after closing `gcr-prompter`, (3) `menu` (`org.gnome.TextEditor`) arrived slightly before `window` (`desktop: false`) because `_on_windows_changed()` scheduled `GLib.idle_add(self._emit_window_state)`, and (4) **real defect fixed:** when transitioning to an empty known workspace (`desktop: true, desktopState: "known"`), `_emit_window_state()` still leaked the previous window's `state` (`appId: "org.gnome.TextEditor"`, title, maximized). Fixed in `daemon/globalmenu_daemon.py` (`if desktop and reliability == 'known': state = None`). |

## Changes & targeted regressions

- **`daemon/globalmenu_daemon.py`:** Clear stale `state` to `None` in `_emit_window_state()` when `desktop` is `True` and `desktopState == 'known'`.
- **`daemon/test_phase8b4.py`:**
  - `test_empty_known_workspace_clears_stale_window_state`
  - `test_clear_manual_exporter_immediately_downgrades_capabilities` (`C → B`, `manualSelection: false`, `nativeMenuAvailable: false`, `reader.stop()` called)
  - `test_disabled_accesskit_item_and_stale_revision_refused` (`command-result: {ok: false}` for both disabled item and expired revision)

## Live screenshots captured locally (`<artifact>/scratch/shots/`)

- `8b4-wordcraft-max-insert-after.png` — WordCraft switched from `Home` to `Insert` ribbon (`Pages`, `Table`, `Illustrations`, `Links`, `Comment`, `Header & Footer`, `Text`, `Symbols`).
- `8b4-wordcraft-max-zoom-after.png` — WordCraft status bar zoomed `100%` → `110%`.
- `8b4-wordcraft-font-font-after.png` — WordCraft wide `19`-command `Font` group with `"Inter"` focused and selected via Global Menu `Font › Font`.
- `8b4-deckcraft-insert-after.png` / `8b4-deckcraft-zoom-after.png` / `8b4-deckcraft-font-after.png` — DeckCraft `Tabs › Insert` (unchanged), `View › Zoom In` (`e4be6ac244a4 → 84a6f81e6bf0`), and `Font › Font` (correctly refused while disabled).

## Verification suites

| Suite | Result |
| --- | --- |
| `plugin.toml` metadata | **PASS** — `plugin_api = 42` |
| `luac -p entries/*.luau` | **PASS** |
| `lua tests/independent.lua` & `lua tests/overflow.lua` | **PASS** |
| `noctalia plugins lint .` | **PASS** — `0 errors, 0 warnings` |
| `git diff --check` | **PASS** |
| Python 3.14 (`compileall`, `test_daemon.py`, `unittest discover -p 'test_*.py'`) | **PASS** — **312 tests OK** (`skipped=2`) |
| Python 3.13 (`compileall`, `unittest discover -p 'test_*.py'`) | **PASS** — **312 tests OK** (`skipped=2`) |
| `bash tests/stress.sh` | **PASS** — 24 ownership cycles, 80 simulated focus events, 8 AT-SPI fixture sessions, 4 daemon lifetimes (`49` `GetLayout` calls, `6` heartbeats) |
| Python 3.11 / 3.12 | Delegated to hosted PR workflows after push |

## Remaining limitations

- **DeckCraft `Tabs › Insert`:** Passes all daemon/AccessKit guards without error yet DeckCraft keeps `Home` checked; investigate DeckCraft's own AccessKit `page tab` `DoAction` handler upstream.
- **WordCraft font family popup list selection:** Primary `DoAction(0)` on the `Font` combobox focuses and selects `"Inter"`; opening the dropdown popup list and selecting a specific font family requires targeting the combobox popup/expand action separately.
- **WorkBuddy `xwayland-satellite` screenshot:** `About WorkBuddy AI` returned `command-result: {ok: true}`; visual confirmation was blocked by `grim` timing out on `xwayland-satellite`.
- **Transient Finder flash order:** `_on_windows_changed()` still queues `_emit_window_state()` via `GLib.idle_add`, so `menu` can briefly precede `window` (`desktop: false`) after leaving an empty workspace.
