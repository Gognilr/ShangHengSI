"""V2-C-02 分层保留清理：逐任务加锁，单次最多处理 500 个不同任务。

原件、结果、未完成任务、外发正文、审计依次清理，最后记录汇总审计。
单任务失败只记录标识和异常类名，不输出文件名、路径或内容。
"""
import logging
import os
import re
from pathlib import Path
from datetime import datetime, time as dtime, timedelta

from sqlalchemy import String, and_, cast, delete, exists, or_, select, text, update
from sqlalchemy.orm import Session

from app.admin.settings_store import get_setting
from app.audit import service as audit
from app.backup.service import local_tz
from app.config import get_settings
from app.db import jobs
from app.db.base import utcnow
from app.db.models import (
    AdminAnnouncementImage,
    AssistantMessage,
    AuditLog,
    BidImage,
    BidProject,
    DocNode,
    Job,
    LlmCall,
    ReviewRun,
    Task,
    TaskClauseVector,
    TaskFile,
    UserFeedbackImage,
)
from app.files import image_store
from app.tasks import storage
from app.tasks.service import delete_task
from app.worker import job_handler, register_periodic

logger = logging.getLogger("app.backup")

RUN_AFTER = dtime(3, 30)
ELIGIBLE_STATUS = ("reviewed", "completed_local")
LAYERS = ("original", "result", "outbound", "audit", "unfinished")
TASK_LIMIT = 500


def _days(db: Session, layer: str = "original") -> int:
    try:
        return max(int(get_setting(db, f"retention.{layer}_days") or 0), 0)
    except (TypeError, ValueError):
        return 0


def check_retention(db: Session, now: datetime | None = None) -> bool:
    """到点、保留期已设置且今天尚未入队时入队，返回是否入队。"""
    local = (now or utcnow()).astimezone(local_tz())
    if local.time() < RUN_AFTER or not any(_days(db, layer) for layer in LAYERS):
        return False
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    if db.scalar(select(exists().where(Job.type == "retention", Job.created_at >= day_start))):
        return False
    job = jobs.enqueue(db, "retention", {})
    db.commit()
    logger.info("已加入分层保留期清理 job %s", job.id)
    return True


def _pending(task_id) -> object:
    return exists().where(TaskFile.task_id == task_id, TaskFile.storage_mode == "server", TaskFile.original_deleted_at.is_(None))


def _expired_bid_files(task_id):
    return select(TaskFile.id).where(TaskFile.task_id == task_id, TaskFile.original_deleted_at.is_not(None))


def _bid_original_residue(task_id):
    # 旧版本已标记原件删除但还留有标书文件附属数据，下次原件层清理时一并补齐。
    return _expired_bid_files(task_id).where(or_(
        TaskFile.password_enc.is_not(None), TaskFile.meta_enc.is_not(None),
        exists().where(BidImage.file_id == TaskFile.id),
    )).exists()


def _layer_conditions(layer: str) -> list:
    """V2Q-74：重新审核后未提交（待确认且有旧轮次）归原件层、结果层；未完成层只含从未提交审核的任务。"""
    if layer == "unfinished":
        return [or_(
            and_(Task.kind == "bid", Task.status != "parsing", exists().where(
                BidProject.task_id == Task.id, BidProject.stage.in_(("preparing", "ready")))),
            and_(Task.kind == "review", Task.status.in_(("parse_failed", "awaiting_confirm", "draft")), Task.latest_run_id.is_(None)),
            and_(Task.kind == "assistant", Task.status != "parsing",
                 ~exists().where(AssistantMessage.task_id == Task.id),
                 ~exists().where(TaskFile.task_id == Task.id, TaskFile.confirmed_at.is_not(None)),
                 or_(Task.status != "active", ~exists().where(TaskFile.task_id == Task.id))))]
    return [or_(and_(Task.kind == "bid", exists().where(BidProject.task_id == Task.id, BidProject.stage == "checked")),
                and_(Task.kind == "review", or_(Task.status.in_(ELIGIBLE_STATUS),
                and_(Task.status == "awaiting_confirm", Task.latest_run_id.is_not(None)))),
                and_(Task.kind == "assistant", or_(Task.status == "active", and_(Task.status == 'awaiting_confirm', or_(
                    exists().where(AssistantMessage.task_id == Task.id, AssistantMessage.local_result_enc.is_not(None)),
                    # 发起过审核的会话按原件层、结果层计算（V32-A-02）
                    exists().where(ReviewRun.task_id == Task.id))))))]


