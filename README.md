# Global Menu

A macOS-style menu bar for Noctalia Shell. The focused application's menus
move into the top bar: the app name plus one label per top-level menu, with a
popup that renders the full menu tree — checkmarks, icons, accelerators, submenus and
keyboard navigation — and activates items in the real application. Clicking
the app name opens a macOS-style application menu (About, Minimize, Maximize,
Fullscreen, Resize and Quit), and menu labels that do not fit the bar move
under a » button instead of being cut off.

## Plugin

| Field | Value |
| --- | --- |
| ID | `amancode22/global-menu` |
| Entries | Bar widget: `menubar`; panel: `menu`; launcher providers: `hud`, `menu-hud`; service: `service` |
| Launcher Prefix | `/hud`, `/menuhud` |

## Requirements

- Noctalia with plugin API level 42 or newer. This version uses content-sized
  panels (API 42) and keyboard scroll-to-selection (API 33), as well as the
  shell's corner-radius setting (API 26).
- `python3` with `python3-dbus` and `python3-gi` on `PATH` (the manifest
  declares exactly these). The plugin spawns its Python companion daemon
  automatically; you never run it by hand.
- `wtype` on `PATH` if you want **shortcut menus**: item clicks either
  activate a GTK action on the application's own action bus (GIMP-style
  mappings) or synthesize real keystrokes into the focused window.
- Window tracking is **protocol-first and WM-independent**: the daemon
  discovers advertised Wayland protocols dynamically from the registry
  (`zwlr_foreign_toplevel_manager_v1`, `ext_workspace_manager_v1`,
  `ext_foreign_toplevel_list_v1`) and reports explicit capability and workspace
  states (`known`, `unknown`, `stale`, `unsupported`). Optional direct-socket
  workspace-occupancy adapters exist for Niri, Sway/i3, Hyprland and Umbriel
  (plus Umbriel IPC for maximize/fullscreen, which its foreign-toplevel handles
  omit). No adapter is required: unknown compositors never treat overlay/launcher
  deactivation alone as an empty desktop, and conflicting live sockets fall back
  safely unless `GLOBAL_MENU_FOCUS_PROVIDER` is explicitly set.
- For native menus, the application must either register with the AppMenu
  registrar (most Qt, Electron, Chromium and Firefox apps) or export a
  GTK menubar (GTK 3/4 apps). Qt applications that export a menubar but
  never register it (common on compositors without KDE's appmenu protocol)
  are found on their own D-Bus connection. Applications that do none of
  this fall back to curated shortcut menus or window/session actions.

## Usage

Once enabled, open Noctalia's settings and add the **Global Menu** (`menubar`)
widget to your bar. With no focused window it shows a Finder-style menu.

- Click a menu label in the bar to open the popup on that menu; click the
  same label again (or re-click the app name) to close it. Switching labels
  while the popup is open closes and reopens it for the newly selected menu.
  The popup sizes itself to its rows before it shows, and its contents pop in.
- Click the **logo** (default `brand-apple-filled`) for *About This PC*,
  *System Settings...*, *Sleep*, *Restart...*, *Shut Down...*, *Lock Screen* and
  *Log Out*. Sleep, restart, shutdown and logout require a second explicit confirmation. Lock runs directly. Session requests use `noctalia msg session`. *About This PC* shows `user@hostname`, OS, kernel, CPU,
  memory and uptime, plus the GPU when `lspci` is available.
- Click the **application name** to open the app menu: *About \<app\>* (opens
  an info view with the app id, menu source and window state) and
  *Quit \<app\>* — which
  activates the application's own Quit item when it exports one, and otherwise
  closes every window of the app. A menu the app names after itself (or a GTK
  app menu) is not repeated in the bar; its items appear in this menu under
  *About*.
- Plugin-generated **Window** and **Session** menus are hidden by default. Native menus remain visible. Enable either generated menu independently in plugin settings, or enable compact Maximize / Restore and Close Window buttons. Controls are shown only for a supported focused window.
- On a workspace with no visible window, the name reads **Finder**. Its menu
  holds *New Finder Window*, *Preferences...* and *Open Trash*; decorative
  *File*, *Edit*, *View*, *Window* and *Help* menus follow it.
- Popup rows get an icon matched from their label's words (*New Tab*, *Save*,
  *Quit*, ...); a checkmark takes its place when the item is toggled on.
- Inside the popup: `Up`/`Down` move the selection and keep it visible,
  `Right` enters a submenu, `Left` or `Backspace` goes back, and `Return`
  activates. The About view's back row and the same keys return to the app menu.
  Clicks work too; hovering a submenu highlights it but does not open it. Click
  the submenu or press `Right` to enter. Hovering another bar label while the popup
  is open switches to that menu, matching KDE's appmenu behavior. A back row
  with breadcrumbs appears inside submenus. The bar widget's mouse wheel also
  moves the selection through the currently open menu.
