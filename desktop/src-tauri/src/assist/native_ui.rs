//! Windows 原生协助界面与桌面环境检测（SI-02C）。
//!
//! 关键安全边界：
//! - 员工确认弹窗与持续状态条全部采用 Windows 原生 Win32 窗口，不依赖 WebView2；
//! - 主窗口隐藏或已二级销毁时仍能独立弹出确认与显示状态条；
//! - 选屏仅展示编号与分辨率，绝不提前截取缩略图；
//! - 关窗、Esc 或 60 秒倒计时归零一律视为拒绝，不提供“记住同意”；
//! - 仅申请查看时完全隐藏“允许查看和操作”按钮。

use crate::assist::component::DisplayInfo;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

/// 员工确认弹窗输入上下文。
#[derive(Debug, Clone)]
pub struct InvitePromptData {
    pub session_id: String,
    pub admin_display_name: String,
    pub admin_device_name: String,
    pub admin_ip: Option<String>,
    pub requested_mode: String, // "view_only" | "control"
    pub reason_label: String,
    pub reason_note: Option<String>,
    pub remaining_seconds: u32,
    pub max_minutes: u32,
    pub displays: Vec<DisplayInfo>,
}

/// 员工原生确认决定结果。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PromptDecision {
    Reject,
    Accept {
        granted_mode: String, // "view_only" | "control"
        screen_id: String,
        screen_label: String,
    },
    Timeout,
    CancelledExternally,
}

/// 员工持续状态条显示数据。
#[derive(Debug, Clone)]
pub struct StatusBarSnapshot {
    pub admin_display_name: String,
    pub granted_mode: String, // "view_only" | "control"
    pub screen_label: String,
    pub remaining_seconds: i64,
}

/// 状态条用户操作回调动作。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StatusBarAction {
    DowngradeToViewOnly,
    EndSession,
}

/// 枚举当前本机显示器（仅编号与分辨率，不截屏、不生成缩略图）。
pub fn enumerate_displays() -> Vec<DisplayInfo> {
    #[cfg(windows)]
    {
        use windows::core::BOOL;
        use windows::Win32::Foundation::{LPARAM, RECT};
        use windows::Win32::Graphics::Gdi::{
            EnumDisplayMonitors, GetMonitorInfoW, HDC, HMONITOR, MONITORINFOEXW,
        };

        unsafe extern "system" fn callback(
            hmon: HMONITOR,
            _hdc: HDC,
            _rect: *mut RECT,
            data: LPARAM,
        ) -> BOOL {
            let list = &mut *(data.0 as *mut Vec<DisplayInfo>);
            let mut info = MONITORINFOEXW::default();
            info.monitorInfo.cbSize = std::mem::size_of::<MONITORINFOEXW>() as u32;
            if GetMonitorInfoW(hmon, &mut info.monitorInfo as *mut _ as *mut _).as_bool() {
                let r = info.monitorInfo.rcMonitor;
                let width = (r.right - r.left).max(1) as u32;
                let height = (r.bottom - r.top).max(1) as u32;
                let is_primary = (info.monitorInfo.dwFlags & 1) != 0;
                let idx = list.len() + 1;
                let label = if is_primary {
                    format!("显示器 {idx}（主屏 · {width}×{height}）")
                } else {
                    format!("显示器 {idx}（{width}×{height}）")
                };
                list.push(DisplayInfo {
                    screen_id: format!("display-{idx}"),
                    label,
                    width,
                    height,
                    scale_percent: 100,
                    is_primary,
                });
            }
            BOOL(1)
        }

        let mut list: Vec<DisplayInfo> = Vec::new();
        unsafe {
            let _ = EnumDisplayMonitors(
                None,
                None,
                Some(callback),
                LPARAM(&mut list as *mut Vec<DisplayInfo> as isize),
            );
        }
        if !list.is_empty() {
            return list;
        }
    }

    vec![DisplayInfo {
        screen_id: "display-1".into(),
        label: "显示器 1（主屏 · 1920×1080）".into(),
        width: 1920,
        height: 1080,
        scale_percent: 100,
        is_primary: true,
    }]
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
    0
}

/// 阻塞展示 Windows 原生员工确认弹窗，返回员工选择或超时/外部撤回结果。
pub fn show_employee_confirm_dialog(
    prompt: InvitePromptData,
    cancel_flag: Arc<AtomicBool>,
) -> PromptDecision {
    #[cfg(windows)]
    {
        win32_ui::run_confirm_dialog(prompt, cancel_flag)
    }
    #[cfg(not(windows))]
    {
        let _ = (prompt, cancel_flag);
        PromptDecision::Reject
    }
}

