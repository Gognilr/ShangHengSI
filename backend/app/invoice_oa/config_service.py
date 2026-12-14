"""OA 配置与分步验连；仅主动选单返回报销单号，审计只记步骤与状态。"""
import os
from datetime import date
from time import monotonic
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints
from sqlalchemy import exists, select, text
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.db.models import InvoiceOAConnection, InvoiceOATemplate, InvoiceOAOrder, InvoiceSyncState
from app.invoice_oa import approval, mapper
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
    allow_http: bool = Field(default=False, strict=True)
    # 老客户端的 allow_http 只代表本次同意，不得推断为持久确认。
    save_http_revision: str | None = Field(default=None, min_length=64, max_length=64)


class RevokeHttp(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_base_url: str = Field(min_length=1, max_length=512)
    http_revision: str = Field(min_length=64, max_length=64)


class ConnectionConfig(ConnectionDraft):
    templates: list[TemplateConfig] = Field(min_length=1, max_length=2)


class AddressDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: str = Field(max_length=512)


class SourceConfig(BaseModel):
    sources_revision: str | None = Field(default=None, min_length=64, max_length=64)
    model_config = ConfigDict(extra="forbid")
    expected_base_url: str = Field(min_length=1, max_length=512)
    templates: list[TemplateConfig] = Field(min_length=1, max_length=2)


Revision = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class SamplePage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    offset: int = Field(ge=0, strict=True)
    revision: Revision | None = None


class SampleChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=0, strict=True)
    revision: Revision
    proof: Revision


class WorkflowDiagnosticInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_base_url: str = Field(min_length=1, max_length=512)
    allow_http: bool = Field(default=False, strict=True)
    template: TemplateConfig
    picker: SamplePage | SampleChoice | None = None
    start: date
    end: date
    sample_flow_id: str | None = Field(default=None, pattern=r"^-?[0-9]{1,32}$")


class DiagnosticInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config: ConnectionConfig
    template_code: TemplateCode
    start: date
    end: date
    sample_flow_id: str | None = Field(default=None, pattern=r"^-?[0-9]{1,32}$")


def _allowed_bases() -> set[str]:
    return {validate_base_url(v.strip(), allow_http=True)
            for v in os.getenv("INVOICE_OA_ALLOWED_BASE_URLS", "").split(",") if v.strip()}


def address_status(base_url: str) -> dict:
    """只检查当前应用容器对候选地址的配置；不查 DNS，不连接 OA，不返回名单。"""
    try:
        base = validate_base_url(base_url, allow_http=True)
    except OAError:
        return {"status": "invalid_address", "requires_http_confirmation": False}
    try:
        allowed = _allowed_bases()
    except OAError:
        status = "invalid_allowlist"
    else:
        status = "not_configured" if not allowed else "allowed" if base in allowed else "not_allowed"
    return {"status": status, "requires_http_confirmation": base.startswith("http://")}


def controlled_base(base_url: str, allow_http: bool) -> str:
    """出口白名单由部署人员独立设置，不可通过管理接口改变；缓存过的地址亦须重新校验。"""
    try:
        base = validate_base_url(base_url, allow_http=allow_http)
        allowed = _allowed_bases()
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


def _sources_revision(rows):
    return approval.digest([(t.id, t.template_code, t.company, t.enabled, t.field_map) for t in rows])


def config_view(db: Session):
    db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))
    conn = _connection(db)
    templates = []
    rows = _templates(db, conn)
    for t in rows:
        fields, paid, unconfirmed = template_rules(t)
        templates.append({"template_code": t.template_code, "company": t.company, "enabled": t.enabled,
                          "field_map": fields, "paid_values": paid, "unconfirmed_values": unconfirmed})
    approved, revision = approval.http_grant(db, conn)
    return {"sources_revision": _sources_revision(rows), "http_revision": revision, "http_confirmed": approved,
            "connection": {"base_url": conn.base_url, "rest_username": conn.rest_username,
                           "login_name": conn.login_name, "password_set": bool(conn.rest_password_enc),
                           "enabled": conn.enabled} if conn else None,
            "templates": templates, "field_defaults": dict(mapper.DEFAULT_FIELDS)}


