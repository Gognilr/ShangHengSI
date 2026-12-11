"""OA 配置与分步验连；响应、审计绝不包含凭据、财务字段或原文件。"""
import os
from datetime import date
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints
from sqlalchemy import exists, select, text
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.db.models import InvoiceOAConnection, InvoiceOATemplate, InvoiceOAOrder, InvoiceSyncState
from app.invoice_oa import mapper
from app.invoice_oa.client import OAClient, OAError, validate_base_url
from app.security import crypto
from app.security.errors import AppError

STEPS = ("network", "rest_login", "flow_list", "flow_detail", "mapping", "attachments", "bound_login", "download")
TemplateCode = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_]{1,20}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Marker = Annotated[str, StringConstraints(min_length=1, max_length=40)]


class TemplateConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template_code: TemplateCode
    company: Label
    enabled: bool = False
    field_map: dict[str, str] = Field(default_factory=dict, max_length=5)
    paid_values: list[Marker] = Field(default_factory=lambda: list(mapper.DEFAULT_PAID), min_length=1, max_length=12)
    unconfirmed_values: list[Marker] = Field(default_factory=lambda: list(mapper.DEFAULT_UNCONFIRMED),
                                           min_length=1, max_length=12)


class ConnectionDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: str = Field(min_length=1, max_length=512)
    rest_username: Label
    login_name: Label
    password: SecretStr | None = Field(default=None, max_length=1024)
    enabled: bool = False
    allow_http: bool = False


class ConnectionConfig(ConnectionDraft):
    templates: list[TemplateConfig] = Field(min_length=1, max_length=2)


class DiagnosticInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config: ConnectionConfig
    template_code: TemplateCode
    start: date
    end: date
    sample_flow_id: str | None = Field(default=None, pattern=r"^-?[0-9]{1,32}$")


def controlled_base(base_url: str, allow_http: bool) -> str:
    """出口白名单由部署人员独立设置，不可通过管理接口改变；缓存过的地址亦须重新校验。"""
    try:
        base = validate_base_url(base_url, allow_http=allow_http)
        allowed = {validate_base_url(v.strip(), allow_http=True)
                   for v in os.getenv("INVOICE_OA_ALLOWED_BASE_URLS", "").split(",") if v.strip()}
    except OAError:
        raise AppError(422, "OA_INVALID_BASE_URL", "OA 地址或出口白名单不合法，内网 HTTP 需另行确认") from None
    if base not in allowed:
        raise AppError(403, "OA_ORIGIN_NOT_ALLOWED", "此 OA 地址不在商衡服务器配置的允许列表中")
    return base


def _connection(db):
    rows = db.scalars(select(InvoiceOAConnection).limit(2)).all()
    if len(rows) > 1:
        raise AppError(409, "OA_CONFIG_AMBIGUOUS", "存在多个 OA 连接，请先核对配置")
    return rows[0] if rows else None


def _labels(t):
    try:
        fields = mapper.validate_mapping(t.field_map)
        mapper.validate_payment_values(t.paid_values, t.unconfirmed_values)
        return fields
    except mapper.MappingError as exc:
        raise AppError(422, exc.code, "请核对字段显示名与支付标记") from None


def template_rules(t):
    """供后续同步复用。兼容 0066 初始的扁平字段名覆盖。"""
    raw = t.field_map or {}
    if "labels" in raw:
        return raw["labels"], raw["paid_values"], raw["unconfirmed_values"]
    return mapper.validate_mapping(raw), list(mapper.DEFAULT_PAID), list(mapper.DEFAULT_UNCONFIRMED)


def _templates(db, conn):
    if conn is None:
        return []
    return db.scalars(select(InvoiceOATemplate).where(InvoiceOATemplate.connection_id == conn.id)
                      .order_by(InvoiceOATemplate.template_code)).all()


