use tauri::{command, Emitter};

mod diagnostics;
mod pdf_engine;
#[cfg(target_os = "windows")]
mod pdfium_print;

#[cfg(target_os = "windows")]
fn check_windows_version() -> Result<(), String> {
    use windows::core::*;
    use windows::Win32::System::Registry::*;

    unsafe {
        let mut hkey = HKEY::default();
        let result = RegOpenKeyExW(
            HKEY_LOCAL_MACHINE,
            w!("SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion"),
            0,
            KEY_READ,
            &mut hkey,
        );

        if result.is_ok() {
            let mut build_number = [0u16; 256];
            let mut build_number_size = (build_number.len() * 2) as u32;

            let result = RegQueryValueExW(
                hkey,
                w!("CurrentBuildNumber"),
                None,
                None,
                Some(build_number.as_mut_ptr() as *mut u8),
                Some(&mut build_number_size),
            );

            let _ = RegCloseKey(hkey);

            if result.is_ok() {
                let build_str = String::from_utf16_lossy(&build_number[..(build_number_size as usize / 2)]);
                let build_str = build_str.trim_end_matches('\0');

                if let Ok(build) = build_str.parse::<u32>() {
                    if build < 17134 {
                        return Err(format!(
                            "您的系统版本不支持本应用。\n\n当前系统：Windows (Build {})\n\n需要：Windows 10 1803 (Build 17134) 或 Windows 11",
                            build
                        ));
                    }
                    return Ok(());
                }
            }
        }

        Ok(())
    }
}

#[cfg(target_os = "windows")]
fn show_error_dialog(message: &str) {
    use windows::core::*;
    use windows::Win32::UI::WindowsAndMessaging::*;

    unsafe {
        let _ = MessageBoxW(
            None,
            &HSTRING::from(message),
            &HSTRING::from("商衡发票管家"),
            MB_ICONERROR | MB_OK,
        );
    }
}
use pdf_engine::{PrinterInfo, FileData, RenderedPage, ComGuard, LayoutRenderRequest, PdfTextResult};
#[cfg(feature = "ocr")]
use pdf_engine::{OcrResult, RenderedOcrPage};

// =====================================================
// Tauri Commands
// =====================================================

/// Read files from given paths (for drag-and-drop and dialog plugin)
#[command]
async fn open_invoice_files(paths: Vec<String>) -> Result<Vec<FileData>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        pdf_engine::read_invoice_files(paths)
    }).await.map_err(|e| format!("文件读取任务失败: {}", e))?
}

/// Parse OFD file: returns SVG vector rendering + structured invoice data from XML.
/// Skips OCR — invoice fields are extracted directly from OFD metadata.
#[command]
fn parse_ofd(ofd_path: String) -> Result<invoice_engine::OfdResult, String> {
    invoice_engine::parse_ofd_file(&ofd_path)
}

/// Parse standalone XML 数电票 file: extracts structured invoice data.
/// XML 数电票 is a pure data format with no layout info — cannot be rendered as a visual page.
/// Used for file list display, summary export, and batch rename.
#[command]
async fn parse_xml_invoice(xml_path: String) -> Result<invoice_engine::XmlInvoiceInfo, String> {
    tauri::async_runtime::spawn_blocking(move || {
        invoice_engine::parse_xml_invoice(&xml_path)
    }).await.map_err(|e| format!("XML 解析任务失败: {}", e))?
}

/// Fallback: extract OFD pages as bitmap images (legacy path).
/// Used when parse_ofd fails (e.g., vector-only OFD with no parseable XML).
#[command]
fn open_ofd_images(ofd_path: String) -> Result<Vec<FileData>, String> {
    let path = std::path::Path::new(&ofd_path);
    let name = path.file_name()
        .map(|n| n.to_string_lossy().to_string())
        .unwrap_or_else(|| "unknown".to_string());
    let stem = path.file_stem()
        .map(|n| n.to_string_lossy().to_string())
        .unwrap_or_else(|| name.clone());
    let size = path.metadata().ok().map(|m| m.len()).unwrap_or(0);

    let images = invoice_engine::extract_ofd_images_raw(&ofd_path)?;
    let mut results = Vec::new();
    for (idx, img) in images.iter().enumerate() {
        let base_name = stem.as_str();
        results.push(FileData {
            name: if images.len() > 1 {
                format!("{}_第{}页.ofd", base_name, idx + 1)
            } else {
                name.clone()
            },
            ext: img.ext.clone(),
            size,
            data_url: img.data_url.clone(),
            path: None,
            orig_w: Some(img.width),
            orig_h: Some(img.height),
        });
    }
    Ok(results)
}

/// List available printers
#[command]
fn get_printers() -> Result<Vec<PrinterInfo>, String> {
    pdf_engine::list_printers()
}

/// Render PDF pages to images using Windows native API
/// - `use_jpeg`: if true, encode as JPEG for faster loading (default: true for preview)
#[command]
async fn render_pdf_pages(pdf_path: String, dpi: Option<u32>, use_jpeg: Option<bool>) -> Result<Vec<RenderedPage>, String> {
    use std::sync::atomic::Ordering;
    if pdf_engine::SHUTTING_DOWN.load(Ordering::SeqCst) {
        return Err("应用正在关闭".to_string());
    }
    let d = dpi.unwrap_or(pdf_engine::RENDER_DPI);
    let j = use_jpeg.unwrap_or(true);
    tauri::async_runtime::spawn_blocking(move || {
        pdf_engine::render_pdf_pages(&pdf_path, d, j)
    }).await.map_err(|e| e.to_string())?
}

#[command]
async fn render_pdf_pages_pdfium(pdf_path: String, dpi: Option<u32>, use_jpeg: Option<bool>) -> Result<Vec<RenderedPage>, String> {
    use std::sync::atomic::Ordering;
    if pdf_engine::SHUTTING_DOWN.load(Ordering::SeqCst) {
        return Err("应用正在关闭".to_string());
    }
    let d = dpi.unwrap_or(pdf_engine::RENDER_DPI);
    let j = use_jpeg.unwrap_or(true);
    tauri::async_runtime::spawn_blocking(move || {
        pdf_engine::render_pdf_pages_pdfium(&pdf_path, d, j)
    }).await.map_err(|e| e.to_string())?
}

