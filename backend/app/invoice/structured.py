"""XML 与 OFD 的结构化数据（设计第三节取值顺序第 1 条）。

XML：数电票的 EInvoice 文件，按元素名直接读字段。OFD：只读其中的结构化数据（内嵌的发票 XML，或
Tags 中 CustomTag 指向的文字对象），读不出的提示“请改传 PDF”。解析一律用 lxml 的安全设置。
"""
import io
import posixpath
import re
import zipfile

from lxml import etree

from app.invoice import layout, qr
from app.invoice.layout import KINDS, QR_KINDS, Seg
from app.invoice.model import Invoice, Qr, norm_date, parse_money
from app.parsing.model import LOW_OCR_CONF

MSG_NOT_INVOICE_XML = "不是发票 XML"
MSG_OFD = "OFD 中读不出结构化数据，请改传 PDF"
MAX_XML_BYTES = 20 * 1024 * 1024
_MM_TO_PT = 72.0 / 25.4
_MAX_OFD_QR_IMAGE_BYTES = 512 * 1024


def _parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False,
                           remove_comments=True, remove_pis=True)


def parse_xml(data: bytes):
    try:
        return etree.fromstring(data, _parser())
    except (etree.XMLSyntaxError, ValueError):
        return None


def _local(el) -> str:
    tag = el.tag if isinstance(el.tag, str) else ""
    return tag.rsplit("}", 1)[-1]


# 字段 → 可能的元素名（数电票 XML 与 OFD CustomTag 的常见写法）
FIELDS = {
    "number": ("InvoiceNumber", "InvoiceNo", "EIid"),
    "code": ("InvoiceCode",),
    "date": ("IssueTime", "IssueDate", "RequestTime"),
    "buyer_name": ("BuyerName",),
    "buyer_tax": ("BuyerIdNum", "BuyerTaxID", "BuyerTaxNo", "BuyerTaxpayerID"),
    "seller_name": ("SellerName",),
    "seller_tax": ("SellerIdNum", "SellerTaxID", "SellerTaxNo", "SellerTaxpayerID"),
    "amount": ("TotalAmWithoutTax", "TaxExclusiveTotalAmount"),
    "tax": ("TotalTaxAm", "TaxTotalAmount"),
    "total": ("TotalTax-includedAmount", "TaxInclusiveTotalAmount"),
    "total_cn": ("TotalTax-includedAmountInChinese", "TaxInclusiveTotalAmountInChinese"),
    "remark": ("Remark", "Note"),
}


def _fill(inv: Invoice, values: dict[str, list[str]]) -> Invoice:
    """values：元素名 → 文字（按出现顺序）。"""
    def first(names):
        for n in names:
            for v in values.get(n, []):
                if v.strip():
                    return v.strip()
        return ""

    for key, names in FIELDS.items():
        v = first(names)
        if not v:
            continue
        if key in ("amount", "tax", "total"):
            setattr(inv, key, parse_money(v))
        elif key == "date":
            m = re.search(r"(\d{4})\D?(\d{1,2})\D?(\d{1,2})", v)
            inv.date = (norm_date(*m.groups()) or "") if m else ""
        elif key in ("buyer_tax", "seller_tax"):
            setattr(inv, key, re.sub(r"\s", "", v).upper())
        elif key in ("number", "code"):
            setattr(inv, key, re.sub(r"\s", "", v))
        else:
            setattr(inv, key, v)
    inv.items = [v.strip() for v in values.get("ItemName", []) if v.strip()]
    rates = []
    for v in values.get("TaxRate", []):
        v = v.strip()
        try:
            f = float(v.rstrip("%"))
            rates.append(v if v.endswith("%") else f"{f * 100:g}%" if f < 1 else f"{f:g}%")
        except ValueError:
            if v:
                rates.append(v)
    inv.rates = list(dict.fromkeys(rates))
    return inv


def _kind(text: str, root_is_einvoice: bool) -> str:
    text = re.sub(r"\s", "", text).replace("（", "(").replace("）", ")")
    for pattern, kind in KINDS:
        if pattern.search(text):
            if root_is_einvoice and kind in ("增值税专用发票", "增值税普通发票"):
                return "数电票（增值税专用发票）" if "专用" in kind else "数电票（普通发票）"
            return kind
    if root_is_einvoice:
        if "专用" in text:
            return "数电票（增值税专用发票）"
        if "普通" in text:
            return "数电票（普通发票）"
    return ""


