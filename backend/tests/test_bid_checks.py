"""V34-B-03、B-04：本地检查（混装、联系信息、属性、图片；相似段落、报价、符合项、扫描页延后识别）；样本全部虚构，不调用模型。"""
import uuid

import pytest
from sqlalchemy import func, select

from app.bid import fileprops
from app.db.models import LlmCall
from tests.fixtures.bid.samples import AGENT_PHONE, BIDDERS, bid, bid2, pdf, scan_bid, tender_with_logo
from tests.review_support import env  # noqa: F401
from tests.test_bid_projects import BODY, ROOT, drain, owner  # noqa: F401
from tests.test_bid_requirements import run_bid_jobs

pytestmark = pytest.mark.usefixtures("env")


def test_local_check_clues_and_baseline(owner, db_sessionmaker):
    c, h, _ = owner
    base = ROOT + "/" + c.post(ROOT, headers=h, json=BODY).json()["id"]
    c.post(base + "/files", headers=h, files={"files": ("虚构招标文件.docx", tender_with_logo())})
    drain(db_sessionmaker, base)
    files = [("files", (f"投标文件{i}.docx", bid(i))) for i in range(3)]
    r = c.post(base + "/files", headers=h, files=files, data={"groups": __import__("json").dumps(list(BIDDERS), ensure_ascii=False)})
    assert r.status_code == 200, r.text
    drain(db_sessionmaker, base)
    assert c.post(base + "/check", headers=h).status_code == 409  # 要求清单未确认
    assert c.post(base + "/confirm", headers=h).json()["stage"] == "ready"
    assert c.post(base + "/check", headers=h).json()["stage"] == "checking"
    run_bid_jobs(db_sessionmaker, base)

    project = c.get(base).json()
    assert project["stage"] == "checked" and project["check"]["state"] == "done"
    ids = {b["name"]: b["id"] for b in project["bidders"]}
    a, b, x = (ids[n] for n in BIDDERS)
    result = c.get(base + "/check").json()
    by = {(i["type"], tuple(i["bidder_ids"])): i for i in result["items"]}

    contact = by[("contact", (a, b))]
    values = {row["label"]: row["value"] for row in contact["rows"]}
    assert contact["level"] == "strong" and "（三）" in contact["article"]
    assert values["电话"] == "13912345678" and values["项目经理"] == "周示例"
    assert not any(AGENT_PHONE in row["value"] for i in result["items"] if i["type"] == "contact" for row in i["rows"])  # 基线
    assert by[("props", (a, b))]["level"] == "strong"  # 作者相同；python-docx 模板自带的 rsid 已被招标文件剔除
    assert not any(i["type"] == "props" and x in i["bidder_ids"] for i in result["items"])
    image = by[("image", (a, b))]
    assert image["level"] == "medium" and len(image["rows"]) == 1  # 招标文件里的标识图片不报
    assert by[("mixed", (x, a))]["level"] == "strong" and by[("mixed", (x, a))]["article"] == "（五）"
    assert {i["type"] for i in result["items"]} == {"contact", "props", "image", "mixed"}
    assert result["coverage"]
    assert result["conclusion"]["collusion"]["state"] == "found"  # 串标比对一句话总显示
    comparison = result["conclusion"]["project_summary"]["checks"][-1]
    assert comparison["baseline_removed"]["images"] == 1
    assert c.post(base + "/bidders", headers=h, json={"name": "虚构丁"}).status_code == 409  # 开始初审后材料锁定
    with db_sessionmaker() as db:
        assert db.scalar(select(func.count()).select_from(LlmCall)) == 0


def test_pdf_properties():
    props, _ = fileprops.collect("pdf", pdf(encrypted=False), [])
    assert props and len(props["pdf_id"]) == 32 and props.get("producer")
    from app.bid.checks import _authors
    assert _authors({'creator': 'Fictive PDF Writer', 'author': '虚构作者'}, 'pdf') == {'虚构作者'}
    assert not _authors({'creator': 'Fictive PDF Writer'}, 'pdf')


def _checked(c, h, sm, uploads, *, tender_bytes=None, invitees=(), legacy_started=False):
    import json
    base = ROOT + "/" + c.post(ROOT, headers=h, json=BODY).json()["id"]
    c.post(base + "/files", headers=h, files={"files": ("虚构招标文件.docx", tender_bytes or tender_with_logo())})
    drain(sm, base)
    if invitees:
        assert c.put(base + "/invitees", headers=h, json={"names": list(invitees)}).status_code == 200
    r = c.post(base + "/files", headers=h, files=[("files", u) for u in uploads],
               data={"groups": json.dumps(list(BIDDERS[:len(uploads)]), ensure_ascii=False)})
    assert r.status_code == 200, r.text
    drain(sm, base)
    if legacy_started:
        # 旧版允许先出初步结果：保留已进入首检时的补算与报告回归，不通过新接口绕开扫描门。
        from app.bid import requirements
        from app.db import jobs
        from app.db.models import BidProject
        with sm() as db:
            task_id = uuid.UUID(base.rsplit("/", 1)[-1])
            project = db.get(BidProject, task_id)
            state = requirements.load_state(project)
            state["confirmed"] = True
            requirements.save_state(project, state)
            project.stage, project.check_state = "checking", "running"
            jobs.enqueue(db, "bid", {"task_id": str(task_id), "stage": "check"})
            db.commit()
    else:
        assert c.post(base + "/confirm", headers=h).json()["stage"] == "ready"
        assert c.post(base + "/check", headers=h).json()["stage"] == "checking"
    active = c.get(base + "/check").json()["conclusion"]["project_summary"]
    assert active["state"] == "checking" and active["counts"] is None
    _jobs(sm, base, "check")
    project = c.get(base).json()
    return base, project, [b["id"] for b in project["bidders"]]


def _jobs(sm, base, stage):
    from app.bid.extract import handle_bid
    from app.db.models import Job
    with sm() as db:
        for job in db.scalars(select(Job).where(Job.type == "bid", Job.payload["task_id"].astext == base.rsplit("/", 1)[-1],
                                                Job.payload["stage"].astext == stage, Job.status == "queued")).all():
            job.status = "done"
            db.commit()
            handle_bid(db, job.payload)


def _summary_doc(*lines):
    import io

    from docx import Document

    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