#[command]
fn check_winrt_pdf() -> bool {
    pdf_engine::check_winrt_pdf_available()
}

/// Render PDF pages AND run OCR in one pass — avoids IPC round-trip.
/// Returns preview images + OCR results together.
#[cfg(feature = "ocr")]
#[command]
fn render_and_ocr_pdf(pdf_path: String, dpi: Option<u32>, ocr_precision: Option<String>) -> Result<Vec<RenderedOcrPage>, String> {
    use std::sync::atomic::Ordering;
    if pdf_engine::SHUTTING_DOWN.load(Ordering::SeqCst) {
        return Err("应用正在关闭".to_string());
    }
    pdf_engine::render_and_ocr_pdf(&pdf_path, dpi.unwrap_or(pdf_engine::RENDER_DPI), ocr_precision.as_deref())
}

/// Open a file with the default application (for auto-opening saved PDFs)
#[command]
fn open_file(path: String) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    {
        shell_execute("open", &path)?;
    }
    Ok(())
}

/// Check whether a path exists and whether it's a directory
#[command]
fn check_path_exists(path: String) -> Result<serde_json::Value, String> {
    let p = std::path::Path::new(&path);
    Ok(serde_json::json!({
        "exists": p.exists(),
        "isDir": p.is_dir(),
        "isFile": p.is_file(),
        "path": path
    }))
}

/// Copy a file from srcPath to destPath.
/// Creates parent directories for the destination if they don't exist.
#[command]
fn copy_file(src_path: String, dest_path: String) -> Result<serde_json::Value, String> {
    let src = std::path::Path::new(&src_path);
    if !src.exists() {
        return Err(format!("Failed to copy file: 源文件不存在: {}", src_path));
    }
    let dest = std::path::Path::new(&dest_path);
    if let Some(parent) = dest.parent() {
        if !parent.exists() {
            std::fs::create_dir_all(parent)
                .map_err(|e| format!("Failed to copy file: 无法创建目标目录 '{}': {}", parent.display(), e))?;
        }
    }
    let size = std::fs::copy(src, dest)
        .map_err(|e| format!("Failed to copy file: {} → {}: {}", src_path, dest_path, e))?;
    Ok(serde_json::json!({
        "success": true,
        "srcPath": src_path,
        "destPath": dest_path,
        "size": size
    }))
}

/// Rename/move a file from srcPath to destPath.
/// Tries atomic fs::rename first; falls back to copy+delete on cross-device errors.
/// Creates parent directories for the destination if they don't exist.
/// Will NOT overwrite an existing destination file.
#[command]
async fn rename_file(src_path: String, dest_path: String) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let src = std::path::Path::new(&src_path);
        if !src.exists() {
            return Err(format!("源文件不存在: {}", src_path));
        }
        let dest = std::path::Path::new(&dest_path);
        if dest.exists() {
            return Err(format!("目标文件已存在: {}", dest_path));
        }
        if let Some(parent) = dest.parent() {
            if !parent.exists() {
                std::fs::create_dir_all(parent)
                    .map_err(|e| format!("无法创建目标目录 '{}': {}", parent.display(), e))?;
            }
        }
        // Try atomic rename first (same device)
        match std::fs::rename(src, dest) {
            Ok(()) => {}
            Err(e) => {
                // On cross-device error, fall back to copy + delete
                if e.raw_os_error() == Some(17) {
                    // ERROR_NOT_SAME_DEVICE on Windows
                    let size = std::fs::copy(src, dest)
                        .map_err(|e2| format!("跨盘符复制失败 {} → {}: {}", src_path, dest_path, e2))?;
                    std::fs::remove_file(src)
                        .map_err(|e2| format!("删除源文件失败 {}: {}", src_path, e2))?;
                    return Ok(serde_json::json!({
                        "success": true,
                        "srcPath": src_path,
                        "destPath": dest_path,
                        "size": size,
                        "fallback": "copy_delete"
                    }));
                }
                return Err(format!("重命名失败 {} → {}: {}", src_path, dest_path, e));
            }
        }
        Ok(serde_json::json!({
            "success": true,
            "srcPath": src_path,
            "destPath": dest_path
        }))
    }).await.map_err(|e| format!("任务执行失败: {}", e))?
}

/// Write UTF-8 text content to a file (creates parent dirs if needed).
/// Used by the CSV summary export feature.
#[command]
async fn write_text_file(path: String, content: String) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let dest = std::path::Path::new(&path);
        if let Some(parent) = dest.parent() {
            if !parent.exists() {
                std::fs::create_dir_all(parent)
                    .map_err(|e| format!("无法创建目录 '{}': {}", parent.display(), e))?;
            }
        }
        std::fs::write(dest, &content)
            .map_err(|e| format!("写入文件失败: {}", e))?;
        Ok(serde_json::json!({ "success": true, "path": path }))
    }).await.map_err(|e| format!("任务执行失败: {}", e))?
}

/// Write base64-encoded binary content to a file (creates parent dirs if needed).
/// Used by the Excel (.xlsx) summary export feature.
#[command]
async fn write_binary_file(path: String, base64_content: String) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        use base64::Engine as _;
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(base64_content.trim())
            .map_err(|e| format!("二进制编码无效: {}", e))?;
        let dest = std::path::Path::new(&path);
        if let Some(parent) = dest.parent() {
            if !parent.exists() {
                std::fs::create_dir_all(parent)
                    .map_err(|e| format!("无法创建目录 '{}': {}", parent.display(), e))?;
            }
        }
        std::fs::write(dest, &bytes)
            .map_err(|e| format!("写入文件失败: {}", e))?;
        Ok(serde_json::json!({ "success": true, "path": path }))
    }).await.map_err(|e| format!("任务执行失败: {}", e))?
}

