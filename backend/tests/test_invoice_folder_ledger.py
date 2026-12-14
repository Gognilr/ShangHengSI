"""虚构目录、OA 回执和密钥。只在已隔离的 PostgreSQL 测试库运行。"""
import json
from datetime import datetime, timedelta
from time import perf_counter
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from sqlalchemy import select

from app.db.base import utcnow
from app.db.models import InvoiceIdentity, InvoiceOrderLink, InvoiceSource, InvoiceSyncState, User
from app.security import crypto, rotate
from tests.test_invoice_folder import (
    NUMBER, URL, _attach, _hash, _items, _manifest, _order, _post, _xml, actor, templates,
)
from tests.test_invoice_folder_device import DEVICE, _credentials, _entry, _register, _upload, _zip
from tests.test_migrations import ADMIN_URL, _alembic, db_url  # noqa: F401
from tests.test_tasks_api import files_dir  # noqa: F401


def _snapshot(entry):
    return {"root_digest": entry["directory_digest"], "entries": [
        {"instance_id": entry["instance_id"], "file_sha256": entry["file_sha256"]},
    ]}


def test_folder_silent_baseline_and_later_payment_by_own_receipt(api, actor, templates, db_sessionmaker):
    web = actor("clerk", "use.invoice_folder")
    token, did = _credentials(api, web)
    second, third = "26999000000000000002", "26999000000000000003"
    files = [("one.zip", _zip([("a.xml", _xml()), ("b.xml", _xml(second)),
                               ("c.xml", _xml(third)), ("unreadable.txt", b"fixture")]))]
    manifest = _manifest(files, device_id=did)
    entry = _entry(manifest)
    with db_sessionmaker.begin() as db:
        order = _order(db, templates[0], "00007001", utcnow() - timedelta(days=4), True)
        _attach(db, order, "a1")
        _attach(db, order, "a2")
    binding = _register(api, token, [entry], root=b"inbox").json()["binding_id"]
    headers = {**token, "X-Invoice-Binding": binding}
    assert len(_items(_upload(api, headers, files, manifest))) == 4
    body = _snapshot(entry)

    def lookup(payload):
        return api.post(DEVICE + "/ledger", headers=headers, json=payload)

    response = lookup(body)
    rows = _items(response)
    assert response.headers["cache-control"] == "no-store"
    assert len(rows) == 4 and len({r["source_id"] for r in rows}) == 4
    assert {r["file_index"] for r in rows} == {0}
    assert not any(v in response.text for v in ("one.zip", "a.xml", "unreadable", "00007001",
                                                "owner_id", "order_id", "identity_id", "digest", "file_sha256"))
    by_tail = {r["number_hint"][-4:]: r for r in rows if r["number_hint"]}
    assert by_tail["0001"]["number"] == NUMBER
    assert by_tail["0001"]["reimbursement"] == "paid" and by_tail["0001"]["orders"] == 1
    assert by_tail["0002"]["reimbursement"] == "not_found"
    assert by_tail["0003"]["total"] == "1060.00"
    assert [(r["reimbursement"], r["reason"]) for r in rows if not r["number_hint"]] == [("unknown", "parse")]
    assert not _items(web[0].get(URL + "/risks"))
    with db_sessionmaker.begin() as db:
        order = _order(db, templates[1], "after", utcnow(), False)
        _attach(db, order, "b1", second)
        db.get(InvoiceSyncState, templates[1]).paused = True
    assert sorted(r["reimbursement"] for r in _items(lookup(body))) == ["closed", "paid", "unknown", "unknown"]
    assert not _items(web[0].get(URL + "/risks"))
    assert not _items(lookup({**body, "entries": []}))  # 删除不删收录
    assert len(_items(web[0].get(URL + "/ledger"))) == 4
    assert lookup({**body, "root_digest": _hash(b"foreign")}).status_code == 409
    assert lookup({**body, "entries": body["entries"] * 21}).status_code == 422
    for changes, reason in (({"file_sha256": None}, "pending"), ({"file_sha256": _hash(b"edited")}, "unlinked"),
                            ({"instance_id": str(uuid4())}, "unlinked")):
        row, = _items(lookup({**body, "entries": [{**body["entries"][0], **changes}]}))
        assert not row["source_id"] and row["reason"] == reason and row["reimbursement"] == "unknown"
    other = actor("clerk_2", "use.invoice_folder")
    assert not _items(other[0].get(URL + "/ledger"))
    # 同根摘要和同一份清单也不能跨账号复用绑定。只获审计权限的设备不能查本人清单。
    foreign, _ = _credentials(api, other)
    own_binding = _register(api, foreign, [], root=b"inbox").json()["binding_id"]
    assert api.post(DEVICE + "/ledger", headers={**foreign, "X-Invoice-Binding": binding},
                    json=body).status_code == 409
    missing, = _items(api.post(DEVICE + "/ledger", headers={**foreign, "X-Invoice-Binding": own_binding},
                               json=body))
    assert missing["reason"] == "unlinked" and missing["source_id"] is None
    auditor = actor("audit_only", "content.invoice_audit")
    assert auditor[0].get(URL + "/ledger").status_code == 403
    weak, _ = _credentials(api, auditor)
    assert api.post(DEVICE + "/ledger", headers={**weak, "X-Invoice-Binding": binding}, json=body).status_code == 403
    assert api.post(DEVICE + "/ledger", headers=token, json=body).status_code == 409
    assert web[0].post(DEVICE + "/ledger", json=body).status_code in (401, 403)
    assert _register(api, token, [], root=b"new", previous_binding_id=binding).is_success
    assert lookup(body).status_code == 409