def _validate_templates(templates):
    if (len({t.template_code for t in templates}) != len(templates)
            or len({t.company for t in templates}) != len(templates)
            or not all(t.company.isprintable() for t in templates)):
        raise AppError(422, "OA_CONFIG_INVALID", "流程、公司不可重复；公司不能含控制字符")
    for t in templates:
        _labels(t)


def _candidate(db, cfg):
    _validate_templates(cfg.templates)
    return _connection_candidate(db, cfg)


def _connection_candidate(db, cfg):
    if not cfg.rest_username.isprintable() or not cfg.login_name.isprintable():
        raise AppError(422, "OA_CONFIG_INVALID", "登录名不能含控制字符")
    base = controlled_base(cfg.base_url, cfg.allow_http)
    conn = _connection(db)
    if cfg.save_http_revision is not None:
        approval.check_revision(cfg.save_http_revision, approval.http_grant(db, conn)[1])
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
    db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))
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


def _config_lock(db):
    db.execute(text("SELECT pg_advisory_xact_lock(1936289908, 3902)"))


def _check_template_changes(db, conn, base, old, requested):
    for code, t in old.items():
        new = requested.get(code)
        if _in_use(db, t) and (base != conn.base_url or new is None or t.company != new.company):
            raise AppError(409, "OA_TEMPLATE_IN_USE", "已有同步记录的流程不能移除、更换来源或公司；可先停用")


def _write_connection(db, conn, cfg, base, password, user_id):
    moved = conn is not None and conn.base_url != base
    changed = conn is not None and (moved or cfg.rest_username != conn.rest_username
                                    or cfg.login_name != conn.login_name
                                    or bool(cfg.password and cfg.password.get_secret_value()))
    if conn is None:
        conn = InvoiceOAConnection(adapter="seeyon")
        db.add(conn)
    conn.base_url, conn.rest_username, conn.login_name = base, cfg.rest_username, cfg.login_name
    if cfg.password and cfg.password.get_secret_value():
        conn.rest_password_enc = crypto.encrypt_text(password)
    if conn.id is not None and (changed or (cfg.enabled and not conn.enabled)):
        # 更换身份和恢复连接不自动恢复旧的同步任务。
        for t in _templates(db, conn):
            sync = db.get(InvoiceSyncState, t.id)
            if sync is not None:
                sync.paused = True
    conn.enabled = cfg.enabled
    db.flush()
    if cfg.save_http_revision is not None and base.startswith("http://") and cfg.allow_http:
        approval.set_http(db, conn, True, user_id)
    elif moved:
        approval.set_http(db, conn, False, user_id)
    return conn


def _write_templates(db, conn, old, requested):
    for code, t in old.items():
        if code not in requested:
            db.delete(t)  # 已确认没有同步历史或单据。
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
        elif new.enabled and not t.enabled:
            sync = db.get(InvoiceSyncState, t.id)
            if sync is not None:
                sync.paused = True
        t.company, t.enabled = new.company, new.enabled
        t.field_map = {"labels": fields, "paid_values": new.paid_values, "unconfirmed_values": new.unconfirmed_values}


def save_config(db, user_id, cfg: ConnectionConfig):
    """兼容既有调用；连接和所有流程仍在同一事务内写入。"""
    _config_lock(db)
    conn, base, password = _candidate(db, cfg)
    old = {t.template_code: t for t in _templates(db, conn)}
    requested = {t.template_code: t for t in cfg.templates}
    _check_template_changes(db, conn, base, old, requested)
    _verify_login(base, cfg, password)
    conn = _write_connection(db, conn, cfg, base, password, user_id)
    _write_templates(db, conn, old, requested)
    audit.record(db, "invoice_oa_config", user_id=user_id, detail={"templates": len(requested), "enabled": cfg.enabled})
    db.commit()
    return config_view(db)


