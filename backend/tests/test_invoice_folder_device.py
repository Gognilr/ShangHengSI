"""V39-I-04：虚构固定目录观察、授权首批快照、重投和有界 ZIP；不访问真实 OA。"""
import io
import json
from datetime import timedelta
from uuid import NAMESPACE_OID, UUID, uuid5
from zipfile import ZIP_DEFLATED, ZipFile

from sqlalchemy import func, select

from app.db.base import utcnow
from app.db.models import InvoiceSource
from tests.test_auth import _bind_desktop
from tests.test_invoice_folder import (
    URL, _attach, _events, _hash, _items, _manifest, _order, _post, _xml, actor, templates,
)
from tests.test_tasks_api import files_dir  # noqa: F401

DEVICE = URL + "/device"


def _credentials(api, web):
    _, data = _bind_desktop(*web, api)
    return {"Authorization": "Bearer " + data["device_token"]}, data["device_session_id"]


def _register(api, headers, entries, root=b"fixture/root", **rebind):
    return api.post(DEVICE + "/bind", headers=headers, json={
        "root_digest": _hash(root), "entries": entries, **rebind,
    })


def _entry(manifest):
    return {k: v for k, v in manifest["files"][0].items() if k in {
        "instance_id", "file_sha256", "path_digest", "directory_digest",
    }}


def _upload(api, headers, files, manifest):
    return api.post(DEVICE + "/ingest", headers=headers,
                    files=[("files", (name, data, "application/octet-stream")) for name, data in files],
                    data={"manifest": json.dumps(manifest)})


def test_device_frozen_snapshot_copy_notifications_and_idempotent_ack(api, actor, templates, db_sessionmaker):
    web = actor("desk_clerk", "use.invoice_folder")
    auth, did = _credentials(api, web)
    ctx = api.get(DEVICE + "/context", headers=auth)
    assert ctx.status_code == 200 and ctx.json()["device_id"] == did
    assert UUID(ctx.json()["owner_id"]) and ctx.json()["server_instance_id"]
    # 普通浏览器可见证据但无权把新票标为历史，也不能代替后台确认桌面通知。
    assert web[0].get(DEVICE + "/context").status_code in (401, 403)
    weak, _ = _credentials(api, actor("ops_only", "sys.ops"))
    assert api.get(DEVICE + "/context", headers=weak).status_code == 403

    files = [("fiction.xml", _xml())]
    other_files = [("copy.xml", _xml())]
    original = _manifest(files, device_id=did)
    copy = _manifest(other_files, device_id=did)
    entry = _entry(original)
    with db_sessionmaker.begin() as db:
        old_order = _order(db, templates[0], "00007001", utcnow() - timedelta(days=3), True)
        _attach(db, old_order, "00007002")
    bound = _register(api, auth, [entry])
    assert bound.is_success, bound.text
    binding = bound.json()
    assert binding["baseline_count"] == 1
    retry_binding = _register(api, auth, [entry])
    assert retry_binding.is_success and retry_binding.json()["binding_id"] == binding["binding_id"]
    assert 400 <= _register(api, auth, [entry, _entry(copy)]).status_code < 500
    h = {**auth, "X-Invoice-Binding": binding["binding_id"]}
    original_row, = _items(_upload(api, h, files, original))
    assert original_row["status"] == "clear" and original_row["new_event_ids"] == []
    renamed = [("renamed.xml", _xml())]
    moved_manifest = _manifest(renamed, device_id=did, instance_id=entry["instance_id"])
    moved, = _items(_upload(api, h, renamed, moved_manifest))
    assert moved["source_id"] == original_row["source_id"] and not moved["new_event_ids"]

    # 申报历史的权限来自冻结清单，不能用普通收录或改 manifest 的方式扩充。
    assert 400 <= _upload(api, h, other_files, _manifest(other_files, device_id=did, baseline=True)).status_code < 500
    risk, = _items(_upload(api, h, other_files, copy))
    assert {"local_duplicate", "oa_paid"} <= set(_events([risk]))
    replay, = _items(_upload(api, h, other_files, copy))
    assert replay["source_id"] == risk["source_id"] and not replay["new_event_ids"]
    assert len(set(risk["new_event_ids"])) >= 2
    pending = _items(api.get(DEVICE + "/notifications", headers=h))
    assert all(set(item) == {"id"} for item in pending)
    assert {item["id"] for item in pending} == set(risk["new_event_ids"])
    other, _ = _credentials(api, actor("second_desk", "use.invoice_folder"))
    foreign = {**other, "X-Invoice-Binding": binding["binding_id"]}
    assert api.get(DEVICE + "/notifications", headers=foreign).status_code in (403, 404, 409)
    for _ in range(2):
        ack = api.post(DEVICE + "/notifications/ack", headers=h, json={"ids": risk["new_event_ids"]})
        assert ack.is_success, ack.text
    assert not _items(api.get(DEVICE + "/notifications", headers=h))
    # “桌面已提醒”不是“业务已核实”，工作台仍要看到两条风险。
    assert {r["id"] for r in _items(web[0].get(URL + "/risks"))} == set(risk["new_event_ids"])


