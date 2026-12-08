"""PDF 版面（V34-D-03）：页眉页脚分离、无线框报价表的受限 text 兜底、跨页续表在读表时拼接。样本临时生成，内容虚构。"""
import io

import pytest

from app.checks.amounts import check_tables
from app.checks.model import CheckNode
from app.parsing.pdf import parse_pdf

canvas = pytest.importorskip("reportlab.pdfgen.canvas")
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402

FONT = "WQY"
pdfmetrics.registerFont(TTFont(FONT, "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", subfontIndex=0))
W, H = 595.27, 841.89
COLS = [60, 100, 250, 320, 410, 530]  # 序号、名称、数量、单价、金额的列边界
HEAD = ["序号", "名称", "数量", "单价", "金额"]


def _pdf(pages) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H), invariant=1)
    for draw in pages:
        c.setFont(FONT, 10)
        draw(c)
        c.showPage()
    c.save()
    return buf.getvalue()


def _text(c, x, top, s, size=10):
    c.setFont(FONT, size)
    c.drawString(x, H - top, s)


def _rows(c, top, rows, ruled=True, height=22):
    """从 top 起画表格（PDF 坐标原点在左下），返回表格底边的 top。"""
    for i, row in enumerate(rows):
        for j, cell in enumerate(row):
            _text(c, COLS[j] + 4, top + i * height + 15, cell)
    bottom = top + len(rows) * height
    if ruled:
        for i in range(len(rows) + 1):
            c.line(COLS[0], H - (top + i * height), COLS[-1], H - (top + i * height))
        for x in COLS:
            c.line(x, H - top, x, H - bottom)
    return bottom


def _checks(parsed):
    nodes = [CheckNode(n.loc, n.text, 1, n.clause_no, ocr_conf=n.ocr_conf, bbox=n.bbox) for n in parsed.nodes if n.part == "body"]
    return check_tables(nodes, [])


def test_running_header_and_page_numbers_leave_body():
    def page(i):
        def draw(c):
            _text(c, 72, 40, "示例科技有限公司 设备采购合同")
            for k in range(6):
                _text(c, 72, 160 + k * 60, f"第 {i * 6 + k + 1} 条 甲方应按约定期限支付本合同项下的各期款项，乙方按约交付货物并提供服务。")
            _text(c, 270, 810, f"第 {i + 1} 页 共 4 页")
        return draw

    parsed = parse_pdf(_pdf([page(i) for i in range(4)]), 1)
    header = [n for n in parsed.nodes if n.part == "header"]
    footer = [n for n in parsed.nodes if n.part == "footer"]
    assert len(header) == 4 and all("采购合同" in n.text for n in header)
    assert len(footer) == 4 and [n.page for n in footer] == [1, 2, 3, 4]
    body = [n for n in parsed.nodes if n.part == "body"]
    assert len(body) == 24 and not any("采购合同" in n.text or "共 4 页" in n.text for n in body)


def test_unruled_quotation_uses_restricted_text_strategy():
    rows = [HEAD, ["1", "服务器", "2", "15,000.00", "30,000.00"], ["2", "交换机", "3", "4,200.00", "12,000.00"],
            ["3", "机柜", "1", "3,500.00", "3,500.00"], ["合计", "", "", "", "45,500.00"]]

    def draw(c):
        _text(c, 72, 80, "报价单")
        _text(c, 72, 110, "本报价有效期为三十日，以下价格均为含税价，币种人民币，交货地点为买方指定仓库。")
        bottom = _rows(c, 140, rows, ruled=False)
        _text(c, 72, bottom + 40, "说明：以上报价包含运输、安装与一年质保，不含现场土建改造。")

    parsed = parse_pdf(_pdf([draw]), 1)
    cells = [n for n in parsed.nodes if n.kind == "table_cell"]
    assert {n.text for n in cells} >= {"单价", "15,000.00", "45,500.00"}
    assert not any("有效期" in n.text or "质保" in n.text for n in cells)  # 表外正文仍是段落
    tables, results = _checks(parsed)
    assert [(t.recognized, t.rows_checked, t.row_errors) for t in tables] == [(True, 3, 1)]
    assert [r.code for r in results] == ["L-01"]  # 第 2 行 3 × 4,200 ≠ 12,000；合计等于各行金额之和


