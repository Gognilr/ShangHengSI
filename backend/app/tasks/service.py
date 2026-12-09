"""任务业务逻辑：上传检查、新建、列表、详情、删除（SPEC 6.2、6.4、7.1、17.6、17.8）。

日志与审计只写数量、策略等非敏感信息，不写文件名和内容。
"""
import re
import hashlib
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import BinaryIO
from zoneinfo import ZoneInfo

from sqlalchemy import delete, distinct, exists, func, select, update
from sqlalchemy.orm import Session as DbSession

from app.audit import service as audit
from app.admin.settings_store import get_setting
from app.config import get_settings
from app.db import jobs
from app.db.base import utcnow
from app.db.models import AssistantMessage, DocNode, Job, LlmCall, RedactionExclusion, RedactionItem, RedactionSuspect, ReviewRun, Task, TaskFile, User
from app.redaction import engine, stats
from app.security import crypto
from app.security.errors import AppError, NotFoundError
from app.tasks import filecheck, storage
from app.tasks.schemas import (
    LatestRun,
    OcrCorrection,
    PreviewNode,
    PreviewNodes,
    TaskDetail,
    TaskFileOut,
    TaskListItem,
    TaskPage,
    TaskPatch,
    TaskReparsed,
)

MAX_FILES = 10
PAGE_SIZE = 20
_WORD_EXTS = ("docx", "doc", "wps", "rtf")
_GRID_EXTS = (*_WORD_EXTS, "pdf", "jpg", "png")
_OLD_DOCX_GRID = "旧版解析，合并关系未知"
_REPARSE_ORIGINAL_DELETED = "原件已按保留期限删除，无法重新解析"


def task_busy(db, task_id) -> bool:
    return bool(db.scalar(select(exists().where(Job.type == 'parse', Job.payload['task_id'].astext == str(task_id),
                                               Job.status.in_(['queued', 'running'])))))


def check_material(task: Task, expected: int | None) -> None:
    """预览后材料又变化时拒绝发送；旧客户端不传 expected 时不校验（V32-A-01）。"""
    if expected is not None and task.material_version != expected:
        raise AppError(409, 'MATERIAL_CHANGED', '材料已变化，请重新预览后再发送')


def check_review_preview(db, task: Task, expected: int | None) -> None:
    check_material(task, expected)
    if expected is None and db.scalar(select(exists().where(
        DocNode.task_id == task.id, DocNode.ocr_original_enc.is_not(None),
    ))):
        raise AppError(409, "MATERIAL_CHANGED", "识别稿已校订，请重新核对待发预览")


def lock_files(db, task: Task, *, main_change: bool = True) -> Task:
    locked = db.scalar(select(Task).where(Task.id == task.id).with_for_update().execution_options(populate_existing=True))
    if locked is None:
        raise NotFoundError('TASK_NOT_FOUND', '任务不存在')
    if locked.status not in ('draft', 'awaiting_confirm') or main_change and locked.latest_run_id is not None:
        raise AppError(409, 'TASK_STATE_CONFLICT', '当前任务状态不允许修改文件')
    return locked


def add_files(db, task, uploads) -> TaskDetail:
    task = lock_files(db, task)
    old = list(db.scalars(select(TaskFile).where(TaskFile.task_id == task.id)))
    if len(old) + len(uploads) > MAX_FILES:
        raise AppError(422, 'TOO_MANY_FILES', '每个任务最多 10 个文件')
    hashes = {f.sha256 for f in old}
    saved, added = [], []
    try:
        # 序号取高水位，删除文件后再上传也不复用（V32-A-01）
        seq = max(task.last_file_seq or 0, max((f.seq for f in old), default=0))
        for up in uploads:
            up.file.seek(0)
            data = up.file.read()
            digest = hashlib.sha256(data).hexdigest()
            if digest in hashes:
                raise AppError(422, 'DUPLICATE_IN_TASK', '该文件已在本任务中')
            hashes.add(digest)
            key, digest = storage.save_original(data)
            saved.append(key)
            seq += 1
            row = TaskFile(task_id=task.id, seq=seq, is_main=False, original_name=up.name,
                           ext=up.ext, size_bytes=len(data), sha256=digest, storage_key=key)
            db.add(row)
            added.append(row)
        task.last_file_seq = seq
        db.flush()
        jobs.enqueue(db, 'parse', {'task_id': str(task.id), 'file_ids': [str(f.id) for f in added]})
        task.last_activity_at = utcnow()
        stats.operation(task)
        result = task_detail(db, task)
        db.commit()
        return result
    except BaseException:
        db.rollback()
        for key in saved:
            storage.delete_original(key)
        raise


