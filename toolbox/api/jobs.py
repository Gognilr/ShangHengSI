"""匿名工具箱 PDF 任务调度与状态机。

状态流转：
  waiting -> upload_ready -> processing -> ready -> cleaned
  任意阶段发生超限、失败、取消、过期均立即释放槽位、销毁文件与口令，转入终态且不得复活。
"""
from __future__ import annotations

import hmac
import logging
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .cleanup import CleanupManager
from .limits import (
    OPERATIONS,
    OperationSpec,
    RateLimiter,
    ToolboxLimits,
    inspect_image_bytes,
    inspect_pdf_bytes,
    size_bucket,
)
from .spool_client import ExecutionResult, PdfExecutor

logger = logging.getLogger("toolbox.jobs")


class ToolboxError(Exception):
    """统一业务异常，携带 HTTP 状态码、机器可读错误分类与中文提示。"""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


TERMINAL_STATUSES = frozenset({"failed", "cancelled", "expired", "cleaned"})
ACTIVE_COUNT_STATUSES = frozenset({"waiting", "upload_ready", "processing", "ready"})


@dataclass
class JobRecord:
    job_id: str
    job_token: str
    session_id: str
    client_ip: str
    operation: str
    status: str  # waiting | upload_ready | processing | ready | failed | cancelled | expired | cleaned
    file_count_estimate: int
    total_bytes_estimate: int
    created_mono: float
    created_wall: float
    wait_deadline_mono: float
    max_deadline_mono: float
    upload_deadline_mono: float | None = None
    process_started_mono: float | None = None
    result_expires_mono: float | None = None

    input_bytes: int = 0
    input_pages: int = 0
    output_path: Path | None = None
    output_mime: str = ""
    output_extension: str = ""
    output_bytes: int = 0
    output_pages: int | None = None
    error_code: str = ""
    error_message: str = ""
    downloading: bool = False


