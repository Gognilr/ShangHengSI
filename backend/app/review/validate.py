"""模型输出校验（SPEC 11.4 全部 9 条，设计 docs/design/M2.md 第八节）。

validate_output() 是纯函数：输入模型原文、审核上下文和本任务正文节点，输出可直接入库的 ValidatedReview
（类别、严重程度、结论已映射为数据库代码，文字仍为代号形式）。结构不对时抛出 OutputError。
review_once() 调用模型网关；输出无法解析或不符合结构时，把错误说明加入消息重试 1 次（11.4 第 1 条）。
分段审核（M5，设计 docs/design/M5.md 第三、五节）：validate_output 传入分段时只保留本段内的位置；
merge_reviews 按 11.5 合并各段结果；报价明细表汇总行的位置映射到表头行第一个单元格（Q-72 ⑥）。
"""
import difflib
import json
import re
import unicodedata
import uuid
from dataclasses import dataclass, field

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import DocNode, RedactionItem, ReviewRun, TaskFile
from app.laws.citations import bind_refs, merge_evidence, verify_findings
from app.llm.gateway import call_model
from app.parsing.model import with_clause_no
from app.redaction.quotes import QuoteTable, summary_text
from app.redaction.restore import restore
from app.review.chunking import Chunk
from app.review.prompt import ReviewContext, build_messages
from app.review.schema import DeltaOutput, FindingOut, ModelOutput, RequirementResultOut
from app.security import crypto

CATEGORY_MAP = {"表述": "wording", "逻辑": "logic", "法律": "legal", "合规与制裁": "compliance", "商务": "commercial"}
SEVERITY_MAP = {"高": "high", "中": "medium", "低": "low"}
SANCTIONS_MAP = {"无明显风险": "none", "需注意": "attention", "高风险": "high"}
VERDICTS = ("issue", "ok", "na", "unable")
_VERDICT_ALIASES = {"有问题": "issue", "未发现问题": "ok", "不适用": "na", "无法判断": "unable"}
# 同一要求出现多条结论时的取舍顺序（与 11.5 分段合并规则一致）
_VERDICT_RANK = {"issue": 3, "unable": 2, "ok": 1, "na": 0}
_SEVERITY_RANK = {"high": 2, "medium": 1, "low": 0}
_CITE_RANK = {"verified": 2, "missing": 1, "unverified": 0}
MISSING_NOTE = "模型未返回结论"
_PRIOR_STATUS = {"resolved": "resolved", "persists": "persists", "已解决": "resolved", "仍存在": "persists",
                 "persist": "persists", "unresolved": "persists"}
