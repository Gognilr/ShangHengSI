"""V38-B-01 专项回归测试：标书初审与单证核对的结构层联动校准。

全部采用虚构样本，覆盖：
1. 虚构多页标书 PDF：跨页分项报价表（多级表头 + 纵跨分组 + 合并合计格）+ 无线框业绩表 + 重复页眉页脚分离，
   验证标书全流程（报价核对、业绩核对、签章页速览、V373-B-01/B-02 覆盖摘要计数口径）。
2. 虚构扫描有线报价表 PDF（内嵌含 rowspan/colspan 与红章的扫描图），验证扫描表网格驱动的标书报价识别。
3. 虚构跨页无线框类似业绩表 PDF（标题与表间含单位说明行），验证 continued_tables 续接与行记录提准。
4. 单证核对联动：带多级纵跨表头与合并合计格的报价单/扫描形式发票在 checks/consistency.py（L-05/L-19）
   与 checks/service.py:run_table_checks 上的表现。
"""
import io
import json
import uuid
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.bid import checks as bid_checks, compliance, pricing, results as bid_results
from app.checks.amounts import check_tables
from app.checks.consistency import check_consistency
from app.checks.model import CheckFile, CheckNode
from app.checks.service import evaluate as checks_evaluate, run_table_checks
from app.db.models import BidBidder, BidProject, BidRequirement, DocNode, LocalFinding, Task, TaskFile
from app.parsing import image as parse_image, pdf as parse_pdf
from app.security import crypto
from tests.review_support import env  # noqa: F401

canvas = pytest.importorskip("reportlab.pdfgen.canvas")
from reportlab.lib.utils import ImageReader  # noqa: E402
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402

FONT = "WQY"
pdfmetrics.registerFont(TTFont(FONT, "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", subfontIndex=0))
W, H = 595.27, 841.89
SCAN_FIXTURE = Path(__file__).parent / "fixtures" / "ocr_eval" / "quotation_rowspan_stamp_skew.png"


def _t(c, x: float, top: float, text: str, size: int = 10) -> None:
    c.setFont(FONT, size)
    c.drawString(x, H - top, text)


def _draw_running_chrome(c, page_no: int) -> None:
    """每页重复页眉页脚（位于页顶/页底 10% 内），供 _mark_running 标为 header/footer。"""
    _t(c, 50, 32, "星河虚构采购项目投标文件 报价表", size=9)
    _t(c, 270, 815, f"第 {page_no} 页", size=9)


