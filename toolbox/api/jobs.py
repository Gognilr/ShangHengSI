"""匿名工具箱统一任务调度、多引擎依赖校验与状态机。

状态流转：
  waiting -> upload_ready -> processing -> ready -> cleaned
  取消后先确认执行端已停，清理完成才释放槽位，终态不得复活。
"""
from __future__ import annotations

import hmac
import inspect
import logging
import math
import re
import secrets
import shutil
import threading
import time
import zipfile
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .cleanup import CleanupManager
from .limits import (
    ALL_OPERATIONS,
    EXCEL_EXTENSIONS,
    IMAGE_EXTENSIONS,
    OFFICE_EXTENSIONS,
    OPERATIONS,
    OUTPUT_MIME_BY_KIND,
    PDF_EXTENSIONS,
    SLIDES_EXTENSIONS,
    WORD_EXTENSIONS,
    OperationSpec,
    PdfInspection,
    RateLimiter,
    ToolboxLimits,
    inspect_image_bytes,
    inspect_pdf_bytes,
    parse_page_numbers_spec,
    size_bucket,
)
from .office_check import OfficeCheckError, inspect_office_bytes, verify_ooxml_output_bytes
from .spool_client import EngineExecutor, ExecutionResult, PdfExecutor, SpoolEngineClient

logger = logging.getLogger("toolbox.jobs")

MM_TO_PT = 72.0 / 25.4


