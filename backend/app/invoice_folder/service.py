"""企业查重持久层。原文件只在本次解析内存中出现，不进入旧批次、任务队列或模型。"""
import hashlib
import json
import uuid
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

from sqlalchemy import exists, func, or_, select, text
from sqlalchemy.orm import Session

from app.db.models import (
    InvoiceIdentity, InvoiceOAConnection, InvoiceOATemplate, InvoiceOAOrder, InvoiceOAAttachment,
    InvoiceOrderLink, InvoiceRiskEvent, InvoiceSource, InvoiceSyncState, User,
)
from app.invoice import intake, recognize
from app.invoice.model import Invoice
from app.invoice_folder import archives, matcher, preview
from app.invoice_folder.identity import IdentityError, NormalizedIdentity, normalize_invoice
from app.invoice_folder.schemas import MAX_BYTES, FileObservation, Manifest
from app.security import crypto
from app.security.errors import AppError, NotFoundError
from app.tasks import storage

_SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_OCR_PAGES = 20
_MAX_OFD_EXPANDED = 40 * 1024 * 1024


def _key(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def _write_lock(db: Session):
    # 单机、受限批量。仅短登记事务串行，避免两个并发上传均先读到“未重复”。
    # OA 与本地必须同锁（跨来源），与离线主密钥轮换无关。
    db.execute(text("SELECT pg_advisory_xact_lock(1936289908, 3901)"))


def _summary(norm: NormalizedIdentity, inv: Invoice) -> dict:
    values = {"amount": norm.amount, "tax": norm.tax, "total": norm.total}
    return {"number": norm.number, "code": norm.code, "date": inv.date,
            **{k: str(v) if v is not None else None for k, v in values.items()}}


def _identity(db: Session, norm: NormalizedIdentity, inv: Invoice) -> InvoiceIdentity:
    digest = crypto.invoice_identity_hmac(norm.canonical)
    obj = db.scalar(select(InvoiceIdentity).where(InvoiceIdentity.identity_hmac == digest))
    if obj is None:
        obj = InvoiceIdentity(identity_hmac=digest, canonical_enc=crypto.encrypt_text(norm.canonical),
                              summary_enc=crypto.encrypt_text(json.dumps(_summary(norm, inv))), kind=norm.kind)
        db.add(obj)
        db.flush()
    return obj


@contextmanager
def _quick_slot(lock, active):
    while active():
        if lock.acquire(timeout=0.25):
            try:
                yield active()
            finally:
                lock.release()
            return
    yield False


def _parse(extension: str, data: bytes, budget: int, *, oa_direct=False, continue_ocr=None, single=False,
           source_id=None, quick_multi=False, page_budget=None) -> recognize.FileResult:
    """复用既有嗅探及解析；丢弃上传文件名，固定原因码入库。"""
    from app.worker import ocr_slot

    ext = intake.EXTS.get(extension.lower().lstrip("."))
    if not ext or ext in ("zip", "rar", "7z") or len(data) > intake.MAX_FILE_BYTES:
        return recognize.FileResult(failures=[(None, "UNSUPPORTED_OR_TOO_LARGE")])
    try:
        if ext == "ofd":
            with ZipFile(BytesIO(data)) as archive:
                entries = archive.infolist()
                if (len(entries) > intake.MAX_ZIP_ENTRIES
                        or sum(i.file_size for i in entries) > _MAX_OFD_EXPANDED):
                    return recognize.FileResult(failures=[(None, "ARCHIVE_LIMIT")])
        inputs, _ = intake.collect([("input." + ext, data)])
        if not inputs:
            return recognize.FileResult(failures=[(None, "INVALID_FILE")])
        if quick_multi and continue_ocr is not None:
            slot = _quick_slot(ocr_slot(), continue_ocr)
        elif oa_direct or source_id == "quick":
            slot = nullcontext(True)
        else:
            # threading.Lock.__enter__ 在此专门用于保留既有接口行为。
            slot = ocr_slot()
        with slot as locked:
            if quick_multi and locked is False:
                return recognize.FileResult(failures=[(None, recognize.MSG_OCR_DEFERRED)])
            opts = {"source_id": "oa"} if oa_direct else ({"source_id": source_id} if source_id else {})
            if quick_multi:
                opts["quick_multi"] = True
            if page_budget is not None:
                opts["page_budget"] = page_budget
            if single:
                opts["single"] = True
            if continue_ocr is not None:
                opts["continue_ocr"] = continue_ocr
            return recognize.recognize("input." + ext, ext, data, ocr_budget=budget, **opts)
    except (AppError, BadZipFile):
        return recognize.FileResult(failures=[(None, "INVALID_FILE")])
    except Exception:  # 第三方 PDF/OCR 例外可能含敏感原文，绝不回显、写日志。
        return recognize.FileResult(failures=[(None, "PARSE_ERROR")])


@dataclass
class _Observation:
    file_sha256: str
    owner_id: uuid.UUID | None = None
    device_id: str | None = None
    meta: FileObservation | None = None
    attachment: InvoiceOAAttachment | None = None
    received_at: datetime | None = None
    binding_key: str | None = None
    current_root_digest: str | None = None
    receipt_key: str | None = None
    receipt_count: int = 0
    file_ext: str | None = None
    file_bytes: bytes | None = None
    storage_key: str | None = None


def folder_receipt(owner_id, binding_key, root_digest, instance_id, file_sha256):
    return _key("folder-receipt-v1", str(owner_id), str(binding_key), root_digest, str(instance_id), file_sha256)


def _remember_receipt(obj, obs):
    # 一个 ZIP 成员可能在原地被再次打包。旧回执只增不改；超限的新关联须待核验，不挤掉旧证据。
    links = obj.folder_receipts or {}
    if obs.receipt_key and obs.receipt_key not in links and len(links) < 32:
        obj.folder_receipts = {**links, obs.receipt_key: obs.receipt_count}


def _source(db, obs, identity, slot, parse_status):
    meta, att = obs.meta, obs.attachment
    # 监听器给新条目分配独立 UUID，同目录重命名与重投保留；不把同目录、同内容的两个副本混为一条。
    origin = (["oa", str(att.id)] if att else
              ["local", str(obs.owner_id), obs.device_id, meta.directory_digest, str(meta.instance_id)])
    if obs.binding_key and meta:
        # 受控监听器在重命名/移动时维持实例号；复制另分配，不因目录摘要变化再造收票。
        origin = ["device", str(obs.owner_id), obs.binding_key, str(meta.instance_id)]
    key = _key("observation-v1", *origin, obs.file_sha256, str(identity.id) if identity else slot)
    obj = db.scalar(select(InvoiceSource).where(InvoiceSource.occurrence_key == key))
    if obj is not None:
        if meta:
            obj.path_digest = meta.path_digest  # 重命名后的最新位置摘要，不删除原事件
            obj.directory_digest = meta.directory_digest
        _remember_receipt(obj, obs)
        return obj, False
    receipt = obs.received_at or datetime.now(UTC)
    obj = InvoiceSource(observed_at=(meta.observed_at if meta else None) or receipt, received_at=receipt,
                        identity_id=identity.id if identity else None, occurrence_key=key,
                        owner_id=obs.owner_id, device_id=obs.device_id, file_sha256=obs.file_sha256,
                        source_kind="oa" if att else "local", attachment_id=att.id if att else None,
                        is_baseline=meta.is_baseline if meta else False,
                        directory_digest=meta.directory_digest if meta else None,
                        path_digest=meta.path_digest if meta else None, parse_status=parse_status)
    _remember_receipt(obj, obs)
    db.add(obj)
    db.flush()
    return obj, True


_RESOLVED_OA_ATT = ("recognized", "ignored", "manual_ignored")


def _merge_intervals(intervals: list[tuple[date, date]]) -> list[tuple[date, date]]:
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda pair: (pair[0], pair[1]))
    merged: list[tuple[date, date]] = [ordered[0]]
    for lo, hi in ordered[1:]:
        cur_lo, cur_hi = merged[-1]
        if lo <= cur_hi + timedelta(days=1):
            merged[-1] = (cur_lo, max(cur_hi, hi))
        else:
            merged.append((lo, hi))
    return merged


