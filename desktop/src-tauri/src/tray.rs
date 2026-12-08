//! 系统托盘最小骨架（V39-A-01）：提供打开主窗口、服务器设置、退出登录与完全退出。

use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager};

pub const MENU_SHOW: &str = "tray_show";
pub const MENU_SERVER_SETTINGS: &str = "tray_server_settings";
pub const MENU_LOGOUT: &str = "tray_logout";
pub const MENU_QUIT: &str = "tray_quit";

pub fn setup_tray(app: &AppHandle) -> Result<(), String> {
    let show = MenuItem::with_id(app, MENU_SHOW, "打开商衡SI", true, None::<&str>)
        .map_err(|e| format!("创建托盘菜单失败: {e}"))?;
    let settings = MenuItem::with_id(
        app,
        MENU_SERVER_SETTINGS,
        "服务器设置 / 切换服务器",
        true,
        None::<&str>,
    )
    .map_err(|e| format!("创建托盘菜单失败: {e}"))?;
    let sep = PredefinedMenuItem::separator(app).map_err(|e| format!("创建分隔线失败: {e}"))?;
    let logout = MenuItem::with_id(app, MENU_LOGOUT, "退出登录", true, None::<&str>)
        .map_err(|e| format!("创建托盘菜单失败: {e}"))?;
    let quit = MenuItem::with_id(app, MENU_QUIT, "完全退出", true, None::<&str>)
        .map_err(|e| format!("创建托盘菜单失败: {e}"))?;

    let menu = Menu::with_items(app, &[&show, &settings, &sep, &logout, &quit])
        .map_err(|e| format!("组装托盘菜单失败: {e}"))?;

    let mut builder = TrayIconBuilder::with_id("main-tray")
        .menu(&menu)
        .tooltip("商衡SI 桌面客户端")
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id().as_ref() {
            MENU_SHOW => show_main_window(app),
            MENU_SERVER_SETTINGS => {
                let _ = crate::open_server_settings_window(app);
            }
            MENU_LOGOUT => {
                crate::logout_and_reload(app);
            }
            MENU_QUIT => {
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_main_window(tray.app_handle());
            }
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }

    builder
        .build(app)
        .map_err(|e| format!("创建系统托盘失败: {e}"))?;
    Ok(())
}

pub fn show_main_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.unminimize();
        let _ = win.set_focus();
    }
}
