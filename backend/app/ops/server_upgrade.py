"""内网固定目录服务器升级：扫描 server-staging 目录，管理员核对版本并输入密码后由宿主执行器升级。"""
import hashlib
import json
import os
import re
import socket
import struct
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.audit import service as audit
from app.auth.service import authenticate
from app.config import get_settings
from app.db.session import get_db
from app.security.errors import AppError
from app.security.permissions import require
from app.security.sessions import AuthContext, client_ip, require_auth

router = APIRouter()
_ops = require("sys.ops")
_ADMIN = "/admin/ops/server-release"
_VER = r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})(?:-rc[1-9][0-9]{0,5})?"
_ARCHIVE_RE = re.compile(rf"^aireview-({_VER})(?:-from-({_VER}))?\.tar\.gz$")
_JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_MAX_SIZE = 16 * 1024 * 1024 * 1024  # 16 GiB
_MAX_FRAME = 64 * 1024

_SHA_LOCK = threading.Lock()
_SHA_CACHE: dict[tuple[str, int, int], str] = {}


class StagedUpgradeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    filename: Annotated[str, Field(min_length=1, max_length=160)]
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    password: Annotated[str, Field(min_length=1, max_length=128, repr=False)]


def staging_root() -> Path:
    return Path(os.environ.get("SERVER_STAGING_DIR", "/data/server-staging"))


def runner_socket() -> Path:
    return Path(os.environ.get("SERVER_UPGRADE_SOCKET", "/run/aireview-ops/server-upgrade.sock"))


def _version_key(version: str) -> tuple[int, int, int, int, int]:
    base, _, rc = version.partition("-rc")
    major, minor, patch = (int(x) for x in base.split("."))
    return (major, minor, patch, 0 if rc else 1, int(rc) if rc else 0)


def _valid_version(version: str | None) -> bool:
    return bool(version and re.fullmatch(_VER, version))


def _file_sha256(path: Path, stat_res: os.stat_result) -> str:
    key = (str(path), stat_res.st_size, stat_res.st_mtime_ns)
    with _SHA_LOCK:
        cached = _SHA_CACHE.get(key)
    if cached:
        return cached
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    hexsum = digest.hexdigest()
    with _SHA_LOCK:
        if len(_SHA_CACHE) > 64:
            _SHA_CACHE.clear()
        _SHA_CACHE[key] = hexsum
    return hexsum


def _call_runner(payload: dict, *, timeout: float = 5.0) -> dict:
    sock_path = runner_socket()
    if not sock_path.exists():
        raise AppError(503, "SERVER_UPGRADE_RUNNER_UNAVAILABLE", "服务器升级执行器未启动，请先在宿主机运行 install_server_upgrade.sh")
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(timeout)
            conn.connect(str(sock_path))
            conn.sendall(struct.pack("!I", len(raw)) + raw)
            header = bytearray()
            while len(header) < 4:
                chunk = conn.recv(4 - len(header))
                if not chunk:
                    raise OSError("eof")
                header.extend(chunk)
            (length,) = struct.unpack("!I", bytes(header))
            if length == 0 or length > _MAX_FRAME:
                raise OSError("invalid frame")
            body = bytearray()
            while len(body) < length:
                chunk = conn.recv(length - len(body))
                if not chunk:
                    raise OSError("eof")
                body.extend(chunk)
            return json.loads(bytes(body).decode("utf-8"))
    except (OSError, ValueError):
        raise AppError(503, "SERVER_UPGRADE_RUNNER_UNAVAILABLE", "无法连接宿主升级执行器，请检查 aireview-server-upgrade 服务") from None


def _scan_staged_packages(current_version: str | None) -> list[dict]:
    root = staging_root()
    if not root.is_dir():
        return []
    items: list[dict] = []
    for entry in root.iterdir():
        if entry.is_symlink() or not entry.is_file():
            continue
        matched = _ARCHIVE_RE.fullmatch(entry.name)
        if not matched:
            continue
        version = matched.group(1)
        base_version = matched.group(2)
        try:
            st = entry.stat()
            if st.st_size <= 0 or st.st_size > _MAX_SIZE:
                continue
            sha256 = _file_sha256(entry, st)
        except OSError:
            continue
        upgradable = True
        reason = None
        if _valid_version(current_version):
            assert current_version is not None
            if _version_key(version) < _version_key(current_version):
                upgradable = False
                reason = f"低于当前版本 V{current_version}"
            elif _version_key(version) == _version_key(current_version):
                upgradable = False
                reason = f"与当前运行版本 V{current_version} 相同"
        items.append({
            "filename": entry.name,
            "version": version,
            "base_version": base_version,
            "incremental": bool(base_version),
            "size": st.st_size,
            "sha256": sha256,
            "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
            "upgradable": upgradable,
            "reason": reason,
        })
    items.sort(key=lambda x: (_version_key(x["version"]), x["modified_at"]), reverse=True)
    return items


