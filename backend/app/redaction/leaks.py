"""出口复检拦截清单（V31-U5F-02）：把拦截原因落到具体段落，供本人在确认页定位、处理。

逐段对脱敏后的文本做与出口复检相同的检查，命中位置按“原文与脱敏文本逐段对齐”换回原文位置，
再给出前后各 20 字的预览。预览只经 HTTPS 返回给任务所有者本人的浏览器，不写日志、不进 llm_calls。
"""
import hmac
import json
import re
import uuid
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import DocNode, RedactionExclusion, RedactionItem, Task
from app.llm.gateway import MESSAGES, REASON_LABELS
from app.redaction import engine, parties as P, placeholders as PH
from app.redaction.recheck import SPOT_GRANT_TTL, recheck, recheck_context, spot_content_hash
from app.redaction.outbound import escape_document_tags
from app.security import crypto
from app.security.errors import AppError, NotFoundError

PREVIEW = 20
# 只有格式化信息、人名、地址的重扫命中可以由用户确认“可以发送”；对照表真实值、词条、金额不能豁免（recheck.allowed）
KEEPABLE = {"PHONE", "EMAIL", "ACCOUNT", "IDNO", "SWIFT", "URL", "IM", "POSTCODE", "REFNO", "PERSON", "ADDR"}
_USER_CATEGORY = {"PHONE": "IM", "EMAIL": "IM", "URL": "IM", "IM": "IM", "ACCOUNT": "ACCOUNT", "SWIFT": "ACCOUNT",
                  "IDNO": "IDNO", "REFNO": "REFNO", "POSTCODE": "REFNO", "AMOUNT": "AMOUNT", "PERSON": "PERSON",
                  "ADDR": "ADDR", "TERM": "CUSTOM", "ORG": "ORG", "OUR": "ORG", "NAME": "ORG", "PROJECT": "PROJECT",
                  "CUSTOM": "CUSTOM", "PRICE": "AMOUNT"}


@dataclass
class Leak:
    loc: str
    char_start: int  # 原文中的位置，可直接用于手动补充（/redaction/manual）
    char_end: int
    category: str
    label: str
    replace_category: str | None  # 替换为代号时默认的手动补充类别；None 表示不能就地替换（如不可见字符）
    keepable: bool
    before: str
    text: str
    after: str
    section: str | None = None  # 命中在系统生成的附加内容中时：主体说明 / 报价汇总 / 日期说明；loc 为所在行的位置（如有）


_LINE_LOC = re.compile(r"^\[([^\]]+)\] ")


def _section(text: str, pos: int) -> tuple[str, str]:
    """(所在行的 loc, 区块名)。外发文本第一行为主体说明，节点行与报价汇总行以“[loc] ”开头。"""
    start = text.rfind("\n", 0, pos) + 1
    stop = text.find("\n", pos)
    line = text[start:stop if stop >= 0 else len(text)]
    if start == 0:
        return "", "主体说明"
    m = _LINE_LOC.match(line)
    if not m:
        return "", "日期说明"
    return m.group(1), "报价汇总" if line[m.end():].startswith("【报价明细表") else "正文"


_LABEL_CATEGORY = {**{fmt.strip("[]").split("_", 1)[0]: cat for cat, fmt in PH._NUMBERED.items()},
                   **{label: cat for cat, label in PH.CHAT_LABELS.items()}, "地址": "ADDR"}


def _code_category(code: str) -> str:
    if PH.NEUTRAL.fullmatch(code.split("#", 1)[0]):  # 会话的中性代号（含旧会话的 [[OUR]]）
        return PH.NeutralAllocator.category(code)
    label = code.strip("[]").split("_", 1)[0].split("：", 1)[0]
    if code == PH.OUR_CODE or label in PH.ROLE_LABELS:
        return "ORG"
    return _LABEL_CATEGORY.get(label, "CUSTOM")


_EDIT_SOURCE = {
    "document": "file", "quote_summary": "file", "local_summary": "file",
    "ratios": "file", "delta": "file", "parties": "parties", "dates": "redaction",
    "user_note": "user_note", "company_profile": "company_profile",
    "company_requirement": "company_requirements", "template": "company_template",
    "laws": "law_library", "model_reply": "model",
}


def review_fingerprint(messages, context, *options) -> str:
    """只存带密钥的指纹，不存待发内容、原文、词条或决定。"""
    decisions = [sorted(set(values)) for values in
                 (context.real_values, context.terms, context.placeholders, context.kept)]
    content = json.dumps([messages, decisions, options], ensure_ascii=False, sort_keys=True)
    return hmac.digest(crypto.get_master_key(), content.encode(), "sha256").hex()