QUOTE_SIMILARITY = 0.9
TITLE_SIMILARITY = 0.8
TITLE_MAX = 200
_FENCE = re.compile(r"^\s*```(?:json|JSON)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)
_SPACES = re.compile(r"\s+")


class OutputError(Exception):
    """模型输出无法解析或不符合结构。消息是给模型看的错误说明（代号形式，不含原文）。

    review_once 最终失败时附带已消耗的 token 数和 llm_calls 记录 id，供轮次累计用量。
    """

    tokens_in: int = 0
    tokens_out: int = 0
    llm_call_ids: list[int] = []

    def __init__(self, message: str, *, public_reason: str = "输出未通过校验"):
        super().__init__(message)
        self.public_reason = public_reason


@dataclass
class DocNodeView:
    loc: str
    redacted_text: str
    text: str  # 原文（解密后）
    clause_no: str | None = None
    target_loc: str | None = None  # 报价明细表汇总行：入库时换成的位置（表头行第一个单元格）
    original_spans: list[tuple[int, int]] | None = None
    part: str = "body"


_SANCTIONS_RANK = {"high": 2, "attention": 1, "none": 0}


@dataclass
class RequirementResultView:
    req_id: str
    req_source: str
    req_text: str
    dimension: str | None
    verdict: str
    note: str | None
    returned: bool = True  # False：模型没有给出、按第 6 条补记的 unable
    unable_reason: str | None = None
    restore_call_id: int | None = None


@dataclass
class FindingView:
    title: str
    category: str
    severity: str
    req_ids: list[str]
    locs: list[str]
    missing: bool
    cite_status: str  # verified / unverified / missing
    quote_model: str | None
    quote_snapshot: str | None  # 原文快照（明文，入库时加密）
    problem: str
    impact: str | None
    suggestion: str | None
    suggested_text: str | None
    basis: str | None
    quote_original: str | None = None
    law_refs: list[dict] = field(default_factory=list)
    law_unverified: bool = False
    source: str = 'model'
    law_verification: dict | None = None
    restore_call_id: int | None = None
    ref_bindings: dict[str, int | None] = field(default_factory=dict, repr=False)  # 仅当前包，不落库


@dataclass
class ValidatedReview:
    doc_summary: str
    requirement_results: list[RequirementResultView]
    findings: list[FindingView]
    sanctions_level: str | None
    sanctions_reasons: list[str]
    tokens_in: int = 0
    tokens_out: int = 0
    llm_call_ids: list[int] = field(default_factory=list)
    summary_call_id: int | None = None
    sanctions_call_ids: list[list[int]] = field(default_factory=list)
    prior: dict[str, tuple[str, str | None]] = field(default_factory=dict)  # 增量轮：上轮问题编号 → (resolved / persists, 依据)


# ---------------------------------------------------------------- 取值映射


def map_category(value: str) -> str:
    """11.4 第 2 条：不在约束范围内的类别记为最接近的一类，无法判断时记为 commercial。"""
    v = (value or "").strip()
    if v in CATEGORY_MAP:
        return CATEGORY_MAP[v]
    if v.lower() in CATEGORY_MAP.values():
        return v.lower()
    for keywords, code in ((("合规", "制裁", "管制", "compliance", "sanction"), "compliance"),
                           (("法", "legal", "law"), "legal"),
                           (("逻辑", "一致", "矛盾", "logic"), "logic"),
                           (("表述", "措辞", "文字", "用语", "wording"), "wording")):
        if any(k in v.lower() for k in keywords):
            return code
    return "commercial"


def map_severity(value: str) -> str:
    v = (value or "").strip()
    if v in SEVERITY_MAP:
        return SEVERITY_MAP[v]
    return v.lower() if v.lower() in SEVERITY_MAP.values() else "medium"


def map_verdict(value: str) -> str | None:
    v = (value or "").strip()
    if v.lower() in VERDICTS:
        return v.lower()
    return _VERDICT_ALIASES.get(v)


def normalize_unable_reason(verdict: str, reason: object) -> str | None:
    """仅无法判断保留原因；旧数据、缺省和非法原因均归其他。"""
    return (reason if reason in ("redacted", "absent", "other") else "other") if verdict == "unable" else None


def map_sanctions(value: str) -> str | None:
    v = (value or "").strip()
    if v in SANCTIONS_MAP:
        return SANCTIONS_MAP[v]
    return v.lower() if v.lower() in SANCTIONS_MAP.values() else None


# ---------------------------------------------------------------- 引用校验


def normalize_for_quote(text: str) -> str:
    """去掉空白、统一全半角（NFKC）后比较。"""
    return _SPACES.sub("", unicodedata.normalize("NFKC", text or ""))


def quote_matches(quote: str, text: str) -> bool:
    """quote 是 text 的子串，或与 text 中某一段的 difflib 相似度 ≥ 0.9。"""
    q, t = normalize_for_quote(quote), normalize_for_quote(text)
    if not q or not t:
        return False
    if q in t:
        return True
    n = len(q)
    if len(t) <= n:
        return difflib.SequenceMatcher(None, q, t).ratio() >= QUOTE_SIMILARITY
    matcher = difflib.SequenceMatcher(None, "", q)  # b 固定为 quote（difflib 缓存的是 b）
    for i in range(len(t) - n + 1):
        matcher.set_seq1(t[i:i + n])
        if matcher.real_quick_ratio() >= QUOTE_SIMILARITY and matcher.quick_ratio() >= QUOTE_SIMILARITY \
                and matcher.ratio() >= QUOTE_SIMILARITY:
            return True
    return False


def _quote_original(quote, node):
    """归一化后唯一的连续引用才映射；模糊、多处或不可重现时退回旧定位。"""
    if not quote or node.target_loc:
        return None
    spans = node.original_spans
    if spans is None and node.redacted_text == node.text:
        spans = [(i, i + 1) for i in range(len(node.text))]
    if spans is None or len(spans) != len(node.redacted_text):
        return None
    normalized, indices = [], []
    for i, char in enumerate(node.redacted_text):
        part = normalize_for_quote(char)
        normalized.append(part)
        indices.extend([i] * len(part))
    normalized = ''.join(normalized)
    q = normalize_for_quote(quote)
    if not q or normalized != normalize_for_quote(node.redacted_text):
        return None
    occurrences = [m.start() for m in re.finditer('(?=' + re.escape(q) + ')', normalized)]
    if len(occurrences) != 1:
        return None
    start = occurrences[0]
    ranges = [spans[i] for i in indices[start:start + len(q)] if spans[i][0] < spans[i][1]]
    return node.text[min(a for a, b in ranges):max(b for a, b in ranges)] if ranges else None


_VALUE_TOKEN = re.compile(
    r"\[[^\[\]\n]+\]|"
    r"\d{4}(?:[-./年]\d{1,2})(?:[-./月]\d{1,2}[日号]?)?|"
    r"(?:(?:人民币|美元|欧元|USD|CNY|EUR|[¥￥$€])\s*)?[+\-＋－−]?"
    r"[零〇一二三四五六七八九十百千万亿两\d]+(?:[,，]\d{3})*(?:[.．]\d+)?[十百千万亿]*"
    r"(?:\s*(?:[%％‰‱]|人民币|美元|欧元|港元|元|工作日|自然日|日历日|个月|日|天|周|年))?"
)
_NEGATIVE_LEAD = re.compile(
    r"(?:不(?:得|能|应当|应|可以|可|准|许|必)?|未(?:经|获|能)?|无(?:须|需|权)?|禁(?:止)?|勿|严禁|免(?:于|除)?|非"
    r"|\b(?:not|never|without)(?:\s+be)?)\s*$", re.I)


def _safe_quote_edges(text, at, end):
    # 要求字符本身严格匹配，再防止从否定词中间/之后起引或截取数值、单位、日期或代号的一半。
    if _NEGATIVE_LEAD.search(text[max(0, at - 24):at]):
        return False
    for m in _VALUE_TOKEN.finditer(text):
        lo, hi = m.span()
        while lo < hi and text[lo].isspace():
            lo += 1
        if lo < at < hi or lo < end < hi:
            return False
    for i in (at, end):
        if 0 < i < len(text) and text[i-1].isascii() and text[i].isascii() and text[i-1].isalpha() and text[i].isalpha():
            return False
    return True


def _verified_loc(quote, locs, nodes, chunk):
    """逐字连续且能唯一回指真实节点。相似、跨段拼接、汇总生成文字都不是逐字证据。"""
    if not quote or not quote.strip() or not locs:
        return None
    claimed = set(locs)
    file_ids = {loc.partition("-")[0] for loc in locs}
    hit = None
    for loc, node in nodes.items():
        if node.part != "body" or node.target_loc or loc.partition("-")[0] not in file_ids:
            continue
        text = with_clause_no(node.redacted_text, node.clause_no)
        at = text.find(quote)
        if at < 0:
            continue
        if hit is not None or text.find(quote, at + 1) >= 0 or not _safe_quote_edges(text, at, at + len(quote)):
            return None
        hit = loc
    if hit not in claimed:
        return None
    if chunk is not None and chunk.pieces:
        prefix = f"[{hit}] "
        if not any(line.startswith(prefix) and quote in line[len(prefix):] for line in chunk.lines):
            return None
    return hit


# ---------------------------------------------------------------- 主流程


def strip_fence(raw: str) -> str:
    m = _FENCE.match(raw or "")
    return m.group(1) if m else (raw or "").strip()


def parse_output(raw: str, model=ModelOutput):
    if not raw or not raw.strip():
        raise OutputError("模型未返回正文", public_reason="模型未返回正文，请检查思考模式及输出长度设置")
    try:
        data = json.loads(strip_fence(raw))
    except json.JSONDecodeError as exc:
        raise OutputError(f"输出不是合法的 JSON（第 {exc.lineno} 行第 {exc.colno} 列）",
                          public_reason="返回内容不是完整、合法的 JSON") from None
    if not isinstance(data, dict):
        raise OutputError("输出必须是一个 JSON 对象", public_reason="返回内容不是要求的 JSON 对象")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = "；".join(f"{'.'.join(str(p) for p in e['loc'])}：{e['msg']}" for e in exc.errors()[:10])
        raise OutputError(f"输出不符合规定结构：{problems}",
                          public_reason="返回内容缺少必填字段或字段类型不符合要求") from None


def _similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, normalize_for_quote(a), normalize_for_quote(b)).ratio()


