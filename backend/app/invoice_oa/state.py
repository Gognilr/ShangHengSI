"""后台调度由授权人员明确控制，支持多 OA 服务器、多公司与同公司新旧多流程及异常处理闭环。"""
import io
import json
import math
import threading
import time
from collections import OrderedDict
from datetime import date, datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.db import jobs
from app.db.base import utcnow
from app.db.jobs import STALE_AFTER
from app.db.models import (
    InvoiceOAConnection, InvoiceOATemplate, InvoiceOAOrder, InvoiceOAAttachment,
    InvoiceArchiveItem, InvoiceSource, InvoiceSyncState, InvoiceOrderLink, Job,
)
from app.invoice_oa import approval, config_service
from app.invoice_oa.approval import live_allowed
from app.security import crypto
from app.security.errors import AppError, NotFoundError

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_RESOLVED_ATT = ("recognized", "ignored", "manual_ignored")
_MODES = ("history", "incremental", "unpaid", "paid", "archive", "tracking", "backfill", "drain")
_PREVIEW_LOCK = threading.Lock()
_PREVIEW_CACHE_LOCK = threading.Lock()
_PREVIEW_CACHE: OrderedDict[str, tuple[float, str, str, bytes]] = OrderedDict()
_PREVIEW_CACHE_TTL = 60.0
_PREVIEW_CACHE_MAX = 4
_PREVIEW_MAX_SIDE = 1600
_PREVIEW_PDF_DPI = 150
_PREVIEW_MAX_PAGES = 50


def ocr_allowed(state: InvoiceSyncState, now: datetime) -> bool:
    """业务时区的半开区间，支持跨午夜。空值表示不限时间，并不取消低优先级避让。"""
    start, end = state.ocr_start_hour, state.ocr_end_hour
    if start is None and end is None:
        return True
    if start is None or end is None or now.tzinfo is None:
        return False
    hour = now.astimezone(_SHANGHAI).hour
    return start <= hour < end if start < end else (hour >= start or hour < end)


