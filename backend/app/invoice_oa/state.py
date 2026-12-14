"""后台调度由授权人员明确控制，部署侧独立限制目标地址，每家公司单独恢复。"""
import json
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.db.base import utcnow
from app.db.jobs import STALE_AFTER
from app.db.models import (
    InvoiceOAConnection, InvoiceOATemplate, InvoiceOAOrder, InvoiceOAAttachment, InvoiceSyncState,
    InvoiceOrderLink, Job,
)
from app.invoice_oa import approval, config_service
from app.invoice_oa.approval import live_allowed
from app.security.errors import AppError, NotFoundError

_SHANGHAI = ZoneInfo("Asia/Shanghai")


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
    paused: bool | None = Field(default=None, strict=True)
    ocr_start_hour: int | None = Field(default=None, ge=0, le=23, strict=True)
    ocr_end_hour: int | None = Field(default=None, ge=0, le=23, strict=True)


def _rows(db, *, enabled_only=False):
    query = (select(InvoiceOATemplate, InvoiceOAConnection.enabled, InvoiceSyncState)
             .join(InvoiceOAConnection, InvoiceOAConnection.id == InvoiceOATemplate.connection_id)
             .outerjoin(InvoiceSyncState, InvoiceSyncState.template_id == InvoiceOATemplate.id)
             .order_by(InvoiceOATemplate.company, InvoiceOATemplate.template_code))
    if enabled_only:
        query = query.where(InvoiceOAConnection.enabled, InvoiceOATemplate.enabled)
    return db.execute(query).all()


def _open_attachment_counts(db, ids):
    # 不向经办人泄露单号、下载引用、姓名或服务器错误。未支持的附件不会因为分窗结束而消失。
    if not ids:
        return {}
    return dict(db.execute(
        select(InvoiceOAOrder.template_id, func.count(InvoiceOAAttachment.id))
        .join(InvoiceOAAttachment, InvoiceOAAttachment.order_id == InvoiceOAOrder.id)
        .where(InvoiceOAOrder.template_id.in_(ids),
               InvoiceOAAttachment.parse_status.in_(("unrecognized", "partial", "unsupported")))
        .group_by(InvoiceOAOrder.template_id)
    ).all())


class SyncSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)
    confirmed: bool = Field(strict=True)
    revision: str = Field(min_length=64, max_length=64)


def _switch_view(db, rows):
    conn = config_service._connection(db)
    grant, http_revision = approval.http_grant(db, conn)
    record = approval.sync_record(db)
    allowed = approval.enabled(record)
    block = None
    if not conn or not conn.enabled or not conn.rest_password_enc:
        block = "请先保存并启用上方的 OA 服务器连接。"
    elif config_service.address_status(conn.base_url)["status"] != "allowed":
        block = "已保存的 OA 地址未在服务器放行，请核对连接区的地址许可。"
    elif conn.base_url.startswith("http://") and not grant:
        block = ("旧版已批准的任务仍按原策略调度。恢复前请在连接区保存 HTTP 确认。"
                 if record is None and allowed else "请在连接区勾选并保存此地址的内网 HTTP 传输确认。")
    elif not any(t.enabled for t, _, _ in rows):
        block = "请先启用并保存至少一个 OA 来源流程。"
    # 确认针对这一次看到的连接、映射和起始日期。旧页面不能恢复新一轮已暂停的调度。
    revision = approval.digest(record, allowed, http_revision,
                               (conn.id, conn.base_url, conn.enabled, conn.rest_username, conn.login_name,
                                conn.rest_password_enc.hex()) if conn else None,
                               [(t.id, t.company, t.template_code, t.field_map, t.enabled,
                                 s.history_start if s else None, s.paused if s else True,
                                 s.ocr_start_hour if s else None, s.ocr_end_hour if s else None)
                                for t, _, s in rows])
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


_MODES = ("history", "incremental", "unpaid", "paid")