/// 员工持续顶置状态条句柄：支持更新文字/剩余时间/模式，并能被主动关闭。
pub struct StatusBarHandle {
    state: Arc<Mutex<StatusBarSnapshot>>,
    stop_flag: Arc<AtomicBool>,
    #[cfg(windows)]
    hwnd_raw: Arc<Mutex<isize>>,
}

impl StatusBarHandle {
    pub fn show(
        initial: StatusBarSnapshot,
        on_action: impl Fn(StatusBarAction) + Send + Sync + 'static,
    ) -> Self {
        let state = Arc::new(Mutex::new(initial));
        let stop_flag = Arc::new(AtomicBool::new(false));
        #[cfg(windows)]
        let hwnd_raw = Arc::new(Mutex::new(0isize));

        #[cfg(windows)]
        {
            let st = state.clone();
            let stop = stop_flag.clone();
            let hwnd_slot = hwnd_raw.clone();
            std::thread::spawn(move || {
                win32_ui::run_status_bar(st, stop, hwnd_slot, Arc::new(on_action));
            });
        }
        #[cfg(not(windows))]
        {
            let _ = on_action;
        }

        Self {
            state,
            stop_flag,
            #[cfg(windows)]
            hwnd_raw,
        }
    }

    pub fn update(&self, snapshot: StatusBarSnapshot) {
        if let Ok(mut g) = self.state.lock() {
            *g = snapshot;
        }
        #[cfg(windows)]
        {
            if let Ok(raw) = self.hwnd_raw.lock() {
                if *raw != 0 {
                    win32_ui::notify_status_bar_refresh(*raw);
                }
            }
        }
    }

    pub fn close(&self) {
        self.stop_flag.store(true, Ordering::SeqCst);
        #[cfg(windows)]
        {
            if let Ok(raw) = self.hwnd_raw.lock() {
                if *raw != 0 {
                    win32_ui::close_hwnd(*raw);
                }
            }
        }
    }
}

impl Drop for StatusBarHandle {
    fn drop(&mut self) {
        self.close();
    }
}

/// 空闲 5 分钟后的原生 30 秒确认弹窗：用户点击“继续协助”返回 true，超时或拒绝返回 false。
pub fn show_idle_confirm_dialog(cancel_flag: Arc<AtomicBool>, confirm_seconds: u32) -> bool {
    #[cfg(windows)]
    {
        win32_ui::run_idle_dialog(cancel_flag, confirm_seconds)
    }
    #[cfg(not(windows))]
    {
        let _ = (cancel_flag, confirm_seconds);
        false
    }
}

#[cfg(windows)]
mod win32_ui {
    use super::*;
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use windows::core::PCWSTR;
    use windows::Win32::Foundation::{COLORREF, HINSTANCE, HWND, LPARAM, LRESULT, WPARAM};
    use windows::Win32::Graphics::Gdi::{
        CreateFontW, CreateSolidBrush, DeleteObject, GetStockObject, FONT_CHARSET,
        FONT_CLIP_PRECISION, FONT_OUTPUT_PRECISION, FONT_QUALITY, HFONT, DEFAULT_GUI_FONT,
    };
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::UI::Input::KeyboardAndMouse::VK_ESCAPE;
    use windows::Win32::UI::WindowsAndMessaging::{
        CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetMessageW,
        GetSystemMetrics, GetWindowLongPtrW, KillTimer, LoadCursorW, PostMessageW,
        PostQuitMessage, RegisterClassW, SendMessageW, SetForegroundWindow, SetTimer,
        SetWindowLongPtrW, SetWindowTextW, ShowWindow, TranslateMessage, BM_CLICK, BS_DEFPUSHBUTTON,
        BS_PUSHBUTTON, CBS_DROPDOWNLIST, CBS_HASSTRINGS, CB_ADDSTRING, CB_GETCURSEL, CB_SETCURSEL,
        CS_HREDRAW, CS_VREDRAW, GWLP_USERDATA, IDC_ARROW, MSG, SM_CXSCREEN, SM_CYSCREEN, SW_SHOW,
        WM_CLOSE, WM_COMMAND, WM_DESTROY, WM_KEYDOWN, WM_SETFONT, WM_TIMER, WM_USER,
        WNDCLASSW, WS_BORDER, WS_CAPTION, WS_CHILD, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_POPUP,
        WS_SYSMENU, WS_TABSTOP, WS_VISIBLE, WS_VSCROLL,
    };

