"""文件结构检查（SPEC 17.6，设计 docs/design/R2.md 第二节、3.4）。

上传检查（tasks/service.py）与旧格式转换结果的复检（R2-03 的 parsing/legacy.py）共用本模块，
两处对 DOCX / XLSX 执行同一个 check_ooxml。不通过时抛出 422 的 AppError，消息只含文件名，不含内容。
共同的 OOXML / OLE 校验核心抽离在同目录纯标准库模块 office_check_core.py，本模块仅做主站薄封装
（默认不放行 PPT / PPTX，主站允许格式与异常接口保持不变）。
"""
from typing import BinaryIO

import olefile

from app.security.errors import AppError
from app.tasks.office_check_core import (
    FileCheckError,
    MAIN_SITE_OLE_EXTS as _MAIN_SITE_OLE_EXTS,
    MAIN_SITE_OOXML_EXTS as _MAIN_SITE_OOXML_EXTS,
    MAX_ARCHIVE_BYTES,
    MAX_ARCHIVE_ENTRIES,
    MAX_CONTENT_TYPES_BYTES,
    OLE_ENCRYPTED_NAMES,
    OLE_MACRO_NAMES,
    OLE_MAGIC,
    OLE_MAIN_STREAMS,
    OOXML_MAIN_PARTS,
    RTF_MAGIC,
    check_ole_core,
    check_ooxml_core,
    is_encrypted_ooxml_core,
)


def bad(code: str, message: str) -> AppError:
    return AppError(422, code, message)


def _mismatch(name: str) -> AppError:
    return bad("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")


def _macro(name: str) -> AppError:
    return bad("MACRO_NOT_ALLOWED", f"不允许上传含宏的文件：{name}")


def _encrypted(name: str) -> AppError:
    return bad("FILE_ENCRYPTED", f"文件已加密，请取消密码后重新上传：{name}")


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
    return is_encrypted_ooxml_core(f, ole_reader=_ole_names)


def check_ole(f: BinaryIO, ext: str, name: str) -> None:
    """DOC、WPS、XLS、ET：OLE 文件头与目录合法；加密的 OOXML、含宏的拒绝；须含对应的主数据流。

    二进制格式自身的密码保护（Word 的 fEncrypted、Excel 的 FILEPASS）在这里不判断，
    LibreOffice 打不开时按转换失败处理（设计第二节）。
    """
    try:
        check_ole_core(f, ext, name, allow_presentation=False, ole_reader=_ole_names)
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