def _outbound_has_body():
    return or_(
        LlmCall.request_text.is_not(None),
        LlmCall.response_text.is_not(None),
        LlmCall.request_text_enc.is_not(None),
        LlmCall.response_text_enc.is_not(None),
        LlmCall.restore_enc.is_not(None),
    )


def clear_task_outbound_bodies(db: Session, task_id, now: datetime) -> int:
    """联动清理指定任务的外发请求与响应正文（保留统计元数据）。"""
    db.execute(update(ReviewRun).where(ReviewRun.task_id == task_id).values(local_checks_enc=None))
    result = db.execute(
        update(LlmCall)
        .where(LlmCall.task_id == task_id, _outbound_has_body())
        .values(
            request_text=None,
            response_text=None,
            request_text_enc=None,
            response_text_enc=None,
            restore_enc=None,
            body_cleared_at=now,
        )
    )
    return int(result.rowcount or 0)


def purge_expired_outbound_bodies(db: Session, now: datetime | None = None) -> int:
    """清理已删任务遗留及超过保留期的外发正文（明文与密文一并清除，仅保留统计元数据）。"""
    now = now or utcnow()
    # 1. 任务已被手动删除但 llm_calls 仍关联该 task_id 时，清除其外发正文。
    db.execute(
        update(LlmCall)
        .where(
            LlmCall.task_id.is_not(None),
            ~exists().where(Task.id == LlmCall.task_id),
            _outbound_has_body(),
        )
        .values(
            request_text=None,
            response_text=None,
            request_text_enc=None,
            response_text_enc=None,
            restore_enc=None,
            body_cleared_at=now,
        )
    )
    # 2. 按外发保留期清理到期记录正文。
    outbound_days = _days(db, "outbound")
    if not outbound_days:
        return 0
    result = db.execute(
        update(LlmCall)
        .where(
            LlmCall.created_at < now - timedelta(days=outbound_days),
            _outbound_has_body(),
        )
        .values(
            request_text=None,
            response_text=None,
            request_text_enc=None,
            response_text_enc=None,
            restore_enc=None,
            body_cleared_at=now,
        )
    )
    return int(result.rowcount or 0)


