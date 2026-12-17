"""V34-B-01：少量代表性流程；全部虚构，任何模型调用均应失败。"""
import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.bid import service
from app.db.models import BidBidder, BidProject, DocNode, Job, Role, Task, TaskFile, UserRole
from app.parsing import pdf
from app.parsing.model import ParseError, ParsedFile, ParsedNode
from app.security import crypto
from app.tasks.pipeline import handle_parse
from tests.fixtures.bid.samples import PASSWORD, document, pdf as sample_pdf
from tests.review_support import env  # noqa: F401

pytestmark = pytest.mark.usefixtures("env")
ROOT = "/api/v1/bid"
BODY = {"title": "虚构设备采购项目", "opening_date": "2026-11-16", "policy": "local_only"}


def grant(sm, user):
    with sm() as db:
        role = Role(name="虚构标书权限" + user.username, permissions=["use.bid"])
        db.add(role)
        db.flush()
        db.add(UserRole(user_id=user.id, role_id=role.id))
        db.commit()


@pytest.fixture
def owner(make_user, login, db_sessionmaker):
    user = make_user("bid_owner")
    grant(db_sessionmaker, user)
    c, csrf = login(user.username)
    return c, {"X-CSRF-Token": csrf}, user


def create(c, h):
    response = c.post(ROOT, headers=h, json=BODY)
    assert response.status_code == 201, response.text
    return ROOT + "/" + response.json()["id"]


def drain(sm, base):
    tid = base.rsplit("/", 1)[-1]
    with sm() as db:
        for job in db.scalars(select(Job).where(Job.type == "parse", Job.payload["task_id"].astext == tid,
                                              Job.status == "queued").order_by(Job.id)).all():
            job.status = "running"
            db.commit()
            handle_parse(db, job.payload)
            job.status = "done"
            db.commit()


def test_permissions_owner_and_cross_project_files(owner, make_user, login, db_sessionmaker):
    ordinary = make_user("ordinary")
    c0, token = login(ordinary.username)
    assert c0.get(ROOT).status_code == 403
    assert c0.post(ROOT, headers={"X-CSRF-Token": token}, json=BODY).status_code == 403
    c, h, _ = owner
    base = create(c, h)
    other = make_user("other_admin", role="admin")
    grant(db_sessionmaker, other)
    cb, tb = login(other.username)
    for method, path, body in [("GET", base, None), ("DELETE", base, None),
                               ("POST", base + "/bidders", {"name": "虚构乙"}),
                               ("GET", base + "/files/invalid/password", None), ("GET", base + "/sent", None)]:
        assert cb.request(method, path, headers={"X-CSRF-Token": tb}, json=body).status_code == 404
    task_path = "/api/v1/tasks/" + base.rsplit("/", 1)[-1]
    assert c.get(task_path + "/parties").status_code == 404
    assert c.post(task_path + "/redaction/manual", headers=h, json={}).status_code == 404
    assert c.get(ROOT).json()["total"] == 1 and cb.get(ROOT).json()["total"] == 0
    b1 = c.post(base + "/bidders", headers=h, json={"name": "虚构甲"}).json()["bidders"][0]["id"]
    # 唱标价在初审前即可录入；他人项目 404
    price = c.put(f"{base}/bidders/{b1}/opening-price", headers=h, json={"amount": "1,234.5"}).json()["bidders"][0]["opening_price"]
    assert price == {"amount": "1234.50", "upper": None, "note": None, "text": "1,234.50"}
    assert cb.put(f"{base}/bidders/{b1}/opening-price", headers={"X-CSRF-Token": tb}, json={"amount": "1"}).status_code == 404
    second = create(c, h)
    assert c.post(second + "/files", headers=h, data={"bidder_id": b1}, files={"files": ("虚构.docx", document())}).status_code == 404


