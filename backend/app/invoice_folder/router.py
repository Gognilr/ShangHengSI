"""发票夹独立入站与授权证据接口。原文件只在受限内存中解析。"""
from datetime import date
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.db.base import utcnow
from app.db.models import DeviceSession, InvoiceRiskEvent, User
from app.db.session import get_db
from app.invoice import intake
from app.invoice_folder import device, ledger, preview, quick_batch, service
from app.invoice_folder.schemas import MAX_BYTES, MAX_FILES, Manifest, VerifyRequest
from app.invoice_oa.state import folder_coverage
from app.security.sessions import AuthContext, require_auth
from app.security.errors import AppError, NotFoundError
from app.security.permissions import require, user_permissions

router = APIRouter(prefix="/invoice-folder")
_folder = require("use.invoice_folder")
_audit = require("content.invoice_audit")
_audit_view = require("content.invoice_audit_view", "content.invoice_audit")


def _can_audit_view(db: Session, user: User) -> bool:
    return bool(user_permissions(db, user.id) & {"content.invoice_audit_view", "content.invoice_audit"})
_slots = BoundedSemaphore(2)
_batch_upload_slots = BoundedSemaphore(2)


class _InMemory(MultiPartParser):
    spool_max_size = 0  # 0 禁止 SpooledTemporaryFile 按大小滚动到明文临时文件


async def _form(request, *, single=False):
    limit = intake.MAX_FILE_BYTES if single else MAX_BYTES
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "multipart/form-data":
        raise AppError(422, "INVALID_UPLOAD", "请使用发票夹文件上传")
    exceeded = False

    async def bounded():
        nonlocal exceeded
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > limit + 64 * 1024:
                exceeded = True
                raise MultiPartException("limit")
            yield chunk

    try:
        return await _InMemory(request.headers, bounded(), max_files=1 if single else MAX_FILES,
                              max_fields=0 if single else 1, max_part_size=16 * 1024).parse()
    except MultiPartException:
        if exceeded and single:
            raise AppError(413, "UPLOAD_TOO_LARGE", "单张发票不能超过 20 MB") from None
        if exceeded:
            raise AppError(413, "UPLOAD_TOO_LARGE", "每批文件合计不能超过 32 MB") from None
        raise AppError(422, "INVALID_UPLOAD", "文件上传或清单格式不正确") from None


async def _read(request):
    form = await _form(request)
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


# 只留进程内一分钟计数，不留文件名、内容、票号、命中结果或查询历史。
_quota: dict[UUID, tuple[float, int]] = {}
_quota_lock = Lock()


def _check_quota(uid):
    with _quota_lock:
        now = monotonic()
        for key in [key for key, (end, _) in _quota.items() if end <= now]:
            del _quota[key]
        end, count = _quota.get(uid, (now + 60, 0))
        if count >= 10:
            raise AppError(429, "QUICK_CHECK_LIMIT", "核验过于频繁，请稍后再试")
        _quota[uid] = end, count + 1


@router.post("/quick-check")
async def quick_check(request: Request, response: Response, details: bool = False, user: User = Depends(_folder),
                      db: Session = Depends(get_db)):
    _check_quota(user.id)
    if not _slots.acquire(blocking=False):
        raise AppError(429, "INVOICE_FOLDER_BUSY", "发票解析繁忙，请稍后重试")
    try:
        form = await _form(request, single=True)
        try:
            upload = form.get("file")
            if not isinstance(upload, UploadFile) or not upload.size:
                raise AppError(422, "INVALID_UPLOAD", "请选择一张发票")
            ext = intake.EXTS.get((upload.filename or "").rpartition(".")[2].lower())
            if not ext or ext in ("zip", "rar", "7z"):
                raise AppError(422, "UNSUPPORTED_FILE", "请选择单张 PDF、XML、OFD、JPG 或 PNG 发票")
            if upload.size > intake.MAX_FILE_BYTES:
                raise AppError(413, "UPLOAD_TOO_LARGE", "单张发票不能超过 20 MB")
            data = await upload.read()
        finally:
            await form.close()
        response.headers["Cache-Control"] = "no-store"
        return await run_in_threadpool(ledger.quick_check, db, ext, data, details=details,
                                       audit=details and _can_audit_view(db, user))
    finally:
        _slots.release()


