"""出口复检（SPEC 9.8，open_questions Q-19，设计 docs/design/M2.md 第六节）。

模型网关在每次发送前，对最终请求的全部文本调用 recheck()：
1. 本任务对照表中的全部真实值、启用中的已记住名称和自定义敏感词，任何一个出现即拦截；
2. 用 9.3 第 4、5 步的正则重新扫描，命中未替换的电话、邮箱、账号、证件号、带币种的金额即拦截。

拦截原因只有类别和位置，不含真实值；本模块不写日志。

数字类真实值（Q-19）：前后都不是数字时才算出现；6 位以下的短数字还要紧挨着币种或“元”等单位才算，
避免“数量 100 MT”被金额 100 误拦。长数字（账号、电话等）去掉空格和短横线后再比较一次，防止换了写法漏过。
同一数值换了千分位写法（“USD 400000”对“400,000.00”）且带币种时，按数值相等拦截。
"""
import hashlib
import hmac
import json
import re
import uuid
import unicodedata
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import DocNode, RedactionExclusion, RedactionItem, RedactionTerm, ReviewRun, Task
from app.redaction import detect
from app.redaction.normalize import normalize_with_map, normalize_value
from app.redaction.parties import name_pattern, single_english_word
from app.security import crypto

# 发送前复检单点局部放行的默认同轮重试有效期（Q08 / P1-04）
SPOT_GRANT_TTL = timedelta(hours=2)
_SPOT_PREFIX = "__SPOT__:"
_LINE_LOC_PREFIX = re.compile(r"^\[([^\]]+)\] ")
_DOCX_LINE_SUFFIX = re.compile(r" 【第 \d+ 行第 \d+ 列(?:；[^】]*)?】$")
_LINE_BREAKS_RE = re.compile(r"\s*[\r\n]+\s*")


def spot_content_hash(*, loc: str, file_id: str | None, original_text: str,
                      char_start: int, char_end: int, category: str) -> str:
    """节点原文 + 位置 + 片段 + 类别的带密钥指纹，不落明文。文档或分段变化后立即失配。"""
    payload = json.dumps(
        [loc, file_id or "", char_start, char_end, category, original_text, original_text[char_start:char_end]],
        ensure_ascii=False,
    ).encode("utf-8")
    return hmac.digest(crypto.get_master_key(), payload, "sha256").hex()


def spot_raw_hash(text: str) -> str:
    """节点脱敏稿原文的带密钥短指纹。"""
    return hmac.digest(crypto.get_master_key(), text.encode("utf-8"), "sha256").hex()[:32]


def spot_line_hash(body: str) -> str:
    """节点行正文（折叠换行、转义标签后）的带密钥短指纹。"""
    from app.redaction.outbound import escape_document_tags

    normalized = escape_document_tags(_LINE_BREAKS_RE.sub(" ", body.strip()))
    return hmac.digest(crypto.get_master_key(), normalized.encode("utf-8"), "sha256").hex()[:32]


class SpotGrant(str):
    """发送前确认的单点局部放行令牌（继承 str 以透明兼容 review_fingerprint，字符串值不含任何原文）。"""

    grant_id: str
    loc: str
    category: str
    redacted_start: int
    redacted_end: int
    outbound_start: int | None
    outbound_end: int | None
    raw_hash: str
    line_hash: str
    key_digest: str
    bound_run_id: uuid.UUID | None

    def __new__(cls, *, grant_id: str, loc: str, category: str, redacted_start: int, redacted_end: int,
                outbound_start: int | None, outbound_end: int | None, raw_hash: str, line_hash: str,
                key_digest: str, bound_run_id: uuid.UUID | None = None):
        token = (f"{_SPOT_PREFIX}{grant_id}:{loc}:{category}:{redacted_start}:{redacted_end}:"
                 f"{outbound_start}:{outbound_end}:{raw_hash}:{line_hash}:{key_digest}")
        obj = super().__new__(cls, token)
        obj.grant_id = grant_id
        obj.loc = loc
        obj.category = category
        obj.redacted_start = redacted_start
        obj.redacted_end = redacted_end
        obj.outbound_start = outbound_start
        obj.outbound_end = outbound_end
        obj.raw_hash = raw_hash
        obj.line_hash = line_hash
        obj.key_digest = key_digest
        obj.bound_run_id = bound_run_id
        return obj

_RESCAN_CATEGORIES = {"PHONE", "EMAIL", "ACCOUNT", "IDNO", "SWIFT", "URL", "IM", "POSTCODE", "REFNO"}
_NUMERIC_VALUE = re.compile(r"^[+\d][\d\s,.\-]*$")
_AMOUNT_VALUE = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$|^\d+(?:\.\d+)?$")
# 数字前不能是下划线：代号“[金额_10]”的序号不是数字类真实值
_NUMBER_IN_TEXT = re.compile(r"(?<![\d._])(?<!\d,)(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\d])")
# 币种与数字之间可隔一个填空括号：“人民币【123456】元”（Q-134 ①，与 detect.FILL_OPEN / FILL_CLOSE 相同）
_CURRENCY_BEFORE = re.compile(
    r"(?:US\$|HK\$|RMB|CNY|USD|EUR|JPY|GBP|HKD|AED|SAR|TRY|INR|AUD|CAD|CHF|SGD|KRW|RUB|人民币|美元|欧元|[¥￥$€£])\s?"
    r"(?:[【［\[〖][ \t]*)?$",
    re.IGNORECASE,
)
_CURRENCY_AFTER = re.compile(
    r"^(?:[ \t]*[】］\]〗])?\s?(?:万美元|万元|亿元|美元|欧元|英镑|日元|港元|港币|元|RMB|CNY|USD|EUR|JPY|GBP|HKD|AED|SAR|TRY|INR|AUD|CAD|CHF|SGD|KRW|RUB)"
    r"(?![A-Za-z])",
    re.IGNORECASE,
)
_SHORT_DIGITS = 6  # 少于 6 位数字的数字类真实值，须带币种或单位才算出现
_LONG_DIGITS = 8  # 至少 8 位数字的数字类真实值，去掉分隔符后也比较
_BIG_AMOUNT = Decimal(10000)  # 不小于此数值的金额真实值，不论是否带币种都按数值比对（Q-134 ③）


