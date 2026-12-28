//! 商衡桌面端局域网远程协助子系统（SI-02C）。
//!
//! 职责边界：
//! - 托盘后台长轮询 `POST /api/v1/assist/presence`（建议 20 秒、不顺延登录），主窗口隐藏或销毁时仍可收件；
//! - 员工确认弹窗与持续状态条全部走 Windows 原生界面（`native_ui.rs`），不交给 WebView；
//! - 仅在员工本机同意且商衡核准后，按 `desktop/assist/protocol.json` 启动受管 CrossDesk 子进程；
//! - 5 秒续期、15 秒失联断开、5 分钟空闲提醒 + 30 秒超时结束、30 分钟硬上限；
//! - 退出、注销、切服、锁屏/UAC 安全桌面、换屏立即停止采集与输入并释放子进程；
//! - 未构建受管组件时如实上报 `component_ready=false`，不影响主站其余任何功能。

pub mod component;
pub mod native_ui;

use crate::assist::component::{
    check_availability, resolve_assist_resource_dir, AgentCommand, AgentEvent,
    ComponentAvailability, ManagedAgentProcess,
};
use crate::assist::native_ui::{
    enumerate_displays, is_screen_locked_or_secure_desktop, local_idle_seconds,
    show_employee_confirm_dialog, show_idle_confirm_dialog, InvitePromptData, PromptDecision,
    StatusBarAction, StatusBarHandle, StatusBarSnapshot,
};
use crate::config::EffectiveConfig;
use crate::cred;
use crate::session::{self, AssistEndpoint, APP_VERSION};
use crate::AppState;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Emitter, Manager};

pub const HEARTBEAT_INTERVAL_SECS: u64 = 5;
pub const HEARTBEAT_LOSS_TIMEOUT_SECS: u64 = 15;
pub const IDLE_REMIND_SECS: u64 = 300;
pub const IDLE_CONFIRM_SECS: u32 = 30;
pub const PRESENCE_WAIT_SECS: u64 = 20;

/// 生成本进程唯一实例标识（不落盘、不含用户信息，重启或新进程自动变化以失效旧授权）。
fn generate_instance_id() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let pid = std::process::id();
    let mut h = Sha256::new();
    h.update(nanos.to_le_bytes());
    h.update(pid.to_le_bytes());
    format!("si-win-{}", &hex::encode(h.finalize())[..24])
}

pub fn reason_category_label(cat: &str) -> &'static str {
    match cat {
        "print_issue" => "打印排查",
        "invoice_issue" => "发票与排版排查",
        "cad_issue" => "CAD 看图与出图排查",
        "login_issue" => "登录与证书排查",
        "client_config" => "客户端配置排查",
        _ => "其他协助",
    }
}

