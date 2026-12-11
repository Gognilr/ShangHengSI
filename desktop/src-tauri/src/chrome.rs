use core::mem::size_of;
use std::sync::OnceLock;
use tauri::WebviewWindow;
use windows::{
    core::PCWSTR,
    Win32::{
        Foundation::{LPARAM, WPARAM},
        System::LibraryLoader::GetModuleHandleW,
        UI::{
            Controls::{SetWindowThemeAttribute, WTA_NONCLIENT, WTA_OPTIONS, WTNCA_NODRAWCAPTION},
            WindowsAndMessaging::{
                CreateIcon, LoadIconW, SendMessageW, SetWindowPos, ICON_BIG, ICON_SMALL,
                SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, WM_SETICON,
            },
        },
    },
};

/// tauri-build 在 Windows 可执行文件中使用的图标组 ID，与安装程序取的是同一组多尺寸 ICO。
pub(crate) const APP_ICON_RESOURCE: u16 = 32512;
// 仅一枚小尺寸掩码图标，整个进程共用；句柄由 Windows 在进程退出时回收。
static EMPTY_CAPTION_ICON: OnceLock<Option<usize>> = OnceLock::new();

pub(crate) fn hide_normal_main_caption(window: &WebviewWindow) {
    if window.title().is_ok_and(|title| title == "商衡SI") {
        set_main_caption_hidden(window, true);
    }
}

/// 只隐藏主窗顶栏重复绘制的图标、字样；保留 HWND 标题、系统菜单和原生按钮。
pub(crate) fn set_main_caption_hidden(window: &WebviewWindow, hidden: bool) {
    if window.label() != "main" {
        return;
    }
    let Ok(hwnd) = window.hwnd() else { return };

    unsafe {
        let options = WTA_OPTIONS {
            dwFlags: if hidden { WTNCA_NODRAWCAPTION } else { 0 },
            dwMask: WTNCA_NODRAWCAPTION,
        };
        if SetWindowThemeAttribute(
            hwnd,
            WTA_NONCLIENT,
            (&options as *const WTA_OPTIONS).cast(),
            size_of::<WTA_OPTIONS>() as u32,
        )
        .is_err()
        {
            return;
        }

        // 现代 DWM 对显式设置的 ICON_SMALL 不总遵守 WTNCA_NODRAWICON。仅替换标题栏小图；
        // 先把真正的多尺寸资源图标设到 ICON_BIG，供任务栏及系统切窗使用。
        if let Ok(instance) = GetModuleHandleW(PCWSTR::null()) {
            if let Ok(icon) = LoadIconW(
                Some(instance.into()),
                PCWSTR::from_raw(APP_ICON_RESOURCE as usize as *const u16),
            ) {
                SendMessageW(hwnd, WM_SETICON, Some(WPARAM(ICON_BIG as _)), Some(LPARAM(icon.0 as _)));
                let caption_icon = if hidden {
                    *EMPTY_CAPTION_ICON.get_or_init(|| {
                        // 单色图标中 AND=1、XOR=0 保留背景；16×16 每行 2 字节。
                        CreateIcon(None, 16, 16, 1, 1, [0xff; 32].as_ptr(), [0; 32].as_ptr())
                            .ok()
                            .map(|empty| empty.0 as usize)
                    })
                } else {
                    Some(icon.0 as usize)
                };
                if let Some(icon) = caption_icon {
                    SendMessageW(hwnd, WM_SETICON, Some(WPARAM(ICON_SMALL as _)), Some(LPARAM(icon as _)));
                }
            }
        }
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
