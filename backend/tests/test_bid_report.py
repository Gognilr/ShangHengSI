"""V34-B-07：整套虚构场景按 golden 标注核对线索与等级；Word 问题清单的内容与语气（V35-E-01）；历史与搜索整合。样本全部虚构。"""
import io
import json
import uuid
from pathlib import Path

import pytest
import yaml
from docx import Document

from app.db.models import LlmCall
from tests.fixtures.bid.samples import BIDDERS, PASSWORD, scenario_uploads, tender_with_logo
from tests.review_support import env, llm  # noqa: F401
from tests.test_bid_checks import _jobs
from tests.test_bid_projects import BODY, ROOT, drain, owner  # noqa: F401

pytestmark = pytest.mark.usefixtures("env")
GOLDEN = yaml.safe_load((Path(__file__).parent / "fixtures/bid/scenario_golden.yaml").read_text(encoding="utf-8"))


def scenario(c, h, sm):
    """招标文件 + 三家投标文件（含同标识 PDF 与带密码 PDF），完成本地检查；返回 (项目地址, 三家 id)。"""
    base = ROOT + "/" + c.post(ROOT, headers=h, json=BODY).json()["id"]
    c.post(base + "/files", headers=h, files={"files": ("虚构招标文件.docx", tender_with_logo())})
    drain(sm, base)
    uploads = scenario_uploads()
    r = c.post(base + "/files", headers=h, files=[("files", (name, data)) for _i, name, data in uploads],
               data={"groups": json.dumps([BIDDERS[i] for i, _n, _d in uploads], ensure_ascii=False)})
    assert r.status_code == 200, r.text
    drain(sm, base)
    locked = next(f for f in c.get(base).json()["files"] if f["needs_password"])
    assert c.put(f"{base}/files/{locked['id']}/password", headers=h, json={"password": PASSWORD}).status_code == 200
    drain(sm, base)
    assert c.post(base + "/confirm", headers=h).json()["stage"] == "ready"
    assert c.post(base + "/check", headers=h).json()["stage"] == "checking"
    _jobs(sm, base, "check")
    project = c.get(base).json()
    assert project["stage"] == "checked"
    ids = {b["name"]: b["id"] for b in project["bidders"]}
    return base, [ids[n] for n in BIDDERS]


def _keys(items, ids):
    index = {v: k for k, v in enumerate(ids)}
    return [(i["kind"], i["type"], i["level"], sorted(index[b] for b in i["bidder_ids"])) for i in items]


def _text(content: bytes) -> str:
    doc = Document(io.BytesIO(content))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts += [cell.text for cell in row.cells]
    return "\n".join(parts)


def _front_text(content: bytes) -> str:
    paragraphs = []
    for p in Document(io.BytesIO(content)).paragraphs:
        if p._p.xpath('.//w:br[@w:type="page"]'):
            return "\n".join(paragraphs)
        paragraphs.append(p.text)
    raise AssertionError("缺少首页分页")


def test_scenario_matches_golden(owner, db_sessionmaker):
    """预埋线索全部报出且等级正确，招标文件里就有的内容不报（基线剔除）。"""
    c, h, _ = owner
    base, ids = scenario(c, h, db_sessionmaker)
    found = _keys([i for i in c.get(base + "/check").json()["items"]], ids)
    want = [(g["kind"], g["type"], g["level"], g["bidders"]) for g in GOLDEN["scenario"]]
    assert sorted(found) == sorted(want)
    for g in GOLDEN["absent"]:
        assert not any(k == g["kind"] and t == g["type"] and b == g["bidders"] for k, t, _lv, b in found), g