def company_coverages(db: Session) -> dict:
    """按公司合并同公司新旧流程的连续覆盖区间，再取全部已启用公司的共同交集（支持 1/2/3/N 家）。"""
    from app.invoice_oa.state import live_allowed

    if not live_allowed(db):
        return {"covered_from": None, "covered_to": None, "complete": False, "companies": []}
    rows = db.execute(select(InvoiceOATemplate.id, InvoiceOATemplate.company, InvoiceSyncState)
                      .join(InvoiceOAConnection, InvoiceOAConnection.id == InvoiceOATemplate.connection_id)
                      .outerjoin(InvoiceSyncState, InvoiceSyncState.template_id == InvoiceOATemplate.id)
                      .where(InvoiceOATemplate.enabled, InvoiceOAConnection.enabled)
                      .order_by(InvoiceOATemplate.company, InvoiceOATemplate.template_code)).all()
    if not rows:
        return {"covered_from": None, "covered_to": None, "complete": False, "companies": []}
    today = datetime.now(_SHANGHAI).date()
    all_tids = [tid for tid, _, _ in rows]
    att_counts = dict(db.execute(
        select(InvoiceOAOrder.template_id, func.count(InvoiceOAAttachment.id))
        .join(InvoiceOAAttachment, InvoiceOAAttachment.order_id == InvoiceOAOrder.id)
        .where(InvoiceOAOrder.template_id.in_(all_tids), InvoiceOAOrder.flow_state.is_distinct_from(5),
               InvoiceOAAttachment.parse_status.notin_(_RESOLVED_OA_ATT))
        .group_by(InvoiceOAOrder.template_id)
    ).all())

    by_company: dict[str, list[tuple[uuid.UUID, InvoiceSyncState | None]]] = {}
    for tid, company, st in rows:
        by_company.setdefault(company, []).append((tid, st))

    companies = []
    for company, entries in by_company.items():
        states = [st for _, st in entries if st is not None]
        intervals = [(st.covered_from, st.covered_to) for st in states if st.covered_from and st.covered_to]
        merged = _merge_intervals(intervals)
        # 仅保留最新一段连续区间，绝不把存在断档的多段拼成连续覆盖。
        c_from, c_to = merged[-1] if merged else (None, None)
        gap_between_flows = len(merged) > 1
        fail_count = sum(len(st.failures or []) for st in states)
        att_open = sum(att_counts.get(tid, 0) for tid, _ in entries)
        archived_count = 0
        all_flows_ready = len(states) == len(entries) and len(merged) == 1 and c_to is not None and c_to >= today
        for tid, st in entries:
            if st is None or not st.history_start or st.paused or not st.last_success_at:
                all_flows_ready = False
                continue
            if st.failures or st.next_retry_at or att_counts.get(tid, 0) > 0:
                all_flows_ready = False
            target = min(st.history_end, today) if st.history_end else today
            if not st.covered_from or not st.covered_to or st.covered_to < target:
                all_flows_ready = False
            elif st.history_end is not None and not st.failures and att_counts.get(tid, 0) == 0:
                archived_count += 1
        if all_flows_ready and c_from is not None:
            boundary = datetime.combine(c_from, datetime.min.time(), _SHANGHAI)
            gap = select(InvoiceOAAttachment.id).join(
                InvoiceOAOrder, InvoiceOAOrder.id == InvoiceOAAttachment.order_id
            ).where(
                InvoiceOAOrder.template_id.in_([tid for tid, _ in entries]), InvoiceOAOrder.flow_state.is_distinct_from(5),
                or_(InvoiceOAOrder.declared_at.is_(None), InvoiceOAOrder.declared_at >= boundary),
                InvoiceOAAttachment.parse_status.notin_(_RESOLVED_OA_ATT),
            )
            if db.scalar(select(gap.exists())):
                all_flows_ready = False
        last_ok = (min(st.last_success_at for st in states)
                   if len(states) == len(entries) and all(st.last_success_at for st in states) else None)
        companies.append({
            "company": company,
            "covered_from": c_from,
            "covered_to": c_to,
            "complete": bool(all_flows_ready),
            "failure_count": fail_count + att_open,
            "unresolved_attachments": att_open,
            "flow_count": len(entries),
            "archived_count": archived_count,
            "gap_between_flows": gap_between_flows,
            "last_success_at": last_ok,
        })

    all_have_range = all(c["covered_from"] and c["covered_to"] for c in companies)
    start = max(c["covered_from"] for c in companies) if all_have_range else None
    end = min(c["covered_to"] for c in companies) if all_have_range else None
    if start is not None and end is not None and start > end:
        start = end = None
    ready = bool(companies and start and end and end >= today and all(c["complete"] for c in companies))
    return {"covered_from": start, "covered_to": end, "complete": ready, "companies": companies}


