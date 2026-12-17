"""目录分页只登记事项。与下游表单、附件处理分开提交，游标不代表查重完成。"""
import hashlib

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.db.models import InvoiceArchiveItem as Item, InvoiceOAOrder

PAGE_SIZE = 100
OVERLAP = 10


def _digest(ids):
    return hashlib.sha256(",".join(ids).encode("ascii")).hexdigest()


def _register(db, t, s, affairs, now, priority):
    if not affairs:
        return 0
    # 正在识别的旧行可能处于未提交更新中，直接 ON CONFLICT 会等它释放事务锁。
    existing = set(db.scalars(select(Item.affair_id).where(
        Item.template_id == t.id, Item.affair_id.in_(affairs))))
    affairs = [aid for aid in affairs if aid not in existing]
    if not affairs:
        return 0
    known = set(db.scalars(select(InvoiceOAOrder.affair_id).where(
        InvoiceOAOrder.template_id == t.id, InvoiceOAOrder.affair_id.in_(affairs),
        InvoiceOAOrder.attachment_pending.is_(False))))
    values = [dict(template_id=t.id, affair_id=aid, priority=priority,
                   due_at=None if aid in known else now) for aid in affairs]
    stmt = insert(Item).values(values).on_conflict_do_nothing().returning(Item.due_at)
    count = sum(due is not None for due in db.scalars(stmt))
    if count:
        s.next_drain_at = now
    return count


def scan(db, client, t, s, now):
    """每个事务推进一页。续页先复读上一页，结束时再核对首页，移动时重扫。"""
    folder = t.field_map["archive_id"]
    progress = dict(s.archive_scan or {})
    page = progress.get("next", 1)
    previous = ()
    if page > 1:
        previous, more = client.archive(folder, page - 1, PAGE_SIZE)
        if not more or _digest(previous) != progress["previous"]:
            # 翻页时发生新增或撤销。先保留已看到的记录，再重新建立边界。
            _register(db, t, s, previous, now, page - 1)
            page = 1
    if page == 1:
        progress = {"boundary": progress.get("boundary", []), "read": 0, "added": 0}
    ids, more = client.archive(folder, page, PAGE_SIZE)
    progress["added"] += _register(db, t, s, ids, now, page)
    progress["read"] += len(ids)
    if page == 1:
        progress.update(head=_digest(ids), candidate=list(ids[:OVERLAP]))
    # 必须遇到上轮已完成的连续 ID 序列。允许序列横跨两页，不用分钟时间或单条命中截断。
    anchor = progress["boundary"]
    window = list(previous[-(OVERLAP - 1):]) + list(ids)
    hit = len(anchor) == OVERLAP and any(
        window[i:i + OVERLAP] == anchor for i in range(len(window) - OVERLAP + 1))
    # 命中后额外读一页，覆盖边界附近迟到或同分钟插入的单据。
    if more and not progress.get("overlap"):
        progress.update(next=page + 1, previous=_digest(ids), overlap=hit)
    else:
        if page > 1:
            head, _ = client.archive(folder, 1, PAGE_SIZE)
            if _digest(head) != progress["head"]:
                _register(db, t, s, head, now, 1)
                s.archive_scan = {"boundary": anchor, "next": 1}
                return False
        progress = {"boundary": progress["candidate"], "read": progress["read"],
                    "added": progress["added"]}
        s.last_archive_at = now
    s.archive_scan = progress
    return "next" not in progress


def backfill(db, client, t, s, now):
    page = s.archive_page or 2
    ids, more = client.archive(t.field_map["archive_id"], page, PAGE_SIZE)
    _register(db, t, s, ids, now, page)
    s.archive_page = page + 1 if more else 2
    s.last_backfill_at = now


def metrics(db, ids):
    if not ids:
        return {}
    rows = db.execute(select(
        Item.template_id, func.count(), func.count().filter(InvoiceOAOrder.attachment_pending),
        func.count().filter(Item.attempts > 0),
    ).outerjoin(InvoiceOAOrder, (InvoiceOAOrder.template_id == Item.template_id) &
                (InvoiceOAOrder.flow_id == Item.flow_id))
      .where(Item.template_id.in_(ids), Item.due_at.is_not(None)).group_by(Item.template_id))
    result = {tid: {"waiting": total - files, "attachments": files, "retry": retry}
              for tid, total, files, retry in rows}
    for tid, first, history, remaining, retry_at in db.execute(
        select(Item.template_id,
               func.count().filter(Item.priority == 1, Item.due_at.is_not(None)),
               func.count().filter(Item.priority > 1),
               func.count().filter(Item.priority > 1, Item.due_at.is_not(None)),
               func.min(Item.due_at).filter(Item.attempts > 0))
        .where(Item.template_id.in_(ids)).group_by(Item.template_id)
    ):
        stats = result.setdefault(tid, {"waiting": 0, "attachments": 0, "retry": 0})
        stats.update(first_pending=first, history_total=history, history_pending=remaining, retry_at=retry_at)
    return result
