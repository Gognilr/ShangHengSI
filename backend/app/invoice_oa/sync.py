"""致远只读同步：一个有界事务处理一个模板的一段窗口或支付复查；不保存响应原文。"""
import hashlib
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, or_, select, text

from app.db.models import (
    InvoiceOAConnection, InvoiceOATemplate, InvoiceOAOrder, InvoiceOAAttachment,
    InvoiceOrderLink, InvoiceRiskEvent, InvoiceSource, InvoiceSyncState,
)
from app.audit import service as audit
from app.invoice_folder.service import refresh_oa_order
from app.invoice_oa import approval, mapper, state
from app.invoice_oa.attachments import AttachmentRetry, process_attachment
from app.invoice_oa.client import OAClient, OAError
from app.invoice_oa.config_service import controlled_base, template_rules
from app.security import crypto
from app.security.errors import AppError, NotFoundError

_ZONE = ZoneInfo("Asia/Shanghai")
_MODES = ("history", "incremental", "unpaid", "paid")
_INTERVAL = {"incremental": timedelta(minutes=5), "unpaid": timedelta(minutes=30), "paid": timedelta(days=1)}
WINDOW_DAYS = 7
FLOWS_PER_JOB = 8
DOWNLOADS_PER_JOB = 4
_BLOCKING = {"forbidden", "permission_2248", "unauthorized", "credentials", "binding", "OA_ORIGIN_NOT_ALLOWED",
             "OA_INVALID_BASE_URL", "origin", "redirect", "tls"}
_RESOLVED = {"recognized", "ignored", "manual_ignored"}
_TERMINAL = _RESOLVED | {"partial", "unrecognized"}


def _result(status, code, mode=None):
    return {"status": status, "code": code, "kind": mode}


class _ReadSession:
    """先普通认证读取表单，需要首次下载时才绑定人员。只对 GET 的 401 有界重认证一次。"""

    def __init__(self, raw, config, password):
        self.raw, self.config, self.password = raw, config, password
        self.ready, self.renewed = set(), set()

    def _login(self, bound):
        self.raw.login(self.config.rest_username, self.password, login_name=self.config.login_name if bound else None)
        self.ready.add(bound)

    def _read(self, method, *args, bound=False, **kwargs):
        if bound not in self.ready:
            self._login(bound)  # 登录被拒绝不重试
        try:
            return method(*args, **kwargs)
        except OAError as exc:
            if exc.code != "unauthorized" or bound in self.renewed:
                raise
        self.renewed.add(bound)
        self._login(bound)
        return method(*args, **kwargs)

    def finished(self, *args):
        return self._read(self.raw.finished, *args)

    def detail(self, *args):
        return self._read(self.raw.detail, *args)

    def attachments(self, *args):
        return self._read(self.raw.attachments, *args)

    def download(self, *args, **kwargs):
        return self._read(self.raw.download, *args, bound=True, **kwargs)


def _target_end(s, today: date) -> date:
    """已停用旧流程以 history_end 为目标终点，在用流程以今日为终点。"""
    return min(s.history_end, today) if s.history_end else today


def is_archived(s, today: date, *, unresolved_attachments: int = 0) -> bool:
    """旧流程设置了 history_end 且已连续覆盖到该日、无失败与缺口时视为已归档完成。"""
    if not s or not s.history_end or not s.history_start:
        return False
    return bool(
        s.covered_from is not None
        and s.covered_to is not None
        and s.covered_to >= min(s.history_end, today)
        and not (s.failures or [])
        and not unresolved_attachments
    )


def _front(s):
    # 人工核验缺口后仍可发现其他单据，此处的发现进度绝不作为对外的已验证覆盖。
    value = _progress(s).get("discovered_to")
    return date.fromisoformat(value) if value else s.covered_to


