"""逐个文件识别（设计第三节）：XML、OFD 读结构化数据；PDF 文字层按坐标套版式；扫描件与照片走现有 RapidOCR。

二维码只用于核对。调用方（job）对每个文件持 worker.ocr_slot()：pdfium 与 OCR 引擎都不是线程安全的。
识别出的文字、号码、名称与文件名都不写日志。
"""
import io
import math
from dataclasses import dataclass, field

from app.invoice import layout, qr, structured
from app.invoice.layout import Seg
from app.invoice.model import Invoice, SourceRef
from app.parsing.model import LOW_OCR_CONF, MAX_PDF_PAGES

QR_DPI = (200, 300)  # 先试 200 DPI，解不出再试 300 DPI（设计第三节）
OCR_DPI = 200
MAX_PHOTO_SIDE = 3200
TEXT_PAGE_MIN_CHARS = 20

MSG_PDF_PASSWORD = "PDF 设有打开密码，请取消密码后再传"
MSG_PDF_BAD = "PDF 无法读取，可能已损坏"
MSG_TOO_MANY_PAGES = f"PDF 超过 {MAX_PDF_PAGES} 页"
MSG_QUICK_PAGE_BUDGET = "本批剩余的核验页数不足"
MSG_IMAGE_BAD = "图片无法读取"
MSG_NOT_INVOICE = "认不出是发票"
MSG_NON_INVOICE = "确认是非发票辅助材料"
MSG_OCR_DEFERRED = "后台识别让路"
MSG_NO_NUMBER = "未读到发票号码"
MSG_MULTI = "这一页像有多张发票，请分开后再传"
MSG_OCR_FULL = "本批扫描件与照片已满 100 页，其余未识别"

# 票据硬保护词：出现任一词时绝不自动判为非发票，宁留待识别或人工预览核对。
_GENERAL_INVOICE_GUARD = (
    "发票", "电子客票", "报销凭证", "价税合计", "税额", "税率", "纳税人",
    "购买方", "销售方", "车票", "票价", "航班", "机票", "开票人", "机器编号", "校验码",
    "票据代码", "票据号码", "非税收入", "财政部监制", "财政电子票据", "财政票据",
    "医疗门诊收费票据", "医疗住院收费票据",
)
_TEXT_PDF_INVOICE_GUARD = (
    "发票", "客票", "报销凭证", "价税合计", "税额", "税率", "纳税人", "开票",
    "购买方", "销售方", "车票", "乘车", "航班", "机票", "通行费", "收据", "票据",
    "非税收入", "财政",
)
_NON_INVOICE_TITLES = (
    "出差行程计划单", "网约车行程单", "出行行程单", "行程报销单", "乘车明细",
    "会议签到表", "聊天记录截图",
    "电子回单", "银行回单", "回单编号", "交易流水号", "付款回单", "转账凭证", "支付凭证",
    "账单详情", "交易单号", "商户单号", "支付成功", "微信支付", "支付宝",
    "报销审批单", "费用报销单", "差旅费报销单", "出差申请单", "采购申请单",
    "入库单", "出库单", "验收单", "过磅单", "检斤单", "对账单", "结算清单",
    "销货清单", "货物或应税劳务、服务清单", "收款收据", "往来结算票据",
    "酒店水单", "宾馆水单", "消费明细",
)
# 票根网等导出的通行费汇总单本身含“发票/税额/价税合计/财政”等栏目词，但绝非单张发票。
_SUMMARY_SHEET_TITLES = (
    "收费公路通行费电子票据汇总单",
    "收费公路通行费增值税电子普通发票汇总单",
    "通行费电子票据汇总单",
    "通行费电子发票汇总单",
)


def _is_summary_sheet(body: str) -> bool:
    if not body:
        return False
    compact = "".join(body.split())
    return any(t in compact for t in _SUMMARY_SHEET_TITLES)


