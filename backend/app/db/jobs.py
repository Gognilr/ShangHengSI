"""后台任务队列（SPEC 7.5、18.19，设计 docs/design/M2.md 第二节）。

基于 jobs 表，取任务用 FOR UPDATE SKIP LOCKED，多个 worker 线程/进程不会取到同一条。
本模块的函数不记录 payload 内容；last_error 只写异常类名或错误码，不写消息内容。
"""
import os
import platform
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import AssistantMessage, BackupRecord, BidProject, Finding, Job, ReviewRun, Task, TaskFile

# 心跳超过此时间未更新的 running 任务视为 worker 异常退出（SPEC 7.5）
STALE_AFTER = timedelta(minutes=15)

# job 在处理函数之外最终失败时写给用户的文字；处理函数内部失败也用同样的文字
PARSE_INTERNAL_MSG = "解析时发生内部错误，请重新上传；仍然失败请联系管理员"
REVIEW_INTERNAL_MSG = "审核时发生内部错误，请重新审核；仍然失败请联系管理员"
BACKUP_INTERRUPTED_MSG = "备份中断"
REVIEW_RECOVERY_MSG = "审核执行中断，未自动重发。请核对已发送的分组、模型账单和结果后再决定是否重新审核。"


def make_worker_id(index: int) -> str:
    """worker 实例标识，写入 jobs.locked_by（varchar(64)）。"""
    return f"{platform.node()[:30]}-{os.getpid()}-{index}"[:64]


def enqueue(db: Session, type: str, payload: dict, *, run_after: datetime | None = None) -> Job:
    """加入队列。只 add 并 flush（拿到 id），不提交，由调用方与业务数据在同一事务中提交。"""
    job = Job(type=type, payload=payload)
    if run_after is not None:
        job.run_after = run_after
    db.add(job)
    db.flush()
    # 通知随业务事务提交；回滚时不会唤醒 worker，也不发送任务内容。
    db.execute(text("SELECT pg_notify('jobs_ready', '')"))
    return job


