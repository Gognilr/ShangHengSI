"""初审结果页（V34-B-06；V35-E-01）：“不是问题”、单元格详情、签章页速览、原件页面图、返回修改材料。"""
import io
import json
import re
import uuid

from sqlalchemy import delete, func, select

from app.bid import review_marks
from app.bid.service import _ocr, file as project_file, ocr_result, require_originals
from app.db.models import BidBidder, BidCell, BidImage, BidItem, BidProject, BidRequirement, DocNode, LlmCall, TaskFile
from app.security import crypto
from app.security.errors import AppError, NotFoundError
from app.tasks import storage

# ---------------------------------------------------------------- 签章页速览

# 要求盖章签字的格式页标题（按出现先后取第一个命中的作页标题）
_SIGN_TITLES = ("授权委托书", "法定代表人身份证明", "法定代表人授权书", "投标函附录", "投标函", "开标一览表", "报价一览表",
                "投标报价表", "报价表", "报价单", "报价函", "承诺函", "承诺书", "声明函", "声明书", "偏离表", "联合体协议")
_SIGN_MARK = re.compile(r"盖章|签字|签章|公章|印章|签名")
MAX_SIGNING = 40  # 每家最多列出的格式页


def signing_pages(bidders, nodes):
    """从投标文件节点找出要求盖章签字的格式页：短行（标题、≤30 字）含格式页名称，且本页有“盖章 / 签字”等字样；
    标题在页首前 3 行时不要求这些字样（扫描页的识别文字里常没有“盖章”，V34-B-08c）。
    返回 [{bidder_id, file_id, page, loc, title}]；Word 无页码时以标题所在节点为一项。"""
    out = []
    for b in bidders:
        pages, order = {}, []
        for file_id, loc, page, text, kind, *_ in nodes.get(b.id, []):
            key = (str(file_id), page if page is not None else loc)
            entry = pages.get(key)
            if entry is None:
                entry = pages[key] = {"title": None, "mark": False, "loc": loc, "page": page, "file_id": str(file_id), "n": 0}
                order.append(key)
            entry["n"] += 1
            short = re.sub(r"\s+", "", text)
            toc = re.search(r"[.…·．]{3,}|\d+$", short)  # 目录行（引导点、行末页码）不算格式页标题
            if entry["title"] is None and kind != "sheet_cell" and not toc and (kind == "heading" or len(short) <= 30):
                entry["title"] = next((t for t in _SIGN_TITLES if t in short.replace("报价单位", "")), None)
                if entry["title"]:
                    entry["loc"] = loc
                    head = page is not None and entry["n"] <= 3 and not re.match(r"(?:附|见|详见|如)", short)
                    entry["mark"] = entry["mark"] or head
            if _SIGN_MARK.search(text):
                entry["mark"] = True
        found, seen = [], set()
        for key in order:
            e = pages[key]
            if not e["title"]:
                continue
            if e["page"] is None:
                # Word 没有页码：标题节点自成一项（“盖章”字样常在后面几段）；同名标题只留第一处（目录行与正文重复）
                if (e["file_id"], e["title"]) in seen:
                    continue
                seen.add((e["file_id"], e["title"]))
            elif not e["mark"]:
                continue
            found.append({"bidder_id": str(b.id), "file_id": e["file_id"], "page": e["page"], "loc": e["loc"], "title": e["title"]})
        out += found[:MAX_SIGNING]
    return out


def signing_key(file_id, page, loc):
    return f"{file_id}:{page if page is not None else loc}"


SIGN_MARKS = ("stamped", "missing", "unclear")


def set_signing(db, task, file_id, page, loc, mark):
    return set_signing_many(db, task, [(file_id, page, loc)], mark)


def set_signing_many(db, task, refs, mark):
    """refs 为 (file_id, page, loc)；任一页不在速览中则全部不改。"""
    project = db.get(BidProject, task.id)
    summary = json.loads(crypto.decrypt_text(project.check_enc)) if project.check_enc else {}
    known = {signing_key(s["file_id"], s["page"], s["loc"]) for s in summary.get("signing", [])}
    keys = [signing_key(*r) for r in refs]
    if any(k not in known for k in keys):
        raise NotFoundError("NOT_FOUND", "该格式页不在速览中，请刷新页面")
    marks = dict(project.signing or {})
    for key in keys:
        if mark is None:
            marks.pop(key, None)
        else:
            marks[key] = mark
    project.signing = marks
    return marks