def run_retention(db: Session, now: datetime | None = None) -> dict:
    """执行分层清理，返回各类处理数量。"""
    now = now or utcnow()
    days = {layer: _days(db, layer) for layer in LAYERS}
    counts = dict(tasks=0, files=0, results=0, unfinished=0, outbound=0, audit=0)
    if not any(days.values()):
        return counts
    processed = set()
    for layer in ("original", "result", "unfinished"):
        if not days[layer]:
            continue
        cutoff = now - timedelta(days=days[layer])
        conditions = [*_layer_conditions(layer), Task.last_activity_at < cutoff]
        if layer == "original":
            conditions.append(or_(_pending(Task.id), and_(Task.kind == "bid", _bid_original_residue(Task.id))))
        # 同一任务跨层只占一个名额；每类最多取 500 条候选，剩余留到下次。
        ids = list(db.scalars(select(Task.id).where(*conditions)
                             .order_by(Task.last_activity_at, Task.id).limit(TASK_LIMIT)))
        db.rollback()
        for tid in ids:
            if tid not in processed and len(processed) >= TASK_LIMIT:
                continue
            try:
                task = db.scalar(select(Task).where(Task.id == tid, *conditions)
                                 .with_for_update(skip_locked=True).execution_options(populate_existing=True))
                if task is None:
                    db.rollback()
                    continue
                processed.add(tid)
                if layer == "original":
                    # 在任务锁内检查队列，避免后台 OCR 或模型作业在清理后写回原件派生数据。
                    if task.kind == "bid" and db.scalar(select(exists().where(
                        Job.type == "bid", Job.payload["task_id"].astext == str(tid),
                        Job.status.in_(("queued", "running")),
                    ))):
                        db.rollback()
                        continue
                    files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == tid, TaskFile.storage_mode == "server",
                                                                  TaskFile.original_deleted_at.is_(None))))
                    for file in files:
                        storage.delete_original(file.storage_key)
                        storage.delete_pending_audio(file.id)
                        if file.media_storage_key:
                            storage.delete_original(file.media_storage_key)
                        if file.converted_storage_key:
                            storage.delete_original(file.converted_storage_key)
                        file.original_deleted_at = now
                        file.speakers_enc = None
                    if task.kind == "bid":
                        expired = _expired_bid_files(tid)
                        db.execute(delete(BidImage).where(BidImage.file_id.in_(expired)))
                        db.execute(update(TaskFile).where(TaskFile.id.in_(expired))
                                   .values(password_enc=None, meta_enc=None))
                    db.execute(update(DocNode).where(DocNode.task_id == tid, DocNode.file_id.in_([f.id for f in files]))
                               .values(text_enc=None, formula_enc=None, text_before_enc=None, ocr_original_enc=None))
                    db.execute(delete(TaskClauseVector).where(TaskClauseVector.task_id == tid))
                    task.user_note_enc = None
                    task.participants_enc = None
                    if task.status == "awaiting_confirm":
                        # 原件已删，不能再提交；回到重新审核前的已审核状态，旧结果照常可看。
                        task.status = "active" if task.kind == 'assistant' else "reviewed"
                    # 原件过期清理时联动清除该任务的外发正文（PRD-A03 / Q04）。
                    clear_task_outbound_bodies(db, tid, now)
                    db.commit()
                    counts["tasks"] += 1
                    counts["files"] += len(files)
                else:
                    # 与用户删除共用原件、子表、排队任务和外发文件名清理，系统无操作人。
                    delete_task(db, task, None, None)
                    clear_task_outbound_bodies(db, tid, now)
                    db.commit()
                    counts["results" if layer == "result" else "unfinished"] += 1
            except Exception as exc:
                db.rollback()
                logger.error("保留期清理失败 task=%s layer=%s 错误=%s", tid, layer, type(exc).__name__)
    counts["outbound"] = purge_expired_outbound_bodies(db, now=now)
    if days["audit"]:
        result = db.execute(delete(AuditLog).where(AuditLog.created_at < now - timedelta(days=days["audit"])))
        counts["audit"] = result.rowcount
    audit.record(db, "retention_run", target_type=None, detail=counts)
    db.commit()
    logger.info("分层保留期清理完成 数量=%s", counts)
    return counts


def _inflight_file():
    """涵盖任务、文件列表和只给出 run_id 的审核作业；只比较文本，不转换不可信 JSON 为 UUID。"""
    tid, fid = cast(TaskFile.task_id, String), cast(TaskFile.id, String)
    runs = select(cast(ReviewRun.id, String)).where(ReviewRun.task_id == TaskFile.task_id).correlate(TaskFile)
    return select(Job.id).where(Job.status.in_(("queued", "running")), or_(
        Job.payload["task_id"].astext == tid, Job.payload["session_id"].astext == tid,
        Job.payload["file_id"].astext == fid, Job.payload["file_ids"].bool_op("?")(fid),
        Job.payload["run_id"].astext.in_(runs),
    )).correlate(TaskFile).exists()


def expired_temp_conditions(now: datetime) -> tuple:
    """定时淘汰和运维预估共用同一可清理口径；调用方修改前须锁定任务和文件并复核。"""
    return (TaskFile.storage_mode == "local", TaskFile.temp_deleted_at.is_(None),
            TaskFile.temp_expires_at <= now, Task.status.notin_(("parsing", "reviewing")), ~_inflight_file())


def cleanup_expired_temp(db: Session, now: datetime | None = None, *, limit=500) -> int:
    """只淘汰过期的本地保留缓存。文件锁串行业务使用/重传，任务锁串行提交新作业。"""
    now = now or utcnow()
    if not 1 <= limit <= 500:
        raise ValueError("清理批次须为 1–500")
    stale = expired_temp_conditions(now)
    stmt = (select(TaskFile).join(Task, Task.id == TaskFile.task_id).where(*stale)
            .order_by(TaskFile.temp_expires_at, TaskFile.id).limit(limit)
            .with_for_update(of=(Task, TaskFile), skip_locked=True).execution_options(populate_existing=True))
    files = db.scalars(stmt).all()
    # 锁内以新 SQL 快照复查，绝不把节点、结果或长期删除标记当作临时文件处理。
    ids = [f.id for f in files]
    eligible = set(db.scalars(select(TaskFile.id).join(Task, Task.id == TaskFile.task_id)
                              .where(TaskFile.id.in_(ids), *stale))) if ids else set()
    old_keys = set()
    for f in files:
        if f.id in eligible:
            f.temp_deleted_at = now
            old_keys.update(k for k in (f.storage_key, f.converted_storage_key) if k)
    # 先提交不可用状态，再仅删除捕获的 UUID；并发重新提供必须分配全新 UUID。
    db.commit()
    for key in old_keys:
        storage.delete_original(key, storage_mode="local")
    return len(eligible)


