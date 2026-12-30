"""主站与匿名工具箱共用的纯标准库 Office（OOXML / OLE）结构校验核心。

零第三方依赖、不引入任何应用配置或异常链，便于：
- 主站 backend/app/tasks/filecheck.py 直接导入并用 AppError 薄封装（默认不放行 PPT/PPTX）；
- 匿名工具箱 toolbox/api 与 toolbox/office 在独立 Docker 构建期精准拷贝本文件，
  显式开启 allow_presentation=True 以支持 PPT/PPTX，彻底消除多份重复规则。
"""
from __future__ import annotations

import io
import struct
import xml.etree.ElementTree as ET
import zipfile
from typing import BinaryIO, Callable

MAX_ARCHIVE_BYTES = 200 * 1024 * 1024  # DOCX、XLSX、PPTX 解压后总大小上限（SPEC 17.6）
MAX_ARCHIVE_ENTRIES = 10000
MAX_CONTENT_TYPES_BYTES = 5 * 1024 * 1024

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
RTF_MAGIC = b"{\\rtf"
# OLE 中出现即拒绝的存储 / 流（名称不分大小写）：宏（Word 的 Macros、Excel 的 _VBA_PROJECT_CUR、任何 VBA 存储）
OLE_MACRO_NAMES = frozenset({"macros", "_vba_project_cur", "_vba_project", "vba"})
# 加密的 OOXML（Office 把加密后的 DOCX / XLSX / PPTX 包在 OLE 中）
OLE_ENCRYPTED_NAMES = frozenset({"encryptioninfo", "encryptedpackage"})
# OOXML 必需主部件：明确按扩展名查表，禁止非 docx 一律按 xlsx 处理
OOXML_MAIN_PARTS = {
    "docx": "word/document.xml",
    "xlsx": "xl/workbook.xml",
    "pptx": "ppt/presentation.xml",
}
# 主数据流：doc / wps 须有 WordDocument；xls / et 须有 Workbook（BIFF8）或 Book（BIFF5）；ppt 须有 PowerPoint Document
OLE_MAIN_STREAMS = {
    "doc": frozenset({"worddocument"}),
    "wps": frozenset({"worddocument"}),
    "xls": frozenset({"workbook", "book"}),
    "et": frozenset({"workbook", "book"}),
    "ppt": frozenset({"powerpoint document"}),
}
MAIN_SITE_OOXML_EXTS = frozenset({"docx", "xlsx"})
MAIN_SITE_OLE_EXTS = frozenset({"doc", "wps", "xls", "et"})

_ENDOFCHAIN = 0xFFFFFFFE
_FREESECT = 0xFFFFFFFF
_FATSECT = 0xFFFFFFFD
_DIFSECT = 0xFFFFFFFC
_NOSTREAM = 0xFFFFFFFF