def coverage(db: Session) -> dict:
    """全部已启用公司（合并同公司新旧流程后）的连续成功区间交集。"""
    summary = company_coverages(db)
    return {"covered_from": summary["covered_from"], "covered_to": summary["covered_to"], "complete": summary["complete"]}


def _covered(scope, invoice_date):
    if not scope["complete"]:
        return False
    try:
        issued = date.fromisoformat(invoice_date)
    except (TypeError, ValueError):
        return False
    return scope["covered_from"] <= issued <= scope["covered_to"]


def _local(row):
    return matcher.LocalFact(str(row.id), row.observed_at, row.is_baseline, row.received_at)


def _evidence(db, identity_id):
    orders = db.scalars(select(InvoiceOAOrder).join(InvoiceOrderLink, InvoiceOrderLink.order_id == InvoiceOAOrder.id)
                        .where(InvoiceOrderLink.identity_id == identity_id)).all()
    return [matcher.OrderFact(str(o.id), o.company, o.payment_status == "paid", o.declared_at, o.paid_at,
                              declared_day_only=o.declared_day_only, paid_day_only=o.paid_day_only)
            for o in orders]


def _persist(db, identity_id, notice, sources):
    target = uuid.UUID(notice.local_key) if notice.local_key else None
    key = _key("risk-v1", str(identity_id), notice.kind, notice.local_key, notice.order_keys)
    obj = db.scalar(select(InvoiceRiskEvent).where(InvoiceRiskEvent.event_key == key))
    if obj is None and notice.kind == "oa_closed":
        # 在线收录时已实证过支付，晚到的日期粒度不足不能再为同一来源制造低等级历史提醒。
        paid_key = _key("risk-v1", str(identity_id), "oa_paid", notice.local_key, notice.order_keys)
        prior_paid = db.scalar(select(InvoiceRiskEvent).where(InvoiceRiskEvent.event_key == paid_key))
        if prior_paid is not None:
            return prior_paid, False
    if obj is not None and obj.status == "verified" and notice.severity == "high" and obj.severity == "medium":
        # 核实只确认原事件；新出现的高风险单独待办，并保持再次同步幂等。
        key = _key("risk-escalation-v1", str(obj.id), "high")
        obj = db.scalar(select(InvoiceRiskEvent).where(InvoiceRiskEvent.event_key == key))
    created = obj is None
    if created:
        obj = InvoiceRiskEvent(event_key=key, risk_type=notice.kind, severity=notice.severity, identity_id=identity_id,
                               source_id=target, source_ids=[str(s.id) for s in sources], order_ids=list(notice.order_keys),
                               is_late=notice.late)
        db.add(obj)
        db.flush()
    elif notice.severity == "high" and obj.severity == "medium" and obj.status == "open":
        obj.severity = "high"
    return obj, created


