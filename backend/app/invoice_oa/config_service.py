"""OA 配置与分步验连；支持多台 OA 服务器、多家公司与同公司新旧多流程。"""
import os
from datetime import date, datetime
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints
from sqlalchemy import delete, exists, select, text
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.db.models import InvoiceArchiveItem, InvoiceOAConnection, InvoiceOATemplate, InvoiceOAOrder, InvoiceSyncState
from app.invoice_oa import approval, mapper
from app.invoice_oa.client import OAClient, OAError, validate_base_url
from app.security import crypto
from app.security.errors import AppError, NotFoundError

STEPS = ("network", "rest_login", "flow_list", "flow_detail", "mapping", "attachments", "bound_login", "download")
TemplateCode = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_]{1,20}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
OptionalLabel = Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)]
Marker = Annotated[str, StringConstraints(min_length=1, max_length=40)]
MAX_TEMPLATES = 30
MAX_CONNECTIONS = 10


class TemplateConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID | None = None
    connection_id: UUID | None = None
    template_code: TemplateCode
    archive_id: str | None = Field(default=None, pattern=r"^-?[0-9]{1,32}$")
    oa_template_id: str | None = Field(default=None, pattern=r"^-?[0-9]{1,32}$")
    company: Label
    flow_name: OptionalLabel | None = None
    enabled: bool = False
    in_use: bool | None = None
    field_map: dict[str, str] = Field(default_factory=dict, max_length=5)
    paid_values: list[Marker] = Field(default_factory=lambda: list(mapper.DEFAULT_PAID), min_length=1, max_length=12)
    unconfirmed_values: list[Marker] = Field(default_factory=lambda: list(mapper.DEFAULT_UNCONFIRMED),
                                           min_length=1, max_length=12)


class ConnectionDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connection_id: UUID | None = None
    name: OptionalLabel | None = None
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
    connection_id: UUID | None = None
    expected_base_url: str = Field(min_length=1, max_length=512)
    http_revision: str = Field(min_length=64, max_length=64)


class ConnectionConfig(ConnectionDraft):
    templates: list[TemplateConfig] = Field(min_length=1, max_length=MAX_TEMPLATES)


class AddressDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: str = Field(max_length=512)


class SourceConfig(BaseModel):
    sources_revision: str | None = Field(default=None, min_length=64, max_length=64)
    model_config = ConfigDict(extra="forbid")
    expected_base_url: str | None = Field(default=None, min_length=1, max_length=512)
    templates: list[TemplateConfig] = Field(min_length=1, max_length=MAX_TEMPLATES)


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


class ArchiveCheckInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["identify", "verify"]
    template: TemplateConfig
    sources_revision: Revision
    expected_base_url: str = Field(min_length=1, max_length=512)


class WorkflowDiagnosticInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connection_id: UUID | None = None
    expected_base_url: str | None = Field(default=None, min_length=1, max_length=512)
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


def _connections(db: Session) -> list[InvoiceOAConnection]:
    return db.scalars(select(InvoiceOAConnection).order_by(InvoiceOAConnection.base_url, InvoiceOAConnection.id)).all()


def _connection(db: Session, connection_id: UUID | None = None):
    """指定 ID 精确读取；未指定时仅在 0/1 台服务器下返回（兼容既有单连接调用）。"""
    if connection_id is not None:
        conn = db.get(InvoiceOAConnection, connection_id)
        if conn is None:
            raise NotFoundError("OA_CONNECTION_NOT_FOUND", "OA 服务器连接不存在")
        return conn
    rows = db.scalars(select(InvoiceOAConnection).order_by(InvoiceOAConnection.id).limit(2)).all()
    if len(rows) > 1:
        raise AppError(409, "OA_CONFIG_AMBIGUOUS", "存在多个 OA 连接，请指定具体服务器后操作")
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


def _templates(db: Session, conn: InvoiceOAConnection | None = None):
    q = select(InvoiceOATemplate).order_by(InvoiceOATemplate.template_code, InvoiceOATemplate.id)
    if conn is not None:
        q = q.where(InvoiceOATemplate.connection_id == conn.id)
    return db.scalars(q).all()


def _sources_revision(rows):
    return approval.digest([(t.id, t.connection_id, t.template_code, t.company, t.flow_name, t.enabled, t.field_map)
                            for t in rows])


