"""管理员复核密码后，通过一次发布授权和固定公开验签公钥部署 Windows 更新。"""
import base64
import binascii
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.audit import service as audit
from app.auth.service import authenticate
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import Session as UserSession, User
from app.db.session import get_db
from app.security import crypto
from app.security.errors import AppError
from app.security.permissions import ensure, require
from app.security.sessions import AuthContext, client_ip, require_auth

router = APIRouter()
log = logging.getLogger(__name__)
_ops = require("sys.ops")
_VERSION = r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})"
_INSTALLER_RE = re.compile(rf"^ShanghengSI-({_VERSION})-x64-setup\.exe$")
_AAD = b"ShangHengSI/windows-publication/v1"
_MAX_SIZE = 256 * 1024 * 1024
_ADMIN = "/admin/ops/windows-release"
_CLIENT = "/client/windows-publication"


class ReleaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    version: Annotated[str, Field(pattern=r"^" + _VERSION + r"$")]
    size: Annotated[int, Field(strict=True, ge=2, le=_MAX_SIZE)]
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    notes: Annotated[str, Field(max_length=1000)]
    password: Annotated[str, Field(min_length=1, max_length=128, repr=False)]


class StagedPublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    filename: Annotated[str, Field(min_length=1, max_length=128)]
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    notes: Annotated[str, Field(default="", max_length=1000)]
    password: Annotated[str, Field(min_length=1, max_length=128, repr=False)]


def release_root():
    return Path(os.environ.get("DESKTOP_PUBLISHED_DIR", "/data/desktop-published"))


def staging_root():
    return Path(os.environ.get("DESKTOP_STAGING_DIR", "/data/desktop-staging"))


def _public_key():
    path = Path(os.environ.get("DESKTOP_RELEASE_PUBLIC_KEY", "/etc/aireview/desktop-release-trust/desktop-update.pub"))
    try:
        key = serialization.load_pem_public_key(path.read_bytes())
        if isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1):
            return key
    except (OSError, ValueError, TypeError):
        pass
    raise AppError(503, "DESKTOP_RELEASE_TRUST_UNAVAILABLE", "服务器未配置经核对的 Windows 发布公钥")


def _private_key():
    path = Path(os.environ.get("DESKTOP_RELEASE_PRIVATE_KEY", "/run/secrets/desktop-update.key"))
    pass_path = Path(os.environ.get("DESKTOP_RELEASE_PRIVATE_KEY_PASS_FILE", "/run/secrets/desktop-update.pass"))
    password = None
    try:
        if pass_path.is_file():
            raw_pass = pass_path.read_bytes().strip()
            if raw_pass:
                password = raw_pass
        key = serialization.load_pem_private_key(path.read_bytes(), password=password)
        if not (isinstance(key, ec.EllipticCurvePrivateKey) and isinstance(key.curve, ec.SECP256R1)):
            raise ValueError("not secp256r1")
        pub = _public_key()
        if key.public_key().public_numbers() != pub.public_numbers():
            raise ValueError("key mismatch")
        return key
    except AppError:
        raise
    except (OSError, ValueError, TypeError):
        raise AppError(503, "DESKTOP_RELEASE_SIGNING_UNAVAILABLE", "服务器未配置有效的 Windows 自动签名私钥，或与发布公钥不匹配")


def _scan_staged_installers(current_version: str | None) -> list[dict]:
    root = staging_root()
    if not root.is_dir():
        return []
    items: list[dict] = []
    for entry in root.iterdir():
        if entry.is_symlink() or not entry.is_file():
            continue
        matched = _INSTALLER_RE.fullmatch(entry.name)
        if not matched:
            continue
        version = matched.group(1)
        try:
            stat = entry.stat()
            if stat.st_size < 2 or stat.st_size > _MAX_SIZE:
                continue
            digest = hashlib.sha256()
            with entry.open("rb") as fh:
                head = fh.read(2)
                if head != b"MZ":
                    continue
                digest.update(head)
                while chunk := fh.read(1024 * 1024):
                    digest.update(chunk)
        except OSError:
            continue
        publishable = True
        reason = None
        if current_version:
            if _version_tuple(version) < _version_tuple(current_version):
                publishable = False
                reason = f"低于当前版本 V{current_version}"
            elif _version_tuple(version) == _version_tuple(current_version) and (release_root() / "current").exists():
                publishable = False
                reason = f"与当前已发布版本 V{current_version} 相同"
        items.append({
            "filename": entry.name,
            "version": version,
            "size": stat.st_size,
            "sha256": digest.hexdigest(),
            "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            "publishable": publishable,
            "reason": reason,
        })
    items.sort(key=lambda item: (_version_tuple(item["version"]), item["modified_at"]), reverse=True)
    return items