@pytest.mark.parametrize("scenario", ["clear", "hint", "insufficient"])
def test_project_summary_tracks_committed_check(owner, db_sessionmaker, scenario):
    c, h, _ = owner
    tender = _summary_doc("★ 交货期不得超过30日历天。")
    contact = "联系电话：13912345678" if scenario == "hint" else ""
    a_doc = _summary_doc("投标报价：人民币 123,456.00 元", "投标交货期：12日历天。",
                         "营业执照", "有效期至：2099-02-15", contact)
    b_doc = _summary_doc("投标总价：人民币 124,321.00 元", "投标交货期：23日历天。",
                         "营业执照有效期至：2099-09-13", contact)
    second = ("乙.pdf", pdf()) if scenario == "insufficient" else ("乙.docx", b_doc)
    # 未完成 OCR 的新项目在启动门被挡下；该支验证历史已进入首检的摘要。
    base, _project, (a, b) = _checked(c, h, db_sessionmaker, [("甲.docx", a_doc), second],
                                     tender_bytes=tender, legacy_started=scenario == "insufficient")
    result = c.get(base + "/check").json()
    conclusion = result["conclusion"]
    summary = conclusion["project_summary"]
    checks = {row["key"]: row for row in summary["checks"]}
    from tests.test_bid_report import _front_text

    front = _front_text(c.get(base + "/report", headers=h).content)
    headings = [front.index("\n" + title + "\n") for title in ("本次摘要", "检查范围", "待核实事项", "人工核对")]
    assert headings == sorted(headings)
    assert f"本次纳入 {summary['counts']['bidders']} 家、{summary['counts']['files']} 份文件" in front
    assert summary["state"] == "complete"
    assert list(checks) == ["requirements", "pricing", "credentials", "comparison"]
    if scenario == "insufficient":
        assert summary["counts"] == {"files": 2, "bid_files": 1, "tender_files": 1, "bidders": 1}
        assert conclusion["collusion"] == {"state": "skipped", "coverage": "partial",
                                            "compared_bidders": 1, "total_bidders": 2, "pending_pairs": 0,
                                            "text": conclusion["collusion"]["text"]}
        assert checks["comparison"]["state"] == "insufficient"
        assert "仅 1 家材料解析成功" in checks["comparison"]["basis"]
        assert any(a["file"] == "乙.pdf" for a in summary["manual_actions"])
        assert "仅 1 家材料解析成功" in front and "乙.pdf" in front
        assert conclusion["bidder_summaries"][b]["counts"]["files"] == 0
        assert all(own["checks"][-1] == checks["comparison"] for own in conclusion["bidder_summaries"].values())
    else:
        assert summary["counts"] == {"files": 3, "bid_files": 2, "tender_files": 1, "bidders": 2}
        assert checks["pricing"]["bidder_count"] == 2
        assert checks["credentials"]["certificate_file_count"] == 2
        assert conclusion["bidder_summaries"][a]["counts"]["files"] == 1
        assert conclusion["bidder_summaries"][a]["checks"][-1] == checks["comparison"]
    if scenario == "clear":
        assert summary["finding_count"] == 0 and summary["first_finding_id"] is None, conclusion["findings"]
        assert all(check["state"] == "clear" for check in checks.values()), checks
        assert "已检查材料未发现待提示事项" in front
        import json

        from app.db.models import BidProject
        from app.security import crypto

        with db_sessionmaker() as db:
            project = db.get(BidProject, uuid.UUID(base.rsplit("/", 1)[-1]))
            old = json.loads(crypto.decrypt_text(project.check_enc))
            for key in ("materials", "ocr", "compared"):
                del old[key]
            project.check_enc = crypto.encrypt_text(json.dumps(old, ensure_ascii=False))
            db.commit()
        historic = c.get(base + "/check").json()["conclusion"]
        assert historic["collusion"]["coverage"] == "unknown" and historic["collusion"]["compared_bidders"] is None
        assert historic["project_summary"]["state"] == "coverage_unknown"
        assert historic["project_summary"]["counts"] is None and historic["collusion"]["state"] == "unknown"
        assert "历史覆盖未知" in _front_text(c.get(base + "/report", headers=h).content)
    elif scenario == "hint":
        assert not conclusion["severe"] and summary["finding_count"] == 1, conclusion["findings"]
        hint, = conclusion["findings"]
        assert summary["first_finding_id"] == hint["id"]
        evidence, = hint["evidence"]
        assert hint["title"] == "电话相同" and evidence["normal"] and not evidence["article"]
        assert all(evidence["sides"][bid]["places"][0]["loc"] for bid in (a, b))
        assert {evidence["sides"][bid]["places"][0]["file"] for bid in (a, b)} == {"甲.docx", "乙.docx"}
        assert "首条：电话相同 · 本机检查" in front
        for bid in (a, b):
            place = evidence["sides"][bid]["places"][0]
            assert f"{place['file']} · 节点 {place['loc']}" in front
        dismissed = c.put(base + "/dismissed", headers=h, json={"key": hint["id"], "dismissed": True}).json()["conclusion"]
        assert dismissed["project_summary"]["finding_count"] == 0
        assert dismissed["project_summary"]["excluded_count"] == 1
        assert dismissed["findings"][0]["dismissed"]
        assert dismissed["bidder_summaries"][b]["excluded_count"] == 1
        dismissed_front = _front_text(c.get(base + "/report", headers=h).content)
        assert "已排除 1 条" in dismissed_front and "电话相同" not in dismissed_front
    with db_sessionmaker() as db:
        assert db.scalar(select(func.count()).select_from(LlmCall)) == 0


def _with_quote_basis(blob):
    """仅给已知正常对照补明确口径，不改变其原数量、单价和金额。"""
    from docx import Document
    from docx.shared import Cm
    from io import BytesIO
    doc = Document(BytesIO(blob))
    for table in doc.tables:
        if [c.text for c in table.rows[0].cells] != ["序号", "货物名称", "数量", "单价（元）", "金额（元）"]:
            continue
        table.cell(0, 3).text = "含税单价（元）"
        for title, content in (("规格", "原型甲"), ("单位", "件"), ("标段", "第一标段")):
            col = table.add_column(Cm(2))
            for i, c in enumerate(col.cells):
                c.text = title if i == 0 else content if i + 1 < len(col.cells) else ""
    out = BytesIO()
    doc.save(out)
    return out.getvalue()


