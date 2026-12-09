"""只预估/回收三种有生命周期的缓存；不接受目录、文件名或 SQL 条件。
清理依据为登录管理员刚看过的候选指纹，而非可随时间扩大的一句“清空”。
"""
import contextlib
import hashlib
import hmac
import json
import os
import re
import stat
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.orm import Session, aliased

from app.audit import service as audit
from app.backup.retention import expired_temp_conditions
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import Job, Task, TaskFile
from app.invoice.service import DONE_TTL, UPLOAD_TTL
from app.security.crypto import get_master_key
from app.security.errors import AppError

IMPACT = {
    "invoice_mem": "清除已结束且过期的临时发票批次及结果；不影响企业发票库和在途识别。",
    "temp_originals": "清除已过期且无在途引用的本地保留副本。历史结果不变，再次使用时须提供同一原件。",
    "temp_residue": "仅清除独立加密暂存区内超过 72 小时、无引用的写入残留；不处理转换中的文件。",
}
LIMIT = 500
TTL = 600
UUID = re.compile(r"[0-9a-f]{32}")
RESIDUE = re.compile(r"(?:\.rotate-)?([0-9a-f]{32})(?:\.tmp)?")
BATCH_FILE = re.compile(r"manifest\.bin|result\.(?:tmp|bin)|f(?:0|[1-9][0-9]?)\.bin")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _config_error():
    return AppError(503, "OPS_CACHE_CONFIG", "缓存目录未安全隔离，不能预估或清理")


def _roots():
    cfg = get_settings()
    roots = {"invoice_mem": Path(cfg.invoice_mem_dir), "temp": Path(cfg.temp_files_dir)}
    protected = [Path(x).resolve() for x in (cfg.files_dir, cfg.backup_dir, cfg.convert_spool_dir,
                 "/data/files", "/backup", "/spool", os.environ.get("PGDATA") or "/var/lib/postgresql/data")]
    for key, path in roots.items():
        forbidden = protected + [p.resolve() for k, p in roots.items() if k != key]
        if (not path.is_absolute() or path != path.resolve()
                or any(path.is_relative_to(p) or p.is_relative_to(path) for p in forbidden)):
            raise _config_error()
        if path.exists() and (not path.is_dir() or any(p.exists() and path.samefile(p) for p in forbidden)):
            raise _config_error()
    return roots