def _merge_duplicates(findings: list[FindingView]) -> list[FindingView]:
    """11.4 第 7 条：同一位置、同一类别且标题相似度 ≥ 0.8 的问题合并为一条（保留第一条，合并要求和位置，取较高严重程度）。"""
    out: list[FindingView] = []
    for f in findings:
        same = next((g for g in out if g.category == f.category
                     and ((set(g.locs) & set(f.locs)) or (not g.locs and not f.locs))
                     and _similar(g.title, f.title) >= TITLE_SIMILARITY), None)
        if same is None:
            out.append(f)
            continue
        same.req_ids += [r for r in f.req_ids if r not in same.req_ids]
        same.locs += [loc for loc in f.locs if loc not in same.locs]
        merge_evidence(same, f)
        if f.source=='template':same.source='template'
        if _SEVERITY_RANK[f.severity] > _SEVERITY_RANK[same.severity]:
            same.severity = f.severity
        if _CITE_RANK[f.cite_status] > _CITE_RANK[same.cite_status]:
            same.cite_status, same.quote_model, same.quote_snapshot = f.cite_status, f.quote_model, f.quote_snapshot
            same.quote_original = f.quote_original
            # 升级引用时，首个定位随快照一起采用已校验问题的位置（A-02）；其他位置仍保留。
            same.locs = list(dict.fromkeys(f.locs + same.locs))
    return out


