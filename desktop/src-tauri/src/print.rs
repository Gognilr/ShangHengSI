//! 原生打印与站内/外链受控打开（V39-A-02）：
//! - 打印：调用 WebView2 原生打印对话框；
//! - 链接打开：站内路径/同源 HTTPS 走站内受控窗口或导航；外链仅允许 `https:` / `http:` 交系统默认浏览器，严禁任意协议或 Shell 执行。

use crate::config::is_same_origin;
use tauri::{AppHandle, Manager};
use url::Url;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UrlAction {
    /// 站内相对路径（如 `/settings/redaction`）
    InternalPath(String),
    /// 与当前锁定商衡服务器同源的完整 HTTPS 地址
    InternalUrl(String),
    /// 受控外链（仅 `https:` 或 `http:`）
    ExternalHttp(String),
}

/// 对前端或 WebView2 请求打开的地址做严格协议与同源分类。
pub fn classify_url(raw: &str, locked_origin: Option<&str>) -> Result<UrlAction, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() || trimmed.chars().any(|c| c.is_control()) {
        return Err("无效的目标地址".into());
    }

    // 相对站内路径（拒绝 // 协议相对路径与路径穿越）
    if trimmed.starts_with('/') {
        if trimmed.starts_with("//") || trimmed.contains("..") {
            return Err("非法站内路径".into());
        }
        return Ok(UrlAction::InternalPath(trimmed.to_string()));
    }

    let parsed = Url::parse(trimmed).map_err(|_| "目标地址格式无效".to_string())?;
    if !matches!(parsed.scheme(), "https" | "http") {
        return Err("仅允许打开 HTTP/HTTPS 地址".into());
    }

    if let Some(origin) = locked_origin {
        if is_same_origin(parsed.as_str(), origin) {
            return Ok(UrlAction::InternalUrl(parsed.to_string()));
        }
    }

    Ok(UrlAction::ExternalHttp(parsed.to_string()))
}

/// 调用主窗口 WebView2 原生打印对话框。
pub fn print_main_window(app: &AppHandle) -> Result<(), String> {
    let win = app
        .get_webview_window("main")
        .ok_or_else(|| "主窗口未就绪".to_string())?;
    win.print().map_err(|e| format!("调起打印对话框失败: {e}"))
}

/// 仅将已校验为 `https:` / `http:` 的外链交给系统默认浏览器打开。
pub fn open_external_browser(url: &str) -> Result<(), String> {
    let parsed = Url::parse(url.trim()).map_err(|_| "外链地址无效".to_string())?;
    if !matches!(parsed.scheme(), "https" | "http") {
        return Err("仅允许通过系统浏览器打开 HTTP/HTTPS 外链".into());
    }

    #[cfg(windows)]
    {
        use windows::core::PCWSTR;
        use windows::Win32::UI::Shell::ShellExecuteW;
        use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

        let op: Vec<u16> = "open\0".encode_utf16().collect();
        let target: Vec<u16> = parsed
            .as_str()
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect();

        let hinst = unsafe {
            ShellExecuteW(
                None,
                PCWSTR(op.as_ptr()),
                PCWSTR(target.as_ptr()),
                PCWSTR::null(),
                PCWSTR::null(),
                SW_SHOWNORMAL,
            )
        };
        if (hinst.0 as isize) <= 32 {
            return Err("无法调用系统默认浏览器打开链接".into());
        }
        return Ok(());
    }

    #[cfg(not(windows))]
    {
        let _ = parsed;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classify_url_separates_internal_external_and_blocks_unsafe_schemes() {
        let origin = Some("https://192.0.2.10");

        assert_eq!(
            classify_url("/settings/redaction", origin).unwrap(),
            UrlAction::InternalPath("/settings/redaction".into())
        );
        assert_eq!(
            classify_url("https://192.0.2.10/manual.pdf", origin).unwrap(),
            UrlAction::InternalUrl("https://192.0.2.10/manual.pdf".into())
        );
        assert_eq!(
            classify_url("https://github.com/example/repo", origin).unwrap(),
            UrlAction::ExternalHttp("https://github.com/example/repo".into())
        );
        assert_eq!(
            classify_url("http://example.com/pricing", origin).unwrap(),
            UrlAction::ExternalHttp("http://example.com/pricing".into())
        );

        assert!(classify_url("file:///C:/Windows/win.ini", origin).is_err());
        assert!(classify_url("javascript:alert(1)", origin).is_err());
        assert!(classify_url("ms-msdt:/id", origin).is_err());
        assert!(classify_url("//evil.example/x", origin).is_err());
    }
}
