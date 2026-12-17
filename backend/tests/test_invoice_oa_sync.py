"""V39-I-03：合成致远回放，验证持久游标、跨模板隔离与发票证据；绝不访问实际 OA。"""
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import io
import json

import httpx
import pytest
from sqlalchemy import func, select

from app import worker
from app.db.base import utcnow
from app.db.models import (
    InvoiceArchiveItem, InvoiceIdentity, InvoiceOAAttachment, InvoiceOAConnection, InvoiceOAOrder,
    InvoiceOATemplate, InvoiceOrderLink, InvoiceRiskEvent, InvoiceSource, InvoiceSyncState,
)
from app.invoice_oa import sync
from app.invoice_oa.attachments import AttachmentRetry, process_attachment
from app.invoice_oa.client import OAClient
from app.invoice_oa.mapper import AttachmentRef
from app.security.crypto import encrypt_text
from tests.test_invoice_folder import actor  # noqa: F401
from tests.test_tasks_api import files_dir  # noqa: F401

BASE = "https://192.168.230.201:9443/seeyon"
FIXTURES = Path(__file__).parent / "fixtures" / "invoice"
XML = (FIXTURES / "vat_special.xml").read_bytes()
FLOW_A, FLOW_B = "-90071992547400101", "00090071992547400202"
ATT_A, ATT_COPY, ATT_B = "-0099900011", "0009990012", "0009990013"


class MockOA:
    def __init__(self, old):
        self.old = old
        self.fail_file = None
        self.paid = set()
        self.windows = []
        self.details = []
        self.downloads = []
        self.hidden_from_increment = False
        self.archive_rows = {}
        self.pages = []
        self.fail_page = None
        self.states = {}
        self.queries = []

    def factory(self, base_url, **kwargs):
        assert base_url == BASE
        return OAClient(base_url, transport=httpx.MockTransport(self.respond), **kwargs)

    def respond(self, request):
        assert request.url.host == "192.168.230.201"
        path = request.url.path.removeprefix("/seeyon/rest/")
        if path == "token":
            assert request.method == "POST"
            return httpx.Response(200, json={"id": "fake-token", "bindingUser": {"id": "mock-reader"}})
        if path == "docs/search":
            body = json.loads(request.content)
            page = body["pageNo"]
            self.pages.append(page)
            assert request.method == "POST" and body == {"archiveID": "-17", "pageNo": page, "pageSize": 100}
            if page == self.fail_page:
                return httpx.Response(503)
            rows = [{"source_id": aid, "is_folder": False} for aid in self.archive_rows]
            return httpx.Response(200, json={"total": len(rows), "pageNo": page, "data": rows[(page-1)*100:page*100]})
        assert request.method == "GET"
        if path == "collaboration/v1/web/new/baseInfo":
            aid = request.url.params["affairId"]
            self.queries.append(aid)
            flow = self.archive_rows.get(aid)
            if not flow:
                return httpx.Response(412)
            return httpx.Response(200, json={"code": 200, "data": {"businessData": {
                "urlParam": {"affairId": aid, "summaryId": ""},
                "summary": {"id": flow, "templateId": "19"}, "template": {"id": 19}}}})
        if path.startswith("flow/state/"):
            return httpx.Response(200, json=self.states[path.split("/")[-1]])
        if path.startswith("flow/FromFinish/"):
            _, _, code, start, end = path.split("/")
            start, end = date.fromisoformat(start), date.fromisoformat(end)
            self.windows.append((code, start, end))
            flow = {"MOCK_A": FLOW_A, "MOCK_B": FLOW_B}[code]
            return httpx.Response(200, json=[flow] if start <= self.old <= end and not self.hidden_from_increment else [])
        if path.startswith("flow/data/"):
            flow = path.split("/")[-1]
            assert flow in (FLOW_A, FLOW_B) or flow in self.states
            self.details.append(flow)
            rows = {"申报编号": "虚构申请" + flow, "申报日期": self.old.isoformat(),
                    "支付情况": "已支付" if flow in self.paid else "未支付",
                    "支付时间": self.old.isoformat() if flow in self.paid else "", "电子发票附件": "00090001"}
            return httpx.Response(200, json={"flowId": flow, "flowState": self.states.get(flow, 0),
                                             "formContent": {"values": [
                {"displayName": k, "value": v} for k, v in rows.items()]}})
        if path.startswith("coll/attachments/"):
            _, _, flow, end = path.split("/")
            assert end == "0"
            ids = [ATT_A, ATT_COPY] if flow == FLOW_A else [ATT_B]
            if flow not in (FLOW_A, FLOW_B):
                ids = [flow + str(n) for n in range(3)]
            return httpx.Response(200, json=[{"reference": flow, "subReference": "00090001", "fileUrl": key,
                                              "filename": "虚构票.xml", "extension": "xml", "size": len(XML)} for key in ids])
        if path.startswith("attachment/file/"):
            key = path.split("/")[-1]
            self.downloads.append(key)
            if key == self.fail_file:
                return httpx.Response(503)
            data = XML if key in (ATT_A, ATT_B, ATT_COPY) else XML.replace(
                b"26999000000000000001", f"26999{int(key):015d}".encode())
            return httpx.Response(200, content=data)
        pytest.fail("意外的 OA 路径")