def test_local_check_two_similar_pricing_compliance(owner, db_sessionmaker):
    """V34-B-04：相似段落、报价规律与确定性符合项；照抄招标文件的句子不报。"""
    c, h, _ = owner
    base, project, (a, b, x) = _checked(c, h, db_sessionmaker, [(f"投标文件{i}.docx", _with_quote_basis(bid2(i))) for i in range(3)])
    assert project["stage"] == "checked"
    result = c.get(base + "/check").json()
    assert result["steps"] == ["clues", "pricing", "similar"]
    clues = {(i["type"], tuple(i["bidder_ids"])): i for i in result["items"] if i["kind"] == "clue"}
    similar = clues[("similar", (a, b))]
    assert similar["level"] == "strong" and similar["article"] == "（四）"
    assert not any(i["type"] == "similar" and x in i["bidder_ids"] for i in result["items"])  # 照抄招标文件的句子已剔除
    assert "两小时内响应" in similar["rows"][0]["left"]["text"]
    seg = similar["map"]["segs"][0]  # 位置条（V34-B-06d）：两侧句序范围落在各自总句数内
    assert 0 <= seg["a"][0] <= seg["a"][1] < similar["map"]["n"][a] and 0 <= seg["b"][0] <= seg["b"][1] < similar["map"]["n"][b]
    assert "timeline" not in result  # 文件时间线已撤下（V35-E-01）
    assert clues[("pricing", (a, b))]["level"] == "strong" and "1.03" in clues[("pricing", (a, b))]["title"]
    assert not any(i["type"] == "pricing" and x in i["bidder_ids"] for i in result["items"])
    issues = {(i["type"], i["bidder_ids"][0]): i for i in result["items"] if i["kind"] == "issue"}
    assert issues[("uppercase", b)]["level"] == "general"
    assert issues[("multi_total", x)]["level"] == "veto" and issues[("cert_expired", x)]["level"] == "hint"
    # 关键参数已撤下：不再比对最高限价、投标有效期与保证金（V35-E-01）
    assert not any(t in ("ceiling", "validity", "deposit") for t, _b in issues)
    assert not any(bidder == a for _t, bidder in issues)  # 甲无问题
    # 严重：多个报价、证书过期；大小写只是提示
    c_ = result["conclusion"]
    fact = next(f for finding in c_["findings"] for f in finding.get("evidence", [])
                if f["type"] == "pricing" and f["bidder_ids"] == [a, b])
    for bidder, filename, amount in ((a, "投标文件0.docx", "120,000.00"), (b, "投标文件1.docx", "123,600.00")):
        first = fact["sides"][bidder]["prices"][0]
        place = first["place"]
        assert first["value"] == amount and place["file"] == filename
        assert place["file_id"] and place["loc"] and place["page"] is None
        assert place == fact["sides"][bidder]["places"][0]
        assert place["excerpt"] == amount
    severe = {(e["title"], e["bidder_ids"][0]) for e in c_["severe"] if not e["case_id"]}
    assert {bid for _t, bid in severe} == {x} and any("个不同的" in t for t, _b in severe)
    assert any(e["bidder_ids"] == [b] and "大写" in e["title"] for e in c_["hint"])
    pricing = result["pricing"]
    assert pricing["bidders"][a]["total"] == "2,616,000.00" and pricing["bidders"][x]["totals_found"] == ["4,108,000.00", "4,180,000.00"]
    assert len(pricing["items"]) == 6 and pricing["items"][0]["prices"][b] == "123,600.00"
    # 最高 / 最低（V34Q-27）：多个总价的一家不参加比较
    assert pricing["bidders"][a]["mark"] == "lowest" and pricing["bidders"][b]["mark"] == "highest"
    assert pricing["bidders"][b]["above_lowest"] == "78,480.00" and pricing["bidders"][b]["above_lowest_pct"] == "3.00%"
    assert pricing["bidders"][x]["mark"] is None and pricing["bidders"][x]["not_compared"] == "多个总价，未参加比较"
    assert pricing["compare"]["n"] == 2

    from app.bid.checks import _run_once
    from app.db.models import Task

    case = next(f for f in c_["findings"] if fact in f.get("evidence", []))
    assert c.put(base + "/dismissed", headers=h, json={"key": case["id"], "dismissed": True}).status_code == 200
    with db_sessionmaker() as db:
        _run_once(db, db.get(Task, uuid.UUID(base.rsplit("/", 1)[-1])), progressive=False)
        db.commit()
    refreshed = c.get(base + "/check").json()
    assert any(i["id"] == clues[("pricing", (a, b))]["id"] for i in refreshed["items"])
    assert any(f["id"] == case["id"] and f["dismissed"] and fact in f["evidence"]
               for f in refreshed["conclusion"]["findings"])


def test_shared_external_names_typos_and_fractional_tails(owner, db_sessionmaker):
    """三类线索从虚构原件进入证据链，重复的名称只计一类。"""
    from decimal import Decimal
    from io import BytesIO

    from docx import Document

    from app.bid.conclusion import build
    from tests.fixtures.bid.samples import _quote_table
    from tests.test_bid_report import _text

    expected = "本项目要求供应商在收到通知以后提交设备运行记录并确认交接清单。"
    typo = expected.replace("清单", "单清")
    copied = "投标文件应在指定时间内连续编页装订并按招标文件要求提交。"
    shared_invitee = "虚构双河仪器有限公司"
    owner_name = "虚构临江供热有限公司"
    old_project = "虚构龙湾供热改造工程"
    current_project = "虚构北港仓库新建工程"
    current_owner = "虚构北港物资有限公司"

    def content(project_name, organization, sentence, prices=(), *, cover_table=False):
        doc = Document()
        if cover_table:
            cover = doc.add_table(rows=2, cols=2)
            for row, (label, value) in enumerate((("项目名称", project_name), ("招标人：", organization))):
                cover.cell(row, 0).text = label
                cover.cell(row, 1).text = value
        else:
            doc.add_paragraph(f"项目名称：{project_name}")
            doc.add_paragraph(f"招标人：{organization}")
        doc.add_paragraph(f"项目名称：{current_project}")
        doc.add_paragraph(f"业主单位：{current_owner}")
        if prices:
            doc.add_paragraph(f"业主单位：{shared_invitee}")
        doc.add_paragraph(sentence)
        doc.add_paragraph(copied)
        if prices:
            _quote_table(doc, [Decimal(p) for p in prices])
        stream = BytesIO()
        doc.save(stream)
        return _with_quote_basis(stream.getvalue()) if prices else stream.getvalue()

    c, h, _ = owner
    a_price = ["103.27", "207.38", "317.62", "402.13", "517.27", "691.41"]
    b_price = ["167.27", "231.38", "365.62", "433.13", "653.27", "797.59"]
    base, _, ids = _checked(c, h, db_sessionmaker, [
        ("甲.docx", content(old_project, owner_name, typo, a_price)),
        ("乙.docx", content(old_project, owner_name, typo, b_price, cover_table=True)),
        ("丙.docx", content(current_project, current_owner, expected, ["121.99"] * 6)),
    ], tender_bytes=content(current_project, current_owner, expected), invitees=(shared_invitee,))
    view = c.get(base + "/check").json()
    labels = {"外部项目名称", "外部业主名称", "同句同错", "分项单价小数尾数共现"}
    candidates = [i for i in view["items"] if i["rows"][0]["label"] in labels]
    assert len(candidates) == len(labels)
    new = {i["rows"][0]["label"]: i for i in candidates}
    assert new.keys() == labels
    assert all(i["bidder_ids"] == ids[:2] and i["level"] == "medium" for i in new.values())
    assert new["同句同错"]["rows"][0]["places"]["tender"][0]["excerpt"] == expected
    assert len(new["分项单价小数尾数共现"]["rows"][0]["items"]) == 5
    bidders = dict(zip(ids, BIDDERS))
    names_only = build(view | {"items": [new["外部项目名称"], new["外部业主名称"]]}, bidders)
    # 同一对的两个外部名称只形成一项核对，不据种类数量升级。
    assert [c["bidder_ids"] for c in names_only["cases"]] == [ids[:2]]
    assert names_only["cases"][0]["priority"] == "review" and not names_only["severe"]
    case = next(c for c in view["conclusion"]["cases"] if c["bidder_ids"] == ids[:2])
    assert case["priority"] == "priority"  # 两侧原文及招标对照均定位的同句同错
    assert case["bidder_ids"] == ids[:2] and case["level"] == "hint" and not case["strong_pairs"]  # 中等证据只是提示
    assert set(i["id"] for i in new.values()) <= {e["item_id"] for e in case["evidence"]}
    report = _text(c.get(base + "/report", headers=h).content)
    assert all(label in report for label in labels)
    assert expected in report and "招标文件 · " in report


