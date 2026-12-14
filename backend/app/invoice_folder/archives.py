"""发票夹与 OA ZIP 附件：只读内存，先限中央目录/条目/展开量，再逐项交给同一识别引擎。"""
from hashlib import sha256
from io import BytesIO
import stat
import struct
import zlib
from uuid import uuid5
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED

from app.invoice import intake
from app.invoice_folder.schemas import MAX_BYTES
from app.security.errors import AppError

MAX_MEMBERS = 100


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


def _iter_entries(data: bytes, remaining_bytes: int, remaining_entries: int, *, skip_junk: bool = False):
    # ZipFile 构造时会为所有中央目录条目分配对象；先限制普通单卷 ZIP 的目录长度和数量。
    pos = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    if pos < 0 or len(data) < pos + 22:
        raise _bad()
    _, disk, start, count, total, size, offset, comment = struct.unpack_from("<4s4H2LH", data, pos)
    if (disk or start or count != total or not 1 <= total <= min(remaining_entries, MAX_MEMBERS)
            or size > 128 * 1024 or offset + size != pos or pos + 22 + comment != len(data)):
        raise _bad()
    seen = set()
    byte_limit = min(remaining_bytes, MAX_BYTES)
    yielded = False
    try:
        with ZipFile(BytesIO(data)) as archive:
            items = archive.infolist()
            if len(items) != total or sum(i.file_size for i in items) > byte_limit:
                raise _bad()
            for info in items:
                name = info.orig_filename
                path = name.rstrip("/") if info.is_dir() else name
                key = path.casefold()
                if (not name.isprintable() or len(name) > 1024 or "\\" in name or ":" in name
                        or any(p in ("", ".", "..") for p in path.split("/")) or key in seen
                        or stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1
                        or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                        or info.file_size > intake.MAX_FILE_BYTES):
                    raise _bad()
                seen.add(key)
                if info.is_dir():
                    continue
                if skip_junk and _is_system_junk(path):
                    continue
                ext = path.rpartition(".")[2].lower() if "." in path else ""
                if ext == "zip":
                    raise _bad()
                with archive.open(info) as f:
                    body = f.read(min(byte_limit, intake.MAX_FILE_BYTES) + 1)
                if len(body) != info.file_size or len(body) > byte_limit or (body.startswith(b"PK\x03\x04") and ext != "ofd"):
                    raise _bad()
                byte_limit -= len(body)
                yielded = True
                yield key, ext, body
            if not yielded:
                raise _bad()
    except (BadZipFile, zlib.error, OSError, EOFError, ValueError, RuntimeError, NotImplementedError):
        raise _bad() from None


def expand(data, outer, remaining_bytes, remaining_entries):
    for key, ext, body in _iter_entries(data, remaining_bytes, remaining_entries, skip_junk=False):
        meta = outer.model_copy(update={
            "instance_id": uuid5(outer.instance_id, key),
            "file_sha256": sha256(body).hexdigest(),
            "directory_digest": _digest(outer.directory_digest, str(outer.instance_id), key.rpartition("/")[0]),
            "path_digest": _digest(outer.path_digest, key),
        })
        yield ext, body, meta


def expand_oa_zip(data: bytes) -> list[tuple[str, bytes]]:
    """OA 压缩包只读内存展开；自动跳过 __MACOSX 等系统元数据。"""
    return [(ext, body) for _, ext, body in _iter_entries(data, MAX_BYTES, MAX_MEMBERS, skip_junk=True)]