def test_scanned_result_remains_preliminary_until_recheck_commits(owner, db_sessionmaker, monkeypatch):
    from app.bid import checks
    from app.parsing import ocr
    from tests.fixtures.bid.samples import scan_bid
    from tests.test_bid_checks import _checked

    c, h, _ = owner
    base, _, _ = _checked(c, h, db_sessionmaker, [("虚构扫描件.pdf", scan_bid("FICTIVE"))], legacy_started=True)
    before = c.get(base + "/check").json()
    assert before["ocr_result"]["state"] == "scanning"
    lines = [ocr.OcrLine(text, [100, y, 900, y + 60], .95) for y, text in (
        (100, "投标总价：人民币10000元"), (250, "投标总价：人民币20000元"),
    )]
    monkeypatch.setattr(ocr, "recognize", lambda _image: lines)
    originals = checks._run_once
    observed = []

    def interrupt(db, task, *, progressive=True):
        project = c.get(base).json()
        interim = c.get(base + "/check").json()
        assert project["check"]["ocr"]["done"] == project["check"]["ocr"]["total"] == 1
        assert interim["ocr_result"]["state"] == "updating"
        assert interim["ocr_result"]["included"] == {"done": 0, "total": 1}
        assert interim["conclusion"]["severe"] == before["conclusion"]["severe"]
        interim_word = c.get(base + "/report")
        assert interim_word.status_code == 200 and interim["ocr_result"]["note"] in _text(interim_word.content)
        observed.append(interim["ocr_result"]["included"])
        raise RuntimeError("虚构补算失败")

    monkeypatch.setattr(checks, "_run_once", interrupt)
    _jobs(db_sessionmaker, base, "ocr")
    assert observed == [{"done": 0, "total": 1}]
    failed = c.get(base + "/check").json()
    assert failed["ocr_result"]["state"] == "failed"
    assert failed["ocr_result"]["version"] == before["ocr_result"]["version"]
    front = _front_text(c.get(base + "/report").content)
    assert "扫描补算失败 · 保留上一版" in front and failed["ocr_result"]["note"] in front
    assert "纳入本次检查的扫描页 0 / 1" in front
    assert "虚构扫描件.pdf 第 2 页" in front

    monkeypatch.setattr(checks, "_run_once", originals)
    assert c.post(base + "/check/refresh", headers=h).status_code == 200
    _jobs(db_sessionmaker, base, "ocr")
    final = c.get(base + "/check").json()
    assert final["ocr_result"]["state"] == "final" and final["ocr_result"]["included"] == {"done": 1, "total": 1}
    assert final["ocr_result"]["version"] != before["ocr_result"]["version"]
    issue = next(it for it in final["items"] if it["type"] == "multi_total")
    assert any(p["page"] == 2 for row in issue["rows"] for places in row["places"].values() for p in places)
    doc = _text(c.get(base + "/report").content)
    assert final["conclusion"]["severe"][0]["title"] in doc and "虚构扫描件.pdf 第 2 页" in doc
    assert failed["ocr_result"]["note"] not in doc


def test_quote_shapes_through_check_and_word(owner, db_sessionmaker):
    from tests.test_bid_checks import _checked

    def document(*paragraphs, table=()):
        doc = Document()
        for text in paragraphs:
            doc.add_paragraph(text)
        if table:
            for row, texts in zip(doc.add_table(rows=len(table), cols=len(table[0])).rows, table):
                for cell, text in zip(row.cells, texts):
                    cell.text = text
        stream = io.BytesIO()
        doc.save(stream)
        return stream.getvalue()

    c, h, _ = owner
    base, _, ids = _checked(c, h, db_sessionmaker, [
        ("虚构折让甲.docx", document("投标报价：下浮 6.125%")),
        ("虚构折让乙.docx", document("开标一览表", table=(("投标下浮率（%）",), ("8",)))),
        ("虚构折让丙.docx", document("投标下浮率：9.875%")),
    ], tender_bytes=document("★ 本项目采用下浮率报价，最低下浮率 8%。"))
    result = c.get(base + "/check", headers=h).json()
    pricing = result["pricing"]
    assert pricing["quote_mode"] == "discount" and pricing["rate_limit"] is None  # 限价类比对已撤下（V35-E-01）
    assert [pricing["bidders"][bid]["total"] for bid in ids] == ["6.125%", "8%", "9.875%"]
    assert pricing["compare"]["mean"] == "8%" and pricing["total_patterns"][0]["step"] == "1.875 个百分点"
    assert not any(i["type"] == "ceiling" for i in result["items"])
    report = c.get(base + "/report", headers=h)
    assert report.status_code == 200
    text = _text(report.content)
    assert all(t in text for t in ("投标下浮率", "1.875 个百分点"))

    base, _, ids = _checked(c, h, db_sessionmaker, [
        ("虚构税价.docx", document("开标一览表", table=(
            ("不含税总价（元）", "税率", "含税总价（元）"), ("300", "13%", "339"),
        ))),
        ("虚构组成.docx", document("投标总价：人民币 330 元", table=(
            ("名称", "数量", "主机单价", "辅机单价", "总价"),
            ("试验设备", "2", "150", "15", "330"), ("合计", "", "", "", "330"),
        ))),
        ("虚构税价错误.docx", document("投标报价：含税总价 340 元，不含税总价 300 元，税率 13%。")),
    ], tender_bytes=document("★ 投标总价应含税。"))
    result = c.get(base + "/check", headers=h).json()
    pricing = result["pricing"]
    assert pricing is not None, result["error"]
    assert pricing["bidders"][ids[0]]["total"] == "339.00"
    assert pricing["bidders"][ids[0]]["tax_pairs"][0]["ok"]
    assert pricing["items"][0]["prices"][ids[1]] == "165.00"
    assert pricing["items"][0]["comparable"] is False and "组成单价之和" in pricing["items"][0]["reason"]
    assert not {"multi_total", "row_calc", "sum_total"} & {i["type"] for i in result["items"]}
    issue = next(i for i in result["items"] if i["type"] == "tax_calc")
    assert issue["bidder_ids"] == [ids[2]] and issue["rows"][0]["places"]
    report = c.get(base + "/report", headers=h)
    assert report.status_code == 200
    text = _text(report.content)
    assert "含税价与不含税价按税率换算不一致" in text


