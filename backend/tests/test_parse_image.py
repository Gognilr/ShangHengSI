"""图片解析（M3-04）：manifest.yaml 中的预期事实、EXIF 方向、缩放、像素上限与损坏文件。"""
import io
import re
from pathlib import Path

import pytest
import yaml
from PIL import Image

from app.parsing import image as image_mod
from app.parsing import ocr as ocr_mod
from app.parsing.image import MSG_LOW_CONF, MSG_NO_TEXT, MSG_UNREADABLE, parse_image
from app.parsing.model import ParseError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "images"
MANIFEST = yaml.safe_load((FIXTURES / "manifest.yaml").read_text(encoding="utf-8"))["samples"]


def data_of(name: str) -> bytes:
    return (FIXTURES / MANIFEST[name]["file"]).read_bytes()


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


def test_clear_png():
    sample = MANIFEST["quotation_clear"]
    parsed = parse_image(data_of("quotation_clear"), 2)
    assert parsed.page_count == 1 and parsed.ocr_pages == 1 and parsed.warnings == sample["warnings"]
    assert [n.ord for n in parsed.nodes] == list(range(1, len(parsed.nodes) + 1))
    assert all(n.kind == "ocr_block" and n.part == "body" and n.page == 1 for n in parsed.nodes)
    assert all(re.fullmatch(r"F2-PG1-B\d+", n.loc) for n in parsed.nodes)
    assert all(n.ocr_conf >= 0.80 for n in parsed.nodes)
    full = norm("".join(n.text for n in parsed.nodes))
    for kw in sample["ocr_keywords"]:
        assert norm(kw) in full, kw
    w, h = sample["display_size"]
    assert all(0 <= n.bbox[0] < n.bbox[2] <= w and 0 <= n.bbox[1] < n.bbox[3] <= h for n in parsed.nodes)


def test_lowq_jpg_exif_rotated_and_low_conf_warning():
    sample = MANIFEST["quotation_lowq"]
    parsed = parse_image(data_of("quotation_lowq"), 1)
    assert parsed.warnings == [MSG_LOW_CONF] == sample["warnings"]
    assert any(n.ocr_conf < 0.80 for n in parsed.nodes)
    # bbox 以 EXIF 校正后的显示尺寸（500 x 700）为准，而不是存储尺寸（700 x 500）
    w, h = sample["display_size"]
    assert all(n.bbox[2] <= w + 1 and n.bbox[3] <= h + 1 for n in parsed.nodes)


def test_exif_orientation_applied_before_ocr(monkeypatch):
    sizes = []
    monkeypatch.setattr(ocr_mod, "recognize", lambda img: sizes.append(img.size) or [ocr_mod.OcrLine("文字", [1, 1, 20, 20], 0.9)])
    parse_image(data_of("quotation_lowq"), 1)
    assert sizes == [(500, 700)]


def test_large_image_scaled_down_and_bbox_restored(monkeypatch):
    seen = []

    def fake(img):
        seen.append(img.size)
        return [ocr_mod.OcrLine("缩放测试", [100, 200, 2000, 400], 0.9)]

    monkeypatch.setattr(ocr_mod, "recognize", fake)
    buf = io.BytesIO()
    Image.new("RGB", (8000, 4000), "white").save(buf, "PNG")
    parsed = parse_image(buf.getvalue(), 1)
    assert seen == [(4000, 2000)]  # 长边缩到 MAX_OCR_SIDE
    assert parsed.nodes[0].bbox == [200.0, 400.0, 4000.0, 800.0]  # 换算回原图像素


def test_no_text_and_unreadable(monkeypatch):
    monkeypatch.setattr(ocr_mod, "recognize", lambda img: [])
    with pytest.raises(ParseError) as e:
        parse_image(data_of("quotation_clear"), 1)
    assert str(e.value) == MSG_NO_TEXT
    for data in (b"", b"not an image secret-text", data_of("quotation_clear")[:200]):
        with pytest.raises(ParseError) as e:
            parse_image(data, 1)
        assert str(e.value) == MSG_UNREADABLE and "secret" not in str(e.value)


