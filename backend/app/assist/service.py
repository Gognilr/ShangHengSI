"""局域网远程协助核心服务（SI-02A）。

复用商衡登录设备（DeviceSession / Session）、内置角色与权限点（sys_admin ∩ sys.accounts）及审计服务（AuditLog）。
不实现远控协议、不接收媒体流、不访问外网、不延长登录会话有效期。
"""
import ipaddress
import secrets
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Optional

from fastapi import Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session as DbSession

from app.audit import service as audit
from app.db.base import utcnow
from app.db.models import AssistPresence, AssistSession, DeviceSession, Role, User, UserRole
from app.security import permissions as P
from app.security.errors import AppError, NotFoundError
from app.security.sessions import (
    AuthContext,
    DeviceAuthContext,
    client_ip,
    extract_bearer_token,
    hash_token,
    load_device_session,
    resolve_auth,
)
from app.assist import authorization, handoff
from app.assist.notify import notifier
from app.assist.schemas import (
    ActiveSessionBriefOut,
    AssistAuditPageOut,
    AssistDeviceListOut,
    AssistDeviceOut,
    AssistSessionOut,
    CreateSessionIn,
    DeviceConfirmIn,
    DeviceConfirmOut,
    EndedEventOut,
    PendingInviteOut,
    PresenceIn,
    PresenceOut,
    SessionDecisionIn,
    SessionEndIn,
    SessionHeartbeatIn,
    SessionHeartbeatOut,
)

# 统一时限常量（与任务书与 DESIGN.md 对齐）
PRESENCE_POLL_INTERVAL_SECONDS = 20
PRESENCE_TTL = timedelta(seconds=60)
INVITE_TTL = timedelta(seconds=60)
CONNECT_TTL = timedelta(seconds=20)
HEARTBEAT_INTERVAL_SECONDS = 5
HEARTBEAT_GRACE = timedelta(seconds=15)
IDLE_REMIND_SECONDS = 300
IDLE_CONFIRM_SECONDS = 30
IDLE_LIMIT = timedelta(seconds=IDLE_REMIND_SECONDS + IDLE_CONFIRM_SECONDS)
CONFIRM_TOKEN_TTL = timedelta(seconds=30)
RECENT_ENDED_WINDOW = timedelta(seconds=60)

OPEN_STATUSES = ("pending", "accepted", "active")

# 可控时钟：默认使用 UTC 当前时间，测试可替换以验证所有超时路径
_clock: Callable[[], datetime] = utcnow


def get_now() -> datetime:
    return _clock()


def _ip_str(value: object) -> Optional[str]:
    return str(value) if value is not None else None


def is_assist_admin(db: DbSession, user: User | None) -> bool:
    """严格交集校验：账号启用、无需改密、持有内置 sys_admin 角色 AND 持有 sys.accounts 权限点。"""
    if user is None or user.status != "active" or user.must_change_password:
        return False
    has_sys_admin_role = (
        db.scalar(
            select(Role.id)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user.id, Role.builtin == P.ROLE_SYS)
            .limit(1)
        )
        is not None
    )
    if not has_sys_admin_role:
        return False
    return "sys.accounts" in P.user_permissions(db, user.id)


def ensure_assist_admin(db: DbSession, user: User) -> None:
    if not is_assist_admin(db, user):
        raise AppError(403, "ASSIST_FORBIDDEN", "仅具备账号与角色权限的系统管理员可使用远程协助")


def resolve_assist_device_auth(request: Request, db: DbSession) -> DeviceAuthContext:
    """校验桌面端 Bearer 设备令牌（touch=False，绝不顺延登录会话有效期）。"""
    token = extract_bearer_token(request)
    ctx = load_device_session(db, token, touch=False)
    now = get_now()
    if ctx is None or ctx.device_session.expires_at <= now:
        raise AppError(401, "DEVICE_UNAUTHORIZED", "设备会话已失效，请重新登录")
    if ctx.user.must_change_password:
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改密码")
    return ctx


def _audit_detail(sess: AssistSession, extra: Optional[dict] = None) -> dict:
    detail = {
        "admin_user_id": str(sess.admin_user_id),
        "target_user_id": str(sess.target_user_id),
        "admin_device_name": sess.admin_device_name,
        "target_device_name": sess.target_device_name,
        "admin_ip": _ip_str(sess.admin_ip),
        "target_ip": _ip_str(sess.target_ip),
        "requested_mode": sess.requested_mode,
        "granted_mode": sess.granted_mode,
        "reason_category": sess.reason_category,
        "screen_id": sess.screen_id,
        "extras": (sess.granted_scope or {}).get("extras", []),
        "status": sess.status,
        "end_reason": sess.end_reason,
    }
    if extra:
        detail.update(extra)
    return detail


def _finalize_session(
    db: DbSession,
    sess: AssistSession,
    *,
    reason: str,
    now: datetime,
    actor_user_id: Optional[uuid.UUID] = None,
    ip: Optional[str] = None,
    action: str = "assist_end",
) -> bool:
    """幂等结束会话并写一条审计；若已结束则不做任何写入并返回 False。"""
    if sess.status == "ended":
        return False
    handoff.discard(sess.id)
    sess.status = "ended"
    sess.end_reason = reason
    sess.ended_by = actor_user_id
    sess.ended_at = now
    audit.record(
        db,
        action,
        user_id=actor_user_id or sess.admin_user_id,
        target_type="assist_session",
        target_id=str(sess.id),
        detail=_audit_detail(sess),
        ip=ip,
    )
    return True


