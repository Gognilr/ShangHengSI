"""统一文档模型（SPEC 8.1，设计 docs/design/M2.md 第四节）。

各格式的解析器（DOCX、XLSX、PDF、图片）都输出 ParsedFile；pipeline 把节点写入 doc_nodes。
节点 text 是原文（入库时加密）；自动编号产生的编号只放在 clause_no，不放进 text。
"""
import re
from dataclasses import asdict, dataclass, field


INVISIBLE = dict.fromkeys(
    [*range(0x200B, 0x2010), *range(0x202A, 0x202F), *range(0x2060, 0x2065),
     *range(0x2066, 0x206A), 0x061C, 0xFEFF, 0x00AD, *range(0xE0000, 0xE0080)])


def strip_invisible(text: str) -> str:
    """删除复制文本中妨碍名称匹配的零宽字符（V2-F-01）。"""
    return text.translate(INVISIBLE)


@dataclass
class ParsedNode:
    loc: str  # 位置编号，任务内唯一（SPEC 8.2、open_questions Q-15）
    ord: int  # 文件内的顺序，从 1 开始
    kind: str  # heading / paragraph / list_item / table_cell / sheet_cell / ocr_block
    part: str  # body / header / footer / comment / textbox / hidden_sheet
    text: str
    clause_no: str | None = None
    parent_loc: str | None = None  # 嵌套表格单元格：外层单元格；批注、文本框：所在的段落或单元格
    page: int | None = None
    bbox: list[float] | None = None
    sheet: str | None = None
    cell_ref: str | None = None
    ocr_conf: float | None = None
    has_revision: bool = False
    hidden_spans: list[list[int]] | None = None
    formula: str | None = None
    text_before: str | None = None  # DOCX 正文“拒绝全部修订”后的文字，与 text 不同时才有（V35-D-02）

    def __post_init__(self) -> None:
        if self.hidden_spans:
            # 区间以最终节点文字为坐标，零宽字符清理不能使位置漂移。
            offsets = [0]
            for char in self.text:
                offsets.append(offsets[-1] + len(strip_invisible(char)))
            self.hidden_spans = [[offsets[a], offsets[b]] for a, b in self.hidden_spans
                                 if offsets[a] < offsets[b]] or None
        self.text = strip_invisible(self.text)
        if self.text_before is not None:
            self.text_before = strip_invisible(self.text_before)


@dataclass
class DocxImage:
    """DOCX 内嵌图片（V35-C-01 / PRD-B04）：图片文件、紧跟在第几个节点之后、所在段落或单元格节点、来源区域与所在段落元素。"""
    target: str
    after: int
    parent_loc: str | None = None
    paragraph: object = None
    part: str = "body"  # body / textbox / header / footer / comment
    floating: bool = False  # True 表示 wp:anchor 浮动图片，False 表示嵌入式图片
    missing: bool = False  # True 表示关系缺失或压缩包中无此媒体文件