def _installed_version(root):
    try:
        current = json.loads((root / "current" / "latest.json").read_bytes())["version"]
    except FileNotFoundError:
        # 手工发布的 Windows 版本可与服务端版本不同。
        legacy = Path(os.environ.get("DESKTOP_LEGACY_MANIFEST", "/etc/aireview/desktop-downloads/install.json"))
        try:
            current = json.loads(legacy.read_bytes())["version"]
        except (FileNotFoundError, KeyError, TypeError, ValueError):
            return None
    return current if isinstance(current, str) and re.fullmatch(_VERSION, current) else None


def _version_tuple(version):
    return tuple(map(int, version.split(".")))


def _cleanup_stale_staged_installers(published_version: str) -> None:
    """发布新版成功后清理暂存目录中 <= 已发布版本的旧安装包；权限受阻时仅记日志不回滚发布。"""
    root = staging_root()
    if not root.is_dir():
        return
    cutoff = _version_tuple(published_version)
    try:
        entries = list(root.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.is_symlink() or not entry.is_file():
            continue
        matched = _INSTALLER_RE.fullmatch(entry.name)
        if not matched:
            continue
        if _version_tuple(matched.group(1)) <= cutoff:
            try:
                entry.unlink()
            except OSError as exc:
                log.warning("清理旧 Windows 暂存包失败：%s (%s)", entry.name, exc)


def _cleanup_old_published_versions(root: Path, current_version: str) -> None:
    """仅保留当前线上最新已发布版本，自动清理旧版本目录与安装链接。"""
    cutoff = _version_tuple(current_version)
    installers = root / "installers"
    if installers.is_dir():
        for entry in installers.iterdir():
            matched = _INSTALLER_RE.fullmatch(entry.name)
            if not matched or _version_tuple(matched.group(1)) >= cutoff:
                continue
            try:
                entry.unlink()
            except OSError as exc:
                log.warning("清理旧 Windows 安装链接失败：%s (%s)", entry.name, exc)
    versions = root / "versions"
    if versions.is_dir():
        for entry in versions.iterdir():
            if entry.is_symlink() or not entry.is_dir() or not re.fullmatch(_VERSION, entry.name):
                continue
            if _version_tuple(entry.name) >= cutoff:
                continue
            try:
                shutil.rmtree(entry)
            except OSError as exc:
                log.warning("清理旧 Windows 已发布目录失败：%s (%s)", entry.name, exc)


@router.get(_ADMIN, dependencies=[Depends(_ops)])
def status():
    try:
        _public_key()
        available = release_root().is_dir()
    except AppError:
        available = False
    return {"available": available, "version": _installed_version(release_root())}


@router.get(_ADMIN + "/staged", dependencies=[Depends(_ops)])
def list_staged():
    root = release_root()
    current = _installed_version(root)
    try:
        _private_key()
        signing_ready = True
    except AppError:
        signing_ready = False
    staging_ready = staging_root().is_dir()
    available = signing_ready and staging_ready and root.is_dir()
    items = _scan_staged_installers(current) if staging_ready else []
    return {
        "available": available,
        "signing_ready": signing_ready,
        "staging_ready": staging_ready,
        "current_version": current,
        "items": items,
    }


@router.post(_ADMIN + "/publish-staged", status_code=201, dependencies=[Depends(_ops)])
def publish_staged(
    body: StagedPublishRequest,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    db: Session = Depends(get_db),
):
    matched = _INSTALLER_RE.fullmatch(body.filename)
    if not matched:
        raise AppError(422, "DESKTOP_RELEASE_FILENAME", "安装包文件名不符合 ShanghengSI-<版本>-x64-setup.exe 规范")
    version = matched.group(1)
    root = release_root()
    if not root.is_dir() or not staging_root().is_dir():
        raise AppError(503, "DESKTOP_RELEASE_UNAVAILABLE", "服务器升级目录或发布目录尚未配置")
    private_key = _private_key()
    current = _installed_version(root)
    if current and (_version_tuple(version) < _version_tuple(current) or ((root / "current").exists() and version == current)):
        raise AppError(409, "DESKTOP_RELEASE_CONFLICT", "该版本已发布或早于当前线上版本")
    user = authenticate(db, ctx.user.username, body.password, client_ip(request), record_login=False)
    if user.must_change_password:
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改密码")
    source = staging_root() / body.filename
    if source.is_symlink() or not source.is_file():
        raise AppError(404, "DESKTOP_RELEASE_NOT_FOUND", "服务器升级目录中未找到该安装包，请刷新列表")
    login_version = get_settings().app_version
    min_server_version = login_version if re.fullmatch(_VERSION, login_version) else "3.9.0"
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=root) as temp:
        draft = Path(temp) / "release"
        draft.mkdir(mode=0o755)
        size, digest = 0, hashlib.sha256()
        with source.open("rb") as src, (draft / body.filename).open("xb") as dst:
            head = src.read(2)
            if head != b"MZ":
                raise AppError(422, "DESKTOP_RELEASE_INSTALLER", "文件不是有效的 Windows 安装程序")
            dst.write(head)
            digest.update(head)
            size += len(head)
            while chunk := src.read(1024 * 1024):
                size += len(chunk)
                if size > _MAX_SIZE:
                    raise AppError(413, "DESKTOP_RELEASE_SIZE", "安装包超出允许大小")
                dst.write(chunk)
                digest.update(chunk)
        actual_sha256 = digest.hexdigest()
        if actual_sha256 != body.sha256:
            raise AppError(409, "DESKTOP_RELEASE_CHANGED", "安装包内容已变化，请刷新列表后重新确认")
        pkg_sig = base64.b64encode(
            private_key.sign(digest.digest(), ec.ECDSA(utils.Prehashed(hashes.SHA256())))
        ).decode("ascii")
        package = {
            "filename": body.filename,
            "url": "/downloads/desktop/" + body.filename,
            "size": size,
            "sha256": actual_sha256,
            "signature": pkg_sig,
        }
        manifest_obj = {
            "version": version,
            "min_server_version": min_server_version,
            "notes": body.notes.strip(),
            "arch": "windows-x86_64",
            "pub_date": None,
            "package": package,
        }
        raw_manifest = json.dumps(manifest_obj, ensure_ascii=False).encode("utf-8")
        manifest_sig = base64.b64encode(
            private_key.sign(raw_manifest, ec.ECDSA(hashes.SHA256()))
        ).decode("ascii")
        (draft / "latest.json").write_bytes(raw_manifest)
        (draft / "latest.json.sig").write_text(manifest_sig, encoding="ascii")
        (draft / "install.json").write_text(
            json.dumps({"version": version, "arch": "windows-x86_64", "package": {k: v for k, v in package.items() if k != "signature"}}),
            encoding="utf-8",
        )
        _activate(root, draft, version, body.filename)
    _cleanup_stale_staged_installers(version)
    audit.record(
        db,
        "desktop_release_published",
        user_id=user.id,
        target_type="desktop_release",
        target_id=version,
        detail={"sha256": actual_sha256, "mode": "server_staged"},
        ip=client_ip(request),
    )
    db.commit()
    return {"version": version, "filename": body.filename, "sha256": actual_sha256}


