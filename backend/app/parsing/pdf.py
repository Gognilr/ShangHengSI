"""PDF 解析（M3-03 文字页部分，SPEC 8.5，设计 docs/design/M3.md 第四节，open_questions Q-16、Q-61）。

文字页用 pdfplumber：表格单元格出 table_cell 节点，表格区域内的文字行不再重复出段落节点（Q-16），
其余文字行按纵向间距合并为文本块。bbox 为 [x0, top, x1, bottom]，PDF 点，页面显示方向，原点在左上角
（pdfplumber 的字符坐标已按 /Rotate 换算）。扫描页（M3-04）用 pypdfium2 以 200 DPI 渲染（渲染结果已含 /Rotate），
交给 ocr.recognize，行坐标除以渲染比例换算回 PDF 点，再按相同规则合并为块；线框表格转为 table_cell（ocr_table，V34-D-02）。
文字页上没有矢量文字覆盖的独立大图（回单截图、执照、证书扫描，V35-C-01）只裁该区域 OCR，同样计 1 页 OCR。
解析失败只抛出 ParseError，消息是固定的中文原因，不含原文和异常消息。
"""
import io
import logging
import math
import re
import time
from dataclasses import asdict, dataclass, field
from types import SimpleNamespace

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect

from . import ocr, ocr_table
from .clause_no import manual_clause_no
from .model import (
    LOW_OCR_CONF,
    MAX_PDF_PAGES,
    DocxGrid,
    DocxGridTable,
    ParsedFile,
    ParsedNode,
    ParseError,
    build_grid_table,
    is_app_watermark,
)

try:
    from app.redaction import tables as table_tools
except ImportError:  # 匿名工具箱独立构建不引入主站脱敏模块
    table_tools = None

PARSER_VERSION = "pdf-2"
TEXT_PAGE_MIN_CHARS = 20  # SPEC 8.5，去掉空白后的字符数

MSG_CORRUPT = "PDF 文件无法读取，可能已损坏或已加密"
MSG_TOO_MANY_PAGES = "PDF 超过 200 页"
MSG_NO_TEXT = "未能从文件中识别出文字"
MSG_PASSWORD = "此 PDF 需要打开密码，请输入投标方提供的密码"


class PdfPasswordError(ParseError):
    """PDF 需要密码或密码不正确，不带出第三方异常内容。"""

OCR_DPI = 200
MAX_OCR_SIDE = 4000  # 渲染后长边上限（像素），超大页面降低渲染比例
MAX_LOW_CONF_PAGES = 10  # 低置信警告最多逐页列出的页数

log = logging.getLogger(__name__)

_WS = re.compile(r"\s+")


@dataclass
class PdfInfo:
    page_count: int
    scanned_pages: list[int]  # 需要 OCR 的页码（从 1 开始），含只识别图片区域的页
    region_pages: list[int] = field(default_factory=list)  # 其中只识别图片区域的页（V35-C-01）：名额不足时不识别、不失败


def _open(data: bytes, password: str | None = None, max_pages: int | None = None):
    pdf = None
    try:
        pdf = pdfplumber.open(io.BytesIO(data), password=password)
        n = len(pdf.pages)
    except Exception as exc:  # noqa: BLE001 —— 任何读取失败都只给固定提示，不带异常消息
        if pdf is not None:
            pdf.close()
        # pdfplumber 把 pdfminer 的异常包成 PdfminerException，原异常在 args[0]
        wrong = isinstance(exc, PDFPasswordIncorrect) or any(isinstance(a, PDFPasswordIncorrect) for a in exc.args)
        if wrong and password is not None:
            # 既有审核 / 会话不传密码，仍沿用原提示；标书显式传空串检测加密。
            raise PdfPasswordError(MSG_PASSWORD) from None
        raise ParseError(MSG_CORRUPT) from None
    limit = MAX_PDF_PAGES if max_pages is None else max_pages
    if n > limit:
        pdf.close()
        raise ParseError(MSG_TOO_MANY_PAGES if max_pages is None else f"PDF 超过 {limit} 页")
    if n == 0:
        pdf.close()
        raise ParseError(MSG_CORRUPT)
    return pdf


def _dedupe(page):
    try:
        return page.dedupe_chars()
    except Exception:  # noqa: BLE001
        raise ParseError(MSG_CORRUPT) from None


def _is_scanned(page) -> bool:
    return len(_WS.sub("", page.extract_text() or "")) < TEXT_PAGE_MIN_CHARS


# 独立大图（V35-C-01，按两组公开标书定）：合并相互重叠的图片后，面积 ≥ 页面 4%、短边 ≥ 90 点、长边 ≥ 140 点
# （约 3.2 × 4.9 厘米：证书缩略图以上；印章、签名、窄条页眉图不到），且框内矢量文字不超过 5 个字
REGION_MIN_AREA = 0.04
REGION_MIN_SIDE = 90.0
REGION_MIN_LONG = 140.0
REGION_MAX_CHARS = 5


def _image_regions(page) -> list[tuple[float, float, float, float]]:
    """文字页上需要局部 OCR 的图片区域（PDF 点，页面显示方向）。"""
    boxes = [[max(0, im['x0']), max(0, im['top']), min(page.width, im['x1']), min(page.height, im['bottom'])]
             for im in page.images]
    boxes = [b for b in boxes if b[0] < b[2] and b[1] < b[3]]
    merged: list[list[float]] = []
    for b in sorted(boxes):  # 切成多条的图片、叠放的图片合为一个区域
        for m in merged:
            if b[0] <= m[2] + 2 and b[2] >= m[0] - 2 and b[1] <= m[3] + 2 and b[3] >= m[1] - 2:
                m[:] = [min(m[0], b[0]), min(m[1], b[1]), max(m[2], b[2]), max(m[3], b[3])]
                break
        else:
            merged.append(list(b))
    page_area = float(page.width * page.height)
    out = []
    for x0, top, x1, bottom in merged:
        w, h = x1 - x0, bottom - top
        if w * h < page_area * REGION_MIN_AREA or min(w, h) < REGION_MIN_SIDE or max(w, h) < REGION_MIN_LONG:
            continue
        inside = sum(1 for c in page.chars if c["text"].strip()
                     and x0 <= (c["x0"] + c["x1"]) / 2 <= x1 and top <= (c["top"] + c["bottom"]) / 2 <= bottom)
        if inside <= REGION_MAX_CHARS:
            out.append((x0, top, x1, bottom))
    return out


