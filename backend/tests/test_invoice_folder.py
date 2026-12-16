"""V39-I-01：用虚构票面走独立解析、共享身份库、OA 时序、最小证据与逐条核实。"""
import hashlib
import io
import json
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_OID, UUID, uuid5
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.db.base import utcnow
from app.db.models import (
    DeviceSession, InvoiceIdentity, InvoiceOAConnection, InvoiceOATemplate, InvoiceOAOrder, InvoiceOAAttachment,
    InvoiceOrderLink, InvoiceRiskEvent, InvoiceSource, InvoiceSyncState, LlmCall, Role, User, UserRole,
)
from app.invoice_folder.schemas import Manifest
from app.invoice_folder.service import ingest_local, ingest_oa_attachment
from app.security.crypto import decrypt_text, encrypt_text
from tests.test_auth import _bind_desktop
from tests.test_tasks_api import files_dir  # noqa: F401

F = Path(__file__).parent / "fixtures" / "invoice"
URL = "/api/v1/invoice-folder"
NUMBER = "26999000000000000001"
RED = "-00000000000000000007"
COMPANIES = ("虚构甲公司", "虚构乙公司")


def _xml(number=NUMBER):
    return (F / "vat_special.xml").read_bytes().replace(NUMBER.encode(), number.encode())


def _two_invoices_pdf():
    # 测试镜像自带的虚构样本生成器；用两个不同的号码而非同一页的复印件。
    from reportlab.pdfgen.canvas import Canvas
    from tests.fixtures.invoice.make_invoice_fixtures import H, ORDINARY_SCAN, SPECIAL, W, draw_invoice

    stream = io.BytesIO()
    pdf = Canvas(stream, pagesize=(W, H), invariant=1)
    for page in (SPECIAL, ORDINARY_SCAN):
        draw_invoice(pdf, page)
        pdf.showPage()
    pdf.save()
    return stream.getvalue()


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _manifest(files, *, device_id="fixture-device", folder="inbox", baseline=False, claimed_hash=None, **observation):
    return {
        "device_id": device_id,
        "files": [
            {"file_sha256": claimed_hash or _hash(data), "directory_digest": _hash(folder.encode()),
             "path_digest": _hash(f"{folder}/{name}".encode()),
             "instance_id": str(uuid5(NAMESPACE_OID, f"fixture:{folder}/{name}")),
             "is_baseline": baseline, **observation}
            for name, data in files
        ],
    }


def _post(actor, files, **kwargs):
    client, csrf = actor
    return client.post(
        URL + "/ingest", data={"manifest": json.dumps(_manifest(files, **kwargs))},
        files=[("files", (name, data, "application/octet-stream")) for name, data in files],
        headers={"X-CSRF-Token": csrf},
    )


def _items(response):
    assert 200 <= response.status_code < 300, response.text
    return response.json()["items"]


def _events(items):
    return [event["risk_type"] for item in items for event in item["events"]]


@pytest.fixture
def actor(make_user, db_sessionmaker, login):
    def make(name, *permissions):
        user = make_user(name)
        if permissions:
            with db_sessionmaker.begin() as db:
                role = Role(name=f"test-{name}", permissions=list(permissions))
                db.add(role)
                db.flush()
                db.add(UserRole(user_id=user.id, role_id=role.id))
        return login(name)

    return make


@pytest.fixture
def templates(db_sessionmaker, files_dir, monkeypatch):  # noqa: F811
    # 只种本地数据，没有真实 OA、网络请求或真实凭据；仅在本用例中模拟已授权状态。
    monkeypatch.setattr("app.invoice_oa.state.live_allowed", lambda db: True)
    with db_sessionmaker.begin() as db:
        conn = InvoiceOAConnection(
            base_url="https://example.invalid", rest_username="fixture", login_name="fixture-reader",
            rest_password_enc=encrypt_text("fixture-only"), enabled=True,
        )
        db.add(conn)
        db.flush()
        ids = []
        for i, company in enumerate(COMPANIES):
            tpl = InvoiceOATemplate(connection_id=conn.id, company=company, template_code=str(i), enabled=True)
            db.add(tpl)
            db.flush()
            ids.append(tpl.id)
            db.add(InvoiceSyncState(template_id=tpl.id, history_start=date(2020, 1, 1), paused=False,
                                    last_success_at=utcnow(), covered_from=date(2020, 1, 1),
                                    covered_to=max(date(2026, 11, 5), utcnow().astimezone(ZoneInfo("Asia/Shanghai")).date())))
    return ids


