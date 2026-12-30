"""匿名工具箱 Office 文件结构预检与输出复检薄封装（TB2-02-R1 同源抽取）。

直接复用纯标准库共同核心 office_check_core.py（源文件位于 backend/app/tasks/office_check_core.py，
Docker 独立构建期精准拷贝至同目录，不引入主站配置、异常链或源码挂载），
仅在匿名工具箱允许的路径开启 PPT / PPTX 校验并映射匿名接口错误码。
"""
from __future__ import annotations

import importlib.util
import io
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType


def _load_shared_core() -> ModuleType:
    """加载唯一同源的 office_check_core（优先容器内同目录副本，开发/测试环境回退仓库源路径）。"""
    try:
        from . import office_check_core as bundled  # type: ignore[attr-defined]
        return bundled
    except ImportError:
        pass

    repo_core = Path(__file__).resolve().parents[2] / "backend" / "app" / "tasks" / "office_check_core.py"
    if not repo_core.is_file():
        raise RuntimeError("Missing shared office_check_core.py")
    spec = importlib.util.spec_from_file_location("_toolbox_office_check_core", repo_core)
    if spec is None or spec.loader is None:
        raise RuntimeError("Failed to load office_check_core.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_core = _load_shared_core()

MAX_ARCHIVE_BYTES: int = _core.MAX_ARCHIVE_BYTES
MAX_ARCHIVE_ENTRIES: int = _core.MAX_ARCHIVE_ENTRIES
MAX_CONTENT_TYPES_BYTES: int = _core.MAX_CONTENT_TYPES_BYTES
OLE_MAGIC: bytes = _core.OLE_MAGIC
OLE_MACRO_NAMES = _core.OLE_MACRO_NAMES
OLE_ENCRYPTED_NAMES = _core.OLE_ENCRYPTED_NAMES
OOXML_MAIN_PARTS = _core.OOXML_MAIN_PARTS
OLE_MAIN_STREAMS = _core.OLE_MAIN_STREAMS
FileCheckError = _core.FileCheckError
check_ooxml_core = _core.check_ooxml_core
check_ole_core = _core.check_ole_core
is_encrypted_ooxml_core = _core.is_encrypted_ooxml_core
read_ole_directory_names = _core.read_ole_directory_names

_TOOLBOX_OLE_EXTS = frozenset({"doc", "xls", "ppt"})


@dataclass(frozen=True)
class OfficeInspection:
    ext: str  # "doc" | "docx" | "xls" | "xlsx" | "ppt" | "pptx"
    container: str  # "ole" | "ooxml"


class OfficeCheckError(ValueError):
    """Office 预检或输出复检失败异常。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _map_core_error(exc: Exception) -> OfficeCheckError:
    code = getattr(exc, "code", "")
    if code == "MACRO_NOT_ALLOWED":
        return OfficeCheckError("macro_not_allowed", "不支持包含宏的 Office 文档，请先移除宏再处理。")
    if code == "FILE_ENCRYPTED":
        return OfficeCheckError("encrypted_office", "该 Office 文件已加密保护，请取消密码后再上传。")
    if code == "ARCHIVE_TOO_LARGE":
        return OfficeCheckError("archive_too_large", "文档内部压缩内容过大，超过安全限制。")
    return OfficeCheckError("unsupported_file", "文件内容与扩展名不符，不是有效的 Office 文档。")


def inspect_office_bytes(
    data: bytes,
    ext: str,
    *,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_bytes: int = MAX_ARCHIVE_BYTES,
) -> OfficeInspection:
    """校验 Office 文件真实结构，禁止伪装后缀、宏、加密与压缩炸弹。"""
    ext_key = (ext or "").strip().lower().lstrip(".")
    buf = io.BytesIO(data)
    if ext_key in OOXML_MAIN_PARTS:
        # 加密的 OOXML 会被包装在 OLE 容器内
        if data[:8] == OLE_MAGIC:
            if is_encrypted_ooxml_core(buf):
                raise OfficeCheckError("encrypted_office", "该 Office 文件已加密保护，请取消密码后再上传。")
            raise OfficeCheckError("unsupported_file", "文件内容与扩展名不符，不是有效的 Office 文档。")
        try:
            check_ooxml_core(
                buf,
                ext_key,
                f"upload.{ext_key}",
                max_entries=max_entries,
                max_bytes=max_bytes,
                allow_presentation=True,
            )
        except FileCheckError as exc:
            raise _map_core_error(exc) from None
        return OfficeInspection(ext=ext_key, container="ooxml")

    if ext_key in _TOOLBOX_OLE_EXTS:
        try:
            check_ole_core(buf, ext_key, f"upload.{ext_key}", allow_presentation=True)
        except FileCheckError as exc:
            raise _map_core_error(exc) from None
        return OfficeInspection(ext=ext_key, container="ole")

    raise OfficeCheckError("unsupported_file", "不支持的 Office 文件扩展名。")


def verify_ooxml_output_bytes(data: bytes, expected_ext: str) -> None:
    """复检 DOC→DOCX / XLS→XLSX 转换输出：同源结构校验 + 重开主部件 XML 核验，绝不误认普通 ZIP。"""
    ext_key = (expected_ext or "").strip().lower().lstrip(".")
    if ext_key not in ("docx", "xlsx"):
        raise OfficeCheckError("corrupted_output", "不支持的输出文档类型。")
    try:
        check_ooxml_core(
            io.BytesIO(data),
            ext_key,
            f"result.{ext_key}",
            allow_presentation=False,
            verify_main_xml=True,
        )
    except FileCheckError as exc:
        mapped = _map_core_error(exc)
        if mapped.code == "unsupported_file":
            raise OfficeCheckError("corrupted_output", mapped.message) from None
        raise mapped from None
