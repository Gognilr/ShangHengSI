"""停服主密钥轮换（V2-C-07）。显式使用两把密钥，不改变进程内主密钥缓存。"""
import hashlib
import hmac
import os
import re
import sys
import tempfile
from pathlib import Path

from sqlalchemy import and_, func, select, tuple_, update
from sqlalchemy.exc import IntegrityError

from app.db.base import Base
from app.db import models  # noqa: F401  注册全部元数据
from app.security import crypto


_ORIGINAL_NAME = re.compile(r"[0-9a-f]{32}")  # tasks/storage.py 的 storage_key


class RotationError(Exception):
    """只含表/主键或原件的不可逆位置标识，绝不携带底层异常。"""


def encrypted_columns():
    return [column for table in Base.metadata.sorted_tables for column in table.c if column.name.endswith("_enc")]


def _after_batch():
    """批次已持久化后的测试中断点；正常执行无操作。"""


def _rotate_blob(blob, old_key, new_key, location):
    try:
        crypto.decrypt(blob, key=new_key)
        return None
    except crypto.DecryptionError:
        pass
    try:
        return crypto.encrypt(crypto.decrypt(blob, key=old_key), key=new_key)
    except crypto.DecryptionError:
        raise RotationError(f"无法解密：{location}") from None


def _tables():
    groups = {}
    for col in encrypted_columns():
        groups.setdefault(col.table, []).append(col)
    return groups.items()


# 轮换的中间表示与真实索引（小写 hex）完全不相交；长度不变且可逆。
# 整个发票身份表只用一个事务；即便新旧索引的值交换，也不会撞唯一约束。
_HEX = "0123456789abcdef"
_STAGED = "GHIJKLMNOPQRSTUV"
_STAGE_TRANS = str.maketrans(_HEX, _STAGED)


def _preserve_onupdate(table, values):
    return {**{col.name: col for col in table.c if col.onupdate is not None}, **values}


def _check_invoice_index(canonical, digest, key, location):
    expected = crypto.invoice_identity_hmac(canonical, key=key)
    if not isinstance(digest, str) or not digest.isascii() or not hmac.compare_digest(digest, expected):
        raise RotationError(f"发票身份索引校验失败：{location}")


def _rotate_invoices(engine, table, columns, old_key, new_key, batch_size):
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("LOCK TABLE invoice_identities IN EXCLUSIVE MODE")
            last = None
            while True:
                q = select(table.c.id, table.c.identity_hmac, *columns).order_by(table.c.id).limit(batch_size)
                if last is not None:
                    q = q.where(table.c.id > last)
                rows = conn.execute(q).mappings().all()
                if not rows:
                    break
                for row in rows:
                    location = f"{table.name} 主键 {row['id']}"
                    active_key = new_key
                    try:
                        try:
                            canonical = crypto.decrypt_text(row["canonical_enc"], key=new_key)
                        except crypto.DecryptionError:
                            active_key = old_key
                            canonical = crypto.decrypt_text(row["canonical_enc"], key=old_key)
                    except (crypto.DecryptionError, UnicodeError):
                        raise RotationError(f"无法解密：{location}") from None
                    _check_invoice_index(canonical, row["identity_hmac"], active_key, location)
                    values = {}
                    if active_key == old_key:
                        values["canonical_enc"] = crypto.encrypt_text(canonical, key=new_key)
                        digest = crypto.invoice_identity_hmac(canonical, key=new_key)
                        values["identity_hmac"] = digest.translate(_STAGE_TRANS)
                    for col in columns:
                        if col.name != "canonical_enc" and row[col.name] is not None:
                            rotated = _rotate_blob(row[col.name], old_key, new_key, location)
                            if rotated is not None:
                                values[col.name] = rotated
                    if values:
                        conn.execute(update(table).where(table.c.id == row["id"]).values(_preserve_onupdate(table, values)))
                last = rows[-1]["id"]
            idx = table.c.identity_hmac
            conn.execute(update(table).where(func.left(idx, 1).in_(list(_STAGED))).values(_preserve_onupdate(
                table, {"identity_hmac": func.translate(idx, _STAGED, _HEX)},
            )))
    except IntegrityError:
        # 报错不能显示 SQL 参数（含密文、摘要等）；失败时无中间索引可见。
        raise RotationError("发票身份索引冲突：invoice_identities 已回滚") from None