@contextlib.contextmanager
def _directory(path):
    # 逐级打开并固定目录描述符。配置错误或换成符号链接时，绝不继续遍历。
    fd = os.open("/", DIR_FLAGS)
    try:
        try:
            for part in path.parts[1:]:
                child = os.open(part, DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
        except FileNotFoundError:
            yield None
            return
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def _child(parent, name):
    fd = None
    try:
        try:
            fd = os.open(name, DIR_FLAGS, dir_fd=parent)
        except (NotADirectoryError, FileNotFoundError):
            pass
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


@dataclass(frozen=True)
class Group:
    # 固定目录下一层的受控名字与元数据，绝不读正文。内部指纹不进入日志、审计或响应。
    row_id: object
    subdir: str
    directory_id: tuple
    files: tuple  # ((name, device, inode, size, mtime_ns), ...)


def _entry(fd, name):
    try:
        s = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_dev != os.fstat(fd).st_dev:
        raise ValueError("非缓存普通文件")
    return (name, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)


def _dir_id(fd):
    s = os.fstat(fd)
    return (s.st_dev, s.st_ino)


def _invoices(db, fd, now):
    batch = Job.payload["batch_id"].astext
    other = aliased(Job)
    elsewhere = select(other.id).where(other.type == "invoice", other.id != Job.id,
                                       other.payload["batch_id"].astext == batch).exists()
    rows = db.execute(select(Job.id, batch).where(Job.type == "invoice", Job.status.in_(("done", "failed")),
        or_(Job.created_at <= now - UPLOAD_TTL, Job.finished_at <= now - DONE_TTL), ~elsewhere)
        .order_by(Job.id).limit(LIMIT).with_for_update(of=Job, skip_locked=True)).all()
    result = []
    for row_id, bid in rows:
        if not bid or not UUID.fullmatch(bid):
            continue
        with _child(fd, bid) as sub:
            if sub is None or _dir_id(sub)[0] != _dir_id(fd)[0]:
                continue
            with os.scandir(sub) as children:
                entries = []
                for child in children:
                    # 未知目录/文件、链接、嵌套内容一律整批跳过，从不递归。
                    if not BATCH_FILE.fullmatch(child.name):
                        break
                    try:
                        item = _entry(sub, child.name)
                    except ValueError:
                        break
                    if item:
                        entries.append(item)
                else:
                    result.append(Group(row_id, bid, _dir_id(sub), tuple(sorted(entries))))
    return result


def _owners(db, keys):
    if not keys:
        return {}
    cols = (TaskFile.storage_key, TaskFile.converted_storage_key, TaskFile.media_storage_key)
    owners = defaultdict(set)
    for row_id, *names in db.execute(select(TaskFile.id, *cols).where(TaskFile.storage_mode == "local",
            TaskFile.temp_deleted_at.is_(None), or_(*(c.in_(keys) for c in cols)))):
        for k in names:
            if k in keys:
                owners[k].add(row_id)
    return owners


def _originals(db, fd, now):
    conds = expired_temp_conditions(now)
    base = select(TaskFile.id, TaskFile.storage_key, TaskFile.converted_storage_key).join(Task, Task.id == TaskFile.task_id).where(*conds)
    rows = db.execute(base.order_by(TaskFile.temp_expires_at, TaskFile.id).limit(LIMIT)
                      .with_for_update(of=(Task, TaskFile), skip_locked=True)).all()
    # READ COMMITTED 下用新语句复核入队引用；业务使用/重新提供与这两行锁串行。
    ids = [row[0] for row in rows]
    if not ids:
        return []
    rows = db.execute(base.where(TaskFile.id.in_(ids))).all()
    owners = _owners(db, {key for _, *keys in rows for key in keys if key})
    result = []
    for row_id, *keys in rows:
        names = {k for k in keys if k}
        if not names or not all(UUID.fullmatch(k) and owners.get(k) == {row_id} for k in names):
            continue
        try:
            entries = tuple(sorted(e for key in names if (e := _entry(fd, key)) is not None))
        except ValueError:
            continue
        if entries:
            result.append(Group(row_id, "", _dir_id(fd), entries))
    return result


def _residue(db, fd, now):
    cutoff_ns = int((now - timedelta(hours=72)).timestamp() * 1_000_000_000)
    result, chunk = [], []
    def collect():
        protected = _owners(db, {key for key, _ in chunk})
        for key, item in chunk:
            if key not in protected and len(result) < LIMIT:
                result.append(Group(item[0], "", _dir_id(fd), (item,)))
        chunk.clear()

    # 只平扫独立暂存卷的直属候选；每次最多 500 项，不访问 /spool 或业务目录。
    with os.scandir(fd) as entries:
        for entry in entries:
            matched = RESIDUE.fullmatch(entry.name)
            if not matched:
                continue
            try:
                item = _entry(fd, entry.name)
            except ValueError:
                continue
            if item and item[-1] < cutoff_ns:
                chunk.append((matched.group(1), item))
            if len(chunk) == LIMIT:
                collect()
                if len(result) == LIMIT:
                    break
    if chunk:
        collect()
    return result


def _plan(db, fds, selected, now, residue_available):
    handlers = {"invoice_mem": _invoices, "temp_originals": _originals, "temp_residue": _residue}
    result = {}
    for cat in selected:
        fd = fds["invoice_mem" if cat == "invoice_mem" else "temp"]
        result[cat] = ([] if fd is None or (cat == "temp_residue" and not residue_available)
                       else handlers[cat](db, fd, now))
    return result


def _token(user_id, cat, rows, expiry):
    identities = sorted((str(g.row_id), g.subdir, g.directory_id, g.files) for g in rows)
    packed = json.dumps([str(user_id), cat, expiry, identities], separators=(",", ":")).encode()
    key = hmac.digest(get_master_key(), b"ShangHengSI/ops/cache-preview/v1", "sha256")
    return f"{expiry}." + hmac.new(key, packed, hashlib.sha256).hexdigest()


def _verify(user_id, plans, tokens, now):
    ts = int(now.timestamp())
    for cat, groups in plans.items():
        value = tokens.get(cat) if isinstance(tokens, dict) else None
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}\.[0-9a-f]{64}", value):
            expiry = int(value.partition(".")[0])
            if ts < expiry <= ts + TTL + 1 and hmac.compare_digest(value, _token(user_id, cat, groups, expiry)):
                continue
        raise AppError(409, "OPS_CACHE_PREVIEW_STALE", "预估已变化或已过期，请重新预估后确认")


def _summarize(plans):
    return {cat: {"category": cat, "count": len(groups), "bytes": sum(e[3] for g in groups for e in g.files),
                  "impact": IMPACT[cat]} for cat, groups in plans.items()}


