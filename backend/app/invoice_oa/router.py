"""OA 管理与诊断只授予 sys.invoice_oa，不开放代理、任意路径或文件下载接口。"""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.db.models import User
from app.db.session import get_db
from app.invoice_oa import config_service as service
from app.invoice_oa import state, webhook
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


@router.post("/connections")
def create_connection(body: service.ConnectionDraft, response: Response, user: User = Depends(_oa),
                      db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.save_connection(db, user.id, body, create_new=True)


@router.put("/connections/{connection_id}")
def update_connection(connection_id: UUID, body: service.ConnectionDraft, response: Response,
                      user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.save_connection(db, user.id, body.model_copy(update={"connection_id": connection_id}))


@router.delete("/connections/{connection_id}")
def delete_connection(connection_id: UUID, response: Response, user: User = Depends(_oa),
                      db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.delete_connection(db, user.id, connection_id)


@router.put("/connections/{connection_id}/revoke-http")
def revoke_connection_http(connection_id: UUID, body: service.RevokeHttp, response: Response,
                           user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.revoke_http(db, user.id, body, connection_id=connection_id)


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


@router.post("/archive-check")
def archive_check(body: service.ArchiveCheckInput, response: Response, user: User = Depends(_oa),
                  db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.archive_check(db, body)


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


@router.post("/sync/{template_id}/retry")
def sync_retry(template_id: UUID, response: Response, user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return state.retry_now(db, template_id, user.id)


@router.get("/sync/{template_id}/attachments")
def sync_attachments(template_id: UUID, response: Response,
                     status: Literal["open", "resolved"] = "open",
                     offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                     user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return state.list_attachments(db, template_id, status_filter=status, offset=offset, limit=limit)


@router.post("/sync/attachments/{attachment_id}/reparse")
def sync_reparse_attachment(attachment_id: UUID, response: Response,
                            user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return state.reparse_attachment_action(db, attachment_id, user.id)


@router.get("/sync/attachments/{attachment_id}/preview-info")
def sync_preview_attachment_info(attachment_id: UUID, response: Response,
                                 user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return state.preview_attachment_info(db, attachment_id, user.id)


@router.get("/sync/attachments/{attachment_id}/preview-page")
def sync_preview_attachment_page(attachment_id: UUID,
                                 page: int = Query(1, ge=1, le=50),
                                 member: int | None = Query(None, ge=1, le=100),
                                 user: User = Depends(_oa), db: Session = Depends(get_db)):
    jpeg = state.preview_attachment_page(db, attachment_id, user.id, page=page, member=member)
    return Response(
        content=jpeg,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


@router.post("/sync/attachments/{attachment_id}/ignore")
def sync_ignore_attachment(attachment_id: UUID, body: state.AttachmentIgnoreRequest, response: Response,
                           user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return state.ignore_attachment(db, attachment_id, user.id, body.reason)


@router.post("/sync/attachments/{attachment_id}/unignore")
def sync_unignore_attachment(attachment_id: UUID, response: Response,
                             user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return state.unignore_attachment(db, attachment_id, user.id)


@router.post("/sync/attachments/{attachment_id}/manual-entries")
def sync_manual_entries(attachment_id: UUID, body: state.ManualEntriesRequest, response: Response,
                        user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return state.manual_record_attachment(db, attachment_id, user.id, body)


@router.get("/webhook")
def webhook_info(response: Response, user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return {
        "path": "/api/v1/invoice-oa/webhook/flow",
        "token": webhook.get_or_create_secret(db, user.id),
    }


@router.post("/webhook/rotate")
def webhook_rotate(response: Response, user: User = Depends(_oa), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return {
        "path": "/api/v1/invoice-oa/webhook/flow",
        "token": webhook.rotate_secret(db, user.id),
    }
