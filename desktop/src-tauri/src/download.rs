//! 原生文件保存对话框桥接（V39-A-02 / V39-A-04）：
//! - 严禁向远端页面开放任意路径读写；
//! - V39-A-04 升级为 Tauri 2 原始二进制 IPC（`InvokeBody::Raw`）直接写盘，彻底消除 Base64 膨胀与多次拷贝；
//! - 文件名经 UTF-8 百分号解码与严格清洗，保存目标路径必须由用户在原生系统对话框中亲选。

use serde::Serialize;
use std::fs;
use std::path::Path;
use tauri::AppHandle;
use tauri_plugin_dialog::DialogExt;

/// 单次导出保存大小上限（64 MB），覆盖 Word / Excel / 发票排版 PDF。
pub const MAX_SAVE_BYTES: usize = 64 * 1024 * 1024;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SaveFileResult {
    pub status: String,
    pub file_name: Option<String>,
}

/// 解码 HTTP 请求头 `x-si-filename` 中的 UTF-8 百分号编码（非法序列安全回退原文）。
pub fn decode_percent_filename(raw: &str) -> String {
    let bytes = raw.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Some(hi), Some(lo)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                out.push((hi << 4) | lo);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8(out).unwrap_or_else(|_| raw.to_string())
}

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

/// 清洗前端建议的文件名：
/// - 仅保留最后一段文件名，剥离路径穿越与目录前缀；
/// - 替换 Windows 非法文件名字符；
/// - 限制长度，空名回退 `"导出文件"`。
pub fn sanitize_filename(raw: &str) -> String {
    let base = raw.rsplit(['/', '\\']).next().unwrap_or("").trim();

    let mut cleaned: String = base
        .chars()
        .filter(|c| !c.is_control())
        .map(|c| match c {
            '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*' => '_',
            _ => c,
        })
        .collect();

    cleaned = cleaned.trim_matches([' ', '.']).to_string();
    if cleaned.is_empty() {
        return "导出文件".into();
    }

    if cleaned.chars().count() > 120 {
        cleaned = cleaned.chars().take(120).collect();
    }
    cleaned
}

/// 校验原始导出字节大小上限。
pub fn validate_save_size(len: usize) -> Result<(), String> {
    if len > MAX_SAVE_BYTES {
        return Err("导出文件超过桌面端单次保存上限（64 MB）".into());
    }
    Ok(())
}

fn filter_for_extension(ext: &str) -> Option<(&'static str, &'static [&'static str])> {
    match ext {
        "docx" => Some(("Word 文档", &["docx"])),
        "xlsx" => Some(("Excel 工作簿", &["xlsx"])),
        "pdf" => Some(("PDF 文档", &["pdf"])),
        "txt" => Some(("文本文档", &["txt"])),
        "csv" => Some(("CSV 表格", &["csv"])),
        "zip" => Some(("压缩包", &["zip"])),
        _ => None,
    }
}

/// 接收原始二进制字节并弹出 Windows 原生「另存为」对话框直接写盘（零 Base64 拷贝）。
pub fn save_raw_bytes_via_dialog(
    app: &AppHandle,
    filename: &str,
    bytes: &[u8],
) -> Result<SaveFileResult, String> {
    validate_save_size(bytes.len())?;

    let safe_name = sanitize_filename(filename);
    let ext = Path::new(&safe_name)
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();

    let mut dialog = app.dialog().file().set_file_name(&safe_name);
    if let Some((desc, exts)) = filter_for_extension(&ext) {
        dialog = dialog.add_filter(desc, exts);
    }

    let Some(file_path) = dialog.blocking_save_file() else {
        return Ok(SaveFileResult {
            status: "cancelled".into(),
            file_name: None,
        });
    };

    let path_buf = file_path
        .into_path()
        .map_err(|_| "无法解析所选保存路径".to_string())?;

    fs::write(&path_buf, bytes).map_err(|e| format!("写入文件失败: {e}"))?;

    let saved_name = path_buf
        .file_name()
        .and_then(|n| n.to_str())
        .map(|s| s.to_string())
        .unwrap_or(safe_name);

    Ok(SaveFileResult {
        status: "saved".into(),
        file_name: Some(saved_name),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitize_filename_strips_traversal_and_invalid_chars() {
        assert_eq!(sanitize_filename("../../evil:file?.docx"), "evil_file_.docx");
        assert_eq!(
            sanitize_filename(r"C:\Windows\System32\report.pdf"),
            "report.pdf"
        );
        assert_eq!(sanitize_filename("   ...  "), "导出文件");
        assert_eq!(
            sanitize_filename("审核报告_2026.docx"),
            "审核报告_2026.docx"
        );
    }

    #[test]
    fn decode_percent_filename_handles_utf8_cjk_and_sanitizes() {
        let encoded = "%E5%AE%A1%E6%A0%B8%E6%8A%A5%E5%91%8A_2026.docx";
        let decoded = decode_percent_filename(encoded);
        assert_eq!(decoded, "审核报告_2026.docx");
        assert_eq!(sanitize_filename(&decoded), "审核报告_2026.docx");
    }

    #[test]
    fn validate_save_size_enforces_limit() {
        assert!(validate_save_size(0).is_ok());
        assert!(validate_save_size(MAX_SAVE_BYTES).is_ok());
        assert!(validate_save_size(MAX_SAVE_BYTES + 1).is_err());
    }
}
