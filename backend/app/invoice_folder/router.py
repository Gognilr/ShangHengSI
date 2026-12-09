"""发票夹独立入站与授权证据接口。原文件只在受限内存中解析。"""
from threading import BoundedSemaphore
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.db.base import utcnow
from app.db.models import DeviceSession, User
from app.db.session import get_db
from app.invoice_folder import service
from app.invoice_folder.schemas import MAX_BYTES, MAX_FILES, Manifest, VerifyRequest
from app.invoice_oa.state import folder_coverage
from app.security.sessions import AuthContext, require_auth
from app.security.errors import AppError
from app.security.permissions import require

router = APIRouter(prefix="/invoice-folder")
_folder, _audit = require("use.invoice_folder"), require("content.invoice_audit")
_slots = BoundedSemaphore(2)


class _InMemory(MultiPartParser):
    spool_max_size = 0  # 0 禁止 SpooledTemporaryFile 按大小滚动到明文临时文件


async def _read(request):
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "multipart/form-data":
        raise AppError(422, "INVALID_UPLOAD", "请使用发票夹文件上传")
    exceeded = False

    async def bounded():
        nonlocal exceeded
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_BYTES + 64 * 1024:
                exceeded = True
                raise MultiPartException("limit")
            yield chunk

    try:
        form = await _InMemory(request.headers, bounded(), max_files=MAX_FILES, max_fields=1,
                               max_part_size=16 * 1024).parse()
    except MultiPartException:
        if exceeded:
            raise AppError(413, "UPLOAD_TOO_LARGE", "每批文件合计不能超过 32 MB") from None
        raise AppError(422, "INVALID_UPLOAD", "文件上传或清单格式不正确") from None
    try:
        value = form.get("manifest")
        if not isinstance(value, str) or set(form) != {"manifest", "files"}:
            raise AppError(422, "INVALID_MANIFEST", "请提供文件与观察清单")
        try:
            manifest = Manifest.model_validate_json(value)
        except ValidationError:
            raise AppError(422, "INVALID_MANIFEST", "观察清单不正确") from None
        uploads = form.getlist("files")
        if len(uploads) != len(manifest.files) or not all(isinstance(f, UploadFile) for f in uploads):
            raise AppError(422, "MANIFEST_MISMATCH", "文件与观察清单不匹配")
        if sum(f.size or 0 for f in uploads) > MAX_BYTES:
            raise AppError(413, "UPLOAD_TOO_LARGE", "每批文件合计不能超过 32 MB")
        return manifest, [((f.filename or "").rpartition(".")[2].lower(), await f.read()) for f in uploads]
    finally:
        await form.close()


@router.post("/ingest")
async def ingest(request: Request, response: Response, user: User = Depends(_folder),
                 ctx: AuthContext = Depends(require_auth), db: Session = Depends(get_db)):
    if not _slots.acquire(blocking=False):
        raise AppError(429, "INVOICE_FOLDER_BUSY", "发票解析繁忙，请稍后重试")
    files = []
    try:
        manifest, files = await _read(request)
        response.headers["Cache-Control"] = "no-store"
        not_before = None
        if any(m.observed_at is not None for m in manifest.files):
            did = ctx.session.device_session_id
            device = db.get(DeviceSession, did) if did and str(did) == manifest.device_id else None
            if device is not None and device.user_id == user.id and device.expires_at > utcnow():
                not_before = device.created_at
        return await run_in_threadpool(service.ingest_local, db, user, manifest, files, observed_not_before=not_before)
    finally:
        files.clear()
        _slots.release()


@router.get("/sources")
def sources(response: Response, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
            user: User = Depends(_folder), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.my_sources(db, user.id, offset=offset, limit=limit)


@router.get("/risks")
def risks(response: Response, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
          user: User = Depends(_folder), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.list_events(db, user.id, offset=offset, limit=limit)


@router.get("/audit/risks")
def audit_risks(response: Response, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                user: User = Depends(_audit), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.list_events(db, None, offset=offset, limit=limit)


@router.post("/audit/risks/{event_id}/verify")
def verify(event_id: UUID, body: VerifyRequest, response: Response,
           user: User = Depends(_audit), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.verify(db, user, event_id, body.note)


@router.get("/coverage")
def coverage(response: Response, user: User = Depends(require("use.invoice_folder", "content.invoice_audit")),
             db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return folder_coverage(db)