def _due(s, mode, now):
    for failure in s.failures or ():
        if isinstance(failure, dict) and failure.get("mode") == mode:
            try:
                if datetime.fromisoformat(failure["retry_at"]) > now:
                    return False
            except (TypeError, ValueError, KeyError):
                return False  # 无法解释旧游标时不冒进；管理页可见异常。
    today = now.astimezone(_ZONE).date()
    target = _target_end(s, today)
    if mode == "history":
        return s.history_start <= target and (_front(s) is None or _front(s) < target)
    if mode == "incremental" and s.history_end is not None and s.history_end < today:
        # 已停用旧流程超过截止日后不再高频做最近 3 天的增量扫描
        return False
    last = getattr(s, "last_" + mode + "_at")
    return (last is None or now - last >= _INTERVAL[mode]) and s.history_start <= today


def due_modes(s, now):
    if s.paused or not s.history_start:
        return ()
    # 首轮先历史；其后把较短的支付/增量轮次插在历史窗口之间，避免多年回溯饿死今日任务。
    choices = ("history", "incremental", "unpaid", "paid") if _front(s) is None else (
        "incremental", "unpaid", "paid", "history")
    return tuple(mode for mode in choices if _due(s, mode, now))


def due_kind(s, now):
    return next(iter(due_modes(s, now)), None)


def _failure(s, mode, code, now):
    previous = next((f for f in (s.failures or []) if f.get("mode") == mode), {})
    attempts = min(10, int(previous.get("attempts", 0)) + 1)
    if code in _BLOCKING:
        s.paused = True
        _set_failure(s, mode, {"mode": mode, "code": code, "attempts": attempts, "blocked": True})
        return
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


def clear_resolved_gap(db, template_id: uuid.UUID) -> bool:
    """若该流程下已无待核对附件，自动清除 gap_from 缺口标记，让历史覆盖恢复推进。"""
    s = db.scalar(select(InvoiceSyncState).where(InvoiceSyncState.template_id == template_id).with_for_update())
    if s is None or not s.window_cursor:
        return False
    try:
        progress = _progress(s)
    except OAError:
        return False
    if "gap_from" not in progress:
        return False
    unresolved = select(InvoiceOAAttachment.id).join(
        InvoiceOAOrder, InvoiceOAOrder.id == InvoiceOAAttachment.order_id
    ).where(InvoiceOAOrder.template_id == template_id, InvoiceOAAttachment.parse_status.notin_(_RESOLVED))
    if db.scalar(select(unresolved.exists())):
        return False
    progress.pop("discovered_to", None)
    progress.pop("gap_from", None)
    progress.pop("history", None)
    s.window_cursor = json.dumps(progress, separators=(",", ":"))
    return True