def _check_and_settle_session(db: DbSession, sess: AssistSession, now: datetime) -> list[uuid.UUID]:
    """惰性核验未结束会话的时限、账号角色与设备有效性；若触发终止则返回需唤醒的设备 ID 列表。"""
    if sess.status == "ended":
        return []

    notify_ids: list[uuid.UUID] = []

    def _end(reason: str) -> list[uuid.UUID]:
        if _finalize_session(db, sess, reason=reason, now=now):
            if sess.admin_device_session_id:
                notify_ids.append(sess.admin_device_session_id)
            if sess.target_device_session_id:
                notify_ids.append(sess.target_device_session_id)
        return notify_ids

    # 1. 时限检查
    if sess.status == "pending" and now >= sess.invite_expires_at:
        return _end("invite_expired")
    if sess.status == "accepted":
        if sess.connect_expires_at is not None and now >= sess.connect_expires_at:
            return _end("connect_timeout")
    if sess.status == "active":
        if sess.last_activity_at and now - sess.last_activity_at >= IDLE_LIMIT:
            return _end("idle_timeout")
        # 任一端超过 15 秒未续期即视为失联断开
        admin_hb = sess.admin_heartbeat_at or sess.connected_at
        target_hb = sess.target_heartbeat_at or sess.connected_at
        if (admin_hb is not None and now - admin_hb >= HEARTBEAT_GRACE) or (
            target_hb is not None and now - target_hb >= HEARTBEAT_GRACE
        ):
            return _end("heartbeat_timeout")

    # 2. 管理员角色与权限交集复核
    admin_user = db.get(User, sess.admin_user_id)
    if not is_assist_admin(db, admin_user):
        return _end("permission_revoked")

    # 3. 目标用户有效性复核
    target_user = db.get(User, sess.target_user_id)
    if target_user is None or target_user.status != "active" or target_user.must_change_password:
        return _end("session_invalidated")

    # 4. 双方设备会话存在且未过期
    if sess.admin_device_session_id is None or sess.target_device_session_id is None:
        return _end("session_invalidated")
    admin_dev = db.get(DeviceSession, sess.admin_device_session_id)
    target_dev = db.get(DeviceSession, sess.target_device_session_id)
    if (
        admin_dev is None
        or admin_dev.user_id != sess.admin_user_id
        or admin_dev.expires_at <= now
        or target_dev is None
        or target_dev.user_id != sess.target_user_id
        or target_dev.expires_at <= now
    ):
        return _end("session_invalidated")

    # 5. 双方在线登记的实例与锁屏复核
    admin_pres = db.get(AssistPresence, sess.admin_device_session_id)
    target_pres = db.get(AssistPresence, sess.target_device_session_id)
    if not sess.requested_scope:
        return _end("session_invalidated")
    for pres, instance in ((admin_pres, sess.admin_instance_id), (target_pres, sess.target_instance_id)):
        if not pres or pres.instance_id != instance or not authorization.compatible(pres):
            return _end("device_changed")
        if pres.screen_locked:
            return _end("screen_locked")
        if sess.status == "pending" and pres.expires_at <= now:
            return _end("session_invalidated")
    allowed = authorization.common(admin_pres, target_pres)
    scope = sess.granted_scope or sess.requested_scope
    if ((sess.granted_mode or sess.requested_mode) not in allowed["modes"]
            or scope["topology_version"] != allowed["topology_version"]
            or not set(scope["extras"]) <= set(allowed["extras"])
            or any(d not in allowed["displays"] for d in scope["displays"])):
        return _end("device_changed")
    return []


def settle_open_sessions(
    db: DbSession,
    now: datetime,
    *,
    device_session_id: Optional[uuid.UUID] = None,
) -> list[uuid.UUID]:
    """批量惰性结算所有未结束（或指定设备相关）的会话。"""
    stmt = select(AssistSession).where(AssistSession.status.in_(OPEN_STATUSES))
    if device_session_id is not None:
        stmt = stmt.where(
            or_(
                AssistSession.admin_device_session_id == device_session_id,
                AssistSession.target_device_session_id == device_session_id,
            )
        )
    notify_ids: list[uuid.UUID] = []
    for sess in db.scalars(stmt.order_by(AssistSession.id).with_for_update()).all():
        notify_ids.extend(_check_and_settle_session(db, sess, now))
    return notify_ids


def _open_sessions_for_user_or_device(
    db: DbSession,
    *,
    user_id: uuid.UUID,
    device_session_id: uuid.UUID,
) -> list[AssistSession]:
    return list(
        db.scalars(
            select(AssistSession).where(
                AssistSession.status.in_(OPEN_STATUSES),
                or_(
                    AssistSession.admin_user_id == user_id,
                    AssistSession.target_user_id == user_id,
                    AssistSession.admin_device_session_id == device_session_id,
                    AssistSession.target_device_session_id == device_session_id,
                ),
            )
        ).all()
    )


def _session_to_out(
    db: DbSession,
    sess: AssistSession,
    *,
    users_map: Optional[dict[uuid.UUID, User]] = None,
    already_ended: bool = False,
    audit_only: bool = False,
) -> AssistSessionOut:
    if users_map is None:
        ids = {sess.admin_user_id, sess.target_user_id}
        users_map = {u.id: u for u in db.scalars(select(User).where(User.id.in_(ids))).all()}
    admin_u = users_map.get(sess.admin_user_id)
    target_u = users_map.get(sess.target_user_id)
    return AssistSessionOut(
        id=sess.id,
        server_time=get_now(),
        requested_scope=sess.requested_scope,
        granted_scope=sess.granted_scope,
        admin_user_id=sess.admin_user_id,
        admin_username=admin_u.username if admin_u else None,
        admin_display_name=admin_u.display_name if admin_u else None,
        admin_device_session_id=sess.admin_device_session_id,
        admin_device_name=sess.admin_device_name,
        admin_ip=_ip_str(sess.admin_ip),
        target_user_id=sess.target_user_id,
        target_username=target_u.username if target_u else None,
        target_display_name=target_u.display_name if target_u else None,
        target_device_session_id=sess.target_device_session_id,
        target_device_name=sess.target_device_name,
        target_ip=_ip_str(sess.target_ip),
        requested_mode=sess.requested_mode,  # type: ignore[arg-type]
        granted_mode=sess.granted_mode,  # type: ignore[arg-type]
        reason_category=sess.reason_category,  # type: ignore[arg-type]
        reason_note=sess.reason_note if not audit_only else None,
        screen_id=sess.screen_id,
        screen_label=sess.screen_label,
        status=sess.status,  # type: ignore[arg-type]
        end_reason=sess.end_reason,
        ended_by=sess.ended_by,
        created_at=sess.created_at,
        invite_expires_at=sess.invite_expires_at,
        accepted_at=sess.accepted_at,
        connect_expires_at=sess.connect_expires_at,
        connected_at=sess.connected_at,
        historical_deadline=sess.max_expires_at,
        ended_at=sess.ended_at,
        already_ended=already_ended,
    )