def _clean_optional_label(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not cleaned.isprintable():
        raise AppError(422, "OA_CONFIG_INVALID", "名称不能含控制字符")
    return cleaned


def _in_use(db: Session, t: InvoiceOATemplate) -> bool:
    return bool(db.get(InvoiceSyncState, t.id) is not None
                or db.scalar(select(exists().where(InvoiceOAOrder.template_id == t.id))))


def config_view(db: Session):
    db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))
    conns = _connections(db)
    all_rows = _templates(db)
    tpl_counts: dict[UUID, int] = {}
    conn_in_use: set[UUID] = set()
    templates = []
    for t in all_rows:
        in_use = _in_use(db, t)
        tpl_counts[t.connection_id] = tpl_counts.get(t.connection_id, 0) + 1
        if in_use:
            conn_in_use.add(t.connection_id)
        fields, paid, unconfirmed = template_rules(t)
        templates.append({
            "id": str(t.id),
            "connection_id": str(t.connection_id),
            "template_code": t.template_code,
            "company": t.company,
            "flow_name": t.flow_name or "",
            "enabled": t.enabled,
            "in_use": in_use,
            "archive_id": (t.field_map or {}).get("archive_id"),
            "oa_template_id": (t.field_map or {}).get("oa_template_id"),
            "field_map": fields,
            "paid_values": paid,
            "unconfirmed_values": unconfirmed,
        })
    conn_views = []
    for c in conns:
        approved, rev = approval.http_grant(db, c)
        conn_views.append({
            "id": str(c.id),
            "name": c.name or "",
            "base_url": c.base_url,
            "rest_username": c.rest_username,
            "login_name": c.login_name,
            "password_set": bool(c.rest_password_enc),
            "enabled": c.enabled,
            "http_confirmed": approved,
            "http_revision": rev,
            "in_use": c.id in conn_in_use,
            "template_count": tpl_counts.get(c.id, 0),
        })
    first = conn_views[0] if conn_views else None
    _, default_http_rev = approval.http_grant(db, None)
    return {
        "sources_revision": _sources_revision(all_rows),
        "http_revision": first["http_revision"] if first else default_http_rev,
        "http_confirmed": first["http_confirmed"] if first else False,
        "connection": {
            "base_url": first["base_url"],
            "rest_username": first["rest_username"],
            "login_name": first["login_name"],
            "password_set": first["password_set"],
            "enabled": first["enabled"],
        } if first else None,
        "connections": conn_views,
        "templates": templates,
        "field_defaults": dict(mapper.DEFAULT_FIELDS),
    }


def _validate_templates(templates: list[TemplateConfig], default_conn_id: UUID | None = None,
                        valid_conn_ids: set[UUID] | None = None):
    keys = set()
    archives = set()
    for t in templates:
        cid = t.connection_id or default_conn_id
        if valid_conn_ids is not None and cid not in valid_conn_ids:
            raise AppError(422, "OA_CONNECTION_REQUIRED", "请为每条流程选择已保存的 OA 服务器")
        if not t.company.isprintable():
            raise AppError(422, "OA_CONFIG_INVALID", "公司名称不能含控制字符")
        _clean_optional_label(t.flow_name)
        if bool(t.archive_id) != bool(t.oa_template_id):
            raise AppError(422, "OA_ARCHIVE_INVALID", "请同时填写预归档目录 ID 和 OA 内部模板 ID")
        if t.archive_id:
            if (cid, t.archive_id) in archives:
                raise AppError(422, "OA_ARCHIVE_INVALID", "同一服务器的预归档目录不能重复绑定")
            archives.add((cid, t.archive_id))
        key = (cid, t.template_code)
        if key in keys:
            raise AppError(422, "OA_CONFIG_INVALID", "同一 OA 服务器下的模板编号不可重复")
        keys.add(key)
        _labels(t)


def _candidate(db, cfg):
    _validate_templates(cfg.templates)
    return _connection_candidate(db, cfg)


def _connection_candidate(db, cfg: ConnectionDraft, *, create_new: bool = False):
    if not cfg.rest_username.isprintable() or not cfg.login_name.isprintable():
        raise AppError(422, "OA_CONFIG_INVALID", "登录名不能含控制字符")
    _clean_optional_label(cfg.name)
    base = controlled_base(cfg.base_url, cfg.allow_http)
    conn = None if create_new else _connection(db, cfg.connection_id)
    if cfg.save_http_revision is not None:
        approval.check_revision(cfg.save_http_revision, approval.http_grant(db, conn)[1])
    password = cfg.password.get_secret_value() if cfg.password is not None else ""
    if not password:
        if not conn or (base, cfg.rest_username, cfg.login_name) != (conn.base_url, conn.rest_username, conn.login_name):
            raise AppError(422, "OA_PASSWORD_REQUIRED", "首次配置或更换地址、账号时须重新输入 REST 密码")
        password = crypto.decrypt_text(conn.rest_password_enc)
    return conn, base, password


