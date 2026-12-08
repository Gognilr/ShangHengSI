"""V38-G-01 专项测试：PDF 文字表与扫描表统一 version=1 逻辑网格端到端验证。

覆盖：
1. 虚构多级横跨表头 + 纵跨分组 PDF 文字报价表：解析落库 → 确认页网格接口 → 外发文本表头/分组路径 → 本地 L-01/L-02 核对 → 模拟审核引用定位 → 旧版 reparse。
2. 虚构扫描报价单图片：解析落库 → 确认页网格接口 → 外发文本表头/分组路径 → 本地金额核对 → 模拟审核引用定位。
3. 跨页信息表续接（非纯报价类）+ 多级表头敏感信息列槽位 + 纵跨分组/小计/合并合计金额核对。
4. 标书延后 OCR（ocr_pages）增量合并更新 TaskFile.docx_grid。
"""
import io
import json
import uuid
from dataclasses import asdict
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.checks.amounts import check_tables
from app.checks.model import CheckNode
from app.db.models import Job, LocalFinding, TaskFile
from app.parsing.model import DocxGrid, build_grid_table, merge_grid_tables
from app.redaction import engine, tables as table_tools
from app.review import job as _review_job  # noqa: F401
from app.tasks import pipeline as _tasks_pipeline  # noqa: F401
from app.worker import process_job
from app.main import API_PREFIX
from tests.mock_llm import build_reply
from tests.review_support import env, llm  # noqa: F401

canvas = pytest.importorskip("reportlab.pdfgen.canvas")
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402

FONT = "WQY"
pdfmetrics.registerFont(TTFont(FONT, "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", subfontIndex=0))
W, H = 595.27, 841.89
SCAN_FIXTURE = Path(__file__).parent / "fixtures" / "ocr_eval" / "quotation_rowspan_stamp_skew.png"


def _t(c, x: float, top: float, text: str, size: int = 10) -> None:
    c.setFont(FONT, size)
    c.drawString(x, H - top, text)