def get_state(db: Session, template_id: UUID, *, lock: bool = False) -> InvoiceSyncState:
    """仅写入/处理任务时调用。管理页读取用外连接，不因一次查看将空模板变成已使用。"""
    db.execute(insert(InvoiceSyncState).values(template_id=template_id, updated_at=utcnow())
               .on_conflict_do_nothing(index_elements=["template_id"]))
    query = select(InvoiceSyncState).where(InvoiceSyncState.template_id == template_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.execute(query).scalar_one()


class SyncControl(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str | None = Field(default=None, min_length=64, max_length=64)
    history_start: date | None = None
    history_end: date | None = None
    paused: bool | None = Field(default=None, strict=True)
    ocr_start_hour: int | None = Field(default=None, ge=0, le=23, strict=True)
    ocr_end_hour: int | None = Field(default=None, ge=0, le=23, strict=True)


class AttachmentIgnoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Literal["non_invoice", "verified_manually", "unreadable"] = "non_invoice"


class ManualInvoiceEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["digital", "traditional", "fiscal", "other"] = "digital"
    number: str = Field(min_length=4, max_length=64)
    code: str = Field(default="", max_length=24)
    issue_date: date | None = None
    total: str | None = Field(default=None, max_length=32)


class ManualEntriesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: list[ManualInvoiceEntry] = Field(min_length=1, max_length=20)
    mark_resolved: bool = True


def _rows(db, *, enabled_only=False):
    query = (select(InvoiceOATemplate, InvoiceOAConnection, InvoiceSyncState)
             .join(InvoiceOAConnection, InvoiceOAConnection.id == InvoiceOATemplate.connection_id)
             .outerjoin(InvoiceSyncState, InvoiceSyncState.template_id == InvoiceOATemplate.id)
             .order_by(InvoiceOATemplate.company, InvoiceOATemplate.template_code, InvoiceOATemplate.id))
    if enabled_only:
        query = query.where(InvoiceOAConnection.enabled, InvoiceOATemplate.enabled)
    return db.execute(query).all()


def _open_attachment_counts(db, ids):
    if not ids:
        return {}
    return dict(db.execute(
        select(InvoiceOAOrder.template_id, func.count(InvoiceOAAttachment.id))
        .join(InvoiceOAAttachment, InvoiceOAAttachment.order_id == InvoiceOAOrder.id)
        .where(InvoiceOAOrder.template_id.in_(ids), InvoiceOAOrder.flow_state.is_distinct_from(5),
               InvoiceOAAttachment.parse_status.notin_(_RESOLVED_ATT))
        .group_by(InvoiceOAOrder.template_id)
    ).all())


class SyncSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)
    confirmed: bool = Field(strict=True)
    revision: str = Field(min_length=64, max_length=64)


def _switch_view(db, rows):
    conns = config_service._connections(db)
    record = approval.sync_record(db)
    allowed = approval.enabled(record)
    enabled_conns = [c for c in conns if c.enabled and c.rest_password_enc]
    block = None
    if not enabled_conns:
        block = "请先保存并启用至少一台 OA 服务器连接。"
    else:
        for c in enabled_conns:
            if config_service.address_status(c.base_url)["status"] != "allowed":
                block = f"已保存的 OA 地址（{c.name or c.base_url}）未在服务器放行，请核对连接区的地址许可。"
                break
            grant, _ = approval.http_grant(db, c)
            if c.base_url.startswith("http://") and not grant:
                block = ("旧版已批准的任务仍按原策略调度。恢复前请在连接区保存 HTTP 确认。"
                         if record is None and allowed
                         else f"请在连接区勾选并保存「{c.name or c.base_url}」的内网 HTTP 传输确认。")
                break
        if block is None and not any(t.enabled and c.enabled for t, c, _ in rows):
            block = "请先启用并保存至少一条公司报销流程来源。"
    conn_sig = [
        (c.id, c.name, c.base_url, c.enabled, c.rest_username, c.login_name,
         c.rest_password_enc.hex() if c.rest_password_enc else "", approval.http_grant(db, c)[1])
        for c in conns
    ]
    tpl_sig = [
        (t.id, t.connection_id, t.company, t.flow_name, t.template_code, t.field_map, t.enabled,
         s.history_start if s else None, s.history_end if s else None, s.paused if s else True,
         s.ocr_start_hour if s else None, s.ocr_end_hour if s else None)
        for t, _, s in rows
    ]
    revision = approval.digest(record, allowed, conn_sig, tpl_sig)
    return {"live_allowed": allowed, "revision": revision, "blocked_reason": block}


def switch_sync(db, body: SyncSwitch, user_id: UUID):
    config_service._config_lock(db)
    if not body.confirmed:
        raise AppError(422, "OA_SYNC_CONFIRM", "请明确确认本次后台同步操作")
    view = _switch_view(db, _rows(db))
    approval.check_revision(body.revision, view["revision"])
    if body.enabled == view["live_allowed"]:
        raise AppError(409, "OA_APPROVAL_CHANGED", "后台同步状态已变更，请刷新后核对")
    if body.enabled and view["blocked_reason"]:
        raise AppError(409, "OA_SYNC_NOT_READY", view["blocked_reason"])
    approval.switch(db, body.enabled, user_id)
    db.commit()
    return admin_view(db)


def _metrics(db, ids, now):
    if not ids:
        return {}, {}
    totals = {tid: (orders, invoices, active) for tid, orders, invoices, active in db.execute(
        select(InvoiceOAOrder.template_id, func.count(InvoiceOAOrder.id.distinct()),
               func.count(InvoiceOrderLink.identity_id.distinct()),
               func.count(InvoiceOAOrder.id.distinct()).filter(InvoiceOAOrder.flow_state == 3))
        .outerjoin(InvoiceOrderLink, InvoiceOrderLink.order_id == InvoiceOAOrder.id)
        .where(InvoiceOAOrder.template_id.in_(ids), InvoiceOAOrder.flow_state.is_distinct_from(5))
        .group_by(InvoiceOAOrder.template_id)
    )}
    tasks = {str(tid): [] for tid in ids}
    template, mode = Job.payload["template_id"].astext, Job.payload["mode"].astext
    for tid, kind, status, heartbeat in db.execute(
        select(template, mode, Job.status, Job.heartbeat_at)
        .where(Job.type == "invoice_oa_sync", Job.status.in_(("running", "queued")),
               template.in_(list(tasks)), mode.in_(_MODES)).order_by(Job.status.desc(), Job.id)
    ):
        if status == "running" and (not heartbeat or heartbeat <= now - STALE_AFTER):
            status = "stale"
        tasks[tid].append({"mode": kind, "status": status})
    return totals, tasks


def _cursor(state):
    if not state or not state.window_cursor:
        return {}
    try:
        progress = json.loads(state.window_cursor)
        if isinstance(progress, dict):
            return progress
    except (TypeError, ValueError):
        pass
    return {"invalid": True}


def _locked(state, progress):
    return bool(state and (state.covered_from or state.next_retry_at or state.failures or
                           set(progress) - {"history_receipt", "incremental_receipt"}))


def _window_facts(progress):
    result = {}
    for key in ("gap_from", "discovered_to"):
        try:
            result[key] = date.fromisoformat(progress[key])
        except (KeyError, ValueError, TypeError):
            result[key] = None
    for mode in ("history", "incremental"):
        key = mode + "_receipt"
        result[key] = result[mode + "_slice"] = None
        row = progress.get(key)
        if isinstance(row, dict) and type(row.get("returned")) is int and row["returned"] >= 0:
            try:
                start, end = date.fromisoformat(row["start"]), date.fromisoformat(row["end"])
                at = datetime.fromisoformat(row["at"])
                if start <= end and at.tzinfo is not None and type(row.get("review")) is bool:
                    result[key] = {"start": start, "end": end, "at": at, "returned": row["returned"],
                                   "review": row["review"]}
            except (KeyError, ValueError, TypeError):
                pass
        row = progress.get(mode)
        if not isinstance(row, dict) or not isinstance(row.get("signature"), list):
            continue
        try:
            lo, hi, _ = row["signature"]
            start, end = date.fromisoformat(lo), date.fromisoformat(hi)
            done, total = row["next"], row["total"]
            if start <= end and type(done) is int and type(total) is int and 0 <= done < total:
                result[mode + "_slice"] = {"start": start, "end": end, "processed": done, "total": total}
        except (KeyError, ValueError, TypeError):
            pass
    return result


def _issue_reason(failure: dict) -> str:
    code = str(failure.get("code") or "")
    if code == "ocr_deferred":
        return "ocr"
    if failure.get("blocked"):
        return "authorization"
    if code in ("archive_mismatch", "flow_review", "archive_review"):
        return "review"
    if code == "payment_unknown" or code.startswith("OA_FIELD_") or code.startswith("OA_FORM_") or code.startswith("OA_ORDER_") or code.startswith("OA_DATE_") or code.startswith("OA_ATTACHMENT_"):
        return "mapping"
    if code in ("timeout", "network", "transport"):
        return "network"
    if code in ("download_failed", "length", "attachment_set_changed"):
        return "download"
    if code in ("parse_failed", "cursor_invalid"):
        return "parse"
    return "retry"


def _issues(state):
    issues = []
    for f in (state.failures or ()) if state else ():
        if not isinstance(f, dict) or f.get("mode") not in _MODES:
            continue
        issues.append({
            "mode": f["mode"],
            "reason": _issue_reason(f),
            "attempts": int(f.get("attempts", 1)) if isinstance(f.get("attempts"), int) else 1,
        })
    return issues


def admin_view(db: Session) -> dict:
    from app.invoice_folder.service import company_coverages
    from app.invoice_oa.sync import is_archived
    from app.invoice_oa.archive_scan import metrics

    db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))
    rows = _rows(db)
    ids = [template.id for template, _, _ in rows]
    now = utcnow()
    today = now.astimezone(_SHANGHAI).date()
    counts = _open_attachment_counts(db, ids)
    totals, tasks = _metrics(db, ids, now)
    backlog = metrics(db, ids)
    items = []
    for template, conn, state in rows:
        orders, invoices, active = totals.get(template.id, (0, 0, 0))
        progress = _cursor(state)
        scan = (state.archive_scan or {}) if state else {}
        unresolved = counts.get(template.id, 0)
        items.append({
            **_window_facts(progress),
            "history_locked": _locked(state, progress),
            "last_incremental_at": state.last_incremental_at if state else None,
            "order_count": orders,
            "invoice_count": invoices,
            "tasks": tasks[str(template.id)],
            "issues": _issues(state),
            "unresolved_attachments": unresolved,
            "template_id": str(template.id),
            "connection_id": str(conn.id),
            "connection_name": conn.name or None,
            "template_code": template.template_code,
            "company": template.company,
            "flow_name": template.flow_name or "",
            "enabled": bool(template.enabled and conn.enabled),
            "paused": state.paused if state else True,
            "history_start": state.history_start if state else None,
            "history_end": state.history_end if state else None,
            "archived": is_archived(state, today, unresolved_attachments=unresolved),
            "covered_from": state.covered_from if state else None,
            "covered_to": state.covered_to if state else None,
            "monitored": bool((template.field_map or {}).get("archive_id")),
            "last_archive_at": state.last_archive_at if state else None,
            "last_backfill_at": state.last_backfill_at if state else None,
            "archive_progress": {
                "next_page": scan.get("next"), "read": scan.get("read", 0), "added": scan.get("added", 0),
                "active": active, "first_pending": 0, "history_total": 0, "history_pending": 0, "retry_at": None,
                **backlog.get(template.id, {"waiting": 0, "attachments": 0, "retry": 0}),
            },
            "last_tracking_at": state.last_tracking_at if state else None,
            "last_success_at": state.last_success_at if state else None,
            "next_retry_at": state.next_retry_at if state else None,
            "failure_count": len(state.failures or []) + unresolved if state else unresolved,
            "ocr_start_hour": state.ocr_start_hour if state else None,
            "ocr_end_hour": state.ocr_end_hour if state else None,
        })
    cov = company_coverages(db)
    return {
        **_switch_view(db, rows),
        "today": today,
        "templates": items,
        "companies": cov["companies"],
    }


