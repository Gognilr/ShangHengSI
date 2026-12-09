//! WebView2 前后台两级资源释放与活动忙态守卫（V39-A-04 / V39Q-18）：
//! - 一级释放：关闭主窗口进托盘且无活动忙态守卫时，调用
//!   `ICoreWebView2_19::SetMemoryUsageTargetLevel(LOW)` + `ICoreWebView2_3::TrySuspend()`；
//! - 二级释放：持续托盘长闲置（默认 15 分钟，且无活动守卫）时，销毁主窗口彻底释放 WebView2 渲染进程；
//!   点击托盘后重建主窗口并经 `resume-ticket` 无感恢复登录态与最近站内路由；
//! - 唤醒恢复：存在主窗口时调用 `ICoreWebView2_3::Resume()` + 恢复 `NORMAL` 内存级别；
//! - 活动守卫：通过 token 引用计数保护录音、上传、下载、确认页未保存编辑，活动期绝不挂起或销毁。

use std::collections::HashMap;
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager};

/// 默认长闲置销毁主窗口阈值（15 分钟）。
pub const DEFAULT_IDLE_DESTROY_SECS: u64 = 15 * 60;
/// 允许通过环境变量 `SHANGHENG_IDLE_DESTROY_SECS` 覆盖的最小阈值（便于低配实机验证）。
const MIN_IDLE_DESTROY_SECS: u64 = 10;

/// 主窗口当前资源生命周期状态。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LifecyclePhase {
    /// 主窗口可见并处于前台交互状态。
    Active,
    /// 主窗口已隐藏进托盘，但存在活动忙态守卫（暂不挂起/销毁）。
    HiddenBusy,
    /// 一级释放：已设低内存目标并尝试挂起 WebView2，等待长闲置计时。
    Suspended,
    /// 二级释放：主窗口已销毁，仅留 Rust 后台与系统托盘。
    Destroyed,
}

struct LifecycleInner {
    phase: LifecyclePhase,
    /// `token -> kind`（如 recording / upload / download / editing）
    guards: HashMap<String, String>,
    /// 最近一次已登录时的站内相对路由（仅驻留内存，退出/切换服务器即清空）。
    last_route: Option<String>,
    /// 每次隐藏/唤醒/重置递增，用于使旧的长闲置倒计时失效。
    epoch: u64,
    /// 进入可闲置计时（隐藏且无守卫）的时间点。
    idle_since: Option<Instant>,
}

/// 线程安全的客户端生命周期控制器，挂载于 `AppState`。
#[derive(Clone)]
pub struct LifecycleController {
    inner: Arc<(Mutex<LifecycleInner>, Condvar)>,
    idle_destroy_after: Duration,
}

impl Default for LifecycleController {
    fn default() -> Self {
        Self::new(resolve_idle_destroy_duration())
    }
}

/// 读取长闲置销毁阈值（默认 15 分钟；允许在实机验证时经 `SHANGHENG_IDLE_DESTROY_SECS` 调整）。
pub fn resolve_idle_destroy_duration() -> Duration {
    if let Ok(raw) = std::env::var("SHANGHENG_IDLE_DESTROY_SECS") {
        if let Ok(secs) = raw.trim().parse::<u64>() {
            return Duration::from_secs(secs.max(MIN_IDLE_DESTROY_SECS));
        }
    }
    Duration::from_secs(DEFAULT_IDLE_DESTROY_SECS)
}

/// 校验并清洗前端上报的站内相对路由（防开放重定向与超长输入）。
pub fn sanitize_internal_route(raw: &str) -> Option<String> {
    let trimmed = raw.trim();
    if trimmed.is_empty()
        || !trimmed.starts_with('/')
        || trimmed.starts_with("//")
        || trimmed.len() > 512
        || trimmed.chars().any(|c| c.is_control())
    {
        return None;
    }
    if trimmed == "/login" || trimmed.starts_with("/login?") || trimmed.starts_with("/login#") {
        return None;
    }
    Some(trimmed.to_string())
}

impl LifecycleController {
    pub fn new(idle_destroy_after: Duration) -> Self {
        Self {
            inner: Arc::new((
                Mutex::new(LifecycleInner {
                    phase: LifecyclePhase::Active,
                    guards: HashMap::new(),
                    last_route: None,
                    epoch: 0,
                    idle_since: None,
                }),
                Condvar::new(),
            )),
            idle_destroy_after,
        }
    }

    pub fn phase(&self) -> LifecyclePhase {
        self.inner
            .0
            .lock()
            .map(|g| g.phase)
            .unwrap_or(LifecyclePhase::Active)
    }