def is_certain_non_invoice(body: str, *, source: str, has_qr: bool) -> bool:
    """高置信度非发票判定（仅用于 OA 同步自动过滤）：无二维码、无税务/财政票据特征，且有明确非票据证据。"""
    if not body:
        return False
    if _is_summary_sheet(body):
        return True
    if has_qr:
        return False
    upper = body.upper()
    if "OFFICIALRECEIPT" in upper or "IMMIGRATION" in upper:
        return False
    cjk_count = sum(1 for ch in body if "\u4e00" <= ch <= "\u9fff")

    # 1. 明确的非发票辅助单据或手机支付/订单截图（要求可读汉字足够多，防止模糊票面误杀）
    if cjk_count >= 15 and not any(t in body for t in _GENERAL_INVOICE_GUARD):
        if any(t in body for t in _NON_INVOICE_TITLES):
            return True
        if ("付款" in body and "实付" in body) or ("订单编号" in body and ("实付" in body or "支付方式" in body)):
            return True

    # 2. 原生文字层 PDF（非 OCR 扫描）且有大量正常汉字（排除乱码字体），但完全不含任何票据相关词汇
    if source == "text" and cjk_count >= 40 and not any(t in body for t in _TEXT_PDF_INVOICE_GUARD):
        return True

    return False


@dataclass
class FileResult:
    invoices: list[Invoice] = field(default_factory=list)
    failures: list[tuple[int | None, str]] = field(default_factory=list)  # (页码, 原因)
    ocr_pages: int = 0
    page_count: int = 1


def recognize(name: str, ext: str, data: bytes, *, ocr_budget: int, source_id: str | None = None,
              continue_ocr=None, single=False, quick_multi=False, page_budget=None) -> FileResult:
    if ext == "xml":
        return _single(name, structured.read_xml(data, single=single), source_id)
    if ext == "ofd":
        return _single(name, structured.read_ofd(data, single=single), source_id)
    if ext == "pdf":
        return _read_pdf(name, data, ocr_budget, source_id, continue_ocr=continue_ocr, single=single,
                         quick_multi=quick_multi, page_budget=page_budget)
    return _read_photo(name, data, ocr_budget, source_id, single=single, quick_multi=quick_multi)


def _single(name: str, got: Invoice | str, source_id: str | None) -> FileResult:
    if isinstance(got, str):
        return FileResult(failures=[(None, got)])
    got.files = [name]
    if source_id is not None:
        got.sources = [SourceRef(source_id)]
    return FileResult(invoices=[got])


# ---------------------------------------------------------------- 图像处理

def remove_red(img):
    """去红章：只把鲜红的印章色换成白色，压在名称、备注上的印章不再干扰识别。

    数电票的版式标签本身是暗红色（实测约 128,0,0），不能按“偏红”一刀切，否则锚点全被抹掉；
    这里只去亮度高、饱和的红（印章油墨、浅色水印），暗红的标签与黑字保留。"""
    import numpy as np
    from PIL import Image

    arr = np.asarray(img.convert("RGB")).astype(np.int16)
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    mask = (r >= 200) & (r - np.maximum(g, b) > 45)
    if not mask.any():
        return img
    out = arr.copy()
    out[mask] = 255
    return Image.fromarray(out.astype(np.uint8))


def straighten(img):
    """照片做透视矫正：找面积最大的四边形（占画面 30%～97%）拉成矩形；找不到时原样返回。"""
    import cv2
    import numpy as np
    from PIL import Image

    arr = np.asarray(img.convert("RGB"))
    h, w = arr.shape[:2]
    # 四周一圈已是白纸（扫描件、裁好的图）：纸占满画面，不再找框，免得把票面里的表格框当成纸边
    m = max(2, min(h, w) // 40)
    border = np.concatenate([arr[:m].reshape(-1, 3), arr[-m:].reshape(-1, 3), arr[:, :m].reshape(-1, 3), arr[:, -m:].reshape(-1, 3)])
    if border.mean() > 200:
        return img
    k = 1000 / max(h, w) if max(h, w) > 1000 else 1.0
    small = cv2.resize(arr, (max(1, int(w * k)), max(1, int(h * k)))) if k != 1.0 else arr
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_RGB2GRAY), (5, 5), 0)
    edges = cv2.dilate(cv2.Canny(gray, 50, 150), np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    area_all = small.shape[0] * small.shape[1]
    best = None
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        approx = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
        if len(approx) == 4 and 0.3 * area_all <= cv2.contourArea(approx) <= 0.97 * area_all:
            best = approx.reshape(4, 2).astype(np.float32) / k
            break
    if best is None:
        return img
    s, d = best.sum(axis=1), np.diff(best, axis=1).ravel()
    tl, br, tr, bl = best[np.argmin(s)], best[np.argmax(s)], best[np.argmin(d)], best[np.argmax(d)]
    width = int(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl)))
    height = int(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl)))
    if width < 200 or height < 100:
        return img
    m = cv2.getPerspectiveTransform(np.float32([tl, tr, br, bl]),
                                    np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]]))
    return Image.fromarray(cv2.warpPerspective(arr, m, (width, height), flags=cv2.INTER_CUBIC))