/// Read a UTF-8 text file. Used by the settings import feature.
#[command]
async fn read_text_file(path: String) -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(move || {
        std::fs::read_to_string(&path)
            .map_err(|e| format!("读取文件失败: {}", e))
    }).await.map_err(|e| format!("任务执行失败: {}", e))?
}

/// OCR an image from base64 data URL or file path, return structured result with text + word coordinates.
/// When `filePath` is provided, Rust reads the image directly from disk — skipping the
/// expensive base64 encode→IPC→decode round-trip (saves ~30% data + CPU for large images).
/// Falls back to `dataUrl` when `filePath` is None or file read fails.
///
/// **Async command**: MNN 推理单页要 1~3s。同步命令由 Tauri 跑在主线程上，会把事件循环
/// 一起阻塞住 —— 表现就是识别期间窗口「未响应」、进度与重绘全部停摆。这里跑 spawn_blocking。
#[cfg(feature = "ocr")]
#[command]
async fn ocr_image(data_url: String, file_path: Option<String>, ocr_precision: Option<String>) -> Result<OcrResult, String> {
    tauri::async_runtime::spawn_blocking(move || {
        use std::sync::atomic::Ordering;
        if pdf_engine::SHUTTING_DOWN.load(Ordering::SeqCst) {
            return Err("应用正在关闭".to_string());
        }
        pdf_engine::ocr_image(&data_url, file_path.as_deref(), ocr_precision.as_deref())
    })
    .await
    .map_err(|e| format!("OCR任务失败: {}", e))?
}

/// Render a single PDF page and run OCR on it — zero IPC round-trip.
/// The frontend calls this instead of `render_pdf_pages` + `ocr_image` for PDF pages,
/// avoiding the expensive Rust→base64→IPC→frontend→downsample→base64→IPC→Rust cycle.
///
/// **Async command**：同 `ocr_image` —— 这个命令内部还有 WinRT 渲染的阻塞等待，
/// 放主线程上会把窗口一起拖死。见 `ocr_image` 的说明。
#[cfg(feature = "ocr")]
#[command]
async fn ocr_pdf_page(pdf_path: String, page_index: u32, dpi: Option<u32>, ocr_precision: Option<String>) -> Result<OcrResult, String> {
    tauri::async_runtime::spawn_blocking(move || {
        use std::sync::atomic::Ordering;
        if pdf_engine::SHUTTING_DOWN.load(Ordering::SeqCst) {
            return Err("应用正在关闭".to_string());
        }
        pdf_engine::ocr_pdf_page(&pdf_path, page_index, dpi, ocr_precision.as_deref())
    })
    .await
    .map_err(|e| format!("OCR任务失败: {}", e))?
}

/// Check whether OCR feature is available at runtime.
/// Frontend calls this once at startup to decide whether to show OCR UI.
#[command]
fn check_ocr_available() -> bool {
    pdf_engine::check_ocr_available()
}

/// Extract text with coordinates from a PDF page's content stream.
/// No OCR needed — parses the PDF's native text layer directly.
/// ~5ms per page vs ~1-3s for OCR. Works in lightweight (non-OCR) builds.
///
/// Uses `spawn_blocking` to run CPU-intensive PDF parsing off the IPC thread,
/// preventing IPC message pump starvation that causes `ERR_CONNECTION_REFUSED`.
#[command]
async fn extract_pdf_text(pdf_path: String, page_idx: u32) -> Result<PdfTextResult, String> {
    tauri::async_runtime::spawn_blocking(move || {
        pdf_engine::extract_pdf_text(&pdf_path, page_idx)
            .map_err(|e| e.to_string())
    })
    .await
    .map_err(|e| format!("PDF文字提取任务失败: {}", e))?
}

/// Extract text from multiple pages in a PDF in parallel, with only one PDF file open.
/// ~5ms per page, with parallelism (rayon) for multi-page PDFs.
/// Uses `spawn_blocking` to run CPU-intensive PDF parsing off the IPC thread.
#[command]
async fn extract_pdf_texts(pdf_path: String, page_indices: Vec<u32>) -> Result<std::collections::HashMap<u32, PdfTextResult>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        pdf_engine::extract_pdf_texts(&pdf_path, &page_indices)
            .map_err(|e| e.to_string())
    })
    .await
    .map_err(|e| format!("PDF文字提取任务失败: {}", e))?
}

/// Get user Downloads directory path
#[command]
fn get_downloads_dir() -> Result<String, String> {
    dirs::download_dir()
        .map(|p| p.to_string_lossy().to_string())
        .ok_or_else(|| "无法获取下载目录".to_string())
}

/// Get app version from Cargo.toml (compiled in at build time)
#[command]
fn get_app_version() -> String {
    env!("CARGO_PKG_VERSION").to_string()
}

/// Get backend configuration (for runtime DPI validation)
#[command]
fn get_config() -> Result<serde_json::Value, String> {
    Ok(serde_json::json!({
        "renderDpi": pdf_engine::RENDER_DPI,
        // 编译期 OCR feature，自更新挑选产物用（比异步探测更早、更可靠）
        "hasOcr": cfg!(feature = "ocr"),
    }))
}

/// Get system temp directory path (for print output)
#[command]
fn get_temp_dir() -> Result<String, String> {
    let temp = std::env::temp_dir();
    // Ensure the temp dir exists
    let _ = std::fs::create_dir_all(&temp);
    Ok(temp.to_string_lossy().to_string())
}

/// Show the main window — called by frontend after splash screen renders
#[command]
fn show_window(app: tauri::AppHandle) {
    use tauri::Manager;
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
    }
}

// =====================================================
// New Commands: Trim Image & Layout-based PDF Generation
// =====================================================

/// 白边裁剪结果：裁剪后的图像 + 裁剪框（供 PDF 直通路径做矢量裁切换算）
#[derive(serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct TrimImageResult {
    data_url: String,
    /// [x, y, w, h]，像素坐标、原点左上，基于入参位图；未检测到白边时为 None
    trim_box: Option<pdf_engine::TrimBox>,
}

