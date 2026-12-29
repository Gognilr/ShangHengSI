"""局域网远程协助接口：/api/v1/assist/*（SI-02A）。"""
import uuid
from contextlib import contextmanager
from typing import Iterator, Optional

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.orm import Session as DbSession

from app.assist import service as svc
from app.assist.notify import notifier
from app.assist.schemas import (
    AssistAuditPageOut,
    AssistDeviceListOut,
    AssistSessionOut,
    CreateSessionIn,
    DeviceConfirmIn,
    DeviceConfirmOut,
    PresenceIn,
    PresenceOut,
    SessionDecisionIn,
    SessionEndIn,
    SessionHeartbeatIn,
    SessionHeartbeatOut,
)
from app.db.session import get_db
from app.security import permissions as P
from app.security.sessions import AuthContext, client_ip, extract_bearer_token, require_auth

router = APIRouter(prefix="/assist")
_audit_perm = P.require("sys.audit")


@contextmanager
def _short_db(request: Request) -> Iterator[DbSession]:
    """短生命周期数据库连接（兼容测试 dependency_overrides），确保长轮询等待期不占连接。"""
    provider = request.app.dependency_overrides.get(get_db, get_db)
    gen = provider()
    db = next(gen)
    try:
        yield db
    finally:
        try:
            next(gen)
        except StopIteration:
            pass


@router.post("/presence", response_model=PresenceOut)
def post_presence(body: PresenceIn, request: Request) -> PresenceOut:
    """Rust 后台报到与有界长轮询收件（Bearer 设备令牌，touch=False，等待期间不持有数据库连接）。"""
    observed_ip = client_ip(request)
    with _short_db(request) as db:
        dctx = svc.resolve_assist_device_auth(request, db)
        device_session_id = dctx.device_session.id
        version_before = notifier.snapshot(device_session_id)
        out, notify_ids = svc.report_presence(db, dctx, body, observed_ip)

    if notify_ids:
        notifier.notify(*notify_ids)

    # 已有待决定邀请、活跃会话或刚结束事件时直接返回；否则若请求长轮询则释放 DB 后等待
    has_immediate_event = (
        out.pending_invite is not None
        or out.active_session is not None
        or bool(out.recent_ended)
    )
    if body.wait_seconds > 0 and not has_immediate_event:
        changed = notifier.wait_for_change(device_session_id, version_before, float(body.wait_seconds))
        if changed:
            with _short_db(request) as db:
                out, notify_ids = svc.read_presence_snapshot(db, device_session_id)
            if notify_ids:
                notifier.notify(*notify_ids)

    return out


@router.post("/device/confirm", response_model=DeviceConfirmOut)
def post_device_confirm(
    body: DeviceConfirmIn,
    request: Request,
    db: DbSession = Depends(get_db),
) -> DeviceConfirmOut:
    """管理员原生桌面端对本次发起操作签发 30 秒一次性确认令牌。"""
    dctx = svc.resolve_assist_device_auth(request, db)
    return svc.issue_native_confirm(db, dctx, body, client_ip(request))


@router.get("/devices", response_model=AssistDeviceListOut)
def get_devices(
    username: Optional[str] = Query(default=None, max_length=50),
    ip: Optional[str] = Query(default=None, max_length=64),
    ctx: AuthContext = Depends(require_auth),
    db: DbSession = Depends(get_db),
) -> AssistDeviceListOut:
    """管理端筛选可协助在线设备（按用户名或完整 IP，IP 仅作筛选条件）。"""
    return svc.list_assist_devices(db, ctx, username=username, ip=ip)


@router.post("/sessions", response_model=AssistSessionOut, status_code=status.HTTP_201_CREATED)
def post_session(
    body: CreateSessionIn,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    db: DbSession = Depends(get_db),
) -> AssistSessionOut:
    """管理员发起协助邀请（需交互登录 + CSRF + sys_admin∩sys.accounts + 同设备绑定 + 原生确认）。"""
    out, notify_ids = svc.create_assist_session(db, ctx, body, client_ip(request))
    if notify_ids:
        notifier.notify(*notify_ids)
    return out


@router.get("/sessions/{session_id}", response_model=AssistSessionOut)
def get_session(
    session_id: str,
    request: Request,
    db: DbSession = Depends(get_db),
) -> AssistSessionOut:
    """参与者查询当前协助会话状态（非本人参与返回 404）。"""
    actor_uid, dev_id = svc.resolve_session_actor(request, db)
    out, notify_ids = svc.get_assist_session(db, session_id, actor_user_id=actor_uid, device_session_id=dev_id)
    if notify_ids:
        notifier.notify(*notify_ids)
    return out


@router.post("/sessions/{session_id}/decision", response_model=AssistSessionOut)
def post_decision(
    session_id: str,
    body: SessionDecisionIn,
    request: Request,
    db: DbSession = Depends(get_db),
) -> AssistSessionOut:
    """员工原生端对协助邀请作出决定（拒绝或接受完整申请）。"""
    dctx = svc.resolve_assist_device_auth(request, db)
    out, notify_ids = svc.decide_assist_session(db, dctx, session_id, body, client_ip(request))
    if notify_ids:
        notifier.notify(*notify_ids)
    return out


@router.post("/sessions/{session_id}/heartbeat", response_model=SessionHeartbeatOut)
def post_heartbeat(
    session_id: str,
    body: SessionHeartbeatIn,
    request: Request,
    response: Response,
    db: DbSession = Depends(get_db),
) -> SessionHeartbeatOut:
    """双端原生端续期、上报建连状态与员工收回控制权。"""
    dctx = svc.resolve_assist_device_auth(request, db)
    response.headers["Cache-Control"] = "no-store"
    out, notify_ids = svc.heartbeat_assist_session(db, dctx, session_id, body, client_ip(request))
    if notify_ids:
        notifier.notify(*notify_ids)
    return out


@router.post("/sessions/{session_id}/end", response_model=AssistSessionOut)
def post_end(
    session_id: str,
    body: SessionEndIn,
    request: Request,
    db: DbSession = Depends(get_db),
) -> AssistSessionOut:
    """双端结束协助或管理员撤回邀请（幂等：重复结束只记一次审计）。"""
    actor_uid, dev_id = svc.resolve_session_actor(request, db)
    out, notify_ids = svc.end_assist_session(
        db,
        session_id,
        body,
        actor_user_id=actor_uid,
        device_session_id=dev_id,
        native=extract_bearer_token(request) is not None,
        observed_ip=client_ip(request),
    )
    if notify_ids:
        notifier.notify(*notify_ids)
    return out


@router.get("/audit", response_model=AssistAuditPageOut, dependencies=[Depends(_audit_perm)])
def get_audit(
    user_id: Optional[uuid.UUID] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status", max_length=16),
    page: int = Query(default=1, ge=1, le=100000),
    page_size: int = Query(default=20, ge=1, le=100),
    db: DbSession = Depends(get_db),
) -> AssistAuditPageOut:
    """按会话分页查询远程协助审计记录（复用 sys.audit 权限）。"""
    return svc.list_assist_audit(db, user_id=user_id, status=status_filter, page=page, page_size=page_size)