def _metrics(db, ids, now):
    # 管理页只读本地汇总与未结束的任务；不读取 OA，不把 jobs 的完成状态当作业务成功。
    if not ids:
        return {}, {}
    totals = {tid: (orders, invoices) for tid, orders, invoices in db.execute(
        select(InvoiceOAOrder.template_id, func.count(InvoiceOAOrder.id.distinct()),
               func.count(InvoiceOrderLink.identity_id.distinct()))
        .outerjoin(InvoiceOrderLink, InvoiceOrderLink.order_id == InvoiceOAOrder.id)
        .where(InvoiceOAOrder.template_id.in_(ids)).group_by(InvoiceOAOrder.template_id)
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
    # 不因新增匿名回执锁住原本可编辑的起始日；已有分片、缺口或未知旧游标则仍锁定。
    return bool(state and (state.covered_from or state.next_retry_at or state.failures or
                           set(progress) - {"history_receipt", "incremental_receipt"}))


def _window_facts(progress):
    # 白名单投影，绝不返回内部指纹、原文、异常消息、凭据、单号或完整游标。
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


def _issues(state):
    issues = []
    for f in (state.failures or ()) if state else ():
        if not isinstance(f, dict) or f.get("mode") not in _MODES:
            continue
        code = f.get("code")
        reason = ("ocr" if code == "ocr_deferred" else "authorization" if f.get("blocked")
                  else "mapping" if code == "payment_unknown" else "retry")
        issues.append({"mode": f["mode"], "reason": reason})
    return issues


def admin_view(db: Session) -> dict:
    db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))
    rows = _rows(db)
    ids = [template.id for template, _, _ in rows]
    now = utcnow()
    counts = _open_attachment_counts(db, ids)
    totals, tasks = _metrics(db, ids, now)
    items = []
    for template, connection_enabled, state in rows:
        orders, invoices = totals.get(template.id, (0, 0))
        progress = _cursor(state)
        items.append({
            **_window_facts(progress), "history_locked": _locked(state, progress),
            "last_incremental_at": state.last_incremental_at if state else None,
            "order_count": orders, "invoice_count": invoices, "tasks": tasks[str(template.id)],
            "issues": _issues(state), "unresolved_attachments": counts.get(template.id, 0),
            "template_id": str(template.id), "company": template.company,
            "enabled": bool(template.enabled and connection_enabled),
            "paused": state.paused if state else True, "history_start": state.history_start if state else None,
            "covered_from": state.covered_from if state else None, "covered_to": state.covered_to if state else None,
            "last_success_at": state.last_success_at if state else None, "next_retry_at": state.next_retry_at if state else None,
            "failure_count": len(state.failures or []) + counts.get(template.id, 0) if state else counts.get(template.id, 0),
            "ocr_start_hour": state.ocr_start_hour if state else None, "ocr_end_hour": state.ocr_end_hour if state else None,
        })
    return {**_switch_view(db, rows), "today": now.astimezone(_SHANGHAI).date(), "templates": items}


def control(db: Session, template_id: UUID, changes: SyncControl, user_id: UUID):
    # 与更改 OA 配置串行；读取/写入同一模板的任务与控制操作再以状态行锁同步。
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
    if "history_start" in fields and state.history_start != changes.history_start:
        if _locked(state, _cursor(state)):
            raise AppError(409, "OA_SYNC_HISTORY_LOCKED", "同步已有进度，不能改写历史起始日期")
        if changes.history_start and changes.history_start > datetime.now(_SHANGHAI).date():
            raise AppError(422, "OA_SYNC_FUTURE_START", "历史起始日期不能晚于今天")
        state.window_cursor = None
        state.history_start = changes.history_start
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
            # 明确继续仅解开权限/部署阻塞。不清空普通瞬时故障、原定退避或窗口进度。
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


def folder_coverage(db: Session) -> dict:
    from app.invoice_folder.service import coverage

    rows = _rows(db, enabled_only=True)
    counts = _open_attachment_counts(db, [t.id for t, _, _ in rows])
    states = [s for _, _, s in rows if s]
    summary = coverage(db)
    full = len({template.company for template, _, _ in rows}) >= 2 and len(states) == len(rows)
    start, end = summary["covered_from"], summary["covered_to"]
    if not full or start is None or end is None or start > end:
        start = end = None
    # 对两家共同覆盖而言应取较早的最近成功值，而不是某个模板的最新重试时间。
    last = min(s.last_success_at for s in states) if full and all(s.last_success_at for s in states) else None
    allowed = live_allowed(db)
    return {"live_allowed": allowed, "ready": bool(allowed and full and start and last and summary["complete"]
                                                  and all(not s.paused and s.history_start for s in states)),
            "covered_from": start, "covered_to": end, "last_success_at": last,
            "failure_count": sum(len(s.failures or []) for s in states) + sum(counts.values())}