/// Trim white edges for a batch of images in ONE IPC round-trip.
/// Rust 内 rayon 并行，替代前端逐张串行 invoke；单张解码/编码失败返回 null
/// （前端跳过该张），不会像逐张那样「一张失败整批中断」。
/// `trim_box` 语义与单张命令完全一致：像素坐标、原点左上，基于入参位图。
#[command]
async fn trim_images_batch(data_urls: Vec<String>, pad: Option<u32>) -> Result<Vec<Option<TrimImageResult>>, String> {
    use base64::Engine;
    use rayon::prelude::*;
    use std::io::Cursor;

    tauri::async_runtime::spawn_blocking(move || {
        let pad = pad.unwrap_or(pdf_engine::TRIM_PAD_DEFAULT).min(pdf_engine::TRIM_PAD_MAX);
        let results: Vec<Option<TrimImageResult>> = data_urls
            .par_iter()
            .map(|data_url| {
                let img = pdf_engine::decode_base64_image(data_url).ok()?;
                let (trimmed, trim_box) = pdf_engine::trim_white_edges(&img, pdf_engine::WHITE_THRESHOLD, pad);
                let mut buf = Cursor::new(Vec::new());
                trimmed.write_to(&mut buf, image::ImageFormat::Png).ok()?;
                let b64 = base64::engine::general_purpose::STANDARD.encode(buf.into_inner());
                Some(TrimImageResult {
                    data_url: format!("data:image/png;base64,{}", b64),
                    trim_box,
                })
            })
            .collect();
        Ok::<_, String>(results)
    })
    .await
    .map_err(|e| format!("批量裁剪任务失败: {}", e))?
}

/// Enhance a faint/blurry invoice image (levels stretch + gamma + unsharp mask).
/// Reads the original file at FULL resolution so print clarity is preserved —
/// the preview thumbnail is never used as enhancement source.
/// Returns enhanced JPEG data URL with EXIF orientation baked into pixels.
///
/// **Async command**: CPU-intensive pixel work runs on spawn_blocking,
/// keeping the IPC thread free (same pattern as extract_pdf_text).
#[command]
async fn enhance_image(file_path: String) -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(move || {
        pdf_engine::enhance_image(&file_path)
    })
    .await
    .map_err(|e| format!("图片增强任务失败: {}", e))?
}

/// 清晰度体检：只读文件头算出每张发票折算后的实际打印 DPI，
/// 不解码像素，毫秒级。矢量电子发票标记 vector（与分辨率无关）。
#[command]
async fn audit_clarity(request: LayoutRenderRequest) -> Result<Vec<pdf_engine::ClarityInfo>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        Ok(pdf_engine::audit_clarity(&request))
    })
    .await
    .map_err(|e| format!("清晰度体检任务失败: {}", e))?
}

/// Generate PDF from layout request (files + pages + settings).
/// Replaces JS `renderPageToCanvas` + `generate_pdf_from_pages`.
/// Emits `pdf-progress` events to the frontend with { phase, current, total }.
///
/// **Async command**: runs PDF generation on tokio::task::spawn_blocking so
/// the IPC thread is freed immediately. This ensures the frontend JS thread
/// can process pdf-progress events and update the UI (progress bar) while
/// the CPU-heavy work proceeds in the background — no UI freeze.
///
/// - `print_after`: if `Some(true)` (default), print after generating; if `Some(false)`, skip print.
#[command]
async fn generate_pdf_from_layout(
    app: tauri::AppHandle,
    request: LayoutRenderRequest,
    output_path: String,
    direct_print: Option<bool>,
    printer_name: Option<String>,
    print_after: Option<bool>,
) -> Result<pdf_engine::PdfResult, String> {
    use std::sync::atomic::Ordering;

    if pdf_engine::SHUTTING_DOWN.load(Ordering::SeqCst) {
        return Err("应用正在关闭".to_string());
    }

    let output = std::path::PathBuf::from(&output_path);
    let app_handle = app.clone();

    let progress_cb: pdf_engine::ProgressFn = Box::new(move |phase, current, total| {
        let _ = app_handle.emit("pdf-progress", serde_json::json!({
            "phase": phase,
            "current": current,
            "total": total,
        }));
    });

    let output_for_print = output.clone();
    let print_settings = (
        request.settings.copies,
        request.settings.duplex,
        request.settings.color_mode.clone(),
        request.settings.fit_mode.clone(),
        request.settings.paper_w,
        request.settings.paper_h,
    );
    let request = request;
    tauri::async_runtime::spawn_blocking(move || {
        pdf_engine::generate_pdf_from_layout(&request, &output, Some(progress_cb))
    })
    .await
    .map_err(|e| format!("PDF生成任务失败: {}", e))?
    .map_err(|e| format!("PDF生成失败: {}", e))?;

    let should_print = print_after.unwrap_or(true);
    let is_direct = direct_print.unwrap_or(false);

    #[cfg(target_os = "windows")]
    let mut shell_fallback_open = false;
    #[cfg(not(target_os = "windows"))]
    let shell_fallback_open = false;
    #[cfg(target_os = "windows")]
    if should_print {
        if is_direct {
            let resolved_printer = match &printer_name {
                Some(name) if !name.is_empty() => name.clone(),
                _ => pdf_engine::get_default_printer_name()
                    .ok_or("未找到默认打印机".to_string())?,
            };
            if let Some(sumatra) = pdf_engine::find_sumatrapdf() {
                let settings_str = pdf_engine::build_sumatra_print_settings(
                    print_settings.0,
                    print_settings.1,
                    &print_settings.2,
                    &print_settings.3,
                    Some(print_settings.4),
                    Some(print_settings.5),
                );
                pdf_engine::print_with_sumatrapdf(
                    &sumatra.path, &output_for_print, &resolved_printer, &settings_str,
                )?;
            } else {
                let printed = shell_execute_print(&output_for_print, printer_name.as_deref())?;
                if !printed {
                    shell_fallback_open = true;
                }
            }
        } else {
            shell_execute("open", &output_for_print.to_string_lossy())?;
        }
    }

    let msg = if !should_print {
        "PDF已生成".to_string()
    } else if shell_fallback_open {
        "PDF阅读器不支持静默打印，已打开PDF，请手动打印".to_string()
    } else if is_direct {
        if let Some(name) = printer_name {
            format!("已发送到打印机「{}」", name)
        } else {
            "已发送到默认打印机".to_string()
        }
    } else {
        "已打开PDF，请在阅读器中打印".to_string()
    };

    Ok(pdf_engine::PdfResult {
        success: true,
        message: msg,
        pdf_path: Some(output_for_print.to_string_lossy().to_string()),
        warnings: None,
    })
}

