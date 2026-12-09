"""运维不是超级管理员兜底权限；全部端点均须显式 sys.ops。"""
from typing import Literal
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy.orm import Session

from app.db.models import User
from app.db.session import get_db
from app.ops import service
from app.security.permissions import require
from app.security.sessions import client_ip

_ops = require("sys.ops")
router = APIRouter(prefix="/admin/ops", dependencies=[Depends(_ops)])
Category = Literal["invoice_mem", "temp_originals", "temp_residue"]


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    categories: list[Category] = Field(min_length=1, max_length=3)
    confirm: StrictBool
    preview_tokens: dict[Category, str]

    @model_validator(mode="after")
    def validate_selection(self):
        cats = set(self.categories)
        if (not self.confirm or len(cats) != len(self.categories) or set(self.preview_tokens) != cats
                or any(not 0 < len(token) <= 512 for token in self.preview_tokens.values())):
            raise ValueError("必须确认本次实际预览的缓存分类")
        return self


@router.get("/status")
def status(response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.status(db)


@router.get("/cache/preview")
def preview(response: Response, user: User = Depends(_ops), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    from app.ops import cache
    return cache.preview(db, user_id=user.id)


@router.post("/cache/cleanup")
def cleanup(body: Confirm, request: Request, response: Response, user: User = Depends(_ops),
            db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    from app.ops import cache
    return cache.cleanup(db, body.categories, user_id=user.id, ip=client_ip(request), preview_tokens=body.preview_tokens)

