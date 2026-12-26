"""DOCX 内嵌图片识字（V35-C-01 / PRD-B04，SPEC 8.3，V35Q-02）。

仅正文（含正文表格、嵌套表格、合并单元格及正文浮动图）中达到证照尺寸的图片逐张 OCR，
节点 kind=ocr_block / table_cell、part=body，loc F{n}-IM{张}-B{块} / F{n}-IM{张}-T{表}-R{行}-C{列}，
parent_loc 为图片所在的段落或单元格，紧跟在该节点之后；page、bbox 为空（DOCX 没有页面坐标）。
排除区域（文本框、页眉、页脚、批注）中的图片绝不归为正文节点，不进入外发请求，但纳入统一互斥统计与未覆盖提示。
每张合格正文图片占 1 页 OCR 名额；名额不足时只识别前面的图片并提示，不让整份文件失败。
文件审核与标书招标文件当场识别（调用方持 ocr_slot）；标书投标文件排入延后识别队列（bid/pipeline）。
普通审核与标书复用同一 ImageOcrStats 统计口径与提示文案；图片只在内存中读取，不另存；日志只写张数与耗时。
"""
import logging
import posixpath
import time
import zipfile
from io import BytesIO

from app.parsing import docx, image
from app.parsing.model import (
    LOW_OCR_CONF,
    DocxGrid,
    DocxGridTable,
    DocxImage,
    ImageOcrStats,
    ParsedFile,
    ParsedNode,
)

# 证照尺寸：短边、长边像素下限（印章、签名、徽标、项目符号等小图不识别）与文件大小下限
MIN_SHORT_PX = 240
MIN_LONG_PX = 400
MIN_BYTES = 8 * 1024
ORD_GAP = 10000  # 延后识别时原有节点 ord × ORD_GAP，图片节点插在所在节点之后（与 bid/pipeline 的页间隔相同）

_VECTOR_EXTS = {".emf", ".wmf", ".svg"}

WARN_DONE = "已识别 {count} 张内嵌图片中的文字"
WARN_LOW = "内嵌图片 OCR 识别置信度低，请核对原件"
WARN_PENDING = "{count} 张内嵌图片正在后台识别"
WARN_OVER = "另有 {count} 张内嵌图片超出 OCR 页数上限，未识别文字"
WARN_SEAL_MANUAL = "文档含小图或疑似印章/签名未自动识别，印章识别不作签章有效性结论，请人工核验原件"

_PART_LABEL = {
    "body": "正文",
    "textbox": "文本框",
    "header": "页眉",
    "footer": "页脚",
    "comment": "批注",
}
_STATUS_LABEL = {
    "no_text": "无字",
    "failed": "识别失败",
    "skipped_size": "尺寸跳过/印章小图",
    "budget_exhausted": "预算耗尽",
    "excluded_region": "区域排除",
}

log = logging.getLogger(__name__)


def _probe(blob: bytes, target: str) -> tuple[str, tuple[int, int]]:
    """检查图片字节：区分矢量图、损坏位图与正常位图尺寸。"""
    ext = posixpath.splitext(target.lower())[1]
    if ext in _VECTOR_EXTS:
        return "vector", (0, 0)
    from PIL import Image

    try:
        with Image.open(BytesIO(blob)) as im:
            size = im.size
            im.load()
            return "ok", size
    except Exception:  # noqa: BLE001
        return "corrupt", (0, 0)


def _loc_entry(img: DocxImage, status: str) -> dict:
    return {
        "part": img.part,
        "parent_loc": img.parent_loc,
        "status": status,
        "floating": bool(img.floating),
    }