def test_report_content_tone_and_scope(owner, db_sessionmaker):
    c, h, user = owner
    base, ids = scenario(c, h, db_sessionmaker)
    result = c.get(base + "/check").json()
    cert = next(e for e in result["conclusion"]["hint"] if e["bidder_ids"] == [ids[2]] and "证书有效期" in e["title"])
    assert c.put(base + "/dismissed", headers=h, json={"key": cert["id"], "dismissed": True}).status_code == 200
    with db_sessionmaker() as db:  # 模型补查已完成的项目：检查方式写明模型名称，且不外发名称
        task_id = base.rsplit("/", 1)[-1]
        from app.db.models import BidProject, Task
        task = db.get(Task, task_id)
        task.policy = "ai"
        db.get(BidProject, task.id).model_state = "done"
        db.add(LlmCall(user_id=user.id, task_id=task.id, purpose="bid", model_name="虚构模型-X", status="sent"))
        db.commit()

    r = c.get(base + "/report", headers=h)
    assert r.status_code == 200 and "wordprocessingml" in r.headers["content-type"]
    text = _text(r.content)
    for name in BIDDERS:
        assert name in text  # 投标人用真实名称
    assert "标书初审问题清单" in text and "不作否决或串通投标的认定" in text and "虚构模型-X" in text
    conclusion = c.get(base + "/check").json()["conclusion"]
    # V35-F-05：按投标人分节，每条“问题 / 依据 / 位置”；两家之间写相同的事实，不写“疑似串通投标”
    assert {bid for e in conclusion["severe"] for bid in e["bidder_ids"]} == {ids[2]}
    assert "3 家投标人中，1 家列出严重问题" in text and conclusion["cases"] and "疑似串通投标" not in text
    assert all(len(c["bidder_ids"]) == 2 and c["level"] == "hint" for c in conclusion["cases"])
    row = next(i for i in c.get(ROOT, params={"stage": "done"}).json()["items"] if base.endswith(i["id"]))  # 列表徽标（V35-F-05）
    assert row["bidder_count"] == 3 and row["severe"] == len(conclusion["severe"]) and not c.get(ROOT, params={"stage": "active"}).json()["items"]
    assert "问题清单" in text and "严重" in text and "个不同的投标总价" in text and "提示" in text and "第四十条" not in text
    assert any(t.rows[0].cells[0].text == "问题" and t.rows[0].cells[2].text == "位置" for t in Document(io.BytesIO(r.content)).tables)
    assert "证书有效期至 2025-06-30" not in text  # “不是问题”不进清单
    assert "相似段落" in text
    for gone in ("要求响应矩阵", "报价分析", "签字栏", "评标委员会", "确凿", "需核实", "超最高限价", "投标有效期 60 天"):
        assert gone not in text, gone
    assert PASSWORD not in text and "password" not in text.lower()
    docs = Document(io.BytesIO(r.content))
    assert any(run.font.highlight_color for t in docs.tables for row in t.rows for cell in row.cells
               for p in cell.paragraphs for run in p.runs)  # 并排对照里相同文字高亮

    only = c.get(base + "/report", headers=h, params={"scope": "clues"})
    clue_text = _text(only.content)
    assert "标书初审串标线索" in clue_text and "相似段落" in clue_text and "第四十条" not in clue_text
    assert conclusion["collusion"]["text"] in clue_text and "下一步：" in clue_text
    assert "严重问题" not in clue_text and "条款清单" not in clue_text
    assert c.get(base + "/report", headers=h, params={"scope": "x"}).status_code == 422

    local = ROOT + "/" + c.post(ROOT, headers=h, json=BODY).json()["id"]  # 未完成初审的项目不能导出
    assert c.get(local + "/report", headers=h).status_code == 409
    assert c.get(ROOT + "/00000000-0000-0000-0000-000000000000/report", headers=h).status_code == 404


