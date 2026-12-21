"""发票夹与 OA 压缩包附件（ZIP / RAR）：只读内存，先限目录/条目/展开量，再逐项交给同一识别引擎。"""
import ctypes
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import posixpath
import stat
import struct
import zlib
from uuid import uuid5
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED

from app.invoice import intake
from app.invoice_folder.schemas import MAX_BYTES
from app.security.errors import AppError

MAX_MEMBERS = 100
ARCHIVE_EXTS = ("zip", "rar", "7z")
INVOICE_LEAF_EXTS = frozenset({"pdf", "ofd", "xml", "jpg", "jpeg", "jfif", "png"})
# 常见办公/汇总类文档绝非合规电子发票，在压缩包展开与 OA 同步中静默忽略，避免触发识别异常或 PK 文件头误拒。
IGNORED_OFFICE_EXTS = frozenset({
    "doc", "docx", "wps", "rtf",
    "xls", "xlsx", "et", "csv",
    "ppt", "pptx", "dps",
    "txt", "md",
})
_ARCHIVE_OK = 0
_ARCHIVE_EOF = 1
_ARCHIVE_WARN = -20
_RAR_READ_CHUNK = 65536


def _bad():
    return AppError(422, "INVOICE_ARCHIVE_INVALID", "压缩包不符合收票限制，请检查或拆分后重试")


def _digest(*parts):
    return sha256("\0".join(parts).encode("utf-8")).hexdigest()


def _is_system_junk(path: str) -> bool:
    parts = [p for p in path.split("/") if p]
    if not parts:
        return True
    name = parts[-1]
    return "__MACOSX" in parts or name in (".DS_Store", "Thumbs.db") or name.startswith("._")


