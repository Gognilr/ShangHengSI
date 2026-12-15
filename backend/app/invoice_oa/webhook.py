"""致远 OA CIP 表单流程集成 Webhook：接收在途流程发起/撤销通知，只传 summaryId，详情与附件仍走只读 REST。"""
import base64
import hmac
import re
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.db import jobs
from app.db.models import InvoiceOAConnection, InvoiceOATemplate, Job, Setting
from app.db.session import get_db
from app.invoice_oa import approval
from app.security import crypto
from app.security.errors import AppError

_KEY = "invoice_oa.webhook"
_FLOW_ID = re.compile(r"^-?[0-9]{1,32}$")
_CANCEL_ACTIONS = frozenset({"cancel", "stop", "repeal", "delete", "terminate", "void", "撤销", "终止", "作废"})
JOB_SYNC = "invoice_oa_sync"

webhook_router = APIRouter(prefix="/api/v1/invoice-oa/webhook")


def _read_secret(db: Session) -> str | None:
    row = db.execute(select(Setting.value).where(Setting.key == _KEY)).one_or_none()
    if row is None or not isinstance(row[0], dict):
        return None
    enc = row[0].get("secret_enc")
    if not isinstance(enc, str) or not enc:
        return None
    try:
        return crypto.decrypt_text(base64.b64decode(enc))
    except Exception:
        return None


def get_or_create_secret(db: Session, user_id: UUID | None = None) -> str:
    """获取当前 Webhook 密钥；首次调用时自动生成高熵随机密钥并加密落库。"""
    existing = _read_secret(db)
    if existing:
        return existing
    secret = secrets.token_urlsafe(32)
    enc = base64.b64encode(crypto.encrypt_text(secret)).decode("ascii")
    db.merge(Setting(key=_KEY, value={"secret_enc": enc}, updated_by=user_id))
    db.flush()
    audit.record(db, "invoice_oa_webhook_init", user_id=user_id)
    db.commit()
    return secret


def rotate_secret(db: Session, user_id: UUID) -> str:
    """轮换 Webhook 密钥，旧密钥立即失效。"""
    secret = secrets.token_urlsafe(32)
    enc = base64.b64encode(crypto.encrypt_text(secret)).decode("ascii")
    db.merge(Setting(key=_KEY, value={"secret_enc": enc}, updated_by=user_id))
    db.flush()
    audit.record(db, "invoice_oa_webhook_rotate", user_id=user_id)
    db.commit()
    return secret


def _verify_token(db: Session, provided: str | None) -> None:
    expected = _read_secret(db)
    if not expected:
        raise AppError(503, "OA_WEBHOOK_NOT_CONFIGURED", "尚未初始化 OA 回调密钥")
    if not provided or not hmac.compare_digest(provided.strip(), expected):
        raise AppError(401, "OA_WEBHOOK_UNAUTHORIZED", "回调密钥校验失败")


def _pick_str(data: dict, *keys: str) -> str:
    for k in keys:
        v = data.get(k)
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""


@webhook_router.post("/flow")
async def receive_flow_event(
    request: Request,
    response: Response,
    x_webhook_token: str | None = Header(default=None, alias="X-Webhook-Token"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    token: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """接收致远 CIP 表单流程集成推送：兼容 JSON、表单键值对与 Query 参数，校验密钥后立即异步入队。"""
    response.headers["Cache-Control"] = "no-store"
    payload: dict = {}
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/x-www-form-urlencoded" in ctype or "multipart/form-data" in ctype:
        try:
            form = await request.form()
            payload = {str(k): v for k, v in form.items()}
        except Exception:
            payload = {}
    else:
        try:
            raw = await request.json()
            if isinstance(raw, dict):
                payload = raw
        except Exception:
            payload = {}
    for k, v in request.query_params.items():
        if k not in payload and v:
            payload[k] = v

    bearer = None
    if authorization and authorization.lower().startswith("bearer "):
        bearer = authorization[7:].strip()
    provided = x_webhook_token or bearer or token or _pick_str(payload, "token", "secret")
    _verify_token(db, provided)

    if not approval.live_allowed(db):
        return {"ok": True, "queued": False, "reason": "sync_disabled"}

    flow_id = _pick_str(payload, "summaryId", "summary_id", "flowId", "flow_id", "id")
    template_code = _pick_str(payload, "templateCode", "template_code", "template")
    raw_action = _pick_str(payload, "action", "event", "type") or "start"
    action = "cancel" if raw_action.lower() in _CANCEL_ACTIONS or raw_action in _CANCEL_ACTIONS else "start"

    if not _FLOW_ID.fullmatch(flow_id):
        raise AppError(422, "OA_FLOW_ID_INVALID", "缺少合法的流程 summaryId")
    if not template_code:
        raise AppError(422, "OA_TEMPLATE_CODE_REQUIRED", "缺少流程模板编号 templateCode")

    tpl = db.scalar(
        select(InvoiceOATemplate)
        .join(InvoiceOAConnection, InvoiceOAConnection.id == InvoiceOATemplate.connection_id)
        .where(
            InvoiceOATemplate.template_code == template_code,
            InvoiceOATemplate.enabled.is_(True),
            InvoiceOAConnection.enabled.is_(True),
        )
    )
    if tpl is None:
        raise AppError(404, "OA_TEMPLATE_NOT_FOUND", "未找到已启用的对应报销流程模板")

    tid = str(tpl.id)
    dup = select(exists().where(
        Job.type == JOB_SYNC,
        Job.status.in_(("queued", "running")),
        Job.payload["mode"].astext == "webhook",
        Job.payload["template_id"].astext == tid,
        Job.payload["flow_id"].astext == flow_id,
        Job.payload["action"].astext == action,
    ))
    queued = False
    if not db.scalar(dup):
        jobs.enqueue(db, JOB_SYNC, {"template_id": tid, "mode": "webhook", "flow_id": flow_id, "action": action})
        queued = True
    audit.record(db, "invoice_oa_webhook_received", target_type="invoice_oa_template",
                 target_id=tid, detail={"action": action, "queued": queued})
    db.commit()
    return {"ok": True, "queued": queued, "action": action}