def delete_file(db, task, file, user, ip) -> TaskDetail:
    from app.db.models import NerNodeResult, RedactionExclusion, TaskClauseVector
    task = lock_files(db, task)
    files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == task.id).order_by(TaskFile.seq)))
    target = next((f for f in files if f.id == file.id), None)
    if target is None:
        raise NotFoundError('FILE_NOT_FOUND', '文件不存在')
    if len(files) == 1:
        raise AppError(409, 'LAST_FILE', '请删除任务，不能删除最后一个文件')
    prefix = f'F{target.seq}-'
    for model in (RedactionItem, RedactionSuspect, RedactionExclusion, NerNodeResult):
        db.execute(delete(model).where(model.task_id == task.id, model.loc.startswith(prefix)))
    db.execute(delete(TaskClauseVector).where(TaskClauseVector.task_id == task.id, TaskClauseVector.file_seq == target.seq))
    storage.delete_original(target.storage_key)
    if target.converted_storage_key:
        storage.delete_original(target.converted_storage_key)
    if target.is_main:
        main = next(f for f in files if f.id != target.id)
        main.is_main = True
        task.title = main.original_name
    db.delete(target)
    db.flush()
    # 在删除接口内即清除仅属于该文件的映射；后台 job 再做全部校验与向量。
    existing = engine._existing_parties(db, task)
    engine._run(db, task, engine._current_overrides(existing) if any(p.confirmed for p in existing.values()) else None, existing)
    jobs.enqueue(db, 'parse', {'task_id': str(task.id), 'file_ids': []})
    task.last_activity_at = utcnow()
    stats.operation(task)
    audit.record(db, 'task_file_delete', user_id=user.id, target_type='task', target_id=str(task.id), detail={'files': 1}, ip=ip)
    result = task_detail(db, task)
    db.commit()
    return result


def proceed(db, task, body) -> TaskDetail:
    from app.db.models import NerNodeResult, Party, RedactionExclusion, RedactionMap
    from app.tasks.pipeline import recompute_task
    task = lock_files(db, task)
    if task.status != 'draft':
        raise AppError(409, 'TASK_STATE_CONFLICT', '当前任务状态不能进入确认')
    files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == task.id)))
    done = [f for f in files if f.parser_version and not f.parse_error]
    if not done or body.policy == 'local_only' and (len(done) != len(files) or task_busy(db, task.id)):
        raise AppError(409, 'FILES_NOT_READY', '文件尚未全部解析完成' if body.policy == 'local_only' else '至少需要一份文件解析完成')
    task.stance, task.source, task.policy = body.stance, body.source, body.policy
    set_user_note(db, task, body.user_note)
    if body.policy == 'local_only':
        for model in (Party, RedactionItem, RedactionMap, RedactionSuspect, RedactionExclusion, NerNodeResult):
            db.execute(delete(model).where(model.task_id == task.id))
        db.execute(update(DocNode).where(DocNode.task_id == task.id).values(redacted_text=None))
        task.user_note_redacted = None
        task.status, task.last_completed_at = 'completed_local', utcnow()
    else:
        recompute_task(db, task)
        stats.enter(task)
    owner = db.get(User, task.owner_id)
    owner.last_stance, owner.last_source = body.stance, body.source
    task.last_activity_at = utcnow()
    result = task_detail(db, task)
    db.commit()
    return result


def set_user_note(db, task, value) -> None:
    """补充说明改变时不继承旧位置上的词条、保留与撤销决定。"""
    from app.db.models import RedactionExclusion
    note = (value or '').strip() or None
    previous = crypto.decrypt_text(task.user_note_enc) if task.user_note_enc is not None else None
    if note != previous:
        db.execute(delete(RedactionItem).where(RedactionItem.task_id == task.id, RedactionItem.loc == 'NOTE', RedactionItem.detected_by == 'user'))
        db.execute(delete(RedactionSuspect).where(RedactionSuspect.task_id == task.id, RedactionSuspect.loc == 'NOTE'))
        db.execute(delete(RedactionExclusion).where(RedactionExclusion.task_id == task.id, RedactionExclusion.loc == 'NOTE'))
        task.user_note_enc = crypto.encrypt_text(note) if note else None
        task.user_note_redacted = None
MAX_ARCHIVE_BYTES = filecheck.MAX_ARCHIVE_BYTES  # DOCX、XLSX 解压后总大小上限（17.6）
MAX_ARCHIVE_ENTRIES = filecheck.MAX_ARCHIVE_ENTRIES
MAX_NAME_LENGTH = 255

# 扩展名 → 存储用扩展名（jpeg 存为 jpg）
EXT_MAP = {
    "docx": "docx", "pdf": "pdf", "xlsx": "xlsx", "jpg": "jpg", "jpeg": "jpg", "png": "png",
    # 旧格式（SPEC 8.8）：存真实扩展名，解析时由 converter 转为 DOCX / XLSX
    "doc": "doc", "wps": "wps", "rtf": "rtf", "xls": "xls", "et": "et",
}
SUPPORTED_TEXT = "docx、doc、wps、rtf、pdf、xlsx、xls、et、jpg、png"
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class CheckedUpload:
    name: str  # 已清理的原文件名（只取最后一段，不超过 255 字符）
    ext: str  # 存储用扩展名
    size: int
    file: BinaryIO