def _original_span(node, substitutions, start, end, surface):
    """只有按已知替换区间可逐字重建脱敏节点时，才提供可编辑原文范围。"""
    if node.text_enc is None:
        return None
    original = crypto.decrypt_text(node.text_enc)
    cursor = redacted_cursor = 0
    parts, spans = [], []
    for item in substitutions:
        if item.char_start < cursor:
            return None
        gap = original[cursor:item.char_start]
        parts.extend((gap, item.placeholder))
        spans.append((cursor, redacted_cursor, len(gap)))
        redacted_cursor += len(gap) + len(item.placeholder)
        cursor = item.char_end
    parts.append(original[cursor:])
    spans.append((cursor, redacted_cursor, len(original) - cursor))
    if "".join(parts) != node.redacted_text:
        return None
    for o, r, size in spans:
        if r <= start < end <= r + size:
            a, b = o + start - r, o + end - r
            if escape_document_tags(original[a:b]) == surface:
                return a, b
    return None


def _request_source(sources, reason):
    end = max(reason.position + 1, reason.end)
    return next((s for s in reversed(sources) if s.start <= reason.position < end <= s.end), None)


def has_material_hits(messages, reasons):
    sources = getattr(messages, "spans", ())
    return any((source := _request_source(sources, reason)) and
               source.section in {"document", "quote_summary", "parties", "delta"} for reason in reasons)


def _reason_label(reason) -> str:
    label = REASON_LABELS.get(reason.category, "未脱敏的信息")
    if reason.rule_refs:
        label += '（' + '；'.join(reason.rule_refs[:3]) + '）'
    return label


def review_items(db: Session, task_id: uuid.UUID, messages, reasons) -> list[dict]:
    """直接使用实际请求的偏移和命中，保存安全位置及处理入口。"""
    sources = getattr(messages, "spans", ())
    text = "\n".join(m["content"] for m in messages)
    ranges = []
    offset = 0
    for message in messages:
        end = offset + len(message["content"])
        ranges.append((offset, end, message["role"]))
        offset = end + 1
    nodes = {}
    items = []
    for reason in reasons:
        start, end = reason.position, max(reason.position + 1, reason.end)
        source = _request_source(sources, reason)
        role = next((role for a, b, role in ranges if a <= start < end <= b), None)
        section = source.section if source else {"assistant": "model_reply", "system": "system"}.get(role, "request")
        loc = source.loc if source else None
        item = dict(category=reason.category, label=_reason_label(reason),
                    section=section, loc=loc, request_start=start, request_end=end,
                    edit_source=_EDIT_SOURCE.get(section, "review_settings"),
                    action="edit_source", keepable=False)
        anchor = (source.anchor or loc) if source else None
        if anchor and anchor not in nodes:
            nodes[anchor] = db.scalar(select(DocNode).where(DocNode.task_id == task_id, DocNode.loc == anchor))
        node = nodes.get(anchor)
        if node is not None:
            item.update(file_id=str(node.file_id), page=node.page)
            if anchor == loc:
                item.update(kind=node.kind, cell=node.cell_ref)
            else:
                item.update(anchor_loc=anchor)
        if node is not None and source.text_start is not None and reason.exact:
            a = source.text_start + start - source.start
            b = a + end - start
            substitutions = list(db.scalars(select(RedactionItem).where(
                RedactionItem.task_id == task_id, RedactionItem.loc == loc).order_by(RedactionItem.char_start)))
            span = _original_span(node, substitutions, a, b, text[start:end])
            if span:
                category = "CUSTOM" if reason.category == "MAP" else _USER_CATEGORY.get(reason.category)
                item.update(char_start=span[0], char_end=span[1], replace_category=category,
                            action="locate_and_replace" if category and
                            engine.MANUAL_MIN <= span[1] - span[0] <= engine.MANUAL_MAX else "edit_source",
                            keepable=reason.category in KEEPABLE)
        items.append(item)
    return items


class ReviewBlocked(AppError):
    def __init__(self, record: dict):
        super().__init__(409, "OUTBOUND_BLOCKED", record["message"])
        self.record = record


@contextmanager
def review_submission(db: Session, task: Task, *, check_only: bool = False):
    """外层任务锁横跨保存点回滚，拦截记录与业务写入使用不同的提交路径。"""
    task = db.scalar(select(Task).where(Task.id == task.id).with_for_update()
                     .execution_options(populate_existing=True))
    if task is None:
        raise NotFoundError("TASK_NOT_FOUND", "任务不存在")
    version = task.material_version
    try:
        with db.begin_nested() as pending:
            yield task
            if check_only:
                pending.rollback()
    except ReviewBlocked as exc:
        if task.outbound_block != exc.record and exc.record["items"]:
            exc.record = {**exc.record, "material_version": version, "recorded_at": utcnow().isoformat()}
            task.outbound_block = exc.record
        db.commit()
        raise
    db.commit()