def _build_presence_payload(
    db: DbSession,
    device_session_id: uuid.UUID,
    now: datetime,
    presence_expires_at: datetime,
) -> PresenceOut:
    # 1. 待决定邀请（仅目标设备）
    pending = db.scalar(
        select(AssistSession)
        .where(
            AssistSession.target_device_session_id == device_session_id,
            AssistSession.status == "pending",
        )
        .order_by(AssistSession.created_at.desc())
        .limit(1)
    )
    pending_out: Optional[PendingInviteOut] = None
    if pending is not None:
        admin_u = db.get(User, pending.admin_user_id)
        pending_out = PendingInviteOut(
            session_id=pending.id,
            admin_user_id=pending.admin_user_id,
            admin_username=admin_u.username if admin_u else "",
            admin_display_name=admin_u.display_name if admin_u else "",
            admin_device_name=pending.admin_device_name,
            admin_ip=_ip_str(pending.admin_ip),
            requested_mode=pending.requested_mode,  # type: ignore[arg-type]
            reason_category=pending.reason_category,  # type: ignore[arg-type]
            reason_note=pending.reason_note,
            created_at=pending.created_at,
            invite_expires_at=pending.invite_expires_at,
            requested_scope=pending.requested_scope,
        )

    # 2. 当前未结束会话（双方任意角色）
    active_rows = db.scalars(
        select(AssistSession)
        .where(
            AssistSession.status.in_(OPEN_STATUSES),
            or_(
                AssistSession.admin_device_session_id == device_session_id,
                AssistSession.target_device_session_id == device_session_id,
            ),
        )
        .order_by(AssistSession.created_at, AssistSession.id)
    )
    active_out = []
    for active in active_rows:
        is_admin = active.admin_device_session_id == device_session_id
        peer_uid = active.target_user_id if is_admin else active.admin_user_id
        peer_u = db.get(User, peer_uid)
        active_out.append(ActiveSessionBriefOut(
            session_id=active.id,
            role="admin" if is_admin else "target",
            status=active.status,  # type: ignore[arg-type]
            peer_user_id=peer_uid,
            peer_display_name=peer_u.display_name if peer_u else "",
            peer_device_name=active.target_device_name if is_admin else active.admin_device_name,
            peer_ip=_ip_str(active.target_ip if is_admin else active.admin_ip),
            requested_mode=active.requested_mode,  # type: ignore[arg-type]
            granted_mode=active.granted_mode,  # type: ignore[arg-type]
            screen_id=active.screen_id,
            screen_label=active.screen_label,
            invite_expires_at=active.invite_expires_at,
            connect_expires_at=active.connect_expires_at,
            granted_scope=active.granted_scope,
            local_ip=_ip_str(active.admin_ip if is_admin else active.target_ip),
        ))

    # 3. 最近结束的会话事件（便于原生端立刻关闭邀请窗或清理状态）
    recent_cutoff = now - RECENT_ENDED_WINDOW
    ended_rows = db.scalars(
        select(AssistSession)
        .where(
            AssistSession.status == "ended",
            AssistSession.ended_at.is_not(None),
            AssistSession.ended_at >= recent_cutoff,
            or_(
                AssistSession.admin_device_session_id == device_session_id,
                AssistSession.target_device_session_id == device_session_id,
            ),
        )
        .order_by(AssistSession.ended_at.desc())
    ).all()
    recent_ended = [
        EndedEventOut(
            session_id=row.id,
            role="admin" if row.admin_device_session_id == device_session_id else "target",
            end_reason=row.end_reason,
            ended_at=row.ended_at or now,
        )
        for row in ended_rows
    ]

    return PresenceOut(
        server_time=now,
        presence_expires_at=presence_expires_at,
        next_poll_seconds=PRESENCE_POLL_INTERVAL_SECONDS,
        pending_invite=pending_out,
        active_sessions=active_out,
        recent_ended=recent_ended,
    )