def _merge_cross_group(findings: list[FindingView], requirements) -> list[FindingView]:
    """V321Q-25：四组并发互不可见，同一条款常被兜底要求再报一次。首个位置相同、来自不同审核组，
    且其中一条只关联兜底要求（或未关联任何要求）时并为一条：保留实质问题的文字，合并要求与位置，取较高严重程度。"""
    from app.review.requirements import CATCH_ALL, dimension_group
    group = {r.id: dimension_group(r.dimension) for r in requirements}
    groups = lambda f: {group.get(r, 3) for r in f.req_ids}
    weak = lambda f: set(f.req_ids) <= CATCH_ALL
    out: list[FindingView] = []
    for f in findings:
        i = next((i for i, g in enumerate(out) if f.locs and g.locs and f.locs[0] == g.locs[0]
                  and not (groups(f) & groups(g)) and (weak(f) or weak(g))), None)
        if i is None:
            out.append(f)
            continue
        same = out[i]
        if weak(same) and not weak(f):  # 实质问题后到：换成它的文字，原来的兜底项并入
            out[i], f, same = f, same, f
        same.req_ids += [r for r in f.req_ids if r not in same.req_ids]
        same.locs += [loc for loc in f.locs if loc not in same.locs]
        merge_evidence(same, f)
        if _SEVERITY_RANK[f.severity] > _SEVERITY_RANK[same.severity]:
            same.severity = f.severity
    return out