def classify_images(data: bytes, parsed: ParsedFile) -> list[tuple[DocxImage, str, tuple[int, int]]]:
    """按固定优先级对去重后的所有发现图片进行预分类。

    优先级：excluded_region > failed（缺失/损坏） > skipped_size（矢量/小图/印章） > eligible（合格正文大图）。
    """
    if not parsed.images:
        return []
    out: list[tuple[DocxImage, str, tuple[int, int]]] = []
    with zipfile.ZipFile(BytesIO(data)) as zf:
        members = {i.filename.lower(): i for i in zf.infolist()}
        for img in parsed.images:
            if img.part != "body":
                out.append((img, "excluded_region", (0, 0)))
                continue
            if img.missing or not img.target:
                out.append((img, "failed", (0, 0)))
                continue
            info = members.get(img.target.lower())
            if info is None:
                out.append((img, "failed", (0, 0)))
                continue
            try:
                blob = zf.read(info)
            except Exception:  # noqa: BLE001
                out.append((img, "failed", (0, 0)))
                continue
            kind, (w, h) = _probe(blob, img.target)
            if kind == "corrupt":
                out.append((img, "failed", (0, 0)))
            elif kind == "vector" or info.file_size < MIN_BYTES or min(w, h) < MIN_SHORT_PX or max(w, h) < MIN_LONG_PX:
                out.append((img, "skipped_size", (w, h)))
            else:
                out.append((img, "eligible", (w, h)))
    return out


def select(data: bytes, parsed: ParsedFile) -> list[DocxImage]:
    """筛出合格的正文证照尺寸图片，按出现顺序；序号即在此列表中的位置（从 1 起），重新解析时不变。"""
    return [img for img, status, _ in classify_images(data, parsed) if status == "eligible"]


def _read(data: bytes, target: str) -> bytes:
    with zipfile.ZipFile(BytesIO(data)) as zf:
        info = next(i for i in zf.infolist() if i.filename.lower() == target.lower())
        return zf.read(info)


def _recognize_with_status(
    data: bytes,
    file_seq: int,
    no: int,
    img: DocxImage,
    *,
    grid_tables: list[DocxGridTable] | None = None,
) -> tuple[list[ParsedNode], list[float], str]:
    """识别第 no 张合格正文图片，返回 (节点, 置信度, 互斥状态 recognized/no_text/failed)。"""
    try:
        pic = image._open(_read(data, img.target))
        nodes, confs = image.ocr_nodes(
            pic, f"F{file_seq}-IM{no}", None, grid_tables=grid_tables, parent_loc=img.parent_loc, part=img.part
        )
    except Exception:  # noqa: BLE001 —— 单张图片失败不阻断，不带异常内容
        return [], [], "failed"
    for n in nodes:
        n.bbox = None
        n.parent_loc = img.parent_loc
        n.part = img.part
    has_text = any((n.text or "").strip() for n in nodes)
    return (nodes, confs, "recognized") if has_text else ([], [], "no_text")


def recognize(
    data: bytes,
    file_seq: int,
    no: int,
    img: DocxImage,
    *,
    grid_tables: list[DocxGridTable] | None = None,
) -> tuple[list[ParsedNode], list[float]]:
    """识别第 no 张图片（select 中的序号）。图片读不出或识别失败只返回空，不影响整份文件。"""
    nodes, confs, _status = _recognize_with_status(data, file_seq, no, img, grid_tables=grid_tables)
    return nodes, confs


def pending_ord(picks: list[DocxImage], no: int, i: int) -> int:
    """延后识别的第 no 张图片第 i 个节点的 ord：所在节点 ord（已 × ORD_GAP）之后，同一处的多张图片依次排开。"""
    img = picks[no - 1]
    slot = sum(1 for p in picks[:no - 1] if p.after == img.after)
    return img.after * ORD_GAP + 1 + slot * 1000 + i


def _format_uncovered(locations: list[dict]) -> str | None:
    if not locations:
        return None
    parts: list[str] = []
    for item in locations[:12]:
        region = _PART_LABEL.get(item.get("part") or "body", "非正文")
        if item.get("floating"):
            region += "浮动图"
        parent = item.get("parent_loc")
        status = _STATUS_LABEL.get(item.get("status") or "", "未覆盖")
        parts.append(f"{region} {parent}（{status}）" if parent else f"{region}（{status}）")
    suffix = f" 等共 {len(locations)} 处" if len(locations) > 12 else ""
    return "未覆盖图片位置：" + "、".join(parts) + suffix + "，请对照原件人工核验"


