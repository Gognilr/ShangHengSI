"""发票只读核验的临时队列。只在 app / worker 共用的加密内存卷保存批次，绝不进入业务库。"""
from contextlib import contextmanager
from datetime import date, datetime
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import shutil
from time import monotonic, time
from uuid import uuid4

from app.invoice import intake, recognize, store
from app.invoice_folder import archives, ledger, service
from app.invoice_folder.identity import IdentityError, normalize_invoice
from app.invoice_oa.state import folder_coverage
from app.security import crypto
from app.security.errors import AppError, NotFoundError

log = logging.getLogger(__name__)
MIB = 1024 * 1024
ACTIVE_TTL = 30 * 60
FILE_TIMEOUT = 120  # 含等待共享 OCR 槽；本地 OCR 按页协作停止
RESULT_TTL = 30 * 60
MAX_ACTIVE = 4
MAX_ARCHIVE_UPLOAD = 32 * MIB
_ID = re.compile(r"[a-f0-9]{32}\Z")
_TERMINAL = {"completed", "partial", "failed"}


def _configured(name, default, cap):
    try:
        return max(1, min(cap, int(os.environ.get("INVOICE_QUICK_" + name, str(default)))))
    except ValueError:
        return default


def limits():
    return {
        "files": _configured("FILES", 50, 100),
        "upload_bytes": _configured("UPLOAD_MIB", 100, 200) * MIB,
        "members": _configured("MEMBERS", 150, 300),
        "expanded_bytes": _configured("EXPANDED_MIB", 128, 256) * MIB,
        "invoices": _configured("INVOICES", 200, 400),
        "ocr_pages": _configured("OCR_PAGES", 60, 100),
        "pages": _configured("PAGES", 400, 1000),
    }


def _root():
    root = store.root() / "quick-check-v1"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


@contextmanager
def _guard():
    root = _root()
    with (root / "guard").open("ab") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield root


def _aad(d, tag):
    return f"invoice-quick:{d.name}:{tag}".encode()


def _load(d):
    try:
        return json.loads(crypto.decrypt((d / "state.bin").read_bytes(), aad=_aad(d, "state")))
    except (FileNotFoundError, crypto.DecryptionError, ValueError):
        return None


def _write(d, state):
    data = json.dumps(state, ensure_ascii=False, default=_json_value).encode()
    tmp = d / "state.tmp"
    tmp.unlink(missing_ok=True)
    store._write(tmp, crypto.encrypt(data, aad=_aad(d, "state")))
    tmp.replace(d / "state.bin")


