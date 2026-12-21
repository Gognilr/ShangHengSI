"""只收已匹配电子发票控件的引用；原件只经内存（含 ZIP / RAR 内存展开）。同步器负责游标、事务与退避。"""
import hashlib
import logging
import multiprocessing
from collections import Counter

from sqlalchemy import select

from app.db.models import InvoiceOAAttachment
from app.invoice import intake, recognize
from app.invoice_folder import archives, service
from app.invoice_folder.schemas import MAX_BYTES
from app.invoice_oa.client import OAError
from app.security import crypto
from app.security.errors import AppError

_TERMINAL = {"recognized", "ignored", "manual_ignored", "unrecognized", "partial"}
# 常见办公/表格/纯文本汇总类附件绝不可能是合规电子发票，自动忽略不阻塞同步覆盖。
_AUTO_IGNORE_EXTS = archives.IGNORED_OFFICE_EXTS


def image_extension(extension, data=None):
    """仅纠正已许可图片类型。后续仍执行文件头、大小和解码检查。"""
    ext = (extension or "").lower().lstrip(".")
    if ext in ("jfif", "jpeg"):
        ext = "jpg"
    if data is not None and ext in ("jpg", "png"):
        for kind in ("jpg", "png"):
            if intake._sniff(kind, data):
                return kind
    return ext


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


def _recognize(db, ext, data, allow_ocr, ocr_budget=service.MAX_OCR_PAGES):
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
        result = service._parse(ext, data, ocr_budget, oa_direct=True,
                                continue_ocr=lambda: not worker.primary_ocr_pending(db))
    if any(reason == recognize.MSG_OCR_DEFERRED for _, reason in result.failures):
        raise AttachmentRetry("ocr_deferred")
    return result


def _strip_multi_invoice_pages(result: recognize.FileResult) -> recognize.FileResult:
    # 一页多票即使能够分组也不当作已确认；同文件的其他完整页仍可收录。
    counts = Counter(ref.page for inv in result.invoices for ref in inv.sources if ref.page is not None)
    multiple = {p for p, n in counts.items() if n > 1}
    if multiple:
        result.invoices = [inv for inv in result.invoices if not any(ref.page in multiple for ref in inv.sources)]
        result.failures.extend((p, recognize.MSG_MULTI) for p in sorted(multiple))
    return result


def _recognize_archive(db, archive_ext: str, data: bytes, allow_ocr: bool) -> tuple[recognize.FileResult | None, str | None]:
    """安全在内存展开 OA 压缩包（ZIP / RAR）并逐项识别，合并去重；无法解压时返回明确失败原因。"""
    try:
        members = archives.expand_oa_archive(data, archive_ext)
    except AppError:
        return None, "ARCHIVE_INVALID"
    if not members:
        return recognize.FileResult(failures=[(None, recognize.MSG_NON_INVOICE)]), None
    combined_invoices = []
    combined_failures = []
    budget = service.MAX_OCR_PAGES
    saw_non_invoice = False
    for idx, (_member_name, member_ext, body) in enumerate(members, start=1):
        raw_ext = image_extension(member_ext, body)
        if raw_ext in _AUTO_IGNORE_EXTS:
            saw_non_invoice = True
            continue
        sub_ext = intake.EXTS.get(raw_ext)
        if not sub_ext or sub_ext in archives.ARCHIVE_EXTS:
            combined_failures.append((idx, "UNSUPPORTED_FORMAT"))
            continue
        res = _recognize(db, sub_ext, body, allow_ocr, ocr_budget=budget)
        budget = max(0, budget - res.ocr_pages)
        if any(reason == "PARSE_ERROR" for _, reason in res.failures):
            raise AttachmentRetry("parse_failed")
        res = _strip_multi_invoice_pages(res)
        if not res.invoices and res.failures and all(reason == recognize.MSG_NON_INVOICE for _, reason in res.failures):
            saw_non_invoice = True
            continue
        kept_failures = [(idx, reason) for _, reason in res.failures if reason != recognize.MSG_NON_INVOICE]
        if res.invoices:
            combined_invoices.extend(res.invoices)
        elif not kept_failures and res.failures:
            saw_non_invoice = True
        combined_failures.extend(kept_failures)
    if not combined_invoices and not combined_failures and saw_non_invoice:
        return recognize.FileResult(failures=[(None, recognize.MSG_NON_INVOICE)]), None
    return recognize.FileResult(invoices=combined_invoices, failures=combined_failures), None