def _source_events(db, source):
    if not source.identity_id:
        return []
    return db.scalars(select(InvoiceRiskEvent).where(
        InvoiceRiskEvent.identity_id == source.identity_id,
        or_(InvoiceRiskEvent.source_id == source.id, InvoiceRiskEvent.risk_type == "cross_order"))
        .order_by(InvoiceRiskEvent.created_at, InvoiceRiskEvent.id)).all()


def _current_status(db, source, covered, events):
    if not source.identity_id:
        return "pending", source.parse_status
    if events:
        return "risk", "RISK_FOUND" if covered else "COVERAGE_INCOMPLETE"
    # 只按 OA 晚到规则重算，不把后来正常关联的单据当成重复；日期不明不报绿。
    decision = matcher.evaluate(trigger="oa", orders=_evidence(db, source.identity_id),
                                locals=[_local(source)], coverage_ok=covered)
    return decision.status, decision.reason


def _analyze(db, identity, source, obs, fresh, covered):
    locals_ = db.scalars(select(InvoiceSource).where(InvoiceSource.identity_id == identity.id,
                                                    InvoiceSource.source_kind == "local")
                         .order_by(InvoiceSource.observed_at, InvoiceSource.id)).all()
    att = obs.attachment
    if att is not None and not db.scalar(select(exists().where(InvoiceOrderLink.identity_id == identity.id,
                                                              InvoiceOrderLink.order_id == att.order_id))):
        db.add(InvoiceOrderLink(identity_id=identity.id, order_id=att.order_id))
        db.flush()
    if att is None and not fresh:
        # 网络重试不是一次新的“收票”；尤其不能把后来正常生成的一张 OA 单变成历史重报。
        events = _source_events(db, source)
        status, reason = _current_status(db, source, covered, events)
        return status, reason, events, []
    def _is_migrated_same_file(s: InvoiceSource) -> bool:
        # 方案 B：同一账号在同一设备更换发票夹目录后，旧目录已收录的字节完全一致原件不误报 local_duplicate；
        # 当前绑定目录内的重复副本、跨人/跨设备副本及 OA 已报销核对仍按原规则严格触发。
        if not obs.binding_key or not obs.current_root_digest:
            return False
        return (
            s.owner_id == source.owner_id
            and s.device_id == source.device_id
            and s.file_sha256 == source.file_sha256
            and s.directory_digest is not None
            and s.directory_digest != obs.current_root_digest
            and s.directory_digest != source.directory_digest
        )

    previous = [s for s in locals_ if s.id != source.id and not (
        s.owner_id == source.owner_id and s.device_id == source.device_id and
        s.directory_digest == source.directory_digest and s.path_digest == source.path_digest)
        and not _is_migrated_same_file(s)]
    decision = matcher.evaluate(trigger="oa" if att else "local", orders=_evidence(db, identity.id),
                                locals=[_local(s) for s in locals_], current_local=None if att else _local(source),
                                local_duplicate=bool(previous), coverage_ok=covered,
                                historical_local=bool(obs.meta and obs.meta.observed_at))
    events, new_ids = [], []
    for notice in decision.notices:
        evidence = [source]
        if notice.kind == "local_duplicate":
            evidence = [*previous, source]
        elif notice.local_key and notice.local_key != str(source.id):
            evidence = [*evidence, *(s for s in locals_ if str(s.id) == notice.local_key)]
        event, created = _persist(db, identity.id, notice, evidence)
        events.append(event)
        if created:
            new_ids.append(str(event.id))
    return decision.status, decision.reason, events, new_ids


