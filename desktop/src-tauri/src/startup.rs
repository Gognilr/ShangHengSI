//! 启动提示由 Windows 绘制，在创建 WebView2 前就可显示。
use std::{sync::mpsc, thread};
use tauri::WebviewWindow;
use windows::{
    core::{w, PCWSTR},
    Win32::{
        Foundation::{HWND, LPARAM, WPARAM},
        Graphics::Gdi::{GetStockObject, UpdateWindow, DEFAULT_GUI_FONT},
        System::LibraryLoader::GetModuleHandleW,
        UI::WindowsAndMessaging::{
            CreateWindowExW, DestroyWindow, DispatchMessageW, GetMessageW, GetSystemMetrics,
            LoadIconW, PostMessageW, SendMessageW, SetWindowTextW, ShowWindow, TranslateMessage,
            MSG, SM_CXSCREEN, SM_CYSCREEN, STM_SETICON, SW_SHOWNOACTIVATE, WINDOW_EX_STYLE,
            WINDOW_STYLE, WM_CLOSE, WM_SETFONT, WS_BORDER, WS_CHILD, WS_EX_TOOLWINDOW, WS_POPUP,
            WS_VISIBLE,
        },
    },
};

pub(crate) struct Splash {
    hwnd: usize,
    status: usize,
}

impl Splash {
    pub(crate) fn show() -> Option<Self> {
        let (send, receive) = mpsc::sync_channel(1);
        thread::spawn(move || unsafe {
            let Some((window, status)) = create() else { return };
            let _ = ShowWindow(window, SW_SHOWNOACTIVATE);
            let _ = UpdateWindow(window);
            if send.send(Self { hwnd: window.0 as usize, status: status.0 as usize }).is_ok() {
                let mut message = MSG::default();
                while GetMessageW(&mut message, None, 0, 0).0 > 0 {
                    if message.hwnd == window && message.message == WM_CLOSE {
                        break;
                    }
                    let _ = TranslateMessage(&message);
                    DispatchMessageW(&message);
                }
            }
            let _ = DestroyWindow(window);
        });
        receive.recv().ok()
    }

    pub(crate) fn connection_problem(&self) {
        unsafe {
            let _ = SetWindowTextW(
                HWND(self.status as _), w!("连接尚未完成，请从托盘检查服务器设置"),
            );
        }
    }
}

impl Drop for Splash {
    fn drop(&mut self) {
        unsafe { let _ = PostMessageW(Some(HWND(self.hwnd as _)), WM_CLOSE, WPARAM(0), LPARAM(0)); }
    }
}

unsafe fn create() -> Option<(HWND, HWND)> {
    const SS_CENTER: WINDOW_STYLE = WINDOW_STYLE(1);
    const SS_ICON: WINDOW_STYLE = WINDOW_STYLE(3);
    let (width, height) = (376, 116);
    let position = ((GetSystemMetrics(SM_CXSCREEN) - width) / 2, (GetSystemMetrics(SM_CYSCREEN) - height) / 2);
    let instance = GetModuleHandleW(PCWSTR::null()).ok()?.into();
    let window = CreateWindowExW(
        WS_EX_TOOLWINDOW, w!("STATIC"), w!(""),
        WS_POPUP | WS_BORDER | SS_CENTER, position.0, position.1, width, height,
        None, None, Some(instance), None,
    ).ok()?;
    let child = |text, style, x, y, width, height| {
        CreateWindowExW(
            WINDOW_EX_STYLE(0), w!("STATIC"), text, WS_CHILD | WS_VISIBLE | style,
            x, y, width, height, Some(window), None, Some(instance), None,
        )
    };
    let title = child(w!("商衡SI"), WINDOW_STYLE(0), 88, 28, 272, 24);
    let status = child(w!("正在连接公司服务器…"), WINDOW_STYLE(0), 88, 61, 272, 24);
    if let (Ok(title), Ok(status)) = (title, status) {
        let font = GetStockObject(DEFAULT_GUI_FONT);
        for label in [title, status] {
            SendMessageW(label, WM_SETFONT, Some(WPARAM(font.0 as usize)), Some(LPARAM(1)));
        }
        if let (Ok(icon), Ok(mark)) = (
            LoadIconW(Some(instance), PCWSTR::from_raw(crate::chrome::APP_ICON_RESOURCE as usize as *const u16)),
            child(w!(""), SS_ICON, 32, 38, 32, 32),
        ) {
            SendMessageW(mark, STM_SETICON, Some(WPARAM(icon.0 as usize)), None);
        }
        return Some((window, status));
    }
    let _ = DestroyWindow(window);
    None
}

pub(crate) fn window_key(window: &WebviewWindow) -> Option<usize> {
    window.hwnd().ok().map(|hwnd| hwnd.0 as usize)
}
