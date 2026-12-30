//! 单独的 Win32 消息循环。所有 HWND 均由创建它的线程销毁，主窗口可不存在。
use super::*;
use std::cell::{Cell, RefCell};
use std::mem::size_of;
use std::sync::atomic::AtomicIsize;
use windows::core::{w, BOOL, PCWSTR};
use windows::Win32::Foundation::{COLORREF, HINSTANCE, HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::*;
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::Controls::{DRAWITEMSTRUCT, ODS_FOCUS, ODS_SELECTED};
use windows::Win32::UI::Input::KeyboardAndMouse::*;
use windows::Win32::UI::WindowsAndMessaging::*;

mod paint;
#[cfg(test)]
mod tests;

// 复用宿主的每显示器 DPI 上下文，不改变进程或系统缩放。
#[link(name = "user32")]
extern "system" {
    fn GetDpiForWindow(hwnd: HWND) -> u32;
}

const PRIMARY: i32 = 101;
const SECONDARY: i32 = 102;
const CLOSE: i32 = 103;
const ACCESS: i32 = 104;
const REVOKE: i32 = 105;
const END: i32 = 106;
const STOP_TEXT: i32 = 107;
const STOP_FILES: i32 = 108;
const STOP_AUDIO: i32 = 109;
const STOP_MIC: i32 = 110;
const STOP_DISPLAY: i32 = 111;
const EXTRAS: [(i32, &str, &str); 5] = [
    (STOP_TEXT, "clipboard", "双向复制文字和图片"),
    (STOP_FILES, "files", "双向传输文件和文件夹"),
    (STOP_AUDIO, "system_audio", "共享系统声音"),
    (STOP_MIC, "microphone", "接收管理员的麦克风声音"),
    (STOP_DISPLAY, "display_settings", "临时调整分辨率和缩放"),
];
const UPDATE: u32 = WM_APP + 35;
const CLASS: PCWSTR = w!("ShangHengEmployeeAssistV2");

pub(super) enum View {
    Invite(InvitePromptData),
    Bar(
        Arc<Mutex<StatusBarSnapshot>>,
        Arc<dyn Fn(StatusBarAction) + Send + Sync>,
    ),
    Permissions(
        StatusBarSnapshot,
        Arc<dyn Fn(StatusBarAction) + Send + Sync>,
    ),
    Idle(StatusBarSnapshot, Instant),
    Result(Feedback),
}

fn permissions(
    s: &StatusBarSnapshot,
) -> impl Iterator<Item = (i32, &'static str, &'static str)> + '_ {
    EXTRAS.into_iter().filter(|(_, key, _)| {
        (s.granted_mode == "control" || *key == "system_audio") && s.extras.iter().any(|e| e == key)
    })
}

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

pub(super) fn dialog(view: View, cancel: Arc<AtomicBool>) -> PromptDecision {
    Window::open(view, cancel).map_or(PromptDecision::Reject, Window::run)
}

pub(super) fn run_bar(view: View, stop: Arc<AtomicBool>, ready: &AtomicIsize) {
    if let Some(win) = Window::open(view, stop) {
        // 首次绘制及操作按钮都已可见才交回宿主。
        ready.store(win.hwnd.0 as isize, Ordering::Release);
        win.run();
        ready.store(0, Ordering::Release);
    }
}

pub(super) fn refresh(raw: isize) {
    if raw != 0 {
        unsafe {
            let _ = PostMessageW(Some(HWND(raw as _)), UPDATE, WPARAM(0), LPARAM(0));
        }
    }
}