def _multipage_bid_pdf() -> bytes:
    """构造 4 页虚构标书 PDF：
    P1：授权委托书/开标一览表（签章页 + 投标总价 6600.00 元）
    P2：跨页分项报价表上页（两级横跨表头 + 硬件组 row_span=2）
    P3：跨页分项报价表下页（续表 + 软件组 + 横跨合并合计格 6600.00）
    P4：无线框类似项目业绩一览表（3 条合格业绩）
    """
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H), invariant=1)

    # ---- Page 1: 签章页 + 开标一览表 ----
    _draw_running_chrome(c, 1)
    _t(c, 50, 90, "开标一览表", size=14)
    _t(c, 50, 125, "投标人名称：海岳虚构科技有限公司")
    _t(c, 50, 150, "投标总价：人民币 6,600.00 元（大写：陆仟陆佰元整）")
    _t(c, 50, 200, "法定代表人或授权代表（签字或盖章）：张三")
    _t(c, 50, 225, "投标人（盖公章）：海岳虚构科技有限公司")
    c.showPage()

    # ---- Page 2: 分项报价表（上页，含两级表头 + 纵跨分组）----
    _draw_running_chrome(c, 2)
    _t(c, 50, 85, "分项报价明细表（币种：人民币元）", size=12)
    xs = [50, 130, 270, 340, 430, 530]
    top, rh = 110, 24
    ys = [top + i * rh for i in range(5)]  # R1-R2 表头，R3-R4 明细
    c.rect(xs[0], H - ys[-1], xs[-1] - xs[0], ys[-1] - ys[0])
    c.line(xs[2], H - ys[1], xs[-1], H - ys[1])
    c.line(xs[0], H - ys[2], xs[-1], H - ys[2])
    c.line(xs[1], H - ys[3], xs[-1], H - ys[3])
    c.line(xs[1], H - ys[0], xs[1], H - ys[4])
    c.line(xs[2], H - ys[0], xs[2], H - ys[4])
    c.line(xs[3], H - ys[1], xs[3], H - ys[4])
    c.line(xs[4], H - ys[1], xs[4], H - ys[4])

    _t(c, xs[0] + 6, ys[0] + 28, "分组")
    _t(c, xs[1] + 6, ys[0] + 28, "品名")
    _t(c, xs[2] + 60, ys[0] + 16, "报价明细")
    _t(c, xs[2] + 6, ys[1] + 16, "数量")
    _t(c, xs[3] + 6, ys[1] + 16, "单价(CNY)")
    _t(c, xs[4] + 6, ys[1] + 16, "金额(CNY)")

    _t(c, xs[0] + 6, ys[2] + 28, "硬件组")
    _t(c, xs[1] + 6, ys[2] + 16, "机架服务器")
    _t(c, xs[2] + 6, ys[2] + 16, "2")
    _t(c, xs[3] + 6, ys[2] + 16, "1500.00")
    _t(c, xs[4] + 6, ys[2] + 16, "3000.00")

    _t(c, xs[1] + 6, ys[3] + 16, "核心交换机")
    _t(c, xs[2] + 6, ys[3] + 16, "3")
    _t(c, xs[3] + 6, ys[3] + 16, "800.00")
    _t(c, xs[4] + 6, ys[3] + 16, "2400.00")
    c.showPage()

    # ---- Page 3: 分项报价表（无重复表头续表 + 横跨合并合计格）----
    _draw_running_chrome(c, 3)
    top3 = 110
    ys3 = [top3 + i * rh for i in range(3)]  # R1 明细，R2 合并合计
    c.rect(xs[0], H - ys3[-1], xs[-1] - xs[0], ys3[-1] - ys3[0])
    c.line(xs[0], H - ys3[1], xs[-1], H - ys3[1])
    c.line(xs[1], H - ys3[0], xs[1], H - ys3[1])
    c.line(xs[2], H - ys3[0], xs[2], H - ys3[1])
    c.line(xs[3], H - ys3[0], xs[3], H - ys3[1])
    c.line(xs[4], H - ys3[0], xs[4], H - ys3[2])

    _t(c, xs[0] + 6, ys3[0] + 16, "软件组")
    _t(c, xs[1] + 6, ys3[0] + 16, "监控授权")
    _t(c, xs[2] + 6, ys3[0] + 16, "1")
    _t(c, xs[3] + 6, ys3[0] + 16, "1200.00")
    _t(c, xs[4] + 6, ys3[0] + 16, "1200.00")
    # 合计行：C1..C4 合并为“合计”，C5 为 6600.00
    _t(c, xs[0] + 6, ys3[1] + 16, "合计")
    _t(c, xs[4] + 6, ys3[1] + 16, "6600.00")
    c.showPage()

    # ---- Page 4: 无线框业绩表 ----
    _draw_running_chrome(c, 4)
    _t(c, 50, 90, "表 5-1 近年类似项目业绩一览表", size=12)
    _t(c, 50, 112, "（单位：万元）", size=10)
    cols_x = [50, 110, 310, 430]
    rows_data = [
        ["序号", "项目名称", "签订日期", "合同金额(万元)"],
        ["1", "北辰园区机房升级项目", "2024-05-12", "180.00"],
        ["2", "东湖政务云迁移项目", "2025-03-20", "240.00"],
        ["3", "西岸智慧安防改造项目", "2025-11-08", "150.00"],
    ]
    for r_idx, row_vals in enumerate(rows_data):
        y = 145 + r_idx * 24
        for cx, val in zip(cols_x, row_vals):
            _t(c, cx, y, val, size=10)
    c.showPage()
    c.save()
    return buf.getvalue()