def test_opening_price_reruns_quote_checks_only(owner, db_sessionmaker):
    from sqlalchemy import func, select
    from app.db.models import BidItem, BidProject
    from app.security import crypto

    c, h, _ = owner
    base, ids = scenario(c, h, db_sessionmaker)
    task_id = uuid.UUID(base.rsplit("/", 1)[-1])
    with db_sessionmaker() as db:
        db.get(BidProject, task_id).model_state = "done"
        model = BidItem(task_id=task_id, kind="issue", type="model_response", level="general", bidder_ids=[ids[1]],
                        source="model", evidence_enc=crypto.encrypt_text('{"title":"虚构补查意见","rows":[]}'))
        db.add(model)
        db.flush()
        model_id = str(model.id)
        db.commit()
    before = c.get(base + "/check").json()
    other = next(e for e in before["conclusion"]["hint"] if e["bidder_ids"] == [ids[2]] and "证书有效期" in e["title"])
    assert c.put(base + "/dismissed", headers=h, json={"key": other["id"], "dismissed": True}).status_code == 200
    for gone in ("/conclusion/sign", "/conclusion/review"):  # 评委签认、Y/N 核实已撤下
        assert c.post(base + gone, headers=h, json={}).status_code in (404, 405)
    assert c.get(ROOT + "/feedback/mine").status_code in (404, 405, 422)
    updated = c.put(f"{base}/bidders/{ids[0]}/opening-price", headers=h,
                    json={"amount": "4100100.23", "upper": "人民币肆佰壹拾万零壹佰元整", "note": "开标现场"})
    assert updated.status_code == 200
    after = updated.json()
    price = after["pricing"]["bidders"][ids[0]]
    assert price["total"] == "4,100,100.23" and price["manual_total"] and price["opening"]["note"] == "开标现场"
    assert after["conclusion"]["bidders"][0]["manual_total"]
    mine = {i["type"] for i in after["items"] if ids[0] in i["bidder_ids"]}
    assert {"uppercase", "manual_total_diff"} <= mine
    hints = [e["title"] for e in after["conclusion"]["hint"] if e["bidder_ids"] == [ids[0]]]
    assert "大写与小写金额不一致" in hints and any(t.startswith("文件总价与唱标价不一致") for t in hints)
    assert {i["id"] for i in before["items"] if i["type"] == "similar"} == {
        i["id"] for i in after["items"] if i["type"] == "similar"}
    assert any(i["id"] == model_id and i["source"] == "model" for i in after["items"])
    assert any(e["id"] == other["id"] for e in after["conclusion"]["dismissed"])
    assert c.get(base).json()["model"]["state"] == "done"
    text = _text(c.get(base + "/report").content)
    assert "文件总价与唱标价不一致" in text and "虚构补查意见" in text and "证书有效期至 2025-06-30" not in text
    with db_sessionmaker() as db:
        assert db.scalar(select(func.count()).select_from(LlmCall).where(LlmCall.task_id == task_id)) == 0

    assert c.post(base + "/reopen", headers=h).status_code == 200
    assert c.post(base + "/check", headers=h).status_code == 200
    _jobs(db_sessionmaker, base, "check")
    assert c.get(base + "/check").json()["conclusion"]["bidders"][0]["total"] == "4,100,100.23"


def test_report_requires_export_permission(make_user, login, db_sessionmaker):
    """只有 use.bid、没有 use.export 的账号不能导出。"""
    from app.db.models import UserRole
    from tests.test_bid_projects import grant
    user = make_user("bid_only")
    with db_sessionmaker() as db:
        db.query(UserRole).filter(UserRole.user_id == user.id).delete()
        db.commit()
    grant(db_sessionmaker, user)
    c, csrf = login(user.username)
    h = {"X-CSRF-Token": csrf}
    base = ROOT + "/" + c.post(ROOT, headers=h, json=BODY).json()["id"]
    assert c.get(base + "/report", headers=h).status_code == 403


def test_history_type_filter_and_search(owner, db_sessionmaker):
    c, h, _ = owner
    base, _ids = scenario(c, h, db_sessionmaker)
    tid = base.rsplit("/", 1)[-1]
    c.post("/api/v1/assistant/sessions", headers=h, json={"purpose": "chat"})
    rows = c.get("/api/v1/assistant/sessions/history").json()["items"]
    bid = next(i for i in rows if i["id"] == tid)
    assert bid["kind"] == "bid" and bid["stage"] == "checked" and bid["high_count"] == 1
    assert bid["file_count"] == 10 and not bid["reviewing"]
    # 历史待核不是原始问题行数或旧版恒为零：与当前项目的唯一处置键及同范围 Word 一致。
    def review_keys(result):
        conclusion = result["conclusion"]
        rows = {r["id"]: r for r in conclusion["findings"]}
        for action in conclusion["project_summary"]["manual_actions"]:
            rows.setdefault(action["key"], action)
        return {key for key, row in rows.items() if row["review_state"] == "pending"}

    check = c.get(base + "/check", headers=h).json()
    pending = review_keys(check)
    assert pending and bid["pending_count"] == len(pending) == check["conclusion"]["project_summary"]["review_progress"]["pending"]
    report = _front_text(c.get(base + "/report", headers=h, params={"scope": "full"}).content)
    assert f"本报告范围：待核实 {len(pending)} 项" in report
    # 实际处置接口逐条标记同批事项，保留严重事实而不是抹掉问题；待核归零才显示零。
    keys = sorted(pending)
    for j, key in enumerate(keys):
        status = "clarify" if j == 0 else "confirmed"
        response = c.put(base + "/marks", headers=h, json={"key": key, "status": status})
        assert response.status_code == 200, (key, response.status_code)
        assert len(review_keys(response.json())) == len(keys) - j - 1
    check = c.get(base + "/check", headers=h).json()
    assert not review_keys(check)
    after = next(i for i in c.get("/api/v1/assistant/sessions/history").json()["items"] if i["id"] == tid)
    assert after["high_count"] == 1 and after["pending_count"] == 0
    report = _front_text(c.get(base + "/report", headers=h, params={"scope": "full"}).content)
    assert f"本报告范围：待核实 0 项，已确认 {len(keys) - 1} 项，已排除 0 项，需澄清 1 项" in report
    only = c.get("/api/v1/assistant/sessions/history", params={"type": "bid"}).json()
    assert [i["id"] for i in only["items"]] == [tid]
    assert all(i["kind"] != "bid" for i in c.get("/api/v1/assistant/sessions/history", params={"type": "review"}).json()["items"])
    assert c.get("/api/v1/assistant/sessions/history", params={"q": "投标文件0-0"}).json()["items"][0]["id"] == tid  # 按文件名搜
    found = c.post("/api/v1/search", headers=h, json={"q": "虚构设备"}).json()
    assert [b["id"] for b in found["bids"]] == [tid]
    assert c.get("/api/v1/assistant/sessions/history", params={"type": "x"}).status_code == 422