def test_new_compliance_finding_and_matrix_survive_a_recheck(owner, db_sessionmaker):
    from io import BytesIO
    from docx import Document
    from app.bid.checks import _run_once
    from app.db.models import Task

    def document(text):
        doc = Document()
        doc.add_paragraph(text)
        stream = BytesIO()
        doc.save(stream)
        return stream.getvalue()

    c, h, _ = owner
    base, _, _ = _checked(c, h, db_sessionmaker, [("虚构投标文件.docx", document("投标交货期：21日历天。"))],
                          tender_bytes=document("★ 交货期不得超过20日历天。"))
    first = c.get(base + "/check", headers=h).json()
    issue = next(i for i in first["items"] if i["type"] == "delivery_max")
    cell = next(cell for cell in first["cells"] if cell["requirement_id"] == issue["requirement_id"])
    assert cell["verdict"] == "no" and issue["level"] == "veto"  # ★ 条款驱动，不满足即严重
    assert cell["locs"] and issue["rows"][0]["places"]
    assert any(entry["item_id"] == issue["id"] for entry in first["conclusion"]["severe"])
    with db_sessionmaker() as db:
        task = db.get(Task, uuid.UUID(base.rsplit("/", 1)[-1]))
        _run_once(db, task, progressive=False)
        db.commit()
    repeated = c.get(base + "/check", headers=h).json()
    assert [i["id"] for i in repeated["items"] if i["type"] == "delivery_max"] == [issue["id"]]


def test_new_compliance_checks_bid_commitments_and_performance_table():
    from datetime import date
    from app.bid import compliance, pricing

    rows = [
        ["项目名称", "合同签订日期", "合同金额（万元）"],
        ["虚构甲工程", "2024-01-01", "50.01"],
        ["虚构乙工程", "2023-12-31", "60"],
        ["虚构丙工程", "2025-01-01", "50.00"],
        ["虚构甲工程", "2024-01-01", "50.01"],
    ]
    nodes = [compliance.BidNode(f"F1-P{i}", line, 1, None, ocr_conf=0.99 if i == 3 else None)
             for i, line in enumerate(("我方承诺工期为121日历天。", "投标承诺：交货期为20工作日。",
                                      "我公司承诺质保期为2年。", "我方承诺缺陷责任期为12个月。",
                                      "类似业绩一览表"))]
    nodes.extend(compliance.BidNode(f"F1-T1-R{i}-C{j}", value, 1, None, kind="table_cell")
                 for i, row in enumerate(rows, 1) for j, value in enumerate(row, 1))
    params = {"construction_max": "120天", "delivery_max": "20日历天", "warranty_min": "24个月",
              "defect_min": "24个月", "performance_from": "2024-01-01", "performance_until": "2025-01-01",
              "performance_amount": "500100.00", "performance_count": 2}
    _, _, facts = pricing.analyze([1], {1: nodes}, None, "CNY")
    issues, verdicts = compliance.evaluate(1, nodes, facts[1], params, date(2026, 1, 1),
                                          lambda n, *_: {"loc": n.loc})
    assert {i["type"] for i in issues} == {"construction_max", "performance"}
    assert [verdicts[k][0] for k in (*compliance.TERM_LABELS, "performance")] == [
        "no", "unclear", "yes", "unclear", "no"]
    assert "1 份" in verdicts["performance"][1]
    assert {"F1-T1-R3-C2", "F1-T1-R4-C3"} <= {p["loc"] for p in verdicts["performance"][2]}


def test_new_compliance_ignores_contract_templates_and_unlabelled_tables():
    from datetime import date
    from app.bid import compliance, pricing

    nodes = [
        compliance.BidNode("F1-P0", "合同条款：工期为180天；缺陷责任期为6个月。", 1, None),
        compliance.BidNode("F1-T2-R1-C1", "项目名称", 1, None, kind="table_cell"),
        compliance.BidNode("F1-T2-R1-C2", "合同签订日期", 1, None, kind="table_cell"),
        compliance.BidNode("F1-T2-R2-C1", "虚构甲工程", 1, None, kind="table_cell"),
        compliance.BidNode("F1-T2-R2-C2", "2024-01-01", 1, None, kind="table_cell"),
    ]
    _, _, facts = pricing.analyze([1], {1: nodes}, None, "CNY")
    issues, verdicts = compliance.evaluate(
        1, nodes, facts[1], {"construction_max": "120天", "defect_min": "12个月", "performance_count": 1},
        date(2026, 1, 1), lambda n, *_: {"loc": n.loc},
    )
    assert not issues
    assert {verdicts[k][0] for k in ("construction_max", "defect_min", "performance")} == {"missing"}


def test_total_compare_low_price_and_pattern():
    """V34-B-06b：未填限价时也比较最高 / 最低；低于其余各家平均 20% 以上提示；三家总价等差、等比记线索。"""
    from app.bid import pricing
    from app.bid.compliance import BidNode

    def run(totals):
        nodes = {i: [BidNode(f"p{i}", f"投标总价：人民币 {t} 元。", i, None)] for i, t in enumerate(totals)}
        return pricing.analyze(list(nodes), nodes, None, "CNY", lambda n: {"loc": n.loc})

    analysis, clues, facts = run(["1,000,000.00", "1,100,000.00", "1,200,000.00", "700,000.00"])
    rows = analysis["bidders"]
    assert rows["2"]["mark"] == "highest" and rows["3"]["mark"] == "lowest" and rows["3"]["above_lowest"] is None
    assert (rows["0"]["vs_mean"], rows["1"]["vs_mean"], rows["3"]["vs_mean"]) == ("0.00%", "+10.00%", "-30.00%")
    assert rows["0"]["over_ceiling"] is None and "over_ceiling_max" not in rows["0"]  # 无限价不出限价字段
    assert facts[3]["low_price"]["below_pct"] == "36.36%" and facts[0]["low_price"] is None
    assert [c["ids"] for c in clues] == [(0, 1, 2)] and "相差 100,000.00" in clues[0]["title"]
    _a, clues, _f = run(["1,000,000.00", "1,030,000.00", "1,060,900.00"])
    assert len(clues) == 1 and "1.03 倍" in clues[0]["title"] and clues[0]["level"] == "medium"
    _a, clues, _f = run(["1,000,000.00", "1,030,000.00", "1,070,000.00"])
    assert not clues


