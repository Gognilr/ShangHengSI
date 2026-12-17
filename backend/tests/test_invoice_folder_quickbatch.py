"""批量即时核验：模拟业务数据、真实 HTTP / PostgreSQL / 解析，保留旧单票入口。"""
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep

import pytest
from sqlalchemy import func, select, update

from app.db.base import utcnow
from app.db.models import Job, Role
from app.invoice import store
from app.invoice_folder import quick_batch
from tests.test_invoice_folder import NUMBER, URL, _attach, _order, _two_invoices_pdf, _xml, actor, templates  # noqa: F401
from tests.test_invoice_folder_device import _zip
from tests.test_invoice_folder_quickcheck import _counts
from tests.test_invoice_oa_enhancements import _make_rar5
from tests.test_tasks_api import files_dir  # noqa: F401

BATCH = URL + "/quick-check/batches"
FIXTURES = Path(__file__).parent / "fixtures" / "invoice"


@pytest.fixture
def quick_mem(monkeypatch, tmp_path, files_dir):
    root = tmp_path / "invoice_mem"
    monkeypatch.setattr(store, "root", lambda: root)
    return root


def _request(who, files):
    return who[0].post(
        BATCH, files=[("files", (name, data, "application/octet-stream")) for name, data in files],
        headers={"X-CSRF-Token": who[1]},
    )


def _poll(who, bid):
    deadline = monotonic() + 40
    while monotonic() < deadline:
        r = who[0].get(BATCH + "/" + bid)
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "no-store"
        result = r.json()
        if result["state"] in {"completed", "partial", "failed"}:
            return result
        sleep(0.05)
    pytest.fail("worker did not finish batch")


def _two_on_page():
    from reportlab.pdfgen.canvas import Canvas
    from tests.fixtures.invoice.make_invoice_fixtures import H, SPECIAL, W, draw_invoice

    # 两张不同票的尾号刻意相同，不能用掩码或同一页号合并。
    other = "27999000000000000001"
    stream = BytesIO()
    pdf = Canvas(stream, pagesize=(W, H * 2 + 10), invariant=1)
    pdf.saveState()
    pdf.translate(0, H + 10)
    draw_invoice(pdf, SPECIAL)
    pdf.restoreState()
    draw_invoice(pdf, {**SPECIAL, "number": other, "qr": SPECIAL["qr"].replace(NUMBER, other)})
    pdf.showPage()
    pdf.save()
    return stream.getvalue()