def test_tender_evidence_opens_its_cited_pdf_page(owner, db_sessionmaker):
    import io
    from PIL import Image
    from tests.fixtures.bid.samples import tender_date_pdf
    from tests.test_bid_checks import _jobs

    c, h, _ = owner
    base = create(c, h)
    tender = c.post(base + "/files", headers=h, files={"files": ("虚构招标依据.pdf", tender_date_pdf())})
    assert tender.status_code == 200
    fid = tender.json()["files"][0]["id"]
    bid = c.post(base + "/files", headers=h, data={"groups": json.dumps(["虚构甲"])},
                 files={"files": ("虚构投标材料.pdf", sample_pdf(encrypted=False))})
    assert bid.status_code == 200
    bid_fid = next(f["id"] for f in bid.json()["files"] if f["bidder_id"])
    drain(db_sessionmaker, base)
    assert c.post(base + "/confirm", headers=h).json()["stage"] == "ready"
    assert c.post(base + "/check", headers=h).json()["stage"] == "checking"
    _jobs(db_sessionmaker, base, "check")
    issue, = [i for i in c.get(base + "/check").json()["items"] if i["type"] == "opening_date_conflict"]
    ref, = issue["rows"][1]["places"]["tender"]
    assert (ref["file_id"], ref["page"]) == (fid, 2) and ref["loc"]
    url = base + f"/files/{fid}/page/"
    hit = c.get(url + "2", params={"loc": ref["loc"], "width": 450})
    plain = c.get(url + "2", params={"width": 450})
    assert hit.status_code == plain.status_code == 200
    assert hit.headers["content-type"] == "image/jpeg" and hit.headers["cache-control"] == "no-store"
    with Image.open(io.BytesIO(hit.content)) as image:
        assert image.format == "JPEG" and image.size == (450, 600)
    assert hit.content != plain.content  # 本页文字的真实命中框，而非无高亮的预览或通用缩略图。
    with db_sessionmaker() as db:
        loc = db.scalar(select(DocNode.loc).where(DocNode.file_id == uuid.UUID(bid_fid), DocNode.page == 1).limit(1))
    assert loc and c.get(base + f"/files/{bid_fid}/page/1", params={"loc": loc}).status_code == 200
    assert c.get(url + "1", params={"loc": loc}).status_code == 404
    assert c.get(url + "1", params={"loc": ref["loc"]}).status_code == 404
    assert c.get(url + "3").status_code == 404


def test_tender_image_preview_keeps_project_scope_and_original_limits(owner, db_sessionmaker, make_user, login):
    import io
    from PIL import Image
    from app.db.base import utcnow
    from tests.fixtures.bid.samples import _png

    c, h, _ = owner
    base = create(c, h)
    uploads = [("files", ("虚构附件.png", _png(42))), ("files", ("虚构说明.docx", document()))]
    uploaded = c.post(base + "/files", headers=h, files=uploads)
    assert uploaded.status_code == 200
    image_id, doc_id = [f["id"] for f in uploaded.json()["files"]]
    path = f"/files/{image_id}/page/"
    response = c.get(base + path + "1")
    assert response.status_code == 200
    with Image.open(io.BytesIO(response.content)) as image:
        assert image.format == "JPEG" and image.size == (96, 96)
    assert c.get(base + path + "2").status_code == 404
    assert c.get(base + f"/files/{doc_id}/page/1").json()["code"] == "NOT_RENDERABLE"
    assert c.get(create(c, h) + path + "1").status_code == 404
    other = make_user("other_bid_reader")
    reader, _ = login(other.username)
    assert reader.get(base + path + "1").status_code == 403
    grant(db_sessionmaker, other)
    assert reader.get(base + path + "1").status_code == 404
    with db_sessionmaker() as db:
        db.get(TaskFile, uuid.UUID(image_id)).original_deleted_at = utcnow()
        db.commit()
    expired = c.get(base + path + "1")
    assert expired.status_code == 422 and expired.json()["code"] == "NOT_RENDERABLE"