- **Hover menu navigation** in Settings → Plugins controls switching
  top-level menus and selecting rows on hover; submenus still require click or
  `Right`.
- The popup grows to fit its contents and is capped at 720 logical px; larger
  menus scroll with the mouse wheel, while arrow-key navigation reveals the
  selected row. Failed menu-service requests or rejected actions are logged
  and shown as an error notification.
- Noctalia's plugin API does not expose a press-and-release pointer grab across
  the bar and panel, so the exact macOS click-on-menu-button/release-on-action
  gesture cannot be implemented in this plugin alone.
- Menu labels that do not fit the bar's width budget stay reachable under the
  » button, which opens the popup with the overflowed menus listed.
- When the focused window changes or disappears, the old popup closes and the
  menu selection resets to the application menu.
- Open or close the popup from a terminal:

```sh
noctalia msg panel-toggle amancode22/global-menu:menu
```

### Menu search (HUD)

Search every item of the focused application's menus by typing, like the
Unity HUD: type `/hud` in the launcher followed by a few letters of the
item ("export png", "new tab", "zoom"). Each result shows the item's label,
its menu path (e.g. *File › Export*) and its accelerator; a checkmark marks
toggles that are on. Exact labels and label prefixes rank above ordinary
word matches, menu-path matches and bounded fuzzy matches. Try `sve` for
Save, `nt` or `nwtb` for New Tab, `file save` to disambiguate a path, or
`Ctrl+S` to find an exported keyboard shortcut. Initials and abbreviated
words are matched against command labels, not menu paths. Exact initials rank
above incidental internal substrings (but below literal labels and prefixes);
shorter labels break initial and fuzzy ties. A complete menu-path word followed
by a command prefix outranks incidental substrings in another command. Equivalent Unicode
spellings and whitespace match, and explicit shortcut searches accept modifier
reordering, `Control` as `Ctrl`, and the literal plus key (`Ctrl++`). Disabled
commands remain excluded. The HUD is available through the launcher even without the
bar widget, provided the plugin service is running. Activating a result runs the item in the application, exactly like
clicking it in the popup.

It works without the bar widget, so it is also handy on bars with no room
for a menu strip. Bind it to a key in your compositor to open it directly:

```sh
noctalia msg panel-toggle launcher /hud
```

To browse the menus instead, type `/menuhud`. With nothing typed it lists
the top-level menus (*File ›*, *Edit ›*, ...); choosing one (Enter or click)
opens it, and *‹ Back* goes up a level. Typing searches like `/hud`: at the
top level across every menu, inside a menu only within that menu.

```sh
noctalia msg panel-toggle launcher /menuhud
```

### Custom shortcut menus

Your own per-app mappings override the shipped ones. Drop JSON files with
the same format as the bundled mappings in `daemon/shortcuts/apps.zip` into:

```
~/.config/noctalia/global-menu/shortcuts/apps
```

To have them picked up, toggle any plugin setting (which triggers a config
push) or reload the plugin. Changing the *Shortcut menus* setting instantly
enables or disables this whole source in the daemon.

## Settings

Plugin-level settings are edited under Settings → Plugins (the gear on the
plugin row); the two widget settings are edited where the widget is added.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `show_app_name` | `bool` | `true` | Master visibility switch for the application indicator. |
| `app_indicator` | `select` | `icon` | Icon, name, both or hidden. |
| `app_indicator_tooltip` | `bool` | `true` | Show the application/window title on hover. |
| `app_icon_size` | `int` | `16` | Application icon size in logical px (12–32). |
| `show_fallback_window` | `bool` | `false` | Show plugin-generated Window menus and controls, without hiding native menus. |
| `show_fallback_session` | `bool` | `false` | Show the generated Session menu. |
| `show_window_buttons` | `bool` | `false` | Show compact window controls. |
| `window_button_maximize`, `window_button_close` | `bool` | `true` | Individual button visibility when controls are enabled. |
| `window_buttons_position` | `select` | `after` | Place controls before or after the menu labels. |
| `hover_navigation` | `bool` | `true` | Switch top-level menus and select rows by hovering; submenus still require click or `Right`. |
| `shortcut_menus` | `bool` | `true` | Curated menus for apps that export none; clicks activate GTK actions or send keystrokes (`wtype`). |
| `fallback_menus` | `bool` | `true` | Window and session actions for apps with no menu at all. |
| `available_menus_only` | `bool` | `false` | Hide items that are disabled right now, and menus left with none (e.g. a Help menu whose items are all unavailable). The empty-desktop Finder menus always show. |
| `highlight_color` | `select` | `primary` | Theme color for the app name in the bar and the popup's hovered or selected row: `primary`, `secondary` or `tertiary`. |
| `highlight_style` | `select` | `tint` | `tint` shades the popup's highlighted row faintly; `solid` fills it with the color and switches the text on it to the matching `on_` color. Active and hovered bar pills reflect the selected highlight style. |
| `logo_icon` | `glyph` (widget) | `brand-apple-filled` | *Glyph*: icon before the app name that opens *About This PC*; empty uses a neutral menu glyph so recovery stays reachable. |
| `logo_image` | `file` (widget) | `""` | *Custom Image*: picture used instead of the glyph; empty uses the glyph. |
| `icon_scale` | `double` (widget) | `1.0` | *Icon Scale*: logo glyph or custom image size relative to the default glyph size (0.1 to 2.0, step 0.1). |
| `max_menus` | `int` (widget) | `0` | Maximum number of visible top-level labels; extra labels remain accessible under ». `0` uses the width budget alone. |
| `bar_max_width` | `int` (widget) | `0` | Max width in px for the app name and menu labels before the rest moves under »; `0` fits to half of the screen width. |
| `menu_spacing` | `int` (widget) | `8` | Space in px between the app name and each menu label. |

