"""T-19：报告结构、快照保留、还原、XML 文本与真实数字。"""
import io
import re
from datetime import datetime, timezone

import pytest
from docx import Document
from sqlalchemy import event, select, update

from app.db.models import DocNode, Finding, RequirementResult, ReviewRun, Task, TaskFile
from app.export.report_docx import CATEGORY, DECLARATION, SANCTIONS_NOTE, build_local_report, build_run_report
from app.security.crypto import encrypt_text
from tests.review_support import env, ready_task  # noqa: F401
from tests.test_checks_service import ROOT


@pytest.fixture
def report_case(make_user, ready_task, db_sessionmaker):
    user = make_user("report-owner")
    task = ready_task(user)
    with db_sessionmaker() as db:
        from app.redaction.engine import build_outbound, map_snapshot
        current = db.get(Task, task.id)
        ids = [str(f.id) for f in db.scalars(select(TaskFile).where(TaskFile.task_id == task.id).order_by(TaskFile.seq))]
        material = build_outbound(db, current, "review", file_ids=ids).text
        run = ReviewRun(task_id=task.id, run_no=2, file_ids=ids, material_version=current.material_version,
                        map_enc=map_snapshot(db, task.id, material), status="completed", stance="purchase", source="incoming",
                        main_doc_type="contract", model_name="mock-model", builtin_req_version="2026.11-1",
                        company_req_version=3, created_by=user.id, finished_at=datetime(2026, 10, 20, 0, 12, tzinfo=timezone.utc),
                        doc_summary="[我方]与[客户_A]订立合同", sanctions_level="attention", sanctions_reasons=["[客户_A]需核实"])
        db.add(run)
        db.flush()
        db.add_all([
            Finding(run_id=run.id, task_id=task.id, seq=2, title="虚构问题", category="commercial", severity="low",
                    locs=["F1-P2"], cite_status="verified", quote_snapshot_enc=encrypt_text("星河虚构进出口有限公司快照"),
                    problem="[客户_A]需要明确义务\x01", impact="影响我方付款", basis="通行商业惯例",
                    suggestion="请[客户_A]补充", suggested_text="[客户_A]应按期交货", handling_status="adopted", handling_note="虚构处理备注"),
            Finding(run_id=run.id, task_id=task.id, seq=1, title="缺失项", category="legal", severity="high",
                    locs=[], missing=True, cite_status="missing", problem="需补充约定", handling_status="pending"),
            RequirementResult(run_id=run.id, req_id="C-06", req_source="builtin", req_text="虚构要求快照",
                              verdict="issue", note="[客户_A]需补充"),
        ])
        db.get(Task, task.id).status = "reviewed"
        db.get(Task, task.id).latest_run_id = run.id
        db.commit()
    return user, task, run


def contents(data):
    doc = Document(io.BytesIO(data))
    text = "\n".join([p.text for p in doc.paragraphs] + [cell.text for table in doc.tables for row in table.rows for cell in row.cells])
    return doc, text


def test_report_integrity_highlights(report_case, db_sessionmaker):
    from docx.enum.text import WD_COLOR_INDEX
    user, _, run = report_case
    with db_sessionmaker() as db:
        finding = db.scalar(select(Finding).where(Finding.run_id == run.id, Finding.seq == 2))
        finding.problem = '客户A与[客户_C]待核对'
        finding.suggested_text = '[客户_A]应付款（=合同总价的 30.0%）。'
        db.commit()
        _, data = build_run_report(db, db.get(ReviewRun, run.id), user)
    doc, text = contents(data)
    highlighted = [r.text for t in doc.tables for row in t.rows for cell in row.cells
                   for p in cell.paragraphs for r in p.runs if r.font.highlight_color == WD_COLOR_INDEX.YELLOW]
    assert highlighted == ['客户A', '[客户_C]']
    assert '注：本问题有 2 处文字未能还原（已标黄），请核对。' in text
    assert '合同总价的' not in text


def test_t45_report_law_snapshot(report_case,db_sessionmaker):
    user,task,run=report_case
    with db_sessionmaker() as db:
        f=db.scalar(select(Finding).where(Finding.run_id==run.id,Finding.seq==1))
        f.law_refs=[dict(title='示例供货法',article_no='第三条',text='历史条文全文。')]
        f.law_unverified=True
        db.commit()
        _,data=build_run_report(db,db.get(ReviewRun,run.id),user)
    _,text=contents(data)
    assert '依据：《示例供货法》第三条' in text and '历史条文全文。' in text
    assert '引用未经法规库核实' in text and '旧记录未保存核验信息' in text