@dataclass(frozen=True)
class BlockReason:
    category: str  # MAP / TERM / PHONE / EMAIL / ACCOUNT / IDNO / AMOUNT
    position: int  # 在被检查文本中的字符位置，不记真实值
    end: int = field(default=-1, compare=False)  # 命中结束位置，供本机定位预览（V31-U5F-02）
    # 对照表 / 词条命中的区间边界可确认：可直接按 [position, end) 自动替换。宽松命中（长数字嵌在更长的数字串里、
    # 紧凑比对跨行或贴着字母数字、只覆盖某个原字符归一化展开的一部分）照常拦截，但不自动改写正文（V35-B-02）
    exact: bool = field(default=True, compare=False)
    # 仅规则集合和随机行编号，不携带词、词摘要、其他任务或记录人。
    rule_refs: tuple[str, ...] = field(default=(), compare=False)


@dataclass
class RecheckContext:
    real_values: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    placeholders: list[str] = field(default_factory=list)  # 本任务对照表中的代号原文（Q-134 ②）
    kept: list[str] = field(default_factory=list)  # 本任务用户明确保留 / 撤销的原文，只豁免重扫（V31Q-51）

    term_refs: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)

    def __repr__(self) -> str:  # 防止真实值被意外打印进日志
        return f"RecheckContext(real_values={len(self.real_values)}, terms={len(self.terms)})"


def _mask_placeholders(text: str, placeholders: Iterable[str], *, mask: str = '\x00') -> str:
    """把代号原文换成等长的不可匹配字符，位置不变。只用于对照表真实值和词条的比对：
    代号“[电话]”中的“电话”二字不是外发的真实值（B-04）。格式化信息与金额的重扫仍在原文上做。"""
    pattern = _codes_pattern(tuple(sorted({p for p in placeholders if p}, key=lambda p: (-len(p), p))))
    return pattern.sub(lambda m: mask * len(m.group()), text) if pattern else text


@lru_cache(maxsize=32)
def _codes_pattern(codes: tuple[str, ...]) -> re.Pattern | None:
    """一次遮盖全部代号（长的优先）。代号带方括号、互不重叠，与逐个替换结果相同；
    长文档逐段复检时不再按代号数逐个扫全文（V31-U5F-03）。"""
    return re.compile('|'.join(map(re.escape, codes))) if codes else None


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def _decimal(s: str) -> Decimal | None:
    try:
        return Decimal(s.replace(",", ""))
    except InvalidOperation:
        return None


def _has_currency(text: str, start: int, end: int) -> bool:
    return bool(_CURRENCY_BEFORE.search(text[max(0, start - 10):start]) or _CURRENCY_AFTER.match(text[end:end + 10]))


def _digit_bounded(text: str, start: int, end: int) -> bool:
    """前后都不是数字（也不是紧接数字的千分位或小数点）；前面是下划线时是代号序号（“[金额_10]”），不算。"""
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    if before.isdigit() or after.isdigit() or before == "_":
        return False
    if before in ",." and start > 1 and text[start - 2].isdigit():
        return False
    if after in ",." and end + 1 < len(text) and text[end + 1].isdigit():
        return False
    return True


def _numeric_spans(text: str, value: str) -> list[tuple[int, int, bool]]:
    out = []
    n_digits = len(_digits(value))
    for start in _find_all(text, value):
        end = start + len(value)
        if _digit_bounded(text, start, end) and (n_digits >= _SHORT_DIGITS or _has_currency(text, start, end)):
            out.append((start, end, True))
    if n_digits >= _LONG_DIGITS:
        compact = _digits(value)
        # 文本中的数字串（允许空格、短横线分隔）去掉分隔符后与真实值相同；区间只取对上的那几位数字。
        # 前后紧挨着数字（“9123456780”含“12345678”）时照常拦截，但不能确认是同一个号码，不自动替换（V35-B-02）
        for digits, positions in _digit_runs(text):
            for at in _find_all(digits, compact):
                start, end = positions[at], positions[at + len(compact) - 1] + 1
                out.append((start, end, not (start > 0 and text[start - 1].isdigit())
                            and not (end < len(text) and text[end].isdigit())))
    if _AMOUNT_VALUE.match(value):
        target = _decimal(value)
        # 数值 ≥ 10000 的金额：换了千分位、小数位写法也拦截，不要求带币种（Q-134 ③，宁可误拦）。
        # 小于 10000 的（含带小数的单价）仍须带币种：条款编号“1.8”“2.3”与单价同值时会拦死且用户无法处理（R1-03 实测）
        any_form = target is not None and target >= _BIG_AMOUNT
        for start, end, number in _numbers(text):
            if number == target and (any_form or _has_currency(text, start, end)):
                out.append((start, end, True))
    return out


@lru_cache(maxsize=8)
def _digit_runs(text: str) -> tuple[tuple[str, list[int]], ...]:
    """文本中的数字串（允许空格、短横线分隔）：（去掉分隔符的数字, 各位数字的下标）。逐段复检时数字类值
    每段都要比对，同一段只切一次（V35-B-02）。只在进程内缓存最近几份。"""
    out = []
    for m in re.finditer(r"(?<!\d)\d[\d \-]*\d(?!\d)", text):
        positions = [i for i in range(m.start(), m.end()) if text[i].isdigit()]
        out.append((''.join(text[i] for i in positions), positions))
    return tuple(out)


