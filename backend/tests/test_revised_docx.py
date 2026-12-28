"""DOCX 原生修订版服务端引擎与接口测试（V39-D-01）。"""
import io
import json
from zipfile import ZipFile

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from sqlalchemy import delete, select

from app.db.models import AuditLog, DocNode, Finding, RedactionMap, ReviewRun, Role, Task, TaskFile, UserRole
from app.export import revised_docx
from app.export.annotated_docx import _parts, safe_xml
from app.parsing.docx import parse_docx
from app.security import crypto
from app.tasks import storage
from tests.review_support import env, ready_task  # noqa: F401

pytestmark = pytest.mark.usefixtures("env")
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _build_contract_docx() -> bytes:
    """构造覆盖单 run、跨 run、同段多条、表格、重复句、超链接、域、已有修订的虚构合同。"""
    doc = Document()

    # P1: 单 run + 同段多条无冲突 + 冲突测试
    p1 = doc.add_paragraph()
    r1 = p1.add_run("甲方应于签约后七日内支付首期货款，逾期每日按千分之一支付违约金。")
    r1.bold = True

    # P2: 跨 run（含格式继承验证）
    p2 = doc.add_paragraph()
    r2a = p2.add_run("星河虚构公司")
    r2a.bold = True
    r2b = p2.add_run("应按期交付全部标的物。")
    r2b.italic = True

    # P3: 重复句（用于测试不唯一拒止）
    doc.add_paragraph("本条款适用通用标准；本条款适用通用标准。")

    # P4: 含超链接
    p4 = doc.add_paragraph()
    p4.add_run("详情见 ")
    hl = OxmlElement("w:hyperlink")
    hl_r = OxmlElement("w:r")
    hl_t = OxmlElement("w:t")
    hl_t.text = "官网条款说明"
    hl_r.append(hl_t)
    hl.append(hl_r)
    p4._p.append(hl)
    p4.add_run(" 内容。")

    # P5: 含已有修订 <w:ins> 与复杂域
    p5 = doc.add_paragraph()
    p5.add_run("已有修订前缀：")
    old_ins = OxmlElement("w:ins")
    old_ins.set(qn("w:id"), "42")
    old_ins.set(qn("w:author"), "法务甲")
    old_r = OxmlElement("w:r")
    old_t = OxmlElement("w:t")
    old_t.text = "历史新增条款"
    old_r.append(old_t)
    old_ins.append(old_r)
    p5._p.append(old_ins)
    p5.add_run("；域内容：")
    for kind in ("begin", "separate", "end"):
        fr = OxmlElement("w:r")
        fc = OxmlElement("w:fldChar")
        fc.set(qn("w:fldCharType"), kind)
        fr.append(fc)
        p5._p.append(fr)
        if kind == "begin":
            ir = OxmlElement("w:r")
            it = OxmlElement("w:instrText")
            it.text = " PAGE "
            ir.append(it)
            p5._p.append(ir)
        elif kind == "separate":
            vr = OxmlElement("w:r")
            vt = OxmlElement("w:t")
            vt.text = "第1页"
            vr.append(vt)
            p5._p.append(vr)

    # 表格单元格
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "验收标准"
    table.cell(0, 1).text = "货到三日内验收完毕。"

    stream = io.BytesIO()
    doc.save(stream)
    return stream.getvalue()