def _order(db, template_id, flow, when, paid):
    order = InvoiceOAOrder(
        template_id=template_id, company=db.get(InvoiceOATemplate, template_id).company,
        flow_id=flow, order_number_enc=encrypt_text(f"虚构报销申请-{flow}"),
        declared_at=when, paid_at=when if paid else None, payment_status="paid" if paid else "unconfirmed",
    )
    db.add(order)
    db.flush()
    return order


def _attach(db, order, file_id, number=NUMBER):
    item = InvoiceOAAttachment(order_id=order.id, file_id=file_id)
    db.add(item)
    db.flush()
    ingest_oa_attachment(db, item, "xml", _xml(number))
    return item


def test_native_formats_multi_invoice_and_fail_closed(actor, db_sessionmaker, files_dir, monkeypatch, tmp_path):
    # 种一个旧批次占位；新企业接口既不借用会清上批的目录，也不写原件卷。
    old_mem = tmp_path / "old-mem"
    old_mem.mkdir()
    (old_mem / "legacy").write_bytes(b"unchanged")
    monkeypatch.setenv("INVOICE_MEM_DIR", str(old_mem))
    get_settings.cache_clear()
    clerk = actor("operator", "use.invoice_folder")
    red = _xml(RED).replace("壹仟零陆拾圆整".encode(), "负壹仟零陆拾圆整".encode())
    for amount in (b"1000.00", b"60.00", b"1060.00", b"600.00", b"400.00"):
        red = red.replace(b">" + amount + b"<", b">-" + amount + b"<")
    files = [("red.xml", red), ("traditional.ofd", (F / "vat_ordinary.ofd").read_bytes()),
             ("two.pdf", _two_invoices_pdf()), ("broken.xml", b"<not-an-invoice>")]
    rows = _items(_post(clerk, files))
    assert len(rows) == 5
    assert sorted(Counter(row["file_index"] for row in rows).values()) == [1, 1, 1, 2]
    assert {r["status"] for r in rows} == {"pending"}  # 未配置 OA，连识别成功的票也不能报通过。
    with db_sessionmaker() as db:
        identities = db.scalars(select(InvoiceIdentity)).all()
        assert {decrypt_text(row.canonical_enc) for row in identities} == {
            f"digital:{RED}", f"digital:{NUMBER}", "digital:26999000000000000002",
            "traditional:011999000111:00012345",
        }
        red_identity = next(r for r in identities if decrypt_text(r.canonical_enc) == f"digital:{RED}")
        summary = json.loads(decrypt_text(red_identity.summary_enc))
        assert isinstance(summary["total"], str) and Decimal(summary["total"]) == Decimal("-1060.00")
        assert db.scalar(select(func.count()).select_from(InvoiceSource).where(InvoiceSource.identity_id.is_(None))) == 1
        assert db.scalar(select(func.count()).select_from(LlmCall)) == 0
    assert [p.name for p in old_mem.iterdir()] == ["legacy"] and (old_mem / "legacy").read_bytes() == b"unchanged"
    assert not any(p.is_file() for p in files_dir.rglob("*"))
    # 声明哈希不符和批数超限都是整次拒绝，不能留下部分收录结果。
    assert 400 <= _post(clerk, files[:1], claimed_hash="0" * 64).status_code < 500
    assert 400 <= _post(clerk, [("small.xml", red)] * 9).status_code < 500
    with db_sessionmaker() as db:
        assert db.scalar(select(func.count()).select_from(InvoiceSource)) == 5


def test_baseline_rename_replay_and_local_copy(actor, templates, db_sessionmaker):
    clerk = actor("clerk", "use.invoice_folder")
    files = [("receipt.xml", _xml())]
    with db_sessionmaker.begin() as db:
        order = _order(db, templates[0], "-000000000000000001", utcnow() - timedelta(days=5), paid=True)
        _attach(db, order, "-000000000000000002")
    entry_id = str(uuid5(NAMESPACE_OID, "fixture:original-entry"))
    assert _post(clerk, files, baseline=True, instance_id=entry_id).status_code == 403

    def trusted_baseline(files, **kwargs):
        # 只有已经授权的首次目录绑定才能调用服务层基线入口；普通入站不能自行免报警。
        manifest = Manifest.model_validate_json(json.dumps(_manifest(files, baseline=True, **kwargs)))
        with db_sessionmaker() as db:
            user = db.scalars(select(User).where(User.username == "clerk")).one()
            return ingest_local(db, user, manifest, [("xml", data) for _, data in files], allow_baseline=True)["items"]

    first = trusted_baseline(files, instance_id=entry_id)
    assert first[0]["status"] == "clear" and not _events(first)
    renamed, = _items(_post(clerk, [("renamed.xml", _xml())], instance_id=entry_id))
    assert renamed["source_id"] == first[0]["source_id"] and not renamed["events"] and not renamed["new_event_ids"]
    copy = trusted_baseline([("copy.xml", _xml())])  # 同目录的独立条目是复收，不是上个条目重命名
    assert _events(copy) == ["local_duplicate"] and copy[0]["new_event_ids"]
    retry = _items(_post(clerk, [("copy.xml", _xml())]))
    assert retry[0]["source_id"] == copy[0]["source_id"] and not retry[0]["new_event_ids"]
    elsewhere = trusted_baseline(files, folder="archive")
    assert _events(elsewhere) == ["local_duplicate"]
    with db_sessionmaker() as db:
        assert db.scalars(select(InvoiceRiskEvent.risk_type)).all() == ["local_duplicate"] * 2


