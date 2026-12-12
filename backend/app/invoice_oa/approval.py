"""OA 后台调度和内网明文传输是两个不同的决定，写入时共用配置事务锁。"""
import hashlib
import json
import os
from uuid import uuid4

from sqlalchemy import select, update

from app.audit import service as audit
from app.db.models import InvoiceSyncState, Setting
from app.security.errors import AppError

_SYNC = "invoice_oa.sync_gate"
_HTTP = "invoice_oa.http_grant"


def digest(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


def _read(db, key):
    row = db.execute(select(Setting.value).where(Setting.key == key)).one_or_none()
    if row is None:
        return None
    # 损坏的记录不回退到旧的环境变量。
    return row[0] if isinstance(row[0], dict) else {}


def _write(db, key, value, user_id):
    db.merge(Setting(key=key, value={**value, "revision": str(uuid4())}, updated_by=user_id))
    db.flush()


def sync_record(db):
    return _read(db, _SYNC)


def enabled(record):
    if record is None:
        return os.environ.get("INVOICE_OA_SYNC_APPROVED") == "1"
    return record.get("enabled") is True and bool(record.get("revision"))


def live_allowed(db):
    return enabled(sync_record(db))


def switch(db, enabled_now, user_id):
    was_enabled = live_allowed(db)
    # 不重置任何游标/水位。旧库可能有在等待放行的未暂停模板，绝不能随总开关一起启动。
    count = db.execute(update(InvoiceSyncState).where(InvoiceSyncState.paused.is_(False))
                       .values(paused=True)).rowcount
    _write(db, _SYNC, {"enabled": enabled_now}, user_id)
    audit.record(db, "invoice_oa_sync_switch", user_id=user_id,
                 detail={"before": was_enabled, "enabled": enabled_now, "paused_count": count})


def http_grant(db, conn):
    record = _read(db, _HTTP) or {}
    approved = bool(conn and conn.base_url.startswith("http://") and record.get("revision")
                    and record.get("scope") == digest(conn.id, conn.base_url))
    return approved, digest(record)


def check_revision(expected, actual):
    if expected != actual:
        raise AppError(409, "OA_APPROVAL_CHANGED", "配置或授权已变更，请刷新后核对")


def set_http(db, conn, approved, user_id):
    _write(db, _HTTP, {"scope": digest(conn.id, conn.base_url) if approved else None}, user_id)
    audit.record(db, "invoice_oa_http_grant", user_id=user_id, target_type="invoice_oa_connection",
                 target_id=str(conn.id), detail={"approved": approved})
