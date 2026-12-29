"""文件结构检查（SPEC 17.6，设计 docs/design/R2.md 第二节、3.4）。

上传检查（tasks/service.py）与旧格式转换结果的复检（R2-03 的 parsing/legacy.py）共用本模块，
两处对 DOCX / XLSX 执行同一个 check_ooxml。不通过时抛出 422 的 AppError，消息只含文件名，不含内容。
TB2-02 拆出不依赖 AppError 的纯校验核心（check_ooxml_core / check_ole_core），并补齐
PPT / PPTX 主部件校验（默认仅在显式启用 allow_presentation 时放行，主站上传规则不变）。
"""
import zipfile
from typing import BinaryIO

import olefile

from app.security.errors import AppError

MAX_ARCHIVE_BYTES = 200 * 1024 * 1024  # DOCX、XLSX、PPTX 解压后总大小上限（17.6）
MAX_ARCHIVE_ENTRIES = 10000
MAX_CONTENT_TYPES_BYTES = 5 * 1024 * 1024

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
RTF_MAGIC = b"{\\rtf"
# OLE 中出现即拒绝的存储 / 流（名称不分大小写）：宏（Word 的 Macros、Excel 的 _VBA_PROJECT_CUR、任何 VBA 存储）
OLE_MACRO_NAMES = {"macros", "_vba_project_cur", "_vba_project", "vba"}
# 加密的 OOXML（Office 把加密后的 DOCX / XLSX / PPTX 包在 OLE 中）
OLE_ENCRYPTED_NAMES = {"encryptioninfo", "encryptedpackage"}
# OOXML 必需主部件：明确按扩展名查表，禁止非 docx 一律按 xlsx 处理
OOXML_MAIN_PARTS = {
    "docx": "word/document.xml",
    "xlsx": "xl/workbook.xml",
    "pptx": "ppt/presentation.xml",
}
# 主数据流：doc / wps 须有 WordDocument；xls / et 须有 Workbook（BIFF8）或 Book（BIFF5）；ppt 须有 PowerPoint Document
OLE_MAIN_STREAMS = {
    "doc": {"worddocument"},
    "wps": {"worddocument"},
    "xls": {"workbook", "book"},
    "et": {"workbook", "book"},
    "ppt": {"powerpoint document"},
}
_MAIN_SITE_OOXML_EXTS = frozenset({"docx", "xlsx"})
_MAIN_SITE_OLE_EXTS = frozenset({"doc", "wps", "xls", "et"})


