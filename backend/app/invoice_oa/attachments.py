"""只收已匹配电子发票控件的引用；原件只经内存。同步器负责游标、事务与退避。"""
import hashlib
import logging
import multiprocessing
from collections import Counter

from sqlalchemy import select

from app.db.models import InvoiceOAAttachment
from app.invoice import intake, recognize
from app.invoice_folder import service
from app.invoice_oa.client import OAError


class AttachmentRetry(Exception):
    """可重试的固定类别，不泄露文件名、单号、原文或 URL。"""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _pdf_child(pipe, data):
    # 文字 PDF 仍需用 PDFium 渲染二维码。独立短进程避免与主解析线程争用非线程安全的原生库，
    # 不取 OCR 锁、不加载 OCR 模型，也不把票据写到临时目录。
    logging.disable(logging.CRITICAL)
    try:
        pipe.send(service._parse("pdf", data, 0, oa_direct=True))
    except Exception:
        try:
            pipe.send(None)
        except OSError:
            pass
    finally:
        pipe.close()


def _text_pdf(data):
    ctx = multiprocessing.get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    child = ctx.Process(target=_pdf_child, args=(writer, data))
    try:
        child.start()
        writer.close()
        if not reader.poll(90):
            raise AttachmentRetry("parse_failed")
        result = reader.recv()
        if not isinstance(result, recognize.FileResult):
            raise AttachmentRetry("parse_failed")
        return result
    except (OSError, EOFError):
        raise AttachmentRetry("parse_failed") from None
    finally:
        reader.close()
        writer.close()
        if child.pid is not None:
            child.join(1)
            if child.is_alive():
                child.kill()
                child.join()
        child.close()


def _recognize(db, ext, data, allow_ocr):
    if ext in ("xml", "ofd"):
        return service._parse(ext, data, 0, oa_direct=True)
    if ext == "pdf":
        preview = _text_pdf(data)
        if not any(reason == recognize.MSG_OCR_FULL for _, reason in preview.failures):
            return preview
    if not allow_ocr:
        raise AttachmentRetry("ocr_deferred")
    from app import worker
    with worker.low_priority_ocr_slot(db) as acquired:
        if not acquired:
            raise AttachmentRetry("ocr_deferred")
        result = service._parse(ext, data, service.MAX_OCR_PAGES, oa_direct=True,
                                continue_ocr=lambda: not worker.primary_ocr_pending(db))
    if any(reason == recognize.MSG_OCR_DEFERRED for _, reason in result.failures):
        raise AttachmentRetry("ocr_deferred")
    return result


def process_attachment(db, client, order, matched_ref, *, allow_ocr=True):
    """单次尝试只下载一次；终态附件在重叠窗口/支付复查中不重复下载。"""
    attachment = db.scalar(select(InvoiceOAAttachment).where(
        InvoiceOAAttachment.order_id == order.id, InvoiceOAAttachment.file_id == matched_ref.file_id))
    if attachment is None:
        attachment = InvoiceOAAttachment(order_id=order.id, file_id=matched_ref.file_id, parse_status="pending")
        db.add(attachment)
        db.flush()
    if attachment.parse_status in {"recognized", "ignored", "unrecognized", "partial"}:
        return attachment.parse_status
    ext = intake.EXTS.get(matched_ref.extension.lower().lstrip("."))
    if ext is None or ext == "zip" or (matched_ref.size is not None and matched_ref.size > intake.MAX_FILE_BYTES):
        attachment.parse_status = "unrecognized"
        return attachment.parse_status
    try:
        data = client.download(matched_ref.file_id, ext, expected_size=matched_ref.size)
    except OAError as exc:
        # 凭据/授权拒绝需管理员处理，不伪装成下载故障进入自动退避。
        if exc.code in {"unauthorized", "forbidden", "permission_2248", "binding", "credentials"}:
            raise
        raise AttachmentRetry("download_failed") from None
    result = _recognize(db, ext, data, allow_ocr)
    if any(reason == "PARSE_ERROR" for _, reason in result.failures):
        raise AttachmentRetry("parse_failed")
    # 一页多票即使能够分组也不当作已确认；同文件的其他完整页仍可收录。
    counts = Counter(ref.page for inv in result.invoices for ref in inv.sources if ref.page is not None)
    multiple = {p for p, n in counts.items() if n > 1}
    if multiple:
        result.invoices = [inv for inv in result.invoices if not any(ref.page in multiple for ref in inv.sources)]
        result.failures.extend((p, recognize.MSG_MULTI) for p in sorted(multiple))
    if not result.invoices and result.failures and all(reason == recognize.MSG_NON_INVOICE for _, reason in result.failures):
        attachment.file_sha256 = hashlib.sha256(data).hexdigest()
        attachment.parse_status = "ignored"
    else:
        service.ingest_oa_attachment(db, attachment, ext, data, result=result)
    return attachment.parse_status