def test_plain_text_page_gets_no_text_strategy_cells():
    def draw(c):
        for k in range(8):
            _text(c, 72, 100 + k * 30, f"第 {k + 1} 条 数量 单价 金额 由双方另行确认，付款期限 30 日，违约金 5 % 。")

    assert not [n for n in parse_pdf(_pdf([draw]), 1).nodes if n.kind == "table_cell"]


@pytest.mark.parametrize("repeat_header", [False, True])
def test_table_continued_on_next_page_checked_as_one(repeat_header):
    first = [HEAD, ["1", "服务器", "2", "15,000.00", "30,000.00"], ["2", "交换机", "3", "4,000.00", "12,000.00"]]
    second = ([HEAD] if repeat_header else []) + [["3", "机柜", "1", "3,500.00", "3,500.00"],
                                                  ["合计", "", "", "", "45,500.00"]]

    def page1(c):
        _text(c, 72, 80, "分项报价表")
        _rows(c, 700, first)

    def page2(c):
        _rows(c, 60, second)
        _text(c, 72, 300, "投标人：（盖章）")

    parsed = parse_pdf(_pdf([page1, page2]), 1)
    assert "第 1–2 页表格按续表合并核对" in parsed.warnings
    tables, results = _checks(parsed)
    assert [(t.table, t.rows_checked, t.row_errors, t.total_ok) for t in tables] == [("F1-PG1-T1", 3, 0, True)]
    assert results == []


def test_scanned_pdf_page_with_rowspan_table_and_tail_note():
    """V38-S-01：扫描 PDF 页中的有线跨行报价表产出主格 table_cell（无重复延续格）且表尾备注归还 ocr_block。"""
    from pathlib import Path

    fixture = Path(__file__).resolve().parent / "fixtures" / "ocr_eval" / "quotation_rowspan_stamp_skew.png"

    def scanned_page(c):
        c.drawImage(str(fixture), 36, H - 460, width=523, height=361)

    parsed = parse_pdf(_pdf([scanned_page]), 1)
    cells = {n.loc: n for n in parsed.nodes if n.kind == "table_cell"}
    assert "计算节点" in cells["F1-PG1-T1-R2-C1"].text and "F1-PG1-T1-R3-C1" not in cells
    assert "网络设备" in cells["F1-PG1-T1-R4-C1"].text and "F1-PG1-T1-R5-C1" not in cells
    assert "合计" in cells["F1-PG1-T1-R6-C1"].text and "F1-PG1-T1-R6-C2" not in cells
    assert "64,500.00" in cells["F1-PG1-T1-R6-C5"].text
    blocks = [n.text for n in parsed.nodes if n.kind == "ocr_block"]
    assert any("有效期三十日" in t for t in blocks)


