"""签名发布包受限暂存与只读预检；绝不取出脚本执行，不将暂存卷提供给宿主执行器。"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import stat
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from app.config import get_settings
from app.db.base import utcnow
from app.db.models import BackupRecord
from app.ops import agent_client
from app.security.errors import AppError

STAGING_DIR = Path("/data/update-staging")
TRUST_DIR = Path("/etc/aireview/release-trust")
TRUST_UID = 0
GIB = 1024**3
MAX_BYTES = 12*GIB
CHUNK_BYTES = 32*1024**2
RESERVE = GIB // 2
TTL = 24*3600
_HEX = re.compile(r"[a-f0-9]{64}")
_SAFE = os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
_CADDY = frozenset({"Caddyfile", *("caddy/"+n for n in
                   ("cert.html.template","custom.global","custom.tls","development.global","development.tls","start.sh"))})


def _error(http,code):
    return AppError(http,code,"发布包无法进入下一步，请检查签名、暂存限额和预检证据")


def _public_key():
    try:
        with contextlib.ExitStack() as stack:
            d = os.open(TRUST_DIR, os.O_RDONLY | os.O_DIRECTORY | _SAFE)
            stack.callback(os.close,d)
            fd = os.open("release-signing.pub",os.O_RDONLY | _SAFE,dir_fd=d)
            stack.callback(os.close,fd)
            a,b=os.fstat(d),os.fstat(fd)
            if (a.st_uid != TRUST_UID or b.st_uid != TRUST_UID or (a.st_mode | b.st_mode)&0o022
                or not stat.S_ISREG(b.st_mode) or b.st_nlink != 1 or b.st_size >4096):
                raise ValueError
            return os.read(fd,4097)
    except (OSError,ValueError):
        raise _error(503,"TRUST_KEY") from None


def _release(fn,*a,**kw):
    from app.ops.release_package import ReleaseError
    try:
        return fn(*a,**kw)
    except ReleaseError as exc:
        code = exc.code if exc.code in {"TRUST_KEY","SIGNATURE_INVALID","ARCHIVE_DIGEST","ARCHIVE_LIMIT",
                "ARCHIVE_FORMAT","ARCHIVE_PATH","ARCHIVE_MANIFEST","IMAGE_MANIFEST"} else "ARCHIVE_FORMAT"
        raise _error(503 if code=="TRUST_KEY" else 422,code) from None


@contextlib.contextmanager
def _store():
    try:
        STAGING_DIR.mkdir(mode=0o700,exist_ok=True)
        d = os.open(STAGING_DIR, os.O_RDONLY | os.O_DIRECTORY | _SAFE)
    except OSError:
        raise _error(503,"OPS_UPDATE_STAGE_UNSAFE") from None
    try:
        s=os.fstat(d)
        if s.st_uid != os.geteuid() or s.st_mode & 0o077:
            raise _error(503,"OPS_UPDATE_STAGE_UNSAFE")
        try:
            fcntl.flock(d, fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise _error(409,"OPS_UPDATE_BUSY") from None
        yield d
    finally:
        os.close(d)


@contextlib.contextmanager
def _open(d,name,flags):
    fd=os.open(name, flags|_SAFE,0o600,dir_fd=d)
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=os.geteuid() or s.st_mode&0o077:
            raise _error(503,"OPS_UPDATE_STAGE_UNSAFE")
        yield fd
    finally:
        os.close(fd)


def _entries(d):
    now=time.time()
    rows={}
    with os.scandir(d) as scan:
        names=[]
        for item in scan:
            if len(names)>=128:
                raise _error(503,"OPS_UPDATE_STAGE_UNSAFE")
            names.append(item.name)
    for name in names:
        if not name.endswith(".json") or not agent_client.valid_job_id(name[:-5]):
            continue
        pid=name[:-5]
        try:
            with _open(d,name,os.O_RDONLY) as fd:
                raw=os.read(fd,8193)
                if len(raw)>8192:
                    raise ValueError
                m=json.loads(raw)
                if (set(m)!={"owner","sha256","expected_bytes","created","signature"}
                    or not isinstance(m["owner"],str) or not _HEX.fullmatch(m["sha256"])
                    or type(m["expected_bytes"]) is not int or not 0<m["expected_bytes"]<=MAX_BYTES
                    or type(m["created"]) is not int or type(m["signature"]) is not str):
                    raise ValueError
            with _open(d,pid+".pkg",os.O_RDONLY) as data:
                size=os.fstat(data).st_size
            if size>m["expected_bytes"]:
                raise ValueError
            if now >= m["created"] + TTL:
                _remove(d,pid)
                continue
            rows[pid]={**m,"received_bytes":size}
        except (TypeError,OSError,ValueError,KeyError):
            raise _error(503,"OPS_UPDATE_STAGE_UNSAFE") from None
    # 只回收本站事务中断产生的无主私有文件，不跟随链接，不接收任何客户端路径。
    for name in names:
        stem=name.removesuffix(".pkg")
        if not name.endswith(".pkg") or not agent_client.valid_job_id(stem) or stem+".json" in names:
            continue
        with _open(d,name,os.O_RDONLY) as fd:
            if now-os.fstat(fd).st_mtime >= TTL:
                os.unlink(name,dir_fd=d)
    return rows


def _remove(d,pid):
    # 先移除登记；断电时残留孤立的只可能是 .pkg，下一次清理可安全回收。
    os.unlink(pid+".json",dir_fd=d)
    os.unlink(pid+".pkg",dir_fd=d)


def _receipt(pid,m):
    return {"id":pid,"sha256":m["sha256"],"expected_bytes":m["expected_bytes"],"received_bytes":m["received_bytes"],
            "state":"staged" if m["received_bytes"]==m["expected_bytes"] else "uploading",
            "expires_at":datetime.fromtimestamp(m["created"]+TTL,UTC)}


def _owned(rows,pid,user_id):
    if pid not in rows or rows[pid]["owner"]!=str(user_id):
        raise _error(404,"OPS_UPDATE_NOT_FOUND")
    return rows[pid]


def _space(d):
    v=os.fstatvfs(d)
    return v.f_bavail*v.f_frsize


def list_packages(user_id):
    with _store() as d:
        rows=_entries(d)
        return {"items":[_receipt(pid,m) for pid,m in sorted(rows.items(),key=lambda pair:-pair[1]["created"])
                         if m["owner"]==str(user_id)],"chunk_bytes":CHUNK_BYTES,"max_bytes":MAX_BYTES}


def register(signature,user_id):
    from app.ops.release_package import verify_signature
    sig=signature.encode("utf-8")
    if len(sig)>4096:
        raise _error(422,"SIGNATURE_INVALID")
    digest,size=_release(verify_signature,sig,public_key_pem=_public_key())
    if not 0<size<=MAX_BYTES:
        raise _error(413,"ARCHIVE_LIMIT")
    with _store() as d:
        rows=_entries(d)
        mine=[(pid,m) for pid,m in rows.items() if m["owner"]==str(user_id)]
        for pid,m in mine:
            if m["sha256"]==digest and m["expected_bytes"]==size and m["signature"]==signature:
                return _receipt(pid,m)
        reserved=sum(m["expected_bytes"] for m in rows.values())
        outstanding=reserved-sum(m["received_bytes"] for m in rows.values())
        if len(mine)>=2 or len(rows)>=4 or reserved+size>2*MAX_BYTES:
            raise _error(409,"OPS_UPDATE_QUOTA")
        if _space(d) < RESERVE+outstanding+size:
            raise _error(409,"OPS_UPDATE_DISK")
        pid=uuid.uuid4().hex
        m={"owner":str(user_id),"sha256":digest,"expected_bytes":size,"created":int(time.time()),"signature":signature}
        with _open(d,pid+".pkg",os.O_RDWR|os.O_CREAT|os.O_EXCL):
            pass
        try:
            with _open(d,pid+".json",os.O_WRONLY|os.O_CREAT|os.O_EXCL) as fd:
                body=json.dumps(m,separators=(",",":")).encode()
                if os.write(fd,body)!=len(body):
                    raise OSError
                os.fsync(fd)
            os.fsync(d)
        except BaseException:
            for suffix in (".json",".pkg"):
                try: os.unlink(pid+suffix,dir_fd=d)
                except FileNotFoundError: pass
            raise
        return _receipt(pid,{**m,"received_bytes":0})


def append(pid,user_id,offset,chunks):
    with _store() as d:
        m=_owned(_entries(d),pid,user_id)
        if offset!=m["received_bytes"] or offset>=m["expected_bytes"]:
            raise _error(409,"OPS_UPDATE_OFFSET")
        n=0
        bound=min(CHUNK_BYTES,m["expected_bytes"]-offset)
        if _space(d)<RESERVE+bound:
            raise _error(409,"OPS_UPDATE_DISK")
        with _open(d,pid+".pkg",os.O_WRONLY) as fd:
            if os.lseek(fd,0,os.SEEK_END)!=offset:
                raise _error(409,"OPS_UPDATE_OFFSET")
            try:
                for part in chunks:
                    n+=len(part)
                    if n>bound: raise _error(413,"OPS_UPDATE_CHUNK_LIMIT")
                    view=memoryview(part)
                    while view:
                        written=os.write(fd,view)
                        if written<=0: raise OSError
                        view=view[written:]
                if not n: raise _error(422,"OPS_UPDATE_EMPTY_CHUNK")
                os.fsync(fd)
            except BaseException:
                os.ftruncate(fd,offset)
                os.fsync(fd)
                raise
        return _receipt(pid,{**m,"received_bytes":offset+n})


def discard(pid,user_id):
    with _store() as d:
        _owned(_entries(d),pid,user_id)
        _remove(d,pid)
        os.fsync(d)