def _borderless_multipage_perf_pdf() -> bytes:
    """构造 2 页无线框类似项目业绩一览表（跨页续接验证）。"""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H), invariant=1)
    cols_x = [50, 110, 310, 430]

    # P1
    _t(c, 50, 85, "附表：类似项目业绩一览表", size=12)
    _t(c, 50, 108, "投标人名称：星海虚构信息有限公司", size=10)
    p1_rows = [
        ["序号", "项目名称", "签订日期", "合同金额(万元)"],
        ["1", "南湾数据中心运维项目", "2024-06-15", "120.00"],
        ["2", "青松工业互联网平台项目", "2025-01-10", "165.00"],
    ]
    for r_idx, row_vals in enumerate(p1_rows):
        y = 140 + r_idx * 24
        for cx, val in zip(cols_x, row_vals):
            _t(c, cx, y, val, size=10)
    c.showPage()

    # P2（无标题，重复表头续接）
    p2_rows = [
        ["序号", "项目名称", "签订日期", "合同金额(万元)"],
        ["3", "云溪智慧交通监测项目", "2025-09-22", "210.00"],
        ["4", "明月政务专网建设项目", "2026-02-18", "130.00"],
    ]
    for r_idx, row_vals in enumerate(p2_rows):
        y = 110 + r_idx * 24
        for cx, val in zip(cols_x, row_vals):
            _t(c, cx, y, val, size=10)
    c.showPage()
    c.save()
    return buf.getvalue()


def _scanned_quote_pdf_from_fixture() -> bytes:
    """将仓库虚构扫描有线报价表图片嵌入 PDF，作为纯扫描页测试。"""
    img = Image.open(SCAN_FIXTURE)
    iw, ih = img.size
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H), invariant=1)
    scale = min((W - 40) / iw, (H - 40) / ih)
    dw, dh = iw * scale, ih * scale
    c.drawImage(ImageReader(str(SCAN_FIXTURE)), (W - dw) / 2, H - 20 - dh, width=dw, height=dh)
    c.showPage()
    c.save()
    return buf.getvalue()


def _spanned_merged_total_quote_pdf(total_str: str = "6700.00", item1_price: str = "1500.00") -> bytes:
    """构造含两级纵跨表头（品名 row_span=2）与横跨合并合计格（col_span=2 覆至金额列）的报价 PDF。"""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H), invariant=1)
    _t(c, 50, 55, "形式发票 / 报价单（币种：人民币元）")
    xs = [50, 130, 270, 340, 430, 530]
    top, rh = 90, 24
    ys = [top + i * rh for i in range(6)]  # R1-R2 表头，R3-R4 明细，R5 合并合计
    c.rect(xs[0], H - ys[-1], xs[-1] - xs[0], ys[-1] - ys[0])
    c.line(xs[2], H - ys[1], xs[-1], H - ys[1])
    c.line(xs[0], H - ys[2], xs[-1], H - ys[2])
    c.line(xs[0], H - ys[3], xs[-1], H - ys[3])
    c.line(xs[0], H - ys[4], xs[-1], H - ys[4])
    c.line(xs[1], H - ys[0], xs[1], H - ys[4])
    c.line(xs[2], H - ys[0], xs[2], H - ys[4])
    c.line(xs[3], H - ys[1], xs[3], H - ys[5])  # R5 合计横跨 C1..C3，金额横跨 C4..C5
    c.line(xs[4], H - ys[1], xs[4], H - ys[4])

    _t(c, xs[0] + 6, ys[0] + 28, "序号")
    _t(c, xs[1] + 6, ys[0] + 28, "品名")
    _t(c, xs[2] + 60, ys[0] + 16, "报价明细")
    _t(c, xs[2] + 6, ys[1] + 16, "数量")
    _t(c, xs[3] + 6, ys[1] + 16, "单价(CNY)")
    _t(c, xs[4] + 6, ys[1] + 16, "金额(CNY)")

    _t(c, xs[0] + 6, ys[2] + 16, "1")
    _t(c, xs[1] + 6, ys[2] + 16, "机架服务器")
    _t(c, xs[2] + 6, ys[2] + 16, "2")
    _t(c, xs[3] + 6, ys[2] + 16, item1_price)
    _t(c, xs[4] + 6, ys[2] + 16, "3000.00")

    _t(c, xs[0] + 6, ys[3] + 16, "2")
    _t(c, xs[1] + 6, ys[3] + 16, "核心交换机")
    _t(c, xs[2] + 6, ys[3] + 16, "3")
    _t(c, xs[3] + 6, ys[3] + 16, "1200.00")
    _t(c, xs[4] + 6, ys[3] + 16, "3600.00")

    _t(c, xs[0] + 6, ys[4] + 16, "合计")
    _t(c, xs[3] + 45, ys[4] + 16, total_str)
    c.showPage()
    c.save()
    return buf.getvalue()