def control(db: Session, template_id: UUID, changes: SyncControl, user_id: UUID):
    db.execute(text("SELECT pg_advisory_xact_lock(1936289908, 3902)"))
    template = db.get(InvoiceOATemplate, template_id)
    if template is None:
        raise NotFoundError()
    fields = changes.model_fields_set - {"revision"}
    if not fields:
        raise AppError(422, "OA_SYNC_EMPTY_CONTROL", "没有需要修改的同步设置")
    if changes.paused is False or changes.revision is not None:
        view = _switch_view(db, _rows(db))
        if changes.revision is not None or approval.sync_record(db) is not None:
            approval.check_revision(changes.revision, view["revision"])
        if changes.paused is False and view["blocked_reason"]:
            raise AppError(409, "OA_SYNC_NOT_READY", view["blocked_reason"])
    state = get_state(db, template_id, lock=True)
    today = datetime.now(_SHANGHAI).date()
    if "history_start" in fields and state.history_start != changes.history_start:
        if _locked(state, _cursor(state)):
            raise AppError(409, "OA_SYNC_HISTORY_LOCKED", "同步已有进度，不能改写历史起始日期")
        if changes.history_start and changes.history_start > today:
            raise AppError(422, "OA_SYNC_FUTURE_START", "历史起始日期不能晚于今天")
        state.window_cursor = None
        state.history_start = changes.history_start
    if "history_end" in fields:
        if changes.history_end is not None:
            if changes.history_end > today:
                raise AppError(422, "OA_SYNC_FUTURE_END", "历史截止日期不能晚于今天")
            effective_start = state.history_start
            if effective_start is not None and changes.history_end < effective_start:
                raise AppError(422, "OA_SYNC_END_BEFORE_START", "历史截止日期不能早于历史起始日期")
        state.history_end = changes.history_end
    hours = {"ocr_start_hour", "ocr_end_hour"}
    if fields & hours:
        start, end = changes.ocr_start_hour, changes.ocr_end_hour
        if not fields >= hours or (start is None) != (end is None) or (start is not None and start == end):
            raise AppError(422, "OA_SYNC_OCR_WINDOW", "OCR 时段须成对填写不同的起止小时，或同时清空")
        state.ocr_start_hour, state.ocr_end_hour = start, end
    if "paused" in fields:
        if changes.paused is None:
            raise AppError(422, "OA_SYNC_INVALID_PAUSE", "请选择暂停或继续")
        if not changes.paused and not live_allowed(db):
            raise AppError(409, "OA_SYNC_NOT_APPROVED", "请先在设置中启用后台同步")
        if not changes.paused and (not template.enabled or not db.get(InvoiceOAConnection, template.connection_id).enabled):
            raise AppError(409, "OA_SYNC_TEMPLATE_DISABLED", "请先启用连接和模板")
        if not changes.paused and any(f.get("blocked") for f in state.failures):
            state.failures = [f for f in state.failures if not f.get("blocked")]
            retries = [datetime.fromisoformat(f["retry_at"]) for f in state.failures if f.get("retry_at")]
            state.next_retry_at = min(retries) if retries else None
        state.paused = changes.paused
    if not state.paused and state.history_start is None:
        raise AppError(422, "OA_SYNC_START_REQUIRED", "继续同步前请先设置历史起始日期")
    audit.record(db, "invoice_oa_sync_control", user_id=user_id, target_type="invoice_oa_template",
                 target_id=str(template_id), detail={"changed": sorted(fields), "paused": state.paused})
    db.commit()
    return admin_view(db)