@pytest.fixture
def world(db_sessionmaker, files_dir, monkeypatch):  # noqa: F811
    # 只允许接入下面注入的同进程 MockTransport；不在部署配置设置开关。
    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", BASE)
    now = utcnow()
    today = now.astimezone(ZoneInfo("Asia/Shanghai")).date()
    start = today - timedelta(days=36)
    with db_sessionmaker.begin() as db:
        conn = InvoiceOAConnection(base_url=BASE, rest_username="mock-rest", login_name="mock-reader",
                                   rest_password_enc=encrypt_text("fixture-only"), enabled=True)
        db.add(conn)
        db.flush()
        ids = []
        for code, company in (("MOCK_A", "虚构甲"), ("MOCK_B", "虚构乙")):
            tpl = InvoiceOATemplate(connection_id=conn.id, template_code=code, company=company, enabled=True)
            db.add(tpl)
            db.flush()
            ids.append(tpl.id)
            db.add(InvoiceSyncState(template_id=tpl.id, history_start=start, paused=False))
    return ids, MockOA(start), now, today


def _count(db, cls):
    return db.scalar(select(func.count()).select_from(cls))


def test_access_and_live_activation_are_separate(world, actor, monkeypatch, db_sessionmaker):
    ids, _, _, _ = world
    monkeypatch.delenv("INVOICE_OA_SYNC_APPROVED", raising=False)
    oa = actor("oa-admin", "sys.invoice_oa")
    staff = actor("accountant", "use.invoice_folder")
    with db_sessionmaker.begin() as db:
        db.get(InvoiceSyncState, ids[0]).paused = True
    url = "/api/v1/admin/invoice-oa/sync"
    assert staff[0].get(url).status_code == 403
    assert oa[0].get(url).is_success
    cover = "/api/v1/invoice-folder/coverage"
    assert oa[0].get(cover).status_code == 403
    response = staff[0].get(cover)
    assert response.is_success and response.json()["ready"] is False
    assert not any(k in response.text for k in ("mock-reader", "mock-rest", "MOCK_A", "fixture-only"))
    attempt = oa[0].put(f"{url}/{ids[0]}", json={"paused": False}, headers={"X-CSRF-Token": oa[1]})
    assert 400 <= attempt.status_code < 500
    with db_sessionmaker() as db:
        assert db.get(InvoiceSyncState, ids[0]).paused is True and _count(db, InvoiceOAOrder) == 0


def _tick(factory, template_id, clock, mock, **kwargs):
    with factory() as db:
        return sync.run_template(db, template_id, now=clock, client_factory=mock.factory, **kwargs)


def _monitor(db_sessionmaker, tid, monkeypatch):
    from app.invoice_oa.config_service import template_rules
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    with db_sessionmaker.begin() as db:
        t = db.get(InvoiceOATemplate, tid)
        labels, paid, unpaid = template_rules(t)
        t.field_map = dict(labels=labels, paid_values=paid, unconfirmed_values=unpaid,
                           archive_id="-17", oa_template_id="19")


def test_archive_lane_and_foreign_template(world, monkeypatch, db_sessionmaker):
    from sqlalchemy import text
    from app.db import jobs
    (a, _), mock, now, _ = world
    _monitor(db_sessionmaker, a, monkeypatch)
    mock.archive_rows = {"23": FLOW_A}
    with db_sessionmaker.begin() as db:
        t = db.get(InvoiceOATemplate, a)
        t.field_map = dict(t.field_map, oa_template_id="20")
        for mode in ("drain", "archive"):
            jobs.enqueue(db, "invoice_oa_sync", {"mode": mode})
    with db_sessionmaker() as db:
        assert jobs.claim(db, "scan", ("invoice_oa_archive",)).payload["mode"] == "archive"
        assert jobs.claim(db, "files", ("invoice_oa_sync",)).payload["mode"] == "drain"
        db.execute(text("SELECT pg_advisory_xact_lock(1936289908, 3903)"))
        assert _tick(db_sessionmaker, a, now, mock, kind="archive")["status"] == "done"
    _tick(db_sessionmaker, a, now, mock, kind="drain")
    with db_sessionmaker() as db:
        item = db.get(InvoiceArchiveItem, (a, "23"))
        assert item.due_at is None and item.attempts == 0 and not mock.downloads


def test_scan_during_download_and_reparse(world, monkeypatch, db_sessionmaker):
    (a, _), mock, now, _ = world
    _monitor(db_sessionmaker, a, monkeypatch)
    mock.archive_rows = {"23": FLOW_A}
    mock.states = {FLOW_A: 3}
    _tick(db_sessionmaker, a, now, mock, kind="archive")
    original = sync.process_attachment
    results = []

    def during(*args, **kwargs):
        if not results:
            mock.archive_rows["24"] = FLOW_B
            from sqlalchemy import text
            with db_sessionmaker() as reader:
                reader.execute(text("SET LOCAL lock_timeout='2s'"))
                results.append(sync.run_template(reader, a, now=now + timedelta(minutes=3),
                                                 client_factory=mock.factory, kind="archive"))
        return original(*args, **kwargs)

    monkeypatch.setattr(sync, "process_attachment", during)
    _tick(db_sessionmaker, a, now, mock, kind="drain")
    assert results[0]["status"] == "done"
    with db_sessionmaker() as db:
        assert db.get(InvoiceArchiveItem, (a, "24")).due_at is not None
        att = db.scalar(select(InvoiceOAAttachment))
        count = _count(db, InvoiceSource)
        att.parse_status = "partial"
        db.flush()
        saved, _ = sync.reparse_attachment(db, att.id, client_factory=mock.factory)
        assert saved.parse_status == "recognized" and _count(db, InvoiceSource) == count


