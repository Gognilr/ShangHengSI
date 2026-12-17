"""标书初审工作台 P1；使用现有 PostgreSQL 隔离夹具，材料全部虚构。"""
import io
import json
import uuid

import pytest
from openpyxl import load_workbook

from app.db.models import BidBidder, BidProject, DocNode, TaskFile
from app.security import crypto
from sqlalchemy import select
from tests.review_support import env  # noqa: F401
from tests.test_bid_projects import create, grant, owner  # noqa: F401
from tests.test_bid_report import _front_text, _text, scenario

pytestmark = pytest.mark.usefixtures("env")


def test_review_record_encryption_legacy_and_owner(owner, db_sessionmaker, make_user, login):
    c, headers, _ = owner
    base, _ids = scenario(c, headers, db_sessionmaker)
    pid = uuid.UUID(base.rsplit("/", 1)[-1])
    before = c.get(base + "/check").json()["conclusion"]
    key = before["findings"][0]["id"]
    with db_sessionmaker() as db:
        project = db.get(BidProject, pid)
        legacy = crypto.encrypt_text(json.dumps({"dismissed": [key]}))
        project.conclusion_enc = legacy
        db.commit()
    loaded = c.get(base + "/check").json()["conclusion"]
    assert next(e for e in loaded["findings"] if e["id"] == key)["review_state"] == "dismissed"
    with db_sessionmaker() as db:
        assert db.get(BidProject, pid).conclusion_enc == legacy  # 只读历史记录，不回写

    stranger = make_user("other_review", role="admin")
    grant(db_sessionmaker, stranger)
    other, token = login(stranger.username)
    assert other.put(base + "/marks", headers={"X-CSRF-Token": token}, json={"key": key, "status": "confirmed"}).status_code == 404
    assert c.put(base + "/marks", headers=headers, json={"key": "manual:nonexistent", "status": "confirmed"}).status_code == 404
    assert c.put(base + "/marks", headers=headers, json={"key": key, "note": "甲" * 201}).status_code == 422
    assert c.put(create(c, headers) + "/marks", headers=headers, json={"key": key, "status": "confirmed"}).status_code == 409
    note = "虚构复核备注"
    for status in ("confirmed", "clarify", "dismissed", "pending"):
        response = c.put(base + "/marks", headers=headers, json={"key": key, "status": status, **({"note": note} if status == "confirmed" else {})})
        assert response.status_code == 200, response.text
        con = response.json()["conclusion"]
        row = next(e for e in con["findings"] if e["id"] == key)
        assert row["review_state"] == status and row["note"] == note and row["dismissed"] == (status == "dismissed")
        assert con["project_summary"]["review_progress"]["done"] == (status != "pending")
        with db_sessionmaker() as db:
            encrypted = db.get(BidProject, pid).conclusion_enc
            assert note.encode() not in encrypted
            state = json.loads(crypto.decrypt_text(encrypted))
            assert [s for s in ("confirmed", "clarify", "dismissed") if key in state[s]] == ([] if status == "pending" else [status])
    assert c.put(base + "/marks", headers=headers, json={"key": key, "note": None}).status_code == 200
    result = c.put(base + "/dismissed", headers=headers, json={"key": key, "dismissed": True}).json()["conclusion"]
    assert next(e for e in result["findings"] if e["id"] == key)["review_state"] == "dismissed"
    assert next(e for e in result["findings"] if e["id"] == key)["note"] is None
    action = next((r for r in result["project_summary"]["manual_actions"] if r["key"].startswith("manual:")), None)
    if action is not None:
        updated = c.put(base + "/marks", headers=headers, json={"key": action["key"], "status": "confirmed"})
        assert updated.status_code == 200
        records = updated.json()["conclusion"]["project_summary"]["manual_actions"]
        assert next(r for r in records if r["key"] == action["key"])["review_state"] == "confirmed"


