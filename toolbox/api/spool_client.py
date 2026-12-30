"""与断网处理容器交互的内存盘客户端、多引擎注册表与口令 Unix Socket 代理。

设计约束：
- 非敏感文件与白名单参数经共享内存盘 /spool（或各引擎独立子区 /spool/office、/spool/ocr）
  按 manifest v2 交换，先写 .tmp 再原子改名。
- 口令绝不写入任何文件或日志，仅保存在本进程内存，通过 /spool/ipc/secret.sock
  由断网 PDF 适配器凭一次性 nonce 取走即焚。
- 预留 Office（TB2-02）与 OCR（TB2-03）引擎接入契约，未安装时明确回报 installed=False。
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import shutil
import socket
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol


MANIFEST_SCHEMA_VERSION = 2


@dataclass(frozen=True)
class ExecutionResult:
    """引擎适配器返回的标准执行结果（兼容 v1 与 v2 manifest）。"""

    ok: bool
    output_path: Path | None = None
    output_mime: str = ""
    output_extension: str = ""
    output_bytes: int = 0
    page_count: int | None = None
    item_count: int | None = None
    warnings: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    error_code: str = ""
    error_message: str = ""
    file_index: int | None = None
    page_number: int | None = None


class EngineExecutor(Protocol):
    """引擎执行器统一协议（PDF / Office / OCR 共用，测试可注入替身）。"""

    def is_healthy(self) -> bool: ...

    def submit(
        self,
        job_id: str,
        operation: str,
        params: dict[str, Any],
        files: list[tuple[str, bytes]],
        secrets_payload: dict[str, str] | None,
    ) -> None: ...

    def poll(self, job_id: str) -> ExecutionResult | None: ...

    def cancel(self, job_id: str) -> None: ...


# 向后兼容旧类型名
PdfExecutor = EngineExecutor


class SecretBroker:
    """仅存内存的一次性口令分发器，通过 Unix Domain Socket 向 PDF 适配器交付。"""

    def __init__(
        self,
        socket_path: Path,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.socket_path = Path(socket_path)
        self._clock = clock
        self._lock = threading.Lock()
        self._store: dict[str, tuple[str, dict[str, str], float]] = {}
        self._server_sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    def put(self, job_id: str, payload: dict[str, str], ttl_seconds: int = 240) -> str:
        nonce = secrets.token_urlsafe(24)
        expires_at = self._clock() + ttl_seconds
        with self._lock:
            self._store[job_id] = (nonce, dict(payload), expires_at)
        return nonce

    def pop(self, job_id: str, nonce: str) -> dict[str, str] | None:
        now = self._clock()
        with self._lock:
            item = self._store.get(job_id)
            if item is None:
                return None
            expected_nonce, payload, expires_at = item
            if now > expires_at:
                self._store.pop(job_id, None)
                return None
            if not hmac.compare_digest(expected_nonce, nonce):
                return None
            self._store.pop(job_id, None)
            return payload

    def revoke(self, job_id: str) -> None:
        with self._lock:
            self._store.pop(job_id, None)

    def purge_expired(self) -> None:
        now = self._clock()
        with self._lock:
            expired = [jid for jid, (_, _, exp) in self._store.items() if now > exp]
            for jid in expired:
                self._store.pop(jid, None)

    def start(self) -> None:
        """启动 Unix Domain Socket 监听线程（仅 POSIX 环境）。"""
        if not hasattr(socket, "AF_UNIX"):
            return
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists():
            self.socket_path.unlink(missing_ok=True)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self.socket_path))
        try:
            os.chmod(self.socket_path, 0o660)
        except OSError:
            pass
        sock.listen(8)
        sock.settimeout(0.5)
        self._server_sock = sock
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._serve_loop, name="toolbox-secret-broker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self.socket_path.exists():
            try:
                self.socket_path.unlink(missing_ok=True)
            except OSError:
                pass
        with self._lock:
            self._store.clear()

    def _serve_loop(self) -> None:
        assert self._server_sock is not None
        while not self._stop_event.is_set():
            try:
                conn, _ = self._server_sock.accept()
            except socket.timeout:
                self.purge_expired()
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(2.0)
                try:
                    raw = conn.recv(4096)
                    req = json.loads(raw.decode("utf-8"))
                    job_id = str(req.get("job_id", ""))
                    nonce = str(req.get("nonce", ""))
                    payload = self.pop(job_id, nonce)
                    if payload is None:
                        resp = {"ok": False}
                    else:
                        resp = {"ok": True, "secrets": payload}
                    conn.sendall(json.dumps(resp).encode("utf-8"))
                except Exception:
                    try:
                        conn.sendall(b'{"ok":false}')
                    except OSError:
                        pass


class SpoolEngineClient:
    """基于共享内存盘与断网处理容器异步交换任务的通用客户端（Manifest v2）。"""

    ALIVE_FILENAME = "worker.alive"
    ALIVE_MAX_AGE = 30.0
    ENGINE_NAME = "generic"

    def __init__(
        self,
        spool_dir: Path,
        *,
        engine_name: str | None = None,
        subroot: str | None = None,
        zone_dir: Path | None = None,
        alive_filename: str | None = None,
        secret_broker: SecretBroker | None = None,
        clock: Callable[[], float] = time.time,
        installed: bool = True,
    ) -> None:
        self.spool_dir = Path(spool_dir)
        self.engine_name = engine_name or self.ENGINE_NAME
        self.subroot = subroot
        if zone_dir is not None:
            self.zone_dir = Path(zone_dir)
        else:
            self.zone_dir = self.spool_dir / subroot if subroot else self.spool_dir
        self.alive_filename = alive_filename or self.ALIVE_FILENAME
        self.secret_broker = secret_broker
        self._clock = clock
        self.installed = installed

    def is_installed(self) -> bool:
        return self.installed

    def is_healthy(self) -> bool:
        if not self.installed:
            return False
        alive = self.zone_dir / self.alive_filename
        try:
            age = self._clock() - alive.stat().st_mtime
        except OSError:
            return False
        return age <= self.ALIVE_MAX_AGE

    def submit(
        self,
        job_id: str,
        operation: str,
        params: dict[str, Any],
        files: list[tuple[str, bytes]],
        secrets_payload: dict[str, str] | None,
        *,
        step: int = 1,
        remaining_seconds: float = 180,
        deadline_monotonic: float | None = None,
        max_output_bytes: int = 100 * 1024 * 1024,
        max_temp_bytes: int | None = None,
    ) -> None:
        started = time.monotonic()
        deadline = min(started + remaining_seconds, deadline_monotonic or started + remaining_seconds)
        if deadline <= started:
            raise TimeoutError
        file_bytes = sum(len(b) for _, b in files)
        if max_output_bytes <= 0 or (max_temp_bytes is not None and file_bytes >= max_temp_bytes):
            raise BufferError
        tmp_dir = self.zone_dir / "in" / f"{job_id}.tmp"
        final_dir = self.zone_dir / "in" / job_id
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(tmp_dir, 0o2770)
        except OSError:
            pass

        manifest_files: list[dict[str, Any]] = []
        for idx, (ext, content) in enumerate(files):
            if time.monotonic() >= deadline:
                raise TimeoutError
            safe_ext = "".join(ch for ch in ext.lower() if ch.isalnum() or ch == ".")
            if not safe_ext.startswith("."):
                safe_ext = f".{safe_ext}" if safe_ext else ".bin"
            # 落入内存盘只使用序号文件名，绝不写入用户原始文件名
            stored_name = f"input_{idx:02d}{safe_ext}"
            (tmp_dir / stored_name).write_bytes(content)
            manifest_files.append(
                {
                    "index": idx,
                    "filename": stored_name,
                    "bytes": len(content),
                }
            )

        budget_obj: dict[str, Any] = {
            "remaining_seconds": deadline - time.monotonic(),
            "deadline_monotonic": deadline,
            "max_output_bytes": max_output_bytes,
        }
        if max_temp_bytes is not None:
            budget_obj["max_temp_bytes"] = max_temp_bytes

        secret_nonce: str | None = None
        if secrets_payload and self.secret_broker is not None:
            secret_nonce = self.secret_broker.put(job_id, secrets_payload)

        manifest = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "job_id": job_id,
            "step": step,
            "engine": self.engine_name,
            "operation": operation,
            "params": params,
            "files": manifest_files,
            "budget": budget_obj,
            "has_secret": bool(secret_nonce),
            "secret_nonce": secret_nonce,
        }
        try:
            payload = json.dumps(manifest, ensure_ascii=False).encode()
            if max_temp_bytes is not None:
                remaining = max_temp_bytes - file_bytes - len(payload)
                if remaining <= 0:
                    raise BufferError
                if remaining < max_output_bytes:
                    budget_obj["max_output_bytes"] = remaining
                    payload = json.dumps(manifest, ensure_ascii=False).encode()
            (tmp_dir / "job.json").write_bytes(payload)
            if time.monotonic() >= deadline:
                raise TimeoutError
            # 原子改名交接，处理容器只消费不带 .tmp 后缀的目录
            tmp_dir.rename(final_dir)
        except Exception:
            if secret_nonce and self.secret_broker is not None:
                self.secret_broker.revoke(job_id)
            raise

    def _receipt(self, job_id: str, step: int) -> dict[str, Any] | None:
        # v2 的旧 Office/OCR 不回写 step。每步独立随机 ID，必须从本次派发区和
        # 对应 ID 读取，显式带回的任务、引擎和步骤也必须全部相符。
        meta_path = self.zone_dir / "ready" / job_id / "result.json"
        if not meta_path.is_file():
            return None
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (not isinstance(data, dict) or type(data.get("ok")) is not bool
                or data.get("job_id", job_id) != job_id or data.get("step", step) != step
                or data.get("engine", self.engine_name) != self.engine_name):
            return None
        return data

    def poll(self, job_id: str, *, step: int = 1) -> ExecutionResult | None:
        data = self._receipt(job_id, step)
        if data is None or (self.zone_dir / "work" / job_id).exists():
            return None

        raw_warnings = data.get("warnings")
        warnings: tuple[dict[str, Any], ...] = ()
        if isinstance(raw_warnings, list):
            warnings = tuple(w for w in raw_warnings if isinstance(w, dict))

        if data.get("ok"):
            out_name = str(data.get("output_filename", ""))
            # 防路径穿越，仅允许当前目录内的普通文件名
            if not out_name or "/" in out_name or "\\" in out_name or out_name in (".", ".."):
                return ExecutionResult(
                    ok=False,
                    error_code="processing_failed",
                    error_message="处理结果异常，请重试。",
                )
            out_path = self.zone_dir / "ready" / job_id / out_name
            if not out_path.is_file():
                return ExecutionResult(
                    ok=False,
                    error_code="processing_failed",
                    error_message="处理结果不可用，请重新提交。",
                )
            return ExecutionResult(
                ok=True,
                output_path=out_path,
                output_mime=str(data.get("output_mime", "application/octet-stream")),
                output_extension=str(data.get("output_extension", ".bin")),
                output_bytes=int(data.get("output_bytes", out_path.stat().st_size)),
                page_count=data.get("page_count"),
                item_count=data.get("item_count"),
                warnings=warnings,
            )

        return ExecutionResult(
            ok=False,
            error_code=str(data.get("error_code", "processing_failed")),
            error_message=str(data.get("error_message", "文件处理失败，请检查文件后重试。")),
            file_index=data.get("file_index"),
            page_number=data.get("page_number"),
        )

    def withdraw_unclaimed(self, job_id: str) -> bool:
        """与执行器领取互斥。只有改名成功才算撤回。"""
        inbox = self.zone_dir / "in"
        try:
            (inbox / job_id).rename(inbox / f"{job_id}.tmp")
            return True
        except FileNotFoundError:
            return False

    def stop_confirmed(self, job_id: str, step: int) -> bool:
        """未领取时原子撤回。已领取后等本步骤的停机确认或已完成回执。"""
        if self.secret_broker is not None:
            self.secret_broker.revoke(job_id)
        if self.withdraw_unclaimed(job_id):
            return True
        self.cancel(job_id)
        if (self.zone_dir / "work" / job_id).exists():
            return False
        ack = self.zone_dir / "ready" / f"{job_id}.cancelled"
        return ack.is_file() or self._receipt(job_id, step) is not None

    def cancel(self, job_id: str) -> None:
        if self.secret_broker is not None:
            self.secret_broker.revoke(job_id)
        cancel_marker = self.zone_dir / "in" / f"{job_id}.cancel"
        if not cancel_marker.is_file():
            cancel_marker.write_text("cancel", encoding="utf-8")

    def request_stop_probe(self, probe: str) -> None:
        """仅供丢失回执的串行引擎恢复：先放取消信号，再放无文件、无操作的空目录。

        三引擎均在读取清单前应答取消。只有退出上一步、回到收件循环的同一
        引擎才能应答该随机编号，不要求执行端新增接口或重新处理原件。
        """
        self.cancel(probe)
        (self.zone_dir / "in" / probe).mkdir()

    def probe_queued(self, probe: str) -> bool:
        return (self.zone_dir / "in" / probe).exists()

    def probe_acknowledged(self, probe: str) -> bool:
        return ((self.zone_dir / "ready" / f"{probe}.cancelled").is_file()
                and not self.probe_queued(probe)
                and not (self.zone_dir / "work" / probe).exists())


class SpoolPdfClient(SpoolEngineClient):
    """PDF 专用断网容器客户端（支持独立分区 /spool/pdf 与旧路径 /spool）。"""

    ALIVE_FILENAME = "pdf-adapter.alive"
    ALIVE_MAX_AGE = 30.0
    ENGINE_NAME = "pdf"

    def __init__(
        self,
        spool_dir: Path,
        secret_broker: SecretBroker,
        clock: Callable[[], float] = time.time,
        zone_dir: Path | None = None,
    ) -> None:
        super().__init__(
            spool_dir=spool_dir,
            engine_name="pdf",
            subroot=None,
            zone_dir=zone_dir,
            alive_filename=self.ALIVE_FILENAME,
            secret_broker=secret_broker,
            clock=clock,
            installed=True,
        )


def resolve_spool_zones(spool_dir: Path) -> dict[str, Path]:
    """解析各引擎与 API 私有分区路径（显式环境变量优先，测试单目录自动兼容）。"""
    base = Path(spool_dir)
    pdf_env = os.environ.get("TOOLBOX_PDF_SPOOL_DIR", "").strip()
    office_env = os.environ.get("TOOLBOX_OFFICE_SPOOL_DIR", "").strip()
    ocr_env = os.environ.get("TOOLBOX_OCR_SPOOL_DIR", "").strip()
    api_env = os.environ.get("TOOLBOX_API_SPOOL_DIR", "").strip()

    zones: dict[str, Path] = {}
    if pdf_env:
        zones["pdf"] = Path(pdf_env)
    if office_env:
        zones["office"] = Path(office_env)
    if ocr_env:
        zones["ocr"] = Path(ocr_env)
    if api_env:
        zones["api"] = Path(api_env)

    # 若未配置任何独立分区环境变量，则沿用单目录模式（测试兼容）
    if not zones:
        return {}

    zones.setdefault("pdf", base)
    zones.setdefault("office", base / "office")
    zones.setdefault("ocr", base / "ocr")
    zones.setdefault("api", base / "api")
    return zones


def build_default_engine_clients(
    spool_dir: Path,
    secret_broker: SecretBroker,
    *,
    pdf_executor: EngineExecutor | None = None,
    clock: Callable[[], float] = time.time,
    zone_dirs: dict[str, Path] | None = None,
) -> dict[str, EngineExecutor]:
    """构建三引擎客户端映射；Office 与 OCR 仅在对应环境变量显式启用时标记为已安装。"""
    office_enabled = os.environ.get("TOOLBOX_OFFICE_ENABLED", "0") == "1"
    ocr_enabled = os.environ.get("TOOLBOX_OCR_ENABLED", "0") == "1"
    z = zone_dirs or {}
    return {
        "pdf": pdf_executor
        or SpoolPdfClient(
            spool_dir=spool_dir,
            secret_broker=secret_broker,
            clock=clock,
            zone_dir=z.get("pdf"),
        ),
        "office": SpoolEngineClient(
            spool_dir=spool_dir,
            engine_name="office",
            subroot=None if "office" in z else "office",
            zone_dir=z.get("office"),
            alive_filename="office-worker.alive",
            clock=clock,
            installed=office_enabled,
        ),
        "ocr": SpoolEngineClient(
            spool_dir=spool_dir,
            engine_name="ocr",
            subroot=None if "ocr" in z else "ocr",
            zone_dir=z.get("ocr"),
            alive_filename="ocr-worker.alive",
            clock=clock,
            installed=ocr_enabled,
        ),
    }