def sweep_old_temp_orphans(db: Session, now: datetime | None = None, *, limit=500) -> int:
    """处理崩溃残留。只扫独立临时卷中超过最长空闲期限的 UUID 文件/未发布写入。"""
    root = Path(get_settings().temp_files_dir)
    permanent = Path(get_settings().files_dir)
    if not root.exists():
        return 0
    if (root.is_symlink() or not root.is_dir() or root.resolve().is_relative_to(permanent.resolve())
            or permanent.resolve().is_relative_to(root.resolve()) or permanent.exists() and root.samefile(permanent)):
        raise ValueError("临时卷必须独立于长期原件卷")
    if not 1 <= limit <= 500:
        raise ValueError("清理批次须为 1–500")
    # 所有临时原件/转换件写入者在发布事务内持同键共享锁；GC 取不到独占锁就退出。
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908, 3902)")):
        db.rollback()
        return 0
    try:
        refs = set()
        for row in db.execute(select(TaskFile.storage_key, TaskFile.converted_storage_key)
                              .where(TaskFile.storage_mode == "local", TaskFile.temp_deleted_at.is_(None))):
            refs.update(k for k in row if k)
        cutoff = ((now or utcnow()) - timedelta(hours=72)).timestamp()
        removed = 0
        with os.scandir(root) as entries:
            for e in entries:
                if (not re.fullmatch(r"(?:\.rotate-)?[0-9a-f]{32}(?:\.tmp)?", e.name) or e.name in refs
                        or not e.is_file(follow_symlinks=False)):
                    continue
                try:
                    if e.stat(follow_symlinks=False).st_mtime >= cutoff:
                        continue
                    Path(e.path).unlink()
                    removed += 1
                except FileNotFoundError:
                    continue
                if removed >= limit:
                    break
        return removed
    finally:
        db.rollback()  # 本函数不写库；释放独占发布锁。


def cleanup_expired_ops_images(db: Session, now: datetime | None = None, *, limit: int = TASK_LIMIT) -> int:
    """清理过期的运维图片（通知附图等，默认 180 天），保留文字记录。

    不依赖 5 个业务保留期层配置，即使全设为永久也会独立执行。
    每次最多清理 limit 条（默认 500），先安全删除磁盘文件，再删除数据库行。
    """
    now = now or utcnow()
    if not 1 <= limit <= TASK_LIMIT:
        raise ValueError("清理批次须为 1–500")
    remaining = limit
    removed = 0
    # 后续任务（如 V3261213-03 UserFeedbackImage）只需在此列表追加对应模型即可复用。
    for model in (AdminAnnouncementImage, UserFeedbackImage):
        if remaining <= 0:
            break
        rows = list(
            db.scalars(
                select(model)
                .where(model.expires_at <= now)
                .order_by(model.expires_at, model.id)
                .limit(remaining)
                .with_for_update(skip_locked=True)
            )
        )
        if not rows:
            continue
        ids = []
        for row in rows:
            try:
                image_store.delete_image(row.storage_path)
            except Exception as exc:
                logger.error("过期运维图片磁盘删除失败 id=%s 错误=%s", row.id, type(exc).__name__)
                continue
            ids.append(row.id)
        if ids:
            db.execute(delete(model).where(model.id.in_(ids)))
            removed += len(ids)
            remaining -= len(ids)
    db.commit()
    if removed:
        logger.info("已清理过期运维图片 %s 张", removed)
    return removed


def _cleanup_ops_images_periodic(db: Session) -> None:
    cleanup_expired_ops_images(db)


@job_handler("retention")
def handle_retention(db: Session, payload: dict) -> None:
    run_retention(db)


register_periodic("retention_schedule", check_retention, 60)
register_periodic("ops_image_retention", _cleanup_ops_images_periodic, 3600)
