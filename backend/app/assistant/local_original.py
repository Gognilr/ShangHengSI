
"""受控流式原件入口。原件在独立密文磁盘暂存，仅同一所有者可按指纹恢复，绝不替换历史文字。"""
import io
import re
from threading import BoundedSemaphore
from urllib.parse import unquote

import anyio
from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.assistant import service
from app.config import get_settings
from app.db.models import Task, TaskFile
from app.db.session import get_db
from app.security.deps import _parse_id, load_owned_task
from app.security.errors import AppError, NotFoundError
from app.security.permissions import ensure, require
from app.security.sessions import device_auth_context
from app.tasks import storage

router = APIRouter()
_slots = BoundedSemaphore(4)
_sha = re.compile(r"[a-f0-9]{64}")


def _device(ctx=Depends(device_auth_context), db=Depends(get_db)):
    if ctx.user.must_change_password:
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改密码")
    ensure(db, ctx.user, "use.review")
    return ctx


def _file(db, task, value):
    fid = _parse_id(value or "")
    row = db.scalar(select(TaskFile).where(TaskFile.id == fid, TaskFile.task_id == task.id)) if fid else None
    if row is None:
        raise NotFoundError("FILE_NOT_FOUND", "文件不存在")
    return row


@router.get("/local-original/device/context")
def context(response: Response, ctx=Depends(_device), db=Depends(get_db)):
    from app.invoice_folder.device import _instance
    response.headers["Cache-Control"] = "no-store"
    return {"owner_id": str(ctx.user.id), "server_instance_id": _instance(db), "device_id": str(ctx.device_session.id)}


def _apply(db, task, old, key, digest, size, name, new):
    task = db.scalar(select(Task).where(Task.id == task.id, Task.owner_id == task.owner_id,
                                         Task.kind == "assistant", Task.purpose == "chat").with_for_update()
                     .execution_options(populate_existing=True))
    if task is None:
        raise NotFoundError("TASK_NOT_FOUND", "任务不存在")
    if old is not None:
        old = storage.lock_file(db, old)
        if old.task_id != task.id:
            raise NotFoundError("FILE_NOT_FOUND", "文件不存在")
        if old.original_deleted_at:
            raise AppError(410, "ORIGINAL_DELETED", "原件已按保留期限删除")
    if new:
        # 历史稿对比沿用现有的加文件、数量限制、类型校验、prev_file_id 和解析队列。
        with io.BufferedReader(storage.StagedReader(key, size)) as source:
            detail = service.add_files(db, task, [(name, source)], draft_of=str(old.id) if old else None,
                                       staged=(key, digest))
        file_id = str(detail.files[-1].id)
    else:
        if old is None or old.storage_mode != "local":
            raise AppError(409, "LOCAL_ORIGINAL_ONLY", "只有本地保留文件可临时提供原件")
        if old.sha256 != digest or old.size_bytes != size:
            raise AppError(409, "FILE_SHA256_MISMATCH", "文件与这份原稿不一致，请另选原稿或作为新稿复审")
        prior, converted, replacement = old.storage_key, old.converted_storage_key, None
        try:
            if old.ext in ("doc", "wps", "rtf") and old.parser_version:
                from app.parsing import legacy
                content = legacy.convert(storage.load_original(key, storage_mode="local"), old.ext)
                replacement, _ = storage.save_original(content, storage_mode="local")
            old.storage_key, old.converted_storage_key = key, replacement
            old.temp_deleted_at = None
            storage.refresh_temp(db, old)
            file_id = str(old.id)
            db.commit()
        except BaseException:
            db.rollback()
            if replacement:
                storage.delete_original(replacement, storage_mode="local")
            raise
        # DB 已发布新键，失败的旧键回收由白名单孤件清理重试；不破坏已恢复的副本。
        for unused in [prior, converted]:
            if unused:
                try:
                    storage.delete_original(unused, storage_mode="local")
                except (OSError, ValueError):
                    pass
    return {"file_id": file_id, "sha256": digest, "size_bytes": size, "storage_mode": "local"}