@pytest.fixture
def rev_case(make_user, db_sessionmaker, request):
    user = make_user("revised-owner")
    data = _build_contract_docx()
    if getattr(request, "param", None) == "W01":
        data = _b01_complex_docx(data)
    parsed = parse_docx(data, 1)
    nodes_by_text = {n.text: n.loc for n in parsed.nodes}
    cell_loc = next(n.loc for n in parsed.nodes if "货到三日内验收完毕" in n.text)

    with db_sessionmaker() as db:
        task = Task(owner_id=user.id, title="虚构采购合同", stance="purchase", source="incoming", policy="ai", status="reviewed")
        db.add(task)
        db.flush()
        key, digest = storage.save_original(data)
        file = TaskFile(
            task_id=task.id, seq=1, is_main=True, original_name="虚构采购合同.docx", ext="docx",
            size_bytes=len(data), sha256=digest, storage_key=key,
        )
        db.add(file)
        db.flush()
        for n in parsed.nodes:
            db.add(DocNode(
                task_id=task.id, file_id=file.id, loc=n.loc, ord=n.ord, kind=n.kind, part=n.part,
                text_enc=crypto.encrypt_text(n.text),
            ))
        db.add(RedactionMap(
            task_id=task.id,
            map_enc=crypto.encrypt_text(json.dumps({"[客户_A]": "星河虚构公司"})),
        ))
        # B05 之后历史轮不能从当前任务对照表补入缺失证据。此虚构已完成轮
        # 本来就代表有明确选材、已冻结还原证据的正常成功审核。
        from app.redaction.engine import map_snapshot
        run = ReviewRun(
            task_id=task.id, run_no=1, status="completed", stance="purchase", source="incoming",
            main_doc_type="contract", created_by=user.id,
            file_ids=[str(file.id)], map_enc=map_snapshot(db, task.id, "[客户_A]应按期交付"),
        )
        db.add(run)
        db.flush()

        original_by_loc = {n.loc: n.text for n in parsed.nodes}

        def add_finding(seq, loc, quote_orig, suggested, *, cite_status="verified", missing=False,
                        handling="adopted", discussed=None, use_discussed=False):
            f = Finding(
                task_id=task.id, run_id=run.id, seq=seq, title=f"问题{seq}", category="legal",
                severity="high", locs=[loc] if loc else [], missing=missing, cite_status=cite_status,
                quote_model=quote_orig, quote_orig_enc=crypto.encrypt_text(quote_orig) if quote_orig else None,
                quote_snapshot_enc=(crypto.encrypt_text(original_by_loc[loc])
                                    if cite_status == "verified" and loc in original_by_loc else None),
                problem="风险说明", suggestion="修改建议", suggested_text=suggested,
                discussed_text=discussed, use_discussed=use_discussed,
                basis="虚构依据", handling_status=handling,
            )
            db.add(f)
            db.flush()
            return f.id

        f_ids = {
            # P1 无冲突两条（同段倒序）
            "p1_first": add_finding(1, "F1-P1", "七日内支付首期货款", "十五个工作日内支付首期货款"),
            "p1_second": add_finding(2, "F1-P1", "千分之一支付违约金", "万分之五支付违约金"),
            # P1 与 p1_first 字符跨度重叠的冲突项
            "p1_conflict": add_finding(3, "F1-P1", "签约后七日内支付", "签约并收到发票后十日内支付", handling="pending"),
            # P2 跨 run + 使用讨论修改稿优先
            "p2_cross_run": add_finding(
                4, "F1-P2", "星河虚构公司应按期交付", "[客户_A]应按期分批交付",
                discussed="[客户_A]应按约定进度交付", use_discussed=True,
            ),
            # 表格单元格
            "table_cell": add_finding(5, cell_loc, "货到三日内验收完毕", "货到十个工作日内验收完毕"),
            # 缺失条款
            "missing": add_finding(6, "F1-P1", None, "补充不可抗力条款", missing=True, cite_status="missing"),
            # 未核验引用
            "unverified": add_finding(7, "F1-P1", "首期货款", "第一期货款", cite_status="unverified"),
            # 重复出现不唯一
            "duplicate": add_finding(8, "F1-P3", "本条款适用通用标准", "本条款适用国家标准"),
            # 超链接内
            "hyperlink": add_finding(9, "F1-P4", "官网条款说明", "附件条款说明"),
            # 已有修订内
            "existing_ins": add_finding(10, "F1-P5", "历史新增条款", "修改后的历史条款"),
            # 复杂域内
            "field": add_finding(11, "F1-P5", "第1页", "首页"),
            # 多段换行
            "multiline": add_finding(12, "F1-P2", "全部标的物。", "第一批标的物。\n第二批标的物。"),
            # 未还原代号 marks
            "unresolved_marks": add_finding(13, "F1-P2", "全部标的物。", "[客户_C]指定的全部标的物。"),
        }
        db.commit()
    return user, task.id, run.id, file.id, digest, data, f_ids