def _json_value(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError("Unsupported quick-check field")


def _purge(d):
    shutil.rmtree(d, ignore_errors=True)


def _dates(root):
    return [d for d in root.iterdir() if _ID.fullmatch(d.name) and d.is_dir()]


def _drop_inputs(d):
    for p in d.glob("input-*.bin"):
        p.unlink(missing_ok=True)


def _finish(d, state, *, interrupted=False):
    _drop_inputs(d)
    if interrupted:
        for i in range(state["processed_files"], state["file_count"]):
            _item(state, i, None, None, "interrupted")
        state["processed_files"] = state["file_count"]
    items = state["items"]
    identified = any(i["kind"] == "invoice" for i in items)
    pending = any(i["reimbursement"] == "unknown" for i in items)
    state["state"] = ("partial" if pending else "completed") if identified else "failed"
    state["expires_at"] = time() + RESULT_TTL
    _write(d, state)


def _sweep_locked(root):
    now = time()
    active = []
    for d in _dates(root):
        state = _load(d)
        if state is None or now >= state["expires_at"]:
            _purge(d)
        elif state["state"] not in _TERMINAL:
            active.append((d, state))
    return active


def start(owner, session, files):
    cap = limits()
    if not 1 <= len(files) <= cap["files"] or sum(len(data) for _, data in files) > cap["upload_bytes"]:
        raise AppError(413, "QUICK_BATCH_LIMIT", "本批上传文件数量或总容量超过限制")
    try:
        with _guard() as root:
            active = _sweep_locked(root)
            if any(s["owner"] == str(owner) for _, s in active):
                raise AppError(429, "QUICK_BATCH_ACTIVE", "已有一批正在核验，请等待或清空")
            if len(active) >= MAX_ACTIVE or shutil.disk_usage(root).free < (
                sum(len(data) for _, data in files) + store.RESERVE_BYTES
            ):
                raise AppError(429, "QUICK_BATCH_BUSY", "核验队列已满，请稍后重试")
            bid = uuid4().hex
            d = root / bid
            d.mkdir(mode=0o700)
            now = time()
            try:
                for i, (_, data) in enumerate(files):
                    tag = f"input-{i}"
                    store._write(d / (tag + ".bin"), crypto.encrypt(data, aad=_aad(d, tag)))
                _write(d, {
                    "id": bid, "state": "queued", "owner": str(owner), "session": str(session),
                    "file_count": len(files), "processed_files": 0, "items": [],
                    "names": [_file_name(n) for n, _ in files], "created_at": now,
                    "expires_at": now + ACTIVE_TTL, "limits": cap,
                })
            except BaseException:
                _purge(d)
                raise
    except OSError:
        raise AppError(503, "QUICK_BATCH_UNAVAILABLE", "核验暂不可用，请稍后重试") from None
    return {"id": bid, "file_count": len(files)}


def _file_name(name):
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(c for c in base if c.isprintable()).strip()[:255] or "未命名文件"


def _owned(root, owner, session, bid):
    if not _ID.fullmatch(bid):
        raise NotFoundError("QUICK_BATCH_NOT_FOUND", "核验批次不存在或已过期")
    d = root / bid
    state = _load(d)
    if (state is None or time() >= state["expires_at"] or state["owner"] != str(owner)
            or state["session"] != str(session)):
        raise NotFoundError("QUICK_BATCH_NOT_FOUND", "核验批次不存在或已过期")
    return d, state


def view(owner, session, bid, *, audit=False):
    # 读取时按当前权限投影；旧批次不会因权限回收而泄漏完整 OA 编号。
    with _guard() as root:
        _, state = _owned(root, owner, session, bid)
    items = [{**i, "orders": ledger.quick_order_view(i["orders"], audit)} for i in state["items"]]
    out = {k: state[k] for k in ("id", "state", "file_count", "processed_files")}
    out["items"] = items
    out["checked_count"] = sum(i["reimbursement"] != "unknown" for i in items)
    out["pending_count"] = len(items) - out["checked_count"]
    return out


def cancel(owner, session, bid):
    with _guard() as root:
        d, _ = _owned(root, owner, session, bid)
        _purge(d)


def _item(state, index, member, page, reason=None, *, result=None):
    state["items"].append({
        "id": str(len(state["items"]) + 1), "kind": "issue" if result is None else "invoice",
        "file_index": index, "file_name": state["names"][index], "member_name": member, "page": page,
        "reimbursement": "unknown", "reason": reason, "number_hint": None, "orders": [],
        "issued_on": None, "seller_name": None, "total": None, "covered_from": None, "covered_to": None,
        **(result or {}),
    })


def _reason(message):
    if message == recognize.MSG_OCR_DEFERRED:
        return "timeout"
    if message == recognize.MSG_MULTI:
        return "multiple"
    if message in (recognize.MSG_OCR_FULL, recognize.MSG_TOO_MANY_PAGES, recognize.MSG_QUICK_PAGE_BUDGET):
        return "limit"
    return "parse"


def _alive(d, state, stop):
    return not stop.is_set() and time() < state["expires_at"] and d.is_dir()


def _publish(d, state):
    with _guard():
        if d.is_dir():
            _write(d, state)


def _leaf(d, state, index, member, ext, body, remaining, scope, db, stop):
    if not ext or ext in archives.ARCHIVE_EXTS:
        _item(state, index, member, None, "unsupported_format")
        return
    if (len(body) > intake.MAX_FILE_BYTES or remaining["pages"] <= 0 or remaining["invoices"] <= 0):
        _item(state, index, member, None, "limit")
        return
    deadline = monotonic() + FILE_TIMEOUT
    parsed = service._parse(
        ext, body, remaining["ocr_pages"], single=ext in ("xml", "ofd"), source_id="quick",
        quick_multi=ext in ("pdf", "png", "jpg"), page_budget=remaining["pages"],
        continue_ocr=lambda: monotonic() < deadline and _alive(d, state, stop),
    )
    remaining["ocr_pages"] -= parsed.ocr_pages
    remaining["pages"] -= parsed.page_count
    # 已到页边界的结果保留，超时后的未核验页单列。第三方单次调用自身只能协作停止。
    if not _alive(d, state, stop):
        return
    for page, error in parsed.failures:
        _item(state, index, member, page, _reason(error))
    seen = set()
    for inv in parsed.invoices:
        page = inv.sources[0].page if inv.sources else None
        if remaining["invoices"] <= 0:
            _item(state, index, member, page, "limit")
            break
        try:
            norm = normalize_invoice(inv)
        except IdentityError:
            _item(state, index, member, page, "identity_unverified")
            continue
        if (page, norm.canonical) in seen:
            continue
        seen.add((page, norm.canonical))
        remaining["invoices"] -= 1
        result = ledger.quick_ticket(db, norm, inv, scope)
        _item(state, index, member, page, result=result)


def _file(d, state, index, remaining, scope, db, stop):
    tag = f"input-{index}"
    path = d / (tag + ".bin")
    body = crypto.decrypt(path.read_bytes(), aad=_aad(d, tag))
    ext = intake.EXTS.get(Path(state["names"][index]).suffix.lower().lstrip("."))
    if ext in archives.ARCHIVE_EXTS:
        if len(body) > MAX_ARCHIVE_UPLOAD or not remaining["members"] or not remaining["expanded_bytes"]:
            _item(state, index, None, None, "limit")
            return
        cap = [min(remaining["expanded_bytes"], archives.MAX_BYTES),
               min(remaining["members"], archives.MAX_MEMBERS)]
        previous = cap.copy()
        try:
            members = archives.quick_members(body, ext, cap)
        except AppError:
            _item(state, index, None, None, "archive_invalid")
            return
        finally:
            remaining["expanded_bytes"] -= previous[0] - cap[0]
            remaining["members"] -= previous[1] - cap[1]
        for member, member_ext, unpacked in members:
            if not _alive(d, state, stop):
                return
            _leaf(d, state, index, member, intake.EXTS.get(member_ext), unpacked, remaining, scope, db, stop)
            _publish(d, state)
    else:
        _leaf(d, state, index, None, ext, body, remaining, scope, db, stop)


def _process(d, state, session_factory, stop):
    remaining = state["limits"].copy()
    interrupted = False
    for index in range(state["file_count"]):
        if not _alive(d, state, stop):
            interrupted = True
            break
        try:
            with session_factory() as db:
                # 不跨 OCR 文件持有事务；仅查询已同步证明。
                scope = folder_coverage(db)
                db.rollback()
                _file(d, state, index, remaining, scope, db, stop)
        except Exception:
            # 不记录异常正文、文件名、编号或 OA 信息。
            if _alive(d, state, stop):
                log.warning("Invoice quick-check item failed")
                _item(state, index, None, None, "internal")
        finally:
            (d / f"input-{index}.bin").unlink(missing_ok=True)
        if not _alive(d, state, stop):
            interrupted = True
            break
        state["processed_files"] = index + 1
        _publish(d, state)
    with _guard():
        if d.is_dir():
            if time() >= state["expires_at"]:
                _purge(d)
            else:
                _finish(d, state, interrupted=interrupted)


def _after_restart():
    with _guard() as root:
        for d, state in _sweep_locked(root):
            if state["state"] == "running":
                # 只收尾无活跃进程租约的中断批次。仍连接的 worker 不受影响。
                with (d / "lease").open("ab") as lease:
                    try:
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    _finish(d, state, interrupted=True)


def run_worker(session_factory, stop):
    started = False
    while not stop.is_set():
        lease = None
        try:
            if not started:
                _after_restart()
                started = True
            with _guard() as root:
                pending = sorted(
                    ((d, s) for d, s in _sweep_locked(root) if s["state"] == "queued"),
                    key=lambda pair: pair[1]["created_at"],
                )
                if pending:
                    d, state = pending[0]
                    lease = (d / "lease").open("ab")
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    state["state"] = "running"
                    _write(d, state)
            if pending:
                _process(d, state, session_factory, stop)
                continue
        except Exception:
            # 再次扫描中断状态，不无限卡在损坏运行项。
            started = False
            log.warning("Invoice quick-check worker interrupted")
        finally:
            if lease is not None:
                lease.close()
        stop.wait(1 if started else 5)