async def _quick_files(request):
    cap = quick_batch.limits()
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "multipart/form-data":
        raise AppError(422, "INVALID_UPLOAD", "请选择需核验的发票文件")

    oversized = False

    async def bounded():
        nonlocal oversized
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > cap["upload_bytes"] + 1024 * 1024:
                oversized = True
                raise MultiPartException("limit")
            yield chunk

    try:
        form = await _InMemory(request.headers, bounded(), max_files=cap["files"], max_fields=0,
                               max_part_size=16 * 1024).parse()
    except MultiPartException:
        if oversized:
            raise AppError(413, "QUICK_BATCH_LIMIT", "本批上传总容量超过限制") from None
        raise AppError(422, "INVALID_UPLOAD", "上传不正确或文件数量超过上限") from None
    try:
        uploads = form.getlist("files")
        if set(form) != {"files"} or not uploads or not all(isinstance(f, UploadFile) for f in uploads):
            raise AppError(422, "INVALID_UPLOAD", "请选择需核验的发票文件")
        if sum(f.size or 0 for f in uploads) > cap["upload_bytes"]:
            raise AppError(413, "QUICK_BATCH_LIMIT", "本批上传总容量超过限制")
        return [(f.filename, await f.read()) for f in uploads]
    finally:
        await form.close()


@router.post("/quick-check/batches", status_code=202)
async def start_quick_batch(request: Request, response: Response, user: User = Depends(_folder),
                            ctx: AuthContext = Depends(require_auth)):
    if not _batch_upload_slots.acquire(blocking=False):
        raise AppError(429, "QUICK_BATCH_BUSY", "核验上传繁忙，请稍后重试")
    try:
        files = await _quick_files(request)
        response.headers["Cache-Control"] = "no-store"
        return await run_in_threadpool(quick_batch.start, user.id, ctx.session.id, files)
    finally:
        _batch_upload_slots.release()


