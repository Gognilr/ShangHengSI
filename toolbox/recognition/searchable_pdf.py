"""可搜索 PDF 隐形文字层写入器（TB2-03 / TB2Q-05）。

技术路线：
- 零新增第三方 PDF 依赖，直接使用项目锁定的 `pypdfium2` 原生 C API
  （`FPDFText_LoadFont` + `FPDFPageObj_CreateTextObj` + `FPDFText_SetText`
  + `FPDFTextObj_SetTextRenderMode(FPDF_TEXTRENDERMODE_INVISIBLE)` + `FPDFPageObj_SetMatrix`）。
- 加载容器内可分发开源中文字体（`wqy-microhei.ttc`，Apache-2.0 / GPL-3.0+ with font exception），
  自动生成 CID Type2 ToUnicode CMap，支持中英文、数字、标点全文搜索与复制。
- 仅在原 PDF 内存副本上向扫描页/图文混排页的有效 OCR 区域追加隐形文字对象，
  不重渲染原页面、不改动原有文字层、不改变页数与旋转方向，原图视觉像素 100% 不变。
- 精确处理 PDF 裁切框偏移（CropBox，回退 MediaBox）、页面旋转（/Rotate 0/90/180/270）
  以及按 OCR 边界框宽度水平缩放对齐，避免“只在左上角摆字”。
"""
from __future__ import annotations

import ctypes
import io
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import pypdfium2 as pdfium
import pypdfium2.raw as raw

# 容器与测试环境常见可分发中文字体路径（优先文泉驿微米黑，其次 Noto Sans CJK）
DEFAULT_FONT_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
)


@dataclass(frozen=True)
class InvisibleTextSpan:
    """单行待写入的隐形文字及其在显示方向下的 PDF 点坐标 [x0, top, x1, bottom]。"""

    text: str
    bbox: tuple[float, float, float, float]


def resolve_cjk_font_path(explicit_path: str | Path | None = None) -> Path:
    """定位离线中文字体文件，不联网下载。"""
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path))
    env_font = os.environ.get("TOOLBOX_OCR_FONT_PATH", "").strip()
    if env_font:
        candidates.append(Path(env_font))
    candidates.extend(Path(p) for p in DEFAULT_FONT_CANDIDATES)
    for p in candidates:
        if p.is_file():
            return p
    raise RuntimeError("cjk_font_not_found")


def _page_crop_or_media_box(page_raw) -> tuple[float, float, float, float]:
    """读取页面未旋转用户空间的 CropBox（未定义时回退 MediaBox）。"""
    x0 = ctypes.c_float()
    y0 = ctypes.c_float()
    x1 = ctypes.c_float()
    y1 = ctypes.c_float()
    if raw.FPDFPage_GetCropBox(page_raw, ctypes.byref(x0), ctypes.byref(y0), ctypes.byref(x1), ctypes.byref(y1)):
        return float(x0.value), float(y0.value), float(x1.value), float(y1.value)
    if raw.FPDFPage_GetMediaBox(page_raw, ctypes.byref(x0), ctypes.byref(y0), ctypes.byref(x1), ctypes.byref(y1)):
        return float(x0.value), float(y0.value), float(x1.value), float(y1.value)
    return 0.0, 0.0, 595.28, 841.89


def compute_text_matrix(
    bbox: tuple[float, float, float, float],
    raw_text_width: float,
    crop_box: tuple[float, float, float, float],
    rotation_deg: int,
) -> tuple[float, float, float, float, float, float]:
    """将显示方向（左上原点、已含 /Rotate 与 CropBox）下的文本框映射为 PDF 未旋转用户空间 6 参数矩阵。

    返回 (a, b, c, d, e, f)，满足：
    - 文字基线落在 `top + 0.85 * (bottom - top)`；
    - 水平方向按 `sx = (x1 - x0) / raw_text_width` 缩放，使选区宽度与原图文字行对齐；
    - 垂直方向保持字号比例 `sy = 1.0`，适配 0 / 90 / 180 / 270 度旋转。
    """
    x0, top, x1, bottom = bbox
    bw = max(1.0, x1 - x0)
    bh = max(1.0, bottom - top)
    baseline_y = top + bh * 0.85
    sx = bw / max(1e-3, raw_text_width)
    # 防止极窄异常框把缩放系数拉爆或压扁到 0
    sx = max(0.15, min(sx, 8.0))
    sy = 1.0

    cx0, cy0, cx1, cy1 = crop_box
    rot = rotation_deg % 360

    if rot == 0:
        return (sx, 0.0, 0.0, sy, cx0 + x0, cy1 - baseline_y)
    if rot == 90:
        return (0.0, sx, -sy, 0.0, cx0 + baseline_y, cy0 + x0)
    if rot == 180:
        return (-sx, 0.0, 0.0, -sy, cx1 - x0, cy0 + baseline_y)
    if rot == 270:
        return (0.0, -sx, sy, 0.0, cx1 - baseline_y, cy1 - x0)
    return (sx, 0.0, 0.0, sy, cx0 + x0, cy1 - baseline_y)


