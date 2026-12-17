"""本人逐票报销核对、单票核对详情与无风险历史记录管理。"""
import json
from collections import defaultdict
from datetime import date, datetime, time
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.audit import service as audit_service
from app.db.models import (
    InvoiceIdentity, InvoiceOAOrder, InvoiceOATemplate, InvoiceOrderLink, InvoiceRiskEvent, InvoiceSource,
)
from app.invoice_folder import preview, service
from app.invoice_folder.schemas import Digest
from app.invoice_oa.state import folder_coverage
from app.security import crypto
from app.security.errors import AppError, NotFoundError
from app.tasks import storage


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_id: UUID
    file_sha256: Digest | None   # 文件仍在写入或本机队列中，不拿旧内容核验


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    root_digest: Digest
    entries: list[Entry] = Field(max_length=20)


def _own(owner):
    return select(InvoiceSource).where(InvoiceSource.owner_id == owner, InvoiceSource.source_kind == "local")


def _payments(db, ids):
    # 一张报销单重复附票不重复计数。只取聚合状态，不依赖历史预警是否生成、是否核实。
    order, link = InvoiceOAOrder, InvoiceOrderLink
    if not ids:
        return {}
    rows = db.execute(select(link.identity_id, func.count(), func.bool_or(order.payment_status == "paid"),
                             func.max(order.paid_at).filter(order.payment_status == "paid"))
                      .select_from(link).join(order, order.id == link.order_id)
                      .where(link.identity_id.in_(ids)).group_by(link.identity_id))
    return {iid: (count, paid, service._business_date(when)) for iid, count, paid, when in rows}


