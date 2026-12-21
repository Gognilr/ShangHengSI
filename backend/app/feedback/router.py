"""快捷 BUG / 功能需求反馈接口（V3261213-03）。

- 用户侧：提交（含最多 5 张截图，复用 image_store）、查看本人历史（绝不返回 admin_note）、标记回复已读、鉴权下载截图。
- 管理侧（复用 sys.ops）：多条件筛选与状态统计、更新状态/公开回复/内部备注，写脱敏审计日志 feedback_updated。
- 日志绝不输出反馈正文、回复或备注内容。
"""
import re
import uuid
from datetime import date, datetime, time, timedelta
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.admin import organization as org
from app.audit import service as audit
from app.db.base import utcnow
from app.db.models import (
    DeviceSession,
    FEEDBACK_CATEGORIES,
    FEEDBACK_STATUSES,
    User,
    UserFeedback,
    UserFeedbackImage,
)
from app.db.session import get_db
from app.files import image_store
from app.security.errors import AppError
from app.security.permissions import permissions_of, require
from app.security.sessions import AuthContext, client_ip, require_auth

router = APIRouter()
_ops = require("sys.ops")

_TZ_SH = ZoneInfo("Asia/Shanghai")
_SAFE_ROUTE_RE = re.compile(r"^/[A-Za-z0-9._~:/@!$&'()*+,;=%-]{0,199}$")
_MAX_UA_LEN = 240
_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "off"})

FeedbackCategory = Literal["bug", "feature"]
FeedbackStatus = Literal["open", "in_progress", "resolved", "wontfix"]


class FeedbackDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    category: FeedbackCategory
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=2000)
    include_context: bool = True
    route: Optional[str] = Field(default=None, max_length=500)


class FeedbackPatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Optional[FeedbackStatus] = None
    admin_reply: Optional[str] = Field(default=None, max_length=2000)
    admin_note: Optional[str] = Field(default=None, max_length=2000)


class FeedbackImageOut(BaseModel):
    id: uuid.UUID
    width: int
    height: int
    size_bytes: int
    url: str


class FeedbackContextOut(BaseModel):
    route: Optional[str] = None
    client_kind: Optional[Literal["web", "windows"]] = None
    client_version: Optional[str] = None
    user_agent: Optional[str] = None