def test_history_and_search_hide_bid_without_permission(make_user, login, db_sessionmaker):
    """没有 use.bid 的账号看不到标书项目（即使是自己名下的）。"""
    user = make_user("no_bid_perm")
    with db_sessionmaker() as db:
        from app.db.models import BidProject, Task
        task = Task(owner_id=user.id, kind="bid", title="虚构设备采购项目", stance="purchase", source="incoming", policy="local_only", status="draft")
        db.add(task)
        db.flush()
        db.add(BidProject(task_id=task.id, opening_date=__import__("datetime").date(2026, 11, 16)))
        db.commit()
    c, csrf = login(user.username)
    assert c.get("/api/v1/assistant/sessions/history").json()["items"] == []
    assert c.post("/api/v1/search", headers={"X-CSRF-Token": csrf}, json={"q": "虚构设备"}).json()["bids"] == []


def test_bid_original_retention_preserves_results_and_blocks_restart(owner, db_sessionmaker):
    import uuid
    from datetime import timedelta

    from sqlalchemy import select

    from app.admin.settings_store import set_setting
    from app.backup.retention import run_retention
    from app.bid.pipeline import _recheck
    from app.db import jobs
    from app.db.base import utcnow
    from app.db.models import BidImage, BidProject, DocNode, Task, TaskFile
    from app.security import crypto
    from app.tasks import storage

    c, h, _ = owner
    base, _ = scenario(c, h, db_sessionmaker)
    task_id = uuid.UUID(base.rsplit("/", 1)[-1])
    before = c.get(base + "/check").json()
    hint = before["conclusion"]["hint"][0]
    assert c.put(base + "/dismissed", headers=h, json={"key": hint["id"], "dismissed": True}).status_code == 200
    before = c.get(base + "/check").json()

    now = utcnow()
    with db_sessionmaker() as db:
        files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == task_id)))
        locked = next(f for f in files if f.password_enc)
        fid, storage_key, total = locked.id, locked.storage_key, len(files)
        assert locked.meta_enc is not None and storage.load_original(storage_key)
        images = select(BidImage.id).where(BidImage.file_id.in_([f.id for f in files]))
        assert db.scalar(images.limit(1)) is not None

        task = db.get(Task, task_id)
        task.policy = "ai"
        task.last_activity_at = now - timedelta(days=2)
        project = db.get(BidProject, task_id)
        project.model_state = "awaiting"
        project.model_enc = crypto.encrypt_text(json.dumps({"batches": [{"bidder_id": str(locked.bidder_id)}]}))
        set_setting(db, "retention.original_days", 1, None)
        set_setting(db, "retention.result_days", 0, None)
        ocr = jobs.enqueue(db, "bid", {"task_id": str(task_id), "stage": "ocr"})
        ocr_id = ocr.id
        db.commit()

        assert run_retention(db, now)["files"] == 0  # OCR 排队时不清理
        jobs.complete(db, ocr_id)
        counts = run_retention(db, now)
        assert (counts["tasks"], counts["files"], counts["results"]) == (1, total, 0)
        assert db.scalar(images.limit(1)) is None
        assert db.scalar(select(DocNode.id).where(DocNode.task_id == task_id, DocNode.text_enc.is_not(None))) is None
        db.refresh(locked)
        assert locked.original_deleted_at == now and locked.password_enc is None and locked.meta_enc is None
        with pytest.raises(FileNotFoundError):
            storage.load_original(storage_key)

        # 模拟旧版已标记原件清理、但仍留下加密密码、元数据及图片指纹。
        locked.password_enc = crypto.encrypt_text(PASSWORD)
        locked.meta_enc = crypto.encrypt_text("{}")
        db.add(BidImage(file_id=fid, page=1, sha256="0" * 64, width=32, height=32, category="image"))
        db.commit()
        assert c.get(f"{base}/files/{fid}/password").json() == {"password": None}
        repaired = run_retention(db, now)
        assert (repaired["tasks"], repaired["files"]) == (1, 0)
        db.refresh(locked)
        assert locked.password_enc is None and locked.meta_enc is None and db.scalar(images.limit(1)) is None
        assert run_retention(db, now)["tasks"] == 0
        _recheck(db, task_id)  # 已清理项目也不会被延后的 OCR 结果重算

        # 已入队的旧版本重跑也要收尾，缺字段的既有结果可继续查看和导出。
        project = db.get(BidProject, task_id)
        legacy = json.loads(crypto.decrypt_text(project.check_enc))
        legacy.pop("ocr")
        project.check_enc = crypto.encrypt_text(json.dumps(legacy))
        project.stage, project.check_state = "checking", "running"
        jobs.enqueue(db, "bid", {"task_id": str(task_id), "stage": "check"})
        db.commit()

    _jobs(db_sessionmaker, base, "check")
    for action in ("reopen", "model/prepare", "model/confirm"):
        reply = c.post(f"{base}/{action}", headers=h)
        assert reply.status_code == 409 and reply.json()["code"] == "ORIGINAL_EXPIRED"
    assert c.get(base).json()["stage"] == "checked"
    assert c.get(base + "/model").json()["receipt"] is None
    after = c.get(base + "/check").json()
    for key in ("items", "cells", "pricing", "coverage"):
        assert after[key] == before[key]
    assert after["conclusion"]["dismissed"] == before["conclusion"]["dismissed"]
    assert after["ocr_result"]["state"] == "unknown"
    report = c.get(base + "/report")
    assert report.status_code == 200 and "家列出严重问题" in _text(report.content)
    assert after["ocr_result"]["note"] in _text(report.content)


