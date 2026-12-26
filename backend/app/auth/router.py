"""认证接口：/api/v1/auth/*（SPEC 19.2）；登录设备、新 IP 提醒与桌面持久设备会话（V31-U5F 7.2、V39-A-01）。"""
import os
import re
import uuid

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session as DbSession

from app.admin.alerts import admin_alerts
from app.admin.organization import for_user
from app.audit import service as audit
from app.auth import release_notes
from app.auth.schemas import (
    ClientVersionOut,
    DeviceBindCodeOut,
    DeviceBindIn,
    DeviceBindOut,
    DeviceOut,
    DevicePingOut,
    DeviceResumeIn,
    DeviceResumeTicketOut,
    HeartbeatOut,
    LoginIn,
    LoginOut,
    MeOut,
    NoticeOut,
    PasswordChangeIn,
    RecoveryCodesGenerateIn,
    RecoveryCodesGenerateOut,
    RecoveryCodeStatusOut,
    UserOut,
)
from app.auth.service import (
    authenticate,
    change_password,
    complete_account_recovery,
    generate_recovery_codes,
    recovery_code_status,
)
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import DeviceSession, ReleaseNoteReceipt, User
from app.db.models import Session as UserSession
from app.db.session import get_db
from app.security.errors import AppError, NotFoundError
from app.security.permissions import user_permissions
from app.security.sessions import (
    SESSION_COOKIE,
    AuthContext,
    DeviceAuthContext,
    auth_context,
    clear_session_cookie,
    client_ip,
    consume_device_ticket,
    delete_device_session,
    delete_session,
    delete_user_sessions,
    device_auth_context,
    issue_device_ticket,
    load_session,
    new_device_session,
    new_session,
    require_auth,
    set_session_cookie,
)

router = APIRouter(prefix="/auth")
client_router = APIRouter(prefix="/client")

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-[A-Za-z0-9.-]+)?$")
_DEFAULT_MIN_CLIENT_VERSION = "3.9.0"


def _resolve_min_client_version(server_version: str) -> str:
    """按 V39Q-15 主次版本对齐策略计算最低兼容桌面客户端版本（允许通过 MIN_CLIENT_VERSION 显式覆写）。"""
    override = os.environ.get("MIN_CLIENT_VERSION", "").strip()
    if override and _SEMVER_RE.match(override):
        return override
    m = _SEMVER_RE.match((server_version or "").strip())
    if m:
        return f"{m.group(1)}.{m.group(2)}.0"
    return _DEFAULT_MIN_CLIENT_VERSION


