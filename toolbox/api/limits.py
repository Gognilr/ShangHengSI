"""匿名工具箱集中限额配置、滑动窗口限流与文件预检。

所有默认上限严格对应开发任务书与详细设计，统一由此处读取并通过
GET /api/toolbox/v1/capabilities 下发给前端，避免前后端维护两套配额。
"""
from __future__ import annotations

import io
import os
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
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


@dataclass(frozen=True)
class OperationSpec:
    """白名单 PDF 操作定义。"""

    code: str
    label: str
    stirling_path: str
    input_kind: str  # "pdf" | "image" | "pdf_optional_image"
    min_files: int
    max_files: int
    modifies_pdf: bool
    uses_password: bool
    output_kind: str  # "pdf" | "zip" | "image_or_zip"


# 12 个固定 Stirling-PDF v0.46.2 REST 白名单操作（统一前缀 /api/v1/）
OPERATIONS: dict[str, OperationSpec] = {
    "merge": OperationSpec(
        code="merge",
        label="合并 PDF",
        stirling_path="/api/v1/general/merge-pdfs",
        input_kind="pdf",
        min_files=2,
        max_files=30,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
    ),
    "rearrange": OperationSpec(
        code="rearrange",
        label="提取与重排页面",
        stirling_path="/api/v1/general/rearrange-pages",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
    ),
    "remove_pages": OperationSpec(
        code="remove_pages",
        label="删除页面",
        stirling_path="/api/v1/general/remove-pages",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
    ),
    "rotate": OperationSpec(
        code="rotate",
        label="整份旋转",
        stirling_path="/api/v1/general/rotate-pdf",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
    ),
    "split_pages": OperationSpec(
        code="split_pages",
        label="按分割点拆分",
        stirling_path="/api/v1/general/split-pages",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="zip",
    ),
    "split_by_count": OperationSpec(
        code="split_by_count",
        label="按每份页数拆分",
        stirling_path="/api/v1/general/split-by-size-or-count",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="zip",
    ),
    "compress": OperationSpec(
        code="compress",
        label="压缩 PDF",
        stirling_path="/api/v1/misc/compress-pdf",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
    ),
    "watermark": OperationSpec(
        code="watermark",
        label="添加水印",
        stirling_path="/api/v1/security/add-watermark",
        input_kind="pdf_optional_image",
        min_files=1,
        max_files=2,
        modifies_pdf=True,
        uses_password=False,
        output_kind="pdf",
    ),
    "add_password": OperationSpec(
        code="add_password",
        label="PDF 加密",
        stirling_path="/api/v1/security/add-password",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=True,
        output_kind="pdf",
    ),
    "remove_password": OperationSpec(
        code="remove_password",
        label="PDF 解密",
        stirling_path="/api/v1/security/remove-password",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=True,
        uses_password=True,
        output_kind="pdf",
    ),
    "pdf_to_img": OperationSpec(
        code="pdf_to_img",
        label="PDF 转图片",
        stirling_path="/api/v1/convert/pdf/img",
        input_kind="pdf",
        min_files=1,
        max_files=1,
        modifies_pdf=False,  # 只读渲染，允许已签章 PDF
        uses_password=False,
        output_kind="image_or_zip",
    ),
    "img_to_pdf": OperationSpec(
        code="img_to_pdf",
        label="图片转 PDF",
        stirling_path="/api/v1/convert/img/pdf",
        input_kind="image",
        min_files=1,
        max_files=30,
        modifies_pdf=False,
        uses_password=False,
        output_kind="pdf",
    ),
}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    return int(raw)


@dataclass(frozen=True)
class ToolboxLimits:
    """首版默认上限，集中配置。"""

    # PDF 调度
    max_jobs_per_session: int = 1
    max_jobs_per_ip: int = 2
    ip_requests_per_minute: int = 6
    ip_bytes_per_10min: int = 300 * 1024 * 1024
    global_active_slots: int = 1
    global_waiting_slots: int = 4
    max_wait_seconds: int = 90
    upload_window_seconds: int = 60

    # PDF 文件
    max_single_file_bytes: int = 30 * 1024 * 1024
    max_batch_files: int = 30
    max_batch_bytes: int = 100 * 1024 * 1024
    max_batch_pages: int = 200
    max_output_bytes: int = 100 * 1024 * 1024
    max_single_image_pixels: int = 24_000_000
    max_total_image_pixels: int = 100_000_000

    # PDF 时间与空间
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
class PdfInspection:
    page_count: int
    is_encrypted: bool
    is_signed: bool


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


def inspect_pdf_bytes(data: bytes) -> PdfInspection:
    """校验 PDF 魔数、加密标记、电子签章与页数。

    严格不依赖 PyMuPDF；优先用 pypdfium2 精确计页，加密或不可读时回退结构扫描。
    """
    if len(data) < 8 or not data[:1024].lstrip().startswith(b"%PDF-"):
        raise ValueError("unsupported_file")

    is_encrypted = bool(_PDF_ENCRYPT_RE.search(data))
    is_signed = bool(
        _PDF_SIG_TYPE_RE.search(data)
        or (_PDF_BYTERANGE_RE.search(data) and _PDF_SIG_SUBFILTER_RE.search(data))
    )

    page_count = 0
    if pdfium is not None and not is_encrypted:
        try:
            doc = pdfium.PdfDocument(data)
            try:
                page_count = len(doc)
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
