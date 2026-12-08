//! 系统托盘完整能力（V39-A-02）：
//! - 菜单：打开商衡SI、发票夹状态占位、检查更新占位、开机自启开关、服务器设置、退出登录、完全退出；
//! - 多维状态 Tooltip 与状态文案；
//! - 关闭主窗口最小化到托盘（首次提示行为）。

use crate::autostart;
use crate::notify::{self, NotifyPayload};
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager};

pub const TRAY_ID: &str = "main-tray";
pub const MENU_SHOW: &str = "tray_show";
pub const MENU_INVOICE_STATUS: &str = "tray_invoice_status";
pub const MENU_CHECK_UPDATE: &str = "tray_check_update";
pub const MENU_AUTOSTART: &str = "tray_autostart";
pub const MENU_SERVER_SETTINGS: &str = "tray_server_settings";
pub const MENU_LOGOUT: &str = "tray_logout";
pub const MENU_QUIT: &str = "tray_quit";

/// 托盘多维状态（供后续发票夹监听、网络断连与风险提醒统一更新）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TrayStatus {
    Normal,
    Disconnected,
    Syncing,
    RiskAlert(usize),
}

pub fn tooltip_for_status(status: &TrayStatus) -> String {
    match status {
        TrayStatus::Normal => "商衡SI · 运行正常".into(),
        TrayStatus::Disconnected => "商衡SI · 服务器暂未连接".into(),
        TrayStatus::Syncing => "商衡SI · 正在同步状态".into(),
        TrayStatus::RiskAlert(n) => format!("商衡SI · 有 {n} 条待核实提醒"),
    }
}

pub fn update_tray_status(app: &AppHandle, status: &TrayStatus) {
    if let Some(tray) = app.tray_by_id(TRAY_ID) {
        let _ = tray.set_tooltip(Some(tooltip_for_status(status)));
    }
}

pub fn setup_tray(app: &AppHandle) -> Result<(), String> {
    let show = MenuItem::with_id(app, MENU_SHOW, "打开商衡SI", true, None::<&str>)
        .map_err(|e| format!("创建托盘菜单失败: {e}"))?;
    let invoice_status = MenuItem::with_id(
        app,
        MENU_INVOICE_STATUS,
        "发票夹状态：未启用（第二批接入）",
        false,
        None::<&str>,
    )
    .map_err(|e| format!("创建托盘菜单失败: {e}"))?;
    let check_update = MenuItem::with_id(
        app,
        MENU_CHECK_UPDATE,
        format!("检查更新（v{}）", crate::APP_VERSION),
        true,
        None::<&str>,
    )
    .map_err(|e| format!("创建托盘菜单失败: {e}"))?;

    let sep1 = PredefinedMenuItem::separator(app).map_err(|e| format!("创建分隔线失败: {e}"))?;

    let autostart_item = CheckMenuItem::with_id(
        app,
        MENU_AUTOSTART,
        "开机自动启动",
        true,
        autostart::is_enabled(),
        None::<&str>,
    )
    .map_err(|e| format!("创建开机自启菜单失败: {e}"))?;

    let settings = MenuItem::with_id(
        app,
        MENU_SERVER_SETTINGS,
        "服务器设置 / 切换服务器",
        true,
        None::<&str>,
    )
    .map_err(|e| format!("创建托盘菜单失败: {e}"))?;

    let sep2 = PredefinedMenuItem::separator(app).map_err(|e| format!("创建分隔线失败: {e}"))?;

    let logout = MenuItem::with_id(app, MENU_LOGOUT, "退出登录", true, None::<&str>)
        .map_err(|e| format!("创建托盘菜单失败: {e}"))?;
    let quit = MenuItem::with_id(app, MENU_QUIT, "完全退出", true, None::<&str>)
        .map_err(|e| format!("创建托盘菜单失败: {e}"))?;

    let menu = Menu::with_items(
        app,
        &[
            &show,
            &invoice_status,
            &check_update,
            &sep1,
            &autostart_item,
            &settings,
            &sep2,
            &logout,
            &quit,
        ],
    )
    .map_err(|e| format!("组装托盘菜单失败: {e}"))?;

    let autostart_handle = autostart_item.clone();

    let mut builder = TrayIconBuilder::with_id(TRAY_ID)
        .menu(&menu)
        .tooltip(tooltip_for_status(&TrayStatus::Normal))
        .show_menu_on_left_click(false)
        .on_menu_event(move |app, event| match event.id().as_ref() {
            MENU_SHOW => show_main_window(app),
            MENU_CHECK_UPDATE => {
                notify::send_notification(
                    app,
                    &NotifyPayload {
                        title: "商衡SI 版本信息".into(),
                        body: format!(
                            "当前版本 {}，自动更新通道将在下一阶段接入。",
                            crate::APP_VERSION
                        ),
                        route: None,
                    },
                );
            }
            MENU_AUTOSTART => {
                let next = !autostart::is_enabled();
                match autostart::set_enabled(next) {
                    Ok(actual) => {
                        let _ = autostart_handle.set_checked(actual);
                    }
                    Err(_) => {
                        let _ = autostart_handle.set_checked(autostart::is_enabled());
                    }
                }
            }
            MENU_SERVER_SETTINGS => {
                let _ = crate::open_server_settings_window(app);
            }
            MENU_LOGOUT => {
                crate::logout_and_reload(app);
            }
            MENU_QUIT => {
                crate::request_explicit_quit(app);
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tray_tooltip_reflects_multidimensional_status() {
        assert!(tooltip_for_status(&TrayStatus::Normal).contains("运行正常"));
        assert!(tooltip_for_status(&TrayStatus::Disconnected).contains("暂未连接"));
        assert!(tooltip_for_status(&TrayStatus::Syncing).contains("同步"));
        assert!(tooltip_for_status(&TrayStatus::RiskAlert(3)).contains("3"));
    }
}