def config_view(db: Session):
    conn = _connection(db)
    templates = []
    for t in _templates(db, conn):
        fields, paid, unconfirmed = template_rules(t)
        templates.append({"template_code": t.template_code, "company": t.company, "enabled": t.enabled,
                          "field_map": fields, "paid_values": paid, "unconfirmed_values": unconfirmed})
    return {"connection": {"base_url": conn.base_url, "rest_username": conn.rest_username,
                           "login_name": conn.login_name, "password_set": bool(conn.rest_password_enc),
                           "enabled": conn.enabled} if conn else None,
            "templates": templates, "field_defaults": dict(mapper.DEFAULT_FIELDS)}


def _candidate(db, cfg):
    if (len({t.template_code for t in cfg.templates}) != len(cfg.templates)
            or len({t.company for t in cfg.templates}) != len(cfg.templates)
            or not all(v.isprintable() for v in (cfg.rest_username, cfg.login_name, *(t.company for t in cfg.templates)))):
        raise AppError(422, "OA_CONFIG_INVALID", "模板、公司不可重复；登录名与公司不能含控制字符")
    for t in cfg.templates:
        _labels(t)
    return _connection_candidate(db, cfg)


def _connection_candidate(db, cfg):
    base = controlled_base(cfg.base_url, cfg.allow_http)
    conn = _connection(db)
    password = cfg.password.get_secret_value() if cfg.password is not None else ""
    if not password:
        if not conn or (base, cfg.rest_username, cfg.login_name) != (conn.base_url, conn.rest_username, conn.login_name):
            raise AppError(422, "OA_PASSWORD_REQUIRED", "首次配置或更换地址、账号时须重新输入 REST 密码")
        password = crypto.decrypt_text(conn.rest_password_enc)
    return conn, base, password


def _in_use(db, t):
    return (db.get(InvoiceSyncState, t.id) is not None
            or db.scalar(select(exists().where(InvoiceOAOrder.template_id == t.id))))


def test_connection(db, cfg: ConnectionDraft):
    _, base, password = _connection_candidate(db, cfg)
    _verify_login(base, cfg, password)
    return {"ok": True}


def _verify_login(base, cfg, password):
    try:
        with OAClient(base, allow_http=cfg.allow_http) as client:
            client.probe()
            client.login(cfg.rest_username, password)
            client.login(cfg.rest_username, password, login_name=cfg.login_name)
    except OAError as exc:
        raise AppError(422, "OA_TEST_" + exc.code.upper(), "OA 配置验连失败，原配置和密码未改动") from None


def save_config(db, user_id, cfg: ConnectionConfig):
    db.execute(text("SELECT pg_advisory_xact_lock(1936289908, 3902)"))
    conn, base, password = _candidate(db, cfg)
    old = {t.template_code: t for t in _templates(db, conn)}
    requested = {t.template_code: t for t in cfg.templates}
    for code, t in old.items():
        new = requested.get(code)
        if _in_use(db, t) and (base != conn.base_url or new is None or t.company != new.company):
            raise AppError(409, "OA_TEMPLATE_IN_USE", "已有同步记录的模板不能移除、更换来源或公司；可先停用")
    # 保存时重新验证当前凭据，不依赖页面上的测试结果。
    _verify_login(base, cfg, password)
    if conn is None:
        conn = InvoiceOAConnection(adapter="seeyon")
        db.add(conn)
    conn.base_url, conn.rest_username, conn.login_name = base, cfg.rest_username, cfg.login_name
    if cfg.password and cfg.password.get_secret_value():
        conn.rest_password_enc = crypto.encrypt_text(password)
    conn.enabled = cfg.enabled
    db.flush()
    for code, t in old.items():
        if code not in requested:
            db.delete(t)  # 已确认无单据和同步历史；绝不级联删除业务记录。
    for code, new in requested.items():
        t = old.get(code)
        fields = _labels(new)
        if t is None:
            t = InvoiceOATemplate(connection_id=conn.id, template_code=code)
            db.add(t)
        elif template_rules(t) != (fields, new.paid_values, new.unconfirmed_values):
            state = db.get(InvoiceSyncState, t.id)
            if state is not None:
                state.covered_from = state.covered_to = None
                state.window_cursor = state.unpaid_cursor = state.paid_cursor = None
                state.last_success_at = state.last_incremental_at = state.last_unpaid_at = state.last_paid_at = None
                state.next_retry_at, state.failures, state.paused = None, [], True
        t.company, t.enabled = new.company, new.enabled
        t.field_map = {"labels": fields, "paid_values": new.paid_values, "unconfirmed_values": new.unconfirmed_values}
    audit.record(db, "invoice_oa_config", user_id=user_id, detail={"templates": len(requested), "enabled": cfg.enabled})
    db.commit()
    return config_view(db)


