//! 商衡桌面端局域网远程协助子系统（SI-02C）。
//!
//! 职责边界：
//! - 托盘后台长轮询 `POST /api/v1/assist/presence`（建议 20 秒、不顺延登录），主窗口隐藏或销毁时仍可收件；
//! - 员工确认弹窗与持续状态条全部走 Windows 原生界面（`native_ui.rs`），不交给 WebView；
//! - 仅在员工本机同意且商衡核准后，按 `desktop/assist/protocol.json` 启动受管 CrossDesk 子进程；
//! - 5 秒续期、15 秒失联断开、5 分钟空闲提醒 + 30 秒超时结束；
//! - 退出、注销、切服、锁屏/UAC 安全桌面、换屏立即停止采集与输入并释放子进程；
//! - 未构建受管组件时如实上报 `component_ready=false`，不影响主站其余任何功能。

pub mod component;
pub mod native_ui;

use crate::assist::component::{
    check_availability, resolve_assist_resource_dir, AgentCommand, AgentEvent, AgentRuntimeConfig,
    ComponentAvailability, ManagedAgentProcess,
};
use crate::assist::native_ui::{
    is_screen_locked_or_secure_desktop, local_idle_seconds, show_employee_confirm_dialog,
    show_feedback, show_idle_confirm_dialog, Feedback, InvitePromptData, PromptDecision,
    StatusBarAction, StatusBarHandle, StatusBarSnapshot,
};
use crate::config::EffectiveConfig;
use crate::cred;
use crate::session::{self, AssistEndpoint, APP_VERSION};
use crate::AppState;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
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
    invite_expires_at: String,
    requested_scope: Scope,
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
    pub elapsed_seconds: Option<i64>,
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
    granted_scope: Option<Scope>,
    local_ip: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
struct EndedEventIn {
    session_id: String,
    role: String,
    end_reason: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
struct PresenceResp {
    server_time: String,
    pending_invite: Option<PendingInviteIn>,
    active_sessions: Vec<ActiveSessionBriefIn>,
    #[serde(default)]
    recent_ended: Vec<EndedEventIn>,
}

#[derive(Debug, Clone, Deserialize)]
struct DeviceConfirmResp {
    confirm_token: String,
    expires_at: String,
}

#[derive(Deserialize)]
struct HeartbeatResp {
    session_id: String,
    server_time: String,
    connect_expires_at: Option<String>,
    granted_scope: Option<Scope>,
    viewer_id: Option<String>,
    handoff: Option<component::OnceOffer>,
    status: String,
    granted_mode: Option<String>,
    elapsed_seconds: i64,
    idle_remaining_seconds: Option<u32>,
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
    pub active_sessions: Vec<ActiveSessionSummary>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AdminConfirmResult {
    pub confirm_token: String,
    pub expires_at: String,
}

struct RunningSession {
    role: String,
    granted_mode: String,
    screen_id: String,
    screen_label: String,
    peer_display_name: String,
    stop_flag: Arc<AtomicBool>,
    idle: IdleReminder,
    elapsed_at: Option<Instant>,
    status_bar: Option<StatusBarHandle>,
    agent: Option<Arc<ManagedAgentProcess>>,
}

struct Inner {
    instance_id: String,
    availability: ComponentAvailability,
    consent: Option<(String, String, Scope)>,
    started: BTreeSet<String>,
    stopped: BTreeSet<String>,
    employee: Option<(String, Feedback)>,
    result_cancel: Arc<AtomicBool>,
    last_prompt: Option<String>,
    prompt_session_id: Option<String>,
    prompt_cancel: Option<Arc<AtomicBool>>,
    summaries: BTreeMap<String, ActiveSessionSummary>,
    running: BTreeMap<String, RunningSession>,
}

impl ActiveSessionBriefIn {
    fn summary(&self) -> ActiveSessionSummary {
        ActiveSessionSummary {
            session_id: self.session_id.clone(),
            role: self.role.clone(),
            status: self.status.clone(),
            peer_display_name: self.peer_display_name.clone(),
            peer_device_name: self.peer_device_name.clone(),
            peer_ip: self.peer_ip.clone(),
            requested_mode: self.requested_mode.clone(),
            granted_mode: self.granted_mode.clone(),
            screen_id: self.screen_id.clone(),
            screen_label: self.screen_label.clone(),
            elapsed_seconds: None,
        }
    }
}

impl Inner {
    fn receiving_help(&self) -> bool {
        self.prompt_session_id.is_some()
            || self.consent.is_some()
            || self.summaries.values().any(|a| a.role == "target")
            || self.running.values().any(|r| r.role == "target")
    }

    // 同一会话只启动一次。员工端仍独占，只能消费本机对完整范围的同意。
    fn reserve_start(&mut self, active: &ActiveSessionBriefIn) -> bool {
        let id = &active.session_id;
        if active.status != "accepted"
            || self.started.contains(id)
            || self.stopped.contains(id)
            || !self.summaries.contains_key(id)
            || self.running.contains_key(id)
        {
            return false;
        }
        if active.role == "admin" {
            if self.receiving_help() {
                return false;
            }
        } else {
            if active.role != "target"
                || self.summaries.len() != 1
                || !self.running.is_empty()
                || !self.consent.as_ref().is_some_and(|(sid, mode, scope)| {
                    sid == id
                        && active.granted_mode.as_ref() == Some(mode)
                        && active.granted_scope.as_ref() == Some(scope)
                })
            {
                return false;
            }
            self.consent = None;
        }
        self.started.insert(id.clone())
    }

    fn withdraw(&mut self, id: &str) {
        if self.prompt_session_id.as_deref() == Some(id) {
            if let Some(stop) = self.prompt_cancel.take() {
                stop.store(true, Ordering::Release);
            }
            self.prompt_session_id = None;
        }
        if self.consent.as_ref().is_some_and(|c| c.0 == id) {
            self.consent = None;
        }
    }

    // 决定、长轮询和续期可能同时带回终态。只让匹配本机邀请的一方取走一次。
    fn finish_employee(&mut self, id: &str, reason: &str) {
        if self.employee.as_ref().is_some_and(|e| e.0 == id) {
            if let Some((_, mut data)) = self.employee.take() {
                data.reason = reason.into();
                show_feedback(data, self.result_cancel.clone());
            }
        }
    }
}

#[derive(Default)]
struct IdleReminder(Option<Arc<AtomicBool>>);
impl IdleReminder {
    fn sync(&mut self, remaining: Option<u32>) -> Option<Arc<AtomicBool>> {
        if remaining.is_none() {
            if let Some(flag) = self.0.take() {
                flag.store(true, Ordering::Release);
            }
        } else if self.0.is_none() {
            let flag = Arc::new(AtomicBool::new(false));
            self.0 = Some(flag.clone());
            return Some(flag);
        }
        None
    }
}
impl Drop for IdleReminder {
    fn drop(&mut self) {
        self.sync(None);
    }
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
                consent: None,
                started: BTreeSet::new(),
                stopped: BTreeSet::new(),
                employee: None,
                result_cancel: Arc::new(AtomicBool::new(false)),
                last_prompt: None,
                prompt_session_id: None,
                prompt_cancel: None,
                summaries: BTreeMap::new(),
                running: BTreeMap::new(),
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

    pub fn refresh_availability(
        &self,
        resource_dir: Option<&std::path::Path>,
    ) -> ComponentAvailability {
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
                active_sessions: Vec::new(),
            };
        };
        DesktopAssistStatus {
            supported: true,
            component_ready: g.availability.available,
            component_version: g.availability.component_version.clone(),
            unavailable_reason: g.availability.reason.clone(),
            active_sessions: g.summaries.values().cloned().collect(),
        }
    }