def test_connection(db, cfg: ConnectionDraft):
    db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))
    # 新建连接测试时未传 connection_id 且库里已有连接，不报错，允许以新密码测试
    create_new = cfg.connection_id is None and len(_connections(db)) > 1
    _, base, password = _connection_candidate(db, cfg, create_new=create_new)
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


def _check_template_changes(db, old_rows: list[InvoiceOATemplate], matched: dict[UUID, TemplateConfig],
                            base_moved: set[UUID]):
    for t in old_rows:
        new = matched.get(t.id)
        if _in_use(db, t) and (
            t.connection_id in base_moved
            or new is None
            or t.company != new.company
            or t.template_code != new.template_code
            or (new.connection_id is not None and new.connection_id != t.connection_id)
        ):
            raise AppError(409, "OA_TEMPLATE_IN_USE", "已有同步记录的流程不能移除、更换服务器、模板编号或归属公司；可先停用")


def _write_connection(db, conn, cfg: ConnectionDraft, base, password, user_id):
    moved = conn is not None and conn.base_url != base
    changed = conn is not None and (moved or cfg.rest_username != conn.rest_username
                                    or cfg.login_name != conn.login_name
                                    or bool(cfg.password and cfg.password.get_secret_value()))
    if conn is None:
        conn = InvoiceOAConnection(adapter="seeyon")
        db.add(conn)
    conn.name = _clean_optional_label(cfg.name)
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


def _match_templates(old_rows: list[InvoiceOATemplate], requested: list[TemplateConfig], default_conn_id: UUID | None):
    by_id = {t.id: t for t in old_rows}
    by_key = {(t.connection_id, t.template_code): t for t in old_rows}
    matched: dict[UUID, TemplateConfig] = {}
    creating: list[tuple[UUID, TemplateConfig]] = []
    for item in requested:
        cid = item.connection_id or default_conn_id
        existing = by_id.get(item.id) if item.id else by_key.get((cid, item.template_code))
        if existing is not None:
            matched[existing.id] = item
        else:
            creating.append((cid, item))
    return matched, creating


def _template_map(new, fields):
    mapping = {"labels": fields, "paid_values": new.paid_values, "unconfirmed_values": new.unconfirmed_values}
    if new.archive_id:
        mapping.update(archive_id=new.archive_id, oa_template_id=new.oa_template_id)
    return mapping


def _write_templates(db, old_rows: list[InvoiceOATemplate], matched: dict[UUID, TemplateConfig],
                     creating: list[tuple[UUID, TemplateConfig]]):
    for t in old_rows:
        if t.id not in matched:
            db.delete(t)  # 已确认没有同步历史或单据。
    for t in old_rows:
        new = matched.get(t.id)
        if new is None:
            continue
        fields = _labels(new)
        if template_rules(t) != (fields, new.paid_values, new.unconfirmed_values):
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
        if new.connection_id is not None:
            t.connection_id = new.connection_id
        t.template_code = new.template_code
        t.company = new.company
        t.flow_name = _clean_optional_label(new.flow_name)
        t.enabled = new.enabled
        if any((t.field_map or {}).get(k) != getattr(new, k) for k in ("archive_id", "oa_template_id")):
            sync = db.get(InvoiceSyncState, t.id)
            if sync:
                sync.paused = True
                db.execute(delete(InvoiceArchiveItem).where(InvoiceArchiveItem.template_id == t.id))
                sync.archive_scan = sync.next_drain_at = sync.last_backfill_at = None
                sync.last_archive_at = sync.archive_page = sync.last_tracking_at = sync.tracking_cursor = None
                sync.failures = [f for f in sync.failures if f.get("mode") not in ("archive", "tracking", "backfill", "drain")]
                sync.next_retry_at = min((datetime.fromisoformat(f["retry_at"]) for f in sync.failures
                                          if f.get("retry_at")), default=None)
        t.field_map = _template_map(new, fields)
    for cid, new in creating:
        fields = _labels(new)
        t = InvoiceOATemplate(
            connection_id=cid,
            template_code=new.template_code,
            company=new.company,
            flow_name=_clean_optional_label(new.flow_name),
            enabled=new.enabled,
            field_map=_template_map(new, fields),
        )
        db.add(t)