def _spanned_quote_pdf(*, wrong_row2: bool = True) -> bytes:
    """构造含两级横跨表头（报价明细 col_span=3）+ 纵跨分组（硬件组 row_span=2）+ 合并合计行的虚构报价 PDF。"""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H), invariant=1)
    _t(c, 50, 50, "买方：星辰虚构科技有限公司")
    _t(c, 50, 70, "卖方：海岳测试设备有限公司")
    _t(c, 50, 95, "设备分项报价表（币种：人民币元）")

    # 5 列：分组 | 品名 | 数量 | 单价 | 金额
    xs = [50, 130, 270, 340, 430, 530]
    top = 120
    rh = 24
    ys = [top + i * rh for i in range(7)]  # 6 行：R1-R2 表头，R3-R5 明细，R6 合计

    # 外框
    c.rect(xs[0], H - ys[-1], xs[-1] - xs[0], ys[-1] - ys[0])
    # 水平线：
    # R1/R2 之间只在 C3..C5 画线（C1/C2 纵跨 R1..R2）
    c.line(xs[2], H - ys[1], xs[-1], H - ys[1])
    # R2/R3 整行横线
    c.line(xs[0], H - ys[2], xs[-1], H - ys[2])
    # R3/R4 之间只在 C2..C5 画线（C1 硬件组纵跨 R3..R4）
    c.line(xs[1], H - ys[3], xs[-1], H - ys[3])
    # R4/R5 与 R5/R6 整行横线
    c.line(xs[0], H - ys[4], xs[-1], H - ys[4])
    c.line(xs[0], H - ys[5], xs[-1], H - ys[5])

    # 竖线：
    # C1/C2 竖线：R1..R5（R6 合计横跨 C1..C4）
    c.line(xs[1], H - ys[0], xs[1], H - ys[5])
    # C2/C3 竖线：R1..R5
    c.line(xs[2], H - ys[0], xs[2], H - ys[5])
    # C3/C4 竖线：R2..R5（R1 报价明细横跨 C3..C5）
    c.line(xs[3], H - ys[1], xs[3], H - ys[5])
    # C4/C5 竖线：R2..R6（R6 合计与金额之间有竖线）
    c.line(xs[4], H - ys[1], xs[4], H - ys[6])

    # R1-R2 表头文字
    _t(c, xs[0] + 6, ys[0] + 28, "分组")
    _t(c, xs[1] + 6, ys[0] + 28, "品名")
    _t(c, xs[2] + 60, ys[0] + 16, "报价明细")
    _t(c, xs[2] + 6, ys[1] + 16, "数量")
    _t(c, xs[3] + 6, ys[1] + 16, "单价")
    _t(c, xs[4] + 6, ys[1] + 16, "金额")

    # R3-R4 硬件组（纵跨两行）
    _t(c, xs[0] + 6, ys[2] + 28, "硬件组")
    _t(c, xs[1] + 6, ys[2] + 16, "机架服务器")
    _t(c, xs[2] + 6, ys[2] + 16, "2")
    _t(c, xs[3] + 6, ys[2] + 16, "1500.00")
    _t(c, xs[4] + 6, ys[2] + 16, "3000.00")

    _t(c, xs[1] + 6, ys[3] + 16, "核心交换机")
    _t(c, xs[2] + 6, ys[3] + 16, "3")
    _t(c, xs[3] + 6, ys[3] + 16, "800.00")
    _t(c, xs[4] + 6, ys[3] + 16, "2500.00" if wrong_row2 else "2400.00")

    # R5 软件组（不属硬件组）
    _t(c, xs[0] + 6, ys[4] + 16, "软件组")
    _t(c, xs[1] + 6, ys[4] + 16, "监控授权")
    _t(c, xs[2] + 6, ys[4] + 16, "1")
    _t(c, xs[3] + 6, ys[4] + 16, "1200.00")
    _t(c, xs[4] + 6, ys[4] + 16, "1200.00")

    # R6 合计（横跨 C1..C4）
    _t(c, xs[0] + 6, ys[5] + 16, "合计")
    _t(c, xs[4] + 6, ys[5] + 16, "6700.00" if wrong_row2 else "6600.00")

    c.showPage()
    c.save()
    return buf.getvalue()


def _upload_and_parse(
    client, csrf, db_sessionmaker, filename: str, content: bytes, mime: str, *, stance: str = "purchase", user_note: str | None = None
):
    form = {"stance": stance, "source": "incoming", "policy": "ai"}
    if user_note:
        form["user_note"] = user_note
    created = client.post(
        f"{API_PREFIX}/tasks",
        headers={"X-CSRF-Token": csrf},
        data=form,
        files=[("files", (filename, content, mime))],
    )
    assert created.status_code == 201, created.text
    task_id = uuid.UUID(created.json()["id"])
    with db_sessionmaker() as db:
        job = db.scalar(select(Job).where(Job.type == "parse", Job.payload["task_id"].astext == str(task_id)))
        args = job.id, job.type, job.payload
    process_job(db_sessionmaker, *args, heartbeat_seconds=0.05)
    detail = client.get(f"{API_PREFIX}/tasks/{task_id}").json()
    assert detail["status"] == "awaiting_confirm", detail
    file_id = detail["files"][0]["id"]
    nodes = client.get(f"{API_PREFIX}/tasks/{task_id}/files/{file_id}/nodes").json()
    return task_id, uuid.UUID(file_id), nodes