def public_review_block(record: dict) -> dict:
    return {key: value for key, value in record.items() if key not in ("fingerprint", "submitted_fingerprint")}


def review_block_view(db: Session, task: Task) -> dict | None:
    task = db.scalar(select(Task).where(Task.id == task.id).with_for_update(read=True)
                     .execution_options(populate_existing=True))
    if task is None:
        raise NotFoundError("TASK_NOT_FOUND", "任务不存在")
    record = task.outbound_block
    if record is None:
        return None
    view = public_review_block(record)
    # 旧回执没有保存规则编号：仍说明作用域，不根据现在的词库猜测历史命中。
    if any(item.get('category') == 'TERM' and '#' not in item.get('label', '') for item in view['items']):
        view['message'] += '。本次命中公司词库，旧记录未保存规则编号；请管理员核对已记住的名称和自定义敏感词。'
    current = record["material_version"] == task.material_version
    view["material_changed"] = not current
    if current:
        locs = {item["loc"] for item in record["items"] if "char_start" in item}
        texts = engine._node_texts(list(db.scalars(select(DocNode).where(
            DocNode.task_id == task.id, DocNode.loc.in_(locs))))) if locs else {}
        view["items"] = []
        for item in record["items"]:
            item = dict(item)
            text = texts.get(item["loc"], "")
            a, b = item.get("char_start", 0), item.get("char_end", 0)
            if 0 <= a < b <= len(text):
                item.update(before=text[max(0, a - PREVIEW):a], text=text[a:b], after=text[b:b + PREVIEW])
            view["items"].append(item)
    return view


def find_leaks(db: Session, task: Task) -> tuple[list[Leak], int]:
    """(可定位的命中, 无法落到段落的命中数)。后者来自主体说明、报价汇总等附加内容。"""
    ctx = recheck_context(db, task.id)
    kw = dict(real_values=ctx.real_values, terms=ctx.terms, placeholders=ctx.placeholders, kept=ctx.kept, term_refs=ctx.term_refs)
    rows = engine._body_rows(db, task.id)
    texts = engine._texts_with_note(rows, task)
    redacted = {r.loc: r.redacted_text or "" for r in rows}
    if task.user_note_redacted and "NOTE" in texts:
        redacted["NOTE"] = task.user_note_redacted
    items: dict[str, list[RedactionItem]] = defaultdict(list)
    for item in db.scalars(select(RedactionItem).where(RedactionItem.task_id == task.id)):
        items[item.loc].append(item)
    # 对照表命中的默认类别：与哪个已替换的原文相同，就用它的类别；本任务没有替换项时按代号的标签推断
    known = {P.normalize(value): _code_category(code) for code, value in engine._load_full_map(db, task.id).items()}
    known.update({P.normalize(texts.get(i.loc, "")[i.char_start:i.char_end]): i.category
                  for rows_ in items.values() for i in rows_})
    leaks: list[Leak] = []
    for loc, text in redacted.items():
        if not text:
            continue
        reasons = recheck(text, **kw, loc=loc)
        if not reasons:
            continue
        original = texts.get(loc, "")
        segments = engine.align_segments(original, text, items[loc])
        seen = set()
        for reason in reasons:
            span = engine.to_original(segments, reason.position, reason.end if reason.end > 0 else reason.position + 1)
            if span is None or (span, reason.category) in seen:
                continue
            seen.add((span, reason.category))
            start, end = span
            surface = original[start:end]
            if reason.category == "MAP":
                replace = _USER_CATEGORY.get(known.get(P.normalize(surface), ""), "CUSTOM")
            else:
                replace = _USER_CATEGORY.get(reason.category)
            leaks.append(Leak(loc, start, end, reason.category, _reason_label(reason),
                              replace if len(surface.strip()) >= engine.MANUAL_MIN else None,
                              reason.category in KEEPABLE,
                              original[max(0, start - PREVIEW):start], surface, original[end:end + PREVIEW]))
    other = 0
    if not leaks:  # 段落里查不到时，再看整段外发文本（主体说明、报价汇总、跨行的上下文等），逐条列出所在区块
        text = engine.build_outbound_text(db, task)
        seen = set()
        for reason in sorted(recheck(text, **kw, loc="OUT"), key=lambda r: r.position):
            start = reason.position
            end = reason.end if reason.end > start else start + 1
            if (start, reason.category) in seen:
                continue
            seen.add((start, reason.category))
            loc, section = _section(text, start)
            # 代号原文不是用户的文字，预览中保留；只能确认可以发送，不能就地替换
            leaks.append(Leak(loc or "OUT", start, end, reason.category,
                              _reason_label(reason), None,
                              reason.category in KEEPABLE, text[max(0, start - PREVIEW):start], text[start:end],
                              text[end:end + PREVIEW], section))
    return leaks, other


