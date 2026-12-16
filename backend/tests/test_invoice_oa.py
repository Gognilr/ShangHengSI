"""V39-I-02：设置 API 用虚构的五接口 OA 回放；不会访问实际网络或业务数据。"""
import json
import logging
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select

from app.db.base import utcnow
from app.db.models import (
    AuditLog, InvoiceIdentity, InvoiceOAAttachment, InvoiceOAConnection, InvoiceOAOrder,
    InvoiceOATemplate, InvoiceRiskEvent, InvoiceSource, InvoiceSyncState,
)
from app.invoice_oa import client as oa_client, config_service
from app.security.crypto import decrypt_text
from tests.test_invoice_folder import actor  # noqa: F401
from tests.test_tasks_api import files_dir  # noqa: F401

# 测试专用的虚构身份、地址和财务字段；所有请求经 MockTransport 截获。
BASE = "https://192.168.230.201:9443/seeyon"
PASSWORD, BAD_PASSWORD = "fake-OA-pass-V39", "fake-OA-wrong-V39"
TOKEN, BOUND = "mock-rest-token-012345", "mock-bound-token-678901"
FLOW = "-9007199254740912345"
FILE = "-9007199254740912343"
CONTROL = "0009007199254740912344"
PRIVATE_FORM, PRIVATE_BANK = "FICTITIOUS-ORDER-1789", "FICTITIOUS-BANK-ONLY-IN-MOCK"
PDF = (Path(__file__).parent / "fixtures" / "invoice" / "vat_special.pdf").read_bytes()


class Replay:
    mode = "ok"

    def __init__(self):
        self.calls = []

    def respond(self, req):
        path = req.url.path.removeprefix("/seeyon/rest/")
        assert req.url.host == "192.168.230.201"
        self.calls.append((req.method, path))
        if path == "token":
            assert req.method == "POST"
            body = json.loads(req.content)
            if body["password"] != PASSWORD:
                return httpx.Response(401, json={"success": False, "message": BAD_PASSWORD})
            return httpx.Response(200, json={"id": BOUND, "bindingUser": {"id": "fictional-user"}}
                                  if body.get("loginName") else {"id": TOKEN, "bindingUser": None})
        token = req.url.params["token"]
        if path == "docs/search":
            assert token == BOUND and req.method == "POST"
            assert json.loads(req.content) == {"archiveID": "-000123", "pageNo": 1, "pageSize": 10}
            return httpx.Response(200, json={"pageNo": 1, "total": 1, "data": [{"source_id": "71", "is_folder": False}]})
        assert req.method == "GET"
        if path == "collaboration/v1/web/new/baseInfo":
            assert token == BOUND
            template = "90071992547409935"
            key = req.url.params.get("summaryId", FLOW)
            return httpx.Response(200, json={"data": {"businessData": {
                "summary": {"archiveId": "-000123" if key == FLOW else "-88", "id": key, "templateId": template},
                "template": {"id": template, "templeteNumber": "MOCK_A"}, "urlParam": {"affairId": "71"}}}})
        if path == f"flow/state/{FLOW}":
            assert token == TOKEN
            return httpx.Response(200, json=0 if self.mode == "closed" else 3)
        if path.startswith("flow/FromFinish/"):
            assert token == TOKEN
            return httpx.Response(200, json=[] if self.mode == "empty" else [int(FLOW)])
        if path == f"flow/data/{FLOW}":
            assert token == TOKEN
            detail = {"formContent": {"values": [
                {"displayName": "申报编号", "value": PRIVATE_FORM},
                {"displayName": "电子发票附件", "value": CONTROL},
                {"displayName": "支付情况", "value": "已支付"},
                {"displayName": "申报日期", "value": "2026-01-02"},
                {"displayName": "支付时间", "value": "2026-01-03"},
                {"displayName": "银行账号", "value": PRIVATE_BANK},
            ]}, "attachmentList": []}
            if self.mode in ("archive", "html"):
                detail.update(flowId=FLOW, flowState=3)
            return httpx.Response(200, json=detail)
        if path == f"coll/attachments/{FLOW}/0":
            assert token == TOKEN
            if self.mode == "2248":
                return httpx.Response(200, json={"success": False, "code": 2248, "message": PRIVATE_BANK})
            return httpx.Response(200, json=[
                {"reference": FLOW, "subReference": "8", "id": "910", "fileUrl": "911",
                 "filename": "other.pdf", "extension": "pdf", "size": len(PDF)},
                {"reference": FLOW, "subReference": "9" if self.mode == "unmatched" else CONTROL,
                 "id": "912", "fileUrl": int(FILE), "filename": "虚构附件.pdf", "extension": "pdf", "size": len(PDF)},
            ])
        if path == f"attachment/file/{FILE}":
            assert token == BOUND
            if self.mode == "html":
                return httpx.Response(200, content=b"<html>not a PDF</html>".ljust(len(PDF)))
            return httpx.Response(200, content=PDF, headers={"content-type": "application/pdf"})
        pytest.fail("诊断链出现意外的请求")