def test_total_labels_fixture():
    """报价常见结构；不调用模型，金额与文本全部虚构。"""
    import json
    from decimal import Decimal
    from pathlib import Path
    from app.bid import pricing
    from app.bid.compliance import BidNode

    cases = json.loads((Path(__file__).parent / 'fixtures/bid/pricing_labels.json').read_text(encoding='utf-8'))
    for case in cases:
        nodes = [BidNode(row[2] if len(row) > 2 else f'F1-PG{row[1]}-B{i}', row[0], 1, None,
                         page=row[1], kind='table_cell' if len(row) > 2 else 'ocr_block')
                 for i, row in enumerate(case['nodes'])]
        totals = pricing.labelled_totals(nodes)
        assert {v for v, _c, _n in totals} == {Decimal(v) for v in case['totals']}, case['name']
        if 'currency' in case:
            assert {c for _v, c, _n in totals} == {case['currency']}, case['name']
        if 'row_errors' in case:
            _, findings = pricing.quote_tables(nodes)
            assert [r.locs[0] for r in findings if r.code == 'L-01'] == case['row_errors']
            assert nodes[5].text == '12000'  # 临时计算副本不改原始单价
        if 'tax' in case:  # 总价旁单独写明的含税口径与税率
            row = pricing.analyze([0], {0: nodes})[0]['bidders']['0']
            assert [row.get('tax_basis'), row.get('tax_rate')] == case['tax'], case['name']
        if case.get('separate_scopes'):
            from datetime import date
            from app.bid.compliance import evaluate
            analysis, _, facts = pricing.analyze([0], {0: nodes})
            assert facts[0]['separate_scopes'] and facts[0]['total'] is None
            assert analysis['bidders']['0']['not_compared'] == '不同范围报价，未参加比较'
            issues, verdicts = evaluate(0, nodes, facts[0], {}, date(2026,11,17), lambda n, *_: {'loc': n.loc})
            assert not any(i['type'] == 'multi_total' for i in issues), case['name']  # 范围不同不报（V35-E-02）
            assert verdicts['multi_total'][0] == 'yes' and 'ceiling' not in verdicts


def test_scanned_pages_deferred_and_added(owner, db_sessionmaker, monkeypatch):
    """投标文件的扫描页延后识别：先出本地检查，识别后补入节点并重跑检查。"""
    from app.bid import checks
    from app.parsing import ocr as ocr_mod
    calls = []
    monkeypatch.setattr(ocr_mod, "recognize", lambda img: calls.append(1) or [ocr_mod.OcrLine("扫描页上的虚构文字内容", [100, 100, 900, 160], 0.95)])
    c, h, _ = owner
    base, project, (a, b) = _checked(c, h, db_sessionmaker, [(f"投标文件{i}.pdf", scan_bid(f"FICTIONAL BID {i}")) for i in range(2)],
                                     legacy_started=True)
    assert not calls and project["check"]["ocr"] == {"done": 0, "total": 2}
    assert any("扫描页识别中 0 / 2" in n for n in c.get(base + "/check").json()["coverage"])
    initial = c.get(base + "/check").json()["conclusion"]["project_summary"]
    assert initial["state"] == "scanning" and initial["scans"] == {"done": 0, "total": 2}
    assert initial["counts"]["bid_files"] == 2  # 两份文件的文字页已经纳入
    assert [(row["file"], row["page"]) for row in initial["manual_actions"] if row["type"] == "pending_scan"] == [
        ("投标文件0.pdf", 2), ("投标文件1.pdf", 2)]
    assert {row["key"] for row in initial["checks"] if row["state"] == "insufficient"} >= {"credentials", "pricing"}
    with monkeypatch.context() as patch:
        def failed_recheck(*_args, **_kwargs):
            raise ValueError("虚构补算失败")

        patch.setattr(checks, "_run_once", failed_recheck)
        _jobs(db_sessionmaker, base, "ocr")
    failed = c.get(base + "/check").json()["conclusion"]["project_summary"]
    assert failed["state"] == "ocr_recheck_failed"
    assert failed["scans"] == initial["scans"] and failed["counts"] == initial["counts"]
    assert failed["manual_actions"] == initial["manual_actions"]
    assert c.post(base + "/check/refresh", headers=h).status_code == 200
    _jobs(db_sessionmaker, base, "ocr")
    project = c.get(base).json()
    assert len(calls) == 2 and project["check"]["ocr"] == {"done": 2, "total": 2}
    assert any("已用 OCR 识别" in w for f in project["files"] for w in f["warnings"])
    assert not any("识别中" in n for n in c.get(base + "/check").json()["coverage"])  # 重跑过检查
    final = c.get(base + "/check").json()["conclusion"]["project_summary"]
    assert final["state"] == "complete" and final["counts"]["bid_files"] == 2
    assert not any(a["type"] == "pending_scan" for a in final["manual_actions"])


def test_last_ocr_page_committed_before_first_check_publication(owner, db_sessionmaker, monkeypatch):
    from app.bid import checks
    from app.parsing import ocr
    c, h, _ = owner
    monkeypatch.setattr(ocr, "recognize", lambda _image: [ocr.OcrLine("虚构扫描文字", [100, 100, 900, 160], .95)])
    original = checks._run_once

    def overlap(db, task, *, progressive=True):
        result = original(db, task, progressive=progressive)
        if progressive:
            # 三步已提交但首检状态仍在运行，在另一会话写入末页并尝试补算。
            _jobs(db_sessionmaker, f"{ROOT}/{task.id}", "ocr")
        return result

    monkeypatch.setattr(checks, "_run_once", overlap)
    _base, project, _ids = _checked(c, h, db_sessionmaker, [("虚构扫描件.pdf", scan_bid("FICTIVE"))], legacy_started=True)
    assert project["check"]["ocr"] == {"done": 1, "total": 1}
    assert project["check"]["ocr_result"]["state"] == "final"
    assert project["check"]["ocr_result"]["included"] == {"done": 1, "total": 1}


def test_unclassified_valid_certificate_does_not_hide_an_unrelated_expiry():
    from datetime import date

    from app.bid.compliance import BidNode
    from app.bid.certificates import expired_issues

    expired = BidNode("F1-PG1-P1", "虚构凭证甲 有效期至：2025-01-01", 1, None, file_id=1, page=1)
    valid = BidNode("F2-PG1-P1", "虚构凭证乙 有效期至：2027-01-01", 2, None, file_id=2, page=1)
    honor = BidNode("F3-PG1-B1", "示范名牌", 3, None, file_id=3, page=1)
    award_date = BidNode("F3-PG1-B2", "有效期至：2024-01-01", 3, None, file_id=3, page=1)
    [result] = expired_issues("b", [expired, valid, honor, award_date], date(2026, 11, 24), [], [],
                              lambda n, a, b: {"loc": n.loc})
    assert result["rows"][0]["places"]["b"] == [{"loc": expired.loc}] and result["level"] == "hint"