def _is_mixed(page) -> bool:
    if len(_WS.sub("", page.extract_text() or "")) >= 200:
        return False
    # 图片先裁到页面，再按横向条带求并集面积，重叠图片不重复计数。
    boxes = [(max(0, im['x0']), max(0, im['top']), min(page.width, im['x1']),
              min(page.height, im['bottom'])) for im in page.images]
    boxes = [b for b in boxes if b[0] < b[2] and b[1] < b[3]]
    xs = sorted({x for b in boxes for x in (b[0], b[2])})
    area = 0.0
    for left, right in zip(xs, xs[1:]):
        intervals = sorted((b[1], b[3]) for b in boxes if b[0] < right and b[2] > left)
        covered, end = 0.0, 0.0
        for top, bottom in intervals:
            covered += max(0, bottom - max(top, end))
            end = max(end, bottom)
        area += (right - left) * covered
    return area >= page.width * page.height * 0.5


def inspect_pdf(data: bytes, *, password: str | None = None, max_pages: int | None = None) -> PdfInfo:
    """页数与需要 OCR 的页码。"""
    with _open(data, password, max_pages) as pdf:
        try:
            scanned, regions = [], []
            for i, raw in enumerate(pdf.pages, start=1):
                page = _dedupe(raw)
                if _is_scanned(page) or _is_mixed(page):
                    scanned.append(i)
                elif _image_regions(page):
                    scanned.append(i)
                    regions.append(i)
        except ParseError:
            raise
        except Exception:  # noqa: BLE001
            raise ParseError(MSG_CORRUPT) from None
        return PdfInfo(page_count=len(pdf.pages), scanned_pages=scanned, region_pages=regions)


_join = ocr.join_text


def _in_bbox(line: dict, bbox) -> bool:
    cx, cy = (line["x0"] + line["x1"]) / 2, (line["top"] + line["bottom"]) / 2
    return bbox[0] <= cx <= bbox[2] and bbox[1] <= cy <= bbox[3]


def _merge_blocks(lines: list[dict]) -> list[tuple[str, list[float]]]:
    """文本行合并为块：行间距 ≤ max(3, 0.6 × 上一行高度)，且下一行不以条款编号开头。"""
    blocks: list[list[dict]] = []
    for ln in sorted(lines, key=lambda d: (d["top"], d["x0"])):
        if blocks:
            prev = blocks[-1][-1]
            gap = ln["top"] - prev["bottom"]
            if gap <= max(3.0, 0.6 * (prev["bottom"] - prev["top"])) and manual_clause_no(ln["text"].strip()) is None:
                blocks[-1].append(ln)
                continue
        blocks.append([ln])
    out = []
    for blk in blocks:
        text = _join([b["text"].strip() for b in blk])
        bbox = [
            round(min(b["x0"] for b in blk), 2), round(min(b["top"] for b in blk), 2),
            round(max(b["x1"] for b in blk), 2), round(max(b["bottom"] for b in blk), 2),
        ]
        out.append((text, bbox))
    return out


_TEXT_STRATEGY = {"vertical_strategy": "text", "horizontal_strategy": "text"}
WORD_MERGE_X = 3.5  # 无线框信息表词块水平合并阈值（pt，V38-P-01 实测建议 ≤ 3.5 pt）
_PAREN_SUFFIX = re.compile(r"[（(][^）)]{0,16}[）)]")
_SENTENCE_PUNCT = re.compile(r"[。；;？?！!]")
_DATE_LIKE = re.compile(r"(?:19|20)\d{2}[-/.年]\d{1,2}")


@dataclass
class PdfTableCell:
    row: int  # 1-based
    col: int  # 1-based
    row_span: int
    col_span: int
    text: str
    bbox: list[float]


@dataclass
class PdfTable:
    bbox: tuple[float, float, float, float]
    row_count: int
    column_count: int
    cells: list[PdfTableCell]

    def to_grid_table(self, loc: str) -> DocxGridTable:
        """导出 version=1 逻辑网格表（供 V38-G-01 复用；空主格保留格位，被合并子格指向左上主格）。"""
        return build_grid_table(
            loc,
            self.row_count,
            self.column_count,
            [(c.row, c.col, c.row_span, c.col_span) for c in self.cells],
        )


def _cluster_coords(values: list[float], tol: float = 1.5) -> list[float]:
    if not values:
        return []
    ordered = sorted(values)
    groups: list[list[float]] = [[ordered[0]]]
    for v in ordered[1:]:
        if v - groups[-1][-1] <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [sum(g) / len(g) for g in groups]


def _nearest_idx(coords: list[float], target: float) -> int:
    return min(range(len(coords)), key=lambda i: abs(coords[i] - target))