    const ID_COMBO_SCREEN: usize = 1001;
    const ID_BTN_REJECT: usize = 1002;
    const ID_BTN_VIEW: usize = 1003;
    const ID_BTN_CONTROL: usize = 1004;
    const ID_LABEL_COUNTDOWN: usize = 1005;
    const TIMER_COUNTDOWN: usize = 2001;

    const ID_BAR_TEXT: usize = 3001;
    const ID_BAR_DOWNGRADE: usize = 3002;
    const ID_BAR_END: usize = 3003;
    const WM_APP_REFRESH_BAR: u32 = WM_USER + 41;

    const ID_IDLE_CONTINUE: usize = 4001;
    const ID_IDLE_END: usize = 4002;
    const ID_IDLE_TEXT: usize = 4003;

    fn to_wide(s: &str) -> Vec<u16> {
        OsStr::new(s).encode_wide().chain(std::iter::once(0)).collect()
    }

    fn create_ui_font(height: i32, weight: i32) -> HFONT {
        let face = to_wide("Microsoft YaHei UI");
        unsafe {
            let f = CreateFontW(
                height,
                0,
                0,
                0,
                weight,
                0,
                0,
                0,
                FONT_CHARSET(1),
                FONT_OUTPUT_PRECISION(0),
                FONT_CLIP_PRECISION(0),
                FONT_QUALITY(5),
                0,
                PCWSTR(face.as_ptr()),
            );
            if f.0.is_null() {
                HFONT(GetStockObject(DEFAULT_GUI_FONT).0)
            } else {
                f
            }
        }
    }

    fn set_font(hwnd: HWND, font: HFONT) {
        unsafe {
            let _ = SendMessageW(hwnd, WM_SETFONT, Some(WPARAM(font.0 as usize)), Some(LPARAM(1)));
        }
    }

    struct ConfirmCtx {
        prompt: InvitePromptData,
        cancel_flag: Arc<AtomicBool>,
        remaining: u32,
        decision: PromptDecision,
        combo_hwnd: HWND,
        countdown_hwnd: HWND,
    }

    unsafe extern "system" fn confirm_wndproc(
        hwnd: HWND,
        msg: u32,
        wparam: WPARAM,
        lparam: LPARAM,
    ) -> LRESULT {
        let ptr = GetWindowLongPtrW(hwnd, GWLP_USERDATA) as *mut ConfirmCtx;
        match msg {
            WM_TIMER if wparam.0 == TIMER_COUNTDOWN && !ptr.is_null() => {
                let ctx = &mut *ptr;
                if ctx.cancel_flag.load(Ordering::SeqCst) {
                    ctx.decision = PromptDecision::CancelledExternally;
                    let _ = DestroyWindow(hwnd);
                    return LRESULT(0);
                }
                if ctx.remaining <= 1 {
                    ctx.decision = PromptDecision::Timeout;
                    let _ = DestroyWindow(hwnd);
                    return LRESULT(0);
                }
                ctx.remaining -= 1;
                let text = to_wide(&format!(
                    "{} 秒未回应将自动拒绝。最长 {} 分钟，可随时结束。",
                    ctx.remaining, ctx.prompt.max_minutes
                ));
                let _ = SetWindowTextW(ctx.countdown_hwnd, PCWSTR(text.as_ptr()));
                LRESULT(0)
            }
            WM_KEYDOWN if wparam.0 == VK_ESCAPE.0 as usize && !ptr.is_null() => {
                let ctx = &mut *ptr;
                ctx.decision = PromptDecision::Reject;
                let _ = DestroyWindow(hwnd);
                LRESULT(0)
            }
            WM_COMMAND if !ptr.is_null() => {
                let id = wparam.0 & 0xFFFF;
                let ctx = &mut *ptr;
                match id {
                    ID_BTN_REJECT => {
                        ctx.decision = PromptDecision::Reject;
                        let _ = DestroyWindow(hwnd);
                        LRESULT(0)
                    }
                    ID_BTN_VIEW | ID_BTN_CONTROL => {
                        let sel = SendMessageW(ctx.combo_hwnd, CB_GETCURSEL, None, None).0;
                        let idx = if sel >= 0 && (sel as usize) < ctx.prompt.displays.len() {
                            sel as usize
                        } else {
                            0
                        };
                        let disp = &ctx.prompt.displays[idx];
                        let mode = if id == ID_BTN_CONTROL && ctx.prompt.requested_mode == "control" {
                            "control"
                        } else {
                            "view_only"
                        };
                        ctx.decision = PromptDecision::Accept {
                            granted_mode: mode.into(),
                            screen_id: disp.screen_id.clone(),
                            screen_label: disp.label.clone(),
                        };
                        let _ = DestroyWindow(hwnd);
                        LRESULT(0)
                    }
                    _ => DefWindowProcW(hwnd, msg, wparam, lparam),
                }
            }
            WM_CLOSE => {
                if !ptr.is_null() {
                    let ctx = &mut *ptr;
                    if matches!(ctx.decision, PromptDecision::Reject) {
                        ctx.decision = PromptDecision::Reject;
                    }
                }
                let _ = DestroyWindow(hwnd);
                LRESULT(0)
            }
            WM_DESTROY => {
                let _ = KillTimer(Some(hwnd), TIMER_COUNTDOWN);
                PostQuitMessage(0);
                LRESULT(0)
            }
            _ => DefWindowProcW(hwnd, msg, wparam, lparam),
        }
    }