URL = "/api/v1/admin/invoice-oa"
STEPS = ["network", "rest_login", "flow_list", "flow_detail", "mapping", "attachments", "bound_login", "download"]


@pytest.fixture
def replay(monkeypatch):
    target = Replay()
    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", BASE)
    real = oa_client.OAClient

    def offline(base_url, **kwargs):
        return real(base_url, transport=httpx.MockTransport(target.respond), **kwargs)

    monkeypatch.setattr(config_service, "OAClient", offline)
    return target


def _config():
    return {"base_url": BASE, "rest_username": "mock-integration", "login_name": "mock-reader",
            "password": PASSWORD, "enabled": True, "templates": [
                {"company": "虚构甲公司", "template_code": "MOCK_A", "enabled": True, "field_map": {}},
                {"company": "虚构乙公司", "template_code": "MOCK_B", "enabled": True, "field_map": {}},
            ]}


def _diagnose(config):
    return {"config": config, "template_code": "MOCK_A", "start": "2026-01-01", "end": "2026-01-07",
            "sample_flow_id": FLOW}


def _request(actor, method, route, payload):
    client, csrf = actor
    return client.request(method, URL + route, json=payload, headers={"X-CSRF-Token": csrf})


def _no_sensitive(text):
    for value in (PASSWORD, BAD_PASSWORD, TOKEN, BOUND, FLOW, FILE, CONTROL, PRIVATE_FORM, PRIVATE_BANK):
        assert value not in text, "响应、日志或审计含有本不应提供给管理端的内容"


def test_archive_check_scoped_draft_only(replay, actor, files_dir, db_sessionmaker):
    admin = actor("archive-admin", "sys.invoice_oa")
    other = actor("archive-other", "use.invoice_folder")
    saved = _request(admin, "PUT", "/config", _config()).json()
    tpl = saved["templates"][0]
    body = dict(template=tpl, expected_base_url=BASE, sources_revision=saved["sources_revision"], action="identify")
    replay.calls.clear()
    assert _request(other, "POST", "/archive-check", body).status_code == 403
    assert _request(admin, "POST", "/archive-check", {**body, "sources_revision": "a"*64}).status_code == 409
    assert not replay.calls
    result = _request(admin, "POST", "/archive-check", body)
    assert result.headers["cache-control"] == "no-store"
    assert result.json() == {"steps": ["history", "directory", "template"], "reason": "ok",
                             "samples": 1, "archive_id": "-000123", "oa_template_id": "90071992547409935"}
    body["action"] = "verify"
    tpl.update(archive_id="-000123", oa_template_id="321")
    assert _request(admin, "POST", "/archive-check", body).json()["reason"] == "mismatch"
    assert not any(path.startswith("flow/state") for _, path in replay.calls)
    tpl.update(oa_template_id="90071992547409935")
    replay.mode = "closed"
    assert _request(admin, "POST", "/archive-check", body).json()["reason"] == "no_active"
    replay.mode = "archive"
    response = _request(admin, "POST", "/archive-check", body)
    assert response.json() == {"steps": ["directory", "template", "form", "control", "download"], "reason": "ok"}
    assert sum(path.startswith("attachment/file") for _, path in replay.calls) == 1
    replay.mode = "html"
    failed = _request(admin, "POST", "/archive-check", body)
    assert failed.json() == {"steps": ["directory", "template", "form", "control"], "reason": "download_failed"}
    _no_sensitive(failed.text)
    assert admin[0].get(URL + "/config").json()["templates"][0]["archive_id"] is None
    with db_sessionmaker.begin() as db:
        assert db.scalar(select(func.count()).select_from(InvoiceOAOrder)) == 0
        source = db.scalar(select(InvoiceOATemplate).where(InvoiceOATemplate.template_code == "MOCK_A"))
        for flow in (FLOW, "1234"):
            db.add(InvoiceOAOrder(template_id=source.id, flow_id=flow, company=source.company))
    body["action"] = "identify"
    assert _request(admin, "POST", "/archive-check", body).json() == {"steps": [], "reason": "conflict"}