/// Print or open an existing PDF file (skip PDF generation).
/// Used when the PDF hasn't changed since the last save/print.
#[command]
fn print_pdf_file(
    pdf_path: String,
    direct_print: Option<bool>,
    printer_name: Option<String>,
) -> Result<pdf_engine::PdfResult, String> {
    let output = std::path::Path::new(&pdf_path);
    if !output.exists() {
        return Err("PDF文件不存在".to_string());
    }

    let is_direct = direct_print.unwrap_or(false);

    #[cfg(target_os = "windows")]
    let mut shell_fallback_open = false;
    #[cfg(not(target_os = "windows"))]
    let shell_fallback_open = false;
    #[cfg(target_os = "windows")]
    {
        if is_direct {
            let printed = shell_execute_print(output, printer_name.as_deref())?;
            if !printed {
                shell_fallback_open = true;
            }
        } else {
            shell_execute("open", &output.to_string_lossy())?;
        }
    }

    let msg = if shell_fallback_open {
        "PDF阅读器不支持静默打印，已打开PDF，请手动打印".to_string()
    } else if is_direct {
        if let Some(name) = printer_name {
            format!("已直接打印 → {}", name)
        } else {
            "已直接打印 → 默认打印机".to_string()
        }
    } else {
        "已打开PDF，请在阅读器中选择打印".to_string()
    };

    Ok(pdf_engine::PdfResult {
        success: true,
        message: msg,
        pdf_path: Some(output.to_string_lossy().to_string()),
        warnings: None,
    })
}

/// Check if SumatraPDF is available on the system
#[command]
fn check_sumatrapdf_available() -> bool {
    pdf_engine::find_sumatrapdf().is_some()
}

/// Check if pdfium.dll is available for vector printing
#[command]
fn check_pdfium_available() -> bool {
    #[cfg(target_os = "windows")]
    {
        pdfium_print::find_pdfium_dll().is_some()
    }
    #[cfg(not(target_os = "windows"))]
    {
        false
    }
}

/// Print a PDF file using PDFium vector rendering (EMF → printer DC).
/// Generates PDF from layout, then prints via PDFium. Saves PDF path for cache reuse.
#[cfg(target_os = "windows")]
#[command]
async fn pdfium_vector_print(
    app: tauri::AppHandle,
    request: LayoutRenderRequest,
    printer_name: Option<String>,
    copies: u32,
    duplex: bool,
    collate: Option<bool>,
) -> Result<pdf_engine::PdfResult, String> {
    use std::sync::atomic::Ordering;

    if pdf_engine::SHUTTING_DOWN.load(Ordering::SeqCst) {
        return Err("应用正在关闭".to_string());
    }

    let resolved_printer = match printer_name {
        Some(name) if !name.is_empty() => name,
        _ => pdf_engine::get_default_printer_name()
            .ok_or("未找到默认打印机，请在系统设置中配置打印机，或在打印设置中手动选择。")?,
    };

    let color_mode = request.settings.color_mode.clone();
    let paper_w = request.settings.paper_w;
    let paper_h = request.settings.paper_h;

    let app_handle = app.clone();
    let progress_cb: pdf_engine::ProgressFn = Box::new(move |phase, current, total| {
        let _ = app_handle.emit("pdf-progress", serde_json::json!({
            "phase": phase,
            "current": current,
            "total": total,
        }));
    });

    let temp_dir = std::env::temp_dir().join("shangheng_invoice_pdfium");
    let _ = std::fs::create_dir_all(&temp_dir);
    let output_path = temp_dir.join("pdfium_cache.pdf");

    let output_path_for_print = output_path.clone();
    let _pdf_result = tauri::async_runtime::spawn_blocking(move || {
        pdf_engine::generate_pdf_from_layout(&request, &output_path, Some(progress_cb))
    })
    .await
    .map_err(|e| format!("PDF生成任务失败: {}", e))?
    .map_err(|e| {
        let _ = std::fs::remove_file(&output_path_for_print);
        format!("PDF生成失败: {}", e)
    })?;

    let pdf_path_str = output_path_for_print.to_string_lossy().to_string();

    let result = pdfium_print_pdf(
        app,
        pdf_path_str,
        Some(resolved_printer),
        copies,
        duplex,
        collate,
        color_mode,
        paper_w,
        paper_h,
    ).await?;

    Ok(result)
}

