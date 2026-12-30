//! Windows 原生协助界面与桌面环境检测（SI-02C）。
//!
//! 关键安全边界：
//! - 员工确认弹窗与持续状态条全部采用 Windows 原生 Win32 窗口，不依赖 WebView2；
//! - 主窗口隐藏或已二级销毁时仍能独立弹出确认与显示状态条；
//! - 屏幕只读，绝不提前截取缩略图；
//! - 关窗、Esc 或 60 秒倒计时归零一律视为拒绝，不提供“记住同意”；
//! - 只能接受或拒绝原申请。

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
#[cfg(windows)]
mod window;

/// 员工确认弹窗输入上下文。
#[derive(Debug, Clone)]
pub struct InvitePromptData {
    pub control: bool,
    pub extras: Vec<String>,
    pub admin_display_name: String,
    pub admin_device_name: String,
    pub admin_ip: Option<String>,
    pub reason_label: String,
    pub reason_note: Option<String>,
    pub deadline: Instant,
    pub screen_label: String,
}

/// 员工原生确认决定结果。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PromptDecision {
    Reject,
    Accept,
    Timeout,
    CancelledExternally,
}

/// 员工持续状态条显示数据。
#[derive(Debug, Clone)]
pub struct StatusBarSnapshot {
    pub active_media: Vec<String>,
    pub extras: Vec<String>,
    pub admin_display_name: String,
    pub granted_mode: String, // "view_only" | "control"
    pub screen_label: String,
    pub screen_id: String,
    pub elapsed_seconds: Option<i64>,
}

/// 状态条用户操作回调动作。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StatusBarAction {
    Revoke(&'static str),
    DowngradeToViewOnly,
    EndSession,
}

/// 检测当前是否处于锁屏或 UAC 安全桌面（普通用户进程无法打开安全输入桌面）。
pub fn is_screen_locked_or_secure_desktop() -> bool {
    #[cfg(windows)]
    {
        use windows::Win32::System::StationsAndDesktops::{
            CloseDesktop, GetUserObjectInformationW, OpenInputDesktop, DESKTOP_ACCESS_FLAGS,
            UOI_NAME,
        };
        unsafe {
            // DESKTOP_READOBJECTS (0x0001) 即可探测；若系统切至 Winlogon/UAC 安全桌面将返回失败。
            match OpenInputDesktop(Default::default(), false, DESKTOP_ACCESS_FLAGS(0x0001)) {
                Ok(hdesk) => {
                    let mut buf = [0u16; 128];
                    let mut needed = 0u32;
                    let ok = GetUserObjectInformationW(
                        windows::Win32::Foundation::HANDLE(hdesk.0),
                        UOI_NAME,
                        Some(buf.as_mut_ptr() as *mut _),
                        (buf.len() * 2) as u32,
                        Some(&mut needed),
                    )
                    .is_ok();
                    let _ = CloseDesktop(hdesk);
                    if !ok {
                        return true;
                    }
                    let end = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
                    let name = String::from_utf16_lossy(&buf[..end]);
                    !name.eq_ignore_ascii_case("Default")
                }
                Err(_) => true,
            }
        }
    }
    #[cfg(not(windows))]
    {
        false
    }
}

/// 检测当前键鼠空闲秒数（基于 Win32 `GetLastInputInfo`，用于 5 分钟空闲提醒）。
pub fn local_idle_seconds() -> u64 {
    #[cfg(windows)]
    {
        use windows::Win32::System::SystemInformation::GetTickCount;
        use windows::Win32::UI::Input::KeyboardAndMouse::{GetLastInputInfo, LASTINPUTINFO};
        unsafe {
            let mut info = LASTINPUTINFO {
                cbSize: std::mem::size_of::<LASTINPUTINFO>() as u32,
                dwTime: 0,
            };
            if GetLastInputInfo(&mut info).as_bool() {
                let now = GetTickCount();
                let diff_ms = now.wrapping_sub(info.dwTime);
                return (diff_ms / 1000) as u64;
            }
        }
    }
    u64::MAX
}

#[derive(Clone)]
pub(super) struct Feedback {
    pub admin: String,
    pub device: String,
    pub category: String,
    pub reason: String,
    // 启动受管组件时会消费本机同意凭据。结果窗只保留核准事实，不能用它重新授权。
    pub accepted: bool,
    pub elapsed: Option<i64>,
}

impl Feedback {
    fn description(&self) -> String {
        if self.elapsed.is_some() {
            return format!("已停止共享。{}无法再查看或操作你的电脑。", self.admin);
        }
        // 首帧可能早于双方接通回执。没有计时不能证明对方没看到画面。
        if self.accepted {
            return "你已同意，但未确认接通。对方可能已看到你的屏幕。".into();
        }
        match self.reason.as_str() {
            "target_rejected" | "admin_cancelled" | "invite_expired" => "你的屏幕没有共享。".into(),
            _ => "本次连接已停止。".into(),
        }
    }
}