@lru_cache(maxsize=8)
def _numbers(text: str) -> tuple[tuple[int, int, Decimal | None], ...]:
    """文本中全部数字及其数值。每个金额真实值都要与全文数字比对，只解析一次（V31-U5F-01）。
    只在进程内按文本缓存最近几份，不写日志、不持久化。"""
    return tuple((m.start(1), m.end(1), _decimal(m.group(1))) for m in _NUMBER_IN_TEXT.finditer(text))


@lru_cache(maxsize=16384)
def _text_pattern(value: str) -> re.Pattern:
    # 全大写的短英文简称、单个英文单词（V2Q-173）区分大小写，与脱敏时一致；其余英文不区分大小写、忽略多余空格。
    # 按值缓存：保护项上千时 re 自带的 512 项缓存被挤掉，每段每值都要重新编译（V35-B-02）
    short_caps = value.isascii() and value.isupper() and len(value) <= 6
    return name_pattern(value, case_sensitive=short_caps or single_english_word(value))


def _value_spans(text: str, value: str) -> list[tuple[int, int, bool]]:
    """真实值 / 词条在文本中的命中区间（起点, 终点, 边界可确认）。"""
    value = value.strip()
    if len(value) < 2:
        return []
    if _NUMERIC_VALUE.match(value):
        return _numeric_spans(text, value)
    return [(*m.span(), True) for m in _text_pattern(value).finditer(text)]


def _value_positions(text: str, value: str) -> list[int]:
    return [start for start, _end, _exact in _value_spans(text, value)]


_INVISIBLE_TAG = re.compile('[\U000E0000-\U000E007F]')


def recheck(text: str, *, real_values: Iterable[str], terms: Iterable[str], kept: Iterable[str] = (),
            placeholders: Iterable[str] = (), term_refs: dict[str, tuple[str, ...]] | None = None,
            loc: str | None = None, spans=None) -> list[BlockReason]:
    """返回全部拦截原因（按位置排序、去重）；空列表表示可以发送。

    placeholders 为本任务对照表中的代号原文：比对真实值、词条前先遮盖（只遮盖这些确切的代号，默认不遮盖）。"""
    codes = list(placeholders)
    spot_grants: list[SpotGrant] = []
    kept_keys: set[str] = set()
    for item in kept:
        if isinstance(item, SpotGrant):
            spot_grants.append(item)
        elif isinstance(item, str) and not item.startswith(_SPOT_PREFIX):
            key = _kept_key(item)
            if key:
                kept_keys.add(key)
    normalized = _normalized(text, False)
    preserving = _normalized(text, True)
    reasons = _value_reasons(text, normalized, preserving, codes, [
        (c, v) for c, vs in (('MAP', real_values), ('TERM', terms)) for v in dict.fromkeys(vs)], term_refs=term_refs)
    reasons.update(_allowed(_rescan_hits(text, preserving, _contextual(text, preserving), codes), kept_keys,
                            spot_grants=spot_grants, text=text, loc=loc, spans=spans))
    return sorted(reasons, key=lambda r: (r.position, r.category))


def _value_reasons(text, normalized, preserving, codes, values, normalized_codes=None, *, term_refs=None) -> set[BlockReason]:
    """不可见字符，以及对照表真实值 / 词条的命中。end 为原文中的终点；同一位置同类多个值命中时优先取边界可确认的、
    其中最长的。片段闭合与脱敏闭环只按 exact 的区间替换，不必再扫一遍（V35-B-02）。"""
    reasons = {BlockReason('INVISIBLE', m.start(), m.end()) for m in _INVISIBLE_TAG.finditer(text)}
    if values:
        lower, upper = normalized_codes or ([normalize_value(p) for p in codes],
                                            [normalize_value(p, preserve_case=True) for p in codes])
        masked = _mask_placeholders(normalized.text, lower)
        preserving_masked = _mask_placeholders(preserving.text, upper)
        original_masked = _mask_placeholders(text, codes)
        ends: dict[tuple[str, int], tuple[bool, int]] = {}
        refs: dict[tuple[str, int], set[str]] = {}
        for category, value in values:
            for start, end, exact in _match_spans(value, original_masked, normalized, masked, preserving,
                                                  preserving_masked):
                if category == 'TERM' and term_refs and value in term_refs:
                    refs.setdefault((category, start), set()).update(term_refs[value])
                if ends.get((category, start), (False, -1)) < (exact, end):
                    ends[(category, start)] = (exact, end)
        reasons.update(BlockReason(category, start, end, exact, tuple(sorted(refs.get((category, start), ()))))
                       for (category, start), (exact, end) in ends.items())
    return reasons


def _contextual(text: str, preserving) -> str:
    # ASCII 称谓 / 标签不能被 I→l 变成新的单词；完整归一化扫描仍保留，另补语境稳定的扫描。
    return ''.join(_context_char(text[preserving.index_map[i]], c) for i, c in enumerate(preserving.text))


