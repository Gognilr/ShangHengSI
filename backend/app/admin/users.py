"""账号与角色：/api/v1/admin/users*、/api/v1/admin/roles*（SPEC 15.1、19.7；V31-U5F 第七节）。

- 全部接口要求“账号与角色”权限（sys.accounts）；不提供删除账号的接口。
- 人只挑角色（可兼多个），权限点在 app/security/permissions.py 固定，角色勾选权限点。
- 停用账号、重置密码、强制下线时删除其全部会话；新建与重置后须在首次登录时改密。
- “系统管理员”角色至少保留一个启用中的账号；内置角色不能删除，“系统管理员”不能去掉“账号与角色”权限。
  涉及这条的改动先锁定该角色行，防止并发各降一个。
- 不能停用自己或改自己的角色。
- 审计 detail 只放字段名、角色及归属 id、状态，不放密码和显示名。
"""
import re
import uuid
from datetime import datetime
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession

from app.admin import organization as org
from app.audit import service as audit
from app.auth.service import RECOVERY_APPROVAL_TTL, RECOVERY_WINDOW_TTL
from app.db.base import utcnow
from app.db.models import AccountRecoveryRequest, DeviceSession, Role, User, UserRecoveryCode, UserRole
from app.db.models import Session as UserSession
from app.db.session import get_db
from app.security import permissions as P
from app.security.errors import AppError, NotFoundError
from app.security.passwords import MAX_LENGTH, hash_password, validate_password_strength
from app.security.sessions import ONLINE_WINDOW, client_ip, delete_device_session, delete_user_sessions

_perm = P.require("sys.accounts")
router = APIRouter(prefix="/admin", dependencies=[Depends(_perm)])
router.include_router(org.router)

# Q-99：用户名只允许字母、数字和 _ . @ -
_USERNAME = re.compile(r"[A-Za-z0-9_.@-]{1,50}")

Text50 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
Text30 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]
RoleIds = Annotated[list[int], Field(min_length=1, max_length=20)]


class ActiveClient(BaseModel):
    session_id: uuid.UUID
    kind: Literal["web", "windows"]
    device_name: Optional[str] = None
    client_version: Optional[str] = None
    ip: Optional[str] = None
    last_heartbeat_at: datetime


class AccountRecoveryOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    status: str
    initiator_id: Optional[uuid.UUID] = None
    approver_id: Optional[uuid.UUID] = None
    reason: Optional[str] = None
    created_at: datetime
    approved_at: Optional[datetime] = None
    expires_at: datetime
    completed_at: Optional[datetime] = None
    account_frozen: bool = False
    message: Optional[str] = None


class AccountRecoveryInitiateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Optional[str] = Field(default=None, max_length=200)


class AccountRecoveryStateOut(BaseModel):
    has_recovery_codes: bool
    active_recovery: Optional[AccountRecoveryOut] = None