def _classify(result):
    valid, seen = [], set()
    failures = [(f"page:{p}:{i}", "PARSE_UNVERIFIED") for i, (p, _) in enumerate(result.failures)]
    for i, inv in enumerate(result.invoices):
        try:
            norm = normalize_invoice(inv)
        except IdentityError as exc:
            failures.append((f"identity:{i}", exc.reason))
            continue
        if norm.canonical in seen:
            continue   # 同一份文件重复展示同一张票，不是两次收票
        seen.add(norm.canonical)
        valid.append((norm, inv))
    if not valid and not failures:
        failures.append(("empty", "PARSE_UNVERIFIED"))
    return valid, failures


def _attach_local_original(src: InvoiceSource, obs: _Observation, saved_keys: list[str] | None) -> None:
    if obs.attachment is not None or src.storage_key is not None:
        return
    ext = (obs.file_ext or "").lower().lstrip(".")
    if not obs.file_bytes or ext not in preview.PREVIEWABLE_LOCAL_EXTS:
        return
    if obs.storage_key is None:
        key, _ = storage.save_original(obs.file_bytes)
        obs.storage_key = key
        if saved_keys is not None:
            saved_keys.append(key)
    src.storage_key = obs.storage_key
    src.file_ext = "jpg" if ext == "jpeg" else ext


def _record(db, obs, classified, scope, saved_keys: list[str] | None = None):
    out = []
    valid, failures = classified
    for norm, inv in valid:
        identity = _identity(db, norm, inv)
        src, fresh = _source(db, obs, identity, "", "recognized")
        if obs.meta is not None and src.local_facts_enc is None:
            # 全域首录票面可能来自其他人；列表只读此观察自身的关键摘要供本人辨识。
            src.local_facts_enc = crypto.encrypt_text(json.dumps({
                "number": norm.number,
                "date": inv.date,
                "total": str(norm.total) if norm.total is not None else None,
                "amount": str(norm.amount) if norm.amount is not None else None,
                "tax": str(norm.tax) if norm.tax is not None else None,
                "seller_name": inv.seller_name or None,
                "kind": inv.kind or None,
                "item_text": inv.item_text or None,
            }, ensure_ascii=False))
        status, reason, events, new_ids = _analyze(db, identity, src, obs, fresh, _covered(scope, inv.date))
        # 仅在命中风险时留存本地原件，普通已识别记录不占磁盘（已关联 OA 时自动回源预览）
        if status == "risk" or events:
            _attach_local_original(src, obs, saved_keys)
        out.append({"source_id": str(src.id), "status": status, "reason": reason, "recognized": True,
                    "new_event_ids": new_ids,
                    "events": [_event_view(db, e, audit=False) for e in events]})
    for slot, reason in failures:
        src, _ = _source(db, obs, None, slot, reason)
        _attach_local_original(src, obs, saved_keys)
        out.append({"source_id": str(src.id), "status": "pending", "reason": reason, "recognized": False,
                    "events": [], "new_event_ids": []})
    return out


