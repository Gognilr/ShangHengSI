//! 原生桌面通知与强制脱敏（V39-A-02）：
//! - 严禁在系统通知中暴露完整发票号码、金额、身份证号、手机号或人名；
//! - 仅允许跳转至站内白名单业务路径，前端收到导航事件后必须先校验登录态与页面权限再跳转。

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter};

/// 站内允许通知跳转的路由前缀白名单。
const ALLOWED_ROUTE_PREFIXES: &[&str] = &[
    "/assistant",
    "/review",
    "/compare",
    "/bid",
    "/meeting",
    "/translate",
    "/invoice",
    "/history",
    "/settings",
];

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct NotifyPayload {
    pub title: String,
    pub body: String,
    pub route: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SafeNotification {
    pub title: String,
    pub body: String,
    pub route: Option<String>,
}

/// 强制脱敏通知文本：
/// - 折叠控制字符与换行；
/// - 遮蔽 6 位及以上连续数字（发票号/代码/身份证/手机号/账号）；
/// - 遮蔽货币符号或带小数的金额表达式；
/// - 截断至指定字符上限。
pub fn sanitize_text(raw: &str, max_chars: usize) -> String {
    let cleaned: String = raw
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect();

    let chars: Vec<char> = cleaned.chars().collect();
    let mut out = String::with_capacity(cleaned.len());
    let mut i = 0;

    while i < chars.len() {
        let ch = chars[i];

        // 1. 货币符号引导的金额（如 ¥1,234.56 / ￥500 / $99.00）
        if matches!(ch, '¥' | '￥' | '$') {
            let mut j = i + 1;
            while j < chars.len() && (chars[j].is_ascii_whitespace() || chars[j].is_ascii_digit() || matches!(chars[j], ',' | '.')) {
                j += 1;
            }
            if j > i + 1 && chars[i + 1..j].iter().any(|c| c.is_ascii_digit()) {
                out.push_str("[金额已脱敏]");
                i = j;
                continue;
            }
        }

        // 2. 数字序列（检查小数金额、带“元/万元”金额或 6 位以上长数字/票号）
        if ch.is_ascii_digit() {
            let mut j = i;
            let mut digit_count = 0usize;
            let mut has_decimal = false;
            while j < chars.len() {
                let c = chars[j];
                if c.is_ascii_digit() {
                    digit_count += 1;
                    j += 1;
                } else if c == ',' && j + 1 < chars.len() && chars[j + 1].is_ascii_digit() {
                    j += 1;
                } else if c == '.' && !has_decimal && j + 1 < chars.len() && chars[j + 1].is_ascii_digit() {
                    has_decimal = true;
                    j += 1;
                } else {
                    break;
                }
            }
            let followed_by_yuan = j < chars.len() && matches!(chars[j], '元' | '万');
            if digit_count >= 6 || has_decimal || followed_by_yuan {
                if followed_by_yuan {
                    j += 1;
                    if j < chars.len() && chars[j] == '元' {
                        j += 1;
                    }
                    out.push_str("[金额已脱敏]");
                } else if has_decimal {
                    out.push_str("[金额已脱敏]");
                } else {
                    out.push_str("***");
                }
                i = j;
                continue;
            }
        }

        out.push(ch);
        i += 1;
    }

    // 折叠连续空白并截断
    let collapsed = out.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut truncated: String = collapsed.chars().take(max_chars).collect();
    if collapsed.chars().count() > max_chars {
        truncated.push('…');
    }
    truncated
}

/// 校验通知跳转路径是否严格属于商衡站内白名单路由。
pub fn validate_route(route: Option<&str>) -> Option<String> {
    let raw = route?.trim();
    if raw.is_empty() || raw.len() > 200 {
        return None;
    }
    if !raw.starts_with('/') || raw.starts_with("//") || raw.contains("..") {
        return None;
    }
    if raw.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return None;
    }
    let allowed = ALLOWED_ROUTE_PREFIXES.iter().any(|prefix| {
        raw == *prefix
            || raw
                .strip_prefix(prefix)
                .map(|rest| rest.starts_with('/') || rest.starts_with('?'))
                .unwrap_or(false)
    });
    if allowed {
        Some(raw.to_string())
    } else {
        None
    }
}

pub fn sanitize_notification(payload: &NotifyPayload) -> SafeNotification {
    let title = sanitize_text(&payload.title, 40);
    let body = sanitize_text(&payload.body, 80);
    SafeNotification {
        title: if title.is_empty() {
            "商衡SI 提醒".into()
        } else {
            title
        },
        body,
        route: validate_route(payload.route.as_deref()),
    }
}