@client_router.get("/version", response_model=ClientVersionOut)
def client_version() -> ClientVersionOut:
    """正式桌面客户端兼容版本信息（独立于发票管家 /api/v1/invoice/windows-client）。"""
    server_version = (get_settings().app_version or "dev").strip() or "dev"
    return ClientVersionOut(
        server_version=server_version,
        min_client_version=_resolve_min_client_version(server_version),
    )


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, request: Request, response: Response, db: DbSession = Depends(get_db)) -> LoginOut:
    ip = client_ip(request)
    is_recovery = body.recovery_code is not None or body.new_password is not None
    if is_recovery:
        if body.password is not None or not body.recovery_code or not body.new_password:
            raise AppError(422, "INVALID_RECOVERY_INPUT", "账号恢复须提供用户名、本人离线恢复码和新密码")
        user = complete_account_recovery(db, body.username.strip(), body.recovery_code, body.new_password, ip)
    else:
        if not body.password:
            raise AppError(422, "PASSWORD_REQUIRED", "请输入密码")
        user = authenticate(db, body.username, body.password, ip)
    # 丢弃浏览器带来的旧会话，登录后总是换发新令牌
    old_token = request.cookies.get(SESSION_COOKIE)
    if old_token:
        delete_session(db, old_token)
    user.last_login_ip = ip
    token, row = new_session(db, user.id, ip, request.headers.get("user-agent"))
    audit.record(db, "login", user_id=user.id, detail={"via": "recovery"} if is_recovery else None, ip=ip)
    db.commit()
    set_session_cookie(response, token)
    return LoginOut(user=UserOut.of(db, user), csrf_token=row.csrf_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(ctx: AuthContext = Depends(auth_context), db: DbSession = Depends(get_db)) -> Response:
    if ctx.session.device_session_id is not None:
        # 桌面端退出：同步吊销设备凭据与关联 WebView2 会话
        delete_device_session(db, ctx.session.device_session_id)
    else:
        db.delete(ctx.session)
    db.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_session_cookie(response)
    return response


@router.get("/me", response_model=MeOut)
def me(ctx: AuthContext = Depends(auth_context), db: DbSession = Depends(get_db)) -> MeOut:
    # 提醒按权限点给，且须已改密（须改密时先去改密，不查询系统状态）
    perms = user_permissions(db, ctx.user.id)
    alerts = admin_alerts(db, perms) if not ctx.user.must_change_password else []
    return MeOut(user=UserOut.of(db, ctx.user), csrf_token=ctx.session.csrf_token,
                 organization=None if ctx.user.must_change_password else for_user(db, ctx.user),
                 alerts=alerts, version=get_settings().app_version)


@router.get("/release-notes", response_model=release_notes.ReleaseNotesOut)
def list_release_notes(response: Response, ctx: AuthContext = Depends(require_auth),
                       db: DbSession = Depends(get_db)) -> release_notes.ReleaseNotesOut:
    response.headers["Cache-Control"] = "private, no-store"
    version = get_settings().app_version
    pending = (version if release_notes.announced(version)
               and db.get(ReleaseNoteReceipt, (ctx.user.id, version)) is None else None)
    return release_notes.ReleaseNotesOut(user_id=ctx.user.id, server_version=version,
                                        items=release_notes.history(version), pending_version=pending)


@router.post("/release-notes/{version}/ack", status_code=status.HTTP_204_NO_CONTENT)
def acknowledge_release(version: str, ctx: AuthContext = Depends(require_auth),
                        db: DbSession = Depends(get_db)) -> Response:
    if version != get_settings().app_version or not release_notes.announced(version):
        raise NotFoundError()
    db.execute(insert(ReleaseNoteReceipt).values(user_id=ctx.user.id, version=version).on_conflict_do_nothing())
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
def password(
    body: PasswordChangeIn,
    request: Request,
    ctx: AuthContext = Depends(auth_context),
    db: DbSession = Depends(get_db),
) -> Response:
    # 改密成功后其他设备及旧桌面设备凭据全部退出（auth.service.change_password）
    change_password(db, ctx, body.old_password, body.new_password, client_ip(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/recovery-codes/status", response_model=RecoveryCodeStatusOut)
def get_recovery_code_status(
    response: Response,
    ctx: AuthContext = Depends(require_auth),
    db: DbSession = Depends(get_db),
) -> RecoveryCodeStatusOut:
    """查询本人离线应急恢复码的配置与剩余数量（不含明文）。"""
    response.headers["Cache-Control"] = "private, no-store"
    remaining, created_at = recovery_code_status(db, ctx.user.id)
    return RecoveryCodeStatusOut(configured=remaining > 0, remaining=remaining, created_at=created_at)


@router.post("/recovery-codes/regenerate", response_model=RecoveryCodesGenerateOut)
def regenerate_recovery_codes(
    body: RecoveryCodesGenerateIn,
    request: Request,
    response: Response,
    ctx: AuthContext = Depends(require_auth),
    db: DbSession = Depends(get_db),
) -> RecoveryCodesGenerateOut:
    """本人验证当前密码后签发 6 组一次性离线应急恢复码，仅本次返回明文。"""
    response.headers["Cache-Control"] = "private, no-store"
    codes, created_at = generate_recovery_codes(db, ctx, body.current_password, client_ip(request))
    return RecoveryCodesGenerateOut(codes=codes, created_at=created_at)


# ---- 桌面持久设备会话与一次性恢复票据（V39-A-01） ----


@router.post("/device/bind-code", response_model=DeviceBindCodeOut)
def create_device_bind_code(
    ctx: AuthContext = Depends(auth_context),
    db: DbSession = Depends(get_db),
) -> DeviceBindCodeOut:
    """已登录 WebView2 申请 60 秒一次性绑定码，交由 Rust 后台换取设备令牌（令牌绝不经过 JS）。"""
    if ctx.user.must_change_password:
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改密码")
    code = issue_device_ticket(db, purpose="bind", user_id=ctx.user.id, session_id=ctx.session.id)
    db.commit()
    return DeviceBindCodeOut(bind_code=code, expires_in=60)


@router.post("/device/bind", response_model=DeviceBindOut)
def bind_device(
    body: DeviceBindIn,
    request: Request,
    db: DbSession = Depends(get_db),
) -> DeviceBindOut:
    """Rust 后台凭 60 秒一次性 bind_code 换取持久设备令牌，与原 WebView2 会话绑定为同一逻辑设备。"""
    ticket = consume_device_ticket(db, body.bind_code, purpose="bind")
    if ticket is None or ticket.session_id is None:
        db.commit()
        raise AppError(401, "INVALID_BIND_CODE", "设备绑定码无效或已过期")
    user = db.get(User, ticket.user_id)
    if user is None or user.status != "active":
        delete_user_sessions(db, ticket.user_id)
        db.commit()
        raise AppError(401, "DEVICE_UNAUTHORIZED", "账号已停用或不存在")
    if user.must_change_password:
        db.commit()
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改密码")
    now = utcnow()
    web_session = db.scalar(
        select(UserSession).where(
            UserSession.id == ticket.session_id,
            UserSession.user_id == user.id,
            UserSession.expires_at > now,
        )
    )
    if web_session is None:
        db.commit()
        raise AppError(401, "UNAUTHORIZED", "登录会话已失效，请重新登录")
    old_device_id = web_session.device_session_id
    if old_device_id is not None:
        web_session.device_session_id = None
        db.flush()
        delete_device_session(db, old_device_id)
    ip = client_ip(request)
    device_token, ds = new_device_session(
        db,
        user.id,
        ip,
        device_name=body.device_name,
        client_version=body.client_version,
        user_agent=request.headers.get("user-agent"),
        bind_session=web_session,
    )
    audit.record(
        db,
        "device_session_bind",
        user_id=user.id,
        target_type="device_session",
        target_id=str(ds.id),
        detail={"device_name": ds.device_name, "client_version": ds.client_version},
        ip=ip,
    )
    db.commit()
    return DeviceBindOut(
        device_session_id=ds.id,
        device_token=device_token,
        expires_at=ds.expires_at,
        user=UserOut.of(db, user),
    )


@router.post("/device/resume-ticket", response_model=DeviceResumeTicketOut)
def create_device_resume_ticket(
    dctx: DeviceAuthContext = Depends(device_auth_context),
    db: DbSession = Depends(get_db),
) -> DeviceResumeTicketOut:
    """Rust 后台凭设备令牌换取 60 秒单次有效 resume-ticket，供 WebView2 同源 POST 恢复 Cookie。"""
    ticket = issue_device_ticket(
        db,
        purpose="resume",
        user_id=dctx.user.id,
        device_session_id=dctx.device_session.id,
    )
    db.commit()
    return DeviceResumeTicketOut(
        ticket=ticket,
        expires_in=60,
        device_session_id=dctx.device_session.id,
        expires_at=dctx.device_session.expires_at,
    )


@router.post("/device/resume", response_model=LoginOut)
def resume_device_session(
    body: DeviceResumeIn,
    request: Request,
    response: Response,
    db: DbSession = Depends(get_db),
) -> LoginOut:
    """WebView2 通过同源 HTTPS POST 请求体消费一次性 resume-ticket，恢复同一设备会话的 HttpOnly Cookie。"""
    ticket = consume_device_ticket(db, body.ticket, purpose="resume")
    if ticket is None or ticket.device_session_id is None:
        db.commit()
        raise AppError(401, "INVALID_RESUME_TICKET", "会话恢复票据无效或已过期")
    now = utcnow()
    ds = db.scalar(
        select(DeviceSession).where(
            DeviceSession.id == ticket.device_session_id,
            DeviceSession.user_id == ticket.user_id,
            DeviceSession.expires_at > now,
        )
    )
    user = db.get(User, ticket.user_id)
    if ds is None or user is None or user.status != "active":
        if user is None or user.status != "active":
            delete_user_sessions(db, ticket.user_id)
        db.commit()
        raise AppError(401, "DEVICE_UNAUTHORIZED", "设备会话已失效，请重新登录")
    old_token = request.cookies.get(SESSION_COOKIE)
    if old_token:
        delete_session(db, old_token)
    ip = client_ip(request)
    token, row = new_session(
        db,
        user.id,
        ip,
        request.headers.get("user-agent"),
        device_session_id=ds.id,
    )
    ds.last_seen_at = now
    if ip:
        ds.ip = ip
    db.commit()
    set_session_cookie(response, token)
    return LoginOut(user=UserOut.of(db, user), csrf_token=row.csrf_token)


@router.post("/device/ping", response_model=DevicePingOut)
def device_ping(
    dctx: DeviceAuthContext = Depends(device_auth_context),
    db: DbSession = Depends(get_db),
) -> DevicePingOut:
    """Rust 后台探活、续期设备会话并按当前权限实时校验账号状态。"""
    return DevicePingOut(
        device_session_id=dctx.device_session.id,
        expires_at=dctx.device_session.expires_at,
        user=UserOut.of(db, dctx.user),
    )


@router.post("/device/logout", status_code=status.HTTP_204_NO_CONTENT)
def device_logout(
    request: Request,
    dctx: DeviceAuthContext = Depends(device_auth_context),
    db: DbSession = Depends(get_db),
) -> Response:
    """Rust 侧退出登录：同步吊销设备凭据与关联的 WebView2 会话。"""
    delete_device_session(db, dctx.device_session.id)
    audit.record(
        db,
        "session_end",
        user_id=dctx.user.id,
        target_type="device_session",
        target_id=str(dctx.device_session.id),
        detail={"scope": "desktop_logout"},
        ip=client_ip(request),
    )
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---- 登录设备（设置 → 个人） ----

def browser_label(ua: str | None) -> str:
    """把 User-Agent 归纳成“Edge 130 · Windows”这样的说法；认不出时写“未知浏览器”。"""
    ua = ua or ""
    name = None
    for pattern, label in ((r"Edg/(\d+)", "Edge"), (r"OPR/(\d+)", "Opera"), (r"Firefox/(\d+)", "Firefox"),
                           (r"Chrome/(\d+)", "Chrome"), (r"Version/(\d+).*Safari", "Safari")):
        hit = re.search(pattern, ua)
        if hit:
            name = f"{label} {hit.group(1)}"
            break
    system = next((label for key, label in (("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iOS"),
                                             ("iPad", "iOS"), ("Mac OS", "macOS"), ("Linux", "Linux")) if key in ua), None)
    return " · ".join(x for x in (name or "未知浏览器", system) if x)


@router.get("/sessions", response_model=list[DeviceOut])
def my_sessions(ctx: AuthContext = Depends(auth_context), db: DbSession = Depends(get_db)) -> list[DeviceOut]:
    now = utcnow()
    web_rows = db.scalars(
        select(UserSession)
        .where(UserSession.user_id == ctx.user.id, UserSession.expires_at > now)
        .order_by(UserSession.last_seen_at.desc())
    ).all()
    dev_rows = db.scalars(
        select(DeviceSession)
        .where(DeviceSession.user_id == ctx.user.id, DeviceSession.expires_at > now)
        .order_by(DeviceSession.last_seen_at.desc())
    ).all()

    linked_last_seen: dict[uuid.UUID, object] = {}
    items: list[DeviceOut] = []
    for r in web_rows:
        if r.device_session_id is not None:
            prev = linked_last_seen.get(r.device_session_id)
            if prev is None or r.last_seen_at > prev:
                linked_last_seen[r.device_session_id] = r.last_seen_at
            continue
        items.append(
            DeviceOut(
                id=r.id,
                ip=str(r.ip) if r.ip else None,
                browser=browser_label(r.user_agent),
                created_at=r.created_at,
                last_seen_at=r.last_seen_at,
                current=r.token_hash == ctx.session.token_hash,
                client_type="web",
                expires_at=r.expires_at,
            )
        )

    for ds in dev_rows:
        linked_at = linked_last_seen.get(ds.id)
        last_seen = linked_at if (linked_at is not None and linked_at > ds.last_seen_at) else ds.last_seen_at
        label = f"商衡桌面端 · {ds.device_name}"
        if ds.client_version:
            label = f"{label} (v{ds.client_version})"
        items.append(
            DeviceOut(
                id=ds.id,
                ip=str(ds.ip) if ds.ip else None,
                browser=label,
                created_at=ds.created_at,
                last_seen_at=last_seen,
                current=ctx.session.device_session_id == ds.id,
                client_type="desktop",
                device_name=ds.device_name,
                client_version=ds.client_version,
                expires_at=ds.expires_at,
            )
        )

    items.sort(key=lambda item: item.last_seen_at, reverse=True)
    return items


@router.delete("/sessions/{sid}", status_code=status.HTTP_204_NO_CONTENT)
def end_session(sid: str, request: Request, ctx: AuthContext = Depends(auth_context),
                db: DbSession = Depends(get_db)) -> Response:
    """退出此设备；不是本人的会话一律 404。退出桌面端时同步吊销两侧会话与设备凭据。"""
    try:
        key = uuid.UUID(sid)
    except ValueError:
        raise NotFoundError("SESSION_NOT_FOUND", "登录设备不存在") from None

    current = False
    row = db.scalar(select(UserSession).where(UserSession.id == key, UserSession.user_id == ctx.user.id))
    if row is not None:
        current = row.token_hash == ctx.session.token_hash or (
            row.device_session_id is not None and row.device_session_id == ctx.session.device_session_id
        )
        if row.device_session_id is not None:
            delete_device_session(db, row.device_session_id)
        else:
            db.delete(row)
    else:
        ds = db.scalar(select(DeviceSession).where(DeviceSession.id == key, DeviceSession.user_id == ctx.user.id))
        if ds is None:
            raise NotFoundError("SESSION_NOT_FOUND", "登录设备不存在")
        current = ctx.session.device_session_id == ds.id
        delete_device_session(db, ds.id)

    audit.record(db, "session_end", user_id=ctx.user.id, target_type="user", target_id=str(ctx.user.id),
                 detail={"scope": "one"}, ip=client_ip(request))
    db.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    if current:
        clear_session_cookie(response)
    return response


@router.post("/sessions/logout-others", status_code=status.HTTP_204_NO_CONTENT)
def end_other_sessions(request: Request, ctx: AuthContext = Depends(auth_context),
                       db: DbSession = Depends(get_db)) -> Response:
    delete_user_sessions(
        db,
        ctx.user.id,
        keep_token_hash=ctx.session.token_hash,
        keep_device_session_id=ctx.session.device_session_id,
    )
    ctx.session.notice_ip = ctx.session.notice_at = None
    audit.record(db, "session_end", user_id=ctx.user.id, target_type="user", target_id=str(ctx.user.id),
                 detail={"scope": "others"}, ip=client_ip(request))
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/heartbeat", response_model=HeartbeatOut, response_model_exclude_none=True)
def heartbeat(request: Request, db: DbSession = Depends(get_db)) -> HeartbeatOut:
    """页面可见时的在线心跳；严格只更新 last_heartbeat_at，绝不顺延 last_seen_at 或 expires_at。"""
    ctx = load_session(db, request.cookies.get(SESSION_COOKIE), touch=False)
    if ctx is None:
        raise AppError(401, "UNAUTHORIZED", "请先登录")
    db.execute(
        update(UserSession)
        .where(UserSession.token_hash == ctx.session.token_hash)
        .values(last_heartbeat_at=utcnow())
    )
    db.commit()
    from app.feedback.router import has_unread_feedback_reply, open_feedback_count

    unread = has_unread_feedback_reply(db, ctx.user.id)
    perms = user_permissions(db, ctx.user.id)
    pending_count = open_feedback_count(db) if "sys.ops" in perms else None
    return HeartbeatOut(
        ok=True,
        has_unread_feedback_reply=unread,
        open_feedback_count=pending_count,
    )


@router.get("/notice", response_model=NoticeOut)
def notice(request: Request, db: DbSession = Depends(get_db)) -> NoticeOut:
    """页面每分钟查一次的新 IP 提醒；只查不顺延会话。"""
    ctx = load_session(db, request.cookies.get(SESSION_COOKIE), touch=False)
    if ctx is None:
        raise AppError(401, "UNAUTHORIZED", "请先登录")
    s = ctx.session
    return NoticeOut(ip=str(s.notice_ip) if s.notice_ip else None, at=s.notice_at)


@router.post("/notice/dismiss", status_code=status.HTTP_204_NO_CONTENT)
def dismiss_notice(ctx: AuthContext = Depends(auth_context), db: DbSession = Depends(get_db)) -> Response:
    ctx.session.notice_ip = ctx.session.notice_at = None
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
