"""商衡 SI 匿名工具箱独立 API 服务。

前缀固定为 /api/toolbox/v1。
不连接商衡主站数据库、文件卷、会话体系、模型网关或远程协助接口。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from fastapi import FastAPI, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .cleanup import CleanupManager
from .jobs import JobManager, ToolboxError
from .limits import ALL_OPERATIONS, ToolboxLimits
from .spool_client import (
    EngineExecutor,
    PdfExecutor,
    SecretBroker,
    build_default_engine_clients,
    resolve_spool_zones,
)

API_PREFIX = "/api/toolbox/v1"
SESSION_COOKIE_NAME = "si_tb_sid"
JOB_TOKEN_HEADER = "X-Toolbox-Job-Token"
CLIENT_VERSION_HEADER = "X-Toolbox-Client-Version"


class CreateJobRequest(BaseModel):
    operation: str = Field(..., min_length=1, max_length=64)
    file_count: int = Field(..., ge=1, le=30)
    total_bytes_estimate: int = Field(..., ge=1)
    # 混合合并可选传入有序输入类别（如 ["docx", "pdf", "jpg"]），仅用于收件前核对依赖，禁止携带文件名或正文
    input_kinds: list[str] | None = Field(default=None, max_length=30)


class AnonymousSessionSigner:
    """进程内临时签名器，只签发和验证工具箱匿名短会话，不关联任何主站账号。"""

    def __init__(
        self,
        ttl_seconds: int = 3600,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._key = secrets.token_bytes(32)
        self._ttl = ttl_seconds
        self._wall = wall_clock

    def issue(self) -> tuple[str, str]:
        sid = secrets.token_hex(16)
        return sid, self.sign(sid)

    def sign(self, sid: str) -> str:
        exp = int(self._wall()) + self._ttl
        body = f"{sid}.{exp}"
        sig = hmac.new(self._key, body.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{body}.{sig}"

    def verify(self, raw_cookie: str | None) -> str | None:
        if not raw_cookie:
            return None
        parts = raw_cookie.split(".")
        if len(parts) != 3:
            return None
        sid, exp_raw, sig = parts
        if len(sid) != 32:
            return None
        try:
            exp = int(exp_raw)
        except ValueError:
            return None
        if int(self._wall()) > exp:
            return None
        expected = hmac.new(self._key, f"{sid}.{exp_raw}".encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return None
        return sid


def _client_ip(request: Request, trust_proxy_headers: bool) -> str:
    """提取限流用客户端 IP：仅信任网关覆写的 X-Real-IP，忽略客户端可伪造的 X-Forwarded-For。"""
    if trust_proxy_headers:
        xri = request.headers.get("x-real-ip", "").strip()
        if xri:
            return xri
    if request.client and request.client.host:
        return request.client.host
    return "127.0.0.1"


def _set_session_cookie(
    response: Response,
    cookie_value: str,
    max_age: int,
    secure: bool,
) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=cookie_value,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=secure,
        path=API_PREFIX,
    )


async def _read_upload_bounded(upload: UploadFile, max_bytes: int) -> bytes:
    """分块读取上传内容，超过单件硬上限立即中止，避免内存被巨型请求撑爆。"""
    chunks: list[bytes] = []
    total = 0
    chunk_size = 256 * 1024
    while True:
        chunk = await upload.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ToolboxError(
                413,
                "single_file_too_large",
                f"单个文件不能超过 {max_bytes // (1024 * 1024)} MiB。",
            )
        chunks.append(chunk)
    return b"".join(chunks)


class _ResponseHeaders:
    """直接修饰响应头，不经额外响应流中转，保留断流信号。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
                headers["Pragma"] = "no-cache"
                headers["X-Content-Type-Options"] = "nosniff"
            await send(message)

        await self.app(scope, receive, with_headers)


class _DownloadResponse(StreamingResponse):
    """领取后由整个 ASGI 响应持有文件，首块发送前失败也必须回收。"""

    def __init__(self, path: Path, on_finish: Callable[[], None], **kwargs: Any) -> None:
        self.path = path
        self.on_finish = on_finish
        super().__init__(self._chunks(), **kwargs)

    async def _chunks(self) -> AsyncIterator[bytes]:
        with self.path.open("rb") as fh:
            while data := fh.read(256 * 1024):
                yield data

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                await self.body_iterator.aclose()
            finally:
                self.on_finish()