def validate_output(raw: str, ctx: ReviewContext, nodes: dict[str, DocNodeView],
                    chunk: Chunk | None = None, *, defer_merge=False) -> ValidatedReview:
    """按 11.4 校验并整理模型输出。nodes 为本任务的正文节点（loc → 视图，含报价明细表汇总行）。

    chunk 不为 None 时，第 3 条只保留本段内的位置编号。
    """
    allowed = {loc: v for loc, v in nodes.items()
               if v.part == "body" and (chunk is None or loc in chunk.locs)}
    if ctx.delta is not None:  # 增量轮：位置只认本次发送的变化行
        allowed = {loc: v for loc, v in allowed.items() if loc in ctx.delta.locs}
    out = parse_output(raw, DeltaOutput if ctx.delta is not None else ModelOutput)
    sent = {r.id: r for r in ctx.requirements}
    prior: dict[str, tuple[str, str | None]] = {}
    if ctx.delta is not None:  # 没发过的编号丢弃；漏判的由保存时记“仍存在（模型未判断）”
        sent_ids = {p.pid for p in ctx.delta.priors_for(chunk)}
        for item in out.prior:
            pid, status = item.id.strip().upper(), _PRIOR_STATUS.get((item.status or "").strip().lower())
            if pid in sent_ids and status:
                prior[pid] = (status, (item.note or "").strip() or None)
        out = ModelOutput(doc_summary=out.doc_summary, requirement_results=[], findings=out.findings,
                          sanctions=out.sanctions)

    # 第 6 条：每条发送的要求恰好一条结论；未发送的要求编号丢弃；同一要求多条时取 issue > unable > ok > na
    verdicts: dict[str, tuple[str, str | None, str | None]] = {}
    # 编号列表只在本地展开，后续覆盖统计、入库和分段合并仍使用同一结构；兼容旧模型回复。
    rows = out.requirement_results + [
        RequirementResultOut(req_id=req_id, verdict=verdict)
        for verdict in ("ok", "na") for req_id in getattr(out, verdict)
    ]
    for rr in rows:
        req_id = rr.req_id.strip()
        verdict = map_verdict(rr.verdict)
        if req_id not in sent or verdict is None:
            continue
        old = verdicts.get(req_id)
        if old is None or _VERDICT_RANK[verdict] > _VERDICT_RANK[old[0]]:
            verdicts[req_id] = (verdict, rr.note, normalize_unable_reason(verdict, rr.unable_reason))
    results = []
    for req in ctx.requirements:
        returned = req.id in verdicts
        verdict, note, reason = verdicts.get(req.id, ("unable", MISSING_NOTE, "other"))
        results.append(RequirementResultView(req.id, req.source, req.text, req.dimension, verdict, note, returned, reason))

    findings = []
    for f in out.findings:
        locs = list(dict.fromkeys(loc.strip() for loc in f.locs if loc.strip() in allowed))  # 第 3 条
        matched = None if f.missing else _verified_loc(f.quote, locs, nodes, chunk)
        status = "missing" if f.missing else "verified" if matched else "unverified"
        snapshot = original = None
        if matched:
            locs = [matched, *(loc for loc in locs if loc != matched)]
            first = nodes[matched]
            snapshot = with_clause_no(first.text, first.clause_no)
            original = _quote_original(f.quote, first)
        # 汇总行回到表头。
        locs = list(dict.fromkeys(nodes[loc].target_loc or loc for loc in locs))
        findings.append(FindingView(
            title=f.title.strip()[:TITLE_MAX] or "未命名问题",
            category=map_category(f.category), severity=map_severity(f.severity),  # 第 2 条
            req_ids=[r for r in dict.fromkeys(x.strip() for x in f.req_ids) if r in sent],
            locs=locs, missing=f.missing, cite_status=status, quote_model=f.quote, quote_snapshot=snapshot,
            quote_original=original,
            problem=f.problem, impact=f.impact, suggestion=f.suggestion, suggested_text=f.suggested_text,
            basis=f.basis,
            source='template' if f.source=='范本对照' else 'model',
        ))
        bind_refs(findings[-1], f.law_refs, ctx.law_refs)
    sanctions = out.sanctions
    return ValidatedReview(
        doc_summary=out.doc_summary,
        requirement_results=results,
        findings=findings if defer_merge else _merge_duplicates(findings),  # 第 7 条
        sanctions_level=map_sanctions(sanctions.level) if sanctions else None,
        sanctions_reasons=list(sanctions.reasons) if sanctions else [],
        prior=prior,
    )