pub(super) fn duration_text(seconds: i64) -> String {
    let n = seconds.max(0);
    format!("{:02}:{:02}:{:02}", n / 3600, n / 60 % 60, n % 60)
}

pub fn show_employee_confirm_dialog(
    prompt: InvitePromptData,
    cancel: Arc<AtomicBool>,
) -> PromptDecision {
    #[cfg(windows)]
    return window::dialog(window::View::Invite(prompt), cancel);
    #[cfg(not(windows))]
    {
        let _ = (prompt, cancel);
        PromptDecision::Reject
    }
}

pub(super) fn show_feedback(data: Feedback, cancel: Arc<AtomicBool>) {
    #[cfg(windows)]
    std::thread::spawn(move || {
        window::dialog(window::View::Result(data), cancel);
    });
    #[cfg(not(windows))]
    let _ = (data, cancel);
}

pub(super) fn show_idle_confirm_dialog(
    snapshot: StatusBarSnapshot,
    cancel: Arc<AtomicBool>,
    deadline: Instant,
) -> PromptDecision {
    #[cfg(windows)]
    return window::dialog(window::View::Idle(snapshot, deadline), cancel);
    #[cfg(not(windows))]
    {
        let _ = (snapshot, cancel, deadline);
        PromptDecision::Reject
    }
}

pub struct StatusBarHandle {
    state: Arc<Mutex<StatusBarSnapshot>>,
    stop_flag: Arc<AtomicBool>,
    #[cfg(windows)]
    hwnd: Arc<std::sync::atomic::AtomicIsize>,
}

pub(super) type MediaListener = Box<dyn Fn(&str, bool) -> bool + Send + Sync>;

impl StatusBarHandle {
    pub fn show(
        initial: StatusBarSnapshot,
        on_action: impl Fn(StatusBarAction) + Send + Sync + 'static,
    ) -> Self {
        let state = Arc::new(Mutex::new(initial));
        let stop_flag = Arc::new(AtomicBool::new(false));
        #[cfg(windows)]
        let hwnd = Arc::new(std::sync::atomic::AtomicIsize::new(0));
        #[cfg(windows)]
        {
            let view = window::View::Bar(state.clone(), Arc::new(on_action));
            let ready = hwnd.clone();
            let stop = stop_flag.clone();
            std::thread::spawn(move || {
                window::run_bar(view, stop.clone(), &ready);
                stop.store(true, Ordering::Release);
            });
        }
        #[cfg(not(windows))]
        let _ = on_action;
        Self {
            state,
            stop_flag,
            #[cfg(windows)]
            hwnd,
        }
    }

    pub fn visible(&self) -> bool {
        #[cfg(windows)]
        return !self.stop_flag.load(Ordering::Acquire)
            && window::visible(self.hwnd.load(Ordering::Acquire));
        #[cfg(not(windows))]
        false
    }

    pub fn wait_visible(&self) -> bool {
        let deadline = Instant::now() + Duration::from_secs(2);
        while Instant::now() < deadline && !self.stop_flag.load(Ordering::Acquire) {
            if self.visible() {
                return true;
            }
            std::thread::sleep(Duration::from_millis(25));
        }
        false
    }

    pub(super) fn media_listener(&self) -> MediaListener {
        let state = self.state.clone();
        let stop = self.stop_flag.clone();
        #[cfg(windows)]
        let hwnd = self.hwnd.clone();
        Box::new(move |item, active| {
            #[cfg(windows)]
            if active && !window::visible(hwnd.load(Ordering::Acquire)) {
                return false;
            }
            let Ok(mut s) = state.lock() else {
                return false;
            };
            if !matches!(item, "system_audio" | "microphone" | "display_settings")
                || stop.load(Ordering::Acquire)
                || (active
                    && (!s.extras.iter().any(|e| e == item)
                        || (item != "system_audio" && s.granted_mode != "control")))
            {
                return false;
            }
            s.active_media.retain(|e| e != item);
            if active {
                s.active_media.push(item.into());
            }
            drop(s);
            #[cfg(windows)]
            window::refresh(hwnd.load(Ordering::Acquire));
            true
        })
    }

    pub fn update(&self, mut snapshot: StatusBarSnapshot) {
        if let Ok(mut g) = self.state.lock() {
            // 续期只更新授权，声音等是否在用由当前本机进程即时回报。
            snapshot.active_media = g
                .active_media
                .iter()
                .filter(|e| {
                    snapshot.extras.contains(e)
                        && (snapshot.granted_mode == "control" || *e == "system_audio")
                })
                .cloned()
                .collect();
            *g = snapshot;
        }
        #[cfg(windows)]
        window::refresh(self.hwnd.load(Ordering::Acquire));
    }

    pub fn close(&self) {
        self.stop_flag.store(true, Ordering::Release);
        #[cfg(windows)]
        window::refresh(self.hwnd.load(Ordering::Acquire));
    }
}

impl Drop for StatusBarHandle {
    fn drop(&mut self) {
        self.close();
    }
}
