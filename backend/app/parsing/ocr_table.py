"""扫描页线框表格（V34-D-02，V38-S-01 升级为并查集双向合并与几何纠错层）。

不引入模型：OCR 之后用 OpenCV 自适应形态学检测横竖线与断线桥接得到表格网格，
通过交点/断线容差并查集同时识别横向合并（col_span > 1）与纵向合并（row_span > 1），
再经引擎无关几何纠错层（借鉴 Snap2Excel-PP，Apache-2.0）修正漏判 rowspan、拆回误合并相邻行并滤出溢出表外行。
* 取 RGB 三通道中的最大值再二值化：红色印章在最大通道里接近白色，压在表格上不会被当成线。
* 按长横线中位斜率估计倾角，形态学开运算截断长横线时以 HoughLinesP 倾角兜底旋正。
* 严格校验合并区域为矩形、落入率与格内文字保留量达标；不达标时整表安全回退 ocr_block，不吞字、不阻断解析。
"""
import logging
import math
from dataclasses import dataclass

from app.parsing import ocr
from app.parsing.model import DocxGridTable, build_grid_table
from app.parsing.ocr import OcrLine

log = logging.getLogger(__name__)

MIN_FIT = 0.8  # 落入率：表格区域内能完整落进一个单元格的 OCR 行比例
MIN_CHAR_KEEP = 0.95  # 格内文字保留量下限（相对落入表框内的总非空白字符数）
LINE_COVER = 0.28  # 横线（竖线）投影覆盖表格区域宽（高）的比例下限
SEP_COVER = 0.45  # 相邻单元格之间分隔线须覆盖边长的比例，低于此值视为合并单元格
SPLIT_H_COVER = 0.35  # 几何纠错规则 2：判定误合并行之间存在水平分隔线的覆盖率下限
LINE_CLUSTER_TOL = 10.0  # 同条网格线投影聚簇容差（像素）
ROWSPAN_CROSS_PX = 6.0  # 几何纠错规则 1：文字框底部超过水平网格线的最小像素数
MIN_TABLE_CELLS = 4  # 有效有线表最少非空单元格数，避免局部印章小框误当表格


@dataclass
class Cell:
    row: int  # 网格行号，从 1 开始
    col: int  # 左起第一列，从 1 开始
    lines: list[OcrLine]
    bbox: list[float]  # 原图坐标（已除以 scale）
    row_span: int = 1  # 纵向合并行数，默认 1
    col_span: int = 1  # 横向合并列数，默认 1

    @property
    def text(self) -> str:
        return ocr.join_text([ln.text for ln in _visual_order(self.lines)])

    @property
    def conf(self) -> float:
        return round(min(ln.conf for ln in self.lines), 4)


@dataclass
class Table:
    top: float
    cells: list[Cell]  # 非空单元格，按行、列排序（主格固定左上角，延续格不重复产出）
    column_count: int = 0  # 表列数（供 V38-G-01 组装 version=1 逻辑网格）
    row_count: int = 0  # 表行数
    bbox: list[float] | None = None  # 表格外框（原图坐标 / scale）

    def to_grid_table(self, loc: str, parent_loc: str | None = None) -> DocxGridTable:
        """转为 version=1 逻辑网格表，完整保留 row_span、col_span、column_count 与延续格归属。"""
        rows = self.row_count or max((c.row + c.row_span - 1 for c in self.cells), default=0)
        cols = self.column_count or max((c.col + c.col_span - 1 for c in self.cells), default=0)
        spans = [(c.row, c.col, c.row_span, c.col_span) for c in self.cells]
        return build_grid_table(loc, rows, cols, spans, parent_loc=parent_loc)


def _visual_order(lines: list[OcrLine]) -> list[OcrLine]:
    """同一格内的多行：先按行（纵向中心相差小于半个行高为同一行），行内从左到右。"""
    rows: list[list[OcrLine]] = []
    for ln in sorted(lines, key=lambda d: (d.bbox[1] + d.bbox[3]) / 2):
        cy, h = (ln.bbox[1] + ln.bbox[3]) / 2, ln.bbox[3] - ln.bbox[1]
        if rows:
            last = rows[-1][-1]
            if abs(cy - (last.bbox[1] + last.bbox[3]) / 2) < 0.5 * max(h, last.bbox[3] - last.bbox[1]):
                rows[-1].append(ln)
                continue
        rows.append([ln])
    return [ln for row in rows for ln in sorted(row, key=lambda d: d.bbox[0])]


