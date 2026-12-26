"""登录会话与桌面持久设备会话（SPEC 17.1、18.4；V39-A-01）。

- 普通浏览器会话：随机令牌只放 HttpOnly、Secure、SameSite=Lax Cookie；数据库只存 SHA-256；空闲 8 小时过期，touch=False 只查不顺延。
- 桌面持久设备会话：默认 30 天（管理员可配 7–90 天），仅存设备令牌 SHA-256；与 WebView2 会话绑定到同一逻辑设备。
- 60 秒一次性票据（bind / resume）：单条 SQL DELETE ... RETURNING 原子化单次消费，过期自动拒绝。
- 账号停用、改密、强踢、退出时同步吊销两侧会话与设备凭据。
- 令牌、设备令牌、票据和 CSRF 令牌绝不写入日志。
"""
import hashlib
import ipaddress
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta

from fastapi import Depends, Request, Response
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session as DbSession

from app.admin.settings_store import get_setting
from app.db.base import utcnow
from app.db.models import DeviceSession, DeviceTicket, User
from app.db.models import Session as UserSession
from app.db.session import get_db
from app.security.errors import AppError

SESSION_COOKIE = "aireview_session"
IDLE_TIMEOUT = timedelta(hours=8)
ONLINE_WINDOW = timedelta(seconds=120)
DEVICE_TICKET_TTL = timedelta(seconds=60)
DESKTOP_SESSION_MIN_DAYS = 7
DESKTOP_SESSION_MAX_DAYS = 90
DESKTOP_SESSION_DEFAULT_DAYS = 30


@dataclass
class AuthContext:
    user: User
    session: UserSession


@dataclass
class DeviceAuthContext:
    user: User
    device_session: DeviceSession


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def desktop_session_ttl(db: DbSession) -> timedelta:
    """读取系统配置的桌面持久设备会话有效期（默认 30 天，限制在 7–90 天）。"""
    try:
        days = int(get_setting(db, "auth.desktop_session_days") or DESKTOP_SESSION_DEFAULT_DAYS)
    except (TypeError, ValueError, KeyError):
        days = DESKTOP_SESSION_DEFAULT_DAYS
    days = max(DESKTOP_SESSION_MIN_DAYS, min(DESKTOP_SESSION_MAX_DAYS, days))
    return timedelta(days=days)


def client_ip(request: Request) -> str | None:
    """客户端地址（open_questions Q-11）。

    app 容器不对外暴露端口，请求只能经 web 容器（Caddy）转发；Caddy 默认不信任客户端自带的
    X-Forwarded-For，会写入真实的对端地址，所以取该头最右边一项。不是合法 IP 时记为空。
    """
    forwarded = request.headers.get("x-forwarded-for")
    raw = forwarded.split(",")[-1].strip() if forwarded else (request.client.host if request.client else "")
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return None


def extract_bearer_token(request: Request) -> str | None:
    raw = request.headers.get("authorization", "").strip()
    if not raw.lower().startswith("bearer "):
        return None
    token = raw[7:].strip()
    return token or None


def new_session(
    db: DbSession,
    user_id: uuid.UUID,
    ip: str | None,
    user_agent: str | None = None,
    *,
    device_session_id: uuid.UUID | None = None,
) -> tuple[str, UserSession]:
    """创建会话，返回（令牌明文，会话行）。令牌明文只用于写 Cookie，不落库。

    本账号其他在线会话的 IP 都与这次不同时，给它们留新 IP 提醒（V31-U5F 7.2）。
    """
    token = secrets.token_urlsafe(32)
    now = utcnow()
    others = db.scalars(select(UserSession).where(UserSession.user_id == user_id, UserSession.expires_at > now)).all()
    if ip and others and all(str(o.ip) != ip for o in others if o.ip):
        for other in others:
            other.notice_ip, other.notice_at = ip, now
    row = UserSession(
        id=uuid.uuid4(),
        token_hash=hash_token(token),
        user_id=user_id,
        csrf_token=secrets.token_hex(32),
        created_at=now,
        last_seen_at=now,
        last_heartbeat_at=now,
        expires_at=now + IDLE_TIMEOUT,
        ip=ip,
        user_agent=(user_agent or "")[:300] or None,
        device_session_id=device_session_id,
    )
    db.add(row)
    return token, row