def _ocr_segs(img) -> list[Seg]:
    from app.parsing import ocr

    return [Seg(ln.text, *ln.bbox, conf=ln.conf) for ln in ocr.recognize(remove_red(img))]


# ---------------------------------------------------------------- 一页 → 票

def _page_invoices(name: str, segs: list[Seg], qrs, width: float, source: str,
                   page: int, source_id: str | None, res: FileResult, *, single=False, quick_multi=False) -> None:
    groups = layout.split_page(segs, width)
    if groups is None or (single and (len(groups) > 1 or len(qrs) > 1)):
        res.failures.append((page, MSG_MULTI))
        return
    codes = layout.assign_qr(groups, qrs)
    if quick_multi and len(qrs) > sum(code is not None for code in codes):
        # 同页看到不同的二维码却不能逐一归属：不能只认首张，更不能将票面与另一张二维码拼接。
        res.failures.append((page, MSG_MULTI))
        return
    for group, code in zip(groups, codes):
        rows = layout.build_rows(group)
        inv = layout.read_invoice(rows, source=source, low_conf=LOW_OCR_CONF)
        if not inv.number:
            body = "".join("".join(s.text.split()) for s in group) if source_id == "oa" and len(groups) == 1 else ""
            if body and _is_summary_sheet(body):
                res.failures.append((page, MSG_NON_INVOICE))
            elif layout.looks_like_invoice(rows):
                res.failures.append((page, MSG_NO_NUMBER))
            elif quick_multi and len(groups) > 1:
                res.failures.append((page, MSG_NO_NUMBER))
            elif len(groups) == 1:
                # OA 仅在无二维码、无税务发票特征且有明确非票据证据时记“自动忽略”；拿不准的一律留待核验。
                certain = is_certain_non_invoice(body, source=source, has_qr=bool(qrs)) if body else False
                res.failures.append((page, MSG_NON_INVOICE if certain else MSG_NOT_INVOICE))
            continue
        if not inv.kind and code is not None:
            inv.kind = layout.QR_KINDS.get(code.kind_code, "")
        inv.qr = code
        inv.files = [name]
        if source_id is not None:
            inv.sources = [SourceRef(source_id, page)]
        res.invoices.append(inv)


def _ocr_with_rotation(name: str, img, qrs, source: str, page: int, source_id: str | None,
                       res: FileResult, *, single: bool = False, quick_multi=False) -> None:
    """对扫描页/照片执行 OCR；若正向 0° 未读出发票，自动按 90°/270°/180° 转正重试。"""
    base_segs = _ocr_segs(img)
    base = FileResult()
    _page_invoices(name, base_segs, qrs, float(img.width), source, page, source_id, base, single=single, quick_multi=quick_multi)
    if base.invoices or any(reason in (MSG_MULTI, MSG_NON_INVOICE) for _, reason in base.failures):
        res.invoices.extend(base.invoices)
        res.failures.extend(base.failures)
        return

    # 竖条文本框较多时优先尝试 ±90° 转正，否则优先尝试 180° 倒置。
    tall = sum(1 for s in base_segs if (s.bottom - s.top) > (s.x1 - s.x0) * 1.15)
    angles = (90, 270, 180) if base_segs and tall >= max(2, int(len(base_segs) * 0.35)) else (180, 90, 270)
    for angle in angles:
        rot = img.rotate(angle, expand=True)
        rot_segs = _ocr_segs(rot)
        rot_qrs = qr.decode(rot)
        cand = FileResult()
        _page_invoices(name, rot_segs, rot_qrs, float(rot.width), source, page, source_id, cand, single=single, quick_multi=quick_multi)
        if cand.invoices:
            res.invoices.extend(cand.invoices)
            res.failures.extend(cand.failures)
            return
    res.invoices.extend(base.invoices)
    res.failures.extend(base.failures)


def _render(pdfium_doc, i: int, dpi: int):
    page = pdfium_doc[i]
    try:
        w, h = page.get_size()
        scale = min(dpi / 72, 6000 / max(w, h, 1.0))
        return page.render(scale=scale).to_pil().convert("RGB"), scale
    finally:
        page.close()