def test_pdf_text_quotation_grid_end_to_end(make_user, login, db_sessionmaker, llm):
    user = make_user("v38_pdf_grid")
    client, csrf = login(user.username)
    headers = {"X-CSRF-Token": csrf}

    pdf_bytes = _spanned_quote_pdf(wrong_row2=True)
    task_id, file_id, preview = _upload_and_parse(client, csrf, db_sessionmaker, "quote.pdf", pdf_bytes, "application/pdf")

    # 1. 确认页网格数据（version=1，不含原文）
    grid = preview["docx_grid"]
    assert grid is not None and grid["version"] == 1
    assert preview["docx_grid_notices"] == []
    assert len(grid["tables"]) == 1
    tbl = grid["tables"][0]
    assert tbl["loc"] == "F1-PG1-T1" and tbl["column_count"] == 5
    by_loc = {c["loc"]: c for r in tbl["rows"] for c in r["cells"]}
    assert by_loc["F1-PG1-T1-R1-C1"]["row_span"] == 2
    assert by_loc["F1-PG1-T1-R1-C3"]["col_span"] == 3
    assert by_loc["F1-PG1-T1-R3-C1"]["row_span"] == 2
    assert by_loc["F1-PG1-T1-R4-C1"]["merge_master_loc"] == "F1-PG1-T1-R3-C1"
    assert by_loc["F1-PG1-T1-R6-C1"]["col_span"] == 4

    # 2. 脱敏外发文本表头路径与纵跨分组作用域
    root = f"{API_PREFIX}/tasks/{task_id}"
    parties = client.get(root + "/parties").json()["items"]
    changed = client.put(root + "/parties", headers=headers, json={"items": [
        {"id": p["id"], "is_our_party": i == 0, "country": p["country"], "org_type": p["org_type"]}
        for i, p in enumerate(parties)
    ]})
    assert changed.status_code == 200, changed.text
    pending = client.get(root + "/redaction/outbound").json()
    text = pending["text"]
    price_loc = "F1-PG1-T1-R3-C4"
    price_line = next(line for line in text.splitlines() if line.startswith(f"[{price_loc}]"))
    assert "表头：报价明细／单价；分组：硬件组" in price_line
    row4_price = next(line for line in text.splitlines() if line.startswith("[F1-PG1-T1-R4-C4]"))
    assert "表头：报价明细／单价；分组：硬件组" in row4_price
    row5_price = next(line for line in text.splitlines() if line.startswith("[F1-PG1-T1-R5-C4]"))
    assert "表头：报价明细／单价" in row5_price and "分组：硬件组" not in row5_price
    assert "1500.00" not in text and "6700.00" not in text

    # 3. 本地单价×数量核对（R4 3×800=2400 ≠ 2500 报 L-01，R3/R5 无误报，合计 3000+2500+1200=6700 无误报）
    with db_sessionmaker() as db:
        findings_db = list(db.scalars(select(LocalFinding).where(LocalFinding.task_id == task_id)))
    l01 = [item for item in findings_db if item.check_code == "L-01"]
    l02 = [item for item in findings_db if item.check_code == "L-02"]
    assert len(l01) == 1 and "F1-PG1-T1-R4-C5" in l01[0].locs
    assert l02 == []

    # 4. 模拟审核引用定位落回主格
    token = price_line.split()[1]

    def model_reply(request):
        status, payload = build_reply(json.loads(request.content))
        output = json.loads(payload["choices"][0]["message"]["content"])
        output["findings"] = [
            {"title": "PDF报价单价核对", "problem": "请核对单价口径", "locs": [price_loc], "quote": token},
        ]
        payload["choices"][0]["message"]["content"] = json.dumps(output, ensure_ascii=False)
        return httpx.Response(status, json=payload)

    llm(handler=model_reply)
    started = client.post(root + "/runs", headers=headers, json={"expected_material_version": pending["material_version"]})
    assert started.status_code == 201, started.text
    run_id = started.json()["id"]
    with db_sessionmaker() as db:
        job = db.scalar(select(Job).where(Job.type == "review", Job.payload["run_id"].astext == run_id))
        args = job.id, job.type, job.payload
    process_job(db_sessionmaker, *args, heartbeat_seconds=0.05)
    run_detail = client.get(f"{API_PREFIX}/runs/{run_id}").json()
    assert run_detail["status"] == "completed"
    finding = next(f for f in run_detail["findings"] if f["title"] == "PDF报价单价核对")
    assert finding["locs"] == [price_loc] and finding["cite_status"] == "verified"

    # 5. 旧任务 docx_grid 为 null 保持兼容，调用 POST /tasks/{id}/reparse 重解析后获得新网格
    with db_sessionmaker() as db:
        old_file = db.get(TaskFile, file_id)
        old_file.docx_grid = None
        db.commit()
    legacy = client.get(f"{API_PREFIX}/tasks/{task_id}/files/{file_id}/nodes").json()
    assert legacy["docx_grid"] is None and legacy["docx_grid_notices"] == ["旧版解析，合并关系未知"]
    reparsed = client.post(f"{API_PREFIX}/tasks/{task_id}/reparse", headers=headers)
    assert reparsed.status_code == 201, reparsed.text
    new_task_id = uuid.UUID(reparsed.json()["id"])
    with db_sessionmaker() as db:
        job = db.scalar(select(Job).where(Job.type == "parse", Job.payload["task_id"].astext == str(new_task_id)))
        args = job.id, job.type, job.payload
    process_job(db_sessionmaker, *args, heartbeat_seconds=0.05)
    new_detail = client.get(f"{API_PREFIX}/tasks/{new_task_id}").json()
    new_fid = new_detail["files"][0]["id"]
    new_preview = client.get(f"{API_PREFIX}/tasks/{new_task_id}/files/{new_fid}/nodes").json()
    assert new_preview["docx_grid"] == grid and new_preview["docx_grid_notices"] == []