def test_admin_guard_persisted_password_and_non_destructive_replacement(replay, actor, files_dir, db_sessionmaker, caplog):
    caplog.set_level(logging.INFO)
    admin = actor("oa_admin", "sys.invoice_oa")
    accountant = actor("accountant", "content.invoice_audit", "sys.ops")
    conf = _config()
    # 管理财务风险、运维权限均不自动获得 OA 密码、连接配置与诊断权限。
    assert accountant[0].get(URL + "/config").status_code == 403
    assert _request(accountant, "POST", "/diagnose", _diagnose(conf)).status_code == 403
    assert _request(accountant, "PUT", "/config", conf).status_code == 403
    assert replay.calls == []
    assert admin[0].get(URL + "/config").json()["connection"] is None
    draft = {key: value for key, value in conf.items() if key != "templates"}
    assert _request(accountant, "POST", "/test-connection", draft).status_code == 403
    tested = _request(admin, "POST", "/test-connection", draft)
    assert tested.json() == {"ok": True}
    assert admin[0].get(URL + "/config").json()["connection"] is None
    replay.calls.clear()
    saved = _request(admin, "PUT", "/config", conf)
    assert saved.is_success, saved.text
    assert replay.calls.count(("POST", "token")) == 2
    public = admin[0].get(URL + "/config").json()
    assert public["connection"]["password_set"] and {t["template_code"] for t in public["templates"]} == {"MOCK_A", "MOCK_B"}
    with db_sessionmaker() as db:
        ciphertext = db.scalars(select(InvoiceOAConnection.rest_password_enc)).one()
        assert decrypt_text(ciphertext) == PASSWORD and PASSWORD.encode() not in ciphertext
    # 错口令不能替换已验证的密文；省略密码却更换账号也不能向新身份投递旧凭据。
    rejected = _request(admin, "PUT", "/config", {**conf, "password": BAD_PASSWORD})
    assert rejected.is_client_error or rejected.is_server_error
    bad_test = _request(admin, "POST", "/test-connection", {**draft, "password": BAD_PASSWORD})
    assert bad_test.json()["code"] == "OA_TEST_UNAUTHORIZED"
    assert admin[0].get(URL + "/config").json() == public
    conf.pop("password")
    retained = _request(admin, "POST", "/diagnose", _diagnose(conf))
    assert retained.is_success and retained.json()["status"] == "passed"  # 仍能使用原先验证过的密码
    before = len(replay.calls)
    switched = _request(admin, "POST", "/diagnose", _diagnose({**conf, "rest_username": "mock-other"}))
    assert not switched.is_success or switched.json()["status"] != "passed"
    assert len(replay.calls) == before
    with db_sessionmaker() as db:
        row = db.scalars(select(InvoiceOAConnection)).one()
        assert row.rest_password_enc == ciphertext and row.rest_username == "mock-integration"
        audit = list(db.scalars(select(AuditLog.detail)))
        assert {"invoice_oa_config", "invoice_oa_diagnose"} <= set(db.scalars(select(AuditLog.action)))
    _no_sensitive(saved.text + rejected.text + retained.text + switched.text + json.dumps(public, ensure_ascii=False)
                  + json.dumps(audit, ensure_ascii=False) + caplog.text)