def _rotate_database(engine, old_key, new_key, batch_size):
    for table, columns in _tables():
        if table.name == "invoice_identities":
            _rotate_invoices(engine, table, columns, old_key, new_key, batch_size)
            continue
        keys = list(table.primary_key)
        last = None
        while True:
            with engine.begin() as conn:
                query = select(*keys, *columns).order_by(*keys).limit(batch_size)
                if last is not None:
                    query = query.where(tuple_(*keys) > tuple_(*last))
                rows = conn.execute(query).mappings().all()
                if not rows:
                    break
                for row in rows:
                    values = {}
                    pk = [row[key.name] for key in keys]
                    location = f"{table.name} 主键 {','.join(str(value) for value in pk)}"
                    for column in columns:
                        blob = row[column.name]
                        if blob is not None:
                            changed = _rotate_blob(blob, old_key, new_key, location)
                            if changed is not None:
                                values[column.name] = changed
                    if values:
                        # 仅更换密文，不改变业务修改时间等 Python onupdate 字段。
                        conn.execute(update(table).where(and_(*(key == value for key, value in zip(keys, pk)))).values(_preserve_onupdate(table, values)))
                last = [rows[-1][key.name] for key in keys]
            _after_batch()


def _originals(directory):
    """V2Q-75：与存储、备份、恢复同一规则，只取 32 位小写十六进制命名的条目；
    上传或恢复中断留下的 .tmp、.restore-* 等其他条目不读不改。返回列表，供改库前预检。"""
    directory = Path(directory)
    if not directory.is_dir() or directory.is_symlink():
        raise RotationError("原件目录不可用：files")
    originals = []
    for path in sorted(directory.iterdir()):
        if not _ORIGINAL_NAME.fullmatch(path.name):
            continue
        location = "files:" + hashlib.sha256(path.name.encode()).hexdigest()[:16]
        if path.is_symlink() or not path.is_file():
            raise RotationError(f"原件不是普通文件：{location}")
        originals.append((path, location))
    return originals