def invoice_from_xml_root(root, source: str) -> Invoice | None:
    values: dict[str, list[str]] = {}
    labels = []
    for el in root.iter():
        name = _local(el)
        if not name:
            continue
        text = el.text or ""
        if len(el) == 0:
            values.setdefault(name, []).append(text)
        if name in ("LabelName", "InvoiceType", "EInvoiceType", "TypeName"):
            labels.append("".join(el.itertext()))
    inv = _fill(Invoice(source=source), values)
    is_einvoice = _local(root) == "EInvoice"
    inv.kind = _kind(" ".join(labels), is_einvoice)
    if not inv.kind and values.get("InvoiceType"):
        inv.kind = QR_KINDS.get(values["InvoiceType"][0].strip(), "")
    if not inv.number or (inv.total is None and inv.amount is None):
        return None
    return inv


def _ambiguous(values):
    # 同一张数电票常有 EIid 与 InvoiceNumber 两个同值字段。重复票号节点或不同值不取首张。
    for names in (FIELDS["number"], FIELDS["code"]):
        if any(len(values.get(name, [])) > 1 for name in names):
            return True
        if len({"".join(v.split()) for name in names for v in values.get(name, []) if v.strip()}) > 1:
            return True
    dates = {re.sub(r"\D", "", v)[:8] for name in ("IssueTime", "IssueDate")
             for v in values.get(name, []) if v.strip()}
    return len(dates) > 1


def _multiple_roots(roots):
    fields = {}
    count = 0
    for root in roots:
        for el in root.iter():
            name = _local(el)
            if name == "EInvoice":
                count += 1
            if name in FIELDS["number"] + FIELDS["code"] + FIELDS["date"] and not len(el):
                fields.setdefault(name, []).append(el.text or "")
    return count > 1 or _ambiguous(fields)


def read_xml(data: bytes, *, single=False) -> Invoice | str:
    root = parse_xml(data)
    if root is None or (single and _multiple_roots([root])):
        return MSG_NOT_INVOICE_XML
    return invoice_from_xml_root(root, "xml") or MSG_NOT_INVOICE_XML


