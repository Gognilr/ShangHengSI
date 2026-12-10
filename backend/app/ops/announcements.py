"""由有权管理员发布内网通知，并按账号记住已读状态。"""
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.db.models import AdminAnnouncement, AdminAnnouncementReceipt, User
from app.db.session import get_db
from app.security.errors import AppError
from app.security.permissions import require
from app.security.sessions import AuthContext, client_ip, require_auth

router = APIRouter()
_ops = require("sys.ops")


class AnnouncementDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: uuid.UUID
    title: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=2000)


class AnnouncementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    title: str
    message: str
    published_at: datetime


@router.post("/admin/ops/announcements", status_code=201)
def announce(draft: AnnouncementDraft, request: Request, user: User = Depends(_ops),
             db: Session = Depends(get_db)) -> AnnouncementOut:
    inserted = db.scalar(insert(AdminAnnouncement).values(id=draft.id, title=draft.title, message=draft.message)
                         .on_conflict_do_nothing().returning(AdminAnnouncement.id))
    row = db.get(AdminAnnouncement, draft.id)
    if row is None or row.title != draft.title or row.message != draft.message:
        raise AppError(409, "ANNOUNCEMENT_CONFLICT", "发布编号已使用，请重新填写通知")
    if inserted is not None:
        audit.record(db, "ops_announcement_published", user_id=user.id, target_type="announcement",
                     target_id=str(row.id), ip=client_ip(request))
    result = AnnouncementOut.model_validate(row)
    db.commit()
    return result


@router.get("/auth/announcements/next")
def next_announcement(response: Response, ctx: AuthContext = Depends(require_auth),
                      db: Session = Depends(get_db)) -> AnnouncementOut | None:
    response.headers["Cache-Control"] = "no-store"
    read = exists().where(AdminAnnouncementReceipt.announcement_id == AdminAnnouncement.id,
                          AdminAnnouncementReceipt.user_id == ctx.user.id)
    row = db.scalar(select(AdminAnnouncement).where(~read)
                    .order_by(AdminAnnouncement.published_at.desc(), AdminAnnouncement.id.desc()).limit(1))
    return AnnouncementOut.model_validate(row) if row else None


@router.post("/auth/announcements/{identifier}/ack", status_code=204)
def acknowledge(identifier: uuid.UUID, ctx: AuthContext = Depends(require_auth), db: Session = Depends(get_db)):
    if db.get(AdminAnnouncement, identifier) is None:
        raise AppError(404, "ANNOUNCEMENT_MISSING", "通知不存在")
    db.execute(insert(AdminAnnouncementReceipt).values(user_id=ctx.user.id, announcement_id=identifier)
               .on_conflict_do_nothing())
    db.commit()
    return Response(status_code=204)