def _replace_original(path, blob):
    temp = None
    try:
        info = path.stat()
        fd, name = tempfile.mkstemp(prefix=".rotate-", suffix=".tmp", dir=path.parent)
        temp = Path(name)
        with os.fdopen(fd, "wb") as handle:
            if hasattr(os, "fchown"):
                os.fchown(handle.fileno(), info.st_uid, info.st_gid)
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        # 改名也持久化，断电后仍是完整的新文件或旧文件。
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _rewrap_stream_file(path, old_key, new_key):
    try:
        for _ in crypto.decrypt_stream(path, key=new_key):
            pass
        return  # 已完整验证的新密文；续做不更换 nonce。
    except crypto.DecryptionError:
        pass
    replacement = path.with_name(".rotate-" + path.name)
    try:
        crypto.encrypt_stream(replacement, crypto.decrypt_stream(path, key=old_key), key=new_key)
        info = path.stat()
        if hasattr(os, "chown"):
            os.chown(replacement, info.st_uid, info.st_gid)
        os.replace(replacement, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        replacement.unlink(missing_ok=True)


def _rotate_temp_cache(engine, root, old_key, new_key, batch_size):
    """停服维护尽量保留尚可用的临时副本；已丢失的缓存不是长期原件校验失败。"""
    from app.db.base import utcnow
    files = models.TaskFile.__table__
    last = None

    def available(name):
        if not _ORIGINAL_NAME.fullmatch(name):
            raise RotationError("临时文件引用无效")
        p = root / name
        if p.is_symlink() or not p.is_file():
            return False
        try:
            if not crypto.is_stream(p):
                return False
            _rewrap_stream_file(p, old_key, new_key)
            return True
        except (crypto.DecryptionError, FileNotFoundError):
            return False

    while True:
        with engine.begin() as conn:
            stmt = select(files.c.id, files.c.storage_key, files.c.converted_storage_key).where(
                files.c.storage_mode == "local", files.c.temp_deleted_at.is_(None))
            if last is not None:
                stmt = stmt.where(files.c.id > last)
            rows = conn.execute(stmt.order_by(files.c.id).limit(batch_size).with_for_update()).all()
            if not rows:
                return
            for row in rows:
                if not available(row.storage_key):
                    conn.execute(update(files).where(files.c.id == row.id).values(temp_deleted_at=utcnow()))
                elif row.converted_storage_key and not available(row.converted_storage_key):
                    # 可从仍有效的旧格式原件重新转换；原始节点/建议不清除。
                    conn.execute(update(files).where(files.c.id == row.id).values(converted_storage_key=None))
            last = rows[-1].id


def rotate_key(engine, files_dir, old_key, new_key, *, batch_size=500, temp_files_dir=None):
    if len(old_key) != crypto.KEY_SIZE or len(new_key) != crypto.KEY_SIZE or old_key == new_key:
        raise RotationError("新旧主密钥须为不同的 32 字节密钥")
    if not 1 <= batch_size <= 500:
        raise RotationError("数据库批次须为 1–500 行")
    # 原件清单先于数据库检查，目录或原件不合格时不留下部分轮换。
    from app.config import get_settings
    cache = Path(temp_files_dir if temp_files_dir is not None else get_settings().temp_files_dir)
    long_dir = Path(files_dir)
    if (cache.is_symlink() or cache.resolve().is_relative_to(long_dir.resolve())
            or long_dir.resolve().is_relative_to(cache.resolve())
            or cache.exists() and long_dir.exists() and cache.samefile(long_dir)):
        raise RotationError("临时卷和长期原件卷必须分离")
    originals = _originals(files_dir)
    _rotate_database(engine, old_key, new_key, batch_size)
    # 若库中仍存在尚未迁移的遗留明文外发正文，直接用新主密钥分批加密并清空旧明文列。
    from sqlalchemy.orm import Session as _Session
    from app.llm.gateway import migrate_legacy_outbound_bodies
    with _Session(engine) as _db:
        migrate_legacy_outbound_bodies(_db, batch_size=batch_size, key=new_key)
    for path, location in originals:
        try:
            if crypto.is_stream(path):
                _rewrap_stream_file(path, old_key, new_key)
                continue
            changed = _rotate_blob(path.read_bytes(), old_key, new_key, location)
            if changed is not None:
                _replace_original(path, changed)
        except OSError:
            raise RotationError(f"原件读写失败：{location}") from None


    _rotate_temp_cache(engine, cache, old_key, new_key, batch_size)


def verify_key(engine, files_dir, key):
    """只要求持久化密文可解；缺失或过期的本地保留临时卷不属于长期完整性证明。"""
    for table, columns in _tables():
        with engine.connect() as conn:
            if table.name == "invoice_identities":
                # 查重依赖索引而非密文能解开即可；流式全量验证，不依赖抽样。
                q = select(table.c.id, table.c.canonical_enc, table.c.identity_hmac)
                for row in conn.execute(q.execution_options(yield_per=500)):
                    location = f"{table.name} 主键 {row.id}"
                    try:
                        canonical = crypto.decrypt_text(row.canonical_enc, key=key)
                    except (crypto.DecryptionError, UnicodeError):
                        raise RotationError(f"校验失败：{location}") from None
                    _check_invoice_index(canonical, row.identity_hmac, key, location)
            for col in columns:
                if table.name == "invoice_identities" and col.name == "canonical_enc":
                    continue
                rows = conn.execute(select(*table.primary_key, col).where(col.is_not(None)).order_by(*table.primary_key).limit(20)).mappings()
                for row in rows:
                    try:
                        crypto.decrypt(row[col.name], key=key)
                    except crypto.DecryptionError:
                        pk = ','.join(str(row[c.name]) for c in table.primary_key)
                        raise RotationError(f"抽查失败：{table.name} 主键 {pk}") from None
    for number, (path, location) in enumerate(_originals(files_dir)):
        if number >= 20:
            break
        try:
            if crypto.is_stream(path):
                for _ in crypto.decrypt_stream(path, key=key):
                    pass
            else:
                crypto.decrypt_file(path, key=key)
        except (crypto.DecryptionError, OSError):
            raise RotationError(f"原件抽查失败：{location}") from None


def command(args):
    """CLI 边界只输出受控位置或异常类型，数据库异常可能含参数，不能直接打印。"""
    from app.config import get_settings
    from app.db.session import get_sessionmaker
    try:
        with get_sessionmaker()() as db:
            engine = db.get_bind()
        if args.command == "rotate-key":
            rotate_key(engine, get_settings().files_dir, crypto.load_master_key(args.old_key_file),
                       crypto.load_master_key(args.new_key_file))
            print("主密钥数据轮换已完成，请继续验证并按脚本切换密钥文件。")
        else:
            verify_key(engine, get_settings().files_dir, crypto.load_master_key(args.key_file))
            print("新主密钥抽查通过。")
        return 0
    except RotationError as exc:
        print(f"错误：{exc}", file=sys.stderr)
    except Exception as exc:  # 异常消息可能含密文/连接串，只报告类型。
        print(f"错误：密钥操作失败（{type(exc).__name__}），请检查配置与数据库状态。", file=sys.stderr)
    return 1