def test_pair_sources_and_partial_scope_survive_historical_read(owner, db_sessionmaker):
    """只读历史重投影：共同账号不等于同付保证金，多家规律不制造两两边，未知覆盖不作排除。"""
    from sqlalchemy import delete, select

    from app.db.models import BidItem, BidProject
    from app.security import crypto

    c, h, _ = owner
    base, ids = scenario(c, h, db_sessionmaker)
    task_id = uuid.UUID(base.rsplit("/", 1)[-1])
    project = c.get(base).json()
    files = {bid: next(f for f in project["files"] if f["bidder_id"] == bid) for bid in ids}
    a, b, x = ids

    def places(*bids):
        return {bid: [{"file_id": files[bid]["id"], "loc": "虚构节点", "page": None}] for bid in bids}

    with db_sessionmaker() as db:
        db.execute(delete(BidItem).where(BidItem.task_id == task_id, BidItem.kind == "clue"))
        def persist(bids, kind, label, row):
            body = crypto.encrypt_text(json.dumps({"title": label, "rows": [row | {"label": label}]}, ensure_ascii=False))
            db.add(BidItem(task_id=task_id, kind="clue", type=kind, level="strong", article="（六）", source="local",
                           bidder_ids=bids, evidence_enc=body))
        persist([a,b], "contact", "银行账号", {"places": places(a,b)})
        persist([b,x], "props", "PDF 原始文件标识", {"files": {q: files[q]["name"] for q in (b,x)}})
        persist(ids, "pricing", "三家文件报价呈等差", {"places": places(*ids)})
        bp = db.get(BidProject, task_id)
        snapshot = json.loads(crypto.decrypt_text(bp.check_enc))
        snapshot["materials"][0]["scan_limits"] = ["虚构扫描页未纳入"]
        bp.check_enc = crypto.encrypt_text(json.dumps(snapshot, ensure_ascii=False))
        bp.conclusion_enc = crypto.encrypt_text(json.dumps({"dismissed": ["case:" + ":".join(ids)]}))
        db.commit()
        query = select(BidItem.id, BidItem.evidence_enc).where(BidItem.task_id == task_id, BidItem.kind == "clue")
        original = dict(db.execute(query).all())
    con = c.get(base + "/check").json()["conclusion"]
    pairs = [f for f in con["findings"] if f["case_id"]]
    assert {tuple(f["bidder_ids"]) for f in pairs} == {(a,b), (b,x)}
    assert all(f["priority"] == "reference" and f["level"] == "hint" and not f["dismissed"] for f in pairs)
    assert all(set(f["evidence"][0]["sides"]) == set(f["bidder_ids"]) and not f["evidence"][0]["article"] for f in pairs)
    shared, = [f for f in con["findings"] if f["kind"] == "clue" and not f["case_id"]]
    assert shared["bidder_ids"] == ids and shared["priority"] == "reference"
    assert con["collusion"]["pending_pairs"] == 2 and con["collusion"]["coverage"] == "partial"
    report = _text(c.get(base + "/report", headers=h, params={"scope":"clues"}).content)
    assert con["collusion"]["text"] in report and "银行账号相同" in report and "PDF 原始文件标识相同" in report
    assert "第四十条" not in report and "疑似串通投标" not in report and "三家文件报价呈等差" in report
    for f in [*pairs, shared]:
        assert c.put(base + "/dismissed", headers=h, json={"key":f["id"], "dismissed":True}).status_code == 200
    final = c.get(base + "/check").json()["conclusion"]
    assert final["collusion"]["state"] == "unknown" and final["collusion"]["coverage"] == "partial"
    assert final["collusion"]["pending_pairs"] == 0
    assert final["project_summary"]["checks"][-1]["state"] != "clear"
    assert all(s["checks"][-1]["state"] != "clear" for s in final["bidder_summaries"].values())
    with db_sessionmaker() as db:
        assert dict(db.execute(query).all()) == original  # 不改历史条目/定位密文