def _apply_order(db, client, template, flow_id, budget, allow_ocr, *, recheck=False, allow_in_progress=False):
    labels, paid, unpaid = template_rules(template)
    form = mapper.map_form(client.detail(flow_id), labels, paid_values=paid, unconfirmed_values=unpaid)
    payment_status = form.payment_status
    if payment_status == "unknown":
        if allow_in_progress:
            # 刚发起/审批中的在途报销单尚未填写支付情况，统一记为待支付参与查重。
            payment_status = "unconfirmed"
        else:
            raise OAError("payment_unknown")
    row = db.scalar(select(InvoiceOAOrder).where(InvoiceOAOrder.template_id == template.id,
                                                 InvoiceOAOrder.flow_id == flow_id))
    if row is None:
        row = InvoiceOAOrder(template_id=template.id, flow_id=flow_id, company=template.company)
        db.add(row)
    if not row.order_number_enc or crypto.decrypt_text(row.order_number_enc) != form.order_number:
        row.order_number_enc = crypto.encrypt_text(form.order_number)
    row.payment_status = payment_status
    row.declared_at, row.declared_day_only = form.declared_at, form.declared_day_only
    row.paid_at, row.paid_day_only = form.paid_at, form.paid_day_only
    db.flush()
    if recheck:
        refresh_oa_order(db, row)
        return "ok"  # 仅复查支付字段；不重复下载附件。
    prior = set(db.scalars(select(InvoiceOAAttachment.file_id).where(InvoiceOAAttachment.order_id == row.id)))
    matched = mapper.match_attachments(client.attachments(flow_id), flow_id, form.attachment_ref) if form.attachment_ref else ()
    if not matched:
        if prior:
            # 电子发票控件不再含已入账附件时不删除历史、也不沿用旧关联来宣称已核验。
            raise OAError("attachment_set_changed")
        # 报销单本身无电子发票附件（如纸质票/补贴单），正常记录报销单并不阻断同步窗口。
        refresh_oa_order(db, row)
        return "ok"
    if prior.difference(ref.file_id for ref in matched):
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
    target = _target_end(s, today)
    progress = _progress(s)
    if "gap_from" in progress:
        unresolved = select(InvoiceOAAttachment.id).join(
            InvoiceOAOrder, InvoiceOAOrder.id == InvoiceOAAttachment.order_id
        ).where(InvoiceOAOrder.template_id == t.id, InvoiceOAAttachment.parse_status.notin_(_RESOLVED))
        if not db.scalar(select(unresolved.exists())):
            # 缺口已人工解决：从最后一个可证明边界重扫，而不是把“已发现”直接提升为“已核验”。
            progress.pop("discovered_to", None)
            progress.pop("gap_from", None)
            progress.pop("history", None)
    scanned = progress.get("discovered_to")
    lo = max(s.history_start, today - timedelta(days=2)) if mode == "incremental" else (
        date.fromisoformat(scanned) if scanned else s.covered_to or s.history_start)
    hi = today if mode == "incremental" else min(target, lo + timedelta(days=WINDOW_DAYS - 1))
    flows = sorted(set(client.finished(t.template_code, lo, hi)))
    fingerprint = hashlib.sha256(json.dumps(flows, separators=(",", ":")).encode()).hexdigest()
    signature = [lo.isoformat(), hi.isoformat(), fingerprint]
    old = progress.get(mode, {})
    index = old.get("next", 0) if old.get("signature") == signature else 0
    if type(index) is not int or not 0 <= index <= len(flows):
        raise OAError("cursor_invalid")
    # 哈希变化从窗首重扫；按 (template,flow)/(order,file) 和风险幂等键收敛。
    budget = [DOWNLOADS_PER_JOB]
    review = bool(old.get("review")) if old.get("signature") == signature else False
    stop = min(len(flows), index + FLOWS_PER_JOB)
    for i in range(index, stop):
        outcome = _apply_order(db, client, t, flows[i], budget, mode != "history" or state.ocr_allowed(s, now))
        review |= outcome == "review"
        if outcome == "more":
            stop = i
            break
    if stop < len(flows):
        progress[mode] = {"signature": signature, "next": stop, "total": len(flows), "review": review}
        s.window_cursor = json.dumps(progress, separators=(",", ":"))
        return _result("partial", "bounded_slice", mode)
    progress.pop(mode, None)
    if review:
        progress["gap_from"] = min(progress.get("gap_from", lo.isoformat()), lo.isoformat())
    gap = date.fromisoformat(progress["gap_from"]) if "gap_from" in progress else None
    old_front = s.covered_to
    if gap and s.covered_to and gap <= s.covered_to:
        if gap <= s.covered_from:
            s.covered_from = s.covered_to = None
        else:
            s.covered_to = gap - timedelta(days=1)
    verified_hi = min(hi, gap - timedelta(days=1)) if gap else hi
    # 新增量窗不能跨越历史或人工核验缺口。只给连续、完成的区间签发覆盖。
    historical_in_flight = bool(progress.get("history")) or any(
        failure.get("mode") == "history" for failure in (s.failures or ()))
    # 历史在重试或分片时，增量成功只能登记其自身数据，不能挪动历史的重试起点。
    may_extend = mode == "history" or (s.covered_from is not None and not historical_in_flight)
    if may_extend and lo <= verified_hi:
        if lo == s.history_start and s.covered_from is None:
            s.covered_from, s.covered_to = lo, verified_hi
        elif s.covered_to and lo <= s.covered_to + timedelta(days=1):
            s.covered_to = max(s.covered_to, verified_hi)
    if gap:
        fronts = [day for day in (date.fromisoformat(scanned) if scanned else None, old_front,
                                   hi if mode == "history" else None) if day is not None]
        if fronts:
            progress["discovered_to"] = max(fronts).isoformat()
    # 同一事务只保留两类最近完整扫描窗的匿名回执；返回数不等于新增、识别或核验数。
    progress[mode + "_receipt"] = {"start": signature[0], "end": signature[1],
                                   "returned": len(flows), "at": now.isoformat(), "review": review}
    s.window_cursor = json.dumps(progress, separators=(",", ":"))
    if mode == "incremental" or hi == today:
        s.last_incremental_at = now
    if verified_hi < hi:
        return _result("partial", "attachment_review_required" if review else "prior_coverage_gap", mode)
    s.last_success_at = now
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
    # 范围是事务而非进程：多 worker 或多次排队仍只有一个 OA 下载在途。
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908, 3903)")) or not db.scalar(
            text("SELECT pg_try_advisory_xact_lock_shared(1936289908, 3902)")):
        db.rollback()
        return _result("deferred", "busy")
    # 持有配置共享锁后再读总开关，保证暂停确认返回后，旧排队任务也不能越过开关。
    if not state.live_allowed(db):
        db.rollback()
        return _result("disabled", "field_gate_closed")
    s = db.scalar(select(InvoiceSyncState).where(InvoiceSyncState.template_id == template_id).with_for_update())
    t = db.get(InvoiceOATemplate, template_id)
    c = db.get(InvoiceOAConnection, t.connection_id) if t else None
    if not (s and t and c and c.enabled and t.enabled and not s.paused and s.history_start):
        db.rollback()
        return _result("disabled", "not_configured")
    if (c.base_url.startswith("http://") and approval.sync_record(db) is not None
            and not approval.http_grant(db, c)[0]):
        db.rollback()
        return _result("disabled", "http_not_confirmed")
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
            with factory(base, allow_http=base.startswith("http://")) as raw:
                client = _ReadSession(raw, c, password)
                if mode in ("history", "incremental"):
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


