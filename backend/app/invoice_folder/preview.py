"""发票夹原件安全在线预览：优先读取本人加密留存原件，历史旧记录按需回源关联 OA 附件。"""
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import service as audit_service
from app.db.models import InvoiceOAAttachment, InvoiceOAOrder, InvoiceRiskEvent, InvoiceSource
from app.invoice_oa import state as oa_state
from app.security import crypto
from app.security.errors import AppError, NotFoundError
from app.tasks import storage

PREVIEWABLE_LOCAL_EXTS = frozenset({"pdf", "jpg", "jpeg", "png"})


def local_preview_available(source: InvoiceSource | None) -> bool:
    if source is None or not source.storage_key:
        return False
    if (source.file_ext or "").lower() not in PREVIEWABLE_LOCAL_EXTS:
        return False
    try:
        return storage._path(source.storage_key).is_file()
    except ValueError:
        return False


def find_oa_attachment_id(db: Session, identity_id: UUID | None, *, order_id: UUID | None = None) -> UUID | None:
    """定位与该规范发票（及可选报销单）直接关联且支持在线预览的 OA 附件。"""
    if identity_id is None:
        return None
    q = (
        select(InvoiceOAAttachment)
        .join(InvoiceOAOrder, InvoiceOAOrder.id == InvoiceOAAttachment.order_id)
        .where(InvoiceOAOrder.flow_state.is_distinct_from(5))
        .join(InvoiceSource, InvoiceSource.attachment_id == InvoiceOAAttachment.id)
        .where(
            InvoiceSource.source_kind == "oa",
            InvoiceSource.identity_id == identity_id,
            InvoiceSource.attachment_id.is_not(None),
        )
    )
    if order_id is not None:
        q = q.where(InvoiceOAAttachment.order_id == order_id)
    q = q.order_by(InvoiceSource.observed_at.desc(), InvoiceOAAttachment.id)
    for att in db.scalars(q):
        fname = crypto.decrypt_text(att.file_name_enc) if att.file_name_enc else None
        if oa_state._preview_kind(fname) is not None:
            return att.id
    return None


def _load_local_bytes(source: InvoiceSource) -> tuple[str, bytes]:
    if not local_preview_available(source):
        raise AppError(404, "INVOICE_PREVIEW_UNAVAILABLE", "该历史记录未留存原件，新收录文件支持在线预览")
    try:
        data = storage.load_original(source.storage_key)
    except (OSError, ValueError, crypto.DecryptionError):
        raise AppError(404, "INVOICE_PREVIEW_UNAVAILABLE", "原件文件已不可用或已清理") from None
    return (source.file_ext or "").lower(), data


def _preview_local_info(db: Session, source: InvoiceSource, user_id: UUID) -> dict:
    ext, data = _load_local_bytes(source)
    if ext in ("jpg", "jpeg", "png"):
        result = {"source": "local", "kind": "image", "file_name": None, "page_count": 1, "members": []}
    elif ext == "pdf":
        pages = oa_state._pdf_page_count(data)
        if pages <= 0:
            raise AppError(422, "INVOICE_PREVIEW_UNREADABLE", "该 PDF 无法渲染预览，可能已损坏或加密")
        result = {"source": "local", "kind": "pdf", "file_name": None, "page_count": pages, "members": []}
    else:
        raise AppError(422, "INVOICE_PREVIEW_UNSUPPORTED", "该文件格式暂不支持在线预览")
    audit_service.record(db, "invoice_source_preview", user_id=user_id, target_type="invoice_source",
                         target_id=str(source.id), detail={"source": "local", "kind": result["kind"]})
    db.commit()
    return result


def _preview_local_page(db: Session, source: InvoiceSource, user_id: UUID, *, page: int = 1,
                        member: int | None = None) -> bytes:
    if member is not None:
        raise AppError(422, "INVOICE_PREVIEW_UNSUPPORTED", "单文件不支持指定压缩包成员")
    ext, data = _load_local_bytes(source)
    if ext in ("jpg", "jpeg", "png"):
        jpeg = oa_state._render_image_jpeg(data)
    elif ext == "pdf":
        jpeg = oa_state._render_pdf_jpeg(data, page)
    else:
        raise AppError(422, "INVOICE_PREVIEW_UNSUPPORTED", "该文件格式暂不支持在线预览")
    audit_service.record(db, "invoice_source_preview", user_id=user_id, target_type="invoice_source",
                         target_id=str(source.id), detail={"source": "local", "page": page})
    db.commit()
    return jpeg