def test_text_ruled_table_row_and_col_spans():
    """V38-S-02：pdfplumber 线框表同步计算 row_span/col_span，空主格保留格位，被合并子格指向左上主格。"""
    import pdfplumber

    from app.parsing.pdf import extract_page_tables

    xs = [60, 120, 260, 360, 460]
    ys = [100, 124, 148, 172, 196]

    def draw(c):
        # 外框与横线（第 1 列 R1-R2 纵跨：不画 xs[0]..xs[1] 在 ys[1] 的横线）
        c.line(xs[0], H - ys[0], xs[-1], H - ys[0])
        c.line(xs[1], H - ys[1], xs[-1], H - ys[1])
        for y in ys[2:]:
            c.line(xs[0], H - y, xs[-1], H - y)
        # 竖线（第 1 行 C3-C4 横跨：不画 xs[3] 在 ys[0]..ys[1] 的竖线）
        for x in (xs[0], xs[1], xs[2], xs[4]):
            c.line(x, H - ys[0], x, H - ys[-1])
        c.line(xs[3], H - ys[1], xs[3], H - ys[-1])

        _text(c, xs[0] + 6, ys[0] + 28, "序号")
        _text(c, xs[1] + 6, ys[0] + 16, "设备名称")
        _text(c, xs[2] + 35, ys[0] + 16, "价格明细")
        _text(c, xs[1] + 6, ys[1] + 16, "规格")
        _text(c, xs[2] + 6, ys[1] + 16, "单价")
        _text(c, xs[3] + 6, ys[1] + 16, "金额")
        # 第 3 行 C2 故意留空主格
        _text(c, xs[0] + 6, ys[2] + 16, "1")
        _text(c, xs[2] + 6, ys[2] + 16, "1,200.00")
        _text(c, xs[3] + 6, ys[2] + 16, "1,200.00")
        _text(c, xs[0] + 6, ys[3] + 16, "2")
        _text(c, xs[1] + 6, ys[3] + 16, "交换机")
        _text(c, xs[2] + 6, ys[3] + 16, "800.00")
        _text(c, xs[3] + 6, ys[3] + 16, "1,600.00")

    data = _pdf([draw])
    with pdfplumber.open(io.BytesIO(data)) as doc:
        tables = extract_page_tables(doc.pages[0])
    assert len(tables) == 1
    tbl = tables[0]
    by_rc = {(c.row, c.col): c for c in tbl.cells}
    assert by_rc[(1, 1)].row_span == 2 and by_rc[(1, 1)].col_span == 1
    assert by_rc[(1, 3)].row_span == 1 and by_rc[(1, 3)].col_span == 2
    assert (2, 1) not in by_rc and (1, 4) not in by_rc
    assert (3, 2) in by_rc and by_rc[(3, 2)].text == ""  # 空主格保留格位

    grid = tbl.to_grid_table("F1-PG1-T1")
    r2c1 = next(c for c in grid.rows[1].cells if c.column == 1)
    assert r2c1.merge_master_loc == "F1-PG1-T1-R1-C1"
    r1c3 = next(c for c in grid.rows[0].cells if c.column == 3)
    assert r1c3.col_span == 2

    parsed = parse_pdf(data, 1)
    locs = {n.loc for n in parsed.nodes if n.kind == "table_cell"}
    assert "F1-PG1-T1-R1-C1" in locs and "F1-PG1-T1-R2-C1" not in locs
    assert "F1-PG1-T1-R3-C2" not in locs  # 空主格不产出空文本节点


def test_unruled_info_table_with_wrapped_header_and_continuation():
    """V38-S-02：无线框人员业绩表支持两行折行表头与首列空缺续行归并，表后叙述段落不误切。"""
    col_x = [55, 95, 225, 365, 455]

    def draw(c):
        _text(c, 55, 70, "类似项目业绩一览表")
        # 两行折行表头
        _text(c, col_x[0], 105, "序号")
        _text(c, col_x[1], 105, "项目")
        _text(c, col_x[2], 105, "单位")
        _text(c, col_x[3], 105, "合同")
        _text(c, col_x[4], 105, "签订")
        _text(c, col_x[1], 119, "名称")
        _text(c, col_x[2], 119, "名称")
        _text(c, col_x[3], 119, "金额")
        _text(c, col_x[4], 119, "日期")
        # 第 1 条记录 + 首列空缺续行
        _text(c, col_x[0], 145, "1")
        _text(c, col_x[1], 145, "北辰数据中心升级")
        _text(c, col_x[2], 145, "北辰信息技术有限公司")
        _text(c, col_x[3], 145, "120万元")
        _text(c, col_x[4], 145, "2024-03-15")
        _text(c, col_x[1], 159, "二期扩容改造工程")  # 首列空缺续行
        # 第 2 条记录
        _text(c, col_x[0], 185, "2")
        _text(c, col_x[1], 185, "星海园区网络建设")
        _text(c, col_x[2], 185, "星海工业园开发公司")
        _text(c, col_x[3], 185, "85万元")
        _text(c, col_x[4], 185, "2024-07-20")
        # 第 3 条记录
        _text(c, col_x[0], 210, "3")
        _text(c, col_x[1], 210, "云帆平台安全加固")
        _text(c, col_x[2], 210, "云帆科技有限公司")
        _text(c, col_x[3], 210, "64万元")
        _text(c, col_x[4], 210, "2025-01-10")
        # 表后连续两行宽段落叙述
        _text(c, 55, 250, "说明：以上全部业绩均已完成竣工验收并附合同关键页扫描件，供评标委员会查验核实。")
        _text(c, 55, 270, "如评标委员会需要原件备查，我方承诺在收到通知后两个工作日内送达指定地点。")

    parsed = parse_pdf(_pdf([draw]), 1)
    cells = {n.loc: n.text for n in parsed.nodes if n.kind == "table_cell"}
    assert cells["F1-PG1-T1-R1-C1"] == "序号"
    assert cells["F1-PG1-T1-R1-C2"] == "项目名称"
    assert cells["F1-PG1-T1-R1-C3"] == "单位名称"
    assert cells["F1-PG1-T1-R1-C4"] == "合同金额"
    assert cells["F1-PG1-T1-R1-C5"] == "签订日期"
    assert "北辰数据中心升级" in cells["F1-PG1-T1-R2-C2"] and "二期扩容改造工程" in cells["F1-PG1-T1-R2-C2"]
    assert cells["F1-PG1-T1-R3-C1"] == "2" and cells["F1-PG1-T1-R4-C1"] == "3"
    assert not any("竣工验收" in t or "原件备查" in t for t in cells.values())
    paras = " ".join(n.text for n in parsed.nodes if n.kind == "paragraph")
    assert "竣工验收" in paras and "原件备查" in paras


