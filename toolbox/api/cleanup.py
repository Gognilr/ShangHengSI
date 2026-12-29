"""匿名工具箱临时文件清理管理器。

职责：
1. 启动时清空内存盘无主残留（覆盖 API 私有待取区、PDF 区、Office 区与 OCR 区），先清理再接单。
2. 明确区分取消信号发出与清理完成：处理中任务先写取消标记，待执行端停止后再销毁各区目录与取消标记，
   绝不在执行端未停前删除取消标记或谎报清理成功。
3. 每 30 秒兜底巡检，异常残留 60 秒内回收。
4. 若发生无法删除的底层异常，标记 degraded=True，暂停接收服务端任务，防止残留堆积；
   后续重试清理成功后自动恢复。
"""
from __future__ import annotations

import logging
import os
import shutil
import stat
import time
from pathlib import Path
from typing import Callable, Iterable, Mapping

logger = logging.getLogger("toolbox.cleanup")

SUBDIRS = ("in", "work", "ready", "ipc")
# 供 TB2-02（office）与 TB2-03（ocr）独立接入的引擎隔离收发子目录
ENGINE_SUBROOTS = ("pdf", "office", "ocr", "api")


class CleanupManager:
    """管理专用内存盘上的任务目录生命周期（支持独立引擎分区卷与单目录测试模式）。"""

    def __init__(
        self,
        spool_dir: Path,
        orphan_max_age_seconds: int = 60,
        clock: Callable[[], float] = time.time,
        engine_subroots: Iterable[str] = ENGINE_SUBROOTS,
        zone_dirs: Mapping[str, Path] | None = None,
    ) -> None:
        self.spool_dir = Path(spool_dir)
        self.orphan_max_age_seconds = orphan_max_age_seconds
        self._clock = clock
        self._engine_subroots = tuple(engine_subroots)
        self._explicit_zones: dict[str, Path] = {
            k: Path(v) for k, v in (zone_dirs or {}).items()
        }
        self._degraded = False
        self._last_error: str | None = None

    @property
    def degraded(self) -> bool:
        return self._degraded

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def api_ready_root(self) -> Path:
        """返回 API 私有待取区根目录（配置独立 api 分区时使用之，否则回退主 spool_dir）。"""
        if "api" in self._explicit_zones:
            return self._explicit_zones["api"]
        return self.spool_dir

    def _zone_roots(self, *, include_missing_engines: bool = False) -> list[Path]:
        roots: list[Path] = []
        seen: set[Path] = set()

        def _add(p: Path) -> None:
            resolved = p
            if resolved not in seen:
                seen.add(resolved)
                roots.append(resolved)

        if self._explicit_zones:
            for p in self._explicit_zones.values():
                if include_missing_engines or p.exists():
                    _add(p)
        # 兼容单目录模式（测试或过渡期根卷）
        if include_missing_engines or self.spool_dir.exists():
            _add(self.spool_dir)
        for name in self._engine_subroots:
            sub = self.spool_dir / name
            if include_missing_engines or sub.exists():
                _add(sub)
        return roots

    def engine_zone_roots(self) -> list[Path]:
        """仅返回处理引擎工作区（不含 API 私有待取区）。"""
        api_root = self._explicit_zones.get("api")
        return [r for r in self._zone_roots() if api_root is None or r != api_root]

    def ensure_dirs(self) -> None:
        if not self._explicit_zones:
            self.spool_dir.mkdir(parents=True, exist_ok=True)
            for sub in SUBDIRS:
                p = self.spool_dir / sub
                p.mkdir(exist_ok=True)
                try:
                    if stat.S_IMODE(p.stat().st_mode) != 0o2770:
                        p.chmod(0o2770)
                except OSError:
                    pass
            return

        for name, root in self._explicit_zones.items():
            if not root.exists():
                try:
                    root.mkdir(parents=True, exist_ok=True)
                except OSError:
                    # 只读根文件系统下未挂载的可选引擎分片（例如单独启 PDF 时未叠加 office/ocr 卷）直接跳过
                    if name in ("office", "ocr"):
                        continue
                    raise
            subs = ("ready", "work") if name == "api" else SUBDIRS
            for sub in subs:
                p = root / sub
                try:
                    p.mkdir(exist_ok=True)
                except OSError:
                    if name in ("office", "ocr"):
                        break
                    raise
                try:
                    mode = 0o0700 if name == "api" else 0o2770
                    if stat.S_IMODE(p.stat().st_mode) != mode:
                        p.chmod(mode)
                except OSError:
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
        for root in self._zone_roots():
            for sub in ("in", "work", "ready"):
                base = root / sub
                if not base.exists():
                    continue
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

    def has_active_work(self, job_id: str) -> bool:
        """检查任一引擎区是否仍有正在运行的 work/{job_id} 目录。"""
        for root in self.engine_zone_roots():
            if (root / "work" / job_id).exists():
                return True
        return False

    def has_cancel_ack(self, job_id: str) -> bool:
        """检查执行端是否已写出取消停止确认标记 ready/{job_id}.cancelled。"""
        for root in self.engine_zone_roots():
            if (root / "ready" / f"{job_id}.cancelled").is_file():
                return True
        return False

    def has_any_job_artifacts(self, job_id: str) -> bool:
        """检查所有区域内是否仍存在与该任务相关的任何文件或目录。"""
        for root in self._zone_roots():
            for target in (
                root / "in" / job_id,
                root / "in" / f"{job_id}.tmp",
                root / "in" / f"{job_id}.cancel",
                root / "work" / job_id,
                root / "ready" / job_id,
                root / "ready" / f"{job_id}.tmp",
                root / "ready" / f"{job_id}.cancelled",
            ):
                if target.exists() or target.is_symlink():
                    return True
        return False

    def purge_job_inputs(self, job_id: str, *, include_engine_ready: bool = False) -> bool:
        """结果就绪后销毁各区原件和中间工作目录；若结果已迁入 API 私有区，可一并清空引擎 ready。"""
        ok = True
        api_root = self._explicit_zones.get("api")
        for root in self._zone_roots():
            targets = [
                root / "in" / job_id,
                root / "in" / f"{job_id}.tmp",
                root / "work" / job_id,
            ]
            if include_engine_ready and (api_root is not None and root != api_root):
                targets.extend(
                    [
                        root / "ready" / job_id,
                        root / "ready" / f"{job_id}.tmp",
                        root / "ready" / f"{job_id}.cancelled",
                    ]
                )
            for target in targets:
                if not self._safe_remove(target):
                    ok = False
        return ok

    def cleanup_job(
        self,
        job_id: str,
        cancel_callback: Callable[[str], None] | None = None,
        *,
        remove_cancel_marker: bool = True,
    ) -> bool:
        """统一清理入口：可选先发停止信号，再销毁所有区域内任务目录。

        注意：当执行端仍在运行时，调用方应传 remove_cancel_marker=False 或先等待执行端停止，
        避免取消标记被提前删除导致执行端感知不到取消请求。
        """
        if cancel_callback is not None:
            try:
                cancel_callback(job_id)
            except Exception as exc:
                logger.warning("cancel_callback_error job=%s err=%s", job_id[:8], type(exc).__name__)

        all_ok = True
        for root in self._zone_roots():
            targets = [
                root / "in" / job_id,
                root / "in" / f"{job_id}.tmp",
                root / "work" / job_id,
                root / "ready" / job_id,
                root / "ready" / f"{job_id}.tmp",
                root / "ready" / f"{job_id}.cancelled",
            ]
            if remove_cancel_marker:
                targets.append(root / "in" / f"{job_id}.cancel")
            for target in targets:
                if not self._safe_remove(target):
                    all_ok = False
        return all_ok

    def try_clear_degraded(self) -> None:
        """在确认所有区可读可写且恢复清理后，解除降级标记。"""
        if not self._degraded:
            return
        self._degraded = False
        self._last_error = None

    def sweep_orphans(self, active_job_ids: Iterable[str]) -> bool:
        """每 30 秒兜底巡检，回收超过 60 秒的无主残留。"""
        active = set(active_job_ids)
        now = self._clock()
        all_ok = True
        for root in self._zone_roots():
            for sub in ("in", "work", "ready"):
                base = root / sub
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

    @staticmethod
    def _dir_bytes(base: Path) -> int:
        if not base.exists():
            return 0
        total = 0
        for walk_root, _, files in os.walk(base):
            for name in files:
                try:
                    total += os.lstat(os.path.join(walk_root, name)).st_size
                except OSError:
                    pass
        return total

    def disk_usage_breakdown(self, ready_job_ids: Iterable[str] = ()) -> tuple[int, int, int]:
        """统计 (总占用字节, 待取槽占用字节, 运行区占用字节)。"""
        ready_set = set(ready_job_ids)
        total = 0
        ready_bytes = 0
        for root in self._zone_roots():
            for sub in ("in", "work", "ready"):
                base = root / sub
                if not base.exists():
                    continue
                if sub == "ready" and ready_set:
                    try:
                        for entry in os.scandir(base):
                            b = self._dir_bytes(Path(entry.path)) if entry.is_dir(follow_symlinks=False) else (
                                entry.stat(follow_symlinks=False).st_size
                            )
                            total += b
                            if entry.name in ready_set:
                                ready_bytes += b
                    except OSError:
                        pass
                else:
                    total += self._dir_bytes(base)
        run_bytes = max(0, total - ready_bytes)
        return total, ready_bytes, run_bytes

    def disk_usage_bytes(self) -> int:
        """统计当前内存盘所有区 in/work/ready 占用总字节数。"""
        total, _, _ = self.disk_usage_breakdown()
        return total
