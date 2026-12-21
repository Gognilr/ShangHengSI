"""本机监听仅接受可吊销的桌面 Bearer；Web Cookie 不能代办绑定、后台投递或确认。"""
import hashlib
import json
import uuid
from datetime import timedelta

from fastapi import Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import exists, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.audit import service as audit
from app.db.base import utcnow
from app.db.models import DeviceSession, InvoiceFolderBinding, InvoiceNoticeAck, InvoiceRiskEvent, Setting
from app.db.session import get_db
from app.invoice_folder import ledger, service
from app.invoice_folder.schemas import Digest
from app.security.errors import AppError, NotFoundError
from app.security.permissions import ensure
from app.security.sessions import DeviceAuthContext, device_auth_context


class FrozenEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_id: uuid.UUID
    file_sha256: Digest
    directory_digest: Digest
    path_digest: Digest


class Bind(BaseModel):
    model_config = ConfigDict(extra="forbid")
    root_digest: Digest
    entries: list[FrozenEntry] = Field(max_length=2000)
    previous_binding_id: uuid.UUID | None = None


class Ack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[uuid.UUID] = Field(min_length=1, max_length=100)


async def _body(request, model, limit):
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > limit:
            raise AppError(413, "DEVICE_REQUEST_LIMIT", "设备请求超出允许范围")
        data.extend(part)
    try:
        return model.model_validate_json(data)
    except ValidationError:
        raise AppError(422, "DEVICE_MANIFEST_INVALID", "目录观察摘要不正确或超出上限") from None


