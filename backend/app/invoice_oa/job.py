"""复用 jobs 队列；每次只排已授权且到期的模板，下一次轮询自然续跑有界切片。"""
import uuid
from datetime import UTC, datetime

from sqlalchemy import exists, select, text

from app.db import jobs
from app.db.models import InvoiceOAConnection, InvoiceOATemplate, InvoiceSyncState, Job
from app.invoice_oa import state, sync
from app.worker import job_handler, register_periodic

JOB = "invoice_oa_sync"


def enqueue_due(db):
    if not state.live_allowed():
        return
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908, 3904)")):
        db.rollback()
        return
    rows = db.scalars(select(InvoiceSyncState)
                      .join(InvoiceOATemplate, InvoiceOATemplate.id == InvoiceSyncState.template_id)
                      .join(InvoiceOAConnection, InvoiceOAConnection.id == InvoiceOATemplate.connection_id)
                      .where(InvoiceOAConnection.enabled, InvoiceOATemplate.enabled, InvoiceSyncState.paused.is_(False),
                             InvoiceSyncState.history_start.is_not(None)).order_by(InvoiceSyncState.template_id))
    now = datetime.now(UTC)
    for s in rows:
        tid = str(s.template_id)
        active = select(exists().where(Job.type == JOB, Job.status.in_(("queued", "running")),
                                       Job.payload["template_id"].astext == tid))
        if sync.due_kind(s, now) and not db.scalar(active):
            jobs.enqueue(db, JOB, {"template_id": tid})  # 不放账号、地址、token、报销单或附件标识
    db.commit()


@job_handler(JOB)
def handle(db, payload):
    tid = uuid.UUID(str(payload["template_id"]))
    sync.run_template(db, tid)


register_periodic("invoice_oa_due", enqueue_due, 30)