pub(super) fn visible(raw: isize) -> bool {
    if raw == 0 {
        return false;
    }
    unsafe {
        let h = HWND(raw as _);
        let mut bounds = RECT::default();
        let mut info = MONITORINFO {
            cbSize: size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        IsWindowVisible(h).as_bool()
            && !IsIconic(h).as_bool()
            && GetWindowLongW(h, GWL_EXSTYLE) as u32 & WS_EX_TOPMOST.0 != 0
            && GetWindowRect(h, &mut bounds).is_ok()
            && GetMonitorInfoW(MonitorFromWindow(h, MONITOR_DEFAULTTONULL), &mut info).as_bool()
            && bounds.left >= info.rcWork.left
            && bounds.right <= info.rcWork.right
            && bounds.top >= info.rcWork.top
            && bounds.bottom <= info.rcWork.bottom
            && [ACCESS, END].iter().all(|id| {
                GetDlgItem(Some(h), *id)
                    .is_ok_and(|b| IsWindowVisible(b).as_bool() && IsWindowEnabled(b).as_bool())
            })
    }
}

// 枚举顺序与受管 display_probe.cpp 一致，仅查询工作区，不取得桌面图像。
fn work_area(id: Option<&str>) -> Option<RECT> {
    unsafe extern "system" fn collect(h: HMONITOR, _: HDC, _: *mut RECT, arg: LPARAM) -> BOOL {
        (*(arg.0 as *mut Vec<HMONITOR>)).push(h);
        BOOL(1)
    }
    unsafe {
        let h = if let Some(id) = id {
            let index: usize = id.strip_prefix("Display")?.parse().ok()?;
            let mut list = Vec::<HMONITOR>::new();
            EnumDisplayMonitors(
                None,
                None,
                Some(collect),
                LPARAM(&mut list as *mut _ as isize),
            )
            .ok()
            .ok()?;
            *list.get(index)?
        } else {
            let mut point = POINT::default();
            let _ = GetCursorPos(&mut point);
            MonitorFromPoint(point, MONITOR_DEFAULTTONEAREST)
        };
        let mut info = MONITORINFO {
            cbSize: size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        GetMonitorInfoW(h, &mut info)
            .as_bool()
            .then_some(info.rcWork)
    }
}

#[derive(Clone, Copy, Default)]
struct Layout {
    dpi: i32,
    width: i32,
    height: i32,
    body: i32,
    footer: i32,
    scroll: i32,
    compact: bool,
}
impl Layout {
    fn px(self, n: i32) -> i32 {
        (n * self.dpi + 48) / 96
    }
    fn overflow(self) -> i32 {
        (self.body - (self.height - 60 - self.footer)).max(0)
    }
}

struct Window {
    hwnd: HWND,
    view: View,
    cancel: Arc<AtomicBool>,
    outcome: Cell<Option<PromptDecision>>,
    layout: Cell<Layout>,
    snapshot: RefCell<Option<StatusBarSnapshot>>,
    tick: Cell<Instant>,
    seconds: Cell<i64>,
    panel: RefCell<Option<Arc<AtomicBool>>>,
    dark: bool,
}

impl Drop for Window {
    fn drop(&mut self) {
        if let Some(stop) = self.panel.get_mut().take() {
            stop.store(true, Ordering::Release);
        }
        unsafe {
            SetWindowLongPtrW(self.hwnd, GWLP_USERDATA, 0);
            let _ = DestroyWindow(self.hwnd);
        }
    }
}

impl Window {
    fn open(view: View, cancel: Arc<AtomicBool>) -> Option<Box<Self>> {
        if cancel.load(Ordering::Acquire) {
            return None;
        }
        let snapshot = match &view {
            View::Bar(s, _) => Some(s.lock().ok()?.clone()),
            View::Idle(s, _) | View::Permissions(s, _) => Some(s.clone()),
            _ => None,
        };
        let area = work_area(snapshot.as_ref().map(|s| s.screen_id.as_str()))?;
        let bar = matches!(view, View::Bar(..));
        unsafe {
            let instance = HINSTANCE(GetModuleHandleW(None).ok()?.0);
            let wc = WNDCLASSW {
                lpfnWndProc: Some(proc),
                hInstance: instance,
                lpszClassName: CLASS,
                hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
                ..Default::default()
            };
            RegisterClassW(&wc);
            let hwnd = CreateWindowExW(
                WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
                CLASS,
                w!("商衡 SI · 远程协助"),
                WS_POPUP | WS_CLIPCHILDREN,
                area.left,
                area.top,
                1,
                1,
                None,
                None,
                Some(instance),
                None,
            )
            .ok()?;
            let win = Box::new(Self {
                hwnd,
                view,
                cancel,
                snapshot: RefCell::new(snapshot),
                outcome: Cell::new(None),
                layout: Cell::default(),
                tick: Cell::new(Instant::now()),
                seconds: Cell::new(-1),
                panel: RefCell::default(),
                dark: paint::dark_mode(),
            });
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, win.as_ref() as *const _ as isize);
            let dpi = GetDpiForWindow(hwnd).max(96) as i32;
            if !win.layout(area, dpi) || SetTimer(Some(hwnd), 1, 100, None) == 0 {
                return None;
            }
            win.update();
            if win.outcome.take().is_some() {
                return None;
            }
            let _ = ShowWindow(hwnd, if bar { SW_SHOWNOACTIVATE } else { SW_SHOW });
            if !bar {
                let _ = SetForegroundWindow(hwnd);
            }
            if !UpdateWindow(hwnd).as_bool() || !win.controls_visible() {
                return None;
            }
            Some(win)
        }
    }

    fn button(&self, id: i32) -> Option<HWND> {
        unsafe { GetDlgItem(Some(self.hwnd), id).ok() }
    }

    fn buttons(&self) -> Vec<(i32, &'static str, i32, i32, i32, i32)> {
        let Layout {
            width: w,
            height: h,
            compact,
            ..
        } = self.layout.get();
        let mut list = vec![(CLOSE, "关闭", w - 51, 12, 36, 36)];
        match &self.view {
            View::Invite(_) => {
                let bw = (w - 68) / 2;
                list.extend([
                    (SECONDARY, "拒绝", 27, h - 65, bw, 43),
                    (PRIMARY, "接受", w - 27 - bw, h - 65, bw, 43),
                ]);
            }
            View::Bar(..) => {
                let control = self.control();
                let x = if compact {
                    (w - if control { 288 } else { 180 }) / 2
                } else {
                    w - if control { 301 } else { 193 }
                };
                list = vec![(ACCESS, "权限", x, h - 49, 73, 34)];
                if control {
                    list.push((REVOKE, "收回控制", x + 82, h - 49, 99, 34));
                }
                list.push((
                    END,
                    "结束协助",
                    x + if control { 190 } else { 82 },
                    h - 49,
                    98,
                    34,
                ));
            }
            View::Idle(..) => list.extend([
                (SECONDARY, "结束协助", w / 2 - 95, h - 66, 90, 40),
                (PRIMARY, "继续协助", w / 2 + 5, h - 66, 90, 40),
            ]),
            View::Permissions(s, _) => {
                for (row, (id, _, _)) in permissions(s).enumerate() {
                    let y = 160 + row as i32 * 85 - self.layout.get().scroll;
                    if y >= 60 && y + 34 <= h - 73 {
                        list.push((id, "停止共享", w - 105, y, 78, 34));
                    }
                }
                list.push((PRIMARY, "返回桌面", w - 117, h - 59, 90, 39));
            }
            View::Result(_) => list.push((PRIMARY, "知道了", w / 2 - 38, h - 66, 76, 40)),
        }
        list
    }

    fn control(&self) -> bool {
        self.snapshot
            .borrow()
            .as_ref()
            .is_some_and(|s| s.granted_mode == "control")
    }

    fn layout(&self, area: RECT, dpi: i32) -> bool {
        let aw = (area.right - area.left) * 96 / dpi;
        let ah = (area.bottom - area.top) * 96 / dpi;
        let bar = matches!(self.view, View::Bar(..));
        let control = self.control();
        let name_len = self
            .snapshot
            .borrow()
            .as_ref()
            .map_or(0, |s| s.admin_display_name.chars().count() as i32);
        let bar_width = if control { 739 } else { 603 } + (name_len - 3).max(0) * 15;
        let compact = aw < bar_width + 12;
        let bar_height = if compact {
            let per_line = ((aw - 70) / 15).max(1);
            138 + (name_len + 5) / per_line * 19
        } else {
            64
        };
        // 权限与空闲窗口不能盖住置顶条，低分辨率时只滚动正文。
        let reserved = if matches!(self.view, View::Permissions(..) | View::Idle(..)) {
            bar_height + 19
        } else {
            0
        };
        let (ideal, footer) = match &self.view {
            View::Invite(_) => (534, 127),
            View::Bar(..) => (bar_width, 0),
            View::Result(_) => (456, 86),
            View::Permissions(..) => (420, 73),
            View::Idle(..) => (420, 86),
        };
        let mut l = Layout {
            width: ideal.min(aw - 12),
            dpi,
            footer,
            compact: bar && compact,
            ..Default::default()
        };
        if l.width < 300 {
            return false;
        }
        l.body = paint::body_height(self, l);
        l.height = if bar {
            bar_height
        } else {
            (60 + l.body + footer).min(ah - reserved - 8)
        };
        let margin = if bar { 15 } else { 0 };
        if l.height + margin > ah || (!bar && l.height < 60 + l.footer + 56) {
            return false;
        }
        self.layout.set(l);
        let (width, height) = (l.px(l.width), l.px(l.height));
        let top = if bar {
            area.top + l.px(margin)
        } else {
            area.top + (area.bottom - area.top + l.px(reserved) - height) / 2
        };
        let left = area.left + (area.right - area.left - width) / 2;
        unsafe {
            if SetWindowPos(
                self.hwnd,
                Some(HWND_TOPMOST),
                left,
                top,
                width,
                height,
                SWP_NOACTIVATE,
            )
            .is_err()
            {
                return false;
            }
            let radius = l.px(if bar { 24 } else { 34 });
            let rgn = CreateRoundRectRgn(0, 0, width + 1, height + 1, radius, radius);
            if SetWindowRgn(self.hwnd, Some(rgn), true) == 0 {
                let _ = DeleteObject(rgn.into());
            }
            if !control {
                if let Some(h) = self.button(REVOKE) {
                    let _ = DestroyWindow(h);
                }
            }
            if !self.place_buttons() {
                return false;
            }
            let _ = InvalidateRect(Some(self.hwnd), None, false);
        }
        true
    }

    fn place_buttons(&self) -> bool {
        let l = self.layout.get();
        let buttons = self.buttons();
        unsafe {
            for (id, _, _) in EXTRAS {
                if !buttons.iter().any(|b| b.0 == id) {
                    if let Some(button) = self.button(id) {
                        let _ = DestroyWindow(button);
                    }
                }
            }
            for (id, name, x, y, w, h) in buttons {
                let btn = match self.button(id) {
                    Some(btn) => btn,
                    None => {
                        let Ok(btn) = CreateWindowExW(
                            Default::default(),
                            w!("BUTTON"),
                            PCWSTR(wide(name).as_ptr()),
                            WS_CHILD | WS_VISIBLE | WS_TABSTOP | WINDOW_STYLE(BS_OWNERDRAW as u32),
                            0,
                            0,
                            1,
                            1,
                            Some(self.hwnd),
                            Some(HMENU(id as _)),
                            None,
                            None,
                        ) else {
                            return false;
                        };
                        btn
                    }
                };
                if SetWindowPos(
                    btn,
                    None,
                    l.px(x),
                    l.px(y),
                    l.px(w),
                    l.px(h),
                    SWP_NOZORDER | SWP_NOACTIVATE,
                )
                .is_err()
                {
                    return false;
                }
            }
        }
        true
    }

    fn controls_visible(&self) -> bool {
        unsafe {
            let mut rect = RECT::default();
            if GetWindowRect(self.hwnd, &mut rect).is_err() {
                return false;
            }
            self.buttons().iter().all(|(id, ..)| {
                self.button(*id).is_some_and(|btn| {
                    let mut r = RECT::default();
                    IsWindowVisible(btn).as_bool()
                        && IsWindowEnabled(btn).as_bool()
                        && GetWindowRect(btn, &mut r).is_ok()
                        && r.left >= rect.left
                        && r.top >= rect.top
                        && r.right <= rect.right
                        && r.bottom <= rect.bottom
                        && r.right > r.left
                        && r.bottom > r.top
                })
            })
        }
    }

    fn refresh(&self, snap: &StatusBarSnapshot) {
        let change = self.control() != (snap.granted_mode == "control")
            || self
                .snapshot
                .borrow()
                .as_ref()
                .is_some_and(|old| old.extras != snap.extras);
        let media_changed = self
            .snapshot
            .borrow()
            .as_ref()
            .is_some_and(|old| old.active_media != snap.active_media);
        let reset_time = self
            .snapshot
            .borrow()
            .as_ref()
            .is_none_or(|old| old.elapsed_seconds != snap.elapsed_seconds);
        self.snapshot.replace(Some(snap.clone()));
        if reset_time {
            self.tick.set(Instant::now());
        }
        if change || media_changed {
            if let Some(panel) = self.panel.take() {
                panel.store(true, Ordering::Release);
            }
            if change && !self.relayout() {
                self.outcome.set(Some(PromptDecision::CancelledExternally));
            }
        }
        self.seconds.set(-1);
        self.update();
    }

    fn relayout(&self) -> bool {
        let display = self.snapshot.borrow().as_ref().map(|s| s.screen_id.clone());
        work_area(display.as_deref()).is_some_and(|area| {
            self.layout(area, unsafe { GetDpiForWindow(self.hwnd) }.max(96) as i32)
        })
    }

    fn update(&self) {
        if self.cancel.load(Ordering::Acquire) {
            self.outcome.set(Some(PromptDecision::CancelledExternally));
            return;
        }
        let n = match &self.view {
            View::Invite(InvitePromptData { deadline, .. }) | View::Idle(_, deadline) => {
                let n = deadline
                    .saturating_duration_since(Instant::now())
                    .as_secs_f64()
                    .ceil() as i64;
                if n == 0 {
                    self.outcome.set(Some(PromptDecision::Timeout));
                }
                n
            }
            View::Bar(..) => self
                .snapshot
                .borrow()
                .as_ref()
                .and_then(|s| s.elapsed_seconds)
                .map(|n| n + self.tick.get().elapsed().as_secs() as i64)
                .unwrap_or(0),
            _ => 0,
        };
        if self.seconds.replace(n) != n {
            unsafe {
                let _ = InvalidateRect(Some(self.hwnd), None, false);
            }
        }
    }

    fn scroll(&self, step: i32) {
        let mut layout = self.layout.get();
        layout.scroll = (layout.scroll + step).clamp(0, layout.overflow());
        self.layout.set(layout);
        if matches!(self.view, View::Permissions(..)) && !self.place_buttons() {
            self.outcome.set(Some(PromptDecision::CancelledExternally));
        }
        unsafe {
            let _ = InvalidateRect(Some(self.hwnd), None, false);
        }
    }

    fn action(&self, id: i32) {
        self.update();
        if let Some(done) = self.outcome.take() {
            self.outcome.set(Some(done));
            return;
        }
        if let View::Permissions(s, notify) = &self.view {
            if let Some((_, extra, _)) = permissions(s).find(|(button, _, _)| *button == id) {
                notify(StatusBarAction::Revoke(extra));
            }
            self.outcome.set(Some(PromptDecision::Reject));
        } else if let View::Bar(_, notify) = &self.view {
            match id {
                ACCESS => {
                    if self
                        .panel
                        .borrow()
                        .as_ref()
                        .is_some_and(|p| !p.load(Ordering::Acquire))
                    {
                        return;
                    }
                    let stop = Arc::new(AtomicBool::new(false));
                    self.panel.replace(Some(stop.clone()));
                    if let Some(s) = self.snapshot.borrow().clone() {
                        let notify = notify.clone();
                        std::thread::spawn(move || {
                            dialog(View::Permissions(s, notify), stop.clone());
                            stop.store(true, Ordering::Release);
                        });
                    }
                }
                REVOKE if self.control() => notify(StatusBarAction::DowngradeToViewOnly),
                END | CLOSE => notify(StatusBarAction::EndSession),
                _ => (),
            }
        } else {
            self.outcome.set(Some(if id == PRIMARY {
                PromptDecision::Accept
            } else {
                PromptDecision::Reject
            }));
        }
    }

    fn run(self: Box<Self>) -> PromptDecision {
        unsafe {
            let mut msg = MSG::default();
            loop {
                if let Some(done) = self.outcome.take() {
                    return done;
                }
                if GetMessageW(&mut msg, None, 0, 0).0 <= 0 {
                    return PromptDecision::CancelledExternally;
                }
                // CrossDesk 的键鼠标记。即使焦点在投递途中变化，远程事件也不能操作员工授权或状态栏。
                if matches!(GetMessageExtraInfo().0, 0x4353444B | 0x4353444D) {
                    continue;
                }
                if msg.message == WM_KEYDOWN {
                    match VIRTUAL_KEY(msg.wParam.0 as u16) {
                        VK_ESCAPE => {
                            if !matches!(self.view, View::Bar(..)) {
                                return PromptDecision::Reject;
                            }
                            continue;
                        }
                        VK_RETURN => continue,
                        VK_TAB => {
                            if let Ok(next) = GetNextDlgTabItem(
                                self.hwnd,
                                Some(GetFocus()),
                                GetKeyState(VK_SHIFT.0 as i32) < 0,
                            ) {
                                let _ = SetFocus(Some(next));
                            }
                            continue;
                        }
                        VK_DOWN | VK_NEXT => {
                            self.scroll(36);
                            continue;
                        }
                        VK_UP | VK_PRIOR => {
                            self.scroll(-36);
                            continue;
                        }
                        _ => {}
                    }
                }
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }
    }
}

// GWLP_USERDATA 只借用当前消息线程上地址稳定的 Box，Drop 在销毁 HWND 前清空该指针。
unsafe extern "system" fn proc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    let ptr = GetWindowLongPtrW(hwnd, GWLP_USERDATA) as *const Window;
    let Some(win) = ptr.as_ref() else {
        return DefWindowProcW(hwnd, msg, wp, lp);
    };
    match msg {
        WM_ERASEBKGND => return LRESULT(1),
        WM_PAINT => {
            let mut ps = PAINTSTRUCT::default();
            let dc = BeginPaint(hwnd, &mut ps);
            paint::draw(win, dc);
            let _ = EndPaint(hwnd, &ps);
        }
        WM_PRINTCLIENT => paint::draw(win, HDC(wp.0 as _)),
        WM_DRAWITEM if lp.0 != 0 => {
            paint::draw_button(win, &*(lp.0 as *const DRAWITEMSTRUCT));
            return LRESULT(1);
        }
        WM_MOUSEWHEEL => win.scroll(if (wp.0 >> 16) as i16 > 0 { -40 } else { 40 }),
        WM_TIMER => win.update(),
        UPDATE => {
            if let View::Bar(state, _) = &win.view {
                if let Ok(s) = state.lock() {
                    win.refresh(&s);
                }
            }
            win.update();
        }
        WM_COMMAND => {
            let id = (wp.0 & 0xffff) as i32;
            if wp.0 >> 16 == BN_CLICKED as usize
                && win.button(id).is_some_and(|btn| btn.0 as isize == lp.0)
            {
                win.action(id);
            }
        }
        WM_CLOSE => win.action(CLOSE),
        WM_QUERYENDSESSION => return LRESULT(1),
        WM_ENDSESSION if wp.0 != 0 => {
            if matches!(win.view, View::Bar(..)) {
                win.action(END);
            }
            win.outcome.set(Some(PromptDecision::CancelledExternally));
        }
        WM_DESTROY => win.outcome.set(Some(PromptDecision::CancelledExternally)),
        WM_DPICHANGED | WM_DISPLAYCHANGE | WM_SETTINGCHANGE => {
            if !win.relayout() {
                win.outcome.set(Some(PromptDecision::CancelledExternally));
            }
        }
        _ => return DefWindowProcW(hwnd, msg, wp, lp),
    }
    LRESULT(0)
}
