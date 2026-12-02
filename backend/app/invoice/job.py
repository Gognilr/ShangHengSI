"""invoice 任务：逐个文件识别，合并核对后加密写回内存盘（设计第三、五节）。

在解析组里取任务；每个文件持 worker.ocr_slot()（pdfium 与 OCR 引擎不是线程安全的，且同一时间最多 1 个 OCR）。
批次中途被清除（目录不在）时立即停止，不写结果。日志只记批次 id、文件数、张数、耗时与失败类别。
"""
import logging
import time
from dataclasses import asdict, replace

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.db.models import Job
from app.invoice import checks, recognize, service, store
from app.invoice.intake import MAX_OCR_PAGES
from app.invoice.model import Invoice, SourceRef, Unrecognized
from app.worker import job_handler, ocr_slot, register_periodic

log = logging.getLogger(__name__)
MSG_INTERNAL = "识别时出错，请改传 PDF 或重新拍摄"


def _progress(db: Session, bid: str, done: int, total: int) -> None:
    db.execute(update(Job).where(Job.type == "invoice", Job.payload["batch_id"].astext == bid)
               .values(progress={"done": done, "total": total}))
    db.commit()


def _finalize(records: list[Invoice], files: list[dict]) -> list[Invoice]:
    # 核对模块用 files 判断明细是否来自同一文件。合并时传入标识，写结果时还原显示文件名。
    names = {f["source_id"]: f["name"] for f in files if "source_id" in f}
    merged_inputs = []
    sources: dict[str, dict[SourceRef, None]] = {}
    for record in records:
        if record.sources:
            source = record.sources[0]
            sources.setdefault(record.number, {}).setdefault(source, None)
            record = replace(record, files=[source.source_id])
        merged_inputs.append(record)
    rows = checks.finalize(merged_inputs)
    for row in rows:
        row.files = list(dict.fromkeys(names.get(key, key) for key in row.files))
        row.sources = list(sources.get(row.number, {}))
    return rows


@job_handler("invoice")
def handle(db: Session, payload: dict) -> None:
    bid = str(payload["batch_id"])
    manifest = store.load_manifest(bid)
    if manifest is None:  # 已清除
        return
    started = time.monotonic()
    files = manifest["files"]
    records, failed = [], [Unrecognized.from_json(s) for s in manifest["skipped"]]
    budget = MAX_OCR_PAGES
    errors = 0
    for i, meta in enumerate(files):
        data = store.load_file(bid, i)
        if data is None:
            return
        source_id = meta.get("source_id")
        try:
            with ocr_slot():
                res = recognize.recognize(meta["name"], meta["ext"], data, ocr_budget=budget, source_id=source_id)
        except Exception as exc:  # noqa: BLE001 —— 单个文件失败不拖垮整批，只记类别
            errors += 1
            log.warning("发票批次 %s 第 %s 个文件识别失败: %s", bid, i + 1, type(exc).__name__)
            failed.append(Unrecognized(meta["name"], MSG_INTERNAL, SourceRef(source_id) if source_id else None))
            res = None
        if res is not None:
            budget -= res.ocr_pages
            records += res.invoices
            for page, reason in res.failures:
                name = f"{meta['name']} 第 {page} 页" if page is not None and res.page_count > 1 else meta["name"]
                failed.append(Unrecognized(name, reason, SourceRef(source_id, page) if source_id else None))
        _progress(db, bid, i + 1, len(files))
    rows = _finalize(records, files)
    result = {"invoices": [r.to_json() for r in rows], "unrecognized": [asdict(u) for u in failed]}
    if store.save_result(bid, result):
        store.drop_originals(bid)
    log.info("发票批次 %s 识别完成：文件 %s 个，发票 %s 张，未识别 %s 项，出错 %s 个，耗时 %.1fs",
             bid, len(files), len(rows), len(failed), errors, time.monotonic() - started)


register_periodic("invoice_sweep", service.sweep, 60)