def report_presence(
    db: DbSession,
    ctx: DeviceAuthContext,
    body: PresenceIn,
    observed_ip: Optional[str],
) -> tuple[PresenceOut, list[uuid.UUID]]:
    """Rust 后台报到并检查设备实例、IP 与锁屏变化；返回当前收件状态与需唤醒的对端列表。"""
    now = get_now()
    dsid = ctx.device_session.id
    notify_ids: list[uuid.UUID] = []

    pres = db.get(AssistPresence, dsid, with_for_update=True)
    capabilities = body.capabilities.model_dump() if body.capabilities else None
    invalidation_reason: Optional[str] = None
    if pres is not None:
        if pres.instance_id != body.instance_id:
            invalidation_reason = "device_changed"
        elif pres.ip is not None and observed_ip is not None and str(pres.ip) != observed_ip:
            invalidation_reason = "ip_changed"
        elif body.screen_locked:
            invalidation_reason = "screen_locked"

        elif (not body.component_ready or pres.component_version != body.component_version
              or pres.capabilities != capabilities):
            invalidation_reason = "device_changed"

        if invalidation_reason is not None:
            # 实例变化、IP 变化或锁屏时，清除旧确认令牌并终止本设备所有未结束会话
            pres.confirm_token_hash = None
            pres.confirm_payload = None
            pres.confirm_expires_at = None
            for sess in db.scalars(
                select(AssistSession).where(
                    AssistSession.status.in_(OPEN_STATUSES),
                    or_(
                        AssistSession.admin_device_session_id == dsid,
                        AssistSession.target_device_session_id == dsid,
                    ),
                )
            .order_by(AssistSession.id).with_for_update()).all():
                if _finalize_session(
                    db,
                    sess,
                    reason=invalidation_reason,
                    now=now,
                    actor_user_id=ctx.user.id,
                    ip=observed_ip,
                ):
                    if sess.admin_device_session_id:
                        notify_ids.append(sess.admin_device_session_id)
                    if sess.target_device_session_id:
                        notify_ids.append(sess.target_device_session_id)

        pres.user_id = ctx.user.id
        pres.instance_id = body.instance_id
        pres.client_version = body.client_version
        pres.capabilities = capabilities
        pres.component_version = body.component_version
        pres.component_ready = body.component_ready
        pres.ip = observed_ip
        pres.screen_locked = body.screen_locked
        pres.busy = body.busy
        pres.reported_at = now
        pres.expires_at = now + PRESENCE_TTL
    else:
        pres = AssistPresence(
            device_session_id=dsid,
            user_id=ctx.user.id,
            instance_id=body.instance_id,
            client_version=body.client_version,
            capabilities=capabilities,
            component_version=body.component_version,
            component_ready=body.component_ready,
            ip=observed_ip,
            screen_locked=body.screen_locked,
            busy=body.busy,
            reported_at=now,
            expires_at=now + PRESENCE_TTL,
        )
        db.add(pres)
        db.flush()

    notify_ids.extend(settle_open_sessions(db, now, device_session_id=dsid))
    payload = _build_presence_payload(db, dsid, now, pres.expires_at)
    db.commit()
    return payload, notify_ids


def read_presence_snapshot(
    db: DbSession,
    device_session_id: uuid.UUID,
) -> tuple[PresenceOut, list[uuid.UUID]]:
    """长轮询唤醒后重新读取最新收件快照。"""
    now = get_now()
    notify_ids = settle_open_sessions(db, now, device_session_id=device_session_id)
    pres = db.get(AssistPresence, device_session_id)
    expires_at = pres.expires_at if pres is not None else now
    payload = _build_presence_payload(db, device_session_id, now, expires_at)
    db.commit()
    return payload, notify_ids


def issue_native_confirm(
    db: DbSession,
    ctx: DeviceAuthContext,
    body: DeviceConfirmIn,
    observed_ip: Optional[str],
) -> DeviceConfirmOut:
    """管理员原生桌面端对本次发起操作的短期一次性确认（令牌明文仅本次返回，库中只存 SHA-256）。"""
    ensure_assist_admin(db, ctx.user)
    now = get_now()
    pres = db.get(AssistPresence, ctx.device_session.id, with_for_update=True)
    if pres is None or pres.expires_at <= now:
        raise AppError(409, "ASSIST_ADMIN_OFFLINE", "管理员桌面协助服务未就绪，请稍后重试")
    if pres.instance_id != body.instance_id:
        raise AppError(409, "ASSIST_DEVICE_CHANGED", "桌面端实例已变更，请重新报到后再发起")
    if pres.ip is not None and observed_ip is not None and str(pres.ip) != observed_ip:
        raise AppError(409, "ASSIST_IP_CHANGED", "当前网络地址已变更，请刷新后重试")
    if pres.screen_locked:
        raise AppError(409, "ASSIST_ADMIN_LOCKED", "当前屏幕已锁定，无法发起协助")
    if not authorization.compatible(pres):
        raise AppError(409, "ASSIST_COMPONENT_UNAVAILABLE", "请更新本机远程协助组件")
    target = db.get(AssistPresence, body.target_device_session_id)
    if not target or target.expires_at <= now or not authorization.compatible(target):
        raise AppError(409, "ASSIST_TARGET_UNAVAILABLE", "目标离线或需要更新协助组件")
    payload = authorization.snapshot(body, pres, target)
    authorization.scope_of(payload)

    raw_token = secrets.token_urlsafe(32)
    expires_at = now + CONFIRM_TOKEN_TTL
    pres.confirm_token_hash = hash_token(raw_token)
    pres.confirm_payload = payload
    pres.confirm_expires_at = expires_at
    db.commit()
    return DeviceConfirmOut(confirm_token=raw_token, expires_at=expires_at)


