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
    # 不重置任何游标/水位。旧库可能有在等待放行的未暂停模板，绝不能随总开关一起启动。
    count = db.execute(update(InvoiceSyncState).where(InvoiceSyncState.paused.is_(False))
                       .values(paused=True)).rowcount
    _write(db, _SYNC, {"enabled": enabled_now}, user_id)
    audit.record(db, "invoice_oa_sync_switch", user_id=user_id,
                 detail={"before": live_allowed(db), "enabled": enabled_now, "paused_count": count})


def _http_scopes(record: dict) -> dict[str, str]:
    raw = record.get("scopes")
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}
    return {}


def http_grant(db, conn):
    """按连接 ID 独立核对内网 HTTP 明文传输确认；兼容早期单连接顶层 scope。"""
    record = _read(db, _HTTP) or {}
    rev = record.get("revision")
    if not conn:
        return False, digest(record)
    expected = digest(conn.id, conn.base_url)
    scopes = _http_scopes(record)
    stored = scopes.get(str(conn.id))
    if stored is None and not scopes:
        # 兼容早期单连接存储格式
        stored = record.get("scope")
    approved = bool(conn.base_url.startswith("http://") and rev and stored == expected)
    return approved, digest(record)


def check_revision(expected, actual):
    if expected != actual:
        raise AppError(409, "OA_APPROVAL_CHANGED", "配置或授权已变更，请刷新后核对")


def set_http(db, conn, approved, user_id):
    record = _read(db, _HTTP) or {}
    scopes = _http_scopes(record)
    key = str(conn.id)
    if approved:
        scopes[key] = digest(conn.id, conn.base_url)
    else:
        scopes.pop(key, None)
    # 兼容既有单连接读取方式，同时以 scopes 映射支持多台 OA 服务器独立授权。
    top_scope = next(iter(scopes.values())) if len(scopes) == 1 else None
    _write(db, _HTTP, {"scope": top_scope, "scopes": scopes}, user_id)
    audit.record(db, "invoice_oa_http_grant", user_id=user_id, target_type="invoice_oa_connection",
                 target_id=key, detail={"approved": approved})