def _issued(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def _reimbursement(scope, issued, count, paid):
    # 已同步的付款/申请是正向证据。只有全部已启用公司覆盖完整且包含开票日，才允许说“范围内未查到”。
    if not scope["live_allowed"]:
        return "unknown", "disabled"
    if count:
        return ("paid" if paid else "closed"), None
    if not scope["ready"] or scope["failure_count"]:
        # 明确区分“开票日晚于当前已覆盖截止日”与“覆盖期内有待处理异常/缺口”
        if issued and scope["covered_to"] and issued > scope["covered_to"]:
            return "unknown", "outside_syncing"
        return "unknown", "coverage"
    if not issued:
        return "unknown", "no_date"
    if not scope["covered_from"] <= issued <= scope["covered_to"]:
        return "unknown", "outside"
    return "not_found", None


def quick_order_view(orders, audit: bool):
    """临时核验普通权限不等于跨公司查询内部表单明细；完整编号只给既有 OA 证据审计权限。"""
    if audit:
        return orders
    out = []
    for o in orders:
        number = o["order_number"]
        suffix = number[-min(4, len(number) - 1):] if number and len(number) > 1 else ""
        out.append({"company": "", "flow_name": None, "order_number": "••••" + suffix if number else None,
                    "order_number_masked": bool(number), "payment_status": o["payment_status"],
                    "declared_date": None, "paid_date": None})
    return out


def _quick_orders(db, identity_id):
    rows = db.execute(
        select(InvoiceOAOrder, InvoiceOATemplate.flow_name, func.count().over(),
               func.bool_or(InvoiceOAOrder.payment_status == "paid").over())
        .join(InvoiceOrderLink, InvoiceOrderLink.order_id == InvoiceOAOrder.id)
        .join(InvoiceOATemplate, InvoiceOATemplate.id == InvoiceOAOrder.template_id)
        .where(InvoiceOrderLink.identity_id == identity_id)
        .order_by((InvoiceOAOrder.payment_status == "paid").desc(),
                  InvoiceOAOrder.paid_at.desc().nullslast(),
                  InvoiceOAOrder.declared_at.desc().nullslast(), InvoiceOAOrder.id)
        .limit(50)
    ).all()
    out = [{
        "company": o.company,
        "flow_name": name,
        "order_number": crypto.decrypt_text(o.order_number_enc) if o.order_number_enc else None,
        "order_number_masked": False,
        "payment_status": o.payment_status,
        "declared_date": service._business_date(o.declared_at),
        "paid_date": service._business_date(o.paid_at),
    } for o, name, _, _ in rows]
    return (rows[0][2], rows[0][3], out) if rows else (0, False, out)


def _quick_empty(*, details):
    v = {"reimbursement": "unknown", "reason": "parse", "number_hint": None,
         "covered_from": None, "covered_to": None}
    if details:
        v.update(issued_on=None, seller_name=None, total=None, orders=[], orders_total=0)
    return v


def quick_check(db, extension, data, *, details=False, audit=False):
    """单票仍只接受一份完整发票。默认保留既有五字段，详情须在请求中显式选择。"""
    parsed = service._parse(extension, data, service.MAX_OCR_PAGES, single=True)
    valid, failures = service._classify(parsed)
    result = _quick_empty(details=details)
    # 收录会对复印件去重；临时核验不能用去重后的张数掩盖多张、残页和部分识别失败。
    if len(parsed.invoices) > 1 or any(msg == service.recognize.MSG_MULTI for _, msg in parsed.failures):
        return {**result, "reason": "multiple"}
    if failures or len(valid) != 1:
        return result
    norm, invoice = valid[0]
    result = quick_ticket(db, norm, invoice, folder_coverage(db), details=details)
    if details:
        result["orders"] = quick_order_view(result["orders"], audit)
    return result


def quick_ticket(db, norm, invoice, scope, *, details=True):
    """只核对上传票的确定身份及已同步聚合证据，不查他人来源或共享票面。"""
    result = _quick_empty(details=details)
    result["number_hint"] = service._short(norm.number)
    issued = _issued(invoice.date)
    if details:
        result.update(issued_on=issued, seller_name=invoice.seller_name or None,
                      total=str(norm.total) if norm.total is not None else None)
    if not scope["live_allowed"]:
        return {**result, "reason": "disabled"}
    if scope["ready"] and not scope["failure_count"]:
        result.update(covered_from=scope["covered_from"], covered_to=scope["covered_to"])
    identity = db.execute(select(InvoiceIdentity.id, InvoiceIdentity.confidence).where(
        InvoiceIdentity.identity_hmac == crypto.invoice_identity_hmac(norm.canonical))).one_or_none()
    count, paid = 0, False
    if identity:
        if identity.confidence != "verified":
            return {**result, "reason": "identity_unverified"} if details else result
        if details:
            count, paid, orders = _quick_orders(db, identity.id)
            result.update(orders=orders, orders_total=count)
        else:
            count, paid, _ = _payments(db, [identity.id]).get(identity.id, (0, False, None))
    state, reason = _reimbursement(scope, issued, count, paid)
    if reason == "outside_syncing":
        reason = "coverage"
    return {**result, "reimbursement": state, "reason": reason}


def _full_number(blob: bytes | None, facts: dict) -> str | None:
    if facts.get("number"):
        return str(facts["number"])
    if blob is None:
        return None
    return crypto.decrypt_text(blob).rsplit(":", 1)[-1]


def _rows(db, sources, scope):
    ids = {s.identity_id for s in sources if s.identity_id}
    blobs = {iid: blob for iid, blob in db.execute(
        select(InvoiceIdentity.id, InvoiceIdentity.canonical_enc)
        .where(InvoiceIdentity.id.in_(ids), InvoiceIdentity.confidence == "verified")
    )} if ids else {}
    payments = _payments(db, ids) if scope["live_allowed"] else {}
    for s in sources:
        facts = json.loads(crypto.decrypt_text(s.local_facts_enc)) if s.local_facts_enc else {}
        issued = _issued(facts.get("date"))
        blob = blobs.get(s.identity_id)
        full_num = _full_number(blob, facts) if blob is not None else None
        number_hint = service._short(full_num) if full_num else None
        count, paid, when = payments.get(s.identity_id, (0, False, None))
        if not full_num or s.parse_status != "recognized":
            state, reason = "unknown", "parse"
        else:
            state, reason = _reimbursement(scope, issued, count, paid)
        yield {
            "source_id": str(s.id),
            "observed_at": s.observed_at,
            "number": full_num,
            "number_hint": number_hint,
            "seller_name": facts.get("seller_name"),
            "kind": facts.get("kind"),
            "item_text": facts.get("item_text"),
            "parse_status": s.parse_status,
            "is_baseline": s.is_baseline,
            "issued_on": issued,
            "total": facts.get("total"),
            "reimbursement": state,
            "reason": reason,
            "orders": count,
            "paid_date": when,
        }


def history(db, owner, offset, limit, date_from=None, date_to=None, reimbursement=None, parse_failed: bool = False):
    # 收录日与列表中的观察时间一致；先用本人、日期索引收窄，不把加密开票日当作收录日。
    src = InvoiceSource
    query = _own(owner).with_only_columns(src.id, src.identity_id, src.local_facts_enc, src.observed_at,
                                          src.is_baseline, src.parse_status)
    if date_from:
        query = query.where(src.observed_at >= datetime.combine(date_from, time.min, service._SHANGHAI))
    if date_to:
        query = query.where(src.observed_at <= datetime.combine(date_to, time.max, service._SHANGHAI))
    sources = db.execute(query.order_by(src.observed_at.desc(), src.id)).all()
    scope = folder_coverage(db)
    counts = dict.fromkeys(("paid", "closed", "not_found", "unknown"), 0)
    parse_failed_count = 0
    items, total = [], 0
    batch_size = 200
    for start in range(0, len(sources), batch_size):
        batch = sources[start:start + batch_size]
        ids = {s.identity_id for s in batch if s.identity_id}
        verified = {iid: blob for iid, blob in db.execute(
            select(InvoiceIdentity.id, InvoiceIdentity.canonical_enc)
            .where(InvoiceIdentity.id.in_(ids), InvoiceIdentity.confidence == "verified")
        )} if ids else {}
        payments = _payments(db, ids) if scope["live_allowed"] else {}
        for s in batch:
            blob = verified.get(s.identity_id)
            count, paid, when = payments.get(s.identity_id, (0, False, None))
            facts = None
            issued = None
            is_parse_failed = blob is None or s.parse_status != "recognized"
            if is_parse_failed:
                parse_failed_count += 1
                state, reason = "unknown", "parse"
            elif not scope["live_allowed"]:
                state, reason = "unknown", "disabled"
            elif count:
                state, reason = ("paid" if paid else "closed"), None
            else:
                facts = json.loads(crypto.decrypt_text(s.local_facts_enc)) if s.local_facts_enc else {}
                issued = _issued(facts.get("date"))
                state, reason = _reimbursement(scope, issued, count, paid)
            counts[state] += 1
            if parse_failed and not is_parse_failed:
                continue
            if reimbursement and state != reimbursement:
                continue
            if offset <= total < offset + limit:
                if facts is None:
                    facts = json.loads(crypto.decrypt_text(s.local_facts_enc)) if s.local_facts_enc else {}
                    issued = _issued(facts.get("date"))
                full_num = _full_number(blob, facts) if blob is not None else None
                items.append({
                    "source_id": str(s.id),
                    "observed_at": s.observed_at,
                    "number": full_num,
                    "number_hint": service._short(full_num) if full_num else None,
                    "seller_name": facts.get("seller_name"),
                    "kind": facts.get("kind"),
                    "item_text": facts.get("item_text"),
                    "parse_status": s.parse_status,
                    "is_baseline": s.is_baseline,
                    "issued_on": issued,
                    "total": facts.get("total"),
                    "reimbursement": state,
                    "reason": reason,
                    "orders": count,
                    "paid_date": when,
                })
            total += 1
    return {
        "items": items,
        "coverage": scope,
        "counts": counts,
        "parse_failed_count": parse_failed_count,
        "total": total,
        "more": total > offset + limit,
    }


def _risk_events_for_source(db: Session, s: InvoiceSource) -> list[InvoiceRiskEvent]:
    sid_str = str(s.id)
    conds = [InvoiceRiskEvent.source_id == s.id, InvoiceRiskEvent.source_ids.contains([sid_str])]
    if s.identity_id is not None:
        conds.append((InvoiceRiskEvent.risk_type == "cross_order") & (InvoiceRiskEvent.identity_id == s.identity_id))
    return db.scalars(
        select(InvoiceRiskEvent).where(or_(*conds)).order_by(InvoiceRiskEvent.created_at.desc(), InvoiceRiskEvent.id)
    ).all()


def detail(db: Session, owner_id: UUID, source_id: UUID, *, audit: bool = False) -> dict:
    """单票核对详情：严格校验 owner_id，非本人返回 404。"""
    s = db.scalar(_own(owner_id).where(InvoiceSource.id == source_id))
    if s is None:
        raise NotFoundError("INVOICE_SOURCE_NOT_FOUND", "发票收录记录不存在")
    scope = folder_coverage(db)
    facts = json.loads(crypto.decrypt_text(s.local_facts_enc)) if s.local_facts_enc else {}
    issued = _issued(facts.get("date"))
    identity = db.get(InvoiceIdentity, s.identity_id) if s.identity_id else None
    blob = identity.canonical_enc if identity and identity.confidence == "verified" else None
    full_num = _full_number(blob, facts) if blob is not None else None
    orders_view = []
    if s.identity_id and scope["live_allowed"]:
        orders = db.scalars(
            select(InvoiceOAOrder)
            .join(InvoiceOrderLink, InvoiceOrderLink.order_id == InvoiceOAOrder.id)
            .where(InvoiceOrderLink.identity_id == s.identity_id)
            .order_by(InvoiceOAOrder.declared_at.desc().nullslast(), InvoiceOAOrder.id)
        ).all()
        for o in orders:
            raw_no = crypto.decrypt_text(o.order_number_enc) if o.order_number_enc else None
            orders_view.append({
                "company": o.company,
                "order_number": raw_no if audit else service._short(raw_no),
                "payment_status": o.payment_status,
                "declared_date": service._business_date(o.declared_at),
                "paid_date": service._business_date(o.paid_at),
            })
    count = len(orders_view)
    paid = any(o["payment_status"] == "paid" for o in orders_view)
    if not full_num or s.parse_status != "recognized":
        state, reason = "unknown", "parse"
    else:
        state, reason = _reimbursement(scope, issued, count, paid)
    events = _risk_events_for_source(db, s)
    # 仅直接指向或引用此 source_id 的风险事件阻止删除（保护证据链）
    direct_risk = any(e.source_id == s.id or str(s.id) in (e.source_ids or []) for e in events)
    preview_source = None
    if preview.local_preview_available(s):
        preview_source = "local"
    elif s.identity_id and scope["live_allowed"] and preview.find_oa_attachment_id(db, s.identity_id) is not None:
        preview_source = "oa"
    return {
        "source_id": str(s.id),
        "observed_at": s.observed_at,
        "received_at": s.received_at,
        "is_baseline": s.is_baseline,
        "parse_status": s.parse_status,
        "number": full_num,
        "number_hint": service._short(full_num) if full_num else None,
        "kind": facts.get("kind"),
        "seller_name": facts.get("seller_name"),
        "item_text": facts.get("item_text"),
        "amount": facts.get("amount"),
        "tax": facts.get("tax"),
        "total": facts.get("total"),
        "issued_on": issued,
        "reimbursement": state,
        "reason": reason,
        "orders": orders_view,
        "risks": [
            {
                "id": str(e.id),
                "risk_type": e.risk_type,
                "severity": e.severity,
                "status": e.status,
                "created_at": e.created_at,
            }
            for e in events
        ],
        "removable": not direct_risk,
        "preview_available": preview_source is not None,
        "preview_source": preview_source,
        "coverage": scope,
    }


def delete_source(db: Session, owner_id: UUID, source_id: UUID) -> dict:
    """移除未关联风险事件的本人历史收录记录；不影响共享身份库与 OA 单据。"""
    s = db.scalar(_own(owner_id).where(InvoiceSource.id == source_id).with_for_update())
    if s is None:
        raise NotFoundError("INVOICE_SOURCE_NOT_FOUND", "发票收录记录不存在")
    has_risk = db.scalar(
        select(InvoiceRiskEvent.id).where(
            or_(
                InvoiceRiskEvent.source_id == s.id,
                InvoiceRiskEvent.source_ids.contains([str(s.id)]),
            )
        ).limit(1)
    )
    if has_risk is not None:
        raise AppError(409, "INVOICE_SOURCE_HAS_RISK", "此记录已关联风险核实证据，为保留审计完整不可移除")
    storage_key = s.storage_key
    db.delete(s)
    db.flush()
    still_used = bool(
        storage_key and db.scalar(
            select(InvoiceSource.id).where(InvoiceSource.storage_key == storage_key).limit(1)
        )
    )
    audit_service.record(db, "invoice_folder_source_deleted", user_id=owner_id,
                         target_type="invoice_source", target_id=str(source_id))
    db.commit()
    if storage_key and not still_used:
        storage.delete_original(storage_key)
    return {"deleted": True, "source_id": str(source_id)}


def _matches(db, binding, entries):
    keys = {service.folder_receipt(binding.owner_id, binding.id, binding.root_digest, e.instance_id, e.file_sha256): i
            for i, e in enumerate(entries) if e.file_sha256}
    matches, expected = defaultdict(list), {}
    if not keys:
        return matches
    hashes = defaultdict(list)
    for i, e in enumerate(entries):
        if e.file_sha256:
            hashes[e.file_sha256].append(i)
    source = InvoiceSource
    legacy = (source.folder_receipts.is_(None) & (source.directory_digest == binding.root_digest)
              & source.file_sha256.in_(list(hashes)) & source.identity_id.is_not(None))
    q = _own(binding.owner_id).where(or_(legacy, *(source.folder_receipts.has_key(k) for k in keys)))
    rows = db.scalars(q.order_by(source.received_at, source.id).limit(2001)).all()
    if len(rows) > 2000:
        raise AppError(422, "LEDGER_PAGE_LIMIT", "本页回执过多，请在本人收录中分批核对")
    for s in rows:
        if s.folder_receipts:
            for k in keys.keys() & s.folder_receipts.keys():
                i = keys[k]
                matches[i].append(s)
                expected.setdefault(i, set()).add(s.folder_receipts[k])
        else:
            for i in hashes[s.file_sha256]:
                old = service._key("observation-v1", "device", str(binding.owner_id), str(binding.id),
                                   str(entries[i].instance_id), s.file_sha256, str(s.identity_id))
                if old == s.occurrence_key:
                    matches[i].append(s)
    for i, counts in expected.items():
        if counts != {len(matches[i])}:
            matches.pop(i, None)
    return matches


def current(db, binding, body):
    if body.root_digest != binding.root_digest:
        raise AppError(409, "DEVICE_BINDING_STALE", "目录已变更，请刷新本机状态")
    if len({e.instance_id for e in body.entries}) != len(body.entries):
        raise AppError(422, "DEVICE_DUPLICATE_ENTRY", "目录条目不能重复")
    matches = _matches(db, binding, body.entries)
    scope = folder_coverage(db)
    sources = [s for rows in matches.values() for s in rows]
    views = {v["source_id"]: v for v in _rows(db, sources, scope)}
    items = []
    for i, entry in enumerate(body.entries):
        if i not in matches:
            items.append({"file_index": i, "source_id": None, "reimbursement": "unknown",
                          "reason": "unlinked" if entry.file_sha256 else "pending"})
        else:
            for s in matches[i]:
                items.append({"file_index": i, **views[str(s.id)]})
    return {"items": items, "coverage": scope}