def list_assist_devices(
    db: DbSession,
    ctx: AuthContext,
    *,
    username: Optional[str] = None,
    ip: Optional[str] = None,
) -> AssistDeviceListOut:
    """管理端查询可协助在线设备（按用户名或完整 IP 筛选，IP 仅用于筛选）。"""
    ensure_assist_admin(db, ctx.user)
    now = get_now()
    notify_ids = settle_open_sessions(db, now)
    if notify_ids:
        db.commit()
        notifier.notify(*notify_ids)

    ip_filter: Optional[str] = None
    if ip is not None and ip.strip():
        try:
            ip_filter = str(ipaddress.ip_address(ip.strip()))
        except ValueError:
            return AssistDeviceListOut(items=[])

    # 当前处于未结束会话中的用户与设备集合
    open_rows = db.execute(
        select(
            AssistSession.admin_user_id,
            AssistSession.target_user_id,
            AssistSession.admin_device_session_id,
            AssistSession.target_device_session_id,
        ).where(AssistSession.status.in_(OPEN_STATUSES))
    ).all()
    busy_users: set[uuid.UUID] = set()
    busy_devices: set[uuid.UUID] = set()
    for a_uid, t_uid, a_did, t_did in open_rows:
        busy_users.add(a_uid)
        busy_users.add(t_uid)
        if a_did:
            busy_devices.add(a_did)
        if t_did:
            busy_devices.add(t_did)

    stmt = (
        select(DeviceSession, User, AssistPresence)
        .join(User, User.id == DeviceSession.user_id)
        .outerjoin(AssistPresence, AssistPresence.device_session_id == DeviceSession.id)
        .where(User.status == "active", DeviceSession.expires_at > now)
        .order_by(User.username, DeviceSession.device_name, DeviceSession.created_at.desc())
    )
    if username is not None and username.strip():
        q = f"%{username.strip()}%"
        stmt = stmt.where(or_(User.username.ilike(q), User.display_name.ilike(q)))

    admin = db.get(AssistPresence, ctx.session.device_session_id) if ctx.session.device_session_id else None
    items: list[AssistDeviceOut] = []
    for dev, user, pres in db.execute(stmt).all():
        effective_ip = _ip_str(pres.ip) if (pres is not None and pres.ip is not None) else _ip_str(dev.ip)
        if ip_filter is not None and effective_ip != ip_filter:
            continue

        is_self_device = ctx.session.device_session_id == dev.id
        is_self_user = user.id == ctx.user.id
        pres_active = pres is not None and pres.expires_at > now

        if not pres_active:
            status_val = "offline"
            reason = "桌面端未报到或已离线"
        elif not authorization.compatible(pres):
            status_val = "component_unavailable"
            reason = "请更新协助组件" if pres.component_version != authorization.COMPONENT_VERSION or not pres.capabilities else "协助组件不可用"
        elif user.must_change_password:
            status_val = "component_unavailable"
            reason = "协助组件不可用"
        elif pres.screen_locked:
            status_val = "locked"
            reason = "终端已锁屏"
        elif pres.busy or dev.id in busy_devices or user.id in busy_users:
            status_val = "busy"
            reason = "正在进行其他远程协助"
        else:
            status_val = "available"
            reason = "不可对当前账号发起协助" if is_self_user else None

        can_assist = status_val == "available" and not is_self_user
        items.append(
            AssistDeviceOut(
                device_session_id=dev.id,
                user_id=user.id,
                username=user.username,
                display_name=user.display_name,
                device_name=dev.device_name,
                client_version=(pres.client_version if pres_active and pres.client_version else dev.client_version),
                component_version=pres.component_version if pres_active else None,
                ip=effective_ip,
                reported_at=pres.reported_at if pres is not None else None,
                expires_at=pres.expires_at if pres is not None else None,
                assist_status=status_val,  # type: ignore[arg-type]
                unavailable_reason=reason,
                can_assist=can_assist,
                capabilities=(authorization.common(admin, pres)
                              if pres_active and authorization.compatible(pres)
                              and admin and admin.expires_at > now and authorization.compatible(admin) else None),
                is_self_device=is_self_device,
            )
        )
    return AssistDeviceListOut(items=items)