def test_image_formats():
    from app.invoice_oa.attachments import image_extension
    assert image_extension("jfif") == "jpg"
    assert image_extension("png", b"\xff\xd8\xfftest") == "jpg"
    assert image_extension("png", b"garbage") == "png"
    assert image_extension("exe", b"\xff\xd8\xff") == "exe"


def test_archive_burst_resume_overlap_and_backfill(world, monkeypatch, db_sessionmaker):
    from app.invoice_oa import state

    (a, _), mock, now, _ = world
    _monitor(db_sessionmaker, a, monkeypatch)

    def scan(minutes, kind="archive"):
        return _tick(db_sessionmaker, a, now + timedelta(minutes=minutes), mock, kind=kind)

    def entries(n):
        return {str(k): str(k) for k in range(n, 0, -1)}

    mock.archive_rows = entries(50)
    assert scan(0)["status"] == "done"
    mock.archive_rows = entries(200)  # 一次新增 150 张，第二页失败时保留首批。
    mock.fail_page = 2
    assert scan(2)["status"] == "partial"
    assert scan(2)["status"] == "failed"
    with db_sessionmaker() as db:
        s = db.get(InvoiceSyncState, a)
        assert s.last_archive_at == now and s.archive_scan["next"] == 2
        assert _count(db, InvoiceArchiveItem) == 150
    mock.fail_page = None
    mock.archive_rows = entries(205)  # 续页前再新增 5 张，重扫时不重复登记。
    assert scan(3)["status"] == "partial"
    assert scan(3)["status"] == "partial"
    assert scan(3)["status"] == "done"
    assert not mock.queries and not mock.downloads
    with db_sessionmaker() as db:
        assert _count(db, InvoiceArchiveItem) == 205
        item = next(t for t in state.admin_view(db)["templates"] if t["template_id"] == str(a))
        progress = item["archive_progress"]
        assert progress["waiting"] == 205
        assert progress["first_pending"] + progress["history_pending"] == 205
        assert progress["history_total"] == progress["history_pending"] > 0
        assert progress["active"] == 0 and progress["retry_at"] is None
        assert "boundary" not in item["archive_progress"]
    # 第一页已知仍多看一页，随后由独立补扫捕获深页后补记录。
    mock.archive_rows["900"] = "900"
    assert scan(5)["status"] == "partial"
    assert scan(5)["status"] == "done"
    assert scan(5, "backfill")["status"] == "done"
    assert scan(6, "backfill")["status"] == "idle"
    assert scan(20, "backfill")["status"] == "done"
    with db_sessionmaker() as db:
        assert _count(db, InvoiceArchiveItem) == 206


def test_archive_fifteen_claims_and_forty_five_files(world, monkeypatch, db_sessionmaker):
    (a, _), mock, now, _ = world
    _monitor(db_sessionmaker, a, monkeypatch)
    mock.archive_rows = {str(n): str(n+100) for n in range(15)}
    mock.states = dict.fromkeys(mock.archive_rows.values(), 3)
    assert _tick(db_sessionmaker, a, now, mock, kind="archive")["status"] == "done"
    assert mock.pages == [1] and not mock.downloads
    for _ in range(12):
        before = len(mock.downloads)
        result = _tick(db_sessionmaker, a, now, mock, kind="drain")
        assert 0 < len(mock.downloads) - before <= 4
    assert result["status"] == "done"
    assert len(mock.downloads) == len(set(mock.downloads)) == 45
    with db_sessionmaker() as db:
        assert _count(db, InvoiceOAOrder) == 15
        assert _count(db, InvoiceOrderLink) == 45
        assert db.get(InvoiceSyncState, a).next_drain_at is None
        assert not db.scalar(select(InvoiceOAOrder.id).where(InvoiceOAOrder.attachment_pending))
    _tick(db_sessionmaker, a, now + timedelta(minutes=2), mock, kind="archive")
    assert _tick(db_sessionmaker, a, now + timedelta(minutes=2), mock, kind="drain")["status"] == "idle"


def test_archive_job_queues_continuation_and_attachment_batches(world, monkeypatch, db_sessionmaker):
    from app.db.models import Job
    from app.invoice_oa import job
    (a, _), mock, now, _ = world
    _monitor(db_sessionmaker, a, monkeypatch)
    mock.archive_rows = {str(n): FLOW_A if n == 1 else FLOW_B for n in range(1, 102)}
    mock.states = {FLOW_A: 3, FLOW_B: 3}
    monkeypatch.setattr(sync, "OAClient", mock.factory)
    monkeypatch.setattr(sync, "DOWNLOADS_PER_JOB", 1)
    with db_sessionmaker() as db:
        job.handle(db, {"template_id": str(a), "mode": "archive"})
        jobs = db.scalars(select(Job).where(Job.type == job.JOB)).all()
        assert {j.payload["mode"] for j in jobs} == {"archive", "drain"}
        assert not mock.downloads
    assert _tick(db_sessionmaker, a, utcnow(), mock, kind="drain")["status"] == "partial"
    assert mock.downloads == [ATT_A]
    with db_sessionmaker() as db:
        assert db.scalar(select(InvoiceOAOrder)).attachment_pending
    _tick(db_sessionmaker, a, utcnow(), mock, kind="drain")
    assert len(mock.downloads) == 2 and len(set(mock.downloads)) == 2