def retry_now(db: Session, template_id: UUID, user_id: UUID) -> dict:
    """清除非阻塞故障的退避等待并立即入队执行一次同步。"""
    from app.invoice_oa import job as oa_job
    from app.invoice_oa import sync as oa_sync

    db.execute(text("SELECT pg_advisory_xact_lock(1936289908, 3902)"))
    template = db.get(InvoiceOATemplate, template_id)
    if template is None:
        raise NotFoundError("OA_TEMPLATE_NOT_FOUND", "流程来源不存在")
    conn = db.get(InvoiceOAConnection, template.connection_id)
    if not live_allowed(db) or not conn or not conn.enabled or not template.enabled:
        raise AppError(409, "OA_SYNC_NOT_READY", "请先启用后台同步、服务器连接及该流程来源")
    st = get_state(db, template_id, lock=True)
    if st.paused or not st.history_start:
        raise AppError(409, "OA_SYNC_PAUSED", "该流程已暂停或未设起始日，请先恢复后再重试")
    if any(isinstance(f, dict) and f.get("blocked") for f in (st.failures or [])):
        raise AppError(409, "OA_SYNC_BLOCKED", "当前为授权或配置拦截，请核对连接后恢复同步")
    now = utcnow()
    updated = []
    for f in (st.failures or []):
        if isinstance(f, dict):
            updated.append({**f, "retry_at": now.isoformat()})
    st.failures = updated
    st.next_retry_at = now if updated else None
    if (template.field_map or {}).get("archive_id"):
        retries = db.execute(update(InvoiceArchiveItem).where(
            InvoiceArchiveItem.template_id == template_id, InvoiceArchiveItem.attempts > 0,
            InvoiceArchiveItem.due_at > now).values(due_at=now))
        if retries.rowcount:
            st.next_drain_at = now
    tid = str(template_id)
    for mode in oa_sync.due_modes(st, now, template):
        active = db.scalar(select(Job.id).where(
            Job.type == oa_job.JOB, Job.status.in_(("queued", "running")),
            Job.payload["template_id"].astext == tid, Job.payload["mode"].astext == mode,
        ).limit(1))
        if active is None:
            jobs.enqueue(db, oa_job.JOB, {"template_id": tid, "mode": mode})
    audit.record(db, "invoice_oa_sync_retry", user_id=user_id, target_type="invoice_oa_template", target_id=tid)
    db.commit()
    return admin_view(db)