/// 分组任务使用独立的临时文件，预览、导出和直打共用现有 PDF 排版。
#[cfg(target_os = "windows")]
#[command]
async fn invoice_group_output(
    request: LayoutRenderRequest,
    action: String,
    preview_page: Option<usize>,
    output_path: Option<String>,
    printer_name: Option<String>,
    copies: u32,
    collate: bool,
    force_custom: Option<bool>,
) -> Result<serde_json::Value, String> {
    use std::sync::atomic::{AtomicU64, Ordering};
    static NEXT_FILE: AtomicU64 = AtomicU64::new(0);
    tauri::async_runtime::spawn_blocking(move || {
        let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
            .map_err(|e| e.to_string())?.as_nanos();
        let path = std::env::temp_dir().join(format!(
            "shangheng-group-{}-{stamp}-{}.pdf", std::process::id(), NEXT_FILE.fetch_add(1, Ordering::Relaxed)
        ));
        let result = (|| {
            pdf_engine::generate_pdf_from_layout(&request, &path, None)?;
            match action.as_str() {
                "preview" => {
                    let path = path.to_str().ok_or("临时文件路径无效")?;
                    let page = pdf_engine::render_pdfium_pages(path, 88, true, Some(preview_page.unwrap_or(0)))?
                        .into_iter().next().ok_or("本组没有可预览的纸张")?;
                    Ok(serde_json::json!({ "image": page.image_data_url }))
                }
                "save" => {
                    std::fs::copy(&path, output_path.ok_or("缺少保存路径")?)
                        .map_err(|e| format!("保存本组 PDF 失败：{e}"))?;
                    Ok(serde_json::json!({ "saved": true }))
                }
                "print" => {
                    let printer = printer_name.filter(|s| !s.is_empty())
                        .or_else(pdf_engine::get_default_printer_name)
                        .ok_or("请先选择打印机")?;
                    let bytes = std::fs::read(&path).map_err(|e| format!("读取本组 PDF 失败：{e}"))?;
                    pdfium_print::pdfium_vector_print(
                        &bytes, &printer, copies.clamp(1, 99), request.settings.duplex, collate,
                        &request.settings.color_mode, request.settings.paper_w, request.settings.paper_h,
                        true, force_custom.unwrap_or(false), None,
                    )?;
                    Ok(serde_json::json!({ "submitted": true }))
                }
                _ => Err("未知的分组输出操作".into()),
            }
        })();
        let _ = std::fs::remove_file(path);
        result
    }).await.map_err(|e| format!("分组输出任务失败：{e}"))?
}

/// Print an existing PDF file using PDFium vector rendering.
/// Used when the PDF hasn't changed since last generation (cache reuse).
#[cfg(target_os = "windows")]
#[command]
async fn pdfium_print_pdf(
    app: tauri::AppHandle,
    pdf_path: String,
    printer_name: Option<String>,
    copies: u32,
    duplex: bool,
    collate: Option<bool>,
    color_mode: String,
    paper_w: f32,
    paper_h: f32,
) -> Result<pdf_engine::PdfResult, String> {
    use std::sync::atomic::Ordering;

    if pdf_engine::SHUTTING_DOWN.load(Ordering::SeqCst) {
        return Err("应用正在关闭".to_string());
    }

    let path = std::path::Path::new(&pdf_path);
    if !path.exists() {
        return Err("PDF文件不存在".to_string());
    }

    let resolved_printer = match printer_name {
        Some(name) if !name.is_empty() => name,
        _ => pdf_engine::get_default_printer_name()
            .ok_or("未找到默认打印机，请在系统设置中配置打印机，或在打印设置中手动选择。")?,
    };

    let pdf_bytes = std::fs::read(path)
        .map_err(|e| format!("读取PDF失败: {}", e))?;

    let app_for_progress = app.clone();
    let printer = resolved_printer.clone();
    let print_progress_cb = move |current: u32, total: u32| {
        let _ = app_for_progress.emit("pdf-progress", serde_json::json!({
            "phase": "print",
            "current": current,
            "total": total,
        }));
    };

    let print_result = tauri::async_runtime::spawn_blocking(move || {
        pdfium_print::pdfium_vector_print(
            &pdf_bytes,
            &printer,
            copies,
            duplex,
            collate.unwrap_or(false),
            &color_mode,
            paper_w,
            paper_h,
            false,
            false,
            Some(&print_progress_cb),
        )
    })
    .await
    .map_err(|e| format!("打印任务失败: {}", e))?
    .map_err(|e| format!("PDFium打印失败: {}", e))?;

    let mut result = print_result;
    result.pdf_path = Some(pdf_path);

    Ok(result)
}

#[cfg(not(target_os = "windows"))]
#[command]
async fn pdfium_vector_print(
    _app: tauri::AppHandle,
    _request: LayoutRenderRequest,
    _printer_name: Option<String>,
    _copies: u32,
    _duplex: bool,
    _collate: Option<bool>,
) -> Result<pdf_engine::PdfResult, String> {
    Err("PDFium打印仅支持Windows系统".to_string())
}

#[cfg(not(target_os = "windows"))]
#[command]
async fn pdfium_print_pdf(
    _app: tauri::AppHandle,
    _pdf_path: String,
    _printer_name: Option<String>,
    _copies: u32,
    _duplex: bool,
    _collate: Option<bool>,
    _color_mode: String,
    _paper_w: f32,
    _paper_h: f32,
) -> Result<pdf_engine::PdfResult, String> {
    Err("PDFium打印仅支持Windows系统".to_string())
}

/// Print an existing PDF file using SumatraPDF CLI
#[command]
fn sumatrapdf_print(
    pdf_path: String,
    printer_name: Option<String>,
    copies: Option<u32>,
    duplex: Option<bool>,
    color_mode: Option<String>,
    fit_mode: Option<String>,
    paper_w: Option<f32>,
    paper_h: Option<f32>,
) -> Result<pdf_engine::PdfResult, String> {
    let output = std::path::Path::new(&pdf_path);
    if !output.exists() {
        return Err("PDF文件不存在".to_string());
    }

    let sumatra = pdf_engine::find_sumatrapdf()
        .ok_or("未检测到 SumatraPDF。请安装 SumatraPDF 或切换到「PDF阅读器」模式。".to_string())?;

    let resolved_printer = match printer_name {
        Some(name) if !name.is_empty() => name,
        _ => pdf_engine::get_default_printer_name()
            .ok_or("未找到默认打印机".to_string())?,
    };

    let settings_str = pdf_engine::build_sumatra_print_settings(
        copies.unwrap_or(1),
        duplex.unwrap_or(false),
        &color_mode.unwrap_or_default(),
        &fit_mode.unwrap_or_default(),
        paper_w,
        paper_h,
    );

    pdf_engine::print_with_sumatrapdf(&sumatra.path, output, &resolved_printer, &settings_str)?;

    Ok(pdf_engine::PdfResult {
        success: true,
        message: format!("已发送到打印机「{}」", resolved_printer),
        pdf_path: Some(pdf_path),
        warnings: None,
    })
}