@router.get("/quick-check/batches/{batch_id}")
def get_quick_batch(batch_id: str, response: Response, user: User = Depends(_folder),
                    ctx: AuthContext = Depends(require_auth), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return quick_batch.view(user.id, ctx.session.id, batch_id, audit=_can_audit_view(db, user))


@router.delete("/quick-check/batches/{batch_id}", status_code=204)
def cancel_quick_batch(batch_id: str, user: User = Depends(_folder), ctx: AuthContext = Depends(require_auth)):
    quick_batch.cancel(user.id, ctx.session.id, batch_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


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


@router.get("/ledger")
def ledger_history(response: Response, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50),
                   date_from: date | None = Query(None, alias="from"), date_to: date | None = Query(None, alias="to"),
                   reimbursement: Literal["paid", "closed", "not_found", "unknown"] | None = None,
                   parse_failed: bool = False,
                   user: User = Depends(_folder), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    if date_from and date_to and date_from > date_to:
        raise AppError(422, "LEDGER_DATE_RANGE", "收录开始日期不能晚于结束日期")
    return ledger.history(db, user.id, offset, limit, date_from, date_to, reimbursement, parse_failed=parse_failed)


@router.get("/ledger/{source_id}")
def ledger_detail(source_id: UUID, response: Response, user: User = Depends(_folder), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    audit = _can_audit_view(db, user)
    return ledger.detail(db, user.id, source_id, audit=audit)


@router.delete("/ledger/{source_id}")
def ledger_delete(source_id: UUID, response: Response, user: User = Depends(_folder), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return ledger.delete_source(db, user.id, source_id)


@router.get("/ledger/{source_id}/preview-info")
def ledger_preview_info(source_id: UUID, response: Response, user: User = Depends(_folder), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return preview.ledger_preview_info(db, user.id, source_id)


@router.get("/ledger/{source_id}/preview-page")
def ledger_preview_page(source_id: UUID,
                        page: int = Query(1, ge=1, le=50),
                        member: int | None = Query(None, ge=1, le=100),
                        user: User = Depends(_folder), db: Session = Depends(get_db)):
    jpeg = preview.ledger_preview_page(db, user.id, source_id, page=page, member=member)
    return Response(
        content=jpeg,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


@router.get("/sources")
def sources(response: Response, parse_failed: bool = False, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
            user: User = Depends(_folder), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.my_sources(db, user.id, offset=offset, limit=limit, parse_failed=parse_failed)


@router.get("/risks")
def risks(response: Response, status: Literal["open", "verified"] | None = None, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
          user: User = Depends(_folder), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.list_events(db, user.id, offset=offset, limit=limit, status=status)


@router.get("/audit/risks")
def audit_risks(response: Response, status: Literal["open", "verified"] | None = None, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                user: User = Depends(_audit_view), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.list_events(db, None, offset=offset, limit=limit, status=status)


@router.post("/audit/risks/{event_id}/verify")
def verify(event_id: UUID, body: VerifyRequest, response: Response,
           user: User = Depends(_audit), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.verify(db, user, event_id, body.note)


@router.post("/audit/risks/{event_id}/unverify")
def unverify(event_id: UUID, response: Response,
             user: User = Depends(_audit), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.unverify(db, user, event_id)


@router.get("/coverage")
def coverage(response: Response, user: User = Depends(require("use.invoice_folder", "content.invoice_audit_view", "content.invoice_audit")),
             db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return folder_coverage(db)


_either = require("use.invoice_folder", "content.invoice_audit_view", "content.invoice_audit")


@router.get("/pending")
def pending(response: Response, user: User = Depends(_either), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    audit = _can_audit_view(db, user)
    q = service.visible_events(None if audit else user.id).where(InvoiceRiskEvent.status == "open")
    first = db.scalar(q.with_only_columns(InvoiceRiskEvent.id)
                      .order_by(InvoiceRiskEvent.created_at.desc(), InvoiceRiskEvent.id).limit(1))
    return {"count": db.scalar(select(func.count()).select_from(q.subquery())),
            "first_event_id": str(first) if first else None}


@router.get("/risks/{event_id}")
def risk(event_id: UUID, response: Response, user: User = Depends(_either), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    audit = _can_audit_view(db, user)
    event = db.scalar(service.visible_events(None if audit else user.id).where(InvoiceRiskEvent.id == event_id))
    if event is None:
        raise NotFoundError("EVENT_NOT_FOUND", "风险事件不存在")
    return service._event_view(db, event, audit=audit)


@router.get("/risks/{event_id}/preview-info")
def risk_preview_info(event_id: UUID,
                      response: Response,
                      target: Literal["order", "local"] = Query(...),
                      target_id: UUID = Query(...),
                      user: User = Depends(_either), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    audit = _can_audit_view(db, user)
    return preview.risk_preview_info(db, user.id, event_id, audit=audit, target=target, target_id=target_id)


@router.get("/risks/{event_id}/preview-page")
def risk_preview_page(event_id: UUID,
                      target: Literal["order", "local"] = Query(...),
                      target_id: UUID = Query(...),
                      page: int = Query(1, ge=1, le=50),
                      member: int | None = Query(None, ge=1, le=100),
                      user: User = Depends(_either), db: Session = Depends(get_db)):
    audit = _can_audit_view(db, user)
    jpeg = preview.risk_preview_page(db, user.id, event_id, audit=audit, target=target, target_id=target_id,
                                     page=page, member=member)
    return Response(
        content=jpeg,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


device.register(router, _read, _slots)