def _preview_kind(file_name: str | None) -> str | None:
    if not file_name or "." not in file_name:
        return None
    ext = file_name.rsplit(".", 1)[-1].lower()
    if ext in ("jpg", "jpeg", "jfif", "png"):
        return "image"
    if ext == "pdf":
        return "pdf"
    if ext in ("zip", "rar", "7z"):
        return "archive"
    return None


def _attachment_item(db: Session, att: InvoiceOAAttachment, order: InvoiceOAOrder) -> dict:
    sources = db.scalars(select(InvoiceSource).where(InvoiceSource.attachment_id == att.id)).all()
    recognized_count = sum(1 for s in sources if s.identity_id is not None)
    failed_codes = [s.parse_status for s in sources if s.identity_id is None and s.parse_status]
    failed_count = len(failed_codes)
    if att.parse_status == "partial":
        reason_code = "PARTIAL_UNVERIFIED"
    elif failed_codes:
        reason_code = failed_codes[0]
    elif att.parse_status == "unrecognized":
        reason_code = "UNSUPPORTED_FORMAT"
    else:
        reason_code = att.parse_status.upper()
    file_name = crypto.decrypt_text(att.file_name_enc) if att.file_name_enc else None
    return {
        "attachment_id": str(att.id),
        "order_id": str(order.id),
        "order_number": crypto.decrypt_text(order.order_number_enc) if order.order_number_enc else None,
        "declared_date": order.declared_at.astimezone(_SHANGHAI).date() if order.declared_at else None,
        "payment_status": order.payment_status,
        "file_name": file_name,
        "parse_status": att.parse_status,
        "reason_code": reason_code,
        "recognized_count": recognized_count,
        "failed_count": failed_count,
        "preview_kind": _preview_kind(file_name),
    }


def list_attachments(db: Session, template_id: UUID, *, status_filter: str = "open", offset: int = 0, limit: int = 50) -> dict:
    template = db.get(InvoiceOATemplate, template_id)
    if template is None:
        raise NotFoundError("OA_TEMPLATE_NOT_FOUND", "流程来源不存在")
    q = (select(InvoiceOAAttachment, InvoiceOAOrder)
         .join(InvoiceOAOrder, InvoiceOAOrder.id == InvoiceOAAttachment.order_id)
         .where(InvoiceOAOrder.template_id == template_id, InvoiceOAOrder.flow_state.is_distinct_from(5)))
    if status_filter == "resolved":
        q = q.where(InvoiceOAAttachment.parse_status == "manual_ignored")
    else:
        q = q.where(InvoiceOAAttachment.parse_status.notin_(_RESOLVED_ATT))
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.execute(q.order_by(InvoiceOAOrder.declared_at.desc().nullslast(), InvoiceOAAttachment.id)
                      .offset(offset).limit(limit)).all()
    return {
        "total": total,
        "items": [_attachment_item(db, att, order) for att, order in rows],
    }


def ignore_attachment(db: Session, attachment_id: UUID, user_id: UUID, reason: str) -> dict:
    from app.invoice_oa.sync import clear_resolved_gap

    db.execute(text("SELECT pg_advisory_xact_lock(1936289908, 3902)"))
    att = db.scalar(select(InvoiceOAAttachment).where(InvoiceOAAttachment.id == attachment_id).with_for_update())
    if att is None:
        raise NotFoundError("OA_ATTACHMENT_NOT_FOUND", "附件记录不存在")
    order = db.get(InvoiceOAOrder, att.order_id)
    if order is None or order.flow_state == 5:
        raise NotFoundError("OA_ATTACHMENT_NOT_FOUND", "附件对应报销单不存在或已撤销")
    att.parse_status = "manual_ignored"
    db.flush()
    gap_cleared = clear_resolved_gap(db, order.template_id)
    audit.record(db, "invoice_oa_attachment_ignored", user_id=user_id, target_type="invoice_oa_attachment",
                 target_id=str(att.id), detail={"reason": reason, "gap_cleared": gap_cleared})
    item = _attachment_item(db, att, order)
    db.commit()
    return {"item": item, "gap_cleared": gap_cleared, "sync": admin_view(db)}