def test_batch_multiple_sources_order_permissions_and_no_writes(
    actor, templates, quick_mem, db_sessionmaker, login,
):
    clerk = actor("qx-clerk", "use.invoice_folder")
    auditor = actor("qx-auditor", "use.invoice_folder", "content.invoice_audit_view")
    with db_sessionmaker.begin() as db:
        _attach(db, _order(db, templates[0], "fixture-paid-001", utcnow(), True), "fixture-a")
        _attach(db, _order(db, templates[1], "fixture-unpaid-002", utcnow(), False), "fixture-b")
    counts_before = _counts(db_sessionmaker)
    files = [
        ("Pages.pdf", _two_invoices_pdf()), ("SamePage.pdf", _two_on_page()),
        ("Nested.zip", _zip([("Level2.zip", _zip([("Level3.zip", _zip([("发票/XML票.xml", _xml())]))]))])),
        ("Example.rar", _make_rar5([("Archive/One.xml", _xml())])),
        ("Damaged.zip", b"not-an-archive"),
        ("Seven.7z", (FIXTURES / "quick-archive.7z").read_bytes()),
        *[(f"{i}.xml", _xml()) for i in range(5)],
    ]
    started = _request(clerk, files)
    assert started.status_code == 202, started.text
    info = started.json()
    assert info["file_count"] == 11
    bid = info["id"]
    d = quick_mem / "quick-check-v1" / bid
    assert b"Pages.pdf" not in (d / "state.bin").read_bytes()
    assert _xml() != (d / "input-2.bin").read_bytes()
    assert _request(clerk, files[:1]).status_code == 429
    assert auditor[0].get(BATCH + "/" + bid).status_code == 404
    assert login("qx-clerk")[0].get(BATCH + "/" + bid).status_code == 404
    stop = Event()
    worker = Thread(target=quick_batch.run_worker, args=(db_sessionmaker, stop), daemon=True)
    worker.start()
    try:
        bulk = _poll(clerk, bid)
        assert bulk["state"] == "partial" and bulk["processed_files"] == 11
        assert {r["page"] for r in bulk["items"] if r["file_index"] == 0} == {1, 2}
        same = [r for r in bulk["items"] if r["file_index"] == 1]
        assert len(same) == 2 and all(r["kind"] == "invoice" and r["page"] == 1 for r in same), same
        assert len({r["id"] for r in same}) == 2
        assert {r["number_hint"] for r in same} == {"••••0001"}
        assert {r["reimbursement"] for r in same} == {"paid", "not_found"}
        assert any(r["member_name"] == "Level2.zip/Level3.zip/发票/XML票.xml" for r in bulk["items"])
        assert any(r["member_name"] == "Archive/One.xml" for r in bulk["items"])
        assert any(r["file_index"] == 4 and r["reason"] == "archive_invalid" for r in bulk["items"])
        assert any(r["member_name"] == "Actual/Example.xml" for r in bulk["items"])
        assert bulk["checked_count"] + bulk["pending_count"] == len(bulk["items"])
        assert not list(d.glob("input-*.bin"))
        paid = next(r for r in same if r["reimbursement"] == "paid")
        assert paid["orders_total"] == 2
        assert all(o["order_number_masked"] and o["company"] == "" for o in paid["orders"])
        assert all("fixture" not in o["order_number"] for o in paid["orders"])
        b = _request(auditor, [("One.xml", _xml())])
        assert b.status_code == 202, b.text
        aud_id = b.json()["id"]
        detail = _poll(auditor, aud_id)["items"][0]
        assert [o["payment_status"] for o in detail["orders"]] == ["paid", "unconfirmed"]
        assert detail["orders"][0]["order_number"] == "虚构报销申请-fixture-paid-001"
        assert detail["orders"][0]["order_number_masked"] is False
        assert "flow_id" not in detail["orders"][0]
        with db_sessionmaker.begin() as db:
            db.execute(update(Role).where(Role.name == "test-qx-auditor").values(permissions=["use.invoice_folder"]))
        after = auditor[0].get(BATCH + "/" + aud_id).json()["items"][0]
        assert after["orders"][0]["order_number_masked"] is True
        with db_sessionmaker() as db:
            assert db.scalar(select(func.count()).select_from(Job)) == 0
        assert _counts(db_sessionmaker) == counts_before
    finally:
        stop.set()
        worker.join(timeout=5)


def test_batch_clear_interruption_and_expiry(actor, quick_mem):
    clerk = actor("qx-clear", "use.invoice_folder")
    response = _request(clerk, [("one.xml", _xml())])
    assert response.status_code == 202, response.text
    bid = response.json()["id"]
    d = quick_mem / "quick-check-v1" / bid
    assert clerk[0].delete(BATCH + "/" + bid, headers={"X-CSRF-Token": clerk[1]}).status_code == 204
    assert not d.exists()
    assert clerk[0].get(BATCH + "/" + bid).status_code == 404

    response = _request(clerk, [("one.xml", _xml())])
    assert response.status_code == 202
    bid = response.json()["id"]
    d = quick_mem / "quick-check-v1" / bid
    state = quick_batch._load(d)
    state["state"] = "running"
    quick_batch._write(d, state)
    quick_batch._after_restart()
    resumed = clerk[0].get(BATCH + "/" + bid).json()
    assert resumed["state"] == "failed" and resumed["items"][0]["reason"] == "interrupted"
    assert not list(d.glob("input-*.bin"))
    state = quick_batch._load(d)
    state["expires_at"] = 0
    quick_batch._write(d, state)
    assert clerk[0].get(BATCH + "/" + bid).status_code == 404
    quick_batch._after_restart()
    assert not d.exists()