def fetch_attachment_content(db, attachment_id: uuid.UUID, *, client_factory=None) -> tuple[InvoiceOAAttachment, str, str, bytes]:
    """只读从 OA 拉取已登记附件原文到内存（不落盘、不改库），供管理员核对预览。"""
    attachment = db.scalar(select(InvoiceOAAttachment).where(InvoiceOAAttachment.id == attachment_id))
    if attachment is None:
        raise NotFoundError("OA_ATTACHMENT_NOT_FOUND", "附件记录不存在")
    order = db.get(InvoiceOAOrder, attachment.order_id)
    template = db.get(InvoiceOATemplate, order.template_id) if order else None
    conn = db.get(InvoiceOAConnection, template.connection_id) if template else None
    if not (order and template and conn and conn.enabled and conn.rest_password_enc):
        raise AppError(409, "OA_CONNECTION_REQUIRED", "对应 OA 服务器连接未启用或凭据不完整")
    base = controlled_base(conn.base_url, allow_http=conn.base_url.startswith("http://"))
    if base.startswith("http://") and not approval.http_grant(db, conn)[0]:
        raise AppError(409, "OA_HTTP_NOT_CONFIRMED", "请先在连接区确认该服务器的内网 HTTP 传输")
    password = crypto.decrypt_text(conn.rest_password_enc)
    labels, paid, unpaid = template_rules(template)
    try:
        factory = client_factory or OAClient
        with factory(base, allow_http=base.startswith("http://")) as raw:
            client = _ReadSession(raw, conn, password)
            form = mapper.map_form(client.detail(order.flow_id), labels, paid_values=paid, unconfirmed_values=unpaid)
            refs = mapper.match_attachments(client.attachments(order.flow_id), order.flow_id, form.attachment_ref)
            target_ref = next((r for r in refs if r.file_id == attachment.file_id), None)
            if target_ref is None:
                raise AppError(409, "OA_ATTACHMENT_MISSING", "OA 报销单中已找不到该附件，请核对后选择忽略")
            from app.invoice import intake
            ext = intake.EXTS.get((target_ref.extension or "").lower().lstrip("."))
            if ext not in ("pdf", "jpg", "png", "zip", "rar", "7z"):
                raise AppError(422, "OA_PREVIEW_UNSUPPORTED", "该附件格式不支持在线预览，请核对 OA 原单")
            data = client.download(target_ref.file_id, ext, expected_size=target_ref.size)
            fname = target_ref.filename or (crypto.decrypt_text(attachment.file_name_enc) if attachment.file_name_enc else f"attachment.{ext}")
            return attachment, ext, fname, data
    except AppError:
        raise
    except (OAError, mapper.MappingError) as exc:
        raise AppError(502, "OA_PREVIEW_" + str(exc.code).upper(), "从 OA 读取附件预览失败，请稍后重试") from None