# ---------------------------------------------------------------- 分段合并（11.5）


@dataclass
class ChunkOutcome:
    chunk: Chunk
    review: ValidatedReview | None  # 失败时为 None
    error: str | None = None  # 失败原因（给用户看的中文，不含原文）
    tokens_in: int = 0  # 失败分段已消耗的 token（成功分段的在 review 中）
    tokens_out: int = 0
    request_parts: list[dict] = field(default_factory=list)


def merge_reviews(ctx: ReviewContext, outcomes: list[ChunkOutcome]) -> ValidatedReview:
    """合并各段结果：结论 issue > unable > ok > na（只看模型给出的结论，都没给出记 unable）；问题按段拼接后再合并重复；
    制裁取最高等级、原因去重；摘要取第一个成功分段。至少要有一个成功分段。"""
    reviews = [o.review for o in outcomes if o.review is not None]
    if not reviews:
        raise ValueError("没有成功的分段")
    results = []
    for req in ctx.requirements:
        best: RequirementResultView | None = None
        for r in reviews:
            rr = next((x for x in r.requirement_results if x.req_id == req.id), None)
            if rr is None or not rr.returned:
                continue
            if best is None or _VERDICT_RANK[rr.verdict] > _VERDICT_RANK[best.verdict]:
                best = rr
        if best is None:
            results.append(RequirementResultView(req.id, req.source, req.text, req.dimension, "unable", MISSING_NOTE,
                                                 False, "other"))
        else:
            results.append(RequirementResultView(req.id, req.source, req.text, req.dimension, best.verdict, best.note,
                                                 unable_reason=normalize_unable_reason(best.verdict, best.unable_reason), restore_call_id=best.restore_call_id))
    levels = [r.sanctions_level for r in reviews if r.sanctions_level is not None]
    level = max(levels, key=lambda v: _SANCTIONS_RANK.get(v, -1)) if levels else None
    reasons = list(dict.fromkeys(x for r in reviews for x in r.sanctions_reasons))
    merged = ValidatedReview(
        doc_summary=reviews[0].doc_summary,
        requirement_results=results,
        findings=_merge_cross_group(_merge_duplicates([f for r in reviews for f in r.findings]), ctx.requirements),
        sanctions_level=level,
        sanctions_reasons=reasons,
    )
    merged.summary_call_id = reviews[0].summary_call_id
    merged.sanctions_call_ids = [list(dict.fromkeys(
        call_id for r in reviews for i, value in enumerate(r.sanctions_reasons)
        if value == reason for call_id in (r.sanctions_call_ids[i] if i < len(r.sanctions_call_ids) else [])))
        for reason in reasons]
    merged.tokens_in = sum(r.tokens_in for r in reviews) + sum(o.tokens_in for o in outcomes if o.review is None)
    merged.tokens_out = sum(r.tokens_out for r in reviews) + sum(o.tokens_out for o in outcomes if o.review is None)
    merged.llm_call_ids = [i for r in reviews for i in r.llm_call_ids]
    merged.prior = {k: v for r in reviews for k, v in r.prior.items()}
    return merged


# ---------------------------------------------------------------- 与数据库、网关的衔接