def test_search_source_order_no_cache_no_log(owner, db_sessionmaker, make_user, login, caplog):
    c, headers, _ = owner
    base, ids = scenario(c, headers, db_sessionmaker)
    pid = uuid.UUID(base.rsplit("/", 1)[-1])
    original = "僅供法規測試ＡＢＣ"
    term = "仅供法规测试abc"
    with db_sessionmaker() as db:
        files = db.scalars(select(TaskFile).where(TaskFile.task_id == pid).order_by(TaskFile.seq)).all()
        f = next(row for row in files if not row.bidder_id)
        db.add_all([
            DocNode(task_id=pid, file_id=f.id, ord=42000, loc="FAKE-SEARCH", kind="paragraph", part="textbox",
                    text_enc=crypto.encrypt_text("、".join([original] * 7)), low_conf_spans=[[0, 1]]),
            DocNode(task_id=pid, file_id=f.id, ord=42001, loc="FAKE-HEADER", kind="paragraph", part="header",
                    text_enc=crypto.encrypt_text(original)),
        ])
        db.commit()
    assert c.get(base + "/search", params={"q": ""}).headers["Cache-Control"] == "no-store"
    with caplog.at_level("DEBUG"):
        r = c.get(base + "/search", params={"q": term})
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    groups = r.json()["groups"]
    assert [g["bidder_id"] for g in groups] == [None, *ids]
    tender = groups[0]
    assert tender["total"] == 7 and len(tender["matches"]) == 5
    assert all(p["loc"] == "FAKE-SEARCH" and p["low_ocr"] and not p["renderable"] for p in tender["matches"])
    hit = tender["matches"][0]
    assert hit["excerpt"][hit["match_start"]:hit["match_end"]] == original
    server_logs = "\n".join(e.getMessage() for e in caplog.records if e.name.startswith(("app.", "uvicorn", "sqlalchemy")))
    assert term not in server_logs and original not in server_logs
    outsider = make_user("other_bid_search")
    grant(db_sessionmaker, outsider)
    oc, _token = login(outsider.username)
    response = oc.get(base + "/search", params={"q": term})
    assert response.status_code == 404 and response.headers["Cache-Control"] == "no-store"
    assert term not in response.text and original not in response.text


def test_workdesk_exports_use_scope_and_safe_literal_cells(owner, db_sessionmaker):
    c, headers, _ = owner
    base, ids = scenario(c, headers, db_sessionmaker)
    with db_sessionmaker() as db:
        db.get(BidBidder, uuid.UUID(ids[0])).name_enc = crypto.encrypt_text("=1+1")
        db.commit()
    c0 = c.get(base + "/check").json()["conclusion"]
    item = next(f for f in c0["findings"] if f["bidder_ids"] and f["kind"] != "clue")
    note = "虚构经办备注"
    default = c.get(base + "/report", params={"scope": "clarify_docx"})
    assert default.status_code == 200 and "系统预选草稿，请核对删减" in _text(default.content)
    assert c.put(base + "/marks", headers=headers, json={"key": item["id"], "status": "clarify", "note": note}).status_code == 200
    r = c.get(base + "/report", params={"scope": "clarify_docx"})
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    text = _text(r.content)
    assert all(s in text for s in ("拟澄清事项草稿", "招标依据", "投标文件位置", "拟澄清问题", note, "仅供人工复核"))
    assert "系统预选草稿" not in text
    for scope in ("full", "clues"):
        old = c.get(base + "/report", params={"scope": scope})
        assert old.status_code == 200
        front = _front_text(old.content)
        headings = ("本次摘要", "检查范围", "待核实事项", "人工核对")
        assert [front.index(h) for h in headings] == sorted(front.index(h) for h in headings)
        if scope == "full":
            assert note in _text(old.content)
            assert all(t not in _text(old.content) for t in ("要求响应矩阵", "报价分析", "签字栏", "评标委员会", "确凿", "需核实", "超最高限价", "投标有效期 60 天"))
    xlsx = c.get(base + "/report", params={"scope": "pricing_xlsx"})
    assert xlsx.status_code == 200 and "spreadsheetml.sheet" in xlsx.headers["Content-Type"]
    assert xlsx.headers["Cache-Control"] == "no-store"
    wb = load_workbook(io.BytesIO(xlsx.content))
    assert wb.sheetnames == ["报价与关键项汇总", "分项报价对齐表"]
    ws = wb.worksheets[0]
    assert ws["A2"].value == "=1+1" and ws["A2"].data_type == "s"
    assert [ws.cell(i, 1).value for i in range(3, 5)] == [b["name"] for b in c0["bidders"][1:]]