_bad = filecheck.bad


def clean_filename(raw: str | None) -> str:
    """只取最后一段（去掉路径），去掉控制字符，截断到 255 字符（截断时保留扩展名）。"""
    name = _CONTROL_CHARS.sub("", (raw or "").replace("\\", "/").rsplit("/", 1)[-1]).strip()
    if len(name) <= MAX_NAME_LENGTH:
        return name
    stem, dot, ext = name.rpartition(".")
    if dot and 0 < len(ext) <= 10:
        return stem[: MAX_NAME_LENGTH - len(ext) - 1] + "." + ext
    return name[:MAX_NAME_LENGTH]


def _inspect_zip(f: BinaryIO, ext: str, name: str) -> None:
    # 上限取本模块的常量（测试中可单独调小）
    filecheck.check_ooxml(f, ext, name, max_entries=MAX_ARCHIVE_ENTRIES, max_bytes=MAX_ARCHIVE_BYTES)


def inspect_upload(raw_name: str | None, f: BinaryIO, max_bytes: int) -> CheckedUpload:
    """对单个文件做 17.6 的全部检查（顺序同设计文档第三节的表），不通过时抛出 422。"""
    name = clean_filename(raw_name)
    f.seek(0, 2)
    size = f.tell()
    f.seek(0)
    if size > max_bytes:
        raise _bad("FILE_TOO_LARGE", f"文件超过大小限制：{name}")
    ext_raw = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    ext = EXT_MAP.get(ext_raw)
    if ext is None:
        raise _bad("UNSUPPORTED_FILE_TYPE", f"不支持的文件格式：{name}（支持 {SUPPORTED_TEXT}）")
    head = f.read(8)
    f.seek(0)
    if ext == "pdf":
        ok = head.startswith(b"%PDF-")
    elif ext == "jpg":
        ok = head.startswith(b"\xff\xd8\xff")
    elif ext == "png":
        ok = head.startswith(b"\x89PNG")
    elif ext in ("doc", "wps", "xls", "et"):
        ok = True
        filecheck.check_ole(f, ext, name)
        f.seek(0)
    elif ext == "rtf":
        ok = True
        filecheck.check_rtf(f, name)
        f.seek(0)
    else:
        ok = True
        # 加了打开密码的 DOCX / XLSX 实际是 OLE 文件，提示取消密码，而不是“内容不符”（Q-146）
        if filecheck.is_encrypted_ooxml(f):
            raise _bad("FILE_ENCRYPTED", f"文件已加密，请取消密码后重新上传：{name}")
        _inspect_zip(f, ext, name)
        f.seek(0)
    if not ok:
        raise _bad("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")
    return CheckedUpload(name=name, ext=ext, size=size, file=f)


def check_uploads(
    raw_files: list[tuple[str | None, BinaryIO]], main_index: int, max_bytes: int
) -> list[CheckedUpload]:
    """检查数量、主文件序号和每个文件。"""
    if not raw_files:
        raise _bad("NO_FILES", "请至少选择一个文件")
    if len(raw_files) > MAX_FILES:
        raise _bad("TOO_MANY_FILES", f"每个任务最多上传 {MAX_FILES} 个文件")
    if not 0 <= main_index < len(raw_files):
        raise _bad("VALIDATION_ERROR", "主文件序号不正确")
    return [inspect_upload(name, f, max_bytes) for name, f in raw_files]


def duplicate_task(db: DbSession, user: User, upload: CheckedUpload) -> Task | None:
    """仅比较本人主文件；检查后复位文件指针，不写原件、任务或审计。"""
    digest = hashlib.sha256()
    upload.file.seek(0)
    try:
        while chunk := upload.file.read(1024 * 1024):
            digest.update(chunk)
    finally:
        upload.file.seek(0)
    return db.scalar(select(Task).join(TaskFile, TaskFile.task_id == Task.id).where(
        Task.owner_id == user.id, Task.kind == "review", TaskFile.is_main.is_(True), TaskFile.sha256 == digest.hexdigest(),
    ).order_by(Task.created_at.desc(), Task.id.desc()).limit(1))