def test_actual_sent_content(owner, db_sessionmaker):
    from app.bid import extract, model
    from app.db.models import LlmCall
    c, h, user = owner
    base = create(c, h)
    tid = uuid.UUID(base.rsplit('/', 1)[-1])
    body = '投标人代号：[投标人A]（第 2 / 3 批）\n[[ORG_1]] 提供备件'
    with db_sessionmaker() as db:
        for system, content, status in [(extract.SYSTEM, '[[NAME_1]] 必须供货', 'sent'), (model.SYSTEM, body, 'sent'),
                                         (None, None, 'sent'), (None, None, 'blocked')]:
            db.add(LlmCall(task_id=tid, user_id=user.id, purpose='bid', model_name='虚构模型', status=status,
                           request_text=json.dumps({'messages': [{'role':'system','content':system}, {'role':'user','content':content}]})
                           if system else None))
        db.commit()
    r = c.get(base + '/sent')
    assert r.status_code == 200 and r.headers['cache-control'] == 'no-store'
    rows = r.json()
    assert len(rows) == 4 and rows[0]['purpose'] == '要求补充 第 1 次'
    assert rows[1]['purpose'] == '模型核对 [投标人A] 第 2 / 3 批' and rows[1]['text'].endswith(body)
    assert rows[1]['chars'] == len(rows[1]['text']) and rows[2]['text'] is None and rows[3]['status'] == 'blocked'


def test_group_upload_parse_encryption_and_deletion(owner, db_sessionmaker, caplog):
    c, h, _ = owner
    base = create(c, h)
    names = ["虚构甲投标人", "虚构乙投标人"]
    response = c.post(base + "/files", headers=h, data={"groups": json.dumps(names)},
                      files=[("files", ("虚构甲.docx", document())), ("files", ("虚构乙.docx", document()))])
    assert response.status_code == 200, response.text
    assert [b["code"] for b in response.json()["bidders"]] == ["A", "B"]
    drain(db_sessionmaker, base)
    data = c.get(base).json()
    assert all(f["state"] == "done" for f in data["files"])
    with db_sessionmaker() as db:
        tid = uuid.UUID(data["id"])
        for bidder in db.scalars(select(BidBidder).where(BidBidder.task_id == tid)):
            assert all(n.encode() not in bidder.name_enc for n in names)
            assert crypto.decrypt_text(bidder.name_enc) in names
        assert db.scalar(select(func.count()).select_from(DocNode).where(DocNode.task_id == tid)) == 2
        before = set(db.scalars(select(DocNode.id).where(DocNode.task_id == tid)))
    # 逐卡再加文件：只解析新文件，已解析的节点保留
    bidder = data["bidders"][0]["id"]
    assert c.post(base + "/files", headers=h, data={"bidder_id": bidder}, files={"files": ("虚构甲补充.docx", document())}).status_code == 200
    drain(db_sessionmaker, base)
    with db_sessionmaker() as db:
        after = set(db.scalars(select(DocNode.id).where(DocNode.task_id == tid)))
        assert before < after and len(after) == 3
        from app.tasks import storage
        keys = [f.storage_key for f in db.scalars(select(TaskFile).where(TaskFile.task_id == tid))]
    # 同一用户其他项目的 file id 也不能借用。
    second = create(c, h)
    assert c.get(second + f"/files/{data['files'][0]['id']}/password").status_code == 404
    assert c.delete(base, headers=h).status_code == 204
    with db_sessionmaker() as db:
        assert db.get(BidProject, tid) is None
        assert db.scalar(select(func.count()).select_from(BidBidder).where(BidBidder.task_id == tid)) == 0
        assert db.scalar(select(func.count()).select_from(DocNode).where(DocNode.task_id == tid)) == 0
    assert all(not storage._path(key).exists() for key in keys)
    assert all(n not in caplog.text for n in names)