def _same_bbox(a, b, tol: float = 1.0) -> bool:
    if a is None or b is None:
        return False
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _extract_table_spans(table) -> PdfTable:
    """从 pdfplumber Table 同步计算每格的 row_span / col_span（V38-S-02）。

    空主格保留格位；被合并覆盖的 None（或重复同 bbox）子格归属左上主格，不重复产出。
    """
    raw_rows = table.extract() or []
    nrows = len(table.rows)
    ncols = max((len(r.cells) for r in table.rows), default=0)
    if nrows == 0 or ncols == 0:
        return PdfTable(bbox=tuple(table.bbox), row_count=0, column_count=0, cells=[])

    all_xs = [v for r in table.rows for c in r.cells if c is not None for v in (c[0], c[2])]
    all_ys = [v for r in table.rows for c in r.cells if c is not None for v in (c[1], c[3])]
    xs = _cluster_coords(all_xs, tol=1.5)
    ys = _cluster_coords(all_ys, tol=1.5)

    col_x0: list[float | None] = []
    for j in range(ncols):
        vals = [r.cells[j][0] for r in table.rows if j < len(r.cells) and r.cells[j] is not None]
        col_x0.append(min(vals) if vals else (xs[j] if len(xs) == ncols + 1 else None))
    row_y0: list[float | None] = []
    for i in range(nrows):
        vals = [c[1] for c in table.rows[i].cells if c is not None]
        row_y0.append(min(vals) if vals else (ys[i] if len(ys) == nrows + 1 else None))

    covered: set[tuple[int, int]] = set()
    out_cells: list[PdfTableCell] = []
    for i, row in enumerate(table.rows):
        for j, cell_bbox in enumerate(row.cells):
            if cell_bbox is None or (i, j) in covered:
                continue
            x0, top, x1, bottom = cell_bbox
            if len(xs) == ncols + 1:
                col_span = max(1, min(ncols - j, _nearest_idx(xs, x1) - j))
            else:
                col_span = 1
                for k in range(j + 1, ncols):
                    if col_x0[k] is not None and col_x0[k] < x1 - 1.5:
                        col_span += 1
                    else:
                        break
            # 不覆盖同行中独立非空单元格
            for cc in range(j + 1, min(ncols, j + col_span)):
                other = row.cells[cc] if cc < len(row.cells) else None
                if other is not None and not _same_bbox(other, cell_bbox):
                    col_span = cc - j
                    break

            if len(ys) == nrows + 1:
                row_span = max(1, min(nrows - i, _nearest_idx(ys, bottom) - i))
            else:
                row_span = 1
                for r in range(i + 1, nrows):
                    if row_y0[r] is not None and row_y0[r] < bottom - 1.5:
                        row_span += 1
                    else:
                        break
            # 不覆盖下方独立非空单元格
            for rr in range(i + 1, min(nrows, i + row_span)):
                conflict = False
                for cc in range(j, min(len(table.rows[rr].cells), j + col_span)):
                    other = table.rows[rr].cells[cc]
                    if other is not None and not _same_bbox(other, cell_bbox):
                        conflict = True
                        break
                if conflict:
                    row_span = rr - i
                    break

            for rr in range(i, i + row_span):
                for cc in range(j, j + col_span):
                    covered.add((rr, cc))

            raw_text = raw_rows[i][j] if i < len(raw_rows) and j < len(raw_rows[i]) else ""
            text = _WS.sub(" ", raw_text or "").strip()
            out_cells.append(
                PdfTableCell(
                    row=i + 1,
                    col=j + 1,
                    row_span=row_span,
                    col_span=col_span,
                    text=text,
                    bbox=[round(x0, 2), round(top, 2), round(x1, 2), round(bottom, 2)],
                )
            )
    return PdfTable(bbox=tuple(table.bbox), row_count=nrows, column_count=ncols, cells=out_cells)


def _known_info_header(text: str) -> bool:
    """复用 redaction/tables.py 已知表头词表判断是否为信息表列名。"""
    if table_tools is None:
        return False
    s = _WS.sub("", text or "").rstrip(":：")
    if not s or len(s) > 18 or table_tools._numeric_cell(s) or _SENTENCE_PUNCT.search(s):
        return False
    if (table_tools.header_kind(s) or table_tools.information_category(s)
            or s in table_tools._OTHER_COLUMNS or table_tools._UNIT_HEADER.fullmatch(s)):
        return True
    core = _PAREN_SUFFIX.sub("", s).rstrip(":：")
    if not core or core == s:
        return False
    return bool(table_tools.header_kind(core) or table_tools.information_category(core)
                or core in table_tools._OTHER_COLUMNS or table_tools._UNIT_HEADER.fullmatch(core))