# ---------------------------------------------------------------- 不是问题

def _uuid(raw):
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        raise NotFoundError("NOT_FOUND", "条目不存在") from None


def load_conclusion(project) -> dict:
    """兼容旧项目的 dismissed-only 密文；读取本身不改数据库。"""
    return review_marks.clean_record(json.loads(crypto.decrypt_text(project.conclusion_enc)) if project.conclusion_enc else {})


def _save_review(project, state):
    project.conclusion_enc = crypto.encrypt_text(json.dumps(state, ensure_ascii=False, sort_keys=True))


def dismiss(db, task, key, dismissed):
    """旧接口原样保留；撤销 “不是问题” 不会擦掉未排除条目的新状态。"""
    project = db.get(BidProject, task.id, populate_existing=True, with_for_update=True)
    state = load_conclusion(project)
    if dismissed:
        c = check_view(db, task)["conclusion"]
        if key not in {e["id"] for level in ("severe", "hint", "dismissed") for e in c[level]}:
            raise NotFoundError("NOT_FOUND", "事项不存在，请刷新页面")
        review_marks.bind_case(state, c, key)
        review_marks.update(state, key, status="dismissed")
    elif key in state["dismissed"]:
        review_marks.update(state, key, status="pending")
    _save_review(project, state)


def mark_review(db, task, body):
    """只接受本项目目前投影的键；路由已锁任务，继续锁结论防交叉覆盖。"""
    project = db.get(BidProject, task.id, populate_existing=True, with_for_update=True)
    result = check_view(db, task)["conclusion"]
    keys = {e["id"] for e in result["findings"]} | {a["key"] for a in result["project_summary"]["manual_actions"]}
    if body.key not in keys:
        raise NotFoundError("NOT_FOUND", "事项不存在，请刷新页面")
    record = load_conclusion(project)
    review_marks.bind_case(record, result, body.key)
    review_marks.update(record, body.key, status=body.status, note=body.note, writes_note="note" in body.model_fields_set)
    _save_review(project, record)


def search_originals(db, task, query: str):
    """只查本任务解析正文/文本框；逐批读密文，返回前五处原文与总命中次数。"""
    from app.parsing.model import LOW_OCR_CONF
    from app.redaction.normalize import normalize_value, normalize_with_map

    term = normalize_value(query.strip())
    if not term.strip():
        raise AppError(422, "VALIDATION_ERROR", "请输入有效的检索词")
    bidders = db.execute(select(BidBidder.id, BidBidder.name_enc).where(
        BidBidder.task_id == task.id).order_by(BidBidder.seq, BidBidder.id)).all()
    groups = {None: {"bidder_id": None, "name": "招标文件", "total": 0, "matches": []}}
    for id, name in bidders:
        groups[id] = {"bidder_id": str(id), "name": crypto.decrypt_text(name), "total": 0, "matches": []}
    stmt = (select(TaskFile.bidder_id, TaskFile.id, TaskFile.original_name, TaskFile.ext, TaskFile.original_deleted_at,
                   DocNode.page, DocNode.loc, DocNode.text_enc, DocNode.ocr_conf, DocNode.low_conf_spans)
            .select_from(DocNode).join(TaskFile, TaskFile.id == DocNode.file_id)
            .where(DocNode.task_id == task.id, TaskFile.task_id == task.id, TaskFile.parser_version.is_not(None),
                   TaskFile.parse_error.is_(None), DocNode.part.in_(("body", "textbox")), DocNode.text_enc.is_not(None))
            .order_by(TaskFile.seq, DocNode.ord))
    for row in db.execute(stmt.execution_options(yield_per=128)):
        if row.bidder_id not in groups:
            continue
        group = groups[row.bidder_id]
        text = crypto.decrypt_text(row.text_enc)
        norm = normalize_with_map(text)
        group["total"] += norm.text.count(term)
        start = 0
        while len(group["matches"]) < 5:
            at = norm.text.find(term, start)
            if at == -1:
                break
            stop = at + len(term)
            first, last = norm.index_map[at], norm.index_map[stop - 1] + 1
            left, right = max(0, first - 52), min(len(text), last + 70)
            before = ("…" if left else "") + text[left:first]
            hit = text[first:last]
            after = text[last:right] + ("…" if right < len(text) else "")
            group["matches"].append({"file_id": str(row.id), "file": row.original_name, "page": row.page,
                                     "loc": row.loc, "excerpt": before + hit + after,
                                     "match_start": len(before), "match_end": len(before) + len(hit),
                                     "renderable": bool(row.page and renderable(row)),
                                     "low_ocr": bool(row.low_conf_spans or (row.ocr_conf is not None and row.ocr_conf < LOW_OCR_CONF))})
            start = stop
    return {"groups": list(groups.values())}