def test_archive_discovery_recheck_and_withdrawal(world, monkeypatch, db_sessionmaker):
    (a, b), mock, now, _ = world
    _monitor(db_sessionmaker, a, monkeypatch)
    mock.archive_rows = {"22": None, "23": FLOW_A}
    mock.states = {FLOW_A: 3, FLOW_B: 3}

    def tick(minutes, kind="archive", tid=a):
        return _tick(db_sessionmaker, tid, now + timedelta(minutes=minutes), mock, kind=kind)

    assert tick(0, tid=b)["status"] == "idle"
    assert tick(0)["status"] == "done"
    assert not mock.downloads
    assert tick(0, "drain")["status"] == "done"
    assert mock.downloads == [ATT_A, ATT_COPY]
    assert tick(1)["status"] == "idle"
    mock.archive_rows = {"23": FLOW_A, "24": FLOW_B}
    mock.states[FLOW_A] = 5
    assert tick(2)["status"] == "done"
    assert tick(2, "drain")["status"] == "done"
    assert Counter(mock.queries) == Counter(["22", "23", "24", "22"])
    with db_sessionmaker() as db:
        assert _count(db, InvoiceOAOrder) == 2 and _count(db, InvoiceOrderLink) == 1
        assert _count(db, InvoiceRiskEvent) == 0
        assert db.scalar(select(InvoiceOAOrder).where(InvoiceOAOrder.flow_id == FLOW_A)).flow_state == 5
    mock.archive_rows.clear()
    mock.states[FLOW_B] = 9
    assert tick(3, "tracking")["code"] == "flow_review"
    with db_sessionmaker() as db:
        assert _count(db, InvoiceOrderLink) == 1
    mock.states[FLOW_B] = 5
    mock.paid.add(FLOW_B)
    assert tick(8, "tracking")["code"] == "flow_review"
    with db_sessionmaker() as db:
        assert _count(db, InvoiceOrderLink) == 1
    mock.paid.clear()
    assert tick(13, "tracking")["status"] == "done"
    with db_sessionmaker() as db:
        assert _count(db, InvoiceOrderLink) == 0
        assert _count(db, InvoiceOAAttachment) == 3


def test_archive_pending_files_resume_by_flow(world, monkeypatch, db_sessionmaker, actor):
    (a, _), mock, now, _ = world
    _monitor(db_sessionmaker, a, monkeypatch)
    mock.archive_rows = {"23": FLOW_A}
    mock.states = {FLOW_A: 3}
    mock.fail_file = ATT_COPY
    assert _tick(db_sessionmaker, a, now, mock, kind="archive")["status"] == "done"
    _tick(db_sessionmaker, a, now, mock, kind="drain")
    mock.archive_rows.clear()
    mock.fail_file = None
    with db_sessionmaker() as db:
        assert db.scalar(select(InvoiceOAOrder)).attachment_pending
    assert _tick(db_sessionmaker, a, now, mock, kind="drain")["status"] == "idle"
    admin, csrf = actor("retry-admin", "sys.invoice_oa")
    result = admin.post(f"/api/v1/admin/invoice-oa/sync/{a}/retry", headers={"X-CSRF-Token": csrf})
    assert result.is_success
    assert _tick(db_sessionmaker, a, utcnow(), mock, kind="drain")["status"] == "done"
    with db_sessionmaker() as db:
        assert not db.scalar(select(InvoiceOAOrder)).attachment_pending
        assert _count(db, InvoiceOrderLink) == 1
        assert mock.downloads == [ATT_A, ATT_COPY, ATT_COPY]


def test_archive_close_and_paid_protection(world, monkeypatch, db_sessionmaker):
    (a, _), mock, now, _ = world
    _monitor(db_sessionmaker, a, monkeypatch)
    mock.archive_rows = {"23": FLOW_A, "24": FLOW_B}
    mock.states = {FLOW_A: 3, FLOW_B: 3}
    mock.paid.add(FLOW_A)
    assert _tick(db_sessionmaker, a, now, mock, kind="archive")["status"] == "done"
    assert _tick(db_sessionmaker, a, now, mock, kind="drain")["status"] == "done"
    mock.states = {FLOW_A: 5, FLOW_B: 0}
    assert _tick(db_sessionmaker, a, now, mock, kind="tracking")["code"] == "flow_review"
    with db_sessionmaker() as db:
        assert _count(db, InvoiceOrderLink) == 2 and _count(db, InvoiceRiskEvent) == 1
        assert db.scalar(select(InvoiceOAOrder).where(InvoiceOAOrder.flow_id == FLOW_B)).flow_state == 0
    assert Counter(mock.downloads) == Counter([ATT_A, ATT_COPY, ATT_B])