def test_eight_step_receipt_exact_attachment_and_no_business_import(replay, actor, files_dir, db_sessionmaker, caplog):
    caplog.set_level(logging.INFO)
    admin = actor("diagnostician", "sys.invoice_oa")
    result = _request(admin, "POST", "/diagnose", _diagnose(_config()))
    assert result.is_success, result.text
    receipt = result.json()
    assert receipt["status"] == "passed" and receipt["field_verified"] is False
    assert [(step["key"], step["status"]) for step in receipt["steps"]] == [(key, "passed") for key in STEPS]
    assert replay.calls == [
        ("POST", "token"), ("GET", "flow/FromFinish/MOCK_A/2026-01-01/2026-01-07"),
        ("GET", f"flow/data/{FLOW}"), ("GET", f"coll/attachments/{FLOW}/0"), ("POST", "token"),
        ("GET", f"attachment/file/{FILE}"),
    ]
    # 诊断不是导入：不留候选配置、明细、单据、附件、身份、风险或下载的原件。
    with db_sessionmaker() as db:
        for table in (InvoiceOAConnection, InvoiceOATemplate, InvoiceOAOrder, InvoiceOAAttachment,
                      InvoiceIdentity, InvoiceSource, InvoiceRiskEvent):
            assert db.scalar(select(func.count()).select_from(table)) == 0
        audit = list(db.scalars(select(AuditLog.detail)))
    assert not any(p.is_file() for p in files_dir.rglob("*"))
    _no_sensitive(result.text + json.dumps(audit, ensure_ascii=False) + caplog.text)


@pytest.mark.parametrize("mode,step,outcome", [
    ("401", "rest_login", "failed"),
    ("empty", "flow_list", "unverified"),
    ("2248", "attachments", "failed"),
    ("unmatched", "attachments", "unverified"),
    ("html", "download", "failed"),
])
def test_diagnostic_short_circuit_and_sanitized_evidence(mode, step, outcome, replay, actor, files_dir, caplog):
    caplog.set_level(logging.INFO)
    replay.mode = mode
    admin = actor("diagnostician", "sys.invoice_oa")
    conf = _config()
    if mode == "401":
        conf["password"] = BAD_PASSWORD
    result = _request(admin, "POST", "/diagnose", _diagnose(conf))
    assert result.is_success, result.text
    receipt = result.json()
    assert receipt["status"] == outcome and receipt["field_verified"] is False
    steps = receipt["steps"]
    i = STEPS.index(step)
    assert [s["key"] for s in steps] == STEPS
    assert all(s["status"] == "passed" for s in steps[:i])
    assert steps[i]["status"] == outcome
    assert all(s["status"] == "unverified" for s in steps[i + 1:])
    if mode in ("401", "2248"):
        assert steps[i]["code"] == {"401": "unauthorized", "2248": "permission_2248"}[mode]
    assert all(s["code"] == "NOT_RUN" for s in steps[i + 1:])
    assert (("GET", f"attachment/file/{FILE}") in replay.calls) == (step == "download")
    _no_sensitive(result.text + caplog.text)

