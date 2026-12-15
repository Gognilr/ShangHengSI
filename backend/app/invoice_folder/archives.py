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


def _has_ascii_ctrl(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _iter_entries(data: bytes, remaining_bytes: int, remaining_entries: int, *, skip_junk: bool = False,
                  max_depth: int = 1, _budget: list[int] | None = None):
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
                    continue
                if skip_toll_detail and path.rsplit("/", 1)[-1].casefold() == "invoicedetail.zip":
                    continue
                ext = path.rpartition(".")[2].lower() if "." in path else ""
                if ext == "zip" and max_depth <= 1:
                    raise _bad()
                with archive.open(info) as f:
                    body = f.read(min(budget[0], intake.MAX_FILE_BYTES) + 1)
                if len(body) != info.file_size or len(body) > budget[0] or budget[1] <= 0:
                    raise _bad()
                budget[0] -= len(body)
                budget[1] -= 1
                if ext == "zip":
                    if not body.startswith(b"PK\x03\x04"):
                        raise _bad()
                    for sub_key, sub_ext, sub_body in _iter_entries(
                        body, budget[0], budget[1], skip_junk=skip_junk, max_depth=max_depth - 1, _budget=budget,
                    ):
                        yielded = True
                        yield f"{key}/{sub_key}", sub_ext, sub_body
                    continue
                if body.startswith(b"PK\x03\x04") and ext != "ofd":
                    raise _bad()
                yielded = True
                yield key, ext, body
            if not yielded:
                raise _bad()
    except (BadZipFile, zlib.error, OSError, EOFError, ValueError, RuntimeError, NotImplementedError):
        raise _bad() from None


def expand(data, outer, remaining_bytes, remaining_entries):
    for key, ext, body in _iter_entries(data, remaining_bytes, remaining_entries, skip_junk=False, max_depth=1):
        meta = outer.model_copy(update={
            "instance_id": uuid5(outer.instance_id, key),
            "file_sha256": sha256(body).hexdigest(),
            "directory_digest": _digest(outer.directory_digest, str(outer.instance_id), key.rpartition("/")[0]),
            "path_digest": _digest(outer.path_digest, key),
        })
        yield ext, body, meta


def expand_oa_zip(data: bytes) -> list[tuple[str, bytes]]:
    """OA 压缩包只读内存展开；自动跳过 __MACOSX 等系统元数据，受控支持两层嵌套 ZIP（如通行费票包）。"""
    return [(ext, body) for _, ext, body in _iter_entries(data, MAX_BYTES, MAX_MEMBERS, skip_junk=True, max_depth=2)]