def test_settings_gate_is_explicit_persistent_and_company_scoped(world, actor, monkeypatch, db_sessionmaker):
    from app.db.models import AuditLog, Job
    from app.invoice_oa.job import enqueue_due

    (a, b), mock, now, _ = world
    monkeypatch.delenv("INVOICE_OA_SYNC_APPROVED", raising=False)
    admin, csrf = actor("gate-admin", "sys.invoice_oa")
    other, token = actor("gate-other", "sys.ops", "use.invoice_folder")
    url = "/api/v1/admin/invoice-oa/sync"
    headers = {"X-CSRF-Token": csrf}
    view = lambda: admin.get(url).json()
    initial = view()
    assert not initial["live_allowed"] and initial["blocked_reason"] is None
    data = {"enabled": True, "confirmed": True, "revision": initial["revision"]}
    assert other.put(url + "/switch", json=data, headers={"X-CSRF-Token": token}).status_code == 403
    assert admin.put(url + "/switch", json=data).status_code == 403
    assert admin.put(url + "/switch", json={**data, "confirmed": False}, headers=headers).status_code == 422
    monkeypatch.delenv("INVOICE_OA_ALLOWED_BASE_URLS")
    assert admin.put(url + "/switch", json=data, headers=headers).status_code == 409
    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", BASE)
    assert _tick(db_sessionmaker, a, now, mock)["code"] == "field_gate_closed"
    enabled = admin.put(url + "/switch", json=data, headers=headers)
    assert enabled.is_success and enabled.json()["live_allowed"]
    assert enabled.json() == view() and all(t["paused"] for t in view()["templates"])
    assert other.get("/api/v1/invoice-folder/coverage").json()["live_allowed"]
    with db_sessionmaker() as db:
        enqueue_due(db)
        assert not db.scalar(select(Job).where(Job.type == "invoice_oa_sync"))
    for tid in (a, b):
        _tick(db_sessionmaker, tid, now, mock, kind="history")
    assert mock.windows == []
    assert admin.put(f"{url}/{a}", json={"paused": False}, headers=headers).status_code == 409
    with db_sessionmaker.begin() as db:
        db.get(InvoiceSyncState, a).history_start = None
    resume = {"paused": False, "revision": view()["revision"]}
    assert admin.put(f"{url}/{a}", json=resume, headers=headers).status_code == 422
    resume["history_start"] = mock.old.isoformat()
    result = admin.put(f"{url}/{a}", json=resume, headers=headers)
    assert result.is_success, result.text
    with db_sessionmaker() as db:
        enqueue_due(db)
        assert {j.payload["template_id"] for j in db.scalars(select(Job).where(Job.type == "invoice_oa_sync"))} == {str(a)}
    for tid in (a, b):
        _tick(db_sessionmaker, tid, now, mock, kind="history")
    assert mock.windows and {w[0] for w in mock.windows} == {"MOCK_A"}
    before = len(mock.windows)
    stop = {"enabled": False, "confirmed": True, "revision": view()["revision"]}
    monkeypatch.delenv("INVOICE_OA_ALLOWED_BASE_URLS")
    assert admin.put(url + "/switch", json=stop, headers=headers).is_success
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    assert not view()["live_allowed"] and all(t["paused"] for t in view()["templates"])
    assert admin.put(url + "/switch", json=data, headers=headers).status_code == 409
    assert _tick(db_sessionmaker, a, now, mock, kind="history")["code"] == "field_gate_closed"
    assert len(mock.windows) == before
    with db_sessionmaker() as db:
        assert db.get(InvoiceSyncState, a).covered_from == mock.old
        audits = db.scalars(select(AuditLog.detail).where(AuditLog.action == "invoice_oa_sync_switch")).all()
        assert len(audits) == 2 and {e["enabled"] for e in audits} == {True, False}
        assert all(secret not in str(audits) for secret in (BASE, "fixture-only", "mock-reader", "虚构甲"))


def test_legacy_http_switch_does_not_infer_persistent_http_consent(world, actor, monkeypatch, db_sessionmaker):
    base = BASE.replace("https://", "http://")
    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", base)
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    with db_sessionmaker.begin() as db:
        db.scalar(select(InvoiceOAConnection)).base_url = base
    admin, csrf = actor("gate-http", "sys.invoice_oa")
    url = "/api/v1/admin/invoice-oa"
    assert not admin.get(url + "/config").json()["http_confirmed"]
    view = admin.get(url + "/sync").json()
    assert view["live_allowed"] and "旧版" in view["blocked_reason"]
    headers = {"X-CSRF-Token": csrf}
    body = {"enabled": False, "confirmed": True, "revision": view["revision"]}
    paused = admin.put(url + "/sync/switch", json=body, headers=headers).json()
    assert not paused["live_allowed"] and all(t["paused"] for t in paused["templates"])
    body.update(enabled=True, revision=paused["revision"])
    assert admin.put(url + "/sync/switch", json=body, headers=headers).status_code == 409
    assert not admin.get(url + "/sync").json()["live_allowed"]


def test_pause_waits_for_current_slice_and_blocks_stale_job(world, actor, monkeypatch, db_sessionmaker):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import text

    (a, _), mock, now, _ = world
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    admin, csrf = actor("gate-pause", "sys.invoice_oa")
    url = "/api/v1/admin/invoice-oa/sync"
    old = admin.get(url).json()
    assert old["live_allowed"]
    body = {"enabled": False, "confirmed": True, "revision": old["revision"]}
    with ThreadPoolExecutor(max_workers=1) as pool:
        with db_sessionmaker.begin() as db:
            # 与同步切片相同的共享锁。暂停必须等其释放，不能预先发出成功回执。
            db.execute(text("SELECT pg_advisory_xact_lock_shared(1936289908, 3902)"))
            future = pool.submit(admin.put, url + "/switch", json=body, headers={"X-CSRF-Token": csrf})
            deadline = time.monotonic() + 8
            waiting = text("SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' "
                           "AND classid=1936289908 AND objid=3902 AND NOT granted)")
            while not db.scalar(waiting):
                assert not future.done() and time.monotonic() < deadline
                time.sleep(0.03)
            assert not future.done()
        assert future.result(timeout=8).is_success
    assert _tick(db_sessionmaker, a, now, mock)["code"] == "field_gate_closed"
    assert not mock.windows and not admin.get(url).json()["live_allowed"]