def process_attachment(db, client, order, matched_ref, *, allow_ocr=True):
    """单次尝试只下载一次；终态附件在重叠窗口/支付复查中不重复下载。"""
    attachment = db.scalar(select(InvoiceOAAttachment).where(
        InvoiceOAAttachment.order_id == order.id, InvoiceOAAttachment.file_id == matched_ref.file_id))
    if attachment is None:
        attachment = InvoiceOAAttachment(order_id=order.id, file_id=matched_ref.file_id, parse_status="pending")
        db.add(attachment)
        db.flush()
    if matched_ref.filename and attachment.file_name_enc is None:
        attachment.file_name_enc = crypto.encrypt_text(matched_ref.filename)
    if attachment.parse_status in _TERMINAL:
        return attachment.parse_status
    raw_ext = image_extension(matched_ref.extension)
    if raw_ext in _AUTO_IGNORE_EXTS:
        attachment.parse_status = "ignored"
        return attachment.parse_status
    ext = intake.EXTS.get(raw_ext) if raw_ext else None
    is_archive = ext in archives.ARCHIVE_EXTS
    max_bytes = MAX_BYTES if is_archive else intake.MAX_FILE_BYTES
    if ext is None:
        service.record_oa_attachment_failure(db, attachment, "UNSUPPORTED_FORMAT")
        return attachment.parse_status
    if matched_ref.size is not None and matched_ref.size > max_bytes:
        service.record_oa_attachment_failure(db, attachment, "FILE_TOO_LARGE")
        return attachment.parse_status
    try:
        data = client.download(matched_ref.file_id, ext, expected_size=matched_ref.size)
    except OAError as exc:
        # 凭据/授权拒绝需管理员处理，不伪装成下载故障进入自动退避。
        if exc.code in {"unauthorized", "forbidden", "permission_2248", "binding", "credentials"}:
            raise
        if exc.code == "format":
            service.record_oa_attachment_failure(db, attachment, "ARCHIVE_INVALID" if is_archive else "UNSUPPORTED_FORMAT")
            return attachment.parse_status
        raise AttachmentRetry("download_failed") from None
    digest = hashlib.sha256(data).hexdigest()
    if attachment.file_sha256 and attachment.file_sha256 != digest:
        raise AttachmentRetry("attachment_changed")
    if is_archive:
        result, arc_err = _recognize_archive(db, ext, data, allow_ocr)
        if arc_err is not None or result is None:
            service.record_oa_attachment_failure(db, attachment, arc_err or "ARCHIVE_INVALID", digest=digest)
            return attachment.parse_status
    else:
        result = _recognize(db, ext, data, allow_ocr)
        if any(reason == "PARSE_ERROR" for _, reason in result.failures):
            raise AttachmentRetry("parse_failed")
        result = _strip_multi_invoice_pages(result)
        if result.invoices and result.failures:
            # 多页 PDF 同时包含有效发票与已确认的非发票附页（如销货清单）时，过滤附页不降级为 partial。
            result.failures = [(p, reason) for p, reason in result.failures if reason != recognize.MSG_NON_INVOICE]
    if not result.invoices and result.failures and all(reason == recognize.MSG_NON_INVOICE for _, reason in result.failures):
        attachment.file_sha256 = digest
        attachment.parse_status = "ignored"
    else:
        service.ingest_oa_attachment(db, attachment, ext, data, result=result)
    return attachment.parse_status