def _read_pdf(name: str, data: bytes, budget: int, source_id: str | None, *, continue_ocr=None, single=False,
              quick_multi=False, page_budget=None) -> FileResult:
    import pdfplumber
    import pypdfium2
    from pdfminer.pdfdocument import PDFPasswordIncorrect

    res = FileResult()
    try:
        pdf = pdfplumber.open(io.BytesIO(data))
        n = len(pdf.pages)
    except Exception as exc:  # noqa: BLE001 —— 只给固定原因，不带异常消息
        wrong = isinstance(exc, PDFPasswordIncorrect) or any(isinstance(a, PDFPasswordIncorrect) for a in exc.args)
        return FileResult(failures=[(None, MSG_PDF_PASSWORD if wrong else MSG_PDF_BAD)])
    try:
        if n == 0:
            return FileResult(failures=[(None, MSG_PDF_BAD)])
        if n > MAX_PDF_PAGES:
            return FileResult(failures=[(None, MSG_TOO_MANY_PAGES)])
        if page_budget is not None and n > page_budget:
            return FileResult(failures=[(None, MSG_QUICK_PAGE_BUDGET)], page_count=0)
        res.page_count = n
        doc = pypdfium2.PdfDocument(data)
        summary_sheet_pdf = False
        try:
            for i in range(n):
                if continue_ocr is not None and not continue_ocr():
                    res.failures.append((i + 1, MSG_OCR_DEFERRED))
                    return res
                try:
                    page = pdf.pages[i].dedupe_chars()
                    text = "".join(c["text"] for c in page.chars if not c["text"].isspace())
                except Exception:  # noqa: BLE001
                    res.failures.append((i + 1, MSG_PDF_BAD))
                    continue
                if len(text) >= TEXT_PAGE_MIN_CHARS:
                    if i == 0 and source_id == "oa" and _is_summary_sheet(text):
                        summary_sheet_pdf = True
                    words = page.extract_words(keep_blank_chars=False, x_tolerance=2, y_tolerance=2)
                    segs = [Seg(w["text"], w["x0"], w["top"], w["x1"], w["bottom"]) for w in words]
                    qrs = []
                    for dpi in QR_DPI:
                        img, scale = _render(doc, i, dpi)
                        qrs = qr.decode(img, scale)
                        if qrs:
                            break
                    _page_invoices(name, segs, qrs, float(page.width), "text", i + 1, source_id, res, single=single, quick_multi=quick_multi)
                    continue
                if res.ocr_pages >= budget:
                    res.failures.append((i + 1, MSG_OCR_FULL))
                    continue
                res.ocr_pages += 1
                img, scale = _render(doc, i, OCR_DPI)
                qrs = qr.decode(img, 1.0)
                if not qrs:
                    big, k = _render(doc, i, QR_DPI[1])
                    qrs = qr.decode(big, k / scale)
                _ocr_with_rotation(name, img, qrs, "scan", i + 1, source_id, res, single=single, quick_multi=quick_multi)
        finally:
            doc.close()
    finally:
        pdf.close()
    # 首页明确为通行费汇总单且整份 PDF 未提取到任何发票（也无 OCR 中断/受限）时，续页一并归为非发票辅助材料。
    if (summary_sheet_pdf and not res.invoices and res.failures
            and all(reason not in (MSG_OCR_FULL, MSG_OCR_DEFERRED, MSG_PDF_BAD) for _, reason in res.failures)):
        res.failures = [(p, MSG_NON_INVOICE) for p, _ in res.failures]
    if not res.invoices and not res.failures:
        res.failures.append((None, MSG_NOT_INVOICE))
    return res


def _read_photo(name: str, data: bytes, budget: int, source_id: str | None, *, single=False, quick_multi=False) -> FileResult:
    from PIL import Image

    from app.parsing.image import _open
    from app.parsing.model import ParseError

    if budget <= 0:
        return FileResult(failures=[(1, MSG_OCR_FULL)])
    try:
        img = _open(data)
    except ParseError:
        return FileResult(failures=[(1, MSG_IMAGE_BAD)])
    if max(img.size) > MAX_PHOTO_SIDE:
        k = MAX_PHOTO_SIDE / max(img.size)
        img = img.resize((max(1, math.floor(img.width * k)), max(1, math.floor(img.height * k))), Image.LANCZOS)
    img = straighten(img)
    res = FileResult(ocr_pages=1)
    _ocr_with_rotation(name, img, qr.decode(img), "photo", 1, source_id, res, single=single, quick_multi=quick_multi)
    if not res.invoices and not res.failures:
        res.failures.append((1, MSG_NOT_INVOICE))
    return res