class UserRow(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str
    role_ids: list[int]
    organization: org.Assignment | None
    status: str
    must_change_password: bool
    last_login_at: Optional[datetime]
    last_login_ip: Optional[str]
    online: int
    is_online: bool
    last_active_at: Optional[datetime]
    active_clients: list[ActiveClient]
    has_recovery_codes: bool = False
    active_recovery: Optional[AccountRecoveryOut] = None
    created_at: datetime


class UserList(BaseModel):
    items: list[UserRow]


def _rows(db: DbSession, users: list[User]) -> list[UserRow]:
    ids = [u.id for u in users]
    if not ids:
        return []
    now = utcnow()
    cutoff = now - ONLINE_WINDOW
    by_department = org.assignments(db, {u.department_id for u in users if u.department_id})
    links: dict = {}
    for uid, rid in db.execute(select(UserRole.user_id, UserRole.role_id).where(UserRole.user_id.in_(ids))
                               .order_by(UserRole.role_id)):
        links.setdefault(uid, []).append(rid)

    # 最近活跃时间：取所有会话中 GREATEST(last_heartbeat_at, last_seen_at) 的最大值，无会话回退 last_login_at
    last_active: dict[uuid.UUID, datetime] = dict(
        db.execute(
            select(UserSession.user_id, func.max(func.greatest(UserSession.last_heartbeat_at, UserSession.last_seen_at)))
            .where(UserSession.user_id.in_(ids))
            .group_by(UserSession.user_id)
        ).all()
    )

    # 近 2 分钟在线活跃会话及终端信息（device_session_id 非空判定为 Windows 客户端）
    active_map: dict[uuid.UUID, list[ActiveClient]] = {}
    active_rows = db.execute(
        select(
            UserSession.user_id,
            UserSession.id,
            UserSession.device_session_id,
            UserSession.ip,
            UserSession.last_heartbeat_at,
            DeviceSession.device_name,
            DeviceSession.client_version,
        )
        .outerjoin(DeviceSession, DeviceSession.id == UserSession.device_session_id)
        .where(
            UserSession.user_id.in_(ids),
            UserSession.expires_at > now,
            UserSession.last_heartbeat_at.is_not(None),
            UserSession.last_heartbeat_at >= cutoff,
        )
        .order_by(UserSession.last_heartbeat_at.desc())
    ).all()
    for uid, sid, dev_id, ip, hb_at, dev_name, cli_ver in active_rows:
        active_map.setdefault(uid, []).append(
            ActiveClient(
                session_id=sid,
                kind="windows" if dev_id is not None else "web",
                device_name=dev_name if dev_id is not None else None,
                client_version=cli_ver if dev_id is not None else None,
                ip=str(ip) if ip else None,
                last_heartbeat_at=hb_at,
            )
        )

    # 汇总每个用户是否配置了未使用的本人离线恢复码（仅布尔，绝不返回明文或哈希）
    code_counts: dict[uuid.UUID, int] = dict(
        db.execute(
            select(UserRecoveryCode.user_id, func.count())
            .where(UserRecoveryCode.user_id.in_(ids), UserRecoveryCode.used_at.is_(None))
            .group_by(UserRecoveryCode.user_id)
        ).all()
    )
    active_recoveries: dict[uuid.UUID, AccountRecoveryOut] = {}
    rec_rows = db.scalars(
        select(AccountRecoveryRequest)
        .where(
            AccountRecoveryRequest.user_id.in_(ids),
            AccountRecoveryRequest.status.in_(("pending_approval", "ready")),
            AccountRecoveryRequest.expires_at > now,
        )
        .order_by(AccountRecoveryRequest.created_at.desc())
    ).all()
    for rec in rec_rows:
        if rec.user_id not in active_recoveries:
            active_recoveries[rec.user_id] = _recovery_out(rec)

    result: list[UserRow] = []
    for u in users:
        clients = active_map.get(u.id, [])
        result.append(
            UserRow(
                id=u.id,
                username=u.username,
                display_name=u.display_name,
                role_ids=links.get(u.id, []),
                organization=by_department.get(u.department_id),
                status=u.status,
                must_change_password=u.must_change_password,
                last_login_at=u.last_login_at,
                last_login_ip=str(u.last_login_ip) if u.last_login_ip else None,
                online=len(clients),
                is_online=bool(clients),
                last_active_at=last_active.get(u.id) or u.last_login_at,
                active_clients=clients,
                has_recovery_codes=bool(code_counts.get(u.id, 0)),
                active_recovery=active_recoveries.get(u.id),
                created_at=u.created_at,
            )
        )
    return result


class UserCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: Text50
    display_name: Text50
    # 长度和字符规则由 validate_password_strength 检查，以便返回 PASSWORD_TOO_WEAK
    password: str = Field(max_length=MAX_LENGTH * 2)
    role_ids: RoleIds
    organization: org.Choice

    @field_validator("username")
    @classmethod
    def _username_chars(cls, v: str) -> str:
        if not _USERNAME.fullmatch(v):
            raise ValueError("invalid username")
        return v


class UserPatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: Optional[Text50] = None
    role_ids: Optional[RoleIds] = None
    status: Optional[Literal["active", "disabled"]] = None
    organization: org.Transfer | None = None

    @field_validator("organization")
    @classmethod
    def _no_clear(cls, v: org.Transfer | None) -> org.Transfer:
        if v is None:
            raise ValueError("organization cannot be cleared")
        return v


class ResetPasswordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_password: str = Field(..., max_length=MAX_LENGTH * 2)


def _recovery_out(
    rec: AccountRecoveryRequest,
    *,
    account_frozen: bool = False,
    message: Optional[str] = None,
) -> AccountRecoveryOut:
    return AccountRecoveryOut(
        id=rec.id,
        user_id=rec.user_id,
        status=rec.status,
        initiator_id=rec.initiator_id,
        approver_id=rec.approver_id,
        reason=rec.reason,
        created_at=rec.created_at,
        approved_at=rec.approved_at,
        expires_at=rec.expires_at,
        completed_at=rec.completed_at,
        account_frozen=account_frozen,
        message=message,
    )


def _expire_stale_recoveries(db: DbSession, user_id: uuid.UUID, now: datetime) -> None:
    db.execute(
        update(AccountRecoveryRequest)
        .where(
            AccountRecoveryRequest.user_id == user_id,
            AccountRecoveryRequest.status.in_(("pending_approval", "ready")),
            AccountRecoveryRequest.expires_at <= now,
        )
        .values(status="expired", updated_at=now)
    )


def _cancel_active_recoveries(db: DbSession, user_id: uuid.UUID, now: datetime) -> None:
    db.execute(
        update(AccountRecoveryRequest)
        .where(
            AccountRecoveryRequest.user_id == user_id,
            AccountRecoveryRequest.status.in_(("pending_approval", "ready")),
        )
        .values(status="cancelled", updated_at=now)
    )


def _load_recovery(db: DbSession, user_id: uuid.UUID, rid: str) -> AccountRecoveryRequest:
    try:
        key = uuid.UUID(rid)
    except ValueError:
        raise NotFoundError("RECOVERY_NOT_FOUND", "账号恢复申请不存在") from None
    rec = db.scalar(
        select(AccountRecoveryRequest)
        .where(AccountRecoveryRequest.id == key, AccountRecoveryRequest.user_id == user_id)
        .with_for_update()
    )
    if rec is None:
        raise NotFoundError("RECOVERY_NOT_FOUND", "账号恢复申请不存在")
    return rec


def _load_user(db: DbSession, uid: str) -> User:
    try:
        key = uuid.UUID(uid)
    except ValueError:
        raise NotFoundError("USER_NOT_FOUND", "账号不存在") from None
    user = db.get(User, key)
    if user is None:
        raise NotFoundError("USER_NOT_FOUND", "账号不存在")
    return user


def _check_roles(db: DbSession, ids: list[int]) -> set[int]:
    wanted = set(ids)
    found = set(db.scalars(select(Role.id).where(Role.id.in_(wanted))))
    if found != wanted:
        raise AppError(422, "ROLE_NOT_FOUND", "所选角色不存在，请刷新后重试")
    return wanted


def _lock_sys_role(db: DbSession) -> Role:
    roles = P.ensure_builtin_roles(db)
    return db.scalars(select(Role).where(Role.id == roles[P.ROLE_SYS].id).with_for_update()
                      .execution_options(populate_existing=True)).one()


def _active_sys_admins(db: DbSession, role: Role, *, excluding: uuid.UUID | None = None) -> int:
    stmt = select(func.count()).select_from(UserRole).join(User, User.id == UserRole.user_id).where(
        UserRole.role_id == role.id, User.status == "active")
    if excluding is not None:
        stmt = stmt.where(User.id != excluding)
    return db.scalar(stmt) or 0


@router.get("/users", response_model=UserList)
def list_users(db: DbSession = Depends(get_db)) -> UserList:
    rows = db.scalars(select(User).order_by(User.created_at, User.username)).all()
    return UserList(items=_rows(db, list(rows)))


@router.post("/users", response_model=UserRow, status_code=status.HTTP_201_CREATED)
def create_user(
    body: UserCreateIn,
    request: Request,
    admin: User = Depends(_perm),
    db: DbSession = Depends(get_db),
) -> UserRow:
    validate_password_strength(body.password)
    role_ids = _check_roles(db, body.role_ids)
    exists = db.scalar(select(User.id).where(User.username == body.username))
    if exists is not None:
        raise AppError(409, "USERNAME_EXISTS", "用户名已存在")
    now = utcnow()
    user = User(
        username=body.username,
        display_name=body.display_name,
        password_hash=hash_password(body.password),
        department_id=org.checked_department(db, body.organization),
        status="active",
        must_change_password=True,
        created_at=now,
        updated_at=now,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise AppError(409, "USERNAME_EXISTS", "用户名已存在") from None
    db.add_all(UserRole(user_id=user.id, role_id=rid) for rid in sorted(role_ids))
    audit.record(db, "user_create", user_id=admin.id, target_type="user", target_id=str(user.id),
                 detail={"role_ids": sorted(role_ids), "organization": body.organization.model_dump(mode="json")},
                 ip=client_ip(request))
    db.commit()
    return _rows(db, [user])[0]


@router.patch("/users/{uid}", response_model=UserRow)
def update_user(
    uid: str,
    body: UserPatchIn,
    request: Request,
    admin: User = Depends(_perm),
    db: DbSession = Depends(get_db),
) -> UserRow:
    user = _load_user(db, uid)
    sys_role = _lock_sys_role(db)
    db.refresh(user)
    current = set(db.scalars(select(UserRole.role_id).where(UserRole.user_id == user.id)))
    new_roles = _check_roles(db, body.role_ids) if body.role_ids is not None else None
    if new_roles == current:
        new_roles = None
    new_status = body.status if body.status is not None and body.status != user.status else None

    if user.id == admin.id and (new_roles is not None or new_status is not None):
        raise AppError(409, "SELF_CHANGE", "不能停用自己或修改自己的角色")

    # 去掉一个启用中账号的“系统管理员”或停用它时，确认之后还有别的启用中的系统管理员。
    loses_sys = sys_role.id in current and user.status == "active" and (
        (new_roles is not None and sys_role.id not in new_roles) or new_status == "disabled")
    if loses_sys and not _active_sys_admins(db, sys_role, excluding=user.id):
        raise AppError(409, "LAST_ADMIN", "不能停用或降级最后一个启用中的系统管理员")

    fields: list[str] = []
    detail: dict = {}
    if body.organization is not None:
        change = body.organization
        if change.previous_department_id != user.department_id:
            raise AppError(409, "ORG_CHANGED", "人员归属已发生变化，请刷新后再编辑")
        new_department = org.checked_department(db, change)
        if new_department != user.department_id:
            previous = org.for_user(db, user)
            fields.append("organization")
            detail["previous_organization"] = ({"company_id": str(previous.company_id),
                                               "department_id": str(previous.department_id)} if previous else None)
            detail["organization"] = {"company_id": str(change.company_id), "department_id": str(new_department)}
            user.department_id = new_department
    if body.display_name is not None and body.display_name != user.display_name:
        user.display_name = body.display_name
        fields.append("display_name")
    if new_roles is not None:
        db.execute(delete(UserRole).where(UserRole.user_id == user.id))
        db.add_all(UserRole(user_id=user.id, role_id=rid) for rid in sorted(new_roles))
        fields.append("roles")
        detail["role_ids"] = sorted(new_roles)
    if new_status is not None:
        user.status = new_status
        fields.append("status")
        detail["status"] = new_status
        if new_status == "disabled":
            delete_user_sessions(db, user.id)
            _cancel_active_recoveries(db, user.id, utcnow())
        else:
            user.failed_login_count = 0
            user.locked_until = None
    if fields:
        audit.record(db, "user_update", user_id=admin.id, target_type="user", target_id=str(user.id),
                     detail={"fields": fields, **detail}, ip=client_ip(request))
    db.commit()
    return _rows(db, [user])[0]


@router.post("/users/{uid}/reset-password", status_code=status.HTTP_204_NO_CONTENT)
def reset_password(
    uid: str,
    body: ResetPasswordIn,
    request: Request,
    admin: User = Depends(_perm),
    db: DbSession = Depends(get_db),
) -> Response:
    """内部使用模式：允许账号管理员直接重设临时密码，立即退出旧会话并要求下次登录修改密码。"""
    user = _load_user(db, uid)
    validate_password_strength(body.new_password)
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = True
    user.failed_login_count = 0
    user.locked_until = None
    delete_user_sessions(db, user.id)
    _cancel_active_recoveries(db, user.id, utcnow())
    audit.record(db, "user_update", user_id=admin.id, target_type="user", target_id=str(user.id),
                 detail={"fields": ["password"]}, ip=client_ip(request))
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/users/{uid}/recovery", response_model=AccountRecoveryStateOut)
def get_account_recovery(
    uid: str,
    db: DbSession = Depends(get_db),
) -> AccountRecoveryStateOut:
    """查询目标账号是否已配置本人离线恢复码及当前活跃恢复工单（不暴露任何明文或哈希）。"""
    user = _load_user(db, uid)
    now = utcnow()
    _expire_stale_recoveries(db, user.id, now)
    db.commit()
    has_codes = (
        db.scalar(
            select(func.count())
            .select_from(UserRecoveryCode)
            .where(UserRecoveryCode.user_id == user.id, UserRecoveryCode.used_at.is_(None))
        )
        or 0
    ) > 0
    rec = db.scalars(
        select(AccountRecoveryRequest)
        .where(
            AccountRecoveryRequest.user_id == user.id,
            AccountRecoveryRequest.status.in_(("pending_approval", "ready")),
            AccountRecoveryRequest.expires_at > now,
        )
        .order_by(AccountRecoveryRequest.created_at.desc())
    ).first()
    return AccountRecoveryStateOut(
        has_recovery_codes=has_codes,
        active_recovery=_recovery_out(rec) if rec is not None else None,
    )


@router.post("/users/{uid}/recovery", response_model=AccountRecoveryOut, status_code=status.HTTP_201_CREATED)
def initiate_account_recovery(
    uid: str,
    request: Request,
    body: Optional[AccountRecoveryInitiateIn] = None,
    admin: User = Depends(_perm),
    db: DbSession = Depends(get_db),
) -> AccountRecoveryOut:
    """发起受控账号恢复：立即撤销全部旧会话与设备凭据；无本人核验渠道时按 Q03 策略冻结账号。"""
    user = _load_user(db, uid)
    if user.id == admin.id:
        raise AppError(409, "SELF_RECOVERY_FORBIDDEN", "不能对自己发起账号恢复")

    now = utcnow()
    _expire_stale_recoveries(db, user.id, now)
    existing = db.scalars(
        select(AccountRecoveryRequest)
        .where(
            AccountRecoveryRequest.user_id == user.id,
            AccountRecoveryRequest.status.in_(("pending_approval", "ready")),
            AccountRecoveryRequest.expires_at > now,
        )
        .with_for_update()
    ).first()
    if existing is not None:
        db.commit()
        raise AppError(409, "RECOVERY_ALREADY_ACTIVE", "该账号已有进行中的恢复申请，请先处理或撤销后再试")

    reason = (body.reason.strip() if body and body.reason else None) or None
    has_codes = (
        db.scalar(
            select(func.count())
            .select_from(UserRecoveryCode)
            .where(UserRecoveryCode.user_id == user.id, UserRecoveryCode.used_at.is_(None))
        )
        or 0
    ) > 0

    if not has_codes:
        # 无本人独立核验渠道：按 Q03 最严默认安全策略仅冻结账号并吊销全部旧会话与设备凭据，绝不签发临时密码
        sys_role = _lock_sys_role(db)
        db.refresh(user)
        current_roles = set(db.scalars(select(UserRole.role_id).where(UserRole.user_id == user.id)))
        if sys_role.id in current_roles and user.status == "active" and not _active_sys_admins(db, sys_role, excluding=user.id):
            raise AppError(409, "LAST_ADMIN", "不能冻结最后一个启用中的系统管理员")
        user.status = "disabled"
        user.updated_at = now
        delete_user_sessions(db, user.id)
        rec = AccountRecoveryRequest(
            user_id=user.id,
            status="frozen_no_channel",
            initiator_id=admin.id,
            reason=reason,
            created_at=now,
            expires_at=now,
            updated_at=now,
        )
        db.add(rec)
        db.flush()
        audit.record(
            db,
            "account_recovery_frozen",
            user_id=admin.id,
            target_type="user",
            target_id=str(user.id),
            detail={"recovery_id": str(rec.id), "reason_code": "no_verification_channel"},
            ip=client_ip(request),
        )
        db.commit()
        return _recovery_out(
            rec,
            account_frozen=True,
            message="该账号未设置本人应急恢复码，已冻结账号并撤销全部旧会话与设备，请转线下核验处理",
        )

    if user.status != "active":
        raise AppError(409, "ACCOUNT_DISABLED", "账号已停用，请先按流程确认后再启用")

    # 立即撤销全部既有会话与设备凭据（冻结原登录态），创建待独立审批的恢复工单
    delete_user_sessions(db, user.id)
    rec = AccountRecoveryRequest(
        user_id=user.id,
        status="pending_approval",
        initiator_id=admin.id,
        reason=reason,
        created_at=now,
        expires_at=now + RECOVERY_APPROVAL_TTL,
        updated_at=now,
    )
    db.add(rec)
    db.flush()
    audit.record(
        db,
        "account_recovery_initiated",
        user_id=admin.id,
        target_type="user",
        target_id=str(user.id),
        detail={"recovery_id": str(rec.id), "status": rec.status},
        ip=client_ip(request),
    )
    db.commit()
    return _recovery_out(
        rec,
        message="已撤销该账号全部在线会话，请由另一名管理员审批后由本人凭离线恢复码完成改密",
    )


@router.post("/users/{uid}/recovery/{rid}/approve", response_model=AccountRecoveryOut)
def approve_account_recovery(
    uid: str,
    rid: str,
    request: Request,
    admin: User = Depends(_perm),
    db: DbSession = Depends(get_db),
) -> AccountRecoveryOut:
    """独立审批人批准恢复工单（严格禁止同人自批），开启 15 分钟短时本人恢复窗口。"""
    user = _load_user(db, uid)
    rec = _load_recovery(db, user.id, rid)
    now = utcnow()

    if rec.status != "pending_approval":
        raise AppError(409, "RECOVERY_NOT_PENDING", "该恢复申请当前不处于待审批状态")
    if rec.expires_at <= now:
        rec.status = "expired"
        rec.updated_at = now
        db.commit()
        raise AppError(409, "RECOVERY_EXPIRED", "恢复申请已过期，请重新发起")
    if rec.initiator_id == admin.id or user.id == admin.id:
        audit.record(
            db,
            "recovery_self_approve_blocked",
            user_id=admin.id,
            target_type="user",
            target_id=str(user.id),
            detail={"recovery_id": str(rec.id)},
            ip=client_ip(request),
        )
        db.commit()
        raise AppError(409, "SELF_APPROVAL_FORBIDDEN", "禁止同人自批，须由另一名账号管理员审批")
    if user.status != "active":
        rec.status = "cancelled"
        rec.updated_at = now
        db.commit()
        raise AppError(409, "ACCOUNT_DISABLED", "账号已停用，恢复申请已自动作废")

    has_codes = (
        db.scalar(
            select(func.count())
            .select_from(UserRecoveryCode)
            .where(UserRecoveryCode.user_id == user.id, UserRecoveryCode.used_at.is_(None))
        )
        or 0
    ) > 0
    if not has_codes:
        rec.status = "cancelled"
        rec.updated_at = now
        db.commit()
        raise AppError(409, "NO_RECOVERY_CHANNEL", "该账号已无可用离线恢复码，请转线下核验处理")

    delete_user_sessions(db, user.id)
    rec.status = "ready"
    rec.approver_id = admin.id
    rec.approved_at = now
    rec.expires_at = now + RECOVERY_WINDOW_TTL
    rec.updated_at = now
    audit.record(
        db,
        "account_recovery_approved",
        user_id=admin.id,
        target_type="user",
        target_id=str(user.id),
        detail={"recovery_id": str(rec.id), "window_minutes": int(RECOVERY_WINDOW_TTL.total_seconds() // 60)},
        ip=client_ip(request),
    )
    db.commit()
    return _recovery_out(rec, message="审批已通过，请在 15 分钟内通知本人凭离线恢复码在登录页重设密码")


@router.post("/users/{uid}/recovery/{rid}/reject", response_model=AccountRecoveryOut)
def reject_account_recovery(
    uid: str,
    rid: str,
    request: Request,
    admin: User = Depends(_perm),
    db: DbSession = Depends(get_db),
) -> AccountRecoveryOut:
    """拒绝或撤销进行中的账号恢复申请。"""
    user = _load_user(db, uid)
    rec = _load_recovery(db, user.id, rid)
    now = utcnow()

    if rec.status not in ("pending_approval", "ready"):
        raise AppError(409, "RECOVERY_NOT_ACTIVE", "该恢复申请已结束")
    is_cancel = rec.initiator_id == admin.id
    rec.status = "cancelled" if is_cancel else "rejected"
    if not is_cancel and rec.approver_id is None:
        rec.approver_id = admin.id
    rec.updated_at = now
    audit.record(
        db,
        "account_recovery_cancelled" if is_cancel else "account_recovery_rejected",
        user_id=admin.id,
        target_type="user",
        target_id=str(user.id),
        detail={"recovery_id": str(rec.id), "status": rec.status},
        ip=client_ip(request),
    )
    db.commit()
    return _recovery_out(rec, message="已撤销该恢复申请" if is_cancel else "已拒绝该恢复申请")


@router.post("/users/{uid}/logout", status_code=status.HTTP_204_NO_CONTENT)
def force_logout(uid: str, request: Request, admin: User = Depends(_perm), db: DbSession = Depends(get_db)) -> Response:
    """强制下线：删除此人全部会话（V31-U5F 7.2）。对自己用时保留当前会话。"""
    user = _load_user(db, uid)
    keep = request.state.auth.session.token_hash if user.id == admin.id else None
    delete_user_sessions(db, user.id, keep_token_hash=keep)
    audit.record(db, "session_end", user_id=admin.id, target_type="user", target_id=str(user.id),
                 detail={"scope": "forced"}, ip=client_ip(request))
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/users/{uid}/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def kick_session(
    uid: str,
    session_id: str,
    request: Request,
    admin: User = Depends(_perm),
    db: DbSession = Depends(get_db),
) -> Response:
    """单设备踢出：若关联桌面设备会话则连带删除 DeviceSession，防止自动免密恢复。"""
    user = _load_user(db, uid)
    try:
        sid = uuid.UUID(session_id)
    except ValueError:
        raise NotFoundError("SESSION_NOT_FOUND", "在线会话不存在") from None
    row = db.scalar(select(UserSession).where(UserSession.id == sid, UserSession.user_id == user.id))
    if row is None:
        raise NotFoundError("SESSION_NOT_FOUND", "在线会话不存在")
    current = request.state.auth.session
    if row.token_hash == current.token_hash or (
        row.device_session_id is not None and row.device_session_id == current.device_session_id
    ):
        raise AppError(409, "SELF_SESSION_KICK", "不能下线自己当前正在使用的会话")
    kind = "windows" if row.device_session_id is not None else "web"
    if row.device_session_id is not None:
        delete_device_session(db, row.device_session_id)
    else:
        db.delete(row)
    audit.record(
        db,
        "admin_kick_session",
        user_id=admin.id,
        target_type="user",
        target_id=str(user.id),
        detail={"session_id": str(sid), "kind": kind},
        ip=client_ip(request),
    )
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---- 角色 ----

class PermissionOut(BaseModel):
    code: str
    name: str
    group: str


class RoleRow(BaseModel):
    id: int
    name: str
    builtin: Optional[str]
    permissions: list[str]
    users: int


class RoleList(BaseModel):
    items: list[RoleRow]
    permissions: list[PermissionOut]


class RoleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Text30
    permissions: list[str] = Field(max_length=len(P.CODES))

    @field_validator("permissions")
    @classmethod
    def _known(cls, v: list[str]) -> list[str]:
        if any(code not in P.CODES for code in v):
            raise ValueError("unknown permission")
        return [code for code in P.CODES if code in v]


def _role_rows(db: DbSession) -> list[RoleRow]:
    counts = dict(db.execute(select(UserRole.role_id, func.count()).group_by(UserRole.role_id)).all())
    return [RoleRow(id=r.id, name=r.name, builtin=r.builtin, permissions=list(r.permissions), users=counts.get(r.id, 0))
            for r in db.scalars(select(Role).order_by(Role.builtin.is_(None), Role.id))]


def _load_role(db: DbSession, rid: int) -> Role:
    role = db.get(Role, rid)
    if role is None:
        raise NotFoundError("ROLE_NOT_FOUND", "角色不存在")
    return role


def _name_taken(db: DbSession, name: str, rid: int | None = None) -> None:
    stmt = select(Role.id).where(Role.name == name)
    if rid is not None:
        stmt = stmt.where(Role.id != rid)
    if db.scalar(stmt) is not None:
        raise AppError(409, "ROLE_EXISTS", "角色名称已存在")


@router.get("/roles", response_model=RoleList)
def list_roles(db: DbSession = Depends(get_db)) -> RoleList:
    P.ensure_builtin_roles(db)
    db.commit()
    return RoleList(items=_role_rows(db),
                    permissions=[PermissionOut(code=c, name=n, group=g) for c, n, g in P.PERMISSIONS])


@router.post("/roles", response_model=RoleRow, status_code=status.HTTP_201_CREATED)
def create_role(body: RoleIn, request: Request, admin: User = Depends(_perm), db: DbSession = Depends(get_db)) -> RoleRow:
    _name_taken(db, body.name)
    now = utcnow()
    role = Role(name=body.name, permissions=body.permissions, created_at=now, updated_at=now)
    db.add(role)
    db.flush()
    audit.record(db, "role_create", user_id=admin.id, target_type="role", target_id=str(role.id),
                 detail={"permissions": body.permissions}, ip=client_ip(request))
    db.commit()
    return next(r for r in _role_rows(db) if r.id == role.id)


@router.put("/roles/{rid}", response_model=RoleRow)
def update_role(rid: int, body: RoleIn, request: Request, admin: User = Depends(_perm),
                db: DbSession = Depends(get_db)) -> RoleRow:
    if _lock_sys_role(db).id == rid and "sys.accounts" not in body.permissions:
        raise AppError(409, "SYS_ROLE_KEEPS_ACCOUNTS", "“系统管理员”必须保留“账号与角色”权限，否则没有人能管理账号")
    role = _load_role(db, rid)
    _name_taken(db, body.name, rid)
    role.name, role.permissions, role.updated_at = body.name, body.permissions, utcnow()
    audit.record(db, "role_update", user_id=admin.id, target_type="role", target_id=str(role.id),
                 detail={"permissions": body.permissions}, ip=client_ip(request))
    db.commit()
    return next(r for r in _role_rows(db) if r.id == role.id)


@router.delete("/roles/{rid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_role(rid: int, request: Request, admin: User = Depends(_perm), db: DbSession = Depends(get_db)) -> Response:
    role = _load_role(db, rid)
    if role.builtin is not None:
        raise AppError(409, "ROLE_BUILTIN", "内置角色不能删除，可以改名或调整权限")
    used = db.scalar(select(func.count()).select_from(UserRole).where(UserRole.role_id == rid)) or 0
    if used:
        raise AppError(409, "ROLE_IN_USE", f"还有 {used} 个账号使用该角色，先在账号里改掉再删除")
    db.delete(role)
    audit.record(db, "role_delete", user_id=admin.id, target_type="role", target_id=str(rid), ip=client_ip(request))
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