def test_bid_clues_keep_bidder_evidence_and_skip_issuer_and_trade_aliases():
    from types import SimpleNamespace

    from app.bid.checks import check_contacts, check_mixed
    from app.security.crypto import encrypt_text

    names = ("云岫市自动化仪表有限公司", "青苔测试器材有限公司")
    bidders = [SimpleNamespace(id=bid, name_enc=encrypt_text(name)) for bid, name in zip("ab", names)]

    def rows(bid, lines):
        return [(bid, f"F1-PG1-B{i}", 1, line, "paragraph") for i, line in enumerate(lines, 1)]

    a = rows("a", ["强制性产品认证证书", "虚构星潭检验测试所有限公司", "电话：010-55550123"])
    b = rows("b", ["CCC认证证书", "虚构星潭检验测试所有限公司 电话：010-55550123", "自动化仪表协会理事单位"])
    assert not check_contacts(bidders, {"a": a, "b": b})
    assert not check_mixed(bidders, {"a": a, "b": b})

    for rows_, bid in ((a, "a"), (b, "b")):
        rows_.append((bid, "F1-PG1-B4", 1, "供应商联系电话：010-55550123", "paragraph"))
    [contact] = check_contacts(bidders, {"a": a, "b": b})
    assert contact["evidence"]["rows"][0]["places"]["a"][0]["loc"] == "F1-PG1-B4"
    b.append(("b", "F1-PG1-B5", 1, f"原投标人：{names[0]}（历史项目）", "paragraph"))
    mixed, = check_mixed(bidders, {"a": a, "b": b})
    assert not any(r.get("mixed_page") for r in mixed["evidence"]["rows"])
    b.append(("b", "F1-PG1-B6", 1, f"投标人：{names[0]}", "paragraph"))
    mixed, = check_mixed(bidders, {"a": a, "b": b})
    assert mixed["evidence"]["rows"][0]["places"]["b"][0]["loc"] == "F1-PG1-B6"


def test_dismiss_reopen_and_signing(owner, db_sessionmaker):
    """V35-E-01：唯一的人工操作“不是问题”可撤销，返回修改材料、重新初审后保留；签章页标为缺章即为严重问题。"""
    c, h, _ = owner
    base, _project, (a, b, x) = _checked(c, h, db_sessionmaker, [(f"投标文件{i}.docx", _with_quote_basis(bid2(i))) for i in range(3)])
    result = c.get(base + "/check").json()
    entry = next(e for e in result["conclusion"]["severe"] if e["bidder_ids"] == [x] and e["item_id"])
    out = c.put(base + "/dismissed", headers=h, json={"key": entry["id"], "dismissed": True}).json()["conclusion"]
    assert entry["id"] in {e["id"] for e in out["dismissed"]} and entry["id"] not in {e["id"] for e in out["severe"]}
    assert c.put(base + "/dismissed", headers=h, json={"key": "item:" + str(uuid.uuid4()), "dismissed": True}).status_code == 404
    for gone in ("/review", "/cells", f"/items/{entry['item_id']}", "/conclusion/sign"):  # 核实、签认已撤下
        assert c.patch(base + gone, headers=h, json={}).status_code in (404, 405)
    assert any(p["n"] >= 5 and p["cv"] for p in result["pricing"]["pairs"])  # 未构成线索的一对也给比值
    sign = result["signing"]
    assert sign and all(s["title"] for s in sign)
    s0 = sign[0]
    assert c.put(base + "/signing", headers=h, json={"file_id": s0["file_id"], "page": s0["page"], "loc": s0["loc"], "mark": "missing"}).status_code == 200
    signs = [{k: s[k] for k in ("file_id", "page", "loc")} for s in sign[1:]]
    bad = c.post(base + "/signing/batch", headers=h, json={"signing": signs + [{"file_id": str(uuid.uuid4()), "page": 1}], "mark": "stamped"})
    assert bad.status_code == 404
    if signs:
        out = c.post(base + "/signing/batch", headers=h, json={"signing": signs, "mark": "stamped"}).json()
        assert all(out["marks"][f"{s['file_id']}:{s['page'] if s['page'] is not None else s['loc']}"] == "stamped" for s in signs)
    now = c.get(base + "/check").json()["conclusion"]
    assert any(e["id"].startswith("sign:") and e["bidder_ids"] == [s0["bidder_id"]] for e in now["severe"])

    assert c.post(base + "/reopen", headers=h).json()["stage"] == "ready"
    assert c.post(base + "/check", headers=h).json()["stage"] == "checking"
    _jobs(db_sessionmaker, base, "check")
    again = c.get(base + "/check").json()
    assert entry["id"] in {e["id"] for e in again["conclusion"]["dismissed"]}
    assert next(s for s in again["signing"] if s["loc"] == s0["loc"])["mark"] == "missing"
    restored = c.put(base + "/dismissed", headers=h, json={"key": entry["id"], "dismissed": False}).json()["conclusion"]
    assert entry["id"] in {e["id"] for e in restored["severe"]}
    other = c.post(ROOT, headers=h, json=BODY).json()["id"]  # 别的项目 409（未初审），不泄露本项目的事项
    assert c.put(f"{ROOT}/{other}/dismissed", headers=h, json={"key": entry["id"], "dismissed": True}).status_code == 409


def test_template_words_not_names_scanned_signing_titles_and_short_names():
    """V34-B-08c：范本句中的词不当联系人；扫描页页首“报价单”进签章页速览；简称取字号。虚构文字。"""
    from types import SimpleNamespace

    from app.bid.checks import contacts_in
    from app.bid.conclusion import short_names
    from app.bid.results import signing_pages
    assert not [c for c in contacts_in("根据此函，签字代表 宣布同意如下：") if c[0] == "PERSON"]
    assert [c[2] for c in contacts_in("授权代表：周示例 电话：010-12345678") if c[0] == "PERSON"] == ["周示例"]
    b = SimpleNamespace(id=uuid.uuid4())
    nodes = {b.id: [("f", "F3-PG2-B1", 2, "六、报价单", "ocr_block", 0.99), ("f", "F3-PG2-B2", 2, "致：虚构采购人", "ocr_block", 0.99),
                    ("f", "F3-PG5-B9", 5, "附：报价单", "ocr_block", 0.99)]}
    assert [(s["page"], s["title"]) for s in signing_pages([b], nodes)] == [(2, "报价单")]  # 页中提及不算
    names = short_names({1: "虚构示例（杭州）泵业科技有限公司", 2: "浙江样例科技股份有限公司", 3: "山东省演示安全生产技术中心"})
    assert names == {1: "虚构示例", 2: "样例", 3: "演示"}