@dataclass
class ImageOcrStats:
    """DOCX 内嵌图片互斥统计口径（PRD-B04 / P2-02，普通审核与标书共用）。

    去重与分类优先级：
      - 去重：同媒体路径（小写）正文优先保留首次出现，避免合格正文图重复计数或被非正文图屏蔽；
        仅在排除区域出现的同媒体路径按首次出现保留一条；缺失关系的图片各自独立计数。
      - 分类优先级（互斥，之和等于 discovered）：
        1. excluded_region（part != 'body'：文本框 / 页眉 / 页脚 / 批注）
        2. failed（关系或媒体文件缺失、位图损坏、解码/OCR 异常）
        3. skipped_size（尺寸或文件大小未达证照下限，含印章/签名/小图标或矢量图）
        4. budget_exhausted（合格正文大图超出任务/项目 OCR 页数预算）
        5. pending（仅标书延后识别未完成时）
        6. recognized（OCR 识别出有效非空文字） / no_text（OCR 正常完成但无有效文字）
    """
    discovered: int = 0
    recognized: int = 0
    no_text: int = 0
    failed: int = 0
    skipped_size: int = 0
    budget_exhausted: int = 0
    excluded_region: int = 0
    pending: int = 0
    uncovered_locations: list[dict] = field(default_factory=list)
    seal_manual_required: bool = False

    def is_consistent(self) -> bool:
        return (
            self.recognized
            + self.no_text
            + self.failed
            + self.skipped_size
            + self.budget_exhausted
            + self.excluded_region
            + self.pending
        ) == self.discovered

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ImageOcrStats":
        return cls(
            discovered=int(data.get("discovered", 0)),
            recognized=int(data.get("recognized", 0)),
            no_text=int(data.get("no_text", 0)),
            failed=int(data.get("failed", 0)),
            skipped_size=int(data.get("skipped_size", 0)),
            budget_exhausted=int(data.get("budget_exhausted", 0)),
            excluded_region=int(data.get("excluded_region", 0)),
            pending=int(data.get("pending", 0)),
            uncovered_locations=list(data.get("uncovered_locations") or []),
            seal_manual_required=bool(data.get("seal_manual_required", False)),
        )


@dataclass
class DocxGridCell:
    loc: str
    row: int
    column: int
    col_span: int
    row_span: int = 1
    merge_master_loc: str | None = None  # 纵向延续格指向主格；普通空格仍有自己的 loc


@dataclass
class DocxGridRow:
    row: int
    grid_before: int
    grid_after: int
    cells: list[DocxGridCell] = field(default_factory=list)


@dataclass
class DocxGridTable:
    loc: str
    parent_loc: str | None
    column_count: int
    rows: list[DocxGridRow] = field(default_factory=list)


@dataclass
class DocxGrid:
    tables: list[DocxGridTable] = field(default_factory=list)
    version: int = 1


def build_grid_table(
    loc: str,
    row_count: int,
    column_count: int,
    cells: list[tuple[int, int, int, int]],
    *,
    parent_loc: str | None = None,
) -> DocxGridTable:
    """按 (row, col, row_span, col_span)（1-based）组装 version=1 逻辑网格表，延续格指向主格 loc。"""
    masters: dict[tuple[int, int], tuple[int, int]] = {}
    covered: dict[tuple[int, int], tuple[int, int, int]] = {}
    for row, col, row_span, col_span in cells:
        r_span = max(1, int(row_span))
        c_span = max(1, int(col_span))
        masters[(row, col)] = (r_span, c_span)
        for rr in range(row, row + r_span):
            for cc in range(col, col + c_span):
                if (rr, cc) != (row, col):
                    covered[(rr, cc)] = (row, col, c_span)

    grid_rows: list[DocxGridRow] = []
    for r in range(1, row_count + 1):
        row_cells: list[DocxGridCell] = []
        c = 1
        while c <= column_count:
            if (r, c) in masters:
                r_span, c_span = masters[(r, c)]
                row_cells.append(
                    DocxGridCell(
                        loc=f"{loc}-R{r}-C{c}",
                        row=r,
                        column=c,
                        col_span=c_span,
                        row_span=r_span,
                    )
                )
                c += c_span
            elif (r, c) in covered:
                mr, mc, c_span = covered[(r, c)]
                if c == mc:
                    row_cells.append(
                        DocxGridCell(
                            loc=f"{loc}-R{r}-C{c}",
                            row=r,
                            column=c,
                            col_span=c_span,
                            row_span=1,
                            merge_master_loc=f"{loc}-R{mr}-C{mc}",
                        )
                    )
                    c += c_span
                else:
                    c += 1
            else:
                row_cells.append(DocxGridCell(loc=f"{loc}-R{r}-C{c}", row=r, column=c, col_span=1, row_span=1))
                c += 1
        grid_rows.append(DocxGridRow(row=r, grid_before=0, grid_after=0, cells=row_cells))
    return DocxGridTable(loc=loc, parent_loc=parent_loc, column_count=column_count, rows=grid_rows)