// =====================================================
// Helpers
// =====================================================

/// Call Windows ShellExecuteW — no cmd.exe, no terminal window
#[cfg(target_os = "windows")]
fn shell_execute(verb: &str, file: &str) -> Result<(), String> {
    use windows::core::HSTRING;
    use windows::Win32::UI::Shell::ShellExecuteW;
    use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

    let _com = ComGuard::init();
    unsafe {
        let v: HSTRING = verb.into();
        let f: HSTRING = file.into();
        let ret = ShellExecuteW(
            None,
            &v,
            &f,
            windows::core::PCWSTR::null(),
            windows::core::PCWSTR::null(),
            SW_SHOWNORMAL,
        );
        if ret.0 as isize <= 32 {
            return Err(format!("ShellExecute 失败，错误码: {}", ret.0 as isize));
        }
    }
    Ok(())
}

/// Print a PDF file silently. Uses ShellExecute to delegate to PDF reader.
/// Strategy 1: ShellExecuteW "printto" — specify printer, silent print
/// Strategy 2: ShellExecuteW "print" — use default printer, may show dialog
/// Strategy 3: ShellExecuteW "open" — fallback: open PDF for manual printing
/// Returns Ok(true) if printed, Ok(false) if opened as fallback.
#[cfg(target_os = "windows")]
fn shell_execute_print(pdf_path: &std::path::Path, printer_name: Option<&str>) -> Result<bool, String> {
    use windows::core::{HSTRING, PCWSTR};
    use windows::Win32::UI::Shell::ShellExecuteW;
    use windows::Win32::UI::WindowsAndMessaging::{SW_HIDE, SW_SHOWNORMAL, SW_SHOW};

    let resolved_printer: Option<String> = match printer_name {
        Some(name) => Some(name.to_string()),
        None => pdf_engine::get_default_printer_name(),
    };
    let printer_str = resolved_printer.as_deref()
        .ok_or("未找到默认打印机，请在系统设置中配置打印机，或在打印设置中手动选择。")?;

    let _com = ComGuard::init();
    unsafe {
        let file: HSTRING = pdf_path.to_string_lossy().to_string().into();

        // Strategy 1: ShellExecuteW "printto" — specify printer, silent
        let verb: HSTRING = "printto".into();
        let printer_hstring: HSTRING = printer_str.into();
        let params = PCWSTR::from_raw(printer_hstring.as_ptr());

        let ret = ShellExecuteW(
            None,
            &verb,
            &file,
            params,
            PCWSTR::null(),
            SW_HIDE,
        );
        if ret.0 as isize > 32 {
            return Ok(true);
        }
        log::warn!("ShellExecute printto failed (code: {}), trying simple print", ret.0 as isize);

        // Strategy 2: ShellExecuteW "print" without specifying printer
        let verb: HSTRING = "print".into();
        let ret = ShellExecuteW(
            None,
            &verb,
            &file,
            PCWSTR::null(),
            PCWSTR::null(),
            SW_SHOW,
        );
        if ret.0 as isize > 32 {
            return Ok(true);
        }
        log::warn!("ShellExecute print failed (code: {}), falling back to open", ret.0 as isize);

        // Strategy 3: Fallback — open the PDF so user can print manually
        let verb: HSTRING = "open".into();
        let ret = ShellExecuteW(
            None,
            &verb,
            &file,
            PCWSTR::null(),
            PCWSTR::null(),
            SW_SHOWNORMAL,
        );
        if ret.0 as isize > 32 {
            return Ok(false);
        }

        return Err(format!(
            "打印失败，错误码: {}。请尝试以下解决方法：\n1. 检查打印机是否正常连接\n2. 在打印面板中选择\"打开PDF\"模式手动打印\n3. 安装PDF阅读器（如Adobe Reader）",
            ret.0 as isize
        ));
    }
}


// =====================================================
// App Entry
// =====================================================