def _iso_from_wall(wall_ts: float | None) -> str | None:
    if wall_ts is None:
        return None
    return datetime.fromtimestamp(wall_ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


class JobManager:
    """单进程内存调度器：严格控制并发、配额、归属隔离与确定性清理。"""

    def __init__(
        self,
        limits: ToolboxLimits,
        cleanup: CleanupManager,
        executor: PdfExecutor,
        mono_clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.limits = limits
        self.cleanup = cleanup
        self.executor = executor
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

    def pdf_service_status(self) -> tuple[bool, str | None]:
        """返回 (是否可用, 暂停原因)。"""
        if self.cleanup.degraded:
            return False, "临时空间清理异常，PDF 内网处理已暂停接单，请稍后再试。"
        if not self.executor.is_healthy():
            return False, "PDF 内网处理服务暂不可用，CAD 看图与发票打印仍可在本机使用。"
        return True, None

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
        while self._active_job_id is None and self._has_ready_slot() and self._waiting_queue:
            next_id = self._waiting_queue.popleft()
            job = self._jobs.get(next_id)
            if job is None or job.status != "waiting":
                continue
            if now >= job.wait_deadline_mono or now >= job.max_deadline_mono:
                self._terminate_job(job, "expired", "wait_timeout", "排队等候超时，请重新提交。")
                continue
            job.status = "upload_ready"
            job.upload_deadline_mono = min(
                now + self.limits.upload_window_seconds,
                job.max_deadline_mono,
            )
            self._active_job_id = job.job_id
            break

    def _terminate_job(
        self,
        job: JobRecord,
        new_status: str,
        error_code: str = "",
        error_message: str = "",
    ) -> None:
        """将任务转为终态并立即释放所有槽位与清理文件。"""
        if job.status in TERMINAL_STATUSES:
            return
        prev_status = job.status
        job.status = new_status
        job.error_code = error_code
        job.error_message = error_message
        job.output_path = None

        if self._active_job_id == job.job_id:
            self._active_job_id = None
        if job.job_id in self._waiting_queue:
            try:
                self._waiting_queue.remove(job.job_id)
            except ValueError:
                pass
        if job.job_id in self._ready_job_ids:
            self._ready_job_ids.remove(job.job_id)

        cleaned = self.cleanup.cleanup_job(job.job_id, cancel_callback=self.executor.cancel)
        duration_ms = int((self._mono() - job.created_mono) * 1000)
        logger.info(
            "job_terminated job=%s op=%s prev=%s status=%s size=%s duration_ms=%d cleanup_ok=%s",
            job.job_id[:8],
            job.operation,
            prev_status,
            new_status,
            size_bucket(job.input_bytes or job.total_bytes_estimate),
            duration_ms,
            cleaned,
        )
        self._promote_waiting()

    def create_job(
        self,
        session_id: str,
        client_ip: str,
        operation: str,
        file_count: int,
        total_bytes_estimate: int,
    ) -> tuple[JobRecord, str]:
        """预约处理槽位，此时不接收文件内容。"""
        with self._lock:
            self.tick()

            available, reason = self.pdf_service_status()
            if not available:
                raise ToolboxError(503, "pdf_service_unavailable", reason or "PDF 服务暂不可用。")

            spec = OPERATIONS.get(operation)
            if spec is None:
                raise ToolboxError(400, "unsupported_operation", "不支持的 PDF 操作类型。")

            if file_count < spec.min_files or file_count > min(spec.max_files, self.limits.max_batch_files):
                raise ToolboxError(
                    400,
                    "file_count_exceeded",
                    f"该操作支持 {spec.min_files} 至 {min(spec.max_files, self.limits.max_batch_files)} 个文件。",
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

            # 检查运行区可用空间估算
            if self.cleanup.disk_usage_bytes() + total_bytes_estimate > self.limits.spool_run_bytes + (
                self.limits.spool_ready_slots * self.limits.spool_ready_slot_bytes
            ):
                raise ToolboxError(503, "spool_full", "临时处理空间已满，请稍后再试。")

            now_mono = self._mono()
            now_wall = self._wall()
            can_start_now = self._active_job_id is None and self._has_ready_slot()

            if not can_start_now and len(self._waiting_queue) >= self.limits.global_waiting_slots:
                raise ToolboxError(429, "queue_full", "当前排队人数已满，请稍后重试。")

            job_id = secrets.token_hex(16)
            job_token = secrets.token_urlsafe(32)
            max_deadline = now_mono + self.limits.max_job_lifetime_seconds

            record = JobRecord(
                job_id=job_id,
                job_token=job_token,
                session_id=session_id,
                client_ip=client_ip,
                operation=operation,
                status="upload_ready" if can_start_now else "waiting",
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

    def _validate_and_inspect_files(
        self,
        spec: OperationSpec,
        files: list[tuple[str, bytes]],
        params: dict[str, Any],
        secrets_payload: dict[str, str] | None,
    ) -> tuple[int, int]:
        """按实收字节核限、检查文件格式、页数、像素及电子签章只读约束。"""
        if len(files) < spec.min_files or len(files) > min(spec.max_files, self.limits.max_batch_files):
            raise ToolboxError(400, "file_count_exceeded", "实际上传文件数量不在允许范围内。")

        total_bytes = 0
        total_pages = 0
        total_pixels = 0

        for idx, (ext, content) in enumerate(files):
            size = len(content)
            if size <= 0:
                raise ToolboxError(400, "unsupported_file", "不允许上传空文件。")
            if size > self.limits.max_single_file_bytes:
                raise ToolboxError(
                    413,
                    "single_file_too_large",
                    f"单个文件不能超过 {self.limits.max_single_file_bytes // (1024 * 1024)} MiB。",
                )
            total_bytes += size
            if total_bytes > self.limits.max_batch_bytes:
                raise ToolboxError(
                    413,
                    "batch_size_exceeded",
                    f"单批实收文件总大小不能超过 {self.limits.max_batch_bytes // (1024 * 1024)} MiB。",
                )

            expect_pdf = spec.input_kind == "pdf" or (
                spec.input_kind == "pdf_optional_image" and idx == 0
            )
            if expect_pdf:
                try:
                    info = inspect_pdf_bytes(content)
                except ValueError:
                    raise ToolboxError(400, "unsupported_file", "仅支持有效的 PDF 文件。")

                if info.is_signed and spec.modifies_pdf:
                    raise ToolboxError(
                        422,
                        "signed_pdf_readonly",
                        "该 PDF 包含电子签章，为保护签章有效性仅支持只读操作，不支持改写。",
                    )
                if info.is_encrypted and spec.code != "remove_password":
                    raise ToolboxError(
                        422,
                        "encrypted_pdf_requires_decrypt",
                        "该 PDF 已加密保护，请先使用本人已知口令解密后再处理。",
                    )
                total_pages += info.page_count
                if total_pages > self.limits.max_batch_pages:
                    raise ToolboxError(
                        413,
                        "page_limit_exceeded",
                        f"单批 PDF 总页数不能超过 {self.limits.max_batch_pages} 页。",
                    )
            else:
                try:
                    img_info = inspect_image_bytes(content, self.limits)
                except ValueError as exc:
                    if str(exc) == "image_pixels_exceeded":
                        raise ToolboxError(
                            413,
                            "image_pixels_exceeded",
                            "单张图片像素超过 2,400 万上限，请缩放后重试。",
                        )
                    raise ToolboxError(400, "unsupported_file", "仅支持有效的 JPEG 或 PNG 图片。")
                total_pixels += img_info.pixels
                if total_pixels > self.limits.max_total_image_pixels:
                    raise ToolboxError(
                        413,
                        "image_total_pixels_exceeded",
                        "本批图片总像素超过 1 亿上限，请减少图片数量或分辨率。",
                    )

        # 口令必填检查
        if spec.uses_password:
            pwd = (secrets_payload or {}).get("password", "")
            if not pwd:
                raise ToolboxError(400, "password_required", "请输入口令后再提交。")
            if len(pwd) > 256:
                raise ToolboxError(400, "invalid_params", "口令长度超出限制。")

        # 旋转角度检查
        if spec.code == "rotate":
            angle = params.get("angle")
            if angle not in (90, 180, 270, -90, -180, -270):
                raise ToolboxError(400, "invalid_params", "旋转角度必须为 90° 的倍数。")

        return total_bytes, total_pages

    def upload_input(
        self,
        job_id: str,
        session_id: str,
        job_token: str,
        files: list[tuple[str, bytes]],
        params: dict[str, Any],
        secrets_payload: dict[str, str] | None = None,
    ) -> JobRecord:
        """在获得 upload_ready 槽位后上传实际文件并派发到断网 PDF 适配器。"""
        with self._lock:
            self.tick()
            job = self._require_owner(job_id, session_id, job_token)

            if job.status != "upload_ready":
                raise ToolboxError(
                    409,
                    "invalid_job_state",
                    "当前任务未处于可上传状态，请先等待排队或重新发起。",
                )

            spec = OPERATIONS[job.operation]
            try:
                total_bytes, total_pages = self._validate_and_inspect_files(
                    spec, files, params, secrets_payload
                )
                if not self._rate.check_and_record_bytes(job.client_ip, total_bytes):
                    raise ToolboxError(
                        429,
                        "ip_bandwidth_exceeded",
                        "当前网络 10 分钟内累计上传流量已达 300 MiB 上限，请稍后再试。",
                    )
            except ToolboxError as exc:
                self._terminate_job(job, "failed", exc.code, exc.message)
                raise

            job.input_bytes = total_bytes
            job.input_pages = total_pages
            job.status = "processing"
            job.process_started_mono = self._mono()

            try:
                self.executor.submit(
                    job_id=job.job_id,
                    operation=job.operation,
                    params=params,
                    files=files,
                    secrets_payload=secrets_payload,
                )
            except Exception:
                self._terminate_job(job, "failed", "submit_failed", "派发 PDF 处理任务失败，请重试。")
                raise ToolboxError(503, "submit_failed", "派发 PDF 处理任务失败，请重试。")

            return job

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

        result_summary: dict[str, Any] | None = None
        if job.status == "ready":
            result_summary = {
                "output_mime": job.output_mime,
                "output_extension": job.output_extension,
                "output_bytes": job.output_bytes,
                "input_bytes": job.input_bytes,
                "page_count": job.output_pages,
            }
            if job.operation == "compress":
                result_summary["compression_reduced"] = job.output_bytes < job.input_bytes

        error_info: dict[str, str] | None = None
        if job.error_code:
            error_info = {"code": job.error_code, "message": job.error_message}

        return {
            "job_id": job.job_id,
            "operation": job.operation,
            "status": job.status,
            "queue_position": queue_position,
            "remaining_seconds": remaining_seconds,
            "created_at": _iso_from_wall(job.created_wall),
            "wait_deadline": _iso_from_wall(self._to_wall(job.wait_deadline_mono))
            if job.status == "waiting"
            else None,
            "upload_deadline": _iso_from_wall(self._to_wall(job.upload_deadline_mono))
            if job.status == "upload_ready"
            else None,
            "result_expires_at": _iso_from_wall(self._to_wall(job.result_expires_mono))
            if job.status == "ready"
            else None,
            "max_deadline": _iso_from_wall(self._to_wall(job.max_deadline_mono)),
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
            job.downloading = False
            self._terminate_job(job, "cleaned")

    def cancel_job(self, job_id: str, session_id: str, job_token: str) -> dict[str, Any]:
        """主动取消或删除结果，立即停止处理并清理。"""
        with self._lock:
            self.tick()
            job = self._require_owner(job_id, session_id, job_token)
            if job.status not in TERMINAL_STATUSES:
                self._terminate_job(job, "cancelled", "cancelled_by_user", "任务已取消并清理。")
            return self.serialize_job(job)

    def _apply_execution_result(self, job: JobRecord, res: ExecutionResult) -> None:
        if not res.ok:
            self._terminate_job(
                job,
                "failed",
                res.error_code or "processing_failed",
                res.error_message or "PDF 处理失败。",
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

        # 结果就绪后立即删除原件与中间工作目录，仅保留 ready/{job_id}
        self.cleanup.purge_job_inputs(job.job_id)

        now = self._mono()
        job.status = "ready"
        job.output_path = res.output_path
        job.output_mime = res.output_mime
        job.output_extension = res.output_extension
        job.output_bytes = res.output_bytes
        job.output_pages = res.page_count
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

            # 1. 轮询当前正在执行的任务结果与超时
            if self._active_job_id is not None:
                active = self._jobs.get(self._active_job_id)
                if active is None or active.status in TERMINAL_STATUSES:
                    self._active_job_id = None
                elif active.status == "upload_ready":
                    if (
                        active.upload_deadline_mono is not None
                        and now >= active.upload_deadline_mono
                    ) or now >= active.max_deadline_mono:
                        self._terminate_job(active, "expired", "upload_timeout", "上传窗口已过期，请重新提交。")
                elif active.status == "processing":
                    res = self.executor.poll(active.job_id)
                    if res is not None:
                        self._apply_execution_result(active, res)
                    elif (
                        active.process_started_mono is not None
                        and now - active.process_started_mono >= self.limits.process_timeout_seconds
                    ) or now >= active.max_deadline_mono:
                        self._terminate_job(active, "expired", "process_timeout", "PDF 处理超时，已终止并清理。")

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

            # 5. 每 30 秒兜底巡检无主文件
            if now - self._last_sweep_mono >= self.limits.cleanup_interval_seconds:
                self._last_sweep_mono = now
                active_ids = [
                    jid for jid, j in self._jobs.items() if j.status in ACTIVE_COUNT_STATUSES
                ]
                self.cleanup.sweep_orphans(active_ids)

            # 6. 淘汰过久的终态内存记录（保留 30 分钟便于前端查到已清理/过期状态）
            stale_records = [
                jid
                for jid, j in self._jobs.items()
                if j.status in TERMINAL_STATUSES and now - j.created_mono > 1800
            ]
            for jid in stale_records:
                self._jobs.pop(jid, None)