@router.get(_ADMIN + "/staged", dependencies=[Depends(_ops)])
async def list_staged(response: Response):
    response.headers["Cache-Control"] = "no-store"
    staging_ready = staging_root().is_dir()
    runner_ready = False
    active_job = None
    recent_jobs: list[dict] = []
    current = get_settings().app_version
    try:
        st = await run_in_threadpool(_call_runner, {"action": "status"})
        if st.get("ok"):
            runner_ready = True
            if _valid_version(st.get("installed_version")):
                current = st["installed_version"]
            active_job = st.get("active_job")
            recent_jobs = st.get("items") or []
    except AppError:
        runner_ready = False
    items = await run_in_threadpool(_scan_staged_packages, current) if staging_ready else []
    return {
        "available": staging_ready and runner_ready,
        "staging_ready": staging_ready,
        "runner_ready": runner_ready,
        "current_version": current if _valid_version(current) else None,
        "items": items,
        "active_job": active_job,
        "recent_jobs": recent_jobs,
    }


@router.post(_ADMIN + "/upgrade", status_code=202, dependencies=[Depends(_ops)])
async def start_upgrade(
    body: StagedUpgradeRequest,
    request: Request,
    response: Response,
    ctx: AuthContext = Depends(require_auth),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    matched = _ARCHIVE_RE.fullmatch(body.filename)
    if not matched:
        raise AppError(422, "SERVER_RELEASE_FILENAME", "发布包文件名不符合 aireview-<版本>.tar.gz 规范")
    version = matched.group(1)
    if not staging_root().is_dir():
        raise AppError(503, "SERVER_RELEASE_UNAVAILABLE", "服务器升级目录（deploy/server-staging）尚未挂载")
    current = get_settings().app_version
    if _valid_version(current) and _version_key(version) <= _version_key(current):
        raise AppError(409, "SERVER_RELEASE_CONFLICT", "目标版本不高于当前运行版本")
    user = authenticate(db, ctx.user.username, body.password, client_ip(request), record_login=False)
    if user.must_change_password:
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改密码")
    source = staging_root() / body.filename
    if source.is_symlink() or not source.is_file():
        raise AppError(404, "SERVER_RELEASE_NOT_FOUND", "服务器升级目录中未找到该发布包，请刷新列表")
    st = source.stat()
    if st.st_size <= 0 or st.st_size > _MAX_SIZE:
        raise AppError(413, "SERVER_RELEASE_SIZE", "发布包大小异常")
    actual_sha256 = await run_in_threadpool(_file_sha256, source, st)
    if actual_sha256 != body.sha256:
        raise AppError(409, "SERVER_RELEASE_CHANGED", "发布包内容已变化，请刷新列表后重新确认")

    job_id = uuid.uuid4().hex
    res = await run_in_threadpool(
        _call_runner,
        {"action": "start", "job_id": job_id, "filename": body.filename, "sha256": actual_sha256},
        timeout=10.0,
    )
    if not res.get("ok"):
        code = res.get("code")
        msg = res.get("message") or "无法启动服务器升级"
        if code == "BUSY":
            raise AppError(409, "SERVER_UPGRADE_BUSY", msg)
        if code == "NOT_FOUND":
            raise AppError(404, "SERVER_RELEASE_NOT_FOUND", msg)
        raise AppError(422, "SERVER_UPGRADE_REJECTED", msg)

    audit.record(
        db,
        "server_release_upgrade_started",
        user_id=user.id,
        target_type="server_release",
        target_id=version,
        detail={"job_id": job_id, "filename": body.filename, "sha256": actual_sha256},
        ip=client_ip(request),
    )
    db.commit()
    return res["job"]


@router.get(_ADMIN + "/jobs/{job_id}", dependencies=[Depends(_ops)])
async def job_status(job_id: str, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not _JOB_ID_RE.fullmatch(job_id):
        raise AppError(422, "SERVER_UPGRADE_JOB_INVALID", "升级任务编号格式不正确")
    res = await run_in_threadpool(_call_runner, {"action": "status", "job_id": job_id})
    if not res.get("ok"):
        raise AppError(404, "SERVER_UPGRADE_JOB_NOT_FOUND", res.get("message") or "未找到该升级任务")
    return res["job"]