def _visual_lines_for_info(page) -> list[list[list]]:
    """按 ≤ 3.5 pt 词块合并阈值构建视觉行，每行是按 x0 排序的段列表 [x0, top, x1, bottom, text]。"""
    words = page.extract_words(x_tolerance=3.0, y_tolerance=3.0, keep_blank_chars=False) or []
    words = [w for w in words if (w.get("text") or "").strip()]
    if not words:
        return []
    words.sort(key=lambda w: ((w["top"] + w["bottom"]) / 2, w["x0"]))
    rows: list[list[dict]] = []
    for w in words:
        cy = (w["top"] + w["bottom"]) / 2
        h = max(1.0, w["bottom"] - w["top"])
        placed = False
        for row in reversed(rows[-3:]):
            r_top = min(x["top"] for x in row)
            r_bot = max(x["bottom"] for x in row)
            r_cy = (r_top + r_bot) / 2
            r_h = max(1.0, r_bot - r_top)
            overlap = min(w["bottom"], r_bot) - max(w["top"], r_top)
            if abs(cy - r_cy) <= 0.5 * max(h, r_h) or overlap >= 0.4 * min(h, r_h):
                row.append(w)
                placed = True
                break
        if not placed:
            rows.append([w])
    rows.sort(key=lambda r: min(w["top"] for w in r))
    vlines: list[list[list]] = []
    for row in rows:
        row.sort(key=lambda w: w["x0"])
        segs: list[list] = []
        for w in row:
            txt = _WS.sub(" ", w["text"]).strip()
            if segs and w["x0"] - segs[-1][2] <= WORD_MERGE_X:
                segs[-1][2] = max(segs[-1][2], float(w["x1"]))
                segs[-1][1] = min(segs[-1][1], float(w["top"]))
                segs[-1][3] = max(segs[-1][3], float(w["bottom"]))
                segs[-1][4] = _join([segs[-1][4], txt])
            else:
                segs.append([float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"]), txt])
        if segs:
            vlines.append(segs)
    return vlines


def _is_info_header_segs(segs: list[list]) -> bool:
    if len(segs) < 3:
        return False
    full_text = " ".join(s[4] for s in segs)
    if manual_clause_no(full_text) is not None or _SENTENCE_PUNCT.search(full_text):
        return False
    if any(table_tools._numeric_cell(s[4]) or len(_WS.sub("", s[4])) > 18 for s in segs):
        return False
    known = sum(1 for s in segs if _known_info_header(s[4]))
    return known >= 2 and (known >= 3 or known / len(segs) >= 0.4)


def _merge_header_rows(row1: list[list], row2: list[list]) -> list[list] | None:
    """尝试把两行折行表头按 X 重叠合并为单行表头段列表。"""
    if not row1 or not row2:
        return None
    full2 = " ".join(s[4] for s in row2)
    if manual_clause_no(full2) is not None or _SENTENCE_PUNCT.search(full2):
        return None
    if any(table_tools._numeric_cell(s[4]) or _DATE_LIKE.search(s[4]) for s in row2):
        return None
    merged = [list(s) for s in row1]
    for s2 in row2:
        cx2 = (s2[0] + s2[2]) / 2
        best_idx = None
        best_score = -1.0
        for idx, m in enumerate(merged):
            ov = min(m[2], s2[2]) - max(m[0], s2[0])
            if ov > 0:
                if ov > best_score:
                    best_score, best_idx = ov, idx
            else:
                dist = abs(cx2 - (m[0] + m[2]) / 2)
                if dist <= max(18.0, (m[2] - m[0]) * 0.8) and best_score < 0:
                    best_idx = idx
        if best_idx is not None:
            m = merged[best_idx]
            m[0] = min(m[0], s2[0])
            m[1] = min(m[1], s2[1])
            m[2] = max(m[2], s2[2])
            m[3] = max(m[3], s2[3])
            m[4] = _join([m[4], s2[4]])
        else:
            merged.append(list(s2))
    merged.sort(key=lambda s: s[0])
    # 合并后列区间不能严重重叠
    for a, b in zip(merged, merged[1:]):
        if a[2] - b[0] > 4.0:
            return None
    return merged


def _assign_seg_col(seg: list, col_ranges: list[list[float]]) -> int:
    """将词段映射到最匹配的列索引。"""
    ncols = len(col_ranges)
    mids = [(col_ranges[k][1] + col_ranges[k + 1][0]) / 2 for k in range(ncols - 1)]
    sx0, sx1 = seg[0], seg[2]
    scx = (sx0 + sx1) / 2
    best_col, best_ov = 0, -1.0
    for k in range(ncols):
        left = float("-inf") if k == 0 else mids[k - 1]
        right = float("inf") if k == ncols - 1 else mids[k]
        ov = min(sx1, right) - max(sx0, left)
        if ov > best_ov:
            best_ov, best_col = ov, k
    if best_ov > 0:
        return best_col
    for k, mid in enumerate(mids):
        if scx < mid:
            return k
    return ncols - 1


def _info_text_tables(page, occupied_boxes: list[tuple[float, float, float, float]]) -> list[PdfTable]:
    """无线框信息表兜底（V38-S-02）：复用已知表头词表，支持两行折行表头与首列空缺续行归并。"""
    vlines = _visual_lines_for_info(page)
    if len(vlines) < 3:
        return []
    page_w = float(page.width)
    # 过滤掉已落入报价表区域的视觉行
    if occupied_boxes:
        def _line_in_occ(segs):
            x0 = min(s[0] for s in segs)
            top = min(s[1] for s in segs)
            x1 = max(s[2] for s in segs)
            bot = max(s[3] for s in segs)
            cx, cy = (x0 + x1) / 2, (top + bot) / 2
            return any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in occupied_boxes)
        vlines = [ln for ln in vlines if not _line_in_occ(ln)]
    if len(vlines) < 3:
        return []

    heights = [max(s[3] for s in ln) - min(s[1] for s in ln) for ln in vlines]
    med_h = sorted(heights)[len(heights) // 2] if heights else 10.0

    tables: list[PdfTable] = []
    i = 0
    while i < len(vlines) - 2:
        segs1 = vlines[i]
        header_segs = None
        body_start = i + 1

        single_ok = _is_info_header_segs(segs1)
        if i + 1 < len(vlines):
            gap12 = min(s[1] for s in vlines[i + 1]) - max(s[3] for s in segs1)
            if gap12 <= max(6.0, 1.3 * med_h):
                merged = _merge_header_rows(segs1, vlines[i + 1])
                if merged and _is_info_header_segs(merged):
                    known1 = sum(1 for s in segs1 if _known_info_header(s[4]))
                    known_m = sum(1 for s in merged if _known_info_header(s[4]))
                    if not single_ok or (len(vlines[i + 1]) <= len(segs1) and known_m >= known1):
                        header_segs = merged
                        body_start = i + 2
                elif merged and not single_ok and i + 2 < len(vlines):
                    gap23 = min(s[1] for s in vlines[i + 2]) - max(s[3] for s in vlines[i + 1])
                    if gap23 <= max(6.0, 1.3 * med_h):
                        merged3 = _merge_header_rows(merged, vlines[i + 2])
                        if merged3 and _is_info_header_segs(merged3):
                            header_segs = merged3
                            body_start = i + 3
        if header_segs is None and single_ok:
            header_segs = [list(s) for s in segs1]

        if header_segs is None:
            i += 1
            continue

        # 吸收表头后紧邻的 1~2 行折行表头续行（如某列文字折成 2~3 行，避免触发 sparse 截断）
        for _ in range(2):
            if body_start >= len(vlines):
                break
            nxt = vlines[body_start]
            gap_h = min(s[1] for s in nxt) - max(s[3] for s in header_segs)
            if gap_h > max(6.0, 1.3 * med_h) or len(nxt) >= len(header_segs):
                break
            merged_nxt = _merge_header_rows(header_segs, nxt)
            if merged_nxt and len(merged_nxt) == len(header_segs) and _is_info_header_segs(merged_nxt):
                header_segs = merged_nxt
                body_start += 1
            else:
                break

        ncols = len(header_segs)
        col_ranges = [[s[0], s[2]] for s in header_segs]
        data_rows: list[list[list | None]] = []  # 每行为 ncols 个 [x0, top, x1, bottom, text] 或 None
        sparse = 0
        last_bot = max(s[3] for s in header_segs)
        total_segs = 0
        aligned_segs = 0
        j = body_start
        while j < len(vlines):
            segs = vlines[j]
            line_top = min(s[1] for s in segs)
            line_bot = max(s[3] for s in segs)
            line_gap = line_top - last_bot
            if line_gap > max(40.0, 3.8 * med_h):
                break
            line_w = max(s[2] for s in segs) - min(s[0] for s in segs)
            # 宽段落（单格且超过页面宽度 55%）或单格叙述行判定
            is_wide_para = len(segs) == 1 and (line_w > page_w * 0.55 or len(_WS.sub("", segs[0][4])) > 28)
            if is_wide_para:
                sparse += 1
                if sparse >= 2:
                    break
                j += 1
                continue

            # 如果当前行恰好等于表头列数且分布合理，允许平滑扩展列槽范围（不重叠）
            if len(segs) == ncols:
                can_expand = True
                for k in range(ncols - 1):
                    if segs[k][2] >= segs[k + 1][0]:
                        can_expand = False
                        break
                if can_expand:
                    for k in range(ncols):
                        if k == 0 or segs[k][0] > col_ranges[k - 1][1]:
                            col_ranges[k][0] = min(col_ranges[k][0], segs[k][0])
                        if k == ncols - 1 or segs[k][2] < col_ranges[k + 1][0]:
                            col_ranges[k][1] = max(col_ranges[k][1], segs[k][2])

            mapped: list[list | None] = [None] * ncols
            row_aligned = 0
            for seg in segs:
                col = _assign_seg_col(seg, col_ranges)
                # 检查是否与该列槽存在合理对齐（中心或边界不剧烈偏离）
                c_left, c_right = col_ranges[col]
                if seg[2] >= c_left - 25.0 and seg[0] <= c_right + 25.0:
                    row_aligned += 1
                if mapped[col] is None:
                    mapped[col] = list(seg)
                else:
                    m = mapped[col]
                    m[0] = min(m[0], seg[0])
                    m[1] = min(m[1], seg[1])
                    m[2] = max(m[2], seg[2])
                    m[3] = max(m[3], seg[3])
                    m[4] = _join([m[4], seg[4]])

            filled = [k for k, cell in enumerate(mapped) if cell is not None]
            # 首列空缺续行归并
            if data_rows and 0 not in filled and 1 <= len(filled) < ncols and (
                len(filled) <= 2 or line_gap <= max(8.0, 1.3 * med_h)
            ):
                prev = data_rows[-1]
                for k in filled:
                    cell = mapped[k]
                    if prev[k] is None:
                        prev[k] = cell
                    else:
                        p = prev[k]
                        p[0] = min(p[0], cell[0])
                        p[1] = min(p[1], cell[1])
                        p[2] = max(p[2], cell[2])
                        p[3] = max(p[3], cell[3])
                        p[4] = _join([p[4], cell[4]])
                total_segs += len(segs)
                aligned_segs += row_aligned
                last_bot = line_bot
                sparse = 0
                j += 1
                continue

            if len(filled) >= 3:
                data_rows.append(mapped)
                total_segs += len(segs)
                aligned_segs += row_aligned
                last_bot = line_bot
                sparse = 0
            elif len(filled) == 2 and data_rows and line_gap <= max(10.0, 1.5 * med_h):
                # 偶发缺列的稀疏数据行，先记录但不重置多列门槛
                data_rows.append(mapped)
                total_segs += len(segs)
                aligned_segs += row_aligned
                last_bot = line_bot
                sparse = 0
            else:
                sparse += 1
                if sparse >= 2:
                    break
            j += 1

        # 验收门槛：后续连续 ≥ 2 行每行 ≥ 3 列稳定对齐
        dense_run = max_run = 0
        for row in data_rows:
            if sum(1 for c in row if c is not None) >= 3:
                dense_run += 1
                max_run = max(max_run, dense_run)
            else:
                dense_run = 0
        align_ratio = aligned_segs / max(1, total_segs)
        if max_run >= 2 and align_ratio >= 0.8:
            all_rows: list[list[list | None]] = [header_segs] + data_rows
            all_boxes = [c for r in all_rows for c in r if c is not None]
            bbox = (
                min(b[0] for b in all_boxes),
                min(b[1] for b in all_boxes),
                max(b[2] for b in all_boxes),
                max(b[3] for b in all_boxes),
            )
            cells: list[PdfTableCell] = []
            for r_idx, row in enumerate(all_rows, start=1):
                for c_idx, cell in enumerate(row, start=1):
                    if cell is None:
                        continue
                    cells.append(
                        PdfTableCell(
                            row=r_idx,
                            col=c_idx,
                            row_span=1,
                            col_span=1,
                            text=cell[4],
                            bbox=[round(cell[0], 2), round(cell[1], 2), round(cell[2], 2), round(cell[3], 2)],
                        )
                    )
            tables.append(PdfTable(bbox=bbox, row_count=len(all_rows), column_count=ncols, cells=cells))
            i = j
        else:
            i += 1
    return tables


def _text_tables(page) -> list[PdfTable]:
    """受限 text 兜底（V34-D-03 + V38-S-02）：
    1. 无线框报价表：前 5 行内含单价/数量/金额/合计两类表头，且 ≥3 列各有 ≥2 个纯数字单元格；
    2. 无线框信息表：复用 redaction/tables.py 已知表头词表，表头无纯数字，后续连续 ≥2 行每行 ≥3 列稳定对齐。
    不满足条件的整张丢弃，避免把普通正文切成单元格。"""
    if table_tools is None:
        return []
    out: list[PdfTable] = []
    try:
        found = page.find_tables(_TEXT_STRATEGY)
    except Exception:  # noqa: BLE001 —— 兜底失败不影响原有解析
        found = []
    for t in found:
        texts = [[_WS.sub(" ", c or "").strip() for c in row] for row in t.extract()]
        cells = [row.cells for row in t.rows]
        header = next((i for i, row in enumerate(texts[:5])
                       if len({k for c in row if c and (k := table_tools.header_kind(c))}) >= 2
                       and not any(table_tools._numeric_cell(c) for c in row if c)), None)
        if header is None:
            continue
        end, sparse = header, 0
        for i in range(header + 1, len(texts)):
            if sum(1 for c in texts[i] if c) >= 2:
                end, sparse = i, 0
            elif (sparse := sparse + 1) >= 2:  # 连续两行只有一格（正文）即表格结束；单行可能是名称换行
                break
        body = texts[header + 1:end + 1]
        width = max((len(r) for r in body), default=0)
        numeric_cols = sum(1 for j in range(width)
                           if sum(1 for r in body if j < len(r) and r[j] and table_tools._numeric_cell(r[j])) >= 2)
        if numeric_cols < 3:
            continue
        keep = range(header, end + 1)
        boxes = [b for i in keep for b in cells[i] if b is not None]
        bbox = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
        rows = [texts[i] for i in keep]
        fake = SimpleNamespace(bbox=bbox, extract=lambda rows=rows: rows,
                               rows=[SimpleNamespace(cells=cells[i]) for i in keep])
        out.append(_extract_table_spans(fake))

    try:
        info_tables = _info_text_tables(page, [t.bbox for t in out])
    except Exception:  # noqa: BLE001
        info_tables = []
    out.extend(info_tables)
    out.sort(key=lambda t: t.bbox[1])
    return out


def extract_page_tables(page) -> list[PdfTable]:
    """提取文字页表格（线框表优先并计算 row_span/col_span，无线框时走受限 text 兜底）。"""
    ruled = page.find_tables()
    if ruled:
        return [_extract_table_spans(t) for t in ruled]
    return _text_tables(page)


def _column_lines_for_text_page(page, table_boxes: list[tuple[float, float, float, float]]) -> list[dict]:
    """按词块构建不跨大栏缝合并的行（供双栏 XY-Cut 检测；非双栏页回退 extract_text_lines）。"""
    words = page.extract_words(x_tolerance=3.0, y_tolerance=3.0, keep_blank_chars=False) or []
    words = [w for w in words if (w.get("text") or "").strip() and not any(_in_bbox(w, b) for b in table_boxes)]
    if not words:
        return []
    words.sort(key=lambda w: ((w["top"] + w["bottom"]) / 2, w["x0"]))
    rows: list[list[dict]] = []
    for w in words:
        cy = (w["top"] + w["bottom"]) / 2
        h = max(1.0, w["bottom"] - w["top"])
        placed = False
        for row in reversed(rows[-3:]):
            r_top = min(x["top"] for x in row)
            r_bot = max(x["bottom"] for x in row)
            r_cy = (r_top + r_bot) / 2
            r_h = max(1.0, r_bot - r_top)
            overlap = min(w["bottom"], r_bot) - max(w["top"], r_top)
            if abs(cy - r_cy) <= 0.5 * max(h, r_h) or overlap >= 0.4 * min(h, r_h):
                row.append(w)
                placed = True
                break
        if not placed:
            rows.append([w])
    out: list[dict] = []
    for row in rows:
        row.sort(key=lambda w: w["x0"])
        h = max(1.0, max(w["bottom"] for w in row) - min(w["top"] for w in row))
        gap_limit = max(12.0, 1.1 * h)
        segs: list[dict] = []
        for w in row:
            txt = _WS.sub(" ", w["text"]).strip()
            if segs and w["x0"] - segs[-1]["x1"] <= gap_limit:
                segs[-1]["x1"] = max(segs[-1]["x1"], float(w["x1"]))
                segs[-1]["top"] = min(segs[-1]["top"], float(w["top"]))
                segs[-1]["bottom"] = max(segs[-1]["bottom"], float(w["bottom"]))
                segs[-1]["text"] = _join([segs[-1]["text"], txt])
            else:
                segs.append({
                    "x0": float(w["x0"]),
                    "top": float(w["top"]),
                    "x1": float(w["x1"]),
                    "bottom": float(w["bottom"]),
                    "text": txt,
                })
        out.extend(segs)
    return out


def _section_of_box(bbox, body_top: float, body_bot: float, split_x: float) -> int:
    cx = (bbox[0] + bbox[2]) / 2
    if bbox[3] <= body_top + 2.0:
        return 0
    if bbox[1] >= body_bot - 2.0:
        return 3
    return 1 if cx < split_x else 2


def _parse_text_page(
    page,
    page_no: int,
    file_seq: int,
    nodes: list[ParsedNode],
    grid_tables: list[DocxGridTable] | None = None,
):
    tables = extract_page_tables(page)
    items: list[tuple[tuple[int, float], str, object]] = []  # ((section, top), 类型, 内容)
    table_boxes = [t.bbox for t in tables]

    col_lines = _column_lines_for_text_page(page, table_boxes)
    split = ocr.split_two_columns(
        col_lines,
        float(page.width),
        float(page.height),
        get_bbox=lambda d: [d["x0"], d["top"], d["x1"], d["bottom"]],
        get_text=lambda d: d["text"],
    )
    if split is not None:
        top_lns, left_lns, right_lns, bot_lns, split_x = split
        body_lns = left_lns + right_lns
        body_top = min(ln["top"] for ln in body_lns)
        body_bot = max(ln["bottom"] for ln in body_lns)
        for t in tables:
            sec = _section_of_box(t.bbox, body_top, body_bot, split_x)
            items.append(((sec, t.bbox[1]), "table", t))
        for sec, group in ((0, top_lns), (1, left_lns), (2, right_lns), (3, bot_lns)):
            for text, bbox in _merge_blocks(group):
                if not is_app_watermark(text):
                    items.append(((sec, bbox[1]), "block", (text, bbox)))
    else:
        for t in tables:
            items.append(((0, t.bbox[1]), "table", t))
        lines = [ln for ln in page.extract_text_lines() if ln["text"].strip() and not any(_in_bbox(ln, b) for b in table_boxes)]
        for text, bbox in _merge_blocks(lines):
            if not is_app_watermark(text):
                items.append(((0, bbox[1]), "block", (text, bbox)))

    items.sort(key=lambda it: it[0])
    block_no = table_no = 0
    for _, kind, content in items:
        if kind == "block":
            block_no += 1
            text, bbox = content
            nodes.append(
                ParsedNode(
                    loc=f"F{file_seq}-PG{page_no}-B{block_no}", ord=len(nodes) + 1, kind="paragraph", part="body",
                    text=text, clause_no=manual_clause_no(text), page=page_no, bbox=bbox,
                )
            )
        else:
            table_no += 1
            table_loc = f"F{file_seq}-PG{page_no}-T{table_no}"
            if grid_tables is not None:
                grid_tables.append(content.to_grid_table(table_loc))
            for cell in content.cells:
                if not cell.text:
                    continue
                nodes.append(
                    ParsedNode(
                        loc=f"{table_loc}-R{cell.row}-C{cell.col}", ord=len(nodes) + 1,
                        kind="table_cell", part="body", text=cell.text, page=page_no,
                        bbox=cell.bbox,
                    )
                )


RUNNING_BAND = 0.08  # 页眉 / 页脚带：页顶、页底各 8%
_DIGITS = re.compile(r"[0-9０-９]+")


def _mark_running(nodes: list[ParsedNode], heights: dict[int, float]) -> None:
    """页眉页脚（V34-D-03）：完全位于页顶 / 页底带内的文本块（文字页段落与 OCR 块），去空白、数字归一化（兼容页码）后
    在至少 3 页且至少半数页重复出现，标为 part=header / footer（与 DOCX 一致，不参与外发与 AI 审核）。
    表格单元格不参与：文字页表格区域内的行本来就不出块，OCR 表格内的行已归入单元格。"""
    seen: dict[tuple[str, str], dict[int, list[ParsedNode]]] = {}
    for n in nodes:
        h = heights.get(n.page or 0)
        if n.kind not in ("paragraph", "ocr_block") or not n.bbox or not h:
            continue
        band = "header" if n.bbox[3] <= h * RUNNING_BAND else "footer" if n.bbox[1] >= h * (1 - RUNNING_BAND) else None
        key = _DIGITS.sub("#", _WS.sub("", n.text))
        if not band and n.kind == "ocr_block" and len(key) <= 12 and not re.search(r"[：:]", key):
            band = "noise"  # 扫描件里页面中部重复的短行（软件水印、角标，问题 14）
        if band and key:
            seen.setdefault((band, key), {}).setdefault(n.page, []).append(n)
    need = max(3, math.ceil(len(heights) / 2))
    for (band, _key), pages in seen.items():
        if band == "noise":
            if len(pages) < max(3, math.ceil(len(heights) * 0.8)):
                continue
            band = "header"
        if len(pages) >= need:
            for found in pages.values():
                for n in found:
                    n.part = band


def _continued_warnings(nodes: list[ParsedNode], grids: list[dict] | None = None) -> list[str]:
    if table_tools is None:
        return []
    out = []
    for group in table_tools.continued_tables(nodes, grids=grids):
        pages = [int(re.search(r"-PG(\d+)-", name)[1]) for name, _skip in group]
        out.append(f"第 {pages[0]}–{pages[-1]} 页表格按续表合并核对")
    return out


def _render_page(pdfium_doc, page_no: int):
    """渲染第 page_no 页，返回 (PIL 图片, 渲染比例)。pdfium 渲染结果已按 /Rotate 旋转到显示方向。"""
    page = pdfium_doc[page_no - 1]
    try:
        w, h = page.get_size()  # 显示方向的 PDF 点
        scale = min(OCR_DPI / 72, MAX_OCR_SIDE / max(w, h, 1.0))
        return page.render(scale=scale).to_pil().convert("RGB"), scale
    finally:
        page.close()


def _crop_lines(img, scale: float, regions):
    """只识别图片区域（V35-C-01）：逐块裁剪识别，行坐标移回整页像素；返回 (只留区域的白底整页图, 行)。
    区域外涂白，线框表格检测不会把页面上的矢量表格线当成网格。"""
    from PIL import Image

    canvas = Image.new("RGB", img.size, "white")
    lines = []
    for x0, top, x1, bottom in regions:
        box = (max(0, int(x0 * scale)), max(0, int(top * scale)),
               min(img.width, math.ceil(x1 * scale)), min(img.height, math.ceil(bottom * scale)))
        crop = img.crop(box)
        canvas.paste(crop, box[:2])
        for ln in ocr.recognize(crop):
            ln.bbox = [ln.bbox[0] + box[0], ln.bbox[1] + box[1], ln.bbox[2] + box[0], ln.bbox[3] + box[1]]
            lines.append(ln)
    return canvas, lines


def _parse_scanned_page(
    pdfium_doc,
    page_no: int,
    file_seq: int,
    nodes: list[ParsedNode],
    regions=None,
    grid_tables: list[DocxGridTable] | None = None,
) -> list[float]:
    """OCR 一页，追加 ocr_block 与线框表格的 table_cell 节点（V34-D-02），返回各块、各单元格的置信度。
    regions 非空时只识别这些图片区域：区域内几乎没有矢量文字，不再按已有节点去重（图片常放在表格单元格里）。"""
    img, scale = _render_page(pdfium_doc, page_no)
    existing = [n for n in nodes if n.page == page_no]
    boxes = [] if regions else [n.bbox for n in existing if n.bbox]

    def overlaps(bbox):
        return any(bbox[0] < b[2] and bbox[2] > b[0] and bbox[1] < b[3] and bbox[3] > b[1] for b in boxes)

    if regions:
        img, lines = _crop_lines(img, scale, regions)
    else:
        lines = ocr.recognize(img)
    # 合并前先去掉已有文字的 OCR 行，避免页眉与紧邻的图片正文合并后整块被丢弃。
    lines = ocr.clean_lines([ln for ln in lines if not overlaps([v / scale for v in ln.bbox])], LOW_OCR_CONF)
    # 线框表格（V34-D-02）在像素图上找，单元格框直接换算为 PDF 点；其余行照旧合并为块。
    tables, used = ocr_table.find_tables(img, lines, scale)
    for ln in lines:  # 像素 → PDF 点
        ln.bbox = [v / scale for v in ln.bbox]
    rest = [ln for i, ln in enumerate(lines) if i not in used]
    first_no = max((int(n.loc.rsplit('-B', 1)[1]) for n in existing if re.search(r'-B\d+$', n.loc)), default=0) + 1
    table_no = max((int(m[1]) for n in existing if (m := re.search(r'-T(\d+)-R\d+-C\d+$', n.loc))), default=0)
    page_w, page_h = img.width / scale, img.height / scale
    split = ocr.split_two_columns(rest, page_w, page_h)
    items: list[tuple[tuple[int, float], str, object]] = []
    if split is not None:
        top_lns, left_lns, right_lns, bot_lns, split_x = split
        body_lns = left_lns + right_lns
        body_top = min(ln.bbox[1] for ln in body_lns)
        body_bot = max(ln.bbox[3] for ln in body_lns)
        for t in tables:
            t_box = t.bbox if t.bbox else [0.0, t.top, page_w, t.top]
            sec = _section_of_box(t_box, body_top, body_bot, split_x)
            items.append(((sec, t.top), "table", t))
        for sec, group in ((0, top_lns), (1, left_lns), (2, right_lns), (3, bot_lns)):
            for block in ocr.merge_lines(group):
                text, bbox, conf = ocr.block_of(block)
                if not overlaps(bbox) and not is_app_watermark(text):
                    items.append(((sec, bbox[1]), "block", (text, bbox, conf)))
    else:
        items = [((0, t.top), "table", t) for t in tables]
        for block in ocr.merge_lines(rest):
            text, bbox, conf = ocr.block_of(block)
            if not overlaps(bbox) and not is_app_watermark(text):
                items.append(((0, bbox[1]), "block", (text, bbox, conf)))
    items.sort(key=lambda it: it[0])
    confs: list[float] = []
    block_no = first_no - 1
    for _, kind, content in items:
        if kind == "block":
            block_no += 1
            text, bbox, conf = content
            confs.append(conf)
            nodes.append(
                ParsedNode(
                    loc=f"F{file_seq}-PG{page_no}-B{block_no}", ord=len(nodes) + 1, kind="ocr_block", part="body", text=text,
                    clause_no=manual_clause_no(text), page=page_no, bbox=bbox, ocr_conf=conf,
                )
            )
            continue
        table_no += 1
        table_loc = f"F{file_seq}-PG{page_no}-T{table_no}"
        if grid_tables is not None:
            grid_tables.append(content.to_grid_table(table_loc))
        for cell in content.cells:
            confs.append(cell.conf)
            nodes.append(
                ParsedNode(
                    loc=f"{table_loc}-R{cell.row}-C{cell.col}", ord=len(nodes) + 1,
                    kind="table_cell", part="body", text=cell.text, page=page_no, bbox=cell.bbox, ocr_conf=cell.conf,
                )
            )
    return confs


def page_heights(data: bytes, *, password: str | None = None, max_pages: int | None = None) -> dict[int, float]:
    """返回 PDF 全部页面的显示高度 {页码(1-based): height}，供延后 OCR 补跑 _mark_running。"""
    with _open(data, password, max_pages) as pdf:
        return {i: float(p.height) for i, p in enumerate(pdf.pages, start=1)}


def ocr_pages(
    data: bytes,
    file_seq: int,
    pages: list[int],
    existing: list[ParsedNode],
    *,
    password: str | None = None,
    grid_tables: dict[int, list[DocxGridTable]] | None = None,
):
    """延后识别（标书投标文件）：逐页 OCR，产出 (页码, 新节点, 置信度或 None)。existing 为该文件已有的文字节点，用于去掉已有文字的区域。"""
    import pypdfium2

    doc = pypdfium2.PdfDocument(data, password=password)
    try:
        with _open(data, password, max_pages=len(doc)) as plumber:
            for page_no in pages:
                page = _dedupe(plumber.pages[page_no - 1])
                regions = None if _is_scanned(page) or _is_mixed(page) else _image_regions(page)
                nodes = [n for n in existing if n.page == page_no]
                before = len(nodes)
                page_grids: list[DocxGridTable] = []
                confs = _parse_scanned_page(doc, page_no, file_seq, nodes, regions, grid_tables=page_grids)
                if grid_tables is not None:
                    grid_tables[page_no] = page_grids
                # 只识别图片区域的页没识别到文字（照片）不算空白页：置信度给 None
                yield page_no, nodes[before:], None if regions and not confs else confs
    finally:
        doc.close()


def parse_pdf(data: bytes, file_seq: int, on_ocr=None, *, password: str | None = None,
              max_pages: int | None = None, defer_ocr: bool = False, region_budget: int | None = None) -> ParsedFile:
    """defer_ocr：扫描页与图文混排页不在此识别，页码放进 ocr_pending，由调用方随后用 ocr_pages 补上。
    region_budget：只识别图片区域的页最多识别几页（剩余 OCR 名额），超出的只提示；None 不限。"""
    nodes: list[ParsedNode] = []
    grid_tables: list[DocxGridTable] = []
    pending: list[int] = []
    scanned: list[int] = []
    mixed: list[int] = []
    low_conf: list[int] = []
    empty: list[int] = []
    over: list[int] = []
    heights: dict[int, float] = {}
    started = time.monotonic()
    with _open(data, password, max_pages) as pdf:
        page_count = len(pdf.pages)
        pdfium_doc = None
        try:
            for page_no, raw in enumerate(pdf.pages, start=1):
                page = _dedupe(raw)
                heights[page_no] = float(page.height)
                is_scanned = _is_scanned(page)
                regions = None
                if not is_scanned:
                    _parse_text_page(page, page_no, file_seq, nodes, grid_tables=grid_tables)
                    if not _is_mixed(page) and not (regions := _image_regions(page)):
                        continue
                    if regions and region_budget is not None:
                        if region_budget <= 0:
                            over.append(page_no)
                            continue
                        region_budget -= 1
                if defer_ocr:
                    pending.append(page_no)
                    continue
                if pdfium_doc is None:
                    import pypdfium2

                    pdfium_doc = pypdfium2.PdfDocument(data, password=password)
                (scanned if is_scanned else mixed).append(page_no)
                confs = _parse_scanned_page(pdfium_doc, page_no, file_seq, nodes, regions, grid_tables=grid_tables)
                if on_ocr is not None:
                    on_ocr(len(scanned) + len(mixed))  # 已 OCR 的页数（V321-E-06）
                if not confs:
                    if not regions:  # 只识别图片区域的页没识别到文字（照片）不算空白页
                        empty.append(page_no)
                elif any(c < LOW_OCR_CONF for c in confs):
                    low_conf.append(page_no)
        except ParseError:
            raise
        except Exception:  # noqa: BLE001
            raise ParseError(MSG_CORRUPT) from None
        finally:
            if pdfium_doc is not None:
                pdfium_doc.close()
    if scanned or mixed:
        log.info("pdf ocr: pages=%d blocks=%d elapsed=%.1fs", len(scanned) + len(mixed), len(nodes), time.monotonic() - started)
    if not nodes and not pending:
        raise ParseError(MSG_NO_TEXT)
    _mark_running(nodes, heights)

    warnings: list[str] = []
    if pending:
        warnings.append(f"{len(pending)} 页为扫描页或图文混排，正在后台识别")
    if scanned:
        warnings.append(f"第 {'、'.join(str(p) for p in scanned)} 页为扫描页，已用 OCR 识别")
    for p in mixed:
        warnings.append(f"第 {p} 页为图文混排，已对图片部分做 OCR")
    for p in low_conf[:MAX_LOW_CONF_PAGES]:
        warnings.append(f"第 {p} 页 OCR 识别置信度低，请核对原件")
    if len(low_conf) > MAX_LOW_CONF_PAGES:
        warnings.append(f"等 {len(low_conf) - MAX_LOW_CONF_PAGES} 页 OCR 识别置信度低，请核对原件")
    for p in empty:
        warnings.append(f"第 {p} 页未识别到文字")
    if over:
        warnings.append(f"另有 {len(over)} 页中的图片超出 OCR 页数上限，未识别文字")
    grid = DocxGrid(tables=grid_tables)
    warnings += _continued_warnings(nodes, grids=[asdict(grid)] if grid_tables else None)
    return ParsedFile(nodes=nodes, page_count=page_count, has_revisions=False, warnings=warnings, ocr_pages=len(scanned) + len(mixed),
                      ocr_pending=pending, docx_grid=grid)