def _rescan_hits(text: str, preserving, contextual: str, codes: list[str]) -> tuple[tuple, ...]:
    """原文、归一化文本分别重扫格式化信息、金额、人名与地址，按生成顺序返回
    (类别, 原文起点, 原文终点, 保留键)；保留键为 None 的（金额）不受保留项豁免。"""
    hits = []
    for scanned, indices, view in ((text, range(len(text)), text), (preserving.text, preserving.index_map, contextual)):
        for candidate in dict.fromkeys((scanned, view)):
            for hit in detect.find_formatted(candidate):
                if hit.category in _RESCAN_CATEGORIES:
                    hits.append((hit.category, indices[hit.start], indices[hit.end - 1] + 1,
                                 _kept_key(candidate[hit.start:hit.end])))
        # 金额扫语境视图：中文数字保持原样，与脱敏识别看到的一致（“一块”“一元化”不会被归一成“1块”“1元化”，V31-U5F-02）。
        for hit in detect.find_amounts(view):
            hits.append(('AMOUNT', indices[hit.start], indices[hit.end - 1] + 1, None))
        # 人名语境中的“第二张工作表”不能因“二→2”凭空产生“张工”；姓名中的“一、三”等仍是汉字。
        people_text = _mask_code_syntax(_mask_placeholders(view, codes, mask='\n'))
        for finder in (detect.find_persons, detect.find_addresses):
            for hit in finder(people_text):
                surface = people_text[hit.start:hit.end]
                if finder is detect.find_addresses and _place_only(surface):
                    continue  # 与脱敏相同：只有国家、城市或港口名称的地址保留（V31-U5F-02）
                hits.append((hit.category, indices[hit.start], indices[hit.end - 1] + 1, _kept_key(surface)))
    # 独立长数字兜底重扫（P1-01）：拦截未替换、非日期、非标准/普通术语、非 HS 码、非数量、非金额的高风险 8+ 位长数字；
    # 携带保留键以支持用户在确认页明确保留。
    from app.redaction import suspects as S
    digit_masked = S._mask(
        _mask_code_syntax(_mask_placeholders(text, codes, mask='\n')),
        [*S.plain_content_spans(text), *((h[1], h[2]) for h in hits)],
    )
    for cand in S._long_digit_candidates(digit_masked, context=text):
        surface = text[cand.start:cand.end]
        hits.append(('REFNO', cand.start, cand.end, _kept_key(surface)))
    # 证书编号等标签会把后面的 [[ID_7]] 再识别成编号。只排除完全落在已登记代号
    # 内部的命中；跨出代号或代号外的真实信息、未登记的写法仍按原规则复检。
    pattern = _codes_pattern(tuple(sorted(set(codes), key=lambda c: (-len(c), c))))
    spans = [m.span() for m in pattern.finditer(text)] if pattern else []
    return tuple(hit for hit in hits if not any(start <= hit[1] and hit[2] <= end for start, end in spans))


def _spot_matched(category: str, start: int, end: int, key: str, spot_grants: Sequence[SpotGrant], *,
                  text: str, loc: str | None, spans) -> bool:
    """严格核对单点局部放行许可：必须同时对齐节点、字符范围、类别、内容指纹与命中键；无法对齐一律拦截。"""
    if not spot_grants or not text:
        return False
    key_digest = _digest(key).hex()
    # OUT 仅来自本机生成的外发全文首行，或实际请求标明的主体说明。不能按消息中的标题找位置。
    source = next((s for s in reversed(spans) if s.start <= start < end <= s.end), None) if spans else None
    if source is not None and source.section == "parties":
        loc = "OUT"
        text = text[source.start:source.end]
        start, end = start - source.start, end - source.start
    elif loc == "OUT":
        head_end = text.find("\n")
        if text.startswith("【主体说明】") and (head_end < 0 or end <= head_end):
            text = text[:head_end] if head_end >= 0 else text
        else:
            loc = None  # 其余行仍按各自的 [loc] 检查
    # 1. 原样保留的主体说明或逐段检查的节点
    if loc is not None:
        raw_hash = spot_raw_hash(text)
        return any(
            g.loc == loc and g.category == category and g.redacted_start == start and g.redacted_end == end
            and g.raw_hash == raw_hash and g.key_digest == key_digest
            for g in spot_grants
        )
    # 2. 实际发送网关传入了精确的 SourceSpan 列表（ReviewMessages.spans）
    if spans:
        if source is None or source.section != "document" or not source.loc or source.text_start is None:
            return False
        local_start = source.text_start + (start - source.start)
        local_end = source.text_start + (end - source.start)
        line_hash = spot_line_hash(text[source.start:source.end])
        return any(
            g.loc == source.loc and g.category == category
            and g.redacted_start == local_start and g.redacted_end == local_end
            and g.line_hash == line_hash and g.key_digest == key_digest
            for g in spot_grants
        )
    # 3. 完整外发文本（如 review/service.py 提交复检）：按行首 [loc] 精确对齐单行正文与偏移
    if "\n" in text[start:end] or "\r" in text[start:end]:
        return False
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line = text[line_start:line_end if line_end >= 0 else len(text)]
    match = _LINE_LOC_PREFIX.match(line)
    if not match:
        return False
    line_loc = match.group(1)
    prefix_len = match.end()
    rel_start = start - line_start - prefix_len
    rel_end = end - line_start - prefix_len
    if rel_start < 0:
        return False
    body = line[prefix_len:]
    suffix = _DOCX_LINE_SUFFIX.search(body)
    if suffix:
        if rel_end > suffix.start():
            return False
        body = body[:suffix.start()]
    body_hash = spot_line_hash(body)
    return any(
        g.loc == line_loc and g.category == category
        and g.outbound_start is not None and g.outbound_end is not None
        and g.outbound_start == rel_start and g.outbound_end == rel_end
        and g.line_hash == body_hash and g.key_digest == key_digest
        for g in spot_grants
    )


def _allowed(hits, kept_keys, *, spot_grants=(), text: str = "", loc: str | None = None, spans=None) -> set[BlockReason]:
    """用户在本任务明确保留的整段原文或已对齐的单点局部许可不由重扫拦截；对照表与词条比对不豁免。"""
    reasons: set[BlockReason] = set()
    for category, start, end, key in hits:
        if key is None:
            reasons.add(BlockReason(category, start, end))
            continue
        if key in kept_keys:
            continue
        if spot_grants and _spot_matched(category, start, end, key, spot_grants, text=text, loc=loc, spans=spans):
            continue
        reasons.add(BlockReason(category, start, end))
    return reasons