def test_split_connection_and_sources_persist_independently(replay, actor, files_dir, db_sessionmaker):
    admin = actor("oa_split_admin", "sys.invoice_oa")
    other = actor("oa_split_other", "sys.ops", "content.invoice_audit")
    combined = _config()
    templates = combined.pop("templates")
    sources = {"expected_base_url": BASE, "templates": templates}
    for method, route, payload in (
        ("POST", "/address-status", {"base_url": BASE}), ("PUT", "/connection", combined),
        ("PUT", "/sources", sources), ("POST", "/diagnose-workflow", {
            "expected_base_url": BASE, "template": templates[0], "start": "2026-01-01", "end": "2026-01-07",
        }),
    ):
        assert _request(other, method, route, payload).status_code == 403
    assert _request(admin, "PUT", "/sources", sources).json()["code"] == "OA_CONNECTION_REQUIRED"
    assert replay.calls == []
    r = _request(admin, "PUT", "/connection", combined)
    assert r.is_success and r.json()["templates"] == []
    assert r.json()["connection"]["password_set"] and replay.calls == [("POST", "token"), ("POST", "token")]
    replay.calls.clear()
    r = _request(admin, "PUT", "/sources", sources)
    assert r.is_success and len(r.json()["templates"]) == 2 and replay.calls == []
    with db_sessionmaker() as db:
        conn_id, secret = db.execute(select(InvoiceOAConnection.id, InvoiceOAConnection.rest_password_enc)).one()
        template = db.scalars(select(InvoiceOATemplate).where(InvoiceOATemplate.template_code == "MOCK_A")).one()
        template_id = template.id
        db.add(InvoiceSyncState(template_id=template_id, paused=False, updated_at=utcnow()))
        db.commit()

    rejected = _request(admin, "PUT", "/connection", {**combined, "password": BAD_PASSWORD})
    assert rejected.json()["code"] == "OA_TEST_UNAUTHORIZED"
    replay.calls.clear()
    bad_orig = _request(admin, "PUT", "/sources", {**sources, "expected_base_url": BASE.replace("9443", "9444")})
    assert bad_orig.json()["code"] == "OA_CONNECTION_CHANGED"
    bad_company = _request(admin, "PUT", "/sources", {**sources, "templates": [
        {**templates[0], "company": "虚构新公司"}, templates[1],
    ]})
    assert bad_company.json()["code"] == "OA_TEMPLATE_IN_USE"
    with db_sessionmaker() as db:
        db.get(InvoiceOAConnection, conn_id).enabled = False
        db.get(InvoiceSyncState, template_id).window_cursor = "old-progress"
        db.commit()
    assert _request(admin, "PUT", "/connection", {k: v for k, v in combined.items() if k != "password"}).is_success
    assert replay.calls == [("POST", "token"), ("POST", "token")]
    replay.calls.clear()
    with db_sessionmaker() as db:
        sync = db.get(InvoiceSyncState, template_id)
        assert sync.paused is True and sync.window_cursor == "old-progress"
        db.get(InvoiceOATemplate, template_id).enabled = False
        sync.paused = False
        db.commit()
    assert _request(admin, "PUT", "/sources", sources).is_success and replay.calls == []
    with db_sessionmaker() as db:
        sync = db.get(InvoiceSyncState, template_id)
        assert sync.paused is True and sync.window_cursor == "old-progress"
    with db_sessionmaker.begin() as db:
        db.get(InvoiceSyncState, template_id).paused = False
    monitor = {**templates[0], "archive_id": "-00123"}
    assert _request(admin, "PUT", "/sources", {**sources, "templates": [monitor, templates[1]]}).status_code == 422
    monitor["oa_template_id"] = "90071992547409931"
    result = _request(admin, "PUT", "/sources", {**sources, "templates": [monitor, templates[1]]})
    assert result.is_success and not replay.calls
    saved = next(t for t in result.json()["templates"] if t["archive_id"])
    assert saved["archive_id"] == "-00123" and saved["oa_template_id"] == monitor["oa_template_id"]
    with db_sessionmaker() as db:
        sync = db.get(InvoiceSyncState, template_id)
        assert sync.paused and sync.window_cursor == "old-progress"
    # 只有显式变更映射才使旧覆盖失效，不能替换已有来源 ID 或凭据。
    changed = {**templates[0], "field_map": {"order_number": "凭证号"}}
    r = _request(admin, "PUT", "/sources", {**sources, "templates": [changed, templates[1]]})
    assert r.is_success and replay.calls == []
    with db_sessionmaker() as db:
        assert db.get(InvoiceOAConnection, conn_id).rest_password_enc == secret
        assert db.get(InvoiceOATemplate, template_id).field_map["labels"]["order_number"] == "凭证号"
        assert db.get(InvoiceSyncState, template_id).paused is True
        assert db.get(InvoiceSyncState, template_id).window_cursor is None


def test_address_preflight_and_http_reconfirmation_do_not_send_credentials(replay, actor, files_dir, monkeypatch):
    admin = actor("oa_http_admin", "sys.invoice_oa")
    http_base = BASE.replace("https://", "http://")
    monkeypatch.delenv("INVOICE_OA_ALLOWED_BASE_URLS")
    assert _request(admin, "POST", "/address-status", {"base_url": http_base}).json()["status"] == "not_configured"
    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", "invalid entry")
    assert _request(admin, "POST", "/address-status", {"base_url": http_base}).json()["status"] == "invalid_allowlist"
    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", http_base)
    assert _request(admin, "POST", "/address-status", {"base_url": "https://example.com"}).json()["status"] == "invalid_address"
    assert _request(admin, "POST", "/address-status", {"base_url": BASE}).json()["status"] == "not_allowed"
    r = _request(admin, "POST", "/address-status", {"base_url": http_base})
    assert r.json() == {"status": "allowed", "requires_http_confirmation": True}
    assert r.headers["Cache-Control"] == "no-store"
    draft = {key: value for key, value in _config().items() if key != "templates"} | {"base_url": http_base}
    assert not _request(admin, "PUT", "/connection", draft).is_success
    assert replay.calls == []
    assert _request(admin, "PUT", "/connection", {**draft, "allow_http": True}).is_success
    replay.calls.clear()
    flow = {"expected_base_url": http_base, "template": _config()["templates"][0],
            "start": "2026-01-01", "end": "2026-01-07"}
    assert not _request(admin, "POST", "/diagnose-workflow", flow).is_success
    assert replay.calls == []