def test_backfill_retry_isolation_overlap_and_order_risks(world, db_sessionmaker, monkeypatch):
    (a, b), mock, now, today = world
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")  # 仅虚构工厂；不调用实际 OA
    mock.fail_file = ATT_COPY
    _tick(db_sessionmaker, a, now, mock, kind="history")
    with db_sessionmaker() as db:
        failed = db.get(InvoiceSyncState, a)
        assert failed.covered_to is None and failed.failures and failed.next_retry_at
        retry_at = failed.next_retry_at
    _tick(db_sessionmaker, b, now, mock, kind="history")
    with db_sessionmaker() as db:
        other = db.get(InvoiceSyncState, b)
        assert other.covered_from == mock.old and other.covered_to >= mock.old
        assert db.get(InvoiceSyncState, a).covered_to is None
    # 暂停后不发请求；恢复沿已有水位走而非重建库。
    with db_sessionmaker.begin() as db:
        db.get(InvoiceSyncState, b).paused = True
    attempts = len(mock.windows)
    _tick(db_sessionmaker, b, now, mock, kind="history")
    assert len(mock.windows) == attempts
    with db_sessionmaker.begin() as db:
        db.get(InvoiceSyncState, b).paused = False
    # 同一失败模板退避中不再次访问 OA，不影响另一家公司。
    attempts = len(mock.windows)
    _tick(db_sessionmaker, a, now, mock, kind="history")
    assert len(mock.windows) == attempts
    mock.fail_file = None
    clock = max(now, retry_at) + timedelta(seconds=1)
    for template in (a, b):
        for _ in range(42):  # 以实际水位为准，避免将内部窗口尺寸写死
            with db_sessionmaker() as db:
                end = db.get(InvoiceSyncState, template).covered_to
                if end is not None and end >= today:
                    break
            _tick(db_sessionmaker, template, clock, mock, kind="history")
        with db_sessionmaker() as db:
            state = db.get(InvoiceSyncState, template)
            assert state.covered_from == mock.old and state.covered_to >= today
            assert state.last_success_at and not state.failures
    # 重跑/重叠窗口不增删历史；同单两附件不算两单，但两家不同报销单形成一条跨单风险。
    with db_sessionmaker() as db:
        assert _count(db, InvoiceIdentity) == 1 and _count(db, InvoiceOrderLink) == 2
        assert _count(db, InvoiceOAAttachment) == 3 and _count(db, InvoiceSource) == 3
        assert set(db.scalars(select(InvoiceOAOrder.flow_id))) == {FLOW_A, FLOW_B}
        assert db.scalars(select(InvoiceRiskEvent.risk_type)).all() == ["cross_order"]
        before = {row.id for row in db.scalars(select(InvoiceRiskEvent))}
    _tick(db_sessionmaker, a, clock + timedelta(minutes=6), mock, kind="incremental")
    with db_sessionmaker() as db:
        assert {row.id for row in db.scalars(select(InvoiceRiskEvent))} == before
        assert _count(db, InvoiceOrderLink) == 2

    for code in ("MOCK_A", "MOCK_B"):
        windows = sorted(set((lo, hi) for name, lo, hi in mock.windows if name == code and hi < today))
        assert len(windows) > 1 and all(later[0] == earlier[1] for earlier, later in zip(windows, windows[1:]))
    # 老单不在近窗返还的结果里；并未触发新报销。主动复查才能发现未支付变已支付。
    mock.details.clear()
    previous_downloads = Counter(mock.downloads)
    mock.hidden_from_increment = True
    mock.paid.add(FLOW_A)
    _tick(db_sessionmaker, a, clock + timedelta(minutes=31), mock, kind="unpaid")
    assert FLOW_A in mock.details and Counter(mock.downloads) == previous_downloads
    with db_sessionmaker() as db:
        changed = db.scalars(select(InvoiceOAOrder).where(InvoiceOAOrder.flow_id == FLOW_A)).one()
        assert changed.payment_status == "paid" and changed.paid_at is not None
        risk = db.scalars(select(InvoiceRiskEvent)).one()
        assert risk.severity == "high" and risk.id in before