def strip_image_warnings(warnings: list[str]) -> list[str]:
    """移除旧的 DOCX 内嵌图片 OCR 提示，便于延后识别完成后按最终统计重生成。"""
    prefixes = ("已识别 ", "内嵌图片 OCR 识别置信度低", "另有 ", "内嵌图片统计：", "未覆盖图片位置：", WARN_SEAL_MANUAL)
    out = []
    for w in warnings or []:
        if "正在后台识别" in w or any(w.startswith(p) for p in prefixes if p != "另有 "):
            continue
        if w.startswith("另有 ") and "内嵌图片超出 OCR 页数上限" in w:
            continue
        out.append(w)
    return out


def build_warnings(stats: ImageOcrStats, *, low_conf: bool = False) -> list[str]:
    """普通审核与标书共用的内嵌图片覆盖说明与互斥统计文案。"""
    if stats.discovered <= 0:
        return []
    out: list[str] = []
    if stats.recognized > 0:
        out.append(WARN_DONE.format(count=stats.recognized))
    if stats.pending > 0:
        out.append(WARN_PENDING.format(count=stats.pending))
    if stats.budget_exhausted > 0:
        out.append(WARN_OVER.format(count=stats.budget_exhausted))
    if low_conf:
        out.append(WARN_LOW)
    if stats.discovered > stats.recognized:
        summary = (
            f"内嵌图片统计：发现 {stats.discovered} 张"
            f"（有效文字 {stats.recognized}、无字 {stats.no_text}、识别失败 {stats.failed}、"
            f"尺寸跳过 {stats.skipped_size}、预算耗尽 {stats.budget_exhausted}、区域排除 {stats.excluded_region}"
        )
        if stats.pending > 0:
            summary += f"、待识别 {stats.pending}"
        summary += "）"
        out.append(summary)
        if uncovered := _format_uncovered(stats.uncovered_locations):
            out.append(uncovered)
    if stats.seal_manual_required:
        out.append(WARN_SEAL_MANUAL)
    return out


def ocr_inline(data: bytes, parsed: ParsedFile, file_seq: int, budget: int, on_ocr=None) -> ParsedFile:
    """当场识别（调用方持 ocr_slot）：按互斥口径统计全部图片，最多识别 budget 张合格正文大图并追加一致提示。"""
    classified = classify_images(data, parsed)
    if not classified:
        return parsed
    stats = ImageOcrStats(discovered=len(classified))
    picks: list[DocxImage] = []
    for img, pre_status, _size in classified:
        if pre_status == "eligible":
            picks.append(img)
        elif pre_status == "excluded_region":
            stats.excluded_region += 1
            stats.uncovered_locations.append(_loc_entry(img, "excluded_region"))
        elif pre_status == "failed":
            stats.failed += 1
            stats.uncovered_locations.append(_loc_entry(img, "failed"))
        elif pre_status == "skipped_size":
            stats.skipped_size += 1
            stats.seal_manual_required = True
            stats.uncovered_locations.append(_loc_entry(img, "skipped_size"))

    todo = picks[:max(0, budget)]
    for over_img in picks[len(todo):]:
        stats.budget_exhausted += 1
        stats.uncovered_locations.append(_loc_entry(over_img, "budget_exhausted"))

    started = time.monotonic()
    inserts: dict[int, list[ParsedNode]] = {}
    img_grids: list[DocxGridTable] = []
    low = False
    for no, img in enumerate(todo, start=1):
        nodes, confs, status = _recognize_with_status(data, file_seq, no, img, grid_tables=img_grids)
        if status == "recognized":
            stats.recognized += 1
            low = low or any(c < LOW_OCR_CONF for c in confs)
            inserts.setdefault(img.after, []).extend(nodes)
        elif status == "no_text":
            stats.no_text += 1
            stats.uncovered_locations.append(_loc_entry(img, "no_text"))
        else:
            stats.failed += 1
            stats.uncovered_locations.append(_loc_entry(img, "failed"))
        if on_ocr is not None:
            on_ocr(no)

    if inserts:
        merged: list[ParsedNode] = list(inserts.get(0, []))
        for i, node in enumerate(parsed.nodes, start=1):
            merged.append(node)
            merged.extend(inserts.get(i, []))
        for i, node in enumerate(merged, start=1):
            node.ord = i
        parsed.nodes = merged
    if img_grids:
        if parsed.docx_grid is None:
            parsed.docx_grid = DocxGrid(tables=img_grids)
        else:
            parsed.docx_grid.tables.extend(img_grids)
    parsed.ocr_pages += len(todo)
    parsed.image_ocr_stats = stats
    if todo:
        log.info(
            "docx images ocr: attempted=%d recognized=%d no_text=%d failed=%d elapsed=%.1fs",
            len(todo), stats.recognized, stats.no_text, stats.failed, time.monotonic() - started,
        )
    parsed.warnings.extend(build_warnings(stats, low_conf=low))
    return parsed