def unignore_attachment(db: Session, attachment_id: UUID, user_id: UUID) -> dict:
    """撤销人工忽略：将附件放回待处理清单，以便重新识别或人工补录入账。"""
    db.execute(text("SELECT pg_advisory_xact_lock(1936289908, 3902)"))
    att = db.scalar(select(InvoiceOAAttachment).where(InvoiceOAAttachment.id == attachment_id).with_for_update())
    if att is None:
        raise NotFoundError("OA_ATTACHMENT_NOT_FOUND", "附件记录不存在")
    order = db.get(InvoiceOAOrder, att.order_id)
    if order is None or order.flow_state == 5:
        raise NotFoundError("OA_ATTACHMENT_NOT_FOUND", "附件对应报销单不存在或已撤销")
    if att.parse_status != "manual_ignored":
        raise AppError(409, "OA_ATTACHMENT_NOT_IGNORED", "该附件当前不是已人工忽略状态")
    has_recognized = db.scalar(select(InvoiceSource.id).where(
        InvoiceSource.attachment_id == att.id, InvoiceSource.identity_id.is_not(None)
    ).limit(1)) is not None
    att.parse_status = "partial" if has_recognized else "unrecognized"
    db.flush()
    audit.record(db, "invoice_oa_att_unignore", user_id=user_id, target_type="invoice_oa_attachment",
                 target_id=str(att.id), detail={"restored_status": att.parse_status})
    item = _attachment_item(db, att, order)
    db.commit()
    return {"item": item, "gap_cleared": False, "sync": admin_view(db)}


def _cached_attachment_content(db: Session, attachment_id: UUID, *, client_factory=None) -> tuple[str, str, bytes]:
    """短时内存复用（60 秒、最多 4 份、不落盘），避免预览信息与翻页/切成员重复拉取 OA 原件。"""
    from app.invoice_oa.sync import fetch_attachment_content

    if client_factory is not None:
        _, ext, fname, data = fetch_attachment_content(db, attachment_id, client_factory=client_factory)
        return ext, fname, data
    key = str(attachment_id)
    now = time.monotonic()
    with _PREVIEW_CACHE_LOCK:
        for k in [k for k, (exp, *_rest) in _PREVIEW_CACHE.items() if exp <= now]:
            _PREVIEW_CACHE.pop(k, None)
        hit = _PREVIEW_CACHE.get(key)
        if hit is not None:
            _PREVIEW_CACHE.move_to_end(key)
            return hit[1], hit[2], hit[3]
    _, ext, fname, data = fetch_attachment_content(db, attachment_id)
    with _PREVIEW_CACHE_LOCK:
        _PREVIEW_CACHE[key] = (time.monotonic() + _PREVIEW_CACHE_TTL, ext, fname, data)
        _PREVIEW_CACHE.move_to_end(key)
        while len(_PREVIEW_CACHE) > _PREVIEW_CACHE_MAX:
            _PREVIEW_CACHE.popitem(last=False)
    return ext, fname, data


def _pdf_page_count(data: bytes) -> int:
    import pypdfium2

    with _PREVIEW_LOCK:
        try:
            doc = pypdfium2.PdfDocument(data)
        except Exception:
            return 0
        try:
            return min(len(doc), _PREVIEW_MAX_PAGES)
        finally:
            doc.close()