def test_report_sections_restore_snapshot_and_layout(report_case, db_sessionmaker):
    user, task, run = report_case
    with db_sessionmaker() as db:
        filename, data = build_run_report(db, db.get(ReviewRun, run.id), user)
    doc, text = contents(data)
    headings = [p.text for p in doc.paragraphs if p.text[:1] in "一二三四五六七"]
    assert headings == ["一 基本信息", "二 覆盖说明与限制事项", "三 结论摘要", "四 问题清单", "五 本地校验结果", "六 审核要求逐条结论", "七 固定声明"]
    assert doc.paragraphs[0].text == "商务文件审核报告"
    assert str(doc.paragraphs[0].runs[0].font.color.rgb) == "000000"
    assert not doc.styles["Title"].element.xpath("./w:pPr/w:pBdr")
    for value in (DECLARATION, SANCTIONS_NOTE, "星河虚构进出口有限公司快照", "Fictional Metals Trading FZE需要明确义务",
                  "虚构要求快照", "已采纳", "虚构处理备注", "公司补充要求 第 3 版", "第 2 轮", "2026-10-20 08:12", "对我方的影响：", "依据：", "建议措辞："):
        assert value in text
    assert "[客户_A]" not in text and "\x01" not in text and "审核通过" not in text and "无风险" not in text
    assert filename.startswith("审核报告_销售合同_") and filename.endswith(".docx")
    section = doc.sections[0]
    assert abs(section.page_width.cm - 29.7) < .01 and abs(section.page_height.cm - 21) < .01
    assert doc.styles["Normal"].font.size.pt == 10.5
    issues = doc.tables[1]
    assert [c.text for c in issues.rows[0].cells] == ["序号", "等级", "类别", "位置", "原文", "问题说明", "修改建议", "引用状态", "处理状态与备注"]
    assert issues.cell(1, 0).text == "1" and issues.cell(1, 4).text == "—"
    assert issues.cell(2, 0).text == "2" and "快照" in issues.cell(2, 4).text
    assert issues.cell(1, 2).text == "法律" and issues.cell(2, 2).text == "商务"


def test_report_ai_instruction_notice(report_case, db_sessionmaker):
    user, _, run = report_case
    with db_sessionmaker() as db:
        db.get(ReviewRun, run.id).coverage = {"requirements": {"total": 1, "issue": 1, "ok": 0, "na": 0, "unable": 0},
                                              "ai_instructions": 2}
        db.commit()
        _, data = build_run_report(db, db.get(ReviewRun, run.id), user)
    doc, _ = contents(data)
    notice = "文件含疑似写给 AI 的指令（2 处），结论可能受其影响，请人工核对相关条款"
    assert any(p.text == notice and all(r.bold for r in p.runs) for p in doc.paragraphs)


def test_category_labels_follow_spec():
    # SPEC 11.3：表述 / 逻辑 / 法律 / 合规与制裁 / 商务
    assert CATEGORY == {"wording": "表述", "logic": "逻辑", "legal": "法律", "compliance": "合规与制裁", "commercial": "商务"}


def test_v2_report_new_local_check_names(report_case, db_sessionmaker):
    from app.db.models import LocalFinding

    user, task, _ = report_case
    with db_sessionmaker() as db:
        for code in ('L-09', 'L-10', 'L-11'):
            db.add(LocalFinding(task_id=task.id, check_code=code, severity='medium',
                                detail_enc=encrypt_text('虚构检查详情'), ai_summary='虚构摘要'))
        db.commit()
        _, data = build_local_report(db, db.get(Task, task.id), user)
    _, text = contents(data)
    for name in ('分期金额', '废止法律', '增值税税率'):
        assert name in text


def test_report_does_not_select_node_original_and_survives_purge(report_case, db_sessionmaker):
    user, task, run = report_case
    statements = []
    with db_sessionmaker() as db:
        db.execute(update(DocNode).where(DocNode.task_id == task.id).values(text_enc=None))
        db.commit()
        engine = db.get_bind()
        def collect(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)
        event.listen(engine, "before_cursor_execute", collect)
        try:
            _, data = build_run_report(db, db.get(ReviewRun, run.id), user)
        finally:
            event.remove(engine, "before_cursor_execute", collect)
    _, text = contents(data)
    assert "星河虚构进出口有限公司快照" in text
    assert not any("doc_nodes.text_enc" in sql.lower() for sql in statements)