def save_connection(db, user_id, cfg: ConnectionDraft):
    """允许零流程；仅核验连接，变更身份后须重新确认恢复同步。"""
    _config_lock(db)
    conn, base, password = _connection_candidate(db, cfg)
    if conn is not None and base != conn.base_url and any(_in_use(db, t) for t in _templates(db, conn)):
        raise AppError(409, "OA_TEMPLATE_IN_USE", "已有同步记录的流程不能更换来源")
    _verify_login(base, cfg, password)
    _write_connection(db, conn, cfg, base, password, user_id)
    audit.record(db, "invoice_oa_config", user_id=user_id, detail={"scope": "connection", "enabled": cfg.enabled})
    db.commit()
    return config_view(db)


def _saved_connection(db, expected_base_url):
    c = _connection(db)
    if c is None:
        raise AppError(409, "OA_CONNECTION_REQUIRED", "请先保存 OA 服务器连接")
    if c.base_url != expected_base_url:
        raise AppError(409, "OA_CONNECTION_CHANGED", "OA 服务器连接已更换，请重新读取配置后再操作")
    return c


def revoke_http(db, user_id, body: RevokeHttp):
    """撤回不以地址仍获放行或 OA 可达为条件，不验连、不解密密码。"""
    _config_lock(db)
    conn = _saved_connection(db, body.expected_base_url)
    approved, revision = approval.http_grant(db, conn)
    approval.check_revision(body.http_revision, revision)
    if not approved:
        raise AppError(409, "OA_APPROVAL_CHANGED", "当前连接未确认明文传输，请刷新后核对")
    approval.set_http(db, conn, False, user_id)
    approval.switch(db, False, user_id)
    db.commit()
    return config_view(db)


def save_templates(db, user_id, cfg: SourceConfig):
    """不读取密码、不发 OA 请求；不自动开启或恢复同步。"""
    _config_lock(db)
    conn = _saved_connection(db, cfg.expected_base_url)
    if cfg.sources_revision is not None:
        approval.check_revision(cfg.sources_revision, _sources_revision(_templates(db, conn)))
    _validate_templates(cfg.templates)
    old = {t.template_code: t for t in _templates(db, conn)}
    requested = {t.template_code: t for t in cfg.templates}
    _check_template_changes(db, conn, conn.base_url, old, requested)
    _write_templates(db, conn, old, requested)
    audit.record(db, "invoice_oa_config", user_id=user_id, detail={"scope": "sources", "templates": len(requested)})
    db.commit()
    return config_view(db)


def diagnose(db, user_id, body: DiagnosticInput):
    db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))
    cfg = body.config
    _, base, password = _candidate(db, cfg)
    t = next((t for t in cfg.templates if t.template_code == body.template_code), None)
    if t is None:
        raise AppError(422, "OA_SAMPLE_RANGE_INVALID", "请选择配置内的流程")
    return _diagnose(db, user_id, body, t, cfg, base, password, cfg.allow_http)


def diagnose_workflow(db, user_id, body: WorkflowDiagnosticInput):
    """使用已保存连接；仅载入本次选中的来源配置，不读其他表单草稿。"""
    _validate_templates([body.template])
    db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))
    conn = _saved_connection(db, body.expected_base_url)
    base = controlled_base(conn.base_url, body.allow_http)
    if base.startswith("http://") and not approval.http_grant(db, conn)[0]:
        raise AppError(409, "OA_HTTP_NOT_CONFIRMED", "请在连接区保存当前地址的明文传输确认")
    scope = None
    if body.picker is not None:
        if body.sample_flow_id is not None:
            raise AppError(422, "OA_SAMPLE_CONFLICT", "不能同时指定手填流程和选单")
        t = body.template
        saved = next((row for row in _templates(db, conn) if row.template_code == t.template_code), None)
        if (not saved or saved.company != t.company or saved.enabled != t.enabled
                or template_rules(saved) != (_labels(t), t.paid_values, t.unconfirmed_values)):
            raise AppError(409, "OA_SAMPLE_SOURCE_CHANGED", "请先保存并核对当前来源，再查询报销单")
        # 不能把可编辑字段映射当作任意表单字段预览。其余自定义字段仍可通过原有诊断验证。
        if _labels(t)["order_number"] not in mapper.SAMPLE_NUMBER_LABELS:
            raise AppError(422, "OA_SAMPLE_LABEL", "选单需使用明确的报销编号字段")
        scope = approval.digest(user_id, conn.id, base, conn.rest_username, conn.login_name, conn.rest_password_enc.hex(),
                                approval.http_grant(db, conn)[1], saved.id, saved.field_map,
                                saved.company, saved.enabled, body.start, body.end)
    password = crypto.decrypt_text(conn.rest_password_enc)
    return _diagnose(db, user_id, body, body.template, conn, base, password, body.allow_http, scope)


