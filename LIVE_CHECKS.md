# Fedora 44, niri and Noctalia acceptance checks

Start with [the Mousepad, Chrome and overflow retest](docs/reports/DESKTOP_REGRESSIONS.md).

These are pending live tests. Use a separate session, blank documents and
one test window initially. Record app versions and source, cold/warm/restart
timings and visual result separately. Never post raw menu trees or titles.

1. From the checkout run `(cd daemon && python3 test_daemon.py && python3 test_compatibility.py)`.
   Install the branch as the Noctalia plugin per README and reload it.
   Check Python dbus and gi, the optional accessibility bus and key sender.

   ```bash
   python3 -c 'import dbus, gi'
   command -v niri wtype
   busctl --user get-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled
   busctl --user call com.canonical.AppMenu.Registrar /com/canonical/AppMenu/Registrar com.canonical.AppMenu.Registrar GetMenus
   ```

   Fedora packages include python3-dbus, python3-gobject, at-spi2-core and
   optional wtype. If disabled, only after deciding to enable session-wide
   accessibility run `busctl --user set-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled b true`.
   Remember the original state. Never disable a bus another tool needs.

2. Test FeatherPad, Mousepad, GNOME Text Editor, Ptyxis, Zed and mpv with
   discovery off and on. Compare the source in About, both launcher HUDs,
   shortcuts, Mousepad Line Numbers and radio changes in both directions.
   Switch rapidly, open two windows, move focus while the popup closes and
   cancel discovery. Expect refusal for uncertain identity, no wrong input,
   no late replacement and no automatic retry after restarting Noctalia.
3. Enable Accessible menus. Close existing instances first. Launch one at a time.

   ```bash
   flatpak run --a11y-bus --env=ACCESSIBILITY_ENABLED=1 com.notion.app.desktop.notion --ozone-platform=wayland --force-renderer-accessibility
   "/opt/WorkBuddy AI/workbuddyai" --ozone-platform=wayland --force-renderer-accessibility
   WORDCRAFT_WAYLAND=1 wordcraft
   DECKCRAFT_WAYLAND=1 deckcraft
   flatpak run org.localsend.localsend_app
   ```

   Check Notion Alt reveal, all headings, Zoom Out, Actual Size, Print and
   safe Escape cleanup. Cancel Print. Check WorkBuddy without Alt, Help →
   Resource Usage, close it, repeat after restart. Compare XWayland registered
   behavior if available. Inspect only the tray reference with
   `busctl --user get-property "$svc" /StatusNotifierItem org.kde.StatusNotifierItem Menu`
   using the live service from `busctl --user list`. Never dump tray contents.
   Check WordCraft Zoom In with the README mapping. Do not test Back.
   Expect no inferred ribbon in DeckCraft or LocalSend. Check failure status,
   Clear and Retry with accessibility disabled, then with it available.
4. Optional GTK test with the Terra appmenu-gtk-module-wayland package.
   Inspect /etc/profile.d/appmenu-gtk-module-wayland.sh before installing
   since it may change later sessions. Keep the inner menu visible until
   the export is usable. Compare a fresh launch without and with the module.

   ```bash
   gsettings list-recursively org.appmenu.gtk-module.wayland
   GTK_MODULES=appmenu-gtk-module-wayland UBUNTU_MENUPROXY=1 ./ExcaliApp*.AppImage
   timeout 3s busctl --user tree "$svc"
   ```

   Verify the live MenuBar path, native source and About dialog. The prior
   AppImage experiment used XWayland and had a blank webview. Test native
   Wayland separately on a compatible build. To restore the original menu
   run `gsettings set org.appmenu.gtk-module.wayland always-show-inner-menu true`
   and restart the app. Roll back by disabling discovery or reinstalling the
   previous plugin version and restarting Noctalia.

## PR 13 follow-up checks

Use the feature branch build throughout. Verify the plugin directory in
Noctalia before replacing any installed version. Back up the old plugin and
custom mappings. Disable the plugin while changing files, then re-enable and
check the app-name tooltip. From a clean checkout run the same offline suites
as CI.

```bash
git switch feature/wayland-menu-discovery
cd daemon
python3 -m compileall -q .
python3 test_daemon.py
python3 -m unittest discover -v -p 'test_*.py'
```

For focus diagnostics, run the following, then focus the test window within
three seconds. This avoids printing document titles.

```bash
sleep 3
niri msg -j focused-window | python3 -c 'import json,sys; w=json.load(sys.stdin); print({k:w[k] for k in ("id","pid","app_id")})'
```