def test_two_column_reading_order_and_signature_tail_guard():
    """V38-S-02：双栏技术规范按跨栏顶块→左栏→右栏→跨栏底块输出；中缝单字噪点不阻断；页尾签字栏不误分栏。"""
    from app.parsing import ocr as ocr_mod

    def draw_two_col(c):
        _text(c, 160, 60, "第五章 虚构设备技术规格说明书（跨栏标题）", size=12)
        for k in range(6):
            _text(c, 55, 130 + k * 34, f"左栏第{k + 1}条：主机应支持双电源冗余热插拔。")
            _text(c, 325, 130 + k * 34, f"右栏第{k + 1}条：机箱应满足连续七天满载运行。")
        _text(c, 220, 790, "第 1 页 共 1 页 跨栏页脚")

    parsed = parse_pdf(_pdf([draw_two_col]), 1)
    texts = [n.text for n in parsed.nodes if n.kind == "paragraph"]
    assert "跨栏标题" in texts[0]
    assert "跨栏页脚" in texts[-1]
    left_idxs = [i for i, t in enumerate(texts) if "左栏第" in t]
    right_idxs = [i for i, t in enumerate(texts) if "右栏第" in t]
    assert left_idxs and right_idxs and max(left_idxs) < min(right_idxs)

    # 扫描页 OcrLine 含中缝 48%–52% 单字印章噪点，仍能准确分栏
    ocr_lines = [ocr_mod.OcrLine("双栏扫描总标题", [150, 40, 450, 62], 0.96)]
    for k in range(5):
        y = 120 + k * 40
        ocr_lines.append(ocr_mod.OcrLine(f"左侧条款{k + 1}正文内容", [50, y, 250, y + 18], 0.95))
        ocr_lines.append(ocr_mod.OcrLine(f"右侧条款{k + 1}正文内容", [340, y, 540, y + 18], 0.95))
    ocr_lines.append(ocr_mod.OcrLine("印", [293, 210, 303, 226], 0.82))  # 中缝单字印章噪点
    split = ocr_mod.split_two_columns(ocr_lines, W, H)
    assert split is not None
    top_lns, left_lns, right_lns, _bot, _sx = split
    assert len(top_lns) == 1 and len(left_lns) >= 5 and len(right_lns) >= 5

    # 页尾左右并排签字栏（行数少/位于页尾）保持既有顺序不变
    tail_lines = [ocr_mod.OcrLine("以上条款经双方协商一致确认。", [60, 200, 520, 220], 0.95)]
    for k, (lt, rt) in enumerate([
        ("甲方（盖章）：", "乙方（盖章）："),
        ("法定代表人：", "法定代表人："),
        ("委托代理人：", "委托代理人："),
        ("日期：2026年", "日期：2026年"),
    ]):
        y = 660 + k * 30
        tail_lines.append(ocr_mod.OcrLine(lt, [60, y, 240, y + 16], 0.95))
        tail_lines.append(ocr_mod.OcrLine(rt, [340, y, 520, y + 16], 0.95))
    assert ocr_mod.split_two_columns(tail_lines, W, H) is None


