//! 系统托盘完整能力（V39-A-02 / V39-A-03）：
//! - 菜单：打开商衡SI、服务器设置、检查更新、开机自启开关、退出登录、完全退出；
//! - 多维状态 Tooltip 与状态文案；
//! - 关闭主窗口最小化到托盘（首次提示行为）。

use crate::autostart;
use tauri::image::Image;
use tauri::menu::{CheckMenuItem, IconMenuItem, Menu, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, Wry};

pub const TRAY_ID: &str = "main-tray";
pub const MENU_SHOW: &str = "tray_show";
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

struct MenuState {
    logout: IconMenuItem<Wry>,
    update: IconMenuItem<Wry>,
}

pub(crate) fn set_logged_in(app: &AppHandle, logged_in: bool) {
    let _ = app.state::<MenuState>().logout.set_enabled(logged_in);
}

pub(crate) fn set_server_configured(app: &AppHandle, configured: bool) {
    let _ = app.state::<MenuState>().update.set_enabled(configured);
    set_logged_in(app, false);
}

fn menu_icon(rows: [u16; 12]) -> Image<'static> {
    let mut rgba = Vec::with_capacity(12 * 12 * 4);
    for row in rows {
        for bit in (0..12).rev() {
            let alpha = if row & (1 << bit) == 0 { 0 } else { 255 };
            rgba.extend_from_slice(&[7, 138, 118, alpha]);
        }
    }
    Image::new_owned(rgba, 12, 12)
}

pub fn setup_tray(app: &AppHandle) -> Result<(), String> {
    let show = IconMenuItem::with_id(app, MENU_SHOW, "打开商衡SI", true, app.default_window_icon().cloned(), None::<&str>)
        .map_err(|e| format!("创建托盘菜单失败: {e}"))?;
    let configured = app.state::<crate::AppState>().effective.read().is_ok_and(|cfg| cfg.is_some());
    let check_update = IconMenuItem::with_id(
        app,
        MENU_CHECK_UPDATE,
        "检查客户端更新",
        configured,
        Some(menu_icon([0, 0x1f0, 0x208, 0x404, 0x40e, 0x01e, 0x780, 0x704, 0x208, 0x1f0, 0, 0])),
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

    let settings = IconMenuItem::with_id(
        app,
        MENU_SERVER_SETTINGS,
        "服务器设置",
        true,
        Some(menu_icon([0, 0x7fe, 0x402, 0x502, 0x402, 0x7fe, 0x402, 0x502, 0x402, 0x7fe, 0, 0])),
        None::<&str>,
    )
    .map_err(|e| format!("创建托盘菜单失败: {e}"))?;

    let sep2 = PredefinedMenuItem::separator(app).map_err(|e| format!("创建分隔线失败: {e}"))?;

    let logout = IconMenuItem::with_id(
        app, MENU_LOGOUT, "退出登录", false,
        Some(menu_icon([0, 0x780, 0x400, 0x408, 0x404, 0x7fe, 0x404, 0x408, 0x400, 0x780, 0, 0])),
        None::<&str>,
    ).map_err(|e| format!("创建托盘菜单失败: {e}"))?;
    let quit = IconMenuItem::with_id(
        app, MENU_QUIT, "完全退出", true,
        Some(menu_icon([0, 0x060, 0x1f8, 0x264, 0x462, 0x462, 0x402, 0x402, 0x204, 0x1f8, 0, 0])),
        None::<&str>,
    ).map_err(|e| format!("创建托盘菜单失败: {e}"))?;

    let menu = Menu::with_items(
        app,
        &[
            &show,
            &sep1,
            &settings,
            &check_update,
            &autostart_item,
            &sep2,
            &logout,
            &quit,
        ],
    )
    .map_err(|e| format!("组装托盘菜单失败: {e}"))?;

    app.manage(MenuState { logout, update: check_update });
    let autostart_handle = autostart_item.clone();

    let mut builder = TrayIconBuilder::with_id(TRAY_ID)
        .menu(&menu)
        .tooltip(tooltip_for_status(&TrayStatus::Normal))
        .show_menu_on_left_click(false)
        .on_menu_event(move |app, event| match event.id().as_ref() {
            MENU_SHOW => show_main_window(app),
            MENU_CHECK_UPDATE => {
                crate::trigger_tray_update_check(app);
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
                let app = app.clone();
                tauri::async_runtime::spawn(async move {
                    let _ = crate::desktop_open_server_settings(app).await;
                });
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
    crate::wake_main_window(app);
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
