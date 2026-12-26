"""登录校验、锁定与改密（SPEC 6.1、6.6、17.1）。

- 连续 5 次密码错误锁定 15 分钟；成功登录清零。锁定期间不校验密码，也不累计次数。
- 用户名不存在与密码错误返回同样的结果，并做一次同样耗时的哈希校验。
- 失败计数在抛出错误前提交，防止并发请求绕过锁定（读用户行时加 FOR UPDATE）。
"""
from datetime import datetime, timedelta
import secrets
import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session as DbSession

from app.audit import service as audit
from app.db.base import utcnow
from app.db.models import AccountRecoveryRequest, User, UserRecoveryCode
from app.security.errors import AppError
from app.security.passwords import (
    dummy_verify,
    hash_password,
    needs_rehash,
    validate_password_strength,
    verify_password,
)
from app.security.sessions import AuthContext, delete_user_sessions

MAX_FAILED_LOGINS = 5
LOCK_DURATION = timedelta(minutes=15)
RECOVERY_CODE_COUNT = 6
RECOVERY_APPROVAL_TTL = timedelta(hours=24)
RECOVERY_WINDOW_TTL = timedelta(minutes=15)
RECOVERY_MAX_ATTEMPTS = 5
# 去除易混淆字符（0/O、1/I/L）的 32 进制字母表，每组 12 位提供 60 bit 熵
_RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _invalid_credentials() -> AppError:
    return AppError(401, "INVALID_CREDENTIALS", "用户名或密码错误")


def authenticate(db: DbSession, username: str, password: str, ip: str | None, *, record_login: bool = True) -> User:
    """校验用户名和密码，成功返回用户（未提交）；失败时记录审计、提交后抛出 401。"""
    user = db.execute(select(User).where(User.username == username).with_for_update()).scalar_one_or_none()
    now = utcnow()

    if user is None:
        dummy_verify(password)
        audit.record(db, "login_failed", detail={"reason": "unknown_user"}, ip=ip)
        db.commit()
        raise _invalid_credentials()

    if user.locked_until is not None and user.locked_until > now:
        audit.record(db, "login_failed", user_id=user.id, detail={"reason": "locked"}, ip=ip)
        db.commit()
        raise AppError(401, "ACCOUNT_LOCKED", "密码错误次数过多，账号已锁定 15 分钟，请稍后再试")

    if not verify_password(user.password_hash, password):
        user.failed_login_count += 1
        reason = "wrong_password"
        if user.failed_login_count >= MAX_FAILED_LOGINS:
            user.locked_until = now + LOCK_DURATION
            user.failed_login_count = 0
            reason = "locked_now"
        audit.record(db, "login_failed", user_id=user.id, detail={"reason": reason}, ip=ip)
        db.commit()
        raise _invalid_credentials()

    if user.status != "active":
        audit.record(db, "login_failed", user_id=user.id, detail={"reason": "disabled"}, ip=ip)
        db.commit()
        raise AppError(401, "ACCOUNT_DISABLED", "账号已停用，请联系管理员")

    user.failed_login_count = 0
    user.locked_until = None
    if record_login:
        user.last_login_at = now
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    return user


def change_password(db: DbSession, ctx: AuthContext, old_password: str, new_password: str, ip: str | None) -> None:
    """修改本人密码。成功后清除“须改密”标记，并让本人的其他会话失效（当前会话保留）。"""
    user = ctx.user
    # 首次登录或被重置须改密时，刚用初始密码登录过，免填原密码（V321Q-36）
    if not user.must_change_password and not verify_password(user.password_hash, old_password):
        raise AppError(422, "WRONG_OLD_PASSWORD", "原密码不正确")
    validate_password_strength(new_password)
    if verify_password(user.password_hash, new_password):
        raise AppError(422, "PASSWORD_UNCHANGED", "新密码不能与原密码相同")
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    # 改密后同步吊销其他浏览器会话及全部旧桌面设备凭据（本端 WebView 会话保留，必要时可重新绑定）
    delete_user_sessions(db, user.id, keep_token_hash=ctx.session.token_hash)
    audit.record(db, "password_change", user_id=user.id, target_type="user", target_id=str(user.id), ip=ip)
    db.commit()


def normalize_recovery_code(raw: str) -> str:
    """规范化恢复码输入：忽略空白与连字符，统一大写。"""
    return "".join(ch for ch in (raw or "").upper() if ch.isalnum())


def _new_recovery_code() -> str:
    raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(12))
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:12]}"


def recovery_code_status(db: DbSession, user_id: uuid.UUID) -> tuple[int, datetime | None]:
    """查询本人尚未使用的应急恢复码数量及最近签发时间。"""
    remaining = db.scalar(
        select(func.count())
        .select_from(UserRecoveryCode)
        .where(UserRecoveryCode.user_id == user_id, UserRecoveryCode.used_at.is_(None))
    ) or 0
    created_at = db.scalar(
        select(func.max(UserRecoveryCode.created_at)).where(UserRecoveryCode.user_id == user_id)
    )
    return int(remaining), created_at


