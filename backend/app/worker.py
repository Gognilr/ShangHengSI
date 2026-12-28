"""后台 worker 入口：python -m app.worker。

- 审核、解析、维护分组取任务，各自独立的数据库会话，OCR 仍由全局锁互斥。
- 处理函数抛出异常：job 记为 failed（last_error 只写异常类名）；没有注册处理函数的类型记为 failed/NO_HANDLER。
  处理函数自己负责在抛出前把 task / run 置为失败状态。
- 处理期间有独立线程定期更新心跳；心跳超时的任务由定时工作重新入队（最多尝试 max_attempts 次）。
- 每分钟执行一次定时工作：重新入队心跳超时的任务、删除已过期会话（open_questions Q-31）。
  其他里程碑通过 register_periodic 增加自己的定时工作（M7 的备份和保留期清理）。
- 日志只写 job id、类型、task id、耗时、错误码，不写文件名和任何文本。
"""
import logging
import os
import signal
import threading
import time
from pathlib import Path
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from _thread import LockType

from sqlalchemy import delete, func
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings, setup_logging
from app.db import jobs
from app.db.models import Session as UserSession
from app.security.crypto import check_master_key

logger = logging.getLogger("app.worker")

IDLE_SECONDS = 30  # 通知丢失或延迟任务到期时的兜底轮询间隔
HEARTBEAT_SECONDS = 60  # 处理期间的心跳间隔
PERIODIC_TICK_SECONDS = 5  # 检查定时工作是否到期的间隔
JOIN_TIMEOUT_SECONDS = 30  # 收到停止信号后，等待正在处理的任务的最长时间

# 按 job.type 分派；处理函数签名 (db, payload) -> None
HANDLERS: dict[str, Callable[[Session, dict], None]] = {}

_stop = threading.Event()


def job_handler(type: str):
    """装饰器：注册某个 job 类型的处理函数。"""

    def register(func: Callable[[Session, dict], None]) -> Callable[[Session, dict], None]:
        if type in HANDLERS:
            raise ValueError(f"job 类型重复注册: {type}")
        HANDLERS[type] = func
        return func

    return register


_ocr_lock = threading.Lock()
_parse_lock = threading.Lock()
_parse_active = 0