_SEP, _SEP2, _SEP3 = '\x00', '\x01', '\x02'
_SEGMENT_CACHE: 'OrderedDict[bytes | tuple, tuple]' = OrderedDict()
_SEGMENT_CACHE_MAX = 50000


@lru_cache(maxsize=32768)
def _segment_view(text: str):
    normalized, preserving = _normalized(text, False), _normalized(text, True)
    return normalized, preserving, _skeleton(text), _contextual(text, preserving)


def _digest(value: str) -> bytes:
    return hashlib.blake2b(value.encode(), digest_size=16).digest()


def _numeric_like(value: str) -> bool:
    return any(_NUMERIC_VALUE.match(v) for v in (value, normalize_value(value), normalize_value(value, preserve_case=True)))


class SegmentChecker:
    """脱敏自检闭环的逐段复检（V31-U5F-02、03）：每段结论与 recheck(段文字, …) 相同。

    一轮之内真实值、词条、代号、保留项只预处理一次。每段只比对可能命中本段的值：非数字的值骨架不在本段骨架中时
    任何通路都不会命中（同 present_values），数字类值一律比对。比对与重扫命中按“段文字 + 段内出现的代号 +
    可能命中的值”的摘要缓存在进程内，只存类别、位置与保留键摘要，不存原文；决定一个不确定项后整份重算时，
    没变的段直接复用（V31-U5F-03 续）。网关发送前的复检不走这里。"""

    def __init__(self, *, real_values: Iterable[str], terms: Iterable[str], placeholders: Iterable[str],
                 kept: Iterable[str]):
        self.codes = list(placeholders)
        self.lower = [normalize_value(p) for p in self.codes]
        self.upper = [normalize_value(p, preserve_case=True) for p in self.codes]
        self.kept = {_digest(k) for item in kept if not isinstance(item, SpotGrant)
                     and isinstance(item, str) and not item.startswith(_SPOT_PREFIX) and (k := _kept_key(item))}
        self.values = [(c, v, _skeleton(v.strip()), _numeric_like(v.strip()))
                       for c, vs in (('MAP', real_values), ('TERM', terms)) for v in dict.fromkeys(vs)]
        # 整轮指纹：同一组代号与值下段文字相同即可直接复用，不再逐段计算段内代号与可能命中的值
        self.fingerprint = hashlib.sha256(_SEP.join([_SEP2.join(self.codes), _SEP2.join(
            c + _SEP3 + v for c, v, _s, _n in self.values)]).encode()).digest()

    def __call__(self, text: str) -> list[BlockReason]:
        whole = (self.fingerprint, text)
        hit = _SEGMENT_CACHE.get(whole)
        if hit is None:
            hit = self._segment(text)
            _SEGMENT_CACHE[whole] = hit
            if len(_SEGMENT_CACHE) > _SEGMENT_CACHE_MAX:
                _SEGMENT_CACHE.popitem(last=False)
        reasons = set(hit[0])
        reasons.update(_allowed(hit[1], self.kept))
        return sorted(reasons, key=lambda r: (r.position, r.category))

    def _segment(self, text: str) -> tuple:
        normalized, preserving, skeleton, contextual = _segment_view(text)
        present = [i for i, (c, lo, up) in enumerate(zip(self.codes, self.lower, self.upper))
                   if c in text or c in contextual or lo in normalized.text or up in preserving.text]
        values = [(c, v) for c, v, skel, numeric in self.values if numeric or not skel or skel in skeleton]
        key = hashlib.sha256('\x00'.join([text, '\x01'.join(self.codes[i] for i in present),
                                           '\x01'.join(f'{c}\x02{v}' for c, v in values)]).encode()).digest()
        hit = _SEGMENT_CACHE.get(key)
        if hit is None:
            codes = [self.codes[i] for i in present]
            reasons = _value_reasons(text, normalized, preserving, codes, values,
                                     ([self.lower[i] for i in present], [self.upper[i] for i in present]))
            hits = tuple((c, s, e, None if k is None else _digest(k))
                         for c, s, e, k in _rescan_hits(text, preserving, contextual, codes))
            hit = (tuple(sorted(reasons, key=lambda r: (r.position, r.category))), hits)
            _SEGMENT_CACHE[key] = hit
            if len(_SEGMENT_CACHE) > _SEGMENT_CACHE_MAX:
                _SEGMENT_CACHE.popitem(last=False)
        else:
            _SEGMENT_CACHE.move_to_end(key)
        return hit


# 预筛用的“骨架”：归一化后去掉空白与 - . ,，再做 OCR 折叠。三条比对通路（原文、归一化的名称正则，去分隔符的紧凑比对）
# 命中时，值的骨架一定是文本骨架的子串，所以骨架不在全文中的值在任何一段都不会命中。
_SKELETON_DROP = re.compile(r"[\s\-.,]")
_OCR_FOLD = str.maketrans({'o': '0', 'l': '1', 'i': '1', '|': '1', 's': '5', 'b': '8'})


@lru_cache(maxsize=32768)
def _skeleton(text: str) -> str:
    return _SKELETON_DROP.sub('', _normalized(text, False).text).translate(_OCR_FOLD)


@lru_cache(maxsize=32768)
def _normalized(text: str, preserve_case: bool):
    """复检对象与脱敏等价写法传播所用段文字的归一化结果。逐段、逐轮重算时同一段文字反复出现，按文本缓存；
    只在进程内、有上限，不写日志、不持久化。返回值只读。"""
    return normalize_with_map(text, preserve_case=preserve_case)


