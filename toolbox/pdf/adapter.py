"""断网 PDF 容器内适配器：通过共享内存盘 /spool 接单，回环调用 Stirling-PDF v0.46.2 REST。

安全边界：
1. 仅使用 Python 标准库，运行在 network_mode=none 容器内，只访问 127.0.0.1:8080。
2. 仅允许 12 个白名单操作与白名单表单参数，拒绝任意路径、URL 或字段透传。
3. 口令绝不从磁盘文件读取，仅在需要时通过 /spool/ipc/secret.sock 凭一次性 nonce
   在内存中取出，用完立即清除引用。
4. 流式接收响应并实时核对 100 MiB 输出上限与取消标记，写完后原子交接至 ready/{job_id}/。
"""
from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import signal
import socket
import stat
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

SPOOL_DIR = Path(os.environ.get("TOOLBOX_SPOOL_DIR", "/spool"))
STIRLING_BASE_URL = os.environ.get("STIRLING_BASE_URL", "http://127.0.0.1:8080")
POLL_SECONDS = 0.2
ALIVE_FILENAME = "pdf-adapter.alive"
ALIVE_MAX_AGE = 30.0
MAX_OUTPUT_BYTES = int(os.environ.get("TB_MAX_OUTPUT_BYTES", str(100 * 1024 * 1024)))
REQUEST_TIMEOUT_SECONDS = int(os.environ.get("TB_PROCESS_TIMEOUT_SECONDS", "180"))

JOB_ID_RE = re.compile(r"\A[0-9a-f]{32}\Z")
PAGE_SPEC_RE = re.compile(r"\A[0-9,\-\s]{1,200}\Z")

# 严格对应任务书核对的 Stirling-PDF v0.46.2 接口表（统一前缀 /api/v1/）
STIRLING_ENDPOINTS: dict[str, str] = {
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
) -> tuple[str, bytes]:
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
    return f"multipart/form-data; boundary={boundary}", b"".join(chunks)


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

    elif operation == "remove_pages":
        page_numbers = str(params.get("page_numbers", "")).strip()
        if not page_numbers or not PAGE_SPEC_RE.match(page_numbers):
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
        fit = str(params.get("fit_option", "fitDocumentToImage"))
        if fit not in ("fitDocumentToImage", "fillPage", "maintainAspectRatio"):
            fit = "fitDocumentToImage"
        fields.append(("fitOption", fit))
        fields.append(("colorType", "color"))
        fields.append(("autoRotate", "false"))
        for p in input_files:
            files_part.append(("fileInput", p.name, _guess_mime(p.name), p.read_bytes()))

    return endpoint, fields, files_part


def _detect_output_type(content_type: str, operation: str, magic: bytes) -> tuple[str, str]:
    ct = (content_type or "").split(";")[0].strip().lower()
    if magic.startswith(b"%PDF-") or ct == "application/pdf":
        return "application/pdf", ".pdf"
    if magic.startswith(b"PK\x03\x04") or ct in ("application/zip", "application/x-zip-compressed"):
        return "application/zip", ".zip"
    if magic.startswith(b"\x89PNG\r\n\x1a\n") or ct == "image/png":
        return "image/png", ".png"
    if magic.startswith(b"\xff\xd8\xff") or ct in ("image/jpeg", "image/jpg"):
        return "image/jpeg", ".jpg"
    if operation in ("split_pages", "split_by_count"):
        return "application/zip", ".zip"
    return "application/octet-stream", ".bin"


def _write_result_atomic(
    spool_dir: Path,
    job_id: str,
    meta: dict[str, Any],
    output_src: Path | None = None,
    output_filename: str | None = None,
) -> None:
    tmp_ready = spool_dir / "ready" / f"{job_id}.tmp"
    final_ready = spool_dir / "ready" / job_id
    _safe_remove(tmp_ready)
    tmp_ready.mkdir(parents=True, exist_ok=True)
    if output_src is not None and output_filename is not None:
        shutil.move(str(output_src), str(tmp_ready / output_filename))
    (tmp_ready / "result.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    _safe_remove(final_ready)
    tmp_ready.rename(final_ready)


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

    if cancel_marker.exists():
        _safe_remove(in_dir)
        return

    _safe_remove(work_dir)
    try:
        in_dir.rename(work_dir)
    except OSError as exc:
        _log(f"job_claim_error job={job_id[:8]} err={type(exc).__name__} errno={exc.errno}")
        return

    secrets_payload: dict[str, str] | None = None
    op = "unknown"
    try:
        manifest = json.loads((work_dir / "job.json").read_text(encoding="utf-8"))
        op = str(manifest.get("operation", ""))
        params = manifest.get("params") or {}
        files_meta = manifest.get("files") or []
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
            secrets_payload = secret_fetcher(spool_dir / "ipc" / "secret.sock", job_id, nonce)
            if not secrets_payload:
                _write_result_atomic(
                    spool_dir,
                    job_id,
                    {"ok": False, "error_code": "secret_expired", "error_message": "口令已过期或失效，请重新提交。"},
                )
                return

        endpoint, fields, files_part = build_stirling_request(op, params, input_paths, secrets_payload)
        content_type, body = _encode_multipart(fields, files_part)
        # 立即释放内存中的口令引用
        secrets_payload = None
        fields.clear()

        host, port = _assert_loopback(base_url)
        conn = http.client.HTTPConnection(host, port, timeout=timeout_seconds)
        try:
            conn.request(
                "POST",
                endpoint,
                body=body,
                headers={"Content-Type": content_type, "Content-Length": str(len(body))},
            )
            resp = conn.getresponse()

            if resp.status != 200:
                err_body = resp.read(2048).decode("utf-8", errors="ignore").lower()
                if op == "remove_password" and (
                    resp.status in (400, 401, 403, 422, 500)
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

            out_tmp = work_dir / "output.bin"
            total_out = 0
            magic = b""
            with out_tmp.open("wb") as fh:
                while True:
                    if cancel_marker.exists():
                        _safe_remove(out_tmp)
                        return
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    if not magic:
                        magic = chunk[:16]
                    total_out += len(chunk)
                    if total_out > max_output_bytes:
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
                    fh.write(chunk)

            if total_out == 0:
                _write_result_atomic(
                    spool_dir,
                    job_id,
                    {"ok": False, "error_code": "processing_failed", "error_message": "处理未生成有效输出。"},
                )
                return

            out_mime, out_ext = _detect_output_type(resp.getheader("Content-Type", ""), op, magic)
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
                },
                output_src=out_tmp,
                output_filename=out_filename,
            )
            _log(
                f"job_done job={job_id[:8]} op={op} ok=true out_bytes={total_out} "
                f"duration_ms={int((time.monotonic() - started) * 1000)}"
            )
        finally:
            conn.close()
    except ValueError as exc:
        code = str(exc)
        msg_map = {
            "unsupported_operation": "不支持的 PDF 操作。",
            "password_required": "缺少必需的口令。",
            "invalid_params": "操作参数无效，请检查后重试。",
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
