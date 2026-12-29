"""匿名工具箱集中限额配置、统一操作表、滑动窗口限流与文件预检。

所有默认上限与操作契约统一由此处维护，并通过 GET /api/toolbox/v1/capabilities 下发给前端。
TB2-01 保留原 12 项并完成第一批 10 项 PDF 办公操作，同时预留 Office（TB2-02）、
OCR（TB2-03）与混合合并的统一契约；未安装引擎对应的操作不会宣告可用。
"""
from __future__ import annotations

import io
import os
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Callable

try:
    import pypdfium2 as pdfium  # type: ignore
except ImportError:  # pragma: no cover - 仅在最小测试环境缺失时回退
    pdfium = None

try:
    from PIL import Image, UnidentifiedImageError  # type: ignore
except ImportError:  # pragma: no cover
    Image = None
    UnidentifiedImageError = Exception


PDF_EXTENSIONS = (".pdf",)
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png")
PDF_OR_IMAGE_EXTENSIONS = (".pdf", ".jpg", ".jpeg", ".png")
WORD_EXTENSIONS = (".doc", ".docx")
EXCEL_EXTENSIONS = (".xls", ".xlsx")
SLIDES_EXTENSIONS = (".ppt", ".pptx")
OFFICE_EXTENSIONS = (".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx")
MIXED_EXTENSIONS = (".pdf", ".jpg", ".jpeg", ".png", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx")

OUTPUT_MIME_BY_KIND: dict[str, tuple[str, ...]] = {
    "pdf": ("application/pdf",),
    "zip": ("application/zip",),
    "image_or_zip": ("image/png", "image/jpeg", "application/zip"),
    "txt": ("text/plain", "text/plain; charset=utf-8"),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",),
}


@dataclass(frozen=True)
class OperationSpec:
    """统一白名单操作定义（跨 PDF / Office / OCR / 混合合并引擎）。"""

    code: str
    label: str
    engine: str  # "pdf" | "office" | "ocr" | "mixed"
    stirling_path: str | None
    input_kind: str  # "pdf" | "image" | "pdf_optional_image" | "pdf_pair" | "office" | "pdf_or_image" | "mixed"
    min_files: int
    max_files: int
    modifies_pdf: bool
    uses_password: bool
    output_kind: str  # "pdf" | "zip" | "image_or_zip" | "txt" | "docx" | "xlsx"
    accepted_extensions: tuple[str, ...] = PDF_EXTENSIONS
    legacy_v1: bool = False
    implemented: bool = True
    default_params: tuple[tuple[str, Any], ...] = ()
    options: tuple[tuple[str, Any], ...] = ()

    def to_capability_dict(
        self,
        *,
        available: bool,
        reason: str | None,
        availability: str | None = None,
        available_extensions: list[str] | None = None,
        conditional_engines: list[dict[str, Any]] | None = None,
        partial_reason: str | None = None,
    ) -> dict[str, Any]:
        eff_availability = availability or ("available" if available else "unavailable")
        eff_available_exts = (
            list(available_extensions)
            if available_extensions is not None
            else (list(self.accepted_extensions) if available else [])
        )
        return {
            "code": self.code,
            "label": self.label,
            "engine": self.engine,
            "available": available,
            "availability": eff_availability,
            "reason": reason,
            "partial_reason": partial_reason,
            "input_kind": self.input_kind,
            "accepted_extensions": list(self.accepted_extensions),
            "available_extensions": eff_available_exts,
            "conditional_engines": list(conditional_engines or []),
            "min_files": self.min_files,
            "max_files": self.max_files,
            "modifies_pdf": self.modifies_pdf,
            "uses_password": self.uses_password,
            "output_kind": self.output_kind,
            "default_params": dict(self.default_params),
            "options": dict(self.options),
        }


# 第一批全部 22 项 PDF 办公操作（原 12 项 + 新增 10 项），严格对应任务书第 3 节与定稿样稿
OPERATIONS: dict[str, OperationSpec] = {
    # --- 原 12 项（完全保留，legacy_v1=True） ---
    "merge": OperationSpec(
        code="merge",
        label="合并 PDF",
        engine="pdf",
        stirling_path="/api/v1/general/merge-pdfs",
        input_kind="pdf",
        min_files=2,
        max_files=30,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        legacy_v1=True,
        default_params=(("page_size", "keep"), ("orientation", "auto")),
        options=(
            ("page_size", ["keep", "a4"]),
            ("orientation", ["auto", "portrait", "landscape"]),
        ),
    ),
    "rearrange": OperationSpec(
        code="rearrange",
        label="提取与重排",
        engine="pdf",
        stirling_path="/api/v1/general/rearrange-pages",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        legacy_v1=True,
    ),
    "remove_pages": OperationSpec(
        code="remove_pages",
        label="删除页面",
        engine="pdf",
        stirling_path="/api/v1/general/remove-pages",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        legacy_v1=True,
    ),
    "rotate": OperationSpec(
        code="rotate",
        label="旋转 PDF",
        engine="pdf",
        stirling_path="/api/v1/general/rotate-pdf",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        legacy_v1=True,
        default_params=(("angle", 90),),
        options=(("angle", [90, -90, 180, 270, -180, -270]),),
    ),
    "split_pages": OperationSpec(
        code="split_pages",
        label="按分割点拆分",
        engine="pdf",
        stirling_path="/api/v1/general/split-pages",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="zip",
        accepted_extensions=PDF_EXTENSIONS,
        legacy_v1=True,
    ),
    "split_by_count": OperationSpec(
        code="split_by_count",
        label="按每份页数拆分",
        engine="pdf",
        stirling_path="/api/v1/general/split-by-size-or-count",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="zip",
        accepted_extensions=PDF_EXTENSIONS,
        legacy_v1=True,
        default_params=(("pages_per_file", 1),),
        options=(("pages_per_file", {"min": 1, "max": 200}),),
    ),
    "compress": OperationSpec(
        code="compress",
        label="压缩 PDF",
        engine="pdf",
        stirling_path="/api/v1/misc/compress-pdf",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        legacy_v1=True,
        default_params=(("optimize_level", 2),),
        options=(("optimize_level", {"min": 1, "max": 9}),),
    ),
    "watermark": OperationSpec(
        code="watermark",
        label="添加水印",
        engine="pdf",
        stirling_path="/api/v1/security/add-watermark",
        input_kind="pdf_optional_image",
        min_files=1,
        max_files=2,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_OR_IMAGE_EXTENSIONS,
        legacy_v1=True,
        default_params=(
            ("watermark_type", "text"),
            ("font_size", 28),
            ("rotation", 45),
            ("opacity", 0.35),
            ("color", "#666666"),
        ),
        options=(("watermark_type", ["text", "image"]),),
    ),
    "add_password": OperationSpec(
        code="add_password",
        label="PDF 加密",
        engine="pdf",
        stirling_path="/api/v1/security/add-password",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=True,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        legacy_v1=True,
        default_params=(("can_print", True), ("can_copy", False), ("can_modify", False)),
    ),
    "remove_password": OperationSpec(
        code="remove_password",
        label="PDF 解密",
        engine="pdf",
        stirling_path="/api/v1/security/remove-password",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=True,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        legacy_v1=True,
    ),
    "pdf_to_img": OperationSpec(
        code="pdf_to_img",
        label="PDF 转图片",
        engine="pdf",
        stirling_path="/api/v1/convert/pdf/img",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=False,  # 只读渲染，允许已签章 PDF
        uses_password=False,
        output_kind="image_or_zip",
        accepted_extensions=PDF_EXTENSIONS,
        legacy_v1=True,
        default_params=(("image_format", "png"), ("dpi", 150)),
        options=(("image_format", ["png", "jpeg"]), ("dpi", {"min": 72, "max": 300})),
    ),
    "img_to_pdf": OperationSpec(
        code="img_to_pdf",
        label="图片转 PDF",
        engine="pdf",
        stirling_path="/api/v1/convert/img/pdf",
        input_kind="image",
        min_files=1,
        max_files=30,
        modifies_pdf=False,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=IMAGE_EXTENSIONS,
        legacy_v1=True,
        default_params=(("fit_option", "maintainAspectRatio"),),
        options=(("fit_option", ["maintainAspectRatio", "fitDocumentToImage", "fillPage"]),),
    ),
    # --- 第一批新增 10 项 PDF 办公操作 ---
    "page_numbers": OperationSpec(
        code="page_numbers",
        label="添加页码",
        engine="pdf",
        stirling_path="/api/v1/misc/add-page-numbers",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        default_params=(
            ("position", "bottom_center"),
            ("starting_number", 1),
            ("page_numbers", "all"),
            ("skip_first_page", False),
            ("font_size", 12),
            ("margin", "medium"),
            ("custom_text", "{n}"),
        ),
        options=(
            ("position", ["bottom_center", "bottom_right", "bottom_left"]),
            ("starting_number", {"min": 1, "max": 9999}),
            ("margin", ["small", "medium", "large"]),
            ("font_size", {"min": 6, "max": 48}),
        ),
    ),
    "n_up": OperationSpec(
        code="n_up",
        label="多页合一",
        engine="pdf",
        stirling_path="/api/v1/general/multi-page-layout",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        default_params=(("pages_per_sheet", 2), ("add_border", False)),
        options=(("pages_per_sheet", [2, 4]),),
    ),
    "normalize_size": OperationSpec(
        code="normalize_size",
        label="统一纸张尺寸",
        engine="pdf",
        stirling_path="/api/v1/general/scale-pages",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        default_params=(("page_size", "A4"), ("orientation", "auto")),
        options=(
            ("page_size", ["A4"]),
            ("orientation", ["auto", "portrait", "landscape"]),
        ),
    ),
    "crop": OperationSpec(
        code="crop",
        label="裁剪页面",
        engine="pdf",
        stirling_path="/api/v1/general/crop",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        default_params=(("margin_mm", 10.0),),
        options=(("margin_mm", {"min": 0.0, "max": 100.0, "presets": [5, 10, 15]}),),
    ),
    "remove_blank": OperationSpec(
        code="remove_blank",
        label="去空白页",
        engine="pdf",
        stirling_path="/api/v1/general/remove-pages",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        default_params=(),
        options=(("requires_user_confirmed_pages", True),),
    ),
    "extract_images": OperationSpec(
        code="extract_images",
        label="提取图片",
        engine="pdf",
        stirling_path="/api/v1/misc/extract-images",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=False,  # 只读提取内嵌图片，允许已签章 PDF
        uses_password=False,
        output_kind="zip",
        accepted_extensions=PDF_EXTENSIONS,
        default_params=(("image_format", "png"), ("allow_duplicates", False)),
        options=(("image_format", ["png", "jpg"]),),
    ),
    "overlay": OperationSpec(
        code="overlay",
        label="套用底板",
        engine="pdf",
        stirling_path="/api/v1/general/overlay-pdfs",
        input_kind="pdf_pair",
        min_files=2,
        max_files=2,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        default_params=(("position", "background"), ("repeat_mode", "repeat")),
        options=(
            ("position", ["background", "foreground"]),
            ("repeat_mode", ["repeat", "match"]),
        ),
    ),
    "metadata": OperationSpec(
        code="metadata",
        label="文档属性",
        engine="pdf",
        stirling_path="/api/v1/misc/update-metadata",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        default_params=(("mode", "clear"),),
        options=(
            ("mode", ["clear", "edit"]),
            ("editable_fields", ["title", "author", "subject", "keywords", "creator"]),
        ),
    ),
    "flatten": OperationSpec(
        code="flatten",
        label="PDF 扁平化",
        engine="pdf",
        stirling_path="/api/v1/misc/flatten",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        default_params=(("scope", "forms"),),
        options=(("scope", ["forms", "all"]),),
    ),
    "pdf_text": OperationSpec(
        code="pdf_text",
        label="PDF 转文本",
        engine="pdf",
        stirling_path="/api/v1/convert/pdf/text",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=False,  # 只读提取文字层，允许已签章 PDF
        uses_password=False,
        output_kind="txt",
        accepted_extensions=PDF_EXTENSIONS,
        default_params=(("page_numbers", "all"),),
    ),
}


# 预留的 TB2-02（Office 与混合合并）与 TB2-03（识别与文档输出）操作契约
# 在对应引擎未安装或未实现时，不宣告可用，仅作为统一操作表与依赖校验的稳定锚点。
RESERVED_OPERATIONS: dict[str, OperationSpec] = {
    "word_pdf": OperationSpec(
        code="word_pdf",
        label="Word 转 PDF",
        engine="office",
        stirling_path=None,
        input_kind="office",
        min_files=1,
        max_files=1,
        modifies_pdf=False,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=WORD_EXTENSIONS,
        implemented=True,
        default_params=(("page_numbers", "all"),),
    ),
    "excel_pdf": OperationSpec(
        code="excel_pdf",
        label="Excel 转 PDF",
        engine="office",
        stirling_path=None,
        input_kind="office",
        min_files=1,
        max_files=1,
        modifies_pdf=False,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=EXCEL_EXTENSIONS,
        implemented=True,
        default_params=(("fit_to_page_width", False),),
        options=(("fit_to_page_width", [False, True]),),
    ),
    "slides_pdf": OperationSpec(
        code="slides_pdf",
        label="PPT 转 PDF",
        engine="office",
        stirling_path=None,
        input_kind="office",
        min_files=1,
        max_files=1,
        modifies_pdf=False,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=SLIDES_EXTENSIONS,
        implemented=True,
        default_params=(("page_numbers", "all"),),
    ),
    "doc_docx": OperationSpec(
        code="doc_docx",
        label="DOC 转 DOCX",
        engine="office",
        stirling_path=None,
        input_kind="office",
        min_files=1,
        max_files=1,
        modifies_pdf=False,
        uses_password=False,
        output_kind="docx",
        accepted_extensions=(".doc",),
        implemented=True,
    ),
    "xls_xlsx": OperationSpec(
        code="xls_xlsx",
        label="XLS 转 XLSX",
        engine="office",
        stirling_path=None,
        input_kind="office",
        min_files=1,
        max_files=1,
        modifies_pdf=False,
        uses_password=False,
        output_kind="xlsx",
        accepted_extensions=(".xls",),
        implemented=True,
    ),
    "office_batch": OperationSpec(
        code="office_batch",
        label="批量转 PDF",
        engine="office",
        stirling_path=None,
        input_kind="office",
        min_files=2,
        max_files=20,
        modifies_pdf=False,
        uses_password=False,
        output_kind="zip",
        accepted_extensions=OFFICE_EXTENSIONS,
        implemented=True,
    ),
    "mixed_merge": OperationSpec(
        code="mixed_merge",
        label="混合文件合并",
        engine="mixed",
        stirling_path=None,
        input_kind="mixed",
        min_files=2,
        max_files=30,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=MIXED_EXTENSIONS,
        implemented=True,
        default_params=(("page_size", "a4"), ("add_page_numbers", False)),
        options=(
            ("page_size", ["a4", "keep"]),
            ("add_page_numbers", [False, True]),
        ),
    ),
    "ocr_text": OperationSpec(
        code="ocr_text",
        label="扫描件转文字",
        engine="ocr",
        stirling_path=None,
        input_kind="pdf_or_image",
        min_files=1,
        max_files=1,
        modifies_pdf=False,
        uses_password=False,
        output_kind="txt",
        accepted_extensions=PDF_OR_IMAGE_EXTENSIONS,
        implemented=True,
        default_params=(("layout_mode", "paragraph"),),
        options=(("layout_mode", ["paragraph", "line"]),),
    ),
    "searchable_pdf": OperationSpec(
        code="searchable_pdf",
        label="可搜索 PDF",
        engine="ocr",
        stirling_path=None,
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
        accepted_extensions=PDF_EXTENSIONS,
        implemented=True,
    ),
    "to_docx": OperationSpec(
        code="to_docx",
        label="PDF/图片转 Word",
        engine="ocr",
        stirling_path=None,
        input_kind="pdf_or_image",
        min_files=1,
        max_files=1,
        modifies_pdf=False,
        uses_password=False,
        output_kind="docx",
        accepted_extensions=PDF_OR_IMAGE_EXTENSIONS,
        implemented=True,
        default_params=(("content_mode", "text_and_tables"),),
        options=(("content_mode", ["text_and_tables", "text_only"]),),
    ),
    "to_xlsx": OperationSpec(
        code="to_xlsx",
        label="PDF/图片转 Excel",
        engine="ocr",
        stirling_path=None,
        input_kind="pdf_or_image",
        min_files=1,
        max_files=1,
        modifies_pdf=False,
        uses_password=False,
        output_kind="xlsx",
        accepted_extensions=PDF_OR_IMAGE_EXTENSIONS,
        implemented=True,
        default_params=(("sheet_mode", "by_table"),),
        options=(("sheet_mode", ["by_table", "by_page"]),),
    ),
    "text_batch": OperationSpec(
        code="text_batch",
        label="批量提取文字",
        engine="ocr",
        stirling_path=None,
        input_kind="pdf",
        min_files=2,
        max_files=20,
        modifies_pdf=False,
        uses_password=False,
        output_kind="zip",
        accepted_extensions=PDF_EXTENSIONS,
        implemented=True,
        default_params=(("enable_ocr", True),),
        options=(("enable_ocr", [True, False]),),
    ),
}

ALL_OPERATIONS: dict[str, OperationSpec] = {**OPERATIONS, **RESERVED_OPERATIONS}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    return int(raw)


@dataclass(frozen=True)
class ToolboxLimits:
    """集中上限配置（含跨引擎共享内存盘与分引擎预算起点）。"""

    # 调度限额
    max_jobs_per_session: int = 1
    max_jobs_per_ip: int = 2
    ip_requests_per_minute: int = 6
    ip_bytes_per_10min: int = 300 * 1024 * 1024
    global_active_slots: int = 1
    global_waiting_slots: int = 4
    max_wait_seconds: int = 90
    upload_window_seconds: int = 60

    # 文件限额
    max_single_file_bytes: int = 30 * 1024 * 1024
    max_batch_files: int = 30
    max_batch_bytes: int = 100 * 1024 * 1024
    max_batch_pages: int = 200
    ocr_max_pages: int = 30
    ocr_batch_max_files: int = 20
    max_output_bytes: int = 100 * 1024 * 1024
    max_single_image_pixels: int = 24_000_000
    max_total_image_pixels: int = 100_000_000

    # 时间与临时空间预算（合计 1 GiB，各引擎不得各自重复领取全额）
    process_timeout_seconds: int = 180
    result_ttl_seconds: int = 180
    max_job_lifetime_seconds: int = 900
    spool_total_bytes: int = 1024 * 1024 * 1024
    spool_run_bytes: int = 704 * 1024 * 1024
    spool_ready_slots: int = 2
    spool_ready_slot_bytes: int = 128 * 1024 * 1024
    spool_cleanup_reserve_bytes: int = 64 * 1024 * 1024

    # 清理周期
    cleanup_interval_seconds: int = 30
    orphan_max_age_seconds: int = 60

    # 本机处理上限（下发给前端统一展示与校验，不在后端接收文件）
    cad_max_files: int = 1
    cad_max_file_bytes: int = 15 * 1024 * 1024
    invoice_max_single_bytes: int = 20 * 1024 * 1024
    invoice_max_files: int = 100
    invoice_max_total_bytes: int = 200 * 1024 * 1024

    # 匿名短会话 Cookie 有效期（秒）
    session_ttl_seconds: int = 3600

    @classmethod
    def from_env(cls) -> "ToolboxLimits":
        return cls(
            max_jobs_per_session=_env_int("TB_MAX_JOBS_PER_SESSION", 1),
            max_jobs_per_ip=_env_int("TB_MAX_JOBS_PER_IP", 2),
            ip_requests_per_minute=_env_int("TB_IP_REQ_PER_MIN", 6),
            ip_bytes_per_10min=_env_int("TB_IP_BYTES_PER_10MIN", 300 * 1024 * 1024),
            global_active_slots=_env_int("TB_GLOBAL_ACTIVE_SLOTS", 1),
            global_waiting_slots=_env_int("TB_GLOBAL_WAITING_SLOTS", 4),
            max_wait_seconds=_env_int("TB_MAX_WAIT_SECONDS", 90),
            upload_window_seconds=_env_int("TB_UPLOAD_WINDOW_SECONDS", 60),
            max_single_file_bytes=_env_int("TB_MAX_SINGLE_FILE_BYTES", 30 * 1024 * 1024),
            max_batch_files=_env_int("TB_MAX_BATCH_FILES", 30),
            max_batch_bytes=_env_int("TB_MAX_BATCH_BYTES", 100 * 1024 * 1024),
            max_batch_pages=_env_int("TB_MAX_BATCH_PAGES", 200),
            ocr_max_pages=_env_int("TB_OCR_MAX_PAGES", 30),
            ocr_batch_max_files=_env_int("TB_OCR_BATCH_MAX_FILES", 20),
            max_output_bytes=_env_int("TB_MAX_OUTPUT_BYTES", 100 * 1024 * 1024),
            max_single_image_pixels=_env_int("TB_MAX_SINGLE_IMAGE_PIXELS", 24_000_000),
            max_total_image_pixels=_env_int("TB_MAX_TOTAL_IMAGE_PIXELS", 100_000_000),
            process_timeout_seconds=_env_int("TB_PROCESS_TIMEOUT_SECONDS", 180),
            result_ttl_seconds=_env_int("TB_RESULT_TTL_SECONDS", 180),
            max_job_lifetime_seconds=_env_int("TB_MAX_JOB_LIFETIME_SECONDS", 900),
            spool_ready_slots=_env_int("TB_SPOOL_READY_SLOTS", 2),
        )

    def to_capabilities_dict(self) -> dict[str, Any]:
        return {
            "pdf": {
                "max_jobs_per_session": self.max_jobs_per_session,
                "max_jobs_per_ip": self.max_jobs_per_ip,
                "ip_requests_per_minute": self.ip_requests_per_minute,
                "ip_bytes_per_10min": self.ip_bytes_per_10min,
                "global_active_slots": self.global_active_slots,
                "global_waiting_slots": self.global_waiting_slots,
                "max_wait_seconds": self.max_wait_seconds,
                "upload_window_seconds": self.upload_window_seconds,
                "max_single_file_bytes": self.max_single_file_bytes,
                "max_batch_files": self.max_batch_files,
                "max_batch_bytes": self.max_batch_bytes,
                "max_batch_pages": self.max_batch_pages,
                "max_output_bytes": self.max_output_bytes,
                "max_single_image_pixels": self.max_single_image_pixels,
                "max_total_image_pixels": self.max_total_image_pixels,
                "process_timeout_seconds": self.process_timeout_seconds,
                "result_ttl_seconds": self.result_ttl_seconds,
                "max_job_lifetime_seconds": self.max_job_lifetime_seconds,
            },
            "ocr": {
                "max_pages": self.ocr_max_pages,
                "max_batch_files": self.ocr_batch_max_files,
                "accepted_extensions": list(PDF_OR_IMAGE_EXTENSIONS),
            },
            "cad": {
                "max_files": self.cad_max_files,
                "max_file_bytes": self.cad_max_file_bytes,
                "accepted_extensions": [".dwg", ".dxf"],
            },
            "invoice": {
                "max_single_bytes": self.invoice_max_single_bytes,
                "max_files": self.invoice_max_files,
                "max_total_bytes": self.invoice_max_total_bytes,
                "accepted_extensions": [".pdf", ".ofd", ".xml", ".jpg", ".jpeg", ".png"],
            },
        }


class RateLimiter:
    """按 IP 统计 1 分钟申请频次与 10 分钟实收流量的内存滑动窗口。"""

    def __init__(
        self,
        limits: ToolboxLimits,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limits = limits
        self._clock = clock
        self._req_times: dict[str, deque[float]] = defaultdict(deque)
        self._byte_events: dict[str, deque[tuple[float, int]]] = defaultdict(deque)

    def _prune_reqs(self, ip: str, now: float) -> deque[float]:
        q = self._req_times[ip]
        cutoff = now - 60.0
        while q and q[0] <= cutoff:
            q.popleft()
        return q

    def _prune_bytes(self, ip: str, now: float) -> deque[tuple[float, int]]:
        q = self._byte_events[ip]
        cutoff = now - 600.0
        while q and q[0][0] <= cutoff:
            q.popleft()
        return q

    def check_and_record_request(self, ip: str) -> bool:
        """检查每分钟申请次数，未超限则记录本次申请并返回 True。"""
        now = self._clock()
        q = self._prune_reqs(ip, now)
        if len(q) >= self._limits.ip_requests_per_minute:
            return False
        q.append(now)
        return True

    def check_and_record_bytes(self, ip: str, size_bytes: int) -> bool:
        """检查 10 分钟实收流量，未超限则累加并返回 True。"""
        now = self._clock()
        q = self._prune_bytes(ip, now)
        used = sum(n for _, n in q)
        if used + size_bytes > self._limits.ip_bytes_per_10min:
            return False
        q.append((now, size_bytes))
        return True

    def current_ip_bytes(self, ip: str) -> int:
        now = self._clock()
        q = self._prune_bytes(ip, now)
        return sum(n for _, n in q)


@dataclass(frozen=True)
class PdfPageMeta:
    """单页物理尺寸（点）、旋转角度与是否存在文字层。"""

    width_pt: float
    height_pt: float
    rotation: int
    has_text: bool


@dataclass(frozen=True)
class PdfInspection:
    page_count: int
    is_encrypted: bool
    is_signed: bool
    pages: tuple[PdfPageMeta, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ImageInspection:
    format_name: str
    width: int
    height: int
    pixels: int


_PDF_SIG_TYPE_RE = re.compile(rb"/Type\s*/Sig\b")
_PDF_BYTERANGE_RE = re.compile(rb"/ByteRange\s*\[")
_PDF_SIG_SUBFILTER_RE = re.compile(
    rb"/SubFilter\s*/(?:adbe\.pkcs7|adbe\.x509|ETSI\.CAdES|ETSI\.RFC3161)"
)
_PDF_ENCRYPT_RE = re.compile(rb"/Encrypt\b")
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page(?!s)\b")
_PAGE_TOKEN_RE = re.compile(r"\A(\d+)(?:\s*-\s*(\d+))?\Z")


def parse_page_numbers_spec(
    spec: str,
    total_pages: int,
    *,
    allow_all: bool = False,
    allow_duplicates: bool = False,
) -> list[int]:
    """解析并校验页码范围字符串（如 '1,3,5-7' 或 'all'），返回 1-based 页号列表。"""
    raw = (spec or "").strip()
    if not raw:
        raise ValueError("invalid_params")
    if allow_all and raw.lower() == "all":
        return list(range(1, total_pages + 1))

    result: list[int] = []
    seen: set[int] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            raise ValueError("invalid_params")
        m = _PAGE_TOKEN_RE.match(token)
        if not m:
            raise ValueError("invalid_params")
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) is not None else start
        if start < 1 or end < 1 or start > total_pages or end > total_pages:
            raise ValueError("page_out_of_range")
        step = 1 if end >= start else -1
        for p in range(start, end + step, step):
            if not allow_duplicates and p in seen:
                continue
            seen.add(p)
            result.append(p)
    if not result:
        raise ValueError("invalid_params")
    return result


def inspect_pdf_bytes(data: bytes, *, collect_page_meta: bool = False) -> PdfInspection:
    """校验 PDF 魔数、加密标记、电子签章与页数。

    严格不依赖 PyMuPDF；优先用 pypdfium2 精确计页，按需采集每页尺寸、旋转与文字层状态。
    """
    if len(data) < 8 or not data[:1024].lstrip().startswith(b"%PDF-"):
        raise ValueError("unsupported_file")

    is_encrypted = bool(_PDF_ENCRYPT_RE.search(data))
    is_signed = bool(
        _PDF_SIG_TYPE_RE.search(data)
        or (_PDF_BYTERANGE_RE.search(data) and _PDF_SIG_SUBFILTER_RE.search(data))
    )

    page_count = 0
    pages_meta: list[PdfPageMeta] = []
    if pdfium is not None and not is_encrypted:
        try:
            doc = pdfium.PdfDocument(data)
            try:
                page_count = len(doc)
                if collect_page_meta:
                    for idx in range(page_count):
                        page = doc[idx]
                        try:
                            w, h = page.get_size()
                            rot = int(page.get_rotation())
                            tp = page.get_textpage()
                            try:
                                has_text = bool(tp.get_text_bounded().strip())
                            finally:
                                tp.close()
                            pages_meta.append(
                                PdfPageMeta(
                                    width_pt=float(w),
                                    height_pt=float(h),
                                    rotation=rot,
                                    has_text=has_text,
                                )
                            )
                        finally:
                            page.close()
            finally:
                doc.close()
        except Exception as exc:
            msg = str(exc).lower()
            if "password" in msg:
                is_encrypted = True
            else:
                raise ValueError("unsupported_file") from exc

    if page_count <= 0:
        page_count = len(_PDF_PAGE_RE.findall(data))
        if page_count <= 0 and not is_encrypted:
            raise ValueError("unsupported_file")
        if page_count <= 0 and is_encrypted:
            # 加密 PDF 对象流可能被加密导致无法在解密前精确计页，先按 1 页计入，解密后再复核
            page_count = 1

    return PdfInspection(
        page_count=page_count,
        is_encrypted=is_encrypted,
        is_signed=is_signed,
        pages=tuple(pages_meta),
    )


def inspect_image_bytes(data: bytes, limits: ToolboxLimits) -> ImageInspection:
    """校验 JPEG / PNG 魔数与像素尺寸，防止解压炸弹。"""
    is_jpeg = data.startswith(b"\xff\xd8\xff")
    is_png = data.startswith(b"\x89PNG\r\n\x1a\n")
    if not (is_jpeg or is_png):
        raise ValueError("unsupported_file")

    if Image is None:  # pragma: no cover
        raise ValueError("unsupported_file")

    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = (img.format or "").upper()
            if fmt not in ("JPEG", "PNG"):
                raise ValueError("unsupported_file")
            width, height = img.size
    except ValueError:
        raise
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("unsupported_file") from exc

    if width <= 0 or height <= 0:
        raise ValueError("unsupported_file")

    pixels = width * height
    if pixels > limits.max_single_image_pixels:
        raise ValueError("image_pixels_exceeded")

    return ImageInspection(
        format_name=fmt,
        width=width,
        height=height,
        pixels=pixels,
    )


def size_bucket(size_bytes: int) -> str:
    """日志脱敏体积分档，避免泄露精确文件大小指纹。"""
    if size_bytes <= 0:
        return "0"
    mib = size_bytes / (1024 * 1024)
    if mib < 1:
        return "<1MiB"
    if mib < 10:
        return "1-10MiB"
    if mib < 30:
        return "10-30MiB"
    return "30-100MiB"
