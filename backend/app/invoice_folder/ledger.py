"""本人逐票报销核对。目录快照只选来源，不接收票号、路径、支付状态或用户指定的身份 ID。"""
import json
from collections import defaultdict
from datetime import date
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


def _rows(db, sources, scope):
    ids = {s.identity_id for s in sources if s.identity_id}
    # 身份库只解密规范键取号码末四位，绝不展示其他人最先登记的共享票面摘要。
    hints = {iid: service._short(crypto.decrypt_text(blob).rsplit(":", 1)[-1]) for iid, blob in
             db.execute(select(InvoiceIdentity.id, InvoiceIdentity.canonical_enc)
                        .where(InvoiceIdentity.id.in_(ids), InvoiceIdentity.confidence == "verified"))} if ids else {}
    payments = _payments(db, ids) if scope["live_allowed"] else {}
    ready = scope["ready"] and not scope["failure_count"]
    for s in sources:
        facts = json.loads(crypto.decrypt_text(s.local_facts_enc)) if s.local_facts_enc else {}
        issued = _issued(facts.get("date"))
        number = hints.get(s.identity_id)
        count, paid, when = payments.get(s.identity_id, (0, False, None))
        if not number or s.parse_status != "recognized":
            state, reason = "unknown", "parse"
        elif not scope["live_allowed"]:
            state, reason = "unknown", "disabled"
        elif count:
            state, reason = ("paid" if paid else "closed"), None
        elif not ready:
            state, reason = "unknown", "coverage"
        elif not issued:
            state, reason = "unknown", "no_date"
        elif not scope["covered_from"] <= issued <= scope["covered_to"]:
            state, reason = "unknown", "outside"
        else:
            state, reason = "not_found", None
        yield {"source_id": str(s.id), "observed_at": s.observed_at, "number_hint": number,
               "is_baseline": s.is_baseline, "issued_on": issued, "total": facts.get("total"),
               "reimbursement": state, "reason": reason, "orders": count, "paid_date": when}


def history(db, owner, offset, limit):
    rows = db.scalars(_own(owner).order_by(InvoiceSource.observed_at.desc(), InvoiceSource.id)
                      .offset(offset).limit(limit + 1)).all()
    scope = folder_coverage(db)
    return {"items": list(_rows(db, rows[:limit], scope)), "coverage": scope, "more": len(rows) > limit}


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