def present_values(values: Iterable[str], texts: Iterable[str]) -> list[str]:
    """逐段复检前的全文预筛（V31-U5F-03）：去掉在全部文本中都不可能命中的真实值 / 词条，结果只少筛不多筛。
    数字类值有千分位、小数位与按数值比对的写法，一律保留；网关发送前的复检仍用完整列表。"""
    doc = '\x01'.join(_skeleton(t) for t in texts)
    out = []
    for value in dict.fromkeys(values):
        stripped = value.strip()
        skeleton = _skeleton(stripped)
        if _NUMERIC_VALUE.match(stripped) or not skeleton or skeleton in doc:
            out.append(value)
    return out


def _place_only(surface: str) -> bool:
    """地址命中去掉已遮盖的代号后，剩下的每段都只是国家、城市或港口名称（与 engine 识别地址时的判断相同）。"""
    from app.redaction.engine import _ADDRESS_EDGE, _WORD_CHAR, _is_place
    pieces = [piece.strip(_ADDRESS_EDGE) for piece in surface.splitlines()]
    return all(not _WORD_CHAR.search(piece) or _is_place(piece) for piece in pieces)


def _back(view, start: int, end: int, exact: bool = True) -> tuple[int, int, bool]:
    """归一化视图的区间投影回原文。起止落在同一原字符的归一化展开内部（“12M”只对上“12㎒”展开的“12MHz”的前缀，
    “会社”只对上“㍿”展开的后半）时，投影会扩到整个原字符，记为宽松命中。"""
    index = view.index_map
    aligned = (start == 0 or index[start - 1] != index[start]) and (end >= len(index) or index[end] != index[end - 1])
    return index[start], index[end - 1] + 1, exact and aligned


def _find_all(text: str, value: str) -> list[int]:
    """与 re.finditer(re.escape(value), text) 的起点相同（不重叠、从左到右），用 str.find。"""
    out, i = [], text.find(value)
    while i >= 0:
        out.append(i)
        i = text.find(value, i + len(value))
    return out


_NOT_LITERAL = re.compile(r"[\s.,A-Za-z0-9]")


@lru_cache(maxsize=16384)
def _literal_forms(value: str) -> tuple[str, str] | None:
    """常规中文词条（无空白、句点逗号、英文字母与数字，归一化后也没有）：原文、归一化两条通路的名称正则
    退化为字面查找，紧凑通路必不命中。返回（原文写法, 归一化写法）；其余值仍走正则通路（V35-B-02）。"""
    raw, norm = value.strip(), normalize_value(value).strip()
    for form in (raw, norm):
        if len(form) < 2 or _NUMERIC_VALUE.match(form) or _NOT_LITERAL.search(form):
            return None
    if _compact_target(normalize_value(value, preserve_case=True)) is not None:
        return None
    return raw, norm


def _match_spans(value, original_masked, normalized, masked, preserving, preserving_masked
                 ) -> set[tuple[int, int, bool]]:
    """对照表真实值 / 词条在原文中的命中区间（起, 止, 边界可确认），原文、归一化、紧凑三条通路，后两条经 index_map
    投影回原文。"""
    literal = _literal_forms(value)
    if literal is not None:
        raw, norm = literal
        out = {(p, p + len(raw), True) for p in _find_all(original_masked, raw)}
        out.update(_back(normalized, p, p + len(norm)) for p in _find_all(masked, norm))
        return out
    # Unicode 的 ASCII I→l 等映射会使原有英文大小写比较失配；保留原文通路，只增不减。
    out = set(_value_spans(original_masked, value))
    sensitive = single_english_word(value) or value.isascii() and value.isupper() and len(value) <= 6
    view, compared = (preserving, preserving_masked) if sensitive else (normalized, masked)
    out.update(_back(view, *span) for span in _value_spans(compared, normalize_value(value, preserve_case=sensitive)))
    out.update(_back(preserving, *span)
               for span in _compact_spans(preserving_masked, normalize_value(value, preserve_case=True)))
    return out


def matching_terms(text: str, terms: Iterable[str]) -> list[str]:
    """出口复检的词条比对规则，只返回命中的词条（管理员提醒用；不做格式化信息与人名重扫）。"""
    normalized = normalize_with_map(text)
    preserving = normalize_with_map(text, preserve_case=True)
    return [value for value in dict.fromkeys(terms)
            if _match_spans(value, text, normalized, normalized.text, preserving, preserving.text)]


def _kept_key(value: str) -> str:
    return re.sub(r'[\s\-]', '', normalize_value(value, preserve_case=True)).upper()


def _context_char(original: str, normalized: str) -> str:
    ch = unicodedata.normalize('NFKC', original)
    return ch if len(ch) == 1 and (ch in '〇零一二三四五六七八九' or ch.isascii() and ch.isalpha()) else normalized


def _mask_code_syntax(text: str) -> str:
    """只遮盖合法代号，普通方括号内的真实值仍接受重扫。"""
    from app.redaction.restore import _identity
    from app.redaction.placeholders import NEUTRAL
    def mask(match):
        raw = match.group()
        identity = _identity(raw)
        if identity and identity[1].startswith('地址') and ':' in identity[1]:  # 含 [地址_1：国家]（V36-R-02）
            country = raw[1:-1].split('：' if '：' in raw else ':', 1)[-1]
            if detect.find_country(country) != country and country != '国家未知':
                identity = None
        return '\n' * len(raw) if NEUTRAL.fullmatch(raw) or identity else raw
    return re.sub(r'\[\[(?:OUR|[A-Z]+_\d+)\]\]|[\[［【][^\[\]［］【】\r\n]+[\]］】]', mask, text)


