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
    check_availability, resolve_assist_resource_dir, AgentCommand, AgentEvent, AgentRuntimeConfig,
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
use std::path::Path;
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
    #[serde(default)]
    connect_expires_at: Option<String>,
    #[serde(default)]
    max_expires_at: Option<String>,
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

fn now_unix_secs() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs() as i64
}

/// 将公历年月日转换为距 1970-01-01 的天数（Howard Hinnant 算法）。
fn days_from_civil(year: i64, month: u32, day: u32) -> i64 {
    let y = year - if month <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = (y - era * 400) as u64;
    let m = month as u64;
    let d = day as u64;
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe as i64 - 719_468
}

/// 轻量解析后端返回的 RFC3339/ISO8601 时间戳为 Unix 秒。
pub(crate) fn parse_rfc3339_unix(input: &str) -> Option<i64> {
    let s = input.trim();
    if s.len() < 19 {
        return None;
    }
    let bytes = s.as_bytes();
    if bytes[4] != b'-' || bytes[7] != b'-' || (bytes[10] != b'T' && bytes[10] != b' ') || bytes[13] != b':' || bytes[16] != b':' {
        return None;
    }
    let year: i64 = s[0..4].parse().ok()?;
    let month: u32 = s[5..7].parse().ok()?;
    let day: u32 = s[8..10].parse().ok()?;
    let hour: i64 = s[11..13].parse().ok()?;
    let min: i64 = s[14..16].parse().ok()?;
    let sec: i64 = s[17..19].parse().ok()?;
    if !(1..=12).contains(&month) || !(1..=31).contains(&day) || hour > 23 || min > 59 || sec > 60 {
        return None;
    }

    let mut rest = &s[19..];
    if let Some(after_dot) = rest.strip_prefix('.') {
        let digits = after_dot.bytes().take_while(|b| b.is_ascii_digit()).count();
        rest = &after_dot[digits..];
    }

    let offset_secs: i64 = if rest.is_empty() || rest == "Z" || rest == "z" {
        0
    } else if (rest.starts_with('+') || rest.starts_with('-')) && rest.len() == 6 && rest.as_bytes()[3] == b':' {
        let sign = if rest.starts_with('+') { 1 } else { -1 };
        let oh: i64 = rest[1..3].parse().ok()?;
        let om: i64 = rest[4..6].parse().ok()?;
        sign * (oh * 3600 + om * 60)
    } else {
        return None;
    };

    let days = days_from_civil(year, month, day);
    Some(days * 86_400 + hour * 3_600 + min * 60 + sec - offset_secs)
}

/// 仅查询本机路由表获取内网出口 IPv4（UDP connect 不发送任何网络数据包）。
fn detect_local_expected_ip(peer_ip: Option<&str>) -> String {
    let target = peer_ip
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|ip| format!("{ip}:9"))
        .unwrap_or_else(|| "10.255.255.255:9".to_string());
    if let Ok(sock) = std::net::UdpSocket::bind("0.0.0.0:0") {
        if sock.connect(&target).is_ok() {
            if let Ok(addr) = sock.local_addr() {
                return addr.ip().to_string();
            }
        }
    }
    String::new()
}

/// 生成仅驻留进程内存的一次性邀请上下文（仅经 stdin 下发，绝不落盘或写入命令行/环境变量/日志）。
fn build_once_invite_context(
    session_id: &str,
    instance_id: &str,
    role: &str,
    granted_mode: &str,
    issued_at_unix: i64,
) -> serde_json::Value {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let mut h = Sha256::new();
    h.update(session_id.as_bytes());
    h.update(instance_id.as_bytes());
    h.update(role.as_bytes());
    h.update(nanos.to_le_bytes());
    h.update(std::process::id().to_le_bytes());
    let nonce = hex::encode(h.finalize());
    serde_json::json!({
        "session_id": session_id,
        "instance_id": instance_id,
        "role": role,
        "granted_mode": granted_mode,
        "issued_at_unix": issued_at_unix,
        "nonce": nonce,
    })
}

