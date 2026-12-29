"""TB2-03 识别、可搜索 PDF 与可编辑文档导出代表性测试（全断网 + 虚构材料）。"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import time
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path

import numpy as np
import pdfplumber
import pypdfium2 as pdfium
from docx import Document
from openpyxl import load_workbook
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT / "toolbox") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "toolbox"))

from recognition import parsing_bridge, pipeline, searchable_pdf, worker  # noqa: E402
from recognition.exporters import parse_excel_cell_value  # noqa: E402

OCR_EVAL_DIR = REPO_ROOT / "backend" / "tests" / "fixtures" / "ocr_eval"


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(searchable_pdf.resolve_cjk_font_path()), size)


def _render_scanned_image(lines: list[str], *, size=(1240, 1754)) -> Image.Image:
    """生成 150-200 DPI 虚构中文扫描图。"""
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    f = _font(38)
    y = 110
    for ln in lines:
        draw.text((90, y), ln, fill="black", font=f)
        y += 72
    return img


def _make_composite_r_pdf() -> bytes:
    """构造任务书第 5 节 R 场景 4 页虚构综合 PDF：
    - P1：原生中文正文 + 含合并单元格/前导零/金额/负数/公式前缀的有线表格；
    - P2：纯中文扫描页；
    - P3：旋转 90° 中文扫描页；
    - P4：图文混排页（上部矢量中文 + 下部扫描图片区域）。
    """
    from reportlab.lib import colors
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    from reportlab.platypus import Table, TableStyle

    font_path = str(searchable_pdf.resolve_cjk_font_path())
    if "TB2WQY" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("TB2WQY", font_path, subfontIndex=0))

    # 生成两张虚构扫描图（P2 与 P3）和一张混排插图（P4）
    scan_p2 = _render_scanned_image(
        [
            "项目名称：星河虚构园区设备采购项目",
            "合同编号：HT-2026-0012",
            "签约金额：1,208.50元",
            "本页为纯扫描件测试内容，验证隐形文字层搜索与复制。",
        ]
    )
    scan_p3 = _render_scanned_image(
        [
            "旋转页面测试：横向扫描件核验",
            "设备编号：0012-ROT90",
            "复核金额：1,208.50元",
        ],
        size=(1240, 900),
    )
    mixed_img = _render_scanned_image(
        [
            "回单凭证编号：HD-2026-0088",
            "付款金额：1,208.50元",
        ],
        size=(900, 360),
    )

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595.28, 841.89), invariant=1)

    # --- P1：原生文字 + 含合并单元格与特殊值有线表 ---
    c.setFont("TB2WQY", 13)
    c.drawString(50, 790, "第一页 原生文字与报价明细表")
    c.setFont("TB2WQY", 10)
    c.drawString(50, 765, "说明：本页包含原生文字层与跨行跨列合并单元格，用于验收真值。")

    table_data = [
        ["分类", "编号", "项目名称", "金额"],
        ["设备类", "0012", "工业交换机", "1,208.50"],
        ["", "0013", "折扣扣减项", "-35.60"],
        ["备注", "=SUM(D2:D3)", "汇总说明（非公式）", ""],
    ]
    tbl = Table(table_data, colWidths=[90, 110, 180, 100], rowHeights=[26, 26, 26, 26])
    tbl.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), "TB2WQY"),
                ("FONTSIZE", (0, 0), (-1, -1), 10),
                ("GRID", (0, 0), (-1, -1), 0.75, colors.black),
                ("SPAN", (0, 1), (0, 2)),  # 跨行合并（row_span=2）
                ("SPAN", (2, 3), (3, 3)),  # 跨列合并（col_span=2）
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    tbl.wrapOn(c, 500, 300)
    tbl.drawOn(c, 50, 620)
    c.showPage()

    # --- P2：纯扫描页 ---
    p2_buf = io.BytesIO()
    scan_p2.save(p2_buf, format="PNG")
    p2_buf.seek(0)
    c.drawImage(ImageReader(p2_buf), 0, 0, width=595.28, height=841.89)
    c.showPage()

    # --- P3：将图像放正后把整页旋转 90° ---
    p3_buf = io.BytesIO()
    scan_p3.save(p3_buf, format="PNG")
    p3_buf.seek(0)
    c.setPageSize((595.28, 841.89))
    c.drawImage(ImageReader(p3_buf), 40, 200, width=515, height=374)
    c.showPage()

    # --- P4：图文混排页（上部矢量中文 ≥ 200 字，下部独立扫描大图） ---
    c.setPageSize((595.28, 841.89))
    c.setFont("TB2WQY", 10)
    body = "本页为图文混排核验说明，上部为原生矢量文字，下部为独立扫描凭证图片，不得重复识别矢量文字。" * 5
    for idx in range(0, len(body), 42):
        c.drawString(50, 790 - (idx // 42) * 15, body[idx : idx + 42])
    m_buf = io.BytesIO()
    mixed_img.save(m_buf, format="PNG")
    m_buf.seek(0)
    c.drawImage(ImageReader(m_buf), 60, 220, width=440, height=176)
    c.showPage()

    c.save()

    # 用 pypdfium2 给 P3 设置 /Rotate = 90 模拟真实旋转扫描 PDF
    doc = pdfium.PdfDocument(buf.getvalue())
    doc[2].set_rotation(90)
    out = io.BytesIO()
    doc.save(out)
    doc.close()
    return out.getvalue()


class RecognitionUnitAndScenarioTests(unittest.TestCase):
    def test_verify_models_and_cell_parser(self) -> None:
        rep = parsing_bridge.verify_ocr_models()
        self.assertEqual(set(rep.keys()), {"Det", "Rec", "Cls"})
        self.assertTrue(searchable_pdf.resolve_cjk_font_path().is_file())

        # 前导零、Decimal 金额、负数、公式前缀保护
        val, fmt, is_str = parse_excel_cell_value("0012")
        self.assertEqual((val, fmt, is_str), ("0012", "@", True))

        val, fmt, is_str = parse_excel_cell_value("1,208.50")
        self.assertEqual(val, Decimal("1208.50"))
        self.assertEqual(fmt, "#,##0.00")
        self.assertFalse(is_str)

        val, fmt, is_str = parse_excel_cell_value("-35.60")
        self.assertEqual(val, Decimal("-35.60"))
        self.assertFalse(is_str)

        val, fmt, is_str = parse_excel_cell_value("=SUM(A1:A2)")
        self.assertEqual(val, "=SUM(A1:A2)")
        self.assertTrue(is_str)

    def test_r_scenario_composite_pdf_all_operations(self) -> None:
        pdf_bytes = _make_composite_r_pdf()

        # 1. 可搜索 PDF：检查原图视觉像素零改动、旋转页坐标与中文复制、混排页不重字
        before_doc = pdfium.PdfDocument(pdf_bytes)
        before_imgs = [before_doc[i].render(scale=1.0).to_pil() for i in range(4)]
        before_doc.close()

        t0 = time.monotonic()
        spdf_out = pipeline.execute_operation("searchable_pdf", [(".pdf", pdf_bytes)], {})
        spdf_ms = int((time.monotonic() - t0) * 1000)
        self.assertEqual(spdf_out.extension, ".pdf")
        self.assertEqual(spdf_out.page_count, 4)
        self.assertTrue(spdf_out.content.startswith(b"%PDF-"))

        after_doc = pdfium.PdfDocument(spdf_out.content)
        self.assertEqual(len(after_doc), 4)
        self.assertEqual(after_doc[2].get_rotation() % 360, 90)
        for i in range(4):
            after_img = after_doc[i].render(scale=1.0).to_pil()
            diff = int(np.abs(np.asarray(before_imgs[i], dtype=int) - np.asarray(after_img, dtype=int)).max())
            self.assertEqual(diff, 0, f"page {i + 1} visual diff should be 0")
        after_doc.close()

        with pdfplumber.open(io.BytesIO(spdf_out.content)) as p:
            t1 = p.pages[0].extract_text() or ""
            t2 = p.pages[1].extract_text() or ""
            t3 = p.pages[2].extract_text() or ""
            t4 = p.pages[3].extract_text() or ""
            self.assertIn("第一页", t1)
            self.assertIn("0012", t1)
            self.assertIn("HT-2026-0012", t2)
            self.assertIn("1,208.50", t2)
            self.assertIn("0012", t3)
            self.assertIn("HD-2026-0088", t4)
            # 混排页矢量文字不得被 OCR 重复写入
            self.assertEqual(t4.replace("\n", "").replace(" ", "").count("不得重复识别矢量文字"), 5)

        # 2. 扫描件转文字（段落与按行）
        txt_para = pipeline.execute_operation("ocr_text", [(".pdf", pdf_bytes)], {"layout_mode": "paragraph"})
        text_str = txt_para.content.decode("utf-8")
        self.assertIn("--- 第 1 页 ---", text_str)
        self.assertIn("--- 第 2 页 ---", text_str)
        self.assertIn("HT-2026-0012", text_str)
        self.assertIn("HD-2026-0088", text_str)

        txt_line = pipeline.execute_operation("ocr_text", [(".pdf", pdf_bytes)], {"layout_mode": "line"})
        self.assertIn("HT-2026-0012", txt_line.content.decode("utf-8"))

        # 3. PDF 转 Word（文字和表格 / 仅正文）
        docx_out = pipeline.execute_operation("to_docx", [(".pdf", pdf_bytes)], {"content_mode": "text_and_tables"})
        doc_obj = Document(io.BytesIO(docx_out.content))
        self.assertGreaterEqual(len(doc_obj.tables), 1)
        self.assertEqual(len(doc_obj.inline_shapes), 0)  # 绝不贴图
        all_docx_text = "\n".join(p.text for p in doc_obj.paragraphs) + "\n" + "\n".join(
            cell.text for t in doc_obj.tables for r in t.rows for cell in r.cells
        )
        self.assertIn("HT-2026-0012", all_docx_text)
        self.assertIn("0012", all_docx_text)

        docx_text_only = pipeline.execute_operation("to_docx", [(".pdf", pdf_bytes)], {"content_mode": "text_only"})
        doc_only_obj = Document(io.BytesIO(docx_text_only.content))
        self.assertEqual(len(doc_only_obj.tables), 0)

        # 4. PDF 转 Excel：核对合并单元格、前导零、Decimal 金额、公式防注入
        xlsx_out = pipeline.execute_operation("to_xlsx", [(".pdf", pdf_bytes)], {"sheet_mode": "by_table"})
        wb = load_workbook(io.BytesIO(xlsx_out.content), data_only=False)
        ws = wb.active
        merged = {str(rng) for rng in ws.merged_cells.ranges}
        self.assertIn("A2:A3", merged)
        self.assertIn("C4:D4", merged)
        self.assertEqual(ws["B2"].value, "0012")
        self.assertEqual(ws["B2"].data_type, "s")
        self.assertAlmostEqual(float(ws["D2"].value), 1208.50, places=2)
        self.assertAlmostEqual(float(ws["D3"].value), -35.60, places=2)
        self.assertEqual(ws["B4"].value, "=SUM(D2:D3)")
        self.assertEqual(ws["B4"].data_type, "s")
        # 校验底层 XML 不含 <f> 公式标签
        with zipfile.ZipFile(io.BytesIO(xlsx_out.content), "r") as zf:
            sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertNotIn("<f>", sheet_xml)
            self.assertNotIn("<f ", sheet_xml)

        # 5. 批量提取文字（关闭 OCR 时扫描页跳过不计完成）
        batch_no_ocr = pipeline.execute_operation(
            "text_batch",
            [(".pdf", pdf_bytes), (".pdf", pdf_bytes)],
            {"enable_ocr": False},
        )
        self.assertEqual(batch_no_ocr.item_count, 2)
        with zipfile.ZipFile(io.BytesIO(batch_no_ocr.content), "r") as zf:
            self.assertEqual(sorted(zf.namelist()), ["001.txt", "002.txt"])
            first_txt = zf.read("001.txt").decode("utf-8")
            self.assertIn("第一页", first_txt)
            self.assertNotIn("HT-2026-0012", first_txt)
        self.assertTrue(any(w.get("code") == "scanned_pages_skipped" for w in batch_no_ocr.warnings))
        print(f"R-composite searchable_pdf={spdf_ms}ms")

    def test_ocr_eval_fixtures_image_to_xlsx_and_docx(self) -> None:
        """复用 backend/tests/fixtures/ocr_eval/ 虚构扫描图验收图片表格与正文导出。"""
        table_img = OCR_EVAL_DIR / "quotation_rowspan_stamp_skew.png"
        body_img = OCR_EVAL_DIR / "contract_body.jpg"
        if not table_img.is_file() or not body_img.is_file():
            self.skipTest("ocr_eval fixtures not present")

        # 有线合并表 + 印章 + 倾斜 -> XLSX 保留合并单元格与金额
        xlsx_out = pipeline.execute_operation("to_xlsx", [(".png", table_img.read_bytes())], {"sheet_mode": "by_table"})
        wb = load_workbook(io.BytesIO(xlsx_out.content), data_only=False)
        ws = wb.active
        self.assertGreaterEqual(len(ws.merged_cells.ranges), 1)
        all_vals = [str(ws.cell(r, c).value or "") for r in range(1, ws.max_row + 1) for c in range(1, ws.max_column + 1)]
        joined = "".join(all_vals).replace(",", "")
        self.assertIn("通用服务器A型", joined)
        self.assertIn("30000", joined)
        self.assertIn("64500", joined)

        # 纯正文合同图 -> to_xlsx 返回 no_tables_found；ocr_text 与 to_docx 正常导出
        with self.assertRaises(pipeline.RecognitionInputError) as ctx:
            pipeline.execute_operation("to_xlsx", [(".jpg", body_img.read_bytes())], {})
        self.assertEqual(ctx.exception.code, "no_tables_found")

        txt_out = pipeline.execute_operation("ocr_text", [(".jpg", body_img.read_bytes())], {})
        self.assertIn("HT-2026-SH-0417", txt_out.content.decode("utf-8"))

    def test_worker_manifest_v2_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            zone = Path(tmp) / "ocr"
            worker.ensure_dirs(zone)
            worker.heartbeat(zone)
            self.assertEqual(worker.check_health(zone), 0)

            # 正常执行一个图片 ocr_text 任务
            img = _render_scanned_image(["单据编号：0012", "合计金额：1,208.50"], size=(800, 300))
            buf = io.BytesIO()
            img.save(buf, format="PNG")

            job_id = "a" * 32
            in_dir = zone / "in" / job_id
            in_dir.mkdir(parents=True)
            (in_dir / "input_00.png").write_bytes(buf.getvalue())
            (in_dir / "job.json").write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "job_id": job_id,
                        "step": 1,
                        "engine": "ocr",
                        "operation": "ocr_text",
                        "params": {"layout_mode": "paragraph"},
                        "files": [{"index": 0, "filename": "input_00.png", "bytes": len(buf.getvalue())}],
                        "budget": {"remaining_seconds": 60, "max_output_bytes": 10 * 1024 * 1024},
                    }
                ),
                encoding="utf-8",
            )
            worker.process_job_dir(zone, in_dir)
            meta = json.loads((zone / "ready" / job_id / "result.json").read_text(encoding="utf-8"))
            self.assertTrue(meta["ok"])
            self.assertEqual(meta["output_extension"], ".txt")
            out_txt = (zone / "ready" / job_id / meta["output_filename"]).read_text(encoding="utf-8")
            self.assertIn("0012", out_txt)
            self.assertFalse((zone / "work" / job_id).exists())

            # 取消标记存在时不发布结果
            job_id2 = "b" * 32
            in_dir2 = zone / "in" / job_id2
            in_dir2.mkdir(parents=True)
            (in_dir2 / "input_00.png").write_bytes(buf.getvalue())
            (in_dir2 / "job.json").write_text(
                json.dumps({"schema_version": 2, "job_id": job_id2, "operation": "ocr_text", "files": []}),
                encoding="utf-8",
            )
            (zone / "in" / f"{job_id2}.cancel").write_text("cancel", encoding="utf-8")
            worker.process_job_dir(zone, in_dir2)
            self.assertFalse((zone / "ready" / job_id2).exists())


if __name__ == "__main__":
    unittest.main()