    pub fn run_confirm_dialog(
        prompt: InvitePromptData,
        cancel_flag: Arc<AtomicBool>,
    ) -> PromptDecision {
        if cancel_flag.load(Ordering::SeqCst) {
            return PromptDecision::CancelledExternally;
        }
        unsafe {
            let hinst = HINSTANCE(GetModuleHandleW(None).unwrap_or_default().0);
            let class_name = to_wide("ShangHengAssistConfirmWnd");
            let bg_brush = CreateSolidBrush(COLORREF(0x00F9F6F3)); // 浅冷灰 #F3F6F9
            let wc = WNDCLASSW {
                style: CS_HREDRAW | CS_VREDRAW,
                lpfnWndProc: Some(confirm_wndproc),
                hInstance: hinst,
                hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
                hbrBackground: bg_brush,
                lpszClassName: PCWSTR(class_name.as_ptr()),
                ..Default::default()
            };
            let _ = RegisterClassW(&wc);

            let width = 500;
            let height = 310;
            let sx = GetSystemMetrics(SM_CXSCREEN);
            let sy = GetSystemMetrics(SM_CYSCREEN);
            let x = (sx - width) / 2;
            let y = (sy - height) / 2;

            let title = to_wide("商衡 SI · 远程协助请求");
            let Ok(hwnd) = CreateWindowExW(
                WS_EX_TOPMOST,
                PCWSTR(class_name.as_ptr()),
                PCWSTR(title.as_ptr()),
                WS_CAPTION | WS_SYSMENU | WS_VISIBLE,
                x,
                y,
                width,
                height,
                None,
                None,
                Some(hinst),
                None,
            ) else {
                let _ = DeleteObject(bg_brush.into());
                return PromptDecision::Reject;
            };

            let font_title = create_ui_font(-17, 700);
            let font_body = create_ui_font(-14, 400);

            let perm_text = if prompt.requested_mode == "control" {
                "查看屏幕并操作鼠标、键盘"
            } else {
                "仅查看屏幕（不含鼠标、键盘操作）"
            };
            let note_part = prompt
                .reason_note
                .as_deref()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(|s| format!("（说明：{s}）"))
                .unwrap_or_default();
            let ip_part = prompt
                .admin_ip
                .as_deref()
                .map(|s| format!(" · {s}"))
                .unwrap_or_default();

            let body_text = format!(
                "系统管理员 {}（{}{}）希望协助处理「{}」{}，申请{}。\r\n请选择共享的显示器：",
                prompt.admin_display_name,
                prompt.admin_device_name,
                ip_part,
                prompt.reason_label,
                note_part,
                perm_text,
            );

            let static_cls = to_wide("STATIC");
            let combo_cls = to_wide("COMBOBOX");
            let btn_cls = to_wide("BUTTON");

            let h_title = CreateWindowExW(
                Default::default(),
                PCWSTR(static_cls.as_ptr()),
                PCWSTR(to_wide("商衡 SI · 远程协助请求").as_ptr()),
                WS_CHILD | WS_VISIBLE,
                22,
                16,
                446,
                26,
                Some(hwnd),
                None,
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_title, font_title);

            let h_body = CreateWindowExW(
                Default::default(),
                PCWSTR(static_cls.as_ptr()),
                PCWSTR(to_wide(&body_text).as_ptr()),
                WS_CHILD | WS_VISIBLE,
                22,
                48,
                446,
                64,
                Some(hwnd),
                None,
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_body, font_body);

            let h_combo = CreateWindowExW(
                Default::default(),
                PCWSTR(combo_cls.as_ptr()),
                PCWSTR::null(),
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_VSCROLL | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(CBS_DROPDOWNLIST as u32 | CBS_HASSTRINGS as u32),
                22,
                118,
                446,
                140,
                Some(hwnd),
                Some(windows::Win32::UI::WindowsAndMessaging::HMENU(ID_COMBO_SCREEN as *mut _)),
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_combo, font_body);
            for d in &prompt.displays {
                let w = to_wide(&d.label);
                let _ = SendMessageW(h_combo, CB_ADDSTRING, None, Some(LPARAM(w.as_ptr() as isize)));
            }
            let _ = SendMessageW(h_combo, CB_SETCURSEL, Some(WPARAM(0)), None);

            let countdown_text = format!(
                "{} 秒未回应将自动拒绝。最长 {} 分钟，可随时结束。",
                prompt.remaining_seconds, prompt.max_minutes
            );
            let h_count = CreateWindowExW(
                Default::default(),
                PCWSTR(static_cls.as_ptr()),
                PCWSTR(to_wide(&countdown_text).as_ptr()),
                WS_CHILD | WS_VISIBLE,
                22,
                158,
                446,
                40,
                Some(hwnd),
                Some(windows::Win32::UI::WindowsAndMessaging::HMENU(ID_LABEL_COUNTDOWN as *mut _)),
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_count, font_body);

            // 按钮行：拒绝（默认焦点）、仅允许查看；仅当申请 control 时才渲染“允许查看和操作”
            let allow_control = prompt.requested_mode == "control";
            let h_reject = CreateWindowExW(
                Default::default(),
                PCWSTR(btn_cls.as_ptr()),
                PCWSTR(to_wide("拒绝").as_ptr()),
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(BS_DEFPUSHBUTTON as u32),
                22,
                214,
                104,
                34,
                Some(hwnd),
                Some(windows::Win32::UI::WindowsAndMessaging::HMENU(ID_BTN_REJECT as *mut _)),
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_reject, font_body);

            let view_x = if allow_control { 142 } else { 328 };
            let h_view = CreateWindowExW(
                Default::default(),
                PCWSTR(btn_cls.as_ptr()),
                PCWSTR(to_wide("仅允许查看").as_ptr()),
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(BS_PUSHBUTTON as u32),
                view_x,
                214,
                140,
                34,
                Some(hwnd),
                Some(windows::Win32::UI::WindowsAndMessaging::HMENU(ID_BTN_VIEW as *mut _)),
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_view, font_body);

            if allow_control {
                let h_ctrl = CreateWindowExW(
                    Default::default(),
                    PCWSTR(btn_cls.as_ptr()),
                    PCWSTR(to_wide("允许查看和操作").as_ptr()),
                    WS_CHILD | WS_VISIBLE | WS_TABSTOP | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(BS_PUSHBUTTON as u32),
                    298,
                    214,
                    170,
                    34,
                    Some(hwnd),
                    Some(windows::Win32::UI::WindowsAndMessaging::HMENU(ID_BTN_CONTROL as *mut _)),
                    Some(hinst),
                    None,
                )
                .unwrap_or_default();
                set_font(h_ctrl, font_body);
            }

            let remaining = prompt.remaining_seconds.max(1);
            let mut ctx = Box::new(ConfirmCtx {
                prompt,
                cancel_flag,
                remaining,
                decision: PromptDecision::Reject,
                combo_hwnd: h_combo,
                countdown_hwnd: h_count,
            });
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, (&mut *ctx) as *mut ConfirmCtx as isize);
            let _ = SetTimer(Some(hwnd), TIMER_COUNTDOWN, 1000, None);
            let _ = ShowWindow(hwnd, SW_SHOW);
            let _ = SetForegroundWindow(hwnd);

            let mut msg = MSG::default();
            while GetMessageW(&mut msg, None, 0, 0).as_bool() {
                if msg.message == WM_KEYDOWN && msg.wParam.0 == VK_ESCAPE.0 as usize {
                    let _ = PostMessageW(Some(hwnd), WM_COMMAND, WPARAM(ID_BTN_REJECT), LPARAM(0));
                    continue;
                }
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }

            let result = ctx.decision.clone();
            let _ = DeleteObject(font_title.into());
            let _ = DeleteObject(font_body.into());
            let _ = DeleteObject(bg_brush.into());
            result
        }
    }

    struct StatusBarCtx {
        state: Arc<Mutex<StatusBarSnapshot>>,
        stop_flag: Arc<AtomicBool>,
        on_action: Arc<dyn Fn(StatusBarAction) + Send + Sync>,
        text_hwnd: HWND,
        downgrade_hwnd: HWND,
    }

    fn format_bar_text(s: &StatusBarSnapshot) -> String {
        let mode_label = if s.granted_mode == "control" {
            "查看和操作"
        } else {
            "仅查看"
        };
        let rem = s.remaining_seconds.max(0);
        let mins = rem / 60;
        let secs = rem % 60;
        format!(
            "远程协助进行中 · {} · {} · {} · 剩余 {:02}:{:02}",
            s.admin_display_name, mode_label, s.screen_label, mins, secs
        )
    }

    unsafe extern "system" fn status_bar_wndproc(
        hwnd: HWND,
        msg: u32,
        wparam: WPARAM,
        lparam: LPARAM,
    ) -> LRESULT {
        let ptr = GetWindowLongPtrW(hwnd, GWLP_USERDATA) as *mut StatusBarCtx;
        match msg {
            WM_APP_REFRESH_BAR if !ptr.is_null() => {
                let ctx = &mut *ptr;
                if ctx.stop_flag.load(Ordering::SeqCst) {
                    let _ = DestroyWindow(hwnd);
                    return LRESULT(0);
                }
                if let Ok(snap) = ctx.state.lock() {
                    let txt = to_wide(&format_bar_text(&snap));
                    let _ = SetWindowTextW(ctx.text_hwnd, PCWSTR(txt.as_ptr()));
                    let show_downgrade = snap.granted_mode == "control";
                    let _ = ShowWindow(
                        ctx.downgrade_hwnd,
                        if show_downgrade {
                            SW_SHOW
                        } else {
                            windows::Win32::UI::WindowsAndMessaging::SW_HIDE
                        },
                    );
                }
                LRESULT(0)
            }
            WM_COMMAND if !ptr.is_null() => {
                let id = wparam.0 & 0xFFFF;
                let ctx = &mut *ptr;
                match id {
                    ID_BAR_DOWNGRADE => {
                        (ctx.on_action)(StatusBarAction::DowngradeToViewOnly);
                        LRESULT(0)
                    }
                    ID_BAR_END => {
                        (ctx.on_action)(StatusBarAction::EndSession);
                        LRESULT(0)
                    }
                    _ => DefWindowProcW(hwnd, msg, wparam, lparam),
                }
            }
            WM_CLOSE => {
                // 不允许对端或误关闭隐藏状态条：只有点击“结束协助”或外部 stop_flag 才关闭
                if !ptr.is_null() {
                    let ctx = &mut *ptr;
                    if ctx.stop_flag.load(Ordering::SeqCst) {
                        let _ = DestroyWindow(hwnd);
                    } else {
                        (ctx.on_action)(StatusBarAction::EndSession);
                    }
                }
                LRESULT(0)
            }
            WM_DESTROY => {
                PostQuitMessage(0);
                LRESULT(0)
            }
            _ => DefWindowProcW(hwnd, msg, wparam, lparam),
        }
    }

    pub fn run_status_bar(
        state: Arc<Mutex<StatusBarSnapshot>>,
        stop_flag: Arc<AtomicBool>,
        hwnd_slot: Arc<Mutex<isize>>,
        on_action: Arc<dyn Fn(StatusBarAction) + Send + Sync>,
    ) {
        unsafe {
            let hinst = HINSTANCE(GetModuleHandleW(None).unwrap_or_default().0);
            let class_name = to_wide("ShangHengAssistStatusBarWnd");
            let bg_brush = CreateSolidBrush(COLORREF(0x00768A07)); // 衡青 #078A76 (BGR)
            let wc = WNDCLASSW {
                style: CS_HREDRAW | CS_VREDRAW,
                lpfnWndProc: Some(status_bar_wndproc),
                hInstance: hinst,
                hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
                hbrBackground: bg_brush,
                lpszClassName: PCWSTR(class_name.as_ptr()),
                ..Default::default()
            };
            let _ = RegisterClassW(&wc);

            let width = 760;
            let height = 42;
            let sx = GetSystemMetrics(SM_CXSCREEN);
            let x = (sx - width) / 2;

            let Ok(hwnd) = CreateWindowExW(
                WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
                PCWSTR(class_name.as_ptr()),
                PCWSTR(to_wide("商衡 SI · 远程协助进行中").as_ptr()),
                WS_POPUP | WS_BORDER | WS_VISIBLE,
                x,
                0,
                width,
                height,
                None,
                None,
                Some(hinst),
                None,
            ) else {
                let _ = DeleteObject(bg_brush.into());
                return;
            };

            if let Ok(mut slot) = hwnd_slot.lock() {
                *slot = hwnd.0 as isize;
            }

            let font = create_ui_font(-14, 600);
            let static_cls = to_wide("STATIC");
            let btn_cls = to_wide("BUTTON");

            let init_snap = state.lock().map(|g| g.clone()).unwrap_or(StatusBarSnapshot {
                admin_display_name: "管理员".into(),
                granted_mode: "view_only".into(),
                screen_label: "显示器 1".into(),
                remaining_seconds: 1800,
            });

            let h_text = CreateWindowExW(
                Default::default(),
                PCWSTR(static_cls.as_ptr()),
                PCWSTR(to_wide(&format_bar_text(&init_snap)).as_ptr()),
                WS_CHILD | WS_VISIBLE,
                14,
                11,
                530,
                22,
                Some(hwnd),
                Some(windows::Win32::UI::WindowsAndMessaging::HMENU(ID_BAR_TEXT as *mut _)),
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_text, font);

            let h_down = CreateWindowExW(
                Default::default(),
                PCWSTR(btn_cls.as_ptr()),
                PCWSTR(to_wide("收回控制").as_ptr()),
                WS_CHILD | WS_VISIBLE | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(BS_PUSHBUTTON as u32),
                554,
                7,
                92,
                28,
                Some(hwnd),
                Some(windows::Win32::UI::WindowsAndMessaging::HMENU(ID_BAR_DOWNGRADE as *mut _)),
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_down, font);
            if init_snap.granted_mode != "control" {
                let _ = ShowWindow(h_down, windows::Win32::UI::WindowsAndMessaging::SW_HIDE);
            }

            let h_end = CreateWindowExW(
                Default::default(),
                PCWSTR(btn_cls.as_ptr()),
                PCWSTR(to_wide("结束协助").as_ptr()),
                WS_CHILD | WS_VISIBLE | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(BS_PUSHBUTTON as u32),
                654,
                7,
                92,
                28,
                Some(hwnd),
                Some(windows::Win32::UI::WindowsAndMessaging::HMENU(ID_BAR_END as *mut _)),
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_end, font);

            let mut ctx = Box::new(StatusBarCtx {
                state,
                stop_flag,
                on_action,
                text_hwnd: h_text,
                downgrade_hwnd: h_down,
            });
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, (&mut *ctx) as *mut StatusBarCtx as isize);
            let _ = ShowWindow(hwnd, SW_SHOW);

            let mut msg = MSG::default();
            while GetMessageW(&mut msg, None, 0, 0).as_bool() {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }

            if let Ok(mut slot) = hwnd_slot.lock() {
                *slot = 0;
            }
            let _ = DeleteObject(font.into());
            let _ = DeleteObject(bg_brush.into());
        }
    }

    pub fn notify_status_bar_refresh(hwnd_raw: isize) {
        unsafe {
            let _ = PostMessageW(
                Some(HWND(hwnd_raw as *mut _)),
                WM_APP_REFRESH_BAR,
                WPARAM(0),
                LPARAM(0),
            );
        }
    }

    pub fn close_hwnd(hwnd_raw: isize) {
        unsafe {
            let _ = PostMessageW(Some(HWND(hwnd_raw as *mut _)), WM_CLOSE, WPARAM(0), LPARAM(0));
        }
    }

    struct IdleCtx {
        cancel_flag: Arc<AtomicBool>,
        remaining: u32,
        keep_going: bool,
        text_hwnd: HWND,
    }

    unsafe extern "system" fn idle_wndproc(
        hwnd: HWND,
        msg: u32,
        wparam: WPARAM,
        lparam: LPARAM,
    ) -> LRESULT {
        let ptr = GetWindowLongPtrW(hwnd, GWLP_USERDATA) as *mut IdleCtx;
        match msg {
            WM_TIMER if wparam.0 == TIMER_COUNTDOWN && !ptr.is_null() => {
                let ctx = &mut *ptr;
                if ctx.cancel_flag.load(Ordering::SeqCst) || ctx.remaining <= 1 {
                    ctx.keep_going = false;
                    let _ = DestroyWindow(hwnd);
                    return LRESULT(0);
                }
                ctx.remaining -= 1;
                let txt = to_wide(&format!(
                    "远程协助已空闲 5 分钟。{} 秒内未确认将自动结束。",
                    ctx.remaining
                ));
                let _ = SetWindowTextW(ctx.text_hwnd, PCWSTR(txt.as_ptr()));
                LRESULT(0)
            }
            WM_COMMAND if !ptr.is_null() => {
                let id = wparam.0 & 0xFFFF;
                let ctx = &mut *ptr;
                ctx.keep_going = id == ID_IDLE_CONTINUE;
                let _ = DestroyWindow(hwnd);
                LRESULT(0)
            }
            WM_CLOSE => {
                if !ptr.is_null() {
                    (*ptr).keep_going = false;
                }
                let _ = DestroyWindow(hwnd);
                LRESULT(0)
            }
            WM_DESTROY => {
                let _ = KillTimer(Some(hwnd), TIMER_COUNTDOWN);
                PostQuitMessage(0);
                LRESULT(0)
            }
            _ => DefWindowProcW(hwnd, msg, wparam, lparam),
        }
    }

    pub fn run_idle_dialog(cancel_flag: Arc<AtomicBool>, confirm_seconds: u32) -> bool {
        unsafe {
            let hinst = HINSTANCE(GetModuleHandleW(None).unwrap_or_default().0);
            let class_name = to_wide("ShangHengAssistIdleWnd");
            let bg_brush = CreateSolidBrush(COLORREF(0x00F9F6F3));
            let wc = WNDCLASSW {
                style: CS_HREDRAW | CS_VREDRAW,
                lpfnWndProc: Some(idle_wndproc),
                hInstance: hinst,
                hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
                hbrBackground: bg_brush,
                lpszClassName: PCWSTR(class_name.as_ptr()),
                ..Default::default()
            };
            let _ = RegisterClassW(&wc);

            let width = 420;
            let height = 180;
            let sx = GetSystemMetrics(SM_CXSCREEN);
            let sy = GetSystemMetrics(SM_CYSCREEN);
            let Ok(hwnd) = CreateWindowExW(
                WS_EX_TOPMOST,
                PCWSTR(class_name.as_ptr()),
                PCWSTR(to_wide("商衡 SI · 协助空闲提醒").as_ptr()),
                WS_CAPTION | WS_SYSMENU | WS_VISIBLE,
                (sx - width) / 2,
                (sy - height) / 2,
                width,
                height,
                None,
                None,
                Some(hinst),
                None,
            ) else {
                let _ = DeleteObject(bg_brush.into());
                return false;
            };

            let font = create_ui_font(-14, 400);
            let static_cls = to_wide("STATIC");
            let btn_cls = to_wide("BUTTON");

            let init_txt = format!(
                "远程协助已空闲 5 分钟。{} 秒内未确认将自动结束。",
                confirm_seconds.max(1)
            );
            let h_text = CreateWindowExW(
                Default::default(),
                PCWSTR(static_cls.as_ptr()),
                PCWSTR(to_wide(&init_txt).as_ptr()),
                WS_CHILD | WS_VISIBLE,
                20,
                24,
                370,
                46,
                Some(hwnd),
                Some(windows::Win32::UI::WindowsAndMessaging::HMENU(ID_IDLE_TEXT as *mut _)),
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_text, font);

            let h_end = CreateWindowExW(
                Default::default(),
                PCWSTR(btn_cls.as_ptr()),
                PCWSTR(to_wide("立即结束").as_ptr()),
                WS_CHILD | WS_VISIBLE | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(BS_PUSHBUTTON as u32),
                172,
                92,
                100,
                32,
                Some(hwnd),
                Some(windows::Win32::UI::WindowsAndMessaging::HMENU(ID_IDLE_END as *mut _)),
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_end, font);

            let h_ok = CreateWindowExW(
                Default::default(),
                PCWSTR(btn_cls.as_ptr()),
                PCWSTR(to_wide("继续协助").as_ptr()),
                WS_CHILD | WS_VISIBLE | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(BS_DEFPUSHBUTTON as u32),
                286,
                92,
                104,
                32,
                Some(hwnd),
                Some(windows::Win32::UI::WindowsAndMessaging::HMENU(ID_IDLE_CONTINUE as *mut _)),
                Some(hinst),
                None,
            )
            .unwrap_or_default();
            set_font(h_ok, font);

            let mut ctx = Box::new(IdleCtx {
                cancel_flag,
                remaining: confirm_seconds.max(1),
                keep_going: false,
                text_hwnd: h_text,
            });
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, (&mut *ctx) as *mut IdleCtx as isize);
            let _ = SetTimer(Some(hwnd), TIMER_COUNTDOWN, 1000, None);
            let _ = ShowWindow(hwnd, SW_SHOW);
            let _ = SetForegroundWindow(hwnd);

            let mut msg = MSG::default();
            while GetMessageW(&mut msg, None, 0, 0).as_bool() {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
            let keep = ctx.keep_going;
            let _ = DeleteObject(font.into());
            let _ = DeleteObject(bg_brush.into());
            let _ = BM_CLICK;
            keep
        }
    }
}
