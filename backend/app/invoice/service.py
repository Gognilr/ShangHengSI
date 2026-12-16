"""批次的开始、查看、导出与清除（设计第五、六节）。

识别任务用 jobs 一行：类型 invoice，payload 只有批次随机 id 与 owner_id，progress 只有计数。
增量上传在新的批次版本识别，只复用上版加密结果，不保留旧原件。
"""
import logging
import re
import uuid
from collections import defaultdict
from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session as DbSession

from app.audit import service as audit
from app.db import jobs
from app.db.base import utcnow
from app.db.models import Job, User
from app.invoice import excel, intake, store
from app.invoice.model import Invoice, Unrecognized
from app.security.errors import AppError, NotFoundError

log = logging.getLogger(__name__)

DONE_TTL = timedelta(minutes=30)  # 识别完成后 30 分钟
UPLOAD_TTL = timedelta(hours=2)  # 上传后 2 小时
ORPHAN_SECONDS = 600
MSG_FAILED = "识别时发生内部错误，请重新上传；仍然失败请联系管理员"
SH = ZoneInfo("Asia/Shanghai")


def _own_jobs(db: DbSession, user: User):
    return db.scalars(select(Job).where(Job.type == "invoice", Job.payload["owner_id"].astext == str(user.id))).all()


def _clear_job(db: DbSession, job: Job) -> None:
    bid = str((job.payload or {}).get("batch_id", ""))
    if re.fullmatch(r"[0-9a-f]{32}", bid):
        store.clear(bid)
    db.execute(delete(Job).where(Job.id == job.id))


def lock_owner(db: DbSession, user: User) -> None:
    db.execute(select(User.id).where(User.id == user.id).with_for_update()).scalar_one()


def _assert_latest(db: DbSession, user: User, job: Job) -> None:
    bid = job.payload["batch_id"]
    if any(other.payload.get("previous_batch_id") == bid and other.status != "failed"
           and utcnow() < _expires(other) and store.batch_dir(other.payload["batch_id"]).is_dir()
           for other in _own_jobs(db, user)):
        raise AppError(409, "INVOICE_BATCH_CHANGED", "有更新的发票清单，请使用最新批次")


def start_batch(db: DbSession, user: User, raw: list[tuple[str | None, bytes]],
                append_to: str | None = None, request_id: str | None = None) -> str:
    if request_id is not None and not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise AppError(422, "INVOICE_REQUEST_INVALID", "发票上传凭据不正确")
    lock_owner(db, user)
    if request_id is not None:
        for existing in _own_jobs(db, user):
            if existing.payload.get("request_id") == request_id:
                if existing.payload.get("previous_batch_id") != append_to:
                    raise AppError(409, "INVOICE_REQUEST_CHANGED", "上传凭据已用于另一批次")
                return owned_batch(db, user, existing.payload["batch_id"]).payload["batch_id"]
    items, skipped = intake.collect(raw)
    previous = None
    prior_count = prior_expanded = prior_bytes = 0
    seed = {}
    if append_to is not None:
        previous = owned_batch(db, user, append_to)
        _assert_latest(db, user, previous)
        if previous.status != "done":
            raise AppError(409, "INVOICE_NOT_READY", "请等待上一批识别完成")
        data = store.load_result(append_to)
        if data is None or "records" not in data or not all(
                k in previous.payload for k in ("input_count", "expanded_count", "input_bytes")):
            raise AppError(409, "INVOICE_APPEND_UNAVAILABLE", "旧版或已到期的批次无法追加，请重新上传当前文件")
        prior_count = previous.payload["input_count"]
        prior_expanded = previous.payload["expanded_count"]
        prior_bytes = previous.payload["input_bytes"]
        visible, _ = _visible_rows(previous, data)
        numbers = {r["number"] for _, r in visible}
        seed = {
            "records": [r for r in data["records"] if r["number"] in numbers],
            "source_names": data["source_names"],
            "unrecognized": data["unrecognized"],
            "ocr_pages": data["ocr_pages"],
        }

    input_count = prior_count + len(raw)
    expanded_count = prior_expanded + len(items) + len(skipped)
    input_bytes = prior_bytes + max(sum(len(item.data) for item in items), sum(len(body) for _, body in raw))
    if input_count > intake.MAX_FILES or expanded_count > intake.MAX_FILES:
        raise AppError(422, "TOO_MANY_FILES", f"每批不超过 {intake.MAX_FILES} 个文件（压缩包按解开后计算）")
    if input_bytes > intake.MAX_TOTAL_BYTES:
        raise AppError(422, "FILE_TOO_LARGE", "每批合计不超过 200 MB")
    if prior_count:
        def shift(source_id: str) -> str:
            first, sep, rest = source_id.partition(":")
            return str(int(first) + prior_count) + sep + rest

        items = [replace(item, source_id=shift(item.source_id)) for item in items]
        skipped = [replace(item, source=replace(item.source, source_id=shift(item.source.source_id)))
                   if item.source else item for item in skipped]

    bid = uuid.uuid4().hex
    store.save(bid, items, skipped, seed=seed)
    try:
        if previous is None:
            for old in _own_jobs(db, user):
                _clear_job(db, old)
        payload = {"batch_id": bid, "owner_id": str(user.id), "input_count": input_count,
                   "expanded_count": expanded_count, "input_bytes": input_bytes}
        if previous is not None:
            payload["previous_batch_id"] = append_to
        if request_id is not None:
            payload["request_id"] = request_id
        job = jobs.enqueue(db, "invoice", payload)
        job.progress = {"done": 0, "total": len(items)}
        db.commit()
    except Exception:
        db.rollback()
        store.clear(bid)
        raise
    log.info("发票批次 %s 已收：文件 %s 个", bid, len(items) + len(skipped))
    return bid