- **WorkBuddy**. Check Edit for Undo Ctrl+Z, Redo Ctrl+Y and Copy Ctrl+C.
  Check a non-destructive Help command and record whether it opened.
- **State**. Start from one test window. Toggle a checkbox and change radio
  selection in the app. Refocus, then use app name → Load live menu state.
  Reopen the panel and compare both states. Disabled items must reject
  clicks. Repeat after restarting the application. Named lazy commands should show
  Verify on use. Observed disabled commands must stay disabled.
- **Nesting**. Use a harmless nested submenu. Open the panel, load state,
  select a child and check the result. Repeat with a pre-existing popup.
  Verify nothing closes a popup that the plugin did not open. Switch to a
  blank editor during setup and again during navigation. Confirm no Down,
  Enter or Escape reaches the editor. Inspect the interrupted app's status
  after restarting Noctalia. Only Retry should start another discovery.
- **Window identity**. Compare niri IDs and PIDs with two independent
  processes sharing the same application ID. Activate a safe command from
  each. Then open two windows in one process. Check GTK app actions and
  any win.is-active export. Refuse ambiguous window actions.
- **Flatpak**. With LocalSend or Notion focused, identify the actual app
  PID as above. Inspect `flatpak ps --columns=instance,application,pid`
  and `ps -C xdg-dbus-proxy -o pid,ppid,comm`. From daemon/ run the
  check below with numeric process IDs in APP_PID and PROXY_PID. Compare
  a matching and unrelated live proxy. This only probes socket ownership.
  No elevation or sandbox overrides are required. A restricted /proc may
  prevent verification.

  ```bash
  python3 -c 'import sys; from compatibility import proxy_socket; print(proxy_socket(*map(int,sys.argv[1:])))' "$APP_PID" "$PROXY_PID"
  ```

- **Timing**. Use a local screen recording or monotonic timestamps for
  repeated trials. Separate first discovery, cached activation and first
  action after restart. Report sample count, median and p95 for each
  version and command, from user input to observed effect. Never count
  an accepted request or an absent dialog as visual success.


### WorkBuddy shared-window regression

For a first local developer checkout on Noctalia, use the built-in local
source. A local copy overrides the managed source. Git will refuse to replace
an existing nonempty checkout.

```bash
git clone --single-branch --branch feature/wayland-menu-discovery https://github.com/AmanCode22/global-menu.git "${XDG_DATA_HOME:-$HOME/.local/share}/noctalia/plugins/global-menu"
```

Restart Noctalia and enable Global Menu and Accessible menus. If an earlier
draft saved an incomplete menu or failure lock, use Retry / refresh accessible
menu once. Watch that Edit closes before Help opens and that the last popup
closes. Restart WorkBuddy. Choose Help → Resource Usage directly without
Load live menu state. Record the visible result and cancel any dialog.
A failed owner check or changed route must not trigger a second action.
For rollback move the local checkout outside the plugins directory and
restart Noctalia to return to the managed copy.


## Craft observations and focused read-only probe

In the earlier test kit (not this PR's integrated backend), WordCraft 0.22.0
reported native Wayland and its niri and AT-SPI PIDs matched exactly.
The File screen exposed 65 objects with no traditional menu roles, named
click actions for some commands, and empty actions for unavailable commands.
Under XWayland the compositor PID instead belonged to xwayland-satellite.
The earlier Zoom In test returned true and visually zoomed under XWayland
(91.7 ms including lookup); Back unexpectedly created or entered a new
document and is not a recommended test. DeckCraft exposed 59 objects on
its home screen under XWayland. These are observations from the standalone
test kit, not proof of integrated activation or performance.

For repeatable, read-only diagnostics:

    python3 tools/probe-accessibility.py

The probe requires an exact focused PID, reports role/action counts and a
small fixed allowlist of command names, never prints document titles or
arbitrary labels, and never executes commands or changes accessibility
settings. A missing root under XWayland or a Flatpak proxy does not prove
the app lacks accessibility. A partial traversal cannot prove absence of a
menubar. For Tauri, see [the minimal native-menu fixture](tests/tauri-menu-fixture/README.md).

## Additional compositor acceptance checks

Repeat the native, mapped and accessibility tests under Hyprland and Sway, with actual native Wayland clients and two same-process windows. Compare hyprctl -j activewindow/clients or swaymsg -r -t get_tree against the plugin diagnostic without publishing raw titles. Verify focus changes, refusal on PID reuse and virtual-keyboard rejection. For other Wayland compositors verify foreign-toplevel support first; native exports and mappings are the expected fallback, not PID-scoped AT-SPI discovery.
