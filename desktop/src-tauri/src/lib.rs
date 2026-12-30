pub mod assist;
pub mod autostart;
pub mod cert;
#[cfg(windows)]
mod chrome;
#[cfg(windows)]
mod startup;
pub mod config;
pub mod cred;
pub mod download;
pub mod lifecycle;
mod invoice_folder;
mod file_binding;
mod watcher;
mod queue;
#[cfg(all(test, windows))]
mod invoice_folder_e2e;
pub mod notify;
pub mod pdfium_print;
pub mod print;
pub mod session;
pub mod single_instance;
pub mod tray;
pub mod update;
mod update_gate;
mod publication;

use crate::cert::CertPreview;
use crate::config::{
    clear_stored_config, has_embedded_default, is_same_origin, load_stored_config,
    normalize_server_url, resolve_effective_config, save_stored_config, EffectiveConfig,
    StoredConfig,
};
use crate::download::SaveFileResult;
use crate::lifecycle::{LifecycleController, LifecyclePhase};
use crate::notify::{NotifyPayload, SafeNotification};
use crate::print::UrlAction;
use crate::single_instance::{SingleInstanceGuard, SingleInstanceOutcome};
use crate::update::{UpdateCheckResult, UpdateCheckStatus};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, RwLock};
use tauri::ipc::CapabilityBuilder;
use tauri::webview::NewWindowResponse;
use tauri::{AppHandle, Emitter, Manager, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent};

pub const APP_IDENTIFIER: &str = "com.shangheng.si";
pub const APP_VERSION: &str = env!("CARGO_PKG_VERSION");

static CHILD_WINDOW_SEQ: AtomicUsize = AtomicUsize::new(1);