def new_device_session(
    db: DbSession,
    user_id: uuid.UUID,
    ip: str | None,
    *,
    device_name: str,
    client_version: str | None = None,
    user_agent: str | None = None,
    bind_session: UserSession | None = None,
) -> tuple[str, DeviceSession]:
    """创建桌面持久设备会话，仅保存令牌 SHA-256，可选关联现有 WebView2 会话。"""
    token = secrets.token_urlsafe(32)
    now = utcnow()
    row = DeviceSession(
        id=uuid.uuid4(),
        user_id=user_id,
        token_hash=hash_token(token),
        device_name=(device_name.strip() or "商衡桌面端")[:120],
        client_version=(client_version or "").strip()[:40] or None,
        ip=ip,
        user_agent=(user_agent or "")[:300] or None,
        created_at=now,
        last_seen_at=now,
        expires_at=now + desktop_session_ttl(db),
    )
    db.add(row)
    db.flush()
    if bind_session is not None:
        bind_session.device_session_id = row.id
    return token, row


def issue_device_ticket(
    db: DbSession,
    *,
    purpose: str,
    user_id: uuid.UUID,
    session_id: uuid.UUID | None = None,
    device_session_id: uuid.UUID | None = None,
) -> str:
    """签发 60 秒有效的一次性高熵票据（bind / resume），数据库只存 SHA-256。"""
    now = utcnow()
    # 顺带清理该用户已过期的历史票据
    db.execute(delete(DeviceTicket).where(DeviceTicket.user_id == user_id, DeviceTicket.expires_at <= now))
    raw = secrets.token_urlsafe(32)
    db.add(
        DeviceTicket(
            token_hash=hash_token(raw),
            purpose=purpose,
            user_id=user_id,
            session_id=session_id,
            device_session_id=device_session_id,
            created_at=now,
            expires_at=now + DEVICE_TICKET_TTL,
        )
    )
    return raw


def consume_device_ticket(db: DbSession, raw_ticket: str, *, purpose: str) -> DeviceTicket | None:
    """原子化单次消费 60 秒票据；不存在、用途不符或已过期时返回 None。"""
    if not raw_ticket:
        return None
    now = utcnow()
    row = db.execute(
        delete(DeviceTicket)
        .where(
            DeviceTicket.token_hash == hash_token(raw_ticket),
            DeviceTicket.purpose == purpose,
            DeviceTicket.expires_at > now,
        )
        .returning(DeviceTicket)
    ).scalar_one_or_none()
    return row


def delete_session(db: DbSession, token: str) -> None:
    db.execute(delete(UserSession).where(UserSession.token_hash == hash_token(token)))


def delete_device_session(db: DbSession, device_session_id: uuid.UUID) -> None:
    """删除设备会话；关联的 WebView2 会话与未消费票据由外键 ON DELETE CASCADE 同步删除。"""
    db.execute(delete(DeviceSession).where(DeviceSession.id == device_session_id))


def delete_user_sessions(
    db: DbSession,
    user_id: uuid.UUID,
    *,
    keep_token_hash: str | None = None,
    keep_device_session_id: uuid.UUID | None = None,
) -> None:
    """删除某用户的全部普通会话与桌面设备会话（停用账号、改密、重置密码、强制下线时调用）。

    keep_token_hash 指定要保留的当前 Web 会话；keep_device_session_id 指定要保留的当前桌面设备会话。
    若保留当前 Web 会话但不保留其原设备会话（例如改密），先解绑其 device_session_id 避免被外键级联误删。
    """
    if keep_token_hash is not None and keep_device_session_id is None:
        db.execute(
            update(UserSession)
            .where(UserSession.user_id == user_id, UserSession.token_hash == keep_token_hash)
            .values(device_session_id=None)
        )
    stmt = delete(UserSession).where(UserSession.user_id == user_id)
    if keep_token_hash is not None:
        stmt = stmt.where(UserSession.token_hash != keep_token_hash)
    db.execute(stmt)

    dev_stmt = delete(DeviceSession).where(DeviceSession.user_id == user_id)
    if keep_device_session_id is not None:
        dev_stmt = dev_stmt.where(DeviceSession.id != keep_device_session_id)
    db.execute(dev_stmt)

    # 全量吊销时同步清理尚未消费的 60 秒绑定/恢复票据，防止残留票据在恢复或冻结后被消费
    if keep_token_hash is None and keep_device_session_id is None:
        db.execute(delete(DeviceTicket).where(DeviceTicket.user_id == user_id))