def create_assist_session(
    db: DbSession,
    ctx: AuthContext,
    body: CreateSessionIn,
    observed_ip: Optional[str],
) -> tuple[AssistSessionOut, list[uuid.UUID]]:
    """管理员发起远程协助邀请（要求交互登录 + sys_admin∩sys.accounts + 同设备绑定 + 原生确认令牌）。"""
    ensure_assist_admin(db, ctx.user)
    now = get_now()

    if ctx.session.device_session_id is None:
        raise AppError(403, "ASSIST_DESKTOP_REQUIRED", "仅可在已绑定的商衡 Windows 桌面端发起远程协助")

    admin_dev = db.get(DeviceSession, ctx.session.device_session_id)
    if admin_dev is None or admin_dev.user_id != ctx.user.id or admin_dev.expires_at <= now:
        raise AppError(403, "ASSIST_DESKTOP_REQUIRED", "当前桌面设备会话无效，请重新登录桌面端")

    # 固定顺序锁定双方登记，串行处理同一设备的创建和实例变更。
    devices = {p.device_session_id: p for p in db.scalars(
        select(AssistPresence)
        .where(AssistPresence.device_session_id.in_([admin_dev.id, body.target_device_session_id]))
        .order_by(AssistPresence.device_session_id).with_for_update()
    )}
    admin_pres = devices.get(admin_dev.id)
    target_pres = devices.get(body.target_device_session_id)
    if admin_pres is None or admin_pres.expires_at <= now:
        raise AppError(409, "ASSIST_ADMIN_OFFLINE", "管理员桌面协助服务未在线，请稍后重试")
    if admin_pres.screen_locked:
        raise AppError(409, "ASSIST_ADMIN_LOCKED", "管理员终端已锁屏，无法发起协助")
    if admin_pres.busy:
        raise AppError(409, "ASSIST_ADMIN_BUSY", "当前桌面正在协助")
    if observed_ip != _ip_str(admin_pres.ip):
        raise AppError(409, "ASSIST_IP_CHANGED", "当前网络地址已变更，请重新申请")
    if not authorization.compatible(admin_pres):
        raise AppError(409, "ASSIST_COMPONENT_UNAVAILABLE", "本机远程协助组件不可用")

    expected_hash = hash_token(body.confirm_token)
    payload = admin_pres.confirm_payload or {}
    if (
        not admin_pres.confirm_token_hash
        or admin_pres.confirm_expires_at is None
        or admin_pres.confirm_expires_at <= now
        or not secrets.compare_digest(admin_pres.confirm_token_hash, expected_hash)
    ):
        raise AppError(403, "ASSIST_NATIVE_CONFIRM_REQUIRED", "缺少有效的桌面原生确认，禁止通过网页直接发起")

    # 消费确认令牌（单次有效）
    admin_pres.confirm_token_hash = None
    admin_pres.confirm_payload = None
    admin_pres.confirm_expires_at = None

    if (not target_pres or not authorization.compatible(target_pres)
            or payload != authorization.snapshot(body, admin_pres, target_pres)):
        # 单次凭据在首次出示时即失效，改回旧参数也不能重试。
        db.commit()
        raise AppError(403, "ASSIST_NATIVE_CONFIRM_REQUIRED", "申请已变更，请重新确认")

    # 同一员工从不同设备报到也要互斥。按固定顺序锁定账号，再结算和判定双方角色。
    db.scalars(select(User.id).where(User.id.in_([ctx.user.id, target_pres.user_id]))
               .order_by(User.id).with_for_update()).all()
    notify_ids = settle_open_sessions(db, now)
    existing = _open_sessions_for_user_or_device(db, user_id=ctx.user.id, device_session_id=admin_dev.id)
    if any(s.target_user_id == ctx.user.id or s.target_device_session_id == admin_dev.id for s in existing):
        db.commit()
        raise AppError(409, "ASSIST_ADMIN_BUSY", "当前正在接受远程协助")

    target_dev = db.get(DeviceSession, body.target_device_session_id)
    if target_dev is None or target_dev.expires_at <= now:
        db.commit()
        raise AppError(409, "ASSIST_TARGET_OFFLINE", "目标设备已离线或登录已失效")
    target_user = db.get(User, target_dev.user_id)
    if target_user is None or target_user.status != "active" or target_user.must_change_password:
        db.commit()
        raise AppError(409, "ASSIST_TARGET_OFFLINE", "目标账号不可用")
    if target_user.id == ctx.user.id:
        db.commit()
        raise AppError(409, "ASSIST_SELF_TARGET", "不能对自己发起远程协助")

    if target_pres is None or target_pres.expires_at <= now:
        db.commit()
        raise AppError(409, "ASSIST_TARGET_OFFLINE", "目标桌面端未在线，请刷新列表后重试")
    if not target_pres.component_ready:
        db.commit()
        raise AppError(409, "ASSIST_TARGET_UNAVAILABLE", "目标桌面端协助组件不可用")
    if target_pres.screen_locked:
        db.commit()
        raise AppError(409, "ASSIST_TARGET_LOCKED", "目标终端当前已锁屏")
    if target_pres.busy or _open_sessions_for_user_or_device(
        db, user_id=target_user.id, device_session_id=target_dev.id
    ):
        db.commit()
        raise AppError(409, "ASSIST_TARGET_BUSY", "目标员工或设备正在进行其他远程协助")

    admin_ip = _ip_str(admin_pres.ip) or observed_ip or _ip_str(admin_dev.ip)
    target_ip = _ip_str(target_pres.ip) or _ip_str(target_dev.ip)

    sess = AssistSession(
        admin_user_id=ctx.user.id,
        admin_device_session_id=admin_dev.id,
        admin_device_name=admin_dev.device_name,
        admin_instance_id=admin_pres.instance_id,
        admin_ip=admin_ip,
        target_user_id=target_user.id,
        target_device_session_id=target_dev.id,
        target_device_name=target_dev.device_name,
        target_instance_id=target_pres.instance_id,
        target_ip=target_ip,
        requested_mode=body.requested_mode,
        requested_scope=authorization.scope_of(payload),
        granted_mode=None,
        reason_category=body.reason_category,
        reason_note=(body.reason_note.strip() if body.reason_note else None) or None,
        status="pending",
        created_at=now,
        invite_expires_at=now + INVITE_TTL,
    )
    db.add(sess)
    db.flush()

    audit.record(
        db,
        "assist_invite",
        user_id=ctx.user.id,
        target_type="assist_session",
        target_id=str(sess.id),
        detail=_audit_detail(sess),
        ip=observed_ip,
    )
    db.commit()
    notify_ids.extend([admin_dev.id, target_dev.id])
    return _session_to_out(db, sess), notify_ids


def _load_session_for_update(db: DbSession, session_id: str) -> AssistSession:
    try:
        key = uuid.UUID(session_id)
    except ValueError:
        raise NotFoundError("ASSIST_SESSION_NOT_FOUND", "协助会话不存在") from None
    sess = db.scalar(select(AssistSession).where(AssistSession.id == key).with_for_update())
    if sess is None:
        raise NotFoundError("ASSIST_SESSION_NOT_FOUND", "协助会话不存在")
    return sess


def get_assist_session(
    db: DbSession,
    session_id: str,
    *,
    actor_user_id: uuid.UUID,
    device_session_id: Optional[uuid.UUID] = None,
) -> tuple[AssistSessionOut, list[uuid.UUID]]:
    """查询单个协助会话（仅本人参与的会话可见，非参与者返回 404）。"""
    sess = _load_session_for_update(db, session_id)
    if actor_user_id not in (sess.admin_user_id, sess.target_user_id):
        raise NotFoundError("ASSIST_SESSION_NOT_FOUND", "协助会话不存在")
    if device_session_id is not None and device_session_id not in (
        sess.admin_device_session_id,
        sess.target_device_session_id,
    ):
        raise NotFoundError("ASSIST_SESSION_NOT_FOUND", "协助会话不存在")
    now = get_now()
    notify_ids = _check_and_settle_session(db, sess, now)
    if notify_ids:
        db.commit()
    return _session_to_out(db, sess), notify_ids