def load_node_views(db: Session, task_id: uuid.UUID,
                    quote_tables: list[QuoteTable] | tuple = (), *, file_ids=None) -> dict[str, DocNodeView]:
    """本任务正文节点，按文档顺序；另加报价明细表的汇总行（Q-72 ⑥）：

    汇总行按外发时的文字校验引用，原文快照为汇总行文字按对照表还原的结果，入库位置换成表头行第一个单元格。
    """
    from app.redaction.engine import (load_redaction_map, NodeIn, _Span, _ratio_inserts, _main_prefix,
                                      _render, redacted_to_original)
    from app.redaction import detect

    query = select(DocNode).join(TaskFile, TaskFile.id == DocNode.file_id).where(
        DocNode.task_id == task_id, DocNode.part == "body")
    if file_ids is not None:
        query = query.where(DocNode.file_id.in_(file_ids))
    rows = db.scalars(query.order_by(TaskFile.seq, DocNode.ord))
    views = {r.loc: DocNodeView(r.loc, r.redacted_text or "", crypto.decrypt_text(r.text_enc) if r.text_enc else "",
                                r.clause_no, part=r.part) for r in rows}
    originals = [NodeIn(v.loc, v.text, v.clause_no) for v in views.values()]
    by_loc, amount_spans = {}, []
    for item in db.scalars(select(RedactionItem).where(RedactionItem.task_id == task_id)
                          .order_by(RedactionItem.char_start, RedactionItem.id)):
        by_loc.setdefault(item.loc, []).append(item)
    for i, node in enumerate(originals):
        hits = detect.find_amounts(node.text) + detect.find_bare_amounts(node.text)
        for item in by_loc.get(node.loc, ()):
            if item.category == 'AMOUNT':
                h = next((h for h in hits if h.category == 'AMOUNT'
                          and (h.start, h.end) == (item.char_start, item.char_end)), None)
                if h:
                    amount_spans.append(_Span(i, h.start, h.end, h.category, h.key, 'amount', h.currency, h.value))
    inserts = _ratio_inserts(originals, amount_spans, _main_prefix(db, task_id))
    for i, node in enumerate(originals):
        view, items = views[node.loc], by_loc.get(node.loc, [])
        if any(not 0 <= it.char_start < it.char_end <= len(node.text) for it in items):
            continue
        for extra in ([], inserts.get(i, [])):
            if _render(node.text, items, extra) == view.redacted_text:
                view.original_spans = redacted_to_original(node.text, items, extra)
                break
    if quote_tables:
        from app.checks.service import load_inputs, table_notes

        mapping = load_redaction_map(db, task_id)
        notes = table_notes(*load_inputs(db, task_id, file_ids=file_ids))
        for t in quote_tables:
            line = summary_text(t, notes.get(t.loc))
            views[t.loc] = DocNodeView(t.loc, line, restore(line, mapping), None, target_loc=t.first_loc)
    return views


def retry_message(error: OutputError) -> str:
    return f"你上一次的输出有问题：{error}。请重新输出，只输出一个符合规定结构的 JSON 对象，不要输出任何其他文字。"


class FindingStream:
    """增量读取顶层 findings 数组；只交付完整 JSON 项，不读取思考内容。"""
    def __init__(self, emit):
        self.buffer = ""
        self.pos = 0
        self.state = "start"
        self.key = ""
        self.emit = emit
        self.decoder = json.JSONDecoder()

    def feed(self, piece):
        self.buffer += piece
        while True:
            text = self.buffer
            i = self.pos
            while i < len(text) and text[i].isspace():
                i += 1
            if i == len(text):
                self.pos = i
                return
            if self.state == "start" and text[i] == "`" and len(text) - i < 3:
                return
            if self.state == "start" and text[i:i + 3] == "```":
                end = text.find("\n", i)
                if end < 0:
                    return
                i = end + 1
                while i < len(text) and text[i].isspace():
                    i += 1
            if i >= len(text):
                self.pos = i
                return
            if self.state == "start":
                if text[i] != "{":
                    self.state = "done"
                    return
                self.pos, self.state = i + 1, "key"
            elif self.state == "key":
                if text[i] == "}":
                    self.state = "done"
                    return
                try:
                    key, end = self.decoder.raw_decode(text, i)
                except ValueError:
                    return
                if not isinstance(key, str):
                    self.state = "done"
                    return
                self.key, self.pos, self.state = key, end, "colon"
            elif self.state == "colon":
                if text[i] != ":":
                    self.state = "done"
                    return
                self.pos, self.state = i + 1, "value"
            elif self.state == "value":
                if self.key == "findings" and text[i] == "[":
                    self.pos, self.state = i + 1, "item"
                else:
                    try:
                        _, end = self.decoder.raw_decode(text, i)
                    except ValueError:
                        return
                    self.pos, self.state = end, "separator"
            elif self.state == "item":
                if text[i] == "]":
                    self.pos, self.state = i + 1, "separator"
                    continue
                try:
                    value, end = self.decoder.raw_decode(text, i)
                except ValueError:
                    return
                self.pos, self.state = end, "item_separator"
                if isinstance(value, dict):
                    self.emit(value)
            elif self.state in ("separator", "item_separator"):
                if text[i] == ",":
                    self.pos = i + 1
                    self.state = "key" if self.state == "separator" else "item"
                elif text[i] == "]" and self.state == "item_separator":
                    self.pos, self.state = i + 1, "separator"
                else:
                    self.state = "done"
                    return
            else:
                return


