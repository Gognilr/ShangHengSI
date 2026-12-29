"""商衡 SI 匿名工具箱专用识别与文档输出服务（TB2-03-R1）。

在断网（network_mode: none）、只读根、非 root（uid=10004, gid=10004）的独立容器中运行：
- 仅挂载并消费独立内存盘分区 /spool/ocr/{in,work,ready} 的 Manifest v2 任务；
- 心跳文件 /spool/ocr/ocr-worker.alive（支持 --check 健康检查与 --smoke 离线自检）；
- 启动时核对 deploy/models.yaml 登记的 RapidOCR 模型 SHA-256，断网运行；
- 严格遵守 Manifest v2 budget（remaining_seconds / max_output_bytes / max_temp_bytes），不重置预算；
- 检测到 in/{job_id}.cancel 立即停止处理、清理 work/{job_id} 并原子写出 ready/{job_id}.cancelled，
  绝不写入 result.json，亦不自行删除 in/{job_id}.cancel（由 API 确认清理后统一删除）；
- 仅接受白名单操作码：ocr_text / searchable_pdf / to_docx / to_xlsx / text_batch；
- 日志仅记录任务短 ID、操作码、页数、耗时与状态码，绝不记录文件名、正文或识别结果。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import stat
import sys
import time
from pathlib import Path
from typing import Any

# 允许直接作为脚本运行（`python /srv/toolbox-recognition/worker.py`）或作为包导入
if __package__ in (None, ""):
    _THIS_DIR = Path(__file__).resolve().parent
    if str(_THIS_DIR.parent) not in sys.path:
        sys.path.insert(0, str(_THIS_DIR.parent))
    from recognition.parsing_bridge import load_parsing, verify_ocr_models  # type: ignore
    from recognition.pipeline import (  # type: ignore
        RecognitionCancelledError,
        RecognitionInputError,
        RecognitionTimeoutError,
        execute_operation,
    )
    from recognition.searchable_pdf import resolve_cjk_font_path  # type: ignore
else:
    from .parsing_bridge import load_parsing, verify_ocr_models
    from .pipeline import (
        RecognitionCancelledError,
        RecognitionInputError,
        RecognitionTimeoutError,
        execute_operation,
    )
    from .searchable_pdf import resolve_cjk_font_path


SPOOL_ROOT = Path(os.environ.get("TOOLBOX_SPOOL_DIR", "/spool"))
OCR_ZONE = Path(os.environ.get("TOOLBOX_OCR_SPOOL_DIR", str(SPOOL_ROOT / "ocr")))

POLL_SECONDS = 0.25
DEFAULT_TIMEOUT_SECONDS = 180
DEFAULT_MAX_OUTPUT_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_PAGES = int(os.environ.get("TB_OCR_MAX_PAGES", "30"))
ALIVE_FILENAME = "ocr-worker.alive"
ALIVE_MAX_AGE = 30.0
STALE_SECONDS = 300

ALLOWED_OPERATIONS = frozenset({
    "ocr_text",
    "searchable_pdf",
    "to_docx",
    "to_xlsx",
    "text_batch",
})

_JOB_ID_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_stop = False


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} toolbox-ocr {msg}", flush=True)


def ensure_dirs(zone: Path) -> None:
    zone.mkdir(parents=True, exist_ok=True)
    for name in ("in", "work", "ready"):
        d = zone / name
        d.mkdir(exist_ok=True)
        try:
            if stat.S_IMODE(d.stat().st_mode) != 0o2770:
                d.chmod(0o2770)
        except OSError:
            pass


def heartbeat(zone: Path) -> None:
    alive = zone / ALIVE_FILENAME
    try:
        alive.touch(mode=0o660)
        os.utime(alive, None)
    except OSError:
        alive.touch()


def check_health(zone: Path) -> int:
    try:
        age = time.time() - (zone / ALIVE_FILENAME).stat().st_mtime
    except OSError:
        return 1
    return 0 if age <= ALIVE_MAX_AGE else 1


def _remove(path: Path) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.exists():
            shutil.rmtree(path, ignore_errors=True)
    except FileNotFoundError:
        pass


def _is_cancelled(zone: Path, job_id: str) -> bool:
    return (zone / "in" / f"{job_id}.cancel").exists()


def _dir_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for root, _dirs, files in os.walk(path):
        for fn in files:
            try:
                total += (Path(root) / fn).stat(follow_symlinks=False).st_size
            except OSError:
                pass
    return total


def _publish_cancelled(zone: Path, job_id: str) -> None:
    """原子写出 ready/{job_id}.cancelled 停止确认标记，不写 result.json，不删 in/{job_id}.cancel。"""
    ready_dir = zone / "ready"
    ready_dir.mkdir(parents=True, exist_ok=True)
    tmp_ack = ready_dir / f"{job_id}.cancelled.tmp"
    final_ack = ready_dir / f"{job_id}.cancelled"
    _remove(tmp_ack)
    tmp_ack.write_text("cancelled", encoding="utf-8")
    try:
        os.chmod(tmp_ack, 0o660)
    except OSError:
        pass
    tmp_ack.rename(final_ack)


def _publish_result(
    zone: Path,
    job_id: str,
    payload: dict[str, Any],
    output_bytes: bytes | None = None,
    output_filename: str | None = None,
) -> None:
    tmp_dir = zone / "ready" / f"{job_id}.tmp"
    final_dir = zone / "ready" / job_id
    _remove(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(tmp_dir, 0o2770)
    except OSError:
        pass

    if output_bytes is not None and output_filename:
        out_path = tmp_dir / output_filename
        out_path.write_bytes(output_bytes)
        try:
            os.chmod(out_path, 0o660)
        except OSError:
            pass

    meta_path = tmp_dir / "result.json"
    meta_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(meta_path, 0o660)
    except OSError:
        pass

    if final_dir.exists():
        _remove(final_dir)
    tmp_dir.rename(final_dir)


def _fail_payload(
    code: str,
    message: str,
    *,
    file_index: int | None = None,
    page_number: int | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 2,
        "ok": False,
        "error_code": code,
        "error_message": message,
        "file_index": file_index,
        "page_number": page_number,
    }


def process_job_dir(zone: Path, job_dir: Path) -> None:
    job_id = job_dir.name
    if not _JOB_ID_RE.match(job_id):
        _remove(job_dir)
        return

    work_dir = zone / "work" / job_id
    _remove(work_dir)
    try:
        job_dir.rename(work_dir)
    except OSError:
        return

    started = time.monotonic()
    op = "unknown"
    cancelled_ack = False
    try:
        if _is_cancelled(zone, job_id):
            cancelled_ack = True
            log(f"job={job_id[:8]} cancelled_before_start")
            return

        manifest_path = work_dir / "job.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        op = str(manifest.get("operation", ""))
        if op not in ALLOWED_OPERATIONS:
            _publish_result(zone, job_id, _fail_payload("unsupported_operation", "不支持的识别操作类型。"))
            return

        params = manifest.get("params") or {}
        if not isinstance(params, dict):
            _publish_result(zone, job_id, _fail_payload("invalid_params", "操作参数格式不正确。"))
            return

        budget = manifest.get("budget") or {}
        raw_rem = budget.get("remaining_seconds", DEFAULT_TIMEOUT_SECONDS)
        rem_sec = max(1, min(int(raw_rem), DEFAULT_TIMEOUT_SECONDS))
        max_out = max(1, int(budget.get("max_output_bytes", DEFAULT_MAX_OUTPUT_BYTES)))
        raw_max_temp = budget.get("max_temp_bytes")
        max_temp = max(1, int(raw_max_temp)) if raw_max_temp is not None else None
        deadline_mono = time.monotonic() + rem_sec

        if max_temp is not None and _dir_bytes(work_dir) > max_temp:
            _publish_result(
                zone,
                job_id,
                _fail_payload("spool_full", "临时处理空间预算不足，已停止并清理。"),
            )
            return

        manifest_files = manifest.get("files") or []
        if not isinstance(manifest_files, list) or not manifest_files:
            _publish_result(zone, job_id, _fail_payload("unsupported_file", "任务缺少输入文件。"))
            return

        loaded_files: list[tuple[str, bytes]] = []
        for entry in manifest_files:
            fname = str(entry.get("filename", ""))
            if not fname or "/" in fname or "\\" in fname or fname in (".", ".."):
                _publish_result(zone, job_id, _fail_payload("unsupported_file", "输入文件清单异常。"))
                return
            fpath = work_dir / fname
            if not fpath.is_file():
                _publish_result(zone, job_id, _fail_payload("unsupported_file", "输入文件缺失。"))
                return
            loaded_files.append((fpath.suffix.lower(), fpath.read_bytes()))

        # 单 PDF 操作限制在 DEFAULT_MAX_PAGES；批量提取在关闭 OCR 时允许更多页
        page_cap = DEFAULT_MAX_PAGES
        if op == "text_batch" and not bool(params.get("enable_ocr", True)):
            page_cap = 200

        out = execute_operation(
            op,
            loaded_files,
            params,
            max_pages=page_cap,
            check_cancel=lambda: _is_cancelled(zone, job_id),
            deadline_mono=deadline_mono,
        )

        if _is_cancelled(zone, job_id):
            cancelled_ack = True
            log(f"job={job_id[:8]} op={op} cancelled_after_exec")
            return

        if len(out.content) > max_out:
            _publish_result(
                zone,
                job_id,
                _fail_payload("output_size_exceeded", "输出文件超过大小上限，已放弃并清理。"),
            )
            return

        if max_temp is not None and (_dir_bytes(work_dir) + len(out.content)) > max_temp:
            _publish_result(
                zone,
                job_id,
                _fail_payload("spool_full", "临时处理空间预算不足，已停止并清理。"),
            )
            return

        payload = {
            "schema_version": 2,
            "ok": True,
            "output_filename": out.filename,
            "output_mime": out.mime,
            "output_extension": out.extension,
            "output_bytes": len(out.content),
            "page_count": out.page_count,
            "item_count": out.item_count,
            "warnings": out.warnings,
        }
        _publish_result(zone, job_id, payload, output_bytes=out.content, output_filename=out.filename)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        log(f"job={job_id[:8]} op={op} ok pages={out.page_count} bytes={len(out.content)} ms={elapsed_ms}")

    except RecognitionCancelledError:
        cancelled_ack = True
        log(f"job={job_id[:8]} op={op} cancelled")
    except RecognitionTimeoutError:
        if _is_cancelled(zone, job_id):
            cancelled_ack = True
            log(f"job={job_id[:8]} op={op} cancelled_on_timeout")
        else:
            _publish_result(zone, job_id, _fail_payload("process_timeout", "识别处理超时，请减少页数后重试。"))
            log(f"job={job_id[:8]} op={op} timeout")
    except RecognitionInputError as exc:
        if _is_cancelled(zone, job_id):
            cancelled_ack = True
            log(f"job={job_id[:8]} op={op} cancelled_on_input_err")
        else:
            _publish_result(
                zone,
                job_id,
                _fail_payload(exc.code, exc.message, file_index=exc.file_index, page_number=exc.page_number),
            )
            log(f"job={job_id[:8]} op={op} input_err={exc.code}")
    except Exception as exc:  # noqa: BLE001 —— 不把底层异常原文透传给调用方或日志
        if _is_cancelled(zone, job_id):
            cancelled_ack = True
            log(f"job={job_id[:8]} op={op} cancelled_on_err")
        else:
            _publish_result(
                zone,
                job_id,
                _fail_payload("ocr_processing_failed", "识别处理失败，请检查文件后重试。"),
            )
            log(f"job={job_id[:8]} op={op} err={type(exc).__name__}")
    finally:
        _remove(work_dir)
        # 严禁自行删除 in/{job_id}.cancel；若因取消停止，先清理 work 再原子写 ready/{job_id}.cancelled
        if cancelled_ack:
            _publish_cancelled(zone, job_id)


def _sweep_stale(zone: Path) -> None:
    now = time.time()
    for sub in ("work",):
        base = zone / sub
        if not base.exists():
            continue
        for entry in base.iterdir():
            try:
                if now - entry.stat().st_mtime > STALE_SECONDS:
                    _remove(entry)
            except OSError:
                pass


def run_smoke() -> int:
    """断网冒烟自检：校验 RapidOCR 三个模型 SHA-256、中文字体可用性与引擎离线初始化。"""
    from PIL import Image, ImageDraw, ImageFont

    report = verify_ocr_models()
    font_path = resolve_cjk_font_path()
    img = Image.new("RGB", (400, 100), "white")
    draw = ImageDraw.Draw(img)
    draw.text((20, 30), "商衡工具箱测试 0012", fill="black", font=ImageFont.truetype(str(font_path), 28))
    p = load_parsing()
    lines = p.ocr.recognize(img)
    text = "".join(ln.text for ln in lines)
    log(f"smoke models={len(report)} font={font_path.name} recognized_lines={len(lines)}")
    return 0 if ("0012" in text or len(lines) >= 1) else 1


def _handle_signal(_sig, _frame) -> None:
    global _stop
    _stop = True


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if "--check" in args:
        return check_health(OCR_ZONE)
    if "--smoke" in args:
        return run_smoke()

    os.umask(0o007)
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    # 启动前强制校验 RapidOCR 三个模型 SHA-256 与离线中文字体
    verify_ocr_models()
    resolve_cjk_font_path()

    ensure_dirs(OCR_ZONE)
    heartbeat(OCR_ZONE)
    log(f"started zone={OCR_ZONE} max_pages={DEFAULT_MAX_PAGES}")

    last_sweep = time.monotonic()
    while not _stop:
        heartbeat(OCR_ZONE)
        in_dir = OCR_ZONE / "in"
        try:
            entries = sorted(in_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            entries = []

        for entry in entries:
            if _stop:
                break
            if entry.name.endswith(".tmp") or entry.name.endswith(".cancel"):
                continue
            if entry.is_dir():
                process_job_dir(OCR_ZONE, entry)
                heartbeat(OCR_ZONE)

        if time.monotonic() - last_sweep >= 60.0:
            _sweep_stale(OCR_ZONE)
            last_sweep = time.monotonic()

        time.sleep(POLL_SECONDS)

    log("stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