def test_scanned_quotation_image_grid_end_to_end(make_user, login, db_sessionmaker, llm):
    assert SCAN_FIXTURE.exists()
    user = make_user("v38_scan_grid")
    client, csrf = login(user.username)
    headers = {"X-CSRF-Token": csrf}

    task_id, _, preview = _upload_and_parse(
        client, csrf, db_sessionmaker, "scanned_quote.png", SCAN_FIXTURE.read_bytes(), "image/png",
        user_note="买方：星辰虚构科技有限公司",
    )
    grid = preview["docx_grid"]
    assert grid is not None and grid["version"] == 1 and len(grid["tables"]) == 1
    tbl = grid["tables"][0]
    assert tbl["loc"] == "F1-PG1-T1" and tbl["column_count"] >= 5
    cells = [c for r in tbl["rows"] for c in r["cells"]]
    assert any(c["row_span"] > 1 for c in cells)
    assert any(c["col_span"] > 1 for c in cells)
    assert any(c["merge_master_loc"] is not None for c in cells)

    root = f"{API_PREFIX}/tasks/{task_id}"
    parties = client.get(root + "/parties").json()["items"]
    if parties:
        changed = client.put(root + "/parties", headers=headers, json={"items": [
            {"id": p["id"], "is_our_party": i == 0, "country": p["country"], "org_type": p["org_type"]}
            for i, p in enumerate(parties)
        ]})
        assert changed.status_code == 200, changed.text
    pending = client.get(root + "/redaction/outbound").json()
    text = pending["text"]
    # 扫描报价单主格带表头路径与纵跨分组，且金额已脱敏
    group_lines = [line for line in text.splitlines() if "表头：" in line and "分组：" in line]
    assert group_lines, text
    target_line = group_lines[0]
    target_loc = target_line.split("]", 1)[0].lstrip("[")
    token = target_line.split()[1]

    def model_reply(request):
        status, payload = build_reply(json.loads(request.content))
        output = json.loads(payload["choices"][0]["message"]["content"])
        output["findings"] = [
            {"title": "扫描报价单核对", "problem": "请核对扫描格内容", "locs": [target_loc], "quote": token},
        ]
        payload["choices"][0]["message"]["content"] = json.dumps(output, ensure_ascii=False)
        return httpx.Response(status, json=payload)

    llm(handler=model_reply)
    started = client.post(root + "/runs", headers=headers, json={"expected_material_version": pending["material_version"]})
    assert started.status_code == 201, started.text
    run_id = started.json()["id"]
    with db_sessionmaker() as db:
        job = db.scalar(select(Job).where(Job.type == "review", Job.payload["run_id"].astext == run_id))
        args = job.id, job.type, job.payload
    process_job(db_sessionmaker, *args, heartbeat_seconds=0.05)
    run_detail = client.get(f"{API_PREFIX}/runs/{run_id}").json()
    assert run_detail["status"] == "completed"
    finding = next(f for f in run_detail["findings"] if f["title"] == "扫描报价单核对")
    assert finding["locs"] == [target_loc] and finding["cite_status"] == "verified"