@router.post(_ADMIN + "/authorize", dependencies=[Depends(_ops)])
def authorize(body: ReleaseRequest, request: Request, ctx: AuthContext = Depends(require_auth), db: Session = Depends(get_db)):
    if not status()["available"]:
        raise AppError(503, "DESKTOP_RELEASE_UNAVAILABLE", "应用内发布目录或公钥尚未配置")
    current = _installed_version(release_root())
    if current and _version_tuple(body.version) < _version_tuple(current):
        raise AppError(409, "DESKTOP_RELEASE_OLDER", "不能发布早于当前版本的客户端")
    user = authenticate(db, ctx.user.username, body.password, client_ip(request), record_login=False)
    if user.must_change_password:
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改密码")
    login_version = get_settings().app_version
    plan = {"version": body.version, "min_server_version": login_version if re.fullmatch(_VERSION, login_version) else "3.9.0",
            "size": body.size, "sha256": body.sha256, "notes": body.notes}
    payload = {"session": ctx.session.token_hash, "until": (utcnow() + timedelta(minutes=5)).timestamp(), "plan": plan}
    ticket = base64.urlsafe_b64encode(crypto.encrypt_text(json.dumps(payload), aad=_AAD)).decode("ascii")
    audit.record(db, "desktop_release_authorized", user_id=user.id, target_type="desktop_release",
                 target_id=body.version, ip=client_ip(request))
    db.commit()
    return {"ticket": ticket}


def _authorization(request, db):
    try:
        contents = request.headers["Authorization"]
        scheme, ticket = contents.split(" ", 1)
        if scheme != "Bearer" or len(ticket) > 8192:
            raise ValueError
        raw = base64.b64decode(ticket, altchars=b"-_", validate=True)
        payload = json.loads(crypto.decrypt_text(raw, aad=_AAD))
        if not utcnow().timestamp() < payload["until"]:
            raise ValueError
        session = db.get(UserSession, payload["session"])
        if session is None or session.expires_at <= utcnow():
            raise ValueError
        user = db.get(User, session.user_id)
        if user is None or user.status != "active" or user.must_change_password:
            raise ValueError
    except (KeyError, TypeError, ValueError, crypto.DecryptionError) as exc:
        raise AppError(401, "DESKTOP_RELEASE_AUTHORIZATION", "发布授权已失效，请重新确认") from exc
    ensure(db, user, "sys.ops")
    return user, payload["plan"]