def save_config(db, user_id, cfg: ConnectionConfig):
    """兼容既有单连接整组保存调用；连接和所有流程在同一事务内写入。"""
    _config_lock(db)
    conn, base, password = _candidate(db, cfg)
    old_rows = _templates(db, conn) if conn else []
    default_cid = conn.id if conn else None
    matched, creating = _match_templates(old_rows, cfg.templates, default_cid)
    base_moved = {conn.id} if conn and conn.base_url != base else set()
    _check_template_changes(db, old_rows, matched, base_moved)
    _verify_login(base, cfg, password)
    conn = _write_connection(db, conn, cfg, base, password, user_id)
    creating = [(cid or conn.id, item) for cid, item in creating]
    _write_templates(db, old_rows, matched, creating)
    audit.record(db, "invoice_oa_config", user_id=user_id, detail={"templates": len(cfg.templates), "enabled": cfg.enabled})
    db.commit()
    return config_view(db)


def save_connection(db, user_id, cfg: ConnectionDraft, *, create_new: bool = False):
    """允许零流程；仅核验并保存单台 OA 服务器连接，变更身份后须重新确认恢复同步。"""
    _config_lock(db)
    if create_new and len(_connections(db)) >= MAX_CONNECTIONS:
        raise AppError(422, "OA_CONNECTION_LIMIT", f"最多支持配置 {MAX_CONNECTIONS} 台 OA 服务器")
    conn, base, password = _connection_candidate(db, cfg, create_new=create_new)
    if conn is not None and base != conn.base_url and any(_in_use(db, t) for t in _templates(db, conn)):
        raise AppError(409, "OA_TEMPLATE_IN_USE", "已有同步记录的流程不能更换服务器地址")
    _verify_login(base, cfg, password)
    saved = _write_connection(db, conn, cfg, base, password, user_id)
    audit.record(db, "invoice_oa_config", user_id=user_id, target_type="invoice_oa_connection",
                 target_id=str(saved.id), detail={"scope": "connection", "enabled": cfg.enabled, "created": create_new})
    db.commit()
    return config_view(db)


def delete_connection(db, user_id, connection_id: UUID):
    """仅允许删除未挂载来源流程且无同步历史的 OA 服务器连接。"""
    _config_lock(db)
    conn = _connection(db, connection_id)
    if _templates(db, conn):
        raise AppError(409, "OA_CONNECTION_IN_USE", "请先移除或停用该服务器下的公司流程，再删除服务器连接")
    approval.set_http(db, conn, False, user_id)
    db.delete(conn)
    audit.record(db, "invoice_oa_config", user_id=user_id, target_type="invoice_oa_connection",
                 target_id=str(connection_id), detail={"scope": "connection_delete"})
    db.commit()
    return config_view(db)


def _saved_connection(db, *, connection_id: UUID | None = None, expected_base_url: str | None = None):
    c = _connection(db, connection_id)
    if c is None:
        raise AppError(409, "OA_CONNECTION_REQUIRED", "请先保存 OA 服务器连接")
    if expected_base_url is not None and c.base_url != expected_base_url:
        raise AppError(409, "OA_CONNECTION_CHANGED", "OA 服务器连接已更换，请重新读取配置后再操作")
    return c


def revoke_http(db, user_id, body: RevokeHttp, *, connection_id: UUID | None = None):
    """撤回不以地址仍获放行或 OA 可达为条件，不验连、不解密密码。"""
    _config_lock(db)
    cid = connection_id or body.connection_id
    conn = _saved_connection(db, connection_id=cid, expected_base_url=body.expected_base_url)
    approved, revision = approval.http_grant(db, conn)
    approval.check_revision(body.http_revision, revision)
    if not approved:
        raise AppError(409, "OA_APPROVAL_CHANGED", "当前连接未确认明文传输，请刷新后核对")
    approval.set_http(db, conn, False, user_id)
    approval.switch(db, False, user_id)
    db.commit()
    return config_view(db)