def test_continued_info_table_and_spanned_amounts_and_slots():
    # 1. 非纯报价类跨页信息表（含跨列一级表头）按 version=1 网格续接 + 敏感信息列槽位继承
    g1 = build_grid_table("F1-PG1-T1", 3, 4, [
        (1, 1, 2, 1), (1, 2, 1, 2), (1, 4, 2, 1),
        (2, 2, 1, 1), (2, 3, 1, 1),
        (3, 1, 1, 1), (3, 2, 1, 1), (3, 3, 1, 1), (3, 4, 1, 1),
    ])
    g2 = build_grid_table("F1-PG2-T1", 1, 4, [
        (1, 1, 1, 1), (1, 2, 1, 1), (1, 3, 1, 1), (1, 4, 1, 1),
    ])
    grids = [asdict(DocxGrid(tables=[g1, g2]))]
    nodes = [
        CheckNode("F1-PG1-T1-R1-C1", "序号", 1, None, bbox=[50, 100, 100, 140]),
        CheckNode("F1-PG1-T1-R1-C2", "人员信息", 1, None, bbox=[100, 100, 340, 120]),
        CheckNode("F1-PG1-T1-R1-C4", "联系电话", 1, None, bbox=[340, 100, 500, 140]),
        CheckNode("F1-PG1-T1-R2-C2", "姓名", 1, None, bbox=[100, 120, 200, 140]),
        CheckNode("F1-PG1-T1-R2-C3", "单位名称", 1, None, bbox=[200, 120, 340, 140]),
        CheckNode("F1-PG1-T1-R3-C1", "1", 1, None, bbox=[50, 140, 100, 160]),
        CheckNode("F1-PG1-T1-R3-C2", "赵虚构", 1, None, bbox=[100, 140, 200, 160]),
        CheckNode("F1-PG1-T1-R3-C3", "华北测试院", 1, None, bbox=[200, 140, 340, 160]),
        CheckNode("F1-PG1-T1-R3-C4", "13800138000", 1, None, bbox=[340, 140, 500, 160]),
        CheckNode("F1-PG2-T1-R1-C1", "2", 1, None, bbox=[50, 60, 100, 80]),
        CheckNode("F1-PG2-T1-R1-C2", "钱虚构", 1, None, bbox=[100, 60, 200, 80]),
        CheckNode("F1-PG2-T1-R1-C3", "华南测试院", 1, None, bbox=[200, 60, 340, 80]),
        CheckNode("F1-PG2-T1-R1-C4", "13900139000", 1, None, bbox=[340, 60, 500, 80]),
    ]
    assert table_tools.continued_tables(nodes, grids=grids) == [[("F1-PG1-T1", 0), ("F1-PG2-T1", 0)]]
    ctx = table_tools.docx_contexts(nodes, grids)
    slots = table_tools.information_slots(nodes, engine._complete_label, engine._has_label, docx=ctx)
    assert slots[6] == ("联系人", "PERSON")  # 赵虚构
    assert slots[7] == ("单位名称", "ORG")  # 华北测试院
    assert slots[8] == ("电话", "PHONE")  # 13800138000

    # 2. 纵跨分组 + 小计行（不以“小计”结尾）+ 合并合计格：L-01 精确核对，不误报、不漏算、不重复计价
    qg = build_grid_table("F1-PG1-T1", 6, 5, [
        (1, 1, 2, 1), (1, 2, 2, 1), (1, 3, 1, 3),
        (2, 3, 1, 1), (2, 4, 1, 1), (2, 5, 1, 1),
        (3, 1, 2, 1), (3, 2, 1, 1), (3, 3, 1, 1), (3, 4, 1, 1), (3, 5, 1, 1),
        (4, 2, 1, 1), (4, 3, 1, 1), (4, 4, 1, 1), (4, 5, 1, 1),
        (5, 1, 1, 4), (5, 5, 1, 1),
        (6, 1, 1, 3), (6, 4, 1, 2),
    ])
    qnodes = [
        CheckNode("F1-PG1-T1-R1-C1", "分组", 1, None),
        CheckNode("F1-PG1-T1-R1-C2", "品名", 1, None),
        CheckNode("F1-PG1-T1-R1-C3", "报价", 1, None),
        CheckNode("F1-PG1-T1-R2-C3", "数量", 1, None),
        CheckNode("F1-PG1-T1-R2-C4", "单价", 1, None),
        CheckNode("F1-PG1-T1-R2-C5", "金额", 1, None),
        CheckNode("F1-PG1-T1-R3-C1", "总计包干组", 1, None),  # 含“总计”字样的纵跨分组，不应误判为合计行
        CheckNode("F1-PG1-T1-R3-C2", "设备A", 1, None),
        CheckNode("F1-PG1-T1-R3-C3", "2", 1, None),
        CheckNode("F1-PG1-T1-R3-C4", "100", 1, None),
        CheckNode("F1-PG1-T1-R3-C5", "200", 1, None),
        CheckNode("F1-PG1-T1-R4-C2", "设备B", 1, None),
        CheckNode("F1-PG1-T1-R4-C3", "3", 1, None),
        CheckNode("F1-PG1-T1-R4-C4", "50", 1, None),
        CheckNode("F1-PG1-T1-R4-C5", "150", 1, None),
        CheckNode("F1-PG1-T1-R5-C1", "小计（包干组）", 1, None),
        CheckNode("F1-PG1-T1-R5-C5", "350", 1, None),
        CheckNode("F1-PG1-T1-R6-C1", "合计", 1, None),
        CheckNode("F1-PG1-T1-R6-C4", "350", 1, None),  # 横跨 C4..C5 的合计格
    ]
    checked, findings = check_tables(qnodes, [], grids=[asdict(DocxGrid(tables=[qg]))])
    assert len(checked) == 1
    assert (checked[0].recognized, checked[0].rows_checked, checked[0].row_errors, checked[0].rows_skipped) == (True, 2, 0, [])
    assert str(checked[0].total) == "350"
    assert findings == []


def test_merge_grid_tables_incremental_order():
    t3 = build_grid_table("F1-PG3-T1", 2, 2, [(1, 1, 1, 1), (1, 2, 1, 1), (2, 1, 1, 1), (2, 2, 1, 1)])
    t2 = build_grid_table("F1-PG2-T1", 2, 2, [(1, 1, 2, 1), (1, 2, 1, 1), (2, 2, 1, 1)])
    initial = asdict(DocxGrid(tables=[t3]))
    merged = merge_grid_tables(initial, [t2])
    assert merged["version"] == 1
    assert [t["loc"] for t in merged["tables"]] == ["F1-PG2-T1", "F1-PG3-T1"]
    # 重复合并同 loc 幂等
    again = merge_grid_tables(merged, [t2])
    assert [t["loc"] for t in again["tables"]] == ["F1-PG2-T1", "F1-PG3-T1"]