def _render_pdf_jpeg(data: bytes, page_no: int) -> bytes:
    import pypdfium2
    from PIL import Image

    with _PREVIEW_LOCK:
        try:
            doc = pypdfium2.PdfDocument(data)
        except Exception:
            raise AppError(422, "OA_PREVIEW_UNREADABLE", "该 PDF 无法渲染预览，可能已损坏或加密") from None
        try:
            total = min(len(doc), _PREVIEW_MAX_PAGES)
            if total <= 0 or page_no < 1 or page_no > total:
                raise AppError(404, "OA_PREVIEW_PAGE_NOT_FOUND", "预览页码不存在")
            page = doc[page_no - 1]
            try:
                w, h = page.get_size()
                scale = min(_PREVIEW_PDF_DPI / 72.0, _PREVIEW_MAX_SIDE / max(w, h, 1.0))
                img = page.render(scale=scale).to_pil().convert("RGB")
            finally:
                page.close()
        finally:
            doc.close()
    if max(img.size) > _PREVIEW_MAX_SIDE:
        k = _PREVIEW_MAX_SIDE / max(img.size)
        img = img.resize((max(1, math.floor(img.width * k)), max(1, math.floor(img.height * k))), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _render_image_jpeg(data: bytes) -> bytes:
    from PIL import Image

    from app.parsing.image import _open
    from app.parsing.model import ParseError

    try:
        img = _open(data)
    except ParseError:
        raise AppError(422, "OA_PREVIEW_UNREADABLE", "该图片无法读取预览") from None
    if max(img.size) > _PREVIEW_MAX_SIDE:
        k = _PREVIEW_MAX_SIDE / max(img.size)
        img = img.resize((max(1, math.floor(img.width * k)), max(1, math.floor(img.height * k))), Image.LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def preview_attachment_info(db: Session, attachment_id: UUID, user_id: UUID, *, client_factory=None) -> dict:
    """读取待核对附件的在线预览元信息（页数或压缩包成员清单），原件仅在内存中短时驻留。"""
    from app.invoice_folder import archives

    ext, fname, data = _cached_attachment_content(db, attachment_id, client_factory=client_factory)
    if ext in ("jpg", "png"):
        result = {"kind": "image", "file_name": fname, "page_count": 1, "members": []}
    elif ext == "pdf":
        pages = _pdf_page_count(data)
        if pages <= 0:
            raise AppError(422, "OA_PREVIEW_UNREADABLE", "该 PDF 无法渲染预览，可能已损坏或加密")
        result = {"kind": "pdf", "file_name": fname, "page_count": pages, "members": []}
    elif ext in archives.ARCHIVE_EXTS:
        try:
            raw_members = archives.expand_oa_archive(data, ext)
        except AppError:
            raise AppError(422, "OA_PREVIEW_UNREADABLE", "压缩包无法解压预览（可能已加密、损坏或超限）") from None
        members = []
        for idx, (m_name, m_ext, m_body) in enumerate(raw_members, start=1):
            norm_ext = m_ext.lower().lstrip(".")
            if norm_ext in ("jpg", "jpeg", "jfif", "png"):
                pkind, pages = "image", 1
            elif norm_ext == "pdf":
                pages = _pdf_page_count(m_body)
                pkind = "pdf" if pages > 0 else None
            else:
                pkind, pages = None, 0
            members.append({
                "index": idx,
                "name": m_name,
                "ext": norm_ext,
                "size": len(m_body),
                "preview_kind": pkind,
                "page_count": pages,
            })
        result = {"kind": "archive", "file_name": fname, "page_count": 0, "members": members}
    else:
        raise AppError(422, "OA_PREVIEW_UNSUPPORTED", "该附件格式不支持在线预览")
    audit.record(db, "invoice_oa_attachment_preview", user_id=user_id, target_type="invoice_oa_attachment",
                 target_id=str(attachment_id), detail={"kind": result["kind"], "members": len(result["members"])})
    db.commit()
    return result


def preview_attachment_page(db: Session, attachment_id: UUID, user_id: UUID, *,
                            page: int = 1, member: int | None = None, client_factory=None) -> bytes:
    """在内存中将待核对附件（或压缩包指定成员）渲染为 JPEG 预览图返回。"""
    from app.invoice_folder import archives

    ext, _fname, data = _cached_attachment_content(db, attachment_id, client_factory=client_factory)
    target_ext, target_bytes = ext, data
    if ext in archives.ARCHIVE_EXTS:
        if member is None:
            raise AppError(422, "OA_PREVIEW_MEMBER_REQUIRED", "请先选择压缩包内的文件进行预览")
        try:
            raw_members = archives.expand_oa_archive(data, ext)
        except AppError:
            raise AppError(422, "OA_PREVIEW_UNREADABLE", "压缩包无法解压预览") from None
        if member < 1 or member > len(raw_members):
            raise AppError(404, "OA_PREVIEW_MEMBER_NOT_FOUND", "压缩包成员不存在")
        _, m_ext, m_body = raw_members[member - 1]
        target_ext = m_ext.lower().lstrip(".")
        target_bytes = m_body
    elif member is not None:
        raise AppError(422, "OA_PREVIEW_UNSUPPORTED", "非压缩包附件不支持指定成员序号")

    if target_ext in ("jpg", "jpeg", "jfif", "png"):
        jpeg = _render_image_jpeg(target_bytes)
    elif target_ext == "pdf":
        jpeg = _render_pdf_jpeg(target_bytes, page)
    else:
        raise AppError(422, "OA_PREVIEW_UNSUPPORTED", "该文件格式不支持在线预览")
    audit.record(db, "invoice_oa_attachment_preview", user_id=user_id, target_type="invoice_oa_attachment",
                 target_id=str(attachment_id), detail={"page": page, "member": member})
    db.commit()
    return jpeg


def manual_record_attachment(db: Session, attachment_id: UUID, user_id: UUID,
                             body: ManualEntriesRequest) -> dict:
    """管理员对照预览图人工补录 1～20 张有效票据入库并触发查重，默认清除该附件待核对状态与覆盖缺口。"""
    from decimal import Decimal, InvalidOperation

    from app.invoice.model import Invoice
    from app.invoice_folder import service as folder_service
    from app.invoice_folder.identity import IdentityError, normalize_manual_entry
    from app.invoice_oa.sync import clear_resolved_gap

    parsed_entries = []
    seen_canonical: set[str] = set()
    err_tips = {
        "INVALID_DIGITAL_NUMBER": "数电票/客票号码须为 20 位数字",
        "INVALID_TRADITIONAL_IDENTITY": "传统发票须填写 10 或 12 位发票代码与 8 位发票号码",
        "INVALID_FISCAL_IDENTITY": "财政电子票据须填写 8 位票据代码与 10 位票据号码",
        "INVALID_OTHER_IDENTITY": "国际/其他票据编号须为 4～64 位字母、数字、/、- 或 _",
        "INVALID_AMOUNT": "金额格式不正确",
    }
    for idx, entry in enumerate(body.entries, start=1):
        amt: Decimal | None = None
        if entry.total is not None and entry.total.strip():
            raw_amt = entry.total.strip().replace(",", "").replace("¥", "").replace("￥", "")
            try:
                amt = Decimal(raw_amt)
            except InvalidOperation:
                raise AppError(422, "MANUAL_ENTRY_INVALID", f"第 {idx} 条金额格式不正确") from None
        try:
            norm = normalize_manual_entry(entry.kind, entry.number, entry.code, total=amt)
        except IdentityError as exc:
            tip = err_tips.get(exc.reason, "票据编号格式不正确")
            raise AppError(422, "MANUAL_ENTRY_INVALID", f"第 {idx} 条：{tip}") from None
        if norm.canonical in seen_canonical:
            continue
        seen_canonical.add(norm.canonical)
        inv = Invoice(
            source="manual",
            kind=entry.kind,
            number=norm.number,
            code=norm.code,
            date=entry.issue_date.isoformat() if entry.issue_date else "",
            amount=norm.amount,
            total=norm.total,
        )
        parsed_entries.append((norm, inv))

    db.execute(text("SELECT pg_advisory_xact_lock(1936289908, 3902)"))
    att = db.scalar(select(InvoiceOAAttachment).where(InvoiceOAAttachment.id == attachment_id).with_for_update())
    if att is None:
        raise NotFoundError("OA_ATTACHMENT_NOT_FOUND", "附件记录不存在")
    order = db.get(InvoiceOAOrder, att.order_id)
    if order is None or order.flow_state == 5:
        raise NotFoundError("OA_ATTACHMENT_NOT_FOUND", "附件对应报销单不存在或已撤销")
    folder_service.record_manual_oa_invoices(db, att, parsed_entries, mark_resolved=body.mark_resolved)
    folder_service.refresh_oa_order(db, order)
    db.flush()
    gap_cleared = clear_resolved_gap(db, order.template_id) if body.mark_resolved else False
    audit.record(db, "invoice_oa_manual_entry", user_id=user_id, target_type="invoice_oa_attachment",
                 target_id=str(att.id), detail={"count": len(parsed_entries), "gap_cleared": gap_cleared})
    item = _attachment_item(db, att, order)
    db.commit()
    return {"item": item, "added": len(parsed_entries), "gap_cleared": gap_cleared, "sync": admin_view(db)}


def reparse_attachment_action(db: Session, attachment_id: UUID, user_id: UUID, *, client_factory=None) -> dict:
    from app.invoice_oa.sync import reparse_attachment

    att, gap_cleared = reparse_attachment(db, attachment_id, client_factory=client_factory)
    order = db.get(InvoiceOAOrder, att.order_id)
    audit.record(db, "invoice_oa_attachment_reparse", user_id=user_id, target_type="invoice_oa_attachment",
                 target_id=str(att.id), detail={"parse_status": att.parse_status, "gap_cleared": gap_cleared})
    item = _attachment_item(db, att, order)
    db.commit()
    return {"item": item, "gap_cleared": gap_cleared, "sync": admin_view(db)}


def folder_coverage(db: Session) -> dict:
    from app.invoice_folder.service import company_coverages

    rows = _rows(db, enabled_only=True)
    counts = _open_attachment_counts(db, [t.id for t, _, _ in rows])
    states = [s for _, _, s in rows if s]
    summary = company_coverages(db)
    companies = summary["companies"]
    full = bool(companies) and len(states) == len(rows)
    start, end = summary["covered_from"], summary["covered_to"]
    if not full or start is None or end is None or start > end:
        start = end = None
    last = min(s.last_success_at for s in states) if full and all(s.last_success_at for s in states) else None
    allowed = live_allowed(db)
    return {
        "live_allowed": allowed,
        "ready": bool(allowed and full and start and last and summary["complete"]
                      and all(not s.paused and s.history_start for s in states)),
        "covered_from": start,
        "covered_to": end,
        "last_success_at": last,
        "failure_count": sum(len(s.failures or []) for s in states) + sum(counts.values()),
        "company_count": len(companies),
        "companies": companies,
    }