def load_session(db: DbSession, token: str | None, *, touch: bool = True) -> AuthContext | None:
    """按令牌取有效会话并顺延过期时间；过期、账号不存在或已停用时删除会话并返回 None。

    touch=False 只查不顺延（页面定时查询登录提醒用，不让开着的页面永不过期）。
    """
    if not token:
        return None
    row = db.get(UserSession, hash_token(token))
    if row is None:
        return None
    now = utcnow()
    if row.expires_at <= now:
        db.delete(row)
        db.commit()
        return None
    user = db.get(User, row.user_id)
    if user is None or user.status != "active":
        delete_user_sessions(db, row.user_id)
        db.commit()
        return None
    if touch:
        row.last_seen_at = now
        row.expires_at = now + IDLE_TIMEOUT
        db.commit()
    return AuthContext(user=user, session=row)


def load_device_session(
    db: DbSession,
    token: str | None,
    *,
    touch: bool = True,
    ip: str | None = None,
) -> DeviceAuthContext | None:
    """按设备令牌取有效持久设备会话；过期或账号停用时同步清理并返回 None。"""
    if not token:
        return None
    row = db.scalar(select(DeviceSession).where(DeviceSession.token_hash == hash_token(token)))
    if row is None:
        return None
    now = utcnow()
    if row.expires_at <= now:
        db.delete(row)
        db.commit()
        return None
    user = db.get(User, row.user_id)
    if user is None or user.status != "active":
        delete_user_sessions(db, row.user_id)
        db.commit()
        return None
    if touch:
        row.last_seen_at = now
        row.expires_at = now + desktop_session_ttl(db)
        if ip:
            row.ip = ip
        db.commit()
    return DeviceAuthContext(user=user, device_session=row)


def resolve_auth(request: Request, db: DbSession, *, touch: bool = True) -> AuthContext:
    """取当前请求的登录信息，同一请求内只查一次。未登录时返回 401。

    touch=False 只查不顺延（用于 /auth/heartbeat 的 CSRF 校验等不延长空闲过期的场景）。
    """
    cached = getattr(request.state, "auth", None)
    if cached is not None:
        return cached
    ctx = load_session(db, request.cookies.get(SESSION_COOKIE), touch=touch)
    if ctx is None:
        raise AppError(401, "UNAUTHORIZED", "请先登录")
    request.state.auth = ctx
    return ctx


def resolve_device_auth(request: Request, db: DbSession) -> DeviceAuthContext:
    """校验 Rust 桌面端 Bearer 设备令牌，无效或已吊销时返回 401。"""
    token = extract_bearer_token(request)
    ctx = load_device_session(db, token, touch=True, ip=client_ip(request))
    if ctx is None:
        raise AppError(401, "DEVICE_UNAUTHORIZED", "设备会话已失效，请重新登录")
    return ctx


def auth_context(request: Request, db: DbSession = Depends(get_db)) -> AuthContext:
    """已登录即可，不检查是否需要改密。只用于 /auth/me、/auth/password、/auth/logout。"""
    return resolve_auth(request, db)


def device_auth_context(request: Request, db: DbSession = Depends(get_db)) -> DeviceAuthContext:
    """桌面端设备令牌依赖（仅限受控设备会话接口，不可替代管理员交互式二次确认）。"""
    return resolve_device_auth(request, db)


def require_auth(ctx: AuthContext = Depends(auth_context)) -> AuthContext:
    """已登录，且不处于“首次登录须改密”状态。其余所有需要登录的接口都用这个依赖。"""
    if ctx.user.must_change_password:
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改密码")
    return ctx


def set_session_cookie(response: Response, token: str) -> None:
    # 不设 Max-Age：浏览器关闭即失效；服务端另有 8 小时空闲过期
    response.set_cookie(SESSION_COOKIE, token, httponly=True, secure=True, samesite="lax", path="/")


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