    pub fn busy_count(&self) -> usize {
        self.inner.0.lock().map(|g| g.guards.len()).unwrap_or(0)
    }

    /// 仅在运行中的主窗口已确认空闲且活动守卫集合确实为空时提交安装；中毒/争用均推迟。
    pub(crate) fn while_update_idle<T>(&self,proceed:impl FnOnce()->Result<T,String>)->Result<T,String>{
        let g=self.inner.0.try_lock().map_err(|_|crate::update_gate::DEFER)?;
        if g.phase!=LifecyclePhase::Active || !g.guards.is_empty(){return Err(crate::update_gate::DEFER.into())}
        let out=proceed();drop(g);out
    }

    pub fn idle_destroy_after(&self) -> Duration {
        self.idle_destroy_after
    }

    /// 记录最近站内路由（供二级销毁后重建窗口恢复）。
    pub fn report_route(&self, route: &str) {
        if let Ok(mut state) = self.inner.0.lock() {
            if let Some(clean) = sanitize_internal_route(route) {
                state.last_route = Some(clean);
            }
        }
    }

    pub fn last_route(&self) -> Option<String> {
        self.inner.0.lock().ok().and_then(|g| g.last_route.clone())
    }

    /// 标记主窗口当前处于新建可见或未创建（静默自启）初始态。
    pub fn mark_initial_phase(&self, phase: LifecyclePhase) {
        if let Ok(mut state) = self.inner.0.lock() {
            state.phase = phase;
            state.epoch = state.epoch.wrapping_add(1);
            state.idle_since = None;
            self.inner.1.notify_all();
        }
    }

    /// 退出登录、撤销设备或切换服务器时立即清理忙态守卫与最近路由。
    pub fn reset_for_logout(&self) {
        if let Ok(mut state) = self.inner.0.lock() {
            state.guards.clear();
            state.last_route = None;
            state.epoch = state.epoch.wrapping_add(1);
            state.idle_since = None;
            self.inner.1.notify_all();
        }
    }

    /// 注册或释放一个前端活动忙态守卫。
    /// 返回 `(当前活动守卫数, 是否应立即补触发托盘一级挂起与长闲置计时)`。
    pub fn set_busy_guard(&self, token: &str, kind: &str, active: bool) -> (usize, Option<u64>) {
        let token = token.trim();
        if token.is_empty() || token.len() > 128 {
            return (self.busy_count(), None);
        }
        let Ok(mut state) = self.inner.0.lock() else {
            return (0, None);
        };
        if active {
            let clean_kind = match kind.trim() {
                "recording" | "upload" | "download" | "editing" => kind.trim(),
                _ => "task",
            };
            state.guards.insert(token.to_string(), clean_kind.to_string());
            // 若原本正在等待长闲置销毁，新的活动守卫立即中止计时并转为 HiddenBusy
            if state.phase == LifecyclePhase::Suspended {
                state.phase = LifecyclePhase::HiddenBusy;
                state.epoch = state.epoch.wrapping_add(1);
                state.idle_since = None;
                self.inner.1.notify_all();
            }
            return (state.guards.len(), None);
        }

        state.guards.remove(token);
        let count = state.guards.len();
        if count == 0 && state.phase == LifecyclePhase::HiddenBusy {
            state.phase = LifecyclePhase::Suspended;
            state.epoch = state.epoch.wrapping_add(1);
            state.idle_since = Some(Instant::now());
            let epoch = state.epoch;
            self.inner.1.notify_all();
            return (0, Some(epoch));
        }
        (count, None)
    }

    /// 主窗口关闭最小化到托盘时更新状态。
    /// 返回 `Some(epoch)` 表示无活动守卫、应立即执行一级释放并启动长闲置销毁倒计时；
    /// 返回 `None` 表示当前存在活动守卫，仅进入 `HiddenBusy` 禁止挂起与销毁。
    pub fn enter_tray(&self) -> Option<u64> {
        let Ok(mut state) = self.inner.0.lock() else {
            return None;
        };
        state.epoch = state.epoch.wrapping_add(1);
        if state.guards.is_empty() {
            state.phase = LifecyclePhase::Suspended;
            state.idle_since = Some(Instant::now());
            let epoch = state.epoch;
            self.inner.1.notify_all();
            Some(epoch)
        } else {
            state.phase = LifecyclePhase::HiddenBusy;
            state.idle_since = None;
            self.inner.1.notify_all();
            None
        }
    }