@pytest.mark.parametrize("suffix", ["/seeyon/", ""])
def test_scoped_http_approval_survives_normalization_and_revokes_without_oa(
        replay, actor, files_dir, monkeypatch, db_sessionmaker, login, suffix):
    from app.db.models import Setting
    from app.invoice_oa.approval import digest

    admin = actor("oa_grant", "sys.invoice_oa")
    other = actor("oa_other", "sys.ops")
    base = BASE.replace("https://", "http://")
    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", base + "," + BASE)
    draft = {key: value for key, value in _config().items() if key != "templates"}
    draft.update(base_url=base.removesuffix("/seeyon") + suffix, allow_http=True)
    view = lambda: admin[0].get(URL + "/config").json()
    assert not view()["http_confirmed"]
    assert _request(admin, "POST", "/test-connection", draft).is_success
    assert not view()["http_confirmed"]  # 草稿测试不持久化
    draft["save_http_revision"] = view()["http_revision"]
    assert not _request(admin, "PUT", "/connection", {**draft, "password": BAD_PASSWORD}).is_success
    assert not view()["http_confirmed"]
    r = _request(admin, "PUT", "/connection", draft)
    assert r.is_success and r.json()["connection"]["base_url"] == base
    assert r.json() == view() and view()["http_confirmed"]
    _no_sensitive(r.text)
    with db_sessionmaker() as db:
        conn = db.scalar(select(InvoiceOAConnection))
        stored = db.get(Setting, "invoice_oa.http_grant").value
        assert conn.base_url == base and stored["scope"] == digest(conn.id, base)
        assert digest(stored) == r.json()["http_revision"]
        assert PASSWORD not in str(stored) and base not in str(stored)
    admin = login("oa_grant")  # 新客户端、新会话，不带连接草稿或旧页面复选状态
    assert view() == r.json()
    sample = {"expected_base_url": base, "template": _config()["templates"][0],
              "start": "2026-01-01", "end": "2026-01-07", "allow_http": True}
    for t in _config()["templates"]:
        diagnosed = _request(admin, "POST", "/diagnose-workflow", {**sample, "template": t})
        assert diagnosed.is_success and all(s["status"] == "passed" for s in diagnosed.json()["steps"][:3])
        assert diagnosed.json()["steps"][3]["code"] == "SAMPLE_NOT_SELECTED"
    assert _request(admin, "PUT", "/sources", {
        "expected_base_url": base, "templates": _config()["templates"]}).json()["http_confirmed"]
    gate = admin[0].get(URL + "/sync").json()
    assert gate["blocked_reason"] is None and not gate["live_allowed"]
    assert _request(admin, "PUT", "/sync/switch", {
        "enabled": True, "confirmed": True, "revision": gate["revision"]}).json()["live_allowed"]
    replay.calls.clear()
    for changed in [BASE, base.replace("9443", "9444"), base.replace("201", "202")]:
        assert _request(admin, "POST", "/diagnose-workflow", {**sample, "expected_base_url": changed}).status_code == 409
    revoke = {"expected_base_url": base, "http_revision": view()["http_revision"]}
    assert _request(other, "PUT", "/revoke-http", revoke).status_code == 403
    monkeypatch.delenv("INVOICE_OA_ALLOWED_BASE_URLS")
    assert _request(admin, "PUT", "/revoke-http", revoke).is_success
    with db_sessionmaker() as db:
        assert db.get(Setting, "invoice_oa.http_grant").value["scope"] is None
        assert db.get(Setting, "invoice_oa.sync_gate").value["enabled"] is False
    assert not admin[0].get(URL + "/sync").json()["live_allowed"]
    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", base + "," + BASE)
    assert not view()["http_confirmed"]
    assert _request(admin, "POST", "/diagnose-workflow", sample).status_code == 409
    assert _request(admin, "PUT", "/connection", draft).status_code == 409  # 撤回前的旧页面
    assert _request(admin, "POST", "/test-connection", draft).status_code == 409
    assert replay.calls == []
    with db_sessionmaker() as db:
        events = db.scalars(select(AuditLog.detail).where(AuditLog.action == "invoice_oa_http_grant")).all()
        assert len(events) == 2 and {e["approved"] for e in events} == {True, False}
        _no_sensitive(str(events))
    draft["save_http_revision"] = view()["http_revision"]
    assert _request(admin, "PUT", "/connection", draft).json()["http_confirmed"]
    assert not _request(admin, "PUT", "/connection", {
        **draft, "base_url": BASE, "save_http_revision": view()["http_revision"], "allow_http": False,
    }).json()["http_confirmed"]
    assert not _request(admin, "PUT", "/connection", {
        **draft, "save_http_revision": None,  # 旧客户端仅一次性同意
    }).json()["http_confirmed"]