/// 按 `desktop/assist/protocol.json` 构造完整的 `start_session` 指令。
#[allow(clippy::too_many_arguments)]
pub(crate) fn build_start_session_command(
    session_id: &str,
    role: &str,
    granted_mode: &str,
    screen_id: &str,
    instance_id: &str,
    local_expected_ip: String,
    peer_expected_ip: String,
    connect_expires_at: Option<&str>,
    max_expires_at: Option<&str>,
    runtime_cfg: &AgentRuntimeConfig,
    config_path: &Path,
) -> AgentCommand {
    let now = now_unix_secs();
    let connect_window = runtime_cfg.signaling.connect_window_seconds.max(1) as i64;
    let connect_deadline_unix = connect_expires_at
        .and_then(parse_rfc3339_unix)
        .unwrap_or(now + connect_window);
    let max_deadline_unix = max_expires_at
        .and_then(parse_rfc3339_unix)
        .unwrap_or(now + 1800);

    AgentCommand::StartSession {
        session_id: session_id.to_string(),
        role: role.to_string(),
        granted_mode: granted_mode.to_string(),
        screen_id: screen_id.to_string(),
        signaling_wss_url: runtime_cfg.signaling.wss_url.trim().to_string(),
        trusted_ca_pem_path: runtime_cfg.resolve_trusted_ca_pem_path(config_path),
        allowed_cidrs: runtime_cfg.network.allowed_cidrs.clone(),
        local_expected_ip,
        peer_expected_ip,
        connect_deadline_unix,
        max_deadline_unix,
        once_invite_context: build_once_invite_context(
            session_id,
            instance_id,
            role,
            granted_mode,
            now,
        ),
    }
}

/// 将受管组件上报的结束原因映射为 SI-02A `/end` 允许的枚举值。
fn map_agent_stop_reason(reason: &str) -> &'static str {
    match reason {
        "screen_locked" | "uac_secure_desktop" => "screen_locked",
        "admin_cancelled" => "admin_cancelled",
        "target_rejected" => "target_rejected",
        "admin_ended" => "admin_ended",
        "target_ended" => "target_ended",
        "idle_timeout" => "idle_timeout",
        "client_exit" | "shell_exiting" => "client_exit",
        _ => "connect_failed",
    }
}

/// 驱动心跳状态（`connecting` -> `connected`）与异常停机的受管组件事件协调器。
pub(crate) struct SessionAgentTracker {
    session_id: String,
    connected: AtomicBool,
    stop_flag: Arc<AtomicBool>,
    downgrade_requested: Arc<AtomicBool>,
    stop_reason: Mutex<Option<String>>,
}

impl SessionAgentTracker {
    pub(crate) fn new(
        session_id: String,
        stop_flag: Arc<AtomicBool>,
        downgrade_requested: Arc<AtomicBool>,
    ) -> Self {
        Self {
            session_id,
            connected: AtomicBool::new(false),
            stop_flag,
            downgrade_requested,
            stop_reason: Mutex::new(None),
        }
    }

