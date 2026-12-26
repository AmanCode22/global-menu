# Tauri 2 native menu fixture (manual desktop test)

This is a minimal local app with native Rust menus and an embedded static HTML
page. No Node.js, server, npm install or app-specific data is required.
The title and stdout reflect each received menu event. No real user documents
are opened. Native radio items are not implemented by this fixture; use
Mousepad or another native GTK app for that test.

**Status:** source added for desktop validation, not yet compiled or run.
The first Cargo build requires the Rust toolchain, crates and system
dependencies listed in [Tauri's prerequisites](https://v2.tauri.app/start/prerequisites/).
Install only the packages you choose to use. On Fedora, common requirements
include webkit2gtk4.1-devel, openssl-devel, libappindicator-gtk3-devel,
librsvg2-devel, gcc and pkgconf-pkg-config. This fixture uses Tauri 2 without
locking a specific crate release until a successful build generates Cargo.lock.

From this directory:

    cargo build
    env -u DISPLAY GDK_BACKEND=wayland ./target/debug/global-menu-tauri-fixture

From another terminal at the repository root:

    python3 tools/probe-accessibility.py

Focus the fixture during the countdown. Record exact PID, whether standard
menu roles are present, the global-menu source, and the visual result.
Enable Accessible menus only if desired. Test native GTK export with a
supported appmenu module separately; do not change session settings
automatically. Keep the internal menu visible until activation is confirmed.

| Test | Expected result |
|---|---|
| File → Ping | Exactly one title / stdout increment |
| File → Unavailable | Disabled; no event |
| File → Nested → Nested action | Exactly one increment |
| View → Show outline | Checkbox changes and title reports state |
| View → Reset counter | Count returns to zero |
| Restart fixture | Cached routes revalidate; no old owner |
| Two independent fixture processes | Only focused instance changes |
| Switch focus during activation | Refuse rather than dispatch to wrong window |

Record failures instead of repeatedly sending uncertain commands.
Do not claim native Wayland just because the launch command was used;
verify the focused PID and app ID using niri.