#[derive(Debug, Clone, Deserialize)]
struct PendingInviteIn {
    session_id: String,
    admin_display_name: String,
    admin_device_name: String,
    admin_ip: Option<String>,
    requested_mode: String,
    reason_category: String,
    reason_note: Option<String>,
    #[allow(dead_code)]
    invite_expires_at: String,
    max_duration_seconds: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ActiveSessionSummary {
    pub session_id: String,
    pub role: String,
    pub status: String,
    pub peer_display_name: String,
    pub peer_device_name: String,
    pub peer_ip: Option<String>,
    pub requested_mode: String,
    pub granted_mode: Option<String>,
    pub screen_id: Option<String>,
    pub screen_label: Option<String>,
    pub remaining_seconds: Option<i64>,
}

#[derive(Debug, Clone, Deserialize)]
struct ActiveSessionBriefIn {
    session_id: String,
    role: String,
    status: String,
    peer_display_name: String,
    peer_device_name: String,
    peer_ip: Option<String>,
    requested_mode: String,
    granted_mode: Option<String>,
    screen_id: Option<String>,
    screen_label: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
struct EndedEventIn {
    session_id: String,
    #[allow(dead_code)]
    role: String,
    end_reason: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
struct PresenceResp {
    pending_invite: Option<PendingInviteIn>,
    active_session: Option<ActiveSessionBriefIn>,
    #[serde(default)]
    recent_ended: Vec<EndedEventIn>,
}

#[derive(Debug, Clone, Deserialize)]
struct DeviceConfirmResp {
    confirm_token: String,
    expires_at: String,
}

#[derive(Debug, Clone, Deserialize)]
struct HeartbeatResp {
    status: String,
    granted_mode: Option<String>,
    remaining_seconds: i64,
    should_stop: bool,
    end_reason: Option<String>,
}

/// 暴露给管理端 WebView 的最小状态摘要（绝不含设备令牌或邀请密文）。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DesktopAssistStatus {
    pub supported: bool,
    pub component_ready: bool,
    pub component_version: Option<String>,
    pub unavailable_reason: Option<String>,
    pub active_session: Option<ActiveSessionSummary>,
    pub last_ended_reason: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AdminConfirmResult {
    pub confirm_token: String,
    pub expires_at: String,
}

struct RunningSession {
    session_id: String,
    #[allow(dead_code)]
    role: String,
    granted_mode: String,
    #[allow(dead_code)]
    screen_id: String,
    screen_label: String,
    peer_display_name: String,
    stop_flag: Arc<AtomicBool>,
    #[allow(dead_code)]
    downgrade_requested: Arc<AtomicBool>,
    status_bar: Option<StatusBarHandle>,
    agent: Option<Arc<ManagedAgentProcess>>,
}

struct Inner {
    instance_id: String,
    availability: ComponentAvailability,
    prompt_session_id: Option<String>,
    prompt_cancel: Option<Arc<AtomicBool>>,
    active_summary: Option<ActiveSessionSummary>,
    last_ended_reason: Option<String>,
    running: Option<RunningSession>,
}

/// 全局托管在 Tauri State 中的远程协助运行时。
pub struct AssistRuntime {
    inner: Mutex<Inner>,
    wake: Condvar,
}

impl Default for AssistRuntime {
    fn default() -> Self {
        Self {
            inner: Mutex::new(Inner {
                instance_id: generate_instance_id(),
                availability: ComponentAvailability::unavailable(None, "正在检测协助组件状态"),
                prompt_session_id: None,
                prompt_cancel: None,
                active_summary: None,
                last_ended_reason: None,
                running: None,
            }),
            wake: Condvar::new(),
        }
    }
}

impl AssistRuntime {
    pub fn instance_id(&self) -> String {
        self.inner
            .lock()
            .map(|g| g.instance_id.clone())
            .unwrap_or_default()
    }

    pub fn refresh_availability(&self, resource_dir: Option<&std::path::Path>) -> ComponentAvailability {
        let assist_dir = resolve_assist_resource_dir(resource_dir);
        let avail = check_availability(assist_dir.as_deref());
        if let Ok(mut g) = self.inner.lock() {
            g.availability = avail.clone();
        }
        avail
    }

    pub fn status_snapshot(&self) -> DesktopAssistStatus {
        let Ok(g) = self.inner.lock() else {
            return DesktopAssistStatus {
                supported: true,
                component_ready: false,
                component_version: None,
                unavailable_reason: Some("无法读取协助状态".into()),
                active_session: None,
                last_ended_reason: None,
            };
        };
        DesktopAssistStatus {
            supported: true,
            component_ready: g.availability.available,
            component_version: g.availability.component_version.clone(),
            unavailable_reason: g.availability.reason.clone(),
            active_session: g.active_summary.clone(),
            last_ended_reason: g.last_ended_reason.clone(),
        }
    }

    /// 退出、注销、切换服务器或进程关闭时立即停止全部弹窗、状态条与受管子进程。
    pub fn stop_all(&self, cfg: Option<&EffectiveConfig>, reason: &str) {
        let (session_to_end, agent, status_bar, instance_id) = {
            let Ok(mut g) = self.inner.lock() else {
                return;
            };
            if let Some(flag) = g.prompt_cancel.take() {
                flag.store(true, Ordering::SeqCst);
            }
            g.prompt_session_id = None;
            g.active_summary = None;
            let iid = g.instance_id.clone();
            if let Some(mut run) = g.running.take() {
                run.stop_flag.store(true, Ordering::SeqCst);
                (
                    Some(run.session_id),
                    run.agent.take(),
                    run.status_bar.take(),
                    iid,
                )
            } else {
                (None, None, None, iid)
            }
        };

        if let Some(a) = agent {
            a.stop(reason);
        }
        if let Some(bar) = status_bar {
            bar.close();
        }
        if let (Some(sid), Some(c)) = (session_to_end, cfg) {
            let _ = send_end_with_device_token(c, &sid, reason, &instance_id);
        }
        self.wake.notify_all();
    }

