//! 原生文件保存对话框桥接（V39-A-02）：
//! - 严禁向远端页面开放任意路径读写；
//! - 前端仅传入建议文件名与待导出字节（经严格清洗文件名与大小上限校验），保存目标路径必须由用户在原生系统对话框中亲选。

use base64::Engine;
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

/// 清洗前端建议的文件名：
/// - 仅保留最后一段文件名，剥离路径穿越与目录前缀；
/// - 替换 Windows 非法文件名字符；
/// - 限制长度，空名回退 `"导出文件"`。
pub fn sanitize_filename(raw: &str) -> String {
    let base = raw
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or("")
        .trim();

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

/// 解码 Base64 并弹出 Windows 原生「另存为」对话框保存文件。
pub fn save_base64_via_dialog(
    app: &AppHandle,
    filename: &str,
    base64_data: &str,
) -> Result<SaveFileResult, String> {
    // 粗略估算 Base64 体积，提前拦截超大负载
    if base64_data.len() > MAX_SAVE_BYTES / 3 * 4 + 16 {
        return Err("导出文件超过桌面端单次保存上限（64 MB）".into());
    }
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(base64_data.trim())
        .map_err(|_| "导出数据编码无效".to_string())?;
    if bytes.len() > MAX_SAVE_BYTES {
        return Err("导出文件超过桌面端单次保存上限（64 MB）".into());
    }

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

    fs::write(&path_buf, &bytes).map_err(|e| format!("写入文件失败: {e}"))?;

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
        assert_eq!(sanitize_filename(r"C:\Windows\System32\report.pdf"), "report.pdf");
        assert_eq!(sanitize_filename("   ...  "), "导出文件");
        assert_eq!(sanitize_filename("审核报告_2026.docx"), "审核报告_2026.docx");
    }
}