Corner radii of the menu labels and rows follow the shell's roundness setting
(`shell.corner_radius_scale`), so a square shell gets square menus.


## Desktop integration and customization

The empty-workspace Finder menu uses local actions, never the last focused
application's activation keys. Set **Desktop display name** and **Finder Go
menu** in plugin settings. Home, Documents, Downloads and Desktop follow
GLib's XDG user-directory resolution; Trash uses `trash:///`. Unsupported
handlers or missing directories fail without invoking another application
menu. The default file manager may reuse a window. For a manager-specific
new-window or preferences action, explicitly supply an argument array.

**Desktop customization (JSON)** is an optional string setting. Paste a JSON
object like this (adapt application IDs and paths to your installation):

```json
{
  "menus": [
    {
      "name": "Developer",
      "icon": "code",
      "items": [
        {"label": "Open Terminal", "icon": "terminal", "action": {"type": "argv", "value": ["kgx"]}},
        {"label": "Open VS Code", "action": {"type": "application", "value": "code.desktop"}},
        {"separator": true},
        {"label": "Links", "items": [
          {"label": "My GitHub", "action": {"type": "url", "value": "https://github.com/"}},
          {"label": "Projects", "action": {"type": "directory", "value": "/home/you/Projects"}}
        ]}
      ]
    },
    {
      "name": "Editor tools",
      "apps": ["code"],
      "items": [{"label": "Editor", "action": {"type": "application", "value": "code.desktop"}}]
    }
  ],
  "systemTools": {
    "terminal": {"type": "argv", "value": ["kgx"]},
    "monitor": {"type": "application", "value": "org.gnome.SystemMonitor.desktop"}
  },
  "system": [
    {"label": "Projects", "action": {"type": "directory", "value": "/home/you/Projects"}}
  ],
  "hidden": ["Help"],
  "placement": "after",
  "finderNewWindow": ["thunar", "--new-window"]
}
```

- `menus`: ordered array; reorder or edit the JSON to customize. Each menu
  may have a glyph `icon`, an exact compositor app-ID allowlist `apps`, or
  `enabled: false`. Items can also set `enabled: false`. Nested `items`
  and `separator: true` are supported.
- `action.type`: `application` (installed desktop-file ID), `directory`
  (absolute path), `url` (HTTP or HTTPS), or `argv` (explicit executable
  and argument array). There is no implicit shell parsing, variable
  expansion or command substitution. Only configure commands you trust.
- `systemTools`: optional entries `launcher`, `terminal`, `monitor`,
  and `softwareCenter`, each an action object. Unconfigured entries are
  omitted; use your installed applications and commands rather than distro
  presets. `system` adds a separate Custom Actions submenu. The optional
  File Manager switch opens the default file manager.
- `hidden`: exact top-level labels to hide. Native application identity
  menus and the system recovery entry stay accessible. `placement` is
  `before` or `after` the native menus. A custom name colliding with a
  native label is omitted rather than hijacking that label.
- `finderNewWindow` and `finderPreferences`: optional explicit argument
  arrays. Without a preferences command, the row remains disabled.
- Invalid JSON or invalid action types disable the custom configuration
  as a whole. Limits: 32 KiB input, 12 top-level custom menus, 192 total
  rows, 4 submenu levels, and 24 arguments per command.
- **Menu item icons** toggles glyphs without hiding active checkmarks.
  Custom menus use the same overflow budgeting and navigation as native
  menus. The existing logo glyph, custom image and scale controls remain.