def test_selected_source_empty_and_unmatched_samples_are_not_full_passes(replay, actor, files_dir, db_sessionmaker):
    admin = actor("oa_sample_admin", "sys.invoice_oa")
    conf = _config()
    templates = conf.pop("templates")
    assert _request(admin, "PUT", "/connection", conf).is_success
    sample = {"expected_base_url": BASE, "template": templates[0], "start": "2026-01-01", "end": "2026-01-07"}
    for requested, code in (({}, "SAMPLE_NOT_SELECTED"), ({"sample_flow_id": "-9007199254740912346"}, "SAMPLE_NOT_IN_RANGE")):
        replay.calls.clear()
        r = _request(admin, "POST", "/diagnose-workflow", {**sample, **requested})
        assert r.is_success and r.json()["status"] == "unverified"
        assert r.json()["steps"][3]["code"] == code
        assert replay.calls == [("POST", "token"), ("GET", "flow/FromFinish/MOCK_A/2026-01-01/2026-01-07")]
    assert _request(admin, "POST", "/diagnose-workflow", {**sample, "sample_flow_id": "MOCK_DOC1"}).status_code == 422
    r = _request(admin, "POST", "/diagnose-workflow", {**sample, "sample_flow_id": FLOW})
    assert r.is_success and r.json()["status"] == "passed" and r.json()["field_verified"] is False
    _no_sensitive(r.text)
    with db_sessionmaker() as db:
        assert not db.scalars(select(InvoiceOATemplate)).all()  # 诊断所选草稿不保存。