def _own_source(db: Session, owner_id: UUID, source_id: UUID) -> InvoiceSource:
    s = db.scalar(
        select(InvoiceSource).where(
            InvoiceSource.id == source_id,
            InvoiceSource.owner_id == owner_id,
            InvoiceSource.source_kind == "local",
        )
    )
    if s is None:
        raise NotFoundError("INVOICE_SOURCE_NOT_FOUND", "发票收录记录不存在")
    return s


def ledger_preview_info(db: Session, owner_id: UUID, source_id: UUID, *, client_factory=None) -> dict:
    s = _own_source(db, owner_id, source_id)
    if local_preview_available(s):
        return _preview_local_info(db, s, owner_id)
    if s.identity_id and oa_state.live_allowed(db):
        att_id = find_oa_attachment_id(db, s.identity_id)
        if att_id is not None:
            info = oa_state.preview_attachment_info(db, att_id, owner_id, client_factory=client_factory)
            return {**info, "source": "oa"}
    raise AppError(404, "INVOICE_PREVIEW_UNAVAILABLE", "该历史记录未留存原件，新收录文件支持在线预览")


def ledger_preview_page(db: Session, owner_id: UUID, source_id: UUID, *,
                        page: int = 1, member: int | None = None, client_factory=None) -> bytes:
    s = _own_source(db, owner_id, source_id)
    if local_preview_available(s):
        return _preview_local_page(db, s, owner_id, page=page, member=member)
    if s.identity_id and oa_state.live_allowed(db):
        att_id = find_oa_attachment_id(db, s.identity_id)
        if att_id is not None:
            return oa_state.preview_attachment_page(db, att_id, owner_id, page=page, member=member,
                                                    client_factory=client_factory)
    raise AppError(404, "INVOICE_PREVIEW_UNAVAILABLE", "该历史记录未留存原件，新收录文件支持在线预览")


def _visible_risk_event(db: Session, user_id: UUID, event_id: UUID, *, audit: bool) -> InvoiceRiskEvent:
    from app.invoice_folder import service

    event = db.scalar(service.visible_events(None if audit else user_id).where(InvoiceRiskEvent.id == event_id))
    if event is None:
        raise NotFoundError("EVENT_NOT_FOUND", "风险事件不存在")
    return event


def _resolve_risk_target(db: Session, user_id: UUID, event: InvoiceRiskEvent, *,
                         audit: bool, target: Literal["order", "local"], target_id: UUID):
    if target == "order":
        if str(target_id) not in (event.order_ids or []):
            raise NotFoundError("ORDER_NOT_FOUND", "该报销单不属于当前风险事件")
        if not oa_state.live_allowed(db):
            raise AppError(404, "INVOICE_PREVIEW_UNAVAILABLE", "OA 同步未启用，暂无法预览 OA 附件")
        att_id = find_oa_attachment_id(db, event.identity_id, order_id=target_id)
        if att_id is None:
            raise AppError(404, "INVOICE_PREVIEW_UNAVAILABLE", "该报销单暂无可在线预览的票据附件")
        return ("oa", att_id)
    allowed_ids = set(event.source_ids or [])
    if event.source_id is not None:
        allowed_ids.add(str(event.source_id))
    if str(target_id) not in allowed_ids:
        raise NotFoundError("INVOICE_SOURCE_NOT_FOUND", "该收录记录不属于当前风险事件")
    s = db.get(InvoiceSource, target_id)
    if s is None or s.source_kind != "local" or (not audit and s.owner_id != user_id):
        raise NotFoundError("INVOICE_SOURCE_NOT_FOUND", "发票收录记录不存在")
    return ("local", s)


def risk_preview_info(db: Session, user_id: UUID, event_id: UUID, *,
                      audit: bool, target: Literal["order", "local"], target_id: UUID,
                      client_factory=None) -> dict:
    event = _visible_risk_event(db, user_id, event_id, audit=audit)
    kind, ref = _resolve_risk_target(db, user_id, event, audit=audit, target=target, target_id=target_id)
    if kind == "local":
        return _preview_local_info(db, ref, user_id)
    info = oa_state.preview_attachment_info(db, ref, user_id, client_factory=client_factory)
    return {**info, "source": "oa"}


def risk_preview_page(db: Session, user_id: UUID, event_id: UUID, *,
                      audit: bool, target: Literal["order", "local"], target_id: UUID,
                      page: int = 1, member: int | None = None, client_factory=None) -> bytes:
    event = _visible_risk_event(db, user_id, event_id, audit=audit)
    kind, ref = _resolve_risk_target(db, user_id, event, audit=audit, target=target, target_id=target_id)
    if kind == "local":
        return _preview_local_page(db, ref, user_id, page=page, member=member)
    return oa_state.preview_attachment_page(db, ref, user_id, page=page, member=member,
                                            client_factory=client_factory)