def ingest_local(db: Session, user, manifest: Manifest, files: list[tuple[str, bytes]], *,
                 allow_baseline=False, observed_not_before: datetime | None = None,
                 binding_key: str | None = None, current_root_digest: str | None = None) -> dict:
    """baseline 只供 I-04 服务端一次性授权绑定流程使用；普通请求绝不自行宣布历史基线。"""
    if any(m.is_baseline for m in manifest.files) and not allow_baseline:
        raise AppError(403, "BASELINE_NOT_AUTHORIZED", "未取得首次目录导入授权")
    receipt = datetime.now(UTC)
    for m in manifest.files:
        if m.observed_at is None:
            continue
        if observed_not_before is None:
            raise AppError(403, "DEVICE_OBSERVATION_REQUIRED", "离线收录时间只接受已绑定设备的提交")
        if not max(receipt - timedelta(days=30), observed_not_before) <= m.observed_at <= receipt:
            raise AppError(422, "INVALID_OBSERVED_AT", "观察时间超出设备绑定后的近期范围")

    if len(files) != len(manifest.files):
        raise AppError(422, "MANIFEST_MISMATCH", "文件与观察清单不匹配")
    parsed = []
    budget = MAX_OCR_PAGES
    remaining_bytes, remaining_entries = MAX_BYTES, archives.MAX_MEMBERS
    for (ext, data), meta in zip(files, manifest.files):
        if len(data) > intake.MAX_FILE_BYTES:
            raise AppError(413, "FILE_TOO_LARGE", "单个文件不能超过 20 MB")
        digest = hashlib.sha256(data).hexdigest()
        if digest != meta.file_sha256:
            raise AppError(409, "FILE_SHA256_MISMATCH", "文件已改变，请重新送检")
        group = []
        members = (archives.expand(data, meta, remaining_bytes, remaining_entries, ext=ext)
                   if ext in ("zip", "rar", "7z") else [(ext, data, meta)])
        for subext, body, observation in members:
            remaining_entries -= 1
            remaining_bytes -= len(body)
            if remaining_bytes < 0 or remaining_entries < 0:
                raise AppError(422, "UPLOAD_TOO_LARGE", "展开后的文件数量或大小超出收票限制")
            result = _parse(subext, body, budget)
            budget = max(0, budget - result.ocr_pages)
            norm_subext = subext.lower().lstrip(".")
            keep_bytes = body if norm_subext in preview.PREVIEWABLE_LOCAL_EXTS else None
            group.append((_Observation(observation.file_sha256, user.id, manifest.device_id, observation,
                                       received_at=receipt, binding_key=binding_key,
                                       current_root_digest=current_root_digest,
                                       file_ext=norm_subext, file_bytes=keep_bytes), _classify(result)))
        if binding_key:
            receipt_key = folder_receipt(user.id, binding_key, meta.directory_digest, meta.instance_id, digest)
            total = sum(len(valid) + len(failed) for _, (valid, failed) in group)
            for obs, _ in group:
                obs.receipt_key, obs.receipt_count = receipt_key, total
        parsed.append(group)
    files.clear()
    saved_keys: list[str] = []
    try:
        _write_lock(db)
        scope = coverage(db)
        items, file_results = [], []
        for i, group in enumerate(parsed):
            if not group:
                # 压缩包内仅包含被排除的非发票办公文档或系统垃圾文件：直接确认，不落识别异常记录。
                file_results.append({"file_index": i, "status": "clear", "parse_complete": True})
                items.append({"file_index": i, "source_id": None, "status": "clear",
                              "reason": "IGNORED_NON_INVOICE", "recognized": True,
                              "events": [], "new_event_ids": []})
                continue
            rows = [row for obs, res in group for row in _record(db, obs, res, scope, saved_keys=saved_keys)]
            states = {r["status"] for r in rows}
            # 一文件多票允许部分命中；其余页未识别时，整份文件决不能判通过。
            file_results.append({"file_index": i, "status": "risk" if "risk" in states else
                                 "pending" if "pending" in states else "clear",
                                 "parse_complete": all(row["recognized"] for row in rows)})
            items.extend({"file_index": i, **row} for row in rows)
        db.commit()
        return {"items": items, "files": file_results, "coverage": scope}
    except BaseException:
        for key in saved_keys:
            storage.delete_original(key)
        raise
    finally:
        for group in parsed:
            for obs, _ in group:
                obs.file_bytes = None


def record_oa_attachment_failure(db: Session, attachment: InvoiceOAAttachment, reason_code: str, *,
                                 digest: str | None = None) -> None:
    """记录 OA 附件格式不支持、超限或压缩包损坏等明确原因，供管理员在异常抽屉核对。"""
    _write_lock(db)
    db.flush()
    if digest is not None:
        attachment.file_sha256 = digest
    attachment.parse_status = "unrecognized"
    obs = _Observation(digest or ("0" * 64), attachment=attachment)
    _source(db, obs, None, f"att:{reason_code}", reason_code)


def record_manual_oa_invoices(db: Session, attachment: InvoiceOAAttachment,
                              entries: list[tuple[NormalizedIdentity, Invoice]], *,
                              mark_resolved: bool = True) -> list[dict]:
    """管理员对照预览图人工补录有效票据：复用同一查重与风险告警管线，保留已有自动识别关联。"""
    from sqlalchemy import delete

    _write_lock(db)
    db.flush()
    digest = attachment.file_sha256 or ("0" * 64)
    if mark_resolved:
        db.execute(delete(InvoiceSource).where(
            InvoiceSource.attachment_id == attachment.id,
            InvoiceSource.identity_id.is_(None),
        ))
        attachment.parse_status = "recognized"
    return _record(db, _Observation(digest, attachment=attachment), (entries, []), coverage(db))