def test_deferred_ocr_marks_running_headers_and_footers(db_sessionmaker, monkeypatch, tmp_path):
    """V38-S-02：标书延后 OCR 完成后补跑 pdf._mark_running，重复页眉/页脚与同步解析一致标为 header/footer。"""
    import uuid
    from datetime import date

    from sqlalchemy import select

    from app.bid import pipeline as bid_pipeline
    from app.config import get_settings
    from app.db.models import BidBidder, BidProject, DocNode, Task, TaskFile, User
    from app.parsing import ocr as ocr_mod
    from app.security import crypto
    from app.tasks import storage

    key_file = tmp_path / "master.key"
    key_file.write_bytes(b"k" * 32)
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    monkeypatch.setenv("APP_MASTER_KEY_FILE", str(key_file))
    monkeypatch.setenv("FILES_DIR", str(files_dir))
    get_settings.cache_clear()
    crypto.get_master_key.cache_clear()

    # 4 页纯扫描样式 PDF（无矢量文字）
    def blank_page(c):
        c.rect(50, 50, 100, 100)

    data = _pdf([blank_page for _ in range(4)])

    # 模拟 4 页 OCR 输出：每页相同页眉与页码页脚 + 不同正文（像素坐标按 200 DPI）
    scale = 200 / 72
    page_counter = {"n": 0}

    def fake_recognize(_img):
        page_counter["n"] += 1
        p = page_counter["n"]
        return [
            ocr_mod.OcrLine("虚构投标项目 商务技术标书", [72 * scale, 22 * scale, 320 * scale, 38 * scale], 0.95),
            ocr_mod.OcrLine(f"第{p}页正文：投标人承诺按招标文件要求完成设备供货与安装调试。", [72 * scale, 240 * scale, 500 * scale, 260 * scale], 0.95),
            ocr_mod.OcrLine(f"第 {p} 页 共 4 页", [240 * scale, 805 * scale, 350 * scale, 822 * scale], 0.95),
        ]

    monkeypatch.setattr(ocr_mod, "recognize", fake_recognize)

    try:
        with db_sessionmaker() as db:
            user = User(username=f"bid_ocr_{uuid.uuid4().hex[:8]}", password_hash="x", display_name="测试")
            db.add(user)
            db.flush()
            task = Task(
                owner_id=user.id,
                title="延后OCR页眉测试",
                kind="bid",
                stance="purchase",
                source="incoming",
                status="parsing",
                policy="local_only",
            )
            db.add(task)
            db.flush()
            db.add(BidProject(task_id=task.id, opening_date=date(2026, 12, 8)))
            bidder = BidBidder(task_id=task.id, name_enc=crypto.encrypt_text("虚构投标人甲"), code="B1", seq=1)
            db.add(bidder)
            db.flush()
            key, sha = storage.save_original(data)
            tfile = TaskFile(
                task_id=task.id,
                bidder_id=bidder.id,
                seq=1,
                is_main=False,
                original_name="投标文件.pdf",
                ext="pdf",
                size_bytes=len(data),
                sha256=sha,
                storage_key=key,
            )
            db.add(tfile)
            db.commit()
            task_id, file_id = task.id, tfile.id

        with db_sessionmaker() as db:
            bid_pipeline.parse_project(db, task_id)
        with db_sessionmaker() as db:
            bid_pipeline.ocr_project(db, task_id)
        with db_sessionmaker() as db:
            nodes = list(db.scalars(select(DocNode).where(DocNode.file_id == file_id).order_by(DocNode.ord)))
            headers = [n for n in nodes if n.part == "header"]
            footers = [n for n in nodes if n.part == "footer"]
            bodies = [n for n in nodes if n.part == "body"]
            assert len(headers) == 4 and len(footers) == 4 and len(bodies) == 4
    finally:
        get_settings.cache_clear()
        crypto.get_master_key.cache_clear()