**Recent documents** is disabled by default. Enabling it adds Recent Items
to the system menu, and reads only the user's freedesktop
`recently-used.xbel` on entry. The limit is configurable from 1 to 30.
Private entries, non-local URIs, symbolic links, missing files, and executable
files are excluded. Parsing is bounded at 1 MiB; no usage history is created,
and document labels and URIs are not written to plugin diagnostics.
Disabling the setting invalidates pending results and visible recent actions.
Recent applications are not inferred from XBEL application names because
those are not reliable desktop IDs.

Open Windows switching is intentionally not exposed on this branch: the
current main bridge lacks a verified target activation path with window
lifetime checks. This can be integrated independently after PR #13.
Global custom keyboard shortcuts are likewise not registered; configured
actions use normal menu keyboard navigation. No live desktop validation
is claimed.

Feature inspiration: [ShiroOSL/global-menu-for-gnome](https://github.com/ShiroOSL/global-menu-for-gnome)
(GPL-3.0). The implementation is independent of GNOME Shell and does not
copy its code.

## IPC

The service entry accepts two events (services have no output, so target
`all`):

```sh
noctalia msg plugin amancode22/global-menu:service all refresh
```

Re-requests the menu tree for the focused window.

```sh
noctalia msg plugin amancode22/global-menu:service all reload-shortcuts
```

Reloads custom shortcut mappings from
`~/.config/noctalia/global-menu/shortcuts/apps`.

## Notes

- **Spawned processes.** A `python3` companion daemon (`daemon/globalmenu_daemon.py`)
  is started with the plugin and owns all D-Bus and Wayland work; it is
  stopped when the plugin is disabled, reloaded or uninstalled. Shortcut
  activation may run `wtype`; Maximize and Fullscreen run `umbriel msg` on
  Umbriel; fallback Session items run `noctalia msg session <action>`.
- **Network.** The Luau entries talk to the daemon over `127.0.0.1` only
  (loopback HTTP on an ephemeral port); no external hosts are contacted.
- **Files.** Runtime state (pid file, cached menu data) lives under the
  plugin's data directory; custom shortcut mappings are read from
  `~/.config/noctalia/global-menu/shortcuts/apps`.

### How it works

A service entry spawns the Python daemon and streams its JSON output. Menu
sources, in order of preference per focused application:

1. `com.canonical.dbusmenu` via the AppMenu registrar
2. `org.gtk.Menus`
3. Curated shortcut mappings (bundled in `daemon/shortcuts/apps.zip`)
4. Fallback window and session actions

The bar widget renders the focused app's name and its top-level menu labels
and retains a system-menu recovery entry even when app headings are hidden. Because the shell
gives a bar widget no width to read, the strip is budgeted from the bar's
output width (or the *Menu bar width budget* setting) using conservative text
estimates.

## Troubleshooting

- **Widget never appears.** Check that `python3`, `python3-dbus` and
  `python3-gi` are installed and visible to the `python3` on Noctalia's
  `PATH`. If the daemon cannot start three times in a row, the plugin stops
  retrying and raises a notification with the daemon's last error line (for
  example `ModuleNotFoundError: No module named 'dbus'`); reload the plugin
  after fixing it. Plugin log lines, including the daemon's error output,
  carry the `[global-menu]` prefix.
- **"No menu for this window" in the popup.** The focused app exposes neither
  a D-Bus menu nor a GTK menubar and shortcut/fallback menus are disabled (or
  the app has no curated mapping). Try enabling *Shortcut menus* and
  *Fallback menus*.
- **Shortcut menu clicks do nothing.** Install `wtype`; it is the only way to
  synthesize keystrokes into a Wayland window without compositor-specific
  calls.
- **Menus are stale after changing an app's own settings.** Toggle the popup
  closed and open, or reload the plugin, to force a fresh tree.

## Credits

This plugin is a port of [orbit-global-menu](https://github.com/Unmade760/orbit-global-menu/)
by [Unmade760](https://github.com/Unmade760), adapted to run as a Noctalia
Shell plugin. Special thanks to Unmade760 for making the original extension —
this project would not exist without it.

## License

GPL-3.0-or-later; see `LICENSE`.

### Independent-feature validation

Run `cd daemon && python3 test_daemon.py` and, from the repository root,
`lua5.4 tests/independent.lua`. The offline frontend harness exercises the
actual panel and widget callbacks using mocked Noctalia APIs. It does not
verify the host's rendering, compositor behavior, or real session commands.
Umbriel IPC and empty-desktop behavior on real workspaces still need live
validation. The default width budget remains an estimate, not a measured
Noctalia slot width.