def test_local_report_and_sanitized_filename(make_user, ready_task, db_sessionmaker):
    owner = make_user("local-report")
    task = ready_task(owner, [("报价单.xlsx", (ROOT / "row_error.xlsx").read_bytes())], policy="local_only")
    with db_sessionmaker() as db:
        file = db.scalar(select(TaskFile).where(TaskFile.task_id == task.id))
        file.original_name = '虚构/报\\价:*?"<>|\x01.xlsx'
        db.flush()
        filename, data = build_local_report(db, task, owner)
    doc, text = contents(data)
    assert "未做 AI 审核" in text and "52,400.00" in text and DECLARATION in text
    assert [p.text for p in doc.paragraphs if p.text[:1] in "一二三四五六七"] == ["一 基本信息", "五 本地校验结果", "七 固定声明"]
    assert not re.search(r'[\\/:*?"<>|\x00-\x1f]', filename)
    assert not any(phrase in text for phrase in ("制裁结论", "审核通过", "无风险"))


def test_empty_local_report(make_user, ready_task, db_sessionmaker):
    owner = make_user("empty-report")
    task = ready_task(owner, [("合同.docx", (ROOT / "delivery_ok.docx").read_bytes())], policy="local_only")
    with db_sessionmaker() as db:
        _, data = build_local_report(db, task, owner)
    assert "本地校验未发现问题" in contents(data)[1]


def test_export_filename_uses_shanghai_day(monkeypatch):
    from types import SimpleNamespace
    from app.export import report_docx

    class Clock:
        @staticmethod
        def now(tz):
            return datetime(2026, 10, 20, 20, 30, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(report_docx, "datetime", Clock)
    assert report_docx._filename(SimpleNamespace(original_name="虚构报价.xlsx"), None) == "审核报告_虚构报价_20261021.docx"


def test_prd_b04_local_and_run_report_include_image_coverage_and_seal_notice(report_case, db_sessionmaker):
    """PRD-B04: 普通审核 Word 报告（含本地报告与 AI 报告）一致呈现内嵌图片互斥统计、未覆盖位置与签章人工核验提示。"""
    from app.parsing import docx_images

    user, task, run = report_case
    stats_warn = "内嵌图片统计：发现 7 张（有效文字 1、无字 1、识别失败 1、尺寸跳过 1、预算耗尽 1、区域排除 2）"
    loc_warn = "未覆盖图片位置：页眉 F1-H1（区域排除）、正文 F1-P3（识别失败）、文本框 F1-TB1（区域排除），请对照原件人工核验"
    with db_sessionmaker() as db:
        f = db.scalar(select(TaskFile).where(TaskFile.task_id == task.id).order_by(TaskFile.seq))
        f.warnings = [docx_images.WARN_DONE.format(count=1), stats_warn, loc_warn, docx_images.WARN_SEAL_MANUAL]
        db.get(ReviewRun, run.id).coverage = {
            "requirements": {"total": 1, "issue": 1, "ok": 0, "na": 0, "unable": 0},
            "warnings": [{"file": f.seq, "text": w} for w in f.warnings],
        }
        db.commit()
        _, run_bytes = build_run_report(db, db.get(ReviewRun, run.id), user)
        _, local_bytes = build_local_report(db, db.get(Task, task.id), user)
    for raw in (run_bytes, local_bytes):
        _, text = contents(raw)
        assert stats_warn in text
        assert loc_warn in text
        assert docx_images.WARN_SEAL_MANUAL in text


def test_legacy_report_without_snapshot_does_not_use_live_mapping(report_case, db_sessionmaker):
    from app.review.service import run_detail
    user, _, run = report_case
    with db_sessionmaker() as db:
        row = db.get(ReviewRun, run.id)
        row.map_enc = None
        row.file_ids = None
        db.commit()
        detail = run_detail(db, row)
        _, data = build_run_report(db, row, user)
    _, text = contents(data)
    assert any("[客户_A]" in f.problem and f.marks.get("problem") for f in detail.findings)
    assert "[客户_A]" in text and "Fictional Metals Trading FZE" not in text
    assert "无法回溯" in text