def test_prd_b04_bid_report_includes_docx_image_coverage_and_seal_notice(owner, db_sessionmaker):
    """PRD-B04: 标书 Word 导出在覆盖说明中如实呈现内嵌图片互斥统计、未覆盖位置与签章人工核验提示。"""
    from sqlalchemy import select
    from app.db.models import TaskFile
    from app.parsing import docx_images

    c, h, _ = owner
    base, _ids = scenario(c, h, db_sessionmaker)
    task_id = uuid.UUID(base.rsplit("/", 1)[-1])
    stats_warn = "内嵌图片统计：发现 7 张（有效文字 1、无字 1、识别失败 1、尺寸跳过 1、预算耗尽 1、区域排除 2）"
    loc_warn = "未覆盖图片位置：页眉 F1-H1（区域排除）、正文 F1-P3（识别失败）、文本框 F1-TB1（区域排除），请对照原件人工核验"
    with db_sessionmaker() as db:
        f = db.scalar(select(TaskFile).where(TaskFile.task_id == task_id).order_by(TaskFile.seq))
        f.warnings = [
            *(f.warnings or []),
            "1 张内嵌图片正在后台识别",
            stats_warn,
            loc_warn,
            docx_images.WARN_SEAL_MANUAL,
        ]
        db.commit()
    resp = c.get(base + "/report", headers=h)
    assert resp.status_code == 200
    text = _text(resp.content)
    assert stats_warn in text
    assert loc_warn in text
    assert docx_images.WARN_SEAL_MANUAL in text
    assert "正在后台识别" not in text


def test_prd_b04_bid_deferred_wire_and_coverage(owner, db_sessionmaker, monkeypatch, llm):
    """同一七图样本，检查逐图提交、项目实读、补查实收与历史待发。"""
    import httpx
    from sqlalchemy import select
    from app.bid import model, pipeline
    from app.db.models import DocNode, Task, TaskFile
    from app.parsing import ocr
    from app.parsing.model import ImageOcrStats
    from app.security.crypto import decrypt_text
    from app.tasks import storage
    from tests.test_image_ocr import _mixed_b04_docx
    from tests.test_bid_checks import _summary_doc

    c, h, _ = owner
    sent = llm(handler=lambda req: httpx.Response(200, json={
        "choices": [{"message": {"content": '{"items":[]}'}}], "usage": {}
    }))
    monkeypatch.setitem(pipeline.LIMITS, "ocr_pages", 2)
    monkeypatch.setattr(model, "_embed", lambda *args: (None, None))
    effects = iter([[ocr.OcrLine("证照复印件甲型标记", [30, 100, 300, 125], .99)], []])
    monkeypatch.setattr(ocr, "recognize", lambda _: next(effects))
    base = ROOT + "/" + c.post(ROOT, headers=h, json={**BODY, "policy": "ai"}).json()["id"]
    tid = uuid.UUID(base.rsplit("/", 1)[1])
    tender = _summary_doc("★ 投标人必须提供证照复印件和文本框说明。")
    assert c.post(base + "/files", headers=h, files={"files": ("招标.docx", tender)}).status_code == 200
    drain(db_sessionmaker, base)
    raw = _mixed_b04_docx()
    assert c.post(base + "/files", headers=h, files={"files": ("投标.docx", raw)},
                  data={"groups": json.dumps([BIDDERS[0]])}).status_code == 200
    drain(db_sessionmaker, base)
    with db_sessionmaker() as db:
        f = db.scalar(select(TaskFile).where(TaskFile.task_id == tid, TaskFile.bidder_id.is_not(None)))
        fid = f.id
        assert storage.load_original(f.storage_key) == raw
        assert json.loads(decrypt_text(f.meta_enc))["ocr_pending"] == [1, 2]
        assert pipeline._ocr_file(db, tid, fid, [1])
    interim = next(f for f in c.get(base).json()["files"] if f["id"] == str(fid))
    _jobs(db_sessionmaker, base, "ocr")
    with db_sessionmaker() as db:
        f = db.get(TaskFile, fid)
        meta = json.loads(decrypt_text(f.meta_enc))
        stats = ImageOcrStats.from_dict(meta["image_ocr_stats"])
        assert stats.is_consistent() and meta["ocr_pages"] == 2 and not meta["ocr_pending"]
        assert (stats.discovered, stats.recognized, stats.no_text, stats.failed, stats.skipped_size,
                stats.budget_exhausted, stats.excluded_region, stats.pending) == (7, 1, 1, 1, 1, 1, 2, 0)
        nodes = list(db.scalars(select(DocNode).where(DocNode.file_id == fid)))
        assert [(n.loc, n.part, n.parent_loc) for n in nodes if "-IM" in n.loc] == [("F2-IM1-B1", "body", "F2-P1")]
        assert {n.part for n in nodes} >= {"header", "textbox"}
        assert storage.load_original(f.storage_key) == raw
        warnings = list(f.warnings)
    assert c.post(base + "/confirm", headers=h).json()["stage"] == "ready"
    assert c.post(base + "/check", headers=h).json()["stage"] == "checking"
    _jobs(db_sessionmaker, base, "check")
    check = c.get(base + "/check").json()
    coverage = check["coverage"]
    summary = check["conclusion"]["project_summary"]
    assert check["ocr_result"]["included"] == {"done": 2, "total": 2}
    assert not summary.get("scans")
    assert any(a.get("image") == 2 and "内嵌图片" in a["text"] for a in summary["manual_actions"])
    assert all(any(w in note for note in coverage) for w in warnings)
    report = _text(c.get(base + "/report", headers=h).content)
    assert all(w in report for w in warnings) and "F2-TB1" in report and "F2-H1" in report
    assert c.post(base + "/model/prepare", headers=h).json()["state"] == "preparing"
    _jobs(db_sessionmaker, base, "snippets")
    view = c.get(base + "/model").json()
    assert view["state"] == "awaiting"
    preview = "".join(s["ai_text"] for b in view["bidders"] for s in b["snippets"])
    with db_sessionmaker() as db:
        task = db.get(Task, tid)
        project = model._project(db, task)
        previous = model._state(project)
        box = db.scalar(select(DocNode).where(DocNode.file_id == fid, DocNode.part == "textbox"))
        box.redacted_text = "旧待发框标记"
        snippet = next(iter(previous["snippets"].values()))[0]
        snippet["locs"].append(box.loc)
        db.flush()
        with pytest.raises(model._Stale):
            model.messages(db, task, previous, 0)
        model._save(project, previous)
        assert model.view(db, task)["receipt"] is None
        model.confirm(db, task)
        assert project.model_state == "failed" and "重新准备" in project.model_error and not sent
        db.rollback()
    assert c.post(base + "/model/confirm", headers=h).json()["state"] == "running"
    _jobs(db_sessionmaker, base, "model")
    assert len(sent) == 1
    wire = json.loads(sent[0].content)["messages"][-1]["content"].split("【投标文件片段】")[-1]
    assert all(t.count("甲型标记") == 1 and "页眉标识" not in t for t in (preview, wire))
    assert "待识别 1" in "".join(interim["warnings"])
    assert not any("扫描页 2 页" in line for line in coverage)
    assert "文本框说明" not in preview and "文本框说明" not in wire