def decide_assist_session(
    db: DbSession,
    ctx: DeviceAuthContext,
    session_id: str,
    body: SessionDecisionIn,
    observed_ip: Optional[str],
) -> tuple[AssistSessionOut, list[uuid.UUID]]:
    """员工原生端对协助邀请作出决定（拒绝或接受完整快照）。"""
    sess = _load_session_for_update(db, session_id)
    if sess.target_user_id != ctx.user.id or sess.target_device_session_id != ctx.device_session.id:
        raise NotFoundError("ASSIST_SESSION_NOT_FOUND", "协助会话不存在")

    now = get_now()
    notify_ids = _check_and_settle_session(db, sess, now)

    if sess.status != "pending":
        db.commit()
        raise AppError(409, "ASSIST_INVITE_CLOSED", "协助邀请已过期、已撤回或已处理")

    # 核对目标实例与地址未变更
    if body.instance_id != sess.target_instance_id:
        _finalize_session(db, sess, reason="device_changed", now=now, actor_user_id=ctx.user.id, ip=observed_ip)
        db.commit()
        raise AppError(409, "ASSIST_DEVICE_CHANGED", "本机实例已变更，旧邀请已失效")

    if sess.target_ip is not None and observed_ip is not None and str(sess.target_ip) != observed_ip:
        _finalize_session(db, sess, reason="ip_changed", now=now, actor_user_id=ctx.user.id, ip=observed_ip)
        db.commit()
        raise AppError(409, "ASSIST_IP_CHANGED", "本机网络地址已变更，旧邀请已失效")

    if body.decision == "reject":
        _finalize_session(
            db,
            sess,
            reason="target_rejected",
            now=now,
            actor_user_id=ctx.user.id,
            ip=observed_ip,
            action="assist_reject",
        )
        db.commit()
        if sess.admin_device_session_id:
            notify_ids.append(sess.admin_device_session_id)
        notify_ids.append(ctx.device_session.id)
        return _session_to_out(db, sess), notify_ids

    # 接受只确认原申请，员工不能替换屏幕或权限。两端能力已在行锁内重新校验。
    display = sess.requested_scope["displays"][0]
    sess.status = "accepted"
    sess.granted_mode = sess.requested_mode
    sess.granted_scope = sess.requested_scope
    sess.screen_id = display["screen_id"]
    number = int(sess.screen_id.removeprefix("Display")) + 1
    sess.screen_label = f"显示器 {number}（{display['width']}×{display['height']}）"
    sess.accepted_at = now
    sess.connect_expires_at = now + CONNECT_TTL
    handoff.begin(sess.id, CONNECT_TTL.total_seconds())
    sess.target_heartbeat_at = now
    sess.admin_heartbeat_at = now

    audit.record(
        db,
        "assist_accept",
        user_id=ctx.user.id,
        target_type="assist_session",
        target_id=str(sess.id),
        detail=_audit_detail(sess),
        ip=observed_ip,
    )
    db.commit()
    if sess.admin_device_session_id:
        notify_ids.append(sess.admin_device_session_id)
    notify_ids.append(ctx.device_session.id)
    return _session_to_out(db, sess), notify_ids


def heartbeat_assist_session(
    db: DbSession,
    ctx: DeviceAuthContext,
    session_id: str,
    body: SessionHeartbeatIn,
    observed_ip: Optional[str],
) -> tuple[SessionHeartbeatOut, list[uuid.UUID]]:
    """双端原生端续期、上报建连结果与员工主动降权（不顺延登录有效期）。"""
    sess = _load_session_for_update(db, session_id)
    is_admin = sess.admin_user_id == ctx.user.id and sess.admin_device_session_id == ctx.device_session.id
    is_target = sess.target_user_id == ctx.user.id and sess.target_device_session_id == ctx.device_session.id
    if not is_admin and not is_target:
        raise NotFoundError("ASSIST_SESSION_NOT_FOUND", "协助会话不存在")

    now = get_now()
    notify_ids = _check_and_settle_session(db, sess, now)

    participants = [i for i in (sess.admin_device_session_id, sess.target_device_session_id) if i]
    offer = viewer_id = None
    if sess.status in ("accepted", "active"):
        reason = None
        if body.instance_id != (sess.admin_instance_id if is_admin else sess.target_instance_id):
            reason = "device_changed"
        elif observed_ip != _ip_str(sess.admin_ip if is_admin else sess.target_ip):
            reason = "ip_changed"
        elif body.screen_locked:
            reason = "screen_locked"
        elif is_target and not body.status_bar_visible:
            reason = "client_exit"
        elif is_admin and (body.downgrade_to_view_only or body.revoke_extras):
            raise AppError(403, "ASSIST_TARGET_REQUIRED", "只能由员工本人收回授权")
        elif sess.status == "accepted":
            pair = handoff.current(sess.id)
            if not pair:
                reason = "connect_failed"
            else:
                try:
                    offer = pair.exchange(is_admin, body)
                except ValueError:
                    reason = "connect_failed"
                else:
                    if is_target and not pair.generation:
                        viewer_id = pair.viewer_id
                    if pair.target_connected and pair.viewer_connected and pair.consumed:
                        handoff.discard(sess.id)
                        sess.status = "active"
                        sess.connected_at = sess.last_activity_at = now
                        audit.record(db, "assist_connect", user_id=ctx.user.id,
                                     target_type="assist_session", target_id=str(sess.id),
                                     detail=_audit_detail(sess), ip=observed_ip)
                        notify_ids.extend(participants)
        elif body.handoff or body.viewer_id or body.consumed_id or body.state != "connected":
            reason = "connect_failed"

        if reason:
            _finalize_session(db, sess, reason=reason, now=now, actor_user_id=ctx.user.id, ip=observed_ip)
            notify_ids.extend(participants)
        else:
            if is_target and (body.downgrade_to_view_only or body.revoke_extras):
                previous = sess.granted_mode
                extras = sess.granted_scope["extras"]
                kept = [e for e in extras if e not in body.revoke_extras]
                if body.downgrade_to_view_only:
                    sess.granted_mode = "view_only"
                    kept = [e for e in kept if e == "system_audio"]
                if previous != sess.granted_mode or kept != extras:
                    sess.granted_scope = {**sess.granted_scope, "extras": kept}
                    audit.record(db, "assist_downgrade", user_id=ctx.user.id,
                                 target_type="assist_session", target_id=str(sess.id),
                                 detail=_audit_detail(sess, {"previous_mode": previous}), ip=observed_ip)
                    notify_ids.extend(participants)
            if is_admin:
                sess.admin_heartbeat_at = now
            else:
                sess.target_heartbeat_at = now
            if (sess.status == "active" and body.activity_age_seconds is not None
                    and body.activity_age_seconds < IDLE_REMIND_SECONDS):
                activity = now - timedelta(seconds=body.activity_age_seconds)
                sess.last_activity_at = max(sess.last_activity_at, activity)

    idle_remaining = None
    if sess.status == "active":
        idle = int((now - sess.last_activity_at).total_seconds())
        if idle >= IDLE_REMIND_SECONDS:
            idle_remaining = IDLE_REMIND_SECONDS + IDLE_CONFIRM_SECONDS - idle
    out = SessionHeartbeatOut(
        session_id=sess.id, status=sess.status, server_time=now,
        requested_mode=sess.requested_mode, granted_mode=sess.granted_mode,
        screen_id=sess.screen_id, screen_label=sess.screen_label,
        granted_scope=sess.granted_scope, connect_expires_at=sess.connect_expires_at,
        elapsed_seconds=int((now - sess.connected_at).total_seconds()) if sess.connected_at else 0,
        idle_remaining_seconds=idle_remaining, viewer_id=viewer_id, handoff=offer,
        should_stop=sess.status not in ("accepted", "active"), end_reason=sess.end_reason,
        heartbeat_interval_seconds=HEARTBEAT_INTERVAL_SECONDS,
        idle_remind_seconds=IDLE_REMIND_SECONDS, idle_confirm_seconds=IDLE_CONFIRM_SECONDS,
    )
    db.commit()
    return out, notify_ids


