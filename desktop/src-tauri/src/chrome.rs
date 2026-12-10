use core::mem::size_of;
use tauri::WebviewWindow;
use windows::Win32::UI::{
    Controls::{
        SetWindowThemeAttribute, WTA_NONCLIENT, WTA_OPTIONS, WTNCA_NODRAWCAPTION,
        WTNCA_NODRAWICON,
    },
    WindowsAndMessaging::{
        SetWindowPos, SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER,
    },
};

/// 只隐藏主窗顶栏重复绘制的图标、字样；保留 HWND 的标题、图标、系统菜单和原生按钮。
pub(crate) fn set_main_caption_hidden(window: &WebviewWindow, hidden: bool) {
    if window.label() != "main" {
        return;
    }
    let Ok(hwnd) = window.hwnd() else { return };
    let parts = WTNCA_NODRAWCAPTION | WTNCA_NODRAWICON;
    let options = WTA_OPTIONS {
        dwFlags: if hidden { parts } else { 0 },
        dwMask: parts,
    };
    // 不支持时保留原生标题栏；绝不隐藏整套窗口装饰。
    unsafe {
        if SetWindowThemeAttribute(
            hwnd,
            WTA_NONCLIENT,
            (&options as *const WTA_OPTIONS).cast(),
            size_of::<WTA_OPTIONS>() as u32,
        )
        .is_ok()
        {
            let _ = SetWindowPos(
                hwnd,
                None,
                0,
                0,
                0,
                0,
                SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            );
        }
    }
}