    /// 收到 `AgentEvent::Connected` 前严格返回 `"connecting"`，收到后返回 `"connected"`。
    pub(crate) fn heartbeat_state(&self) -> &'static str {
        if self.connected.load(Ordering::SeqCst) {
            "connected"
        } else {
            "connecting"
        }
    }

    fn request_stop(&self, reason: &str) {
        if let Ok(mut slot) = self.stop_reason.lock() {
            if slot.is_none() {
                *slot = Some(reason.to_string());
            }
        }
        self.stop_flag.store(true, Ordering::SeqCst);
    }

    pub(crate) fn handle_event(&self, ev: AgentEvent) {
        let ev_sid = match &ev {
            AgentEvent::Connecting { session_id, .. }
            | AgentEvent::Connected { session_id, .. }
            | AgentEvent::ModeChanged { session_id, .. }
            | AgentEvent::CaptureDegraded { session_id, .. }
            | AgentEvent::UacOrLocked { session_id, .. }
            | AgentEvent::ScreenChanged { session_id, .. }
            | AgentEvent::Error { session_id, .. }
            | AgentEvent::Stopped { session_id, .. } => session_id.as_str(),
        };
        if ev_sid != self.session_id {
            return;
        }
        match ev {
            AgentEvent::Connecting { .. } => {
                // 明确保持 connecting，绝不提前推进为 connected
            }
            AgentEvent::Connected { .. } => {
                self.connected.store(true, Ordering::SeqCst);
            }
            AgentEvent::UacOrLocked { .. } => {
                self.request_stop("screen_locked");
            }
            AgentEvent::ScreenChanged { .. } => {
                self.request_stop("connect_failed");
            }
            AgentEvent::Stopped { reason, .. } => {
                self.request_stop(map_agent_stop_reason(&reason));
            }
            AgentEvent::Error { fatal: true, .. } => {
                self.request_stop("connect_failed");
            }
            AgentEvent::CaptureDegraded {
                downgraded_to_view_only: true,
                ..
            } => {
                self.downgrade_requested.store(true, Ordering::SeqCst);
            }
            _ => {}
        }
    }

    pub(crate) fn handle_unexpected_exit(&self, _exit_code: Option<i32>) {
        self.request_stop("connect_failed");
    }

    pub(crate) fn stop_reason(&self) -> Option<String> {
        self.stop_reason.lock().ok().and_then(|g| g.clone())
    }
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
    let tracker = Arc::new(SessionAgentTracker::new(
        brief.session_id.clone(),
        stop_flag.clone(),
        downgrade_requested.clone(),
    ));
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

    // 1. 员工端必须先展示顶置原生状态条，确认状态条已创建后再允许拉起受管组件与下发授权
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

    if brief.role == "target" && status_bar.is_none() {
        let instance_id = rt.instance_id();
        let _ = send_end_with_device_token(&cfg, &brief.session_id, "connect_failed", &instance_id);
        emit_state_changed(&app);
        return;
    }

    // 2. 校验受管组件离线配置、拉起受管子进程并严格经 stdin 下发 `start_session`
    let instance_id = rt.instance_id();
    let avail = rt.inner.lock().ok().map(|g| g.availability.clone());
    let agent_result: Result<Arc<ManagedAgentProcess>, String> = match avail {
        Some(a) if a.available => match (a.entrypoint, a.config_path) {
            (Some(exe), Some(cfg_path)) => AgentRuntimeConfig::load(&cfg_path).and_then(|runtime_cfg| {
                let ev_tracker = tracker.clone();
                let exit_tracker = tracker.clone();
                let proc = ManagedAgentProcess::spawn_with_exit(
                    &exe,
                    &cfg_path,
                    brief.session_id.clone(),
                    move |ev| ev_tracker.handle_event(ev),
                    move |code| exit_tracker.handle_unexpected_exit(code),
                )?;
                let start_cmd = build_start_session_command(
                    &brief.session_id,
                    &brief.role,
                    &granted_mode,
                    &screen_id,
                    &instance_id,
                    detect_local_expected_ip(brief.peer_ip.as_deref()),
                    brief.peer_ip.clone().unwrap_or_default(),
                    brief.connect_expires_at.as_deref(),
                    brief.max_expires_at.as_deref(),
                    &runtime_cfg,
                    &cfg_path,
                );
                if let Err(err) = proc.send(&start_cmd) {
                    proc.stop("connect_failed");
                    return Err(err);
                }
                Ok(Arc::new(proc))
            }),
            _ => Err("远程协助组件入口或离线配置缺失".into()),
        },
        _ => Err("远程协助受管组件尚未就绪".into()),
    };

    let agent = match agent_result {
        Ok(proc) => proc,
        Err(_) => {
            if let Some(bar) = status_bar {
                bar.close();
            }
            let sid = brief.session_id.clone();
            let cfg_c = cfg.clone();
            let app_c = app.clone();
            std::thread::spawn(move || {
                let _ = send_end_with_device_token(&cfg_c, &sid, "connect_failed", &instance_id);
                emit_state_changed(&app_c);
            });
            return;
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
        agent: Some(agent.clone()),
    };

    if let Ok(mut g) = rt.inner.lock() {
        g.running = Some(run);
    }

    // 5 秒续期 + 15 秒失联保护 + 5 分钟空闲提醒线程
    std::thread::spawn(move || {
        session_heartbeat_loop(
            app,
            cfg,
            token,
            brief.session_id,
            brief.role,
            stop_flag,
            downgrade_requested,
            tracker,
            agent,
        );
    });
}