def _sample_page(client, flows, revision, offset, field_map):
    # FromFinish 只有流程 ID。每次主动查询至多读十份表单，首条后计时限流，不拉附件。
    items, skipped = [], 0
    deadline = monotonic() + 8
    for index in range(offset, min(offset + 10, len(flows))):
        if index > offset and monotonic() >= deadline:
            break
        try:
            number = mapper.sample_number(client.detail(flows[index]), field_map)
        except mapper.MappingError:
            skipped += 1
            continue
        items.append({"index": index, "order_number": number, "proof": approval.digest(revision, index, number)})
    return {"items": items, "revision": revision, "total": len(flows), "skipped": skipped,
            "next_offset": offset + len(items) + skipped}


def _diagnose(db, user_id, body, t, cfg, base, password, allow_http, scope=None):
    if not 0 <= (body.end - body.start).days <= 92:
        raise AppError(422, "OA_SAMPLE_RANGE_INVALID", "请选择不超过 93 天的诊断区间")
    steps = {key: {"key": key, "status": "unverified", "code": "NOT_RUN"} for key in STEPS}

    def report(key, status="passed", code="OK", count=None):
        steps[key].update(status=status, code=code)
        if count is not None:
            steps[key]["count"] = count

    samples = None
    picker = body.picker if scope is not None else None

    def run():
        nonlocal samples
        at = "network"
        try:
            with OAClient(base, allow_http=allow_http) as client:
                client.probe()
                report(at)
                at = "rest_login"
                client.login(cfg.rest_username, password)
                report(at)
                at = "flow_list"
                flows = client.finished(t.template_code, body.start, body.end)
                if picker is not None:
                    flows = sorted(set(flows))
                if not flows:
                    report(at, "unverified", "NO_FLOWS", 0)
                    return
                report(at, count=len(flows))
                at = "flow_detail"
                flow_id = body.sample_flow_id
                if picker is not None:
                    # 每次翻页和选中后重新读取列表；列表顺序无关，成员变化必须重查。
                    revision = approval.digest(scope, flows)
                    position = picker.offset if isinstance(picker, SamplePage) else picker.index
                    initial = isinstance(picker, SamplePage) and position == 0 and picker.revision is None
                    if position >= len(flows) or (not initial and picker.revision != revision):
                        report(at, "unverified", "SAMPLE_LIST_CHANGED")
                        return
                    if isinstance(picker, SamplePage):
                        samples = _sample_page(client, flows, revision, picker.offset, t.field_map)
                        report(at, "unverified", "SAMPLE_NOT_SELECTED")
                        return
                    flow_id = flows[picker.index]
                if not flow_id or flow_id not in flows:
                    report(at, "unverified", "SAMPLE_NOT_SELECTED" if not flow_id else "SAMPLE_NOT_IN_RANGE")
                    return
                detail = client.detail(flow_id)
                if isinstance(picker, SampleChoice):
                    try:
                        number = mapper.sample_number(detail, t.field_map)
                    except mapper.MappingError:
                        number = None
                    if number is None or picker.proof != approval.digest(picker.revision, picker.index, number):
                        report(at, "unverified", "SAMPLE_NUMBER_CHANGED")
                        return
                report(at)
                at = "mapping"
                form = mapper.map_form(detail, t.field_map, paid_values=t.paid_values,
                                       unconfirmed_values=t.unconfirmed_values)
                if form.payment_status == "unknown":
                    report(at, "unverified", "PAYMENT_STATUS_UNKNOWN")
                    return
                report(at)
                at = "attachments"
                refs = mapper.match_attachments(client.attachments(flow_id), flow_id,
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
    receipt = {"status": status, "steps": list(steps.values()), "field_verified": False}
    if samples is not None:
        receipt["samples"] = samples
    return receipt