def test_pixel_limit_rejected(monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    buf = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(buf, "PNG")  # 10000 像素，超过 1000 的上限（会先发警告）
    with pytest.raises(ParseError) as e:
        parse_image(buf.getvalue(), 1)
    assert str(e.value) == MSG_UNREADABLE


def test_log_has_no_text(monkeypatch, caplog):
    monkeypatch.setattr(ocr_mod, "recognize", lambda img: [ocr_mod.OcrLine("机密报价文字", [1, 1, 20, 20], 0.9)])
    with caplog.at_level("DEBUG"):
        parse_image(data_of("quotation_clear"), 1)
    assert "机密报价" not in caplog.text
    assert image_mod.PARSER_VERSION == "image-1"


OCR_EVAL = Path(__file__).resolve().parent / "fixtures" / "ocr_eval"


def test_scanned_ruled_table_becomes_cells_and_checks_soften():
    """V34-D-02：有线框的扫描报价表（印章压在金额列、合计行合并）出 table_cell；OCR 数字算不平只提示核对原件。"""
    from app.checks.amounts import check_tables
    from app.checks.model import CheckNode

    parsed = parse_image((OCR_EVAL / "quotation_stamp.jpg").read_bytes(), 1)
    cells = {n.loc: n for n in parsed.nodes if n.kind == "table_cell"}
    assert cells["F1-PG1-T1-R1-C4"].text == "数量" and cells["F1-PG1-T1-R2-C6"].text == "223,200.00"
    assert cells["F1-PG1-T1-R8-C1"].text.startswith("合计") and "F1-PG1-T1-R8-C2" not in cells  # 合并单元格记在首列
    assert all(isinstance(v, float) for n in cells.values() for v in n.bbox) and all(n.ocr_conf for n in cells.values())
    assert [n.ord for n in parsed.nodes] == list(range(1, len(parsed.nodes) + 1))

    nodes = [CheckNode(n.loc, n.text, 1, None, ocr_conf=n.ocr_conf) for n in parsed.nodes]
    tables, results = check_tables(nodes, [])
    assert tables[0].recognized and tables[0].rows_checked >= 5 and tables[0].row_errors == 0 and tables[0].rows_unsure >= 1
    assert not [r for r in results if r.code in ("L-01", "L-02")]
    assert all("请核对原件" in r.detail and r.severity == "low" for r in results if r.unsure)


def test_scanned_table_without_rules_stays_blocks():
    parsed = parse_image((OCR_EVAL / "quotation_noline.jpg").read_bytes(), 1)
    assert parsed.nodes and all(n.kind == "ocr_block" for n in parsed.nodes)


def test_scanned_table_rowspan_colspan_stamp_skew_and_footer_note():
    """V38-S-01：虚构扫描报价表（纵向合并分组、横向合计合并、红章压线断线、轻度倾斜与表尾紧贴备注行）。"""
    from app.parsing import ocr_table

    raw = (OCR_EVAL / "quotation_rowspan_stamp_skew.png").read_bytes()
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    lines = ocr_mod.recognize(img)
    tables, used = ocr_table.find_tables(img, lines, 1.0)
    assert len(tables) == 1
    tbl = tables[0]
    assert tbl.column_count == 5 and tbl.row_count == 6
    by_rc = {(c.row, c.col): c for c in tbl.cells}
    # 纵向合并分组：主格在左上角，延续格不重复产出
    assert by_rc[(2, 1)].row_span == 2 and by_rc[(2, 1)].col_span == 1 and "计算节点" in by_rc[(2, 1)].text
    assert (3, 1) not in by_rc
    assert by_rc[(4, 1)].row_span == 2 and by_rc[(4, 1)].col_span == 1 and "网络设备" in by_rc[(4, 1)].text
    assert (5, 1) not in by_rc
    # 横向小计合并：主格在 (6, 1)，col_span=4
    assert by_rc[(6, 1)].row_span == 1 and by_rc[(6, 1)].col_span == 4 and "合计" in by_rc[(6, 1)].text
    assert all((6, c) not in by_rc for c in (2, 3, 4))
    assert "64,500.00" in by_rc[(6, 5)].text

    # 逻辑网格 version=1 保留跨度与延续格归属
    grid = tbl.to_grid_table("F1-PG1-T1")
    assert grid.column_count == 5 and len(grid.rows) == 6
    r2c1 = grid.rows[1].cells[0]
    r3c1 = grid.rows[2].cells[0]
    assert r2c1.row_span == 2 and r2c1.col_span == 1 and r2c1.merge_master_loc is None
    assert r3c1.merge_master_loc == "F1-PG1-T1-R2-C1"
    r6c1 = grid.rows[5].cells[0]
    assert r6c1.col_span == 4 and r6c1.row_span == 1

    # 端到端 parse_image：表尾紧贴备注行归还 ocr_block，不吞字
    parsed = parse_image(raw, 1)
    cell_locs = {n.loc for n in parsed.nodes if n.kind == "table_cell"}
    assert {"F1-PG1-T1-R2-C1", "F1-PG1-T1-R4-C1", "F1-PG1-T1-R6-C1", "F1-PG1-T1-R6-C5"} <= cell_locs
    assert "F1-PG1-T1-R3-C1" not in cell_locs and "F1-PG1-T1-R5-C1" not in cell_locs
    blocks = [n.text for n in parsed.nodes if n.kind == "ocr_block"]
    assert any("有效期三十日" in t for t in blocks)
    assert not any("有效期三十日" in n.text for n in parsed.nodes if n.kind == "table_cell")


def test_geometric_corrections_three_rules():
    """V38-S-01：引擎无关几何纠错纯函数的三条规则（漏判 rowspan、误合并行拆分、溢出表外行过滤）。"""
    import numpy as np
    from app.parsing.ocr import OcrLine
    from app.parsing.ocr_table import Cell, apply_geometric_corrections

    ys = [100.0, 150.0, 200.0, 250.0]  # 3 行
    xs = [50.0, 150.0, 300.0]  # 2 列

    # 1) 规则 1：漏判 rowspan（文字框纵向跨过 ys[1]=150 到 185，且下方 (2, 1) 无分隔文本）
    ln_span = OcrLine("分组甲", [60.0, 115.0, 140.0, 185.0], 0.95)
    # 2) 规则 2：误合并相邻行（(1, 2) 误标 row_span=2，实际两行文字分别在行 1、行 2，且中间有水平分隔线）
    ln_r1 = OcrLine("服务器", [160.0, 110.0, 260.0, 138.0], 0.96)
    ln_r2 = OcrLine("交换机", [160.0, 162.0, 260.0, 190.0], 0.96)
    # 3) 规则 3：溢出表外行（表头上方与表尾下方说明行中心 y 严格落在 [100, 250] 外）
    ln_head_note = OcrLine("表前说明", [60.0, 72.0, 200.0, 96.0], 0.92)
    ln_tail_note = OcrLine("表尾备注", [60.0, 254.0, 220.0, 276.0], 0.92)
    ln_r3c1 = OcrLine("合计", [60.0, 212.0, 130.0, 238.0], 0.95)
    ln_r3c2 = OcrLine("10,000.00", [160.0, 212.0, 280.0, 238.0], 0.95)

    all_lines = [ln_span, ln_r1, ln_r2, ln_head_note, ln_tail_note, ln_r3c1, ln_r3c2]
    raw_cells = [
        Cell(row=1, col=1, lines=[ln_head_note, ln_span], bbox=[50.0, 100.0, 150.0, 150.0], row_span=1, col_span=1),
        Cell(row=1, col=2, lines=[ln_r1, ln_r2], bbox=[150.0, 100.0, 300.0, 200.0], row_span=2, col_span=1),
        Cell(row=3, col=1, lines=[ln_r3c1], bbox=[50.0, 200.0, 150.0, 250.0], row_span=1, col_span=1),
        Cell(row=3, col=2, lines=[ln_r3c2, ln_tail_note], bbox=[150.0, 200.0, 300.0, 250.0], row_span=1, col_span=1),
    ]
    h_mask = np.zeros((320, 360), dtype=np.uint8)
    h_mask[149:152, 150:300] = 255  # 行 1-2 在第 2 列存在清晰水平线，第 1 列无水平线

    corrected, used = apply_geometric_corrections(raw_cells, all_lines, ys, xs, scale=1.0, h_mask=h_mask)
    by_rc = {(c.row, c.col): c for c in corrected}
    # 规则 1 生效：(1, 1) 的 row_span 反推为 2
    assert by_rc[(1, 1)].row_span == 2 and by_rc[(1, 1)].text == "分组甲"
    # 规则 2 生效：(1, 2) 与 (2, 2) 拆回独立行格
    assert by_rc[(1, 2)].row_span == 1 and by_rc[(1, 2)].text == "服务器"
    assert by_rc[(2, 2)].row_span == 1 and by_rc[(2, 2)].text == "交换机"
    # 规则 3 生效：表前/表尾说明行已滤出，不进 used（下标 3、4 归还 rest）
    assert 3 not in used and 4 not in used
    assert used == {0, 1, 2, 5, 6}


def test_non_rectangular_merge_and_low_fit_fallback_safely(monkeypatch):
    """V38-S-01：非严格矩形合并（L 形缺线）与低落入率时安全回退 ocr_block，不吞字、不阻断解析。"""
    from PIL import ImageDraw
    from app.parsing import ocr_table

    # 构造 3x3 网格但故意制造 L 形连通区域：(0,0)-(0,1)-(1,0) 缺线连通，(1,1) 有线隔离 -> 非严格矩形
    img = Image.new("RGB", (600, 400), "white")
    draw = ImageDraw.Draw(img)
    xs = [60, 220, 380, 540]
    ys = [60, 150, 240, 330]
    draw.rectangle([xs[0], ys[0], xs[-1], ys[-1]], outline=(0, 0, 0), width=3)
    # 缺 (0,0)-(0,1) 间竖线与 (0,0)-(1,0) 间横线，保留 (0,1)-(1,1) 间横线与 (1,0)-(1,1) 间竖线
    draw.line([(xs[1], ys[1]), (xs[1], ys[-1])], fill=(0, 0, 0), width=3)
    draw.line([(xs[2], ys[0]), (xs[2], ys[-1])], fill=(0, 0, 0), width=3)
    draw.line([(xs[1], ys[1]), (xs[-1], ys[1])], fill=(0, 0, 0), width=3)
    draw.line([(xs[0], ys[2]), (xs[-1], ys[2])], fill=(0, 0, 0), width=3)

    fake_lines = [
        ocr_mod.OcrLine("甲项", [80, 90, 160, 120], 0.95),
        ocr_mod.OcrLine("乙项", [240, 90, 320, 120], 0.95),
        ocr_mod.OcrLine("丙项", [400, 90, 480, 120], 0.95),
        ocr_mod.OcrLine("丁项", [80, 180, 160, 210], 0.95),
        ocr_mod.OcrLine("戊项", [240, 180, 320, 210], 0.95),
    ]
    tables, used = ocr_table.find_tables(img, fake_lines, 1.0)
    assert tables == [] and used == set()

    # 端到端 parse_image 仍完整保留全部文字为 ocr_block
    buf = io.BytesIO()
    img.save(buf, "PNG")
    monkeypatch.setattr(ocr_mod, "recognize", lambda _im: list(fake_lines))
    parsed = parse_image(buf.getvalue(), 1)
    assert all(n.kind == "ocr_block" for n in parsed.nodes)
    joined = "".join(n.text for n in parsed.nodes)
    assert all(k in joined for k in ("甲项", "乙项", "丙项", "丁项", "戊项"))