def test_preview_reasons_and_conflicts(rev_case, login, db_sessionmaker):
    user, tid, rid, _, digest, _, f_ids = rev_case
    # 新稿的任务映射改变后，旧轮跨 run 原句的复原仍须与其冻结证据一致。
    with db_sessionmaker() as db:
        mapping = db.scalar(select(RedactionMap).where(RedactionMap.task_id == tid))
        mapping.map_enc = crypto.encrypt_text(json.dumps({"[客户_A]": "另一虚构主体"}))
        db.commit()
    client, csrf = login(user.username)
    headers = {"X-CSRF-Token": csrf}
    resp = client.post(f"/api/v1/runs/{rid}/revisions/preview", json={"file_seq": 1}, headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["file_sha256"] == digest
    assert body["output_filename"].endswith(".docx")
    by_id = {item["finding_id"]: item for item in body["items"]}

    # 可应用项
    for key in ("p1_first", "p1_second", "p1_conflict", "p2_cross_run", "table_cell"):
        assert by_id[str(f_ids[key])]["applicable"] is True, key

    # 讨论修改稿优先
    assert by_id[str(f_ids["p2_cross_run"])]["text_source"] == "discussed"
    assert by_id[str(f_ids["p2_cross_run"])]["replacement"] == "星河虚构公司应按约定进度交付"

    # 重叠冲突识别
    assert str(f_ids["p1_conflict"]) in by_id[str(f_ids["p1_first"])]["conflict_with"]
    assert str(f_ids["p1_first"]) in by_id[str(f_ids["p1_conflict"])]["conflict_with"]
    assert len(body["conflicts"]) >= 1

    # 各类确定性拒止原因码
    expected_reasons = {
        "missing": "MISSING_CLAUSE",
        "unverified": "UNVERIFIED_CITE",
        "duplicate": "ANCHOR_NOT_PRECISE",
        "hyperlink": "ANCHOR_NOT_PRECISE",
        "existing_ins": "ANCHOR_NOT_PRECISE",
        "field": "ANCHOR_NOT_PRECISE",
        "multiline": "MULTILINE_REPLACEMENT",
        "unresolved_marks": "UNRESOLVED_MARKS",
    }
    for key, code in expected_reasons.items():
        item = by_id[str(f_ids[key])]
        assert item["applicable"] is False, key
        assert item["reason_code"] == code, (key, item["reason_code"])

    # 未还原 marks 支持人工修订 override 复检
    assert by_id[str(f_ids["unresolved_marks"])]["editable_for_marks"] is True
    # 若人工修订仍残留未还原代号，继续拒止
    r_bad = client.post(
        f"/api/v1/runs/{rid}/revisions/preview",
        json={"file_seq": 1, "finding_ids": [str(f_ids["unresolved_marks"])],
              "overrides": {str(f_ids["unresolved_marks"]): "[客户_D]指定的标的物。"}},
        headers=headers,
    )
    assert r_bad.status_code == 200
    assert r_bad.json()["items"][0]["reason_code"] == "UNRESOLVED_MARKS"
    # 核对修正为真实文本后放行
    r_ok = client.post(
        f"/api/v1/runs/{rid}/revisions/preview",
        json={"file_seq": 1, "finding_ids": [str(f_ids["unresolved_marks"])],
              "overrides": {str(f_ids["unresolved_marks"]): "买方指定的全部标的物。"}},
        headers=headers,
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["items"][0]["applicable"] is True
    assert r_ok.json()["items"][0]["text_source"] == "override"


def test_generate_single_cross_run_same_para_table_and_dual_state(rev_case, login, db_sessionmaker):
    user, _, rid, fid, digest, original, f_ids = rev_case
    client, csrf = login(user.username)

    resp = client.post(
        f"/api/v1/runs/{rid}/revisions/generate",
        headers={"X-CSRF-Token": csrf},
        json={
            "file_seq": 1,
            "file_sha256": digest,
            "items": [
                {"finding_id": str(f_ids["p1_first"])},
                {"finding_id": str(f_ids["p1_second"])},
                {"finding_id": str(f_ids["p2_cross_run"])},
                {"finding_id": str(f_ids["table_cell"])},
                {"finding_id": str(f_ids["missing"])},  # 不可应用项被安全跳过计入 X-SI-Skipped
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["X-SI-Applied"] == "4"
    assert resp.headers["X-SI-Skipped"] == "1"
    assert "filename*=UTF-8''" in resp.headers["content-disposition"]

    result = resp.content
    # 原件在存储层完全未变
    with db_sessionmaker() as db:
        assert storage.load_original(db.get(TaskFile, fid).storage_key) == original

    # 除 word/document.xml 外其余 ZIP 部件逐字节一致
    before_parts, after_parts = _parts(original), _parts(result)
    assert set(before_parts) == set(after_parts)
    for name, value in before_parts.items():
        if name != "word/document.xml":
            assert after_parts[name] == value, name

    # 检查标准 <w:del> / <w:ins> 属性、全局唯一 w:id、继承 w:rPr（加粗）
    root = safe_xml(after_parts["word/document.xml"])
    new_dels = [el for el in root.iter(_W + "del") if el.get(_W + "author") == "商衡SI"]
    new_ins = [el for el in root.iter(_W + "ins") if el.get(_W + "author") == "商衡SI"]
    assert len(new_dels) == 4
    assert len(new_ins) == 4

    all_ids = [int(el.get(_W + "id")) for el in new_dels + new_ins]
    assert len(set(all_ids)) == 8
    assert min(all_ids) > 42  # 避开文档中已有的 w:id="42"

    # P1 与 P2 的 <w:ins> 继承了首删 run 的加粗 w:b
    bold_ins = [el for el in new_ins if el.find(f".//{_W}rPr/{_W}b") is not None]
    assert len(bold_ins) >= 3  # P1 两条 + P2 跨 run 一条

    # 接受全部新增修订后文本验证
    del_ids = {el.get(_W + "id") for el in new_dels}
    ins_ids = {el.get(_W + "id") for el in new_ins}
    accepted = revised_docx._doc_text_state(root, accept=True, new_del_ids=del_ids, new_ins_ids=ins_ids)
    assert "甲方应于签约后十五个工作日内支付首期货款，逾期每日按万分之五支付违约金。" in accepted
    assert "星河虚构公司应按约定进度交付全部标的物。" in accepted
    assert "货到十个工作日内验收完毕。" in accepted
    assert "历史新增条款" in accepted  # 原有历史修订完好

    # 审计仅记计数与原因类型，不记原文
    with db_sessionmaker() as db:
        row = db.scalar(select(AuditLog).where(AuditLog.action == "export_revised"))
        assert row is not None
        assert row.target_id == str(rid)
        assert row.detail == {
            "run_no": 1,
            "file_seq": 1,
            "applied": 4,
            "skipped": 1,
            "skip_reasons": {"MISSING_CLAUSE": 1},
        }


def test_conflict_override_security_and_validation_guard(rev_case, make_user, login, db_sessionmaker, monkeypatch):
    user, _, rid, _, digest, _, f_ids = rev_case

    # 1. 越权（即使管理员）一律 404
    make_user("other-admin", role="admin")
    other_client, other_csrf = login("other-admin")
    assert other_client.post(f"/api/v1/runs/{rid}/revisions/preview", json={"file_seq": 1}, headers={"X-CSRF-Token": other_csrf}).status_code == 404
    assert other_client.post(
        f"/api/v1/runs/{rid}/revisions/generate",
        json={"file_seq": 1, "file_sha256": digest, "items": [{"finding_id": str(f_ids["p1_first"])}]},
        headers={"X-CSRF-Token": other_csrf},
    ).status_code == 404

    # 2. 无 use.export 权限返回 403
    no_exp_user = make_user("no-export-user", role="user")
    with db_sessionmaker() as db:
        no_export_role = Role(name="no-export-role", permissions=["use.review"])
        db.add(no_export_role)
        db.flush()
        db.execute(delete(UserRole).where(UserRole.user_id == no_exp_user.id))
        db.add(UserRole(user_id=no_exp_user.id, role_id=no_export_role.id))
        db.commit()
    no_exp_client, no_exp_csrf = login(no_exp_user.username)
    assert no_exp_client.post(f"/api/v1/runs/{rid}/revisions/preview", json={"file_seq": 1}, headers={"X-CSRF-Token": no_exp_csrf}).status_code == 403

    client, csrf = login(user.username)
    headers = {"X-CSRF-Token": csrf}

    # 3. file_sha256 不一致返回 409
    r_sha = client.post(
        f"/api/v1/runs/{rid}/revisions/generate",
        json={"file_seq": 1, "file_sha256": "0" * 64, "items": [{"finding_id": str(f_ids["p1_first"])}]},
        headers=headers,
    )
    assert r_sha.status_code == 409
    assert r_sha.json()["code"] == "FILE_SHA256_MISMATCH"

    # 4. 选中重叠冲突项返回 409 REVISION_CONFLICT
    r_conf = client.post(
        f"/api/v1/runs/{rid}/revisions/generate",
        json={
            "file_seq": 1,
            "file_sha256": digest,
            "items": [
                {"finding_id": str(f_ids["p1_first"])},
                {"finding_id": str(f_ids["p1_conflict"])},
            ],
        },
        headers=headers,
    )
    assert r_conf.status_code == 409
    assert r_conf.json()["code"] == "REVISION_CONFLICT"

    # 4.5 跨 run / 不存在的 finding_id 返回 404
    r_missing_f = client.post(
        f"/api/v1/runs/{rid}/revisions/generate",
        json={
            "file_seq": 1,
            "file_sha256": digest,
            "items": [{"finding_id": "00000000-0000-0000-0000-000000000099"}],
        },
        headers=headers,
    )
    assert r_missing_f.status_code == 404

    # 5. 双态校验失败必须 500 拦截，绝不输出受损文件
    def boom(*args, **kwargs):
        raise revised_docx.RevisionValidationError("REJECT_MISMATCH")

    monkeypatch.setattr(revised_docx, "validate_revised", boom)
    r_500 = client.post(
        f"/api/v1/runs/{rid}/revisions/generate",
        json={"file_seq": 1, "file_sha256": digest, "items": [{"finding_id": str(f_ids["p1_first"])}]},
        headers=headers,
    )
    assert r_500.status_code == 500
    assert r_500.json()["code"] == "REVISED_VALIDATION_FAILED"


def test_adopted_draft_only_applies_reviewed_set_to_new_file(rev_case, login, db_sessionmaker):
    """采纳两处后撤销一处、忽略另一处；保存清稿与留痕稿，旧修订都不被接受。"""
    user, _, rid, fid, digest, original, ids = rev_case
    client, csrf = login(user.username)
    headers = {"X-CSRF-Token": csrf}
    prefix = f"/api/v1/runs/{rid}/revisions"
    with db_sessionmaker() as db:
        for f in db.scalars(select(Finding).where(Finding.run_id == rid)):
            f.handling_status = "pending"
        db.commit()

    def handling(key, state):
        r = client.patch(f"/api/v1/findings/{ids[key]}", headers=headers, json={"handling_status": state})
        assert r.status_code == 200, r.text

    def snapshots():
        r = client.post(prefix + "/preview", headers=headers, json={"file_seq": 1})
        assert r.status_code == 200
        return {it["finding_id"]: it["preview_token"] for it in r.json()["items"]}

    def generate(mode, keys, tokens, skip=False):
        return client.post(prefix + "/generate", headers=headers, json={
            "draft_mode": mode, "file_seq": 1, "file_sha256": digest, "skip_blocked_adoptions": skip,
            "items": [{"finding_id": str(ids[k]), "preview_token": tokens[str(ids[k])]} for k in keys],
        })

    tokens = snapshots()
    handling("p1_first", "adopted")
    handling("table_cell", "adopted")
    handling("p1_second", "ignored")
    handling("table_cell", "pending")
    key = "p1_first"
    for mode in ("clean", "tracked"):
        out = generate(mode, [key], tokens)
        assert out.status_code == 200, out.text[:200] if out.status_code != 200 else ""
        assert out.headers["X-SI-Applied"] == "1" and out.headers["X-SI-Skipped"] == "0"
        before, after = _parts(original), _parts(out.content)
        assert {k:v for k,v in after.items() if k != "word/document.xml"} == {k:v for k,v in before.items() if k != "word/document.xml"}
        root = safe_xml(after["word/document.xml"])
        history = list(root.iter(_W + "ins"))
        assert any(el.get(_W + "id") == "42" and el.get(_W + "author") == "法务甲" for el in history)
        assert len(history) == (1 if mode == "clean" else 2)
        if mode == "clean":
            doc = Document(io.BytesIO(out.content))
            assert doc.paragraphs[0].text == "甲方应于签约后十五个工作日内支付首期货款，逾期每日按千分之一支付违约金。"
            assert doc.tables[0].cell(0, 1).text == "货到三日内验收完毕。"
            assert not list(root.iter(_W + "del"))
    with db_sessionmaker() as db:
        assert storage.load_original(db.get(TaskFile, fid).storage_key) == original
        db.get(Finding, ids[key]).suggested_text = "改为新的付款期限"
        db.commit()
    assert generate("clean", [key], tokens).json()["code"] == "DRAFT_CHANGED"
    handling("duplicate", "adopted")
    assert generate("clean", [key], snapshots()).json()["code"] == "DRAFT_CHANGED"
    assert generate("clean", [key, "duplicate"], snapshots()).json()["code"] == "ANCHOR_NOT_PRECISE"
    # 混合采纳：一条精确、一条定位不唯一、两条同段重叠；仅精确且不重叠的一条写入。
    handling("table_cell", "adopted")
    handling("p1_conflict", "adopted")
    keys = [key, "duplicate", "table_cell", "p1_conflict"]
    snap = snapshots()
    out = generate("clean", keys, snap, skip=True)
    assert out.status_code == 200
    assert (out.headers["X-SI-Applied"], out.headers["X-SI-Skipped"]) == ("1", "3")
    result = Document(io.BytesIO(out.content))
    assert result.paragraphs[0].text == Document(io.BytesIO(original)).paragraphs[0].text
    assert result.tables[0].cell(0, 1).text != Document(io.BytesIO(original)).tables[0].cell(0, 1).text
    handling("p1_conflict", "ignored")
    assert generate("clean", keys, snap, skip=True).json()["code"] == "DRAFT_CHANGED"
    fresh = snapshots()
    with db_sessionmaker() as db:
        db.get(Finding, ids["table_cell"]).suggested_text = "另一虚构验收时间"
        db.commit()
    assert generate("clean", keys[:-1], fresh, skip=True).json()["code"] == "DRAFT_CHANGED"


def test_one_clean_copy_contains_ten_adoptions(make_user, db_sessionmaker, ready_task, login, tmp_path, monkeypatch):
    from app.redaction import ner

    # This synthetic fixture exercises permissions/export, not the NER model.
    monkeypatch.setattr(ner, "recognize", lambda _text: [])
    user = make_user("ten-adoptions")
    doc = Document()
    originals = [f"第{number}项交付期限为七个工作日。" for number in range(1, 11)]
    replacements = [text.replace("七", "十") for text in originals]
    for text in originals:
        doc.add_paragraph(text)
    stream = io.BytesIO()
    doc.save(stream)
    data = stream.getvalue()
    task = ready_task(user, files=[("虚构十条合同.docx", data)])
    with db_sessionmaker() as db:
        db.get(Task, task.id).status = "reviewed"
        run = ReviewRun(task_id=task.id, run_no=1, status="completed", stance="sales", source="outgoing",
                        main_doc_type="contract", created_by=user.id)
        db.add(run)
        db.flush()
        rid = run.id
        findings = []
        for seq, (original, replacement) in enumerate(zip(originals, replacements), 1):
            findings.append(Finding(task_id=task.id, run_id=rid, seq=seq, title=f"建议{seq}", category="legal",
                                    severity="medium", locs=[f"F1-P{seq}"], cite_status="verified",
                                    quote_model=original, quote_orig_enc=crypto.encrypt_text(original),
                                    problem="核对交付期限", suggested_text=replacement, handling_status="pending"))
        db.add_all(findings)
        db.flush()
        ids = [row.id for row in findings]
        db.commit()

    client, csrf = login(user.username)
    headers = {"X-CSRF-Token": csrf}
    for fid in ids:
        response = client.patch(f"/api/v1/findings/{fid}", headers=headers, json={"handling_status": "adopted"})
        assert response.status_code == 200, response.text
    base = f"/api/v1/runs/{rid}/revisions"
    response = client.post(f"{base}/preview", headers=headers, json={"file_seq": 1})
    assert response.status_code == 200, response.text
    preview = response.json()
    items = preview["items"]
    assert len(items) == 10 and all(i["applicable"] and i["handling_status"] == "adopted" for i in items)
    response = client.post(f"{base}/generate", headers=headers, json={
        "file_seq": 1, "file_sha256": preview["file_sha256"], "draft_mode": "clean",
        "items": [{key: i[key] for key in ("finding_id", "preview_token")} for i in items],
    })
    assert response.status_code == 200, response.text
    assert response.headers["X-SI-Applied"] == "10" and response.headers["X-SI-Skipped"] == "0"
    assert [n.text for n in parse_docx(response.content, 1).nodes] == replacements
    assert [n.text for n in parse_docx(data, 1).nodes] == originals
    (tmp_path / "fictional-original.docx").write_bytes(data)
    (tmp_path / "fictional-applied-ten.docx").write_bytes(response.content)


def _b01_complex_docx(source):
    """W01：只为本例叠加真实的两级列表、跨列合并和跨改动的既有批注。"""
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    doc = Document(io.BytesIO(source))
    numbering = doc.part.numbering_part.element
    abstract = parse_xml(f'''<w:abstractNum {nsdecls("w")} w:abstractNumId="35">
        <w:multiLevelType w:val="multilevel"/>
        <w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl>
        <w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1.%2"/></w:lvl>
        </w:abstractNum>''')
    numbering.find(qn("w:num")).addprevious(abstract)
    num_id = numbering.add_num(35).numId
    for level, p in enumerate(doc.paragraphs[:2]):
        props = p._p.get_or_add_pPr().get_or_add_numPr()
        props.get_or_add_ilvl().val = level
        props.get_or_add_numId().val = num_id
    doc.add_comment(doc.paragraphs[0].runs[0], text="应由双方复核。", author="虚构经办")
    table = doc.tables[0]
    table.add_column(table.columns[1].width)
    table.cell(0, 1).merge(table.cell(0, 2))
    stream = io.BytesIO()
    doc.save(stream)
    return stream.getvalue()


@pytest.mark.parametrize("rev_case", ["W01"], indirect=True)
def test_v395_b01_complex_copies(rev_case, login, db_sessionmaker):
    user, _, rid, fid, digest, original, ids = rev_case
    client, csrf = login(user.username)
    headers = {"X-CSRF-Token": csrf}
    prefix = f"/api/v1/runs/{rid}/revisions"
    edits = {
        "p1_first": ("F1-P1", "七日内支付首期货款", "十五个工作日内支付首期货款"),
        "p2_cross_run": ("F1-P2", "应按期交付", "应按约定进度交付"),
        "table_cell": ("F1-T1-R1-C2", "货到三日内验收完毕", "货到十个工作日内验收完毕"),
    }
    preview = client.post(prefix + "/preview", headers=headers, json={"file_seq": 1})
    assert preview.status_code == 200
    # 全集包含旧夹具故意保留的另一条重叠改法，不能用它的冲突状态替代本组预检。
    rows = {v["finding_id"]: v for v in preview.json()["items"]}
    assert str(ids["p1_conflict"]) in rows[str(ids["p1_first"])]["conflict_with"]
    assert str(ids["p1_first"]) in rows[str(ids["p1_conflict"])]["conflict_with"]
    selected = [str(ids[k]) for k in (*edits, "duplicate", "existing_ins")]
    preview = client.post(prefix + "/preview", headers=headers, json={"file_seq": 1, "finding_ids": selected})
    assert preview.status_code == 200
    rows = {v["finding_id"]: v for v in preview.json()["items"]}
    assert set(rows) == set(selected) and not preview.json()["conflicts"]
    for key in ("duplicate", "existing_ins"):
        row = rows[str(ids[key])]
        assert not row["applicable"] and row["reason_code"] == "ANCHOR_NOT_PRECISE"
    # 人工排除两项及本例以外的意见后，按完整采纳集合严格生成，两种稿件共用同一真值。
    with db_sessionmaker() as db:
        for f in db.scalars(select(Finding).where(Finding.run_id == rid)):
            f.handling_status = "adopted" if f.id in {ids[k] for k in edits} else "pending"
        db.commit()

    def view(data):
        return {n.loc: (n.part, n.clause_no, n.text) for n in parse_docx(data, 1).nodes}

    expected = view(original)
    items = []
    for key, (loc, before, after) in edits.items():
        row = rows[str(ids[key])]
        assert row["applicable"] and not row["conflict_with"]
        items.append({"finding_id": str(ids[key]), "preview_token": row["preview_token"]})
        part, clause, text = expected[loc]
        assert text.count(before) == 1
        expected[loc] = part, clause, text.replace(before, after)
    assert expected["F1-P1"][1] and expected["F1-P2"][1] and expected["F1-P1"][1] != expected["F1-P2"][1]
    parts = _parts(original)
    assert "word/comments.xml" in parts
    for mode in ("clean", "tracked"):
        out = client.post(prefix + "/generate", headers=headers, json={
            "draft_mode": mode, "file_seq": 1, "file_sha256": digest, "items": items,
        })
        assert out.status_code == 200
        assert (out.headers["X-SI-Applied"], out.headers["X-SI-Skipped"]) == ("3", "0")
        assert view(out.content) == expected
        generated = _parts(out.content)
        assert set(generated) == set(parts)
        assert all(generated[k] == parts[k] for k in parts if k != "word/document.xml")
        root = safe_xml(generated["word/document.xml"])
        assert [e.get(qn("w:val")) for e in root.iter(qn("w:gridSpan"))] == ["2"]
        assert [e.get(qn("w:id")) for e in root.iter(qn("w:commentRangeStart"))] == ["0"]
        assert [e.get(qn("w:id")) for e in root.iter(qn("w:commentRangeEnd"))] == ["0"]
        assert [e.get(qn("w:id")) for e in root.iter(qn("w:commentReference"))] == ["0"]
        assert any(e.get(qn("w:id")) == "42" and e.get(qn("w:author")) == "法务甲" for e in root.iter(qn("w:ins")))
        for tag in ("ins", "del"):
            count = sum(e.get(qn("w:author")) == "商衡SI" for e in root.iter(qn("w:" + tag)))
            assert count == (0 if mode == "clean" else len(items))
    with db_sessionmaker() as db:
        assert storage.load_original(db.get(TaskFile, fid).storage_key) == original