def ingest_oa_attachment(db: Session, attachment: InvoiceOAAttachment, extension: str, data: bytes, *,
                         result: recognize.FileResult | None = None) -> list[dict]:
    """I-03 仅交入已结束报销单；由同步事务提交，失败可整体回滚。"""
    digest = hashlib.sha256(data).hexdigest()
    if attachment.file_sha256 is not None and digest != attachment.file_sha256:
        raise AppError(409, "FILE_SHA256_MISMATCH", "OA 附件摘要不匹配")
    classified = _classify(result if result is not None else _parse(extension, data, MAX_OCR_PAGES))
    _write_lock(db)
    db.flush()
    attachment.file_sha256 = digest
    valid, failures = classified
    attachment.parse_status = "unrecognized" if not valid else "partial" if failures else "recognized"
    # 先确定本次附件是否构成缺口，再判覆盖；游标推进与结果由同一同步事务提交。
    return _record(db, _Observation(digest, attachment=attachment), classified, coverage(db))


def withdraw_oa_order(db: Session, order: InvoiceOAOrder) -> None:
    """仅解除查重关系。已核实记录、原单和来源保留，剩余单据重新匹配。"""
    from sqlalchemy import delete

    _write_lock(db)
    identities = list(db.scalars(select(InvoiceOrderLink.identity_id).where(InvoiceOrderLink.order_id == order.id)))
    order.flow_state = 5
    db.execute(delete(InvoiceOrderLink).where(InvoiceOrderLink.order_id == order.id))
    db.flush()
    for iid in identities:
        for event in db.scalars(select(InvoiceRiskEvent).where(
                InvoiceRiskEvent.identity_id == iid, InvoiceRiskEvent.status == "open").with_for_update()):
            if str(order.id) in (event.order_ids or []):
                db.delete(event)
        db.flush()
        _refresh_identity(db, iid)


def refresh_oa_order(db: Session, order: InvoiceOAOrder) -> None:
    """支付复查只更新业务状态与告警，无须重新下载附件；调用者提交。"""
    _write_lock(db)
    db.flush()
    for iid in db.scalars(select(InvoiceOrderLink.identity_id).where(InvoiceOrderLink.order_id == order.id)):
        _refresh_identity(db, iid)


def _refresh_identity(db, iid):
    local_sources = db.scalars(select(InvoiceSource).where(InvoiceSource.identity_id == iid,
                                                           InvoiceSource.source_kind == "local")).all()
    decision = matcher.evaluate(trigger="oa", orders=_evidence(db, iid), locals=map(_local, local_sources))
    for notice in decision.notices:
        evidence = [s for s in local_sources if str(s.id) == notice.local_key]
        _persist(db, iid, notice, evidence)


def _short(value):
    return ("••••" + value[-4:]) if value and len(value) > 4 else "••••" if value else None


def _business_date(value):
    return value.astimezone(_SHANGHAI).date() if value else None


def _event_view(db, event, *, audit):
    from app.invoice_oa.state import live_allowed

    ids = [uuid.UUID(x) for x in event.order_ids]
    orders = db.scalars(
        select(InvoiceOAOrder).where(InvoiceOAOrder.id.in_(ids))
        .order_by(InvoiceOAOrder.declared_at.asc().nullslast(),
                  InvoiceOAOrder.paid_at.asc().nullslast(),
                  InvoiceOAOrder.id.asc())
    ).all() if ids else []
    oa_enabled = live_allowed(db) if orders else False
    evidence = []
    for order in orders:
        number = crypto.decrypt_text(order.order_number_enc) if order.order_number_enc else None
        att_id = (preview.find_oa_attachment_id(db, event.identity_id, order_id=order.id)
                  if oa_enabled and event.identity_id else None)
        item = {"order_id": str(order.id), "company": order.company,
                "order_number": number if audit else _short(number),
                "payment_status": order.payment_status,
                "declared_date": _business_date(order.declared_at),
                "paid_date": _business_date(order.paid_at),
                "preview_available": att_id is not None,
                "source": "OA"}
        if audit:
            item.update(flow_id=order.flow_id)
        evidence.append(item)
    src_ids = {uuid.UUID(x) for x in (event.source_ids or [])}
    if event.source_id is not None:
        src_ids.add(event.source_id)
    local_rows = db.scalars(
        select(InvoiceSource)
        .where(InvoiceSource.id.in_(src_ids), InvoiceSource.source_kind == "local")
        .order_by(InvoiceSource.observed_at.asc(), InvoiceSource.id.asc())
    ).all() if src_ids else []
    owner_names: dict[uuid.UUID, str] = {}
    if audit and local_rows:
        owner_ids = {s.owner_id for s in local_rows if s.owner_id is not None}
        if owner_ids:
            for u in db.scalars(select(User).where(User.id.in_(owner_ids))):
                owner_names[u.id] = u.display_name or u.username
    local_sources = [
        {
            "source_id": str(s.id),
            "observed_at": s.observed_at,
            "is_baseline": s.is_baseline,
            "preview_available": preview.local_preview_available(s),
            **({"owner_name": owner_names.get(s.owner_id)} if audit and s.owner_id in owner_names else {}),
        }
        for s in local_rows
    ]
    view = {"id": str(event.id), "risk_type": event.risk_type, "severity": event.severity,
            "status": event.status, "is_late": event.is_late, "created_at": event.created_at,
            "cross_company": len({o.company for o in orders}) > 1, "orders": evidence,
            "local_sources": local_sources}
    if audit:
        view.update(identity_id=str(event.identity_id), source_ids=event.source_ids,
                    verified_by=event.verified_by, verified_at=event.verified_at,
                    note=crypto.decrypt_text(event.note_enc) if event.note_enc else None)
        identity = db.get(InvoiceIdentity, event.identity_id) if event.identity_id else None
        view["invoice"] = json.loads(crypto.decrypt_text(identity.summary_enc)) if identity and identity.summary_enc else None
    return view