class UserFeedbackOut(BaseModel):
    """普通用户视图：严格不含 admin_note 与内部处理人隐私。"""

    id: uuid.UUID
    category: FeedbackCategory
    title: str
    description: str
    status: FeedbackStatus
    context_json: Optional[FeedbackContextOut] = None
    admin_reply: Optional[str] = None
    replied_at: Optional[datetime] = None
    user_read_reply_at: Optional[datetime] = None
    has_unread_reply: bool
    images: list[FeedbackImageOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class UserFeedbackListOut(BaseModel):
    items: list[UserFeedbackOut]
    total: int
    page: int
    page_size: int


class AdminFeedbackItem(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    username: str
    display_name: str
    company_name: Optional[str] = None
    department_name: Optional[str] = None
    category: FeedbackCategory
    title: str
    description: str
    status: FeedbackStatus
    context_json: Optional[FeedbackContextOut] = None
    admin_reply: Optional[str] = None
    admin_note: Optional[str] = None
    handled_by: Optional[uuid.UUID] = None
    handled_by_name: Optional[str] = None
    replied_at: Optional[datetime] = None
    user_read_reply_at: Optional[datetime] = None
    images: list[FeedbackImageOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class FeedbackCounts(BaseModel):
    open: int = 0
    in_progress: int = 0
    resolved: int = 0
    wontfix: int = 0
    total: int = 0


class AdminFeedbackListOut(BaseModel):
    items: list[AdminFeedbackItem]
    counts: FeedbackCounts
    total: int
    page: int
    page_size: int


def _has_unread_reply(row: UserFeedback) -> bool:
    return row.replied_at is not None and (
        row.user_read_reply_at is None or row.user_read_reply_at < row.replied_at
    )


def has_unread_feedback_reply(db: Session, user_id: uuid.UUID) -> bool:
    """供心跳接口复用：检查用户是否存在未读的管理员回复。"""
    return bool(
        db.scalar(
            select(
                exists().where(
                    UserFeedback.user_id == user_id,
                    UserFeedback.replied_at.is_not(None),
                    or_(
                        UserFeedback.user_read_reply_at.is_(None),
                        UserFeedback.user_read_reply_at < UserFeedback.replied_at,
                    ),
                )
            )
        )
    )


def open_feedback_count(db: Session) -> int:
    """供心跳接口复用（仅 sys.ops 管理员）：返回待处理反馈数量。"""
    return int(
        db.scalar(
            select(func.count()).select_from(UserFeedback).where(UserFeedback.status == "open")
        )
        or 0
    )


def _sanitize_route(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned.startswith("//") or "\\" in cleaned:
        return None
    # 剥离 query 与 hash，避免带出敏感查询参数
    cleaned = cleaned.split("?", 1)[0].split("#", 1)[0]
    if not cleaned.startswith("/") or not _SAFE_ROUTE_RE.fullmatch(cleaned):
        return None
    return cleaned[:200]


def _build_context(
    request: Request,
    ctx: AuthContext,
    db: Session,
    include_context: bool,
    route: str | None,
) -> dict | None:
    if not include_context:
        return None
    client_kind: Literal["web", "windows"] = (
        "windows" if ctx.session.device_session_id is not None else "web"
    )
    client_version: str | None = None
    if ctx.session.device_session_id is not None:
        ds = db.get(DeviceSession, ctx.session.device_session_id)
        if ds is not None and ds.client_version:
            client_version = ds.client_version[:40]
    ua_raw = (request.headers.get("user-agent") or "").strip()
    user_agent = ua_raw[:_MAX_UA_LEN] if ua_raw else None
    return {
        "route": _sanitize_route(route),
        "client_kind": client_kind,
        "client_version": client_version,
        "user_agent": user_agent,
    }


def _image_out(feedback_id: uuid.UUID, img: UserFeedbackImage) -> FeedbackImageOut:
    return FeedbackImageOut(
        id=img.id,
        width=img.width,
        height=img.height,
        size_bytes=img.size_bytes,
        url=f"/api/v1/feedback/{feedback_id}/images/{img.id}",
    )


def _load_images(db: Session, feedback_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[UserFeedbackImage]]:
    if not feedback_ids:
        return {}
    rows = db.scalars(
        select(UserFeedbackImage)
        .where(
            UserFeedbackImage.feedback_id.in_(feedback_ids),
            UserFeedbackImage.expires_at > utcnow(),
        )
        .order_by(UserFeedbackImage.sort_order.asc(), UserFeedbackImage.created_at.asc())
    )
    grouped: dict[uuid.UUID, list[UserFeedbackImage]] = {}
    for img in rows:
        grouped.setdefault(img.feedback_id, []).append(img)
    return grouped


def _context_out(data: dict | None) -> FeedbackContextOut | None:
    if not isinstance(data, dict):
        return None
    kind = data.get("client_kind")
    return FeedbackContextOut(
        route=data.get("route") if isinstance(data.get("route"), str) else None,
        client_kind=kind if kind in ("web", "windows") else None,
        client_version=data.get("client_version") if isinstance(data.get("client_version"), str) else None,
        user_agent=data.get("user_agent") if isinstance(data.get("user_agent"), str) else None,
    )


def _to_user_out(row: UserFeedback, imgs: list[UserFeedbackImage]) -> UserFeedbackOut:
    return UserFeedbackOut(
        id=row.id,
        category=row.category,  # type: ignore[arg-type]
        title=row.title,
        description=row.description,
        status=row.status,  # type: ignore[arg-type]
        context_json=_context_out(row.context_json),
        admin_reply=row.admin_reply,
        replied_at=row.replied_at,
        user_read_reply_at=row.user_read_reply_at,
        has_unread_reply=_has_unread_reply(row),
        images=[_image_out(row.id, img) for img in imgs],
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_admin_items(db: Session, rows: list[UserFeedback]) -> list[AdminFeedbackItem]:
    if not rows:
        return []
    fb_ids = [r.id for r in rows]
    grouped_imgs = _load_images(db, fb_ids)
    user_ids = {r.user_id for r in rows} | {r.handled_by for r in rows if r.handled_by is not None}
    users = {u.id: u for u in db.scalars(select(User).where(User.id.in_(user_ids)))}
    dept_ids = {u.department_id for u in users.values() if u.department_id is not None}
    by_dept = org.assignments(db, dept_ids) if dept_ids else {}

    items: list[AdminFeedbackItem] = []
    for r in rows:
        author = users.get(r.user_id)
        handler = users.get(r.handled_by) if r.handled_by else None
        assignment = by_dept.get(author.department_id) if author and author.department_id else None
        items.append(
            AdminFeedbackItem(
                id=r.id,
                user_id=r.user_id,
                username=author.username if author else "",
                display_name=author.display_name if author else "已注销账号",
                company_name=assignment.company_name if assignment else None,
                department_name=assignment.department_name if assignment else None,
                category=r.category,  # type: ignore[arg-type]
                title=r.title,
                description=r.description,
                status=r.status,  # type: ignore[arg-type]
                context_json=_context_out(r.context_json),
                admin_reply=r.admin_reply,
                admin_note=r.admin_note,
                handled_by=r.handled_by,
                handled_by_name=handler.display_name if handler else None,
                replied_at=r.replied_at,
                user_read_reply_at=r.user_read_reply_at,
                images=[_image_out(r.id, img) for img in grouped_imgs.get(r.id, [])],
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
        )
    return items


def _parse_bool(val: object, default: bool = True) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    text = str(val).strip().lower()
    if text in _TRUE_STRINGS:
        return True
    if text in _FALSE_STRINGS:
        return False
    return default


async def _parse_feedback_form(request: Request) -> tuple[FeedbackDraft, list[bytes]]:
    content_type = (request.headers.get("content-type") or "").lower()
    if not content_type.startswith("multipart/form-data"):
        raise AppError(400, "FEEDBACK_INVALID", "请使用表单格式提交反馈")
    form = await request.form()
    try:
        draft = FeedbackDraft.model_validate(
            {
                "category": form.get("category"),
                "title": form.get("title"),
                "description": form.get("description"),
                "include_context": _parse_bool(form.get("include_context"), True),
                "route": form.get("route") if isinstance(form.get("route"), str) else None,
            }
        )
    except ValidationError as exc:
        raise AppError(400, "FEEDBACK_INVALID", "请检查反馈类型、标题（1–100 字）与说明（1–2000 字）") from exc

    files = [item for item in form.getlist("images") if isinstance(item, UploadFile)]
    if len(files) > image_store.MAX_IMAGES_PER_RECORD:
        raise AppError(400, "TOO_MANY_IMAGES", f"每条反馈最多附加 {image_store.MAX_IMAGES_PER_RECORD} 张截图")
    raw_images: list[bytes] = []
    for upload in files:
        data = await upload.read(image_store.MAX_IMAGE_BYTES + 1)
        if len(data) > image_store.MAX_IMAGE_BYTES:
            raise AppError(413, "IMAGE_TOO_LARGE", "单张截图不能超过 5 MB")
        raw_images.append(data)
    return draft, raw_images


def _parse_sh_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise AppError(400, "INVALID_DATE", "日期格式应为 YYYY-MM-DD") from exc


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.post("/feedback", response_model=UserFeedbackOut, status_code=status.HTTP_201_CREATED)
async def submit_feedback(
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    db: Session = Depends(get_db),
) -> UserFeedbackOut:
    draft, raw_images = await _parse_feedback_form(request)
    now = utcnow()
    context_data = _build_context(request, ctx, db, draft.include_context, draft.route)
    row = UserFeedback(
        id=uuid.uuid4(),
        user_id=ctx.user.id,
        category=draft.category,
        title=draft.title,
        description=draft.description,
        status="open",
        context_json=context_data,
        created_at=now,
        updated_at=now,
    )
    saved_paths: list[str] = []
    try:
        db.add(row)
        db.flush()
        for idx, raw in enumerate(raw_images):
            stored = image_store.save_image("feedbacks", row.id, raw, now=now)
            saved_paths.append(stored.storage_path)
            db.add(
                UserFeedbackImage(
                    id=stored.id,
                    feedback_id=row.id,
                    sort_order=idx,
                    content_type=stored.content_type,
                    size_bytes=stored.size_bytes,
                    width=stored.width,
                    height=stored.height,
                    storage_path=stored.storage_path,
                    created_at=now,
                    expires_at=stored.expires_at,
                )
            )
        db.flush()
        imgs = _load_images(db, [row.id]).get(row.id, [])
        out = _to_user_out(row, imgs)
        db.commit()
        return out
    except BaseException:
        db.rollback()
        for path in saved_paths:
            try:
                image_store.delete_image(path)
            except Exception:
                pass
        raise


@router.get("/feedback/mine", response_model=UserFeedbackListOut)
def list_my_feedback(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    ctx: AuthContext = Depends(require_auth),
    db: Session = Depends(get_db),
) -> UserFeedbackListOut:
    cond = UserFeedback.user_id == ctx.user.id
    total = int(db.scalar(select(func.count()).select_from(UserFeedback).where(cond)) or 0)
    rows = list(
        db.scalars(
            select(UserFeedback)
            .where(cond)
            .order_by(UserFeedback.created_at.desc(), UserFeedback.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    grouped_imgs = _load_images(db, [r.id for r in rows])
    return UserFeedbackListOut(
        items=[_to_user_out(r, grouped_imgs.get(r.id, [])) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/feedback/{feedback_id}/read-reply", status_code=status.HTTP_204_NO_CONTENT)
def mark_reply_read(
    feedback_id: uuid.UUID,
    ctx: AuthContext = Depends(require_auth),
    db: Session = Depends(get_db),
) -> Response:
    row = db.scalar(
        select(UserFeedback).where(
            UserFeedback.id == feedback_id,
            UserFeedback.user_id == ctx.user.id,
        )
    )
    if row is None:
        raise AppError(404, "FEEDBACK_MISSING", "反馈记录不存在")
    row.user_read_reply_at = utcnow()
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/feedback/{feedback_id}/images/{image_id}")
def get_feedback_image(
    feedback_id: uuid.UUID,
    image_id: uuid.UUID,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    db: Session = Depends(get_db),
):
    fb = db.get(UserFeedback, feedback_id)
    if fb is None:
        raise AppError(404, "IMAGE_MISSING", "图片不存在或已过期")
    if fb.user_id != ctx.user.id and "sys.ops" not in permissions_of(request, db, ctx):
        raise AppError(404, "IMAGE_MISSING", "图片不存在或已过期")
    img = db.scalar(
        select(UserFeedbackImage).where(
            UserFeedbackImage.id == image_id,
            UserFeedbackImage.feedback_id == feedback_id,
            UserFeedbackImage.expires_at > utcnow(),
        )
    )
    if img is None:
        raise AppError(404, "IMAGE_MISSING", "图片不存在或已过期")
    return image_store.stream_image(img.storage_path, img.content_type)


@router.get("/admin/feedback", response_model=AdminFeedbackListOut)
def list_admin_feedback(
    category: Optional[str] = Query(None),
    fb_status: Optional[str] = Query(None, alias="status"),
    user_id: Optional[uuid.UUID] = Query(None),
    q: Optional[str] = Query(None, max_length=100),
    date_from: Optional[str] = Query(None, alias="from"),
    date_to: Optional[str] = Query(None, alias="to"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    _admin: User = Depends(_ops),
    db: Session = Depends(get_db),
) -> AdminFeedbackListOut:
    conditions = []
    if category:
        if category not in FEEDBACK_CATEGORIES:
            raise AppError(400, "INVALID_CATEGORY", "不支持的反馈类型")
        conditions.append(UserFeedback.category == category)
    if fb_status:
        if fb_status not in FEEDBACK_STATUSES:
            raise AppError(400, "INVALID_STATUS", "不支持的反馈状态")
        conditions.append(UserFeedback.status == fb_status)
    if user_id is not None:
        conditions.append(UserFeedback.user_id == user_id)
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip())}%"
        conditions.append(
            or_(
                UserFeedback.title.ilike(pattern, escape="\\"),
                UserFeedback.description.ilike(pattern, escape="\\"),
            )
        )
    d_from = _parse_sh_date(date_from)
    if d_from is not None:
        start_dt = datetime.combine(d_from, time.min, tzinfo=_TZ_SH)
        conditions.append(UserFeedback.created_at >= start_dt)
    d_to = _parse_sh_date(date_to)
    if d_to is not None:
        end_dt = datetime.combine(d_to + timedelta(days=1), time.min, tzinfo=_TZ_SH)
        conditions.append(UserFeedback.created_at < end_dt)

    where_clause = and_(*conditions) if conditions else None
    count_stmt = select(func.count()).select_from(UserFeedback)
    list_stmt = select(UserFeedback).order_by(UserFeedback.created_at.desc(), UserFeedback.id.desc())
    if where_clause is not None:
        count_stmt = count_stmt.where(where_clause)
        list_stmt = list_stmt.where(where_clause)
    total = int(db.scalar(count_stmt) or 0)
    rows = list(db.scalars(list_stmt.offset((page - 1) * page_size).limit(page_size)))

    raw_counts = dict(
        db.execute(select(UserFeedback.status, func.count()).group_by(UserFeedback.status)).all()
    )
    counts = FeedbackCounts(
        open=int(raw_counts.get("open", 0)),
        in_progress=int(raw_counts.get("in_progress", 0)),
        resolved=int(raw_counts.get("resolved", 0)),
        wontfix=int(raw_counts.get("wontfix", 0)),
        total=int(sum(raw_counts.values())),
    )
    return AdminFeedbackListOut(
        items=_to_admin_items(db, rows),
        counts=counts,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.patch("/admin/feedback/{feedback_id}", response_model=AdminFeedbackItem)
def update_admin_feedback(
    feedback_id: uuid.UUID,
    body: FeedbackPatchIn,
    request: Request,
    admin: User = Depends(_ops),
    db: Session = Depends(get_db),
) -> AdminFeedbackItem:
    fb = db.get(UserFeedback, feedback_id)
    if fb is None:
        raise AppError(404, "FEEDBACK_MISSING", "反馈记录不存在")

    now = utcnow()
    changed: list[str] = []
    if "status" in body.model_fields_set and body.status is not None and body.status != fb.status:
        fb.status = body.status
        changed.append("status")

    if "admin_reply" in body.model_fields_set:
        new_reply = body.admin_reply.strip() if body.admin_reply else None
        if not new_reply:
            new_reply = None
        if new_reply != fb.admin_reply:
            fb.admin_reply = new_reply
            fb.replied_at = now if new_reply is not None else None
            changed.append("admin_reply")

    if "admin_note" in body.model_fields_set:
        new_note = body.admin_note.strip() if body.admin_note else None
        if not new_note:
            new_note = None
        if new_note != fb.admin_note:
            fb.admin_note = new_note
            changed.append("admin_note")

    if changed:
        fb.handled_by = admin.id
        fb.updated_at = now
        # 审计日志仅记录变更字段名与新状态，绝不写入正文、回复或备注
        audit.record(
            db,
            "feedback_updated",
            user_id=admin.id,
            target_type="feedback",
            target_id=str(fb.id),
            ip=client_ip(request),
            detail={"changed_fields": changed, "status": fb.status},
        )
        db.commit()
        db.refresh(fb)
    return _to_admin_items(db, [fb])[0]