def test_similar_skips_boilerplate_fixed_names_and_own_repeats():
    """V35-E-02 问题 2、10：审计报告标准意见等公共来源文字不报；招标人、项目名称比对前去掉；同一家多份文件里的重复只算一处。"""
    from app.bid import similar
    audit = ["我们按照中国注册会计师审计准则的规定执行了审计工作，审计报告中的责任部分进一步阐述了我们的责任。",
             "我们相信，我们获取的审计证据是充分、适当的，为发表审计意见提供了基础，并保持职业怀疑。",
             "管理层负责按照企业会计准则的规定编制财务报表，使其实现公允反映，并设计执行必要的内部控制。",
             "我们的目标是对财务报表整体是否不存在由于舞弊或错误导致的重大错报获取合理保证并出具报告。",
             "按照中国注册会计师职业道德守则，我们独立于被审计单位，并履行了职业道德方面的其他责任。",
             "在编制财务报表时，管理层负责评估被审计单位的持续经营能力，披露与持续经营相关的事项。"]
    a, b = uuid.uuid4(), uuid.uuid4()
    nodes = {x: [("f", f"F{k}-PG9-B{i}", 9, t, "ocr_block") for i, t in enumerate(audit)] for k, x in ((1, a), (2, b))}
    assert similar.find([a, b], nodes, [])[0] == []
    bid_templates = [
        "产品标准和技术要求 GB/T 9000-2099、GB/T 9001-2099",
        "本产品符合《强制性产品认证实施规则示范设备》的有关要求，特发此证。",
        "附：法定代表人身份证复印件及代理人身份证复印件。",
        "（2）法定代表人（单位负责人）身份证明或授权委托书；",
        "支架采用吸水率低的陶瓷材料，在潮湿环境下保持良好的绝缘性。",
    ]
    nodes = {x: [("f", f"F{k}-PG1-B{i}", 1, t, "paragraph") for i, t in enumerate(bid_templates)]
             for k, x in ((1, a), (2, b))}
    assert similar.find([a, b], nodes, [])[0] == []
    # 两家都照填项目名称与招标人名称的承诺句：去掉名称后不足 20 字，不比
    tender = [("t", "F9-P1", None, "项目名称：虚构松青示范仪器更新改造采购项目", "paragraph"),
              ("t", "F9-P2", None, "招标人：虚构松青示范检测中心有限公司", "paragraph")]
    promise = "我方响应虚构松青示范仪器更新改造采购项目并向虚构松青示范检测中心有限公司承诺第{}项按期供货。"
    nodes = {x: [("f", f"F{k}-P{i}", None, promise.format(n), "paragraph") for i, n in enumerate("一二三四五六")]
             for k, x in ((1, a), (2, b))}
    assert similar.find([a, b], nodes, tender)[0] == []
    # 自写方案在本家两份文件各出现一次，只算一处：相同句仍只有 1 处
    own = "本公司在示范区设立常驻服务站，配置专用检测车辆和备件库，接报后两小时内到场处理并留存维修记录。"
    nodes = {a: [("f1", "F1-P1", None, own, "paragraph"), ("f2", "F2-P1", None, own, "paragraph")],
             b: [("f3", "F3-P1", None, own, "paragraph")]}
    items, stats = similar.find([a, b], nodes, [])
    assert stats["sentences"] == 2 and items == []  # 单句 40 余字，不足 80 字的长段，也不够 5 处相同句


def test_scanner_app_watermark_not_image_clue():
    """扫描全能王等 App 每页叠的 logo / 二维码不算相同图片；同一文件只在一页出现的图片照常比对。"""
    from types import SimpleNamespace as NS

    from app.bid.checks import _scanner_marks
    files = {1: NS(id=1, bidder_id="a", page_count=4, parser_version=1, meta_enc=None),
             2: NS(id=2, bidder_id="b", page_count=4, parser_version=1, meta_enc=None)}
    rows = [NS(file_id=f, page=p, sha256="logo") for f in (1, 2) for p in range(1, 5)]
    rows += [NS(file_id=f, page=2, sha256="seal") for f in (1, 2)]
    nodes = {"a": [(1, "F1-PG1", 1, "3亿人都在用的扫描App", "paragraph")],
             "b": [(2, "F2-PG1", 1, "CamScanner", "paragraph")]}
    assert _scanner_marks(rows, files, nodes) == {(1, "logo"), (2, "logo")}
    assert _scanner_marks(rows, files, {}) == set()  # 没有扫描 App 标记：每页重复的抬头标识仍比对


def test_app_watermark_text_dropped_at_parse():
    """扫描 App 水印整块丢掉；正文里提到 App 名称的句子保留。"""
    from app.parsing.model import is_app_watermark
    assert all(map(is_app_watermark, ["3亿人都在用的扫描App", "CS 扫描全能王", "由 扫描全能王 扫描创建"]))
    assert not is_app_watermark("本合同扫描件由扫描全能王生成，以原件为准。")

def test_old_fragment_read_as_unverified_without_hiding_proven_difference():
    from app.bid.results import _project_legacy_uppercase
    def issue(bid, basis=None):
        row={"label":"位置", "value":"大写金额“拾”= 10.00，相邻的小写金额 12,300.00", "places":{bid:[{"loc":"F1-PG2-B3"}]}}
        if basis: row["comparison_basis"]=basis
        return dict(type="uppercase", source="local", bidder_ids=[bid], rows=[row], title="旧标题", level="general")
    def cell(bid):
        return dict(source="local", verdict="no", bidder_id=bid, reason="1 处大写与小写金额不一致")
    view={"items":[issue("a"),issue("b"),issue("b","complete")],"cells":[cell("a"),cell("b")]}
    _project_legacy_uppercase(view)
    assert [r["level"] for r in view["items"]] == ["hint","hint","general"]
    assert [c["verdict"] for c in view["cells"]] == ["unclear","no"]
    assert view["items"][0]["rows"][0]["places"]["a"][0]["loc"] == "F1-PG2-B3"
    assert "10.00" not in view["items"][0]["rows"][0]["value"]