def test_bid_multipage_spanned_quote_perf_and_header_filtering(db_sessionmaker, make_user, env):
    """回归用例 1：跨页分项报价表 + 无线框业绩表 + 页眉页脚分离，验证全链路与 V373 覆盖摘要口径。"""
    owner = make_user("v38_b01_bid")
    parsed_bid = parse_pdf.parse_pdf(_multipage_bid_pdf(), file_seq=2)
    assert parsed_bid.docx_grid is not None and parsed_bid.docx_grid.version == 1
    assert any(n.part == "header" for n in parsed_bid.nodes)
    assert any(n.part == "footer" for n in parsed_bid.nodes)

    with db_sessionmaker() as db:
        task = Task(owner_id=owner.id, kind="bid", title="星河虚构采购项目", stance="purchase",
                    source="incoming", policy="local_only", status="draft")
        db.add(task)
        db.flush()
        project = BidProject(task_id=task.id, opening_date=date(2026, 6, 1), stage="checked", check_state="running")
        db.add(project)
        bidder = BidBidder(task_id=task.id, seq=1, code="A", name_enc=crypto.encrypt_text("海岳虚构科技有限公司"),
                           opening_price_enc=crypto.encrypt_text(json.dumps({"amount": "6600.00"})))
        db.add(bidder)
        db.flush()

        # 招标文件要求：类似业绩至少 3 份，单项合同金额不低于 100 万元，签订日期 2024-01-01 至 2026-05-31
        req = BidRequirement(
            task_id=task.id, seq=1, group="veto", method="local", enabled=True, source="marked",
            text_enc=crypto.encrypt_text("★类似项目业绩：须提供至少3份类似项目业绩，单项合同金额不低于100万元，签订日期在2024-01-01至2026-05-31。"),
            locs=[],
        )
        db.add(req)

        tf = TaskFile(
            task_id=task.id, bidder_id=bidder.id, seq=2, is_main=False, original_name="海岳投标文件.pdf", ext="pdf",
            size_bytes=1024, sha256="a" * 64,
            storage_key="fake/bid.pdf", parser_version=parse_pdf.PARSER_VERSION, page_count=parsed_bid.page_count,
            docx_grid=asdict(parsed_bid.docx_grid),
            meta_enc=crypto.encrypt_text(json.dumps({"ocr_pages": 0, "ocr_pending": [], "props": {"author": "测试员"}})),
        )
        db.add(tf)
        db.flush()
        for n in parsed_bid.nodes:
            db.add(DocNode(
                task_id=task.id, file_id=tf.id, loc=n.loc, ord=n.ord, kind=n.kind, part=n.part,
                text_enc=crypto.encrypt_text(n.text), page=n.page, bbox=n.bbox, ocr_conf=n.ocr_conf,
            ))
        db.commit()

        bid_checks.run(db, task)
        project.check_state = "done"
        db.commit()

        view = bid_results.check_view(db, task)
        # 1. 跨页分项报价表识别为 3 项、合计 6600.00，与唱标价一致，无 sum_total / row_calc / sum_rows 误报
        b_pricing = view["pricing"]["bidders"][str(bidder.id)]
        assert b_pricing["table"] is not None
        assert b_pricing["table"]["rows"] == 3
        assert b_pricing["table"]["total"] == "6,600.00"
        issue_types = {it["type"] for it in view["items"] if it["kind"] == "issue"}
        assert not (issue_types & {"sum_total", "row_calc", "sum_rows", "manual_total_diff"})

        # 2. 无线框类似业绩表提准 3 份，判 yes
        perf_cell = next(c for c in view["cells"] if str(c["requirement_id"]) == str(req.id))
        assert perf_cell["verdict"] == "yes", perf_cell

        # 3. 重复页眉含“报价表”字样已被 header/footer 过滤，只命中第 1 页真正的正文签章页“开标一览表”
        signing_pages = [(s["page"], s["title"]) for s in view["signing"]]
        assert signing_pages == [(1, "开标一览表")], signing_pages

        # 4. V373-B-01/B-02 覆盖摘要计数口径一致
        checks_by_key = {c["key"]: c for c in view["conclusion"]["project_summary"]["checks"]}
        assert checks_by_key["pricing"]["itemized_bidder_count"] == 1
        assert checks_by_key["pricing"]["opening_price_bidder_count"] == 1
        assert checks_by_key["credentials"]["signing_file_count"] == 1
        assert checks_by_key["requirements"]["checked_response_count"] == 1