def owned_batch(db: DbSession, user: User, bid: str) -> Job:
    """本人的批次，否则 404（不区分“不存在”与“不是你的”，也不区分“已清除”）。"""
    if not re.fullmatch(r"[0-9a-f]{32}", bid or ""):
        raise NotFoundError("INVOICE_BATCH_NOT_FOUND", "这一批不存在或已清除")
    job = db.scalar(select(Job).where(Job.type == "invoice", Job.payload["batch_id"].astext == bid))
    if job is None or (job.payload or {}).get("owner_id") != str(user.id) or utcnow() >= _expires(job) or not store.batch_dir(bid).is_dir():
        raise NotFoundError("INVOICE_BATCH_NOT_FOUND", "这一批不存在或已清除")
    return job


def _expires(job: Job):
    out = job.created_at + UPLOAD_TTL
    if job.finished_at is not None:
        out = min(out, job.finished_at + DONE_TTL)
    return out


def _visible_rows(job: Job, data: dict) -> tuple[list[tuple[int, dict]], list[dict]]:
    excluded = set(job.payload.get("excluded_rows", []))
    return ([(i, row) for i, row in enumerate(data["invoices"], start=1) if i not in excluded],
            data["unrecognized"])


def _result(job: Job) -> tuple[list[tuple[int, Invoice]], list[Unrecognized]] | None:
    data = store.load_result(job.payload["batch_id"]) if job.status == "done" else None
    if data is None:
        return None
    rows, unrecognized = _visible_rows(job, data)
    return ([(i, Invoice.from_json(r)) for i, r in rows],
            [Unrecognized.from_json(u) for u in unrecognized])


def exclude_rows(db: DbSession, user: User, bid: str, requested: list[int]) -> dict:
    lock_owner(db, user)
    job = owned_batch(db, user, bid)
    _assert_latest(db, user, job)
    result = store.load_result(bid) if job.status == "done" else None
    if result is None:
        raise AppError(409, "INVOICE_NOT_READY", "这一批还没有识别完")
    if any(i < 1 or i > len(result["invoices"]) for i in requested):
        raise AppError(422, "INVOICE_ROW_INVALID", "待移出的发票不在此批清单内")
    job.payload = {**job.payload, "excluded_rows": sorted(set(job.payload.get("excluded_rows", [])) | set(requested))}
    changed = view(job)
    db.commit()
    return changed


def _money(v: Decimal | None) -> str | None:
    return None if v is None else str(v)