def test_history_filters_before_paging_and_counts_only_own_dates(actor, templates, db_sessionmaker, monkeypatch):
    clerk = actor("history", "use.invoice_folder")[0]
    other = actor("another", "use.invoice_folder")[0]
    auditor = actor("audit", "content.invoice_audit")[0]
    midnight = datetime.fromisoformat("2026-12-11T00:00:00+08:00")
    ids = [UUID(int=i + 1) for i in range(42)]
    # 两个同秒组，跨上海午夜，已支付在原三页上分布为 10、10、1。最后另加一条他人来源。
    with db_sessionmaker.begin() as db:
        owner = db.scalar(select(User.id).where(User.username == "history"))
        foreign = db.scalar(select(User.id).where(User.username == "another"))
        paid = _order(db, templates[0], "paid", midnight, True)
        closed = _order(db, templates[1], "pending", midnight, False)
        for i, sid in enumerate(ids):
            key = f"digital:{i + 1:020d}"
            identity = InvoiceIdentity(id=uuid4(), identity_hmac=crypto.invoice_identity_hmac(key),
                                       canonical_enc=crypto.encrypt_text(key))
            db.add(identity)
            db.flush()
            if i % 2 == 0 or i % 6 == 1:
                db.add(InvoiceOrderLink(identity_id=identity.id, order_id=paid.id if i % 2 == 0 else closed.id))
            facts = {"date": "2019-12-31" if i % 6 == 5 else "2026-01-01"}
            db.add(InvoiceSource(id=sid, identity_id=identity.id, source_kind="local",
                                 owner_id=owner if i < 41 else foreign, file_sha256=_hash(sid.bytes),
                                 occurrence_key=_hash(sid.bytes), parse_status="recognized",
                                 observed_at=midnight if i < 20 else midnight - timedelta(microseconds=1),
                                 local_facts_enc=crypto.encrypt_text(json.dumps(facts))))

    # 只计虚构样本的解密次数、响应字节与请求耗时，不输出明细。
    decrypt, calls = crypto.decrypt_text, 0

    def measure(*args, **kwargs):
        nonlocal calls
        calls += 1
        return decrypt(*args, **kwargs)

    monkeypatch.setattr(crypto, "decrypt_text", measure)

    def page(**params):
        start, before = perf_counter(), calls
        response = clerk.get(URL + "/ledger", params=params)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        if params == {"offset": 0} or "to" in params:
            print("B-04:", calls - before, "decryptions,", len(response.content), "bytes,",
                  round((perf_counter() - start) * 1000, 1), "ms")
        return response.json()

    pages = [page(offset=i) for i in (0, 20, 40)]
    expected = [str(sid) for sid in ids[:41]]
    assert [r["source_id"] for p in pages for r in p["items"]] == expected
    assert [p["more"] for p in pages] == [True, True, False]
    assert all(p["total"] == 41 for p in pages)
    paid_pages = [page(offset=i, reimbursement="paid") for i in (0, 20)]
    assert [r["source_id"] for p in paid_pages for r in p["items"]] == expected[::2]
    assert [p["more"] for p in paid_pages] == [True, False]
    assert all(p["total"] == 21 and p["counts"] == {
        "paid": 21, "closed": 7, "not_found": 7, "unknown": 6,
    } for p in paid_pages)
    day = page(**{"from": "2026-12-10", "to": "2026-12-10"}, reimbursement="paid")
    assert day["total"] == 11 and sum(day["counts"].values()) == 21
    assert all(r["reason"] == "outside" for r in page(reimbursement="unknown")["items"])
    assert not page(**{"from": "2026-12-12"})["total"]
    assert other.get(URL + "/ledger").json()["total"] == 1
    assert auditor.get(URL + "/ledger?reimbursement=paid").status_code == 403
    assert clerk.get(URL + "/ledger?reimbursement=invalid").status_code == 422
    assert clerk.get(URL + "/ledger?from=2026-12-11&to=2026-12-10").status_code == 422
    with db_sessionmaker.begin() as db:
        db.get(InvoiceSyncState, templates[1]).paused = True
    gap = page(reimbursement="not_found")
    assert not gap["coverage"]["ready"] and not gap["items"] and not gap["total"]
    assert gap["counts"] == {"paid": 21, "closed": 7, "not_found": 0, "unknown": 13}