#[cfg(target_os = "windows")]
fn ensure_webview_runtime() -> Result<(), String> {
    use std::os::windows::process::CommandExt;
    use windows::Win32::System::Threading::CREATE_NO_WINDOW;

    if tauri::webview_version().is_ok() {
        return Ok(());
    }

    let installer = std::env::current_exe()
        .map_err(|e| format!("无法定位应用目录：{e}"))?
        .with_file_name("tools")
        .join("MicrosoftEdgeWebView2RuntimeInstallerX64.exe");
    if !installer.is_file() {
        return Err("缺少 WebView2 离线安装组件。请使用完整的商衡发票管家离线包。".into());
    }

    let status = std::process::Command::new(installer)
        .args(["/silent", "/install"])
        .creation_flags(CREATE_NO_WINDOW.0)
        .status()
        .map_err(|e| format!("无法启动 WebView2 离线安装组件：{e}"))?;
    tauri::webview_version()
        .map(|_| ())
        .map_err(|_| format!("WebView2 离线安装后仍无法启动（{status}）。请联系管理员。"))
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    #[cfg(target_os = "windows")]
    {
        if let Err(err) = check_windows_version().and_then(|_| ensure_webview_runtime()) {
            show_error_dialog(&err);
            std::process::exit(1);
        }
    }

    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            if cfg!(debug_assertions) {
                app.handle().plugin(
                    tauri_plugin_log::Builder::default()
                        .level(log::LevelFilter::Info)
                        .build(),
                )?;
            }
            #[cfg(debug_assertions)]
            {
                use tauri::Manager;
                let window = app.get_webview_window("main").unwrap();
                window.open_devtools();
            }
            {
                use tauri::Manager;
                let window = app.get_webview_window("main").unwrap();
                let win = window.clone();

                window.on_window_event(move |event| {
                    match event {
                        tauri::WindowEvent::CloseRequested { api, .. } => {
                            use std::sync::atomic::Ordering;
                            // CRITICAL: Prevent Tauri's default close sequence from running
                            // concurrently with our cleanup. Without this, WebView2 starts
                            // its own shutdown while we're still trying to eval() JS and
                            // call process::exit(0), causing deadlocks.
                            api.prevent_close();

                            if pdf_engine::SHUTTING_DOWN.load(Ordering::SeqCst) {
                                return; // Exit thread already running
                            }
                            pdf_engine::SHUTTING_DOWN.store(true, Ordering::SeqCst);
                            let _ = win.eval("if(window._tauriCleanup)window._tauriCleanup();");

                            // Spawn exit in a separate thread.
                            //
                            // We use TerminateProcess instead of process::exit(0) (ExitProcess)
                            // because ExitProcess has a fatal flaw: it first kills ALL other
                            // threads, then runs DLL_PROCESS_DETACH for each loaded DLL.
                            // If DLL_PROCESS_DETACH hangs (e.g. MNN/OCR engine deadlock),
                            // the process is stuck forever — and the "backup" thread was
                            // already killed, so TerminateProcess never runs.
                            //
                            // TerminateProcess skips DLL_PROCESS_DETACH entirely and terminates
                            // the process immediately — it can never hang.
                            // The 300ms delay gives pending I/O (file writes, OCR cancellation)
                            // time to complete before we pull the plug.
                            std::thread::spawn(move || {
                                std::thread::sleep(std::time::Duration::from_millis(300));
                                #[cfg(target_os = "windows")]
                                unsafe {
                                    use windows::Win32::System::Threading::{GetCurrentProcess, TerminateProcess};
                                    let _ = TerminateProcess(GetCurrentProcess(), 0);
                                }
                                #[cfg(not(target_os = "windows"))]
                                std::process::exit(0);
                            });
                        }
                        tauri::WindowEvent::Destroyed => {
                            // Use TerminateProcess instead of process::exit(0) for the same
                            // reason as CloseRequested: ExitProcess can deadlock in
                            // DLL_PROCESS_DETACH (e.g. MNN/OCR engine holding a lock).
                            #[cfg(target_os = "windows")]
                            unsafe {
                                use windows::Win32::System::Threading::{GetCurrentProcess, TerminateProcess};
                                let _ = TerminateProcess(GetCurrentProcess(), 0);
                            }
                            #[cfg(not(target_os = "windows"))]
                            std::process::exit(0);
                        }
                        tauri::WindowEvent::DragDrop(drop_event) => match drop_event {
                            // 拖入提示浮层：进入显示 / 离开隐藏 / 松手隐藏后处理文件
                            tauri::DragDropEvent::Enter { .. } => {
                                let _ = win.eval("if(window._tauriDragHover)window._tauriDragHover(true)");
                            }
                            tauri::DragDropEvent::Leave => {
                                let _ = win.eval("if(window._tauriDragHover)window._tauriDragHover(false)");
                            }
                            tauri::DragDropEvent::Drop { paths, .. } => {
                                let _ = win.eval("if(window._tauriDragHover)window._tauriDragHover(false)");
                                let valid: Vec<String> = paths.iter()
                                    .filter_map(|p| {
                                        let valid_ext = p.extension()
                                            .and_then(|e| e.to_str())
                                            .map(|e| ["pdf", "jpg", "jpeg", "png", "bmp", "webp", "tiff", "tif", "ofd", "xml"].contains(&e.to_lowercase().as_str()))
                                            .unwrap_or(false);
                                        if valid_ext { Some(p.to_string_lossy().to_string()) } else { None }
                                    })
                                    .collect();
                                let json = serde_json::to_string(&valid).unwrap_or_default();
                                let js = format!("if(window._tauriFileDrop)window._tauriFileDrop({})", json);
                                let _ = win.eval(&js);
                            }
                            _ => {}
                        }
                        _ => {}
                    }
                });
            }
            Ok(())
        });

    // Register commands — OCR commands are conditionally included
    #[cfg(feature = "ocr")]
    let builder = builder.invoke_handler(tauri::generate_handler![
        open_invoice_files,
        get_printers,
        render_pdf_pages,
        render_pdf_pages_pdfium,
        check_winrt_pdf,
        render_and_ocr_pdf,
        open_file,
        copy_file,
        rename_file,
        write_text_file,
        write_binary_file,
        read_text_file,
        check_path_exists,
        get_downloads_dir,
        ocr_image,
        ocr_pdf_page,
        check_ocr_available,
        extract_pdf_text,
        extract_pdf_texts,
        get_app_version,
        get_config,
        get_temp_dir,
        show_window,
        trim_images_batch,
        enhance_image,
        audit_clarity,
        generate_pdf_from_layout,
        print_pdf_file,
        parse_ofd,
        parse_xml_invoice,
        open_ofd_images,
        check_sumatrapdf_available,
        check_pdfium_available,
        pdfium_vector_print,
        pdfium_print_pdf,
        #[cfg(target_os = "windows")]
        invoice_group_output,
        sumatrapdf_print,
        diagnostics::export_diagnostics,
    ]);

    #[cfg(not(feature = "ocr"))]
    let builder = builder.invoke_handler(tauri::generate_handler![
        open_invoice_files,
        get_printers,
        render_pdf_pages,
        render_pdf_pages_pdfium,
        check_winrt_pdf,
        open_file,
        copy_file,
        rename_file,
        write_text_file,
        write_binary_file,
        read_text_file,
        check_path_exists,
        get_downloads_dir,
        check_ocr_available,
        extract_pdf_text,
        extract_pdf_texts,
        get_app_version,
        get_config,
        get_temp_dir,
        show_window,
        trim_images_batch,
        enhance_image,
        audit_clarity,
        generate_pdf_from_layout,
        print_pdf_file,
        parse_ofd,
        parse_xml_invoice,
        open_ofd_images,
        check_sumatrapdf_available,
        check_pdfium_available,
        pdfium_vector_print,
        pdfium_print_pdf,
        #[cfg(target_os = "windows")]
        invoice_group_output,
        sumatrapdf_print,
        diagnostics::export_diagnostics,
    ]);

    builder
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