# ---------------------------------------------------------------- 单元格详情

def _context(db, task, file_id, loc, around=2):
    """节点原文及同一文件前后各 around 个节点（片段上下文）。"""
    node = db.scalar(select(DocNode).where(DocNode.task_id == task.id, DocNode.file_id == _uuid(file_id), DocNode.loc == loc))
    if node is None or node.text_enc is None:
        return None
    rows = db.execute(select(DocNode.loc, DocNode.text_enc).where(
        DocNode.file_id == node.file_id, DocNode.ord.between(node.ord - around, node.ord + around),
        DocNode.part.in_(("body", "textbox"))).order_by(DocNode.ord)).all()
    at = next((i for i, (l, _t) in enumerate(rows) if l == loc), 0)

    def text(part):
        return "\n".join(crypto.decrypt_text(t) for _l, t in part if t is not None)
    return {"loc": node.loc, "page": node.page, "before": text(rows[:at]), "text": crypto.decrypt_text(node.text_enc), "after": text(rows[at + 1:])}


def cell_detail(db, task, requirement_id, bidder_id):
    rid, bid = _uuid(requirement_id), _uuid(bidder_id)
    req, bidder = db.get(BidRequirement, rid), db.get(BidBidder, bid)
    if req is None or req.task_id != task.id or bidder is None or bidder.task_id != task.id:
        raise NotFoundError("NOT_FOUND", "单元格不存在")
    files = {f.id: f for f in db.scalars(select(TaskFile).where(TaskFile.task_id == task.id))}
    sources = []
    for loc in req.locs or []:
        f = files.get(_uuid(loc.get("file_id")))
        if f is None or f.bidder_id is not None:
            continue
        ctx = _context(db, task, loc.get("file_id"), loc.get("loc"), 0)
        if ctx:
            sources.append({"file_id": str(f.id), "file": f.original_name, "loc": ctx["loc"],
                            "page": ctx["page"], "renderable": renderable(f), "text": ctx["text"]})
    cell = db.scalar(select(BidCell).where(BidCell.requirement_id == rid, BidCell.bidder_id == bid))
    out = {"requirement": {"id": str(req.id), "text": crypto.decrypt_text(req.text_enc), "group": req.group, "method": req.method,
                           "seq": req.seq, "sources": sources},
           "bidder": {"id": str(bid), "name": crypto.decrypt_text(bidder.name_enc)},
           "cell": None, "places": []}
    if cell is None:
        return out
    out["cell"] = {"verdict": cell.verdict, "source": cell.source, "cite": cell.cite,
                   "reason": crypto.decrypt_text(cell.reason_enc) if cell.reason_enc else None}
    for loc in cell.locs or []:
        f = files.get(_uuid(loc.get("file_id")))
        if f is None or f.bidder_id != bidder.id:
            continue
        ctx = _context(db, task, loc.get("file_id"), loc.get("loc"))
        if ctx is None:
            continue
        out["places"].append({"file_id": str(f.id), "file": f.original_name,
                              "renderable": renderable(f), **ctx})
    return out


# ---------------------------------------------------------------- 原件页面图

