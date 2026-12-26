"""数据页：备份设置与立即备份、备份记录、原件保留期、外发记录、系统状态（SPEC 15.5、16、17.2，设计 M7 第九节）。

- 外发记录只读：常规管理与审计接口仅返回元数据、拦截类别、规范化错误码与关联号，绝不返回请求/响应正文或自由文本错误片段；
  查阅详情写入脱敏审计事件。任务所有者本人可在保留期内于对应轮次入口解密查阅本人外发回执。
- 日期筛选按 Asia/Shanghai 的整天计算（与审核历史相同）。
"""
import re
import os
import shutil
import threading
import time as monotime
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session as DbSession

from app.admin.settings_store import get_setting, set_setting
from app.audit import service as audit
from app.backup.job import enqueue_backup
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import BackupRecord, Job, LlmCall, Task, TaskFile, User
from app.db.session import get_db
from app.security.deps import current_user
from app.security.permissions import require
from app.security.errors import AppError, NotFoundError
from app.security.sessions import client_ip

_data = require("sys.data")
_audit = require("sys.audit")
_data_or_audit = require("sys.data", "sys.audit")
_sync = require("sys.lawsync")
router = APIRouter(prefix="/admin")

PAGE_SIZE = 20
_TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


class LawsyncSettingsIn(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    enabled: bool
    interval: Literal['monthly', 'weekly']


@router.get('/settings/lawsync', dependencies=[Depends(_sync)])
def get_lawsync(db: DbSession = Depends(get_db)):
    result = {name: get_setting(db, 'lawsync.'+name) for name in
              ('enabled', 'interval', 'last_run_at', 'last_status')}
    # 定时检查或他人触发的同步也要在页面上看得到“正在同步”
    task = db.execute(select(Job.status, Job.progress).where(
        Job.type == 'law_sync', Job.status.in_(['queued', 'running'])).order_by(Job.id.desc()).limit(1)).first()
    result['running'] = task is not None
    if task:
        result['queue_state'] = task.status
        if task.progress:
            result['progress'] = task.progress
    return result


@router.put('/settings/lawsync', dependencies=[Depends(_sync)])
def put_lawsync(body: LawsyncSettingsIn, request: Request,
                admin: User = Depends(current_user), db: DbSession = Depends(get_db)):
    from app.laws import imports
    imports.lock(db)
    for name, value in body.model_dump().items():
        set_setting(db, 'lawsync.'+name, value, admin.id)
    audit.record(db, 'lawsync_settings', user_id=admin.id, target_type='setting', target_id='lawsync',
                 detail=body.model_dump(), ip=client_ip(request))
    db.commit()
    return get_lawsync(db)


@router.post('/lawsync/run', status_code=202, dependencies=[Depends(_sync)])
def run_lawsync(request: Request, admin: User = Depends(current_user), db: DbSession = Depends(get_db)):
    from app.lawsync.job import enqueue
    enqueue(db)
    db.commit()
    return {'queued': True}


def _tz() -> ZoneInfo:
    return ZoneInfo(get_settings().tz or "Asia/Shanghai")


def _disk_usage(path: str):
    try:
        return shutil.disk_usage(Path(path))
    except OSError:
        return None


def _free(path: str) -> Optional[int]:
    u = _disk_usage(path)
    return u.free if u else None


# ---------------------------------------------------------------- 备份设置与记录


class BackupSettings(BaseModel):
    time: str
    keep: int
    dir: str


class BackupSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    time: str
    keep: int = Field(ge=1, le=60)


class BackupRow(BaseModel):
    id: int
    trigger: str
    status: str
    file_name: Optional[str]
    size_bytes: Optional[int]
    sha256: Optional[str]
    error_message: Optional[str]
    started_at: datetime
    finished_at: Optional[datetime]

    @classmethod
    def of(cls, r: BackupRecord) -> "BackupRow":
        return cls(id=r.id, trigger=r.trigger, status=r.status, file_name=r.file_name, size_bytes=r.size_bytes,
                   sha256=r.sha256, error_message=r.error_message, started_at=r.started_at,
                   finished_at=r.finished_at)


class BackupRecords(BaseModel):
    dir: str
    free_bytes: Optional[int]
    free_measured_at: Optional[datetime]
    latest: Optional[BackupRow]
    items: list[BackupRow]


def _backup_settings(db: DbSession) -> BackupSettings:
    return BackupSettings(time=str(get_setting(db, "backup.time")), keep=int(get_setting(db, "backup.keep")),
                          dir=get_settings().backup_dir)


@router.get("/settings/backup", response_model=BackupSettings, dependencies=[Depends(_data)])
def get_backup_settings(db: DbSession = Depends(get_db)) -> BackupSettings:
    return _backup_settings(db)


@router.put("/settings/backup", response_model=BackupSettings, dependencies=[Depends(_data)])
def put_backup_settings(
    body: BackupSettingsIn, request: Request, admin: User = Depends(current_user), db: DbSession = Depends(get_db)
) -> BackupSettings:
    value = body.time.strip()
    if not _TIME.fullmatch(value):
        raise AppError(422, "VALIDATION_ERROR", "请求参数不正确")
    changed = []
    for key, new in (("backup.time", value), ("backup.keep", body.keep)):
        if get_setting(db, key) != new:
            set_setting(db, key, new, admin.id)
            changed.append(key)
    if changed:
        audit.record(db, "setting_update", user_id=admin.id, target_type="setting", target_id="backup",
                     detail={"keys": changed}, ip=client_ip(request))
    db.commit()
    return _backup_settings(db)


@router.post("/backup/run", status_code=202, dependencies=[Depends(_data)])
def run_backup_now(
    request: Request, admin: User = Depends(current_user), db: DbSession = Depends(get_db)
) -> dict:
    if enqueue_backup(db, trigger="manual", user_id=admin.id) is None:
        db.rollback()
        raise AppError(409, "BACKUP_RUNNING", "已有备份正在进行")
    db.commit()
    return {"queued": True}


@router.get("/backup/records", response_model=BackupRecords, dependencies=[Depends(_data)])
def backup_records(db: DbSession = Depends(get_db)) -> BackupRecords:
    rows = db.scalars(select(BackupRecord).order_by(BackupRecord.id.desc()).limit(20)).all()
    items = [BackupRow.of(r) for r in rows]
    directory = get_settings().backup_dir
    _, free, measured_at = backup_space(db)
    return BackupRecords(dir=directory, free_bytes=free, free_measured_at=measured_at,
                         latest=items[0] if items else None, items=items)


# ---------------------------------------------------------------- 原件保留期


class RetentionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_days: int
    result_days: int
    outbound_days: int
    audit_days: int
    unfinished_days: int
    temp_idle_hours: int = Field(default=24, ge=1, le=72, strict=True)


@router.get("/settings/retention", response_model=RetentionSettings, dependencies=[Depends(_data)])
def get_retention(db: DbSession = Depends(get_db)) -> RetentionSettings:
    return RetentionSettings(**{name: int(get_setting(db, "retention." + name) or 0)
                                for name in RetentionSettings.model_fields})


@router.put("/settings/retention", response_model=RetentionSettings, dependencies=[Depends(_data)])
def put_retention(
    body: RetentionSettings, request: Request, admin: User = Depends(current_user), db: DbSession = Depends(get_db)
) -> RetentionSettings:
    # 旧客户端不传临时区配置时保留已有值，不能隐式重置管理员设置。
    values = body.model_dump(exclude_unset=True)
    if any(value not in (0, 30, 90, 180, 365) for k, value in values.items() if k != "temp_idle_hours"):
        raise AppError(422, "VALIDATION_ERROR", "请为数据保留期选择 30、90、180、365 天或永久")
    if body.result_days != 0 and (body.original_days == 0 or body.original_days > body.result_days):
        raise AppError(422, "RETENTION_ORDER", "原件与原文的保留期不能长于审核结果")
    changed = []
    for name, value in values.items():
        key = "retention." + name
        if get_setting(db, key) != value:
            set_setting(db, key, value, admin.id)
            changed.append(key)
    pending = bool(get_setting(db, "retention.review_pending"))
    if pending:
        set_setting(db, "retention.review_pending", False, admin.id)
    if changed or pending:
        audit.record(db, "setting_update", user_id=admin.id, target_type="setting", target_id="retention",
                     detail={"keys": changed or ["retention.review_pending"]}, ip=client_ip(request))
    db.commit()
    return get_retention(db)


class RetentionForecast(BaseModel):
    start: date
    counts: list[int]
    total: int


@router.get("/retention/forecast", response_model=RetentionForecast, dependencies=[Depends(_data)])
def retention_forecast(db: DbSession = Depends(get_db)) -> RetentionForecast:
    """未来 30 天（含今天）每天到期的任务件数（V36-F-07，设置 · 数据的保留期限时间轴）。
    只给件数：按与清理作业相同的分层条件，逐任务取最早到期的一层；已过期待清理的算在今天。"""
    from app.backup.retention import LAYERS, _days, _layer_conditions, _pending  # 延迟导入：该模块依赖 worker
    tz, now = _tz(), utcnow()
    today = now.astimezone(tz).date()
    earliest: dict = {}
    for layer in LAYERS[:2] + LAYERS[4:]:  # original、result、unfinished
        days = _days(db, layer)
        if not days:
            continue
        conds = _layer_conditions(layer)
        if layer == "original":
            conds = [*conds, _pending(Task.id)]
        for tid, last in db.execute(select(Task.id, Task.last_activity_at).where(*conds)).all():
            due = (last + timedelta(days=days)).astimezone(tz).date()
            earliest[tid] = min(due, earliest.get(tid, due))
    counts = [0] * 30
    for due in earliest.values():
        offset = max((due - today).days, 0)
        if offset < 30:
            counts[offset] += 1
    return RetentionForecast(start=today, counts=counts, total=sum(counts))


# ---------------------------------------------------------------- 外发记录


class OutboundRow(BaseModel):
    id: int
    correlation_id: str
    created_at: datetime
    user_id: Optional[uuid.UUID]
    user_name: Optional[str]
    task_title: Optional[str]
    purpose: str
    model_name: str
    chars: int
    status: str
    tokens_in: int
    tokens_out: int
    duration_ms: Optional[int] = None
    cost: Optional[str] = None
    error_code: Optional[str] = None


class OutboundDetail(OutboundRow):
    block_reason: Optional[str] = None
    error_summary: Optional[str] = None
    body_status: Literal["encrypted_retained", "cleared", "not_stored"]
    body_notice: Optional[str] = None


class OutboundPage(BaseModel):
    items: list[OutboundRow]
    total: int
    page: int
    page_size: int


def _outbound_fields(call: LlmCall, user_name: Optional[str]) -> dict:
    from app.llm import gateway as llm_gateway

    if call.status == "blocked":
        chars = 0
        err_code = "BLOCKED"
    else:
        chars = call.request_chars if call.request_chars else (len(call.request_text) if call.request_text else 0)
        err_code = llm_gateway.normalize_error_code(call.error_code, call.error_message) if call.status == "error" else None
    return dict(
        id=call.id,
        correlation_id=f"llm-{call.id}",
        created_at=call.created_at,
        user_id=call.user_id,
        user_name=user_name,
        task_title=call.task_title,
        purpose=call.purpose,
        model_name=call.model_name,
        chars=chars,
        status=call.status,
        tokens_in=call.tokens_in,
        tokens_out=call.tokens_out,
        duration_ms=call.duration_ms,
        cost=f"{call.cost:.6f}" if call.cost is not None else None,
        error_code=err_code,
    )


@router.get("/outbound-logs", response_model=OutboundPage, dependencies=[Depends(_audit)])
def list_outbound(
    purpose: Optional[Literal['review', 'chat', 'test', 'assist', 'bid']] = Query(None),
    user_id: Optional[uuid.UUID] = Query(None),
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    status: Optional[Literal["sent", "blocked", "error"]] = Query(None),
    page: int = Query(1, ge=1, le=100000),
    db: DbSession = Depends(get_db),
) -> OutboundPage:
    conds = []
    if purpose is not None:
        conds.append(LlmCall.purpose == purpose)
    if user_id is not None:
        conds.append(LlmCall.user_id == user_id)
    if status is not None:
        conds.append(LlmCall.status == status)
    tz = _tz()
    if date_from is not None:
        conds.append(LlmCall.created_at >= datetime.combine(date_from, time.min, tz))
    if date_to is not None:
        conds.append(LlmCall.created_at < datetime.combine(date_to + timedelta(days=1), time.min, tz))
    total = db.scalar(select(func.count()).select_from(LlmCall).where(*conds)) or 0
    rows = db.execute(
        select(LlmCall, User.display_name)
        .outerjoin(User, User.id == LlmCall.user_id)
        .where(*conds)
        .order_by(LlmCall.created_at.desc(), LlmCall.id.desc())
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    ).all()
    return OutboundPage(items=[OutboundRow(**_outbound_fields(c, name)) for c, name in rows],
                        total=total, page=page, page_size=PAGE_SIZE)


@router.get("/outbound-logs/{log_id}", response_model=OutboundDetail, dependencies=[Depends(_audit)])
def get_outbound(
    log_id: str,
    request: Request,
    admin: User = Depends(current_user),
    db: DbSession = Depends(get_db),
) -> OutboundDetail:
    from app.llm import gateway as llm_gateway

    not_found = NotFoundError("OUTBOUND_LOG_NOT_FOUND", "外发记录不存在")
    if not log_id.isdigit() or int(log_id) > 2**63 - 1:
        raise not_found
    row = db.execute(
        select(LlmCall, User.display_name).outerjoin(User, User.id == LlmCall.user_id)
        .where(LlmCall.id == int(log_id))
    ).first()
    if row is None:
        raise not_found
    call, name = row
    audit.record(
        db,
        "view_outbound_meta",
        user_id=admin.id,
        target_type="llm_call",
        target_id=str(call.id),
        detail={"status": call.status, "purpose": call.purpose, "correlation_id": f"llm-{call.id}"},
        ip=client_ip(request),
    )
    db.commit()

    has_body = any(
        value is not None
        for value in (call.request_text_enc, call.response_text_enc, call.request_text, call.response_text)
    )
    if call.status == "blocked":
        body_status = "not_stored"
        body_notice = "拦截记录不保存外发正文"
    elif call.status == "error":
        body_status = "not_stored"
        body_notice = "失败记录不保存正文与上游原始回显，仅保留规范化错误码与关联号"
    elif call.body_cleared_at is not None or not has_body:
        body_status = "cleared"
        body_notice = "正文已按保留期清除"
    else:
        body_status = "encrypted_retained"
        body_notice = "正文已加密留存，常规审计仅展示元数据；仅任务所有者本人可在保留期内于对应轮次查阅"

    return OutboundDetail(
        **_outbound_fields(call, name),
        block_reason=call.block_reason if call.status == "blocked" else None,
        error_summary=llm_gateway.error_summary_for(call.error_code, call.error_message) if call.status == "error" else None,
        body_status=body_status,
        body_notice=body_notice,
    )


# ---------------------------------------------------------------- 系统状态


class SystemStatus(BaseModel):
    local_models: list[dict] = []
    assistant_sessions: int = 0
    version: str
    queued_jobs: int
    data_free_bytes: Optional[int]
    files_bytes: Optional[int]
    db_bytes: Optional[int]
    backup_dir_bytes: Optional[int]
    latest_backup_bytes: Optional[int]
    backup_free_bytes: Optional[int]
    backup_stats_at: Optional[datetime]
    estimated_days: Optional[int]
    estimate_reason: Optional[str]
    storage_measured_at: datetime


_storage_lock = threading.Lock()
_storage_cache: dict = {}


def _latest_backup(db: DbSession) -> BackupRecord | None:
    return db.scalar(select(BackupRecord).where(BackupRecord.status == "success", BackupRecord.finished_at.is_not(None))
                     .order_by(BackupRecord.finished_at.desc(), BackupRecord.id.desc()).limit(1))


def backup_space(db: DbSession) -> tuple[BackupRecord | None, int | None, datetime | None]:
    """只使用 worker 在最近一次成功备份时记录的容量；旧记录可能没有采样。"""
    record = _latest_backup(db)
    if record is None or record.dir_free_bytes is None:
        return record, None, None
    return record, record.dir_free_bytes, record.finished_at


def _files_bytes(directory: str) -> int | None:
    try:
        # os.walk 默认吞掉根目录权限错误，先验证根目录可读。
        with os.scandir(directory):
            pass
        total = 0
        for root, _, files in os.walk(directory, followlinks=False):
            for name in files:
                path = Path(root) / name
                try:
                    if not path.is_symlink() and path.is_file():
                        total += path.stat().st_size
                except OSError:
                    continue
        return total
    except OSError:
        return None


def _db_bytes(db: DbSession) -> int | None:
    try:
        with db.begin_nested():
            return int(db.scalar(text("SELECT pg_database_size(current_database())")))
    except Exception:  # 只影响测量，不影响其他系统状态
        return None


def _estimate(db: DbSession, now: datetime, free: int | None) -> tuple[int | None, str | None]:
    samples = list(db.scalars(select(BackupRecord).where(
        BackupRecord.status == "success", BackupRecord.db_bytes.is_not(None),
        BackupRecord.finished_at >= now - timedelta(days=30), BackupRecord.finished_at <= now,
    ).order_by(BackupRecord.finished_at, BackupRecord.id)))
    if len(samples) < 2:
        return None, "insufficient_history"
    first, last = samples[0], samples[-1]
    span = (last.finished_at - first.finished_at) // timedelta(seconds=1)
    if span < 7 * 86400:
        return None, "insufficient_history"
    elapsed = (now - first.finished_at) // timedelta(seconds=1)
    db_daily = max(0, last.db_bytes - first.db_bytes) * 86400 // span
    added = db.scalar(select(func.coalesce(func.sum(TaskFile.size_bytes), 0)).where(
        TaskFile.created_at >= first.finished_at, TaskFile.created_at <= now))
    files_daily = int(added) * 86400 // elapsed
    daily = (db_daily + files_daily) * (int(get_setting(db, "backup.keep")) + 1)
    if free is None:
        return None, "unavailable"
    if daily == 0:
        return None, "no_growth"
    return free // daily, None


def _storage_snapshot(db: DbSession) -> dict:
    settings = get_settings()
    # 隔离不同数据库与文件根目录；实际 app 每个进程只持有自己的一个快照。
    key = (db.get_bind(), settings.files_dir)
    with _storage_lock:
        if _storage_cache.get("key") == key and monotime.monotonic() < _storage_cache["until"]:
            return dict(_storage_cache["value"])
        now = utcnow()
        latest, backup_free, _ = backup_space(db)
        measured = latest is not None and any(value is not None for value in
                       (latest.db_bytes, latest.dir_bytes, latest.dir_free_bytes))
        free = _free(settings.files_dir)
        estimated, reason = _estimate(db, now, free)
        value = dict(files_bytes=_files_bytes(settings.files_dir), db_bytes=_db_bytes(db), data_free_bytes=free,
                     backup_dir_bytes=latest.dir_bytes if measured else None,
                     latest_backup_bytes=latest.size_bytes if measured else None,
                     backup_free_bytes=backup_free,
                     backup_stats_at=latest.finished_at if measured else None,
                     estimated_days=estimated, estimate_reason=reason, storage_measured_at=now)
        _storage_cache.update(key=key, until=monotime.monotonic() + 600, value=value)
        return dict(value)


@router.get("/system/status", response_model=SystemStatus, dependencies=[Depends(_data_or_audit)])
def system_status(db: DbSession = Depends(get_db)) -> SystemStatus:
    s = get_settings()
    queued = db.scalar(select(func.count()).select_from(Job).where(Job.status == "queued")) or 0
    sessions = db.scalar(select(func.count()).select_from(Task).where(Task.kind == 'assistant')) or 0
    from app.local_models import inspect_models
    return SystemStatus(local_models=inspect_models(cached=True), version=s.app_version, queued_jobs=int(queued), assistant_sessions=sessions, **_storage_snapshot(db))


# ---------------------------------------------------------------- 只读审计日志


class AuditRow(BaseModel):
    id: int
    created_at: datetime
    user_name: Optional[str]
    action: str
    target_type: Optional[str]
    target_id: Optional[str]
    detail: dict
    ip: Optional[str]


class AuditPage(BaseModel):
    items: list[AuditRow]
    total: int
    page: int
    page_size: int


@router.get("/audit-logs", response_model=AuditPage, dependencies=[Depends(_audit)])
def audit_logs(
    user_id: Optional[uuid.UUID] = Query(None), action: Optional[str] = Query(None, max_length=100),
    date_from: Optional[date] = Query(None, alias="from"), date_to: Optional[date] = Query(None, alias="to"),
    page: int = Query(1, ge=1, le=100000), db: DbSession = Depends(get_db),
) -> AuditPage:
    from app.db.models import AuditLog
    conditions = []
    if user_id is not None:
        conditions.append(AuditLog.user_id == user_id)
    if action:
        conditions.append(AuditLog.action == action)
    if date_from is not None:
        conditions.append(AuditLog.created_at >= datetime.combine(date_from, time.min, _tz()))
    if date_to is not None:
        conditions.append(AuditLog.created_at < datetime.combine(date_to+timedelta(days=1), time.min, _tz()))
    total = db.scalar(select(func.count()).select_from(AuditLog).where(*conditions)) or 0
    rows = db.execute(select(AuditLog, User.display_name).outerjoin(User, User.id == AuditLog.user_id)
                      .where(*conditions).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
                      .offset((page-1)*PAGE_SIZE).limit(PAGE_SIZE)).all()
    return AuditPage(items=[AuditRow(id=log.id, created_at=log.created_at, user_name=name, action=log.action,
                                    target_type=log.target_type, target_id=log.target_id, detail=log.detail,
                                    ip=str(log.ip) if log.ip is not None else None) for log,name in rows],
                     total=total, page=page, page_size=PAGE_SIZE)


# ---------------------------------------------------------------- 桌面持久设备会话有效期（V39-A-01）


class DesktopSessionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int = Field(ge=7, le=90)


@router.get("/settings/desktop-session", response_model=DesktopSessionSettings, dependencies=[Depends(_data)])
def get_desktop_session_settings(db: DbSession = Depends(get_db)) -> DesktopSessionSettings:
    raw = int(get_setting(db, "auth.desktop_session_days") or 30)
    return DesktopSessionSettings(days=max(7, min(90, raw)))


@router.put("/settings/desktop-session", response_model=DesktopSessionSettings, dependencies=[Depends(_data)])
def put_desktop_session_settings(
    body: DesktopSessionSettings,
    request: Request,
    admin: User = Depends(current_user),
    db: DbSession = Depends(get_db),
) -> DesktopSessionSettings:
    key = "auth.desktop_session_days"
    if get_setting(db, key) != body.days:
        set_setting(db, key, body.days, admin.id)
        audit.record(
            db,
            "setting_update",
            user_id=admin.id,
            target_type="setting",
            target_id="desktop_session",
            detail={"keys": [key], "days": body.days},
            ip=client_ip(request),
        )
    db.commit()
    return body