def visible_events(owner_id):
    # source_id 指向本次收票；跨报销单事件没有特定目标，只对自己曾收录该票的人可见。
    q = select(InvoiceRiskEvent)
    if owner_id is not None:
        owned = select(InvoiceSource.id).where(InvoiceSource.owner_id == owner_id)
        my_identities = select(InvoiceSource.identity_id).where(InvoiceSource.owner_id == owner_id,
                                                               InvoiceSource.identity_id.is_not(None))
        q = q.where(or_(InvoiceRiskEvent.source_id.in_(owned),
                        (InvoiceRiskEvent.risk_type == "cross_order") & InvoiceRiskEvent.identity_id.in_(my_identities)))
    return q


def list_events(db, owner_id, *, offset, limit, status=None):
    q = visible_events(owner_id)
    if status:
        q = q.where(InvoiceRiskEvent.status == status)
    results = db.scalars(q.order_by(InvoiceRiskEvent.created_at.desc(), InvoiceRiskEvent.id)
                         .offset(offset).limit(limit))
    return {"items": [_event_view(db, e, audit=owner_id is None) for e in results]}


def my_sources(db, owner_id, *, offset, limit, parse_failed=False):
    query = select(InvoiceSource).where(InvoiceSource.owner_id == owner_id)
    if parse_failed:
        query = query.where(InvoiceSource.identity_id.is_(None))
    query = query.order_by(InvoiceSource.observed_at.desc(), InvoiceSource.id).offset(offset).limit(limit)
    scope = coverage(db)
    items = []
    for s in db.scalars(query):
        identity = db.get(InvoiceIdentity, s.identity_id) if s.identity_id else None
        info = json.loads(crypto.decrypt_text(identity.summary_enc)) if identity and identity.summary_enc else {}
        events = _source_events(db, s)
        covered = bool(identity and _covered(scope, info.get("date")))
        status, reason = _current_status(db, s, covered, events)
        items.append({"source_id": str(s.id), "observed_at": s.observed_at,
                      "received_at": s.received_at, "is_baseline": s.is_baseline,
                      "number_hint": _short(info.get("number")), "parse_status": s.parse_status,
                      "status": status, "reason": reason})
    return {"items": items, "coverage": scope}


def verify(db, user, event_id: uuid.UUID, note):
    event = db.scalar(select(InvoiceRiskEvent).where(InvoiceRiskEvent.id == event_id).with_for_update())
    if event is None:
        raise NotFoundError("EVENT_NOT_FOUND", "风险事件不存在")
    if event.status != "verified":
        event.status, event.verified_at, event.verified_by = "verified", datetime.now(UTC), user.id
        event.note_enc = crypto.encrypt_text(note) if note else None
    result = _event_view(db, event, audit=True)
    db.commit()
    return result


def unverify(db, user, event_id: uuid.UUID):
    from app.audit import service as audit_service

    event = db.scalar(select(InvoiceRiskEvent).where(InvoiceRiskEvent.id == event_id).with_for_update())
    if event is None:
        raise NotFoundError("EVENT_NOT_FOUND", "风险事件不存在")
    if event.status == "verified":
        event.status, event.verified_at, event.verified_by, event.note_enc = "open", None, None, None
        audit_service.record(db, "invoice_risk_unverify", user_id=user.id,
                             target_type="invoice_risk_event", target_id=str(event.id))
    result = _event_view(db, event, audit=True)
    db.commit()
    return result