def generate_recovery_codes(
    db: DbSession,
    ctx: AuthContext,
    current_password: str,
    ip: str | None,
) -> tuple[list[str], datetime]:
    """本人验证当前密码后签发 6 组一次性离线恢复码，旧恢复码立即作废，服务端仅存单向哈希。"""
    user = ctx.user
    if not verify_password(user.password_hash, current_password):
        raise AppError(422, "WRONG_OLD_PASSWORD", "当前密码不正确")
    now = utcnow()
    db.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user.id))
    plain_codes = [_new_recovery_code() for _ in range(RECOVERY_CODE_COUNT)]
    for code in plain_codes:
        db.add(
            UserRecoveryCode(
                user_id=user.id,
                code_hash=hash_password(normalize_recovery_code(code)),
                created_at=now,
            )
        )
    audit.record(
        db,
        "recovery_codes_generated",
        user_id=user.id,
        target_type="user",
        target_id=str(user.id),
        detail={"count": RECOVERY_CODE_COUNT},
        ip=ip,
    )
    db.commit()
    return plain_codes, now


def complete_account_recovery(
    db: DbSession,
    username: str,
    recovery_code: str,
    new_password: str,
    ip: str | None,
) -> User:
    """本人在双人审批通过的短时窗口内，凭独立离线恢复码重设密码并撤销全部旧会话与设备凭据。"""
    user = db.execute(select(User).where(User.username == username).with_for_update()).scalar_one_or_none()
    now = utcnow()

    if user is None:
        dummy_verify(recovery_code)
        audit.record(db, "account_recovery_failed", detail={"reason": "unknown_user"}, ip=ip)
        db.commit()
        raise AppError(401, "RECOVERY_INVALID", "账号恢复凭据无效或无有效的恢复申请")

    if user.status != "active":
        dummy_verify(recovery_code)
        audit.record(
            db,
            "account_recovery_failed",
            user_id=user.id,
            target_type="user",
            target_id=str(user.id),
            detail={"reason": "disabled"},
            ip=ip,
        )
        db.commit()
        raise AppError(401, "ACCOUNT_DISABLED", "账号已停用或冻结，请联系管理员按线下流程处理")

    req = db.scalars(
        select(AccountRecoveryRequest)
        .where(
            AccountRecoveryRequest.user_id == user.id,
            AccountRecoveryRequest.status == "ready",
        )
        .order_by(AccountRecoveryRequest.created_at.desc())
        .with_for_update()
    ).first()

    if req is None:
        dummy_verify(recovery_code)
        audit.record(
            db,
            "account_recovery_failed",
            user_id=user.id,
            target_type="user",
            target_id=str(user.id),
            detail={"reason": "no_ready_request"},
            ip=ip,
        )
        db.commit()
        raise AppError(401, "RECOVERY_INVALID", "账号恢复凭据无效或无有效的恢复申请")

    if req.expires_at <= now:
        req.status = "expired"
        req.updated_at = now
        dummy_verify(recovery_code)
        audit.record(
            db,
            "account_recovery_failed",
            user_id=user.id,
            target_type="user",
            target_id=str(user.id),
            detail={"reason": "expired", "recovery_id": str(req.id)},
            ip=ip,
        )
        db.commit()
        raise AppError(401, "RECOVERY_EXPIRED", "恢复申请已过期，请联系管理员重新发起并审批")

    normalized = normalize_recovery_code(recovery_code)
    unused_codes = db.scalars(
        select(UserRecoveryCode)
        .where(UserRecoveryCode.user_id == user.id, UserRecoveryCode.used_at.is_(None))
        .with_for_update()
    ).all()

    matched: UserRecoveryCode | None = None
    if normalized:
        for row in unused_codes:
            if verify_password(row.code_hash, normalized):
                matched = row
                break
    else:
        dummy_verify("invalid")

    if matched is None:
        if not unused_codes:
            dummy_verify(recovery_code)
        req.failed_attempts += 1
        req.updated_at = now
        exhausted = req.failed_attempts >= RECOVERY_MAX_ATTEMPTS
        if exhausted:
            req.status = "expired"
        audit.record(
            db,
            "account_recovery_failed",
            user_id=user.id,
            target_type="user",
            target_id=str(user.id),
            detail={
                "reason": "attempts_exhausted" if exhausted else "invalid_code",
                "recovery_id": str(req.id),
                "attempts": req.failed_attempts,
            },
            ip=ip,
        )
        db.commit()
        raise AppError(
            401,
            "RECOVERY_EXPIRED" if exhausted else "RECOVERY_INVALID",
            "恢复码错误次数过多，本次恢复申请已失效，请重新发起" if exhausted else "恢复码无效或已使用",
        )

    # 身份确认通过后再校验新密码，避免未认证探测原密码是否相同
    validate_password_strength(new_password)
    if verify_password(user.password_hash, new_password):
        raise AppError(422, "PASSWORD_UNCHANGED", "新密码不能与原密码相同")

    matched.used_at = now
    req.status = "completed"
    req.completed_at = now
    req.updated_at = now
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    user.failed_login_count = 0
    user.locked_until = None
    user.updated_at = now
    delete_user_sessions(db, user.id)
    audit.record(
        db,
        "account_recovery_completed",
        user_id=user.id,
        target_type="user",
        target_id=str(user.id),
        detail={"recovery_id": str(req.id)},
        ip=ip,
    )
    db.commit()
    return user