def test_late_oa_and_normal_single_order_link(actor, templates, db_sessionmaker):
    clerk = actor("clerk", "use.invoice_folder")
    second = "26999000000000000009"
    rows = _items(_post(clerk, [("late.xml", _xml()), ("normal.xml", _xml(second))]))
    assert len(rows) == 2 and all(row["status"] == "clear" and not row["events"] for row in rows)
    with db_sessionmaker.begin() as db:
        # 固定历史收录时间，无需 sleep；同样都是晚同步，只有早于收票的历史记录应补报。
        seen = utcnow() - timedelta(days=7)
        for src in db.scalars(select(InvoiceSource)):
            src.observed_at = src.received_at = seen
        earlier = _order(db, templates[0], "-000001", seen - timedelta(days=2), paid=True)
        later = _order(db, templates[1], "000002", seen + timedelta(days=2), paid=False)
        attach = _attach(db, earlier, "000003")
        _attach(db, earlier, "000004")  # 同单多附件仍然只计一单
        _attach(db, later, "000005", second)
        ingest_oa_attachment(db, attach, "xml", _xml())  # 重试同一附件不重复落历史事件
    actual = _items(clerk[0].get(URL + "/risks"))
    assert [(event["risk_type"], event["severity"]) for event in actual] == [("oa_paid", "high")]
    with db_sessionmaker.begin() as db:
        assert db.scalars(select(InvoiceRiskEvent.is_late)).one() is True
        assert db.scalar(select(func.count()).select_from(InvoiceOrderLink)) == 2
        db.get(InvoiceSyncState, templates[1]).failures = [{"code": "TEST_WINDOW_FAILED"}]
    incomplete, = _items(_post(clerk, [("unchecked.xml", _xml("26999000000000000010"))]))
    assert incomplete["status"] == "pending" and incomplete["reason"] == "COVERAGE_INCOMPLETE"


def test_offline_observation_uses_detection_time_not_queue_delivery(api, actor, templates, db_sessionmaker):
    clerk = actor("offline", "use.invoice_folder")
    seen = utcnow() - timedelta(days=4)
    # 离线检测时此单尚不存在；先同步了支付，再投递客户端积压的检测，不能误称曾经报销。
    with db_sessionmaker.begin() as db:
        order = _order(db, templates[0], "00075", seen + timedelta(days=2), paid=True)
        _attach(db, order, "00076")
    files = [("offline.xml", _xml())]
    assert 400 <= _post(clerk, files, observed_at=seen.isoformat()).status_code < 500  # 未绑定 Web 不能倒填时间
    _, binding = _bind_desktop(clerk[0], clerk[1], api)
    device_id = binding["device_session_id"]
    with db_sessionmaker.begin() as db:
        db.get(DeviceSession, UUID(device_id)).created_at = seen - timedelta(days=1)
    first, = _items(_post(clerk, files, device_id=device_id, observed_at=seen.isoformat()))
    retry, = _items(_post(clerk, files, device_id=device_id, observed_at=seen.isoformat()))
    listed, = _items(clerk[0].get(URL + "/sources"))
    assert first["source_id"] == retry["source_id"] == listed["source_id"]
    # 检测时间由客户端报告，OA 单落在两种时间之间：不误报已报销，也不武断判通过。
    assert {(row["status"], row["reason"]) for row in (first, retry, listed)} == {
        ("pending", "OBSERVATION_TIME_UNCERTAIN")}
    assert not first["events"] and not retry["new_event_ids"] and not _items(clerk[0].get(URL + "/risks"))
    with db_sessionmaker() as db:
        assert db.scalars(select(InvoiceSource.observed_at).where(InvoiceSource.source_kind == "local")).one() == seen