def test_bid_borderless_multipage_performance_table():
    """回归用例 2：跨页无线框类似业绩表经 continued_tables 续接后提准全部 4 行记录。"""
    parsed = parse_pdf.parse_pdf(_borderless_multipage_perf_pdf(), file_seq=1)
    assert parsed.docx_grid is not None
    grid_dict = asdict(parsed.docx_grid)
    assert len(grid_dict["tables"]) == 2  # 两页各 1 张无线框信息表

    nodes = [
        compliance.BidNode(n.loc, n.text, 1, None, kind=n.kind, ocr_conf=n.ocr_conf, bbox=n.bbox, file_id="f1", page=n.page)
        for n in parsed.nodes if n.part == "body"
    ]
    params = {
        "performance_count": 4,
        "performance_amount": "1000000.00",
        "performance_from": "2024-01-01",
        "performance_until": "2026-12-31",
    }
    fact = {"total": None, "currency": None, "totals": [], "distinct": [], "main": None,
            "table_total": None, "results": [], "separate_scopes": False, "tax_pairs": [], "tax_totals": []}
    issues, verdicts = compliance.evaluate(
        "b1", nodes, fact, params, date(2026, 6, 1),
        lambda n, s, e: {"file_id": str(n.file_id), "loc": n.loc, "page": n.page, "excerpt": n.text[s:e]},
        grids=[grid_dict],
    )
    assert verdicts["performance"][0] == "yes", verdicts["performance"]
    assert "4 份满足" in verdicts["performance"][1]
    assert not any(it["type"] == "performance" for it in issues)


def test_bid_scanned_wired_quote_pdf_grid():
    """回归用例 3：扫描有线报价表 PDF（含 rowspan/colspan 与红章）接入 version=1 网格后的报价核对。"""
    parsed = parse_pdf.parse_pdf(_scanned_quote_pdf_from_fixture(), file_seq=1)
    assert parsed.docx_grid is not None and parsed.docx_grid.version == 1
    grid_dict = asdict(parsed.docx_grid)
    assert len(grid_dict["tables"]) >= 1

    nodes = [
        compliance.BidNode(n.loc, n.text, 1, None, kind=n.kind, ocr_conf=n.ocr_conf, bbox=n.bbox, file_id="f1", page=n.page)
        for n in parsed.nodes if n.part == "body"
    ]
    analysis, _clues, facts = pricing.analyze(["b1"], {"b1": nodes}, per_bidder_grids={"b1": [grid_dict]})
    assert facts["b1"]["main"] is not None
    assert analysis["bidders"]["b1"]["table"] is not None
    assert analysis["bidders"]["b1"]["table"]["rows"] >= 3


def test_consistency_spanned_merged_total_and_run_table_checks_on_scanned_invoice(db_sessionmaker, make_user, env):
    """回归用例 4：单证核对 L-05/L-19 适配多级纵跨表头与横跨合并合计格，以及助手 run_table_checks 支持扫描图片表。"""
    # A. 跨文件 L-05（合计格 col_span=2 横跨覆至金额列）与 L-19（多级纵跨品名列）
    parsed_q1 = parse_pdf.parse_pdf(_spanned_merged_total_quote_pdf(total_str="6700.00", item1_price="1500.00"), file_seq=2)
    parsed_q2 = parse_pdf.parse_pdf(_spanned_merged_total_quote_pdf(total_str="6600.00", item1_price="1600.00"), file_seq=3)
    grids = [asdict(parsed_q1.docx_grid), asdict(parsed_q2.docx_grid)]

    files = [
        CheckFile(1, True, "docx", "contract", []),
        CheckFile(2, False, "pdf", "quotation", []),
        CheckFile(3, False, "pdf", "quotation", []),
    ]
    nodes = [CheckNode("F1-P1", "合同总价：人民币 6,600.00 元", 1, None)]
    nodes += [CheckNode(n.loc, n.text, 2, n.clause_no) for n in parsed_q1.nodes if n.part == "body"]
    nodes += [CheckNode(n.loc, n.text, 3, n.clause_no) for n in parsed_q2.nodes if n.part == "body"]

    tables, _ = check_tables(nodes, files, grids=grids)
    results = check_consistency(nodes, files, tables, grids=grids)
    codes = {r.code for r in results}
    assert "L-05" in codes, results  # F2 合并合计格 6700 != 合同 6600
    assert "L-19" in codes, results  # F2 与 F3 多级纵跨表头“品名”同品名“机架服务器”单价 1500 != 1600

    # B. run_table_checks 支持扫描形式发票/报价单图片（png + version=1 网格）
    owner = make_user("v38_b01_inv")
    parsed_img = parse_image.parse_image(SCAN_FIXTURE.read_bytes(), file_seq=1)
    assert parsed_img.docx_grid is not None and len(parsed_img.docx_grid.tables) >= 1
    with db_sessionmaker() as db:
        task = Task(owner_id=owner.id, kind="assistant", title="扫描形式发票核对", stance="purchase",
                    source="incoming", policy="local_only", status="draft")
        db.add(task)
        db.flush()
        tf = TaskFile(
            task_id=task.id, seq=1, is_main=True, original_name="形式发票.png", ext="png",
            size_bytes=1024, sha256="b" * 64, storage_key="fake/inv.png",
            parser_version=parse_image.PARSER_VERSION, page_count=1, docx_grid=asdict(parsed_img.docx_grid),
        )
        db.add(tf)
        db.flush()
        for n in parsed_img.nodes:
            db.add(DocNode(
                task_id=task.id, file_id=tf.id, loc=n.loc, ord=n.ord, kind=n.kind, part=n.part,
                text_enc=crypto.encrypt_text(n.text), page=n.page, bbox=n.bbox, ocr_conf=n.ocr_conf,
            ))
        db.commit()
        run_table_checks(db, task)
        db.commit()
        findings = list(db.scalars(select(LocalFinding).where(LocalFinding.task_id == task.id)))
        # 虚构扫描报价表金额计算正确，不应出现高危误报
        assert not any(f.check_code in ("L-01", "L-02") and f.severity == "high" for f in findings)