class FileCheckError(ValueError):
    """无应用框架依赖的纯校验异常，由主站与匿名工具箱各自映射为对应接口错误。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def read_ole_directory_names(data: bytes) -> tuple[set[str], set[str]] | None:
    """纯标准库解析 OLE2/CFB 目录树，返回 (全部存储与流名小写集合, 根直属流名小写集合)。

    仅读取 CFB Header、FAT/DIFAT 与 Directory 扇区，不加载流正文，防止恶意构造循环链。
    """
    if len(data) < 512 or data[:8] != OLE_MAGIC:
        return None
    try:
        byte_order, sector_shift = struct.unpack_from("<HH", data, 28)
        if byte_order != 0xFFFE or sector_shift not in (9, 12):
            return None
        sector_size = 1 << sector_shift
        if len(data) < sector_size:
            return None

        num_fat_sectors, first_dir_sector = struct.unpack_from("<II", data, 44)
        first_difat_sector, num_difat_sectors = struct.unpack_from("<II", data, 68)
        max_sectors = max(0, (len(data) - sector_size) // sector_size)
        if max_sectors == 0 or num_fat_sectors > max_sectors + 16:
            return None

        def _sector_bytes(sec_id: int) -> bytes | None:
            if sec_id >= max_sectors:
                return None
            off = sector_size + sec_id * sector_size
            end = off + sector_size
            if end > len(data):
                return None
            return data[off:end]

        fat_sector_ids: list[int] = [
            s for s in struct.unpack_from("<109I", data, 76) if s not in (_FREESECT, _ENDOFCHAIN)
        ]
        difat_sec = first_difat_sector
        seen_difat: set[int] = set()
        entries_per_sector = sector_size // 4
        while (
            difat_sec not in (_ENDOFCHAIN, _FREESECT)
            and len(seen_difat) < min(num_difat_sectors + 1, 1024)
        ):
            if difat_sec in seen_difat:
                return None
            seen_difat.add(difat_sec)
            buf = _sector_bytes(difat_sec)
            if buf is None:
                return None
            vals = struct.unpack_from(f"<{entries_per_sector}I", buf, 0)
            for s in vals[:-1]:
                if s not in (_FREESECT, _ENDOFCHAIN):
                    fat_sector_ids.append(s)
            difat_sec = vals[-1]

        fat: list[int] = []
        for fsec in fat_sector_ids[:num_fat_sectors]:
            buf = _sector_bytes(fsec)
            if buf is None:
                return None
            fat.extend(struct.unpack_from(f"<{entries_per_sector}I", buf, 0))

        dir_entries: list[tuple[str, int, int, int, int]] = []
        sec = first_dir_sector
        seen_dir: set[int] = set()
        while sec not in (_ENDOFCHAIN, _FREESECT):
            if sec in seen_dir or len(seen_dir) > 4096:
                return None
            seen_dir.add(sec)
            buf = _sector_bytes(sec)
            if buf is None:
                return None
            for off in range(0, sector_size, 128):
                raw_name = buf[off : off + 64]
                name_len, obj_type = struct.unpack_from("<HB", buf, off + 64)
                left_id, right_id, child_id = struct.unpack_from("<III", buf, off + 68)
                if obj_type == 0 or name_len < 2 or name_len > 64:
                    dir_entries.append(("", 0, _NOSTREAM, _NOSTREAM, _NOSTREAM))
                    continue
                try:
                    decoded = raw_name[: name_len - 2].decode("utf-16-le", errors="strict")
                except UnicodeDecodeError:
                    decoded = ""
                dir_entries.append((decoded.lower(), obj_type, left_id, right_id, child_id))
            if sec >= len(fat):
                break
            next_sec = fat[sec]
            if next_sec in (_FATSECT, _DIFSECT):
                return None
            sec = next_sec

        if not dir_entries or dir_entries[0][1] != 5:
            return None

        all_names: set[str] = set()
        root_streams: set[str] = set()

        def _collect_siblings(start_id: int, is_root_level: bool) -> None:
            stack = [start_id]
            visited: set[int] = set()
            while stack:
                idx = stack.pop()
                if idx == _NOSTREAM or idx >= len(dir_entries) or idx in visited:
                    continue
                visited.add(idx)
                name, obj_type, left_id, right_id, child_id = dir_entries[idx]
                if left_id != _NOSTREAM:
                    stack.append(left_id)
                if right_id != _NOSTREAM:
                    stack.append(right_id)
                if obj_type in (1, 2) and name:
                    all_names.add(name)
                    if is_root_level and obj_type == 2:
                        root_streams.add(name)
                if obj_type == 1 and child_id != _NOSTREAM:
                    _collect_siblings(child_id, False)

        root_child = dir_entries[0][4]
        if root_child != _NOSTREAM:
            _collect_siblings(root_child, True)
        return all_names, root_streams
    except Exception:
        return None


def _default_ole_reader(f: BinaryIO) -> tuple[set[str], set[str]] | None:
    f.seek(0)
    return read_ole_directory_names(f.read())


def is_encrypted_ooxml_core(
    f: BinaryIO,
    *,
    ole_reader: Callable[[BinaryIO], tuple[set[str], set[str]] | None] | None = None,
) -> bool:
    """OLE 文件头且含 EncryptionInfo / EncryptedPackage：加了打开密码的 DOCX / XLSX / PPTX。读完后指针复位。"""
    reader = ole_reader or _default_ole_reader
    f.seek(0)
    if f.read(8) != OLE_MAGIC:
        f.seek(0)
        return False
    f.seek(0)
    found = reader(f)
    f.seek(0)
    return found is not None and bool(found[0] & OLE_ENCRYPTED_NAMES)


def check_ooxml_core(
    f: BinaryIO,
    ext: str,
    name: str,
    *,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_bytes: int = MAX_ARCHIVE_BYTES,
    allow_presentation: bool = False,
    verify_main_xml: bool = False,
) -> None:
    """DOCX / XLSX（以及允许时的 PPTX）纯结构校验，不依赖任何应用框架。"""
    ext_key = (ext or "").strip().lower().lstrip(".")
    allowed = set(OOXML_MAIN_PARTS) if allow_presentation else MAIN_SITE_OOXML_EXTS
    required = OOXML_MAIN_PARTS.get(ext_key)
    if ext_key not in allowed or required is None:
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")

    f.seek(0)
    try:
        zf = zipfile.ZipFile(f)
    except Exception:
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}") from None
    with zf:
        infos = zf.infolist()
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
        except Exception:
            raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}") from None
        if len(content_types) > MAX_CONTENT_TYPES_BYTES:
            raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")
        if b"macroenabled" in content_types.lower():
            raise FileCheckError("MACRO_NOT_ALLOWED", f"不允许上传含宏的文件：{name}")
        if verify_main_xml:
            try:
                with zf.open(required) as mf:
                    main_raw = mf.read(min(max_bytes, 32 * 1024 * 1024) + 1)
                root = ET.fromstring(main_raw)
            except Exception:
                raise FileCheckError("FILE_CONTENT_MISMATCH", f"文档主部件 XML 损坏：{name}") from None
            local_tag = root.tag.rsplit("}", 1)[-1].lower()
            expected_tag = {"docx": "document", "xlsx": "workbook", "pptx": "presentation"}.get(ext_key)
            if expected_tag and local_tag != expected_tag:
                raise FileCheckError("FILE_CONTENT_MISMATCH", f"文档主部件结构异常：{name}")


def check_ole_core(
    f: BinaryIO,
    ext: str,
    name: str,
    *,
    allow_presentation: bool = False,
    ole_reader: Callable[[BinaryIO], tuple[set[str], set[str]] | None] | None = None,
) -> None:
    """DOC、WPS、XLS、ET（以及允许时的 PPT）纯 OLE 结构校验，不依赖任何应用框架。"""
    ext_key = (ext or "").strip().lower().lstrip(".")
    allowed = set(OLE_MAIN_STREAMS) if allow_presentation else MAIN_SITE_OLE_EXTS
    main_streams = OLE_MAIN_STREAMS.get(ext_key)
    if ext_key not in allowed or main_streams is None:
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")

    f.seek(0)
    if f.read(8) != OLE_MAGIC:
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")
    f.seek(0)
    reader = ole_reader or _default_ole_reader
    found = reader(f)
    if found is None:
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")
    names, root_streams = found
    if names & OLE_ENCRYPTED_NAMES:
        raise FileCheckError("FILE_ENCRYPTED", f"文件已加密，请取消密码后重新上传：{name}")
    if names & OLE_MACRO_NAMES:
        raise FileCheckError("MACRO_NOT_ALLOWED", f"不允许上传含宏的文件：{name}")
    if not (root_streams & main_streams):
        raise FileCheckError("FILE_CONTENT_MISMATCH", f"文件内容与扩展名不符：{name}")