def apply_invisible_text_layer(
    pdf_bytes: bytes,
    spans_by_page: dict[int, Sequence[InvisibleTextSpan]],
    *,
    font_path: str | Path | None = None,
) -> bytes:
    """在原 PDF 字节上为指定页（1-based）叠加隐形文字层，返回新 PDF 字节。

    不在 `spans_by_page` 中的页面（例如纯原生文字页）原样保留，不调用 GenerateContent。
    """
    non_empty_pages = {p: list(spans) for p, spans in spans_by_page.items() if spans}
    if not non_empty_pages:
        return pdf_bytes

    resolved_font = resolve_cjk_font_path(font_path)
    font_bytes = resolved_font.read_bytes()
    font_arr = (ctypes.c_ubyte * len(font_bytes)).from_buffer_copy(font_bytes)

    doc = pdfium.PdfDocument(pdf_bytes)
    fpdf_font = None
    try:
        fpdf_font = raw.FPDFText_LoadFont(
            doc.raw,
            font_arr,
            len(font_bytes),
            raw.FPDF_FONT_TRUETYPE,
            1,  # cid=1：生成 CID Type2 与 ToUnicode CMap，完整支持中文检索与复制
        )
        if not fpdf_font:
            raise RuntimeError("fpdf_load_font_failed")

        page_count = len(doc)
        for page_no, spans in sorted(non_empty_pages.items()):
            if page_no < 1 or page_no > page_count:
                continue
            page = doc[page_no - 1]
            try:
                crop_box = _page_crop_or_media_box(page.raw)
                rot = page.get_rotation() % 360
                inserted = 0
                for span in spans:
                    clean_text = (span.text or "").replace("\x00", "").strip()
                    if not clean_text:
                        continue
                    x0, top, x1, bottom = span.bbox
                    bh = max(1.0, bottom - top)
                    font_size = max(1.0, bh * 0.85)

                    text_obj = raw.FPDFPageObj_CreateTextObj(doc.raw, fpdf_font, font_size)
                    if not text_obj:
                        continue
                    u16 = (clean_text + "\x00").encode("utf-16-le")
                    u16_buf = (ctypes.c_ushort * (len(u16) // 2)).from_buffer_copy(u16)
                    if not raw.FPDFText_SetText(text_obj, u16_buf):
                        raw.FPDFPageObj_Destroy(text_obj)
                        continue
                    raw.FPDFTextObj_SetTextRenderMode(text_obj, raw.FPDF_TEXTRENDERMODE_INVISIBLE)

                    left_b = ctypes.c_float()
                    bot_b = ctypes.c_float()
                    right_b = ctypes.c_float()
                    top_b = ctypes.c_float()
                    raw.FPDFPageObj_GetBounds(
                        text_obj,
                        ctypes.byref(left_b),
                        ctypes.byref(bot_b),
                        ctypes.byref(right_b),
                        ctypes.byref(top_b),
                    )
                    raw_w = max(1e-3, float(right_b.value - left_b.value))

                    a, b, c, d, e, f = compute_text_matrix(span.bbox, raw_w, crop_box, rot)
                    matrix = raw.FS_MATRIX(a, b, c, d, e, f)
                    raw.FPDFPageObj_SetMatrix(text_obj, ctypes.byref(matrix))
                    raw.FPDFPage_InsertObject(page.raw, text_obj)
                    inserted += 1

                if inserted > 0:
                    raw.FPDFPage_GenerateContent(page.raw)
            finally:
                page.close()

        out_buf = io.BytesIO()
        doc.save(out_buf)
        return out_buf.getvalue()
    finally:
        if fpdf_font:
            raw.FPDFFont_Close(fpdf_font)
        doc.close()