def reparse_attachment(db, attachment_id: uuid.UUID, *, client_factory=None) -> tuple[InvoiceOAAttachment, bool]:
    """管理员单附件即时重新识别（如升级支持 ZIP 后重跑历史压缩包）；成功后自动检测解除缺口。"""
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908, 3903)")) or not db.scalar(
            text("SELECT pg_try_advisory_xact_lock_shared(1936289908, 3902)")):
        raise AppError(409, "OA_SYNC_BUSY", "当前有同步任务正在执行，请稍后再试")
    attachment = db.scalar(select(InvoiceOAAttachment).where(InvoiceOAAttachment.id == attachment_id).with_for_update())
    if attachment is None:
        raise NotFoundError("OA_ATTACHMENT_NOT_FOUND", "附件记录不存在")
    order = db.get(InvoiceOAOrder, attachment.order_id)
    template = db.get(InvoiceOATemplate, order.template_id) if order else None
    conn = db.get(InvoiceOAConnection, template.connection_id) if template else None
    if not (order and template and conn and conn.enabled and conn.rest_password_enc):
        raise AppError(409, "OA_CONNECTION_REQUIRED", "对应 OA 服务器连接未启用或凭据不完整")
    base = controlled_base(conn.base_url, allow_http=conn.base_url.startswith("http://"))
    if base.startswith("http://") and not approval.http_grant(db, conn)[0]:
        raise AppError(409, "OA_HTTP_NOT_CONFIRMED", "请先在连接区确认该服务器的内网 HTTP 传输")
    password = crypto.decrypt_text(conn.rest_password_enc)
    labels, paid, unpaid = template_rules(template)
    try:
        factory = client_factory or OAClient
        with factory(base, allow_http=base.startswith("http://")) as raw:
            client = _ReadSession(raw, conn, password)
            form = mapper.map_form(client.detail(order.flow_id), labels, paid_values=paid, unconfirmed_values=unpaid)
            refs = mapper.match_attachments(client.attachments(order.flow_id), order.flow_id, form.attachment_ref)
            target_ref = next((r for r in refs if r.file_id == attachment.file_id), None)
            if target_ref is None:
                raise AppError(409, "OA_ATTACHMENT_MISSING", "OA 报销单中已找不到该附件，请核对后选择忽略")
            # 清理此前未识别成功的占位来源，保留已成功识别的发票关联
            db.execute(delete(InvoiceSource).where(
                InvoiceSource.attachment_id == attachment.id,
                InvoiceSource.identity_id.is_(None),
            ))
            attachment.parse_status = "pending"
            attachment.file_sha256 = None
            db.flush()
            process_attachment(db, client, order, target_ref, allow_ocr=True)
            refresh_oa_order(db, order)
    except AppError:
        raise
    except (OAError, mapper.MappingError, AttachmentRetry) as exc:
        raise AppError(502, "OA_REPARSE_" + str(exc.code).upper(), "重新读取或识别 OA 附件未完成，请稍后重试") from None
    gap_cleared = clear_resolved_gap(db, template.id)
    return attachment, gap_cleared