def save_templates(db, user_id, cfg: SourceConfig):
    """不读取密码、不发 OA 请求；支持多台 OA 服务器与同公司新旧多流程。"""
    _config_lock(db)
    conns = _connections(db)
    if not conns:
        raise AppError(409, "OA_CONNECTION_REQUIRED", "请先保存 OA 服务器连接")
    default_conn_id = conns[0].id if len(conns) == 1 else None
    if cfg.expected_base_url is not None and len(conns) == 1 and conns[0].base_url != cfg.expected_base_url:
        raise AppError(409, "OA_CONNECTION_CHANGED", "OA 服务器连接已更换，请重新读取配置后再操作")
    old_rows = _templates(db)
    if cfg.sources_revision is not None:
        approval.check_revision(cfg.sources_revision, _sources_revision(old_rows))
    _validate_templates(cfg.templates, default_conn_id=default_conn_id, valid_conn_ids={c.id for c in conns})
    matched, creating = _match_templates(old_rows, cfg.templates, default_conn_id)
    _check_template_changes(db, old_rows, matched, set())
    _write_templates(db, old_rows, matched, creating)
    audit.record(db, "invoice_oa_config", user_id=user_id, detail={"scope": "sources", "templates": len(cfg.templates)})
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


def archive_check(db: Session, body: ArchiveCheckInput):
    from app.invoice_oa.archive_check import check_archive

    draft = body.template
    _validate_templates([draft])
    if not draft.id or not draft.connection_id or (body.action == "verify" and not draft.archive_id):
        raise AppError(422, "OA_ARCHIVE_REQUIRED", "请选择已保存的流程，验证时需同时填写两个 ID")
    db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))
    rows = _templates(db)
    approval.check_revision(body.sources_revision, _sources_revision(rows))
    saved = next((t for t in rows if t.id == draft.id), None)
    if (not saved or saved.connection_id != draft.connection_id or saved.template_code != draft.template_code
            or saved.company != draft.company or template_rules(saved) != (
                _labels(draft), draft.paid_values, draft.unconfirmed_values)):
        raise AppError(409, "OA_SAMPLE_SOURCE_CHANGED", "请先保存流程来源和字段映射，再检查在途配置")
    conn = _saved_connection(db, connection_id=saved.connection_id, expected_base_url=body.expected_base_url)
    if not conn.enabled or not conn.rest_password_enc:
        raise AppError(409, "OA_CONNECTION_REQUIRED", "请先启用已保存的只读连接")
    http = conn.base_url.startswith("http://")
    if http and not approval.http_grant(db, conn)[0]:
        raise AppError(409, "OA_HTTP_NOT_CONFIRMED", "请先核对已保存的内网 HTTP 传输确认")
    base = controlled_base(conn.base_url, allow_http=http)
    requested = (draft.archive_id, draft.oa_template_id) if body.action == "verify" else None
    other_folders = {(t.field_map or {}).get("archive_id") for t in rows
                     if t.id != saved.id and t.connection_id == conn.id}
    if requested and draft.archive_id in other_folders:
        return {"steps": [], "reason": "duplicate"}
    samples = []
    if not requested:
        samples = list(db.scalars(select(InvoiceOAOrder.flow_id).where(
            InvoiceOAOrder.template_id == saved.id,
            (InvoiceOAOrder.flow_state.is_(None) | (InvoiceOAOrder.flow_state == 0))
        ).order_by(InvoiceOAOrder.declared_at.desc().nullslast(), InvoiceOAOrder.id).limit(3)))
    try:
        with OAClient(base, allow_http=http, timeout=8) as client:
            password = crypto.decrypt_text(conn.rest_password_enc)
            client.login(conn.rest_username, password, login_name=conn.login_name)
            if requested or not samples:
                client.login(conn.rest_username, password)
            result = check_archive(client, saved.template_code, template_rules(saved), samples, requested)
    except OAError as exc:
        reason = "permission" if exc.code in ("unauthorized", "credentials", "binding", "forbidden") else "unavailable"
        return {"steps": [], "reason": reason}
    if result.get("archive_id") and result["archive_id"] in other_folders:
        return {"steps": [], "reason": "duplicate"}
    return result


def diagnose_workflow(db, user_id, body: WorkflowDiagnosticInput):
    """使用已保存连接；仅载入本次选中的来源配置，不读其他表单草稿。"""
    _validate_templates([body.template])
    db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))
    cid = body.connection_id or body.template.connection_id
    conn = _saved_connection(db, connection_id=cid, expected_base_url=body.expected_base_url)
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
                if not form.attachment_ref:
                    report(at, "unverified", "NO_MATCHING_ATTACHMENT", 0)
                    return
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
                sample_ref = next((ref for ref in refs if ref.extension in ("pdf", "zip", "rar", "7z", "ofd", "xml")), None)
                if sample_ref is None:
                    report(at, "unverified", "NO_SAMPLE_PDF")
                    return
                client.download(sample_ref.file_id, sample_ref.extension, expected_size=sample_ref.size)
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