def read_ofd(data: bytes, *, single=False) -> Invoice | str:
    """OFD 是 zip：先找内嵌的发票 XML，再按 CustomTag 取文字对象。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        infos = [i for i in zf.infolist() if not i.is_dir() and i.filename.lower().endswith(".xml")
                 and i.file_size <= MAX_XML_BYTES]
        if single and (not any(i.filename.lower() == "ofd.xml" for i in infos)
                       or any(i.file_size > MAX_XML_BYTES for i in zf.infolist())):
            return MSG_OFD
        docs = {}
        for info in infos[:500]:
            root = parse_xml(zf.read(info))
            if single and (root is None or info.filename in docs):
                return MSG_OFD
            if root is not None:
                docs[info.filename] = root
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError):
        return MSG_OFD
    if single and _multiple_roots(docs.values()):
        return MSG_OFD
    embedded = None
    for name, root in docs.items():
        if _local(root) == "EInvoice":
            inv = invoice_from_xml_root(root, "ofd")
            if not single and inv is not None:
                return inv
            if single:
                if inv is None:
                    return MSG_OFD
                embedded = inv
    # 文字对象：ID → 文字（页面与模板中的 TextObject 的 TextCode）
    texts: dict[str, str] = {}
    for root in docs.values():
        for el in root.iter():
            if _local(el) == "TextObject" and el.get("ID"):
                texts[el.get("ID")] = "".join(t.text or "" for t in el.iter() if _local(t) == "TextCode")
    values: dict[str, list[str]] = {}
    for name, root in docs.items():
        if "tag" not in posixpath.basename(name).lower():
            continue
        for el in root.iter():
            refs = [c for c in el if _local(c) == "ObjectRef"]
            if not refs:
                continue
            value = "".join(texts.get((c.text or "").strip(), "") for c in refs)
            values.setdefault(_local(el), []).append(value)
    if single and _ambiguous(values):
        return MSG_OFD
    if embedded is not None:
        # 有些 OFD 同时附 EInvoice 和标签。不能先取第一份有效 XML，漏掉另一张票。
        tagged = _fill(Invoice(source="ofd"), values)
        if any(getattr(tagged, k) and getattr(tagged, k) != getattr(embedded, k)
               for k in ("number", "code", "date")):
            return MSG_OFD
        return embedded
    if values:
        inv = _fill(Invoice(source="ofd"), values)
        title = " ".join(texts.values())
        inv.kind = _kind(title, False)
        if inv.number and (inv.total is not None or inv.amount is not None):
            return inv
    # 无内嵌 EInvoice XML 且无 CustomTag 的纯版面 OFD：按 GB/T 33190 还原页面文字坐标与内嵌二维码。
    fallback = _read_ofd_layout(zf, docs, single=single)
    return fallback if fallback is not None else MSG_OFD


def _parse_ofd_delta(attr: str | None) -> float:
    if not attr:
        return 0.0
    parts = attr.split()
    total = 0.0
    i = 0
    while i < len(parts):
        if parts[i] == "g" and i + 2 < len(parts):
            try:
                total += int(parts[i + 1]) * float(parts[i + 2])
            except ValueError:
                pass
            i += 3
        else:
            try:
                total += float(parts[i])
            except ValueError:
                pass
            i += 1
    return total


def _ofd_page_segs(root) -> list[Seg]:
    segs: list[Seg] = []
    for el in root.iter():
        if _local(el) != "TextObject":
            continue
        b = (el.get("Boundary") or "").split()
        if len(b) != 4:
            continue
        try:
            bx, by, bw, bh = map(float, b)
        except ValueError:
            continue
        ctm = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        if el.get("CTM"):
            try:
                vals = list(map(float, el.get("CTM").split()))
                if len(vals) == 6:
                    ctm = vals
            except ValueError:
                pass
        try:
            size = float(el.get("Size") or 3.5)
        except ValueError:
            size = 3.5
        scale_y = max(abs(ctm[3]), abs(ctm[0]), 0.1)
        h_mm = max(size * scale_y, 1.5)
        tcs = [t for t in el.iter() if _local(t) == "TextCode"]
        if not tcs:
            continue
        # 部分开票软件把 TextObject 的 Boundary 设为整页（如 0 0 210 297），实际坐标写在 TextCode 的 X/Y 上。
        if bw < 180.0 or bh < 120.0:
            txt = "".join(t.text or "" for t in tcs).strip()
            if txt:
                segs.append(Seg(txt, bx * _MM_TO_PT, by * _MM_TO_PT, (bx + bw) * _MM_TO_PT, (by + bh) * _MM_TO_PT))
            continue
        for tc in tcs:
            txt = (tc.text or "").strip()
            if not txt:
                continue
            try:
                tx = float(tc.get("X") or 0.0)
                ty = float(tc.get("Y") or 0.0)
            except ValueError:
                tx, ty = 0.0, 0.0
            px = bx + ctm[0] * tx + ctm[2] * ty + ctm[4]
            py = by + ctm[1] * tx + ctm[3] * ty + ctm[5]
            dx = _parse_ofd_delta(tc.get("DeltaX")) * max(abs(ctm[0]), 0.1)
            w_mm = dx + h_mm if dx > 0 else max(len(txt) * h_mm * 0.6, h_mm)
            y0 = max(0.0, py - h_mm * 0.85)
            y1 = py + h_mm * 0.15
            segs.append(Seg(txt, px * _MM_TO_PT, y0 * _MM_TO_PT, (px + w_mm) * _MM_TO_PT, y1 * _MM_TO_PT))
    return segs


def _decode_ofd_qr(zf: zipfile.ZipFile) -> Qr | None:
    try:
        import cv2
        import numpy as np
        from PIL import Image
    except ImportError:
        return None
    det = cv2.QRCodeDetector()
    candidates = [
        i for i in zf.infolist()
        if not i.is_dir() and i.file_size <= _MAX_OFD_QR_IMAGE_BYTES
        and i.filename.lower().endswith((".png", ".jpg", ".jpeg"))
        and ("qr" in i.filename.lower() or "code" in i.filename.lower())
    ]
    for info in candidates[:4]:
        try:
            arr = np.asarray(Image.open(io.BytesIO(zf.read(info))).convert("L"))
        except Exception:
            continue
        for border in (0, 24):
            src = cv2.copyMakeBorder(arr, border, border, border, border, cv2.BORDER_CONSTANT, value=255) if border else arr
            try:
                val, _, _ = det.detectAndDecode(src)
            except cv2.error:
                val = ""
            if val:
                parsed = qr.parse(val)
                if parsed is not None:
                    return parsed
    return None


def _read_ofd_layout(zf: zipfile.ZipFile, docs: dict, *, single: bool) -> Invoice | None:
    pages = [root for root in docs.values() if _local(root) == "Page"]
    if not pages or (single and len(pages) > 1):
        return None
    segs: list[Seg] = []
    for root in pages:
        segs.extend(_ofd_page_segs(root))
    if not segs:
        return None
    rows = layout.build_rows(segs)
    inv = layout.read_invoice(rows, source="ofd", low_conf=LOW_OCR_CONF)
    if not inv.number or (inv.total is None and inv.amount is None):
        return None
    code = _decode_ofd_qr(zf)
    if code is not None:
        if single and code.number and code.number != inv.number:
            return None
        if not inv.kind:
            inv.kind = QR_KINDS.get(code.kind_code, "")
        inv.qr = code
    return inv
