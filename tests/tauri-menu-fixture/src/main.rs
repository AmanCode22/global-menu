use std::sync::atomic::{AtomicUsize, Ordering};
use tauri::{menu::{CheckMenuItemBuilder, MenuBuilder, MenuItemBuilder, SubmenuBuilder}, Manager};

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            let ping = MenuItemBuilder::with_id("ping", "Ping")
                .accelerator("Ctrl+Shift+P").build(app)?;
            let disabled = MenuItemBuilder::with_id("disabled", "Unavailable")
                .enabled(false).build(app)?;
            let nested = SubmenuBuilder::new(app, "Nested")
                .text("nested", "Nested action").build()?;
            let file = SubmenuBuilder::new(app, "File")
                .item(&ping).separator().item(&disabled).item(&nested).build()?;
            let check = CheckMenuItemBuilder::with_id("check", "Show outline")
                .checked(false).build(app)?;
            let view = SubmenuBuilder::new(app, "View")
                .item(&check).text("reset", "Reset counter").build()?;
            let menu = MenuBuilder::new(app).items(&[&file, &view]).build()?;
            app.set_menu(menu)?;
            let count = AtomicUsize::new(0);
            app.on_menu_event(move |handle, event| {
                let id = event.id().0.as_str();
                let n = if id == "reset" {
                    count.store(0, Ordering::SeqCst);
                    0
                } else {
                    count.fetch_add(1, Ordering::SeqCst) + 1
                };
                let detail = if id == "check" {
                    format!("check={:?}", check.is_checked())
                } else {
                    id.to_string()
                };
                let message = format!("Menu fixture — {detail} — count={n}");
                println!("{message}");
                if let Some(window) = handle.get_webview_window("main") {
                    if let Err(error) = window.set_title(&message) {
                        eprintln!("Fixture title update failed: {error}");
                    }
                }
            });
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("run menu fixture");
}
