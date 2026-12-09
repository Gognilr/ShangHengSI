"""原件加密存储（SPEC 17.3、17.6）。

文件以随机 UUID（十六进制）命名，存放在 FILES_DIR 下，内容用主密钥 AES-256-GCM 加密；
原文件名只存数据库，不出现在磁盘路径里。
"""
import hashlib
import os
import re
import uuid
import io
import struct
from datetime import timedelta
from pathlib import Path

from app.config import get_settings
from app.security import crypto

_KEY_RE = re.compile(r"^[0-9a-f]{32}$")


def _path(storage_key: str, *, storage_mode="server") -> Path:
    # storage_key 只可能是 uuid4 十六进制；拒绝其他形式，避免路径穿越
    if not _KEY_RE.fullmatch(storage_key) or storage_mode not in ("server", "local"):
        raise ValueError("storage_key 格式不正确")
    return Path(get_settings().temp_files_dir if storage_mode == "local" else get_settings().files_dir) / storage_key


def save_original(data: bytes, *, storage_mode="server") -> tuple[str, str]:
    """加密保存原件，返回（storage_key, 明文 SHA-256）。"""
    key = uuid.uuid4().hex
    if storage_mode == "local":
        key, digest, _ = stage_chunks([data], len(data))
        return key, digest
    directory = Path(get_settings().files_dir)
    os.makedirs(directory, exist_ok=True)
    crypto.encrypt_to_file(_path(key), data)
    return key, hashlib.sha256(data).hexdigest()


def load_original(storage_key: str, *, storage_mode="server") -> bytes:
    path = _path(storage_key, storage_mode=storage_mode)
    if storage_mode == "local":
        return b"".join(crypto.decrypt_stream(path))
    return crypto.decrypt_file(path)


def delete_original(storage_key: str, *, storage_mode="server") -> None:
    """删除原件文件；文件不存在不报错。"""
    _path(storage_key, storage_mode=storage_mode).unlink(missing_ok=True)


def save_audio(source):
    """录音按块保存，返回随机存储键和原文摘要。"""
    key = uuid.uuid4().hex
    Path(get_settings().files_dir).mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    source.seek(0)
    def chunks():
        while chunk := source.read(crypto.STREAM_CHUNK):
            digest.update(chunk)
            yield chunk
    crypto.encrypt_stream(_path(key), chunks())
    return key, digest.hexdigest()


def delete_pending_audio(file_id):
    (Path(get_settings().convert_spool_dir) / 'asr' / 'pending' / f'{file_id.hex}.wav').unlink(missing_ok=True)

def lock_temp_publication(db):
    # 跨进程保护“写入密文 -> 注册数据库键”的间隙；孤件回收只取同键独占锁。
    from sqlalchemy import text
    db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))


def stage_chunks(chunks, limit):
    """收件时边校验边写独立磁盘卷；不在 /tmp、持久原件卷或整文件内存缓冲落原件。"""
    from app.security.errors import AppError
    key = uuid.uuid4().hex
    path = _path(key, storage_mode="local")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest, size = hashlib.sha256(), 0

    def blocks():
        nonlocal size
        buf = bytearray()
        for chunk in chunks:
            size += len(chunk)
            if size > limit:
                raise AppError(413, "FILE_TOO_LARGE", "文件超过上传上限")
            digest.update(chunk)
            src = memoryview(chunk)
            while src:
                n = min(crypto.STREAM_CHUNK - len(buf), len(src))
                buf.extend(src[:n])
                src = src[n:]
                if len(buf) == crypto.STREAM_CHUNK:
                    yield bytes(buf)
                    buf.clear()
        if buf:
            yield bytes(buf)

    crypto.encrypt_stream(path, blocks())
    return key, digest.hexdigest(), size