def sync_single_flow(db, template_id: uuid.UUID, flow_id: str, *, action: str = "start",
                     client_factory=None) -> dict:
    """响应致远 CIP Webhook：单条在途报销单即时拉取入库，或撤销/终止时释放发票占用。"""
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908, 3903)")) or not db.scalar(
            text("SELECT pg_try_advisory_xact_lock_shared(1936289908, 3902)")):
        db.rollback()
        return _result("deferred", "busy", "webhook")
    if not approval.live_allowed(db):
        db.rollback()
        return _result("skipped", "disabled", "webhook")
    template = db.get(InvoiceOATemplate, template_id)
    conn = db.get(InvoiceOAConnection, template.connection_id) if template else None
    if not (template and conn and template.enabled and conn.enabled and conn.rest_password_enc):
        db.rollback()
        return _result("skipped", "template_disabled", "webhook")

    if action == "cancel":
        order = db.scalar(select(InvoiceOAOrder).where(
            InvoiceOAOrder.template_id == template.id, InvoiceOAOrder.flow_id == flow_id))
        if order is None:
            db.commit()
            return _result("done", "not_found", "webhook")
        oid_str = str(order.id)
        att_ids = db.scalars(select(InvoiceOAAttachment.id).where(InvoiceOAAttachment.order_id == order.id)).all()
        db.execute(delete(InvoiceOrderLink).where(InvoiceOrderLink.order_id == order.id))
        if att_ids:
            db.execute(delete(InvoiceSource).where(InvoiceSource.attachment_id.in_(att_ids)))
            db.execute(delete(InvoiceOAAttachment).where(InvoiceOAAttachment.id.in_(att_ids)))
        # 清理仅涉及该作废单据的未核销告警；涉及其他有效报销单的告警保留。
        for ev in db.scalars(select(InvoiceRiskEvent).where(InvoiceRiskEvent.status == "open")).all():
            if oid_str in (ev.order_ids or []):
                remaining = [x for x in ev.order_ids if x != oid_str]
                if not remaining:
                    db.delete(ev)
                else:
                    ev.order_ids = remaining
        db.delete(order)
        audit.record(db, "invoice_oa_flow_cancelled", target_type="invoice_oa_order", target_id=oid_str)
        db.commit()
        return _result("done", "cancelled", "webhook")

    base = controlled_base(conn.base_url, allow_http=conn.base_url.startswith("http://"))
    if base.startswith("http://") and not approval.http_grant(db, conn)[0]:
        db.rollback()
        return _result("skipped", "http_not_confirmed", "webhook")
    password = crypto.decrypt_text(conn.rest_password_enc)
    try:
        factory = client_factory or OAClient
        with factory(base, allow_http=base.startswith("http://")) as raw:
            client = _ReadSession(raw, conn, password)
            budget = [32]
            outcome = _apply_order(db, client, template, flow_id, budget, allow_ocr=True, allow_in_progress=True)
    except (OAError, mapper.MappingError, AttachmentRetry) as exc:
        db.rollback()
        return _result("error", str(getattr(exc, "code", "failed")), "webhook")
    audit.record(db, "invoice_oa_flow_synced", target_type="invoice_oa_template",
                 target_id=str(template.id), detail={"outcome": outcome})
    db.commit()
    return _result("done", outcome, "webhook")