def test_pdf_password_wrong_correct_and_reparse(owner, db_sessionmaker, caplog):
    c, h, _ = owner
    base = create(c, h)
    response = c.post(base + "/files", headers=h, files={"files": ("虚构加密.pdf", sample_pdf())})
    fid = response.json()["files"][0]["id"]
    drain(db_sessionmaker, base)
    assert c.get(base).json()["files"][0]["needs_password"]
    path = base + f"/files/{fid}/password"
    bad = c.put(path, headers=h, json={"password": "fictional-wrong"})
    assert bad.status_code == 422 and bad.json()["code"] == "PDF_PASSWORD_INCORRECT"
    good = c.put(path, headers=h, json={"password": PASSWORD})
    assert good.status_code == 200, good.text
    assert PASSWORD not in good.text
    drain(db_sessionmaker, base)
    assert c.get(base).json()["files"][0]["state"] == "done"
    revealed = c.get(path)
    assert revealed.json()["password"] == PASSWORD and revealed.headers["Cache-Control"] == "no-store"
    with db_sessionmaker() as db:
        row = db.get(TaskFile, uuid.UUID(fid))
        assert PASSWORD.encode() not in row.password_enc
        assert crypto.decrypt_text(row.password_enc) == PASSWORD
    assert c.post(base + "/parse", headers=h).status_code == 200
    drain(db_sessionmaker, base)
    assert c.get(base).json()["files"][0]["state"] == "done"
    assert PASSWORD not in caplog.text and "虚构加密" not in caplog.text


def test_bid_limits_and_retention(owner, db_sessionmaker):
    c, h, _ = owner
    base = create(c, h)
    tender = [("files", (f"虚构招标{i}.docx", document())) for i in range(10)]
    assert c.post(base + "/files", headers=h, files=tender).status_code == 200
    drain(db_sessionmaker, base)
    assert c.post(base + "/files", headers=h, files={"files": ("超出.docx", document())}).status_code == 422
    bid = [("files", (f"虚构投标{i}.docx", document())) for i in range(20)]
    response = c.post(base + "/files", headers=h, data={"groups": json.dumps(["虚构甲"] * 20)}, files=bid)
    assert response.status_code == 200, response.text
    drain(db_sessionmaker, base)
    bidder = response.json()["bidders"][0]["id"]
    assert c.post(base + "/files", headers=h, data={"bidder_id": bidder}, files={"files": ("超出.docx", document())}).status_code == 422
    data = sample_pdf(encrypted=False, pages=201)
    with pytest.raises(ParseError, match="200"):
        pdf.inspect_pdf(data)
    assert pdf.inspect_pdf(data, max_pages=600).page_count == 201
    from app.admin.settings_store import set_setting
    from app.backup.retention import run_retention
    from app.db.base import utcnow
    with db_sessionmaker() as db:
        task = db.get(Task, uuid.UUID(base.rsplit("/", 1)[-1]))
        task.last_activity_at = utcnow() - timedelta(days=40)
        set_setting(db, "retention.unfinished_days", 30, None)
        db.commit()
        assert run_retention(db)["unfinished"] == 1


def test_project_ocr_budget_before_second_file(owner, db_sessionmaker, monkeypatch):
    c, h, _ = owner
    base = create(c, h)
    data = sample_pdf(encrypted=False)
    response = c.post(base + "/files", headers=h, files=[("files", ("虚构一.pdf", data)), ("files", ("虚构二.pdf", data))])
    assert response.status_code == 200
    monkeypatch.setattr(pdf, "inspect_pdf", lambda *a, **k: pdf.PdfInfo(600, list(range(1, 601))))
    called = []
    def parsed(data, seq, **kwargs):
        called.append(seq)
        return ParsedFile([ParsedNode(f"F{seq}-PG1-B1", 1, "ocr_block", "body", "虚构扫描文本")], 600, False, [], 600)
    monkeypatch.setattr(pdf, "parse_pdf", parsed)
    drain(db_sessionmaker, base)
    files = c.get(base).json()["files"]
    assert called == [1] and files[0]["state"] == "done" and "1000" in files[1]["error"]


