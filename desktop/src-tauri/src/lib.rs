pub mod cert;
pub mod config;
pub mod cred;
pub mod session;
pub mod tray;

use crate::cert::CertPreview;
use crate::config::{
    clear_stored_config, has_embedded_default, is_same_origin, load_stored_config,
    normalize_server_url, resolve_effective_config, save_stored_config, EffectiveConfig,
    StoredConfig,
};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::path::PathBuf;
use std::sync::RwLock;
use tauri::ipc::CapabilityBuilder;
use tauri::{AppHandle, Manager, State, WebviewUrl, WebviewWindowBuilder};

pub const APP_IDENTIFIER: &str = "com.shangheng.si";
pub const APP_VERSION: &str = env!("CARGO_PKG_VERSION");

/// 运行期共享状态：当前生效的单一锁定服务器配置与本地数据目录。
pub struct AppState {
    pub local_data_dir: PathBuf,
    pub effective: RwLock<Option<EffectiveConfig>>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DesktopAppInfo {
    pub version: String,
    pub identifier: String,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DesktopServerInfo {
    pub server_url: String,
    pub origin: String,
    pub cert_sha256: String,
    pub is_default: bool,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SettingsStateOut {
    pub server_url: String,
    pub cert_sha256: String,
    pub is_default: bool,
    pub has_embedded_default: bool,
}

/// 为当前锁定的单一企业 HTTPS origin 注册最小类型化远端 IPC 白名单（V39Q-15）：
/// - `local(false)` + `remote(format!("{origin}/*"))`；
/// - 仅放行本卡 6 条 `allow-desktop-*` 命令，绝不放行 `settings_*` 或任何通用文件/Shell/HTTP 权限。
fn register_remote_capability(app: &AppHandle, origin: &str) -> Result<(), String> {
    let mut h = Sha256::new();
    h.update(origin.as_bytes());
    let id_suffix = &hex::encode(h.finalize())[..12];

    let cap = CapabilityBuilder::new(format!("remote-main-{id_suffix}"))
        .window("main")
        .local(false)
        .remote(format!("{origin}/*"))
        .permission("core:default")
        .permission("allow-desktop-get-app-info")
        .permission("allow-desktop-get-server-info")
        .permission("allow-desktop-open-server-settings")
        .permission("allow-desktop-bind-device")
        .permission("allow-desktop-request-resume-ticket")
        .permission("allow-desktop-clear-device-credential");

    app.add_capability(cap)
        .map_err(|e| format!("注册远端同源安全白名单失败: {e}"))
}

/// 打开或重建主业务窗口 `main`：
/// - 已配置服务器地址时直达商衡 HTTPS 登录页，使用按 `origin + cert_sha256` 隔离的 WebView2 缓存目录；
/// - 严格锁定导航范围至单一 HTTPS origin，防止任何外部跳转；
/// - 挂载 `ICoreWebView2_14::add_ServerCertificateErrorDetected` 独占根严格验签。
fn create_or_recreate_main_window(
    app: &AppHandle,
    local_data_dir: &std::path::Path,
    cfg_opt: Option<EffectiveConfig>,
) -> Result<(), String> {
    if let Some(old_win) = app.get_webview_window("main") {
        #[cfg(windows)]
        {
            let _ = cert::clear_webview2_cert_cache(old_win.as_ref());
        }
        let _ = old_win.destroy();
    }

    let (webview_url, profile_dir, locked_cfg) = match cfg_opt {
        Some(cfg) => {
            register_remote_capability(app, &cfg.origin)?;
            let url = cfg.login_url()?;
            let dir = local_data_dir.join("webview2").join(cfg.webview_profile_key());
            (WebviewUrl::External(url), dir, Some(cfg))
        }
        None => (
            WebviewUrl::App("index.html".into()),
            local_data_dir.join("webview2").join("local-fallback"),
            None,
        ),
    };

    let nav_origin = locked_cfg.as_ref().map(|c| c.origin.clone());

    let mut builder = WebviewWindowBuilder::new(app, "main", webview_url)
        .title("商衡SI")
        .inner_size(1360.0, 860.0)
        .min_inner_size(1024.0, 680.0)
        .center()
        .data_directory(profile_dir)
        .on_navigation(move |target_url| {
            let s = target_url.as_str();
            // 允许本地内置兜底页
            if target_url.scheme() == "tauri" || s.starts_with("http://tauri.localhost") {
                return true;
            }
            if let Some(ref origin) = nav_origin {
                return is_same_origin(s, origin);
            }
            false
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone()).map_err(|e| format!("设置窗口图标失败: {e}"))?;
    }

    let win = builder
        .build()
        .map_err(|e| format!("创建主窗口失败: {e}"))?;

    #[cfg(windows)]
    if let Some(cfg) = locked_cfg {
        cert::attach_webview2_cert_handler(
            win.as_ref(),
            cfg.origin.clone(),
            cfg.host.clone(),
            cfg.ca_pem.clone(),
        )?;
    }

    Ok(())
}

/// 打开独立本地可信「服务器设置 / 切换服务器」小窗。
pub fn open_server_settings_window(app: &AppHandle) -> Result<(), String> {
    if let Some(win) = app.get_webview_window("server-settings") {
        let _ = win.show();
        let _ = win.set_focus();
        return Ok(());
    }
    WebviewWindowBuilder::new(
        app,
        "server-settings",
        WebviewUrl::App("server-settings.html".into()),
    )
    .title("服务器设置 · 商衡SI")
    .inner_size(560.0, 500.0)
    .resizable(false)
    .center()
    .build()
    .map_err(|e| format!("打开服务器设置窗口失败: {e}"))?;
    Ok(())
}

/// 从托盘触发退出登录：同步注销服务端设备会话与本机 DPAPI 凭据并重载至登录页。
pub fn logout_and_reload(app: &AppHandle) {
    let state = app.state::<AppState>();
    let cfg_opt = state.effective.read().ok().and_then(|g| g.clone());
    if let Some(cfg) = cfg_opt.clone() {
        session::logout_device(&cfg);
    }
    let _ = create_or_recreate_main_window(app, &state.local_data_dir, cfg_opt);
}

// ---- 远端同源主窗口最小类型化命令（仅对单一锁定 HTTPS origin 放行） ----

#[tauri::command]
fn desktop_get_app_info() -> DesktopAppInfo {
    DesktopAppInfo {
        version: APP_VERSION.to_string(),
        identifier: APP_IDENTIFIER.to_string(),
    }
}

#[tauri::command]
fn desktop_get_server_info(state: State<'_, AppState>) -> Option<DesktopServerInfo> {
    let guard = state.effective.read().ok()?;
    guard.as_ref().map(|c| DesktopServerInfo {
        server_url: c.server_url.clone(),
        origin: c.origin.clone(),
        cert_sha256: c.cert_sha256.clone(),
        is_default: c.is_default,
    })
}

#[tauri::command]
fn desktop_open_server_settings(app: AppHandle) -> Result<(), String> {
    open_server_settings_window(&app)
}

#[tauri::command]
fn desktop_bind_device(state: State<'_, AppState>, bind_code: String) -> Result<bool, String> {
    let cfg = state
        .effective
        .read()
        .map_err(|_| "读取服务器配置失败".to_string())?
        .clone()
        .ok_or_else(|| "尚未配置服务器地址".to_string())?;
    session::bind_device(&cfg, bind_code.trim())
}

#[tauri::command]
fn desktop_request_resume_ticket(state: State<'_, AppState>) -> Result<Option<String>, String> {
    let cfg = state
        .effective
        .read()
        .map_err(|_| "读取服务器配置失败".to_string())?
        .clone()
        .ok_or_else(|| "尚未配置服务器地址".to_string())?;
    session::request_resume_ticket(&cfg)
}

#[tauri::command]
fn desktop_clear_device_credential(state: State<'_, AppState>) -> Result<(), String> {
    if let Ok(guard) = state.effective.read() {
        if let Some(cfg) = guard.as_ref() {
            cred::delete_device_token(&cfg.origin);
        }
    }
    Ok(())
}

// ---- 仅限本地可信 server-settings 窗口的命令 ----

#[tauri::command]
fn settings_get_state(state: State<'_, AppState>) -> SettingsStateOut {
    let cfg_opt = state.effective.read().ok().and_then(|g| g.clone());
    match cfg_opt {
        Some(c) => SettingsStateOut {
            server_url: c.server_url,
            cert_sha256: c.cert_sha256,
            is_default: c.is_default,
            has_embedded_default: has_embedded_default(),
        },
        None => SettingsStateOut {
            server_url: String::new(),
            cert_sha256: String::new(),
            is_default: true,
            has_embedded_default: has_embedded_default(),
        },
    }
}

#[tauri::command]
fn settings_preview_cert(pem: String) -> Result<CertPreview, String> {
    cert::inspect_pem(&pem)
}

#[tauri::command]
fn settings_save_server(
    app: AppHandle,
    state: State<'_, AppState>,
    server_url: String,
    ca_pem: Option<String>,
) -> Result<(), String> {
    let (normalized_origin, _, _) = normalize_server_url(&server_url)?;
    let validated_pem = match ca_pem.as_deref().map(str::trim) {
        Some(p) if !p.is_empty() => {
            cert::inspect_pem(p)?;
            Some(p.to_string())
        }
        _ => {
            // 保留已保存的自定义证书（如有）
            load_stored_config(&state.local_data_dir).ca_pem
        }
    };

    // 切换服务器或证书前：注销旧设备会话、清除旧 DPAPI 凭据
    let old_cfg = state.effective.read().ok().and_then(|g| g.clone());
    if let Some(old) = old_cfg {
        session::logout_device(&old);
    }

    let stored = StoredConfig {
        server_url: Some(normalized_origin),
        ca_pem: validated_pem,
    };
    save_stored_config(&state.local_data_dir, &stored)?;
    let new_effective = resolve_effective_config(&stored);

    if let Ok(mut guard) = state.effective.write() {
        *guard = new_effective.clone();
    }

    // 清除 WebView2 AlwaysAllow 缓存并重建隔离缓存目录的主窗口
    create_or_recreate_main_window(&app, &state.local_data_dir, new_effective)?;
    if let Some(win) = app.get_webview_window("server-settings") {
        let _ = win.close();
    }
    Ok(())
}

#[tauri::command]
fn settings_reset_default(app: AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    let old_cfg = state.effective.read().ok().and_then(|g| g.clone());
    if let Some(old) = old_cfg {
        session::logout_device(&old);
    }
    clear_stored_config(&state.local_data_dir)?;
    let new_effective = resolve_effective_config(&StoredConfig::default());
    if let Ok(mut guard) = state.effective.write() {
        *guard = new_effective.clone();
    }
    create_or_recreate_main_window(&app, &state.local_data_dir, new_effective)?;
    Ok(())
}

pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![
            desktop_get_app_info,
            desktop_get_server_info,
            desktop_open_server_settings,
            desktop_bind_device,
            desktop_request_resume_ticket,
            desktop_clear_device_credential,
            settings_get_state,
            settings_preview_cert,
            settings_save_server,
            settings_reset_default,
        ])
        .setup(|app| {
            let local_data_dir = app
                .path()
                .app_local_data_dir()
                .unwrap_or_else(|_| PathBuf::from("."));
            let stored = load_stored_config(&local_data_dir);
            let effective = resolve_effective_config(&stored);

            app.manage(AppState {
                local_data_dir: local_data_dir.clone(),
                effective: RwLock::new(effective.clone()),
            });

            tray::setup_tray(app.handle())?;
            create_or_recreate_main_window(app.handle(), &local_data_dir, effective)?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("启动商衡SI桌面客户端失败");
}