def renderable(f):
    return f.original_deleted_at is None and f.ext in ("pdf", "jpg", "jpeg", "png")


def page_image(db, task, file_id, page, width, loc=None):
    """按本人标书项目的具体文件渲染原件。投标人与招标文件（无 bidder_id）共用入口。"""
    f = project_file(db, task, file_id)
    if not renderable(f):
        raise AppError(422, "NOT_RENDERABLE", "该文件不能显示页面图")
    bbox = None
    if loc:
        # 原件预览可以没有定位；提供定位时，不用其他文件或其他页的节点代替。
        match = db.execute(select(DocNode.bbox).where(DocNode.task_id == task.id, DocNode.file_id == f.id,
                                                      DocNode.loc == loc, DocNode.page == page)).one_or_none()
        if match is None:
            raise NotFoundError("NOT_FOUND", "原件页没有该证据位置")
        bbox = match.bbox
    from PIL import Image
    try:
        data = storage.load_original(f.storage_key)
    except FileNotFoundError:
        raise AppError(422, "NOT_RENDERABLE", "找不到该文件的原件") from None
    if f.ext == "pdf":
        import pypdfium2
        password = crypto.decrypt_text(f.password_enc) if f.password_enc else None
        try:
            doc = pypdfium2.PdfDocument(data, password=password)
        except Exception:  # noqa: BLE001
            raise AppError(422, "PDF_UNREADABLE", "原件无法打开") from None
        try:
            if not 1 <= page <= len(doc):
                raise NotFoundError("NOT_FOUND", "页码不存在")
            p = doc[page - 1]
            try:
                w, _h = p.get_size()
                scale = width / max(w, 1.0)
                img = p.render(scale=scale).to_pil().convert("RGB")
            finally:
                p.close()
        finally:
            doc.close()
    else:
        if page != 1:
            raise NotFoundError("NOT_FOUND", "页码不存在")
        try:
            img = Image.open(io.BytesIO(data))
            img = img.convert("RGB")
        except Exception:  # noqa: BLE001
            raise AppError(422, "IMAGE_UNREADABLE", "图片无法打开") from None
        scale = 1.0
        if img.width > width:
            scale = width / img.width
            img = img.resize((width, max(1, round(img.height * width / img.width))))
    if bbox and len(bbox) == 4:
        _highlight(bbox, img, scale)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=82)
    return out.getvalue()


def _highlight(bbox, img, scale):
    """节点框按页面坐标（PDF 点或原图像素）乘渲染比例画到页面图上。"""
    from PIL import Image, ImageDraw
    box = tuple(round(v * scale) + d for v, d in zip(bbox, (-3, -3, 3, 3)))
    layer = img.copy()
    ImageDraw.Draw(layer).rectangle(box, fill=(255, 214, 102))
    img.paste(Image.blend(img, layer, 0.35))
    ImageDraw.Draw(img).rectangle(box, outline=(230, 150, 20), width=2)


# ---------------------------------------------------------------- 返回修改材料

def clear_model_results(db, project):
    # 再次初审使用当前材料生成结论，历史外发记录仍独立保留。
    for kind in (BidCell, BidItem):
        db.execute(delete(kind).where(kind.task_id == project.task_id, kind.source == "model"))
    project.model_state, project.model_error, project.model_enc = None, None, None


def reopen(db, task):
    """已完成初审的项目退回“待开标”，可改清单、加减文件后重新开始初审；“不是问题”按条目键保留。
    模型补查需重新准备并确认（片段随材料变化）。"""
    project = db.get(BidProject, task.id, populate_existing=True)
    if project.stage != "checked":
        raise AppError(409, "NOT_CHECKED", "只有初审完成的项目可以返回修改材料")
    require_originals(db, task.id)
    from app.bid.model import require_idle
    require_idle(project)
    project.stage, project.check_state, project.check_error = "ready", None, None
    project.model_state, project.model_error, project.model_enc = None, None, None


# ---------------------------------------------------------------- 初审结果（结果页与 Word 报告共用）