def _actor(response: Response, ctx: DeviceAuthContext = Depends(device_auth_context), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    if ctx.user.must_change_password:
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改密码")
    ensure(db, ctx.user, "use.invoice_folder")
    return ctx


def _entry_hash(meta):
    return hashlib.sha256((meta.file_sha256 + meta.directory_digest + meta.path_digest).encode("ascii")).hexdigest()


def _instance(db):
    key = "invoice_folder.instance_id"
    found = db.get(Setting, key)
    if found is None:
        db.execute(insert(Setting).values(key=key, value=str(uuid.uuid4()))
                   .on_conflict_do_nothing(index_elements=["key"]))
        db.commit()
        found = db.get(Setting, key)
    return found.value


def _binding(db, ctx, value, *, lock=False):
    q = select(InvoiceFolderBinding).where(InvoiceFolderBinding.device_id == ctx.device_session.id,
                                           InvoiceFolderBinding.owner_id == ctx.user.id)
    if lock:
        q = q.with_for_update()
    row = db.scalar(q)
    if row is None or value != str(row.generation):
        raise AppError(409, "DEVICE_BINDING_STALE", "绑定已变更，请重新确认本机目录")
    return row


def register(router, read_files, slots):
    @router.get("/device/context")
    def context(ctx=Depends(_actor), db: Session = Depends(get_db)):
        return {"owner_id": str(ctx.user.id), "device_id": str(ctx.device_session.id),
                "server_instance_id": _instance(db)}

    @router.post("/device/bind")
    async def bind(request: Request, ctx=Depends(_actor), db: Session = Depends(get_db)):
        body = await _body(request, Bind, 1024 * 1024)
        frozen = {str(e.instance_id): _entry_hash(e) for e in body.entries}
        if len(frozen) != len(body.entries) or len({e.path_digest for e in body.entries}) != len(body.entries):
            raise AppError(422, "DEVICE_DUPLICATE_ENTRY", "初次清单中的条目不能重复")
        fingerprint = hashlib.sha256(json.dumps(frozen, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        # 同一账号的两个新设备不得并发各自取得一次“首批”资格。
        db.execute(text("SELECT pg_advisory_xact_lock(1936289908, hashtext(:id))"), {"id": str(ctx.user.id)})
        rows = db.scalars(select(InvoiceFolderBinding).where(InvoiceFolderBinding.owner_id == ctx.user.id)
                          .with_for_update()).all()
        row = next((r for r in rows if r.device_id == ctx.device_session.id), None)
        if row is None and body.previous_binding_id is not None:
            previous = next((r for r in rows if r.generation == body.previous_binding_id), None)
            if previous is None or previous.root_digest != body.root_digest or body.entries:
                raise AppError(409, "DEVICE_BINDING_STALE", "不能恢复此目录绑定")
            old_session = db.get(DeviceSession, previous.device_id)
            if old_session is not None and old_session.expires_at > utcnow():
                raise AppError(409, "DEVICE_BINDING_ACTIVE", "原设备仍在线，请先解除原设备会话")
            previous.device_id, previous.generation = ctx.device_session.id, uuid.uuid4()
            audit.record(db, "invoice_folder_reauthorize", user_id=ctx.user.id, detail={"new_grants": 0})
            result = {"binding_id": str(previous.generation), "baseline_count": len(previous.inventory)}
            db.commit()
            return result
        same = row is not None and row.root_digest == body.root_digest
        if same and row.inventory_hash != fingerprint:
            raise AppError(409, "BASELINE_FROZEN", "首次清单已冻结，新增观察请正常送检")
        if not same:
            if row is not None and body.previous_binding_id != row.generation:
                raise AppError(409, "DEVICE_BINDING_STALE", "替换目录前请确认当前绑定")
            if row is None:
                if body.previous_binding_id is not None:
                    raise AppError(409, "DEVICE_BINDING_STALE", "当前设备无此绑定")
                row = InvoiceFolderBinding(owner_id=ctx.user.id, device_id=ctx.device_session.id)
                db.add(row)
            row.generation, row.root_digest = uuid.uuid4(), body.root_digest
            row.inventory_hash = fingerprint
            # 会话或目录更换不能无限豁免已报销风险。新设备可照常绑定、比对。
            row.inventory = frozen if not rows else {}
            row.expires_at = utcnow() + timedelta(days=30)
            audit.record(db, "invoice_folder_bind", user_id=ctx.user.id,
                         detail={"baseline_count": len(row.inventory), "replacement": bool(rows)})
        result = {"binding_id": str(row.generation), "baseline_count": len(row.inventory)}
        db.commit()
        return result

    @router.post("/device/ingest")
    async def ingest(request: Request, binding: str | None = Header(None, alias="X-Invoice-Binding"),
                     ctx=Depends(_actor), db: Session = Depends(get_db)):
        if not slots.acquire(blocking=False):
            raise AppError(429, "INVOICE_FOLDER_BUSY", "发票解析繁忙，请稍后重试")
        files = []
        try:
            manifest, files = await read_files(request)
            row = _binding(db, ctx, binding, lock=True)
            if manifest.device_id != str(ctx.device_session.id):
                raise AppError(403, "DEVICE_MISMATCH", "观察来自其他设备")
            metas = []
            for meta in manifest.files:
                granted = (row.expires_at > utcnow() and
                           row.inventory.get(str(meta.instance_id)) == _entry_hash(meta))
                if meta.is_baseline and not granted:
                    raise AppError(403, "BASELINE_NOT_AUTHORIZED", "该条目不属于有效首次清单")
                metas.append(meta.model_copy(update={"is_baseline": granted}))
            manifest = manifest.model_copy(update={"files": metas})
            return await run_in_threadpool(service.ingest_local, db, ctx.user, manifest, files,
                                           allow_baseline=True, observed_not_before=min(ctx.device_session.created_at, row.expires_at - timedelta(days=30)),
                                           binding_key=str(row.id), current_root_digest=row.root_digest)
        finally:
            files.clear()
            slots.release()

    @router.post("/device/ledger")
    async def ledger_page(request: Request, binding: str | None = Header(None, alias="X-Invoice-Binding"),
                          ctx=Depends(_actor), db: Session = Depends(get_db)):
        body = await _body(request, ledger.Snapshot, 8192)
        row = _binding(db, ctx, binding, lock=True)
        return await run_in_threadpool(ledger.current, db, row, body)

    @router.get("/device/notifications")
    def notifications(binding: str | None = Header(None, alias="X-Invoice-Binding"),
                      ctx=Depends(_actor), db: Session = Depends(get_db)):
        row = _binding(db, ctx, binding)
        q = service.visible_events(ctx.user.id).with_only_columns(InvoiceRiskEvent.id).where(
            InvoiceRiskEvent.status == "open", ~exists().where(InvoiceNoticeAck.binding_id == row.id,
                                                               InvoiceNoticeAck.event_id == InvoiceRiskEvent.id))
        ids = db.scalars(q.order_by(InvoiceRiskEvent.created_at, InvoiceRiskEvent.id).limit(101)).all()
        return {"items": [{"id": str(e)} for e in ids[:100]], "has_more": len(ids) > 100, "next_cursor": None}

    @router.post("/device/notifications/ack")
    async def ack(request: Request, binding: str | None = Header(None, alias="X-Invoice-Binding"),
                  ctx=Depends(_actor), db: Session = Depends(get_db)):
        ids = set((await _body(request, Ack, 8192)).ids)
        row = _binding(db, ctx, binding, lock=True)
        allowed = set(db.scalars(service.visible_events(ctx.user.id).with_only_columns(InvoiceRiskEvent.id)
                                 .where(InvoiceRiskEvent.id.in_(ids))))
        if allowed != ids:
            raise NotFoundError("EVENT_NOT_FOUND", "风险事件不存在")
        db.execute(insert(InvoiceNoticeAck).values([{"binding_id": row.id, "event_id": e} for e in ids])
                   .on_conflict_do_nothing(index_elements=["binding_id", "event_id"]))
        db.commit()
        return {"acknowledged": len(ids)}