def create_task(
    db: DbSession,
    user: User,
    uploads: list[CheckedUpload],
    *,
    main_index: int,
    stance: str,
    source: str,
    policy: str,
    user_note: str | None,
    ip: str | None,
    draft: bool = False,
) -> Task:
    """加密保存原件，建任务（parsing）和文件记录，入队 parse，记住本次立场与来源。"""
    saved: list[str] = []
    try:
        rows = []
        for seq, up in enumerate(uploads, start=1):
            data = up.file.read()  # 一次只在内存中保留一个文件
            key, sha = storage.save_original(data)
            saved.append(key)
            rows.append(
                TaskFile(
                    seq=seq,
                    is_main=(seq - 1 == main_index),
                    original_name=up.name,
                    ext=up.ext,
                    size_bytes=len(data),
                    sha256=sha,
                    storage_key=key,
                )
            )
        task = Task(
            owner_id=user.id,
            title=uploads[main_index].name,
            stance=stance,
            source=source,
            policy=policy,
            user_note_enc=crypto.encrypt_text(user_note) if user_note else None,
            status="draft" if draft else "parsing",
            last_activity_at=utcnow(),
        )
        db.add(task)
        db.flush()
        for r in rows:
            r.task_id = task.id
        db.add_all(rows)
        owner = db.merge(user)  # 保证 user 属于当前会话
        owner.last_stance = stance
        owner.last_source = source
        db.flush()
        jobs.enqueue(db, "parse", {'task_id': str(task.id), **({'file_ids': [str(r.id) for r in rows]} if draft else {})})
        audit.record(
            db,
            "task_create",
            user_id=user.id,
            target_type="task",
            target_id=str(task.id),
            detail={"files": len(rows), "policy": policy},
            ip=ip,
        )
        db.commit()
        return task
    except BaseException:
        db.rollback()
        for key in saved:
            storage.delete_original(key)
        raise


def reparse_docx_task(db: DbSession, task: Task, ip: str | None) -> TaskReparsed:
    """从保留的原件另建材料版本，旧节点、轮次及确认记录仍由原任务读取。"""
    task = db.scalar(select(Task).where(Task.id == task.id).with_for_update().execution_options(populate_existing=True))
    if task is None:
        raise NotFoundError("TASK_NOT_FOUND", "任务不存在")
    if task.status in ("parsing", "reviewing") or task_busy(db, task.id):
        raise AppError(409, "TASK_STATE_CONFLICT", "请等待当前任务处理完成后再重新解析")
    files = db.scalars(select(TaskFile).where(TaskFile.task_id == task.id).order_by(TaskFile.seq)).all()
    if not any(file.ext in _GRID_EXTS for file in files):
        raise AppError(409, "DOCX_REPARSE_UNAVAILABLE", "任务中没有可重新解析的 Word、PDF 或图片文件")
    if any(file.original_deleted_at is not None for file in files):
        raise AppError(409, "ORIGINAL_DELETED", _REPARSE_ORIGINAL_DELETED)

    origin = {"task_id": str(task.id), "material_version": task.material_version}
    successor = Task(
        owner_id=task.owner_id, title=task.title, stance=task.stance, source=task.source, policy=task.policy,
        status="parsing", material_version=task.material_version + 1, reparse_origin=origin,
        last_file_seq=max(task.last_file_seq, files[-1].seq),
    )
    saved = []
    try:
        db.add(successor)
        db.flush()
        for file in files:
            try:
                if file.storage_mode == "local":
                    file = storage.business_file(db, file)
                    storage.lock_temp_publication(db)
                    new_key, sha, _ = storage.clone_temp_key(file.storage_key)
                else:
                    new_key, sha = storage.save_original(storage.load_original(file.storage_key))
            except FileNotFoundError:
                raise AppError(409, "ORIGINAL_DELETED", _REPARSE_ORIGINAL_DELETED) from None
            saved.append((new_key, file.storage_mode))
            if sha != file.sha256:
                raise AppError(409, "FILE_SHA256_MISMATCH", "原件指纹已变更，不能复用旧记录")
            copy = TaskFile(
                task_id=successor.id, seq=file.seq, is_main=file.is_main, original_name=file.original_name,
                ext=file.ext, size_bytes=file.size_bytes, sha256=sha, storage_key=new_key, storage_mode=file.storage_mode,
            )
            if file.storage_mode == "local":
                storage.refresh_temp(db, copy)
            if file.converted_storage_key:
                try:
                    if file.storage_mode == "local":
                        copy.converted_storage_key, _, _ = storage.clone_temp_key(file.converted_storage_key)
                    else:
                        converted = storage.load_original(file.converted_storage_key)
                        copy.converted_storage_key, _ = storage.save_original(converted)
                except FileNotFoundError:
                    pass  # 原件仍在，由解析流程重新转换。
                else:
                    saved.append((copy.converted_storage_key, file.storage_mode))
            db.add(copy)
        result = TaskReparsed(id=successor.id, material_version=successor.material_version, reparse_origin=origin)
        jobs.enqueue(db, "parse", {"task_id": str(successor.id)})
        audit.record(
            db, "task_create", user_id=task.owner_id, target_type="task", target_id=str(successor.id),
            detail={"files": len(files), "policy": task.policy, "reparse": True}, ip=ip,
        )
        db.commit()
        return result
    except BaseException:
        db.rollback()
        for key, mode in saved:
            storage.delete_original(key, storage_mode=mode)
        raise