    /// 退出、注销、切换服务器或进程关闭时立即停止全部弹窗、状态条与受管子进程。
    pub fn stop_all(&self, cfg: Option<&EffectiveConfig>, reason: &str) {
        self.stop_session(None, cfg, reason);
    }

    fn stop_session(&self, expected: Option<&str>, cfg: Option<&EffectiveConfig>, reason: &str) {
        let (ids, runs, instance_id, feedback) = {
            let Ok(mut g) = self.inner.lock() else {
                return;
            };
            let ids: BTreeSet<_> = g
                .summaries
                .keys()
                .chain(g.running.keys())
                .chain(g.prompt_session_id.iter())
                .chain(g.consent.iter().map(|c| &c.0))
                .filter(|id| expected.is_none_or(|sid| sid == id.as_str()))
                .cloned()
                .collect();
            let exiting = expected.is_none() && reason == "client_exit";
            let mut feedback = None;
            if g.employee
                .as_ref()
                .is_some_and(|(sid, _)| expected.is_none_or(|id| sid == id))
            {
                feedback = g
                    .employee
                    .take()
                    .map(|(id, f)| (id, f, g.result_cancel.clone()));
            }
            if exiting || reason == "screen_locked" {
                g.result_cancel.store(true, Ordering::Release);
                feedback = None;
            }
            let iid = g.instance_id.clone();
            if exiting {
                g.instance_id = generate_instance_id();
            }
            // 一次取走所有待停资源，在任何网络调用之前使其失效。
            let mut runs = Vec::new();
            for id in &ids {
                g.withdraw(id);
                g.summaries.remove(id);
                g.stopped.insert(id.clone());
                if let Some(run) = g.running.remove(id) {
                    run.stop_flag.store(true, Ordering::SeqCst);
                    if run.role == "target" {
                        if let (Some((_, data, _)), Some(at)) = (&mut feedback, run.elapsed_at) {
                            if let Some(seconds) = &mut data.elapsed {
                                *seconds += at.elapsed().as_secs() as i64;
                            }
                        }
                    }
                    runs.push(run);
                }
            }
            (ids, runs, iid, feedback)
        };
        for run in runs {
            if let Some(a) = run.agent {
                a.stop(map_agent_stop_reason(reason));
            }
            if let Some(bar) = run.status_bar {
                bar.close();
            }
        }
        // 本机已停机清帧。若结束与续期交错，员工只采用同一会话的服务端终态。
        let mut confirmed_reason = None;
        if let Some(c) = cfg {
            for sid in ids {
                let result = send_end_with_device_token(c, &sid, reason, &instance_id);
                if feedback.as_ref().is_some_and(|(id, _, _)| id == &sid) {
                    confirmed_reason = result.ok().flatten();
                }
            }
        }
        if let Some((_, mut data, cancel)) = feedback {
            data.reason = confirmed_reason.unwrap_or_else(|| reason.into());
            show_feedback(data, cancel);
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
) -> Result<Option<String>, String> {
    let Some(token) = cred::load_device_token(&cfg.origin)? else {
        return Ok(None);
    };
    let payload = serde_json::json!({
        "reason": end_request_reason(reason),
        "instance_id": instance_id,
    });
    let (status, bytes) = session::assist_request(
        cfg,
        &token,
        AssistEndpoint::End(session_id),
        Some(payload.to_string().as_bytes()),
    )?;
    Ok(confirmed_end_reason(session_id, status, &bytes))
}

fn confirmed_end_reason(session_id: &str, status: u16, bytes: &[u8]) -> Option<String> {
    if status != 200 {
        return None;
    }
    serde_json::from_slice::<SessionResp>(bytes)
        .ok()
        .filter(|s| s.id == session_id && s.status == "ended")
        .and_then(|s| s.end_reason)
}

fn presence_loop(app: AppHandle) {
    let mut last_probe = Instant::now();
    loop {
        if app
            .state::<AppState>()
            .explicit_quit
            .load(Ordering::Acquire)
        {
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
        if !locked && last_probe.elapsed() >= Duration::from_secs(20) {
            let rt = app.state::<AssistRuntime>();
            if rt
                .inner
                .lock()
                .is_ok_and(|g| g.running.is_empty() && g.prompt_session_id.is_none())
            {
                rt.refresh_availability(app.path().resource_dir().ok().as_deref());
                last_probe = Instant::now();
            }
        }
        let (instance_id, component_ready, component_version, occupied, busy, capabilities) = {
            let rt = app.state::<AssistRuntime>();
            let Ok(g) = rt.inner.lock() else {
                std::thread::sleep(Duration::from_secs(2));
                continue;
            };
            (
                g.instance_id.clone(),
                g.availability.available,
                g.availability.component_version.clone(),
                !g.summaries.is_empty() || !g.running.is_empty() || g.prompt_session_id.is_some(),
                g.receiving_help(),
                g.availability.capabilities.clone(),
            )
        };

        // 锁屏/UAC 安全桌面期间若有运行中会话，立即停机
        if locked {
            if occupied {
                app.state::<AssistRuntime>()
                    .stop_all(Some(&cfg), "screen_locked");
                emit_state_changed(&app);
            }
        }

        let wait_seconds = if occupied { 5 } else { PRESENCE_WAIT_SECS };
        let body = serde_json::json!({
            "instance_id": instance_id,
            "client_version": APP_VERSION,
            "component_version": component_version,
            "component_ready": component_ready,
            "capabilities": capabilities,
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
                    if !app
                        .state::<AppState>()
                        .explicit_quit
                        .load(Ordering::Acquire)
                        && app.state::<AssistRuntime>().instance_id() == instance_id
                        && current_cfg_and_token(&app)
                            .is_some_and(|(c, t)| c.origin == cfg.origin && t == token)
                    {
                        let immediate = resp.pending_invite.is_some()
                            || !resp.active_sessions.is_empty()
                            || !resp.recent_ended.is_empty();
                        handle_presence_response(&app, &cfg, &token, &instance_id, resp);
                        if immediate {
                            std::thread::sleep(Duration::from_millis(850));
                        }
                    }
                }
            }
            Ok((401, _)) => {
                // 设备令牌失效时停止当前会话并等待重新登录
                if app.state::<AssistRuntime>().instance_id() != instance_id {
                    continue;
                }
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
    instance_id: &str,
    resp: PresenceResp,
) {
    let rt = app.state::<AssistRuntime>();
    let mut changed = false;

    // 每个终态只撤销对应的窗口。服务端快照缺失也不能保留正在运行的组件。
    let current: BTreeSet<_> = resp
        .active_sessions
        .iter()
        .map(|a| a.session_id.clone())
        .collect();
    let removed = {
        let Ok(g) = rt.inner.lock() else {
            return;
        };
        if g.instance_id != instance_id {
            return;
        }
        g.summaries
            .keys()
            .chain(g.running.keys())
            .filter(|id| !current.contains(*id))
            .cloned()
            .collect::<BTreeSet<_>>()
    };
    for id in removed {
        let reason = resp
            .recent_ended
            .iter()
            .find(|e| e.session_id == id)
            .and_then(|e| e.end_reason.as_deref())
            .unwrap_or("session_invalidated");
        rt.stop_session(Some(&id), None, reason);
        changed = true;
    }
    let mut starts = Vec::new();
    {
        let Ok(mut g) = rt.inner.lock() else {
            return;
        };
        if g.instance_id != instance_id {
            return;
        }
        g.started.retain(|id| current.contains(id));
        g.stopped.retain(|id| current.contains(id));
        for ended in &resp.recent_ended {
            g.withdraw(&ended.session_id);
            if ended.role == "target" {
                g.finish_employee(
                    &ended.session_id,
                    ended.end_reason.as_deref().unwrap_or("session_invalidated"),
                );
            }
        }
        for active in &resp.active_sessions {
            let id = &active.session_id;
            if g.stopped.contains(id) {
                continue;
            }
            if !g
                .summaries
                .get(id)
                .is_some_and(|s| s.status == active.status && s.granted_mode == active.granted_mode)
            {
                g.summaries.insert(id.clone(), active.summary());
                changed = true;
            }
        }
        for active in resp.active_sessions {
            if g.reserve_start(&active) {
                starts.push(active);
            }
        }
    }
    // 一个目标的建连或可见回执不能占住另一台的报到线程。
    for active in starts {
        let (app, cfg, token) = (app.clone(), cfg.clone(), token.to_string());
        std::thread::spawn(move || start_session_worker(app, cfg, token, active));
    }

    // 4. 收到新的待决定邀请 -> 独立线程弹出 Windows 原生确认窗（绝不交给 WebView）
    if let Some(invite) = resp.pending_invite {
        let should_spawn = {
            let Ok(mut g) = rt.inner.lock() else {
                return;
            };
            if g.instance_id == instance_id
                && g.prompt_session_id.is_none()
                && g.running.is_empty()
                && g.summaries.len() == 1
                && g.summaries
                    .get(&invite.session_id)
                    .is_some_and(|s| s.role == "target" && s.status == "pending")
                && g.availability.available
                && g.last_prompt.as_ref() != Some(&invite.session_id)
                && !is_screen_locked_or_secure_desktop()
            {
                g.last_prompt = Some(invite.session_id.clone());
                g.result_cancel.store(true, Ordering::Release);
                g.result_cancel = Arc::new(AtomicBool::new(false));
                g.employee = Some((
                    invite.session_id.clone(),
                    Feedback {
                        admin: invite.admin_display_name.clone(),
                        device: session::local_device_name(),
                        category: reason_category_label(&invite.reason_category).into(),
                        accepted: false,
                        elapsed: None,
                        reason: String::new(),
                    },
                ));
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
            let deadline = Instant::now()
                + Duration::from_secs(
                    remaining(&resp.server_time, &invite.invite_expires_at, 60) as u64
                );
            std::thread::spawn(move || {
                run_invite_prompt_flow(app_c, cfg_c, token_c, invite, cancel_flag, deadline);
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
    deadline: Instant,
) {
    let rt = app.state::<AssistRuntime>();
    let requested = &invite.requested_scope;
    let seconds_left = deadline
        .saturating_duration_since(Instant::now())
        .as_secs_f64()
        .ceil() as u32;
    let compatible = || requested.matches_probe(&rt, &invite.requested_mode);
    let compatible_at_open = compatible();
    let decision = if seconds_left > 0
        && compatible_at_open
        && !cancel_flag.load(Ordering::Acquire)
        && !is_screen_locked_or_secure_desktop()
    {
        show_employee_confirm_dialog(
            InvitePromptData {
                control: invite.requested_mode == "control",
                extras: requested.extras.clone(),
                admin_display_name: invite.admin_display_name.clone(),
                admin_device_name: invite.admin_device_name.clone(),
                admin_ip: invite.admin_ip.clone(),
                reason_label: reason_category_label(&invite.reason_category).to_string(),
                reason_note: invite.reason_note.clone(),
                deadline,
                screen_label: requested.label(),
            },
            cancel_flag.clone(),
        )
    } else {
        PromptDecision::Reject
    };

    if !cancel_flag.load(Ordering::SeqCst)
        && current_cfg_and_token(&app).is_some_and(|(c, t)| c.origin == cfg.origin && t == token)
    {
        // 邀请展示期间可能换屏，重新核实程序摘要与同一个离线探针的结果。
        let accept = decision == PromptDecision::Accept
            && rt
                .refresh_availability(app.path().resource_dir().ok().as_deref())
                .available
            && compatible()
            && Instant::now() < deadline
            && !cancel_flag.load(Ordering::SeqCst)
            && !is_screen_locked_or_secure_desktop();
        let payload = serde_json::json!({
            "decision": if accept { "accept" } else { "reject" },
            "instance_id": rt.instance_id(),
        });
        let confirmed = session::assist_request(
            &cfg,
            &token,
            AssistEndpoint::Decision(&invite.session_id),
            Some(payload.to_string().as_bytes()),
        )
        .ok()
        .filter(|(s, _)| *s == 200)
        .and_then(|(_, bytes)| serde_json::from_slice::<SessionResp>(&bytes).ok());
        if accept
            && confirmed.as_ref().is_some_and(|d| {
                d.id == invite.session_id
                    && d.status == "accepted"
                    && d.granted_mode.as_ref() == Some(&invite.requested_mode)
                    && d.granted_scope.as_ref() == Some(requested)
            })
        {
            if let Ok(mut g) = rt.inner.lock() {
                if !cancel_flag.load(Ordering::SeqCst)
                    && g.prompt_session_id.as_ref() == Some(&invite.session_id)
                {
                    if let Some((_, data)) = g
                        .employee
                        .as_mut()
                        .filter(|(sid, _)| sid == &invite.session_id)
                    {
                        data.accepted = true;
                    }
                    g.consent = Some((
                        invite.session_id.clone(),
                        invite.requested_mode,
                        invite.requested_scope,
                    ));
                }
            }
        } else if let Ok(mut g) = rt.inner.lock() {
            if !cancel_flag.load(Ordering::Acquire) {
                let reason = if decision == PromptDecision::Timeout || seconds_left == 0 {
                    "invite_expired"
                } else if !compatible_at_open || (decision == PromptDecision::Accept && !accept) {
                    "device_changed"
                } else if let Some(d) = confirmed
                    .as_ref()
                    .filter(|d| d.id == invite.session_id && d.status == "ended")
                {
                    d.end_reason.as_deref().unwrap_or("session_invalidated")
                } else {
                    "session_invalidated"
                };
                g.finish_employee(&invite.session_id, reason);
            }
        }
    }
    if let Ok(mut g) = rt.inner.lock() {
        if g.prompt_session_id.as_ref() == Some(&invite.session_id) {
            g.prompt_session_id = None;
            g.prompt_cancel = None;
        }
    }
    rt.notify_wake();
    emit_state_changed(&app);
}

fn remaining(server_time: &str, deadline: &str, max: i64) -> u32 {
    parse_rfc3339_unix(deadline)
        .zip(parse_rfc3339_unix(server_time))
        .map(|(end, now)| (end - now).clamp(0, max) as u32)
        .unwrap_or_default()
}

fn display_label(d: &component::DisplayInfo) -> String {
    let number = d
        .screen_id
        .strip_prefix("Display")
        .and_then(|n| n.parse::<u32>().ok())
        .unwrap_or_default();
    let screen = if d.is_primary {
        "主显示器".to_string()
    } else {
        format!("显示器 {}", number + 1)
    };
    format!("{screen}　{} × {}", d.width, d.height)
}

#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
struct Scope {
    topology_version: String,
    displays: Vec<component::DisplayInfo>,
    extras: Vec<String>,
}

fn permitted(caps: &component::Capability, mode: &str, extras: &[String]) -> bool {
    caps.modes.iter().any(|m| m == mode)
        && extras.iter().enumerate().all(|(i, e)| {
            caps.extras.contains(e)
                && !extras[..i].contains(e)
                && (mode == "control" || e == "system_audio")
        })
}

impl Scope {
    fn label(&self) -> String {
        self.displays
            .iter()
            .map(display_label)
            .collect::<Vec<_>>()
            .join("、")
    }

    fn matches_probe(&self, rt: &AssistRuntime, mode: &str) -> bool {
        rt.inner.lock().is_ok_and(|g| {
            g.availability.available
                && g.availability.capabilities.as_ref().is_some_and(|caps| {
                    permitted(caps, mode, &self.extras)
                        && self.topology_version == caps.topology_version
                        && !self.displays.is_empty()
                        && self.displays.iter().enumerate().all(|(i, d)| {
                            caps.displays.contains(d) && !self.displays[..i].contains(d)
                        })
                })
        })
    }
}

#[derive(Deserialize)]
struct SessionResp {
    end_reason: Option<String>,
    id: String,
    status: String,
    granted_mode: Option<String>,
    granted_scope: Option<Scope>,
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
    if bytes[4] != b'-'
        || bytes[7] != b'-'
        || (bytes[10] != b'T' && bytes[10] != b' ')
        || bytes[13] != b':'
        || bytes[16] != b':'
    {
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
    } else if (rest.starts_with('+') || rest.starts_with('-'))
        && rest.len() == 6
        && rest.as_bytes()[3] == b':'
    {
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

/// 按 `desktop/assist/protocol.json` 构造完整的 `start_session` 指令。
#[allow(clippy::too_many_arguments)]
fn build_start_session_command(
    session_id: &str,
    role: &str,
    granted_mode: &str,
    screen_id: &str,
    scope: &Scope,
    local_expected_ip: String,
    peer_expected_ip: String,
    connect_deadline_unix: i64,
    status_bar_visible_confirmed: bool,
    runtime_cfg: &AgentRuntimeConfig,
    config_path: &Path,
    viewer: Option<component::ViewerInfo>,
) -> AgentCommand {
    AgentCommand::StartSession {
        viewer: viewer.filter(|_| role == "admin"),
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
        status_bar_visible_confirmed,
        authorization_verified: true,
        protocol: 2,
        topology_version: scope.topology_version.clone(),
        displays: scope.displays.clone(),
        extras: scope.extras.clone(),
    }
}

/// 受管组件的 stop_session 使用协议内的 lease_expired。
fn map_agent_stop_reason(reason: &str) -> &'static str {
    match reason {
        "heartbeat_timeout" => "lease_expired",
        _ => end_request_reason(reason),
    }
}

fn end_request_reason(reason: &str) -> &'static str {
    match reason {
        // 看不到续期回执时只报告本端组件已退出，失联必须由服务端按记录判定。
        "heartbeat_timeout" => "client_exit",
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
#[derive(Default, Serialize)]
struct PairUpdates {
    viewer_id: Option<String>,
    handoff: Option<component::OnceOffer>,
    consumed_id: Option<String>,
}

pub(crate) struct SessionAgentTracker {
    media_status: std::sync::OnceLock<native_ui::MediaListener>,
    updates: Mutex<PairUpdates>,
    // 每项只允许收回一次。收到本机执行回执后才把这一项送入员工心跳。
    revocations: Mutex<Vec<(String, bool)>>,
    downgraded: AtomicBool,
    expected_screen: String,
    expected_ip: String,
    requested_mode: String,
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
        screen: &str,
        ip: &str,
        mode: &str,
    ) -> Self {
        Self {
            session_id,
            connected: AtomicBool::new(false),
            updates: Mutex::default(),
            media_status: Default::default(),
            revocations: Mutex::default(),
            downgraded: AtomicBool::new(false),
            expected_screen: screen.into(),
            expected_ip: ip.into(),
            requested_mode: mode.into(),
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

    fn revoke_extra(&self, extra: &str) -> Option<AgentCommand> {
        if extra != "system_audio"
            && (self.requested_mode != "control"
                || !matches!(
                    extra,
                    "clipboard" | "files" | "microphone" | "display_settings"
                ))
        {
            self.request_stop("connect_failed");
            return None;
        }
        let Ok(mut items) = self.revocations.lock() else {
            self.request_stop("connect_failed");
            return None;
        };
        if items.iter().any(|(name, _)| name == extra) {
            return None;
        }
        items.push((extra.into(), false));
        Some(AgentCommand::RevokeExtra {
            session_id: self.session_id.clone(),
            extra: extra.into(),
        })
    }

    fn waiting_for_extra(&self) -> bool {
        !self
            .revocations
            .lock()
            .is_ok_and(|items| items.iter().all(|(_, ack)| *ack))
    }

    fn revoked_extras(&self) -> Vec<String> {
        self.revocations
            .lock()
            .map(|items| {
                items
                    .iter()
                    .filter(|(_, ack)| *ack)
                    .map(|(name, _)| name.clone())
                    .collect()
            })
            .unwrap_or_default()
    }

    pub(crate) fn handle_event(&self, ev: AgentEvent) {
        let ev_sid = match &ev {
            AgentEvent::ViewerReady { session_id, .. }
            | AgentEvent::OnceIssued { session_id, .. }
            | AgentEvent::OnceConsumed { session_id, .. }
            | AgentEvent::Connecting { session_id, .. }
            | AgentEvent::Connected { session_id, .. }
            | AgentEvent::MediaState { session_id, .. }
            | AgentEvent::ExtraRevoked { session_id, .. }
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
            AgentEvent::ViewerReady { viewer_id, .. } => {
                if let Ok(mut updates) = self.updates.lock() {
                    updates.viewer_id = Some(viewer_id);
                }
            }
            AgentEvent::OnceIssued { handoff, .. } => {
                if let Ok(mut updates) = self.updates.lock() {
                    updates.handoff = Some(handoff);
                }
            }
            AgentEvent::OnceConsumed { consumed_id, .. } => {
                if let Ok(mut updates) = self.updates.lock() {
                    updates.consumed_id = Some(consumed_id);
                }
            }
            AgentEvent::Connected {
                direct_udp_encrypted,
                screen_id,
                peer_ip,
                granted_mode,
                capture_width,
                capture_height,
                ..
            } => {
                if direct_udp_encrypted
                    && screen_id == self.expected_screen
                    && peer_ip == self.expected_ip
                    && (granted_mode == self.requested_mode || granted_mode == "view_only")
                    && capture_width > 0
                    && capture_height > 0
                {
                    self.connected.store(true, Ordering::SeqCst);
                } else {
                    self.request_stop("connect_failed");
                }
            }
            AgentEvent::MediaState { extra, active, .. } => {
                // 组件仅回报实际状态，不能依靠事件扩大授权或复活已收回的项。
                if (active
                    && (!self.connected.load(Ordering::Acquire)
                        || self.stop_flag.load(Ordering::Acquire)
                        || (extra != "system_audio"
                            && (self.downgrade_requested.load(Ordering::Acquire)
                                || self.downgraded.load(Ordering::Acquire)))
                        || !self
                            .revocations
                            .lock()
                            .is_ok_and(|r| !r.iter().any(|(e, _)| e == &extra))))
                    || !self
                        .media_status
                        .get()
                        .is_some_and(|notify| notify(&extra, active))
                {
                    self.request_stop("connect_failed");
                }
            }
            AgentEvent::ExtraRevoked {
                extra,
                enforced_locally,
                ..
            } => {
                if !enforced_locally
                    || !self.revocations.lock().is_ok_and(|mut entries| {
                        if let Some((_, ack)) = entries.iter_mut().find(|(name, _)| *name == extra)
                        {
                            *ack = true;
                            return true;
                        }
                        false
                    })
                {
                    self.request_stop("connect_failed");
                }
            }
            AgentEvent::ModeChanged {
                granted_mode,
                enforced_locally,
                ..
            } => {
                if granted_mode != "view_only" || !enforced_locally {
                    self.request_stop("connect_failed");
                } else {
                    self.downgraded.store(true, Ordering::SeqCst);
                }
            }
            AgentEvent::UacOrLocked { .. } => {
                self.request_stop("screen_locked");
            }
            AgentEvent::ScreenChanged { .. } => {
                self.request_stop("connect_failed");
            }
            AgentEvent::Stopped { reason, .. } => {
                self.request_stop(if reason == "lease_expired" {
                    "heartbeat_timeout"
                } else {
                    end_request_reason(&reason)
                });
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
    let fail = || {
        rt.stop_session(Some(&brief.session_id), Some(&cfg), "connect_failed");
        emit_state_changed(&app);
    };
    let (Some(granted_mode), Some(screen_id), Some(scope), Some(local_ip), Some(peer_ip)) = (
        brief.granted_mode.clone(),
        brief.screen_id.clone(),
        brief.granted_scope.clone(),
        brief.local_ip.clone(),
        brief.peer_ip.clone(),
    ) else {
        return fail();
    };
    if scope.displays.is_empty()
        || scope.displays[0].screen_id != screen_id
        || (brief.role == "target" && !scope.matches_probe(&rt, &granted_mode))
        || !rt.inner.lock().is_ok_and(|g| {
            g.availability
                .capabilities
                .as_ref()
                .is_some_and(|c| permitted(c, &granted_mode, &scope.extras))
        })
    {
        return fail();
    }
    let screen_label = scope.label();
    let tracker = Arc::new(SessionAgentTracker::new(
        brief.session_id.clone(),
        stop_flag.clone(),
        downgrade_requested.clone(),
        &screen_id,
        &peer_ip,
        &granted_mode,
    ));

    // 1. 员工端必须先展示顶置原生状态条，确认状态条已创建后再允许拉起受管组件与下发授权
    let status_bar = if brief.role == "target" {
        let stop_cb = tracker.clone();
        let down_cb = downgrade_requested.clone();
        let app_cb = app.clone();
        let expected_id = brief.session_id.clone();
        let accepted_extras = scope.extras.clone();
        Some(StatusBarHandle::show(
            StatusBarSnapshot {
                active_media: vec![],
                extras: accepted_extras.clone(),
                admin_display_name: brief.peer_display_name.clone(),
                granted_mode: granted_mode.clone(),
                screen_label: screen_label.clone(),
                screen_id: screen_id.clone(),
                elapsed_seconds: None,
            },
            move |action| match action {
                StatusBarAction::DowngradeToViewOnly | StatusBarAction::Revoke(_) => {
                    let cmd = if let StatusBarAction::Revoke(extra) = action {
                        if !accepted_extras.iter().any(|e| e == extra) {
                            return;
                        }
                        let Some(cmd) = stop_cb.revoke_extra(extra) else {
                            return;
                        };
                        cmd
                    } else {
                        down_cb.store(true, Ordering::SeqCst);
                        AgentCommand::DowngradeMode {
                            session_id: expected_id.clone(),
                            granted_mode: "view_only".into(),
                        }
                    };
                    let agent = app_cb
                        .state::<AssistRuntime>()
                        .inner
                        .lock()
                        .ok()
                        .and_then(|g| {
                            g.running
                                .get(&expected_id)
                                .filter(|r| {
                                    r.role == "target"
                                        && (r.granted_mode == "control"
                                            || action == StatusBarAction::Revoke("system_audio"))
                                })
                                .and_then(|r| r.agent.clone())
                        });
                    // 先本机执行；组件缺失、写入失败或没有本机回执都停止，不等待网络。
                    if !agent.is_some_and(|a| a.send(&cmd).is_ok()) {
                        stop_cb.request_stop("connect_failed");
                    }
                }
                StatusBarAction::EndSession => stop_cb.request_stop("target_ended"),
            },
        ))
    } else {
        None
    };

    if let Some(bar) = &status_bar {
        let _ = tracker.media_status.set(bar.media_listener());
    }
    let visible = status_bar
        .as_ref()
        .is_some_and(StatusBarHandle::wait_visible);
    if (brief.role == "target" && !visible) || is_screen_locked_or_secure_desktop() {
        return fail();
    }
    // 把建连中的窗口也纳入退出、注销、切服和撤回。期间任何一次停止都作废此次启动。
    let instance_id = {
        let Ok(mut g) = rt.inner.lock() else {
            return;
        };
        if !g
            .summaries
            .get(&brief.session_id)
            .is_some_and(|s| s.status == "accepted" && s.role == brief.role)
            || g.running.contains_key(&brief.session_id)
        {
            return;
        }
        g.running.insert(
            brief.session_id.clone(),
            RunningSession {
                role: brief.role.clone(),
                granted_mode: granted_mode.clone(),
                screen_id: screen_id.clone(),
                screen_label: screen_label.clone(),
                peer_display_name: brief.peer_display_name.clone(),
                stop_flag: stop_flag.clone(),
                idle: IdleReminder::default(),
                elapsed_at: None,
                status_bar,
                agent: None,
            },
        );
        g.instance_id.clone()
    };
    // 启动前重新取得行锁内核准，禁止用迟到的 presence 或已撤回邀请启动。
    let request = serde_json::json!({"instance_id":instance_id,"status_bar_visible":visible});
    let start = Instant::now();
    let Some(auth) = session::assist_request(
        &cfg,
        &token,
        AssistEndpoint::Heartbeat(&brief.session_id),
        Some(request.to_string().as_bytes()),
    )
    .ok()
    .filter(|(s, _)| *s == 200)
    .and_then(|(_, b)| serde_json::from_slice::<HeartbeatResp>(&b).ok()) else {
        return fail();
    };
    if auth.should_stop && auth.session_id == brief.session_id {
        rt.stop_session(
            Some(&brief.session_id),
            None,
            auth.end_reason.as_deref().unwrap_or("connect_failed"),
        );
        emit_state_changed(&app);
        return;
    }
    if auth.should_stop
        || auth.session_id != brief.session_id
        || auth.status != "accepted"
        || auth.connect_expires_at != brief.connect_expires_at
        || auth.granted_mode.as_ref() != Some(&granted_mode)
        || auth.granted_scope.as_ref() != Some(&scope)
        || stop_flag.load(Ordering::SeqCst)
        || downgrade_requested.load(Ordering::SeqCst)
        || (brief.role == "target" && !bar_visible(&app, &brief.session_id))
        || !current_cfg_and_token(&app).is_some_and(|(c, t)| c.origin == cfg.origin && t == token)
    {
        return fail();
    }
    let seconds = remaining(
        &auth.server_time,
        auth.connect_expires_at.as_deref().unwrap_or(""),
        20,
    ) as i64
        - start.elapsed().as_secs() as i64;
    if seconds <= 0 {
        return fail();
    }
    let deadline = now_unix_secs() + seconds;
    let avail = rt.inner.lock().ok().map(|g| g.availability.clone());
    let agent_result: Result<Arc<ManagedAgentProcess>, String> = match avail {
        Some(a) if a.available => match (a.entrypoint, a.config_path) {
            (Some(exe), Some(cfg_path)) => {
                AgentRuntimeConfig::load(&cfg_path).and_then(|runtime_cfg| {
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
                        &scope,
                        local_ip,
                        peer_ip,
                        deadline,
                        visible,
                        &runtime_cfg,
                        &cfg_path,
                        (brief.role == "admin").then(|| component::ViewerInfo {
                            name: brief.peer_display_name.clone(),
                            device: brief.peer_device_name.clone(),
                            width: scope.displays[0].width,
                            height: scope.displays[0].height,
                        }),
                    );
                    let proc = Arc::new(proc);
                    {
                        let mut g = rt.inner.lock().map_err(|_| "会话不可用")?;
                        let run = g.running.get_mut(&brief.session_id).ok_or("协助已取消")?;
                        if stop_flag.load(Ordering::Acquire)
                            || downgrade_requested.load(Ordering::Acquire)
                            || is_screen_locked_or_secure_desktop()
                            || now_unix_secs() >= deadline
                            || (run.role == "target"
                                && !run
                                    .status_bar
                                    .as_ref()
                                    .is_some_and(StatusBarHandle::visible))
                        {
                            return Err("协助已停止".into());
                        }
                        // 子进程收到这条指令前不采集，最终核对和登记期间不能被退出流程越过。
                        proc.send(&start_cmd)?;
                        run.agent = Some(proc.clone());
                    }
                    Ok(proc)
                })
            }
            _ => Err("远程协助组件入口或离线配置缺失".into()),
        },
        _ => Err("远程协助受管组件尚未就绪".into()),
    };

    let Ok(agent) = agent_result else {
        return fail();
    };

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
            scope,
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
    scope: Scope,
    agent: Arc<ManagedAgentProcess>,
) {
    let target = role == "target";
    let mut last_ok = Instant::now();
    let mut last_mode = tracker.requested_mode.clone();
    let mut scope = scope;
    let keep = Arc::new(AtomicBool::new(false));
    let mut stop_reason = String::from("connect_failed");
    let mut server_ended = false;
    let mut connecting = true;
    // WinHTTP 请求在等待期间也必须响应员工操作、状态条消失和安全桌面。
    let watch_app = app.clone();
    let watch_id = session_id.clone();
    let watch = tracker.clone();
    let watch_agent = agent.clone();
    std::thread::spawn(move || {
        let mut waiting_for_downgrade = None;
        let mut waiting_for_extra = None;
        while !watch.stop_flag.load(Ordering::SeqCst) {
            if watch_agent.is_exited() {
                watch.request_stop("connect_failed");
                break;
            }
            if watch_app
                .state::<AppState>()
                .explicit_quit
                .load(Ordering::Acquire)
            {
                watch.request_stop("client_exit");
                break;
            }
            if is_screen_locked_or_secure_desktop() {
                watch.request_stop("screen_locked");
                break;
            }
            if target && !bar_visible(&watch_app, &watch_id) {
                watch.request_stop("connect_failed");
                break;
            }
            if !watch.waiting_for_extra() {
                waiting_for_extra = None;
            } else if waiting_for_extra.get_or_insert_with(Instant::now).elapsed()
                >= Duration::from_millis(500)
            {
                watch.request_stop("connect_failed");
                break;
            }
            if watch.downgrade_requested.load(Ordering::SeqCst)
                && !watch.downgraded.load(Ordering::SeqCst)
                && waiting_for_downgrade
                    .get_or_insert_with(Instant::now)
                    .elapsed()
                    >= Duration::from_millis(500)
            {
                watch.request_stop("connect_failed");
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        let reason = watch.stop_reason();
        watch_agent.stop(map_agent_stop_reason(reason.as_deref().unwrap_or(
            if target {
                "target_ended"
            } else {
                "admin_ended"
            },
        )));
    });

    while !stop_flag.load(Ordering::SeqCst) {
        if last_ok.elapsed() >= Duration::from_secs(HEARTBEAT_LOSS_TIMEOUT_SECS) {
            stop_reason = "heartbeat_timeout".into();
            break;
        }
        let state = tracker.heartbeat_state();
        let updates = match tracker.updates.lock() {
            Ok(mut pending) => std::mem::take(&mut *pending),
            Err(_) => break,
        };
        let verified = target && bar_visible(&app, &session_id);
        if target && !verified {
            break;
        }
        let mut payload = serde_json::to_value(&updates).unwrap_or_default();
        payload["instance_id"] = app.state::<AssistRuntime>().instance_id().into();
        payload["state"] = state.into();
        payload["status_bar_visible"] = verified.into();
        payload["downgrade_to_view_only"] =
            (target && downgrade_requested.load(Ordering::SeqCst)).into();
        let revoked = tracker.revoked_extras();
        if target && !revoked.is_empty() {
            payload["revoke_extras"] = serde_json::json!(revoked);
        }
        if keep.swap(false, Ordering::SeqCst) {
            payload["activity_age_seconds"] = 0.into();
        } else if target || agent.viewer_foreground() {
            let age = local_idle_seconds();
            if age < IDLE_REMIND_SECS {
                payload["activity_age_seconds"] = age.into();
            }
        }

        let sent = Instant::now();
        let result = session::assist_request(
            &cfg,
            &token,
            AssistEndpoint::Heartbeat(&session_id),
            Some(payload.to_string().as_bytes()),
        );
        drop(payload);
        if stop_flag.load(Ordering::SeqCst) {
            break;
        }
        match result {
            Ok((200, bytes)) => {
                let Ok(hb) = serde_json::from_slice::<HeartbeatResp>(&bytes) else {
                    break;
                };
                if hb.should_stop && hb.session_id == session_id {
                    if let Ok(mut g) = app.state::<AssistRuntime>().inner.lock() {
                        if let Some(run) = g.running.get_mut(&session_id) {
                            run.elapsed_at = None;
                        }
                        if let Some((_, data)) =
                            g.employee.as_mut().filter(|(sid, _)| sid == &session_id)
                        {
                            if data.elapsed.is_some() || hb.elapsed_seconds > 0 {
                                data.elapsed = Some(hb.elapsed_seconds);
                            }
                        }
                    }
                    stop_reason = hb
                        .end_reason
                        .unwrap_or_else(|| "session_invalidated".into());
                    server_ended = true;
                    break;
                }
                if hb.session_id != session_id
                    || !matches!(hb.status.as_str(), "active" | "accepted")
                {
                    break;
                }
                if last_ok.elapsed() >= Duration::from_secs(HEARTBEAT_LOSS_TIMEOUT_SECS) {
                    stop_reason = "heartbeat_timeout".into();
                    break;
                }
                let Some(mode) = hb.granted_mode else { break };
                let Some(next) = hb.granted_scope else {
                    break;
                };
                // 仅接受同一拓扑、同一屏幕且只减不增的回执。逐项截断后才能刷新状态条。
                if next.topology_version != scope.topology_version
                    || next.displays != scope.displays
                    || next
                        .extras
                        .iter()
                        .any(|e| !scope.extras.contains(e) || (target && revoked.contains(e)))
                    || (mode == "view_only" && next.extras.iter().any(|e| e != "system_audio"))
                {
                    break;
                }
                // 仅查看仍可独立收回系统声音。其余项在降权命令中一起截断。
                for extra in scope.extras.iter().filter(|e| {
                    (mode == "control" || *e == "system_audio") && !next.extras.contains(e)
                }) {
                    if let Some(cmd) = tracker.revoke_extra(extra) {
                        if agent.send(&cmd).is_err() {
                            tracker.request_stop("connect_failed");
                        }
                    }
                }
                if stop_flag.load(Ordering::SeqCst) {
                    break;
                }
                scope = next;
                if mode != "view_only" && mode != last_mode {
                    break;
                }
                if target && downgrade_requested.load(Ordering::SeqCst) && mode != "view_only" {
                    // 收回发生在请求途中。旧回执不能恢复原权限。
                    continue;
                }
                connecting = hb.status == "accepted";
                last_ok = sent;
                last_mode = mode.clone();
                if agent
                    .send(&AgentCommand::SyncLease {
                        session_id: session_id.clone(),
                        granted_mode: mode.clone(),
                        status_bar_visible_confirmed: verified,
                        viewer_id: hb.viewer_id,
                        handoff: hb.handoff,
                        should_stop: false,
                        end_reason: None,
                    })
                    .is_err()
                {
                    break;
                }
                let rt = app.state::<AssistRuntime>();
                if let Ok(mut g) = rt.inner.lock() {
                    if let Some(summary) = g.summaries.get_mut(&session_id) {
                        summary.status = hb.status;
                        summary.granted_mode = Some(mode.clone());
                        summary.elapsed_seconds = Some(hb.elapsed_seconds);
                    }
                    if let Some((_, data)) =
                        g.employee.as_mut().filter(|(sid, _)| sid == &session_id)
                    {
                        if !connecting {
                            data.elapsed = Some(hb.elapsed_seconds);
                        }
                    }
                    if let Some(run) = g.running.get_mut(&session_id) {
                        run.granted_mode = mode.clone();
                        run.elapsed_at = (!connecting).then(Instant::now);
                        if let Some(bar) = run.status_bar.as_ref() {
                            let snapshot = StatusBarSnapshot {
                                active_media: vec![],
                                extras: scope.extras.clone(),
                                admin_display_name: run.peer_display_name.clone(),
                                granted_mode: mode,
                                screen_id: run.screen_id.clone(),
                                screen_label: run.screen_label.clone(),
                                elapsed_seconds: (!connecting).then_some(hb.elapsed_seconds),
                            };
                            bar.update(snapshot.clone());
                            if let Some(cancel) = run.idle.sync(hb.idle_remaining_seconds) {
                                let deadline = sent
                                    + Duration::from_secs(
                                        hb.idle_remaining_seconds
                                            .unwrap_or_default()
                                            .min(IDLE_CONFIRM_SECS)
                                            as u64,
                                    );
                                let keep = keep.clone();
                                let watch = tracker.clone();
                                std::thread::spawn(move || {
                                    let result = show_idle_confirm_dialog(
                                        snapshot,
                                        cancel.clone(),
                                        deadline,
                                    );
                                    if !cancel.load(Ordering::Acquire)
                                        && !watch.stop_flag.load(Ordering::Acquire)
                                    {
                                        match result {
                                            PromptDecision::Accept => {
                                                keep.store(true, Ordering::Release)
                                            }
                                            PromptDecision::Timeout => {
                                                watch.request_stop("idle_timeout")
                                            }
                                            PromptDecision::Reject => {
                                                watch.request_stop("target_ended")
                                            }
                                            PromptDecision::CancelledExternally => {}
                                        }
                                    }
                                });
                            }
                        }
                    }
                }
                emit_state_changed(&app);
            }
            Ok((400..=499, _)) => {
                stop_reason = "session_invalidated".into();
                break;
            }
            _ if connecting => {
                stop_reason = "connect_failed".into();
                break;
            } // 丢失单次交接不能重试
            _ => {}
        }
        let interval = Duration::from_secs(if connecting {
            1
        } else {
            HEARTBEAT_INTERVAL_SECS
        });
        while sent.elapsed() < interval && !stop_flag.load(Ordering::SeqCst) {
            if keep.load(Ordering::SeqCst)
                || (target
                    && tracker
                        .revoked_extras()
                        .iter()
                        .any(|e| scope.extras.contains(e)))
                || (last_mode == "control" && downgrade_requested.load(Ordering::SeqCst))
            {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
    // 先记原因再唤醒停机线程，避免迟到的组件退出事件覆盖服务端结论。
    tracker.request_stop(&stop_reason);
    if !server_ended {
        stop_reason = tracker.stop_reason().unwrap_or(stop_reason);
    }
    let rt = app.state::<AssistRuntime>();
    if rt
        .inner
        .lock()
        .is_ok_and(|g| g.running.contains_key(&session_id))
    {
        rt.stop_session(
            Some(&session_id),
            (!server_ended).then_some(&cfg),
            &stop_reason,
        );
        emit_state_changed(&app);
    }
}

fn bar_visible(app: &AppHandle, id: &str) -> bool {
    app.state::<AssistRuntime>().inner.lock().is_ok_and(|g| {
        g.running
            .get(id)
            .and_then(|s| s.status_bar.as_ref())
            .is_some_and(StatusBarHandle::visible)
    })
}

// ---- 供管理端 WebView 调用的最小类型化 Tauri 命令（绝不向 WebView 暴露员工决定入口或设备令牌） ----

#[tauri::command]
pub fn desktop_assist_status(app: AppHandle) -> DesktopAssistStatus {
    app.state::<AssistRuntime>().status_snapshot()
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AdminInvitation {
    target_device_session_id: String,
    requested_mode: String,
    reason_category: String,
    reason_note: Option<String>,
    topology_version: String,
    screen_ids: Vec<String>,
    extras: Vec<String>,
}

#[tauri::command]
pub async fn desktop_assist_confirm_invite(
    app: AppHandle,
    invitation: AdminInvitation,
) -> Result<AdminConfirmResult, String> {
    if !app.state::<AssistRuntime>().inner.lock().is_ok_and(|g| {
        g.availability
            .capabilities
            .as_ref()
            .is_some_and(|c| permitted(c, &invitation.requested_mode, &invitation.extras))
    }) || invitation.screen_ids.is_empty()
        || invitation.screen_ids.len() > 32
        || invitation
            .screen_ids
            .iter()
            .enumerate()
            .any(|(i, id)| invitation.screen_ids[..i].contains(id))
        || is_screen_locked_or_secure_desktop()
    {
        return Err("本机不能申请此协助范围，请检查设备和组件版本".into());
    }
    let Some((cfg, token)) = current_cfg_and_token(&app) else {
        return Err("当前桌面端未完成设备绑定，无法发起远程协助".into());
    };
    let instance_id = app.state::<AssistRuntime>().instance_id();
    tauri::async_runtime::spawn_blocking(move || {
        let mut payload = serde_json::to_value(invitation).map_err(|_| "无法确认协助范围")?;
        payload["instance_id"] = instance_id.into();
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
    if !matches!(end_reason.as_str(), "admin_ended" | "admin_cancelled")
        || !app.state::<AssistRuntime>().inner.lock().is_ok_and(|g| {
            g.summaries
                .get(&session_id)
                .is_some_and(|s| s.role == "admin")
        })
    {
        return Err("当前没有匹配的管理员协助会话".into());
    }
    let cfg = app
        .state::<AppState>()
        .effective
        .read()
        .ok()
        .and_then(|g| g.clone());
    let instance_id = app.state::<AssistRuntime>().instance_id();
    app.state::<AssistRuntime>()
        .stop_session(Some(&session_id), None, &end_reason);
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
    fn sample_scope() -> Scope {
        Scope {
            topology_version: "b".repeat(64),
            displays: vec![component::DisplayInfo {
                screen_id: "Display0".into(),
                width: 1920,
                height: 1080,
                scale_percent: 100,
                is_primary: true,
            }],
            extras: Vec::new(),
        }
    }

    #[test]
    fn clipboard_revocation_receipt() {
        let tracker = SessionAgentTracker::new(
            "A".into(),
            Arc::default(),
            Arc::default(),
            "Display0",
            "192.0.2.5",
            "control",
        );
        let cmd = tracker.revoke_extra("files").unwrap();
        assert_eq!(
            serde_json::to_value(cmd).unwrap(),
            serde_json::json!({"type":"revoke_extra","session_id":"A","extra":"files"})
        );
        let ack = |sid: &str, ok: bool| {
            serde_json::from_value(serde_json::json!({
                "type":"extra_revoked","session_id":sid,"extra":"files","enforced_locally":ok
            }))
            .unwrap()
        };
        tracker.handle_event(ack("B", true));
        assert!(tracker.waiting_for_extra());
        tracker.handle_event(ack("A", true));
        assert!(!tracker.waiting_for_extra());
        assert_eq!(tracker.revoked_extras(), ["files"]);
        assert!(tracker.revoke_extra("files").is_none());
        tracker.handle_event(ack("A", false));
        assert!(tracker.stop_flag.load(Ordering::Acquire));
    }
    use super::*;

    #[test]
    fn multiple_targets_keep_separate_windows_and_stops() {
        let rt = AssistRuntime::default();
        let flags = [
            Arc::new(AtomicBool::new(false)),
            Arc::new(AtomicBool::new(false)),
        ];
        {
            let mut g = rt.inner.lock().unwrap();
            for (id, flag) in ["first", "second"].into_iter().zip(&flags) {
                let brief: ActiveSessionBriefIn = serde_json::from_value(serde_json::json!({
                    "session_id":id, "role":"admin", "status":"accepted", "peer_display_name":id,
                    "peer_device_name":id, "requested_mode":"view_only", "granted_mode":"view_only"
                }))
                .unwrap();
                g.summaries.insert(id.into(), brief.summary());
                assert!(g.reserve_start(&brief));
                assert!(!g.reserve_start(&brief));
                g.running.insert(
                    id.into(),
                    RunningSession {
                        role: "admin".into(),
                        granted_mode: "view_only".into(),
                        screen_id: "Display0".into(),
                        screen_label: "屏幕 1".into(),
                        peer_display_name: id.into(),
                        stop_flag: flag.clone(),
                        idle: IdleReminder::default(),
                        elapsed_at: None,
                        status_bar: None,
                        agent: None,
                    },
                );
            }
            assert!(!g.receiving_help());
        }
        assert_eq!(rt.status_snapshot().active_sessions.len(), 2);
        rt.stop_session(Some("first"), None, "admin_ended");
        let snapshot = rt.status_snapshot();
        assert_eq!(snapshot.active_sessions.len(), 1);
        assert_eq!(snapshot.active_sessions[0].session_id, "second");
        assert!(flags[0].load(Ordering::Acquire));
        assert!(!flags[1].load(Ordering::Acquire));
        rt.stop_all(None, "client_exit");
        assert!(flags[1].load(Ordering::Acquire));
        assert!(rt.status_snapshot().active_sessions.is_empty());
    }

    #[test]
    fn employee_results_lease_expiry() {
        let tracker = SessionAgentTracker::new(
            "A".into(),
            Arc::default(),
            Arc::default(),
            "Display0",
            "192.0.2.5",
            "view_only",
        );
        tracker.handle_event(
            serde_json::from_value(serde_json::json!({
                "type": "stopped", "session_id": "A", "reason": "lease_expired"
            }))
            .unwrap(),
        );
        assert!(tracker.stop_flag.load(Ordering::Acquire));
        assert_eq!(tracker.stop_reason().as_deref(), Some("heartbeat_timeout"));
        assert_eq!(map_agent_stop_reason("heartbeat_timeout"), "lease_expired");
        assert_eq!(end_request_reason("heartbeat_timeout"), "client_exit");
        assert_eq!(end_request_reason("connect_failed"), "connect_failed");
        let reply = br#"{"id":"A","status":"ended","end_reason":"heartbeat_timeout"}"#;
        assert_eq!(
            confirmed_end_reason("A", 200, reply).as_deref(),
            Some("heartbeat_timeout")
        );
        assert_eq!(confirmed_end_reason("B", 200, reply), None);
    }

    #[test]
    fn employee_withdrawal_and_repeated_idle() {
        let mut state = AssistRuntime::default().inner.into_inner().unwrap();
        let cancel = Arc::new(AtomicBool::new(false));
        state.prompt_session_id = Some("fictional".into());
        state.prompt_cancel = Some(cancel.clone());
        state.withdraw("fictional");
        assert!(cancel.load(Ordering::Acquire));
        assert!(state.prompt_session_id.is_none());

        let mut idle = IdleReminder::default();
        let first = idle.sync(Some(30)).unwrap();
        assert!(idle.sync(Some(25)).is_none());
        assert!(idle.sync(None).is_none());
        assert!(first.load(Ordering::Acquire));
        let next = idle.sync(Some(30)).unwrap();
        assert!(!next.load(Ordering::Acquire));
        drop(idle);
        assert!(next.load(Ordering::Acquire));
    }

    #[test]
    fn employee_delayed_invitation_is_invalid_after_tray_exit() {
        let rt = AssistRuntime::default();
        let instance = rt.instance_id();
        let cancel = Arc::new(AtomicBool::new(false));
        assert_eq!(
            remaining("2026-12-29T08:00:17Z", "2026-12-29T08:01:00Z", 60),
            43
        );
        {
            let mut state = rt.inner.lock().unwrap();
            state.prompt_session_id = Some("fictional".into());
            state.prompt_cancel = Some(cancel.clone());
        }
        rt.stop_all(None, "client_exit");
        assert!(cancel.load(Ordering::Acquire));
        assert_ne!(
            rt.instance_id(),
            instance,
            "退出前的迟到报到不能再次打开邀请"
        );
    }

    #[test]
    fn default_runtime_reports_supported_and_not_ready_before_probe() {
        let rt = AssistRuntime::default();
        let snap = rt.status_snapshot();
        assert!(snap.supported);
        assert!(!snap.component_ready);
        assert!(snap.active_sessions.is_empty());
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
            "Display0",
            &sample_scope(),
            "10.0.0.12".into(),
            "10.0.0.8".into(),
            1_798_531_220,
            true,
            &runtime_cfg,
            &cfg_path,
            None,
        );

        let serialized = serde_json::to_value(&cmd).expect("序列化 start_session 失败");
        let proto_raw = std::fs::read_to_string(&proto_path).expect("读取 protocol.json 失败");
        let proto: serde_json::Value =
            serde_json::from_str(&proto_raw).expect("解析 protocol.json 失败");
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
        assert!(serialized.get("max_deadline_unix").is_none());
        assert_eq!(serialized["protocol"], 2);
        assert_eq!(serialized["status_bar_visible_confirmed"], true);
        assert_eq!(serialized["authorization_verified"], true);
        assert_eq!(serialized["topology_version"], "b".repeat(64));
        assert_eq!(serialized["displays"][0]["screen_id"], "Display0");
        assert!(serialized.get("viewer").is_none());
        let admin = build_start_session_command(
            "00000000-0000-0000-0000-000000000010",
            "admin",
            "view_only",
            "Display0",
            &sample_scope(),
            "10.0.0.8".into(),
            "10.0.0.12".into(),
            1_798_531_220,
            false,
            &runtime_cfg,
            &cfg_path,
            Some(component::ViewerInfo {
                name: "林夏".into(),
                device: "FIN-LAPTOP".into(),
                width: 1920,
                height: 1080,
            }),
        );
        let admin = serde_json::to_value(admin).unwrap();
        assert_eq!(admin["viewer"]["name"], "林夏");
        assert_eq!(admin["viewer"]["device"], "FIN-LAPTOP");
        assert_eq!(admin["viewer"]["width"], 1920);
        assert_eq!(admin["viewer"]["height"], 1080);
        assert_eq!(admin["granted_mode"], "view_only");
        assert_eq!(
            remaining("2026-12-29T08:00:17Z", "2026-12-29T08:01:00Z", 60),
            43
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
if ($msg1.type -ne 'start_session' -or -not $msg1.signaling_wss_url -or $msg1.protocol -ne 2 -or -not $msg1.status_bar_visible_confirmed) {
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
            "Display0",
            "10.0.0.8",
            "control",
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
            "Display0",
            &sample_scope(),
            "10.0.0.12".into(),
            "10.0.0.8".into(),
            now_unix_secs() + 20,
            true,
            &runtime_cfg,
            &cfg_path,
            None,
        );
        proc.send(&start_cmd).expect("发送 start_session 失败");

        // 等待模拟子进程确认收到 start_session 并回传 connecting
        let deadline = Instant::now() + Duration::from_secs(8);
        while !connecting_seen.load(Ordering::SeqCst) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(30));
        }
        assert!(
            connecting_seen.load(Ordering::SeqCst),
            "未收到模拟子进程的 connecting 事件"
        );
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
            status_bar_visible_confirmed: true,
            viewer_id: None,
            handoff: None,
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
            "Display0",
            "10.0.0.8",
            "view_only",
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
            "Display0",
            &sample_scope(),
            "10.0.0.12".into(),
            "10.0.0.8".into(),
            now_unix_secs() + 20,
            true,
            &runtime_cfg,
            &cfg_path,
            None,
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
