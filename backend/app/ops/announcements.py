"""由有权管理员发布内网通知（支持附图），并按账号记住已读状态与统计进度。"""
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.audit import service as audit
from app.db.base import utcnow
from app.db.models import (
    AdminAnnouncement,
    AdminAnnouncementImage,
    AdminAnnouncementReceipt,
    User,
)
from app.db.session import get_db
from app.files import image_store
from app.security.errors import AppError
from app.security.permissions import require
from app.security.sessions import AuthContext, client_ip, require_auth

router = APIRouter()
_ops = require("sys.ops")

_ADMIN_LIST_LIMIT = 20


class AnnouncementDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: uuid.UUID
    title: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=2000)


class AnnouncementImageOut(BaseModel):
    id: uuid.UUID
    width: int
    height: int
    size_bytes: int
    url: str


class AnnouncementOut(BaseModel):
    id: uuid.UUID
    title: str
    message: str
    published_at: datetime
    images: list[AnnouncementImageOut] = Field(default_factory=list)


class AdminAnnouncementItem(AnnouncementOut):
    image_count: int
    read_count: int
    total_active_users: int


def _image_out(announcement_id: uuid.UUID, img: AdminAnnouncementImage) -> AnnouncementImageOut:
    return AnnouncementImageOut(
        id=img.id,
        width=img.width,
        height=img.height,
        size_bytes=img.size_bytes,
        url=f"/api/v1/auth/announcements/{announcement_id}/images/{img.id}",
    )


def _load_images(db: Session, announcement_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[AdminAnnouncementImage]]:
    if not announcement_ids:
        return {}
    rows = db.scalars(
        select(AdminAnnouncementImage)
        .where(
            AdminAnnouncementImage.announcement_id.in_(announcement_ids),
            AdminAnnouncementImage.expires_at > utcnow(),
        )
        .order_by(AdminAnnouncementImage.sort_order.asc(), AdminAnnouncementImage.created_at.asc())
    )
    grouped: dict[uuid.UUID, list[AdminAnnouncementImage]] = {}
    for img in rows:
        grouped.setdefault(img.announcement_id, []).append(img)
    return grouped


def _to_out(row: AdminAnnouncement, imgs: list[AdminAnnouncementImage]) -> AnnouncementOut:
    return AnnouncementOut(
        id=row.id,
        title=row.title,
        message=row.message,
        published_at=row.published_at,
        images=[_image_out(row.id, img) for img in imgs],
    )


async def _parse_announcement_request(request: Request) -> tuple[AnnouncementDraft, list[bytes]]:
    content_type = (request.headers.get("content-type") or "").lower()
    raw_images: list[bytes] = []
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        try:
            draft = AnnouncementDraft.model_validate(
                {
                    "id": form.get("id"),
                    "title": form.get("title"),
                    "message": form.get("message"),
                }
            )
        except ValidationError as exc:
            raise AppError(400, "ANNOUNCEMENT_INVALID", "请检查通知编号、标题与正文") from exc
        files = [item for item in form.getlist("images") if isinstance(item, UploadFile)]
        if len(files) > image_store.MAX_IMAGES_PER_RECORD:
            raise AppError(400, "TOO_MANY_IMAGES", f"每条通知最多附加 {image_store.MAX_IMAGES_PER_RECORD} 张图片")
        for upload in files:
            data = await upload.read(image_store.MAX_IMAGE_BYTES + 1)
            if len(data) > image_store.MAX_IMAGE_BYTES:
                raise AppError(413, "IMAGE_TOO_LARGE", "单张图片不能超过 5 MB")
            raw_images.append(data)
        return draft, raw_images

    try:
        payload = await request.json()
    except ValueError as exc:
        raise AppError(400, "ANNOUNCEMENT_INVALID", "请求体格式不正确") from exc
    try:
        draft = AnnouncementDraft.model_validate(payload)
    except ValidationError as exc:
        raise AppError(400, "ANNOUNCEMENT_INVALID", "请检查通知编号、标题与正文") from exc
    return draft, raw_images


