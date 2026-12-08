"""OA 管理与诊断只授予 sys.invoice_oa，不开放代理、任意路径或文件下载接口。"""
from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.db.models import User
from app.db.session import get_db
from app.invoice_oa import config_service as service
from app.security.permissions import require

router = APIRouter(prefix="/admin/invoice-oa")
_oa = require("sys.invoice_oa")


@router.get("/config")
def config(response: Response, user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.config_view(db)


@router.put("/config")
def save(body: service.ConnectionConfig, response: Response, user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.save_config(db, user.id, body)


@router.post("/diagnose")
def diagnose(body: service.DiagnosticInput, response: Response, user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.diagnose(db, user.id, body)