def d04_quote_lines(seq, numbers):
    lines = [["编码", "品名", "规格", "单位", "标段", "数量", "含税单价(CNY)", "合价(CNY)"]]
    for i in numbers:
        number = 12 if i in (1, 2) else 500 + i * 3 + seq
        lines.append([f"K{i:03}", "虚构设备", "X.1" if seq != 2 or i != 8 else "X1",
                      "件" if seq != 2 or i != 9 else "套", "甲段" if seq != 2 or i != 10 else "乙段",
                      "2", "" if seq == 2 and i == 11 else f"{number}.00", f"{2 * number}.00"])
    return lines


def test_d04_union_preserves_all_sources_without_positional_or_total_fallback():
    from app.bid.compliance import BidNode
    from app.bid.pricing import analyze

    def parts(seq, numbers, tbl=1):
        return [BidNode(f"F{seq}-T{tbl}-R{r}-C{c}", v, seq, None)
                for r, row in enumerate(d04_quote_lines(seq, numbers), 1) for c, v in enumerate(row, 1)]

    sources = {"a": parts(1, range(1, 302)), "b": parts(2, reversed(range(1, 303)))}
    first = analyze(["a", "b"], sources, None, None)[0]
    second = analyze(["b", "a"], sources, None, None)[0]
    rows = first["items"]
    assert rows == second["items"]
    assert first["coverage"] == {"total": 305, "available": 305, "incomparable": 8, "remaining": 0}
    assert first["pairs"][0]["aligned"] == 297
    missing = next(r for r in rows if "K011" in r["basis"])
    assert missing["prices"]["b"] is None and "单价" in missing["reason"]
    exclusive = next(r for r in rows if "K302" in r["basis"])
    assert set(exclusive["sources"]) == {"b"} and exclusive["sources"]["b"].startswith("F2-")
    assert sum("K008" in r["basis"] for r in rows) == 2

    # 第三家两张表：不再仅取主表；三对都要用相同的行键索引。
    sources["c"] = parts(3, [1, 2, 3]) + parts(3, [998], tbl=2)
    triple = analyze(["a", "b", "c"], sources, None, None)[0]
    assert {(p["a"], p["b"]): p["aligned"] for p in triple["pairs"]} == {
        ("a", "b"): 297, ("a", "c"): 3, ("b", "c"): 3}
    assert next(r for r in triple["items"] if "K998" in r["basis"])["sources"]["c"].startswith("F3-T2")
    assert triple["coverage"]["total"] == 306

    # 原始旧五列表只有名称、数量、单价和金额，不借用行序填入规格/税价等缺失事实。
    old = {seq: [BidNode(f"F{seq}-T1-R{r}-C{c}", value, seq, None)
                 for r, line in enumerate([["序号", "货物名称", "数量", "单价（元）", "金额（元）"],
                    *[[str(i), f"示范仪器部件{i}", "2", "12.00", "24.00"] for i in range(1, 7)]], 1)
                 for c, value in enumerate(line, 1)] for seq in (1, 2)}
    legacy = analyze([1, 2], old)[0]
    assert legacy["coverage"]["incomparable"] == 12 and legacy["pairs"][0]["aligned"] == 0
    assert all("税费口径不明" in r["reason"] for r in legacy["items"])
    unknown = {seq: [BidNode(f"F{seq}-P1", f"投标总价：{1000 * seq}", seq, None)] for seq in (1, 2)}
    totals = analyze([1, 2], unknown)[0]
    assert totals["compare"] is None and all(v["not_compared"] for v in totals["bidders"].values())

    # 整列单价缺失的合价清单仍可追到原文，但不可混入单价与规律计算。
    amount_only = {1: [BidNode(f"F1-T1-R{r}-C{col}", v, 1, None)
                       for r, cells in enumerate([["品名", "数量", "合价"], ["虚构独有零件", "2", "30.00"]], 1)
                       for col, v in enumerate(cells, 1)]}
    saved = analyze([1], amount_only)[0]
    assert saved["coverage"]["total"] == 1 and saved["items"][0]["prices"]["1"] is None
    assert saved["items"][0]["sources"]["1"] == "F1-T1-R2-C3"



