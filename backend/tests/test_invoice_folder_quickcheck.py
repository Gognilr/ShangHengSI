"""虚构单票核验：真实权限、内存入站、共享 OA 索引和只读边界。"""
from sqlalchemy import func, select

from app.db.base import utcnow
from app.db.models import (
    InvoiceIdentity, InvoiceOAAttachment, InvoiceOAOrder, InvoiceOrderLink, InvoiceRiskEvent, InvoiceSource,
    InvoiceSyncState, LlmCall,
)
from app.invoice_folder import service
from tests.test_invoice_folder import NUMBER, URL, _attach, _order, _post, _two_invoices_pdf, _xml, actor, templates
from tests.test_invoice_folder_device import _zip
from tests.test_tasks_api import files_dir  # noqa: F401

CHECK = URL + "/quick-check"
SECOND = "26999000000000000002"


def _upload(who, data, name="private.xml"):
    client, csrf = who
    return client.post(CHECK, files={"file": (name, data)}, headers={"X-CSRF-Token": csrf})


def _check(who, data, name="private.xml"):
    response = _upload(who, data, name)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"reimbursement", "reason", "number_hint", "covered_from", "covered_to"}
    assert not any(v in response.text for v in (NUMBER, SECOND, "private", "fixture", "1060", "flow", "虚构"))
    return response.json()


def _counts(factory):
    with factory() as db:
        return [db.scalar(select(func.count()).select_from(table)) for table in (
            InvoiceSource, InvoiceIdentity, InvoiceOrderLink, InvoiceOAOrder, InvoiceOAAttachment,
            InvoiceRiskEvent, InvoiceSyncState, LlmCall)]


def test_read_only_and_positive_evidence(actor, templates, db_sessionmaker, monkeypatch):
    clerk = actor("quick-clerk", "use.invoice_folder")
    with db_sessionmaker.begin() as db:
        _attach(db, _order(db, templates[0], "flow-paid", utcnow(), True), "file1")
        _attach(db, _order(db, templates[1], "flow-open", utcnow(), False), "file2", SECOND)
    before = _counts(db_sessionmaker)
    result = _check(clerk, _xml())
    assert result["reimbursement"] == "paid" and result["number_hint"] == "••••0001"
    assert result["covered_from"] == "2020-01-01" and result["covered_to"] >= "2026-11-03"
    assert _check(clerk, _xml(SECOND))["reimbursement"] == "closed"
    third = _xml("26999000000000000003")
    assert _check(clerk, third)["reimbursement"] == "not_found"
    with db_sessionmaker.begin() as db:
        db.get(InvoiceSyncState, templates[0]).paused = True
    assert _check(clerk, _xml())["reimbursement"] == "paid"
    assert _check(clerk, third)["reason"] == "coverage"
    monkeypatch.setattr("app.invoice_oa.state.live_allowed", lambda db: False)
    disabled = _check(clerk, _xml())
    assert disabled["reimbursement"] == "unknown" and disabled["reason"] == "disabled"
    assert disabled["covered_to"] is None
    assert before == _counts(db_sessionmaker)
    assert clerk[0].get(URL + "/ledger").json()["items"] == []


def test_no_local_source_or_uncovered_date_as_proof(actor, templates, db_sessionmaker):
    other = actor("other-owner", "use.invoice_folder")
    assert _post(other, [("other.xml", _xml())]).is_success
    clerk = actor("quick-checker", "use.invoice_folder")
    before = _counts(db_sessionmaker)
    assert _check(clerk, _xml())["reimbursement"] == "not_found"
    assert _check(clerk, _xml().replace(b"2026-11-03", b"2019-12-31"))["reason"] == "outside"
    assert _check(clerk, _xml().replace(b"2026-11-03", b"unknown"))["reason"] == "no_date"
    with db_sessionmaker.begin() as db:
        db.get(InvoiceSyncState, templates[1]).failures = [{"reason": "fixture"}]
    assert _check(clerk, _xml())["reason"] == "coverage"
    assert before == _counts(db_sessionmaker)


def test_one_complete_invoice_only(actor, templates, db_sessionmaker, monkeypatch):
    clerk = actor("quick-single", "use.invoice_folder")
    before = _counts(db_sessionmaker)
    assert _check(clerk, _two_invoices_pdf(), "two.pdf")["reason"] == "multiple"
    assert _check(clerk, b"<broken>")["reason"] == "parse"
    assert _check(clerk, _xml().replace(NUMBER.encode(), SECOND.encode(), 1))["reason"] == "parse"
    ofd = _zip([("OFD.xml", b"<OFD/>"), ("one.xml", _xml()), ("two.xml", _xml(SECOND))])
    assert _check(clerk, ofd, "two.ofd")["reason"] == "parse"
    def dual(number):
        tags = b'<Tags><InvoiceNumber><ObjectRef>5</ObjectRef></InvoiceNumber></Tags>'
        page = b'<TextObject ID="5"><TextCode>' + number.encode() + b'</TextCode></TextObject>'
        return _zip([("OFD.xml", b"<OFD/>"), ("one.xml", _xml()), ("Tags.xml", tags), ("Page.xml", page)])

    assert _check(clerk, dual(SECOND), "one.ofd")["reason"] == "parse"
    assert _check(clerk, dual(NUMBER), "one.ofd")["reimbursement"] == "not_found"
    mixed_date = _xml().replace(b"</IssueTime>", b"</IssueTime><IssueDate>2020-05-06</IssueDate>")
    assert _check(clerk, mixed_date)["reason"] == "parse"
    partial = service._parse("xml", _xml(), 0)
    partial.failures.append((2, "fixture"))
    monkeypatch.setattr(service, "_parse", lambda *args, **kw: partial)
    assert _check(clerk, _xml())["reason"] == "parse"
    partial.failures.clear()
    partial.invoices *= 2
    assert _check(clerk, _xml())["reason"] == "multiple"
    assert before == _counts(db_sessionmaker)


def test_permission_csrf_and_upload_limits(actor, files_dir, monkeypatch):
    assert _upload(actor("quick-auditor", "content.invoice_audit"), _xml()).status_code == 403
    clerk = actor("quick-limits", "use.invoice_folder")
    client, token = clerk
    headers = {"X-CSRF-Token": token}
    assert client.post(CHECK, files={"file": ("a.xml", _xml())}).status_code == 403
    assert client.post(CHECK, headers=headers, json={"number": NUMBER}).status_code == 422
    assert client.post(CHECK, headers=headers, files=[("file", ("a.xml", _xml()))] * 2).status_code == 422
    assert _upload(clerk, _zip([("a.xml", _xml())]), "file.zip").status_code == 422
    monkeypatch.setattr(service.intake, "MAX_FILE_BYTES", 100)
    assert _upload(clerk, _xml()).status_code == 413
    for _ in range(6):
        assert _upload(clerk, _xml()).status_code == 413
    assert _upload(clerk, _xml()).status_code == 429