    /// 唤醒主窗口时更新状态为 Active，并取消任何等待中的长闲置销毁计时。
    pub fn mark_active(&self) -> LifecyclePhase {
        let Ok(mut state) = self.inner.0.lock() else {
            return LifecyclePhase::Active;
        };
        let prev = state.phase;
        state.phase = LifecyclePhase::Active;
        state.epoch = state.epoch.wrapping_add(1);
        state.idle_since = None;
        self.inner.1.notify_all();
        prev
    }

    /// 在长闲置倒计时到期时尝试提交二级销毁状态迁移；仅当 epoch 未变、仍处于 Suspended 且无守卫时返回 true。
    pub fn try_commit_destroy(&self, expected_epoch: u64) -> bool {
        let Ok(mut state) = self.inner.0.lock() else {
            return false;
        };
        if state.epoch != expected_epoch
            || state.phase != LifecyclePhase::Suspended
            || !state.guards.is_empty()
        {
            return false;
        }
        state.phase = LifecyclePhase::Destroyed;
        state.guards.clear();
        state.idle_since = None;
        state.epoch = state.epoch.wrapping_add(1);
        true
    }

    /// 等待长闲置计时到期或被提前取消（Condvar 阻塞等待，零轮询开销）。
    fn wait_until_idle_elapsed(&self, expected_epoch: u64) -> bool {
        let (lock, cvar) = &*self.inner;
        let Ok(mut state) = lock.lock() else {
            return false;
        };
        loop {
            if state.epoch != expected_epoch
                || state.phase != LifecyclePhase::Suspended
                || !state.guards.is_empty()
            {
                return false;
            }
            let Some(since) = state.idle_since else {
                return false;
            };
            let elapsed = since.elapsed();
            if elapsed >= self.idle_destroy_after {
                return true;
            }
            let remain = self.idle_destroy_after - elapsed;
            match cvar.wait_timeout(state, remain) {
                Ok((guard, _)) => state = guard,
                Err(_) => return false,
            }
        }
    }
}

/// 一级释放：在 Windows 上设置 `MemoryUsageTargetLevel::LOW` 并调用 `ICoreWebView2_3::TrySuspend()`。
#[cfg(windows)]
pub fn apply_webview2_suspend(webview: &tauri::Webview) {
    use webview2_com::Microsoft::Web::WebView2::Win32::{
        ICoreWebView2_19, ICoreWebView2_3, COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW,
    };
    use webview2_com::TrySuspendCompletedHandler;
    use windows_core::Interface;

    let _ = webview.with_webview(|platform_webview| unsafe {
        let Ok(core) = platform_webview.controller().CoreWebView2() else {
            return;
        };
        if let Ok(core19) = core.cast::<ICoreWebView2_19>() {
            let _ = core19.SetMemoryUsageTargetLevel(COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW);
        }
        if let Ok(core3) = core.cast::<ICoreWebView2_3>() {
            let handler = TrySuspendCompletedHandler::create(Box::new(|_hr, _is_successful| Ok(())));
            let _ = core3.TrySuspend(&handler);
        }
    });
}

#[cfg(not(windows))]
pub fn apply_webview2_suspend(_webview: &tauri::Webview) {}

/// 唤醒恢复：在 Windows 上调用 `ICoreWebView2_3::Resume()` 并恢复 `MemoryUsageTargetLevel::NORMAL`。
#[cfg(windows)]
pub fn apply_webview2_resume(webview: &tauri::Webview) {
    use webview2_com::Microsoft::Web::WebView2::Win32::{
        ICoreWebView2_19, ICoreWebView2_3, COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL,
    };
    use windows_core::Interface;

    let _ = webview.with_webview(|platform_webview| unsafe {
        let Ok(core) = platform_webview.controller().CoreWebView2() else {
            return;
        };
        if let Ok(core3) = core.cast::<ICoreWebView2_3>() {
            let _ = core3.Resume();
        }
        if let Ok(core19) = core.cast::<ICoreWebView2_19>() {
            let _ = core19.SetMemoryUsageTargetLevel(COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL);
        }
    });
}

#[cfg(not(windows))]
pub fn apply_webview2_resume(_webview: &tauri::Webview) {}

