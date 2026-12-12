"""OA 管理与诊断只授予 sys.invoice_oa，不开放代理、任意路径或文件下载接口。"""
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.db.models import User
from app.db.session import get_db
from app.invoice_oa import config_service as service
from app.invoice_oa import state
from app.security.permissions import require

router = APIRouter(prefix="/admin/invoice-oa")
_oa = require("sys.invoice_oa")


@router.get("/config")
def config(response: Response, user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.config_view(db)


@router.post("/test-connection")
def test_connection(body: service.ConnectionDraft, response: Response, user: User = Depends(_oa),
                    db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.test_connection(db, body)


@router.post("/address-status")
def address_status(body: service.AddressDraft, response: Response, user: User = Depends(_oa)):
    response.headers["Cache-Control"] = "no-store"
    return service.address_status(body.base_url)


@router.put("/connection")
def save_connection(body: service.ConnectionDraft, response: Response, user: User = Depends(_oa),
                    db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.save_connection(db, user.id, body)


@router.put("/revoke-http")
def revoke_http(body: service.RevokeHttp, response: Response, user: User = Depends(_oa),
                db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.revoke_http(db, user.id, body)


@router.put("/sources")
def save_sources(body: service.SourceConfig, response: Response, user: User = Depends(_oa),
                 db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.save_templates(db, user.id, body)


@router.post("/diagnose-workflow")
def diagnose_workflow(body: service.WorkflowDiagnosticInput, response: Response, user: User = Depends(_oa),
                      db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.diagnose_workflow(db, user.id, body)


@router.put("/config")
def save(body: service.ConnectionConfig, response: Response, user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.save_config(db, user.id, body)


@router.post("/diagnose")
def diagnose(body: service.DiagnosticInput, response: Response, user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.diagnose(db, user.id, body)


@router.get("/sync")
def sync_status(response: Response, user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return state.admin_view(db)


@router.put("/sync/switch")
def switch_sync(body: state.SyncSwitch, response: Response, user: User = Depends(_oa),
                db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return state.switch_sync(db, body, user.id)


@router.put("/sync/{template_id}")
def sync_control(template_id: UUID, body: state.SyncControl, response: Response,
                 user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return state.control(db, template_id, body, user.id)