@lru_cache(maxsize=16384)
def _compact_target(value: str) -> str | None:
    target = re.sub(r'[\s-]', '', value).upper()
    if (len(target) < 3 or not target.isascii() or not target.isalnum()
            or not (any(c.isdigit() for c in target) or detect.validators.bic(target))):
        return None
    # 短纯数字仍按原币种 / 数字边界规则处理，不能把代号序号或期限拦下。
    if target.isdigit() and len(target) < _LONG_DIGITS:
        return None
    return target


_OCR_DIGITS = str.maketrans({'O': '0', 'L': '1', 'I': '1', '|': '1', 'S': '5', 'B': '8'})


@lru_cache(maxsize=8)
def _alnum_runs(text: str) -> tuple[tuple[str, str | None, list[int]], ...]:
    """文本中的字母数字串（允许空白、短横线分隔）：（紧凑大写, 数字过半时的 OCR 折叠写法, 各字符下标）。
    同一段只切一次（V35-B-02）。"""
    out = []
    for match in re.finditer(r'[A-Za-z0-9|]+(?:[\s-]+[A-Za-z0-9|]+)*', text):
        positions = [i for i in range(match.start(), match.end()) if not text[i].isspace() and text[i] != '-']
        compact = ''.join(text[i] for i in positions).upper()
        folded = compact.translate(_OCR_DIGITS) if sum(c.isdigit() for c in compact) > len(compact) / 2 else None
        out.append((compact, folded, positions))
    return tuple(out)


_ALNUM = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789')


def _compact_spans(text: str, value: str) -> list[tuple[int, int, bool]]:
    """去掉空白与短横线后比对，同一串里的每处命中都返回（V35-B-02）。命中前后紧贴英文字母或数字、或中间隔着换行
    （片段拼接的不同节点）时只拦截，不能确认是同一个编号，不自动替换。"""
    target = _compact_target(value)
    if target is None:
        return []
    out = []
    for compact, folded, positions in _alnum_runs(text):
        variants = [compact] + ([folded] if folded is not None and target.isdigit() else [])
        for variant in variants:
            for at in _find_all(variant, target):
                start, end = positions[at], positions[at + len(target) - 1] + 1
                exact = (not (start > 0 and text[start - 1] in _ALNUM) and not (end < len(text) and text[end] in _ALNUM)
                         and '\n' not in text[start:end] and '\r' not in text[start:end])
                out.append((start, end, exact))
    return out


def _original_to_redacted_span(original: str, redacted: str, substitutions: list[RedactionItem],
                               char_start: int, char_end: int) -> tuple[int, int] | None:
    """将原文区间 [char_start, char_end) 精确投影到当前节点脱敏稿中的字符区间；无法对齐返回 None。"""
    cursor = redacted_cursor = 0
    parts: list[str] = []
    gaps: list[tuple[int, int, int]] = []
    for item in sorted(substitutions, key=lambda i: i.char_start):
        if item.char_start < cursor:
            return None
        gap = original[cursor:item.char_start]
        parts.extend((gap, item.placeholder))
        gaps.append((cursor, redacted_cursor, len(gap)))
        redacted_cursor += len(gap) + len(item.placeholder)
        cursor = item.char_end
    tail = original[cursor:]
    parts.append(tail)
    gaps.append((cursor, redacted_cursor, len(tail)))
    if "".join(parts) != redacted:
        return None
    for orig_pos, red_pos, size in gaps:
        if orig_pos <= char_start < char_end <= orig_pos + size:
            return red_pos + (char_start - orig_pos), red_pos + (char_end - orig_pos)
    return None


def _outbound_body_span(redacted: str, clause_no: str | None, red_start: int, red_end: int) -> tuple[int | None, int | None, str]:
    """计算节点脱敏稿片段在 outbound.node_line 正文主体中的精确偏移与行指纹；跨换行无法单行对齐时返回 None。"""
    from app.parsing.model import with_clause_no
    from app.redaction.outbound import escape_document_tags, safe_clause_no

    stripped = redacted.strip()
    leading = len(redacted) - len(redacted.lstrip())
    if _LINE_BREAKS_RE.search(stripped):
        return None, None, spot_line_hash(with_clause_no(_LINE_BREAKS_RE.sub(" ", stripped), safe_clause_no(clause_no)))
    safe_no = safe_clause_no(clause_no)
    body = with_clause_no(stripped, safe_no)
    escaped_body = escape_document_tags(body)
    prefix_offset = len(body) - len(stripped)
    local_start = red_start - leading
    local_end = red_end - leading
    if local_start < 0 or local_end > len(stripped):
        return None, None, spot_line_hash(body)
    # 若前面存在 <document> 转义导致字符数变化，保守按精确前缀核对；本系统仅替换尖括号为全角，长度不变
    out_start = prefix_offset + local_start
    out_end = prefix_offset + local_end
    if escape_document_tags(stripped[local_start:local_end]) != escaped_body[out_start:out_end]:
        return None, None, spot_line_hash(body)
    return out_start, out_end, spot_line_hash(body)


