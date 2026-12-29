"""匿名工具箱纯标准库 Office 文件结构预检与输出复检模块。

与主站 backend/app/tasks/filecheck.py 遵循同一套 OOXML / OLE 结构、宏、加密与解压限额规则，
额外支持 PPT / PPTX 主部件校验（仅匿名工具箱允许），且零第三方依赖（内建精简 OLE2/CFB 目录解析器），
便于 toolbox/api 与 toolbox/office 各自独立构建而不挂主站源码卷。
"""
from __future__ import annotations

import io
import struct
import zipfile
from dataclasses import dataclass

MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 10000
MAX_CONTENT_TYPES_BYTES = 5 * 1024 * 1024

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
OLE_MACRO_NAMES = frozenset({"macros", "_vba_project_cur", "_vba_project", "vba"})
OLE_ENCRYPTED_NAMES = frozenset({"encryptioninfo", "encryptedpackage"})

OOXML_MAIN_PARTS = {
    "docx": "word/document.xml",
    "xlsx": "xl/workbook.xml",
    "pptx": "ppt/presentation.xml",
}
OLE_MAIN_STREAMS = {
    "doc": frozenset({"worddocument"}),
    "xls": frozenset({"workbook", "book"}),
    "ppt": frozenset({"powerpoint document"}),
}

_ENDOFCHAIN = 0xFFFFFFFE
_FREESECT = 0xFFFFFFFF
_FATSECT = 0xFFFFFFFD
_DIFSECT = 0xFFFFFFFC
_NOSTREAM = 0xFFFFFFFF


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


def _read_ole_directory_names(data: bytes) -> tuple[set[str], set[str]] | None:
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

        # 收集 FAT 扇区号（先取 Header 内 109 个，再按需沿 DIFAT 链遍历）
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

        # 构建 FAT 表
        fat: list[int] = []
        for fsec in fat_sector_ids[:num_fat_sectors]:
            buf = _sector_bytes(fsec)
            if buf is None:
                return None
            fat.extend(struct.unpack_from(f"<{entries_per_sector}I", buf, 0))

        # 沿 Directory 链读取全部目录项（每项 128 字节）
        dir_entries: list[tuple[str, int, int, int, int]] = []  # (lower_name, obj_type, left, right, child)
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

        if not dir_entries or dir_entries[0][1] != 5:  # 0 号项必须为 Root Entry (type=5)
            return None

        all_names: set[str] = set()
        root_streams: set[str] = set()

        # 广度遍历目录红黑树（防环）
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
                    if is_root_level and obj_type == 2:  # STGTY_STREAM
                        root_streams.add(name)
                if obj_type == 1 and child_id != _NOSTREAM:  # STGTY_STORAGE
                    _collect_siblings(child_id, False)

        root_child = dir_entries[0][4]
        if root_child != _NOSTREAM:
            _collect_siblings(root_child, True)
        return all_names, root_streams
    except Exception:
        return None


def inspect_office_bytes(
    data: bytes,
    ext: str,
    *,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_bytes: int = MAX_ARCHIVE_BYTES,
) -> OfficeInspection:
    """校验 Office 文件真实结构，禁止伪装后缀、宏、加密与压缩炸弹。"""
    ext_key = (ext or "").strip().lower().lstrip(".")
    if ext_key in OOXML_MAIN_PARTS:
        # 加密的 OOXML 会被包装在 OLE 容器内
        if data[:8] == OLE_MAGIC:
            ole_info = _read_ole_directory_names(data)
            if ole_info is not None and (ole_info[0] & OLE_ENCRYPTED_NAMES):
                raise OfficeCheckError("encrypted_office", "该 Office 文件已加密保护，请取消密码后再上传。")
            raise OfficeCheckError("unsupported_file", "文件内容与扩展名不符，不是有效的 Office 文档。")

        required = OOXML_MAIN_PARTS[ext_key]
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except Exception:
            raise OfficeCheckError("unsupported_file", "文件内容与扩展名不符，不是有效的 Office 文档。") from None

        with zf:
            infos = zf.infolist()
            if len(infos) > max_entries or sum(i.file_size for i in infos) > max_bytes:
                raise OfficeCheckError("archive_too_large", "文档内部压缩内容过大，超过安全限制。")
            names = {i.filename for i in infos}
            if "[Content_Types].xml" not in names or required not in names:
                raise OfficeCheckError("unsupported_file", "文件内容与扩展名不符，缺少必需文档结构。")
            if any(n.lower().endswith("vbaproject.bin") for n in names):
                raise OfficeCheckError("macro_not_allowed", "不支持包含宏的 Office 文档，请先移除宏再处理。")
            try:
                with zf.open("[Content_Types].xml") as ct_fh:
                    ct_bytes = ct_fh.read(MAX_CONTENT_TYPES_BYTES + 1)
            except Exception:
                raise OfficeCheckError("unsupported_file", "文档内部结构损坏，无法读取。") from None
            if len(ct_bytes) > MAX_CONTENT_TYPES_BYTES:
                raise OfficeCheckError("unsupported_file", "文档结构异常，超过大小限制。")
            if b"macroenabled" in ct_bytes.lower():
                raise OfficeCheckError("macro_not_allowed", "不支持包含宏的 Office 文档，请先移除宏再处理。")
        return OfficeInspection(ext=ext_key, container="ooxml")

    if ext_key in OLE_MAIN_STREAMS:
        if data[:8] != OLE_MAGIC:
            raise OfficeCheckError("unsupported_file", "文件内容与扩展名不符，不是有效的旧版 Office 文档。")
        ole_info = _read_ole_directory_names(data)
        if ole_info is None:
            raise OfficeCheckError("unsupported_file", "旧版 Office 文件结构损坏，无法识别。")
        all_names, root_streams = ole_info
        if all_names & OLE_ENCRYPTED_NAMES:
            raise OfficeCheckError("encrypted_office", "该 Office 文件已加密保护，请取消密码后再上传。")
        if all_names & OLE_MACRO_NAMES:
            raise OfficeCheckError("macro_not_allowed", "不支持包含宏的 Office 文档，请先移除宏再处理。")
        if not (root_streams & OLE_MAIN_STREAMS[ext_key]):
            raise OfficeCheckError("unsupported_file", "文件内容与扩展名不符，缺少对应文档主数据流。")
        return OfficeInspection(ext=ext_key, container="ole")

    raise OfficeCheckError("unsupported_file", "不支持的 Office 文件扩展名。")


def verify_ooxml_output_bytes(data: bytes, expected_ext: str) -> None:
    """复检 DOC→DOCX / XLS→XLSX 转换输出，确保是合法且无宏的 DOCX/XLSX，而非普通 ZIP。"""
    ext_key = expected_ext.strip().lower().lstrip(".")
    if ext_key not in ("docx", "xlsx"):
        raise OfficeCheckError("corrupted_output", "不支持的输出文档类型。")
    inspect_office_bytes(data, ext_key)