async def _accept(request, response, db, user, tid, fid, *, new, native):
    response.headers["Cache-Control"] = "no-store"
    task = load_owned_task(db, user, tid or "", "assistant")
    if task.purpose != "chat":
        raise AppError(409, "LOCAL_ORIGINAL_SCOPE", "本地保留仅适用于文件审核")
    old = _file(db, task, fid) if fid or not new else None
    if (not native or not new) and (not old or old.storage_mode != "local"):
        raise AppError(409, "LOCAL_ORIGINAL_ONLY", "仅可为本地保留文件提供临时原件")
    if old and old.original_deleted_at:
        raise AppError(410, "ORIGINAL_DELETED", "原件已按保留期限删除")
    expected = request.headers.get("x-file-sha256")
    if (native or expected is not None) and not _sha.fullmatch(expected or ""):
        raise AppError(422, "INVALID_FILE_SHA256", "请提供原件 SHA-256")
    if not new and expected is not None and old.sha256 != expected:
        raise AppError(409, "FILE_SHA256_MISMATCH", "原件指纹不一致")
    if request.headers.get("content-type", "").partition(";")[0].lower() != "application/octet-stream":
        raise AppError(415, "INVALID_STREAM_TYPE", "请以原始字节上传")
    name = None
    if new:
        try:
            name = unquote(request.headers.get("x-file-name", ""), errors="strict")
        except UnicodeError:
            name = None
        if not name or len(name) > 255 or not name.isprintable() or any(c in name for c in ("/", "\\", ":")):
            raise AppError(422, "INVALID_FILE_NAME", "只接受文件名，不接受路径")
    if not _slots.acquire(blocking=False):
        raise AppError(429, "LOCAL_UPLOAD_BUSY", "服务器正在处理原件，请稍后重试")
    try:
        stream = request.stream()
        def chunks():
            while True:
                try:
                    yield anyio.from_thread.run(anext, stream)
                except StopAsyncIteration:
                    return
        def process():
            limit = get_settings().max_upload_mb * 1024 * 1024
            storage.lock_temp_publication(db)
            key, digest, size = storage.stage_chunks(chunks(), limit)
            try:
                if (expected is not None and digest != expected) or (not new and digest != old.sha256):
                    raise AppError(409, "FILE_SHA256_MISMATCH", "文件与这份原稿不一致")
                return _apply(db, task, old, key, digest, size, name, new)
            except BaseException:
                db.rollback()
                storage.delete_original(key, storage_mode="local")
                raise
        return await run_in_threadpool(process)
    finally:
        _slots.release()


@router.post("/local-original/device/upload")
async def upload(request: Request, response: Response, ctx=Depends(_device), db: Session = Depends(get_db),
                 session_id: str = Header(alias="X-Session-ID"),
                 previous: str | None = Header(None, alias="X-Previous-File-ID")):
    return await _accept(request, response, db, ctx.user, session_id, previous, new=True, native=True)


@router.post("/local-original/device/reassociate")
async def native_replace(request: Request, response: Response, ctx=Depends(_device), db: Session = Depends(get_db),
                         session_id: str = Header(alias="X-Session-ID"), file_id: str = Header(alias="X-Task-File-ID")):
    return await _accept(request, response, db, ctx.user, session_id, file_id, new=False, native=True)


@router.post("/assistant/sessions/{id}/files/{fid}/reassociate")
async def web_replace(id: str, fid: str, request: Request, response: Response,
                      user=Depends(require("use.review")), db=Depends(get_db)):
    return await _accept(request, response, db, user, id, fid, new=False, native=False)


@router.post("/assistant/sessions/{id}/files/{fid}/new-local-draft")
async def web_new_draft(id: str, fid: str, request: Request, response: Response,
                        user=Depends(require("use.review")), db=Depends(get_db)):
    return await _accept(request, response, db, user, id, fid, new=True, native=False)