def current_items(db: Session, task: Task, recorded_at: str, loc: str, start: int, end: int) -> list[dict]:
    view = review_block_view(db, task)
    if view is None or view["recorded_at"] != recorded_at:
        return []
    return [x for x in view["items"] if x["loc"] == loc and x.get("char_start") == start
            and x.get("char_end") == end and x.get("text")]


def keep(db: Session, task: Task, *, loc: str, char_start: int, char_end: int, user_id: uuid.UUID,
         recorded_at: str | None = None) -> str:
    """确认当前这一处可以发送（PRD-B03 / P1-04）：严格绑定材料版本、文件、节点、字符范围、内容指纹、
    本次发送授权与有效期，仅放行所选单点，绝不扩大为全任务同值白名单；对照表、词条与金额不可豁免。"""
    if recorded_at is None:
        leak = next((x for x in find_leaks(db, task)[0]
                     if x.loc == loc and x.char_start == char_start and x.char_end == char_end), None)
    else:
        item = next((x for x in current_items(db, task, recorded_at, loc, char_start, char_end)
                     if x["keepable"]), None)
        leak = Leak(loc, char_start, char_end, item["category"], item["label"], None, item["keepable"],
                    "", item["text"], "") if item else None
    if leak is None or not leak.keepable or (loc == "OUT" and leak.section != "主体说明"):
        raise engine.RedactionInputError(422, "NOT_KEEPABLE", "这一处不能直接发送，请替换为代号")
    if loc == "OUT":
        original_text = engine.party_spot_source(db, task)
        file_id = None
    elif loc == "NOTE":
        if task.user_note_enc is None:
            raise engine.RedactionInputError(409, "MATERIAL_CHANGED", "拦截位置已变化，请重新复检")
        original_text = crypto.decrypt_text(task.user_note_enc)
        file_id = None
    else:
        node = db.scalar(select(DocNode).where(DocNode.task_id == task.id, DocNode.loc == loc))
        if node is None or node.text_enc is None:
            raise engine.RedactionInputError(409, "MATERIAL_CHANGED", "拦截位置已变化，请重新复检")
        original_text = crypto.decrypt_text(node.text_enc)
        file_id = node.file_id
    if not (0 <= char_start < char_end <= len(original_text)) or original_text[char_start:char_end] != leak.text:
        raise engine.RedactionInputError(409, "MATERIAL_CHANGED", "拦截位置已变化，请重新复检")

    category = leak.category[:10]
    content_hash = spot_content_hash(
        loc=loc, file_id=str(file_id) if file_id is not None else None,
        original_text=original_text, char_start=char_start, char_end=char_end, category=category,
    )
    grant_token = f"block:{recorded_at}"[:64] if recorded_at else f"v{task.material_version}:r{task.latest_run_id or 'none'}"[:64]
    now = utcnow()
    expires_at = now + SPOT_GRANT_TTL
    existing = db.scalar(select(RedactionExclusion).where(
        RedactionExclusion.task_id == task.id,
        RedactionExclusion.scope == "spot",
        RedactionExclusion.loc == loc,
        RedactionExclusion.char_start == char_start,
        RedactionExclusion.char_end == char_end,
        RedactionExclusion.material_version == task.material_version,
        RedactionExclusion.content_hash == content_hash,
        RedactionExclusion.category == category,
        RedactionExclusion.run_id.is_(None),
        RedactionExclusion.expires_at > now,
    ))
    if existing is not None:
        existing.expires_at = expires_at
        existing.grant_token = grant_token
        db.flush()
        return leak.category
    db.add(RedactionExclusion(
        task_id=task.id, loc=loc, text_enc=crypto.encrypt_text(leak.text), category=category,
        scope="spot", file_id=file_id, char_start=char_start, char_end=char_end,
        material_version=task.material_version, content_hash=content_hash,
        grant_token=grant_token, run_id=None, expires_at=expires_at, created_by=user_id,
    ))
    db.flush()
    return leak.category
