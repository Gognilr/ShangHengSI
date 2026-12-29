"""识别结果导出器：UTF-8 TXT、可编辑 DOCX、可编辑 XLSX（TB2-03）。

设计约束：
- 无任何主站业务、数据库、会话或审计依赖；
- DOCX 必须输出真实可编辑的段落与表格（含行列合并、表头加粗、边框），严禁整页贴图；
- XLSX 必须保留行列、合并单元格、空单元格、前导零（编号按文本 `@` 存储）、
  负数与小数（金额用 Decimal 精确写入，不得使用浮点数），并防止来源字符串被 Excel 当作公式执行。
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


class NoTablesFoundError(Exception):
    """输入文档中未检测到可靠表格时抛出。"""


@dataclass(frozen=True)
class ExportTableCell:
    row: int  # 1-based
    col: int  # 1-based
    row_span: int
    col_span: int
    text: str


@dataclass(frozen=True)
class ExportTable:
    page_no: int
    table_index: int  # 页内序号，1-based
    row_count: int
    column_count: int
    cells: tuple[ExportTableCell, ...]
    top: float = 0.0


@dataclass(frozen=True)
class ExportBlock:
    """页内单个有序元素：段落（paragraph）或表格（table）。"""

    kind: str  # "paragraph" | "table"
    top: float
    text: str = ""
    lines: tuple[str, ...] = ()
    table: ExportTable | None = None


@dataclass
class RecognizedPage:
    page_no: int
    source_kind: str  # "text" | "scanned" | "mixed" | "image" | "skipped"
    blocks: list[ExportBlock] = field(default_factory=list)
    line_texts: list[str] = field(default_factory=list)
    tables: list[ExportTable] = field(default_factory=list)
    low_confidence: bool = False
    empty: bool = False


@dataclass
class RecognizedDocument:
    page_count: int
    pages: list[RecognizedPage] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)


# --- 单元格数值解析与公式注入防护 ---
# 匹配带可选正负号、可选千分位逗号、可选小数部分的纯数字（如 1,208.50 / -35.6 / 100 / 0.50）
_NUMBER_RE = re.compile(r"\A([+-])?(?:(\d{1,3}(?:,\d{3})+)|(\d+))(?:\.(\d+))?\Z")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def parse_excel_cell_value(raw: str) -> tuple[Any, str | None, bool]:
    """解析表格单元格文本，返回 (写入值, number_format, force_string)。

    规则：
    1. 空值返回 ("", None, True)；
    2. 含前导零的多位整数（如 "0012"、"0085"）保持字符串 + "@" 格式，绝不丢前导零；
    3. 有效整数或小数（含负数、千分位如 "1,208.50"、"-45.5"）转为 `Decimal` 精确写入，
       避免浮点精度误差；
    4. 其余非纯数字文本一律 `force_string=True`（即使以 `=`, `+`, `-`, `@` 开头，
       也在 openpyxl 中强制标记为字符串类型，绝不作为公式执行）。
    """
    text = (raw or "").strip()
    if not text:
        return "", None, True

    m = _NUMBER_RE.fullmatch(text)
    if m:
        sign, comma_int, plain_int, frac = m.groups()
        # 前导零编号（如 "0012"、"0123"）：长度 > 1 且以 0 开头且无小数点，按文本保留前导零
        if plain_int is not None and len(plain_int) > 1 and plain_int.startswith("0") and frac is None:
            return text, "@", True
        # 带前导 "+" 的编号/电话风格字符串（如 "+8613800138000"）不作为公式也不丢 "+"
        if sign == "+" and comma_int is None and frac is None:
            return text, "@", True
        # 超长数字串（≥15 位，如银行账号、身份证号、单据号）按文本保留，避免 Excel 科学计数法截断
        digits_only = (comma_int or plain_int or "").replace(",", "")
        if len(digits_only) >= 15 and frac is None:
            return text, "@", True
        try:
            dec = Decimal(text.replace(",", ""))
        except InvalidOperation:
            return text, "@", True

        has_comma = comma_int is not None
        if frac is not None:
            dec_fmt = "0" * min(len(frac), 6)
            num_fmt = f"#,##0.{dec_fmt}" if has_comma else f"0.{dec_fmt}"
        else:
            num_fmt = "#,##0" if has_comma else "0"
        return dec, num_fmt, False

    return text, "@", True


# --- TXT 导出 ---

def export_text(doc: RecognizedDocument, *, layout_mode: str = "paragraph") -> bytes:
    """导出 UTF-8 纯文本，严格保留页序。"""
    sections: list[str] = []
    multi_page = doc.page_count > 1

    for page in doc.pages:
        if page.source_kind == "skipped":
            continue
        if layout_mode == "line":
            body_lines = [ln for ln in page.line_texts if ln.strip()]
            body = "\n".join(body_lines)
        else:
            parts: list[str] = []
            for blk in page.blocks:
                if blk.kind == "paragraph" and blk.text.strip():
                    parts.append(blk.text.strip())
                elif blk.kind == "table" and blk.table is not None:
                    rows_map: dict[int, list[ExportTableCell]] = {}
                    for c in blk.table.cells:
                        rows_map.setdefault(c.row, []).append(c)
                    for r in sorted(rows_map):
                        row_cells = sorted(rows_map[r], key=lambda x: x.col)
                        row_str = "\t".join(c.text.strip() for c in row_cells if c.text.strip())
                        if row_str:
                            parts.append(row_str)
            body = "\n\n".join(parts)

        if multi_page:
            header = f"--- 第 {page.page_no} 页 ---"
            sections.append(f"{header}\n{body}" if body else f"{header}\n（本页未识别到文字）")
        elif body:
            sections.append(body)

    content = "\n\n".join(sections).strip()
    if content:
        content += "\n"
    return content.encode("utf-8")


# --- DOCX 导出 ---

def _set_table_borders(table) -> None:
    """为 Word 表格设置清晰的细实线边框，便于直接编辑。"""
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "BFBFBF")
        borders.append(el)
    tbl_pr.append(borders)


def _write_docx_table(doc: Document, tbl: ExportTable) -> None:
    if tbl.row_count <= 0 or tbl.column_count <= 0:
        return
    word_tbl = doc.add_table(rows=tbl.row_count, cols=tbl.column_count)
    word_tbl.autofit = True
    _set_table_borders(word_tbl)

    # 先按左上主格写入文字与合并单元格
    for cell in tbl.cells:
        r0 = max(0, min(tbl.row_count - 1, cell.row - 1))
        c0 = max(0, min(tbl.column_count - 1, cell.col - 1))
        r1 = max(r0, min(tbl.row_count - 1, r0 + max(1, cell.row_span) - 1))
        c1 = max(c0, min(tbl.column_count - 1, c0 + max(1, cell.col_span) - 1))

        target = word_tbl.cell(r0, c0)
        if r1 > r0 or c1 > c0:
            target = target.merge(word_tbl.cell(r1, c1))
        target.text = cell.text
        if r0 == 0 and target.paragraphs:
            for run in target.paragraphs[0].runs:
                run.bold = True


def export_docx(doc_result: RecognizedDocument, *, content_mode: str = "text_and_tables") -> bytes:
    """导出可编辑 Word 文档（.docx），真实段落与表格，绝不贴图。"""
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal.font.size = Pt(10.5)
    rpr = normal.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), "Microsoft YaHei")

    written_pages = 0
    for page in doc_result.pages:
        if page.source_kind == "skipped":
            continue
        if written_pages > 0:
            doc.add_page_break()
        written_pages += 1

        page_has_content = False
        for blk in page.blocks:
            if blk.kind == "paragraph" and blk.text.strip():
                doc.add_paragraph(blk.text.strip())
                page_has_content = True
            elif blk.kind == "table" and blk.table is not None:
                if content_mode == "text_only":
                    # 仅正文模式：将表格按行展平为可编辑段落，不丢内容也不建表框
                    rows_map: dict[int, list[ExportTableCell]] = {}
                    for c in blk.table.cells:
                        rows_map.setdefault(c.row, []).append(c)
                    for r in sorted(rows_map):
                        row_cells = sorted(rows_map[r], key=lambda x: x.col)
                        line = "  ".join(c.text.strip() for c in row_cells if c.text.strip())
                        if line:
                            doc.add_paragraph(line)
                            page_has_content = True
                else:
                    _write_docx_table(doc, blk.table)
                    page_has_content = True

        if not page_has_content:
            doc.add_paragraph("（本页未识别到文字）")

    if written_pages == 0:
        doc.add_paragraph("（未识别到可导出内容）")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# --- XLSX 导出 ---

_THIN_SIDE = Side(border_style="thin", color="BFBFBF")
_CELL_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)
_HEADER_FILL = PatternFill(fill_type="solid", start_color="F0F4F8", end_color="F0F4F8")
_HEADER_FONT = Font(name="Microsoft YaHei", size=10, bold=True)
_BODY_FONT = Font(name="Microsoft YaHei", size=10, bold=False)


def _write_table_to_sheet(ws, tbl: ExportTable, start_row: int) -> int:
    """将一张表写入 openpyxl 工作表，返回下一张表可起始的行号。"""
    # 先填充边框与空单元格
    for r in range(start_row, start_row + tbl.row_count):
        for c in range(1, tbl.column_count + 1):
            cell = ws.cell(row=r, column=c)
            cell.border = _CELL_BORDER
            cell.font = _HEADER_FONT if r == start_row else _BODY_FONT
            if r == start_row:
                cell.fill = _HEADER_FILL
            cell.alignment = Alignment(vertical="center", wrap_text=True)

    for item in tbl.cells:
        r0 = start_row + item.row - 1
        c0 = item.col
        r1 = r0 + max(1, item.row_span) - 1
        c1 = c0 + max(1, item.col_span) - 1

        val, num_fmt, force_str = parse_excel_cell_value(item.text)
        cell = ws.cell(row=r0, column=c0)
        if force_str:
            # 显式使用字符串类型：避免 openpyxl 将以 "=" 开头的内容序列化为 <f> 公式节点
            cell.value = val
            cell.data_type = "s"
            if num_fmt:
                cell.number_format = num_fmt
            if isinstance(val, str) and val and val[0] in _FORMULA_PREFIXES:
                cell.quotePrefix = True
        else:
            cell.value = val
            if num_fmt:
                cell.number_format = num_fmt
            cell.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)

        if r1 > r0 or c1 > c0:
            ws.merge_cells(start_row=r0, start_column=c0, end_row=r1, end_column=c1)

    # 估算并设置列宽（限制在 10~42 字符之间）
    for col_idx in range(1, tbl.column_count + 1):
        col_letter = get_column_letter(col_idx)
        max_len = 8
        for r in range(start_row, start_row + tbl.row_count):
            v = ws.cell(row=r, column=col_idx).value
            if v is not None:
                s = str(v)
                # 汉字按 2 字符宽估算
                est = sum(2 if ord(ch) > 127 else 1 for ch in s.splitlines()[0]) if s else 0
                if est > max_len:
                    max_len = est
        existing_w = ws.column_dimensions[col_letter].width or 0
        ws.column_dimensions[col_letter].width = max(existing_w, min(42, max(10, max_len + 3)))

    return start_row + tbl.row_count + 2


def export_xlsx(doc_result: RecognizedDocument, *, sheet_mode: str = "by_table") -> bytes:
    """导出可编辑 Excel 工作簿（.xlsx），无可靠表格时抛出 NoTablesFoundError。"""
    all_tables: list[ExportTable] = []
    for page in doc_result.pages:
        all_tables.extend(page.tables)

    if not all_tables:
        raise NoTablesFoundError("未检测到可靠表格，推荐使用“扫描件转文字”或“PDF 转文本”。")

    wb = Workbook()
    # 移除默认空表，按模式创建规范命名的工作表
    default_ws = wb.active
    wb.remove(default_ws)

    if sheet_mode == "by_page":
        by_page: dict[int, list[ExportTable]] = {}
        for tbl in all_tables:
            by_page.setdefault(tbl.page_no, []).append(tbl)
        for page_no in sorted(by_page):
            ws = wb.create_sheet(title=f"第{page_no}页"[:31])
            cursor = 1
            for tbl in by_page[page_no]:
                cursor = _write_table_to_sheet(ws, tbl, cursor)
    else:
        for idx, tbl in enumerate(all_tables, start=1):
            title = f"表{idx}_第{tbl.page_no}页" if doc_result.page_count > 1 else f"表{idx}"
            ws = wb.create_sheet(title=title[:31])
            _write_table_to_sheet(ws, tbl, 1)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