def test_prd_b04_interrupted_refresh_keeps_committed_coverage(owner, db_sessionmaker, monkeypatch):
    """旧项目初查后图片补算中断，不得把实时识别结果写成初查已覆盖。"""
    from app.bid import checks, pipeline
    from app.parsing import ocr
    from tests.test_bid_checks import _checked, _summary_doc
    from tests.test_image_ocr import _mixed_b04_docx

    c, h, _ = owner
    monkeypatch.setitem(pipeline.LIMITS, "ocr_pages", 2)
    base, _, _ = _checked(c, h, db_sessionmaker, [("七图.docx", _mixed_b04_docx())],
                          tender_bytes=_summary_doc("★ 必须提交证照复印件。"), legacy_started=True)
    before = c.get(base + "/check").json()
    assert "待识别 2" in "".join(before["coverage"])

    def interrupt(*args, **kwargs):
        raise RuntimeError("模拟补算中断")

    effects = iter([[ocr.OcrLine("证照标记", [30, 100, 300, 125], .99)], []])
    monkeypatch.setattr(ocr, "recognize", lambda _: next(effects))
    monkeypatch.setattr(checks, "_run_once", interrupt)
    _jobs(db_sessionmaker, base, "ocr")
    after = c.get(base + "/check").json()
    assert after["ocr_result"]["state"] == "failed" and after["coverage"] == before["coverage"]
    live = next(f for f in c.get(base).json()["files"] if f["bidder_id"])
    assert "有效文字 1" in "".join(live["warnings"])
    text = _text(c.get(base + "/report", headers=h).content)
    assert "待识别 2" in text and "有效文字 1" not in text



def test_d04_quote_union_at_check_and_excel_routes(owner, db_sessionmaker):
    from openpyxl import Workbook, load_workbook
    from tests.test_bid_checks import _checked
    from tests.test_v38_bid_and_consistency import d04_quote_lines

    uploads = []
    for seq, order in ((1, range(1, 302)), (2, reversed(range(1, 303)))):
        book = Workbook()
        for row in d04_quote_lines(seq, order):
            book.active.append(row)
        raw = io.BytesIO()
        book.save(raw)
        uploads.append((f"虚构报价{seq}.xlsx", raw.getvalue()))
    c, headers, _ = owner
    base, _, ids = _checked(c, headers, db_sessionmaker, uploads)
    pricing = c.get(base + "/check").json()["pricing"]
    r = c.get(base + "/report", params={"scope": "pricing_xlsx"})
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    sheet = load_workbook(io.BytesIO(r.content))["分项报价对齐表"]
    rows = list(sheet.values)[1:]
    assert pricing["coverage"]["total"] == len(pricing["items"]) == 305
    for item, exported in zip(pricing["items"], rows, strict=False):
        name, basis, left, right, note, l_source, r_source = exported[:7]
        assert (name, basis, left, right) == (item["name"], item["basis"], *(item["prices"].get(i) for i in ids))
        assert (l_source, r_source) == tuple(item["sources"].get(i) for i in ids)
        assert note == (item["reason"] or "同口径可比")
    assert rows[305][:4] == ("已识别分项", 305, "已列", 305)
    assert rows[305][4:8] == ("不可比", 8, "未列", 0)
    assert "K302" in rows[304][1] and rows[304][5] is None and rows[304][6]
