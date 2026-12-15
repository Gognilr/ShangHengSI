"""发票夹本地加密原件预览、OA 回源预览及风险证据排序与预览权限测试。"""
import io
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from PIL import Image
from sqlalchemy import select

from app.db.base import utcnow
from app.db.models import InvoiceOAAttachment, InvoiceRiskEvent, InvoiceSource
from app.invoice_folder import preview as folder_preview
from app.security.crypto import encrypt_text
from app.tasks import storage
from tests.test_invoice_folder import (
    NUMBER, URL, _attach, _items, _order, _post, _two_invoices_pdf, actor, templates,  # noqa: F401
)
from tests.test_tasks_api import files_dir  # noqa: F401


def _png_bytes(color=(180, 210, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 80), color=color).save(buf, format="PNG")
    return buf.getvalue()


def test_local_source_encrypted_preview_and_delete_cleanup(actor, files_dir, db_sessionmaker):
    clerk = actor("preview_owner", "use.invoice_folder")
    other = actor("preview_other", "use.invoice_folder")
    png = _png_bytes()

    # 模糊/非发票图片：识别异常，但仍加密留存原件并支持本人预览
    row, = _items(_post(clerk, [("blurry.png", png)]))
    source_id = row["source_id"]
    assert row["recognized"] is False

    with db_sessionmaker() as db:
        src = db.get(InvoiceSource, UUID(source_id))
        assert src is not None and src.storage_key and src.file_ext == "png"
        enc_path = storage._path(src.storage_key)
        assert enc_path.is_file()
        assert enc_path.read_bytes() != png  # 磁盘上必须是密文

    detail = clerk[0].get(f"{URL}/ledger/{source_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["preview_available"] is True and body["preview_source"] == "local"

    info = clerk[0].get(f"{URL}/ledger/{source_id}/preview-info")
    assert info.status_code == 200
    assert info.json() == {"source": "local", "kind": "image", "file_name": None, "page_count": 1, "members": []}

    page = clerk[0].get(f"{URL}/ledger/{source_id}/preview-page?page=1")
    assert page.status_code == 200
    assert page.headers["content-type"] == "image/jpeg"
    assert page.content.startswith(b"\xff\xd8")

    # 非本人一律返回 404
    assert other[0].get(f"{URL}/ledger/{source_id}/preview-info").status_code == 404
    assert other[0].get(f"{URL}/ledger/{source_id}/preview-page?page=1").status_code == 404

    # 删除记录后加密原件同步清理
    deleted = clerk[0].delete(f"{URL}/ledger/{source_id}", headers={"X-CSRF-Token": clerk[1]})
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True
    assert not Path(enc_path).exists()

    # 普通已识别且无风险的 PDF 不落盘占用磁盘空间
    clean_rows = _items(_post(clerk, [("clean.pdf", _two_invoices_pdf())]))
    assert len(clean_rows) == 2 and all(r["recognized"] and not r["events"] for r in clean_rows)
    assert not any(p.is_file() for p in files_dir.rglob("*"))
    clean_detail = clerk[0].get(f"{URL}/ledger/{clean_rows[0]['source_id']}").json()
    assert clean_detail["preview_available"] is False and clean_detail["preview_source"] is None


def test_risk_event_chronological_orders_local_sources_and_preview(actor, templates, files_dir, db_sessionmaker):
    clerk = actor("risk_owner", "use.invoice_folder")
    auditor = actor("risk_audit", "content.invoice_audit")
    stranger = actor("risk_stranger", "use.invoice_folder")
    pdf = _two_invoices_pdf()

    # 先创建较晚的 OA 报销单，再创建较早的 OA 报销单，检验返回按时间正序排列
    now = utcnow()
    with db_sessionmaker.begin() as db:
        later = _order(db, templates[0], "TC202607018", now - timedelta(days=2), True)
        earlier = _order(db, templates[1], "TC202603030", now - timedelta(days=30), True)
        att_later = _attach(db, later, "later-att", number="26999000000000000001")
        att_earlier = _attach(db, earlier, "earlier-att", number="26999000000000000001")
        for att in (att_later, att_earlier):
            db.get(InvoiceOAAttachment, att.id).file_name_enc = encrypt_text("invoice.pdf")

    # 本人日常收录包含同票号的 PDF，触发 oa_paid 与 cross_order
    rows = _items(_post(clerk, [("multi.pdf", pdf)]))
    matched = [r for r in rows if r["recognized"] and r["events"]]
    assert matched
    oa_paid_id = next(e["id"] for r in matched for e in r["events"] if e["risk_type"] == "oa_paid")
    cross_id = next(e["id"] for r in matched for e in r["events"] if e["risk_type"] == "cross_order")

    # 审计查看 cross_order：两张报销单按时间先后排序，带 declared_date 和 preview_available
    cross_res = auditor[0].get(f"{URL}/risks/{cross_id}")
    assert cross_res.status_code == 200
    cross = cross_res.json()
    assert [o["order_number"] for o in cross["orders"]] == ["虚构报销申请-TC202603030", "虚构报销申请-TC202607018"]
    assert all(o["declared_date"] and o["order_id"] and o["preview_available"] for o in cross["orders"])

    # 审计查看 oa_paid：带 local_sources（含收录人与本地原件预览标记）
    paid_res = auditor[0].get(f"{URL}/risks/{oa_paid_id}")
    assert paid_res.status_code == 200
    paid = paid_res.json()
    assert len(paid["local_sources"]) == 1
    local_src = paid["local_sources"][0]
    assert local_src["preview_available"] is True
    assert local_src["owner_name"]

    # 审计与本人均可预览该风险事件关联的本地原件，无关用户 404
    for client in (auditor[0], clerk[0]):
        pinfo = client.get(f"{URL}/risks/{oa_paid_id}/preview-info",
                           params={"target": "local", "target_id": local_src["source_id"]})
        assert pinfo.status_code == 200 and pinfo.json()["kind"] == "pdf"
        ppage = client.get(f"{URL}/risks/{oa_paid_id}/preview-page",
                           params={"target": "local", "target_id": local_src["source_id"], "page": 1})
        assert ppage.status_code == 200 and ppage.content.startswith(b"\xff\xd8")

    assert stranger[0].get(
        f"{URL}/risks/{oa_paid_id}/preview-info",
        params={"target": "local", "target_id": local_src["source_id"]},
    ).status_code == 404

    # 历史旧记录（无 storage_key）但已关联 OA 附件时，详情标记回源 OA 预览
    with db_sessionmaker.begin() as db:
        src = db.get(InvoiceSource, UUID(local_src["source_id"]))
        src.storage_key = None
        src.file_ext = None
    fallback = clerk[0].get(f"{URL}/ledger/{local_src['source_id']}").json()
    assert fallback["preview_available"] is True and fallback["preview_source"] == "oa"
    assert folder_preview.find_oa_attachment_id is not None