#[allow(clippy::too_many_arguments)]
fn session_heartbeat_loop(
    app: AppHandle,
    cfg: EffectiveConfig,
    token: String,
    session_id: String,
    role: String,
    stop_flag: Arc<AtomicBool>,
    downgrade_requested: Arc<AtomicBool>,
    tracker: Arc<SessionAgentTracker>,
    agent: Arc<ManagedAgentProcess>,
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
        if agent.is_exited() {
            tracker.handle_unexpected_exit(None);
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
        let hb_state = tracker.heartbeat_state();
        let payload = serde_json::json!({
            "instance_id": instance_id,
            "state": hb_state,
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
                            if let Some(agent_ref) = run.agent.as_ref() {
                                let _ = agent_ref.send(&AgentCommand::SyncLease {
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

        // 以 200ms 步长等待下一轮心跳，确保受管子进程异常退出或用户点击结束时即时停机
        for _ in 0..(HEARTBEAT_INTERVAL_SECS * 5) {
            if stop_flag.load(Ordering::SeqCst) || agent.is_exited() {
                if agent.is_exited() {
                    tracker.handle_unexpected_exit(None);
                }
                break;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
    }

    let final_reason = tracker.stop_reason();
    let effective_reason = final_reason.as_deref().unwrap_or(stop_reason);
    app.state::<AssistRuntime>()
        .stop_all(Some(&cfg), effective_reason);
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

    #[test]
    fn rfc3339_timestamp_parsing_handles_utc_and_offsets() {
        assert_eq!(parse_rfc3339_unix("1970-01-01T00:00:00Z"), Some(0));
        assert_eq!(
            parse_rfc3339_unix("2026-12-29T08:00:00.123456Z"),
            Some(1_798_531_200)
        );
        assert_eq!(
            parse_rfc3339_unix("2026-12-29T16:00:00+08:00"),
            Some(1_798_531_200)
        );
        assert_eq!(parse_rfc3339_unix("invalid"), None);
    }

    #[test]
    fn start_session_command_matches_protocol_json_required_fields() {
        let assist_dir = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("assist");
        let cfg_path = assist_dir.join("config.template.json");
        let proto_path = assist_dir.join("protocol.json");

        let runtime_cfg = AgentRuntimeConfig::load(&cfg_path).expect("应能加载离线配置模板");
        let cmd = build_start_session_command(
            "00000000-0000-0000-0000-000000000010",
            "target",
            "control",
            "display-1",
            "si-win-test-instance",
            "10.0.0.12".into(),
            "10.0.0.8".into(),
            Some("2026-12-29T08:00:20Z"),
            Some("2026-12-29T08:30:00Z"),
            &runtime_cfg,
            &cfg_path,
        );

        let serialized = serde_json::to_value(&cmd).expect("序列化 start_session 失败");
        let proto_raw = std::fs::read_to_string(&proto_path).expect("读取 protocol.json 失败");
        let proto: serde_json::Value = serde_json::from_str(&proto_raw).expect("解析 protocol.json 失败");
        let required = proto["shell_to_agent_commands"]["start_session"]["required_fields"]
            .as_array()
            .expect("protocol.json 缺少 required_fields");

        for field in required {
            let key = field.as_str().expect("字段名应为字符串");
            assert!(
                serialized.get(key).is_some() && !serialized[key].is_null(),
                "start_session 缺少必需字段: {key}"
            );
        }
        assert_eq!(serialized["type"], "start_session");
        assert_eq!(serialized["role"], "target");
        assert_eq!(serialized["granted_mode"], "control");
        assert_eq!(serialized["connect_deadline_unix"], 1_798_531_220);
        assert_eq!(serialized["max_deadline_unix"], 1_798_533_000);
        assert!(serialized["once_invite_context"].is_object());
        assert!(
            serialized["once_invite_context"]["nonce"]
                .as_str()
                .is_some_and(|s| s.len() == 64)
        );
    }

    #[cfg(windows)]
    fn build_mock_powershell_cmd(script: &str) -> std::process::Command {
        let mut cmd = std::process::Command::new("powershell.exe");
        cmd.args(["-NoProfile", "-NonInteractive", "-Command", script]);
        cmd
    }

    #[test]
    #[cfg(windows)]
    fn mock_stdio_agent_handshake_advances_connecting_to_connected() {
        let assist_dir = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("assist");
        let cfg_path = assist_dir.join("config.template.json");
        let runtime_cfg = AgentRuntimeConfig::load(&cfg_path).expect("加载配置模板失败");
        let sid = "00000000-0000-0000-0000-000000000021".to_string();

        let script = r#"
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$line1 = [Console]::In.ReadLine()
if (-not $line1) { exit 15 }
$msg1 = $line1 | ConvertFrom-Json
if ($msg1.type -ne 'start_session' -or -not $msg1.signaling_wss_url -or -not $msg1.once_invite_context.nonce) {
  exit 12
}
$ev1 = @{ type = 'connecting'; session_id = $msg1.session_id; timestamp_unix = 1700000001 } | ConvertTo-Json -Compress
[Console]::Out.WriteLine($ev1)
[Console]::Out.Flush()
$line2 = [Console]::In.ReadLine()
if (-not $line2) { exit 15 }
$msg2 = $line2 | ConvertFrom-Json
if ($msg2.type -ne 'sync_lease') { exit 12 }
$ev2 = @{
  type = 'connected'
  session_id = $msg1.session_id
  granted_mode = $msg1.granted_mode
  screen_id = $msg1.screen_id
  peer_ip = $msg1.peer_expected_ip
  direct_udp_encrypted = $true
  capture_width = 1920
  capture_height = 1080
  timestamp_unix = 1700000002
} | ConvertTo-Json -Compress
[Console]::Out.WriteLine($ev2)
[Console]::Out.Flush()
$null = [Console]::In.ReadLine()
exit 0
"#;

        let stop_flag = Arc::new(AtomicBool::new(false));
        let downgrade = Arc::new(AtomicBool::new(false));
        let tracker = Arc::new(SessionAgentTracker::new(
            sid.clone(),
            stop_flag.clone(),
            downgrade,
        ));
        let connecting_seen = Arc::new(AtomicBool::new(false));

        let ev_tracker = tracker.clone();
        let ev_connecting = connecting_seen.clone();
        let exit_tracker = tracker.clone();
        let proc = ManagedAgentProcess::spawn_command(
            build_mock_powershell_cmd(script),
            sid.clone(),
            move |ev| {
                if matches!(ev, AgentEvent::Connecting { .. }) {
                    ev_connecting.store(true, Ordering::SeqCst);
                }
                ev_tracker.handle_event(ev);
            },
            move |code| exit_tracker.handle_unexpected_exit(code),
        )
        .expect("启动模拟 stdio 子进程失败");

        // 下发 start_session 前必须为 connecting
        assert_eq!(tracker.heartbeat_state(), "connecting");

        let start_cmd = build_start_session_command(
            &sid,
            "target",
            "control",
            "display-1",
            "si-win-mock",
            "10.0.0.12".into(),
            "10.0.0.8".into(),
            None,
            None,
            &runtime_cfg,
            &cfg_path,
        );
        proc.send(&start_cmd).expect("发送 start_session 失败");

        // 等待模拟子进程确认收到 start_session 并回传 connecting
        let deadline = Instant::now() + Duration::from_secs(8);
        while !connecting_seen.load(Ordering::SeqCst) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(30));
        }
        assert!(connecting_seen.load(Ordering::SeqCst), "未收到模拟子进程的 connecting 事件");
        assert_eq!(
            tracker.heartbeat_state(),
            "connecting",
            "收到 Connected 事件前心跳不得上报 connected"
        );
        assert!(!stop_flag.load(Ordering::SeqCst));

        // 触发第二阶段：发送 sync_lease，模拟子进程建连成功回传 connected
        proc.send(&AgentCommand::SyncLease {
            session_id: sid.clone(),
            granted_mode: "control".into(),
            remaining_seconds: 1795,
            should_stop: false,
            end_reason: None,
        })
        .expect("发送 sync_lease 失败");

        let deadline = Instant::now() + Duration::from_secs(8);
        while tracker.heartbeat_state() != "connected" && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(30));
        }
        assert_eq!(
            tracker.heartbeat_state(),
            "connected",
            "收到 Connected 事件后心跳应推进为 connected"
        );
        assert!(!stop_flag.load(Ordering::SeqCst));

        proc.stop("target_ended");
        assert!(proc.is_exited());
    }

    #[test]
    #[cfg(windows)]
    fn mock_stdio_agent_unexpected_exit_triggers_immediate_stop() {
        let assist_dir = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("assist");
        let cfg_path = assist_dir.join("config.template.json");
        let runtime_cfg = AgentRuntimeConfig::load(&cfg_path).expect("加载配置模板失败");
        let sid = "00000000-0000-0000-0000-000000000022".to_string();

        // 收到 start_session 后不发 connected / stopped，直接以退出码 13（直连失败）异常退出
        let script = r#"
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
$null = [Console]::In.ReadLine()
exit 13
"#;

        let stop_flag = Arc::new(AtomicBool::new(false));
        let downgrade = Arc::new(AtomicBool::new(false));
        let tracker = Arc::new(SessionAgentTracker::new(
            sid.clone(),
            stop_flag.clone(),
            downgrade,
        ));

        let ev_tracker = tracker.clone();
        let exit_tracker = tracker.clone();
        let proc = ManagedAgentProcess::spawn_command(
            build_mock_powershell_cmd(script),
            sid.clone(),
            move |ev| ev_tracker.handle_event(ev),
            move |code| exit_tracker.handle_unexpected_exit(code),
        )
        .expect("启动异常退出模拟子进程失败");

        let start_cmd = build_start_session_command(
            &sid,
            "target",
            "view_only",
            "display-1",
            "si-win-mock-crash",
            "10.0.0.12".into(),
            "10.0.0.8".into(),
            None,
            None,
            &runtime_cfg,
            &cfg_path,
        );
        proc.send(&start_cmd).expect("发送 start_session 失败");

        let deadline = Instant::now() + Duration::from_secs(8);
        while !stop_flag.load(Ordering::SeqCst) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(30));
        }

        assert!(
            stop_flag.load(Ordering::SeqCst),
            "子进程异常退出后必须立即触发 stop_flag 停机"
        );
        assert_eq!(
            tracker.heartbeat_state(),
            "connecting",
            "异常退出前未收到 Connected 时绝不得上报 connected"
        );
        assert_eq!(tracker.stop_reason().as_deref(), Some("connect_failed"));
        assert!(proc.is_exited());
    }
}