def test_historical_ocr_yields_without_blocking_structured_documents(world, db_sessionmaker, files_dir):
    ids, _, _, _ = world
    from reportlab.lib.pdfencrypt import StandardEncryption
    from reportlab.pdfgen.canvas import Canvas
    from tests.fixtures.invoice.make_invoice_fixtures import FONT

    def memo(protected):
        buffer = io.BytesIO()
        pdf = Canvas(buffer, encrypt=StandardEncryption("fictional-only") if protected else None, invariant=1)
        pdf.setFont(FONT, 11)
        pdf.drawString(30, 700, "出差行程计划单")
        pdf.drawString(30, 670, "虚构样本：行程计划与会议安排、往返交通通知、参会时间地点等")
        pdf.showPage()
        pdf.save()
        return buffer.getvalue()

    documents = {
        "1": ("xml", XML), "2": ("png", (FIXTURES / "scan.png").read_bytes()),
        "3": ("pdf", (FIXTURES / "vat_special.pdf").read_bytes()),
        "4": ("pdf", memo(False)), "5": ("pdf", memo(True)),
    }

    class Downloads:
        def download(self, file_id, extension, *, expected_size=None):
            ext, data = documents[file_id]
            assert ext == extension and len(data) == expected_size
            return data

    def attachment(key):
        ext, data = documents[key]
        return AttachmentRef(key, "虚构样本." + ext, ext, len(data))

    with db_sessionmaker.begin() as db:
        order = InvoiceOAOrder(template_id=ids[0], flow_id="000701", company="虚构甲",
                               payment_status="unconfirmed", declared_at=utcnow())
        db.add(order)
        db.flush()
        with worker.parsing_priority(True):
            for key in ("1", "3"):
                assert process_attachment(db, Downloads(), order, attachment(key)) == "recognized"
            with pytest.raises(AttachmentRetry) as error:
                process_attachment(db, Downloads(), order, attachment("2"))
            assert error.value.code == "ocr_deferred"
        assert process_attachment(db, Downloads(), order, attachment("4")) == "ignored"
        assert process_attachment(db, Downloads(), order, attachment("5")) == "unrecognized"
        assert _count(db, InvoiceIdentity) == 1 and _count(db, InvoiceOrderLink) == 1
    assert not any(p.is_file() for p in files_dir.rglob("*"))


def test_expired_read_token_retries_once_then_permission_denial_pauses_template(world, actor, db_sessionmaker, monkeypatch):
    (a, b), mock, now, _ = world
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    calls = Counter()
    raw = mock.respond

    def denied(req):
        path = req.url.path.removeprefix("/seeyon/rest/")
        calls[path] += 1
        if path.startswith("flow/FromFinish/MOCK_A/") and calls[path] == 1:
            return httpx.Response(401)
        if path == f"coll/attachments/{FLOW_A}/0":
            return httpx.Response(200, json={"success": False, "code": 2248})
        return raw(req)

    mock.respond = denied
    fault = _tick(db_sessionmaker, a, now, mock, kind="history")
    assert fault["code"] == "permission_2248" and calls["token"] == 2
    assert calls[f"coll/attachments/{FLOW_A}/0"] == 1
    with db_sessionmaker() as db:
        st = db.get(InvoiceSyncState, a)
        assert st.paused and st.covered_to is None and st.next_retry_at is None
        assert st.failures[0]["blocked"] is True
        assert not db.get(InvoiceSyncState, b).paused
    before = dict(calls)
    _tick(db_sessionmaker, a, now + timedelta(days=1), mock, kind="history")
    assert dict(calls) == before
    mock.respond = raw
    admin, csrf = actor("finance-admin", "sys.invoice_oa")
    resume = admin.put(f"/api/v1/admin/invoice-oa/sync/{a}", json={"paused": False}, headers={"X-CSRF-Token": csrf})
    assert resume.is_success, resume.text
    _tick(db_sessionmaker, a, now + timedelta(days=1), mock, kind="history")
    with db_sessionmaker() as db:
        st = db.get(InvoiceSyncState, a)
        assert not st.paused and not st.failures and st.covered_to is not None


def test_review_gap_does_not_hide_later_discovery_or_become_verified_coverage(world, db_sessionmaker, monkeypatch):
    (a, _), mock, now, _ = world
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    raw = mock.respond
    later = mock.old + timedelta(days=8)

    def gap(req):
        path = req.url.path.removeprefix("/seeyon/rest/")
        if path == f"attachment/file/{ATT_COPY}":
            return httpx.Response(200, content=b"<unknown/>".ljust(len(XML)))
        result = raw(req)
        if path.startswith("flow/FromFinish/"):
            _, lo, hi = mock.windows[-1]
            if lo <= later <= hi:
                return httpx.Response(200, json=[FLOW_B])
        if path == f"flow/data/{FLOW_B}":
            body = result.json()
            for row in body["formContent"]["values"]:
                if row["displayName"] == "申报日期":
                    row["value"] = later.isoformat()
            return httpx.Response(200, json=body)
        return result

    mock.respond = gap
    first = _tick(db_sessionmaker, a, now, mock, kind="history")
    assert first["status"] == "partial" and first["code"] == "attachment_review_required"
    later_scan = _tick(db_sessionmaker, a, now, mock, kind="history")
    assert later_scan["status"] == "partial" and later_scan["code"] == "prior_coverage_gap"
    assert mock.windows[1][1] == mock.windows[0][2]
    with db_sessionmaker() as db:
        state = db.get(InvoiceSyncState, a)
        assert state.covered_from is None and state.covered_to is None
        assert set(db.scalars(select(InvoiceOAOrder.flow_id))) == {FLOW_A, FLOW_B}
        assert db.scalar(select(InvoiceOAAttachment.parse_status).where(
            InvoiceOAAttachment.file_id == ATT_COPY)) == "unrecognized"