def test_deleting_requirement_and_bidder_removes_linked_findings(owner, db_sessionmaker):
    from app.db.models import BidItem

    c, h, _ = owner
    base = create(c, h)
    tid = uuid.UUID(base.rsplit("/", 1)[-1])
    a = c.post(base + "/bidders", headers=h, json={"name": "虚构甲公司"}).json()["bidders"][0]["id"]
    b = c.post(base + "/bidders", headers=h, json={"name": "虚构乙公司"}).json()["bidders"][1]["id"]
    requirements = c.post(base + "/requirements", headers=h, json={"group": "signing", "text": "虚构签章要求"}).json()
    rid = requirements["items"][0]["id"]
    item = dict(task_id=tid, kind="issue", level="general", type="fixture", source="local",
                evidence_enc=crypto.encrypt_text("{}"))
    with db_sessionmaker() as db:
        db.add_all([BidItem(**item, bidder_ids=[a], requirement_id=uuid.UUID(rid)),
                    BidItem(**item, bidder_ids=[a, b]), BidItem(**item, bidder_ids=[b])])
        db.commit()
    assert c.delete(f"{base}/requirements/{rid}", headers=h).status_code == 200
    assert c.delete(f"{base}/bidders/{a}", headers=h).status_code == 200
    with db_sessionmaker() as db:
        assert list(db.scalars(select(BidItem.bidder_ids).where(BidItem.task_id == tid))) == [[b]]


def test_workdesk_clause_originals_use_each_actual_source_node(owner, db_sessionmaker):
    """两侧原件都按命中节点定位；清单摘要、过期页码不作为原文。"""
    from app.db.models import BidCell, BidRequirement
    from tests.fixtures.bid.samples import tender_date_pdf

    c, h, _ = owner
    base = create(c, h)
    t = c.post(base + "/files", headers=h, files={"files": ("虚构招标.pdf", tender_date_pdf())})
    assert t.status_code == 200
    fid = uuid.UUID(t.json()["files"][0]["id"])
    b = c.post(base + "/files", headers=h, data={"groups": json.dumps(["虚构甲"])},
               files={"files": ("虚构响应.pdf", sample_pdf(encrypted=False))})
    assert b.status_code == 200
    bf = next(row for row in b.json()["files"] if row["bidder_id"])
    bidder, bid_file = uuid.UUID(bf["bidder_id"]), uuid.UUID(bf["id"])
    drain(db_sessionmaker, base)
    with db_sessionmaker() as db:
        def located(f):
            return db.scalars(select(DocNode).where(DocNode.file_id == f, DocNode.part == "body",
                              DocNode.page.is_not(None), DocNode.text_enc.is_not(None)).order_by(DocNode.ord)).first()
        a, b = located(fid), located(bid_file)
        assert a is not None and b is not None
        task = uuid.UUID(base.rsplit("/", 1)[-1])
        req = BidRequirement(task_id=task, group="veto", method="local", source="manual", seq=91,
                             text_enc=crypto.encrypt_text("虚构清单摘要不是原文"),
                             locs=[{"file_id": str(fid), "loc": a.loc}])
        db.add(req)
        db.flush()
        db.add(BidCell(task_id=task, requirement_id=req.id, bidder_id=bidder, verdict="no", source="local",
                       locs=[{"file_id": str(bid_file), "loc": b.loc, "page": 99}]))
        expected = [(str(n.file_id), n.page, n.loc, crypto.decrypt_text(n.text_enc)) for n in (a, b)]
        rid = str(req.id)
        db.commit()
    response = c.get(base + "/cell", params={"requirement_id": rid, "bidder_id": str(bidder)})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    d = response.json()
    left, = d["requirement"]["sources"]
    right, = d["places"]
    assert [(s["file_id"], s["page"], s["loc"], s["text"]) for s in (left, right)] == expected
    assert left["text"] != d["requirement"]["text"] and right["page"] != 99