class FileCheckError(ValueError):
    """无应用框架依赖的纯校验异常，便于匿名工具箱与主站共同复用规则。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def bad(code: str, message: str) -> AppError:
    return AppError(422, code, message)


def _mismatch(name: str) -> AppError:
    return bad("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")


def _macro(name: str) -> AppError:
    return bad("MACRO_NOT_ALLOWED", f"不允许上传含宏的文件：{name}")


def _encrypted(name: str) -> AppError:
    return bad("FILE_ENCRYPTED", f"文件已加密，请取消密码后重新上传：{name}")


def check_ooxml_core(
    f: BinaryIO,
    ext: str,
    name: str,
    *,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_bytes: int = MAX_ARCHIVE_BYTES,
    allow_presentation: bool = False,
) -> None:
    """DOCX / XLSX（以及允许时的 PPTX）纯结构校验，不依赖 AppError。"""
    ext_key = ext.lower().lstrip(".")
    allowed = set(OOXML_MAIN_PARTS) if allow_presentation else _MAIN_SITE_OOXML_EXTS
    required = OOXML_MAIN_PARTS.get(ext_key)
    if ext_key not in allowed or required is None:
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")

    try:
        zf = zipfile.ZipFile(f)
    except Exception:  # noqa: BLE001  不是合法 ZIP（含各种损坏情形）
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}") from None
    with zf:
        infos = zf.infolist()
        # 声明大小取自 ZIP 目录；zipfile 读取时不会超出声明大小，后续解析仍须按声明大小限制读取
        if len(infos) > max_entries or sum(i.file_size for i in infos) > max_bytes:
            raise FileCheckError("ARCHIVE_TOO_LARGE", f"文件解压后过大：{name}")
        names = {i.filename for i in infos}
        if "[Content_Types].xml" not in names or required not in names:
            raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")
        if any(n.lower().endswith("vbaproject.bin") for n in names):
            raise FileCheckError("MACRO_NOT_ALLOWED", f"不允许上传含宏的文件：{name}")
        try:
            with zf.open("[Content_Types].xml") as c:
                content_types = c.read(MAX_CONTENT_TYPES_BYTES + 1)
        except Exception:  # noqa: BLE001  条目损坏、加密或压缩方式不支持
            raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}") from None
        if len(content_types) > MAX_CONTENT_TYPES_BYTES:
            raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")
        if b"macroenabled" in content_types.lower():
            raise FileCheckError("MACRO_NOT_ALLOWED", f"不允许上传含宏的文件：{name}")


def check_ooxml(
    f: BinaryIO,
    ext: str,
    name: str,
    *,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_bytes: int = MAX_ARCHIVE_BYTES,
) -> None:
    """DOCX / XLSX：合法 ZIP、条目数与解压总大小、必需部件、无 vbaProject、Content_Types 无 macroEnabled。"""
    try:
        check_ooxml_core(
            f,
            ext,
            name,
            max_entries=max_entries,
            max_bytes=max_bytes,
            allow_presentation=False,
        )
    except FileCheckError as exc:
        raise bad(exc.code, exc.message) from None


def _ole_names(f: BinaryIO) -> tuple[set[str], set[str]] | None:
    """读取 OLE 目录：返回（全部存储与流的名称, 根下的流名称），均为小写；不是合法 OLE 时返回 None。

    只读目录，不读取流的内容。olefile 的任何异常都按“不是合法 OLE”处理。
    """
    try:
        with olefile.OleFileIO(f) as ole:
            entries = ole.listdir(streams=True, storages=True)
            root_streams = {e[0].lower() for e in entries if len(e) == 1 and ole.get_type(e) == olefile.STGTY_STREAM}
    except Exception:  # noqa: BLE001
        return None
    return {part.lower() for e in entries for part in e}, root_streams


def is_encrypted_ooxml(f: BinaryIO) -> bool:
    """OLE 文件头且含 EncryptionInfo / EncryptedPackage：加了打开密码的 DOCX / XLSX / PPTX。读完后指针复位。"""
    f.seek(0)
    if f.read(8) != OLE_MAGIC:
        f.seek(0)
        return False
    f.seek(0)
    found = _ole_names(f)
    f.seek(0)
    return found is not None and bool(found[0] & OLE_ENCRYPTED_NAMES)


def check_ole_core(f: BinaryIO, ext: str, name: str, *, allow_presentation: bool = False) -> None:
    """DOC、WPS、XLS、ET（以及允许时的 PPT）纯 OLE 结构校验，不依赖 AppError。"""
    ext_key = ext.lower().lstrip(".")
    allowed = set(OLE_MAIN_STREAMS) if allow_presentation else _MAIN_SITE_OLE_EXTS
    main_streams = OLE_MAIN_STREAMS.get(ext_key)
    if ext_key not in allowed or main_streams is None:
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")

    f.seek(0)
    if f.read(8) != OLE_MAGIC:
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")
    f.seek(0)
    found = _ole_names(f)
    if found is None:
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")
    names, root_streams = found
    if names & OLE_ENCRYPTED_NAMES:
        raise FileCheckError("FILE_ENCRYPTED", f"文件已加密，请取消密码后重新上传：{name}")
    if names & OLE_MACRO_NAMES:
        raise FileCheckError("MACRO_NOT_ALLOWED", f"不允许上传含宏的文件：{name}")
    if not root_streams & main_streams:
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")


def check_ole(f: BinaryIO, ext: str, name: str) -> None:
    """DOC、WPS、XLS、ET：OLE 文件头与目录合法；加密的 OOXML、含宏的拒绝；须含对应的主数据流。

    二进制格式自身的密码保护（Word 的 fEncrypted、Excel 的 FILEPASS）在这里不判断，
    LibreOffice 打不开时按转换失败处理（设计第二节）。
    """
    try:
        check_ole_core(f, ext, name, allow_presentation=False)
    except FileCheckError as exc:
        raise bad(exc.code, exc.message) from None


def check_rtf(f: BinaryIO, name: str) -> None:
    f.seek(0)
    if f.read(len(RTF_MAGIC)) != RTF_MAGIC:
        raise _mismatch(name)


AUDIO_EXTS = frozenset(('mp3', 'm4a', 'wav', 'amr', 'aac', 'mp4'))


def check_audio(head, ext, name):
    ok = {
        'mp3': head.startswith(b'ID3') or (len(head) >= 2 and head[0] == 255 and head[1] & 224 == 224),
        'wav': head.startswith(b'RIFF') and head[8:12] == b'WAVE',
        'm4a': head[4:8] == b'ftyp', 'mp4': head[4:8] == b'ftyp',
        'amr': head.startswith(b'#!AMR'),
        'aac': head[:2] in (b'\xff\xf1', b'\xff\xf9'),
    }[ext]
    if not ok:
        raise _mismatch(name)