@contextmanager
def parsing_priority(enabled):
    """解析并发共用计数；只在全部结束时取消让路。"""
    global _parse_active
    if not enabled:
        yield
        return
    path = Path(get_settings().convert_spool_dir) / 'asr/pause'
    done = threading.Event()
    def touch():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(mode=0o660)
        except OSError:
            pass  # asr 未启用时不影响解析
    with _parse_lock:
        _parse_active += 1
        touch()
    def refresh():
        while not done.wait(30):
            touch()
    thread = threading.Thread(target=refresh, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()
        with _parse_lock:
            _parse_active -= 1
            if not _parse_active:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass


def primary_ocr_pending(db):
    """运行中的解析及已到期的解析/标书任务优先；不等待尚未到运行时间的任务。"""
    from sqlalchemy import or_, select
    from app.db.models import Job
    with _parse_lock:
        if _parse_active:
            return True
    due = select(Job.id).where(
        Job.type.in_(("parse", "bid")),
        or_(Job.status == "running", (Job.status == "queued") & (Job.run_after <= func.clock_timestamp())),
    )
    return bool(db.scalar(select(due.exists())))


@contextmanager
def low_priority_ocr_slot(db):
    """不排队争抢主线 OCR 锁。多页附件在页边界再次检查并尽快退出。"""
    if primary_ocr_pending(db) or not _ocr_lock.acquire(blocking=False):
        yield False
        return
    try:
        yield not primary_ocr_pending(db)
    finally:
        _ocr_lock.release()


def ocr_slot() -> LockType:
    """全局 OCR 锁：同一时间最多 1 个 OCR 任务（SPEC 21，M3 使用）。"""
    return _ocr_lock


# ---------------------------------------------------------------- 定时工作


@dataclass
class _Periodic:
    name: str
    func: Callable[[Session], None]
    every_seconds: float
    last_run: float | None = field(default=None)  # time.monotonic()；None 表示尚未执行，启动后立即执行一次


_PERIODIC: dict[str, _Periodic] = {}


def register_periodic(name: str, func: Callable[[Session], None], every_seconds: float) -> None:
    """注册定时工作。func 接收一个数据库会话（调用方负责提交），异常只记日志，不影响其他工作。"""
    _PERIODIC[name] = _Periodic(name, func, every_seconds)


def purge_expired_sessions(db: Session) -> None:
    result = db.execute(delete(UserSession).where(UserSession.expires_at <= func.now()))
    db.commit()
    if result.rowcount:
        logger.info("已清理过期会话 %s 个", result.rowcount)


def _requeue_stale(db: Session) -> None:
    n = jobs.requeue_stale(db)
    if n:
        logger.warning("心跳超时的任务 %s 个，已按次数重新入队或置为失败", n)


def _reclaim_temp_originals(db: Session) -> None:
    from app.backup.retention import cleanup_expired_temp, sweep_old_temp_orphans
    cleanup_expired_temp(db)
    sweep_old_temp_orphans(db)


register_periodic("temp_original_idle", _reclaim_temp_originals, 300)
register_periodic("requeue_stale", _requeue_stale, 60)
register_periodic("purge_expired_sessions", purge_expired_sessions, 60)


def run_periodic(session_factory: sessionmaker[Session], *, force: bool = False) -> list[str]:
    """执行已到期的定时工作，返回本次执行过的名称。force=True 忽略间隔（测试用）。"""
    ran = []
    now = time.monotonic()
    for p in list(_PERIODIC.values()):
        if not force and p.last_run is not None and now - p.last_run < p.every_seconds:
            continue
        p.last_run = now
        ran.append(p.name)
        try:
            with session_factory() as db:
                p.func(db)
        except Exception as exc:  # noqa: BLE001  定时工作失败不能拖垮 worker
            logger.error("定时工作 %s 失败: %s", p.name, type(exc).__name__)
    return ran


# ---------------------------------------------------------------- 处理任务


class _Wakeup:
    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.generation = 0

    def notify(self) -> None:
        with self.condition:
            self.generation += 1
            self.condition.notify_all()


def _listen_jobs(session_factory: sessionmaker[Session], stop: threading.Event, wakeup: _Wakeup) -> None:
    """独立连接接收通知；断线时重试，工作线程仍靠轮询兜底。"""
    while not stop.is_set():
        try:
            with session_factory() as db:
                engine = db.get_bind()
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                conn = connection.connection.driver_connection
                connection.exec_driver_sql("LISTEN jobs_ready")
                try:
                    # 监听建立后立即检查队列，避免启动或重连期间错过通知。
                    wakeup.notify()
                    while not stop.is_set():
                        for _ in conn.notifies(timeout=1, stop_after=1):
                            wakeup.notify()
                finally:
                    connection.exec_driver_sql("UNLISTEN jobs_ready")
        except Exception as exc:  # noqa: BLE001
            logger.warning("队列监听失败: %s", type(exc).__name__)
            stop.wait(2)


@contextmanager
def _heartbeating(session_factory: sessionmaker[Session], job_id: int, interval: float, *, lease=None) -> Iterator[None]:
    done = threading.Event()

    def beat() -> None:
        while not done.wait(interval):
            try:
                with session_factory() as db:
                    jobs.heartbeat(db, job_id, lease=lease)
            except Exception as exc:  # noqa: BLE001
                logger.error("job %s 心跳失败: %s", job_id, type(exc).__name__)

    t = threading.Thread(target=beat, name=f"heartbeat-{job_id}", daemon=True)
    t.start()
    try:
        yield
    finally:
        done.set()
        t.join()


def process_job(
    session_factory: sessionmaker[Session],
    job_id: int,
    job_type: str,
    payload: dict,
    *,
    lease=None,
    heartbeat_seconds: float = HEARTBEAT_SECONDS,
) -> None:
    """执行一条已取到的任务，并把结果（done / failed）写回 jobs 表。"""
    task_id = payload.get("task_id") if isinstance(payload, dict) else None
    started = time.monotonic()
    handler = HANDLERS.get(job_type)
    error_code: str | None = None
    if handler is None:
        error_code = "NO_HANDLER"
    else:
        try:
            with _heartbeating(session_factory, job_id, heartbeat_seconds, lease=lease), parsing_priority(
                    job_type in ('parse', 'law_import', 'kb_import')):
                with session_factory() as db:
                    handler(db, payload)
        except Exception as exc:  # noqa: BLE001  只记录类名，不记录消息内容
            error_code = type(exc).__name__
    with session_factory() as db:
        if error_code is None:
            jobs.complete(db, job_id, lease=lease)
        else:
            jobs.fail(db, job_id, error_code, lease=lease)
    ms = int((time.monotonic() - started) * 1000)
    cid = f"job-{job_id}"
    if error_code is None:
        logger.info("job %s 完成 cid=%s type=%s task=%s 耗时=%sms", job_id, cid, job_type, task_id, ms)
    else:
        logger.error("job %s 失败 cid=%s type=%s task=%s 耗时=%sms 错误=%s", job_id, cid, job_type, task_id, ms, error_code)


def _worker_loop(
    session_factory: sessionmaker[Session],
    worker_id: str,
    stop: threading.Event,
    idle_seconds: float,
    heartbeat_seconds: float,
    wakeup: _Wakeup,
    types: tuple[str, ...],
    bid_ocr: bool | None = None,
) -> None:
    # 知识库复用解析组，不增加线程；启动分组参数保留，领取时扩展解析任务类型。
    claim_types = (*types, "kb_import") if "parse" in types else types
    while not stop.is_set():
        with wakeup.condition:
            generation = wakeup.generation
        try:
            with session_factory() as db:
                job = jobs.claim(db, worker_id, claim_types, bid_ocr=bid_ocr)
                claimed = (job.id, job.type, job.payload) if job else None
                lease = (worker_id, job.attempts) if job and job.type == "review" else None
        except Exception as exc:  # noqa: BLE001  数据库暂时不可用时等待后重试
            logger.error("取任务失败: %s", type(exc).__name__)
            stop.wait(idle_seconds)
            continue
        if claimed is None:
            with wakeup.condition:
                wakeup.condition.wait_for(
                    lambda: stop.is_set() or wakeup.generation != generation, timeout=idle_seconds
                )
            continue
        try:
            process_job(session_factory, *claimed, lease=lease, heartbeat_seconds=heartbeat_seconds)
        except Exception as exc:  # noqa: BLE001  写回结果失败：保持 running，由心跳超时机制重新入队
            logger.error("job %s 写回结果失败: %s", claimed[0], type(exc).__name__)


def run_worker(
    session_factory: sessionmaker[Session],
    stop: threading.Event,
    *,
    review_concurrency: int = 8,
    parse_concurrency: int = 2,
    assist_concurrency: int = 4,
    transcribe_concurrency: int = 1,
    idle_seconds: float = IDLE_SECONDS,
    heartbeat_seconds: float = HEARTBEAT_SECONDS,
    periodic_tick_seconds: float = PERIODIC_TICK_SECONDS,
    join_timeout: float = JOIN_TIMEOUT_SECONDS,
) -> None:
    """启动并发线程，主线程负责定时工作；stop 置位后等待正在处理的任务结束再返回。"""
    groups = (("review", review_concurrency, ("review",)),
              ("parse", parse_concurrency, ("parse", "law_import", "bid")),
              # 发票等待现有 OCR 槽时不能占住解析组；不增加 OCR 并发。
              ("invoice", 1, ("invoice",)),
              ("bid-ocr", 1, ("bid",)),
              ("assist", assist_concurrency, ("assist",)),
              ("transcribe", transcribe_concurrency, ("transcribe",)),
              ("translate", 1, ("translate",)),
              ("maintenance", 1, ("backup", "retention", "law_embed", "law_sync", "template_embed")))
    # 专线程常驻，入队和执行前分别核对数据库开关；设置启停不要求重启 worker。
    groups += (("invoice-oa", 1, ("invoice_oa_sync",)), ("oa-archive", 1, ("invoice_oa_archive",)))
    from app.invoice_folder import quick_batch

    threads = [threading.Thread(
        target=quick_batch.run_worker, args=(session_factory, stop), name="worker-invoice-quick", daemon=True,
    )]
    wakeup = _Wakeup()
    listener = None
    for group, concurrency, types in groups:
        bid_ocr = {"parse": False, "bid-ocr": True}.get(group)
        for i in range(concurrency):
            threads.append(threading.Thread(
                target=_worker_loop,
                args=(session_factory, jobs.make_worker_id(len(threads)), stop, idle_seconds, heartbeat_seconds, wakeup, types),
                kwargs={"bid_ocr": bid_ocr},
                name=f"worker-{group}-{i}",
                daemon=True,
            ))
    if not stop.is_set():
        listener = threading.Thread(target=_listen_jobs, args=(session_factory, stop, wakeup),
                                    name="worker-listener", daemon=True)
        listener.start()
    for t in threads:
        t.start()
    while not stop.is_set():
        run_periodic(session_factory)
        stop.wait(periodic_tick_seconds)
    wakeup.notify()
    deadline = time.monotonic() + join_timeout
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    if listener is not None:
        listener.join(max(0.0, deadline - time.monotonic()))


# ---------------------------------------------------------------- 入口


def _handle_signal(signum: int, _frame: object) -> None:
    logger.info("收到停止信号 %s，准备退出", signum)
    _stop.set()


def main() -> None:
    # worker、converter、transcriber 使用不同 uid、同一 spool 组。
    os.umask(0o007)
    setup_logging()
    settings = get_settings()
    if "WORKER_CONCURRENCY" in os.environ:
        logger.warning("已改为 WORKER_REVIEW_CONCURRENCY / WORKER_PARSE_CONCURRENCY")
    # 主密钥缺失或不是 32 字节时拒绝启动（SPEC 17.3、open_questions Q-08）
    check_master_key()
    from app.redaction import ner
    ner.check(load=True)
    from app.embedding import engine
    engine.check(load=True)
    from app.db.session import get_engine
    import app.backup.job  # noqa: F401  导入即注册 backup 处理函数和定时备份检查
    import app.backup.retention  # noqa: F401  导入即注册 retention 处理函数和定时检查
    import app.review.job  # noqa: F401  导入即注册 review 处理函数
    import app.tasks.pipeline  # noqa: F401  导入即注册 parse 处理函数
    import app.laws.job  # noqa: F401  导入即注册 law_import 处理函数
    import app.invoice_oa.job  # noqa: F401  仅注册，现场停点未放行时不排队/不联网
    import app.lawsync.job  # noqa: F401  导入即注册同步与到期检查
    import app.standards.job  # noqa: F401  注册范本向量化
    import app.assistant.job  # noqa: F401  注册助手流式生成
    import app.kb.job  # noqa: F401  注册知识库解析
    import app.parsing.transcribe  # noqa: F401  注册独立转写队列
    import app.assistant.local_translation  # noqa: F401  注册独立翻译队列
    import app.bid.extract  # noqa: F401  注册标书要求清单的脱敏与模型补充
    import app.invoice.job  # noqa: F401  注册发票识别与内存盘定时清除（V36-I-01）
    from app.llm import balance
    register_periodic("model_balance", balance.check, 3600)  # 余额对账：经网关查 DeepSeek、Kimi 余额（V351Q-21）

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    logger.info("worker 启动，版本 %s，审核并发 %s，解析并发 %s，助手并发 %s，标书扫描并发 1，维护并发 1",
                settings.app_version, settings.worker_review_concurrency, settings.worker_parse_concurrency,
                settings.worker_assist_concurrency)
    # 每个审核任务另有最多 CHUNK_PARALLEL 个分段线程各用一个连接（V31-U5F-01）
    from app.review.job import CHUNK_PARALLEL
    # 标书扫描另有一个按项目持有的咨询锁连接。
    pool_size = settings.worker_review_concurrency * (1 + CHUNK_PARALLEL) + settings.worker_parse_concurrency + settings.worker_assist_concurrency + settings.worker_transcribe_concurrency + 5
    factory = sessionmaker(bind=get_engine(pool_size=pool_size, max_overflow=pool_size), expire_on_commit=False)
    with factory() as db:
        # 只有一个 worker 容器：启动时仍为 running 的任务都是上次退出时中断的，立即按心跳超时规则处理，
        # 不再等 15 分钟（V31Q-113）。助手回复照旧记为中断，审核与转写重新入队。
        n = jobs.requeue_stale(db, stale_after=timedelta(0))
        if n:
            logger.warning("上次退出时中断的任务 %s 个，已按次数重新入队或置为失败", n)
        app.laws.job.enqueue_embed(db)
        db.commit()
    run_worker(factory, _stop, review_concurrency=settings.worker_review_concurrency,
               parse_concurrency=settings.worker_parse_concurrency, assist_concurrency=settings.worker_assist_concurrency,
               transcribe_concurrency=settings.worker_transcribe_concurrency)
    logger.info("worker 已退出")


if __name__ == "__main__":
    # 以 python -m app.worker 启动时，本文件作为 __main__ 运行，而处理函数模块导入的是 app.worker，
    # 两者是不同的模块对象。转交给 app.worker 的 main，保证 HANDLERS 和停止信号是同一份。
    from app.worker import main as _main

    _main()