def diagnose(db, user_id, body: DiagnosticInput):
    cfg = body.config
    _, base, password = _candidate(db, cfg)
    t = next((t for t in cfg.templates if t.template_code == body.template_code), None)
    if t is None or not 0 <= (body.end - body.start).days <= 92:
        raise AppError(422, "OA_SAMPLE_RANGE_INVALID", "请选择配置内模板及不超过 93 天的诊断区间")
    steps = {key: {"key": key, "status": "unverified", "code": "NOT_RUN"} for key in STEPS}

    def report(key, status="passed", code="OK", count=None):
        steps[key].update(status=status, code=code)
        if count is not None:
            steps[key]["count"] = count

    def run():
        at = "network"
        try:
            with OAClient(base, allow_http=cfg.allow_http) as client:
                client.probe()
                report(at)
                at = "rest_login"
                client.login(cfg.rest_username, password)
                report(at)
                at = "flow_list"
                flows = client.finished(t.template_code, body.start, body.end)
                if not flows:
                    report(at, "unverified", "NO_FLOWS", 0)
                    return
                report(at, count=len(flows))
                at = "flow_detail"
                if not body.sample_flow_id or body.sample_flow_id not in flows:
                    report(at, "unverified", "SAMPLE_NOT_SELECTED" if not body.sample_flow_id else "SAMPLE_NOT_IN_RANGE")
                    return
                detail = client.detail(body.sample_flow_id)
                report(at)
                at = "mapping"
                form = mapper.map_form(detail, t.field_map, paid_values=t.paid_values,
                                       unconfirmed_values=t.unconfirmed_values)
                if form.payment_status == "unknown":
                    report(at, "unverified", "PAYMENT_STATUS_UNKNOWN")
                    return
                report(at)
                at = "attachments"
                refs = mapper.match_attachments(client.attachments(body.sample_flow_id), body.sample_flow_id,
                                                form.attachment_ref)
                if not refs:
                    report(at, "unverified", "NO_MATCHING_ATTACHMENT", 0)
                    return
                report(at, count=len(refs))
                at = "bound_login"
                client.login(cfg.rest_username, password, login_name=cfg.login_name)
                report(at)
                at = "download"
                pdf = next((ref for ref in refs if ref.extension == "pdf"), None)
                if pdf is None:
                    report(at, "unverified", "NO_SAMPLE_PDF")
                    return
                client.download(pdf.file_id, "pdf", expected_size=pdf.size)
                report(at, count=1)
        except OAError as exc:
            report(at, "failed", exc.code)
        except mapper.MappingError as exc:
            status = "unverified" if exc.code in ("OA_FIELD_MISSING", "OA_ATTACHMENT_REF_EMPTY") else "failed"
            report(at, status, exc.code)

    run()
    states = {s["status"] for s in steps.values()}
    status = "failed" if "failed" in states else "unverified" if "unverified" in states else "passed"
    audit.record(db, "invoice_oa_diagnose", user_id=user_id,
                 detail={"status": status, "steps": [{"key": s["key"], "status": s["status"], "code": s["code"]}
                                                     for s in steps.values()]})
    db.commit()
    # 自动探测或 Mock 成功均不代签现场验收。
    return {"status": status, "steps": list(steps.values()), "field_verified": False}