/// 启动一级释放与后台长闲置二级销毁计时器（零轮询 Condvar 等待）。
pub fn trigger_suspend_and_schedule_destroy(app: &AppHandle, epoch: u64) {
    if let Some(win) = app.get_webview_window("main") {
        apply_webview2_suspend(win.as_ref());
    }
    let app_handle = app.clone();
    let controller = app.state::<crate::AppState>().lifecycle.clone();
    std::thread::spawn(move || {
        if !controller.wait_until_idle_elapsed(epoch) {
            return;
        }
        let state = app_handle.state::<crate::AppState>();
        if state
            .explicit_quit
            .load(std::sync::atomic::Ordering::SeqCst)
        {
            return;
        }
        if !controller.try_commit_destroy(epoch) {
            return;
        }
        if let Some(win) = app_handle.get_webview_window("main") {
            let _ = win.destroy();
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitize_internal_route_accepts_app_routes_and_rejects_unsafe_ones() {
        assert_eq!(
            sanitize_internal_route("/assistant/sess-123?tab=review"),
            Some("/assistant/sess-123?tab=review".into())
        );
        assert_eq!(sanitize_internal_route("/login"), None);
        assert_eq!(sanitize_internal_route("/login?redirect=/review"), None);
        assert_eq!(sanitize_internal_route("https://evil.example/"), None);
        assert_eq!(sanitize_internal_route("//evil.example/"), None);
        assert_eq!(sanitize_internal_route(""), None);
    }

    #[test]
    fn busy_guard_blocks_suspend_and_resumes_when_last_guard_released() {
        let ctrl = LifecycleController::new(Duration::from_secs(900));

        // 存在录音守卫时进托盘：禁止挂起，保持 HiddenBusy
        let (count, sched) = ctrl.set_busy_guard("rec-1", "recording", true);
        assert_eq!(count, 1);
        assert!(sched.is_none());
        assert!(ctrl.enter_tray().is_none());
        assert_eq!(ctrl.phase(), LifecyclePhase::HiddenBusy);

        // 再叠加一个上传守卫
        let (count, sched) = ctrl.set_busy_guard("up-1", "upload", true);
        assert_eq!(count, 2);
        assert!(sched.is_none());

        // 释放第一个守卫：仍有 1 个守卫，继续保持 HiddenBusy
        let (count, sched) = ctrl.set_busy_guard("rec-1", "recording", false);
        assert_eq!(count, 1);
        assert!(sched.is_none());
        assert_eq!(ctrl.phase(), LifecyclePhase::HiddenBusy);

        // 重复释放已释放的 token 不影响剩余守卫
        let (count, sched) = ctrl.set_busy_guard("rec-1", "recording", false);
        assert_eq!(count, 1);
        assert!(sched.is_none());

        // 释放最后一个守卫：立即补触发一级挂起与长闲置倒计时
        let (count, sched) = ctrl.set_busy_guard("up-1", "upload", false);
        assert_eq!(count, 0);
        let epoch = sched.expect("last guard release should trigger suspend");
        assert_eq!(ctrl.phase(), LifecyclePhase::Suspended);

        // 唤醒后 epoch 失效，旧倒计时不能误销毁窗口
        assert_eq!(ctrl.mark_active(), LifecyclePhase::Suspended);
        assert!(!ctrl.try_commit_destroy(epoch));
        assert_eq!(ctrl.phase(), LifecyclePhase::Active);
    }

    #[test]
    fn updater_refuses_every_activity_token_and_hidden_window(){
        let ctrl=LifecycleController::new(Duration::from_secs(900));
        for kind in ["recording","upload","download","editing"]{
            ctrl.set_busy_guard("active-operation",kind,true);
            assert!(ctrl.while_update_idle(||Ok(())).is_err());
            ctrl.set_busy_guard("active-operation",kind,false);
        }
        assert!(ctrl.while_update_idle(||Ok(())).is_ok());
        ctrl.enter_tray();assert!(ctrl.while_update_idle(||Ok(())).is_err());
    }

    #[test]
    fn idle_destroy_commits_only_when_still_suspended_and_unguarded() {
        let ctrl = LifecycleController::new(Duration::from_millis(20));
        ctrl.report_route("/review/task-42");

        let epoch = ctrl.enter_tray().expect("unguarded tray should suspend");
        assert_eq!(ctrl.phase(), LifecyclePhase::Suspended);
        assert!(ctrl.wait_until_idle_elapsed(epoch));
        assert!(ctrl.try_commit_destroy(epoch));
        assert_eq!(ctrl.phase(), LifecyclePhase::Destroyed);
        // 二级销毁保留最近路由，供唤醒重建恢复
        assert_eq!(ctrl.last_route(), Some("/review/task-42".into()));

        // 退出登录必须清空最近路由与守卫
        ctrl.reset_for_logout();
        assert_eq!(ctrl.last_route(), None);
        assert_eq!(ctrl.busy_count(), 0);
    }
}