class StagedReader(io.RawIOBase):
    """刚完成 stage_chunks 的独占密文，供 ZIP/OLE 校验随机读。每次只缓存一个已认证块。"""
    def __init__(self, key, size):
        self.src = _path(key, storage_mode="local").open("rb")
        self.size, self.pos = size, 0
        self.cached, self.data = -1, b""
        self.header = self.src.read(len(crypto.STREAM_MAGIC) + 16)
        self.aead = crypto.AESGCM(crypto.get_master_key())
        try:
            count = (size + crypto.STREAM_CHUNK - 1) // crypto.STREAM_CHUNK
            self._block(count, 0, 1, len(self.header) + size + count * (5 + crypto.NONCE_SIZE + crypto.TAG_SIZE))
            if not self.header.startswith(crypto.STREAM_MAGIC) or self.src.read(1):
                raise crypto.DecryptionError("临时副本格式错误")
        except BaseException:
            self.src.close()
            raise

    def _block(self, i, n, final, offset):
        self.src.seek(offset)
        record = self.src.read(5)
        if len(record) != 5 or struct.unpack(">IB", record) != (n + crypto.TAG_SIZE, final):
            raise crypto.DecryptionError("临时副本记录错误")
        nonce, blob = self.src.read(crypto.NONCE_SIZE), self.src.read(n + crypto.TAG_SIZE)
        return self.aead.decrypt(nonce, blob, self.header + struct.pack(">QB", i, final))

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        if whence not in (0,1,2):
            raise ValueError("seek")
        pos = (0, self.pos, self.size)[whence] + offset
        if pos < 0:
            raise OSError("seek")
        self.pos = pos
        return pos

    def readinto(self, b):
        b = memoryview(b)
        done = 0
        while done < len(b) and self.pos < self.size:
            i, start = divmod(self.pos, crypto.STREAM_CHUNK)
            if i != self.cached:
                pos = len(self.header) + i * (crypto.STREAM_CHUNK + 5 + crypto.NONCE_SIZE + crypto.TAG_SIZE)
                n = min(crypto.STREAM_CHUNK, self.size - i * crypto.STREAM_CHUNK)
                self.data, self.cached = self._block(i, n, 0, pos), i
            n = min(len(self.data)-start, len(b)-done)
            b[done:done+n] = self.data[start:start+n]
            self.pos += n
            done += n
        return done

    def close(self):
        self.data = b""
        self.src.close()
        super().close()


def refresh_temp(db, file):
    from app.admin.settings_store import get_setting
    from app.db.base import utcnow
    now = utcnow()
    file.temp_last_used_at = now
    file.temp_expires_at = now + timedelta(hours=int(get_setting(db, "retention.temp_idle_hours")))


def available(file):
    from app.db.base import utcnow
    return (file.storage_mode == "local" and file.original_deleted_at is None and file.temp_deleted_at is None
            and file.temp_expires_at is not None and file.temp_expires_at > utcnow()
            and _path(file.storage_key, storage_mode="local").is_file())


def lock_file(db, file):
    from sqlalchemy import select
    from app.db.models import TaskFile
    from app.security.errors import NotFoundError
    row = db.scalar(select(TaskFile).where(TaskFile.id == file.id).with_for_update()
                    .execution_options(populate_existing=True))
    if row is None:
        raise NotFoundError("FILE_NOT_FOUND", "文件不存在")
    return row


def business_file(db, file, *, active_job=False):
    """与清理同一行锁；已过期副本不能由轮询或普通读取复活。排队解析有在途引用。"""
    from app.security.errors import AppError
    if file.storage_mode != "local":
        return file
    file = lock_file(db, file)
    if not available(file) and not (active_job and not file.temp_deleted_at and not file.original_deleted_at and
                                    _path(file.storage_key, storage_mode="local").is_file()):
        raise AppError(410, "TEMP_ORIGINAL_REQUIRED", "临时副本不可用，请提供与该稿匹配的原件")
    refresh_temp(db, file)
    return file



def clone_temp_key(key):
    """临时稿重解析：从认证密文流直接生成新密文，不经长期卷，不共享存储键。"""
    path = _path(key, storage_mode="local")
    return stage_chunks(crypto.decrypt_stream(path), path.stat().st_size)
