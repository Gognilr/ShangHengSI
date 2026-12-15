//! Windows 原生 PDFium 矢量/位图打印与系统打印机枚举（与发票管家 OCR 版对齐）。
//! - 通过 Win32 `EnumPrintersW` / `GetDefaultPrinterW` 列出本机及网络打印机；
//! - 通过动态加载 `tools/pdfium.dll` + GDI `CreateDCW`/`StartDocW`/`FPDF_RenderPage` 直接下发纸型、方向、份数、双面、逐份、颜色模式；
//! - 支持严格纸型核对与老打印机兼容（整页 300dpi+ 位图渲染）回退。

#![allow(non_camel_case_types)]

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PrinterInfo {
    pub name: String,
    pub is_default: bool,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PrintersState {
    pub printers: Vec<PrinterInfo>,
    pub default_printer: Option<String>,
    pub pdfium_available: bool,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PdfPrintOptions {
    pub printer_name: Option<String>,
    #[serde(default = "default_copies")]
    pub copies: u32,
    #[serde(default)]
    pub duplex: bool,
    #[serde(default = "default_collate")]
    pub collate: bool,
    #[serde(default = "default_color_mode")]
    pub color_mode: String,
    pub paper_width_mm: f32,
    pub paper_height_mm: f32,
    #[serde(default)]
    pub strict_paper: bool,
    #[serde(default)]
    pub force_custom: bool,
    #[serde(default)]
    pub compat_flat: bool,
}

fn default_copies() -> u32 {
    1
}
fn default_collate() -> bool {
    true
}
fn default_color_mode() -> String {
    "color".to_string()
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PdfPrintResult {
    pub success: bool,
    pub message: String,
    pub warnings: Option<String>,
}

#[cfg(target_os = "windows")]
mod win_impl {
    use super::{PdfPrintOptions, PdfPrintResult, PrinterInfo};
    use once_cell::sync::Lazy;
    use std::ffi::c_void;
    use std::path::PathBuf;
    use std::ptr;
    use std::sync::Mutex;
    use windows::core::{PCWSTR, PWSTR};
    use windows::Win32::Graphics::Gdi::*;
    use windows::Win32::Graphics::Printing::{
        ClosePrinter, DocumentPropertiesW, EnumPrintersW, GetDefaultPrinterW, OpenPrinterW,
        PRINTER_ACCESS_USE, PRINTER_DEFAULTSW, PRINTER_ENUM_CONNECTIONS, PRINTER_ENUM_LOCAL,
        PRINTER_HANDLE, PRINTER_INFO_4W,
    };
    use windows::Win32::Storage::Xps::*;

    type FPDF_DOCUMENT = *mut c_void;
    type FPDF_PAGE = *mut c_void;
    type FPDF_BITMAP = *mut c_void;

    type FnRenderPage =
        unsafe extern "C" fn(*mut c_void, FPDF_PAGE, i32, i32, i32, i32, i32, i32);

    extern "C" {
        fn SafeCallRenderPage(
            func: FnRenderPage,
            dc: *mut c_void,
            page: FPDF_PAGE,
            x: i32,
            y: i32,
            w: i32,
            h: i32,
            rotate: i32,
            flags: i32,
        ) -> u32;
    }

    type FnInitLibrary = unsafe fn();
    type FnDestroyLibrary = unsafe fn();
    type FnLoadMemDocument = unsafe fn(*const c_void, i32, *const u8) -> FPDF_DOCUMENT;
    type FnGetPageCount = unsafe fn(FPDF_DOCUMENT) -> i32;
    type FnGetPageWidthF = unsafe fn(FPDF_PAGE) -> f32;
    type FnGetPageHeightF = unsafe fn(FPDF_PAGE) -> f32;
    type FnLoadPage = unsafe fn(FPDF_DOCUMENT, i32) -> FPDF_PAGE;
    type FnClosePage = unsafe fn(FPDF_PAGE);
    type FnCloseDocument = unsafe fn(FPDF_DOCUMENT);
    type FnGetLastError = unsafe fn() -> i32;
    type FnBitmapCreate = unsafe fn(i32, i32, i32) -> FPDF_BITMAP;
    type FnBitmapFillRect = unsafe fn(FPDF_BITMAP, i32, i32, i32, i32, u32);
    type FnRenderPageBitmap =
        unsafe fn(FPDF_BITMAP, FPDF_PAGE, i32, i32, i32, i32, i32, i32);
    type FnBitmapGetBuffer = unsafe fn(FPDF_BITMAP) -> *mut c_void;
    type FnBitmapGetStride = unsafe fn(FPDF_BITMAP) -> i32;
    type FnBitmapDestroy = unsafe fn(FPDF_BITMAP);

    const FPDF_ANNOT: i32 = 0x01;
    const FPDF_PRINTING: i32 = 0x800;

    struct PdfiumFuncs {
        init_library: FnInitLibrary,
        _destroy_library: FnDestroyLibrary,
        load_mem_document: FnLoadMemDocument,
        get_page_count: FnGetPageCount,
        get_page_width_f: FnGetPageWidthF,
        get_page_height_f: FnGetPageHeightF,
        load_page: FnLoadPage,
        render_page: FnRenderPage,
        close_page: FnClosePage,
        close_document: FnCloseDocument,
        get_last_error: FnGetLastError,
        bitmap_create: FnBitmapCreate,
        bitmap_fill_rect: FnBitmapFillRect,
        render_page_bitmap: FnRenderPageBitmap,
        bitmap_get_buffer: FnBitmapGetBuffer,
        bitmap_get_stride: FnBitmapGetStride,
        bitmap_destroy: FnBitmapDestroy,
    }

    struct PdfiumState {
        _lib: libloading::Library,
        funcs: PdfiumFuncs,
    }

    static PDFIUM: Lazy<Mutex<Option<PdfiumState>>> = Lazy::new(|| Mutex::new(None));

    pub fn find_pdfium_dll() -> Option<PathBuf> {
        if let Ok(exe) = std::env::current_exe() {
            if let Some(parent) = exe.parent() {
                let candidates = [
                    parent.join("tools").join("pdfium.dll"),
                    parent.join("pdfium.dll"),
                    // 开发态（target/debug/shangheng-si-desktop.exe）
                    parent
                        .parent()
                        .and_then(|p| p.parent())
                        .map(|p| p.join("tools").join("pdfium.dll"))
                        .unwrap_or_default(),
                ];
                for path in candidates {
                    if !path.as_os_str().is_empty() && path.is_file() {
                        return Some(path);
                    }
                }
            }
        }
        None
    }

    fn load_pdfium_dll() -> Result<libloading::Library, String> {
        if let Some(dll_path) = find_pdfium_dll() {
            return unsafe {
                libloading::Library::new(&dll_path)
                    .map_err(|e| format!("加载 pdfium.dll 失败: {e}"))
            };
        }
        unsafe {
            libloading::Library::new("pdfium.dll")
                .map_err(|e| format!("未找到 pdfium.dll，请检查客户端安装目录: {e}"))
        }
    }

    fn get_pdfium_funcs(lib: &libloading::Library) -> Result<PdfiumFuncs, String> {
        macro_rules! get_fn {
            ($name:expr, $ty:ty) => {
                unsafe {
                    lib.get::<$ty>($name)
                        .map(|f| *f)
                        .map_err(|e| format!("无法获取 PDFium 函数 {}: {e}", String::from_utf8_lossy($name)))
                }
            };
        }
        Ok(PdfiumFuncs {
            init_library: get_fn!(b"FPDF_InitLibrary\0", FnInitLibrary)?,
            _destroy_library: get_fn!(b"FPDF_DestroyLibrary\0", FnDestroyLibrary)?,
            load_mem_document: get_fn!(b"FPDF_LoadMemDocument\0", FnLoadMemDocument)?,
            get_page_count: get_fn!(b"FPDF_GetPageCount\0", FnGetPageCount)?,
            get_page_width_f: get_fn!(b"FPDF_GetPageWidthF\0", FnGetPageWidthF)?,
            get_page_height_f: get_fn!(b"FPDF_GetPageHeightF\0", FnGetPageHeightF)?,
            load_page: get_fn!(b"FPDF_LoadPage\0", FnLoadPage)?,
            render_page: get_fn!(b"FPDF_RenderPage\0", FnRenderPage)?,
            close_page: get_fn!(b"FPDF_ClosePage\0", FnClosePage)?,
            close_document: get_fn!(b"FPDF_CloseDocument\0", FnCloseDocument)?,
            get_last_error: get_fn!(b"FPDF_GetLastError\0", FnGetLastError)?,
            bitmap_create: get_fn!(b"FPDFBitmap_Create\0", FnBitmapCreate)?,
            bitmap_fill_rect: get_fn!(b"FPDFBitmap_FillRect\0", FnBitmapFillRect)?,
            render_page_bitmap: get_fn!(b"FPDF_RenderPageBitmap\0", FnRenderPageBitmap)?,
            bitmap_get_buffer: get_fn!(b"FPDFBitmap_GetBuffer\0", FnBitmapGetBuffer)?,
            bitmap_get_stride: get_fn!(b"FPDFBitmap_GetStride\0", FnBitmapGetStride)?,
            bitmap_destroy: get_fn!(b"FPDFBitmap_Destroy\0", FnBitmapDestroy)?,
        })
    }

    fn with_pdfium<F, R>(f: F) -> Result<R, String>
    where
        F: FnOnce(&PdfiumFuncs) -> Result<R, String>,
    {
        let mut guard = PDFIUM.lock().map_err(|_| "PDFium 锁异常".to_string())?;
        if guard.is_none() {
            let lib = load_pdfium_dll()?;
            let funcs = get_pdfium_funcs(&lib)?;
            unsafe { (funcs.init_library)() };
            *guard = Some(PdfiumState { _lib: lib, funcs });
        }
        let state = guard.as_ref().unwrap();
        f(&state.funcs)
    }

    fn pdfium_err_desc(code: i32) -> &'static str {
        match code {
            0 => "成功",
            1 => "未知错误",
            2 => "文件不存在或无法读取",
            3 => "PDF 格式错误",
            4 => "需要密码",
            5 => "安全限制",
            6 => "页面错误",
            _ => "未知错误码",
        }
    }

    pub fn get_default_printer_name() -> Option<String> {
        unsafe {
            let mut size: u32 = 0;
            let _ = GetDefaultPrinterW(None, &mut size);
            if size == 0 {
                return None;
            }
            let mut buf = vec![0u16; size as usize];
            let ok = GetDefaultPrinterW(Some(PWSTR(buf.as_mut_ptr())), &mut size);
            if ok.as_bool() && size > 0 {
                let len = buf.iter().position(|&c| c == 0).unwrap_or(size as usize);
                if len > 0 {
                    return Some(String::from_utf16_lossy(&buf[..len]));
                }
            }
            None
        }
    }

    pub fn list_printers() -> Result<Vec<PrinterInfo>, String> {
        let default_name = get_default_printer_name();
        unsafe {
            let mut bytes_needed: u32 = 0;
            let mut count_returned: u32 = 0;
            let flags = PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS;
            let null_name = PCWSTR::null();

            let _ = EnumPrintersW(flags, null_name, 4, None, &mut bytes_needed, &mut count_returned);
            if bytes_needed == 0 {
                return Ok(vec![]);
            }

            let mut buffer: Vec<u8> = vec![0u8; bytes_needed as usize];
            EnumPrintersW(
                flags,
                null_name,
                4,
                Some(&mut buffer),
                &mut bytes_needed,
                &mut count_returned,
            )
            .map_err(|e| format!("获取打印机列表失败: {e}"))?;

            let ptr = buffer.as_ptr() as *const PRINTER_INFO_4W;
            let mut result = Vec::with_capacity(count_returned as usize);
            for i in 0..count_returned {
                let info = &*ptr.offset(i as isize);
                if info.pPrinterName.is_null() {
                    continue;
                }
                let p = info.pPrinterName.0;
                let len = (0..).take_while(|&j| *p.offset(j) != 0).count();
                let name = String::from_utf16_lossy(std::slice::from_raw_parts(p, len));
                let is_default = default_name
                    .as_ref()
                    .map_or(false, |dn| dn.eq_ignore_ascii_case(&name));
                result.push(PrinterInfo { name, is_default });
            }
            Ok(result)
        }
    }

    fn get_printer_default_devmode(printer_name: &str) -> Result<Vec<u8>, String> {
        let printer_name_w: Vec<u16> = printer_name
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect();
        unsafe {
            let defaults = PRINTER_DEFAULTSW {
                pDatatype: PWSTR::null(),
                pDevMode: ptr::null_mut(),
                DesiredAccess: PRINTER_ACCESS_USE,
            };
            let mut hprinter = PRINTER_HANDLE::default();
            OpenPrinterW(PCWSTR(printer_name_w.as_ptr()), &mut hprinter, Some(&defaults))
                .map_err(|e| format!("无法打开打印机: {e}"))?;

            let dm_size = DocumentPropertiesW(
                None,
                hprinter,
                PCWSTR(printer_name_w.as_ptr()),
                None,
                None,
                0,
            );
            if dm_size < 0 || (dm_size as usize) < std::mem::size_of::<DEVMODEW>() {
                let _ = ClosePrinter(hprinter);
                return Err(format!("查询打印机默认配置失败: {dm_size}"));
            }

            let mut dm_buf = vec![0u8; dm_size as usize];
            let dm_ptr = dm_buf.as_mut_ptr() as *mut DEVMODEW;
            let ret = DocumentPropertiesW(
                None,
                hprinter,
                PCWSTR(printer_name_w.as_ptr()),
                Some(dm_ptr),
                None,
                DM_OUT_BUFFER.0,
            );
            let _ = ClosePrinter(hprinter);
            if ret != 1 {
                return Err(format!("获取打印机默认配置失败: {ret}"));
            }
            Ok(dm_buf)
        }
    }

    fn merge_devmode_with_driver(printer_name: &str, buf: &[u8]) -> Vec<u8> {
        let printer_name_w: Vec<u16> = printer_name
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect();
        let mut out = buf.to_vec();
        unsafe {
            let defaults = PRINTER_DEFAULTSW {
                pDatatype: PWSTR::null(),
                pDevMode: ptr::null_mut(),
                DesiredAccess: PRINTER_ACCESS_USE,
            };
            let mut hprinter = PRINTER_HANDLE::default();
            if OpenPrinterW(PCWSTR(printer_name_w.as_ptr()), &mut hprinter, Some(&defaults)).is_err() {
                return out;
            }
            let need = DocumentPropertiesW(
                None,
                hprinter,
                PCWSTR(printer_name_w.as_ptr()),
                None,
                None,
                0,
            );
            if need <= 0 || (need as usize) > out.len() {
                let _ = ClosePrinter(hprinter);
                return out;
            }
            let dm = out.as_mut_ptr() as *mut DEVMODEW;
            let _ = DocumentPropertiesW(
                None,
                hprinter,
                PCWSTR(printer_name_w.as_ptr()),
                Some(dm),
                Some(dm as *const DEVMODEW),
                DM_IN_BUFFER.0 | DM_OUT_BUFFER.0,
            );
            let _ = ClosePrinter(hprinter);
        }
        out
    }

    fn infer_paper_size(w: f32, h: f32) -> Option<u32> {
        let sizes: [(f32, f32, u32); 6] = [
            (210.0, 297.0, DMPAPER_A4),
            (148.0, 210.0, DMPAPER_A5),
            (105.0, 148.0, DMPAPER_A6),
            (297.0, 420.0, DMPAPER_A3),
            (216.0, 279.0, DMPAPER_LETTER),
            (216.0, 356.0, DMPAPER_LEGAL),
        ];
        for (sw, sh, paper) in &sizes {
            if ((w - sw).abs() < 2.0 && (h - sh).abs() < 2.0)
                || ((w - sh).abs() < 2.0 && (h - sw).abs() < 2.0)
            {
                return Some(*paper);
            }
        }
        None
    }

    fn build_dev_mode(
        base: Option<&mut [u8]>,
        opts: &PdfPrintOptions,
    ) -> Result<Vec<u8>, String> {
        let mut buf = match base {
            Some(b) => b.to_vec(),
            None => {
                let mut buf = vec![0u8; std::mem::size_of::<DEVMODEW>()];
                let dm = buf.as_mut_ptr() as *mut DEVMODEW;
                unsafe {
                    (*dm).dmSize = std::mem::size_of::<DEVMODEW>() as u16;
                    (*dm).dmDriverExtra = 0;
                }
                buf
            }
        };

        let dm = buf.as_mut_ptr() as *mut DEVMODEW;
        unsafe {
            if opts.paper_width_mm > opts.paper_height_mm {
                (*dm).Anonymous1.Anonymous1.dmOrientation = DMORIENT_LANDSCAPE as i16;
            } else {
                (*dm).Anonymous1.Anonymous1.dmOrientation = DMORIENT_PORTRAIT as i16;
            }
            (*dm).dmFields |= DM_ORIENTATION;

            if opts.strict_paper || opts.copies > 1 {
                (*dm).Anonymous1.Anonymous1.dmCopies = opts.copies as i16;
                (*dm).dmFields |= DM_COPIES;
                if opts.collate && opts.copies > 1 {
                    (*dm).dmCollate = DMCOLLATE_TRUE;
                    (*dm).dmFields |= DM_COLLATE;
                }
            }

            (*dm).dmDuplex = DEVMODE_DUPLEX(if opts.duplex {
                DMDUP_VERTICAL.0
            } else {
                DMDUP_SIMPLEX.0
            });
            (*dm).dmFields |= DM_DUPLEX;

            match opts.color_mode.as_str() {
                "grayscale" | "monochrome" | "bw" => {
                    (*dm).dmColor = DEVMODE_COLOR(DMCOLOR_MONOCHROME.0);
                    (*dm).dmFields |= DM_COLOR;
                }
                _ => {
                    (*dm).dmColor = DEVMODE_COLOR(DMCOLOR_COLOR.0);
                    (*dm).dmFields |= DM_COLOR;
                }
            }

            let standard_paper = if opts.force_custom {
                None
            } else {
                infer_paper_size(opts.paper_width_mm, opts.paper_height_mm)
            };
            if let Some(paper) = standard_paper {
                (*dm).Anonymous1.Anonymous1.dmPaperSize = paper as i16;
                (*dm).dmFields |= DM_PAPERSIZE;
                if opts.strict_paper {
                    (*dm).dmFields &= !(DM_PAPERWIDTH | DM_PAPERLENGTH);
                }
            } else {
                (*dm).Anonymous1.Anonymous1.dmPaperSize = DMPAPER_USER as i16;
                let (width, length) = (
                    opts.paper_width_mm.min(opts.paper_height_mm),
                    opts.paper_width_mm.max(opts.paper_height_mm),
                );
                (*dm).Anonymous1.Anonymous1.dmPaperWidth = (width * 10.0).round() as i16;
                (*dm).Anonymous1.Anonymous1.dmPaperLength = (length * 10.0).round() as i16;
                (*dm).dmFields |= DM_PAPERSIZE | DM_PAPERWIDTH | DM_PAPERLENGTH;
            }
        }
        Ok(buf)
    }

    fn render_page_bitmap_to_dc(
        funcs: &PdfiumFuncs,
        print_dc: HDC,
        page: FPDF_PAGE,
        page_idx: i32,
        printer_dpi: i32,
        draw_x: i32,
        draw_y: i32,
        draw_w: i32,
        draw_h: i32,
        render_flags: i32,
        strict_paper: bool,
    ) -> Result<(), String> {
        let page_w = unsafe { (funcs.get_page_width_f)(page) };
        let page_h = unsafe { (funcs.get_page_height_f)(page) };
        if page_w <= 0.0 || page_h <= 0.0 {
            return Err(format!("第 {} 页尺寸无效", page_idx + 1));
        }
        let target_dpi = printer_dpi.clamp(150, 600);
        let scale = target_dpi as f32 / 72.0;
        let bmp_w = (page_w * scale).round() as i32;
        let bmp_h = (page_h * scale).round() as i32;
        if bmp_w <= 0 || bmp_h <= 0 {
            return Err(format!("第 {} 页渲染尺寸无效", page_idx + 1));
        }

        let bitmap = unsafe { (funcs.bitmap_create)(bmp_w, bmp_h, 0) };
        if bitmap.is_null() {
            return Err(format!("创建位图失败 (第 {} 页)", page_idx + 1));
        }

        unsafe {
            (funcs.bitmap_fill_rect)(bitmap, 0, 0, bmp_w, bmp_h, 0xFFFFFFFF);
            (funcs.render_page_bitmap)(bitmap, page, 0, 0, bmp_w, bmp_h, 0, render_flags);
        }

        let stride = unsafe { (funcs.bitmap_get_stride)(bitmap) };
        let buffer = unsafe { (funcs.bitmap_get_buffer)(bitmap) };

        let result = if !buffer.is_null() && stride > 0 {
            let bmi = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: bmp_w,
                    biHeight: -bmp_h,
                    biPlanes: 1,
                    biBitCount: 32,
                    biCompression: BI_RGB.0,
                    biSizeImage: 0,
                    biXPelsPerMeter: 0,
                    biYPelsPerMeter: 0,
                    biClrUsed: 0,
                    biClrImportant: 0,
                },
                bmiColors: [RGBQUAD {
                    rgbBlue: 0,
                    rgbGreen: 0,
                    rgbRed: 0,
                    rgbReserved: 0,
                }],
            };
            let copied = unsafe {
                StretchDIBits(
                    print_dc,
                    draw_x,
                    draw_y,
                    draw_w,
                    draw_h,
                    0,
                    0,
                    bmp_w,
                    bmp_h,
                    Some(buffer as *const c_void),
                    &bmi,
                    DIB_RGB_COLORS,
                    SRCCOPY,
                )
            };
            if strict_paper && (copied == 0 || copied == -1) {
                Err("打印设备未接收位图".to_string())
            } else {
                Ok(())
            }
        } else if strict_paper {
            Err("无法读取打印位图".to_string())
        } else {
            Ok(())
        };

        unsafe { (funcs.bitmap_destroy)(bitmap) };
        result
    }

    pub fn pdfium_print_pdf(
        pdf_bytes: &[u8],
        opts: &PdfPrintOptions,
    ) -> Result<PdfPrintResult, String> {
        if !(1..=100).contains(&opts.copies) {
            return Err("打印份数必须在 1 到 100 之间".into());
        }
        if !(10.0..=1000.0).contains(&opts.paper_width_mm)
            || !(10.0..=1000.0).contains(&opts.paper_height_mm)
        {
            return Err("纸张尺寸必须在 10 到 1000 毫米之间".into());
        }
        let pdf_len = pdf_bytes.len();
        if pdf_len == 0 || pdf_len > i32::MAX as usize {
            return Err("PDF 内容无效或超过大小限制".into());
        }

        let target_printer = match opts
            .printer_name
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            Some(name) => name.to_string(),
            None => get_default_printer_name()
                .ok_or_else(|| "未检测到系统默认打印机，请先选择打印机".to_string())?,
        };

        let (doc, page_count) = with_pdfium(|funcs| {
            let doc = unsafe {
                (funcs.load_mem_document)(
                    pdf_bytes.as_ptr() as *const c_void,
                    pdf_len as i32,
                    ptr::null(),
                )
            };
            if doc.is_null() {
                let err = unsafe { (funcs.get_last_error)() };
                return Err(format!("PDFium 无法加载 PDF 文档 ({})", pdfium_err_desc(err)));
            }
            let pc = unsafe { (funcs.get_page_count)(doc) };
            if pc <= 0 {
                let err = unsafe { (funcs.get_last_error)() };
                unsafe { (funcs.close_document)(doc) };
                return Err(format!("PDF 文档没有页面 ({})", pdfium_err_desc(err)));
            }
            Ok((doc, pc))
        })?;

        let printer_name_w: Vec<u16> = target_printer
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect();

        let mut base_devmode = get_printer_default_devmode(&target_printer).ok();
        let dev_mode_buf = build_dev_mode(base_devmode.as_deref_mut(), opts)?;
        let dev_mode_buf = merge_devmode_with_driver(&target_printer, &dev_mode_buf);
        let dev_mode_ptr = dev_mode_buf.as_ptr() as *const DEVMODEW;

        let hdc = unsafe {
            CreateDCW(
                None,
                PCWSTR(printer_name_w.as_ptr()),
                None,
                Some(dev_mode_ptr),
            )
        };
        if hdc.is_invalid() {
            let _ = with_pdfium(|funcs| {
                unsafe { (funcs.close_document)(doc) };
                Ok(())
            });
            return Err(format!(
                "无法打开打印机「{}」，请核对打印机状态与纸型设置",
                target_printer
            ));
        }

        unsafe { SetGraphicsMode(hdc, GM_ADVANCED) };

        let printer_w = unsafe { GetDeviceCaps(Some(hdc), HORZRES) };
        let printer_h = unsafe { GetDeviceCaps(Some(hdc), VERTRES) };
        let printer_dpi = unsafe { GetDeviceCaps(Some(hdc), LOGPIXELSX) };
        let dpi_y = unsafe { GetDeviceCaps(Some(hdc), LOGPIXELSY) };
        let phys_w = unsafe { GetDeviceCaps(Some(hdc), PHYSICALWIDTH) };
        let phys_h = unsafe { GetDeviceCaps(Some(hdc), PHYSICALHEIGHT) };
        let offset_x = unsafe { GetDeviceCaps(Some(hdc), PHYSICALOFFSETX) };
        let offset_y = unsafe { GetDeviceCaps(Some(hdc), PHYSICALOFFSETY) };

        if printer_w <= 0 || printer_h <= 0 || printer_dpi <= 0 {
            unsafe {
                let _ = DeleteDC(hdc);
            }
            let _ = with_pdfium(|funcs| {
                unsafe { (funcs.close_document)(doc) };
                Ok(())
            });
            return Err("打印机返回无效尺寸，请检查驱动与纸张配置".into());
        }

        // 计算绘制区域：严格模式下校验驱动实际采用的纸张与方向，并用物理全幅对齐（扣掉不可打印偏移避免裁切错位）
        let (draw_x, draw_y, draw_w, draw_h) = if phys_w > 0 && phys_h > 0 && dpi_y > 0 {
            let actual_w = phys_w as f32 * 25.4 / printer_dpi as f32;
            let actual_h = phys_h as f32 * 25.4 / dpi_y as f32;
            let tolerance = if opts.force_custom { 1.0 } else { 2.5 };
            let exact_match = (actual_w - opts.paper_width_mm).abs() <= tolerance
                && (actual_h - opts.paper_height_mm).abs() <= tolerance;

            if opts.strict_paper && !exact_match {
                unsafe {
                    let _ = DeleteDC(hdc);
                }
                let _ = with_pdfium(|funcs| {
                    unsafe { (funcs.close_document)(doc) };
                    Ok(())
                });
                return Err(format!(
                    "驱动未采用 {:.0} × {:.0} mm 纸张及方向（当前驱动纸幅 {:.0} × {:.0} mm）。请核对打印机纸型设置，或先另存 PDF。",
                    opts.paper_width_mm, opts.paper_height_mm, actual_w, actual_h
                ));
            }

            if exact_match {
                (-offset_x, -offset_y, phys_w, phys_h)
            } else {
                // 非严格模式下若纸幅不一致，按等比居中适应可打印区域，绝不硬裁切
                let scale_x = printer_w as f32 / opts.paper_width_mm;
                let scale_y = printer_h as f32 / opts.paper_height_mm;
                let scale = scale_x.min(scale_y);
                let fit_w = (opts.paper_width_mm * scale).round() as i32;
                let fit_h = (opts.paper_height_mm * scale).round() as i32;
                ((printer_w - fit_w) / 2, (printer_h - fit_h) / 2, fit_w, fit_h)
            }
        } else {
            (0, 0, printer_w, printer_h)
        };

        let doc_name_w: Vec<u16> = "商衡发票管家"
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect();
        let doc_info = DOCINFOW {
            cbSize: std::mem::size_of::<DOCINFOW>() as i32,
            lpszDocName: PCWSTR(doc_name_w.as_ptr()),
            lpszOutput: PCWSTR::null(),
            lpszDatatype: PCWSTR::null(),
            fwType: 0,
        };

        let job_id = unsafe { StartDocW(hdc, &doc_info) };
        if job_id <= 0 {
            unsafe {
                let _ = DeleteDC(hdc);
            }
            let _ = with_pdfium(|funcs| {
                unsafe { (funcs.close_document)(doc) };
                Ok(())
            });
            return Err("无法启动打印作业 (StartDocW 失败)".into());
        }

        let mut pages_printed = 0u32;
        let mut last_warning = String::new();
        let mut aborted = false;

        for page_idx in 0..page_count {
            if unsafe { StartPage(hdc) } <= 0 {
                last_warning = format!("第 {} 页 StartPage 失败", page_idx + 1);
                aborted = true;
                break;
            }

            let render_res = with_pdfium(|funcs| {
                let page = unsafe { (funcs.load_page)(doc, page_idx) };
                if page.is_null() {
                    let err = unsafe { (funcs.get_last_error)() };
                    return Err(format!("无法加载第 {} 页 ({})", page_idx + 1, pdfium_err_desc(err)));
                }

                let render_flags = FPDF_ANNOT | FPDF_PRINTING;

                if opts.compat_flat {
                    let res = render_page_bitmap_to_dc(
                        funcs,
                        hdc,
                        page,
                        page_idx,
                        printer_dpi,
                        draw_x,
                        draw_y,
                        draw_w,
                        draw_h,
                        render_flags,
                        opts.strict_paper,
                    );
                    unsafe { (funcs.close_page)(page) };
                    return res.map(|_| true);
                }

                let seh_result = unsafe {
                    SafeCallRenderPage(
                        funcs.render_page,
                        hdc.0 as *mut c_void,
                        page,
                        draw_x,
                        draw_y,
                        draw_w,
                        draw_h,
                        0,
                        render_flags,
                    )
                };
                if seh_result == 0 {
                    unsafe { (funcs.close_page)(page) };
                    return Ok(true);
                }

                // 矢量渲染异常时自动回退位图渲染
                let fallback = render_page_bitmap_to_dc(
                    funcs,
                    hdc,
                    page,
                    page_idx,
                    printer_dpi,
                    draw_x,
                    draw_y,
                    draw_w,
                    draw_h,
                    render_flags,
                    opts.strict_paper,
                );
                unsafe { (funcs.close_page)(page) };
                fallback.map(|_| false)
            });

            let failed = render_res.is_err();
            match render_res {
                Ok(true) => pages_printed += 1,
                Ok(false) => {
                    pages_printed += 1;
                    if last_warning.is_empty() {
                        last_warning = "矢量渲染异常，已自动回退位图渲染".into();
                    }
                }
                Err(e) => last_warning = e,
            }

            let ended = unsafe { EndPage(hdc) };
            if failed || ended <= 0 {
                aborted = true;
                if !failed {
                    last_warning = format!("第 {} 页 EndPage 失败", page_idx + 1);
                }
                break;
            }
        }

        let committed = if aborted {
            unsafe {
                let _ = AbortDoc(hdc);
            }
            false
        } else {
            unsafe { EndDoc(hdc) > 0 }
        };
        unsafe {
            let _ = DeleteDC(hdc);
        }
        let _ = with_pdfium(|funcs| {
            unsafe { (funcs.close_document)(doc) };
            Ok(())
        });

        if !committed {
            return Err(format!(
                "打印作业未成功提交到队列，请检查打印机状态。{}",
                last_warning
            ));
        }

        Ok(PdfPrintResult {
            success: true,
            message: format!("已发送 {} 页至打印机「{}」", pages_printed, target_printer),
            warnings: if last_warning.is_empty() {
                None
            } else {
                Some(last_warning)
            },
        })
    }
}

#[cfg(not(target_os = "windows"))]
mod win_impl {
    use super::{PdfPrintOptions, PdfPrintResult, PrinterInfo};
    use std::path::PathBuf;

    pub fn find_pdfium_dll() -> Option<PathBuf> {
        None
    }
    pub fn get_default_printer_name() -> Option<String> {
        None
    }
    pub fn list_printers() -> Result<Vec<PrinterInfo>, String> {
        Ok(vec![])
    }
    pub fn pdfium_print_pdf(
        _pdf_bytes: &[u8],
        _opts: &PdfPrintOptions,
    ) -> Result<PdfPrintResult, String> {
        Err("当前平台不支持 PDFium 原生打印".into())
    }
}

pub fn get_printers_state() -> Result<PrintersState, String> {
    let printers = win_impl::list_printers()?;
    let default_printer = win_impl::get_default_printer_name();
    let pdfium_available = win_impl::find_pdfium_dll().is_some();
    Ok(PrintersState {
        printers,
        default_printer,
        pdfium_available,
    })
}

pub fn print_pdf_bytes(pdf_bytes: &[u8], opts: &PdfPrintOptions) -> Result<PdfPrintResult, String> {
    win_impl::pdfium_print_pdf(pdf_bytes, opts)
}