def test_pick_by_order_number_rechecks_scope_and_detail_without_exposing_flow_or_importing(
        replay, actor, files_dir, db_sessionmaker, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    admin = actor("oa_pick_admin", "sys.invoice_oa")
    other = actor("oa_pick_other", "content.invoice_audit")
    conf = _config()
    body = {"expected_base_url": BASE, "template": conf["templates"][0],
            "start": "2026-01-01", "end": "2026-01-07"}
    lookup = {**body, "picker": {"offset": 0}}
    route = "/diagnose-workflow"
    assert _request(other, "POST", route, lookup).status_code == 403
    assert _request(admin, "PUT", "/config", conf).is_success
    replay.calls.clear()
    draft = {**body["template"], "field_map": {"order_number": "经办人"}}
    assert _request(admin, "POST", route, {**lookup, "template": draft}).status_code == 409
    assert _request(admin, "POST", route, {**lookup, "sample_flow_id": FLOW}).status_code == 422
    assert not replay.calls
    r = _request(admin, "POST", route, lookup)
    assert r.is_success and r.headers["Cache-Control"] == "no-store"
    assert r.json()["status"] == "unverified" and r.json()["steps"][3]["code"] == "SAMPLE_NOT_SELECTED"
    page = r.json()["samples"]
    assert page["total"] == page["next_offset"] == 1 and page["skipped"] == 0
    item, = page["items"]
    assert set(item) == {"order_number", "index", "proof"} and item["order_number"] == PRIVATE_FORM
    _no_sensitive(r.text.replace(PRIVATE_FORM, ""))
    assert replay.calls == [("POST", "token"), ("GET", "flow/FromFinish/MOCK_A/2026-01-01/2026-01-07"),
                            ("GET", f"flow/data/{FLOW}")]
    chosen = {**body, "picker": {"revision": page["revision"], "index": item["index"], "proof": item["proof"]}}
    replay.calls.clear()
    for change in ({"template": conf["templates"][1]}, {"end": "2026-01-08"}):
        result = _request(admin, "POST", route, {**chosen, **change})
        assert result.json()["steps"][3]["code"] == "SAMPLE_LIST_CHANGED"
    assert not any(path.startswith("flow/data/") for _, path in replay.calls)
    replay.mode = "empty"
    assert _request(admin, "POST", route, chosen).json()["steps"][2]["code"] == "NO_FLOWS"
    replay.mode = "ok"
    with monkeypatch.context() as m:
        m.setattr(oa_client.OAClient, "detail", lambda *args: {"formContent": {"values": [
            {"displayName": "申报编号", "value": "MOCK-CHANGED"},
        ]}})
        assert _request(admin, "POST", route, chosen).json()["steps"][3]["code"] == "SAMPLE_NUMBER_CHANGED"
    assert not any("attachment" in path for _, path in replay.calls)
    result = _request(admin, "POST", route, chosen)
    assert result.json()["status"] == "passed" and "samples" not in result.json()
    assert replay.calls[-3:] == [("GET", f"coll/attachments/{FLOW}/0"), ("POST", "token"),
                                ("GET", f"attachment/file/{FILE}")]
    with db_sessionmaker() as db:
        for table in (InvoiceOAOrder, InvoiceOAAttachment, InvoiceIdentity, InvoiceSyncState):
            assert db.scalar(select(func.count()).select_from(table)) == 0
        _no_sensitive(result.text + caplog.text + str(list(db.scalars(select(AuditLog.detail)))))
    assert not any(p.is_file() for p in files_dir.rglob("*"))


def test_picker_pages_only_returned_ids_and_skips_missing_numbers(replay, actor, files_dir, monkeypatch):
    admin = actor("oa_page_admin", "sys.invoice_oa")
    conf = _config()
    assert _request(admin, "PUT", "/config", conf).is_success
    body = {"expected_base_url": BASE, "template": conf["templates"][0],
            "start": "2026-01-01", "end": "2026-01-07"}
    calls = []
    flows = [f"-{n:06}" for n in range(1, 12)]

    def detail(_, flow):
        calls.append(flow)
        return {"formContent": {"values": [] if flow == flows[1] else [
            {"displayName": "申报编号", "displayValue": "MOCK" + flow, "value": None},
        ]}}

    monkeypatch.setattr(oa_client.OAClient, "finished", lambda *args: [*reversed(flows), flows[0]])
    monkeypatch.setattr(oa_client.OAClient, "detail", detail)
    route = "/diagnose-workflow"
    page = _request(admin, "POST", route, {**body, "picker": {"offset": 0}}).json()["samples"]
    assert page["total"] == 11 and page["next_offset"] == 10 and page["skipped"] == 1
    assert len(page["items"]) == 9 and calls == flows[:10]
    more = {"offset": 10, "revision": page["revision"]}
    second = _request(admin, "POST", route, {**body, "picker": more}).json()["samples"]
    assert second["items"][0]["order_number"] == "MOCK-000011" and calls == flows
    flows.pop(0)
    stale = _request(admin, "POST", route, {**body, "picker": more}).json()
    assert stale["steps"][3]["code"] == "SAMPLE_LIST_CHANGED" and "samples" not in stale


def test_stale_source_bundle_cannot_replace_other_company(replay, actor, files_dir):
    admin = actor("oa-source-conflict", "sys.invoice_oa")
    draft = _config()
    templates = draft.pop("templates")
    old = _request(admin, "PUT", "/connection", draft).json()
    replay.calls.clear()
    body = {"expected_base_url": BASE, "templates": templates, "sources_revision": old["sources_revision"]}
    current = _request(admin, "PUT", "/sources", body)
    assert current.is_success and current.json()["sources_revision"] != old["sources_revision"]
    failed = _request(admin, "PUT", "/sources", {**body, "templates": templates[:1]})
    assert failed.status_code == 409 and failed.json()["code"] == "OA_APPROVAL_CHANGED"
    assert admin[0].get(URL + "/config").json()["templates"] == current.json()["templates"]
    assert not replay.calls
