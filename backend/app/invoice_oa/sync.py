"""致远只读同步：一个有界事务处理一个模板的一段窗口或支付复查；不保存响应原文。"""
import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select, text

from app.db.models import InvoiceOAConnection, InvoiceOATemplate, InvoiceOAOrder, InvoiceOAAttachment, InvoiceSyncState
from app.invoice_folder.service import refresh_oa_order
from app.invoice_oa import mapper, state
from app.invoice_oa.attachments import AttachmentRetry, process_attachment
from app.invoice_oa.client import OAClient, OAError
from app.invoice_oa.config_service import controlled_base, template_rules
from app.security import crypto
from app.security.errors import AppError

_ZONE = ZoneInfo("Asia/Shanghai")
_MODES = ("history", "incremental", "unpaid", "paid")
_INTERVAL = {"incremental": timedelta(minutes=5), "unpaid": timedelta(minutes=30), "paid": timedelta(days=1)}
WINDOW_DAYS = 7
FLOWS_PER_JOB = 8
DOWNLOADS_PER_JOB = 4
_TERMINAL = {"recognized", "ignored", "partial", "unrecognized"}


def _result(status, code, mode=None):
    return {"status": status, "code": code, "kind": mode}


def _due(s, mode, now):
    for failure in s.failures or ():
        if isinstance(failure, dict) and failure.get("mode") == mode:
            try:
                if datetime.fromisoformat(failure["retry_at"]) > now:
                    return False
            except (TypeError, ValueError, KeyError):
                return False  # 无法解释旧游标时不冒进；管理页可见异常。
    today = now.astimezone(_ZONE).date()
    if mode == "history":
        return s.history_start <= today and (s.covered_to is None or s.covered_to < today)
    last = getattr(s, "last_" + mode + "_at")
    return (last is None or now - last >= _INTERVAL[mode]) and s.history_start <= today


def due_kind(s, now):
    if s.paused or not s.history_start:
        return None
    # 首轮先历史；其后把较短的支付/增量轮次插在历史窗口之间，避免多年回溯饿死今日任务。
    choices = ("history", "incremental", "unpaid", "paid") if s.covered_to is None else (
        "incremental", "unpaid", "paid", "history")
    for mode in choices:
        if _due(s, mode, now):
            return mode
    return None


def _failure(s, mode, code, now):
    previous = next((f for f in (s.failures or []) if f.get("mode") == mode), {})
    attempts = min(10, int(previous.get("attempts", 0)) + 1)
    delay = 60 if code == "ocr_deferred" else min(3600, 60 * 2 ** (attempts - 1))
    retry = now + timedelta(seconds=delay)
    _set_failure(s, mode, {"mode": mode, "code": code, "attempts": attempts, "retry_at": retry.isoformat()})


def _set_failure(s, mode, value=None):
    failures = [f for f in (s.failures or []) if f.get("mode") != mode]
    if value:
        failures.append(value)
    s.failures = failures
    retries = [datetime.fromisoformat(f["retry_at"]) for f in failures if f.get("retry_at")]
    s.next_retry_at = min(retries) if retries else None


def _progress(s):
    try:
        result = json.loads(s.window_cursor) if s.window_cursor else {}
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (ValueError, TypeError):
        raise OAError("cursor_invalid") from None