/// 发送脱敏后的原生桌面通知；若附带站内安全路径，记录为待点击目标。
pub fn send_notification(app: &AppHandle, payload: &NotifyPayload) -> SafeNotification {
    let safe = sanitize_notification(payload);
    show_windows_balloon(&safe.title, &safe.body);
    let _ = app.emit("desktop:notified", &safe);
    safe
}

/// 当用户从通知或托盘请求跳转到站内路径时，通过事件交由前端先验证登录态与权限后再路由。
pub fn emit_safe_navigate(app: &AppHandle, route: &str) {
    if let Some(valid) = validate_route(Some(route)) {
        crate::tray::show_main_window(app);
        let _ = app.emit("desktop:navigate", valid);
    }
}

/// Windows 原生托盘气球通知（零外部依赖、受 Windows 通知中心统一托管）。
#[cfg(windows)]
fn show_windows_balloon(title: &str, body: &str) {
    use windows::Win32::UI::Shell::{
        Shell_NotifyIconW, NIF_INFO, NIIF_INFO, NIM_ADD, NIM_DELETE, NOTIFYICONDATAW,
    };

    let mut data = NOTIFYICONDATAW::default();
    data.cbSize = std::mem::size_of::<NOTIFYICONDATAW>() as u32;
    data.uID = 0x5348_0001;
    data.uFlags = NIF_INFO;
    data.dwInfoFlags = NIIF_INFO;

    for (dst, src) in data.szInfoTitle.iter_mut().zip(title.encode_utf16().take(63)) {
        *dst = src;
    }
    for (dst, src) in data.szInfo.iter_mut().zip(body.encode_utf16().take(255)) {
        *dst = src;
    }

    unsafe {
        let _ = Shell_NotifyIconW(NIM_ADD, &data);
        let _ = Shell_NotifyIconW(NIM_DELETE, &data);
    }
}

#[cfg(not(windows))]
fn show_windows_balloon(_title: &str, _body: &str) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitize_text_masks_invoice_numbers_and_amounts() {
        let body = "发现疑似重复发票 25312000000123456789，金额 ¥12,345.67，共 3 项待核实";
        let safe = sanitize_text(body, 80);
        assert!(!safe.contains("25312000000123456789"));
        assert!(!safe.contains("12,345.67"));
        assert!(safe.contains("***"));
        assert!(safe.contains("[金额已脱敏]"));
        assert!(safe.contains("3 项待核实"));
    }

    #[test]
    fn validate_route_allows_only_internal_whitelist() {
        assert_eq!(
            validate_route(Some("/invoice?tab=folder")),
            Some("/invoice?tab=folder".into())
        );
        assert_eq!(
            validate_route(Some("/assistant/abc-123")),
            Some("/assistant/abc-123".into())
        );
        assert_eq!(validate_route(Some("https://evil.example/")), None);
        assert_eq!(validate_route(Some("//evil.example/a")), None);
        assert_eq!(validate_route(Some("/review/../admin")), None);
        assert_eq!(validate_route(Some("/unknown")), None);
    }
}

/// 发票风险只发固定脱敏文本。路由与授权范围只在 Rust 内存里，点击时重新校验设备会话。
#[cfg(windows)]
pub(crate) fn invoice_toast(on_click: impl Fn() + Send + Sync + 'static) -> Result<(), String> {
    use windows::{core::{HSTRING, IInspectable}, Data::Xml::Dom::XmlDocument, Foundation::TypedEventHandler,
                  UI::Notifications::{ToastNotification, ToastNotificationManager}};
    let xml = XmlDocument::new().map_err(|_|"系统通知不可用")?;
    xml.LoadXml(&HSTRING::from("<toast><visual><binding template='ToastGeneric'><text>商衡SI</text><text>有发票收录记录需要核实，点击查看。</text></binding></visual></toast>"))
        .map_err(|_|"系统通知不可用")?;
    let toast = ToastNotification::CreateToastNotification(&xml).map_err(|_|"系统通知不可用")?;
    toast.Activated(&TypedEventHandler::<ToastNotification,IInspectable>::new(move |_,_| {
        on_click(); Ok(())
    })).map_err(|_|"无法启用通知跳转")?;
    let notifier=ToastNotificationManager::CreateToastNotifierWithId(&HSTRING::from(crate::APP_IDENTIFIER))
        .map_err(|_|"无法创建系统通知")?;
    notifier.Show(&toast).map_err(|_|"系统通知未送达".into())
}
#[cfg(not(windows))]
pub(crate) fn invoice_toast(_: impl Fn() + Send + Sync + 'static) -> Result<(), String> {
    Err("系统通知仅支持正式 Windows 客户端".into())
}