def coverage_snapshot(db, nodes, files):
    """与检查所用的节点、文件元数据一起读取，随检查步骤提交。"""
    from app.bid.compliance import _CERT, _NOT_CERT, find_dates

    text_ids, certificate_ids = set(), set()
    for owner, entries in nodes.items():
        for file_id, _loc, _page, text, *_ in entries:
            text_ids.add(file_id)
            if owner is not None and file_id not in certificate_ids:
                for match in _CERT.finditer(text):
                    if (not _NOT_CERT.search(text[max(0, match.start() - 6):match.start() + 4])
                            and any(match.end() <= a <= match.end() + 15 for a, _b, _date in find_dates(text))):
                        certificate_ids.add(file_id)
                        break
    image_files = set(db.scalars(select(BidImage.file_id).where(BidImage.file_id.in_(files))))
    materials = []
    for f in files.values():
        meta = json.loads(crypto.decrypt_text(f.meta_enc)) if f.meta_enc is not None else {}
        scans = {key: meta[key] for key in ("ocr_pending", "ocr_empty", "ocr_low") if meta.get(key)}
        materials.append({"file_id": str(f.id), "bidder_id": str(f.bidder_id) if f.bidder_id else None,
                          "file": f.original_name, "error": f.parse_error, "ext": f.ext,
                          "text": f.id in text_ids, "properties": bool(meta.get("props")),
                          "scan_limits": [w for w in f.warnings or [] if "超出 OCR 页数上限" in w],
                          "certificate": f.id in certificate_ids, "images": f.id in image_files, **scans})
    return materials


def sent_count(db, task_id) -> int:
    return db.scalar(select(func.count()).select_from(LlmCall).where(LlmCall.task_id == task_id, LlmCall.purpose == 'bid')) or 0


def sent_view(db, task):
    """只读实际请求，不还原；本人权限由路由 owned 校验，并记录脱敏访问审计。"""
    from app.audit import service as audit
    from app.llm import gateway as llm_gateway

    rows = list(db.scalars(select(LlmCall).where(LlmCall.task_id == task.id, LlmCall.purpose == 'bid').order_by(LlmCall.id)))
    audit.record(db, 'view_bid_sent', user_id=task.owner_id, target_type='task', target_id=str(task.id),
                 detail={'calls': len(rows)})
    db.commit()
    out, counts = [], {}
    for seq, row in enumerate(rows, 1):
        text, purpose = llm_gateway.read_call_request_text(row), '标书模型请求'
        if text:
            try:
                messages = json.loads(text)['messages']
                system = messages[0]['content']
                body = '\n\n'.join(m['content'] for m in messages)
                if system.startswith('你是招标文件整理助手'):
                    purpose = '要求补充'
                elif system.startswith('二次核验'):
                    purpose = '二次核验'
                else:
                    who = re.search(r'投标人代号：(\[投标人[A-Z]+\])(?:（第 (\d+) / (\d+) 批）)?', body)
                    if who:
                        purpose = f"模型核对 {who[1]}" + (f" 第 {who[2]} / {who[3]} 批" if who[2] else '')
                text = body
            except (ValueError, KeyError, TypeError, IndexError):
                pass
        counts[purpose] = counts.get(purpose, 0) + 1
        out.append({'seq': seq, 'purpose': purpose + (f" 第 {counts[purpose]} 次" if purpose in ('要求补充', '二次核验') else ''),
                    'created_at': row.created_at, 'status': row.status, 'chars': len(text) if text is not None else None, 'text': text})
    return out

def _project_legacy_uppercase(view):
    """旧结果只存了孤立位值及换算式，不能当作不一致；不写回历史或替换原件定位。"""
    from app.checks.amounts import FRAGMENT_NOTE
    uncertain, definite = set(), set()
    for item in view["items"]:
        if item["type"] != "uppercase" or item["source"] != "local":
            continue
        fragment = False
        for row in item["rows"]:
            if (not row.get("comparison_basis") and row.get("label") == "位置" and
                    re.match(r'^大写金额“拾”= 10\.00，相邻的小写金额 ', row.get("value", ""))):
                row["value"] = FRAGMENT_NOTE
                fragment = True
        if fragment:
            item["level"], item["title"] = "hint", "大写金额不完整，请核对原件"
            uncertain.update(map(str, item["bidder_ids"]))
        elif item["level"] != "hint":
            definite.update(map(str, item["bidder_ids"]))
    for cell in view["cells"]:
        if (cell["source"] == "local" and cell["verdict"] == "no" and
                str(cell["bidder_id"]) in uncertain - definite and
                re.fullmatch(r"\d+ 处大写与小写金额不一致", cell.get("reason") or "")):
            cell["verdict"], cell["reason"] = "unclear", FRAGMENT_NOTE