def view(job: Job) -> dict:
    status = job.status
    out = {"id": job.payload["batch_id"], "status": status, "progress": job.progress or {"done": 0, "total": 0},
           "expires_at": _expires(job).isoformat()}
    out.update({k: job.payload[k] for k in ("input_count", "previous_batch_id") if k in job.payload})
    if status != "done":
        if status == "failed":
            out["error"] = ("识别资源持续繁忙，清单未更新。请稍后重试识别。"
                            if job.last_error == "InvoiceSlotTimeout" else MSG_FAILED)
        return out
    got = _result(job)
    if got is None:
        return {**out, "status": "failed", "error": MSG_FAILED}
    rows, unrecognized = got
    out["rows"] = [{"seq": i, "kind": r.kind, "code": r.code, "number": r.number, "date": r.date,
                    "buyer_name": r.buyer_name, "buyer_tax": r.buyer_tax, "seller_name": r.seller_name,
                    "seller_tax": r.seller_tax, "item": r.item_text, "amount": _money(r.amount), "tax": _money(r.tax),
                    "total": _money(r.total), "rates": "、".join(r.rates), "remark": r.remark, "files": r.files,
                    "source": r.source, "hints": r.hints,
                    "sources": [asdict(ref) for ref in r.sources]} for i, r in rows]
    out["unrecognized"] = [asdict(u) for u in unrecognized]
    out["summary"] = _summary([r for _, r in rows])
    return out


def _summary(rows: list[Invoice]) -> dict:
    def total(key):
        return str(sum((getattr(r, key) for r in rows if getattr(r, key) is not None), Decimal("0.00")))
    return {"count": len(rows), "amount": total("amount"), "tax": total("tax"), "total": total("total"),
            "hinted": sum(1 for r in rows if r.hints), "amount_count": sum(r.total is not None for r in rows)}


def export(db: DbSession, user: User, job: Job, ip: str | None) -> tuple[bytes, str]:
    got = _result(job)
    if got is None:
        raise AppError(409, "INVOICE_NOT_READY", "这一批还没有识别完")
    rows, unrecognized = got
    data = excel.build([r for _, r in rows], unrecognized)
    audit.record(db, "invoice_export", user_id=user.id, detail={"count": len(rows)}, ip=ip)
    db.commit()
    name = f"发票清单_{utcnow().astimezone(SH).date().isoformat()}_{len(rows)}张.xlsx"
    return data, name


def clear_batch(db: DbSession, user: User, bid: str) -> None:
    """清除同一人的整批版本链，不让旧标签页恢复该批。"""
    lock_owner(db, user)
    owned_batch(db, user, bid)
    siblings = _own_jobs(db, user)
    links: dict[str, set[str]] = defaultdict(set)
    for sibling in siblings:
        current = sibling.payload["batch_id"]
        if previous := sibling.payload.get("previous_batch_id"):
            links[current].add(previous)
            links[previous].add(current)
    chain: set[str] = set()
    pending = [bid]
    while pending:
        current = pending.pop()
        if current not in chain:
            chain.add(current)
            pending.extend(links[current] - chain)
    for sibling in siblings:
        if sibling.payload["batch_id"] in chain:
            _clear_job(db, sibling)
    db.commit()


def sweep(db: DbSession) -> None:
    """定时清除（每分钟）：完成后 30 分钟、上传后 2 小时；内存盘已清空（服务重启）的行；没有行的目录。"""
    now = utcnow()
    keep = set()
    n = 0
    for job in db.scalars(select(Job).where(Job.type == "invoice")).all():
        bid = str((job.payload or {}).get("batch_id", ""))
        expired = now >= _expires(job)
        missing = not store.batch_dir(bid).is_dir() and now - job.created_at > timedelta(seconds=ORPHAN_SECONDS)
        if expired or missing:
            _clear_job(db, job)
            n += 1
        else:
            keep.add(bid)
    db.commit()
    for bid, age in store.list_dirs():
        if bid not in keep and age > ORPHAN_SECONDS:
            store.clear(bid)
    if n:
        log.info("已清除发票批次 %s 个", n)