def defer(data: bytes, parsed: ParsedFile, budget: int) -> ParsedFile:
    """延后识别（标书投标文件）：记录统一互斥统计初值，原有节点 ord 拉开间隔，待识别序号放进 ocr_pending。"""
    classified = classify_images(data, parsed)
    if not classified:
        return parsed
    stats = ImageOcrStats(discovered=len(classified))
    picks: list[DocxImage] = []
    for img, pre_status, _size in classified:
        if pre_status == "eligible":
            picks.append(img)
        elif pre_status == "excluded_region":
            stats.excluded_region += 1
            stats.uncovered_locations.append(_loc_entry(img, "excluded_region"))
        elif pre_status == "failed":
            stats.failed += 1
            stats.uncovered_locations.append(_loc_entry(img, "failed"))
        elif pre_status == "skipped_size":
            stats.skipped_size += 1
            stats.seal_manual_required = True
            stats.uncovered_locations.append(_loc_entry(img, "skipped_size"))

    todo = min(len(picks), max(0, budget))
    stats.pending = todo
    for over_img in picks[todo:]:
        stats.budget_exhausted += 1
        stats.uncovered_locations.append(_loc_entry(over_img, "budget_exhausted"))

    if todo:
        for node in parsed.nodes:
            node.ord *= ORD_GAP
        parsed.ocr_pending = list(range(1, todo + 1))
    parsed.image_ocr_stats = stats
    parsed.warnings.extend(build_warnings(stats))
    return parsed


def ocr_pending(
    data: bytes,
    file_seq: int,
    nos: list[int],
    *,
    grid_tables: dict[int, list[DocxGridTable]] | None = None,
    outcomes: dict[int, tuple[str, dict]] | None = None,
):
    """延后识别：逐张产出 (序号, 新节点, 置信度)，节点 ord 已按 pending_ord 排好；可选经 outcomes 回传互斥状态。"""
    picks = select(data, docx.parse_docx(data, file_seq))
    for no in nos:
        if no > len(picks):
            if grid_tables is not None:
                grid_tables[no] = []
            if outcomes is not None:
                outcomes[no] = ("failed", {"part": "body", "parent_loc": None, "status": "failed", "floating": False})
            yield no, [], []
            continue
        img = picks[no - 1]
        page_grids: list[DocxGridTable] = []
        nodes, confs, status = _recognize_with_status(data, file_seq, no, img, grid_tables=page_grids)
        if grid_tables is not None:
            grid_tables[no] = page_grids
        if outcomes is not None:
            outcomes[no] = (status, _loc_entry(img, status))
        for i, n in enumerate(nodes, start=1):
            n.ord = pending_ord(picks, no, i)
        yield no, nodes, confs