def review_once(db: Session, ctx: ReviewContext, *, run: ReviewRun, user_id: uuid.UUID,
                chunk: Chunk | None = None, nodes: dict[str, DocNodeView] | None = None, on_send=None,
                on_delta=None, on_finding=None, on_reset=None, on_admitted=None) -> ValidatedReview:
    """调用模型并校验；输出无法解析或不符合结构时重试 1 次，仍失败抛出 OutputError。网关错误（GatewayError）原样抛出。

    chunk 为分段审核的一段（只有 1 段时传 None，消息与 M2 相同）；nodes 可由调用方预先加载，分段时各段共用。
    """
    messages = build_messages(ctx, chunk)
    if nodes is None:
        nodes = load_node_views(db, ctx.task.id, ctx.quote_tables, file_ids=ctx.file_ids)
    tokens_in = tokens_out = 0
    call_ids: list[int] = []
    stream = None

    def checked_review(raw):
        # 单段内也可能有多条相似意见。先核对，再合并，否则保留下来的文字会覆盖另一条矛盾证据。
        review = validate_output(raw, ctx, nodes, chunk, defer_merge=True)
        verify_findings(db, review.findings)
        review.findings = _merge_duplicates(review.findings)
        return review

    def reset_stream():
        nonlocal stream
        if on_reset is not None:
            on_reset()
        stream = FindingStream(emit_finding)

    def emit_finding(item):
        try:
            raw = json.dumps({"requirement_results": [], "findings": [item]}, ensure_ascii=False)
            review = checked_review(raw)
        except OutputError:
            return
        if review.findings:
            on_finding(review.findings[0])

    def feed_stream(piece):
        if stream is not None:
            stream.feed(piece)

    for attempt in range(2):
        stream_args = {"on_content": feed_stream, "on_attempt": reset_stream} if on_finding is not None else {}
        result = call_model(db, model_id=run.model_id, purpose="review", messages=messages, user_id=user_id, task_id=ctx.task.id,
                            task_title=ctx.task.title, run_id=run.id, on_send=on_send, on_delta=on_delta,
                            on_admitted=on_admitted, **stream_args)
        tokens_in += result.tokens_in
        tokens_out += result.tokens_out
        call_ids.append(result.llm_call_id)
        try:
            review = checked_review(result.content)
        except OutputError as exc:
            if attempt == 1:
                exc.tokens_in, exc.tokens_out, exc.llm_call_ids = tokens_in, tokens_out, call_ids
                raise
            messages = messages + [{"role": "assistant", "content": result.content},
                                   {"role": "user", "content": retry_message(exc)}]
            continue
        review.summary_call_id = result.llm_call_id
        review.sanctions_call_ids = [[result.llm_call_id] for _ in review.sanctions_reasons]
        for rr in review.requirement_results:
            rr.restore_call_id = result.llm_call_id
        for finding in review.findings:
            finding.restore_call_id = result.llm_call_id
        review.tokens_in, review.tokens_out, review.llm_call_ids = tokens_in, tokens_out, call_ids
        return review
    raise AssertionError("unreachable")