def check_view(db, task):
    """条目、单元格、条款、各家总价、签章页速览、覆盖说明与初审结论（严重 / 提示）。"""
    project = db.get(BidProject, task.id, populate_existing=True, with_for_update={"read": True})
    summary = json.loads(crypto.decrypt_text(project.check_enc)) if project.check_enc else {}
    rank = {"veto": 0, "strong": 1, "general": 2, "medium": 3, "weak": 4, "hint": 5, "normal": 6}
    items = sorted(db.scalars(select(BidItem).where(BidItem.task_id == task.id)), key=lambda i: (rank.get(i.level, 9), i.type))
    cells = db.scalars(select(BidCell).where(BidCell.task_id == task.id))
    reqs = db.scalars(select(BidRequirement).where(BidRequirement.task_id == task.id, BidRequirement.enabled.is_(True))
                      .order_by(BidRequirement.seq))
    files = {str(f.id): f for f in db.scalars(select(TaskFile).where(TaskFile.task_id == task.id))}
    marks = project.signing or {}
    status = ocr_result(project, _ocr(files.values()), any(f.original_deleted_at is not None for f in files.values()), summary=summary)
    view = {"state": project.check_state, "error": project.check_error, "coverage": summary.get("coverage", []),
            "steps": summary.get("steps", []), "compared": summary.get("compared"), "elapsed": summary.get("elapsed", {}), "ocr_result": status,
            "pricing": json.loads(crypto.decrypt_text(project.pricing_enc)) if project.pricing_enc else None,
            "requirements": [{"id": r.id, "group": r.group, "text": crypto.decrypt_text(r.text_enc), "method": r.method, "seq": r.seq}
                             for r in reqs],
            "items": [{"id": i.id, "kind": i.kind, "type": i.type, "level": i.level, "article": i.article,
                       "bidder_ids": i.bidder_ids, "requirement_id": i.requirement_id, "source": i.source,
                       **json.loads(crypto.decrypt_text(i.evidence_enc))} for i in items],
            "cells": [{"requirement_id": c.requirement_id, "bidder_id": c.bidder_id, "verdict": c.verdict, "locs": c.locs,
                       "reason": crypto.decrypt_text(c.reason_enc) if c.reason_enc else None, "source": c.source, "cite": c.cite}
                      for c in cells],
            "signing": [{**s, "file": files[s["file_id"]].original_name, "renderable": renderable(files[s["file_id"]]),
                         "mark": marks.get(signing_key(s["file_id"], s["page"], s["loc"]))}
                        for s in summary.get("signing", []) if s["file_id"] in files]}
    from app.bid import certificates, conclusion
    _project_legacy_uppercase(view)
    for item in view["items"]:
        if item["type"] == "cert_expired" and not certificates.verified_item(item):
            item["level"] = "hint"  # 只改读取投影，保留原记录、条目 ID 与来源定位。
    bidders = {str(b.id): crypto.decrypt_text(b.name_enc) for b in db.scalars(
        select(BidBidder).where(BidBidder.task_id == task.id).order_by(BidBidder.seq))}
    review = load_conclusion(project)
    view["conclusion"] = conclusion.build(
        view, bidders, local_only=task.policy == "local_only", model_state=project.model_state,
        baseline=summary.get("baseline"), dismissed=review["dismissed"], review=review)
    conclusion.add_scope(view, summary.get("materials"), files, stage=project.stage, baseline=summary.get("baseline"))
    review_marks.project_review(view["conclusion"], review)
    return view