def test_d04_pricing_identity_covers_non_displayed_rows_and_exact_source():
    from app.bid.compliance import BidNode
    from app.bid.pricing import analyze

    # 24 个有明确口径的分项，两家的价差一致。展示最多20行，摘要必须含第21行以后。
    def sample(seq, *, changed=None, missing_source=False):
        rows = d04_quote_lines(seq, range(20, 44))
        for i, row in enumerate(rows[1:]):
            row[6] = str(Decimal(100 + i) + seq)
            row[7] = str(2 * Decimal(row[6]))
            if changed and i == 20:
                if changed == "spec":
                    row[2] = "DN80"
                elif changed == "unit":
                    row[3] = "组"
                elif changed == "amount":
                    row[6] = str(Decimal(row[6]) + Decimal("0.000001"))
        return [BidNode(f"F{seq}-T1-R{r}-C{c}", v, seq, None,
                        file_id=None if missing_source else f"file-{seq}" if not (changed == "source" and r == 22) else "replacement-file")
                for r, row in enumerate(rows, 1) for c, v in enumerate(row, 1)]

    def identity(a, b, order=("a", "b")):
        _, clues, _ = analyze(list(order), {"a": a, "b": b})
        row = next(c["rows"][0] for c in clues if c["rows"][0]["label"] == "分项单价")
        assert len(row["items"]) == 20 and row["identity_count"] == 24
        return row

    a, b = sample(1), sample(2)
    base = identity(a, b)
    assert len(base["identity_digest"]) == 64 and base["identity_version"] == "bid-pricing-evidence-v1"
    assert identity(a, b, ("b", "a"))["identity_digest"] == base["identity_digest"]
    for changed in ("spec", "unit", "amount", "source"):
        left, right = sample(1, changed=changed), sample(2, changed=changed)
        new = identity(left, right)
        assert new["items"] == base["items"] and new["identity_digest"] != base["identity_digest"]
    assert "identity_digest" not in identity(sample(1, missing_source=True), b)



def test_d04_total_currency_inherits_only_the_proven_amount_column():
    from app.bid.compliance import BidNode
    from app.bid.pricing import _total_currency, quote_tables

    def row(r, values):
        return [BidNode(f"F1-T1-R{r}-C{c}", v, 1, None) for c, v in enumerate(values, 1)]

    nodes = (row(1, ["品名", "数量", "单价（元）", "金额（元）"]) +
             row(2, ["虚构泵", "1", "100", "100"]) +
             row(3, ["合计", "", "", "100"]))
    tables = quote_tables(nodes)[0]
    value = Decimal(100)
    stated = BidNode("F1-P1", "投标总价：人民币100元", 1, None)
    unknown = BidNode("F1-P2", "投标总价：100", 1, None)
    assert _total_currency([(value, "CNY", stated), (value, None, nodes[-1])], tables) == "CNY"
    assert _total_currency([(value, "CNY", stated), (value, None, unknown)], tables) is None
    assert _total_currency([(value, "USD", stated), (value, None, nodes[-1])], tables) is None
