"""复用 jobs 队列；每次只排已授权且到期的模板，下一次轮询自然续跑有界切片。"""
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, select, text

from app.db import jobs
from app.db.models import InvoiceOAConnection, InvoiceOATemplate, InvoiceSyncState, Job
from app.invoice_oa import state, sync
from app.worker import job_handler, register_periodic

JOB = "invoice_oa_sync"


def enqueue_due(db):
    if (not db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908, 3904)"))
            or not db.scalar(text("SELECT pg_try_advisory_xact_lock_shared(1936289908, 3902)"))
            or not state.live_allowed(db)):
        db.rollback()
        return
    rows = db.execute(select(InvoiceSyncState, InvoiceOATemplate)
                      .join(InvoiceOATemplate, InvoiceOATemplate.id == InvoiceSyncState.template_id)
                      .join(InvoiceOAConnection, InvoiceOAConnection.id == InvoiceOATemplate.connection_id)
                      .where(InvoiceOAConnection.enabled, InvoiceOATemplate.enabled, InvoiceSyncState.paused.is_(False),
                             InvoiceSyncState.history_start.is_not(None)).order_by(InvoiceSyncState.template_id))
    now = datetime.now(UTC)
    for s, template in rows:
        tid = str(s.template_id)
        # 各模式单独去重，FIFO 队列使持续有增量/未支付复查时也不会饿死历史或另一家公司。
        for mode in sync.due_modes(s, now, template):
            active = select(exists().where(Job.type == JOB, Job.status.in_(("queued", "running")),
                                           Job.payload["template_id"].astext == tid, Job.payload["mode"].astext == mode))
            if not db.scalar(active):
                jobs.enqueue(db, JOB, {"template_id": tid, "mode": mode})
    db.commit()


@job_handler(JOB)
def handle(db, payload):
    tid = uuid.UUID(str(payload["template_id"]))
    if payload.get("mode") == "webhook":
        sync.sync_single_flow(db, tid, str(payload["flow_id"]), action=str(payload.get("action", "start")))
        return
    result = sync.run_template(db, tid, kind=payload.get("mode", "auto"))
    mode = result["kind"]
    if mode not in ("archive", "backfill", "drain") or result["status"] not in ("partial", "done"):
        return
    # 只有持久游标提交后才请求续跑。若进程中断或锁繁忙，原定时器仍能从数据库恢复。
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908, 3904)")):
        db.rollback()
        return
    template = db.get(InvoiceOATemplate, tid)
    s = db.get(InvoiceSyncState, tid)
    if not (template and template.enabled and s and not s.paused and s.history_start and state.live_allowed(db)):
        db.rollback()
        return
    now = datetime.now(UTC)
    for next_mode in ("archive", "drain"):
        if next_mode == "drain" and result["code"] == "history_paced":
            continue
        if not sync._due(s, next_mode, now, template):
            continue
        statuses = ("queued",) if next_mode == mode else ("queued", "running")
        if not db.scalar(select(exists().where(
                Job.type == JOB, Job.status.in_(statuses), Job.payload["template_id"].astext == str(tid),
                Job.payload["mode"].astext == next_mode))):
            jobs.enqueue(db, JOB, {"template_id": str(tid), "mode": next_mode},
                         run_after=None if next_mode == "archive" else now + timedelta(seconds=2))
    db.commit()


register_periodic("invoice_oa_due", enqueue_due, 30)