# ---------------------------------------------------------------- 列表


def _tz() -> ZoneInfo:
    return ZoneInfo(get_settings().tz or "Asia/Shanghai")


def _like_pattern(q: str) -> str:
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def list_tasks(
    db: DbSession,
    user: User,
    *,
    page: int,
    q: str | None,
    date_from: date | None,
    date_to: date | None,
) -> TaskPage:
    conds = [Task.owner_id == user.id, Task.kind == "review"]
    if q and q.strip():
        pattern = _like_pattern(q.strip())
        conds.append(
            exists().where(TaskFile.task_id == Task.id, TaskFile.original_name.ilike(pattern, escape="\\"))
        )
    tz = _tz()
    if date_from is not None:
        conds.append(Task.created_at >= datetime.combine(date_from, time.min, tz))
    if date_to is not None:
        conds.append(Task.created_at < datetime.combine(date_to + timedelta(days=1), time.min, tz))
    main_doc_type = (
        select(TaskFile.doc_type).where(TaskFile.task_id == Task.id, TaskFile.is_main).scalar_subquery()
    )
    total = db.scalar(select(func.count()).select_from(Task).where(*conds)) or 0
    rows = db.execute(
        select(Task, main_doc_type.label("doc_type"))
        .where(*conds)
        .order_by(Task.created_at.desc(), Task.id.desc())
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    ).all()
    items = [list_row(db, t, doc_type) for t, doc_type in rows]
    return TaskPage(items=items, total=total, page=page, page_size=PAGE_SIZE)


def list_row(db: DbSession, t: Task, doc_type: str | None) -> TaskListItem:
    """列表行构造；合并历史（assistant/service.history）复用。"""
    return TaskListItem(
        id=t.id,
        title=t.title,
        doc_type=doc_type,
        stance=t.stance,
        status=t.status,
        high_count=t.high_count,
        created_at=t.created_at,
        **_expiry_fields(db, t),
    )


# ---------------------------------------------------------------- 详情


def _expiry_fields(db: DbSession, task: Task) -> dict:
    original = result = None
    # V2Q-74：重新审核后未提交（待确认且有旧轮次）与已审核任务同按原件层、结果层计算。
    if task.status in ("reviewed", "completed_local") or (
            task.status == "awaiting_confirm" and task.latest_run_id is not None):
        result_days = int(get_setting(db, "retention.result_days") or 0)
        original_days = int(get_setting(db, "retention.original_days") or 0)
        if result_days:
            result = task.last_activity_at + timedelta(days=result_days)
        if original_days and db.scalar(select(exists().where(
                TaskFile.task_id == task.id, TaskFile.original_deleted_at.is_(None)))):
            original = task.last_activity_at + timedelta(days=original_days)
    elif task.status in ("parse_failed", "awaiting_confirm", "draft"):
        # 未完成任务按专属保留层删除；解析中、审核中没有删除日期。
        days = int(get_setting(db, "retention.unfinished_days") or 0)
        if days:
            result = task.last_activity_at + timedelta(days=days)
    return {"original_expires_at": original, "task_expires_at": result}