    pub fn notify_wake(&self) {
        self.wake.notify_all();
    }
}

/// 启动托盘常驻后台报到与收件线程（不依赖 WebView 存在）。
pub fn start(app: AppHandle) {
    let resource_dir = app.path().resource_dir().ok();
    app.state::<AssistRuntime>()
        .refresh_availability(resource_dir.as_deref());

    std::thread::spawn(move || {
        presence_loop(app);
    });
}

fn emit_state_changed(app: &AppHandle) {
    let snapshot = app.state::<AssistRuntime>().status_snapshot();
    if let Some(main) = app.get_webview_window("main") {
        let _ = main.emit_to("main", "desktop:assist-state", &snapshot);
    }
}

fn current_cfg_and_token(app: &AppHandle) -> Option<(EffectiveConfig, String)> {
    let state = app.state::<AppState>();
    let cfg = state.effective.read().ok()?.clone()?;
    let token = cred::load_device_token(&cfg.origin).ok()??;
    Some((cfg, token))
}

fn send_end_with_device_token(
    cfg: &EffectiveConfig,
    session_id: &str,
    reason: &str,
    instance_id: &str,
) -> Result<(), String> {
    let Some(token) = cred::load_device_token(&cfg.origin)? else {
        return Ok(());
    };
    let payload = serde_json::json!({
        "reason": reason,
        "instance_id": instance_id,
    });
    let _ = session::assist_request(
        cfg,
        &token,
        AssistEndpoint::End(session_id),
        Some(payload.to_string().as_bytes()),
    )?;
    Ok(())
}

fn presence_loop(app: AppHandle) {
    loop {
        if app.state::<AppState>().explicit_quit.load(Ordering::Acquire) {
            let cfg = app
                .state::<AppState>()
                .effective
                .read()
                .ok()
                .and_then(|g| g.clone());
            app.state::<AssistRuntime>()
                .stop_all(cfg.as_ref(), "client_exit");
            return;
        }

        let Some((cfg, token)) = current_cfg_and_token(&app) else {
            // 未登录或未绑定设备时保持待机零网络请求
            std::thread::sleep(Duration::from_secs(3));
            continue;
        };

        let locked = is_screen_locked_or_secure_desktop();
        let (instance_id, component_ready, component_version, busy) = {
            let rt = app.state::<AssistRuntime>();
            let Ok(g) = rt.inner.lock() else {
                std::thread::sleep(Duration::from_secs(2));
                continue;
            };
            (
                g.instance_id.clone(),
                g.availability.available,
                g.availability.component_version.clone(),
                g.running.is_some() || g.prompt_session_id.is_some(),
            )
        };

        // 锁屏/UAC 安全桌面期间若有运行中会话，立即停机
        if locked {
            let has_running = app
                .state::<AssistRuntime>()
                .inner
                .lock()
                .is_ok_and(|g| g.running.is_some());
            if has_running {
                app.state::<AssistRuntime>()
                    .stop_all(Some(&cfg), "screen_locked");
                emit_state_changed(&app);
            }
        }

        let wait_seconds = if busy { 5 } else { PRESENCE_WAIT_SECS };
        let body = serde_json::json!({
            "instance_id": instance_id,
            "client_version": APP_VERSION,
            "component_version": component_version,
            "component_ready": component_ready,
            "screen_locked": locked,
            "busy": busy,
            "wait_seconds": wait_seconds,
        });

        match session::assist_request(
            &cfg,
            &token,
            AssistEndpoint::Presence,
            Some(body.to_string().as_bytes()),
        ) {
            Ok((200, bytes)) => {
                if let Ok(resp) = serde_json::from_slice::<PresenceResp>(&bytes) {
                    handle_presence_response(&app, &cfg, &token, resp);
                }
            }
            Ok((401, _)) => {
                // 设备令牌失效时停止当前会话并等待重新登录
                app.state::<AssistRuntime>().stop_all(None, "client_exit");
                emit_state_changed(&app);
                std::thread::sleep(Duration::from_secs(5));
            }
            _ => {
                std::thread::sleep(Duration::from_secs(5));
            }
        }
    }
}

fn handle_presence_response(
    app: &AppHandle,
    cfg: &EffectiveConfig,
    token: &str,
    resp: PresenceResp,
) {
    let rt = app.state::<AssistRuntime>();
    let mut changed = false;

    // 1. 同步最近结束事件（取消仍在展示的弹窗）
    if let Some(ended) = resp.recent_ended.first() {
        if let Ok(mut g) = rt.inner.lock() {
            if g.prompt_session_id.as_deref() == Some(ended.session_id.as_str()) {
                if let Some(flag) = g.prompt_cancel.take() {
                    flag.store(true, Ordering::SeqCst);
                }
                g.prompt_session_id = None;
            }
            if g.last_ended_reason != ended.end_reason {
                g.last_ended_reason = ended.end_reason.clone();
                changed = true;
            }
        }
    }

    // 2. 同步活跃会话摘要
    let next_summary = resp.active_session.as_ref().map(|a| ActiveSessionSummary {
        session_id: a.session_id.clone(),
        role: a.role.clone(),
        status: a.status.clone(),
        peer_display_name: a.peer_display_name.clone(),
        peer_device_name: a.peer_device_name.clone(),
        peer_ip: a.peer_ip.clone(),
        requested_mode: a.requested_mode.clone(),
        granted_mode: a.granted_mode.clone(),
        screen_id: a.screen_id.clone(),
        screen_label: a.screen_label.clone(),
        remaining_seconds: None,
    });
    if let Ok(mut g) = rt.inner.lock() {
        let prev_id = g.active_summary.as_ref().map(|s| (&s.session_id, &s.status, &s.granted_mode));
        let next_id = next_summary.as_ref().map(|s| (&s.session_id, &s.status, &s.granted_mode));
        if prev_id != next_id {
            g.active_summary = next_summary;
            changed = true;
        }
    }

    // 3. 若服务器不再有活跃会话，但本地仍有运行中的会话，立即停机
    if resp.active_session.is_none() {
        let has_running = rt.inner.lock().is_ok_and(|g| g.running.is_some());
        if has_running {
            rt.stop_all(None, "admin_ended");
            changed = true;
        }
    } else if let Some(active) = resp.active_session.as_ref() {
        // 已同意或进行中且本地尚未启动会话控制器时启动
        if matches!(active.status.as_str(), "accepted" | "active") {
            let need_start = rt
                .inner
                .lock()
                .is_ok_and(|g| g.running.as_ref().map(|r| r.session_id.as_str()) != Some(active.session_id.as_str()));
            if need_start {
                start_session_worker(app.clone(), cfg.clone(), token.to_string(), active.clone());
                changed = true;
            }
        }
    }

    // 4. 收到新的待决定邀请 -> 独立线程弹出 Windows 原生确认窗（绝不交给 WebView）
    if let Some(invite) = resp.pending_invite {
        let should_spawn = {
            let Ok(mut g) = rt.inner.lock() else {
                return;
            };
            if g.prompt_session_id.is_none() && g.running.is_none() && g.availability.available {
                let cancel = Arc::new(AtomicBool::new(false));
                g.prompt_session_id = Some(invite.session_id.clone());
                g.prompt_cancel = Some(cancel.clone());
                Some(cancel)
            } else {
                None
            }
        };
        if let Some(cancel_flag) = should_spawn {
            let app_c = app.clone();
            let cfg_c = cfg.clone();
            let token_c = token.to_string();
            std::thread::spawn(move || {
                run_invite_prompt_flow(app_c, cfg_c, token_c, invite, cancel_flag);
            });
        }
    }

    if changed {
        emit_state_changed(app);
    }
}

fn run_invite_prompt_flow(
    app: AppHandle,
    cfg: EffectiveConfig,
    token: String,
    invite: PendingInviteIn,
    cancel_flag: Arc<AtomicBool>,
) {
    let displays = enumerate_displays();
    let prompt_data = InvitePromptData {
        session_id: invite.session_id.clone(),
        admin_display_name: invite.admin_display_name.clone(),
        admin_device_name: invite.admin_device_name.clone(),
        admin_ip: invite.admin_ip.clone(),
        requested_mode: invite.requested_mode.clone(),
        reason_label: reason_category_label(&invite.reason_category).to_string(),
        reason_note: invite.reason_note.clone(),
        remaining_seconds: 60,
        max_minutes: ((invite.max_duration_seconds.max(60)) / 60) as u32,
        displays,
    };

    let decision = show_employee_confirm_dialog(prompt_data, cancel_flag);
    let instance_id = app.state::<AssistRuntime>().instance_id();

    if let Ok(mut g) = app.state::<AssistRuntime>().inner.lock() {
        g.prompt_session_id = None;
        g.prompt_cancel = None;
    }

    match decision {
        PromptDecision::Accept {
            granted_mode,
            screen_id,
            screen_label,
        } => {
            let payload = serde_json::json!({
                "decision": granted_mode,
                "instance_id": instance_id,
                "screen_id": screen_id,
                "screen_label": screen_label,
            });
            let _ = session::assist_request(
                &cfg,
                &token,
                AssistEndpoint::Decision(&invite.session_id),
                Some(payload.to_string().as_bytes()),
            );
        }
        PromptDecision::Reject | PromptDecision::Timeout => {
            let payload = serde_json::json!({
                "decision": "reject",
                "instance_id": instance_id,
            });
            let _ = session::assist_request(
                &cfg,
                &token,
                AssistEndpoint::Decision(&invite.session_id),
                Some(payload.to_string().as_bytes()),
            );
        }
        PromptDecision::CancelledExternally => {}
    }

    app.state::<AssistRuntime>().notify_wake();
    emit_state_changed(&app);
}

fn start_session_worker(
    app: AppHandle,
    cfg: EffectiveConfig,
    token: String,
    brief: ActiveSessionBriefIn,
) {
    let rt = app.state::<AssistRuntime>();
    let stop_flag = Arc::new(AtomicBool::new(false));
    let downgrade_requested = Arc::new(AtomicBool::new(false));
    let granted_mode = brief
        .granted_mode
        .clone()
        .unwrap_or_else(|| "view_only".into());
    let screen_id = brief
        .screen_id
        .clone()
        .unwrap_or_else(|| "display-1".into());
    let screen_label = brief
        .screen_label
        .clone()
        .unwrap_or_else(|| "主显示器".into());

    // 员工端必须先展示顶置原生状态条，再允许采集和输入
    let status_bar = if brief.role == "target" {
        let stop_cb = stop_flag.clone();
        let down_cb = downgrade_requested.clone();
        let app_cb = app.clone();
        Some(StatusBarHandle::show(
            StatusBarSnapshot {
                admin_display_name: brief.peer_display_name.clone(),
                granted_mode: granted_mode.clone(),
                screen_label: screen_label.clone(),
                remaining_seconds: 1800,
            },
            move |action| match action {
                StatusBarAction::DowngradeToViewOnly => {
                    down_cb.store(true, Ordering::SeqCst);
                    // 本机立即截断键鼠控制（先于网络通知）
                    if let Ok(g) = app_cb.state::<AssistRuntime>().inner.lock() {
                        if let Some(run) = g.running.as_ref() {
                            if let Some(agent) = run.agent.as_ref() {
                                let _ = agent.send(&AgentCommand::DowngradeMode {
                                    session_id: run.session_id.clone(),
                                    granted_mode: "view_only".into(),
                                });
                            }
                        }
                    }
                }
                StatusBarAction::EndSession => {
                    stop_cb.store(true, Ordering::SeqCst);
                }
            },
        ))
    } else {
        None
    };

    // 若受管组件已构建就绪，按 protocol.json 启动子进程
    let agent = {
        let avail = rt.inner.lock().ok().map(|g| g.availability.clone());
        match avail {
            Some(a) if a.available => {
                if let (Some(exe), Some(cfg_path)) = (a.entrypoint, a.config_path) {
                    let stop_ev = stop_flag.clone();
                    let down_ev = downgrade_requested.clone();
                    ManagedAgentProcess::spawn(&exe, &cfg_path, brief.session_id.clone(), move |ev| {
                        match ev {
                            AgentEvent::UacOrLocked { .. }
                            | AgentEvent::ScreenChanged { .. }
                            | AgentEvent::Stopped { .. } => {
                                stop_ev.store(true, Ordering::SeqCst);
                            }
                            AgentEvent::Error { fatal: true, .. } => {
                                stop_ev.store(true, Ordering::SeqCst);
                            }
                            AgentEvent::CaptureDegraded {
                                downgraded_to_view_only: true,
                                ..
                            } => {
                                down_ev.store(true, Ordering::SeqCst);
                            }
                            _ => {}
                        }
                    })
                    .ok()
                    .map(Arc::new)
                } else {
                    None
                }
            }
            _ => None,
        }
    };

    let run = RunningSession {
        session_id: brief.session_id.clone(),
        role: brief.role.clone(),
        granted_mode: granted_mode.clone(),
        screen_id: screen_id.clone(),
        screen_label: screen_label.clone(),
        peer_display_name: brief.peer_display_name.clone(),
        stop_flag: stop_flag.clone(),
        downgrade_requested: downgrade_requested.clone(),
        status_bar,
        agent,
    };

    if let Ok(mut g) = rt.inner.lock() {
        g.running = Some(run);
    }

    // 5 秒续期 + 15 秒失联保护 + 5 分钟空闲提醒线程
    std::thread::spawn(move || {
        session_heartbeat_loop(app, cfg, token, brief.session_id, brief.role, stop_flag, downgrade_requested);
    });
}

fn session_heartbeat_loop(
    app: AppHandle,
    cfg: EffectiveConfig,
    token: String,
    session_id: String,
    role: String,
    stop_flag: Arc<AtomicBool>,
    downgrade_requested: Arc<AtomicBool>,
) {
    let mut last_ok = Instant::now();
    let mut idle_prompted = false;
    let mut stop_reason = if role == "target" {
        "target_ended"
    } else {
        "admin_ended"
    };

    while !stop_flag.load(Ordering::SeqCst) {
        if app.state::<AppState>().explicit_quit.load(Ordering::Acquire) {
            stop_reason = "client_exit";
            break;
        }
        if is_screen_locked_or_secure_desktop() {
            stop_reason = "screen_locked";
            break;
        }

        // 5 分钟空闲提醒（仅在协助中提醒一次，30 秒无确认即结束）
        if role == "target" && !idle_prompted && local_idle_seconds() >= IDLE_REMIND_SECS {
            idle_prompted = true;
            let keep = show_idle_confirm_dialog(stop_flag.clone(), IDLE_CONFIRM_SECS);
            if !keep {
                stop_reason = "idle_timeout";
                break;
            }
        }

        let instance_id = app.state::<AssistRuntime>().instance_id();
        let downgrade = downgrade_requested.swap(false, Ordering::SeqCst);
        let payload = serde_json::json!({
            "instance_id": instance_id,
            "state": "connected",
            "downgrade_to_view_only": downgrade,
            "screen_locked": false,
        });

        match session::assist_request(
            &cfg,
            &token,
            AssistEndpoint::Heartbeat(&session_id),
            Some(payload.to_string().as_bytes()),
        ) {
            Ok((200, bytes)) => {
                if let Ok(hb) = serde_json::from_slice::<HeartbeatResp>(&bytes) {
                    last_ok = Instant::now();
                    let mode = hb.granted_mode.unwrap_or_else(|| "view_only".into());
                    let rt = app.state::<AssistRuntime>();
                    if let Ok(mut g) = rt.inner.lock() {
                        if let Some(summary) = g.active_summary.as_mut() {
                            summary.status = hb.status.clone();
                            summary.granted_mode = Some(mode.clone());
                            summary.remaining_seconds = Some(hb.remaining_seconds);
                        }
                        if let Some(run) = g.running.as_mut() {
                            run.granted_mode = mode.clone();
                            if let Some(bar) = run.status_bar.as_ref() {
                                bar.update(StatusBarSnapshot {
                                    admin_display_name: run.peer_display_name.clone(),
                                    granted_mode: mode.clone(),
                                    screen_label: run.screen_label.clone(),
                                    remaining_seconds: hb.remaining_seconds,
                                });
                            }
                            if let Some(agent) = run.agent.as_ref() {
                                let _ = agent.send(&AgentCommand::SyncLease {
                                    session_id: session_id.clone(),
                                    granted_mode: mode,
                                    remaining_seconds: hb.remaining_seconds,
                                    should_stop: hb.should_stop,
                                    end_reason: hb.end_reason.clone(),
                                });
                            }
                        }
                    }
                    emit_state_changed(&app);
                    if hb.should_stop || hb.status == "ended" {
                        break;
                    }
                }
            }
            _ => {
                if last_ok.elapsed() >= Duration::from_secs(HEARTBEAT_LOSS_TIMEOUT_SECS) {
                    stop_reason = "connect_failed";
                    break;
                }
            }
        }

        for _ in 0..HEARTBEAT_INTERVAL_SECS {
            if stop_flag.load(Ordering::SeqCst) {
                break;
            }
            std::thread::sleep(Duration::from_secs(1));
        }
    }

    app.state::<AssistRuntime>()
        .stop_all(Some(&cfg), stop_reason);
    emit_state_changed(&app);
}

// ---- 供管理端 WebView 调用的最小类型化 Tauri 命令（绝不向 WebView 暴露员工决定入口或设备令牌） ----

#[tauri::command]
pub fn desktop_assist_status(app: AppHandle) -> DesktopAssistStatus {
    app.state::<AssistRuntime>().status_snapshot()
}

#[tauri::command]
pub async fn desktop_assist_confirm_invite(
    app: AppHandle,
    target_device_session_id: String,
    requested_mode: String,
    reason_category: String,
) -> Result<AdminConfirmResult, String> {
    if !matches!(requested_mode.as_str(), "view_only" | "control") {
        return Err("协助权限模式无效".into());
    }
    let Some((cfg, token)) = current_cfg_and_token(&app) else {
        return Err("当前桌面端未完成设备绑定，无法发起远程协助".into());
    };
    let instance_id = app.state::<AssistRuntime>().instance_id();
    tauri::async_runtime::spawn_blocking(move || {
        let payload = serde_json::json!({
            "instance_id": instance_id,
            "target_device_session_id": target_device_session_id,
            "requested_mode": requested_mode,
            "reason_category": reason_category,
        });
        let (status, bytes) = session::assist_request(
            &cfg,
            &token,
            AssistEndpoint::DeviceConfirm,
            Some(payload.to_string().as_bytes()),
        )?;
        if status != 200 {
            let msg = serde_json::from_slice::<serde_json::Value>(&bytes)
                .ok()
                .and_then(|v| v.get("message").and_then(|m| m.as_str()).map(String::from))
                .unwrap_or_else(|| format!("本机原生确认失败（HTTP {status}）"));
            return Err(msg);
        }
        let parsed: DeviceConfirmResp =
            serde_json::from_slice(&bytes).map_err(|_| "解析原生确认令牌失败".to_string())?;
        Ok(AdminConfirmResult {
            confirm_token: parsed.confirm_token,
            expires_at: parsed.expires_at,
        })
    })
    .await
    .map_err(|_| "原生确认任务异常".to_string())?
}

#[tauri::command]
pub async fn desktop_assist_end_session(
    app: AppHandle,
    session_id: String,
    reason: Option<String>,
) -> Result<(), String> {
    let end_reason = reason.unwrap_or_else(|| "admin_ended".into());
    let cfg = app
        .state::<AppState>()
        .effective
        .read()
        .ok()
        .and_then(|g| g.clone());
    let instance_id = app.state::<AssistRuntime>().instance_id();
    app.state::<AssistRuntime>().stop_all(None, &end_reason);
    if let Some(c) = cfg {
        let _ = tauri::async_runtime::spawn_blocking(move || {
            send_end_with_device_token(&c, &session_id, &end_reason, &instance_id)
        })
        .await;
    }
    emit_state_changed(&app);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_runtime_reports_supported_and_not_ready_before_probe() {
        let rt = AssistRuntime::default();
        let snap = rt.status_snapshot();
        assert!(snap.supported);
        assert!(!snap.component_ready);
        assert!(snap.active_session.is_none());
        assert!(rt.instance_id().starts_with("si-win-"));
    }

    #[test]
    fn reason_category_labels_cover_all_si02a_categories() {
        for (k, expected) in [
            ("print_issue", "打印排查"),
            ("invoice_issue", "发票与排版排查"),
            ("cad_issue", "CAD 看图与出图排查"),
            ("login_issue", "登录与证书排查"),
            ("client_config", "客户端配置排查"),
            ("other", "其他协助"),
        ] {
            assert_eq!(reason_category_label(k), expected);
        }
    }

    #[test]
    fn enterprise_feature_disables_app_updates_flag() {
        let info = crate::desktop_get_app_info();
        assert_eq!(info.updates_disabled, cfg!(feature = "enterprise-install"));
    }
}