def test_bounded_snapshot_and_root_replacement_do_not_regrant_baseline(api, actor, files_dir):
    web = actor("rebind_clerk", "use.invoice_folder")
    headers, did = _credentials(api, web)
    one = _entry(_manifest([("old.xml", _xml())], device_id=did))
    too_many = [{**one, "instance_id": str(uuid5(NAMESPACE_OID, f"test/{i}")),
                 "path_digest": _hash(f"test/{i}".encode())} for i in range(2001)]
    refused = _register(api, headers, too_many)
    assert 400 <= refused.status_code < 500
    first = _register(api, headers, [])
    assert first.is_success and first.json()["baseline_count"] == 0
    # 首次绑定即使目录为空，也用掉历史基线资格。
    assert 400 <= _register(api, headers, [one], root=b"other").status_code < 500
    second = _register(api, headers, [one], root=b"other", previous_binding_id=first.json()["binding_id"])
    assert second.is_success and second.json()["baseline_count"] == 0, second.text
    assert second.json()["binding_id"] != first.json()["binding_id"]
    fresh, _ = _credentials(api, web)
    new_session = _register(api, fresh, [one], root=b"new-pc")
    assert new_session.is_success and new_session.json()["baseline_count"] == 0


def _zip(members):
    stream = io.BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in members:
            archive.writestr(name, data)
    return stream.getvalue()


def test_bounded_zip_keeps_distinct_sources_partial_files_and_originals_private(actor, templates, db_sessionmaker, files_dir):
    web = actor("zip_clerk", "use.invoice_folder")
    shared = _xml()
    # 含 PK\x03\x04 头的 .docx/.xlsx 与 .txt 等办公文档应静默排除，不触发整包拒收或识别异常；损坏的发票仍报 pending。
    fake_docx = _zip([("word/document.xml", b"<w:document/>")])
    fake_xlsx = _zip([("xl/workbook.xml", b"<workbook/>")])
    entries = [
        ("a/invoice.xml", shared),
        ("b/invoice.xml", shared),
        ("broken.xml", b"<broken-not-invoice/>"),
        ("notes.docx", fake_docx),
        ("summary.xlsx", fake_xlsx),
        ("other.txt", b"fiction"),
    ]
    packet = [("case.zip", _zip(entries))]
    reply = _post(web, packet)
    rows = _items(reply)
    assert len(rows) == 3 and {r["file_index"] for r in rows} == {0}
    assert len({r["source_id"] for r in rows}) == 3
    assert "local_duplicate" in _events(rows) and any(r["status"] == "pending" for r in rows)
    assert reply.json()["files"][0]["parse_complete"] is False
    assert "invoice.xml" not in reply.text and "notes.docx" not in reply.text
    assert not any(r["new_event_ids"] for r in _items(_post(web, packet)))
    # 纯办公文档压缩包直接返回 clear 供桌面端确认，不产生识别异常入库。
    office_only = _post(web, [("office.zip", _zip([("说明.docx", fake_docx), ("明细.xlsx", fake_xlsx)]))])
    assert office_only.is_success, office_only.text
    office_rows = _items(office_only)
    assert len(office_rows) == 1 and office_rows[0]["status"] == "clear" and office_rows[0]["reason"] == "IGNORED_NON_INVOICE"
    for members in ([("outer.zip", _zip([("invoice.xml", shared)]))],
                    [(f"t{i}.txt", b"x") for i in range(101)]):
        invalid = _post(web, [("safe.xml", shared), ("unsupported.zip", _zip(members))])
        assert 400 <= invalid.status_code < 500
    with db_sessionmaker() as db:
        assert db.scalar(select(func.count()).select_from(InvoiceSource)) == 3
    assert not any(path.is_file() for path in files_dir.rglob("*"))


def test_folder_change_exempts_migrated_same_file_from_local_duplicate_only(api, actor, templates):
    web = actor("migrate_clerk", "use.invoice_folder")
    auth, did = _credentials(api, web)
    root_a, root_b = "fixture/dir-a", "fixture/dir-b"
    data = _xml()
    files_a = [("inv.xml", data)]
    m_a = _manifest(files_a, device_id=did, folder=root_a)
    first = _register(api, auth, [_entry(m_a)], root=root_a.encode())
    assert first.is_success, first.text
    h_a = {**auth, "X-Invoice-Binding": first.json()["binding_id"]}
    row_a, = _items(_upload(api, h_a, files_a, m_a))
    assert row_a["status"] == "clear" and not row_a["new_event_ids"]

    # 变更目录到 B 后，搬家过来的同内容原件不误报 local_duplicate。
    second = _register(api, auth, [], root=root_b.encode(), previous_binding_id=first.json()["binding_id"])
    assert second.is_success, second.text
    h_b = {**auth, "X-Invoice-Binding": second.json()["binding_id"]}
    m_b1 = _manifest([("moved.xml", data)], device_id=did, folder=root_b)
    row_b1, = _items(_upload(api, h_b, [("moved.xml", data)], m_b1))
    assert "local_duplicate" not in _events([row_b1])

    # 在当前目录 B 内再次复制同一张发票，仍正常触发 local_duplicate。
    m_b2 = _manifest([("dup-in-b.xml", data)], device_id=did, folder=root_b)
    row_b2, = _items(_upload(api, h_b, [("dup-in-b.xml", data)], m_b2))
    assert "local_duplicate" in _events([row_b2])