_PG_TABLE_LOC = re.compile(r"^F(\d+)-PG(\d+)-T(\d+)$")
_IM_TABLE_LOC = re.compile(r"^F(\d+)-IM(\d+)-T(\d+)$")


def merge_grid_tables(existing: dict | None, new_tables: list[DocxGridTable]) -> dict | None:
    """将新增的 version=1 逻辑网格表增量合并进已有 docx_grid JSONB 字典（按 loc 去重、保持页/图顺序）。"""
    if not new_tables:
        return existing
    if isinstance(existing, dict) and existing.get("version") == 1 and isinstance(existing.get("tables"), list):
        base = [dict(t) for t in existing["tables"] if isinstance(t, dict) and t.get("loc")]
    else:
        base = []
    by_loc = {t["loc"]: t for t in base}
    order = {t["loc"]: idx for idx, t in enumerate(base)}
    for tbl in new_tables:
        d = asdict(tbl)
        loc = d["loc"]
        if loc not in order:
            order[loc] = len(order)
        by_loc[loc] = d

    def sort_key(item: dict) -> tuple[int, int, int, int, str]:
        loc = item["loc"]
        if m := _PG_TABLE_LOC.fullmatch(loc):
            return (0, int(m[1]), int(m[2]), int(m[3]), loc)
        if m := _IM_TABLE_LOC.fullmatch(loc):
            return (2, int(m[1]), int(m[2]), int(m[3]), loc)
        return (1, order.get(loc, 0), 0, 0, loc)

    return {"version": 1, "tables": sorted(by_loc.values(), key=sort_key)}


@dataclass
class ParsedFile:
    nodes: list[ParsedNode]
    page_count: int | None
    has_revisions: bool
    warnings: list[str]
    ocr_pages: int = 0  # 本文件实际做了 OCR 的页数（图片记 1）
    ocr_pending: list[int] = field(default_factory=list)  # 延后识别的页码 / DOCX 图片序号（标书投标文件，V34-B-04）
    images: list[DocxImage] = field(default_factory=list)  # DOCX 内嵌图片（含来源区域与去重后信息，V35-C-01 / PRD-B04）
    docx_grid: DocxGrid | None = None
    image_ocr_stats: ImageOcrStats | None = None


# 解析限制与阈值（SPEC 8.5、8.7）
MAX_PDF_PAGES = 200  # 单个 PDF 的页数上限
MAX_OCR_PAGES_PER_TASK = 100  # 整个任务合计的 OCR 页数上限
MAX_XLSX_CELLS = 20000  # 单个 XLSX 的文字单元格上限；数字另限 100000
LOW_OCR_CONF = 0.80  # 块置信度（块内最低一行，V34-D-01）低于此值为低置信


class ParseError(Exception):
    """解析失败。消息是给用户看的中文原因，不得含原文。"""


def with_clause_no(text: str, clause_no: str | None) -> str:
    """显示和外发用的文本：text 不以 clause_no 开头时，在前面加上 clause_no 和一个空格。"""
    if not clause_no or text.startswith(clause_no):
        return text
    return f"{clause_no} {text}"


# 扫描 App 水印（扫描全能王每页叠的“3亿人都在用的扫描App”“由扫描全能王扫描创建”等）：不是文件内容，解析时整块丢掉，
# 不进脱敏确认页、不外发、不参与比对。只丢整块都是水印的文字，正文里提到这些字样的句子不受影响。
_APP_WATERMARK = re.compile(r"(?:CS|由|扫描全能王|全能扫描王|扫描创建|CamScanner|\d*亿人都在用的扫描App)+", re.I)
_MARK_STRIP = re.compile(r"[\s\W_]+")


def is_app_watermark(text: str) -> bool:
    key = _MARK_STRIP.sub("", text or "")
    return bool(key) and _APP_WATERMARK.fullmatch(key) is not None
