"""本人逐票报销核对。目录快照只选来源，不接收票号、路径、支付状态或用户指定的身份 ID。"""
import json
from collections import defaultdict
from datetime import date, datetime, time
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select

from app.db.models import InvoiceIdentity, InvoiceOAOrder, InvoiceOrderLink, InvoiceSource
from app.invoice_folder import service
from app.invoice_folder.schemas import Digest
from app.invoice_oa.state import folder_coverage
from app.security import crypto
from app.security.errors import AppError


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
    # 已同步的付款/申请是正向证据。只有双公司覆盖完整且包含开票日，才允许说“范围内未查到”。
    if not scope["live_allowed"]:
        return "unknown", "disabled"
    if count:
        return ("paid" if paid else "closed"), None
    if not scope["ready"] or scope["failure_count"]:
        return "unknown", "coverage"
    if not issued:
        return "unknown", "no_date"
    if not scope["covered_from"] <= issued <= scope["covered_to"]:
        return "unknown", "outside"
    return "not_found", None


def quick_check(db, extension, data):
    """单票只读。只取本次输入的尾号和已同步的 OA 聚合状态，不查他人来源或共享票面。"""
    parsed = service._parse(extension, data, service.MAX_OCR_PAGES, single=True)
    valid, failures = service._classify(parsed)
    result = {"reimbursement": "unknown", "reason": "parse", "number_hint": None,
              "covered_from": None, "covered_to": None}
    # 收录会对复印件去重；临时核验不能用去重后的张数掩盖多张、残页和部分识别失败。
    if len(parsed.invoices) > 1 or any(msg == service.recognize.MSG_MULTI for _, msg in parsed.failures):
        return {**result, "reason": "multiple"}
    if failures or len(valid) != 1:
        return result
    norm, invoice = valid[0]
    result["number_hint"] = service._short(norm.number)
    scope = folder_coverage(db)
    if not scope["live_allowed"]:
        return {**result, "reason": "disabled"}
    if scope["ready"] and not scope["failure_count"]:
        result.update(covered_from=scope["covered_from"], covered_to=scope["covered_to"])
    identity = db.execute(select(InvoiceIdentity.id, InvoiceIdentity.confidence).where(
        InvoiceIdentity.identity_hmac == crypto.invoice_identity_hmac(norm.canonical))).one_or_none()
    count, paid = 0, False
    if identity:
        if identity.confidence != "verified":
            return result
        count, paid, _ = _payments(db, [identity.id]).get(identity.id, (0, False, None))
    state, reason = _reimbursement(scope, _issued(invoice.date), count, paid)
    return {**result, "reimbursement": state, "reason": reason}


def _rows(db, sources, scope):
    ids = {s.identity_id for s in sources if s.identity_id}
    # 身份库只解密规范键取号码末四位，绝不展示其他人最先登记的共享票面摘要。
    hints = {iid: service._short(crypto.decrypt_text(blob).rsplit(":", 1)[-1]) for iid, blob in
             db.execute(select(InvoiceIdentity.id, InvoiceIdentity.canonical_enc)
                        .where(InvoiceIdentity.id.in_(ids), InvoiceIdentity.confidence == "verified"))} if ids else {}
    payments = _payments(db, ids) if scope["live_allowed"] else {}
    for s in sources:
        facts = json.loads(crypto.decrypt_text(s.local_facts_enc)) if s.local_facts_enc else {}
        issued = _issued(facts.get("date"))
        number = hints.get(s.identity_id)
        count, paid, when = payments.get(s.identity_id, (0, False, None))
        if not number or s.parse_status != "recognized":
            state, reason = "unknown", "parse"
        else:
            state, reason = _reimbursement(scope, issued, count, paid)
        yield {"source_id": str(s.id), "observed_at": s.observed_at, "number_hint": number,
               "is_baseline": s.is_baseline, "issued_on": issued, "total": facts.get("total"),
               "reimbursement": state, "reason": reason, "orders": count, "paid_date": when}


def history(db, owner, offset, limit, date_from=None, date_to=None, reimbursement=None):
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
    # 先物化轻量标量列再分批查关联表，避免打开游标期间复用同一连接嵌套查询；
    # 计数仅在需要判断开票日覆盖时才解密 local_facts_enc，canonical_enc 仅对命中页解密。
    counts = dict.fromkeys(("paid", "closed", "not_found", "unknown"), 0)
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
            if blob is None or s.parse_status != "recognized":
                state, reason = "unknown", "parse"
            elif not scope["live_allowed"]:
                state, reason = "unknown", "disabled"
            elif count:
                state, reason = ("paid" if paid else "closed"), None
            elif not scope["ready"] or scope["failure_count"]:
                state, reason = "unknown", "coverage"
            else:
                facts = json.loads(crypto.decrypt_text(s.local_facts_enc)) if s.local_facts_enc else {}
                issued = _issued(facts.get("date"))
                state, reason = _reimbursement(scope, issued, count, paid)
            counts[state] += 1
            if reimbursement and state != reimbursement:
                continue
            if offset <= total < offset + limit:
                if facts is None:
                    facts = json.loads(crypto.decrypt_text(s.local_facts_enc)) if s.local_facts_enc else {}
                    issued = _issued(facts.get("date"))
                number = service._short(crypto.decrypt_text(blob).rsplit(":", 1)[-1]) if blob is not None else None
                items.append({
                    "source_id": str(s.id), "observed_at": s.observed_at, "number_hint": number,
                    "is_baseline": s.is_baseline, "issued_on": issued, "total": facts.get("total"),
                    "reimbursement": state, "reason": reason, "orders": count, "paid_date": when,
                })
            total += 1
    return {"items": items, "coverage": scope, "counts": counts, "total": total, "more": total > offset + limit}


def _matches(db, binding, entries):
    keys = {service.folder_receipt(binding.owner_id, binding.id, binding.root_digest, e.instance_id, e.file_sha256): i
            for i, e in enumerate(entries) if e.file_sha256}
    matches, expected = defaultdict(list), {}
    if not keys:
        return matches
    # 0072 前没有外包回执；只回读能重建完整 occurrence_key 的普通文件。旧 ZIP 不按时间/文件名猜。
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
        # ZIP 中任一成员的关联超出保留上限，不能把其余部分当整份文件的完整凭据。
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