def _apply_order(db, client, template, flow_id, budget, allow_ocr, *, recheck=False):
    labels, paid, unpaid = template_rules(template)
    form = mapper.map_form(client.detail(flow_id), labels, paid_values=paid, unconfirmed_values=unpaid)
    if form.payment_status == "unknown":
        raise OAError("payment_unknown")
    row = db.scalar(select(InvoiceOAOrder).where(InvoiceOAOrder.template_id == template.id,
                                                 InvoiceOAOrder.flow_id == flow_id))
    if row is None:
        row = InvoiceOAOrder(template_id=template.id, flow_id=flow_id, company=template.company)
        db.add(row)
    if not row.order_number_enc or crypto.decrypt_text(row.order_number_enc) != form.order_number:
        row.order_number_enc = crypto.encrypt_text(form.order_number)
    row.payment_status = form.payment_status
    row.declared_at, row.declared_day_only = form.declared_at, form.declared_day_only
    row.paid_at, row.paid_day_only = form.paid_at, form.paid_day_only
    db.flush()
    if recheck:
        refresh_oa_order(db, row)
        return "ok"  # 仅复查支付字段；不重复下载附件。
    matched = mapper.match_attachments(client.attachments(flow_id), flow_id, form.attachment_ref)
    if not matched:
        raise OAError("attachment_unmatched")
    prior = set(db.scalars(select(InvoiceOAAttachment.file_id).where(InvoiceOAAttachment.order_id == row.id)))
    if prior.difference(ref.file_id for ref in matched):
        # 电子发票控件不再含已入账附件时不删除历史、也不沿用旧关联来宣称已核验。
        raise OAError("attachment_set_changed")
    review = False
    for ref in matched:
        status = db.scalar(select(InvoiceOAAttachment.parse_status)
                           .where(InvoiceOAAttachment.order_id == row.id, InvoiceOAAttachment.file_id == ref.file_id))
        if status not in _TERMINAL:
            if not budget[0]:
                return "more"
            budget[0] -= 1
            status = process_attachment(db, client, row, ref, allow_ocr=allow_ocr)
        review |= status in ("partial", "unrecognized")
    refresh_oa_order(db, row)
    return "review" if review else "ok"


def _window(db, client, t, s, mode, now):
    today = now.astimezone(_ZONE).date()
    progress = _progress(s)
    lo = max(s.history_start, today - timedelta(days=2)) if mode == "incremental" else (
        s.covered_to or s.history_start)
    hi = today if mode == "incremental" else min(today, lo + timedelta(days=WINDOW_DAYS - 1))
    flows = sorted(set(client.finished(t.template_code, lo, hi)))
    fingerprint = hashlib.sha256(json.dumps(flows, separators=(",", ":")).encode()).hexdigest()
    signature = [lo.isoformat(), hi.isoformat(), fingerprint]
    old = progress.get(mode, {})
    index = old.get("next", 0) if old.get("signature") == signature else 0
    if type(index) is not int or not 0 <= index <= len(flows):
        raise OAError("cursor_invalid")
    # 哈希变化从窗首重扫；按 (template,flow)/(order,file) 和风险幂等键收敛。
    budget = [DOWNLOADS_PER_JOB]
    stop = min(len(flows), index + FLOWS_PER_JOB)
    for i in range(index, stop):
        outcome = _apply_order(db, client, t, flows[i], budget, state.ocr_allowed(s, now))
        if outcome == "review":
            # 识别待核验与网络失败区分。持久保留附件级结果，不继续假装此区间覆盖成功。
            _failure(s, mode, "attachment_review_required", now)
            return _result("deferred", "attachment_review_required", mode)
        if outcome == "more":
            stop = i
            break
    if stop < len(flows):
        progress[mode] = {"signature": signature, "next": stop}
        s.window_cursor = json.dumps(progress, separators=(",", ":"))
        return _result("partial", "bounded_slice", mode)
    progress.pop(mode, None)
    s.window_cursor = json.dumps(progress, separators=(",", ":")) if progress else None
    # 增量窗不能跨过未完成的历史窗口。要有可证明连续的覆盖才扩展起讫。
    if lo == s.history_start and s.covered_from is None:
        s.covered_from, s.covered_to = lo, hi
    elif s.covered_to and lo <= s.covered_to + timedelta(days=1):
        s.covered_to = max(s.covered_to, hi)
    s.last_success_at = now
    if mode == "incremental" or hi == today:
        s.last_incremental_at = now
    return _result("done", "window_finished", mode)