def task_detail(db: DbSession, task: Task) -> TaskDetail:
    from app.standards.service import suggestion
    files = db.scalars(select(TaskFile).where(TaskFile.task_id == task.id).order_by(TaskFile.seq)).all()
    paragraphs = dict(
        db.execute(
            select(DocNode.file_id, func.count())
            .where(DocNode.task_id == task.id, DocNode.part == "body", DocNode.kind != "table_cell")
            .group_by(DocNode.file_id)
        ).all()
    )
    # 表格单元格 loc 形如 F1-T2-R3-C4 / F3-PG2-T1-R2-C3：去掉末尾的 -R行-C列 即得表格标识
    table_id = func.regexp_replace(DocNode.loc, "-R[0-9]+-C[0-9]+$", "")
    tables = dict(
        db.execute(
            select(DocNode.file_id, func.count(distinct(table_id)))
            .where(DocNode.task_id == task.id, DocNode.part == "body", DocNode.kind == "table_cell")
            .group_by(DocNode.file_id)
        ).all()
    )
    latest_run = None
    queue_position = None
    if task.latest_run_id is not None:
        run = db.get(ReviewRun, task.latest_run_id)
        if run is not None:
            latest_run = LatestRun(id=run.id, run_no=run.run_no, status=run.status)
            job_id = db.scalar(
                select(Job.id).where(Job.type == "review", Job.payload["run_id"].astext == str(run.id))
            )
            if job_id is not None:
                queue_position = jobs.queue_position(db, job_id)
    return TaskDetail(
        busy=task_busy(db, task.id),
        template_suggestion=suggestion(db,task),
        id=task.id,
        material_version=task.material_version,
        reparse_origin=task.reparse_origin,
        title=task.title,
        status=task.status,
        error_message=task.error_message,
        stance=task.stance,
        source=task.source,
        policy=task.policy,
        user_note=crypto.decrypt_text(task.user_note_enc) if task.user_note_enc is not None else None,
        created_at=task.created_at,
        files=[
            TaskFileOut(
                id=f.id,
                seq=f.seq,
                is_main=f.is_main,
                original_name=f.original_name,
                ext=f.ext,
                size_bytes=f.size_bytes,
                doc_type=f.doc_type,
                doc_type_source=f.doc_type_source,
                page_count=f.page_count,
                parse_state='failed' if f.parse_error else ('done' if f.parser_version else 'parsing'),
                parse_error=f.parse_error,
                paragraph_count=paragraphs.get(f.id, 0),
                table_count=tables.get(f.id, 0),
                has_revisions=f.has_revisions,
                warnings=[str(w) for w in (f.warnings or [])] + _docx_grid_notices(f, parsed=bool(f.parser_version)),
                original_deleted_at=f.original_deleted_at,
                storage_mode=f.storage_mode, sha256=f.sha256 if f.storage_mode == "local" else None,
                temp_expires_at=f.temp_expires_at,
                temp_last_used_at=f.temp_last_used_at, temp_deleted_at=f.temp_deleted_at,
                temp_available=storage.available(f),
                annotatable=(f.original_deleted_at is None and
                             (f.ext == "docx" or (f.ext in ("doc", "wps", "rtf") and
                                                  (bool(f.converted_storage_key) or (f.storage_mode == 'local' and bool(f.parser_version)))))),
            )
            for f in files
        ],
        latest_run=latest_run,
        queue_position=queue_position,
        **_expiry_fields(db, task),
    )


# ---------------------------------------------------------------- 重新审核（M5-04）


def patch_task(db: DbSession, task: Task, patch: TaskPatch) -> TaskDetail:
    """PATCH /tasks/{id}：修改立场、来源、本次补充说明后整体重算，任务回到 awaiting_confirm（SPEC 7.4）。

    不重新解析，不删旧轮次，latest_run_id 与 high_count 不变；不写审计。我方选择、国家类型修改、用户词条、
    “忽略”决定在重算中保留。
    """
    fields = patch.model_fields_set
    if not fields & {"stance", "source", "user_note"} or ("stance" in fields and patch.stance is None) or (
            "source" in fields and patch.source is None):
        raise AppError(422, "VALIDATION_ERROR", "请求参数不正确")
    # 与确认发送共用任务行锁，等待锁后刷新状态
    task = db.execute(select(Task).where(Task.id == task.id).with_for_update()
                      .execution_options(populate_existing=True)).scalar_one()
    if task.policy == "local_only":
        raise AppError(409, "LOCAL_ONLY", "该任务的外发策略为不外发，不能提交 AI 审核")
    # 原件已按保留期限删除后不能重新审核（SPEC 16.4，M7-06）
    if db.scalar(select(exists().where(TaskFile.task_id == task.id, TaskFile.original_deleted_at.is_not(None)))):
        raise AppError(409, "ORIGINAL_DELETED", "原件已按保留期限删除，不能重新审核")
    if task.status not in ("reviewed", "awaiting_confirm"):
        raise AppError(409, "TASK_STATE_CONFLICT", "当前状态不能重新审核")
    if "stance" in fields:
        task.stance = patch.stance
    if "source" in fields:
        task.source = patch.source
    if "user_note" in fields:
        note = (patch.user_note or "").strip() or None
        previous = crypto.decrypt_text(task.user_note_enc) if task.user_note_enc is not None else None
        if note != previous:
            # NOTE 的字符位置属于旧原文，不能将旧词条或忽略决定套用到新文字（Q-153）。
            db.execute(delete(RedactionItem).where(RedactionItem.task_id == task.id, RedactionItem.loc == "NOTE",
                                                   RedactionItem.detected_by == "user"))
            db.execute(delete(RedactionSuspect).where(RedactionSuspect.task_id == task.id, RedactionSuspect.loc == "NOTE"))
            # V2Q-35：只清除旧补充说明来源的撤销记录，正文来源及未改说明时的记录保留。
            from app.db.models import RedactionExclusion
            db.execute(delete(RedactionExclusion).where(RedactionExclusion.task_id == task.id,
                                                        RedactionExclusion.loc == "NOTE"))
            task.user_note_enc = crypto.encrypt_text(note) if note else None
            task.user_note_redacted = None
    engine.apply_party_changes(db, task, [])
    stats.enter(task)
    task.last_activity_at = utcnow()
    db.flush()
    result = task_detail(db, task)
    db.commit()
    return result


# ---------------------------------------------------------------- 预览（M3-06）

