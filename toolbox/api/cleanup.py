"""匿名工具箱临时文件清理管理器。

职责：
1. 启动时清空内存盘无主残留，先清理再接单。
2. 下载完成、断流、取消、超时、失败均走同一清理入口：先发停止信号，再删目录与内存口令。
3. 每 30 秒兜底巡检，异常残留 60 秒内回收。
4. 若发生无法删除的底层异常，标记 degraded=True，暂停接单，防止残留堆积。
"""
from __future__ import annotations

import logging
import os
import shutil
import stat
import time
from pathlib import Path
from typing import Callable, Iterable

logger = logging.getLogger("toolbox.cleanup")

SUBDIRS = ("in", "work", "ready", "ipc")


class CleanupManager:
    """管理专用内存盘上的任务目录生命周期。"""

    def __init__(
        self,
        spool_dir: Path,
        orphan_max_age_seconds: int = 60,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.spool_dir = Path(spool_dir)
        self.orphan_max_age_seconds = orphan_max_age_seconds
        self._clock = clock
        self._degraded = False
        self._last_error: str | None = None

    @property
    def degraded(self) -> bool:
        return self._degraded

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def ensure_dirs(self) -> None:
        self.spool_dir.mkdir(parents=True, exist_ok=True)
        for sub in SUBDIRS:
            p = self.spool_dir / sub
            p.mkdir(exist_ok=True)
            try:
                if stat.S_IMODE(p.stat().st_mode) != 0o2770:
                    p.chmod(0o2770)
            except OSError:
                # Windows 本地测试环境无 POSIX 权限位时忽略 chmod
                pass

    def _safe_remove(self, target: Path) -> bool:
        """安全删除文件或目录，不跟随符号链接。返回是否清理干净。"""
        if not target.exists() and not target.is_symlink():
            return True
        try:
            if target.is_symlink() or target.is_file():
                target.unlink(missing_ok=True)
            else:
                shutil.rmtree(target)
            return True
        except FileNotFoundError:
            return True
        except OSError as exc:
            self._degraded = True
            self._last_error = type(exc).__name__
            logger.error("cleanup_failed target_kind=%s err=%s", target.parent.name, type(exc).__name__)
            return False

    def startup_purge(self) -> bool:
        """服务启动时先清空所有历史无主文件，再允许接单。"""
        self.ensure_dirs()
        all_ok = True
        for sub in ("in", "work", "ready"):
            base = self.spool_dir / sub
            try:
                entries = list(base.iterdir())
            except OSError as exc:
                self._degraded = True
                self._last_error = type(exc).__name__
                logger.error("startup_purge_list_failed dir=%s err=%s", sub, type(exc).__name__)
                return False
            for entry in entries:
                if not self._safe_remove(entry):
                    all_ok = False
        if all_ok:
            self._degraded = False
            self._last_error = None
        return all_ok

    def purge_job_inputs(self, job_id: str) -> bool:
        """结果就绪后立即销毁原件和中间文件，仅保留 ready/{job_id} 待取。"""
        ok = True
        for target in (
            self.spool_dir / "in" / job_id,
            self.spool_dir / "in" / f"{job_id}.tmp",
            self.spool_dir / "work" / job_id,
        ):
            if not self._safe_remove(target):
                ok = False
        return ok

    def cleanup_job(
        self,
        job_id: str,
        cancel_callback: Callable[[str], None] | None = None,
    ) -> bool:
        """统一清理入口：先停止生成与撤销口令，再销毁所有相关目录。"""
        if cancel_callback is not None:
            try:
                cancel_callback(job_id)
            except Exception as exc:
                logger.warning("cancel_callback_error job=%s err=%s", job_id[:8], type(exc).__name__)

        targets = [
            self.spool_dir / "in" / job_id,
            self.spool_dir / "in" / f"{job_id}.tmp",
            self.spool_dir / "in" / f"{job_id}.cancel",
            self.spool_dir / "work" / job_id,
            self.spool_dir / "ready" / job_id,
            self.spool_dir / "ready" / f"{job_id}.tmp",
        ]
        all_ok = True
        for target in targets:
            if not self._safe_remove(target):
                all_ok = False
        return all_ok

    def sweep_orphans(self, active_job_ids: Iterable[str]) -> bool:
        """每 30 秒兜底巡检，回收超过 60 秒的无主残留。"""
        active = set(active_job_ids)
        now = self._clock()
        all_ok = True
        for sub in ("in", "work", "ready"):
            base = self.spool_dir / sub
            if not base.exists():
                continue
            try:
                entries = list(os.scandir(base))
            except OSError as exc:
                self._degraded = True
                self._last_error = type(exc).__name__
                return False
            for entry in entries:
                stem = entry.name.split(".", 1)[0]
                if stem in active:
                    continue
                try:
                    age = now - entry.stat(follow_symlinks=False).st_mtime
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    self._degraded = True
                    self._last_error = type(exc).__name__
                    all_ok = False
                    continue
                if age >= self.orphan_max_age_seconds:
                    if not self._safe_remove(Path(entry.path)):
                        all_ok = False
        if all_ok:
            self._degraded = False
            self._last_error = None
        return all_ok

    def disk_usage_bytes(self) -> int:
        """统计当前内存盘 in/work/ready 占用字节数。"""
        total = 0
        for sub in ("in", "work", "ready"):
            base = self.spool_dir / sub
            if not base.exists():
                continue
            for root, _, files in os.walk(base):
                for name in files:
                    try:
                        total += os.lstat(os.path.join(root, name)).st_size
                    except OSError:
                        pass
        return total