def _has_ascii_ctrl(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _zip_display_name(info, *, path=False) -> str:
    raw = info.orig_filename
    if not (info.flag_bits & 0x800):
        try:
            raw = raw.encode("cp437").decode("gbk")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    decoded = raw.replace("\\", "/").rstrip("/")
    return (decoded if path else posixpath.basename(decoded)) or "未命名"


@lru_cache(maxsize=1)
def _libarchive():
    """按需加载系统 libarchive.so.13（支持 RAR4 与 RAR5 纯内存只读解压，不写临时文件）。"""
    try:
        lib = ctypes.CDLL("libarchive.so.13")
    except OSError:
        return None
    lib.archive_read_new.argtypes = []
    lib.archive_read_new.restype = ctypes.c_void_p
    lib.archive_read_support_format_rar.argtypes = [ctypes.c_void_p]
    lib.archive_read_support_format_rar.restype = ctypes.c_int
    lib.archive_read_support_format_rar5.argtypes = [ctypes.c_void_p]
    lib.archive_read_support_format_rar5.restype = ctypes.c_int
    lib.archive_read_support_format_7zip.argtypes = [ctypes.c_void_p]
    lib.archive_read_support_format_7zip.restype = ctypes.c_int
    lib.archive_read_open_memory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    lib.archive_read_open_memory.restype = ctypes.c_int
    lib.archive_read_next_header.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    lib.archive_read_next_header.restype = ctypes.c_int
    lib.archive_entry_pathname_utf8.argtypes = [ctypes.c_void_p]
    lib.archive_entry_pathname_utf8.restype = ctypes.c_char_p
    lib.archive_entry_pathname.argtypes = [ctypes.c_void_p]
    lib.archive_entry_pathname.restype = ctypes.c_char_p
    lib.archive_entry_filetype.argtypes = [ctypes.c_void_p]
    lib.archive_entry_filetype.restype = ctypes.c_uint
    lib.archive_entry_size.argtypes = [ctypes.c_void_p]
    lib.archive_entry_size.restype = ctypes.c_int64
    lib.archive_entry_is_encrypted.argtypes = [ctypes.c_void_p]
    lib.archive_entry_is_encrypted.restype = ctypes.c_int
    lib.archive_read_data.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    lib.archive_read_data.restype = ctypes.c_ssize_t
    lib.archive_read_free.argtypes = [ctypes.c_void_p]
    lib.archive_read_free.restype = ctypes.c_int
    return lib


def _decode_rar_path(lib, entry) -> str:
    raw = lib.archive_entry_pathname_utf8(entry)
    if raw:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
    raw = lib.archive_entry_pathname(entry)
    if not raw:
        raise _bad()
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise _bad()


def _is_archive_body(ext: str, body: bytes) -> bool:
    if ext == "zip":
        return body.startswith(b"PK\x03\x04")
    if ext == "rar":
        return body.startswith(b"Rar!\x1a\x07\x00") or body.startswith(b"Rar!\x1a\x07\x01\x00")
    if ext == "7z":
        return body.startswith(b"7z\xbc\xaf\x27\x1c")
    return False


def _iter_libarchive_entries(arc_ext: str, data: bytes, remaining_bytes: int, remaining_entries: int, *,
                             skip_junk: bool = False, max_depth: int = 1, _budget: list[int] | None = None,
                             keep_path: bool = False, invoice_only: bool = False):
    if not _is_archive_body(arc_ext, data):
        raise _bad()
    lib = _libarchive()
    if lib is None:
        raise _bad()
    budget = _budget if _budget is not None else [min(remaining_bytes, MAX_BYTES), min(remaining_entries, MAX_MEMBERS)]
    arc = lib.archive_read_new()
    if not arc:
        raise _bad()
    buf = ctypes.create_string_buffer(data, len(data))
    seen: set[str] = set()
    yielded = False
    skipped_ignored = False
    total_headers = 0
    try:
        if arc_ext == "7z":
            fmt_ok = lib.archive_read_support_format_7zip(arc) == _ARCHIVE_OK
        else:
            fmt_ok = (lib.archive_read_support_format_rar(arc) == _ARCHIVE_OK
                      and lib.archive_read_support_format_rar5(arc) == _ARCHIVE_OK)
        if not fmt_ok or lib.archive_read_open_memory(arc, buf, len(data)) != _ARCHIVE_OK:
            raise _bad()
        entry = ctypes.c_void_p()
        read_buf = ctypes.create_string_buffer(_RAR_READ_CHUNK)
        while True:
            rc = lib.archive_read_next_header(arc, ctypes.byref(entry))
            if rc == _ARCHIVE_EOF:
                break
            if rc not in (_ARCHIVE_OK, _ARCHIVE_WARN):
                raise _bad()
            total_headers += 1
            if total_headers > MAX_MEMBERS * 2:
                raise _bad()
            if lib.archive_entry_is_encrypted(entry):
                raise _bad()
            raw_name = _decode_rar_path(lib, entry)
            # Windows 压缩的 RAR 条目路径常带反斜杠，统一规范后再做安全校验。
            norm = raw_name.replace("\\", "/")
            ftype = lib.archive_entry_filetype(entry)
            is_dir = stat.S_ISDIR(ftype) or norm.endswith("/")
            if not is_dir and ftype and not stat.S_ISREG(ftype):
                raise _bad()
            path = norm.rstrip("/")
            key = path.casefold()
            bad_name = _has_ascii_ctrl(norm) if skip_junk else (not norm.isprintable())
            if (bad_name or len(norm) > 1024 or ":" in norm or norm.startswith("/")
                    or any(p in ("", ".", "..") for p in path.split("/")) or key in seen):
                raise _bad()
            seen.add(key)
            if is_dir:
                continue
            if skip_junk and _is_system_junk(path):
                skipped_ignored = True
                continue
            ext = path.rpartition(".")[2].lower() if "." in path else ""
            if skip_junk and ext in IGNORED_OFFICE_EXTS:
                skipped_ignored = True
                continue
            if invoice_only and ext not in INVOICE_LEAF_EXTS and ext not in ARCHIVE_EXTS:
                skipped_ignored = True
                continue
            declared_size = lib.archive_entry_size(entry)
            if declared_size > intake.MAX_FILE_BYTES or declared_size > budget[0]:
                raise _bad()
            if ext in ARCHIVE_EXTS and max_depth <= 1:
                raise _bad()
            out = bytearray()
            limit = min(budget[0], intake.MAX_FILE_BYTES)
            while True:
                n = lib.archive_read_data(arc, read_buf, _RAR_READ_CHUNK)
                if n < 0:
                    raise _bad()
                if n == 0:
                    break
                if len(out) + n > limit:
                    raise _bad()
                out.extend(read_buf.raw[:n])
            body = bytes(out)
            if budget[1] <= 0 or len(body) > budget[0]:
                raise _bad()
            budget[0] -= len(body)
            budget[1] -= 1
            if ext in ARCHIVE_EXTS:
                if not _is_archive_body(ext, body):
                    raise _bad()
                for sub_key, sub_name, sub_ext, sub_body in _iter_archive_entries(
                    ext, body, budget[0], budget[1], skip_junk=skip_junk, max_depth=max_depth - 1, _budget=budget,
                    keep_path=keep_path, invoice_only=invoice_only,
                ):
                    yielded = True
                    display = f"{path}/{sub_name}" if keep_path else sub_name
                    yield f"{key}/{sub_key}", display, sub_ext, sub_body
                continue
            if ((body.startswith(b"PK\x03\x04") and ext != "ofd")
                    or _is_archive_body("rar", body) or _is_archive_body("7z", body)):
                raise _bad()
            yielded = True
            display = (path if keep_path else posixpath.basename(path)) or "未命名"
            yield key, display, ext, body
        if not yielded and not (skip_junk and skipped_ignored):
            raise _bad()
    finally:
        lib.archive_read_free(arc)


def _iter_entries(data: bytes, remaining_bytes: int, remaining_entries: int, *, skip_junk: bool = False,
                  max_depth: int = 1, _budget: list[int] | None = None, keep_path: bool = False,
                  invoice_only: bool = False):
    # ZipFile 构造时会为所有中央目录条目分配对象；先限制普通单卷 ZIP 的目录长度和数量。
    budget = _budget if _budget is not None else [min(remaining_bytes, MAX_BYTES), min(remaining_entries, MAX_MEMBERS)]
    pos = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    if pos < 0 or len(data) < pos + 22:
        raise _bad()
    _, disk, start, count, total, size, offset, comment = struct.unpack_from("<4s4H2LH", data, pos)
    if (disk or start or count != total or not 1 <= total <= budget[1]
            or size > 128 * 1024 or offset + size != pos or pos + 22 + comment != len(data)):
        raise _bad()
    seen = set()
    yielded = False
    skipped_ignored = False
    try:
        with ZipFile(BytesIO(data)) as archive:
            items = archive.infolist()
            if len(items) != total or sum(i.file_size for i in items) > budget[0]:
                raise _bad()
            # 票根网通行费电子发票标准导出包为两层 ZIP（invoice.zip + invoiceDetail.zip），
            # 仅当同包同时存在 invoice.zip 时跳过附属明细压缩包 invoiceDetail.zip。
            basenames = {
                (i.orig_filename.rstrip("/").rsplit("/", 1)[-1]).casefold()
                for i in items if not i.is_dir()
            }
            skip_toll_detail = skip_junk and max_depth > 1 and "invoice.zip" in basenames
            for info in items:
                name = info.orig_filename
                path = name.rstrip("/") if info.is_dir() else name
                key = path.casefold()
                bad_name = _has_ascii_ctrl(name) if skip_junk else (not name.isprintable())
                if (bad_name or len(name) > 1024 or "\\" in name or ":" in name
                        or any(p in ("", ".", "..") for p in path.split("/")) or key in seen
                        or stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1
                        or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                        or info.file_size > intake.MAX_FILE_BYTES):
                    raise _bad()
                seen.add(key)
                if info.is_dir():
                    continue
                if skip_junk and _is_system_junk(path):
                    skipped_ignored = True
                    continue
                if skip_toll_detail and path.rsplit("/", 1)[-1].casefold() == "invoicedetail.zip":
                    skipped_ignored = True
                    continue
                ext = path.rpartition(".")[2].lower() if "." in path else ""
                if skip_junk and ext in IGNORED_OFFICE_EXTS:
                    skipped_ignored = True
                    continue
                if invoice_only and ext not in INVOICE_LEAF_EXTS and ext not in ARCHIVE_EXTS:
                    skipped_ignored = True
                    continue
                if ext in ARCHIVE_EXTS and max_depth <= 1:
                    raise _bad()
                with archive.open(info) as f:
                    body = f.read(min(budget[0], intake.MAX_FILE_BYTES) + 1)
                if len(body) != info.file_size or len(body) > budget[0] or budget[1] <= 0:
                    raise _bad()
                budget[0] -= len(body)
                budget[1] -= 1
                if ext in ARCHIVE_EXTS:
                    if not _is_archive_body(ext, body):
                        raise _bad()
                    for sub_key, sub_name, sub_ext, sub_body in _iter_archive_entries(
                        ext, body, budget[0], budget[1], skip_junk=skip_junk, max_depth=max_depth - 1, _budget=budget,
                        keep_path=keep_path, invoice_only=invoice_only,
                    ):
                        yielded = True
                        display = f"{_zip_display_name(info, path=True)}/{sub_name}" if keep_path else sub_name
                        yield f"{key}/{sub_key}", display, sub_ext, sub_body
                    continue
                if (body.startswith(b"PK\x03\x04") and ext != "ofd") or _is_archive_body("rar", body):
                    raise _bad()
                yielded = True
                yield key, _zip_display_name(info, path=keep_path), ext, body
            if not yielded and not (skip_junk and skipped_ignored):
                raise _bad()
    except (BadZipFile, zlib.error, OSError, EOFError, ValueError, RuntimeError, NotImplementedError):
        raise _bad() from None


def _iter_archive_entries(ext: str, data: bytes, remaining_bytes: int, remaining_entries: int, *,
                          skip_junk: bool = False, max_depth: int = 1, _budget: list[int] | None = None,
                          keep_path: bool = False, invoice_only: bool = False):
    if ext in ("rar", "7z"):
        return _iter_libarchive_entries(ext, data, remaining_bytes, remaining_entries, skip_junk=skip_junk,
                                        max_depth=max_depth, _budget=_budget, keep_path=keep_path,
                                        invoice_only=invoice_only)
    return _iter_entries(data, remaining_bytes, remaining_entries, skip_junk=skip_junk,
                         max_depth=max_depth, _budget=_budget, keep_path=keep_path, invoice_only=invoice_only)


def expand(data, outer, remaining_bytes, remaining_entries, *, ext: str = "zip"):
    for key, _name, sub_ext, body in _iter_archive_entries(ext, data, remaining_bytes, remaining_entries,
                                                           skip_junk=True, max_depth=1, invoice_only=True):
        meta = outer.model_copy(update={
            "instance_id": uuid5(outer.instance_id, key),
            "file_sha256": sha256(body).hexdigest(),
            "directory_digest": _digest(outer.directory_digest, str(outer.instance_id), key.rpartition("/")[0]),
            "path_digest": _digest(outer.path_digest, key),
        })
        yield sub_ext, body, meta


def expand_oa_archive(data: bytes, ext: str = "zip") -> list[tuple[str, str, bytes]]:
    """OA 压缩包（ZIP / RAR / 7Z）只读内存展开；自动跳过系统元数据，受控支持三层嵌套，返回 (文件名, 扩展名, 内容)。"""
    return [(name, sub_ext, body) for _, name, sub_ext, body in _iter_archive_entries(
        ext, data, MAX_BYTES, MAX_MEMBERS, skip_junk=True, max_depth=3,
    )]


def quick_members(data: bytes, ext: str, budget: list[int]) -> list[tuple[str, str, bytes]]:
    """临时核验复用 OA 安全展开。整包先验证，再返回带嵌套路径的成员；不落盘。"""
    return [(name, sub_ext, body) for _, name, sub_ext, body in _iter_archive_entries(
        ext, data, budget[0], budget[1], skip_junk=True, max_depth=3, _budget=budget, keep_path=True,
    )]


def expand_oa_zip(data: bytes) -> list[tuple[str, bytes]]:
    """兼容旧调用：OA ZIP 压缩包只读内存展开，返回 (扩展名, 内容)。"""
    return [(ext, body) for _, ext, body in expand_oa_archive(data, "zip")]