RAW_MEDIA_TYPES = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}


def _ocr_node(file: TaskFile, node: DocNode) -> bool:
    return (file.ext == "pdf" and file.original_deleted_at is None and node.text_enc is not None and node.part == "body"
            and node.kind in ("ocr_block", "table_cell") and node.ocr_conf is not None and node.page is not None and bool(node.bbox))


def _ocr_editable(text: str | None) -> bool:
    from app.parsing.ocr import unclear_signature_only
    return bool(text and text.strip() and not unclear_signature_only(text))


def _docx_grid_notices(file: TaskFile, *, parsed: bool) -> list[str]:
    notices = []
    if file.ext in _GRID_EXTS:
        if parsed and file.docx_grid is None:
            notices.append(_OLD_DOCX_GRID)
        if file.original_deleted_at is not None:
            notices.append(_REPARSE_ORIGINAL_DELETED)
    return notices


def preview_nodes(db: DbSession, task: Task, file: TaskFile) -> PreviewNodes:
    """该文件全部 part 的节点，按 ord 排序，原文解密后返回。

    解析中或解析失败时返回空列表。保留期清理后 text_enc 为空：text 为 None，text_available=false。
    """
    if task.status in ("parsing", "parse_failed"):
        return PreviewNodes(text_available=True, items=[], material_version=task.material_version)
    rows = db.scalars(select(DocNode).where(DocNode.file_id == file.id).order_by(DocNode.ord)).all()
    items = []
    for r in rows:
        text = crypto.decrypt_text(r.text_enc) if r.text_enc is not None else None
        items.append(PreviewNode(
            loc=r.loc,
            kind=r.kind,
            part=r.part,
            text=text,
            t_start_ms=r.t_start_ms, t_end_ms=r.t_end_ms, speaker=r.speaker, low_conf_spans=r.low_conf_spans,
            clause_no=r.clause_no,
            page=r.page,
            bbox=[float(v) for v in r.bbox] if r.bbox else None,
            sheet=r.sheet,
            cell_ref=r.cell_ref,
            ocr_conf=r.ocr_conf,
            ocr_corrected=r.ocr_original_enc is not None,
            ocr_editable=_ocr_node(file, r) and _ocr_editable(text),
            parent_loc=r.parent_loc,
        ))
    available = file.original_deleted_at is None and all(i.text is not None for i in items)
    return PreviewNodes(
        text_available=available, items=items, material_version=task.material_version, docx_grid=file.docx_grid,
        docx_grid_notices=_docx_grid_notices(file, parsed=bool(file.parser_version or rows)),
    )


def _remap_span(old: str, new: str, start: int, end: int) -> tuple[int, int] | None:
    """把 old 中 [start, end) 按逐字差异映射到 new；落在改动处的端点扩到整段改动，映射后为空则返回 None。"""
    from difflib import SequenceMatcher

    ops = SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    a = next((j1 + (start - i1) if tag == "equal" else j1 for tag, i1, i2, j1, _ in ops if i1 <= start < i2), len(new))
    b = next((j1 + (end - i1) if tag == "equal" else j2 for tag, i1, i2, j1, j2 in ops if i1 < end <= i2), a)
    return (a, b) if b > a and new[a:b].strip() else None