@pytest.mark.parametrize("limits", [(30, 20), (20, 30)])
def test_prd_d01_each_term_requirement_is_compared_in_own_order(owner, db_sessionmaker, limits):
    from io import BytesIO
    from docx import Document

    def document(*lines):
        doc = Document()
        for line in lines:
            doc.add_paragraph(line)
        stream = BytesIO()
        doc.save(stream)
        return stream.getvalue()

    c, h, _ = owner
    base, _, _ = _checked(c, h, db_sessionmaker, [("虚构投标.docx", document("投标交货期：25日历天。"))],
                          tender_bytes=document(*(f"★ 交货期不得超过{limit}日历天。" for limit in limits)))
    result = c.get(base + "/check", headers=h).json()
    reqs = {r["id"]: r for r in result["requirements"]}
    cells = {reqs[cell["requirement_id"]]["text"]: cell for cell in result["cells"] if cell["requirement_id"] in reqs}
    assert next(cell for text, cell in cells.items() if "30" in text)["verdict"] == "yes"
    failed = next(cell for text, cell in cells.items() if "20" in text)
    assert failed["verdict"] == "no" and failed["locs"]
    issues = [item for item in result["items"] if item["type"] == "delivery_max"]
    assert len(issues) == 1 and issues[0]["requirement_id"] == failed["requirement_id"]


def test_prd_d01_cross_file_threshold_conflict_is_not_inferred_from_file_order(owner, db_sessionmaker):
    """同一责任对象跨文件阈值无适用依据；同文件、同值、不同责任对象和标段对照。"""
    import json
    from types import SimpleNamespace
    from app.bid import requirements as R
    from app.security import crypto

    def entry(rid, file, text, kind, param, *, scope=None):
        ref = {"file_id": file, "loc": rid}
        if scope:
            ref["scope"] = scope
        return SimpleNamespace(id=rid, text_enc=crypto.encrypt_text(text), locs=[ref]), kind, param

    def term(rid, file, days, **kw):
        return entry(rid, file, f"交货期不得超过{days}日历天。", "delivery_max", {"delivery_max": f"{days}天"}, **kw)

    def conflicts(*rows):
        locs = {(r.locs[0]["file_id"], r.locs[0]["loc"]): r.locs[0].get("scope", "") for r, _, _ in rows}
        return R.conflicting_parameter_sources(rows, locs)

    a, b = term("a", "f1", 30), term("b", "f2", 20)
    assert conflicts(a, b) == conflicts(b, a) == {"a", "b"}
    assert not conflicts(a, term("b", "f1", 20))
    assert not conflicts(a, term("b", "f2", 30))
    assert not conflicts(term("a", "f1", 30, scope="lot_a"), term("b", "f2", 20, scope="lot_b"))
    other = entry("b", "f2", "交货期不得超过20日历天。仅用于备用设备。", "delivery_max", {"delivery_max": "20天"})
    assert not conflicts(a, other)
    performance_a = entry("p1", "f1", "类似业绩至少2份，单项合同金额不低于人民币50万元。", "performance", {"performance_count": 2, "performance_amount": "500000.00"})
    performance_b = entry("p2", "f2", "类似业绩至少3份，单项合同金额不低于人民币50万元。", "performance", {"performance_count": 3, "performance_amount": "500000.00"})
    assert conflicts(performance_a, performance_b) == {"p1", "p2"}

    # 新增来源的纯合并计划：保留人工停用/填写的旧行，不让旧选择覆盖源自新文件的要求。
    def existing(rid, *, enabled=True, param_enc=None, method="local", text="交货期不得超过30日历天。"):
        return SimpleNamespace(id=rid, enabled=enabled, param_enc=param_enc, method=method, source="marked",
                               group="substantive", text_enc=crypto.encrypt_text(text),
                               locs=[{"file_id": "old", "loc": rid, "start": 0, "end": 20}])
    new_hit = R.Hit("substantive", "交货期不得超过30日历天。", [{"file_id": "new", "loc": "N1", "start": 0, "end": 20}], True, False)
    untouched = existing("old1")
    updates, inserts = R.plan_added_rules([untouched], [new_hit], "local_only")
    assert updates == {"old1": new_hit.locs} and not inserts and untouched.locs[0]["file_id"] == "old"
    for changed in (existing("old1", enabled=False), existing("old1", param_enc=b"edited"),
                    existing("old1", method="manual"), existing("old1", text="交货期不得超过25日历天。")):
        updates, inserts = R.plan_added_rules([changed], [new_hit], "local_only")
        assert not updates and len(inserts) == 1 and inserts[0].locs == new_hit.locs and changed.locs[0]["file_id"] == "old"
    same_source = R.Hit(new_hit.group, new_hit.text, untouched.locs, True, False)
    assert R.plan_added_rules([untouched], [same_source], "local_only") == ({}, [])

    c, h, _ = owner
    base = ROOT + "/" + c.post(ROOT, headers=h, json=BODY).json()["id"]
    # 无标题补遗，不能仅根据它在上传顺序中居后即断言优先。
    clauses = lambda: [r for r in c.get(base + "/requirements", headers=h).json()["items"] if "交货期" in r["text"]]
    original_id = None
    for file, days in (("虚构招标正文.docx", 30), ("虚构补遗.docx", 20)):
        assert c.post(base + "/files", headers=h, files={"files": (file, _summary_doc(f"★ 交货期不得超过{days}日历天。"))}).status_code == 200
        drain(db_sessionmaker, base)
        if days == 30:
            [original] = clauses()
            original_id = original["id"]
        else:
            current = clauses()
            assert len(current) == 2 and next(r for r in current if "30" in r["text"])["id"] == original_id
            assert len({r["locs"][0]["file_id"] for r in current}) == 2
    assert c.post(base + "/files", headers=h, files={"files": ("虚构投标.docx", _summary_doc("投标交货期：25日历天。"))},
                  data={"groups": json.dumps([BIDDERS[0]], ensure_ascii=False)}).status_code == 200
    drain(db_sessionmaker, base)
    assert c.post(base + "/confirm", headers=h).json()["stage"] == "ready"
    assert c.post(base + "/check", headers=h).json()["stage"] == "checking"
    _jobs(db_sessionmaker, base, "check")
    result = c.get(base + "/check", headers=h).json()
    ids = {r["id"] for r in result["requirements"] if "交货期" in r["text"]}
    cells = [r for r in result["cells"] if r["requirement_id"] in ids]
    assert len(cells) == 2 and all(r["verdict"] == "unclear" and "不同招标文件" in r["reason"] for r in cells)
    assert not any(i["type"] == "delivery_max" for i in result["items"])
    # 原同源结论验完后再补传文字完全等价的第三份材料，保留编号、合并新出处，不重复造行。
    assert c.post(base + "/reopen", headers=h).status_code == 200
    assert c.post(base + "/files", headers=h, files={"files": ("虚构同义补充.docx", _summary_doc("★ 交货期不得超过30日历天。"))}).status_code == 200
    drain(db_sessionmaker, base)
    current = clauses()
    assert len(current) == 2
    row = next(r for r in current if "30" in r["text"])
    assert row["id"] == original_id and len({loc["file_id"] for loc in row["locs"]}) == 2
    assert c.get(base, headers=h).json()["stage"] == "preparing"
    drain(db_sessionmaker, base)
    assert clauses() == current  # 同源重复读取不会重复添加出处或要求