/// 运行期共享状态：当前生效的单一锁定服务器配置、本地数据目录、生命周期控制器、显式退出标志与单实例锁句柄。
pub struct AppState {
    pub local_data_dir: PathBuf,
    pub effective: RwLock<Option<EffectiveConfig>>,
    pub lifecycle: LifecycleController,
    pub explicit_quit: AtomicBool,
    pub _single_instance: Mutex<Option<SingleInstanceGuard>>,
    #[cfg(windows)]
    startup: Mutex<Option<(usize, startup::Splash)>>,
    update_check: Mutex<()>,
    last_update_prompt: Mutex<Option<(String, String)>>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DesktopAppInfo {
    pub version: String,
    pub identifier: String,
    pub updates_disabled: bool,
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
/// - 仅逐条放行最小类型化 `allow-desktop-*` 命令，绝不放行 `settings_*`、通用 Shell、任意路径读写或任意 URL 请求。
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
        .permission("allow-desktop-set-login-state")
        .permission("allow-desktop-frontend-ready")
        .permission("allow-desktop-request-resume-ticket")
        .permission("allow-desktop-clear-device-credential")
        .permission("allow-desktop-get-autostart")
        .permission("allow-desktop-set-autostart")
        .permission("allow-desktop-save-file")
        .permission("allow-desktop-save-new-file")
        .permission("allow-desktop-save-beside-original")
        .permission("allow-desktop-print-window")
        .permission("allow-desktop-list-printers")
        .permission("allow-desktop-print-pdf")
        .permission("allow-desktop-open-url")
        .permission("allow-desktop-notify")
        .permission("allow-desktop-check-update")
        .permission("allow-desktop-release-pick")
        .permission("allow-desktop-release-publish")
        .permission("allow-desktop-install-update")
        .permission("allow-desktop-update-ack")
        .permission("allow-desktop-set-busy-guard")
        .permission("allow-desktop-report-route")
        .permission("allow-desktop-binding-preference")
        .permission("allow-desktop-binding-upload")
        .permission("allow-desktop-binding-action")
        .permission("allow-desktop-invoice-bind")
        .permission("allow-desktop-invoice-pause")
        .permission("allow-desktop-invoice-status")
        .permission("allow-desktop-invoice-ledger")
        .permission("allow-desktop-invoice-take-notification")
        .permission("allow-desktop-assist-status")
        .permission("allow-desktop-assist-confirm-invite")
        .permission("allow-desktop-assist-end-session");

    app.add_capability(cap)
        .map_err(|e| format!("注册远端同源安全白名单失败: {e}"))
}

/// 在站内打开同源受控子窗口（如 `/settings/...`、`/manual.pdf`），继承同一 HTTPS 来源锁定与严格证书验签。
fn open_internal_child_window(
    app: &AppHandle,
    local_data_dir: &std::path::Path,
    cfg: &EffectiveConfig,
    target_url: url::Url,
) -> Result<(), String> {
    if app.state::<update_gate::Gate>().frozen(){return Err(update_gate::DEFER.into())}
    if !is_same_origin(target_url.as_str(), &cfg.origin) {
        return Err("拒绝在站内窗口打开非同源地址".into());
    }
    let seq = CHILD_WINDOW_SEQ.fetch_add(1, Ordering::Relaxed);
    let label = format!("sub-{seq}");
    let profile_dir = local_data_dir.join("webview2").join(cfg.webview_profile_key());
    let nav_origin = cfg.origin.clone();

    let ready=Arc::new(AtomicBool::new(false));
    let gate=ready.clone();
    let blank=url::Url::parse("about:blank").map_err(|_|"空白页地址无效")?;
    let mut builder = WebviewWindowBuilder::new(app, &label, WebviewUrl::External(blank))
        .title("商衡SI")
        .inner_size(1200.0, 800.0)
        .min_inner_size(900.0, 620.0)
        .center()
        .data_directory(profile_dir)
        .on_navigation(move |u|cert::allow_navigation(gate.load(Ordering::Acquire),u.as_str(),&nav_origin))
        .on_new_window(|_,_|NewWindowResponse::Deny);

    if let Some(icon) = app.default_window_icon() {
        builder = builder
            .icon(icon.clone())
            .map_err(|e| format!("设置子窗口图标失败: {e}"))?;
    }

    let win = builder
        .build()
        .map_err(|e| format!("创建站内子窗口失败: {e}"))?;

    #[cfg(windows)]
    {cert::start_webview(&win,cfg,&target_url,ready)}
    #[cfg(not(windows))]
    {let _=(win,ready);Err("仅正式 Windows 客户端支持公司服务器窗口".into())}
}

/// 打开或重建主业务窗口 `main`：
/// - 已配置服务器地址时直达商衡 HTTPS 登录页（或二级销毁唤醒时的同源最近路由），使用按 `origin + cert_sha256` 隔离的 WebView2 缓存目录；
/// - 严格锁定导航范围至单一 HTTPS origin，防止任何外部跳转；
/// - 拦截 `window.open` / `target="_blank"`：站内同源走受控站内子窗，仅 `https:`/`http:` 外链交系统浏览器；
/// - 拦截关闭事件最小化到托盘，无活动守卫时立即一级释放 WebView2 并启动长闲置二级销毁倒计时。
fn create_or_recreate_main_window(
    app: &AppHandle,
    local_data_dir: &std::path::Path,
    cfg_opt: Option<EffectiveConfig>,
    start_hidden: bool,
    restore_route: Option<&str>,
) -> Result<(), String> {
    // 切换服务器/证书或退出会话后，不给旧服务器的从窗口保留业务页面。
    for (label,window) in app.webview_windows(){
        if label=="main" || label.starts_with("sub-"){
            window.destroy().map_err(|_|"旧业务窗口未关闭，未打开新连接")?;
        }
    }

    let (webview_url, profile_dir, locked_cfg, initial_target) = match cfg_opt {
        Some(cfg) => {
            register_remote_capability(app, &cfg.origin)?;
            let url = match restore_route.and_then(lifecycle::sanitize_internal_route) {
                Some(route) => url::Url::parse(&format!("{}{}", cfg.origin, route))
                    .ok()
                    .filter(|u| is_same_origin(u.as_str(), &cfg.origin))
                    .unwrap_or(cfg.login_url()?),
                None => cfg.login_url()?,
            };
            let dir = local_data_dir.join("webview2").join(cfg.webview_profile_key());
            let blank=url::Url::parse("about:blank").map_err(|_|"空白页地址无效")?;
            (WebviewUrl::External(blank), dir, Some(cfg),Some(url))
        }
        None => (
            WebviewUrl::App("index.html".into()),
            local_data_dir.join("webview2").join("local-fallback"),
            None,None,
        ),
    };

    let ready=Arc::new(AtomicBool::new(false));let gate=ready.clone();
    let nav_app=app.clone();
    let nav_origin = locked_cfg.as_ref().map(|c| c.origin.clone());
    let new_win_app = app.clone();
    let new_win_dir = local_data_dir.to_path_buf();
    let new_win_cfg = locked_cfg.clone();
    let local_fallback = locked_cfg.is_none();

    #[cfg(windows)]
    let splash = {
        if let Ok(mut active) = app.state::<AppState>().startup.lock() { active.take(); }
        if !start_hidden { startup::Splash::show() } else { None }
    };
    #[cfg(windows)]
    let show_webview = !start_hidden && splash.is_none();
    #[cfg(not(windows))]
    let show_webview = !start_hidden;
    let mut builder = WebviewWindowBuilder::new(app, "main", webview_url)
        .title("商衡SI")
        .inner_size(1360.0, 860.0)
        .min_inner_size(1024.0, 680.0)
        .center()
        .visible(show_webview)
        .background_color(tauri::window::Color(243, 246, 249, 255))
        .initialization_script(include_str!("../../local-ui/startup-ready.js"))
        .data_directory(profile_dir)
        // Windows 由共享页面接收 HTML5 文件拖放，避免 Tauri 抢先接管主窗口的拖放事件。
        .disable_drag_drop_handler()
        .on_page_load(move |_window, _payload| {
            // WebView2/系统首次绘制完成后再收起重复标识；连接故障标题仍保持可见。
            #[cfg(windows)]
            if _payload.event() == tauri::webview::PageLoadEvent::Finished {
                chrome::hide_normal_main_caption(&_window);
                if local_fallback { finish_startup(_window.app_handle(), &_window); }
            }
        })
        .on_navigation(move |target_url| {
            if nav_app.state::<update_gate::Gate>().frozen(){return false}
            if let Some(ref origin)=nav_origin{
                return cert::allow_navigation(gate.load(Ordering::Acquire),target_url.as_str(),origin);
            }
            // 未配置服务器时仅加载打包的本地回退页，不用可伪造的主机名前缀。
            matches!((target_url.scheme(),target_url.host_str()),("tauri",Some("localhost"))|
                     ("http"|"https",Some("tauri.localhost"))) && target_url.port().is_none()
        })
        .on_new_window(move |target_url, _features| {
            let locked_origin = new_win_cfg.as_ref().map(|c| c.origin.as_str());
            match print::classify_url(target_url.as_str(), locked_origin) {
                Ok(UrlAction::InternalUrl(u)) => {
                    if let (Some(cfg), Ok(parsed)) = (new_win_cfg.as_ref(), url::Url::parse(&u)) {
                        let _ = open_internal_child_window(&new_win_app, &new_win_dir, cfg, parsed);
                    }
                }
                Ok(UrlAction::ExternalHttp(u)) => {
                    let _ = print::open_external_browser(&u);
                }
                _ => {}
            }
            NewWindowResponse::Deny
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder
            .icon(icon.clone())
            .map_err(|e| format!("设置窗口图标失败: {e}"))?;
    }

    let win = builder
        .build()
        .map_err(|e| format!("创建主窗口失败: {e}"))?;
    #[cfg(windows)]
    {
        chrome::hide_normal_main_caption(&win);
        if let (Some(splash), Some(key)) = (splash, startup::window_key(&win)) {
            if let Ok(mut active) = app.state::<AppState>().startup.lock() {
                *active = Some((key, splash));
            }
            let startup_app = app.clone();
            std::thread::spawn(move || {
                std::thread::sleep(std::time::Duration::from_secs(15));
                if let Ok(active) = startup_app.state::<AppState>().startup.lock() {
                    if let Some((_, splash)) = active.as_ref().filter(|(pending, _)| *pending == key) {
                        splash.connection_problem();
                    }
                }
            });
        }
    }

    // 关闭主窗口时最小化到托盘（仅「完全退出」真正结束进程）
    let close_app = app.clone();
    let close_win = win.clone();
    win.on_window_event(move |event| {
        if let WindowEvent::CloseRequested { api, .. } = event {
            let state = close_app.state::<AppState>();
            if state.explicit_quit.load(Ordering::SeqCst) {
                return;
            }
            api.prevent_close();
            let _ = close_win.hide();

            // 无活动忙态守卫时立即执行 WebView2 一级释放并启动长闲置二级销毁计时（V39Q-18）
            if let Some(epoch) = state.lifecycle.enter_tray() {
                lifecycle::trigger_suspend_and_schedule_destroy(&close_app, epoch);
            }

            // 首次关闭到托盘时发出一次性脱敏提示并记录标记
            let mut stored = load_stored_config(&state.local_data_dir);
            if !stored.tray_hint_shown {
                stored.tray_hint_shown = true;
                let _ = save_stored_config(&state.local_data_dir, &stored);
                notify::send_notification(
                    &close_app,
                    &NotifyPayload {
                        title: "商衡SI 已在后台运行".into(),
                        body: "主窗口已最小化到系统托盘，点击托盘图标可随时打开，右键可完全退出。".into(),
                        route: None,
                    },
                );
            }
        }
    });

    if let (Some(cfg),Some(url))=(locked_cfg,initial_target){
        #[cfg(windows)] cert::start_webview(&win,&cfg,&url,ready)?;
        #[cfg(not(windows))] {let _=(cfg,url,ready);return Err("仅正式 Windows 客户端支持公司服务器窗口".into())}
    }

    let state = app.state::<AppState>();
    state.lifecycle.mark_initial_phase(if start_hidden {
        LifecyclePhase::HiddenBusy
    } else {
        LifecyclePhase::Active
    });

    Ok(())
}

/// 唤醒主窗口（托盘点击、单实例唤起或通知点击）：
/// - 若主窗口存在（含一级挂起态）：先 `Resume()` + 恢复 `NORMAL` 内存级别再显示聚焦；
/// - 若主窗口已在长闲置二级释放中销毁（或静默开机自启尚未创建）：重建主窗口并恢复最近站内路由（前端经 `resume-ticket` 无感恢复会话）。
pub fn wake_main_window(app: &AppHandle) {
    if app.state::<update_gate::Gate>().frozen(){return}
    let state = app.state::<AppState>();
    state.lifecycle.mark_active();

    if let Some(win) = app.get_webview_window("main") {
        #[cfg(windows)]
        if state.startup.lock().is_ok_and(|startup| startup.is_some()) { return }
        lifecycle::apply_webview2_resume(win.as_ref());
        let _ = win.show();
        let _ = win.unminimize();
        let _ = win.set_focus();
        return;
    }

    let cfg_opt = state.effective.read().ok().and_then(|g| g.clone());
    let restore_route = state.lifecycle.last_route();
    let _ = create_or_recreate_main_window(
        app,
        &state.local_data_dir,
        cfg_opt,
        false,
        restore_route.as_deref(),
    );
}

/// 打开独立本地可信「服务器设置 / 切换服务器」小窗。
/// Windows 上不能在同步 WebView2 回调或托盘事件中创建新 WebView。
#[tauri::command]
async fn desktop_open_server_settings(app: AppHandle) -> Result<(), String> {
    if app.state::<update_gate::Gate>().frozen(){return Err(update_gate::DEFER.into())}
    if let Some(win) = app.get_webview_window("server-settings") {
        let _ = win.show();
        let _ = win.set_focus();
        return Ok(());
    }
    WebviewWindowBuilder::new(
        &app,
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

/// 从托盘触发退出登录：同步注销服务端设备会话与本机 DPAPI 凭据、立即清理忙态与路由并重载至登录页。
pub fn logout_and_reload(app: &AppHandle) {
    if app.state::<update_gate::Gate>().frozen() { return }
    tray::set_logged_in(app, false);
    let app = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        app.state::<invoice_folder::Runtime>().clear();
        let state = app.state::<AppState>();
        let cfg = state.effective.read().ok().and_then(|g| g.clone());
        app.state::<assist::AssistRuntime>().stop_all(cfg.as_ref(), "client_exit");
        state.lifecycle.reset_for_logout();
        if let Some(cfg) = cfg.as_ref() {
            session::logout_device(cfg);
            if let (Some(win), Ok(url)) = (app.get_webview_window("main"), cfg.login_url()) {
                if let Ok(cookies) = win.cookies_for_url(url) {
                    for cookie in cookies.into_iter().filter(|cookie| cookie.name() == "aireview_session") {
                        let _ = win.delete_cookie(cookie);
                    }
                }
            }
        }
        let current_origin = state.effective.read().ok().and_then(|g| g.as_ref().map(|c| c.origin.clone()));
        if current_origin.as_deref() == cfg.as_ref().map(|c| c.origin.as_str()) {
            let _ = create_or_recreate_main_window(&app, &state.local_data_dir, cfg, false, None);
        }
    });
}

/// 从托盘触发完全退出：置显式退出标志后优雅结束应用。
pub fn request_explicit_quit(app: &AppHandle) {
    let state = app.state::<AppState>();
    state.explicit_quit.store(true, Ordering::SeqCst);
    let cfg = state.effective.read().ok().and_then(|g| g.clone());
    app.state::<assist::AssistRuntime>().stop_all(cfg.as_ref(), "client_exit");
    app.exit(0);
}

/// 从系统托盘触发检查更新（独立后台线程，绝不阻塞 UI）：
/// - 若公司服务器主窗口已加载，则唤醒主窗口并交给应用内界面显示温和更新提醒与确认弹窗；
/// - 仅在尚未配置服务器或主窗口暂不可用时，使用轻量原生提示兜底。
pub fn trigger_tray_update_check(app: &AppHandle) {
    if cfg!(feature = "enterprise-install") {
        return;
    }
    let app = app.clone();
    std::thread::spawn(move || {
        wake_main_window(&app);
        let state = app.state::<AppState>();
        let Some(cfg) = state.effective.read().ok().and_then(|g| g.clone()) else {
            use tauri_plugin_dialog::{DialogExt, MessageDialogKind};
            app.dialog()
                .message("尚未配置公司服务器地址，请先在「服务器设置」中完成配置。")
                .title("检查更新 · 商衡SI")
                .kind(MessageDialogKind::Info)
                .blocking_show();
            return;
        };
        if let Some(main) = app.get_webview_window("main") {
            let same_origin = main.url().is_ok_and(|u| is_same_origin(u.as_str(), &cfg.origin));
            if same_origin && main.emit_to("main", "desktop:update-check", ()).is_ok() {
                return;
            }
        }
        check_and_push_update(&app, true);
    });
}

fn still_bound(state: &AppState, cfg: &EffectiveConfig) -> bool {
    state.effective.try_read().is_ok_and(|active|
        active.as_ref().is_some_and(|c| c.webview_profile_key() == cfg.webview_profile_key()))
}

// 后台静默检查更新：仅向主窗口推送应用内提醒事件，绝不弹出原生系统对话框打断用户。
fn check_and_push_update(app: &AppHandle, force: bool) -> bool {
    let state = app.state::<AppState>();
    let Ok(_checking) = state.update_check.try_lock() else { return false };
    let Some(cfg) = state.effective.read().ok().and_then(|g| g.clone()) else {
        return false;
    };
    let (res, _signed) = update::check_for_prompt(&cfg);
    if !still_bound(&state, &cfg) { return false; }
    if let (UpdateCheckStatus::Available | UpdateCheckStatus::Unconfigured, Some(latest)) =
        (res.status, res.latest_version.as_deref())
    {
        let key = (cfg.webview_profile_key(), format!("{:?}:{latest}", res.status));
        if !force && state.last_update_prompt.lock().is_ok_and(|s| s.as_ref() == Some(&key)) {
            return false;
        }
        let Some(main) = app.get_webview_window("main") else { return true; };
        let same_origin = main.url().is_ok_and(|u| is_same_origin(u.as_str(), &cfg.origin));
        if !same_origin { return true; }
        if main.emit_to("main", "desktop:update-available", &res).is_ok() {
            if let Ok(mut shown) = state.last_update_prompt.lock() { *shown = Some(key); }
            return false;
        }
        return true;
    }
    false
}

fn start_automatic_update_checks(app: AppHandle) {
    use std::time::{Duration, Instant};
    std::thread::spawn(move || {
        let mut next = Instant::now() + Duration::from_secs(30);
        let mut was_visible = true;
        let mut deferred = false;
        loop {
            std::thread::sleep(Duration::from_secs(10));
            let state = app.state::<AppState>();
            if state.explicit_quit.load(Ordering::Acquire) { return; }
            let visible = app.get_webview_window("main").is_some_and(|w| w.is_visible().unwrap_or(false));
            let opened = visible && !was_visible;
            was_visible = visible;
            let ready = deferred && visible;
            if Instant::now() < next && !opened && !ready { continue; }
            deferred = check_and_push_update(&app, false);
            next = Instant::now() + Duration::from_secs(30 * 60);
        }
    });
}

// ---- 远端同源主窗口最小类型化命令（仅对单一锁定 HTTPS origin 放行） ----

#[tauri::command]
fn desktop_get_app_info() -> DesktopAppInfo {
    DesktopAppInfo {
        version: APP_VERSION.to_string(),
        identifier: APP_IDENTIFIER.to_string(),
        updates_disabled: cfg!(feature = "enterprise-install"),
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
async fn desktop_bind_device(app: AppHandle, bind_code: String, keep_login: Option<bool>) -> Result<bool, String> {
    let state = app.state::<AppState>();
    let cfg = state
        .effective
        .read()
        .map_err(|_| "读取服务器配置失败".to_string())?
        .clone()
        .ok_or_else(|| "尚未配置服务器地址".to_string())?;
    tauri::async_runtime::spawn_blocking(move || session::bind_device(&cfg, bind_code.trim(), keep_login.unwrap_or(true)))
        .await.map_err(|_| "设备绑定未完成")?
}

#[tauri::command]
fn desktop_set_login_state(app: AppHandle, logged_in: bool) -> Option<bool> {
    tray::set_logged_in(&app, logged_in);
    let state = app.state::<AppState>();
    let cfg = state.effective.read().ok()?;
    cfg.as_ref().map(|cfg| cred::keeps_login(&cfg.origin))
}

#[tauri::command]
fn desktop_frontend_ready(app: AppHandle, window: WebviewWindow) {
    #[cfg(windows)]
    {
        if window.label() != "main" { return }
        let state = app.state::<AppState>();
        if !state.effective.read().is_ok_and(|cfg| cfg.as_ref().is_some_and(|cfg|
            window.url().is_ok_and(|url| is_same_origin(url.as_str(), &cfg.origin)))) { return }
        finish_startup(&app, &window);
    }
}

#[cfg(windows)]
fn finish_startup(app: &AppHandle, window: &WebviewWindow) {
    let state = app.state::<AppState>();
    let key = startup::window_key(window);
    if let Ok(mut pending) = state.startup.lock() {
        if pending.as_ref().is_some_and(|(owner, _)| Some(*owner) == key) {
            let _ = window.show();
            let _ = window.set_focus();
            pending.take();
        }
    };
}

#[tauri::command]
async fn desktop_request_resume_ticket(app: AppHandle) -> Result<Option<String>, String> {
    let state = app.state::<AppState>();
    let cfg = state
        .effective
        .read()
        .map_err(|_| "读取服务器配置失败".to_string())?
        .clone()
        .ok_or_else(|| "尚未配置服务器地址".to_string())?;
    tauri::async_runtime::spawn_blocking(move || session::request_resume_ticket(&cfg))
        .await.map_err(|_| "设备登录恢复未完成")?
}

#[tauri::command]
fn desktop_clear_device_credential(app: AppHandle, state: State<'_, AppState>, keep_login: Option<bool>) -> Result<(), String> {
    app.state::<invoice_folder::Runtime>().clear();
    let cfg_opt = state.effective.read().ok().and_then(|g| g.clone());
    app.state::<assist::AssistRuntime>().stop_all(cfg_opt.as_ref(), "client_exit");
    state.lifecycle.reset_for_logout();
    if let Ok(guard) = state.effective.read() {
        if let Some(cfg) = guard.as_ref() {
            cred::reset_device_token(&cfg.origin, keep_login);
        }
    }
    Ok(())
}

#[tauri::command]
fn desktop_set_busy_guard(
    app: AppHandle,
    state: State<'_, AppState>,
    token: String,
    kind: String,
    active: bool,
) -> usize {
    let (count, suspend_epoch) = state.lifecycle.set_busy_guard(&token, &kind, active);
    if let Some(epoch) = suspend_epoch {
        lifecycle::trigger_suspend_and_schedule_destroy(&app, epoch);
    }
    count
}

#[tauri::command]
fn desktop_report_route(state: State<'_, AppState>, route: String) {
    state.lifecycle.report_route(&route);
}

#[tauri::command]
fn desktop_get_autostart() -> bool {
    autostart::is_enabled()
}

#[tauri::command]
fn desktop_set_autostart(enabled: bool) -> Result<bool, String> {
    autostart::set_enabled(enabled)
}

#[tauri::command]
async fn desktop_save_file(
    app: AppHandle,
    request: tauri::ipc::Request<'_>,
) -> Result<SaveFileResult, String> {
    save_export(app, request, false).await
}

#[tauri::command]
async fn desktop_save_new_file(
    app: AppHandle,
    request: tauri::ipc::Request<'_>,
) -> Result<SaveFileResult, String> {
    save_export(app, request, true).await
}

#[tauri::command]
fn desktop_save_beside_original(
    app: AppHandle, window: WebviewWindow, request: tauri::ipc::Request<'_>,
) -> Result<SaveFileResult, String> {
    let gate = app.state::<update_gate::Gate>();
    let _saving = gate.saving.try_lock().map_err(|_| "另有文件保存正在进行")?;
    if gate.frozen() { return Err(update_gate::DEFER.into()); }
    let tauri::ipc::InvokeBody::Raw(bytes) = request.body() else {
        return Err("桌面端保存仅接受原始二进制 IPC 数据".into());
    };
    download::validate_save_size(bytes.len())?;
    let header = |name| request.headers().get(name).and_then(|v| v.to_str().ok()).unwrap_or("");
    let filename = download::decode_percent_filename(header("x-si-filename"));
    file_binding::with_verified_original_directory(
        &app, &window, header("x-si-owner"), header("x-si-conversation"),
        header("x-si-file"), header("x-si-sha256"),
        |dir| download::save_new_beside(dir, &filename, bytes),
    )
}

async fn save_export(
    app: AppHandle,
    request: tauri::ipc::Request<'_>,
    new_only: bool,
) -> Result<SaveFileResult, String> {
    let raw_name = request
        .headers()
        .get("x-si-filename")
        .and_then(|v| v.to_str().ok())
        .map(download::decode_percent_filename)
        .unwrap_or_else(|| "导出文件".to_string());
    let bytes = match request.body() {
        tauri::ipc::InvokeBody::Raw(bytes) => {
            download::validate_save_size(bytes.len())?;
            bytes.to_vec()
        }
        tauri::ipc::InvokeBody::Json(_) => {
            return Err("桌面端保存仅接受原始二进制 IPC 数据（禁止 Base64 编码）".into());
        }
    };
    tauri::async_runtime::spawn_blocking(move || {
        let gate = app.state::<update_gate::Gate>();
        let _saving = gate.saving.try_lock().map_err(|_| "另有文件保存正在进行")?;
        if gate.frozen() {
            return Err(update_gate::DEFER.into());
        }
        download::save_raw_bytes_via_dialog(&app, &raw_name, &bytes, new_only)
    })
    .await
    .map_err(|_| "文件保存任务未完成".to_string())?
}

#[tauri::command]
fn desktop_print_window(app: AppHandle) -> Result<(), String> {
    print::print_main_window(&app)
}

#[tauri::command]
async fn desktop_list_printers() -> Result<pdfium_print::PrintersState, String> {
    tauri::async_runtime::spawn_blocking(pdfium_print::get_printers_state)
        .await
        .map_err(|_| "获取打印机列表任务异常".to_string())?
}

#[tauri::command]
async fn desktop_print_pdf(
    pdf_base64: String,
    options: pdfium_print::PdfPrintOptions,
) -> Result<pdfium_print::PdfPrintResult, String> {
    use base64::Engine as _;
    const MAX_PDF_BASE64: usize = 128 * 1024 * 1024;
    if pdf_base64.len() > MAX_PDF_BASE64 {
        return Err("待打印 PDF 超过体积限制".into());
    }
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(pdf_base64.trim())
        .map_err(|_| "待打印 PDF 数据格式无效".to_string())?;
    tauri::async_runtime::spawn_blocking(move || pdfium_print::print_pdf_bytes(&bytes, &options))
        .await
        .map_err(|_| "打印任务未能正常完成".to_string())?
}

#[tauri::command]
fn desktop_open_url(
    app: AppHandle,
    state: State<'_, AppState>,
    url: String,
) -> Result<(), String> {
    let cfg_opt = state.effective.read().ok().and_then(|g| g.clone());
    let locked_origin = cfg_opt.as_ref().map(|c| c.origin.as_str());
    match print::classify_url(&url, locked_origin)? {
        UrlAction::InternalPath(path) => {
            let cfg = cfg_opt.ok_or_else(|| "尚未配置服务器地址".to_string())?;
            let full = url::Url::parse(&format!("{}{}", cfg.origin, path))
                .map_err(|_| "站内地址构造失败".to_string())?;
            open_internal_child_window(&app, &state.local_data_dir, &cfg, full)
        }
        UrlAction::InternalUrl(full_str) => {
            let cfg = cfg_opt.ok_or_else(|| "尚未配置服务器地址".to_string())?;
            let full = url::Url::parse(&full_str).map_err(|_| "站内地址无效".to_string())?;
            open_internal_child_window(&app, &state.local_data_dir, &cfg, full)
        }
        UrlAction::ExternalHttp(ext) => print::open_external_browser(&ext),
    }
}

#[tauri::command]
fn desktop_notify(app: AppHandle, payload: NotifyPayload) -> SafeNotification {
    notify::send_notification(&app, &payload)
}

#[tauri::command]
async fn desktop_check_update(state: State<'_, AppState>) -> Result<UpdateCheckResult, String> {
    if cfg!(feature = "enterprise-install") {
        return Ok(UpdateCheckResult {
            status: UpdateCheckStatus::Unconfigured,
            current_version: APP_VERSION.to_string(),
            latest_version: None,
            server_version: None,
            min_server_version: None,
            min_client_version: None,
            notes: None,
            package_size: None,
            message: "企业离线安装包已停用在线检查更新，请联系系统管理员获取新版本。".into(),
        });
    }
    let cfg = state
        .effective
        .read()
        .map_err(|_| "读取服务器配置失败".to_string())?
        .clone()
        .ok_or_else(|| "尚未配置公司服务器地址".to_string())?;
    tauri::async_runtime::spawn_blocking(move || update::check_for_update(&cfg))
        .await
        .map_err(|e| format!("检查更新任务异常: {e}"))
}

fn current_update_window(app:&AppHandle,cfg:&EffectiveConfig)->Result<Option<tauri::WebviewWindow>,String>{
    let windows=app.webview_windows();
    if windows.is_empty(){return Ok(None)}
    if windows.len()!=1{return Err(update_gate::DEFER.into())}
    let main=windows.get("main").ok_or(update_gate::DEFER)?;
    // 允许主窗口隐藏在托盘时触发在线更新，只要来源同源且无其他未关子窗口。
    if !is_same_origin(main.url().map_err(|_|update_gate::DEFER)?.as_str(),&cfg.origin){
        return Err(update_gate::DEFER.into())
    }
    Ok(Some(main.clone()))
}

#[tauri::command]
fn desktop_update_ack(app:AppHandle,window:tauri::WebviewWindow,nonce:String,ready:bool)->Result<(),String>{
    let state=app.state::<AppState>();
    let cfg=state.effective.read().map_err(|_|update_gate::DEFER)?;
    if window.label()!="main"||nonce.len()!=32||!nonce.bytes().all(|c|c.is_ascii_digit()||(b'a'..=b'f').contains(&c))
        || !cfg.as_ref().is_some_and(|c|window.url().is_ok_and(|u|is_same_origin(u.as_str(),&c.origin))){
        return Err(update_gate::DEFER.into())
    }
    app.state::<update_gate::Gate>().ack(&nonce,ready)
}

/// 托盘与应用内共用唯一入口。可并行继续原业务直至下载验签完成；随后只短时冻结。
fn install_if_quiet(app:&AppHandle,cfg:&EffectiveConfig,confirmed:&update::UpdateManifest)->Result<String,String>{
    let gate=app.state::<update_gate::Gate>();
    let _serial=gate.serial.try_lock().map_err(|_|"另一项更新正在准备，请稍后重试")?;
    let state=app.state::<AppState>();
    current_update_window(app,cfg)?;
    state.lifecycle.while_update_idle(||Ok(()))?;
    let (installer,manifest)=update::download_and_prepare_install(cfg,&state.local_data_dir,confirmed)?;
    let challenge=update_gate::nonce()?;
    let main=current_update_window(app,cfg)?;
    let finish_install=|| -> Result<String,String> {
        current_update_window(app,cfg)?;
        let bound=state.effective.try_read().map_err(|_|update_gate::DEFER)?;
        if !bound.as_ref().is_some_and(|c|c.webview_profile_key()==cfg.webview_profile_key()){return Err(update_gate::DEFER.into())}
        let _saving=gate.saving.try_lock().map_err(|_|update_gate::DEFER)?;
        app.state::<file_binding::BindingRuntime>().while_update_idle(||
            app.state::<invoice_folder::Runtime>().checkpoint_for_update(||
                state.lifecycle.while_update_idle(||{
                    let receipt=update::record_checked_install(&state.local_data_dir,APP_VERSION,&manifest.version,&installer,&manifest.package.sha256)?;
                    if let Err(e)=update::launch_verified_installer(&installer,&manifest.package){
                        let _=std::fs::remove_file(receipt);return Err(e)
                    }
                    state.explicit_quit.store(true,Ordering::Release);
                    Ok(manifest.version.clone())
                })
            )
        )
    };
    let outcome=if let Some(main)=main {
        gate.quiesce(&challenge,std::time::Duration::from_secs(3),||
            main.emit_to("main","desktop:update-quiesce",&challenge).map_err(|_|update_gate::DEFER.to_owned()),
            ||{let _=main.emit_to("main","desktop:update-resume",&challenge);},finish_install)?
    } else {
        // 主窗口已长闲置销毁时无前端页面活动，直接校验原生队列落盘后覆盖升级。
        finish_install()?
    };
    // 已有明确安装许可、真实页面回执、成功落盘和启动回执才退出；绝不因缺 ACK 而替用户关闭。
    app.exit(0);
    Ok(outcome)
}

#[tauri::command]
async fn desktop_install_update(app:AppHandle,window:tauri::WebviewWindow,state:State<'_,AppState>)->Result<String,String>{
    if cfg!(feature = "enterprise-install") {
        return Err("企业离线安装包已停用应用内自动更新".into());
    }
    let cfg=state.effective.read().map_err(|_|"读取服务器配置失败")?.clone().ok_or("尚未配置公司服务器地址")?;
    if window.label() != "main" || !window.url().is_ok_and(|u| is_same_origin(u.as_str(), &cfg.origin)) {
        return Err("仅允许从当前公司服务器主窗口发起更新".into());
    }
    tauri::async_runtime::spawn_blocking(move || {
        let state = app.state::<AppState>();
        let _checking = state.update_check.try_lock().map_err(|_| "正在检查更新，请稍后重试")?;
        if !still_bound(&state, &cfg) { return Err(update_gate::DEFER.into()); }
        let (result, signed) = update::check_for_prompt(&cfg);
        let manifest = signed.ok_or(result.message)?;
        // 用户已在应用内更新弹窗中点击确认，直接下载验签并启动 /P /UPDATE /R 覆盖升级，不再二次弹原生确认框。
        install_if_quiet(&app, &cfg, &manifest)
    }).await.map_err(|_| "更新任务未正常结束")?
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
async fn settings_save_server(
    app: AppHandle,
    server_url: String,
    ca_pem: Option<String>,
) -> Result<(), String> {
    // 旧会话注销会使用 WinHTTP，重建主窗口需要 WebView2 消息循环继续运行。
    tauri::async_runtime::spawn_blocking(move || save_server_and_reconnect(&app, server_url, ca_pem))
        .await
        .map_err(|_| "切换服务器任务未正常结束")?
}

fn save_server_and_reconnect(app: &AppHandle, server_url: String, ca_pem: Option<String>) -> Result<(), String> {
    let state = app.state::<AppState>();
    let (normalized_origin, _, _) = normalize_server_url(&server_url)?;
    let existing = load_stored_config(&state.local_data_dir);
    let validated_pem = match ca_pem.as_deref().map(str::trim) {
        Some(p) if !p.is_empty() => {
            cert::inspect_pem(p)?;
            Some(p.to_string())
        }
        _ => existing.ca_pem,
    };

    app.state::<invoice_folder::Runtime>().clear();
    // 切换服务器或证书前：注销旧设备会话、清除旧 DPAPI 凭据与生命周期状态
    state.lifecycle.reset_for_logout();
    let old_cfg = state.effective.read().ok().and_then(|g| g.clone());
    app.state::<assist::AssistRuntime>().stop_all(old_cfg.as_ref(), "client_exit");
    if let Some(old) = old_cfg {
        session::logout_device(&old);
    }

    let stored = StoredConfig {
        server_url: Some(normalized_origin),
        ca_pem: validated_pem,
        tray_hint_shown: existing.tray_hint_shown,
    };
    save_stored_config(&state.local_data_dir, &stored)?;
    let new_effective = resolve_effective_config(&stored);

    if let Ok(mut guard) = state.effective.write() {
        *guard = new_effective.clone();
    }

    tray::set_server_configured(app, new_effective.is_some());
    // 清除 WebView2 AlwaysAllow 缓存并重建隔离缓存目录的主窗口
    create_or_recreate_main_window(app, &state.local_data_dir, new_effective, false, None)?;
    if let Some(win) = app.get_webview_window("server-settings") {
        let _ = win.close();
    }
    Ok(())
}

#[tauri::command]
async fn settings_reset_default(app: AppHandle) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || reset_server_and_reconnect(&app))
        .await
        .map_err(|_| "恢复默认服务器任务未正常结束")?
}

fn reset_server_and_reconnect(app: &AppHandle) -> Result<(), String> {
    let state = app.state::<AppState>();
    app.state::<invoice_folder::Runtime>().clear();
    state.lifecycle.reset_for_logout();
    let old_cfg = state.effective.read().ok().and_then(|g| g.clone());
    app.state::<assist::AssistRuntime>().stop_all(old_cfg.as_ref(), "client_exit");
    if let Some(old) = old_cfg {
        session::logout_device(&old);
    }
    clear_stored_config(&state.local_data_dir)?;
    let new_effective = resolve_effective_config(&StoredConfig::default());
    if let Ok(mut guard) = state.effective.write() {
        *guard = new_effective.clone();
    }
    tray::set_server_configured(app, new_effective.is_some());
    create_or_recreate_main_window(app, &state.local_data_dir, new_effective, false, None)?;
    Ok(())
}

pub fn run() {
    // 单实例锁：若已有商衡SI客户端运行，唤起已有主窗口并立即退出
    let guard = match single_instance::acquire() {
        SingleInstanceOutcome::Primary(g) => g,
        SingleInstanceOutcome::AlreadyRunning => return,
    };

    let mut guard_slot = Some(guard);

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![
            file_binding::desktop_binding_preference,
            file_binding::desktop_binding_upload,
            file_binding::desktop_binding_action,
            invoice_folder::desktop_invoice_bind,
            invoice_folder::desktop_invoice_pause,
            invoice_folder::desktop_invoice_status,
            invoice_folder::desktop_invoice_ledger,
            invoice_folder::desktop_invoice_take_notification,
            assist::desktop_assist_status,
            assist::desktop_assist_confirm_invite,
            assist::desktop_assist_end_session,
            desktop_get_app_info,
            desktop_get_server_info,
            desktop_open_server_settings,
            desktop_bind_device,
            desktop_set_login_state,
            desktop_frontend_ready,
            desktop_request_resume_ticket,
            desktop_clear_device_credential,
            desktop_get_autostart,
            desktop_set_autostart,
            desktop_save_file,
            desktop_save_new_file,
            desktop_save_beside_original,
            desktop_print_window,
            desktop_list_printers,
            desktop_print_pdf,
            desktop_open_url,
            desktop_notify,
            desktop_check_update,
            publication::desktop_release_pick,
            publication::desktop_release_publish,
            publication::settings_import_release_key,
            desktop_install_update,
            desktop_update_ack,
            desktop_set_busy_guard,
            desktop_report_route,
            settings_get_state,
            settings_preview_cert,
            settings_save_server,
            settings_reset_default,
        ])
        .setup(move |app| {
            let local_data_dir = app
                .path()
                .app_local_data_dir()
                .unwrap_or_else(|_| PathBuf::from("."));
            let stored = load_stored_config(&local_data_dir);
            let effective = resolve_effective_config(&stored);

            // 开机自启时若已配置服务器，则静默驻留托盘（未登录时绝不主动访问企业数据）
            let start_hidden = autostart::is_autostart_launch() && effective.is_some();

            let taken_guard = guard_slot.take();
            if let Some(ref g) = taken_guard {
                g.spawn_activation_listener(app.handle().clone());
            }

            let lifecycle_ctrl = LifecycleController::default();
            if start_hidden {
                lifecycle_ctrl.mark_initial_phase(LifecyclePhase::Destroyed);
            }

            app.manage(AppState {
                local_data_dir: local_data_dir.clone(),
                effective: RwLock::new(effective.clone()),
                lifecycle: lifecycle_ctrl,
                explicit_quit: AtomicBool::new(false),
                _single_instance: Mutex::new(taken_guard),
                #[cfg(windows)]
                startup: Mutex::new(None),
                update_check: Mutex::new(()),
                last_update_prompt: Mutex::new(None),
            });

            app.manage(update_gate::Gate::default());
            app.manage(publication::Selection::default());
            app.manage(file_binding::BindingRuntime::default());
            app.manage(invoice_folder::Runtime::default());
            app.manage(assist::AssistRuntime::default());
            invoice_folder::start(app.handle().clone());
            assist::start(app.handle().clone());
            tray::setup_tray(app.handle())?;
            if !cfg!(feature = "enterprise-install") {
                start_automatic_update_checks(app.handle().clone());
            }
            // 开机静默自启时不预创建 WebView2 主窗口（零渲染进程内存），待用户点击托盘时按需创建
            if !start_hidden {
                create_or_recreate_main_window(
                    app.handle(),
                    &local_data_dir,
                    effective,
                    false,
                    None,
                )?;
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("启动商衡SI桌面客户端失败")
        .run(|app, event| match event {
            tauri::RunEvent::ExitRequested { code: None, api, .. } => {
                // 二级释放最后一个 WebView 后，托盘收件和原生员工窗仍须工作。
                let state = app.state::<AppState>();
                if state.lifecycle.phase() == LifecyclePhase::Destroyed
                    && !state.explicit_quit.load(Ordering::Acquire)
                {
                    api.prevent_exit();
                }
            }
            tauri::RunEvent::Exit => {
                app.state::<AppState>().explicit_quit.store(true, Ordering::Release);
                app.state::<assist::AssistRuntime>().stop_all(None, "client_exit");
            }
            _ => {}
        });
}