def test_saved_mapping_changes_mock_sync_order(world, actor, monkeypatch, db_sessionmaker):
    from app.invoice_oa import config_service
    from app.security.crypto import decrypt_text

    ids, replay, now, _ = world
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    admin, csrf = actor("mapping-admin", "sys.invoice_oa")
    api = "/api/v1/admin/invoice-oa/config"
    headers = {"X-CSRF-Token": csrf}
    current = admin.get(api).json()
    body = {key: value for key, value in current["connection"].items() if key != "password_set"}
    body["templates"] = current["templates"]
    mapping = body["templates"][0]["field_map"]
    mapping["order_number"] = "银行账号"
    assert admin.put(api, json=body, headers=headers).status_code == 422
    assert admin.get(api).json()["templates"][0]["field_map"]["order_number"] == "申报编号"

    def respond(request):
        original = replay.respond(request)
        if "/flow/data/" not in request.url.path:
            return original
        content = original.json()
        content["formContent"]["values"].append({"displayName": "复核编号", "value": "虚构映射结果-009"})
        return httpx.Response(200, json=content)

    def factory(base_url, **kwargs):
        return OAClient(base_url, transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(config_service, "OAClient", factory)
    mapping["order_number"] = "复核编号"
    saved = admin.put(api, json=body, headers=headers)
    assert saved.is_success, saved.text
    assert admin.get(api).json()["templates"][0]["field_map"]["order_number"] == "复核编号"
    # 编辑映射会暂停并重置覆盖。模拟获准恢复的测试模板。
    with db_sessionmaker.begin() as db:
        state = db.get(InvoiceSyncState, ids[0])
        assert state.paused
        state.paused = False
    with db_sessionmaker() as db:
        sync.run_template(db, ids[0], now=now, client_factory=factory)
    with db_sessionmaker() as db:
        order = db.scalar(select(InvoiceOAOrder).where(InvoiceOAOrder.template_id == ids[0]))
        assert decrypt_text(order.order_number_enc) == "虚构映射结果-009"


def test_admin_progress_is_per_company_local_and_not_coverage(world, actor, db_sessionmaker, monkeypatch):
    from app.db.models import Job

    (a, b), mock, now, today = world
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    admin, csrf = actor("progress-admin", "sys.invoice_oa")
    url = "/api/v1/admin/invoice-oa/sync"
    mock.fail_file = ATT_COPY
    assert _tick(db_sessionmaker, a, now, mock, kind="history")["status"] == "failed"
    assert _tick(db_sessionmaker, b, now, mock, kind="history")["status"] == "done"
    assert _tick(db_sessionmaker, b, now, mock, kind="incremental")["status"] == "done"
    with db_sessionmaker.begin() as db:
        for tid, mode, status, heartbeat in (
            (a, "paid", "running", now - timedelta(hours=1)),
            (b, "history", "running", now),
            (b, "unpaid", "queued", None),
            (b, "incremental", "done", None),
            (a, "private-test", "queued", None),
        ):
            db.add(Job(type="invoice_oa_sync", status=status, heartbeat_at=heartbeat,
                       payload={"template_id": str(tid), "mode": mode, "extra": "private-test"}))
    before = len(mock.windows)
    result = admin.get(url)
    assert result.is_success
    assert not any(v in result.text for v in (BASE, "mock-rest", "private-test", FLOW_A, FLOW_B, ATT_COPY))
    by_id = {t["template_id"]: t for t in result.json()["templates"]}
    failed, reading = by_id[str(a)], by_id[str(b)]
    assert failed["history_receipt"] is None and failed["next_retry_at"]
    assert failed["order_count"] == failed["invoice_count"] == 0
    assert failed["tasks"] == [{"mode": "paid", "status": "stale"}]
    assert reading["tasks"] == [{"mode": "history", "status": "running"}, {"mode": "unpaid", "status": "queued"}]
    assert reading["history_receipt"]["returned"] == reading["order_count"] == reading["invoice_count"] == 1
    assert reading["history_receipt"]["end"] == reading["covered_to"] < today.isoformat()
    assert reading["incremental_receipt"]["end"] == today.isoformat()
    assert reading["incremental_receipt"]["returned"] == 0
    assert reading["last_incremental_at"] and reading["history_locked"]
    assert len(mock.windows) == before
    headers = {"X-CSRF-Token": csrf}
    change = {"revision": result.json()["revision"], "ocr_start_hour": 20, "ocr_end_hour": 6}
    assert admin.put(f"{url}/{b}", headers=headers, json=change).is_success
    assert admin.put(f"{url}/{b}", headers=headers, json=change).status_code == 409


def test_partial_history_does_not_expose_cursor_or_claim_finished(world, actor, db_sessionmaker, monkeypatch):
    (a, b), mock, now, _ = world
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    monkeypatch.setattr(sync, "DOWNLOADS_PER_JOB", 1)
    assert _tick(db_sessionmaker, a, now, mock, kind="history")["code"] == "bounded_slice"
    with db_sessionmaker.begin() as db:
        raw = db.get(InvoiceSyncState, a).window_cursor
        db.get(InvoiceSyncState, b).window_cursor = "unreadable-legacy"
    admin, _ = actor("slice-reader", "sys.invoice_oa")
    url = "/api/v1/admin/invoice-oa/sync"
    result = admin.get(url)
    assert result.is_success and "signature" not in result.text and "unreadable-legacy" not in result.text
    items = {t["template_id"]: t for t in result.json()["templates"]}
    part = items[str(a)]
    assert part["history_slice"]["processed"] == 0 and part["history_slice"]["total"] == 1
    assert part["history_receipt"] is part["covered_to"] is None
    assert items[str(b)]["history_locked"] and items[str(b)]["history_receipt"] is None
    with db_sessionmaker() as db:
        assert db.get(InvoiceSyncState, a).window_cursor == raw
        assert db.get(InvoiceSyncState, b).window_cursor == "unreadable-legacy"