class ToolboxError(Exception):
    """统一业务异常，携带 HTTP 状态码、机器可读错误分类、中文提示与可选定位信息。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        file_index: int | None = None,
        page_number: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.file_index = file_index
        self.page_number = page_number


TERMINAL_STATUSES = frozenset({"failed", "cancelled", "expired", "cleaned"})
ACTIVE_COUNT_STATUSES = frozenset({"waiting", "upload_ready", "processing", "cancelling", "cleanup_failed", "ready"})
STOP_PROBE_RETRY_SECONDS = 5.0

_ENGINE_LABELS = {
    "pdf": "PDF 内网处理",
    "office": "Office 文档转换",
    "ocr": "文字与表格识别",
}
_ENGINE_UNAVAILABLE_CODES = {
    "pdf": "pdf_service_unavailable",
    "office": "office_service_unavailable",
    "ocr": "ocr_service_unavailable",
}
_OFFICE_INPUT_KINDS = frozenset({"doc", "docx", "xls", "xlsx", "ppt", "pptx", "office"})
_OFFICE_PAGE_RANGE_RE = re.compile(r"\A\d+(?:\s*-\s*\d+)?(?:\s*,\s*\d+(?:\s*-\s*\d+)?)*\Z")


@dataclass
class MixedItem:
    index: int
    kind: str  # "pdf" | "image" | "office"
    ext: str
    raw_bytes: bytes | None = None
    pdf_bytes: bytes | None = None
    render_bytes: int = 0


@dataclass
class MixedPipeline:
    """混合文件合并的固定两阶段编排状态（同一次任务内共享时限与配额）。"""

    items: list[MixedItem]
    page_size: str  # "a4" | "keep"
    add_page_numbers: bool
    page_number_params: dict[str, Any]
    orientation: str = "auto"  # "auto" | "portrait" | "landscape"
    total_pages: int = 0
    phase: str = "convert_items"  # "convert_items" | "merge" | "page_numbers" | "done"
    current_item_pos: int | None = None
    current_sub_job_id: str | None = None
    current_sub_engine: str | None = None


@dataclass
class JobRecord:
    job_id: str
    job_token: str
    session_id: str
    client_ip: str
    operation: str
    engine: str
    status: str  # waiting | upload_ready | processing | ready | failed | cancelled | expired | cleaned
    file_count_estimate: int
    total_bytes_estimate: int
    created_mono: float
    created_wall: float
    wait_deadline_mono: float
    max_deadline_mono: float
    upload_deadline_mono: float | None = None
    process_started_mono: float | None = None
    process_deadline_mono: float | None = None
    result_expires_mono: float | None = None
    cancel_requested_mono: float | None = None
    cancel_target_status: str = "cancelled"
    cleanup_confirmed: bool = False
    step_counter: int = 0
    # 固定流水线串行。前一步已核实完成才清除此引用并派发下一步。
    dispatch: tuple[EngineExecutor, str, int] | None = None
    step_max_output: int = 0
    stop_probe: str | None = None
    stop_probe_spare: str | None = None
    stop_probe_retry_mono: float = 0.0

    stage: str = "waiting"
    input_file_count: int = 0
    input_bytes: int = 0
    input_pages: int = 0
    output_path: Path | None = None
    output_mime: str = ""
    output_extension: str = ""
    output_bytes: int = 0
    output_pages: int | None = None
    output_items: int | None = None
    warnings: list[dict[str, Any]] = field(default_factory=list)
    error_code: str = ""
    error_message: str = ""
    error_file_index: int | None = None
    error_page_number: int | None = None
    downloading: bool = False
    pipeline: MixedPipeline | None = None
    sub_job_ids: list[str] = field(default_factory=list)


def _iso_from_wall(wall_ts: float | None) -> str | None:
    if wall_ts is None:
        return None
    return datetime.fromtimestamp(wall_ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


class JobManager:
    """单进程内存调度器：严格控制并发、配额、多引擎依赖、归属隔离与确定性清理。"""

    def __init__(
        self,
        limits: ToolboxLimits,
        cleanup: CleanupManager,
        executor: PdfExecutor,
        mono_clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        executors: dict[str, EngineExecutor] | None = None,
    ) -> None:
        self.limits = limits
        self.cleanup = cleanup
        self.executor = executor
        self._executors: dict[str, EngineExecutor] = dict(executors or {})
        self._executors.setdefault("pdf", executor)
        self._mono = mono_clock
        self._wall = wall_clock
        self._rate = RateLimiter(limits, clock=mono_clock)
        self._lock = threading.RLock()

        self._jobs: dict[str, JobRecord] = {}
        self._active_job_id: str | None = None
        self._waiting_queue: deque[str] = deque()
        self._ready_job_ids: list[str] = []
        self._last_sweep_mono: float = mono_clock()

    def _to_wall(self, mono_ts: float | None) -> float | None:
        if mono_ts is None:
            return None
        return self._wall() + (mono_ts - self._mono())

    def _is_engine_installed(self, engine_name: str) -> bool:
        ex = self._executors.get(engine_name)
        if ex is None:
            return False
        fn = getattr(ex, "is_installed", None)
        return bool(fn()) if callable(fn) else True

    def engine_status(self, engine_name: str) -> dict[str, Any]:
        """查询单个引擎的安装与可用状态。"""
        installed = self._is_engine_installed(engine_name)
        label = _ENGINE_LABELS.get(engine_name, engine_name)
        if self.cleanup.degraded:
            return {
                "installed": installed,
                "available": False,
                "reason": "临时空间清理异常，内网处理已暂停接单，请稍后再试。",
            }
        if not installed:
            return {
                "installed": False,
                "available": False,
                "reason": f"{label}服务尚未安装或未启用。",
            }
        ex = self._executors[engine_name]
        if not ex.is_healthy():
            extra = "，CAD 看图与发票打印仍可在本机使用。" if engine_name == "pdf" else "，请稍后重试。"
            return {
                "installed": True,
                "available": False,
                "reason": f"{label}服务暂不可用{extra}",
            }
        return {"installed": True, "available": True, "reason": None}

    def all_engine_statuses(self) -> dict[str, dict[str, Any]]:
        return {name: self.engine_status(name) for name in ("pdf", "office", "ocr")}

    def pdf_service_status(self) -> tuple[bool, str | None]:
        """兼容 SI-01A 接口：返回 (PDF 服务是否可用, 暂停原因)。"""
        st = self.engine_status("pdf")
        return bool(st["available"]), st["reason"]

    def operation_capability_details(self, spec: OperationSpec) -> dict[str, Any]:
        """生成面向 /capabilities 的完整依赖判定（区分可用、按输入条件可用、暂不可用与未安装）。"""
        if self.cleanup.degraded:
            return {
                "available": False,
                "availability": "unavailable",
                "reason": "临时空间清理异常，内网处理已暂停接单，请稍后再试。",
                "partial_reason": None,
                "available_extensions": [],
                "conditional_engines": [],
            }

        if not spec.implemented:
            return {
                "available": False,
                "availability": "uninstalled",
                "reason": f"{spec.label}能力尚未在当前版本启用。",
                "partial_reason": None,
                "available_extensions": [],
                "conditional_engines": [],
            }

        if spec.engine != "mixed":
            st = self.engine_status(spec.engine)
            if not st["installed"]:
                return {
                    "available": False,
                    "availability": "uninstalled",
                    "reason": st["reason"],
                    "partial_reason": None,
                    "available_extensions": [],
                    "conditional_engines": [],
                }
            if not st["available"]:
                return {
                    "available": False,
                    "availability": "unavailable",
                    "reason": st["reason"],
                    "partial_reason": None,
                    "available_extensions": [],
                    "conditional_engines": [],
                }
            return {
                "available": True,
                "availability": "available",
                "reason": None,
                "partial_reason": None,
                "available_extensions": list(spec.accepted_extensions),
                "conditional_engines": [],
            }

        # mixed_merge：PDF 引擎为必需基础引擎，Office 引擎仅在输入含 Office 文件时按需依赖
        pdf_st = self.engine_status("pdf")
        office_st = self.engine_status("office")
        if not pdf_st["available"]:
            return {
                "available": False,
                "availability": "uninstalled" if not pdf_st["installed"] else "unavailable",
                "reason": pdf_st["reason"],
                "partial_reason": None,
                "available_extensions": [],
                "conditional_engines": [],
            }

        office_cond = {
            "engine": "office",
            "installed": bool(office_st["installed"]),
            "available": bool(office_st["available"]),
            "input_kinds": sorted(_OFFICE_INPUT_KINDS),
            "extensions": list(OFFICE_EXTENSIONS),
            "reason": office_st["reason"],
        }
        if office_st["available"]:
            return {
                "available": True,
                "availability": "available",
                "reason": None,
                "partial_reason": None,
                "available_extensions": list(spec.accepted_extensions),
                "conditional_engines": [office_cond],
            }

        partial_msg = f"{office_st['reason'] or 'Office 文档转换服务暂不可用。'} 当前仅支持 PDF 与图片混合合并。"
        return {
            "available": True,
            "availability": "conditional",
            "reason": None,
            "partial_reason": partial_msg,
            "available_extensions": list(PDF_EXTENSIONS + IMAGE_EXTENSIONS),
            "conditional_engines": [office_cond],
        }

    def operation_availability(
        self,
        spec: OperationSpec,
        input_kinds: list[str] | None = None,
    ) -> tuple[bool, str | None, str]:
        """按操作实际依赖检查可用性，返回 (available, reason, error_code)。"""
        if self.cleanup.degraded:
            return False, "临时空间清理异常，内网处理已暂停接单，请稍后再试。", "pdf_service_unavailable"

        required_engines = self._required_engines_for(spec, input_kinds)
        for eng in required_engines:
            st = self.engine_status(eng)
            if not st["available"]:
                return False, st["reason"], _ENGINE_UNAVAILABLE_CODES.get(eng, "service_unavailable")

        if not spec.implemented:
            eng = required_engines[0] if required_engines else spec.engine
            return (
                False,
                f"{spec.label}能力尚未在当前版本启用。",
                _ENGINE_UNAVAILABLE_CODES.get(eng, "service_unavailable"),
            )
        return True, None, ""

    @staticmethod
    def _required_engines_for(spec: OperationSpec, input_kinds: list[str] | None = None) -> tuple[str, ...]:
        if spec.engine != "mixed":
            return (spec.engine,)
        if input_kinds:
            normalized = {str(k).strip().lower().lstrip(".") for k in input_kinds if str(k).strip()}
            if normalized & _OFFICE_INPUT_KINDS:
                return ("pdf", "office")
            return ("pdf",)
        # 未指定 input_kinds 时按基础依赖判定（PDF+图片混合不依赖 Office；上传实际文件时仍会复核 Office 依赖）
        return ("pdf",)

    def _executor_for(self, engine_name: str) -> EngineExecutor:
        return self._executors.get(engine_name, self.executor)

    def _count_session_jobs(self, session_id: str) -> int:
        return sum(
            1
            for j in self._jobs.values()
            if j.session_id == session_id and j.status in ACTIVE_COUNT_STATUSES
        )

    def _count_ip_jobs(self, client_ip: str) -> int:
        return sum(
            1
            for j in self._jobs.values()
            if j.client_ip == client_ip and j.status in ACTIVE_COUNT_STATUSES
        )

    def _has_ready_slot(self) -> bool:
        return len(self._ready_job_ids) < self.limits.spool_ready_slots

    def _promote_waiting(self) -> None:
        """若执行位与待取位均空闲，则将队首等待任务推进至 upload_ready。"""
        now = self._mono()
        while not self.cleanup.degraded and self._active_job_id is None and self._has_ready_slot() and self._waiting_queue:
            next_id = self._waiting_queue.popleft()
            job = self._jobs.get(next_id)
            if job is None or job.status != "waiting":
                continue
            if now >= job.wait_deadline_mono or now >= job.max_deadline_mono:
                self._terminate_job(job, "expired", "wait_timeout", "排队等候超时，请重新提交。")
                continue
            job.status = "upload_ready"
            job.stage = "upload_ready"
            job.upload_deadline_mono = min(
                now + self.limits.upload_window_seconds,
                job.max_deadline_mono,
            )
            self._active_job_id = job.job_id
            break

    def _poll_step(self, job: JobRecord, step_id: str) -> ExecutionResult | None:
        if job.dispatch is None:
            return None
        executor, jid, step = job.dispatch
        if jid != step_id or step != job.step_counter:
            return None
        result = (executor.poll(jid, step=step) if isinstance(executor, SpoolEngineClient)
                  else executor.poll(jid))
        if result is not None:
            job.dispatch = None
            if self._remaining_process_seconds(job) <= 0:
                self._terminate_job(job, "expired", "process_timeout", "处理超时，已停止。")
                return None
            if result.ok:
                if result.output_path is None or not result.output_path.is_file():
                    return ExecutionResult(ok=False, error_code="corrupted_output", error_message="处理结果缺失。")
                size = result.output_path.stat().st_size
                if size != result.output_bytes or size > job.step_max_output:
                    return ExecutionResult(ok=False, error_code="output_size_exceeded", error_message="结果大小异常或超限。")
                if size > self._remaining_run_bytes(job):
                    return ExecutionResult(ok=False, error_code="spool_full", error_message="结果校验临时空间不足，请分批重试。")
        return result

    def _spool_stopped(self, job: JobRecord, executor: SpoolEngineClient, jid: str, step: int) -> bool:
        """同一串行执行器最多保留两代空探针，任何时刻最多一件待领。"""
        current, spare = job.stop_probe, job.stop_probe_spare
        if current is None:
            if executor.stop_confirmed(jid, step):
                return True
        elif executor.probe_acknowledged(current):
            return True
        elif executor.probe_queued(current):
            # 原步骤或上一探针可能在重发后才应答。只有抢在领取前撤回
            # 新探针才可采信旧回执，否则继续等新探针，避免清理后又写回。
            previous_ack = (executor.probe_acknowledged(spare) if spare
                            else executor.stop_confirmed(jid, step))
            return previous_ack and executor.withdraw_unclaimed(current)

        now = self._mono()
        if (job.cancel_requested_mono is None
                or now - job.cancel_requested_mono <= executor.ALIVE_MAX_AGE
                or now < job.stop_probe_retry_mono or not executor.is_healthy()):
            return False

        # 限频只控制发信。即使目录空、心跳恢复，也要等明确回执才能放槽。
        job.stop_probe_retry_mono = now + STOP_PROBE_RETRY_SECONDS
        if spare is None:
            spare = secrets.token_hex(16)
            # 先登记再写，创建目录失败也能回收已落盘的取消标记。
            job.stop_probe_spare = spare
            job.sub_job_ids.append(spare)
        # 串行执行器结束上一轮后才能领取当前探针。轮换前清除上一轮的
        # 回执及临时件，也覆盖创建请求中途失败时留下的标记。
        elif not self.cleanup.cleanup_job(spare) or self.cleanup.has_any_job_artifacts(spare):
            raise OSError("停止探针清理失败")
        executor.request_stop_probe(spare)
        job.stop_probe, job.stop_probe_spare = spare, current
        return False

    def _stop_step(self, job: JobRecord) -> bool:
        if job.dispatch is None:
            return True
        executor, jid, step = job.dispatch
        if isinstance(executor, SpoolEngineClient):
            if not self._spool_stopped(job, executor, jid, step):
                return False
        else:
            executor.cancel(jid)
            if getattr(executor, "is_job_running", lambda _: False)(jid):
                return False
        job.dispatch = None
        return True

    def _has_cleanup_failed_jobs(self) -> bool:
        return any(j.status == "cleanup_failed" for j in self._jobs.values())

    def _finalize_cleanup(
        self,
        job: JobRecord,
        target_status: str,
        error_code: str = "",
        error_message: str = "",
        *,
        file_index: int | None = None,
        page_number: int | None = None,
    ) -> bool:
        """在确认执行端已停止或无需等待执行端后，执行全区销毁并仅在确认清空后释放槽位。"""
        prev_status = job.status
        if job.dispatch is not None or job.downloading:
            return False
        cleaned = True
        for jid in (job.job_id, *job.sub_job_ids):
            if not self.cleanup.cleanup_job(jid) or self.cleanup.has_any_job_artifacts(jid):
                cleaned = False

        if not cleaned:
            self.cleanup.mark_failed()
            job.status = "cleanup_failed"
            job.stage = "cleanup_failed"
            job.cancel_target_status = target_status
            job.cleanup_confirmed = False
            job.error_code = "cleanup_failed"
            job.error_message = "临时文件清理失败，任务槽位暂未释放，请重试清理。"
            job.output_path = None
            job.pipeline = None
            logger.error(
                "job_cleanup_failed job=%s op=%s prev=%s target=%s",
                job.job_id[:8],
                job.operation,
                prev_status,
                target_status,
            )
            return False

        job.status = target_status
        job.stage = target_status
        job.cleanup_confirmed = True
        job.error_code = error_code
        job.error_message = error_message
        job.error_file_index = file_index
        job.error_page_number = page_number
        job.output_path = None
        job.sub_job_ids.clear()
        job.stop_probe = job.stop_probe_spare = None
        job.pipeline = None

        if self._active_job_id == job.job_id:
            self._active_job_id = None
        if job.job_id in self._waiting_queue:
            try:
                self._waiting_queue.remove(job.job_id)
            except ValueError:
                pass
        if job.job_id in self._ready_job_ids:
            self._ready_job_ids.remove(job.job_id)

        if self.cleanup.degraded and not self._has_cleanup_failed_jobs():
            self.cleanup.try_clear_degraded()

        duration_ms = int((self._mono() - job.created_mono) * 1000)
        logger.info(
            "job_terminated job=%s op=%s prev=%s status=%s size=%s duration_ms=%d cleanup_ok=True",
            job.job_id[:8],
            job.operation,
            prev_status,
            target_status,
            size_bucket(job.input_bytes or job.total_bytes_estimate),
            duration_ms,
        )
        self._promote_waiting()
        return True

    def _try_complete_cancelling(self, job: JobRecord) -> bool:
        """只认本次交接的停止依据。失联、超时、目录消失均不代表执行端退出。"""
        if job.downloading:
            return False
        if job.dispatch and job.status == "cleanup_failed" and self._mono() < job.stop_probe_retry_mono:
            return False  # 探针写入失败，限频期间维持降级和 503。
        try:
            if not self._stop_step(job):
                job.status = job.stage = "cancelling"
                return False
        except OSError:
            self.cleanup.mark_failed()
            job.status = job.stage = "cleanup_failed"
            job.error_code = "cleanup_failed"
            job.error_message = "停止请求未确认，请重试清理。"
            return False
        return self._finalize_cleanup(
            job,
            job.cancel_target_status,
            job.error_code if job.error_code != "cleanup_failed" else "",
            job.error_message if job.error_code != "cleanup_failed" else "",
            file_index=job.error_file_index,
            page_number=job.error_page_number,
        )

    def _terminate_job(
        self,
        job: JobRecord,
        new_status: str,
        error_code: str = "",
        error_message: str = "",
        *,
        file_index: int | None = None,
        page_number: int | None = None,
    ) -> bool:
        if job.status in TERMINAL_STATUSES and job.cleanup_confirmed:
            return True
        if job.status not in ("cancelling", "cleanup_failed"):
            if job.status == "processing" or new_status == "cancelled":
                job.cancel_requested_mono = self._mono()
            job.cancel_target_status = new_status
            job.error_code = error_code
            job.error_message = error_message
            job.error_file_index = file_index
            job.error_page_number = page_number
            job.status = job.stage = "cancelling"
            job.pipeline = None
            job.cleanup_confirmed = False
        return self._try_complete_cancelling(job)

    def _remaining_process_seconds(self, job: JobRecord) -> float:
        deadline = job.process_deadline_mono or job.max_deadline_mono
        return max(0.0, deadline - self._mono())

    def _remaining_run_bytes(self, job: JobRecord | None = None) -> int:
        total_used, _ready_used, run_used = self.cleanup.disk_usage_breakdown(self._ready_job_ids)
        max_usable_total = max(0, self.limits.spool_total_bytes - self.limits.spool_cleanup_reserve_bytes)
        rem_run = self.limits.spool_run_bytes - run_used
        rem_total = max_usable_total - total_used
        # 混排在 API 内存里保留的原件、已转 PDF 也属于在途材料。落入引擎区的是另一份。
        held = 0
        if job and job.pipeline:
            held = sum(len(item.raw_bytes or b"") + len(item.pdf_bytes or b"") for item in job.pipeline.items)
        return max(0, min(rem_run, rem_total) - held)

    def _submit_to_executor(
        self,
        executor: EngineExecutor,
        job: JobRecord,
        dispatch_job_id: str,
        operation: str,
        params: dict[str, Any],
        files: list[tuple[str, bytes]],
        secrets_payload: dict[str, str] | None,
    ) -> None:
        """带累计剩余时间与空间预算检查的统一引擎派发入口。"""
        rem_sec = self._remaining_process_seconds(job)
        if rem_sec <= 0:
            raise ToolboxError(408, "process_timeout", "任务累计处理时间已耗尽，已终止并清理。")

        step_in_bytes = sum(len(b) for _, b in files)
        rem_run_bytes = self._remaining_run_bytes(job)
        if isinstance(executor, SpoolEngineClient):
            # 实际挂载区可能远小于全局余量，给取消信号和回执留出空间。
            rem_run_bytes = min(rem_run_bytes, shutil.disk_usage(executor.zone_dir).free - 64 * 1024)
        step_max_out = min(self.limits.max_output_bytes, rem_run_bytes - step_in_bytes)
        if step_max_out <= 0:
            raise ToolboxError(503, "spool_full", "临时处理空间预算不足，已停止当前步骤并清理。")

        job.step_counter += 1

        sig = inspect.signature(executor.submit)
        kwargs: dict[str, Any] = {}
        if "step" in sig.parameters:
            kwargs["step"] = job.step_counter
        if "remaining_seconds" in sig.parameters:
            kwargs["remaining_seconds"] = self._remaining_process_seconds(job)
        if "deadline_monotonic" in sig.parameters:
            kwargs["deadline_monotonic"] = job.process_deadline_mono
        if "max_output_bytes" in sig.parameters:
            kwargs["max_output_bytes"] = step_max_out
        if "max_temp_bytes" in sig.parameters:
            kwargs["max_temp_bytes"] = rem_run_bytes

        try:
            executor.submit(
                job_id=dispatch_job_id,
                operation=operation,
                params=params,
                files=files,
                secrets_payload=secrets_payload,
                **kwargs,
            )
        except TimeoutError:
            raise ToolboxError(408, "process_timeout", "任务处理时间已耗尽，请分批重试。")
        except BufferError:
            raise ToolboxError(503, "spool_full", "临时处理空间预算不足，请分批重试。")
        except OSError:
            raise ToolboxError(503, "submit_failed", "派发处理任务失败，请重试。")
        job.dispatch = (executor, dispatch_job_id, job.step_counter)
        job.step_max_output = step_max_out

    def create_job(
        self,
        session_id: str,
        client_ip: str,
        operation: str,
        file_count: int,
        total_bytes_estimate: int,
        input_kinds: list[str] | None = None,
    ) -> tuple[JobRecord, str]:
        """预约处理槽位，按操作实际依赖检查引擎健康状态，此时不接收文件内容。"""
        with self._lock:
            self.tick()

            spec = ALL_OPERATIONS.get(operation)
            if spec is None:
                raise ToolboxError(400, "unsupported_operation", "不支持的操作类型。")

            available, reason, err_code = self.operation_availability(spec, input_kinds=input_kinds)
            if not available:
                raise ToolboxError(503, err_code, reason or "所需处理服务暂不可用。")

            max_allowed = min(spec.max_files, self.limits.max_batch_files)
            if file_count < spec.min_files or file_count > max_allowed:
                raise ToolboxError(
                    400,
                    "file_count_exceeded",
                    f"该操作支持 {spec.min_files} 至 {max_allowed} 个文件。",
                )

            if total_bytes_estimate <= 0 or total_bytes_estimate > self.limits.max_batch_bytes:
                raise ToolboxError(
                    413,
                    "batch_size_exceeded",
                    f"单批文件总大小不能超过 {self.limits.max_batch_bytes // (1024 * 1024)} MiB。",
                )

            if not self._rate.check_and_record_request(client_ip):
                raise ToolboxError(429, "rate_limited", "请求过于频繁，请稍后再试。")

            if self._count_session_jobs(session_id) >= self.limits.max_jobs_per_session:
                raise ToolboxError(429, "session_busy", "当前浏览器已有进行中的任务，请完成后再试。")

            if self._count_ip_jobs(client_ip) >= self.limits.max_jobs_per_ip:
                raise ToolboxError(429, "ip_busy", "同一网络出口在途任务已达上限，请稍后再试。")

            # 检查运行区可用空间预算（全局 1 GiB，预留 64 MiB 清理空间）
            if total_bytes_estimate > self._remaining_run_bytes():
                raise ToolboxError(503, "spool_full", "临时处理空间已满，请稍后再试。")

            now_mono = self._mono()
            now_wall = self._wall()
            can_start_now = self._active_job_id is None and self._has_ready_slot()

            if not can_start_now and len(self._waiting_queue) >= self.limits.global_waiting_slots:
                raise ToolboxError(429, "queue_full", "当前排队人数已满，请稍后重试。")

            job_id = secrets.token_hex(16)
            job_token = secrets.token_urlsafe(32)
            max_deadline = now_mono + self.limits.max_job_lifetime_seconds
            init_status = "upload_ready" if can_start_now else "waiting"

            record = JobRecord(
                job_id=job_id,
                job_token=job_token,
                session_id=session_id,
                client_ip=client_ip,
                operation=operation,
                engine=spec.engine if spec.engine != "mixed" else "pdf",
                status=init_status,
                stage=init_status,
                file_count_estimate=file_count,
                total_bytes_estimate=total_bytes_estimate,
                created_mono=now_mono,
                created_wall=now_wall,
                wait_deadline_mono=now_mono + self.limits.max_wait_seconds,
                max_deadline_mono=max_deadline,
                upload_deadline_mono=(
                    min(now_mono + self.limits.upload_window_seconds, max_deadline)
                    if can_start_now
                    else None
                ),
            )
            self._jobs[job_id] = record
            if can_start_now:
                self._active_job_id = job_id
            else:
                self._waiting_queue.append(job_id)

            logger.info(
                "job_created job=%s op=%s status=%s size=%s",
                job_id[:8],
                operation,
                record.status,
                size_bucket(total_bytes_estimate),
            )
            return record, job_token

    def _require_owner(self, job_id: str, session_id: str, job_token: str) -> JobRecord:
        """同时核对匿名会话与随机任务凭据，不匹配一律 404（同 IP 不共享）。"""
        job = self._jobs.get(job_id)
        if job is None:
            raise ToolboxError(404, "job_not_found", "任务不存在或已过期。")
        if not session_id or not job_token:
            raise ToolboxError(404, "job_not_found", "任务不存在或已过期。")
        if not hmac.compare_digest(job.session_id, session_id):
            raise ToolboxError(404, "job_not_found", "任务不存在或已过期。")
        if not hmac.compare_digest(job.job_token, job_token):
            raise ToolboxError(404, "job_not_found", "任务不存在或已过期。")
        return job

    def _validate_and_normalize_params(
        self,
        spec: OperationSpec,
        params: dict[str, Any],
        pdf_infos: list[PdfInspection],
        secrets_payload: dict[str, str] | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """按操作白名单严格校验与规范化参数，并收集非阻塞预检警告。"""
        out = dict(params)
        warnings: list[dict[str, Any]] = []
        first_pdf = pdf_infos[0] if pdf_infos else None

        if spec.uses_password:
            pwd = (secrets_payload or {}).get("password", "")
            if not pwd:
                raise ToolboxError(400, "password_required", "请输入口令后再提交。")
            if len(pwd) > 256:
                raise ToolboxError(400, "invalid_params", "口令长度超出限制。")

        if spec.code == "rotate":
            angle = out.get("angle")
            if angle not in (90, 180, 270, -90, -180, -270):
                raise ToolboxError(400, "invalid_params", "旋转角度必须为 90° 的倍数。")

        elif spec.code == "rearrange":
            spec_str = str(out.get("page_numbers", "")).strip()
            if not spec_str:
                raise ToolboxError(400, "invalid_params", "请输入要提取或重排的页码顺序，如 3,1,2。")
            if first_pdf is not None:
                try:
                    pages = parse_page_numbers_spec(
                        spec_str, first_pdf.page_count, allow_all=False, allow_duplicates=True
                    )
                except ValueError as exc:
                    if str(exc) == "page_out_of_range":
                        raise ToolboxError(
                            400,
                            "invalid_params",
                            f"页码超出文档范围（共 {first_pdf.page_count} 页）。",
                        )
                    raise ToolboxError(400, "invalid_params", "页码格式不正确，请使用如 3,1,2 或 1-3。")
                # 严格保留用户手填顺序，绝不擅自排序
                out["page_numbers"] = ",".join(str(p) for p in pages)
            else:
                out["page_numbers"] = spec_str

        elif spec.code == "merge":
            page_size = str(out.get("page_size", "keep")).strip().lower()
            if page_size not in ("keep", "a4"):
                raise ToolboxError(400, "invalid_params", "合并纸张选项仅支持保留原尺寸（keep）或统一 A4（a4）。")
            orientation = str(out.get("orientation", "auto")).strip().lower()
            if orientation not in ("auto", "portrait", "landscape"):
                raise ToolboxError(400, "invalid_params", "页面方向仅支持跟随原页、纵向或横向。")
            out["page_size"] = page_size
            out["orientation"] = orientation

        elif spec.code in ("remove_pages", "remove_blank"):
            raw_pages = out.get("page_numbers")
            confirmed = out.get("confirmed_pages")
            if raw_pages is None and isinstance(confirmed, list):
                if not all(isinstance(p, int) and not isinstance(p, bool) for p in confirmed):
                    raise ToolboxError(400, "invalid_params", "确认删除页码格式不正确。")
                raw_pages = ",".join(str(p) for p in confirmed)
            spec_str = str(raw_pages or "").strip()
            if not spec_str:
                raise ToolboxError(400, "no_pages_selected", "请先勾选至少 1 页再执行删除。")
            if first_pdf is not None:
                try:
                    pages = parse_page_numbers_spec(spec_str, first_pdf.page_count)
                except ValueError as exc:
                    if str(exc) == "page_out_of_range":
                        raise ToolboxError(
                            400,
                            "invalid_params",
                            f"待删除页码超出文档范围（共 {first_pdf.page_count} 页）。",
                        )
                    raise ToolboxError(400, "invalid_params", "页码格式不正确，请使用如 2 或 2,5。")
                if len(set(pages)) >= first_pdf.page_count:
                    raise ToolboxError(
                        400,
                        "cannot_remove_all_pages",
                        "不能删除整份 PDF 的全部页面，请至少保留 1 页。",
                    )
                out["page_numbers"] = ",".join(str(p) for p in sorted(set(pages)))

        elif spec.code == "page_numbers":
            pos_raw = out.get("position", "bottom_center")
            pos_map = {"bottom_left": 7, "bottom_center": 8, "bottom_right": 9}
            if isinstance(pos_raw, str) and pos_raw.strip().lower() in pos_map:
                pos_val = pos_map[pos_raw.strip().lower()]
            else:
                try:
                    pos_val = int(pos_raw)
                except (TypeError, ValueError):
                    raise ToolboxError(400, "invalid_params", "页码位置不受支持。")
                if pos_val not in range(1, 10):
                    raise ToolboxError(400, "invalid_params", "页码位置必须在 1 至 9 之间。")

            try:
                start_num = int(out.get("starting_number", 1))
            except (TypeError, ValueError):
                raise ToolboxError(400, "invalid_params", "起始页码必须为正整数。")
            if start_num < 1 or start_num > 9999:
                raise ToolboxError(400, "invalid_params", "起始页码必须在 1 至 9999 之间。")

            skip_first = bool(out.get("skip_first_page", False))
            page_spec = str(out.get("page_numbers", "all")).strip() or "all"
            if first_pdf is not None:
                if page_spec.lower() == "all":
                    if skip_first:
                        if first_pdf.page_count < 2:
                            raise ToolboxError(400, "invalid_params", "当前文档只有 1 页，无法跳过封面添加页码。")
                        page_spec = f"2-{first_pdf.page_count}"
                else:
                    try:
                        selected = parse_page_numbers_spec(page_spec, first_pdf.page_count)
                    except ValueError:
                        raise ToolboxError(
                            400,
                            "invalid_params",
                            f"页码应用范围无效或超出文档页数（共 {first_pdf.page_count} 页）。",
                        )
                    if skip_first:
                        selected = [p for p in selected if p != 1]
                        if not selected:
                            raise ToolboxError(400, "invalid_params", "跳过封面后没有剩余需要添加页码的页面。")
                    page_spec = ",".join(str(p) for p in selected)

            margin = str(out.get("margin", "medium")).strip().lower()
            if margin not in ("small", "medium", "large", "x-large"):
                raise ToolboxError(400, "invalid_params", "页边距选项不受支持。")

            try:
                font_size = float(out.get("font_size", 12))
            except (TypeError, ValueError):
                raise ToolboxError(400, "invalid_params", "字号必须为有效数字。")
            if font_size < 6 or font_size > 48:
                raise ToolboxError(400, "invalid_params", "页码字号需在 6 至 48 之间。")

            custom_text = str(out.get("custom_text", "{n}")).strip() or "{n}"
            if len(custom_text) > 40:
                raise ToolboxError(400, "invalid_params", "自定义页码模板长度不能超过 40 个字符。")

            out["position"] = pos_val
            out["starting_number"] = start_num
            out["page_numbers"] = page_spec
            out["skip_first_page"] = skip_first
            out["margin"] = margin
            out["font_size"] = font_size
            out["custom_text"] = custom_text

        elif spec.code == "n_up":
            try:
                pps = int(out.get("pages_per_sheet", 2))
            except (TypeError, ValueError):
                raise ToolboxError(400, "invalid_params", "每页合排张数仅支持 2 或 4。")
            if pps not in (2, 4):
                raise ToolboxError(400, "invalid_params", "每页合排张数仅支持 2 合 1 或 4 合 1。")
            out["pages_per_sheet"] = pps
            out["add_border"] = bool(out.get("add_border", False))

        elif spec.code == "normalize_size":
            page_size = str(out.get("page_size", "A4")).strip().upper()
            if page_size != "A4":
                raise ToolboxError(400, "invalid_params", "当前统一纸张尺寸仅支持 A4。")
            orientation = str(out.get("orientation", "auto")).strip().lower()
            if orientation not in ("auto", "portrait", "landscape"):
                raise ToolboxError(400, "invalid_params", "页面方向仅支持跟随原页、纵向或横向。")
            out["page_size"] = page_size
            out["orientation"] = orientation

        elif spec.code == "crop":
            pages_to_check = (
                [(p.width_pt, p.height_pt) for p in first_pdf.pages]
                if (first_pdf is not None and first_pdf.pages)
                else [(595.28, 841.89)]
            )
            page_w, page_h = pages_to_check[0]

            box = out.get("box")
            if isinstance(box, dict):
                try:
                    bx = float(box["x"])
                    by = float(box["y"])
                    bw = float(box["width"])
                    bh = float(box["height"])
                except (KeyError, TypeError, ValueError):
                    raise ToolboxError(400, "invalid_params", "裁剪框参数不完整。")
                if bx < 0 or by < 0 or bw <= 0 or bh <= 0 or bx + bw > 1.001 or by + bh > 1.001:
                    raise ToolboxError(400, "invalid_crop_area", "裁剪框超出页面范围。")
                for p_idx, (pw, ph) in enumerate(pages_to_check, start=1):
                    if bw * pw < 10.0 or bh * ph < 10.0:
                        raise ToolboxError(
                            400,
                            "invalid_crop_area",
                            f"第 {p_idx} 页裁剪后剩余可视区域过小，请调大裁剪框。",
                            page_number=p_idx,
                        )
                pt_x = bx * page_w
                pt_w = bw * page_w
                pt_h = bh * page_h
                pt_y = max(0.0, (1.0 - by - bh) * page_h)
                out["crop_mode"] = "box"
                out["box"] = {"x": bx, "y": by, "width": bw, "height": bh}
            else:
                try:
                    default_mm = float(out.get("margin_mm", 10.0))
                    top_mm = float(out.get("top_mm", default_mm))
                    right_mm = float(out.get("right_mm", default_mm))
                    bottom_mm = float(out.get("bottom_mm", default_mm))
                    left_mm = float(out.get("left_mm", default_mm))
                except (TypeError, ValueError):
                    raise ToolboxError(400, "invalid_params", "裁剪边距必须为有效数字。")
                if any(v < 0 or v > 100 for v in (top_mm, right_mm, bottom_mm, left_mm)):
                    raise ToolboxError(400, "invalid_params", "单边裁剪边距需在 0 至 100 毫米之间。")
                for p_idx, (pw, ph) in enumerate(pages_to_check, start=1):
                    rem_w = pw - (left_mm + right_mm) * MM_TO_PT
                    rem_h = ph - (top_mm + bottom_mm) * MM_TO_PT
                    if rem_w < 10.0 or rem_h < 10.0:
                        raise ToolboxError(
                            400,
                            "invalid_crop_area",
                            f"第 {p_idx} 页裁剪后剩余可视区域过小，请调小裁剪边距。",
                            page_number=p_idx,
                        )
                pt_x = left_mm * MM_TO_PT
                pt_y = bottom_mm * MM_TO_PT
                pt_w = page_w - (left_mm + right_mm) * MM_TO_PT
                pt_h = page_h - (top_mm + bottom_mm) * MM_TO_PT
                out["crop_mode"] = "margins_mm"
                out["top_mm"] = top_mm
                out["right_mm"] = right_mm
                out["bottom_mm"] = bottom_mm
                out["left_mm"] = left_mm

            out["x"] = round(pt_x, 2)
            out["y"] = round(pt_y, 2)
            out["width"] = round(pt_w, 2)
            out["height"] = round(pt_h, 2)

        elif spec.code == "extract_images":
            fmt = str(out.get("image_format", "png")).strip().lower()
            if fmt not in ("png", "jpg", "jpeg"):
                raise ToolboxError(400, "invalid_params", "提取图片格式仅支持 PNG 或 JPG。")
            out["image_format"] = "jpeg" if fmt == "jpg" else fmt
            out["allow_duplicates"] = bool(out.get("allow_duplicates", False))

        elif spec.code == "overlay":
            pos = str(out.get("position", "background")).strip().lower()
            if pos not in ("background", "foreground"):
                raise ToolboxError(400, "invalid_params", "模板位置仅支持置于正文下方或置于正文上方。")
            repeat_mode = str(out.get("repeat_mode", "repeat")).strip().lower()
            if repeat_mode not in ("repeat", "match"):
                raise ToolboxError(400, "invalid_params", "套用方式仅支持重复或等页对应。")
            if len(pdf_infos) == 2:
                body_info, tpl_info = pdf_infos[0], pdf_infos[1]
                if repeat_mode == "match" and tpl_info.page_count != body_info.page_count:
                    raise ToolboxError(
                        422,
                        "overlay_page_count_mismatch",
                        f"等页对应模式下底板页数（{tpl_info.page_count} 页）须与正文页数（{body_info.page_count} 页）一致。",
                        file_index=1,
                    )
                if repeat_mode == "repeat" and tpl_info.page_count not in (1, body_info.page_count):
                    raise ToolboxError(
                        422,
                        "overlay_page_count_mismatch",
                        f"底板 PDF 需为 1 页（重复套用）或与正文页数一致（正文 {body_info.page_count} 页，底板 {tpl_info.page_count} 页）。",
                        file_index=1,
                    )
                if body_info.pages and tpl_info.pages:
                    bw, bh = body_info.pages[0].width_pt, body_info.pages[0].height_pt
                    tw, th = tpl_info.pages[0].width_pt, tpl_info.pages[0].height_pt
                    if abs(bw - tw) > 5.0 or abs(bh - th) > 5.0:
                        warnings.append(
                            {
                                "code": "overlay_size_mismatch",
                                "pages": [],
                                "message": "底板与正文纸张尺寸存在差异，请下载后核对套用位置。",
                            }
                        )
            out["position"] = pos
            out["repeat_mode"] = repeat_mode

        elif spec.code == "metadata":
            mode = str(out.get("mode", "clear")).strip().lower()
            if mode not in ("clear", "edit"):
                raise ToolboxError(400, "invalid_params", "文档属性操作仅支持清除（clear）或修改（edit）。")
            clean_meta: dict[str, Any] = {"mode": mode}
            if mode == "edit":
                for k in ("title", "author", "subject", "keywords", "creator"):
                    if k in out and out[k] is not None:
                        val = str(out[k]).strip()
                        if len(val) > 200:
                            raise ToolboxError(400, "invalid_params", f"属性字段 {k} 长度不能超过 200 字符。")
                        clean_meta[k] = val
            out = clean_meta
            warnings.append(
                {
                    "code": "metadata_scope_notice",
                    "pages": [],
                    "message": "仅处理标准文档属性（标题、作者、主题、关键词等），不会删除正文中的个人信息，也不保证覆盖 XMP 或内嵌附件元数据。",
                }
            )

        elif spec.code == "flatten":
            scope = str(out.get("scope", "forms")).strip().lower()
            if scope not in ("forms", "all"):
                raise ToolboxError(400, "invalid_params", "扁平化范围仅支持仅表单（forms）或整页（all）。")
            out["scope"] = scope

        elif spec.code == "pdf_text":
            page_spec = str(out.get("page_numbers", "all")).strip() or "all"
            if first_pdf is not None:
                try:
                    selected_pages = parse_page_numbers_spec(page_spec, first_pdf.page_count, allow_all=True)
                except ValueError:
                    raise ToolboxError(
                        400,
                        "invalid_params",
                        f"导出页面范围无效或超出文档页数（共 {first_pdf.page_count} 页）。",
                    )
                if first_pdf.pages:
                    skipped = [p for p in selected_pages if not first_pdf.pages[p - 1].has_text]
                    if len(skipped) == len(selected_pages):
                        raise ToolboxError(
                            422,
                            "no_text_layer",
                            "所选页面未检测到可提取的文字层，扫描件请使用“扫描件转文字”。",
                            file_index=0,
                        )
                    if skipped:
                        warnings.append(
                            {
                                "code": "scanned_pages_skipped",
                                "pages": skipped,
                                "message": f"第 {', '.join(str(p) for p in skipped)} 页未检测到文字层已跳过，如需识别请使用“扫描件转文字”。",
                            }
                        )
            out["page_numbers"] = page_spec

        elif spec.code in ("word_pdf", "slides_pdf"):
            page_spec = str(out.get("page_numbers", "all")).strip() or "all"
            if page_spec.lower() != "all" and not _OFFICE_PAGE_RANGE_RE.match(page_spec):
                raise ToolboxError(400, "invalid_params", "导出页面范围格式不正确，请使用如 1 或 1-3,5。")
            out["page_numbers"] = "all" if page_spec.lower() == "all" else page_spec.replace(" ", "")

        elif spec.code == "excel_pdf":
            out["fit_to_page_width"] = bool(out.get("fit_to_page_width", False))

        elif spec.code in ("doc_docx", "xls_xlsx", "office_batch"):
            out = {}

        elif spec.code == "mixed_merge":
            page_size = str(out.get("page_size", "a4")).strip().lower()
            if page_size not in ("a4", "keep"):
                raise ToolboxError(400, "invalid_params", "纸张选项仅支持统一 A4（a4）或保留原尺寸（keep）。")
            orientation = str(out.get("orientation", "auto")).strip().lower()
            if orientation not in ("auto", "portrait", "landscape"):
                raise ToolboxError(400, "invalid_params", "页面方向仅支持跟随原页、纵向或横向。")
            add_pn = bool(out.get("add_page_numbers", False))
            pos_raw = out.get("position", "bottom_center")
            pos_map = {"bottom_left": 7, "bottom_center": 8, "bottom_right": 9}
            if isinstance(pos_raw, str) and pos_raw.strip().lower() in pos_map:
                pos_val = pos_map[pos_raw.strip().lower()]
            else:
                try:
                    pos_val = int(pos_raw)
                except (TypeError, ValueError):
                    raise ToolboxError(400, "invalid_params", "页码位置不受支持。")
                if pos_val not in range(1, 10):
                    raise ToolboxError(400, "invalid_params", "页码位置必须在 1 至 9 之间。")
            try:
                start_num = int(out.get("starting_number", 1))
            except (TypeError, ValueError):
                raise ToolboxError(400, "invalid_params", "起始页码必须为正整数。")
            if start_num < 1 or start_num > 9999:
                raise ToolboxError(400, "invalid_params", "起始页码必须在 1 至 9999 之间。")
            out = {
                "page_size": page_size,
                "orientation": orientation,
                "add_page_numbers": add_pn,
                "position": pos_val,
                "starting_number": start_num,
            }

        elif spec.code == "ocr_text":
            layout_mode = str(out.get("layout_mode", "paragraph")).strip().lower()
            if layout_mode not in ("paragraph", "line"):
                raise ToolboxError(400, "invalid_params", "排版模式仅支持按段落（paragraph）或按行（line）。")
            out = {"layout_mode": layout_mode}

        elif spec.code == "searchable_pdf":
            out = {}

        elif spec.code == "to_docx":
            content_mode = str(out.get("content_mode", "text_and_tables")).strip().lower()
            if content_mode not in ("text_and_tables", "text_only"):
                raise ToolboxError(400, "invalid_params", "导出内容仅支持文字和表格（text_and_tables）或仅正文（text_only）。")
            out = {"content_mode": content_mode}

        elif spec.code == "to_xlsx":
            sheet_mode = str(out.get("sheet_mode", "by_table")).strip().lower()
            if sheet_mode not in ("by_table", "by_page"):
                raise ToolboxError(400, "invalid_params", "分表方式仅支持按表分表（by_table）或按页分表（by_page）。")
            out = {"sheet_mode": sheet_mode}

        elif spec.code == "text_batch":
            out = {"enable_ocr": bool(out.get("enable_ocr", True))}

        return out, warnings

    def _validate_and_inspect_files(
        self,
        spec: OperationSpec,
        files: list[tuple[str, bytes]],
        params: dict[str, Any],
        secrets_payload: dict[str, str] | None,
    ) -> tuple[int, int, dict[str, Any], list[dict[str, Any]], list[MixedItem] | None]:
        """按实收字节核限、检查文件格式、页数、像素、电子签章只读约束及参数白名单。"""
        max_allowed = min(spec.max_files, self.limits.max_batch_files)
        if len(files) < spec.min_files or len(files) > max_allowed:
            raise ToolboxError(400, "file_count_exceeded", "实际上传文件数量不在允许范围内。")

        total_bytes = 0
        total_pages = 0
        total_pixels = 0
        pdf_infos: list[PdfInspection] = []
        mixed_items: list[MixedItem] | None = [] if spec.input_kind == "mixed" else None
        need_page_meta = spec.code in ("crop", "overlay", "pdf_text", "pdf_to_img") or (
            spec.code == "flatten" and str(params.get("scope", "forms")).lower().strip() == "all"
        )
        has_office_in_mixed = False

        for idx, (raw_ext, content) in enumerate(files):
            ext = (raw_ext or "").strip().lower()
            if ext and not ext.startswith("."):
                ext = f".{ext}"
            size = len(content)
            if size <= 0:
                raise ToolboxError(400, "unsupported_file", f"第 {idx + 1} 个文件为空，请重新选择。", file_index=idx)
            if size > self.limits.max_single_file_bytes:
                raise ToolboxError(
                    413,
                    "single_file_too_large",
                    f"第 {idx + 1} 个文件超过 {self.limits.max_single_file_bytes // (1024 * 1024)} MiB 单件上限。",
                    file_index=idx,
                )
            total_bytes += size
            if total_bytes > self.limits.max_batch_bytes:
                raise ToolboxError(
                    413,
                    "batch_size_exceeded",
                    f"单批实收文件总大小不能超过 {self.limits.max_batch_bytes // (1024 * 1024)} MiB。",
                    file_index=idx,
                )

            if spec.input_kind == "office":
                if ext not in spec.accepted_extensions:
                    raise ToolboxError(
                        400,
                        "unsupported_file",
                        f"第 {idx + 1} 个文件扩展名不在当前操作支持范围内。",
                        file_index=idx,
                    )
                try:
                    inspect_office_bytes(content, ext)
                except OfficeCheckError as exc:
                    status = 422 if exc.code in ("macro_not_allowed", "encrypted_office") else 400
                    raise ToolboxError(status, exc.code, f"第 {idx + 1} 个文件：{exc.message}", file_index=idx)
                continue

            if spec.input_kind == "mixed":
                assert mixed_items is not None
                if ext in PDF_EXTENSIONS:
                    try:
                        info = inspect_pdf_bytes(content, collect_page_meta=False)
                    except ValueError:
                        raise ToolboxError(400, "unsupported_file", f"第 {idx + 1} 个文件不是有效的 PDF。", file_index=idx)
                    if info.is_signed:
                        raise ToolboxError(
                            422,
                            "signed_pdf_readonly",
                            f"第 {idx + 1} 个 PDF 包含电子签章，为保护签章有效性不支持合并改写。",
                            file_index=idx,
                        )
                    if info.is_encrypted:
                        raise ToolboxError(
                            422,
                            "encrypted_pdf_requires_decrypt",
                            f"第 {idx + 1} 个 PDF 已加密保护，请先解密后再合并。",
                            file_index=idx,
                        )
                    total_pages += info.page_count
                    if total_pages > self.limits.max_batch_pages:
                        raise ToolboxError(
                            413,
                            "page_limit_exceeded",
                            f"单批 PDF 总页数不能超过 {self.limits.max_batch_pages} 页。",
                            file_index=idx,
                        )
                    pdf_infos.append(info)
                    mixed_items.append(MixedItem(index=idx, kind="pdf", ext=".pdf", pdf_bytes=content))
                elif ext in IMAGE_EXTENSIONS:
                    try:
                        img_info = inspect_image_bytes(content, self.limits)
                    except ValueError as exc:
                        if str(exc) == "image_pixels_exceeded":
                            raise ToolboxError(
                                413,
                                "image_pixels_exceeded",
                                f"第 {idx + 1} 张图片像素超过 2,400 万上限，请缩放后重试。",
                                file_index=idx,
                            )
                        raise ToolboxError(
                            400,
                            "unsupported_file",
                            f"第 {idx + 1} 个文件不是有效的 JPEG 或 PNG 图片。",
                            file_index=idx,
                        )
                    total_pixels += img_info.pixels
                    if total_pixels > self.limits.max_total_image_pixels:
                        raise ToolboxError(
                            413,
                            "image_total_pixels_exceeded",
                            "本批图片总像素超过 1 亿上限，请减少图片数量或分辨率。",
                            file_index=idx,
                        )
                    mixed_items.append(MixedItem(index=idx, kind="image", ext=ext, raw_bytes=content,
                                                 render_bytes=img_info.pixels * 4))
                elif ext in OFFICE_EXTENSIONS:
                    has_office_in_mixed = True
                    try:
                        inspect_office_bytes(content, ext)
                    except OfficeCheckError as exc:
                        status = 422 if exc.code in ("macro_not_allowed", "encrypted_office") else 400
                        raise ToolboxError(status, exc.code, f"第 {idx + 1} 个文件：{exc.message}", file_index=idx)
                    mixed_items.append(MixedItem(index=idx, kind="office", ext=ext, raw_bytes=content))
                else:
                    raise ToolboxError(
                        400,
                        "unsupported_file",
                        f"第 {idx + 1} 个文件类型不支持参与混合合并。",
                        file_index=idx,
                    )
                continue

            expect_pdf = spec.input_kind in ("pdf", "pdf_pair") or (
                spec.input_kind == "pdf_optional_image" and idx == 0
            ) or (
                spec.input_kind == "pdf_or_image" and ext in PDF_EXTENSIONS
            )
            expect_image = spec.input_kind == "image" or (
                spec.input_kind == "pdf_optional_image" and idx > 0
            ) or (
                spec.input_kind == "pdf_or_image" and ext in IMAGE_EXTENSIONS
            )

            if expect_pdf:
                try:
                    info = inspect_pdf_bytes(content, collect_page_meta=need_page_meta)
                except ValueError:
                    raise ToolboxError(400, "unsupported_file", f"第 {idx + 1} 个文件不是有效的 PDF。", file_index=idx)

                if info.is_signed and spec.modifies_pdf:
                    raise ToolboxError(
                        422,
                        "signed_pdf_readonly",
                        f"第 {idx + 1} 个 PDF 包含电子签章，为保护签章有效性仅支持只读操作，不支持改写。",
                        file_index=idx,
                    )
                if info.is_encrypted and spec.code != "remove_password":
                    raise ToolboxError(
                        422,
                        "encrypted_pdf_requires_decrypt",
                        f"第 {idx + 1} 个 PDF 已加密保护，请先使用本人已知口令解密后再处理。",
                        file_index=idx,
                    )
                total_pages += info.page_count
                ocr_page_cap = (
                    self.limits.ocr_max_pages
                    if spec.engine == "ocr" and (spec.code != "text_batch" or bool(params.get("enable_ocr", True)))
                    else self.limits.max_batch_pages
                )
                effective_page_limit = min(self.limits.max_batch_pages, ocr_page_cap)
                if total_pages > effective_page_limit:
                    raise ToolboxError(
                        413,
                        "page_limit_exceeded",
                        f"单批 PDF 总页数不能超过 {effective_page_limit} 页。",
                        file_index=idx,
                    )
                pdf_infos.append(info)
            elif expect_image:
                try:
                    img_info = inspect_image_bytes(content, self.limits)
                except ValueError as exc:
                    if str(exc) == "image_pixels_exceeded":
                        raise ToolboxError(
                            413,
                            "image_pixels_exceeded",
                            f"第 {idx + 1} 张图片像素超过 2,400 万上限，请缩放后重试。",
                            file_index=idx,
                        )
                    raise ToolboxError(
                        400,
                        "unsupported_file",
                        f"第 {idx + 1} 个文件不是有效的 JPEG 或 PNG 图片。",
                        file_index=idx,
                    )
                total_pixels += img_info.pixels
                if total_pixels > self.limits.max_total_image_pixels:
                    raise ToolboxError(
                        413,
                        "image_total_pixels_exceeded",
                        "本批图片总像素超过 1 亿上限，请减少图片数量或分辨率。",
                        file_index=idx,
                    )
            else:
                raise ToolboxError(
                    400,
                    "unsupported_file",
                    f"第 {idx + 1} 个文件类型当前暂不支持。",
                    file_index=idx,
                )

        if has_office_in_mixed:
            st = self.engine_status("office")
            if not st["available"]:
                raise ToolboxError(
                    503,
                    "office_service_unavailable",
                    st["reason"] or "Office 文档转换服务暂不可用，无法转换混合批次中的 Office 文件。",
                )

        normalized_params, preflight_warnings = self._validate_and_normalize_params(
            spec, params, pdf_infos, secrets_payload
        )
        # 只用服务端核过的页框及像素预留渲染工作面。引擎区原件、转换、归档另按实际量计。
        normalized_params.pop("_render_bytes", None)
        if spec.code == "pdf_to_img" or (spec.code == "flatten" and normalized_params.get("scope") == "all"):
            try:
                dpi = max(72, min(300, int(normalized_params.get("dpi", 150)))) if spec.code == "pdf_to_img" else 300
            except (TypeError, ValueError, OverflowError):
                raise ToolboxError(400, "invalid_params", "图片分辨率无效。")
            normalized_params["_render_bytes"] = max((
                4 * math.ceil(p.width_pt * dpi / 72) * math.ceil(p.height_pt * dpi / 72)
                for info in pdf_infos for p in info.pages
            ), default=0)
        elif spec.code in ("img_to_pdf", "watermark") and total_pixels:
            normalized_params["_render_bytes"] = total_pixels * 4
        return total_bytes, total_pages, normalized_params, preflight_warnings, mixed_items

    def upload_input(
        self,
        job_id: str,
        session_id: str,
        job_token: str,
        files: list[tuple[str, bytes]],
        params: dict[str, Any],
        secrets_payload: dict[str, str] | None = None,
    ) -> JobRecord:
        """在获得 upload_ready 槽位后上传实际文件并派发到对应断网引擎适配器。"""
        with self._lock:
            self.tick()
            job = self._require_owner(job_id, session_id, job_token)

            if job.status != "upload_ready":
                raise ToolboxError(
                    409,
                    "invalid_job_state",
                    "当前任务未处于可上传状态，请先等待排队或重新发起。",
                )

            spec = ALL_OPERATIONS[job.operation]
            try:
                total_bytes, total_pages, normalized_params, preflight_warnings, mixed_items = (
                    self._validate_and_inspect_files(spec, files, params, secrets_payload)
                )
                if not self._rate.check_and_record_bytes(job.client_ip, total_bytes):
                    raise ToolboxError(
                        429,
                        "ip_bandwidth_exceeded",
                        "当前网络 10 分钟内累计上传流量已达 300 MiB 上限，请稍后再试。",
                    )
            except ToolboxError as exc:
                self._terminate_job(
                    job,
                    "failed",
                    exc.code,
                    exc.message,
                    file_index=exc.file_index,
                    page_number=exc.page_number,
                )
                raise

            job.input_file_count = len(files)
            job.input_bytes = total_bytes
            job.input_pages = total_pages
            job.warnings = list(preflight_warnings)
            job.status = "processing"
            job.stage = "processing"
            now_mono = self._mono()
            job.process_started_mono = now_mono
            job.process_deadline_mono = min(
                now_mono + self.limits.process_timeout_seconds,
                job.max_deadline_mono,
            )

            if spec.code == "mixed_merge" and mixed_items is not None:
                job.pipeline = MixedPipeline(
                    items=mixed_items,
                    page_size=str(normalized_params.get("page_size", "a4")),
                    orientation=str(normalized_params.get("orientation", "auto")),
                    add_page_numbers=bool(normalized_params.get("add_page_numbers", False)),
                    page_number_params={
                        "position": normalized_params.get("position", 8),
                        "starting_number": normalized_params.get("starting_number", 1),
                        "page_numbers": "all",
                        "skip_first_page": False,
                        "margin": "medium",
                        "font_size": 12,
                        "custom_text": "{n}",
                    },
                    total_pages=total_pages,
                )
                try:
                    self._advance_mixed_pipeline(job)
                except ToolboxError as exc:
                    self._terminate_job(
                        job,
                        "failed",
                        exc.code,
                        exc.message,
                        file_index=exc.file_index,
                        page_number=exc.page_number,
                    )
                    raise
                except Exception:
                    self._terminate_job(job, "failed", "submit_failed", "派发混合合并任务失败，请重试。")
                    raise ToolboxError(503, "submit_failed", "派发混合合并任务失败，请重试。")
                return job

            executor = self._executor_for(job.engine)
            try:
                self._submit_to_executor(
                    executor,
                    job,
                    job.job_id,
                    job.operation,
                    normalized_params,
                    files,
                    secrets_payload,
                )
            except ToolboxError as exc:
                self._terminate_job(
                    job,
                    "expired" if exc.code == "process_timeout" else "failed",
                    exc.code,
                    exc.message,
                )
                raise
            except Exception:
                self._terminate_job(job, "failed", "submit_failed", "派发处理任务失败，请重试。")
                raise ToolboxError(503, "submit_failed", "派发处理任务失败，请重试。")

            return job

    def _office_op_for_ext(self, ext: str) -> str:
        if ext in WORD_EXTENSIONS:
            return "word_pdf"
        if ext in EXCEL_EXTENSIONS:
            return "excel_pdf"
        if ext in SLIDES_EXTENSIONS:
            return "slides_pdf"
        return "word_pdf"

    def _advance_mixed_pipeline(self, job: JobRecord) -> None:
        """按固定顺序推进混合合并的下一步（逐件转 PDF → 按序合并 → 可选加连续页码）。"""
        pipe = job.pipeline
        if pipe is None:
            return

        # 1. 查找下一件尚未转为 PDF 的 Office 或图片文件
        if pipe.phase == "convert_items":
            for pos, item in enumerate(pipe.items):
                if item.pdf_bytes is not None:
                    continue
                sub_id = secrets.token_hex(16)
                job.sub_job_ids.append(sub_id)
                pipe.current_item_pos = pos
                pipe.current_sub_job_id = sub_id
                job.stage = "converting"
                assert item.raw_bytes is not None
                if item.kind == "office":
                    pipe.current_sub_engine = "office"
                    ex = self._executor_for("office")
                    self._submit_to_executor(
                        ex,
                        job,
                        sub_id,
                        self._office_op_for_ext(item.ext),
                        {"page_numbers": "all"},
                        [(item.ext, item.raw_bytes)],
                        None,
                    )
                else:
                    pipe.current_sub_engine = "pdf"
                    ex = self._executor_for("pdf")
                    self._submit_to_executor(
                        ex,
                        job,
                        sub_id,
                        "img_to_pdf",
                        {"fit_option": "maintainAspectRatio", "_render_bytes": item.render_bytes},
                        [(item.ext, item.raw_bytes)],
                        None,
                    )
                return

            # 全部原件已转为有序 PDF，进入合并阶段
            pipe.phase = "merge"
            pipe.current_item_pos = None

        # 2. 按原输入顺序合并全部 PDF（可选统一 A4）
        if pipe.phase == "merge":
            ordered_pdfs = [(".pdf", item.pdf_bytes) for item in pipe.items if item.pdf_bytes is not None]
            sub_id = secrets.token_hex(16)
            job.sub_job_ids.append(sub_id)
            pipe.current_sub_job_id = sub_id
            pipe.current_sub_engine = "pdf"
            job.stage = "merging"
            ex = self._executor_for("pdf")
            self._submit_to_executor(
                ex,
                job,
                sub_id,
                "merge",
                {"page_size": pipe.page_size, "orientation": pipe.orientation},
                ordered_pdfs,
                None,
            )
            return

    def _poll_mixed_pipeline(self, job: JobRecord) -> None:
        """轮询混合合并当前子步骤并在完成时自动推进或清理失败。"""
        pipe = job.pipeline
        if pipe is None or not pipe.current_sub_job_id or not pipe.current_sub_engine:
            return
        sub_id = pipe.current_sub_job_id
        res = self._poll_step(job, sub_id)
        if res is None:
            return

        if not res.ok:
            fail_idx = (
                pipe.items[pipe.current_item_pos].index
                if pipe.phase == "convert_items" and pipe.current_item_pos is not None
                else res.file_index
            )
            msg = res.error_message or "混合合并处理失败。"
            if fail_idx is not None and f"第 {fail_idx + 1}" not in msg:
                msg = f"第 {fail_idx + 1} 个文件处理失败：{msg}"
            self._terminate_job(
                job,
                "failed",
                res.error_code or "processing_failed",
                msg,
                file_index=fail_idx,
                page_number=res.page_number,
            )
            return

        if res.warnings:
            for w in res.warnings:
                if w not in job.warnings:
                    job.warnings.append(w)

        if pipe.phase == "convert_items":
            assert pipe.current_item_pos is not None
            item = pipe.items[pipe.current_item_pos]
            if res.output_path is None or not res.output_path.is_file():
                self._terminate_job(
                    job,
                    "failed",
                    "corrupted_output",
                    f"第 {item.index + 1} 个文件转换后未生成有效 PDF。",
                    file_index=item.index,
                )
                return
            pdf_bytes = res.output_path.read_bytes()
            # 立即释放该步内存盘中间件与原始字节
            if not self.cleanup.cleanup_job(sub_id) or self.cleanup.has_any_job_artifacts(sub_id):
                self._terminate_job(job, "failed", "cleanup_failed", "中间文件清理失败，已停止后续处理。")
                return
            if sub_id in job.sub_job_ids:
                job.sub_job_ids.remove(sub_id)
            item.raw_bytes = None
            try:
                info = inspect_pdf_bytes(pdf_bytes)
            except ValueError:
                self._terminate_job(
                    job,
                    "failed",
                    "corrupted_output",
                    f"第 {item.index + 1} 个文件转换结果校验失败。",
                    file_index=item.index,
                )
                return
            pipe.total_pages += info.page_count
            if pipe.total_pages > self.limits.max_batch_pages:
                self._terminate_job(
                    job,
                    "failed",
                    "page_limit_exceeded",
                    f"转换后累计总页数超过 {self.limits.max_batch_pages} 页上限，请分批合并。",
                    file_index=item.index,
                )
                return
            item.pdf_bytes = pdf_bytes
            pipe.current_sub_job_id = None
            pipe.current_sub_engine = None
            try:
                self._advance_mixed_pipeline(job)
            except ToolboxError as exc:
                self._terminate_job(
                    job,
                    "expired" if exc.code == "process_timeout" else "failed",
                    exc.code,
                    exc.message,
                )
            return

        if pipe.phase == "merge":
            # 合并完成，释放各件中间 PDF 内存
            for item in pipe.items:
                item.pdf_bytes = None
            if not pipe.add_page_numbers:
                pipe.phase = "done"
                pipe.current_sub_job_id = None
                pipe.current_sub_engine = None
                self._apply_execution_result(job, res)
                return

            if res.output_path is None or not res.output_path.is_file():
                self._terminate_job(job, "failed", "corrupted_output", "合并结果缺失，请重试。")
                return
            merged_bytes = res.output_path.read_bytes()
            if not self.cleanup.cleanup_job(sub_id) or self.cleanup.has_any_job_artifacts(sub_id):
                self._terminate_job(job, "failed", "cleanup_failed", "中间文件清理失败，已停止后续处理。")
                return
            if sub_id in job.sub_job_ids:
                job.sub_job_ids.remove(sub_id)

            next_sub = secrets.token_hex(16)
            job.sub_job_ids.append(next_sub)
            pipe.phase = "page_numbers"
            pipe.current_sub_job_id = next_sub
            pipe.current_sub_engine = "pdf"
            job.stage = "numbering"
            try:
                self._submit_to_executor(
                    self._executor_for("pdf"),
                    job,
                    next_sub,
                    "page_numbers",
                    pipe.page_number_params,
                    [(".pdf", merged_bytes)],
                    None,
                )
            except ToolboxError as exc:
                self._terminate_job(
                    job,
                    "expired" if exc.code == "process_timeout" else "failed",
                    exc.code,
                    exc.message,
                )
            return

        if pipe.phase == "page_numbers":
            pipe.phase = "done"
            pipe.current_sub_job_id = None
            pipe.current_sub_engine = None
            self._apply_execution_result(job, res)

    def get_job(self, job_id: str, session_id: str, job_token: str) -> dict[str, Any]:
        """查询任务状态、排位、结果摘要与倒计时。"""
        with self._lock:
            self.tick()
            job = self._require_owner(job_id, session_id, job_token)
            return self.serialize_job(job)

    def serialize_job(self, job: JobRecord) -> dict[str, Any]:
        now = self._mono()
        queue_position: int | None = None
        if job.status == "waiting":
            try:
                queue_position = list(self._waiting_queue).index(job.job_id) + 1
            except ValueError:
                queue_position = None

        remaining_seconds: int | None = None
        if job.status == "waiting":
            remaining_seconds = max(0, int(job.wait_deadline_mono - now))
        elif job.status == "upload_ready" and job.upload_deadline_mono is not None:
            remaining_seconds = max(0, int(job.upload_deadline_mono - now))
        elif job.status == "processing" and job.process_started_mono is not None:
            remaining_seconds = max(
                0,
                int(min(job.process_started_mono + self.limits.process_timeout_seconds, job.max_deadline_mono) - now),
            )
        elif job.status == "ready" and job.result_expires_mono is not None:
            remaining_seconds = max(0, int(job.result_expires_mono - now))

        wait_dl = _iso_from_wall(self._to_wall(job.wait_deadline_mono)) if job.status == "waiting" else None
        upload_dl = _iso_from_wall(self._to_wall(job.upload_deadline_mono)) if job.status == "upload_ready" else None
        result_exp = _iso_from_wall(self._to_wall(job.result_expires_mono)) if job.status == "ready" else None
        max_dl = _iso_from_wall(self._to_wall(job.max_deadline_mono))

        result_summary: dict[str, Any] | None = None
        if job.status == "ready":
            result_summary = {
                "output_mime": job.output_mime,
                "output_extension": job.output_extension,
                "output_bytes": job.output_bytes,
                "input_bytes": job.input_bytes,
                "page_count": job.output_pages,
                "item_count": job.output_items,
                "warnings": list(job.warnings),
            }
            if job.operation == "compress":
                result_summary["compression_reduced"] = job.output_bytes < job.input_bytes

        error_info: dict[str, Any] | None = None
        if job.error_code:
            error_info = {"code": job.error_code, "message": job.error_message}
            if job.error_file_index is not None:
                error_info["file_index"] = job.error_file_index
            if job.error_page_number is not None:
                error_info["page_number"] = job.error_page_number

        return {
            "job_id": job.job_id,
            "operation": job.operation,
            "engine": job.engine,
            "status": job.status,
            "stage": job.stage,
            "cleanup_confirmed": job.cleanup_confirmed,
            "cancel_requested": job.cancel_requested_mono is not None,
            "queue_position": queue_position,
            "remaining_seconds": remaining_seconds,
            "created_at": _iso_from_wall(job.created_wall),
            # 统一 *_at 命名，同时保留旧字段名确保旧前端无缝兼容
            "wait_deadline": wait_dl,
            "wait_deadline_at": wait_dl,
            "upload_deadline": upload_dl,
            "upload_deadline_at": upload_dl,
            "result_expires_at": result_exp,
            "max_deadline": max_dl,
            "max_deadline_at": max_dl,
            "result": result_summary,
            "error": error_info,
        }

    def begin_download(self, job_id: str, session_id: str, job_token: str) -> tuple[Path, str, str]:
        """开始单次下载。防止并发重复下载同一结果。"""
        with self._lock:
            self.tick()
            job = self._require_owner(job_id, session_id, job_token)
            if job.status != "ready" or job.output_path is None or not job.output_path.is_file():
                raise ToolboxError(409, "result_not_ready", "结果尚未就绪或已被清理，请重新选择文件。")
            if job.downloading:
                raise ToolboxError(409, "download_in_progress", "结果正在下载中，请勿重复请求。")
            job.downloading = True
            return job.output_path, job.output_mime, job.output_extension

    def finish_download(self, job_id: str) -> None:
        """下载完成或断流后立即销毁结果并推进等待队列。"""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            if not job.downloading:
                return
            job.downloading = False
            self._terminate_job(job, "cleaned")

    def cancel_job(self, job_id: str, session_id: str, job_token: str) -> dict[str, Any]:
        """DELETE 进锁后先核归属、阻断后续派发，不轮询推进此任务。"""
        with self._lock:
            job = self._require_owner(job_id, session_id, job_token)
            self._terminate_job(job, "cancelled", "cancelled_by_user", "任务已取消。")
            if job.status == "cleanup_failed":
                raise ToolboxError(503, "cleanup_failed", job.error_message)
            return self.serialize_job(job)

    def _inspect_result_metadata(
        self,
        res: ExecutionResult,
        spec: OperationSpec,
        expected_item_count: int | None = None,
        job: JobRecord | None = None,
    ) -> tuple[int | None, int | None]:
        """校核输出结构与 MIME 匹配关系，并补全真实页数或 ZIP 文件件数。"""
        allowed_mimes = OUTPUT_MIME_BY_KIND.get(spec.output_kind, ())
        base_mime = (res.output_mime or "").split(";")[0].strip().lower()
        if allowed_mimes and res.output_mime not in allowed_mimes and base_mime not in allowed_mimes:
            raise ToolboxError(500, "unexpected_output_type", "输出结果类型与操作预期不一致，已清理。")

        page_count = res.page_count
        item_count = res.item_count
        if res.output_path is not None and res.output_path.is_file():
            if base_mime == "application/pdf":
                try:
                    info = inspect_pdf_bytes(res.output_path.read_bytes())
                    page_count = info.page_count
                except ValueError:
                    raise ToolboxError(500, "corrupted_output", "生成的 PDF 结果校验失败，请重试。")
                if page_count > self.limits.max_batch_pages:
                    raise ToolboxError(
                        413,
                        "page_limit_exceeded",
                        f"输出 PDF 页数超过 {self.limits.max_batch_pages} 页上限，已清理。",
                    )
            elif spec.output_kind in ("docx", "xlsx"):
                try:
                    verify_ooxml_output_bytes(res.output_path.read_bytes(), spec.output_kind)
                except OfficeCheckError as exc:
                    raise ToolboxError(500, "corrupted_output", f"生成的 {spec.output_kind.upper()} 校验失败：{exc.message}")
            elif base_mime == "application/zip":
                try:
                    with zipfile.ZipFile(res.output_path, "r") as zf:
                        if job is not None and spec.code == "extract_images":
                            # 逐件重开，先核总展开量，禁止先解包再判剩余额度。
                            expanded = sum(info.file_size for info in zf.infolist())
                            if expanded > job.step_max_output:
                                raise ToolboxError(413, "output_size_exceeded", "提取图片总大小超过限制。")
                            if expanded > self._remaining_run_bytes(job):
                                raise ToolboxError(503, "spool_full", "提取图片校验空间不足。")
                        names = [n for n in zf.namelist() if not n.endswith("/")]
                        item_count = len(names)
                        if spec.code == "extract_images":
                            if item_count == 0:
                                raise ToolboxError(
                                    422,
                                    "no_images_found",
                                    "该 PDF 中未检测到内嵌图片；如需将整页转为图片，请使用“PDF 转图片”。",
                                )
                            total_uncompressed = 0
                            total_pixels = 0
                            for member in names:
                                if job is not None and self._remaining_process_seconds(job) <= 0:
                                    raise ToolboxError(408, "process_timeout", "处理超时，已停止。")
                                member_bytes = zf.read(member)
                                total_uncompressed += len(member_bytes)
                                if total_uncompressed > self.limits.max_output_bytes:
                                    raise ToolboxError(
                                        413,
                                        "output_size_exceeded",
                                        f"提取出的图片解压后总大小超过 {self.limits.max_output_bytes // (1024 * 1024)} MiB 上限，已放弃并清理。",
                                    )
                                try:
                                    img_info = inspect_image_bytes(member_bytes, self.limits)
                                except ValueError as exc:
                                    if str(exc) == "image_pixels_exceeded":
                                        raise ToolboxError(
                                            413,
                                            "image_pixels_exceeded",
                                            "提取出的单张图片像素超过 2,400 万上限，已放弃并清理。",
                                        )
                                    raise ToolboxError(
                                        500,
                                        "corrupted_output",
                                        "提取结果包内包含无效图片格式，已放弃并清理。",
                                    )
                                total_pixels += img_info.pixels
                                if total_pixels > self.limits.max_total_image_pixels:
                                    raise ToolboxError(
                                        413,
                                        "image_total_pixels_exceeded",
                                        "提取出的图片总像素超过 1 亿上限，已放弃并清理。",
                                    )
                        if spec.code == "office_batch":
                            if item_count == 0:
                                raise ToolboxError(500, "corrupted_output", "批量转换未生成有效 PDF。")
                            if expected_item_count is not None and item_count != expected_item_count:
                                raise ToolboxError(
                                    500,
                                    "corrupted_output",
                                    f"批量输出件数与输入不一致（预期 {expected_item_count} 件，实得 {item_count} 件），已放弃并清理。",
                                )
                            expected_names = [f"{i + 1:03d}.pdf" for i in range(item_count)]
                            if names != expected_names:
                                raise ToolboxError(
                                    500,
                                    "corrupted_output",
                                    "批量输出编号或顺序与原输入不一致，已放弃并清理。",
                                )
                            total_uncompressed = 0
                            total_pages = 0
                            for idx, member in enumerate(names):
                                member_bytes = zf.read(member)
                                total_uncompressed += len(member_bytes)
                                if total_uncompressed > self.limits.max_output_bytes:
                                    raise ToolboxError(
                                        413,
                                        "output_size_exceeded",
                                        f"批量输出 PDF 解压后总大小超过 {self.limits.max_output_bytes // (1024 * 1024)} MiB 上限，已放弃并清理。",
                                        file_index=idx,
                                    )
                                try:
                                    pdf_info = inspect_pdf_bytes(member_bytes)
                                except ValueError:
                                    raise ToolboxError(
                                        500,
                                        "corrupted_output",
                                        f"批量打包内第 {idx + 1} 个 PDF 无法打开或已损坏，已放弃并清理。",
                                        file_index=idx,
                                    )
                                if pdf_info.is_encrypted or pdf_info.page_count <= 0:
                                    raise ToolboxError(
                                        500,
                                        "corrupted_output",
                                        f"批量打包内第 {idx + 1} 个 PDF 页数异常或受加密保护，已放弃并清理。",
                                        file_index=idx,
                                    )
                                total_pages += pdf_info.page_count
                                if total_pages > self.limits.max_batch_pages:
                                    raise ToolboxError(
                                        413,
                                        "page_limit_exceeded",
                                        f"批量转换后总页数超过 {self.limits.max_batch_pages} 页上限，请分批处理。",
                                        file_index=idx,
                                    )
                            page_count = total_pages
                        if spec.code == "text_batch":
                            if item_count == 0:
                                raise ToolboxError(500, "corrupted_output", "批量提取未生成有效文本文件。")
                            for member in names:
                                if not member.lower().endswith(".txt"):
                                    raise ToolboxError(500, "corrupted_output", "批量提取结果包内包含非文本条目，已放弃。")
                except ToolboxError:
                    raise
                except zipfile.BadZipFile:
                    raise ToolboxError(500, "corrupted_output", "生成的压缩包结果校验失败，请重试。")
            elif base_mime == "text/plain" and spec.code in ("pdf_text", "ocr_text"):
                raw_text = res.output_path.read_text(encoding="utf-8", errors="replace").strip()
                if not raw_text:
                    if spec.code == "pdf_text":
                        raise ToolboxError(
                            422,
                            "no_text_layer",
                            "所选页面未检测到可提取的文字层，扫描件请使用“扫描件转文字”。",
                        )
                    raise ToolboxError(
                        422,
                        "no_text_recognized",
                        "未能从文件中识别出有效文字，请检查文件清晰度。",
                    )

        return page_count, item_count

    def _stage_result_to_api_ready(self, job: JobRecord, src_path: Path) -> Path:
        """若启用了独立 API 私有待取区，将结果安全复制到 API 私有区并原子发布，彻底隔离引擎区。"""
        api_root = self.cleanup._explicit_zones.get("api")
        if api_root is None:
            return src_path
        try:
            src_resolved = src_path.resolve()
            api_resolved = api_root.resolve()
            if str(src_resolved).startswith(str(api_resolved)):
                return src_path
        except OSError:
            pass

        size = src_path.stat().st_size
        # 待取副本占独立槽，源件在回收前仍计在运行区内。
        if not self._has_ready_slot() or size > shutil.disk_usage(api_root).free:
            raise ToolboxError(503, "spool_full", "待取区剩余空间不足，请稍后重试。")
        if size > self.limits.spool_ready_slot_bytes:
            raise ToolboxError(
                413,
                "output_size_exceeded",
                f"输出文件超过单个待取槽位 {self.limits.spool_ready_slot_bytes // (1024 * 1024)} MiB 上限，已放弃并清理。",
            )
        tmp_dir = api_root / "ready" / f"{job.job_id}.tmp"
        final_dir = api_root / "ready" / job.job_id
        self.cleanup._safe_remove(tmp_dir)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        dest_file = tmp_dir / src_path.name
        with src_path.open("rb") as src, dest_file.open("xb") as dest:
            while chunk := src.read(256 * 1024):
                if self._remaining_process_seconds(job) <= 0:
                    raise ToolboxError(408, "process_timeout", "结果交接超时，请重试。")
                dest.write(chunk)
        if self._remaining_process_seconds(job) <= 0:
            raise ToolboxError(408, "process_timeout", "结果交接超时，请重试。")
        self.cleanup._safe_remove(final_dir)
        tmp_dir.rename(final_dir)
        return final_dir / src_path.name

    def _apply_execution_result(self, job: JobRecord, res: ExecutionResult) -> None:
        if job.status != "processing" or job.dispatch is not None:
            return

        if not res.ok:
            self._terminate_job(
                job,
                "failed",
                res.error_code or "processing_failed",
                res.error_message or "文件处理失败。",
                file_index=res.file_index,
                page_number=res.page_number,
            )
            return

        if res.output_bytes > self.limits.max_output_bytes:
            self._terminate_job(
                job,
                "failed",
                "output_size_exceeded",
                f"输出文件超过 {self.limits.max_output_bytes // (1024 * 1024)} MiB 上限，已放弃并清理。",
            )
            return

        spec = ALL_OPERATIONS[job.operation]
        try:
            page_count, item_count = self._inspect_result_metadata(
                res,
                spec,
                job=job,
                expected_item_count=(job.input_file_count if spec.code == "office_batch" and job.input_file_count > 0 else None),
            )
            final_output_path = (
                self._stage_result_to_api_ready(job, res.output_path)
                if res.output_path is not None and res.output_path.is_file()
                else res.output_path
            )
        except OSError:
            self._terminate_job(job, "failed", "spool_full", "待取区写入失败，请稍后重试。")
            return
        except ToolboxError as exc:
            self._terminate_job(
                job,
                "expired" if exc.code == "process_timeout" else "failed",
                exc.code,
                exc.message,
                file_index=exc.file_index,
                page_number=exc.page_number,
            )
            return

        # 结果就绪后立即删除各区原件与中间工作目录；若已迁入 API 私有待取区，一并清空引擎 ready
        staged_to_api = self.cleanup._explicit_zones.get("api") is not None
        for jid in (job.job_id, *job.sub_job_ids):
            if not self.cleanup.purge_job_inputs(jid, include_engine_ready=staged_to_api):
                self._terminate_job(job, "failed", "cleanup_failed", "原件清理失败，已停止发布结果。")
                return

        now = self._mono()
        if job.process_deadline_mono is not None and now >= job.process_deadline_mono:
            self._terminate_job(job, "expired", "process_timeout", "处理超时，请分批重试。")
            return
        job.status = "ready"
        job.stage = "ready"
        job.output_path = final_output_path
        job.output_mime = res.output_mime
        job.output_extension = res.output_extension
        job.output_bytes = res.output_bytes
        job.output_pages = page_count
        job.output_items = item_count
        if res.warnings:
            job.warnings.extend(res.warnings)
        job.result_expires_mono = min(
            now + self.limits.result_ttl_seconds,
            job.max_deadline_mono,
        )

        if self._active_job_id == job.job_id:
            self._active_job_id = None
        if job.job_id not in self._ready_job_ids:
            self._ready_job_ids.append(job.job_id)

        logger.info(
            "job_ready job=%s op=%s size=%s duration_ms=%d",
            job.job_id[:8],
            job.operation,
            size_bucket(res.output_bytes),
            int((now - job.created_mono) * 1000),
        )
        self._promote_waiting()

    def tick(self) -> None:
        """推进在途结果轮询、超时回收与周期性兜底清理。"""
        with self._lock:
            now = self._mono()

            # 包括已消费的下载和等待任务。失败后即使浏览器离开也能重试。
            for job in list(self._jobs.values()):
                if job.status in ("cancelling", "cleanup_failed"):
                    self._try_complete_cancelling(job)

            # 1. 轮询当前正在执行的任务结果与超时
            if self._active_job_id is not None:
                active = self._jobs.get(self._active_job_id)
                if active is None or (active.status in TERMINAL_STATUSES and active.cleanup_confirmed):
                    self._active_job_id = None
                elif active.status == "upload_ready":
                    if (
                        active.upload_deadline_mono is not None
                        and now >= active.upload_deadline_mono
                    ) or now >= active.max_deadline_mono:
                        self._terminate_job(active, "expired", "upload_timeout", "上传窗口已过期，请重新提交。")
                elif active.status == "processing":
                    if active.process_deadline_mono is not None and now >= active.process_deadline_mono:
                        self._terminate_job(active, "expired", "process_timeout", "处理超时，已请求停止。")
                    elif active.pipeline is not None:
                        self._poll_mixed_pipeline(active)
                    else:
                        res = self._poll_step(active, active.job_id)
                        if res is not None:
                            self._apply_execution_result(active, res)

            # 2. 检查等待队列超时
            for jid in list(self._waiting_queue):
                job = self._jobs.get(jid)
                if job is None:
                    self._waiting_queue.remove(jid)
                    continue
                if now >= job.wait_deadline_mono or now >= job.max_deadline_mono:
                    self._terminate_job(job, "expired", "wait_timeout", "排队等候超时，请重新提交。")

            # 3. 检查待取结果过期（正在流式下载的不中途强删，下载结束时销毁）
            for jid in list(self._ready_job_ids):
                job = self._jobs.get(jid)
                if job is None:
                    self._ready_job_ids.remove(jid)
                    continue
                if job.downloading:
                    continue
                if (
                    job.result_expires_mono is not None and now >= job.result_expires_mono
                ) or now >= job.max_deadline_mono:
                    self._terminate_job(job, "expired", "result_expired", "结果已超过保留时间并自动清理。")

            # 4. 推进等待队列
            self._promote_waiting()

            # 5. 每 30 秒兜底巡检无主文件（保留所有在途主任务与子任务目录）
            if now - self._last_sweep_mono >= self.limits.cleanup_interval_seconds:
                self._last_sweep_mono = now
                active_ids: list[str] = []
                for jid, j in self._jobs.items():
                    if j.status in ACTIVE_COUNT_STATUSES:
                        active_ids.append(jid)
                        active_ids.extend(j.sub_job_ids)
                self.cleanup.sweep_orphans(active_ids)
                if self._has_cleanup_failed_jobs():
                    self.cleanup.mark_failed()

            # 6. 淘汰过久的终态内存记录（保留 30 分钟便于前端查到已清理/过期状态）
            stale_records = [
                jid
                for jid, j in self._jobs.items()
                if j.status in TERMINAL_STATUSES and now - j.created_mono > 1800
            ]
            for jid in stale_records:
                self._jobs.pop(jid, None)