def _runs(on) -> list[float]:
    """布尔序列中连续为真的段 → 各段中心。"""
    out, start = [], None
    for i, v in enumerate(list(on) + [False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            out.append((start + i - 1) / 2)
            start = None
    return out


def _cluster_1d(vals: list[float], tol: float = LINE_CLUSTER_TOL) -> list[float]:
    """一维坐标近邻聚簇，合并同一条粗线/断线产生的双峰。"""
    if not vals:
        return []
    ordered = sorted(vals)
    groups: list[list[float]] = [[ordered[0]]]
    for v in ordered[1:]:
        if v - groups[-1][-1] <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [float(sum(g) / len(g)) for g in groups]


def _masks(binary, w: int, h: int):
    import cv2

    horiz = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(35, w // 30), 1)))
    vert = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(25, h // 55))))
    return horiz, vert


def _skew(horiz, w: int) -> float:
    """长横线的中位斜率对应的角度（度）；没有长横线时 0。"""
    import cv2
    import numpy as np

    n, labels, stats, _ = cv2.connectedComponentsWithStats(horiz, connectivity=8)
    slopes = []
    for i in range(1, n):
        x, y, bw, bh = stats[i][:4]
        if bw < w / 5:
            continue
        ys, xs = np.nonzero(labels[y:y + bh, x:x + bw] == i)
        if len(xs) > 10:
            slopes.append(float(np.polyfit(xs, ys, 1)[0]))
    return math.degrees(math.atan(sorted(slopes)[len(slopes) // 2])) if slopes else 0.0


def _skew_hough(binary, w: int) -> float:
    """HoughLinesP 倾角兜底：解决轻度倾斜致形态学开运算截断长横线的问题。"""
    import cv2
    import numpy as np

    hlines = cv2.HoughLinesP(binary, 1, np.pi / 720, threshold=120, minLineLength=max(40, w // 5), maxLineGap=15)
    if hlines is None:
        return 0.0
    angles = []
    min_dx = max(30, w // 6)
    for ln in hlines.reshape(-1, 4):
        dx, dy = int(ln[2] - ln[0]), int(ln[3] - ln[1])
        if abs(dx) > min_dx:
            ang = math.degrees(math.atan2(dy, dx))
            if abs(ang) <= 5.0:
                angles.append(ang)
    return float(sorted(angles)[len(angles) // 2]) if angles else 0.0


def _estimate_skew(binary, horiz, w: int) -> float:
    angle = _skew(horiz, w)
    if abs(angle) < 0.05:
        angle = _skew_hough(binary, w)
    return angle


def _union_find_cells(
    ys: list[float],
    xs: list[float],
    h_bridge,
    v_bridge,
) -> tuple[dict[tuple[int, int], tuple[int, int, int, int]], bool]:
    """用交点/断线容差并查集重建双向合并网格，并校验合并区域是否严格为矩形。

    返回 (cell_rect, is_strict_rect)：cell_rect[(r, c)] = (r0, c0, r1, c1)（0-based 闭区间）。
    """
    nrows, ncols = len(ys) - 1, len(xs) - 1
    h, w = h_bridge.shape
    parent = {(r, c): (r, c) for r in range(nrows) for c in range(ncols)}

    def find(a: tuple[int, int]) -> tuple[int, int]:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: tuple[int, int], b: tuple[int, int]) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    # 同行内竖线缺失 -> 横向合并（col_span > 1）
    for r in range(nrows):
        y0, y1 = int(ys[r]) + 3, int(ys[r + 1]) - 3
        if y1 <= y0:
            continue
        for c in range(ncols - 1):
            x = int(xs[c + 1])
            seg = v_bridge[y0:y1, max(0, x - 5):min(w, x + 6)].max(axis=1)
            if seg.size and (seg > 0).mean() < SEP_COVER:
                union((r, c), (r, c + 1))

    # 同列内横线缺失 -> 纵向合并（row_span > 1）
    for r in range(nrows - 1):
        y = int(ys[r + 1])
        for c in range(ncols):
            x0, x1 = int(xs[c]) + 3, int(xs[c + 1]) - 3
            if x1 <= x0:
                continue
            seg = h_bridge[max(0, y - 5):min(h, y + 6), x0:x1].max(axis=0)
            if seg.size and (seg > 0).mean() < SEP_COVER:
                union((r, c), (r + 1, c))

    comps: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for r in range(nrows):
        for c in range(ncols):
            comps.setdefault(find((r, c)), []).append((r, c))

    cell_rect: dict[tuple[int, int], tuple[int, int, int, int]] = {}
    for members in comps.values():
        r0 = min(m[0] for m in members)
        r1 = max(m[0] for m in members)
        c0 = min(m[1] for m in members)
        c1 = max(m[1] for m in members)
        if len(members) != (r1 - r0 + 1) * (c1 - c0 + 1):
            return {}, False
        for rr in range(r0, r1 + 1):
            for cc in range(c0, c1 + 1):
                cell_rect[(rr, cc)] = (r0, c0, r1, c1)
    return cell_rect, True


def _grid_bbox(
    r0: int,
    c0: int,
    r1: int,
    c1: int,
    ys: list[float],
    xs: list[float],
    scale: float,
    back,
) -> list[float]:
    corners = [back(x, y) for x in (xs[c0], xs[c1 + 1]) for y in (ys[r0], ys[r1 + 1])]
    return [
        round(float(min(p[0] for p in corners)) / scale, 2),
        round(float(min(p[1] for p in corners)) / scale, 2),
        round(float(max(p[0] for p in corners)) / scale, 2),
        round(float(max(p[1] for p in corners)) / scale, 2),
    ]


def _line_grid_box(ln: OcrLine, fwd) -> tuple[float, float, float, float]:
    """将 OcrLine 的像素 bbox 投影到网格坐标系，返回 (x0, y0, x1, y1)。"""
    x0, y0, x1, y1 = ln.bbox
    pts = [fwd(x0, y0), fwd(x1, y0), fwd(x0, y1), fwd(x1, y1)]
    return (
        min(p[0] for p in pts),
        min(p[1] for p in pts),
        max(p[0] for p in pts),
        max(p[1] for p in pts),
    )


def _has_h_sep(
    h_mask,
    y_line: float,
    x0: float,
    x1: float,
) -> bool:
    """检查网格水平线 y_line 在 [x0, x1] 区间是否存在水平分隔证据。"""
    h, w = h_mask.shape
    ix0, ix1 = max(0, int(x0) + 3), min(w, int(x1) - 3)
    if ix1 <= ix0:
        return False
    iy = int(y_line)
    seg = h_mask[max(0, iy - 5):min(h, iy + 6), ix0:ix1].max(axis=0)
    return bool(seg.size and (seg > 0).mean() >= SPLIT_H_COVER)


def apply_geometric_corrections(
    cells: list[Cell],
    lines: list[OcrLine],
    ys: list[float],
    xs: list[float],
    *,
    scale: float = 1.0,
    h_mask=None,
    fwd=None,
    back=None,
) -> tuple[list[Cell], set[int]]:
    """引擎无关几何纠错层（借鉴 Snap2Excel-PP，Apache-2.0），纯函数无副作用：

    1. 溢出表外行过滤：紧贴表头上方或表尾下方的说明行按行中心 y 过滤出表，归还 rest 走 ocr_block；
    2. 误合并相邻行拆分：同一格内多行文字分属不同网格行且存在水平分隔证据时，按网格 bbox 拆回独立行格；
    3. 漏判 rowspan 修正：文字框纵向跨过多条水平网格线且列内下方无分隔文本时，按框吸附网格线反推 row_span。

    返回 (纠错后单元格列表, 最终保留在表格中的 lines 下标集合)。
    """
    if not cells or len(ys) < 2 or len(xs) < 2:
        return [], set()

    nrows, ncols = len(ys) - 1, len(xs) - 1
    fwd_fn = fwd if fwd is not None else (lambda x, y: (x, y))
    back_fn = back if back is not None else (lambda x, y: (x, y))

    line_idx_by_id = {id(ln): i for i, ln in enumerate(lines)}
    line_boxes = {id(ln): _line_grid_box(ln, fwd_fn) for ln in lines}

    def box_of(ln: OcrLine) -> tuple[float, float, float, float]:
        b = line_boxes.get(id(ln))
        return b if b is not None else _line_grid_box(ln, fwd_fn)

    def row_of_y(cy: float) -> int:
        return min(nrows - 1, max(0, next((k for k in range(nrows) if cy < ys[k + 1]), nrows - 1)))

    # 规则 3：溢出表外行过滤（按行中心 y 严格落在 [ys[0], ys[-1]] 与水平表框内）
    filtered: list[Cell] = []
    for cell in cells:
        kept_lines = []
        for ln in cell.lines:
            lx0, ly0, lx1, ly1 = box_of(ln)
            cx, cy = (lx0 + lx1) / 2, (ly0 + ly1) / 2
            if ys[0] <= cy <= ys[-1] and xs[0] - 4.0 <= cx <= xs[-1] + 4.0:
                kept_lines.append(ln)
        if not kept_lines:
            continue
        r0 = max(0, min(nrows - 1, cell.row - 1))
        c0 = max(0, min(ncols - 1, cell.col - 1))
        r_span = max(1, min(nrows - r0, cell.row_span))
        c_span = max(1, min(ncols - c0, cell.col_span))
        filtered.append(
            Cell(
                row=r0 + 1,
                col=c0 + 1,
                lines=kept_lines,
                bbox=list(cell.bbox),
                row_span=r_span,
                col_span=c_span,
            )
        )

    # 规则 2：误合并相邻行拆分（同格多行分属不同网格行且存在水平分隔证据）
    split_cells: list[Cell] = []
    for cell in filtered:
        if len(cell.lines) < 2 or cell.row_span < 2:
            split_cells.append(cell)
            continue
        r0 = cell.row - 1
        r1 = r0 + cell.row_span - 1
        c0 = cell.col - 1
        c1 = c0 + cell.col_span - 1
        by_row: dict[int, list[OcrLine]] = {}
        for ln in cell.lines:
            lx0, ly0, lx1, ly1 = box_of(ln)
            ri = min(r1, max(r0, row_of_y((ly0 + ly1) / 2)))
            by_row.setdefault(ri, []).append(ln)
        if len(by_row) < 2:
            split_cells.append(cell)
            continue

        # 按相邻网格行是否存在水平分隔证据，把 [r0..r1] 切分为若干连续段
        split_points: list[int] = []
        for r_sep in range(r0 + 1, r1 + 1):
            has_above = any(r < r_sep for r in by_row)
            has_below = any(r >= r_sep for r in by_row)
            if not (has_above and has_below):
                continue
            y_sep = ys[r_sep]
            if h_mask is not None:
                evidence = _has_h_sep(h_mask, y_sep, xs[c0], xs[c1 + 1])
            else:
                # 无原图掩码时，以上下文本块互不跨越 y_sep 为纯几何分隔证据
                above_lines = [ln for r, lns in by_row.items() if r < r_sep for ln in lns]
                below_lines = [ln for r, lns in by_row.items() if r >= r_sep for ln in lns]
                above_bot = max(box_of(ln)[3] for ln in above_lines)
                below_top = min(box_of(ln)[1] for ln in below_lines)
                evidence = above_bot <= y_sep + 2.0 and below_top >= y_sep - 2.0
            if evidence:
                split_points.append(r_sep)

        if not split_points:
            split_cells.append(cell)
            continue

        bounds = [r0] + split_points + [r1 + 1]
        for seg_start, seg_end in zip(bounds, bounds[1:]):
            seg_lines = [ln for r in range(seg_start, seg_end) for ln in by_row.get(r, [])]
            if not seg_lines:
                continue
            split_cells.append(
                Cell(
                    row=seg_start + 1,
                    col=c0 + 1,
                    lines=seg_lines,
                    bbox=_grid_bbox(seg_start, c0, seg_end - 1, c1, ys, xs, scale, back_fn),
                    row_span=seg_end - seg_start,
                    col_span=cell.col_span,
                )
            )

    # 规则 1：漏判 rowspan 修正（文字框纵向跨过水平网格线且列内下方无分隔文本）
    occupied: set[tuple[int, int]] = set()
    for cell in split_cells:
        for rr in range(cell.row, cell.row + cell.row_span):
            for cc in range(cell.col, cell.col + cell.col_span):
                occupied.add((rr, cc))

    final_cells: list[Cell] = []
    for cell in sorted(split_cells, key=lambda c: (c.row, c.col)):
        r0 = cell.row - 1
        c0 = cell.col - 1
        c1 = c0 + cell.col_span - 1
        r_end = r0 + cell.row_span  # 0-based 下界线索引
        max_y1 = max(box_of(ln)[3] for ln in cell.lines)
        extra = 0
        while r_end + extra < nrows and max_y1 > ys[r_end + extra] + ROWSPAN_CROSS_PX:
            next_row_1b = cell.row + cell.row_span + extra
            if any((next_row_1b, cc) in occupied for cc in range(cell.col, cell.col + cell.col_span)):
                break
            if h_mask is not None and _has_h_sep(h_mask, ys[r_end + extra], xs[c0], xs[c1 + 1]):
                break
            extra += 1
        if extra > 0:
            new_span = cell.row_span + extra
            for rr in range(cell.row + cell.row_span, cell.row + new_span):
                for cc in range(cell.col, cell.col + cell.col_span):
                    occupied.add((rr, cc))
            final_cells.append(
                Cell(
                    row=cell.row,
                    col=cell.col,
                    lines=cell.lines,
                    bbox=_grid_bbox(r0, c0, r0 + new_span - 1, c1, ys, xs, scale, back_fn),
                    row_span=new_span,
                    col_span=cell.col_span,
                )
            )
        else:
            final_cells.append(cell)

    final_cells.sort(key=lambda c: (c.row, c.col))
    used = {line_idx_by_id[id(ln)] for cell in final_cells for ln in cell.lines if id(ln) in line_idx_by_id}
    return final_cells, used


def find_tables(image, lines: list[OcrLine], scale: float = 1.0) -> tuple[list[Table], set[int]]:
    """线框表格；检测出错时不阻断解析，整页照旧走 ocr_block。"""
    try:
        return _find_tables(image, lines, scale)
    except Exception:  # noqa: BLE001
        log.warning("scan table detection failed")
        return [], set()


def _find_tables(image, lines: list[OcrLine], scale: float) -> tuple[list[Table], set[int]]:
    """在 image（PIL，像素）上找线框表格；lines 为同一图片上的 OCR 行（像素坐标）。

    返回 (表格, 被表格用掉的行下标)。单元格 bbox 除以 scale（PDF 页换算为 PDF 点）。
    """
    import cv2
    import numpy as np

    if not lines:
        return [], set()
    ink = np.asarray(image.convert("RGB")).max(axis=2)
    h, w = ink.shape
    binary = cv2.adaptiveThreshold(ink, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 10)
    horiz, vert = _masks(binary, w, h)
    angle = _estimate_skew(binary, horiz, w)
    matrix = np.float32([[1, 0, 0], [0, 1, 0]])
    if abs(angle) > 0.05:
        matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
        binary = cv2.warpAffine(binary, matrix, (w, h), flags=cv2.INTER_NEAREST)
        horiz, vert = _masks(binary, w, h)
    inverse = cv2.invertAffineTransform(matrix)

    def fwd(x: float, y: float) -> tuple[float, float]:
        return (
            float(matrix[0][0] * x + matrix[0][1] * y + matrix[0][2]),
            float(matrix[1][0] * x + matrix[1][1] * y + matrix[1][2]),
        )

    def back(x: float, y: float) -> tuple[float, float]:
        return (
            float(inverse[0][0] * x + inverse[0][1] * y + inverse[0][2]),
            float(inverse[1][0] * x + inverse[1][1] * y + inverse[1][2]),
        )

    # 断线桥接：修复印章压线或扫描噪点造成的短缺口
    h_bridge = cv2.morphologyEx(horiz, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 1)))
    v_bridge = cv2.morphologyEx(vert, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 25)))
    grid = cv2.dilate(cv2.bitwise_or(h_bridge, v_bridge), np.ones((3, 3), np.uint8), iterations=2)
    contours, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    # 预计算旋正后各行中心与左右端
    placed: list[tuple[float, float, float, float]] = []
    for ln in lines:
        lx0, ly0, lx1, ly1 = _line_grid_box(ln, fwd)
        placed.append(((lx0 + lx1) / 2, (ly0 + ly1) / 2, lx0, lx1))

    tables: list[Table] = []
    used: set[int] = set()
    for contour in contours:
        rx, ry, rw, rh = cv2.boundingRect(contour)
        if rw < w * 0.15 or rh < 30:
            continue
        h_proj = h_bridge[ry:ry + rh, rx:rx + rw].sum(axis=1) / (255.0 * rw)
        v_proj = v_bridge[ry:ry + rh, rx:rx + rw].sum(axis=0) / (255.0 * rh)
        ys = _cluster_1d([ry + v for v in _runs(h_proj >= LINE_COVER)], LINE_CLUSTER_TOL)
        xs = _cluster_1d([rx + v for v in _runs(v_proj >= LINE_COVER)], LINE_CLUSTER_TOL)
        if len(ys) < 3 or len(xs) < 3:
            continue

        cell_rect, is_strict_rect = _union_find_cells(ys, xs, h_bridge, v_bridge)
        if not is_strict_rect:
            continue

        nrows, ncols = len(ys) - 1, len(xs) - 1
        inside: list[int] = []
        fit = 0
        buckets: dict[tuple[int, int, int, int], list[OcrLine]] = {}
        inside_chars = 0
        for i, (cx, cy, left, right) in enumerate(placed):
            if i in used:
                continue
            if not (xs[0] < cx < xs[-1] and ys[0] < cy < ys[-1]):
                continue
            inside.append(i)
            inside_chars += len("".join(lines[i].text.split()))
            r = min(nrows - 1, max(0, next((k for k in range(nrows) if cy < ys[k + 1]), nrows - 1)))
            c = min(ncols - 1, max(0, next((k for k in range(ncols) if cx < xs[k + 1]), ncols - 1)))
            r0, c0, r1, c1 = cell_rect[(r, c)]
            width = max(right - left, 1.0)
            if (min(right, xs[c1 + 1]) - max(left, xs[c0])) / width >= 0.85:
                fit += 1
            buckets.setdefault((r0, c0, r1, c1), []).append(lines[i])

        if not inside or inside_chars == 0 or fit < MIN_FIT * len(inside):
            continue

        raw_cells: list[Cell] = []
        for (r0, c0, r1, c1), cell_lines in sorted(buckets.items()):
            raw_cells.append(
                Cell(
                    row=r0 + 1,
                    col=c0 + 1,
                    lines=cell_lines,
                    bbox=_grid_bbox(r0, c0, r1, c1, ys, xs, scale, back),
                    row_span=r1 - r0 + 1,
                    col_span=c1 - c0 + 1,
                )
            )

        corrected, table_used = apply_geometric_corrections(
            raw_cells, lines, ys, xs, scale=scale, h_mask=h_bridge, fwd=fwd, back=back
        )
        if len(corrected) < MIN_TABLE_CELLS:
            continue
        kept_chars = sum(len("".join(lines[i].text.split())) for i in table_used)
        if kept_chars / inside_chars < MIN_CHAR_KEEP:
            continue

        used.update(table_used)
        table_bbox = _grid_bbox(0, 0, nrows - 1, ncols - 1, ys, xs, scale, back)
        tables.append(
            Table(
                top=min(c.bbox[1] for c in corrected),
                cells=corrected,
                column_count=ncols,
                row_count=nrows,
                bbox=table_bbox,
            )
        )

    tables.sort(key=lambda t: t.top)
    return tables, used
