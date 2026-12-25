# Fedora 44, niri and Noctalia acceptance checks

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
