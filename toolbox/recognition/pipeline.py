"""匿名工具箱识别与文档输出流水线（TB2-03）。

复用 `parsing_bridge` 暴露的同源纯解析函数（与主站共用单一数据源），
串行逐页处理并即时释放渲染图，支持中途取消与时间预算检查。
日志与错误信息绝不包含任何文件原文、文件名或识别文本。
"""
from __future__ import annotations

import io
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pypdfium2 as pdfium

from .exporters import (
    ExportBlock,
    ExportTable,
    ExportTableCell,
    NoTablesFoundError,
    RecognizedDocument,
    RecognizedPage,
    export_docx,
    export_text,
    export_xlsx,
)
from .parsing_bridge import load_parsing
from .searchable_pdf import InvisibleTextSpan, apply_invisible_text_layer


class RecognitionCancelledError(Exception):
    """任务在逐页处理期间被用户取消。"""


class RecognitionTimeoutError(Exception):
    """任务在逐页处理期间超出剩余时间预算。"""


class RecognitionInputError(Exception):
    """输入文件损坏、加密或无法识别出任何内容。"""

    def __init__(self, code: str, message: str, *, file_index: int | None = None, page_number: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.file_index = file_index
        self.page_number = page_number


@dataclass
class RecognitionOutput:
    """单个操作执行后的内存产物与元数据。"""

    content: bytes
    filename: str
    mime: str
    extension: str
    page_count: int | None = None
    item_count: int | None = None
    warnings: list[dict[str, Any]] = field(default_factory=list)


def _check_abort(check_cancel: Callable[[], bool] | None, deadline_mono: float | None) -> None:
    if check_cancel is not None and check_cancel():
        raise RecognitionCancelledError()
    if deadline_mono is not None and time.monotonic() >= deadline_mono:
        raise RecognitionTimeoutError()


def _overlaps_any(bbox: list[float], boxes: list[list[float]]) -> bool:
    return any(bbox[0] < b[2] and bbox[2] > b[0] and bbox[1] < b[3] and bbox[3] > b[1] for b in boxes)


def _convert_ocr_table(tbl, page_no: int, table_index: int) -> ExportTable:
    rows = tbl.row_count or max((c.row + c.row_span - 1 for c in tbl.cells), default=0)
    cols = tbl.column_count or max((c.col + c.col_span - 1 for c in tbl.cells), default=0)
    cells = tuple(
        ExportTableCell(
            row=c.row,
            col=c.col,
            row_span=c.row_span,
            col_span=c.col_span,
            text=c.text,
        )
        for c in tbl.cells
    )
    return ExportTable(
        page_no=page_no,
        table_index=table_index,
        row_count=rows,
        column_count=cols,
        cells=cells,
        top=float(tbl.top),
    )


def _convert_pdf_table(tbl, page_no: int, table_index: int) -> ExportTable:
    cells = tuple(
        ExportTableCell(
            row=c.row,
            col=c.col,
            row_span=c.row_span,
            col_span=c.col_span,
            text=c.text,
        )
        for c in tbl.cells
    )
    return ExportTable(
        page_no=page_no,
        table_index=table_index,
        row_count=tbl.row_count,
        column_count=tbl.column_count,
        cells=cells,
        top=float(tbl.bbox[1]),
    )


def recognize_image_bytes(
    data: bytes,
    *,
    check_cancel: Callable[[], bool] | None = None,
    deadline_mono: float | None = None,
) -> RecognizedDocument:
    """识别单张图片（JPG/JPEG/PNG），保留段落、视觉行与有线表格结构。"""
    _check_abort(check_cancel, deadline_mono)
    p = load_parsing()
    try:
        img = p.image._open(data)
    except p.model.ParseError:
        raise RecognitionInputError("unsupported_file", "图片无法读取或已损坏，请检查后重试。", file_index=0)

    try:
        width, height = img.size
        ratio = 1.0
        work = img
        if max(width, height) > p.image.MAX_OCR_SIDE:
            ratio = p.image.MAX_OCR_SIDE / max(width, height)
            from PIL import Image as PilImage

            work = img.resize((max(1, round(width * ratio)), max(1, round(height * ratio))), PilImage.LANCZOS)

        _check_abort(check_cancel, deadline_mono)
        lines = p.ocr.recognize(work)
        _check_abort(check_cancel, deadline_mono)
        tables, used = p.ocr_table.find_tables(work, lines, ratio)
        if ratio != 1.0:
            for ln in lines:
                ln.bbox = [round(v / ratio, 2) for v in ln.bbox]

        cleaned_all = p.ocr.clean_lines(list(lines), p.model.LOW_OCR_CONF)
        line_texts = [
            ln.text
            for ln in sorted(cleaned_all, key=lambda d: (d.bbox[1], d.bbox[0]))
            if ln.text.strip() and not p.model.is_app_watermark(ln.text)
        ]

        rest = p.ocr.clean_lines([ln for i, ln in enumerate(lines) if i not in used], p.model.LOW_OCR_CONF)
        split = p.ocr.split_two_columns(rest, float(width), float(height))
        items: list[tuple[tuple[int, float], str, Any]] = []
        if split is not None:
            top_lns, left_lns, right_lns, bot_lns, split_x = split
            body_lns = left_lns + right_lns
            body_top = min(ln.bbox[1] for ln in body_lns)
            body_bot = max(ln.bbox[3] for ln in body_lns)
            for t in tables:
                t_box = t.bbox if t.bbox else [0.0, t.top, float(width), t.top]
                cx = (t_box[0] + t_box[2]) / 2
                sec = 0 if t_box[3] <= body_top + 2.0 else 3 if t_box[1] >= body_bot - 2.0 else (1 if cx < split_x else 2)
                items.append(((sec, t.top), "table", t))
            for sec, group in ((0, top_lns), (1, left_lns), (2, right_lns), (3, bot_lns)):
                for b in map(p.ocr.block_of, p.ocr.merge_lines(group)):
                    if not p.model.is_app_watermark(b[0]):
                        items.append(((sec, b[1][1]), "block", b))
        else:
            items = [((0, t.top), "table", t) for t in tables]
            items += [
                ((0, b[1][1]), "block", b)
                for b in map(p.ocr.block_of, p.ocr.merge_lines(rest))
                if not p.model.is_app_watermark(b[0])
            ]
        items.sort(key=lambda it: it[0])

        page = RecognizedPage(page_no=1, source_kind="image", line_texts=line_texts)
        confs: list[float] = []
        tbl_idx = 0
        for _, kind, content in items:
            if kind == "block":
                text, bbox, conf = content
                confs.append(conf)
                page.blocks.append(ExportBlock(kind="paragraph", top=float(bbox[1]), text=text))
            else:
                tbl_idx += 1
                exp_tbl = _convert_ocr_table(content, 1, tbl_idx)
                page.tables.append(exp_tbl)
                page.blocks.append(ExportBlock(kind="table", top=exp_tbl.top, table=exp_tbl))
                for cell in content.cells:
                    confs.append(cell.conf)

        warnings: list[dict[str, Any]] = []
        if not page.blocks and not page.line_texts:
            page.empty = True
            warnings.append({"code": "empty_pages", "pages": [1], "message": "未从图片中识别到有效文字。"})
        elif any(c < p.model.LOW_OCR_CONF for c in confs):
            page.low_confidence = True
            warnings.append({"code": "low_confidence_pages", "pages": [1], "message": "图片识别置信度较低，请核对原件。"})

        return RecognizedDocument(page_count=1, pages=[page], warnings=warnings)
    finally:
        try:
            img.close()
        except Exception:
            pass


def recognize_pdf_bytes(
    data: bytes,
    *,
    enable_ocr: bool = True,
    collect_invisible_spans: bool = False,
    max_pages: int | None = None,
    check_cancel: Callable[[], bool] | None = None,
    deadline_mono: float | None = None,
) -> tuple[RecognizedDocument, dict[int, list[InvisibleTextSpan]]]:
    """解析 PDF（原生文字页 + 扫描页/图文混排页 RapidOCR），可选同时返回隐形文字层坐标。"""
    p = load_parsing()
    spans_by_page: dict[int, list[InvisibleTextSpan]] = {}
    low_conf_pages: list[int] = []
    empty_pages: list[int] = []
    skipped_pages: list[int] = []
    ocr_page_count = 0

    try:
        plumber_ctx = p.pdf._open(data, password=None, max_pages=max_pages)
    except p.model.ParseError as exc:
        msg = str(exc)
        if "超过" in msg:
            raise RecognitionInputError("page_limit_exceeded", msg, file_index=0)
        raise RecognitionInputError("unsupported_file", "PDF 无法读取，可能已损坏或已加密。", file_index=0)

    pages_out: list[RecognizedPage] = []
    pdfium_doc = None
    try:
        with plumber_ctx as pdf:
            page_count = len(pdf.pages)
            for page_no, raw_page in enumerate(pdf.pages, start=1):
                _check_abort(check_cancel, deadline_mono)
                page = p.pdf._dedupe(raw_page)
                is_short_or_no_text = p.pdf._is_scanned(page)

                rec_page = RecognizedPage(page_no=page_no, source_kind="text")
                existing_boxes: list[list[float]] = []
                items: list[tuple[tuple[int, float], str, Any]] = []
                tbl_idx = 0

                # 1. 原生文字层优先：无论本页字数是否达到主站扫描判定阈值，均先提取可读原生文字与原生表格，
                # 绝不因短文本（如 <20 字）直接丢弃原生文字层。
                native_tables = p.pdf.extract_page_tables(page)
                table_boxes = [t.bbox for t in native_tables]
                col_lines = p.pdf._column_lines_for_text_page(page, table_boxes)
                split = p.ocr.split_two_columns(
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
                    for t in native_tables:
                        sec = p.pdf._section_of_box(t.bbox, body_top, body_bot, split_x)
                        items.append(((sec, float(t.bbox[1])), "pdf_table", t))
                        existing_boxes.append(list(t.bbox))
                    for sec, group in ((0, top_lns), (1, left_lns), (2, right_lns), (3, bot_lns)):
                        for ln in sorted(group, key=lambda d: (d["top"], d["x0"])):
                            txt = ln["text"].strip()
                            if txt and not p.model.is_app_watermark(txt):
                                rec_page.line_texts.append(txt)
                        for text, bbox in p.pdf._merge_blocks(group):
                            if not p.model.is_app_watermark(text):
                                items.append(((sec, bbox[1]), "text_block", (text, bbox)))
                                existing_boxes.append(bbox)
                else:
                    for t in native_tables:
                        items.append(((0, float(t.bbox[1])), "pdf_table", t))
                        existing_boxes.append(list(t.bbox))
                    raw_lines = [
                        ln
                        for ln in page.extract_text_lines()
                        if ln["text"].strip() and not any(p.pdf._in_bbox(ln, b) for b in table_boxes)
                    ]
                    for ln in sorted(raw_lines, key=lambda d: (d["top"], d["x0"])):
                        txt = ln["text"].strip()
                        if txt and not p.model.is_app_watermark(txt):
                            rec_page.line_texts.append(txt)
                    for text, bbox in p.pdf._merge_blocks(raw_lines):
                        if not p.model.is_app_watermark(text):
                            items.append(((0, bbox[1]), "text_block", (text, bbox)))
                            existing_boxes.append(bbox)
                # 把原生表格里的非空行也纳入按行输出
                for t in native_tables:
                    rows_map: dict[int, list[Any]] = {}
                    for c in t.cells:
                        if c.text.strip():
                            rows_map.setdefault(c.row, []).append(c)
                    for r in sorted(rows_map):
                        rec_page.line_texts.append(
                            "\t".join(c.text.strip() for c in sorted(rows_map[r], key=lambda x: x.col))
                        )

                has_native_text = bool(items or rec_page.line_texts)
                # 检查页面是否包含有效面积的图像对象（过滤零宽/零高退化图元）
                has_images = any(
                    max(0.0, float(im["x0"])) < min(float(page.width), float(im["x1"]))
                    and max(0.0, float(im["top"])) < min(float(page.height), float(im["bottom"]))
                    for im in page.images
                )

                # 2. 判断是否需要补识别：
                # - 有原生文字且无图（哪怕短文本）：纯文本页，无需 OCR，绝不报空页或跳过；
                # - 无原生文字且无图：真正空白页，标 empty_pages，无需白跑 OCR；
                # - 无原生文字且有图：纯扫描页，按 enable_ocr 决定 OCR 或跳过；
                # - 有原生文字且有图：短文本页或混排页按独立大图区域 / 混排规则补识别，并用 existing_boxes 去重，
                #   关 OCR 时仍完整保留已提取的原生文字层，仅提示跳过了图片区域。
                is_pure_scanned = (not has_native_text) and has_images
                is_blank_no_image = (not has_native_text) and (not has_images)
                is_mixed = False
                regions = None
                if has_native_text and has_images:
                    if is_short_or_no_text:
                        is_mixed = p.pdf._is_mixed(page)
                        if not is_mixed:
                            regions = p.pdf._image_regions(page) or None
                            # 若短原生文本页含非整页大图但不足独立大图阈值，仍走整页去重补识别
                            if regions is None:
                                is_mixed = True
                    else:
                        is_mixed = p.pdf._is_mixed(page)
                        if not is_mixed:
                            regions = p.pdf._image_regions(page) or None
                need_ocr = is_pure_scanned or is_mixed or bool(regions)

                if is_blank_no_image:
                    rec_page.empty = True
                    empty_pages.append(page_no)
                elif need_ocr and not enable_ocr:
                    if is_pure_scanned:
                        rec_page.source_kind = "skipped"
                        skipped_pages.append(page_no)
                    else:
                        # 含原生文字的混排/短文本带图页：关闭 OCR 时保留原生文字层，仅提示跳过的图片区域
                        skipped_pages.append(page_no)
                elif need_ocr:
                    rec_page.source_kind = "scanned" if is_pure_scanned else "mixed"
                    ocr_page_count += 1
                    if pdfium_doc is None:
                        pdfium_doc = pdfium.PdfDocument(data)
                    img, scale = p.pdf._render_page(pdfium_doc, page_no)
                    try:
                        _check_abort(check_cancel, deadline_mono)
                        if regions:
                            img_for_table, raw_ocr_lines = p.pdf._crop_lines(img, scale, regions)
                        else:
                            img_for_table = img
                            raw_ocr_lines = p.ocr.recognize(img)
                        _check_abort(check_cancel, deadline_mono)

                        # 去重：去掉与已有矢量文字重叠的 OCR 行，避免混排页重字
                        deduped_px = [
                            ln
                            for ln in raw_ocr_lines
                            if regions or not _overlaps_any([v / scale for v in ln.bbox], existing_boxes)
                        ]
                        cleaned_px = p.ocr.clean_lines(deduped_px, p.model.LOW_OCR_CONF)

                        if collect_invisible_spans and cleaned_px:
                            page_spans: list[InvisibleTextSpan] = []
                            for ln in cleaned_px:
                                if not ln.text.strip() or p.model.is_app_watermark(ln.text):
                                    continue
                                pt_box = (
                                    float(ln.bbox[0] / scale),
                                    float(ln.bbox[1] / scale),
                                    float(ln.bbox[2] / scale),
                                    float(ln.bbox[3] / scale),
                                )
                                page_spans.append(InvisibleTextSpan(text=ln.text, bbox=pt_box))
                            if page_spans:
                                spans_by_page[page_no] = page_spans

                        # 线框表格在像素图上检测，单元格框直接换算为 PDF 点
                        ocr_tables, used = p.ocr_table.find_tables(img_for_table, cleaned_px, scale)
                        for ln in cleaned_px:
                            ln.bbox = [v / scale for v in ln.bbox]

                        for ln in sorted(cleaned_px, key=lambda d: (d.bbox[1], d.bbox[0])):
                            if ln.text.strip() and not p.model.is_app_watermark(ln.text):
                                rec_page.line_texts.append(ln.text.strip())

                        rest = [ln for i, ln in enumerate(cleaned_px) if i not in used]
                        page_w, page_h = img.width / scale, img.height / scale
                        split = p.ocr.split_two_columns(rest, page_w, page_h)
                        ocr_confs: list[float] = []
                        if split is not None:
                            top_lns, left_lns, right_lns, bot_lns, split_x = split
                            body_lns = left_lns + right_lns
                            body_top = min(ln.bbox[1] for ln in body_lns)
                            body_bot = max(ln.bbox[3] for ln in body_lns)
                            for t in ocr_tables:
                                t_box = t.bbox if t.bbox else [0.0, t.top, page_w, t.top]
                                sec = p.pdf._section_of_box(t_box, body_top, body_bot, split_x)
                                items.append(((sec, t.top), "ocr_table", t))
                                for cell in t.cells:
                                    ocr_confs.append(cell.conf)
                            for sec, group in ((0, top_lns), (1, left_lns), (2, right_lns), (3, bot_lns)):
                                for block in p.ocr.merge_lines(group):
                                    text, bbox, conf = p.ocr.block_of(block)
                                    if (regions or not _overlaps_any(bbox, existing_boxes)) and not p.model.is_app_watermark(text):
                                        items.append(((sec, bbox[1]), "ocr_block", (text, bbox, conf)))
                                        ocr_confs.append(conf)
                        else:
                            for t in ocr_tables:
                                items.append(((0, t.top), "ocr_table", t))
                                for cell in t.cells:
                                    ocr_confs.append(cell.conf)
                            for block in p.ocr.merge_lines(rest):
                                text, bbox, conf = p.ocr.block_of(block)
                                if (regions or not _overlaps_any(bbox, existing_boxes)) and not p.model.is_app_watermark(text):
                                    items.append(((0, bbox[1]), "ocr_block", (text, bbox, conf)))
                                    ocr_confs.append(conf)

                        if not ocr_confs:
                            if not has_native_text and not regions:
                                rec_page.empty = True
                                empty_pages.append(page_no)
                        elif any(c < p.model.LOW_OCR_CONF for c in ocr_confs):
                            rec_page.low_confidence = True
                            low_conf_pages.append(page_no)
                    finally:
                        try:
                            img.close()
                        except Exception:
                            pass

                # 3. 汇总当前页块与表
                items.sort(key=lambda it: it[0])
                for _, kind, content in items:
                    if kind == "text_block":
                        text, bbox = content
                        rec_page.blocks.append(ExportBlock(kind="paragraph", top=float(bbox[1]), text=text))
                    elif kind == "ocr_block":
                        text, bbox, _conf = content
                        rec_page.blocks.append(ExportBlock(kind="paragraph", top=float(bbox[1]), text=text))
                    elif kind == "pdf_table":
                        tbl_idx += 1
                        exp_tbl = _convert_pdf_table(content, page_no, tbl_idx)
                        rec_page.tables.append(exp_tbl)
                        rec_page.blocks.append(ExportBlock(kind="table", top=exp_tbl.top, table=exp_tbl))
                    elif kind == "ocr_table":
                        tbl_idx += 1
                        exp_tbl = _convert_ocr_table(content, page_no, tbl_idx)
                        rec_page.tables.append(exp_tbl)
                        rec_page.blocks.append(ExportBlock(kind="table", top=exp_tbl.top, table=exp_tbl))

                pages_out.append(rec_page)
    finally:
        if pdfium_doc is not None:
            pdfium_doc.close()

    warnings: list[dict[str, Any]] = []
    if low_conf_pages:
        warnings.append(
            {
                "code": "low_confidence_pages",
                "pages": low_conf_pages,
                "message": f"第 {', '.join(str(x) for x in low_conf_pages)} 页识别置信度较低，请核对原件。",
            }
        )
    if empty_pages:
        warnings.append(
            {
                "code": "empty_pages",
                "pages": empty_pages,
                "message": f"第 {', '.join(str(x) for x in empty_pages)} 页未识别到文字。",
            }
        )
    if skipped_pages:
        warnings.append(
            {
                "code": "scanned_pages_skipped",
                "pages": skipped_pages,
                "message": f"第 {', '.join(str(x) for x in skipped_pages)} 页为扫描页或含图片区域已跳过，如需识别请开启 OCR。",
            }
        )

    doc = RecognizedDocument(page_count=len(pages_out), pages=pages_out, warnings=warnings)
    return doc, spans_by_page


# --- 5 项工具箱操作统一入口 ---

MIME_TXT = "text/plain; charset=utf-8"
MIME_PDF = "application/pdf"
MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIME_ZIP = "application/zip"


def execute_operation(
    operation: str,
    files: list[tuple[str, bytes]],
    params: dict[str, Any],
    *,
    max_pages: int | None = None,
    check_cancel: Callable[[], bool] | None = None,
    deadline_mono: float | None = None,
    font_path: str | Path | None = None,
) -> RecognitionOutput:
    """执行白名单识别操作（ocr_text / searchable_pdf / to_docx / to_xlsx / text_batch）。"""
    if not files:
        raise RecognitionInputError("unsupported_file", "缺少输入文件。")

    if operation == "ocr_text":
        ext, data = files[0]
        layout_mode = str(params.get("layout_mode", "paragraph")).strip().lower()
        if layout_mode not in ("paragraph", "line"):
            layout_mode = "paragraph"
        if ext.lower() == ".pdf":
            doc, _ = recognize_pdf_bytes(
                data,
                enable_ocr=True,
                max_pages=max_pages,
                check_cancel=check_cancel,
                deadline_mono=deadline_mono,
            )
        else:
            doc = recognize_image_bytes(data, check_cancel=check_cancel, deadline_mono=deadline_mono)
        txt_bytes = export_text(doc, layout_mode=layout_mode)
        if not txt_bytes.strip():
            raise RecognitionInputError("no_text_recognized", "未能从文件中识别出有效文字，请检查清晰度或原件内容。", file_index=0)
        return RecognitionOutput(
            content=txt_bytes,
            filename="result.txt",
            mime=MIME_TXT,
            extension=".txt",
            page_count=doc.page_count,
            warnings=doc.warnings,
        )

    if operation == "searchable_pdf":
        ext, data = files[0]
        if ext.lower() != ".pdf":
            raise RecognitionInputError("unsupported_file", "可搜索 PDF 仅支持 PDF 文件。", file_index=0)
        doc, spans_by_page = recognize_pdf_bytes(
            data,
            enable_ocr=True,
            collect_invisible_spans=True,
            max_pages=max_pages,
            check_cancel=check_cancel,
            deadline_mono=deadline_mono,
        )
        warnings = list(doc.warnings)
        if not spans_by_page:
            has_any_text = any(pg.blocks or pg.line_texts for pg in doc.pages)
            if not has_any_text:
                raise RecognitionInputError("no_text_recognized", "未在扫描页中识别到可写入的文字层。", file_index=0)
            warnings.append(
                {
                    "code": "already_searchable",
                    "pages": [],
                    "message": "文档已包含完整文字层，已原样保留输出。",
                }
            )
            out_pdf = data
        else:
            out_pdf = apply_invisible_text_layer(data, spans_by_page, font_path=font_path)
        return RecognitionOutput(
            content=out_pdf,
            filename="result.pdf",
            mime=MIME_PDF,
            extension=".pdf",
            page_count=doc.page_count,
            warnings=warnings,
        )

    if operation == "to_docx":
        ext, data = files[0]
        content_mode = str(params.get("content_mode", "text_and_tables")).strip().lower()
        if content_mode not in ("text_and_tables", "text_only"):
            content_mode = "text_and_tables"
        if ext.lower() == ".pdf":
            doc, _ = recognize_pdf_bytes(
                data,
                enable_ocr=True,
                max_pages=max_pages,
                check_cancel=check_cancel,
                deadline_mono=deadline_mono,
            )
        else:
            doc = recognize_image_bytes(data, check_cancel=check_cancel, deadline_mono=deadline_mono)
        if not any(pg.blocks or pg.line_texts for pg in doc.pages):
            raise RecognitionInputError("no_text_recognized", "未能从文件中识别出可导出的文字或表格。", file_index=0)
        docx_bytes = export_docx(doc, content_mode=content_mode)
        return RecognitionOutput(
            content=docx_bytes,
            filename="result.docx",
            mime=MIME_DOCX,
            extension=".docx",
            page_count=doc.page_count,
            warnings=doc.warnings,
        )

    if operation == "to_xlsx":
        ext, data = files[0]
        sheet_mode = str(params.get("sheet_mode", "by_table")).strip().lower()
        if sheet_mode not in ("by_table", "by_page"):
            sheet_mode = "by_table"
        if ext.lower() == ".pdf":
            doc, _ = recognize_pdf_bytes(
                data,
                enable_ocr=True,
                max_pages=max_pages,
                check_cancel=check_cancel,
                deadline_mono=deadline_mono,
            )
        else:
            doc = recognize_image_bytes(data, check_cancel=check_cancel, deadline_mono=deadline_mono)
        try:
            xlsx_bytes = export_xlsx(doc, sheet_mode=sheet_mode)
        except NoTablesFoundError as exc:
            raise RecognitionInputError("no_tables_found", str(exc), file_index=0)
        total_tables = sum(len(pg.tables) for pg in doc.pages)
        return RecognitionOutput(
            content=xlsx_bytes,
            filename="result.xlsx",
            mime=MIME_XLSX,
            extension=".xlsx",
            page_count=doc.page_count,
            item_count=total_tables,
            warnings=doc.warnings,
        )

    if operation == "text_batch":
        enable_ocr = bool(params.get("enable_ocr", True))
        zip_buf = io.BytesIO()
        all_warnings: list[dict[str, Any]] = []
        total_pages = 0
        with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx, (ext, data) in enumerate(files):
                _check_abort(check_cancel, deadline_mono)
                if ext.lower() != ".pdf":
                    raise RecognitionInputError(
                        "unsupported_file",
                        f"第 {idx + 1} 个文件不是 PDF，批量提取文字仅支持 PDF。",
                        file_index=idx,
                    )
                try:
                    doc, _ = recognize_pdf_bytes(
                        data,
                        enable_ocr=enable_ocr,
                        max_pages=max_pages,
                        check_cancel=check_cancel,
                        deadline_mono=deadline_mono,
                    )
                except RecognitionInputError as exc:
                    raise RecognitionInputError(
                        exc.code,
                        f"第 {idx + 1} 个文件：{exc.message}",
                        file_index=idx,
                        page_number=exc.page_number,
                    )
                total_pages += doc.page_count
                txt_bytes = export_text(doc, layout_mode="paragraph")
                if not txt_bytes.strip():
                    txt_bytes = "（该文档未提取到可识别文字）\n".encode("utf-8")
                    all_warnings.append(
                        {
                            "code": "empty_file",
                            "file_index": idx,
                            "pages": list(range(1, doc.page_count + 1)),
                            "message": f"第 {idx + 1} 个文件未提取到文字。",
                        }
                    )
                for w in doc.warnings:
                    entry = dict(w)
                    entry["file_index"] = idx
                    entry["message"] = f"第 {idx + 1} 个文件：{w.get('message', '')}"
                    all_warnings.append(entry)
                zf.writestr(f"{idx + 1:03d}.txt", txt_bytes)

        return RecognitionOutput(
            content=zip_buf.getvalue(),
            filename="result.zip",
            mime=MIME_ZIP,
            extension=".zip",
            page_count=total_pages,
            item_count=len(files),
            warnings=all_warnings,
        )

    raise RecognitionInputError("unsupported_operation", "不支持的识别操作类型。")
