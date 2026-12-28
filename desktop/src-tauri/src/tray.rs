//! 系统托盘完整能力（V39-A-02 / V39-A-03）：
//! - 菜单：打开商衡SI、服务器设置、检查更新、开机自启开关、退出登录、完全退出；
//! - 多维状态 Tooltip 与状态文案；
//! - 关闭主窗口最小化到托盘（首次提示行为）。

use crate::autostart;
use tauri::image::Image;
use tauri::menu::{CheckMenuItem, IconMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, Wry};
use tauri_plugin_dialog::{DialogExt, MessageDialogKind};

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
    logout: MenuItem<Wry>,
    update: Option<MenuItem<Wry>>,
}

pub(crate) fn set_logged_in(app: &AppHandle, logged_in: bool) {
    let _ = app.state::<MenuState>().logout.set_enabled(logged_in);
}

fn tooltip_for_configuration(configured: bool) -> &'static str {
    if configured {
        "商衡SI · 已配置公司服务器"
    } else {
        "商衡SI · 尚未配置服务器"
    }
}

pub(crate) fn set_server_configured(app: &AppHandle, configured: bool) {
    if let Some(ref update) = app.state::<MenuState>().update {
        let _ = update.set_enabled(configured);
    }
    set_logged_in(app, false);
    if let Some(tray) = app.tray_by_id(TRAY_ID) {
        let _ = tray.set_tooltip(Some(tooltip_for_configuration(configured)));
    }
}

fn primary_menu_icon() -> Image<'static> {
    // 直接使用现有 icon.ico 的 16 px 帧；保留原标志与紫色星形，不让系统从 256 px 缩菜单图。
    const RGBA: &[u8; 16 * 16 * 4] = include_bytes!("../icons/tray-menu-16.rgba");
    Image::new_owned(RGBA.to_vec(), 16, 16)
}

fn disruptive_action_reason(updating: bool, busy_count: usize) -> Option<&'static str> {
    if updating {
        Some("客户端正在准备安装更新，请等当前操作结束后再试。")
    } else if busy_count != 0 {
        Some("请先在主窗口保存修改，或结束录音、上传、下载，再重试。")
    } else {
        None
    }
}

fn allow_disruptive_action(app: &AppHandle) -> bool {
    let Some(reason) = disruptive_action_reason(
        app.state::<crate::update_gate::Gate>().frozen(),
        app.state::<crate::AppState>().lifecycle.busy_count(),
    ) else {
        return true;
    };
    // 托盘回调不阻塞 Windows 消息循环。
    let app = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        app.dialog()
            .message(reason)
            .title("操作暂缓 · 商衡SI")
            .kind(MessageDialogKind::Warning)
            .blocking_show();
    });
    false
}

pub fn setup_tray(app: &AppHandle) -> Result<(), String> {
    let show = IconMenuItem::with_id(
        app,
        MENU_SHOW,
        "打开商衡SI",
        true,
        Some(primary_menu_icon()),
        None::<&str>,
    )
    .map_err(|e| format!("创建托盘菜单失败: {e}"))?;
    let configured = app.state::<crate::AppState>().effective.read().is_ok_and(|cfg| cfg.is_some());
    let check_update = if cfg!(feature = "enterprise-install") {
        None
    } else {
        Some(
            MenuItem::with_id(app, MENU_CHECK_UPDATE, "检查更新", configured, None::<&str>)
                .map_err(|e| format!("创建托盘菜单失败: {e}"))?,
        )
    };

    let sep1 = PredefinedMenuItem::separator(app).map_err(|e| format!("创建分隔线失败: {e}"))?;

    let autostart_item = CheckMenuItem::with_id(
        app,
        MENU_AUTOSTART,
        "开机自启",
        true,
        autostart::is_enabled(),
        None::<&str>,
    )
    .map_err(|e| format!("创建开机自启菜单失败: {e}"))?;

    let settings = MenuItem::with_id(
        app, MENU_SERVER_SETTINGS, "服务器设置", true, None::<&str>,
    )
    .map_err(|e| format!("创建托盘菜单失败: {e}"))?;

    let sep2 = PredefinedMenuItem::separator(app).map_err(|e| format!("创建分隔线失败: {e}"))?;
    let logout = MenuItem::with_id(app, MENU_LOGOUT, "退出登录", false, None::<&str>)
        .map_err(|e| format!("创建托盘菜单失败: {e}"))?;
    let quit = MenuItem::with_id(app, MENU_QUIT, "完全退出商衡SI", true, None::<&str>)
        .map_err(|e| format!("创建托盘菜单失败: {e}"))?;

    let menu = if let Some(ref update_item) = check_update {
        Menu::with_items(
            app,
            &[
                &show,
                &sep1,
                &settings,
                update_item,
                &autostart_item,
                &sep2,
                &logout,
                &quit,
            ],
        )
    } else {
        Menu::with_items(
            app,
            &[
                &show,
                &sep1,
                &settings,
                &autostart_item,
                &sep2,
                &logout,
                &quit,
            ],
        )
    }
    .map_err(|e| format!("组装托盘菜单失败: {e}"))?;

    app.manage(MenuState { logout, update: check_update });
    let autostart_handle = autostart_item.clone();

    let mut builder = TrayIconBuilder::with_id(TRAY_ID)
        .menu(&menu)
        .tooltip(tooltip_for_configuration(configured))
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
            MENU_SERVER_SETTINGS if allow_disruptive_action(app) => {
                let app = app.clone();
                tauri::async_runtime::spawn(async move {
                    let _ = crate::desktop_open_server_settings(app).await;
                });
            }
            MENU_LOGOUT if allow_disruptive_action(app) => {
                crate::logout_and_reload(app);
            }
            MENU_QUIT if allow_disruptive_action(app) => {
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
    fn tray_disruptive_actions_defer_when_work_or_installation_is_active() {
        assert!(disruptive_action_reason(false, 0).is_none());
        assert!(disruptive_action_reason(false, 1).unwrap().contains("保存修改"));
        assert!(disruptive_action_reason(true, 0).unwrap().contains("更新"));
    }

    #[test]
    fn tray_tooltip_reflects_multidimensional_status() {
        assert!(tooltip_for_status(&TrayStatus::Normal).contains("运行正常"));
        assert!(tooltip_for_status(&TrayStatus::Disconnected).contains("暂未连接"));
        assert!(tooltip_for_status(&TrayStatus::Syncing).contains("同步"));
        assert!(tooltip_for_status(&TrayStatus::RiskAlert(3)).contains("3"));
    }
}