def correct_ocr(db: DbSession, task: Task, file_id, loc: str, body: OcrCorrection, user: User, ip: str | None) -> dict:
    """在首次送审前校订既有 PDF 识别稿；保留原始密文与版面坐标。"""
    from app.parsing.docx import manual_clause_no
    from app.parsing.model import strip_invisible
    from app.parsing.ocr import SIGN_MARK
    from app.tasks.pipeline import recompute_ocr_correction

    locked = db.scalar(select(Task).where(Task.id == task.id, Task.owner_id == user.id)
                       .with_for_update().execution_options(populate_existing=True))
    if locked is None:
        raise NotFoundError("TASK_NOT_FOUND", "任务不存在")
    if (locked.status != "awaiting_confirm" or locked.policy == "local_only"
        or (locked.kind != "review" and (locked.kind != "assistant" or locked.purpose != "chat"))
        or db.scalar(select(exists().where(ReviewRun.task_id == locked.id)))
        or task_busy(db, locked.id)):
        raise AppError(409, "TASK_STATE_CONFLICT", "仅首次送审前、文件读取完成时可以校订扫描文字")
    if locked.kind == "assistant" and db.scalar(select(exists().where(
        AssistantMessage.task_id == locked.id, AssistantMessage.role == "assistant",
        AssistantMessage.status.in_(("queued", "streaming")),
    ))):
        raise AppError(409, "TASK_STATE_CONFLICT", "请等会话回复结束后再校订扫描文字")
    check_material(locked, body.expected_material_version)
    files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == locked.id).execution_options(populate_existing=True)))
    file = next((f for f in files if f.id == file_id), None)
    if file is None:
        raise NotFoundError("FILE_NOT_FOUND", "文件不存在")
    if file.ext != "pdf" or file.original_deleted_at is not None or file.parse_error or not file.parser_version:
        raise AppError(422, "OCR_NODE_UNAVAILABLE", "该文件没有可校订的 PDF 扫描文字")
    node = db.scalar(select(DocNode).where(DocNode.task_id == locked.id, DocNode.file_id == file.id, DocNode.loc == loc))
    if node is None or not _ocr_node(file, node):
        raise AppError(422, "OCR_NODE_UNAVAILABLE", "该位置没有可校订的 PDF 扫描文字")

    old = crypto.decrypt_text(node.text_enc)
    text = strip_invisible(body.text).strip()
    if not text or not _ocr_editable(old) or text.count(SIGN_MARK) != old.count(SIGN_MARK):
        raise AppError(422, "OCR_TEXT_INVALID", "请输入可辨认的文字，并保留需核验原件的签字提示")
    if text == old:
        return {"material_version": locked.material_version}
    if node.ocr_original_enc is None:
        node.ocr_original_enc = node.text_enc
    node.text_enc = crypto.encrypt_text(text)
    if node.kind == "ocr_block":
        node.clause_no = manual_clause_no(text)
    # 用户亲手遮住的词条按新旧文字的差异平移到校订稿上（改的正是被遮住的字时，遮住改后的写法），
    # 重算时据此取回用户词条；其余自动识别结果与疑似项一律重算。
    for item in db.scalars(select(RedactionItem).where(RedactionItem.task_id == locked.id, RedactionItem.loc == loc,
                                                       RedactionItem.detected_by == "user")):
        span = _remap_span(old, text, item.char_start, item.char_end)
        if span is None:
            db.delete(item)
        else:
            item.char_start, item.char_end = span
    db.execute(delete(RedactionItem).where(RedactionItem.task_id == locked.id, RedactionItem.loc == loc,
                                           RedactionItem.detected_by != "user"))
    for model in (RedactionSuspect, RedactionExclusion):
        db.execute(delete(model).where(model.task_id == locked.id, model.loc == loc))
    # 代号表与外发正文需要整份重算，其余节点的区间仍按原坐标保留。
    for current in files:
        current.confirmed_at = None
    if locked.kind == "assistant":
        locked.review_intent = True
    locked.last_activity_at = utcnow()
    db.flush()
    recompute_ocr_correction(db, locked)
    audit.record(db, "ocr_correction", user_id=user.id, target_type="task", target_id=str(locked.id), ip=ip,
                 detail={"file_id": str(file.id), "loc": loc})
    result = {"material_version": locked.material_version}
    db.commit()
    return result


def load_raw(file: TaskFile, db=None) -> tuple[bytes, str]:
    """PDF / 图片原件的明文字节和媒体类型（Q-63）。"""
    media_type = RAW_MEDIA_TYPES.get(file.ext)
    if media_type is None:
        raise AppError(404, "RAW_NOT_AVAILABLE", "该格式不提供原件预览")
    if file.original_deleted_at is not None:
        raise AppError(404, "ORIGINAL_DELETED", "原件已按保留期限删除")
    try:
        if file.storage_mode == 'local':
            file = storage.business_file(db, file)
            data = storage.load_original(file.storage_key, storage_mode='local')
            db.commit()
            return data, media_type
        return storage.load_original(file.storage_key), media_type
    except FileNotFoundError:
        raise AppError(404, "ORIGINAL_DELETED", "原件已按保留期限删除") from None


# ---------------------------------------------------------------- 删除


def delete_task(db: DbSession, task: Task, user: User | None, ip: str | None) -> None:
    """彻底删除（17.8）：先删原件文件，再删任务行（子表级联删除；llm_calls 无外键，记录保留）。"""
    files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == task.id).with_for_update()
                            .execution_options(populate_existing=True)))
    for file in files:
        storage.delete_original(file.storage_key, storage_mode=file.storage_mode)
        storage.delete_pending_audio(file.id)
        if file.media_storage_key:
            storage.delete_original(file.media_storage_key)
        if file.converted_storage_key:
            storage.delete_original(file.converted_storage_key, storage_mode=file.storage_mode)
    # 还在排队的 parse / review 任务没有意义了；正在运行的由处理函数发现任务已删除后自行结束
    db.execute(delete(Job).where(Job.status == "queued", Job.payload["task_id"].astext == str(task.id)))
    db.execute(update(LlmCall).where(LlmCall.task_id == task.id).values(task_title=None))
    audit.record(
        db,
        "assistant_session_delete" if task.kind == "assistant" else "task_delete",
        user_id=user.id if user else None,
        target_type="task",
        target_id=str(task.id),
        detail={"files": len(files)},
        ip=ip,
    )
    db.delete(task)
    db.commit()