def _payments(db, client, t, s, mode, now):
    pending = mode == "unpaid"
    attr = mode + "_cursor"
    query = select(InvoiceOAOrder).where(InvoiceOAOrder.template_id == t.id,
                                         InvoiceOAOrder.payment_status == ("unconfirmed" if pending else "paid"))
    if not pending:
        since = now - timedelta(days=30)
        query = query.where(or_(InvoiceOAOrder.paid_at >= since,
                                InvoiceOAOrder.paid_at.is_(None) & or_(
                                    InvoiceOAOrder.declared_at >= since, InvoiceOAOrder.declared_at.is_(None))))
    cursor = getattr(s, attr)
    if cursor:
        try:
            after = uuid.UUID(cursor)
        except ValueError:
            raise OAError("cursor_invalid") from None
        query = query.where(InvoiceOAOrder.id > after)
    batch = db.scalars(query.order_by(InvoiceOAOrder.id).limit(FLOWS_PER_JOB + 1)).all()
    for order in batch[:FLOWS_PER_JOB]:
        _apply_order(db, client, t, order.flow_id, [0], False, recheck=True)
    if len(batch) > FLOWS_PER_JOB:
        setattr(s, attr, str(batch[FLOWS_PER_JOB - 1].id))
        return _result("partial", "bounded_slice", mode)
    setattr(s, attr, None)
    setattr(s, "last_" + mode + "_at", now)
    return _result("done", "payments_checked", mode)


def run_template(db, template_id, *, now=None, client_factory=None, kind="auto"):
    """注册队列与 Mock 测试共用，调用者提供独立事务。模式不接受前端透传。"""
    now = now or datetime.now(UTC)
    if now.tzinfo is None or kind not in ("auto", *_MODES):
        raise ValueError("invalid_sync_request")
    if not state.live_allowed():
        return _result("disabled", "field_gate_closed")
    # 范围是事务而非进程：多 worker 或多次排队仍只有一个 OA 下载在途。
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908, 3903)")) or not db.scalar(
            text("SELECT pg_try_advisory_xact_lock_shared(1936289908, 3902)")):
        db.rollback()
        return _result("deferred", "busy")
    s = db.scalar(select(InvoiceSyncState).where(InvoiceSyncState.template_id == template_id).with_for_update())
    t = db.get(InvoiceOATemplate, template_id)
    c = db.get(InvoiceOAConnection, t.connection_id) if t else None
    if not (s and t and c and c.enabled and t.enabled and not s.paused and s.history_start):
        db.rollback()
        return _result("disabled", "not_configured")
    mode = due_kind(s, now) if kind == "auto" else kind
    if mode is None or not _due(s, mode, now):
        db.rollback()
        return _result("idle", "not_due", mode)
    try:
        # 外层持锁直到状态/退避提交；失败只回滚当次窗口切片，旧游标不推进。
        with db.begin_nested():
            base = controlled_base(c.base_url, allow_http=c.base_url.startswith("http://"))
            password = crypto.decrypt_text(c.rest_password_enc)
            factory = client_factory or OAClient
            with factory(base, allow_http=base.startswith("http://")) as client:
                client.login(c.rest_username, password)
                if mode in ("history", "incremental"):
                    client.login(c.rest_username, password, login_name=c.login_name)
                    result = _window(db, client, t, s, mode, now)
                else:
                    result = _payments(db, client, t, s, mode, now)
    except (OAError, mapper.MappingError, AttachmentRetry, AppError) as exc:
        code = exc.code
        _failure(s, mode, code, now)
        result = _result("deferred" if code == "ocr_deferred" else "failed", code, mode)
    except Exception:
        # 包括库/解析异常；不写可能附带 URL、票面值或凭据的异常消息。
        _failure(s, mode, "sync_internal", now)
        result = _result("failed", "sync_internal", mode)
    else:
        if result["status"] != "deferred":
            _set_failure(s, mode)
    db.commit()
    return result
