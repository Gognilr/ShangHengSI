"""读取环境变量与密钥文件（SPEC 20.3）。

本模块只负责读取，不校验密钥内容：主密钥必须恰好 32 字节的检查在 M1-04 的 security/crypto.py。
"""
import logging
import os
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        # 不在消息中带出取值，避免泄露
        raise RuntimeError(f"环境变量 {name} 必须是整数") from None


def _concurrency_env(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        raise RuntimeError(f"环境变量 {name} 必须是 1～32 的整数") from None
    if not 1 <= value <= 32:
        raise RuntimeError(f"环境变量 {name} 必须是 1～32 的整数")
    return value


@dataclass(frozen=True)
class Settings:
    database_url: str
    master_key_file: str
    backup_password_file: str
    files_dir: str
    backup_dir: str
    ocr_model_dir: str
    worker_review_concurrency: int
    worker_parse_concurrency: int
    tz: str
    max_upload_mb: int
    app_version: str
    convert_spool_dir: str
    max_audio_mb: int = 500
    lawsync_proxy: str = ""
    worker_assist_concurrency: int = 4
    worker_transcribe_concurrency: int = 1
    invoice_mem_dir: str = "/invoice_mem"  # 发票管家的内存盘（V36-I-01），只挂给 app 与 worker

    temp_files_dir: str = "/data/temp-files"  # app/worker 共享的磁盘加密临时卷，不属于长期原件或备份


def _temp_root() -> str:
    raw = os.environ.get("TEMP_FILES_DIR", "/data/temp-files")
    if not raw or not Path(raw).is_absolute():
        raise RuntimeError("TEMP_FILES_DIR 必须是独立磁盘目录的绝对路径")
    root = Path(raw).resolve()
    others = (os.environ.get("FILES_DIR", "/data/files"), os.environ.get("BACKUP_DIR", "/backup"),
              os.environ.get("CONVERT_SPOOL_DIR", "/spool"), os.environ.get("INVOICE_MEM_DIR", "/invoice_mem"),
              "/dev/shm")
    for other in others:
        path = Path(other).resolve()
        if root.is_relative_to(path) or path.is_relative_to(root):
            raise RuntimeError("TEMP_FILES_DIR 不得与长期原件、备份或内存暂存目录重叠")
    # Linux 容器允许任意位置挂载 tmpfs；仅排除 /spool 仍可能把大原件误放到内存盘。
    mountinfo = Path("/proc/self/mountinfo")
    if mountinfo.is_file():
        best = (-1, "")
        with mountinfo.open(encoding="utf-8", errors="surrogateescape") as rows:
            for row in rows:
                before, sep, after = row.partition(" - ")
                if not sep:
                    continue
                parts = before.split()
                if len(parts) < 5:
                    continue
                mount = Path(parts[4].replace(r"\040", " ").replace(r"\011", "\t")
                             .replace(r"\012", "\n").replace(r"\134", "\\"))
                if root.is_relative_to(mount) and len(mount.parts) >= best[0]:
                    best = len(mount.parts), after.split()[0]
        if best[1] in {"tmpfs", "ramfs"}:
            raise RuntimeError("TEMP_FILES_DIR 不能是内存盘，请使用独立磁盘卷")
    return str(root)


def load_settings() -> Settings:
    """从环境变量构造配置。缺省值见 SPEC 20.3；连接串和密钥路径缺省为空，使用处负责检查。"""
    return Settings(
        database_url=os.environ.get("DATABASE_URL", ""),
        master_key_file=os.environ.get("APP_MASTER_KEY_FILE", ""),
        backup_password_file=os.environ.get("BACKUP_PASSWORD_FILE", ""),
        files_dir=os.environ.get("FILES_DIR", "/data/files"),
        temp_files_dir=_temp_root(),
        backup_dir=os.environ.get("BACKUP_DIR", "/backup"),
        ocr_model_dir=os.environ.get("OCR_MODEL_DIR", ""),
        worker_review_concurrency=_concurrency_env("WORKER_REVIEW_CONCURRENCY", 8),
        worker_parse_concurrency=_concurrency_env("WORKER_PARSE_CONCURRENCY", 2),
        worker_assist_concurrency=_concurrency_env("WORKER_ASSIST_CONCURRENCY", 4),
        worker_transcribe_concurrency=_concurrency_env("WORKER_TRANSCRIBE_CONCURRENCY", 1),
        tz=os.environ.get("TZ", "Asia/Shanghai"),
        max_audio_mb=_int_env("MAX_AUDIO_MB", 500),
        max_upload_mb=_int_env("MAX_UPLOAD_MB", 30),
        app_version=os.environ.get("APP_VERSION", "dev"),
        convert_spool_dir=os.environ.get("CONVERT_SPOOL_DIR", "/spool"),
        lawsync_proxy=os.environ.get("LAWSYNC_PROXY", ""),
        invoice_mem_dir=os.environ.get("INVOICE_MEM_DIR", "/invoice_mem"),
    )


@lru_cache
def get_settings() -> Settings:
    return load_settings()


def read_secret_file(path: str) -> bytes:
    """读取密钥文件的原始字节。路径为空或文件不存在时抛出不含内容的错误。"""
    if not path:
        raise RuntimeError("未配置密钥文件路径")
    p = Path(path)
    if not p.is_file():
        raise RuntimeError(f"密钥文件不存在：{path}")
    return p.read_bytes()


# 可能在日志中带出文档内容、SQL 参数或完整堆栈的第三方库
_CONTENT_LOGGERS = (
    "pdfminer", "pdfplumber", "pypdfium2", "PIL", "openpyxl", "docx",
    "python_multipart", "multipart", "httpx", "httpcore",
    "sqlalchemy.engine", "sqlalchemy.pool", "uvicorn.error",
)


class _SafeLogFilter(logging.Filter):
    """阻止堆栈、嵌套异常与密钥片段写入标准输出日志（PRD-A03 / P2-03）。"""

    _SECRET_RE = None

    @classmethod
    def _pattern(cls):
        if cls._SECRET_RE is None:
            import re
            cls._SECRET_RE = re.compile(
                r"(?:Bearer\s+[A-Za-z0-9._\-]{6,}|\b(?:sk|key|token)-[A-Za-z0-9_\-]{6,})",
                re.IGNORECASE,
            )
        return cls._SECRET_RE

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info:
            exc_type = record.exc_info[0]
            exc_name = exc_type.__name__ if exc_type is not None else "Exception"
            record.exc_info = None
            record.exc_text = None
            record.msg = f"{record.getMessage()} [{exc_name}]"
            record.args = ()
        elif record.exc_text:
            record.exc_text = None
        if record.stack_info:
            record.stack_info = None
        if isinstance(record.msg, str) and not record.args:
            record.msg = self._pattern().sub("***", record.msg)
        elif record.args:
            try:
                rendered = record.getMessage()
            except Exception:
                rendered = str(record.msg)
            record.msg = self._pattern().sub("***", rendered)
            record.args = ()
        return True


def setup_logging() -> None:
    """日志只输出到标准输出（SPEC 17.7）。

    只记录事件和标识，不记录请求体、原文、金额、密钥。
    解析库在 DEBUG 级别会输出文档内容（如 pdfminer 逐个记录内容流中的文字），这些日志器固定为 WARNING，
    即使 root 级别被调低也不输出（M4-07 日志安全测试发现）。
    """
    safe_filter = _SafeLogFilter()
    for name in _CONTENT_LOGGERS:
        lg = logging.getLogger(name)
        lg.setLevel(logging.WARNING)
        if not any(isinstance(f, _SafeLogFilter) for f in lg.filters):
            lg.addFilter(safe_filter)
    root = logging.getLogger()
    if not any(isinstance(f, _SafeLogFilter) for f in root.filters):
        root.addFilter(safe_filter)
    if any(getattr(h, "_aireview", False) for h in root.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler._aireview = True  # type: ignore[attr-defined]
    handler.addFilter(safe_filter)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    root.addHandler(handler)
    root.setLevel(logging.INFO)