def test_old_receipt_needs_exact_occurrence_and_cannot_borrow_shared_amount(api, actor, templates, db_sessionmaker):
    web = actor("owner", "use.invoice_folder")
    token, did = _credentials(api, web)
    files = [("one.xml", _xml())]
    manifest = _manifest(files, device_id=did)
    entry = _entry(manifest)
    binding = _register(api, token, [], root=b"inbox").json()["binding_id"]
    headers = {**token, "X-Invoice-Binding": binding}
    source, = _items(_upload(api, headers, files, manifest))
    _items(_post(web, files, device_id=did))  # 普通入口伪造相同的公开观察字段，不是绑定回执
    with db_sessionmaker.begin() as db:
        for record in db.scalars(select(InvoiceSource)):
            record.folder_receipts = record.local_facts_enc = None
    row, = _items(api.post(DEVICE + "/ledger", headers=headers, json=_snapshot(entry)))
    assert row["source_id"] == source["source_id"]
    assert row["reimbursement"] == "unknown" and row["reason"] == "no_date" and row["total"] is None


def test_personal_facts_survive_rotation(actor, files_dir, db_engine, db_sessionmaker):
    _items(_post(actor("rotation", "use.invoice_folder"), [("ticket.xml", _xml())]))
    files_dir.mkdir(exist_ok=True)
    old, new = crypto.get_master_key(), b"L" * 32
    rotate.rotate_key(db_engine, files_dir, old, new)
    rotate.verify_key(db_engine, files_dir, new)
    with db_sessionmaker() as db:
        blob = db.scalar(select(InvoiceSource.local_facts_enc))
        assert json.loads(crypto.decrypt_text(blob, key=new))["total"] == "1060.00"
        with pytest.raises(crypto.DecryptionError):
            crypto.decrypt_text(blob, key=old)


@pytest.mark.skipif(not ADMIN_URL, reason="未设置 TEST_DATABASE_URL")
def test_0072_leaves_legacy_receipt_intact_on_upgrade_and_downgrade(db_url):
    cfg = _alembic(db_url)
    command.upgrade(cfg, "0071")
    with psycopg.connect(db_url, autocommit=True) as db:
        db.execute("INSERT INTO invoice_sources (source_kind,file_sha256,occurrence_key,observed_at) "
                   "VALUES ('local',%s,%s,now())", ("1" * 64, "2" * 64))
        command.upgrade(cfg, "0072")
        assert db.execute("SELECT folder_receipts, local_facts_enc FROM invoice_sources").fetchone() == (None, None)
        command.downgrade(cfg, "0071")
        assert db.execute("SELECT occurrence_key FROM invoice_sources").fetchone()[0] == "2" * 64
