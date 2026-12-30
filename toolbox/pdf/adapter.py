"""断网 PDF 容器内适配器：通过共享内存盘 /spool 接单，回环调用 Stirling-PDF v0.46.2 REST。

安全边界：
1. 仅使用 Python 标准库，运行在 network_mode=none 容器内，只访问 127.0.0.1:8080。
2. 仅允许第一批 22 项白名单操作与白名单表单参数，拒绝任意路径、URL 或字段透传。
3. 口令绝不从磁盘文件读取，仅在需要时通过 /spool/ipc/secret.sock 凭一次性 nonce
   在内存中取出，用完立即清除引用。
4. 流式接收响应并实时核对 100 MiB 输出上限与取消标记，写完后原子交接至 ready/{job_id}/。
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import resource
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlparse

MM_TO_PT = 72.0 / 25.4
A4_SHORT_PT = 595.28
A4_LONG_PT = 841.89

SPOOL_DIR = Path(os.environ.get("TOOLBOX_SPOOL_DIR", "/spool"))
STIRLING_BASE_URL = os.environ.get("STIRLING_BASE_URL", "http://127.0.0.1:8080")
POLL_SECONDS = 0.2
ALIVE_FILENAME = "pdf-adapter.alive"
ALIVE_MAX_AGE = 30.0
MAX_OUTPUT_BYTES = int(os.environ.get("TB_MAX_OUTPUT_BYTES", str(100 * 1024 * 1024)))
REQUEST_TIMEOUT_SECONDS = int(os.environ.get("TB_PROCESS_TIMEOUT_SECONDS", "180"))
MANIFEST_SCHEMA_VERSION = 2

JOB_ID_RE = re.compile(r"\A[0-9a-f]{32}\Z")
PAGE_SPEC_RE = re.compile(r"\A(?:all|[0-9,\-\s]{1,200})\Z", re.IGNORECASE)

# 严格对应任务书核对的 Stirling-PDF v0.46.2 接口表（统一前缀 /api/v1/，共 22 项第一批白名单）
STIRLING_ENDPOINTS: dict[str, str] = {
    # 原 12 项
    "merge": "/api/v1/general/merge-pdfs",
    "rearrange": "/api/v1/general/rearrange-pages",
    "remove_pages": "/api/v1/general/remove-pages",
    "rotate": "/api/v1/general/rotate-pdf",
    "split_pages": "/api/v1/general/split-pages",
    "split_by_count": "/api/v1/general/split-by-size-or-count",
    "compress": "/api/v1/misc/compress-pdf",
    "watermark": "/api/v1/security/add-watermark",
    "add_password": "/api/v1/security/add-password",
    "remove_password": "/api/v1/security/remove-password",
    "pdf_to_img": "/api/v1/convert/pdf/img",
    "img_to_pdf": "/api/v1/convert/img/pdf",
    # 第一批新增 10 项
    "page_numbers": "/api/v1/misc/add-page-numbers",
    "n_up": "/api/v1/general/multi-page-layout",
    "normalize_size": "/api/v1/general/scale-pages",
    "crop": "/api/v1/general/crop",
    "remove_blank": "/api/v1/general/remove-pages",
    "extract_images": "/api/v1/misc/extract-images",
    "overlay": "/api/v1/general/overlay-pdfs",
    "metadata": "/api/v1/misc/update-metadata",
    "flatten": "/api/v1/misc/flatten",
    "pdf_text": "/api/v1/convert/pdf/text",
}

_POSITION_NAME_TO_CODE = {
    "top_left": 1,
    "top_center": 2,
    "top_right": 3,
    "middle_left": 4,
    "middle_center": 5,
    "middle_right": 6,
    "bottom_left": 7,
    "bottom_center": 8,
    "bottom_right": 9,
}

_STOP = False


def _log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"{ts} toolbox-pdf {msg}", flush=True)


def _assert_loopback(base_url: str) -> tuple[str, int]:
    """强制校验上游地址只能是本机回环地址，防止配置误指向外部网络。"""
    parsed = urlparse(base_url)
    host = parsed.hostname or ""
    if parsed.scheme != "http" or host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("Stirling-PDF 地址仅允许本机回环 HTTP")
    port = parsed.port or 8080
    return host, port


def _safe_remove(path: Path) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def fetch_job_secrets(socket_path: Path, job_id: str, nonce: str) -> dict[str, str] | None:
    """通过 Unix Domain Socket 从 API 进程内存中一次性取走口令。"""
    if not hasattr(socket, "AF_UNIX") or not socket_path.exists():
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(3.0)
            sock.connect(str(socket_path))
            req = json.dumps({"job_id": job_id, "nonce": nonce}).encode("utf-8")
            sock.sendall(req)
            raw = sock.recv(8192)
            resp = json.loads(raw.decode("utf-8"))
            if resp.get("ok") and isinstance(resp.get("secrets"), dict):
                return {str(k): str(v) for k, v in resp["secrets"].items()}
    except Exception:
        return None
    return None


def _encode_multipart(
    fields: list[tuple[str, str]],
    files: list[tuple[str, str, str, bytes]],
) -> tuple[str, list[bytes]]:
    """构造标准 multipart/form-data 请求体（仅用标准库）。"""
    boundary = f"----ToolboxBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        chunks.append(value.encode("utf-8"))
        chunks.append(b"\r\n")
    for field_name, filename, content_type, data in files:
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode("utf-8")
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("ascii"))
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    # HTTPConnection 接受可迭代的字节块，不再额外拼出一份完整上传副本。
    return f"multipart/form-data; boundary={boundary}", chunks


def _guess_mime(filename: str) -> str:
    low = filename.lower()
    if low.endswith(".pdf"):
        return "application/pdf"
    if low.endswith(".png"):
        return "image/png"
    if low.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    return "application/octet-stream"


def build_stirling_request(
    operation: str,
    params: dict[str, Any],
    input_files: list[Path],
    secrets_payload: dict[str, str] | None = None,
) -> tuple[str, list[tuple[str, str]], list[tuple[str, str, str, bytes]]]:
    """按白名单构造 Stirling-PDF v0.46.2 REST 路径、表单字段和上传文件。"""
    endpoint = STIRLING_ENDPOINTS.get(operation)
    if endpoint is None:
        raise ValueError("unsupported_operation")
    if not input_files:
        raise ValueError("invalid_params")

    fields: list[tuple[str, str]] = []
    files_part: list[tuple[str, str, str, bytes]] = []

    if operation == "merge":
        fields.append(("sortType", "orderProvided"))
        fields.append(("removeCertSign", "false"))
        for p in input_files:
            files_part.append(("fileInput", p.name, "application/pdf", p.read_bytes()))

    elif operation == "rearrange":
        page_numbers = str(params.get("page_numbers", "")).strip()
        if not page_numbers or not PAGE_SPEC_RE.match(page_numbers):
            raise ValueError("invalid_params")
        fields.append(("pageNumbers", page_numbers))
        fields.append(("customMode", "CUSTOM"))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation in ("remove_pages", "remove_blank"):
        page_numbers = str(params.get("page_numbers", "")).strip()
        if not page_numbers or page_numbers.lower() == "all" or not PAGE_SPEC_RE.match(page_numbers):
            raise ValueError("invalid_params")
        fields.append(("pageNumbers", page_numbers))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "rotate":
        angle = params.get("angle")
        if angle not in (90, 180, 270, -90, -180, -270):
            raise ValueError("invalid_params")
        fields.append(("angle", str(angle)))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "split_pages":
        page_numbers = str(params.get("page_numbers", "")).strip()
        if not page_numbers or not PAGE_SPEC_RE.match(page_numbers):
            raise ValueError("invalid_params")
        fields.append(("pageNumbers", page_numbers))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "split_by_count":
        try:
            count = int(params.get("pages_per_file", 0))
        except (TypeError, ValueError):
            raise ValueError("invalid_params")
        if count < 1 or count > 200:
            raise ValueError("invalid_params")
        fields.append(("splitType", "1"))
        fields.append(("splitValue", str(count)))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "compress":
        try:
            level = int(params.get("optimize_level", 2))
        except (TypeError, ValueError):
            raise ValueError("invalid_params")
        level = max(1, min(9, level))
        fields.append(("optimizeLevel", str(level)))
        fields.append(("expectedOutputSize", ""))
        fields.append(("linearize", "false"))
        fields.append(("normalize", "false"))
        fields.append(("grayscale", "false"))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "watermark":
        wm_type = str(params.get("watermark_type", "text")).lower()
        if wm_type not in ("text", "image"):
            raise ValueError("invalid_params")
        fields.append(("watermarkType", wm_type))
        fields.append(("rotation", str(int(params.get("rotation", 45)))))
        opacity = float(params.get("opacity", 0.35))
        opacity = max(0.05, min(1.0, opacity))
        fields.append(("opacity", f"{opacity:.2f}"))
        fields.append(("widthSpacer", str(max(10, min(500, int(params.get("width_spacer", 60)))))))
        fields.append(("heightSpacer", str(max(10, min(500, int(params.get("height_spacer", 60)))))))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

        if wm_type == "text":
            text = str(params.get("watermark_text", "")).strip()
            if not text or len(text) > 120:
                raise ValueError("invalid_params")
            fields.append(("watermarkText", text))
            fields.append(("fontSize", str(max(8, min(120, int(params.get("font_size", 28)))))))
            color = str(params.get("color", "#666666")).strip()
            if not re.match(r"\A#[0-9a-fA-F]{6}\Z", color):
                color = "#666666"
            fields.append(("customColor", color))
            fields.append(("alphabet", "chinese"))
            fields.append(("convertPDFToImage", "false"))
        else:
            if len(input_files) < 2:
                raise ValueError("invalid_params")
            img_path = input_files[1]
            files_part.append(("watermarkImage", img_path.name, _guess_mime(img_path.name), img_path.read_bytes()))
            # 0.46.2 的 addImageWatermark 也用 fontSize 作图高（点），按源图比例计算宽度。
            fields.append(("fontSize", str(max(8, min(120, int(params.get("font_size", 28)))))))
            fields.append(("convertPDFToImage", "false"))

    elif operation == "add_password":
        pwd = (secrets_payload or {}).get("password", "")
        if not pwd:
            raise ValueError("password_required")
        owner_pwd = (secrets_payload or {}).get("owner_password", "")
        fields.append(("password", pwd))
        if owner_pwd:
            fields.append(("ownerPassword", owner_pwd))
        fields.append(("keyLength", "256"))
        # Stirling-PDF v0.46.2 使用否定式权限参数名
        fields.append(("preventPrinting", "false" if params.get("can_print", True) else "true"))
        fields.append(("preventExtractContent", "false" if params.get("can_copy", False) else "true"))
        fields.append(("preventModify", "false" if params.get("can_modify", False) else "true"))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "remove_password":
        pwd = (secrets_payload or {}).get("password", "")
        if not pwd:
            raise ValueError("password_required")
        fields.append(("password", pwd))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "pdf_to_img":
        img_fmt = str(params.get("image_format", "png")).lower()
        if img_fmt not in ("png", "jpeg", "jpg"):
            raise ValueError("invalid_params")
        if img_fmt == "jpg":
            img_fmt = "jpeg"
        dpi = max(72, min(300, int(params.get("dpi", 150))))
        fields.append(("imageFormat", img_fmt))
        fields.append(("singleOrMultiple", "multiple"))
        fields.append(("colorType", "color"))
        fields.append(("dpi", str(dpi)))
        fields.append(("pageNumbers", "all"))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "img_to_pdf":
        fit = str(params.get("fit_option", "maintainAspectRatio"))
        if fit not in ("fitDocumentToImage", "fillPage", "maintainAspectRatio"):
            fit = "maintainAspectRatio"
        fields.append(("fitOption", fit))
        fields.append(("colorType", "color"))
        fields.append(("autoRotate", "false"))
        for p in input_files:
            files_part.append(("fileInput", p.name, _guess_mime(p.name), p.read_bytes()))

    # --- 第一批新增 10 项 PDF 办公操作 ---
    elif operation == "page_numbers":
        pos_raw = params.get("position", "bottom_center")
        if isinstance(pos_raw, str) and pos_raw.strip().lower() in _POSITION_NAME_TO_CODE:
            pos_code = _POSITION_NAME_TO_CODE[pos_raw.strip().lower()]
        else:
            try:
                pos_code = int(pos_raw)
            except (TypeError, ValueError):
                raise ValueError("invalid_params")
        if pos_code not in range(1, 10):
            raise ValueError("invalid_params")

        try:
            start_num = int(params.get("starting_number", 1))
            font_size = float(params.get("font_size", 12))
        except (TypeError, ValueError):
            raise ValueError("invalid_params")
        if start_num < 1 or start_num > 9999 or font_size < 6 or font_size > 48:
            raise ValueError("invalid_params")

        page_numbers = str(params.get("page_numbers", "all")).strip() or "all"
        if not PAGE_SPEC_RE.match(page_numbers):
            raise ValueError("invalid_params")
        margin = str(params.get("margin", "medium")).strip().lower()
        if margin not in ("small", "medium", "large", "x-large"):
            margin = "medium"
        custom_text = str(params.get("custom_text", "{n}")).strip() or "{n}"
        if len(custom_text) > 40:
            raise ValueError("invalid_params")

        fields.append(("pageNumbers", page_numbers))
        fields.append(("pagesToNumber", page_numbers))
        fields.append(("customMargin", margin))
        fields.append(("position", str(pos_code)))
        fields.append(("startingNumber", str(start_num)))
        fields.append(("fontSize", f"{font_size:g}"))
        fields.append(("fontType", "helvetica"))
        fields.append(("customText", custom_text))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "n_up":
        try:
            pps = int(params.get("pages_per_sheet", 2))
        except (TypeError, ValueError):
            raise ValueError("invalid_params")
        if pps not in (2, 4):
            raise ValueError("invalid_params")
        fields.append(("pagesPerSheet", str(pps)))
        fields.append(("addBorder", "true" if params.get("add_border", False) else "false"))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "normalize_size":
        page_size = str(params.get("page_size", "A4")).strip().upper()
        if page_size != "A4":
            raise ValueError("invalid_params")
        fields.append(("pageSize", page_size))
        fields.append(("scaleFactor", "1.0"))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "crop":
        try:
            x = float(params["x"])
            y = float(params["y"])
            w = float(params["width"])
            h = float(params["height"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("invalid_params")
        if x < 0 or y < 0 or w < 10.0 or h < 10.0:
            raise ValueError("invalid_params")
        fields.append(("x", f"{x:.2f}"))
        fields.append(("y", f"{y:.2f}"))
        fields.append(("width", f"{w:.2f}"))
        fields.append(("height", f"{h:.2f}"))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "extract_images":
        img_fmt = str(params.get("image_format", "png")).strip().lower()
        if img_fmt not in ("png", "jpg", "jpeg"):
            raise ValueError("invalid_params")
        if img_fmt == "jpg":
            img_fmt = "jpeg"
        fields.append(("format", img_fmt))
        fields.append(("allowDuplicates", "true" if params.get("allow_duplicates", False) else "false"))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "overlay":
        if len(input_files) != 2:
            raise ValueError("invalid_params")
        pos = str(params.get("position", "background")).strip().lower()
        if pos not in ("background", "foreground"):
            raise ValueError("invalid_params")
        # Stirling-PDF v0.46.2 OverlayPdfsRequest: 0=Foreground(置于正文上方), 1=Background(置于正文下方)
        fields.append(("overlayPosition", "1" if pos == "background" else "0"))
        fields.append(("overlayMode", "SequentialOverlay"))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))
        files_part.append(("overlayFiles", input_files[1].name, "application/pdf", input_files[1].read_bytes()))

    elif operation == "metadata":
        mode = str(params.get("mode", "clear")).strip().lower()
        if mode not in ("clear", "edit"):
            raise ValueError("invalid_params")
        if mode == "clear":
            fields.append(("deleteAll", "true"))
        else:
            fields.append(("deleteAll", "false"))
            for key in ("title", "author", "subject", "keywords", "creator"):
                val = params.get(key)
                if val is not None:
                    fields.append((key, str(val)[:200]))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "flatten":
        scope = str(params.get("scope", "forms")).strip().lower()
        if scope not in ("forms", "all"):
            raise ValueError("invalid_params")
        fields.append(("flattenOnlyForms", "true" if scope == "forms" else "false"))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    elif operation == "pdf_text":
        fields.append(("outputFormat", "txt"))
        files_part.append(("fileInput", input_files[0].name, "application/pdf", input_files[0].read_bytes()))

    return endpoint, fields, files_part


def _detect_output_type(content_type: str, operation: str, magic: bytes) -> tuple[str, str]:
    ct = (content_type or "").split(";")[0].strip().lower()
    if operation == "pdf_text" or ct == "text/plain":
        return "text/plain; charset=utf-8", ".txt"
    if magic.startswith(b"%PDF-") or ct == "application/pdf":
        return "application/pdf", ".pdf"
    if magic.startswith((b"PK\x03\x04", b"PK\x05\x06")) or ct in (
        "application/zip",
        "application/x-zip-compressed",
    ):
        return "application/zip", ".zip"
    if magic.startswith(b"\x89PNG\r\n\x1a\n") or ct == "image/png":
        return "image/png", ".png"
    if magic.startswith(b"\xff\xd8\xff") or ct in ("image/jpeg", "image/jpg"):
        return "image/jpeg", ".jpg"
    if operation in ("split_pages", "split_by_count", "extract_images"):
        return "application/zip", ".zip"
    return "application/octet-stream", ".bin"


def _write_result_atomic(
    spool_dir: Path,
    job_id: str,
    meta: dict[str, Any],
    output_src: Path | None = None,
    output_filename: str | None = None,
    usage: _Budget | None = None,
) -> None:
    payload = {"schema_version": MANIFEST_SCHEMA_VERSION, "job_id": job_id, **meta}
    encoded = json.dumps(payload, ensure_ascii=False).encode()
    if usage is not None:
        usage.space(len(encoded))
    tmp_ready = spool_dir / "ready" / f"{job_id}.tmp"
    final_ready = spool_dir / "ready" / job_id
    _safe_remove(tmp_ready)
    tmp_ready.mkdir(parents=True, exist_ok=True)
    if output_src is not None and output_filename is not None:
        output_src.rename(tmp_ready / output_filename)
    (tmp_ready / "result.json").write_bytes(encoded)
    if usage is not None:
        usage.remaining()
    _safe_remove(final_ready)
    tmp_ready.rename(final_ready)


def _write_cancel_ack(spool_dir: Path, job_id: str) -> None:
    """执行端确认停止后写出 ready/{job_id}.cancelled，绝不输出半成品结果。"""
    _safe_remove(spool_dir / "ready" / f"{job_id}.tmp")
    _safe_remove(spool_dir / "ready" / job_id)
    ack_tmp = spool_dir / "ready" / f"{job_id}.cancelled.tmp"
    ack_final = spool_dir / "ready" / f"{job_id}.cancelled"
    try:
        ack_final.parent.mkdir(parents=True, exist_ok=True)
        ack_tmp.write_text("cancelled", encoding="utf-8")
        ack_tmp.rename(ack_final)
    except OSError:
        pass


def _qpdf_available() -> bool:
    return shutil.which("qpdf") is not None


class _Budget:
    """同机各容器共用单调时钟。临时额度包含本步输入，已删除的副本才可复用。"""

    def __init__(self, work: Path, deadline: float, max_temp: int, max_output: int) -> None:
        self.work = work
        self.deadline = deadline
        self.max_temp = max_temp
        self.max_output = max_output
        self.cancel = work.parent.parent / "in" / f"{work.name}.cancel"
        self.peak = 0
        self.render = 0
        self.jvm = os.environ.get("TOOLBOX_JVM_TMP")

    def remaining(self) -> float:
        if self.cancel.is_file():
            raise InterruptedError
        seconds = self.deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError
        return seconds

    def space(self, extra: int = 0) -> int:
        self.remaining()
        used = extra + self.render
        for base in (self.work, self.jvm):
            if not base:
                continue
            for root, _, files in os.walk(base):
                for name in files:
                    try:
                        used += os.lstat(os.path.join(root, name)).st_size
                    except FileNotFoundError:
                        continue  # JVM 已回收的临时文件
        if used > self.max_temp:
            raise BufferError("spool_full")
        self.peak = max(self.peak, used)
        return self.max_temp - used

    @contextmanager
    def watch(self) -> Iterator[None]:
        """阻塞的回环读写和 qpdf 也不能因多次短读而延长截止点。"""
        if threading.current_thread() is not threading.main_thread():
            yield
            return

        def check(_sig: int, _frame: Any) -> None:
            try:
                self.space()
            except (TimeoutError, InterruptedError, BufferError):
                signal.setitimer(signal.ITIMER_REAL, 0)
                raise

        previous = signal.signal(signal.SIGALRM, check)
        try:
            signal.setitimer(signal.ITIMER_REAL, min(0.1, self.remaining()), 0.1)
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    def qpdf(self, args: list[str], target: Path, *, output: bool = False, probe: bool = False) -> None:
        free = self.space()
        limit = min(free, self.max_output) if output else free
        if limit <= 0:
            raise BufferError("spool_full")

        def limit_file() -> None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

        # qpdf 直接写目标文件，JSON 探查也走受限文件，不能先收无限 stdout。
        with self.watch(), (target if probe else Path(os.devnull)).open("wb") as stdout:
            result = subprocess.run(
                ["qpdf", *args], stdout=stdout, stderr=subprocess.DEVNULL, timeout=self.remaining(),
                preexec_fn=limit_file, check=False,
            )
        self.space()
        if result.returncode not in (0, 3) or not target.is_file():
            if result.returncode == -signal.SIGXFSZ or (target.exists() and target.stat().st_size >= limit):
                raise BufferError("output_size_exceeded" if limit < free else "spool_full")
            raise RuntimeError("qpdf_failed")

    def inspect(self, src: Path, unpacked: Path) -> dict[str, Any]:
        self.qpdf(["--object-streams=disable", str(src), str(unpacked)], unpacked)
        probe = unpacked.with_suffix(".json")
        try:
            self.qpdf(["--json=2", str(unpacked)], probe, probe=True)
            self.space(probe.stat().st_size)
            return json.loads(probe.read_bytes())
        finally:
            _safe_remove(probe)

    def update(self, unpacked: Path, patch: Path, output: Path, updates: dict[str, Any]) -> None:
        content = json.dumps({"qpdf": [{"jsonversion": 2}, updates]}).encode()
        self.space(len(content))
        patch.write_bytes(content)
        del content
        self.qpdf([str(unpacked), f"--update-from-json={patch}", str(output)], output, output=True)


def _resolve_qpdf_ref(objs: dict[str, Any], ref: str) -> dict[str, Any]:
    entry = objs.get(f"obj:{ref}")
    if isinstance(entry, dict) and isinstance(entry.get("value"), dict):
        return entry["value"]
    return {}


def _resolve_inherited_page_attr(objs: dict[str, Any], page_ref: str, key: str) -> Any:
    seen: set[str] = set()
    cur = page_ref
    while cur and cur not in seen:
        seen.add(cur)
        d = _resolve_qpdf_ref(objs, cur)
        if key in d and d[key] is not None:
            return d[key]
        parent = d.get("/Parent")
        cur = parent if isinstance(parent, str) else ""
    return None


def _normalize_box(raw_box: Any) -> tuple[float, float, float, float]:
    if not isinstance(raw_box, list) or len(raw_box) != 4:
        return (0.0, 0.0, A4_SHORT_PT, A4_LONG_PT)
    vals = [float(v) for v in raw_box]
    x0, x1 = (vals[0], vals[2]) if vals[0] <= vals[2] else (vals[2], vals[0])
    y0, y1 = (vals[1], vals[3]) if vals[1] <= vals[3] else (vals[3], vals[1])
    if x1 - x0 <= 0.1 or y1 - y0 <= 0.1:
        return (0.0, 0.0, A4_SHORT_PT, A4_LONG_PT)
    return (x0, y0, x1, y1)


def normalize_pdf_a4_qpdf(
    input_pdf: Path,
    output_pdf: Path,
    orientation: str = "auto",
    *, budget: _Budget,
) -> None:
    """用 qpdf --json=2 + --update-from-json 逐页无损统一 A4 尺寸（支持 auto/portrait/landscape 及旋转页）。"""
    orient = (orientation or "auto").strip().lower()
    if orient not in ("auto", "portrait", "landscape"):
        raise ValueError("invalid_params")

    # 先展开 PDF 1.5+ 对象流与规范化 xref，确保 --json=2 与 --update-from-json 对象号严格一一对应
    unpacked_pdf = output_pdf.with_suffix(".qpdf-unpacked.pdf")
    update_json_path = output_pdf.with_suffix(".qpdf-update.json")
    try:
        doc = budget.inspect(input_pdf, unpacked_pdf)
        pages = doc.get("pages") or []
        qpdf_arr = doc.get("qpdf") or []
        if not pages or len(qpdf_arr) < 2 or not isinstance(qpdf_arr[1], dict):
            raise RuntimeError("qpdf_invalid_json")
        objs: dict[str, Any] = qpdf_arr[1]

        updates: dict[str, Any] = {}
        qpdf_header = qpdf_arr[0] if isinstance(qpdf_arr[0], dict) else {}
        next_obj_id = int(qpdf_header.get("maxobjectid") or len(objs))

        for page_meta in pages:
            budget.remaining()
            page_ref = str(page_meta.get("object", ""))
            page_dict = dict(_resolve_qpdf_ref(objs, page_ref))
            if not page_dict:
                continue

            raw_crop = _resolve_inherited_page_attr(objs, page_ref, "/CropBox")
            raw_media = _resolve_inherited_page_attr(objs, page_ref, "/MediaBox")
            x0, y0, x1, y1 = _normalize_box(raw_crop or raw_media)
            bw = x1 - x0
            bh = y1 - y0

            raw_rot = _resolve_inherited_page_attr(objs, page_ref, "/Rotate")
            rot = int(raw_rot or 0) % 360
            if rot not in (0, 90, 180, 270):
                rot = 0

            vis_w, vis_h = (bh, bw) if rot in (90, 270) else (bw, bh)
            if orient == "landscape":
                target_w, target_h = A4_LONG_PT, A4_SHORT_PT
            elif orient == "portrait":
                target_w, target_h = A4_SHORT_PT, A4_LONG_PT
            else:
                target_w, target_h = (
                    (A4_LONG_PT, A4_SHORT_PT) if vis_w > vis_h else (A4_SHORT_PT, A4_LONG_PT)
                )

            scale = min(target_w / vis_w, target_h / vis_h)
            dx = (target_w - vis_w * scale) / 2.0
            dy = (target_h - vis_h * scale) / 2.0

            if rot == 0:
                a, b, c, d, e, f = scale, 0.0, 0.0, scale, dx - x0 * scale, dy - y0 * scale
            elif rot == 90:
                a, b, c, d, e, f = 0.0, -scale, scale, 0.0, dx - y0 * scale, dy + x1 * scale
            elif rot == 180:
                a, b, c, d, e, f = -scale, 0.0, 0.0, -scale, dx + x1 * scale, dy + y1 * scale
            else:  # 270
                a, b, c, d, e, f = 0.0, scale, -scale, 0.0, dx + y1 * scale, dy - x0 * scale

            # 包装原内容流：先应用目标仿射变换并按原可见框裁剪，确保不溢出且标准化 /Rotate=0
            prefix_bytes = (
                f"q\n{a:.6f} {b:.6f} {c:.6f} {d:.6f} {e:.6f} {f:.6f} cm\n"
                f"{x0:.4f} {y0:.4f} {bw:.4f} {bh:.4f} re W n\n"
            ).encode("ascii")
            suffix_bytes = b"\nQ\n"

            next_obj_id += 1
            prefix_ref = f"{next_obj_id} 0 R"
            updates[f"obj:{prefix_ref}"] = {
                "stream": {
                    "dict": {},
                    "data": base64.b64encode(prefix_bytes).decode("ascii"),
                }
            }
            next_obj_id += 1
            suffix_ref = f"{next_obj_id} 0 R"
            updates[f"obj:{suffix_ref}"] = {
                "stream": {
                    "dict": {},
                    "data": base64.b64encode(suffix_bytes).decode("ascii"),
                }
            }

            orig_contents = page_dict.get("/Contents")
            if isinstance(orig_contents, list):
                new_contents = [prefix_ref, *orig_contents, suffix_ref]
            elif isinstance(orig_contents, str):
                new_contents = [prefix_ref, orig_contents, suffix_ref]
            else:
                new_contents = [prefix_ref, suffix_ref]

            box_out = [0, 0, round(target_w, 2), round(target_h, 2)]
            page_dict["/MediaBox"] = box_out
            page_dict["/CropBox"] = box_out
            page_dict["/Rotate"] = 0
            for stale_key in ("/TrimBox", "/BleedBox", "/ArtBox"):
                page_dict.pop(stale_key, None)
            page_dict["/Contents"] = new_contents
            updates[f"obj:{page_ref}"] = {"value": page_dict}

        budget.update(unpacked_pdf, update_json_path, output_pdf, updates)
    finally:
        _safe_remove(update_json_path)
        _safe_remove(unpacked_pdf)


def crop_pdf_qpdf(
    input_pdf: Path,
    output_pdf: Path,
    params: dict[str, Any],
    *, budget: _Budget,
) -> None:
    """用 qpdf --json=2 + --update-from-json 按可见四边毫米或归一化框逐页裁剪（支持横竖混排与旋转页）。"""
    unpacked_pdf = output_pdf.with_suffix(".qpdf-unpacked.pdf")
    update_json_path = output_pdf.with_suffix(".qpdf-crop.json")
    try:
        doc = budget.inspect(input_pdf, unpacked_pdf)
        pages = doc.get("pages") or []
        qpdf_arr = doc.get("qpdf") or []
        if not pages or len(qpdf_arr) < 2 or not isinstance(qpdf_arr[1], dict):
            raise RuntimeError("qpdf_invalid_json")
        objs: dict[str, Any] = qpdf_arr[1]

        crop_mode = str(params.get("crop_mode", "")).strip().lower()
        box = params.get("box")
        if not crop_mode:
            crop_mode = "box" if isinstance(box, dict) else "margins_mm"

        updates: dict[str, Any] = {}
        for page_meta in pages:
            budget.remaining()
            page_ref = str(page_meta.get("object", ""))
            page_dict = dict(_resolve_qpdf_ref(objs, page_ref))
            if not page_dict:
                continue

            raw_crop = _resolve_inherited_page_attr(objs, page_ref, "/CropBox")
            raw_media = _resolve_inherited_page_attr(objs, page_ref, "/MediaBox")
            x0, y0, x1, y1 = _normalize_box(raw_crop or raw_media)
            bw = x1 - x0
            bh = y1 - y0
            raw_rot = _resolve_inherited_page_attr(objs, page_ref, "/Rotate")
            rot = int(raw_rot or 0) % 360
            if rot not in (0, 90, 180, 270):
                rot = 0
            vis_w, vis_h = (bh, bw) if rot in (90, 270) else (bw, bh)

            if crop_mode == "box" and isinstance(box, dict):
                bx = float(box["x"])
                by = float(box["y"])
                bw_n = float(box["width"])
                bh_n = float(box["height"])
                left_pt = bx * vis_w
                right_pt = max(0.0, (1.0 - bx - bw_n) * vis_w)
                top_pt = by * vis_h
                bottom_pt = max(0.0, (1.0 - by - bh_n) * vis_h)
            else:
                default_mm = float(params.get("margin_mm", 10.0))
                top_pt = float(params.get("top_mm", default_mm)) * MM_TO_PT
                right_pt = float(params.get("right_mm", default_mm)) * MM_TO_PT
                bottom_pt = float(params.get("bottom_mm", default_mm)) * MM_TO_PT
                left_pt = float(params.get("left_mm", default_mm)) * MM_TO_PT

            if vis_w - left_pt - right_pt < 10.0 or vis_h - top_pt - bottom_pt < 10.0:
                raise ValueError("invalid_crop_area")

            # 将可见四边 (left_pt, right_pt, top_pt, bottom_pt) 精确映射到物理坐标系
            if rot == 0:
                nx0, ny0, nx1, ny1 = x0 + left_pt, y0 + bottom_pt, x1 - right_pt, y1 - top_pt
            elif rot == 90:
                nx0, ny0, nx1, ny1 = x0 + top_pt, y0 + left_pt, x1 - bottom_pt, y1 - right_pt
            elif rot == 180:
                nx0, ny0, nx1, ny1 = x0 + right_pt, y0 + top_pt, x1 - left_pt, y1 - bottom_pt
            else:  # 270
                nx0, ny0, nx1, ny1 = x0 + bottom_pt, y0 + right_pt, x1 - top_pt, y1 - left_pt

            page_dict["/CropBox"] = [round(nx0, 2), round(ny0, 2), round(nx1, 2), round(ny1, 2)]
            updates[f"obj:{page_ref}"] = {"value": page_dict}

        budget.update(unpacked_pdf, update_json_path, output_pdf, updates)
    finally:
        _safe_remove(update_json_path)
        _safe_remove(unpacked_pdf)


def check_stirling_up(base_url: str = STIRLING_BASE_URL) -> bool:
    """探测回环地址 Stirling-PDF 服务是否就绪（metrics.enabled=false 时 /api/v1/info/* 返回 403）。"""
    try:
        host, port = _assert_loopback(base_url)
    except ValueError:
        return False
    conn = http.client.HTTPConnection(host, port, timeout=3)
    try:
        conn.request("GET", "/")
        resp = conn.getresponse()
        resp.read(256)
        return resp.status == 200
    except OSError:
        return False
    finally:
        conn.close()


def _stop_pending_stirling(budget: _Budget) -> None:
    """未收到响应时仅关闭回环连接不能证明 Java 已停止处理。

    与入口脚本协作，只终止本容器的专属 JVM，等进程退出才允许适配器回执。
    入口脚本随即退出，由原有容器策略重启这对进程。
    """
    pid = os.environ.get("TOOLBOX_JVM_PID")
    if not pid:
        return
    _safe_remove(budget.work.parent.parent / ALIVE_FILENAME)
    try:
        fd = os.pidfd_open(int(pid))
    except ProcessLookupError:
        return
    try:
        signal.pidfd_send_signal(fd, signal.SIGKILL)
        select.select([fd], [], [])
    finally:
        os.close(fd)
    if budget.jvm:
        _safe_remove(Path(budget.jvm))


def _call_stirling_to_file(
    *,
    base_url: str,
    endpoint: str,
    fields: list[tuple[str, str]],
    files_part: list[tuple[str, str, str, bytes]],
    dest_path: Path,
    cancel_marker: Path,
    max_output_bytes: int,
    timeout_seconds: float,
    budget: _Budget,
) -> tuple[bool, int, str, bytes, str]:
    """向本机回环 Stirling-PDF 发起单次 POST 并流式落盘到 dest_path。

    返回: (ok, status_or_bytes, content_type_or_err_code, magic, err_body)
    """
    content_type, body = _encode_multipart(fields, files_part)
    host, port = _assert_loopback(base_url)
    body_size = sum(map(len, body))
    # 原件、Python 文件块以及接收端的 multipart 副本同时存在。
    budget.space(body_size + sum(len(data) for _, _, _, data in files_part))
    conn = http.client.HTTPConnection(host, port, timeout=min(timeout_seconds, budget.remaining()))
    response_started = False
    try:
        conn.request(
            "POST",
            endpoint,
            body=body,
            headers={"Content-Type": content_type, "Content-Length": str(body_size)},
        )
        body.clear()
        files_part.clear()
        if conn.sock is not None:
            conn.sock.settimeout(budget.remaining())
        resp = conn.getresponse()
        response_started = True
        if resp.status != 200:
            err_body = resp.read(2048).decode("utf-8", errors="ignore").lower()
            return False, resp.status, "http_error", b"", err_body

        total_out = 0
        magic = b""
        with dest_path.open("wb", buffering=0) as fh:
            while True:
                if cancel_marker.exists():
                    _safe_remove(dest_path)
                    return False, 0, "cancelled", b"", ""
                budget.remaining()
                chunk = resp.read1(256 * 1024)
                if not chunk:
                    break
                if not magic:
                    magic = chunk[:16]
                total_out += len(chunk)
                if total_out > max_output_bytes:
                    _safe_remove(dest_path)
                    return False, total_out, "output_size_exceeded", b"", ""
                budget.space(len(chunk))
                fh.write(chunk)
        budget.space()
        return True, total_out, resp.getheader("Content-Type", ""), magic, ""
    except (TimeoutError, InterruptedError, BufferError):
        if not response_started:
            _stop_pending_stirling(budget)
        raise
    finally:
        conn.close()


def _validate_extracted_images_zip(zip_path: Path, max_uncompressed_bytes: int) -> tuple[bool, int, str, str]:
    """校验提取图片 ZIP 非空且总解压字节不超限，防止空包或解压炸弹。"""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = [info for info in zf.infolist() if not info.is_dir()]
            if not infos:
                return (
                    False,
                    0,
                    "no_images_found",
                    "该 PDF 中未检测到内嵌图片；如需将整页转为图片，请使用“PDF 转图片”。",
                )
            total_uncompressed = sum(max(0, info.file_size) for info in infos)
            if total_uncompressed > max_uncompressed_bytes:
                return (
                    False,
                    len(infos),
                    "output_size_exceeded",
                    "提取出的图片总大小超过限制，已放弃并清理。",
                )
            return True, len(infos), "", ""
    except zipfile.BadZipFile:
        return False, 0, "processing_failed", "提取图片压缩包损坏，请重试。"


def process_job_dir(
    spool_dir: Path,
    job_id: str,
    base_url: str = STIRLING_BASE_URL,
    secret_fetcher: Callable[[Path, str, str], dict[str, str] | None] = fetch_job_secrets,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
    timeout_seconds: int = REQUEST_TIMEOUT_SECONDS,
) -> None:
    """处理单个来自 /spool/in/{job_id} 的任务并原子写入 /spool/ready/{job_id}。"""
    in_dir = spool_dir / "in" / job_id
    work_dir = spool_dir / "work" / job_id
    cancel_marker = spool_dir / "in" / f"{job_id}.cancel"
    started = time.monotonic()

    _safe_remove(work_dir)
    try:
        in_dir.rename(work_dir)
    except OSError as exc:
        _log(f"job_claim_error job={job_id[:8]} err={type(exc).__name__} errno={exc.errno}")
        return

    secrets_payload: dict[str, str] | None = None
    op = "unknown"
    usage: _Budget | None = None
    try:
        # 必须先原子领取，避免与 API 的原子撤回交错写出迟到回执。
        if cancel_marker.exists():
            _write_cancel_ack(spool_dir, job_id)
            return
        manifest = json.loads((work_dir / "job.json").read_text(encoding="utf-8"))
        op = str(manifest.get("operation", ""))
        params = manifest.get("params") or {}
        files_meta = manifest.get("files") or []
        budget = manifest.get("budget") or {}
        eff_max_out = min(max_output_bytes, int(budget.get("max_output_bytes", max_output_bytes)))
        deadline = started + min(timeout_seconds, float(budget.get("remaining_seconds", timeout_seconds)))
        usage = _Budget(
            work_dir, min(deadline, float(budget.get("deadline_monotonic", deadline))),
            int(budget.get("max_temp_bytes", 352 * 1024 * 1024)), eff_max_out,
        )
        usage.space()
        if eff_max_out <= 0:
            raise BufferError("output_size_exceeded")

        def request(operation: str, options: dict[str, Any], paths: list[Path],
                    passwords: dict[str, str] | None = None):
            usage.space(sum(p.stat().st_size for p in paths))
            return build_stirling_request(operation, options, paths, passwords)

        def post(**kwargs: Any):
            usage.render = int(params.get("_render_bytes", 0))
            try:
                with usage.watch():
                    return _call_stirling_to_file(
                        **kwargs, timeout_seconds=usage.remaining(), budget=usage,
                    )
            finally:
                usage.render = 0

        input_paths: list[Path] = []
        for item in files_meta:
            fname = str(item.get("filename", ""))
            if not fname or "/" in fname or "\\" in fname:
                raise ValueError("invalid_params")
            p = work_dir / fname
            if not p.is_file():
                raise ValueError("invalid_params")
            input_paths.append(p)

        if manifest.get("has_secret"):
            nonce = str(manifest.get("secret_nonce") or "")
            with usage.watch():
                secrets_payload = secret_fetcher(spool_dir / "ipc" / "secret.sock", job_id, nonce)
            usage.remaining()
            if not secrets_payload:
                _write_result_atomic(
                    spool_dir,
                    job_id,
                    {"ok": False, "error_code": "secret_expired", "error_message": "口令已过期或失效，请重新提交。"},
                )
                return

        # 特殊预定义二步操作 1：pdf_text 指定非全页范围时，先通过 rearrange-pages 筛出目标页
        active_inputs = input_paths
        if op == "pdf_text":
            page_spec = str(params.get("page_numbers", "all")).strip() or "all"
            if page_spec.lower() != "all":
                pre_ep, pre_fields, pre_files = request(
                    "rearrange", {"page_numbers": page_spec}, input_paths
                )
                subset_path = work_dir / "subset.pdf"
                ok_pre, _, pre_tag, _, _ = post(
                    base_url=base_url,
                    endpoint=pre_ep,
                    fields=pre_fields,
                    files_part=pre_files,
                    dest_path=subset_path,
                    cancel_marker=cancel_marker,
                    max_output_bytes=eff_max_out,
                )
                if not ok_pre:
                    if pre_tag == "cancelled":
                        _write_cancel_ack(spool_dir, job_id)
                        return
                    code = "output_size_exceeded" if pre_tag == "output_size_exceeded" else "processing_failed"
                    msg = (
                        "输出结果超过 100 MiB 上限，已放弃并清理。"
                        if code == "output_size_exceeded"
                        else "按范围提取页面失败，请检查页码范围后重试。"
                    )
                    _write_result_atomic(spool_dir, job_id, {"ok": False, "error_code": code, "error_message": msg})
                    return
                _safe_remove(input_paths[0])
                active_inputs = [subset_path]

        out_tmp = work_dir / "output.bin"
        used_local_qpdf = False

        # 本地无损 qpdf 精确路径：统一 A4 尺寸（支持 auto/portrait/landscape 与旋转页）与逐页可见坐标裁剪
        if op == "normalize_size" and _qpdf_available():
            if cancel_marker.exists():
                _write_cancel_ack(spool_dir, job_id)
                return
            normalize_pdf_a4_qpdf(
                input_paths[0],
                out_tmp,
                orientation=str(params.get("orientation", "auto")),
                budget=usage,
            )
            if cancel_marker.exists():
                _safe_remove(out_tmp)
                _write_cancel_ack(spool_dir, job_id)
                return
            total_out = out_tmp.stat().st_size
            if total_out > eff_max_out:
                _safe_remove(out_tmp)
                _write_result_atomic(
                    spool_dir,
                    job_id,
                    {
                        "ok": False,
                        "error_code": "output_size_exceeded",
                        "error_message": "输出结果超过 100 MiB 上限，已放弃并清理。",
                    },
                )
                return
            resp_ct = "application/pdf"
            with out_tmp.open("rb") as out:
                magic = out.read(16)
            used_local_qpdf = True

        elif op == "crop" and _qpdf_available() and (
            "crop_mode" in params
            or "top_mm" in params
            or "margin_mm" in params
            or isinstance(params.get("box"), dict)
        ):
            if cancel_marker.exists():
                _write_cancel_ack(spool_dir, job_id)
                return
            crop_pdf_qpdf(
                input_paths[0],
                out_tmp,
                params,
                budget=usage,
            )
            if cancel_marker.exists():
                _safe_remove(out_tmp)
                _write_cancel_ack(spool_dir, job_id)
                return
            total_out = out_tmp.stat().st_size
            if total_out > eff_max_out:
                _safe_remove(out_tmp)
                _write_result_atomic(
                    spool_dir,
                    job_id,
                    {
                        "ok": False,
                        "error_code": "output_size_exceeded",
                        "error_message": "输出结果超过 100 MiB 上限，已放弃并清理。",
                    },
                )
                return
            resp_ct = "application/pdf"
            with out_tmp.open("rb") as out:
                magic = out.read(16)
            used_local_qpdf = True

        if not used_local_qpdf:
            endpoint, fields, files_part = request(op, params, active_inputs, secrets_payload)
            # 立即释放内存中的口令引用
            secrets_payload = None

            ok_main, size_or_status, resp_ct, magic, err_body = post(
                base_url=base_url,
                endpoint=endpoint,
                fields=fields,
                files_part=files_part,
                dest_path=out_tmp,
                cancel_marker=cancel_marker,
                max_output_bytes=eff_max_out,
            )
            fields.clear()
            files_part.clear()

            if not ok_main:
                if resp_ct == "cancelled":
                    _write_cancel_ack(spool_dir, job_id)
                    return
                if resp_ct == "output_size_exceeded":
                    _write_result_atomic(
                        spool_dir,
                        job_id,
                        {
                            "ok": False,
                            "error_code": "output_size_exceeded",
                            "error_message": "输出结果超过 100 MiB 上限，已放弃并清理。",
                        },
                    )
                    return
                if op == "remove_password" and (
                    size_or_status in (400, 401, 403, 422, 500)
                    and any(k in err_body for k in ("password", "decrypt", "invalid", "incorrect"))
                ):
                    _write_result_atomic(
                        spool_dir,
                        job_id,
                        {
                            "ok": False,
                            "error_code": "wrong_password",
                            "error_message": "PDF 口令不正确，已停止解密，请核对后重试。",
                        },
                    )
                else:
                    _write_result_atomic(
                        spool_dir,
                        job_id,
                        {
                            "ok": False,
                            "error_code": "processing_failed",
                            "error_message": "PDF 处理失败，请检查文件是否损坏或受保护后重试。",
                        },
                    )
                return

            total_out = size_or_status
            for source in active_inputs:
                _safe_remove(source)

        # 特殊预定义二步操作 2：merge 选择“统一 A4”时，接通同一 normalize_size 标准化步骤
        if op == "merge" and str(params.get("page_size", "keep")).lower() == "a4":
            if cancel_marker.exists():
                _safe_remove(out_tmp)
                _write_cancel_ack(spool_dir, job_id)
                return
            merged_tmp = work_dir / "merged_step1.pdf"
            out_tmp.rename(merged_tmp)
            usage.remaining()
            if _qpdf_available():
                normalize_pdf_a4_qpdf(
                    merged_tmp,
                    out_tmp,
                    orientation=str(params.get("orientation", "auto")),
                    budget=usage,
                )
                _safe_remove(merged_tmp)
                if cancel_marker.exists():
                    _safe_remove(out_tmp)
                    _write_cancel_ack(spool_dir, job_id)
                    return
                total_out = out_tmp.stat().st_size
                if total_out > eff_max_out:
                    _safe_remove(out_tmp)
                    _write_result_atomic(
                        spool_dir,
                        job_id,
                        {
                            "ok": False,
                            "error_code": "output_size_exceeded",
                            "error_message": "输出结果超过 100 MiB 上限，已放弃并清理。",
                        },
                    )
                    return
                resp_ct = "application/pdf"
                with out_tmp.open("rb") as out:
                    magic = out.read(16)
            else:
                norm_ep, norm_fields, norm_files = request(
                    "normalize_size",
                    {"page_size": "A4", "orientation": params.get("orientation", "auto")},
                    [merged_tmp],
                )
                ok_norm, norm_size, norm_ct, norm_magic, _ = post(
                    base_url=base_url,
                    endpoint=norm_ep,
                    fields=norm_fields,
                    files_part=norm_files,
                    dest_path=out_tmp,
                    cancel_marker=cancel_marker,
                    max_output_bytes=eff_max_out,
                )
                _safe_remove(merged_tmp)
                if not ok_norm:
                    if norm_ct == "cancelled":
                        _write_cancel_ack(spool_dir, job_id)
                        return
                    code = "output_size_exceeded" if norm_ct == "output_size_exceeded" else "processing_failed"
                    msg = (
                        "输出结果超过 100 MiB 上限，已放弃并清理。"
                        if code == "output_size_exceeded"
                        else "合并后统一 A4 尺寸失败，请重试。"
                    )
                    _write_result_atomic(spool_dir, job_id, {"ok": False, "error_code": code, "error_message": msg})
                    return
                total_out, resp_ct, magic = norm_size, norm_ct, norm_magic

        usage.space()
        if total_out == 0:
            if op == "pdf_text":
                _write_result_atomic(
                    spool_dir,
                    job_id,
                    {
                        "ok": False,
                        "error_code": "no_text_layer",
                        "error_message": "所选页面未检测到可提取的文字层，扫描件请使用“扫描件转文字”。",
                    },
                )
            else:
                _write_result_atomic(
                    spool_dir,
                    job_id,
                    {"ok": False, "error_code": "processing_failed", "error_message": "处理未生成有效输出。"},
                )
            return

        item_count: int | None = None
        if op == "extract_images":
            ok_zip, item_count, z_code, z_msg = _validate_extracted_images_zip(out_tmp, eff_max_out)
            if not ok_zip:
                _safe_remove(out_tmp)
                _write_result_atomic(spool_dir, job_id, {"ok": False, "error_code": z_code, "error_message": z_msg})
                return

        if op == "pdf_text":
            usage.space(total_out)
            txt_content = out_tmp.read_text(encoding="utf-8", errors="replace").strip()
            if not txt_content:
                _safe_remove(out_tmp)
                _write_result_atomic(
                    spool_dir,
                    job_id,
                    {
                        "ok": False,
                        "error_code": "no_text_layer",
                        "error_message": "所选页面未检测到可提取的文字层，扫描件请使用“扫描件转文字”。",
                    },
                )
                return

        if cancel_marker.exists():
            _safe_remove(out_tmp)
            _write_cancel_ack(spool_dir, job_id)
            return

        usage.remaining()
        out_mime, out_ext = _detect_output_type(resp_ct, op, magic)
        out_filename = f"result{out_ext}"
        _write_result_atomic(
            spool_dir,
            job_id,
            {
                "ok": True,
                "output_filename": out_filename,
                "output_mime": out_mime,
                "output_extension": out_ext,
                "output_bytes": total_out,
                "page_count": None,
                "item_count": item_count,
                "warnings": [],
            },
            usage=usage,
            output_src=out_tmp,
            output_filename=out_filename,
        )
        _log(
            f"job_done job={job_id[:8]} op={op} ok=true out_bytes={total_out} "
            f"duration_ms={int((time.monotonic() - started) * 1000)}"
        )
    except InterruptedError:
        _write_cancel_ack(spool_dir, job_id)
    except (TimeoutError, subprocess.TimeoutExpired, BufferError) as exc:
        if cancel_marker.exists():
            _write_cancel_ack(spool_dir, job_id)
            return
        code = str(exc) if isinstance(exc, BufferError) else "process_timeout"
        msg = {
            "spool_full": "临时处理空间不足，请减少文件或页数后重试。",
            "output_size_exceeded": "输出大小超过限制，请分批处理。",
            "process_timeout": "处理时间已耗尽，请分批重试。",
        }
        _safe_remove(work_dir)
        _write_result_atomic(spool_dir, job_id, {"ok": False, "error_code": code, "error_message": msg[code]})
    except ValueError as exc:
        code = str(exc)
        msg_map = {
            "unsupported_operation": "不支持的 PDF 操作。",
            "password_required": "缺少必需的口令。",
            "invalid_params": "操作参数无效，请检查后重试。",
            "invalid_crop_area": "裁剪后剩余可视区域过小，请调小裁剪边距。",
        }
        _write_result_atomic(
            spool_dir,
            job_id,
            {"ok": False, "error_code": code, "error_message": msg_map.get(code, "参数校验失败。")},
        )
    except Exception as exc:
        _log(f"job_error job={job_id[:8]} op={op} err={type(exc).__name__}")
        _write_result_atomic(
            spool_dir,
            job_id,
            {"ok": False, "error_code": "processing_failed", "error_message": "PDF 处理异常，请重试。"},
        )
    finally:
        secrets_payload = None
        if usage is not None:
            _log(f"budget temp_bytes={usage.max_temp} peak_bytes={usage.peak} remaining_ms={max(0, int((usage.deadline - time.monotonic()) * 1000))}")
        # 无论成功还是失败，立即删除工作目录与输入残留
        _safe_remove(work_dir)
        _safe_remove(in_dir)


def _pick_next_job(spool_dir: Path) -> str | None:
    in_root = spool_dir / "in"
    if not in_root.is_dir():
        return None
    candidates: list[tuple[float, str]] = []
    for entry in os.scandir(in_root):
        if not JOB_ID_RE.match(entry.name):
            continue
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode):
            candidates.append((st.st_mtime, entry.name))
    return min(candidates)[1] if candidates else None


def _heartbeat(spool_dir: Path) -> None:
    alive = spool_dir / ALIVE_FILENAME
    alive.touch(mode=0o660)


def check_health(spool_dir: Path) -> int:
    try:
        age = time.time() - (spool_dir / ALIVE_FILENAME).stat().st_mtime
    except OSError:
        return 1
    return 0 if age <= ALIVE_MAX_AGE else 1


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--check":
        return check_health(SPOOL_DIR)

    # 与 toolbox-api (10001:10001) 共享 /spool，确保组可读写执行
    os.umask(0o007)

    def _on_signal(_signum: int, _frame: Any) -> None:
        global _STOP
        _STOP = True

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    for sub in ("in", "work", "ready", "ipc"):
        (SPOOL_DIR / sub).mkdir(parents=True, exist_ok=True)

    _log("adapter_started")
    while not _STOP:
        if check_stirling_up(STIRLING_BASE_URL):
            _heartbeat(SPOOL_DIR)
            job_id = _pick_next_job(SPOOL_DIR)
            if job_id is not None:
                process_job_dir(SPOOL_DIR, job_id, base_url=STIRLING_BASE_URL)
                continue
        time.sleep(POLL_SECONDS)

    _log("adapter_stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