def end_assist_session(
    db: DbSession,
    session_id: str,
    body: SessionEndIn,
    *,
    actor_user_id: uuid.UUID,
    device_session_id: Optional[uuid.UUID],
    native: bool,
    observed_ip: Optional[str],
) -> tuple[AssistSessionOut, list[uuid.UUID]]:
    """双端结束协助或管理员撤回邀请（幂等：重复结束只写一次审计）。"""
    sess = _load_session_for_update(db, session_id)
    is_admin = sess.admin_user_id == actor_user_id and sess.admin_device_session_id == device_session_id
    is_target = sess.target_user_id == actor_user_id and sess.target_device_session_id == device_session_id
    if device_session_id is None or not (is_admin or is_target):
        raise NotFoundError("ASSIST_SESSION_NOT_FOUND", "协助会话不存在")

    if is_target and not native:
        raise AppError(403, "ASSIST_DESKTOP_REQUIRED", "请在员工本机结束协助")
    if native and body.instance_id != (sess.admin_instance_id if is_admin else sess.target_instance_id):
        raise AppError(403, "ASSIST_DEVICE_CHANGED", "请使用本次协助的客户端")

    now = get_now()
    if sess.status == "ended":
        return _session_to_out(db, sess, already_ended=True), []

    if (is_admin and body.reason in ("target_rejected", "target_ended")
            or is_target and body.reason in ("admin_cancelled", "admin_ended")):
        raise AppError(422, "ASSIST_END_REASON", "结束原因与当前身份不符")

    # 已接通时，结束请求与续期在同一行锁内按相同的服务端事实结算。
    # 即使旧宿主把失联报成连接失败，也不能覆盖已到期的租约。
    if sess.status == "active":
        notify_ids = _check_and_settle_session(db, sess, now)
        if sess.status == "ended":
            db.commit()
            return _session_to_out(db, sess), notify_ids

    if body.reason is not None:
        reason = body.reason
    elif sess.status == "pending":
        reason = "admin_cancelled" if is_admin else "target_rejected"
    else:
        reason = "admin_ended" if is_admin else "target_ended"

    action = "assist_cancel" if reason == "admin_cancelled" else "assist_end"
    _finalize_session(
        db,
        sess,
        reason=reason,
        now=now,
        actor_user_id=actor_user_id,
        ip=observed_ip,
        action=action,
    )
    db.commit()
    notify_ids = [d for d in (sess.admin_device_session_id, sess.target_device_session_id) if d is not None]
    return _session_to_out(db, sess, already_ended=False), notify_ids


def list_assist_audit(
    db: DbSession,
    *,
    user_id: Optional[uuid.UUID] = None,
    status: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> AssistAuditPageOut:
    """按会话分页查询远程协助审计记录（需 sys.audit 权限）。"""
    conditions = []
    if user_id is not None:
        conditions.append(or_(AssistSession.admin_user_id == user_id, AssistSession.target_user_id == user_id))
    if status:
        conditions.append(AssistSession.status == status)

    total = db.scalar(select(func.count()).select_from(AssistSession).where(*conditions)) or 0
    rows = list(
        db.scalars(
            select(AssistSession)
            .where(*conditions)
            .order_by(AssistSession.created_at.desc(), AssistSession.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    uids = {u for r in rows for u in (r.admin_user_id, r.target_user_id)}
    users_map = {u.id: u for u in db.scalars(select(User).where(User.id.in_(uids))).all()} if uids else {}
    return AssistAuditPageOut(
        items=[_session_to_out(db, r, users_map=users_map, audit_only=True) for r in rows],
        total=int(total),
        page=page,
        page_size=page_size,
    )


def resolve_session_actor(request: Request, db: DbSession) -> tuple[uuid.UUID, Optional[uuid.UUID]]:
    """供 GET /sessions/{id} 与 POST /sessions/{id}/end 使用：携带 Bearer 走设备令牌，否则走 Cookie 会话。"""
    if extract_bearer_token(request) is not None:
        dctx = resolve_assist_device_auth(request, db)
        return dctx.user.id, dctx.device_session.id
    actx = resolve_auth(request, db)
    if actx.user.must_change_password:
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改密码")
    if actx.session.device_session_id is None:
        raise NotFoundError("ASSIST_SESSION_NOT_FOUND", "协助会话不存在")
    return actx.user.id, actx.session.device_session_id