@router.post("/admin/ops/announcements", status_code=201)
async def announce(
    request: Request,
    user: User = Depends(_ops),
    db: Session = Depends(get_db),
) -> AnnouncementOut:
    draft, raw_images = await _parse_announcement_request(request)
    inserted = db.scalar(
        insert(AdminAnnouncement)
        .values(id=draft.id, title=draft.title, message=draft.message)
        .on_conflict_do_nothing()
        .returning(AdminAnnouncement.id)
    )
    row = db.get(AdminAnnouncement, draft.id)
    if row is None or row.title != draft.title or row.message != draft.message:
        db.rollback()
        raise AppError(409, "ANNOUNCEMENT_CONFLICT", "发布编号已使用，请重新填写通知")

    saved_paths: list[str] = []
    if inserted is not None:
        now = utcnow()
        try:
            for idx, raw in enumerate(raw_images):
                stored = image_store.save_image("announcements", row.id, raw, now=now)
                saved_paths.append(stored.storage_path)
                db.add(
                    AdminAnnouncementImage(
                        id=stored.id,
                        announcement_id=row.id,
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
            audit.record(
                db,
                "ops_announcement_published",
                user_id=user.id,
                target_type="announcement",
                target_id=str(row.id),
                ip=client_ip(request),
                detail={"image_count": len(saved_paths)},
            )
            db.flush()
            imgs = _load_images(db, [row.id]).get(row.id, [])
            result = _to_out(row, imgs)
            db.commit()
            return result
        except BaseException:
            db.rollback()
            for path in saved_paths:
                try:
                    image_store.delete_image(path)
                except Exception:
                    pass
            raise

    imgs = _load_images(db, [row.id]).get(row.id, [])
    result = _to_out(row, imgs)
    db.commit()
    return result


@router.get("/admin/ops/announcements")
def list_announcements(
    _user: User = Depends(_ops),
    db: Session = Depends(get_db),
) -> list[AdminAnnouncementItem]:
    rows = list(
        db.scalars(
            select(AdminAnnouncement)
            .order_by(AdminAnnouncement.published_at.desc(), AdminAnnouncement.id.desc())
            .limit(_ADMIN_LIST_LIMIT)
        )
    )
    if not rows:
        return []
    ids = [r.id for r in rows]
    grouped_imgs = _load_images(db, ids)
    read_counts = dict(
        db.execute(
            select(AdminAnnouncementReceipt.announcement_id, func.count())
            .where(AdminAnnouncementReceipt.announcement_id.in_(ids))
            .group_by(AdminAnnouncementReceipt.announcement_id)
        ).all()
    )
    total_active = int(
        db.scalar(select(func.count()).select_from(User).where(User.status == "active")) or 0
    )
    return [
        AdminAnnouncementItem(
            id=row.id,
            title=row.title,
            message=row.message,
            published_at=row.published_at,
            images=[_image_out(row.id, img) for img in grouped_imgs.get(row.id, [])],
            image_count=len(grouped_imgs.get(row.id, [])),
            read_count=int(read_counts.get(row.id, 0)),
            total_active_users=total_active,
        )
        for row in rows
    ]


@router.get("/auth/announcements/next")
def next_announcement(
    response: Response,
    ctx: AuthContext = Depends(require_auth),
    db: Session = Depends(get_db),
) -> AnnouncementOut | None:
    response.headers["Cache-Control"] = "no-store"
    read = exists().where(
        AdminAnnouncementReceipt.announcement_id == AdminAnnouncement.id,
        AdminAnnouncementReceipt.user_id == ctx.user.id,
    )
    row = db.scalar(
        select(AdminAnnouncement)
        .where(~read)
        .order_by(AdminAnnouncement.published_at.desc(), AdminAnnouncement.id.desc())
        .limit(1)
    )
    if row is None:
        return None
    imgs = _load_images(db, [row.id]).get(row.id, [])
    return _to_out(row, imgs)


@router.get("/auth/announcements/{identifier}/images/{image_id}")
def get_announcement_image(
    identifier: uuid.UUID,
    image_id: uuid.UUID,
    _ctx: AuthContext = Depends(require_auth),
    db: Session = Depends(get_db),
):
    img = db.scalar(
        select(AdminAnnouncementImage).where(
            AdminAnnouncementImage.id == image_id,
            AdminAnnouncementImage.announcement_id == identifier,
            AdminAnnouncementImage.expires_at > utcnow(),
        )
    )
    if img is None:
        raise AppError(404, "IMAGE_MISSING", "图片不存在或已过期")
    return image_store.stream_image(img.storage_path, img.content_type)


@router.post("/auth/announcements/{identifier}/ack", status_code=204)
def acknowledge(
    identifier: uuid.UUID,
    ctx: AuthContext = Depends(require_auth),
    db: Session = Depends(get_db),
):
    if db.get(AdminAnnouncement, identifier) is None:
        raise AppError(404, "ANNOUNCEMENT_MISSING", "通知不存在")
    db.execute(
        insert(AdminAnnouncementReceipt)
        .values(user_id=ctx.user.id, announcement_id=identifier)
        .on_conflict_do_nothing()
    )
    db.commit()
    return Response(status_code=204)