def load_spot_grants(db: Session, task_id: uuid.UUID, *, run_id: uuid.UUID | None = None) -> list[SpotGrant]:
    """加载并严格校验当前有效的单点局部放行许可（scope='spot'）。过期、换版本、换轮次、改内容或无法对齐一律忽略。"""
    task = db.get(Task, task_id)
    if task is None:
        return []
    now = utcnow()
    rows = list(db.scalars(select(RedactionExclusion).where(
        RedactionExclusion.task_id == task_id,
        RedactionExclusion.scope == "spot",
    )))
    if not rows:
        return []

    nodes_by_loc = {
        n.loc: n for n in db.scalars(select(DocNode).where(
            DocNode.task_id == task_id,
            DocNode.loc.in_({r.loc for r in rows if r.loc not in ("NOTE", "OUT")}),
        ))
    }
    items_by_loc: dict[str, list[RedactionItem]] = {}
    for item in db.scalars(select(RedactionItem).where(
        RedactionItem.task_id == task_id,
        RedactionItem.loc.in_({r.loc for r in rows}),
    )):
        items_by_loc.setdefault(item.loc, []).append(item)

    latest_run_created_at = (
        db.scalar(select(ReviewRun.queued_at).where(ReviewRun.id == task.latest_run_id))
        if task.latest_run_id is not None else None
    )

    grants: list[SpotGrant] = []
    party_line = None
    for row in rows:
        # 1. 有效期与材料版本校验
        if row.expires_at is None or row.expires_at <= now:
            continue
        if row.material_version is None or row.material_version != task.material_version:
            continue
        if row.char_start is None or row.char_end is None or not row.content_hash:
            continue
        # 2. 轮次绑定校验：同轮重试允许；切换轮次后旧许可绝不扩散
        if row.run_id is not None:
            if run_id is None or row.run_id != run_id:
                continue
        else:
            if run_id is not None:
                if task.latest_run_id is not None and task.latest_run_id != run_id:
                    continue
            elif latest_run_created_at is not None and latest_run_created_at > row.created_at:
                continue
        # 3. 节点、文件、原文与内容指纹校验
        if row.loc == "OUT":
            if row.file_id is not None or row.created_by != task.owner_id:
                continue
            if party_line is None:
                from app.redaction.engine import party_spot_source
                party_line = party_spot_source(db, task)
            original = redacted = party_line
            clause_no = file_id_str = None
        elif row.loc == "NOTE":
            if row.file_id is not None or task.user_note_enc is None or task.user_note_redacted is None:
                continue
            original = crypto.decrypt_text(task.user_note_enc)
            redacted = task.user_note_redacted
            clause_no = None
            file_id_str = None
        else:
            node = nodes_by_loc.get(row.loc)
            if node is None or node.text_enc is None or node.redacted_text is None:
                continue
            if row.file_id is None or node.file_id != row.file_id:
                continue
            original = crypto.decrypt_text(node.text_enc)
            redacted = node.redacted_text
            clause_no = node.clause_no
            file_id_str = str(node.file_id)
        if not (0 <= row.char_start < row.char_end <= len(original)):
            continue
        expected_hash = spot_content_hash(
            loc=row.loc, file_id=file_id_str, original_text=original,
            char_start=row.char_start, char_end=row.char_end, category=row.category,
        )
        if expected_hash != row.content_hash:
            continue
        surface = original[row.char_start:row.char_end]
        if surface != crypto.decrypt_text(row.text_enc):
            continue
        # 4. 精确投影到当前脱敏稿与外发行区间
        red_span = _original_to_redacted_span(original, redacted, items_by_loc.get(row.loc, []),
                                              row.char_start, row.char_end)
        if red_span is None:
            continue
        key = _kept_key(surface)
        if not key:
            continue
        if row.loc == "OUT":
            # 只核对主体说明的原样指纹，永不匹配正文中形似 [OUT] 的行或节点。
            out_start, out_end, line_hash = None, None, ""
        else:
            out_start, out_end, line_hash = _outbound_body_span(redacted, clause_no, red_span[0], red_span[1])
        grants.append(SpotGrant(
            grant_id=str(row.id),
            loc=row.loc,
            category=row.category,
            redacted_start=red_span[0],
            redacted_end=red_span[1],
            outbound_start=out_start,
            outbound_end=out_end,
            raw_hash=spot_raw_hash(redacted),
            line_hash=line_hash,
            key_digest=_digest(key).hex(),
            bound_run_id=row.run_id,
        ))
    return grants


def bind_spot_grants(db: Session, task_id: uuid.UUID, run_id: uuid.UUID, grants: Iterable[SpotGrant]) -> None:
    """将首次被某轮审核消费的单点局部放行许可绑定到该 run_id（独立小事务，确保切换轮次后失效、同轮重试仍有效）。"""
    unbound_ids = [uuid.UUID(g.grant_id) for g in grants if g.bound_run_id is None]
    if not unbound_ids:
        return
    with Session(bind=db.get_bind()) as tx, tx.begin():
        tx.execute(
            update(RedactionExclusion)
            .where(
                RedactionExclusion.task_id == task_id,
                RedactionExclusion.scope == "spot",
                RedactionExclusion.run_id.is_(None),
                RedactionExclusion.id.in_(unbound_ids),
            )
            .values(run_id=run_id)
        )


def recheck_context(db: Session, task_id: uuid.UUID | None, *, run_id: uuid.UUID | None = None) -> RecheckContext:
    """汇集对照表真实值（有任务时）、启用中的已记住名称/自定义敏感词、以及当前有效的保留与单点局部放行许可。"""
    from app.redaction.engine import load_kept_values, load_placeholders, load_real_values  # 避免循环导入

    values = load_real_values(db, task_id) if task_id is not None else []
    codes = load_placeholders(db, task_id) if task_id is not None else []
    rows = db.execute(select(RedactionTerm.id, RedactionTerm.kind, RedactionTerm.term_enc)
                      .where(RedactionTerm.enabled.is_(True)))
    refs = {}
    for tid, kind, blob in rows:
        term = crypto.decrypt_text(blob)
        source = '已记住的名称' if kind == 'learned' else '自定义敏感词'
        refs.setdefault(term, []).append(f'{source} #{tid}')
    kept: list[str] = []
    if task_id is not None:
        kept.extend(load_kept_values(db, task_id))
        kept.extend(load_spot_grants(db, task_id, run_id=run_id))
    return RecheckContext(real_values=values, terms=list(refs), term_refs={k: tuple(v) for k, v in refs.items()},
                          placeholders=codes, kept=kept)
