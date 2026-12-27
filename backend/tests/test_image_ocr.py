"""图像凭证识字（V35-C-01）：PDF 文字页上的独立大图局部 OCR，DOCX 内嵌图片 OCR（当场 / 延后）与导出锚定。

图片用虚构的 quotation_clear.png（内容见 fixtures/images/manifest.yaml），真实 OCR。
"""
import io
import re
from pathlib import Path

import pytest
from PIL import Image

from app.parsing import docx_images
from app.parsing.docx import parse_docx
from app.parsing.pdf import inspect_pdf, parse_pdf

IMAGE = Path(__file__).resolve().parent / "fixtures" / "images" / "quotation_clear.png"
BODY = "本页为投标文件的说明文字，以下附保证金回单截图及营业执照复印件，内容均为虚构，仅用于测试。" * 4


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


def _seal_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (300, 300), "red").save(buf, "PNG")
    return buf.getvalue()


def _pdf() -> bytes:
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    pdfmetrics.registerFont(TTFont("WQY", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", subfontIndex=0))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595.27, 841.89), invariant=1)
    c.setFont("WQY", 10)
    for i in range(0, len(BODY), 45):  # 页上部 ≥ 200 字的矢量文字
        c.drawString(50, 800 - i // 45 * 14, BODY[i:i + 45])
    c.drawImage(ImageReader(str(IMAGE)), 60, 260, width=420, height=420 * 0.6)  # 独立大图
    c.drawImage(ImageReader(io.BytesIO(_seal_png())), 450, 80, width=100, height=100)  # 印章大小，不识别
    c.showPage()
    c.save()
    return buf.getvalue()


def test_pdf_text_page_large_image_is_cropped_and_ocred():
    data = _pdf()
    assert inspect_pdf(data).scanned_pages == [1]  # 计入 OCR 页数
    parsed = parse_pdf(data, 1)
    assert parsed.ocr_pages == 1 and "第 1 页为图文混排，已对图片部分做 OCR" in parsed.warnings
    ocr = [n for n in parsed.nodes if n.ocr_conf is not None]
    text = norm("".join(n.text for n in ocr))
    assert "QT-2026-0508" in text and "报价函" in text
    assert all(n.bbox[1] >= 841.89 - 260 - 252 - 2 and n.bbox[3] <= 841.89 - 260 + 2 for n in ocr)  # 只在图片区域内
    assert sum(norm(n.text).count("仅用于测试") for n in parsed.nodes) == 4  # 矢量文字不重复
    assert len({n.loc for n in parsed.nodes}) == len(parsed.nodes)
    # 名额用完：图片区域不识别、文件不失败
    over = parse_pdf(data, 1, region_budget=0)
    assert over.ocr_pages == 0 and "另有 1 页中的图片超出 OCR 页数上限，未识别文字" in over.warnings


def _docx() -> bytes:
    from docx import Document
    from docx.shared import Cm

    doc = Document()
    doc.add_paragraph("一、营业执照")
    doc.add_paragraph().add_run().add_picture(str(IMAGE), width=Cm(14))
    doc.add_paragraph("二、印章").add_run().add_picture(io.BytesIO(_seal_png()), width=Cm(3))  # 小图不识别
    doc.add_paragraph("三、其他说明")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_docx_inline_image_ocr_and_export_anchor():
    from app.export.docx_anchor import load_anchors
    from app.tasks.pipeline import _parse_bytes

    data = _docx()
    parsed, _ = _parse_bytes("docx", data, 1, 0)
    assert parsed.ocr_pages == 1 and docx_images.WARN_DONE.format(count=1) in parsed.warnings
    assert not any("嵌入对象" in w for w in parsed.warnings)
    locs = [n.loc for n in parsed.nodes]
    images = [n for n in parsed.nodes if n.loc.startswith("F1-IM1-")]
    assert images and all(n.part == "body" and n.page is None and n.bbox is None for n in images)
    assert "QT-2026-0508" in norm("".join(n.text for n in images))
    # 图片节点紧跟在图片前的段落之后、下一段之前
    assert locs.index(images[0].loc) == locs.index("F1-P1") + 1 and locs[-1] == "F1-P3"
    assert [n.ord for n in parsed.nodes] == list(range(1, len(locs) + 1))

    anchors = load_anchors(data, 1, {n.loc: n.text for n in parsed.nodes})
    paragraph = anchors.locate(images[0].loc, "QT-2026-0508").paragraph
    assert paragraph._p.xpath(".//a:blip")  # 落在图片所在段落，不报“与任务记录不一致”

    over, _ = _parse_bytes("docx", data, 1, 100)  # 名额用完：不识别、不失败
    assert over.ocr_pages == 0 and docx_images.WARN_OVER.format(count=1) in over.warnings


def test_docx_deferred_ord_falls_between_neighbours():
    data = _docx()
    parsed = docx_images.defer(data, parse_docx(data, 1), 1000)
    assert parsed.ocr_pending == [1] and docx_images.WARN_PENDING.format(count=1) in parsed.warnings
    ords = {n.loc: n.ord for n in parsed.nodes}
    [(no, nodes, confs)] = list(docx_images.ocr_pending(data, 1, [1]))
    assert no == 1 and nodes and confs
    assert all(ords["F1-P1"] < n.ord < ords["F1-P2"] for n in nodes)


def _mixed_b04_docx() -> bytes:
    """PRD-B04 混合虚构样本：证照图、空白图、超限证照图、损坏图、小印章、文本框图、页眉图（共 7 张）。"""
    import zipfile

    img_good = IMAGE.read_bytes()
    buf_blank = io.BytesIO()
    Image.new("RGB", (600, 450), "white").save(buf_blank, "PNG", compress_level=0)
    img_blank = buf_blank.getvalue()
    img_seal = _seal_png()
    img_corrupt = b"\x89PNG\r\n\x1a\n" + b"\x00" * 10000

    ns = (
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'
    )
    draw = lambda rid: (
        f'<w:r><w:drawing><wp:inline><a:graphic><a:graphicData><pic:pic><pic:blipFill>'
        f'<a:blip r:embed="{rid}"/></pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>'
    )
    body = (
        f'<w:p><w:r><w:t>一、证照复印件</w:t></w:r>{draw("rId1")}</w:p>'
        f'<w:p><w:r><w:t>二、空白附件</w:t></w:r>{draw("rId2")}</w:p>'
        f'<w:p><w:r><w:t>三、超限证照</w:t></w:r>{draw("rId3")}</w:p>'
        f'<w:p><w:r><w:t>四、损坏图片</w:t></w:r>{draw("rId4")}</w:p>'
        f'<w:p><w:r><w:t>五、签章印章</w:t></w:r>{draw("rId5")}</w:p>'
        f'<w:p><w:r><w:t>六、正文附文本框</w:t></w:r>'
        f'<w:r><w:drawing><w:txbxContent><w:p><w:r><w:t>文本框说明</w:t></w:r>{draw("rId6")}</w:p></w:txbxContent></w:drawing></w:r></w:p>'
        '<w:sectPr><w:headerReference w:type="default" r:id="rIdHdr"/></w:sectPr>'
    )
    header = f'<?xml version="1.0" encoding="UTF-8"?><w:hdr {ns}><w:p><w:r><w:t>页眉标识</w:t></w:r>{draw("rIdH1")}</w:p></w:hdr>'
    rel_base = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
    mk_rels = lambda lst: (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(f'<Relationship Id="{i}" Type="{rel_base}{t}" Target="{tg}"/>' for i, t, tg in lst)
        + "</Relationships>"
    )
    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="png" ContentType="image/png"/></Types>'
        ),
        "word/document.xml": f'<?xml version="1.0" encoding="UTF-8"?><w:document {ns}><w:body>{body}</w:body></w:document>',
        "word/_rels/document.xml.rels": mk_rels([
            ("rId1", "image", "media/cert_ok.png"),
            ("rId2", "image", "media/blank.png"),
            ("rId3", "image", "media/cert_over.png"),
            ("rId4", "image", "media/corrupt.png"),
            ("rId5", "image", "media/seal.png"),
            ("rId6", "image", "media/tb_cert.png"),
            ("rIdHdr", "header", "header1.xml"),
        ]),
        "word/header1.xml": header,
        "word/_rels/header1.xml.rels": mk_rels([("rIdH1", "image", "media/hdr_cert.png")]),
        "word/media/cert_ok.png": img_good,
        "word/media/blank.png": img_blank,
        "word/media/cert_over.png": img_good,
        "word/media/corrupt.png": img_corrupt,
        "word/media/seal.png": img_seal,
        "word/media/tb_cert.png": img_good,
        "word/media/hdr_cert.png": img_good,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in parts.items():
            zf.writestr(name, content.encode("utf-8") if isinstance(content, str) else content)
    return buf.getvalue()


def test_prd_b04_mixed_sample_mutually_exclusive_counts_and_bid_parity():
    """PRD-B04 (P2-02): 混合样本 7 张图的互斥状态之和等于发现数，成功数只含有效文字，
    排除区域 OCR 文字不进入外发请求，普通审核与标书延后识别口径及签章人工核验提示完全一致。"""
    from app.parsing.model import ImageOcrStats
    from app.redaction import outbound

    data = _mixed_b04_docx()

    # 1. 普通审核（当场识别，预算 2：前两张合格正文图 cert_ok + blank 进入 OCR，第 3 张 cert_over 预算耗尽）
    inline = docx_images.ocr_inline(data, parse_docx(data, 1), 1, budget=2)
    st = inline.image_ocr_stats
    assert st is not None and st.is_consistent()
    assert (st.discovered, st.recognized, st.no_text, st.failed, st.skipped_size, st.budget_exhausted, st.excluded_region, st.pending) == (
        7, 1, 1, 1, 1, 1, 2, 0
    )
    assert st.seal_manual_required is True
    # 成功数只含有效文字（1 张），不把空白图/损坏图/排除区图算进成功
    assert docx_images.WARN_DONE.format(count=1) in inline.warnings
    assert docx_images.WARN_OVER.format(count=1) in inline.warnings
    assert docx_images.WARN_SEAL_MANUAL in inline.warnings
    assert any("内嵌图片统计：发现 7 张（有效文字 1、无字 1、识别失败 1、尺寸跳过 1、预算耗尽 1、区域排除 2）" == w for w in inline.warnings)
    # 排除区域的 OCR 文字未进入正文与外发请求，合格正文证照只出现一次
    ocr_nodes = [n for n in inline.nodes if "-IM" in n.loc]
    assert all(n.part == "body" and n.parent_loc == "F1-P1" for n in ocr_nodes)
    out = outbound.build([], [(n.loc, n.clause_no, n.text) for n in inline.nodes if n.part == "body"])
    assert out.count("QT-2026-0508") == 1

    # 2. 标书延后识别（同样预算 2）
    deferred = docx_images.defer(data, parse_docx(data, 1), budget=2)
    assert deferred.ocr_pending == [1, 2]
    assert deferred.image_ocr_stats is not None and deferred.image_ocr_stats.is_consistent()
    assert deferred.image_ocr_stats.pending == 2
    bid_stats = ImageOcrStats.from_dict(deferred.image_ocr_stats.to_dict())
    outcomes: dict[int, tuple[str, dict]] = {}
    for no, _nodes, _confs in docx_images.ocr_pending(data, 1, deferred.ocr_pending, outcomes=outcomes):
        status, loc_info = outcomes[no]
        bid_stats.pending = max(0, bid_stats.pending - 1)
        if status == "recognized":
            bid_stats.recognized += 1
        elif status == "failed":
            bid_stats.failed += 1
            bid_stats.uncovered_locations.append(loc_info)
        else:
            bid_stats.no_text += 1
            bid_stats.uncovered_locations.append(loc_info)
    assert bid_stats.is_consistent()
    assert (
        bid_stats.discovered, bid_stats.recognized, bid_stats.no_text, bid_stats.failed,
        bid_stats.skipped_size, bid_stats.budget_exhausted, bid_stats.excluded_region, bid_stats.pending,
    ) == (
        st.discovered, st.recognized, st.no_text, st.failed,
        st.skipped_size, st.budget_exhausted, st.excluded_region, st.pending,
    )
    bid_warnings = docx_images.strip_image_warnings(deferred.warnings) + docx_images.build_warnings(bid_stats)
    assert bid_warnings == inline.warnings

def test_prd_b04_order_and_uncovered_locations():
    """同图从页眉升级为正文，不抢占更早的正文图名额；第十三处仍有锚点。"""
    import zipfile

    src, dst = io.BytesIO(_mixed_b04_docx()), io.BytesIO()
    with zipfile.ZipFile(src) as old, zipfile.ZipFile(dst, "w") as new:
        for name in old.namelist():
            data = old.read(name)
            if name == "word/_rels/header1.xml.rels":
                data = data.replace(b"hdr_cert.png", b"cert_over.png")
            if name == "word/document.xml":
                more = "".join(
                    f'<w:p><w:r><w:t>附件{i}</w:t><w:drawing><a:blip r:embed="missing{i}"/></w:drawing></w:r></w:p>'
                    for i in range(13)
                )
                data = data.replace(b"<w:sectPr>", more.encode() + b"<w:sectPr>")
            new.writestr(name, data)
    raw = dst.getvalue()
    parsed = parse_docx(raw, 1)
    picks = docx_images.select(raw, parsed)
    result = docx_images.defer(raw, parsed, 1)
    assert ([p.parent_loc for p in picks], "F1-P19" in "".join(result.warnings)) == (
        ["F1-P1", "F1-P2", "F1-P3"], True
    )