def test_unknown_oa_chronology_stays_pending_on_retry_and_sources(actor, templates, db_sessionmaker):
    clerk = actor("clerk", "use.invoice_folder")
    files = [("unknown-date.xml", _xml())]
    initial, = _items(_post(clerk, files))
    assert initial["status"] == "clear"  # 两模板覆盖完整，但此时 OA 尚未入库
    with db_sessionmaker.begin() as db:
        order = _order(db, templates[0], "00119", None, paid=False)
        _attach(db, order, "00120")
    retry, = _items(_post(clerk, files))
    listed, = _items(clerk[0].get(URL + "/sources"))
    for row in (retry, listed):
        assert row["source_id"] == initial["source_id"]
        assert (row["status"], row["reason"]) == ("pending", "OA_CHRONOLOGY_UNKNOWN")
    assert retry["new_event_ids"] == [] and _items(clerk[0].get(URL + "/risks")) == []


def test_cross_company_access_and_non_destructive_verification(actor, templates, db_sessionmaker):
    clerk = actor("clerk", "use.invoice_folder")
    other = actor("other", "use.invoice_folder")
    auditor = actor("auditor", "content.invoice_audit")
    ops = actor("ops", "sys.invoice_oa", "sys.ops")
    history = utcnow() - timedelta(days=4)
    flows = ("-9000000000000000011", "009000000000000000012")
    with db_sessionmaker.begin() as db:
        paid = _order(db, templates[0], flows[0], history, paid=True)
        unpaid = _order(db, templates[1], flows[1], history, paid=False)
        _attach(db, paid, "001")
        _attach(db, unpaid, "-002")
    submitted = _items(_post(clerk, [("receipt.xml", _xml())]))
    notices = {ev["risk_type"]: ev["severity"] for row in submitted for ev in row["events"]}
    assert notices.get("oa_paid") == "high" and notices.get("oa_closed") == "medium"
    for route in ("/risks", "/sources", "/audit/risks"):
        assert ops[0].get(URL + route).status_code == 403
    assert _post(ops, [("x.xml", _xml())]).status_code == 403
    assert clerk[0].get(URL + "/audit/risks").status_code == 403
    assert _items(other[0].get(URL + "/risks")) == [] and _items(other[0].get(URL + "/sources")) == []
    masked = json.dumps(_items(clerk[0].get(URL + "/risks")), ensure_ascii=False)
    for sensitive in (*flows, NUMBER, "虚构示例科技有限公司", "91999999MA00000001"):
        assert sensitive not in masked
    audit_rows = _items(auditor[0].get(URL + "/audit/risks"))
    cross, = [event for event in audit_rows if event["risk_type"] == "cross_order"]
    assert {order["company"] for order in cross["orders"]} == set(COMPANIES)
    path = URL + f'/audit/risks/{cross["id"]}/verify'
    note = "虚构核实备注"
    assert clerk[0].post(path, json={"note": note}, headers={"X-CSRF-Token": clerk[1]}).status_code == 403
    r = auditor[0].post(path, json={"note": note}, headers={"X-CSRF-Token": auditor[1]})
    assert 200 <= r.status_code < 300, r.text
    with db_sessionmaker() as db:
        history_rows = db.scalars(select(InvoiceRiskEvent)).all()
        assert len(history_rows) == len(audit_rows)
        for ev in history_rows:
            if str(ev.id) == cross["id"]:
                assert ev.status == "verified" and ev.verified_at and ev.verified_by
                assert decrypt_text(ev.note_enc) == note
            else:
                assert ev.status == "open"
        assert db.scalar(select(func.count()).select_from(InvoiceIdentity)) == 1
        assert db.scalar(select(func.count()).select_from(InvoiceOrderLink)) == 2

    # 误核实后支持撤销，恢复为待处理状态；非审计员禁止调用，重复撤销幂等
    unverify_path = URL + f'/audit/risks/{cross["id"]}/unverify'
    assert clerk[0].post(unverify_path, json={}, headers={"X-CSRF-Token": clerk[1]}).status_code == 403
    ru = auditor[0].post(unverify_path, json={}, headers={"X-CSRF-Token": auditor[1]})
    assert 200 <= ru.status_code < 300, ru.text
    assert ru.json()["status"] == "open" and ru.json()["verified_at"] is None and ru.json()["note"] is None
    ru_again = auditor[0].post(unverify_path, json={}, headers={"X-CSRF-Token": auditor[1]})
    assert 200 <= ru_again.status_code < 300 and ru_again.json()["status"] == "open"
    with db_sessionmaker() as db:
        ev = db.get(InvoiceRiskEvent, UUID(cross["id"]))
        assert ev is not None and ev.status == "open" and ev.verified_at is None and ev.verified_by is None and ev.note_enc is None