def claim(db: Session, worker_id: str, types: tuple[str, ...], *, bid_ocr: bool | None = None) -> Job | None:
    """按类型取一条到期的 queued 任务：置 running、更新锁与心跳，并提交。"""
    # 独立查新线程只认已有 OA 任务的 archive 模式，不引入新的数据库任务类型。
    archive_lane = types == ("invoice_oa_archive",)
    if archive_lane:
        types = ("invoice_oa_sync",)
    queued = select(Job).where(Job.status == "queued", Job.run_after <= func.now(), Job.type.in_(types))
    if types == ("invoice_oa_sync",):
        discovery = Job.payload["mode"].astext == "archive"
        queued = queued.where(discovery if archive_lane else discovery.is_not(True))
    if bid_ocr is not None:
        is_ocr = (Job.type == "bid") & (Job.payload["stage"].astext == "ocr")
        queued = queued.where(is_ocr if bid_ocr else is_ocr.is_not(True))
    job = db.execute(
        queued
        .order_by(Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if job is None:
        db.rollback()
        return None
    job.status = "running"
    job.attempts += 1
    job.locked_by = worker_id
    job.heartbeat_at = func.now()
    db.commit()
    db.refresh(job)
    return job


def _claimed(job_id, lease):
    conditions = [Job.id == job_id]
    if lease is not None:
        owner, attempt = lease
        conditions.extend((Job.status == "running", Job.locked_by == owner, Job.attempts == attempt))
    return conditions


def heartbeat(db: Session, job_id: int, *, lease=None) -> None:
    db.execute(update(Job).where(*_claimed(job_id, lease), Job.status == "running").values(heartbeat_at=func.now()))
    db.commit()


def complete(db: Session, job_id: int, *, lease=None) -> None:
    db.execute(update(Job).where(*_claimed(job_id, lease)).values(status="done", finished_at=func.now()))
    db.commit()


def fail(db: Session, job_id: int, error_code: str, *, lease=None) -> None:
    """置 failed，并按 finalize_failed 收尾业务状态。error_code 只能是异常类名或错误码，不得带消息内容。"""
    job = db.execute(
        update(Job).where(*_claimed(job_id, lease))
        .values(status="failed", last_error=error_code, finished_at=func.now())
        .returning(Job.type, Job.payload)
    ).one_or_none()
    if job is not None:
        finalize_failed(db, job.type, job.payload)
    db.commit()


def _uuid(payload: object, key: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(payload[key]))  # type: ignore[index]
    except (KeyError, TypeError, ValueError):
        return None


def finalize_failed(db: Session, job_type: str, payload: object) -> None:
    """job 最终置 failed 后收尾业务状态，不提交（open_questions Q-53）。

    处理函数之外的失败（未注册处理函数、心跳超时用完次数）不会经过处理函数的失败分支，
    任务会一直停在“解析中”“审核中”。这里按状态守卫收尾，结果与处理函数内部失败一致；
    处理函数已经收尾过的（状态已不是进行中）不再改动。
    """
    if job_type == "parse":
        task_id = _uuid(payload, "task_id")
        task = db.get(Task, task_id, with_for_update=True) if task_id else None
        if task is not None and task.status == "parsing":
            task.status = "parse_failed"
            task.error_message = PARSE_INTERNAL_MSG
        elif task is not None and task.kind == 'review' and task.status in ('draft', 'awaiting_confirm') and task.latest_run_id is None:
            selected = {str(fid) for fid in payload.get('file_ids', [])}
            for file in db.scalars(select(TaskFile).where(TaskFile.task_id == task.id, TaskFile.parser_version.is_(None))):
                if str(file.id) in selected:
                    file.parse_error = file.parse_error or PARSE_INTERNAL_MSG
    elif job_type == 'transcribe':
        task_id, file_id = _uuid(payload, 'task_id'), _uuid(payload, 'file_id')
        task = db.get(Task, task_id, with_for_update=True) if task_id else None
        file = db.get(TaskFile, file_id) if file_id else None
        if (task is not None and file is not None and file.task_id == task.id and not file.parser_version
                and (file.media or {}).get('stage') != 'failed'):
            file.media = {**(file.media or {}), 'stage': 'failed', 'error': 'transcribe_failed'}
            file.parse_error = file.parse_error or '录音转写失败，可稍后重试'
            task.status, task.error_message = 'parse_failed', file.parse_error
    elif job_type == "review":
        run_id = _uuid(payload, "run_id")
        run = db.get(ReviewRun, run_id, with_for_update=True) if run_id else None
        if run is not None and run.status in ("queued", "running"):
            # 轮次行锁与状态更新同事务，阻止并发流式回调在失败后再写入临时问题。
            db.execute(delete(Finding).where(Finding.run_id == run.id, Finding.seq < 0))
            run.status, run.error_message, run.finished_at = "failed", REVIEW_INTERNAL_MSG, utcnow()
            task = db.get(Task, run.task_id, with_for_update=True)
            if task is not None and task.status == "reviewing":
                task.status = "reviewed"
                task.last_activity_at = utcnow()
    elif job_type == "bid":
        task_id = _uuid(payload, "task_id")
        project = db.get(BidProject, task_id, populate_existing=True, with_for_update=True) if task_id else None
        if project is None:
            return
        stage = payload.get("stage")
        if stage == "check" and project.stage == "checking" and project.check_state == "running":
            project.stage, project.check_state, project.check_error = "ready", "failed", "本地检查中断，请重新开始初审"
        elif (stage, project.extract_state) in (("redact", "redacting"), ("extract", "extracting")):
            project.extract_state, project.extract_error = "failed", "模型补充中断，请重新开始"
        elif stage == "snippets" and project.model_state == "preparing":
            project.model_state, project.model_error, project.model_enc = "failed", "片段准备中断，请重新准备", None
        elif stage == "model" and project.model_state == "running":
            project.model_state, project.model_error = "failed", "模型核对中断，可确认后继续"
    elif job_type == "backup":
        # 同一时间只有一个备份（advisory lock），job 最终失败时仍为 running 的记录就是它留下的（M7 设计 3.4）
        db.execute(update(BackupRecord).where(BackupRecord.status == "running")
                   .values(status="failed", error_message=BACKUP_INTERRUPTED_MSG, finished_at=utcnow()))
    elif job_type in ("assist", "translate"):
        try:
            mid = int(payload["message_id"])
        except (KeyError, TypeError, ValueError):
            return
        message = db.get(AssistantMessage, mid, with_for_update=True)
        if message is not None and message.role == "assistant" and message.task_id == _uuid(payload, "task_id") and message.status in ("queued", "streaming"):
            message.status, message.error_code = "failed", "ASSIST_INTERRUPTED"


def requeue_stale(db: Session, *, stale_after: timedelta = STALE_AFTER) -> int:
    """心跳超时的 running 任务：未用完次数的置回 queued，否则置 failed。返回处理的条数。"""
    cutoff = func.now() - stale_after
    stamp = func.coalesce(Job.heartbeat_at, Job.created_at)
    # 启动时其他任务可以立即恢复，不允许用 0 秒超时抢占另一个还在发送的审核 worker。
    review_cutoff = func.now() - max(stale_after, STALE_AFTER)
    stale = (
        db.execute(
            select(Job)
            .where(Job.status == "running", stamp < cutoff, (Job.type != "review") | (stamp < review_cutoff))
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )
    for job in stale:
        job.locked_by = None
        rid = _uuid(job.payload, "run_id") if job.type == "review" else None
        if rid is not None:
            # 与网关准入同序锁任务和轮次。当前证据不支持按分组重放；不凭计数猜哪组未发。
            tid = db.scalar(select(ReviewRun.task_id).where(ReviewRun.id == rid))
            task = db.get(Task, tid, with_for_update=True) if tid else None
            run = db.get(ReviewRun, rid, with_for_update=True, populate_existing=True) if task else None
            if run is not None and run.status == "running":
                db.execute(delete(Finding).where(Finding.run_id == rid, Finding.seq < 0))
                run.status, run.error_message, run.finished_at = "failed", REVIEW_RECOVERY_MSG, utcnow()
                job.status, job.last_error, job.finished_at = "failed", "HEARTBEAT_TIMEOUT", func.now()
                if task.status == "reviewing" and task.latest_run_id in (None, rid):
                    task.status, task.last_activity_at = "reviewed", utcnow()
                continue
        if job.attempts < job.max_attempts:
            job.status = "queued"
        else:
            job.status = "failed"
            job.last_error = "HEARTBEAT_TIMEOUT"
            job.finished_at = func.now()
            finalize_failed(db, job.type, job.payload)
    db.commit()
    return len(stale)


def queue_position(db: Session, job_id: int) -> int | None:
    """同类型、queued、id 更小的数量 + 1；任务不在排队时返回 None。"""
    job = db.get(Job, job_id)
    if job is None or job.status != "queued":
        return None
    ahead = db.execute(
        select(func.count()).select_from(Job).where(Job.type == job.type, Job.status == "queued", Job.id < job.id)
    ).scalar_one()
    return ahead + 1