@router.get(_CLIENT)
def signing_plan(request: Request, db: Session = Depends(get_db)):
    return _authorization(request, db)[1]


def _signature(text):
    raw = base64.b64decode(text, validate=True)
    if len(raw) == 64:
        return utils.encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    return raw


def _manifest(request, plan, key):
    try:
        raw = base64.b64decode(request.headers["X-Release-Manifest"], validate=True)
        if len(raw) > 8192:
            raise ValueError
        signature = request.headers["X-Release-Signature"]
        key.verify(_signature(signature), raw, ec.ECDSA(hashes.SHA256()))
        parsed = json.loads(raw)
        filename = f"ShanghengSI-{plan['version']}-x64-setup.exe"
        path = "/downloads/desktop/" + filename
        package = parsed.pop("package")
        package_signature = _signature(package.pop("signature"))
        if parsed != {k: plan[k] for k in ("version", "min_server_version", "notes")} | {
            "arch": "windows-x86_64", "pub_date": None
        } or package != {"filename": filename, "url": path, "size": plan["size"], "sha256": plan["sha256"]}:
            raise ValueError
        return raw, signature, filename, package_signature, package
    except (KeyError, TypeError, ValueError, binascii.Error, InvalidSignature) as exc:
        raise AppError(422, "DESKTOP_RELEASE_MANIFEST", "清单签名不符或超出本次发布授权") from exc


def _activate(root, draft, version, filename):
    installers = root / "installers"
    versions = root / "versions"
    installers.mkdir(exist_ok=True)
    versions.mkdir(exist_ok=True)
    with (root / ".publication.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = _installed_version(root)
        target = versions / version
        if target.exists() or (current and (_version_tuple(current) > _version_tuple(version)
                or ((root / "current").exists() and current == version))):
            raise AppError(409, "DESKTOP_RELEASE_CONFLICT", "该版本已发布或已被较新版本取代")
        os.rename(draft, target)
        installer = installers / filename
        link = root / f".current-{uuid.uuid4().hex}"
        installer_created = False
        try:
            os.symlink(f"../versions/{version}/{filename}", installer)
            installer_created = True
            os.symlink(f"versions/{version}", link)
            os.replace(link, root / "current")
        except OSError:
            if installer_created:
                installer.unlink()
            link.unlink(missing_ok=True)
            os.rename(target, draft)
            raise
        _cleanup_old_published_versions(root, version)


@router.post(_CLIENT, status_code=201)
async def publish(request: Request, db: Session = Depends(get_db)):
    user, plan = await run_in_threadpool(_authorization, request, db)
    key = await run_in_threadpool(_public_key)
    raw, signature, filename, package_signature, package = _manifest(request, plan, key)
    root = release_root()
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=root) as temp:
        draft = Path(temp) / "release"
        draft.mkdir(mode=0o755)
        size, digest = 0, hashlib.sha256()
        with (draft / filename).open("xb") as file:
            async for chunk in request.stream():
                size += len(chunk)
                if size > plan["size"]:
                    raise AppError(413, "DESKTOP_RELEASE_SIZE", "安装包超出已核对的大小")
                await run_in_threadpool(file.write, chunk)
                digest.update(chunk)
        try:
            if size != plan["size"] or digest.hexdigest() != plan["sha256"]:
                raise InvalidSignature
            key.verify(package_signature, digest.digest(), ec.ECDSA(utils.Prehashed(hashes.SHA256())))
        except InvalidSignature as exc:
            raise AppError(422, "DESKTOP_RELEASE_INSTALLER", "安装包的摘要或签名未通过校验") from exc
        (draft / "latest.json").write_bytes(raw)
        (draft / "latest.json.sig").write_text(signature, encoding="ascii")
        (draft / "install.json").write_text(json.dumps({"version": plan["version"], "arch": "windows-x86_64",
                                                        "package": package}), encoding="utf-8")
        db.expire_all()
        await run_in_threadpool(_authorization, request, db)
        await run_in_threadpool(_activate, root, draft, plan["version"], filename)
    await run_in_threadpool(_cleanup_stale_staged_installers, plan["version"])
    audit.record(db, "desktop_release_published", user_id=user.id, target_type="desktop_release",
                 target_id=plan["version"], detail={"sha256": plan["sha256"]}, ip=client_ip(request))
    db.commit()
    return {"version": plan["version"]}