def create_app(
    *,
    spool_dir: Path | None = None,
    limits: ToolboxLimits | None = None,
    executor: PdfExecutor | None = None,
    executors: dict[str, EngineExecutor] | None = None,
    mono_clock: Callable[[], float] = time.monotonic,
    wall_clock: Callable[[], float] = time.time,
    cookie_secure: bool | None = None,
    trust_proxy_headers: bool = True,
    enable_background_ticker: bool = True,
) -> FastAPI:
    cfg_limits = limits or ToolboxLimits.from_env()
    cfg_spool = Path(spool_dir or os.environ.get("TOOLBOX_SPOOL_DIR", "/spool"))
    cfg_secure = (
        cookie_secure
        if cookie_secure is not None
        else os.environ.get("TOOLBOX_COOKIE_SECURE", "1") != "0"
    )

    zone_dirs = resolve_spool_zones(cfg_spool) if spool_dir is None else {}
    pdf_zone = zone_dirs.get("pdf", cfg_spool)

    cleanup_mgr = CleanupManager(
        spool_dir=cfg_spool,
        orphan_max_age_seconds=cfg_limits.orphan_max_age_seconds,
        clock=wall_clock,
        zone_dirs=zone_dirs or None,
    )
    secret_broker = SecretBroker(
        socket_path=pdf_zone / "ipc" / "secret.sock",
        clock=mono_clock,
    )
    engine_clients = build_default_engine_clients(
        spool_dir=cfg_spool,
        secret_broker=secret_broker,
        pdf_executor=executor,
        clock=wall_clock,
        zone_dirs=zone_dirs or None,
    )
    if executors:
        engine_clients.update(executors)
    pdf_executor = engine_clients["pdf"]

    job_mgr = JobManager(
        limits=cfg_limits,
        cleanup=cleanup_mgr,
        executor=pdf_executor,
        executors=engine_clients,
        mono_clock=mono_clock,
        wall_clock=wall_clock,
    )
    signer = AnonymousSessionSigner(
        ttl_seconds=cfg_limits.session_ttl_seconds,
        wall_clock=wall_clock,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # 启动时先清空无主残留，再启动口令通道与定时巡检
        cleanup_mgr.startup_purge()
        if executor is None and executors is None:
            secret_broker.start()
        stop_event = asyncio.Event()
        ticker_task: asyncio.Task[None] | None = None

        if enable_background_ticker:
            async def _ticker() -> None:
                while not stop_event.is_set():
                    try:
                        job_mgr.tick()
                    except Exception:
                        pass
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue

            ticker_task = asyncio.create_task(_ticker())

        try:
            yield
        finally:
            stop_event.set()
            if ticker_task is not None:
                ticker_task.cancel()
                try:
                    await ticker_task
                except asyncio.CancelledError:
                    pass
            secret_broker.stop()
            cleanup_mgr.startup_purge()

    app = FastAPI(
        title="商衡 SI 匿名工具箱 API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    # 挂载实例便于测试与运维检查
    app.state.job_manager = job_mgr
    app.state.cleanup_manager = cleanup_mgr
    app.state.secret_broker = secret_broker
    app.state.limits = cfg_limits

    app.add_middleware(_ResponseHeaders)

    @app.exception_handler(ToolboxError)
    async def handle_toolbox_error(_request: Request, exc: ToolboxError):
        err_body: dict[str, Any] = {"code": exc.code, "message": exc.message}
        if exc.file_index is not None:
            err_body["file_index"] = exc.file_index
        if exc.page_number is not None:
            err_body["page_number"] = exc.page_number
        return JSONResponse(status_code=exc.status_code, content={"error": err_body})

    @app.get(f"{API_PREFIX}/health")
    def health() -> dict[str, Any]:
        pdf_ok, reason = job_mgr.pdf_service_status()
        engines = job_mgr.all_engine_statuses()
        return {
            "status": "ok" if not cleanup_mgr.degraded else "degraded",
            "pdf_available": pdf_ok,
            "cleanup_degraded": cleanup_mgr.degraded,
            "reason": reason,
            "engines": engines,
        }

    @app.get(f"{API_PREFIX}/capabilities")
    def capabilities(
        request: Request,
        response: Response,
        api_version: int | None = Query(default=None, ge=1, le=2),
        client_version: str | None = Header(default=None, alias=CLIENT_VERSION_HEADER),
    ) -> dict[str, Any]:
        sid = signer.verify(request.cookies.get(SESSION_COOKIE_NAME))
        if sid is None:
            sid, signed = signer.issue()
        else:
            signed = signer.sign(sid)
        _set_session_cookie(response, signed, cfg_limits.session_ttl_seconds, cfg_secure)

        # 旧前端不传版本参数时默认返回 api_version=1（仅原 12 项），避免旧界面渲染未适配的新操作；
        # TB2-04 新静态包通过 ?api_version=2 或 X-Toolbox-Client-Version: 2 获取完整已安装能力表。
        effective_version = 1
        if api_version == 2 or (client_version and client_version.strip() == "2"):
            effective_version = 2

        pdf_ok, reason = job_mgr.pdf_service_status()
        engines = job_mgr.all_engine_statuses()

        ops_payload: list[dict[str, Any]] = []
        for spec in ALL_OPERATIONS.values():
            if effective_version == 1:
                if not spec.legacy_v1:
                    continue
            else:
                if not spec.implemented:
                    continue
                # 未安装引擎的能力不在首页占位
                if spec.engine != "mixed" and not engines.get(spec.engine, {}).get("installed", False):
                    continue
                if spec.engine == "mixed" and not engines.get("pdf", {}).get("installed", False):
                    continue
            cap_detail = job_mgr.operation_capability_details(spec)
            ops_payload.append(
                spec.to_capability_dict(
                    available=cap_detail["available"],
                    reason=cap_detail["reason"],
                    availability=cap_detail["availability"],
                    available_extensions=cap_detail["available_extensions"],
                    conditional_engines=cap_detail["conditional_engines"],
                    partial_reason=cap_detail["partial_reason"],
                )
            )

        return {
            "api_version": effective_version,
            "service": {
                "pdf_available": pdf_ok,
                "pdf_unavailable_reason": reason,
                "office_available": bool(engines["office"]["available"]),
                "ocr_available": bool(engines["ocr"]["available"]),
                "cleanup_degraded": cleanup_mgr.degraded,
            },
            "engines": engines,
            "session": {
                "cookie_name": SESSION_COOKIE_NAME,
                "job_token_header": JOB_TOKEN_HEADER,
                "ttl_seconds": cfg_limits.session_ttl_seconds,
            },
            "operations": ops_payload,
            "limits": cfg_limits.to_capabilities_dict(),
        }

    @app.post(f"{API_PREFIX}/jobs", status_code=201)
    def create_job(
        payload: CreateJobRequest,
        request: Request,
        response: Response,
    ) -> dict[str, Any]:
        sid = signer.verify(request.cookies.get(SESSION_COOKIE_NAME))
        if sid is None:
            sid, signed = signer.issue()
        else:
            signed = signer.sign(sid)
        _set_session_cookie(response, signed, cfg_limits.session_ttl_seconds, cfg_secure)

        ip = _client_ip(request, trust_proxy_headers)
        record, job_token = job_mgr.create_job(
            session_id=sid,
            client_ip=ip,
            operation=payload.operation,
            file_count=payload.file_count,
            total_bytes_estimate=payload.total_bytes_estimate,
            input_kinds=payload.input_kinds,
        )
        data = job_mgr.serialize_job(record)
        data["job_token"] = job_token
        return data

    @app.post(f"{API_PREFIX}/jobs/{{job_id}}/input")
    async def upload_job_input(
        job_id: str,
        request: Request,
        files: list[UploadFile] = File(...),
        params: str = Form(default="{}"),
        password: str | None = Form(default=None),
        owner_password: str | None = Form(default=None),
        job_token: str | None = Header(default=None, alias=JOB_TOKEN_HEADER),
    ) -> dict[str, Any]:
        sid = signer.verify(request.cookies.get(SESSION_COOKIE_NAME))
        if sid is None or not job_token:
            raise ToolboxError(404, "job_not_found", "任务不存在或已过期。")

        try:
            parsed_params = json.loads(params) if params else {}
            if not isinstance(parsed_params, dict):
                raise ValueError("params must be dict")
        except ValueError:
            raise ToolboxError(400, "invalid_params", "操作参数格式不正确。")

        # 拒绝参数中携带任意 URL、路径、过滤器或脚本字段
        for forbidden_key in ("url", "file_path", "path", "callback", "webhook", "engine", "filter", "script", "pipeline"):
            if forbidden_key in parsed_params:
                raise ToolboxError(400, "invalid_params", "包含不允许的参数字段。")

        loaded_files: list[tuple[str, bytes]] = []
        running_total = 0
        for up in files:
            content = await _read_upload_bounded(up, cfg_limits.max_single_file_bytes)
            running_total += len(content)
            if running_total > cfg_limits.max_batch_bytes:
                raise ToolboxError(
                    413,
                    "batch_size_exceeded",
                    f"单批实收文件总大小不能超过 {cfg_limits.max_batch_bytes // (1024 * 1024)} MiB。",
                )
            ext = Path(up.filename or "file.bin").suffix or ".bin"
            loaded_files.append((ext, content))

        secrets_payload: dict[str, str] | None = None
        if password is not None or owner_password is not None:
            secrets_payload = {}
            if password is not None:
                secrets_payload["password"] = password
            if owner_password is not None:
                secrets_payload["owner_password"] = owner_password

        record = job_mgr.upload_input(
            job_id=job_id,
            session_id=sid,
            job_token=job_token,
            files=loaded_files,
            params=parsed_params,
            secrets_payload=secrets_payload,
        )
        return job_mgr.serialize_job(record)

    @app.get(f"{API_PREFIX}/jobs/{{job_id}}")
    def get_job(
        job_id: str,
        request: Request,
        job_token: str | None = Header(default=None, alias=JOB_TOKEN_HEADER),
    ) -> dict[str, Any]:
        sid = signer.verify(request.cookies.get(SESSION_COOKIE_NAME))
        if sid is None or not job_token:
            raise ToolboxError(404, "job_not_found", "任务不存在或已过期。")
        return job_mgr.get_job(job_id=job_id, session_id=sid, job_token=job_token)

    @app.get(f"{API_PREFIX}/jobs/{{job_id}}/result")
    async def download_result(
        job_id: str,
        request: Request,
        job_token: str | None = Header(default=None, alias=JOB_TOKEN_HEADER),
    ) -> StreamingResponse:
        sid = signer.verify(request.cookies.get(SESSION_COOKIE_NAME))
        if sid is None or not job_token:
            raise ToolboxError(404, "job_not_found", "任务不存在或已过期。")

        out_path, out_mime, out_ext = job_mgr.begin_download(
            job_id=job_id,
            session_id=sid,
            job_token=job_token,
        )
        safe_ext = out_ext if out_ext.startswith(".") else f".{out_ext}"
        download_name = f"toolbox-result-{job_id[:8]}{safe_ext}"
        headers = {
            "Content-Disposition": f'attachment; filename="{download_name}"',
            "Cache-Control": "no-store, no-cache, must-revalidate",
        }
        return _DownloadResponse(
            out_path, lambda: job_mgr.finish_download(job_id),
            media_type=out_mime,
            headers=headers,
        )

    @app.delete(f"{API_PREFIX}/jobs/{{job_id}}")
    def delete_job(
        job_id: str,
        request: Request,
        response: Response,
        job_token: str | None = Header(default=None, alias=JOB_TOKEN_HEADER),
    ) -> dict[str, Any]:
        sid = signer.verify(request.cookies.get(SESSION_COOKIE_NAME))
        if sid is None or not job_token:
            raise ToolboxError(404, "job_not_found", "任务不存在或已过期。")
        data = job_mgr.cancel_job(job_id=job_id, session_id=sid, job_token=job_token)
        if data.get("status") == "cancelling":
            response.status_code = 202
        return data

    return app


app = create_app()