def _response(rows):
    return {"categories": list(rows.values()), "total_bytes": sum(x["bytes"] for x in rows.values())}


def _fds(stack, selected):
    roots = _roots()
    needed = {"invoice_mem" if cat == "invoice_mem" else "temp" for cat in selected}
    return {k: stack.enter_context(_directory(roots[k])) for k in needed}


def _publication_guard(db):
    # 与所有本地密文发布事务及 D-02 孤件回收互斥。取不到锁时不参与孤件清理。
    return db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908, 3902)"))


def preview(db, *, user_id):
    now = utcnow()
    try:
        with contextlib.ExitStack() as stack:
            plans = _plan(db, _fds(stack, IMPACT), IMPACT, now, _publication_guard(db))
            rows = _summarize(plans)
            for cat, row in rows.items():
                row["preview_token"] = _token(user_id, cat, plans[cat], int(now.timestamp()) + TTL)
            return _response(rows)
    except OSError:
        raise _config_error() from None
    finally:
        db.rollback()  # 只读，立即释放行锁；不创建任何目录或收据。


def _discard(fd, group):
    def unlink_members(parent):
        size = 0
        for item in group.files:
            try:
                if _entry(parent, item[0]) != item:
                    continue
                os.unlink(item[0], dir_fd=parent)
                size += item[3]
            except (FileNotFoundError, ValueError):
                continue
        return size

    if not group.subdir:
        return unlink_members(fd)
    with _child(fd, group.subdir) as sub:
        if sub is None or _dir_id(sub) != group.directory_id:
            return 0
        size = unlink_members(sub)
        # 不递归，不改后来出现的内容。父目录仍指向同一批次才移除空目录。
        try:
            s = os.stat(group.subdir, dir_fd=fd, follow_symlinks=False)
            if (s.st_dev, s.st_ino) == group.directory_id:
                os.rmdir(group.subdir, dir_fd=fd)
        except FileNotFoundError:
            pass
        return size


def cleanup(db, categories, *, user_id, preview_tokens, ip=None):
    if (not isinstance(categories, (list, tuple)) or not categories or not all(c in IMPACT for c in categories)
            or len(set(categories)) != len(categories) or not isinstance(preview_tokens, dict)
            or set(preview_tokens) != set(categories)):
        raise AppError(422, "OPS_CACHE_SELECTION", "只允许选择已预估的缓存分类")
    now = utcnow()
    # 请求会话只持全局维护/发布互锁；独立业务事务可先持久化墓碑与审计，再删除旧密文。
    try:
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908, 3900)")):
            raise AppError(409, "OPS_BUSY", "已有维护操作正在运行，请稍后再试")
        with contextlib.ExitStack() as stack, Session(db.get_bind().engine, expire_on_commit=False) as work:
            fds = _fds(stack, categories)
            available = "temp_residue" not in categories or _publication_guard(db)
            plans = _plan(work, fds, categories, now, available)
            _verify(user_id, plans, preview_tokens, now)
            ids = [g.row_id for g in plans.get("temp_originals", ())]
            if ids:
                work.execute(update(TaskFile).where(TaskFile.id.in_(ids)).values(temp_deleted_at=now))
            ids = [g.row_id for g in plans.get("invoice_mem", ())]
            if ids:
                work.execute(delete(Job).where(Job.id.in_(ids), Job.type == "invoice", Job.status.in_(("done", "failed"))))
            audit.record(work, "ops_cache_cleanup_begin", user_id=user_id, ip=ip, detail={"categories": list(plans)})
            work.commit()  # 本地副本只能用新键重新提供；历史节点、原件删除标记均不改变。
            rows = _summarize(plans)
            state = "complete"
            try:
                for cat, groups in plans.items():
                    size = count = 0
                    fd = fds["invoice_mem" if cat == "invoice_mem" else "temp"]
                    for g in groups:
                        size += _discard(fd, g)
                        count += 1
                    rows[cat].update(bytes=size, count=count)
            except OSError:
                state = "interrupted"
                raise AppError(503, "OPS_CACHE_PARTIAL", "清理未全部完成，请重新预估；操作已记入审计") from None
            finally:
                detail = {"state": state, "categories": [
                    {k: r[k] for k in ("category", "count", "bytes")} for r in rows.values()
                ]} if state == "complete" else {"state": state, "categories": list(plans)}
                audit.record(work, "ops_cache_cleanup", user_id=user_id, ip=ip, detail=detail)
                work.commit()
            return _response(rows)
    except OSError:
        raise _config_error() from None
    finally:
        db.rollback()
