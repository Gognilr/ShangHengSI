"""脱敏核心（SPEC 9.1–9.10，设计 docs/design/M2.md 第六节、docs/design/M4.md 第三、四节）。

9.3 第 1–7 步（已记住的名称、自定义敏感词与用户词条；签约方；简称；格式化信息；金额；人名；地址）、
数量脱敏、疑似遗漏（9.5）、金额比例（9.6）、报价明细表汇总（9.7 后半，构建外发文本时）、已记住的名称（9.10）。

结构：compute() 是不碰数据库的纯函数（输入正文节点原文，输出代号、替换位置、对照表、脱敏后文本和疑似遗漏）；
redact_task() 等函数负责读写数据库，不提交事务，由调用方提交。

对照表（redaction_maps.map_enc）是加密的 JSON {键: 真实值}：
  - 键为代号（[我方]、[客户_A]、[人员_1]、[电话_1]、[地址_1：中国]、[金额_1] 等能唯一还原的代号）时，值是该对象的主要写法，用于还原；
  - 键为“代号#序号”时，值是同一对象的其他写法（简称、大小写不同的写法），只用于出口复检，不用于还原（open_questions Q-45）；
    V36-R-02 之前的审核任务用共用代号（[电话]、[地址：国家] 等），这些代号只有“#序号”键，还原时按节点就地取值。
  - 审核任务送审后对照表只增（V36-R-01），每轮创建时另存一份快照到 review_runs.map_enc（V36-R-03）。
用户词条（手动补充、疑似遗漏选“替换”）不另建表：就是本任务 detected_by="user" 的替换项，每次重算前从原文中取回（Q-70 ②）。
真实值不写日志，parties 表不存名称。
"""
import bisect
import hashlib
import json
import logging
import math
import re
import secrets
import uuid
from collections import OrderedDict
from collections.abc import Sequence
from functools import lru_cache
from dataclasses import dataclass, field
from decimal import Decimal
from datetime import date, timedelta

from sqlalchemy import bindparam, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.admin.settings_store import get_setting
from app.db.base import utcnow
from app.db.models import (
    DocNode, Party, RedactionItem, RedactionMap, RedactionSuspect, RedactionTerm, RedactionExclusion,
    NerNodeResult, Task, TaskFile,
)
from app.redaction import dates, detect, ner, outbound, parties as P, plain, quotes, ratio, suspects as S, tables
from app.redaction.dictionaries import _country_index
from app.redaction.memo import by_text
from app.redaction.placeholders import (
    ADDR, BUYER, FIXED, NEUTRAL_CATEGORIES, OTHER, SELLER, Allocator, NeutralAllocator, chat_number, code_role,
)
from app.redaction.recheck import recheck
from app.security import crypto

COUNTRY_UNKNOWN = "国家未知"
logger = logging.getLogger(__name__)
USER_CATEGORIES = ("ORG", "PERSON", "IM", "ACCOUNT", "IDNO", "REFNO", "ADDR", "AMOUNT", "PROJECT", "CUSTOM")
MANUAL_MIN, MANUAL_MAX = 2, 100  # 手动补充去掉首尾空白后的字符数（Q-70 ③）
CONTEXT_CHARS = 30  # 疑似遗漏前后各显示多少个字符的原文（Q-70 ⑤）
_BLOCK_MAX_LINES = 6  # 签约方所在行之后，最多再看几行找国家（9.4）
_INFO_LINE = re.compile(
    r"^\s*(注册地址|通讯地址|办公地址|地址|国家|国别|电话|手机|传真|邮箱|电子邮件|联系人|统一社会信用代码|税号|"
    r"(?i:registered\s+address|address|add|country|tel|telephone|phone|mobile|fax|e-?mail|contact|attn))\s*[:：]"
)
_ADDRESS_LABEL = re.compile(r"(?i:.*地址|国家|国别|.*address|add|country)$")
_ADDRESS_EDGE = " \t,，;；、.。:：\r\n"
_WORD_CHAR = re.compile(r"[A-Za-z0-9一-鿿]")
_ADDRESS_REPEAT_MIN = 4  # 地址片段至少几个字符（且含字母或汉字）时才在全文中一并替换
_LETTER_OR_HAN = re.compile(r"[A-Za-z一-鿿]")


# ---------------------------------------------------------------- 输入输出


@dataclass
class NodeIn:
    loc: str
    text: str
    clause_no: str | None = None
    kind: str | None = None
    bbox: list[float] | None = None


def _recognition_view(text: str) -> str:
    """等长识别副本；原件、替换偏移与还原始终使用原文。"""
    return detect.recognition_view(text)


@dataclass(frozen=True)
class Term:
    """已记住的名称（learned）或自定义敏感词（custom），已解密。"""
    text: str
    kind: str  # learned / custom
    category: str  # ORG / PERSON / CUSTOM
    is_our_party: bool = False
    alias_of: str | None = None  # 内存中为启用主写法的文字，库中存其 hash。


@dataclass(frozen=True)
class UserTerm:
    """用户在本任务中选中或确认替换的文字（原文写法）。"""
    text: str
    category: str  # ORG / PERSON / CUSTOM
    # 签约方的写法（V35-F-04，问题 15）：用户在签约方卡片里改名称或加简称时，登记为该主体（真实名称）的变体，沿用同一代号
    alias_of: str | None = None


@dataclass
class PartyOverride:
    """用户在第二步对签约方的修改，按名称的规范形式对应到重新识别出的主体。"""
    is_our_party: bool
    country: str | None
    org_type: str | None
    confirmed: bool = True


@dataclass
class PartyChange:
    """PUT /parties 的一项修改（M2-13 使用）。字段为 None 表示不改。"""
    party_id: uuid.UUID
    is_our_party: bool | None = None
    country: str | None = None
    org_type: str | None = None


@dataclass
class PartyOut:
    key: str
    code: str
    role_label: str
    country: str
    org_type: str
    is_our_party: bool
    confirmed: bool


@dataclass
class ItemOut:
    loc: str
    char_start: int
    char_end: int
    category: str
    placeholder: str
    detected_by: str


@dataclass
class SuspectOut:
    loc: str
    char_start: int
    char_end: int
    reason: str
    category: str = 'NAME'


@dataclass
class RedactionResult:
    parties: list[PartyOut]
    items: list[ItemOut]
    mapping: dict[str, str]
    redacted: dict[str, str]  # loc → 脱敏后文本（含金额比例）
    suspects: list[SuspectOut] = field(default_factory=list)
    matched_terms: set[str] = field(default_factory=set)  # 命中的已记住名称、自定义敏感词（规范形式），用于命中计数
    ner_cache: dict[str, dict] = field(default_factory=dict)
    ner_cache_hits: int = 0
    ner_cache_misses: int = 0
    kept_memory: set[str] = field(default_factory=set)
    auto_kept: list[SuspectOut] = field(default_factory=list)


class RedactionInputError(ValueError):
    """手动补充、疑似遗漏决定的输入错误。message 为中文提示，不含原文。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# ---------------------------------------------------------------- 识别


@dataclass
class _Entity:
    key: str
    name: str
    category: str  # ORG / PERSON / CUSTOM
    role_label: str = OTHER
    from_term: bool = False
    from_user: bool = False
    term_our: bool = False
    surfaces: list[str] = field(default_factory=list)  # 全称的写法
    aliases: list[str] = field(default_factory=list)
    # 简称的来源：第 3 步识别的简称为 ("alias", None)；并入的已记住名称、用户词条为 ("term", 词条规范形式) / ("user", None)
    alias_src: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    block_node: int | None = None
    country: str = COUNTRY_UNKNOWN
    org_type: str = "类型未知"
    is_our: bool = False
    confirmed: bool = False


@dataclass
class _Span:
    node: int
    start: int
    end: int
    category: str
    key: str
    detected_by: str
    currency: str | None = None  # 金额的币种和数值（金额比例用）
    value: Decimal | None = None
    term: str | None = None  # 由已记住名称、自定义敏感词命中时，为该词条的规范形式（命中计数用）


_UTTERANCE_LOC = re.compile(r'F\d+-U\d+')
_NUMBER_ONLY = re.compile(r"\s*[-+（(]?(?:\d[\d,，]*(?:\.\d+)?|\.\d+)[%％]?\s*[)）]?\s*")


class _Joined:
    """各段以 \\x00 连接的全文。名称、编号与金额的匹配正则不匹配 \\x00，也没有行首行尾断言，命中不会跨段；
    在全文上匹配一次再按段分组，与逐段 finditer 的命中和顺序相同（长文档“词条 × 全部段”，V31-U5F-03 续）。"""

    def __init__(self, texts: list[str]):
        self.texts = texts
        self.offsets, pos = [], 0
        for text in texts:
            self.offsets.append(pos)
            pos += len(text) + 1
        self.text = '\x00'.join(texts)

    def by_node(self, pattern: re.Pattern) -> dict[int, list[tuple[int, int]]]:
        out: dict[int, list[tuple[int, int]]] = {}
        if '\x00' in pattern.pattern or pattern.fullmatch('') is not None:
            for i, text in enumerate(self.texts):
                if found := [m.span() for m in pattern.finditer(text)]:
                    out[i] = found
            return out
        for m in pattern.finditer(self.text):
            k = bisect.bisect_right(self.offsets, m.start()) - 1
            out.setdefault(k, []).append((m.start() - self.offsets[k], m.end() - self.offsets[k]))
        return out


@lru_cache(maxsize=4)
def _table_hints(cells: tuple[tuple[str, str], ...], with_qty: bool) -> dict[int, str]:
    """表格列提示只取决于各段位置与文字；同一份正文重算时复用（只读）。"""
    return tables.table_hints([NodeIn(loc, text) for loc, text in cells], with_qty=with_qty)


def _overlaps(occupied: list[tuple[int, int]], start: int, end: int) -> bool:
    return any(start < e and s < end for s, e in occupied)


def _blocked(occupied: list[tuple[int, int]], excluded: list[tuple[int, int]], start: int, end: int) -> bool:
    """已替换的位置按重叠挡住；用户撤销的文字只挡住整段相同的位置（V35-F-04，问题 13）。

    撤销外层（误把“买受人公司”当成单位）不连带放过里层的人名，撤销里层也不影响外层：重叠的项各自独立。
    """
    return _overlaps(occupied, start, end) or (start, end) in excluded


def _accept(cands: list[_Span], occupied: list[tuple[int, int]], out: list[_Span], *,
            longest_first: bool = False) -> None:
    """与已替换的文字重叠的不再采用（9.3：已替换的文字不再参与后续识别）。

    默认按位置从左到右、同一位置长的优先；longest_first=True 时整体长的优先（第 1–3 步，不留半个名称）。
    """
    key = (lambda c: (-(c.end - c.start), c.start)) if longest_first else (lambda c: (c.start, -(c.end - c.start)))
    for c in sorted(cands, key=key):
        if c.end > c.start and not _overlaps(occupied, c.start, c.end):
            occupied.append((c.start, c.end))
            out.append(c)


def _alias_pattern(alias: str) -> re.Pattern:
    # 全大写的短英文简称区分大小写，避免误伤普通单词
    short_caps = alias.isascii() and alias.isupper() and len(alias) <= 6
    return P.name_pattern(alias, case_sensitive=short_caps)


def _user_pattern(text: str) -> re.Pattern:
    """用户词条的匹配正则：同 parties.name_pattern；但以数字开头或结尾时，那一侧只要求不紧挨数字
    （OCR 文字中账号常与字母连写，如“A/C6222…”，用户选中的数字串也要能替换）。"""
    pat = P.name_pattern(text)
    body = pat.pattern
    if text.strip()[:1].isdigit() and body.startswith(r"(?<![A-Za-z0-9])"):
        body = r"(?<!\d)" + body[len(r"(?<![A-Za-z0-9])"):]
    if text.strip()[-1:].isdigit() and body.endswith(r"(?![A-Za-z0-9])"):
        body = body[:-len(r"(?![A-Za-z0-9])")] + r"(?!\d)"
    return re.compile(body, pat.flags)


def align_segments(original: str, redacted: str, items) -> list[tuple[int, int, int]]:
    """原文与脱敏文本中相同的片段：(原文起点, 脱敏文本起点, 长度)。代号后可能附有比例说明，按片段查找跳过。"""
    segments, pos, cursor = [], 0, 0
    for item in sorted(items, key=lambda i: i.char_start):
        if item.char_start < pos:
            continue
        gap = original[pos:item.char_start]
        index = redacted.find(gap, cursor) if gap else cursor
        if index < 0:
            return segments
        segments.append((pos, index, len(gap)))
        cursor = index + len(gap)
        if redacted.startswith(item.placeholder, cursor):
            cursor += len(item.placeholder)
        pos = item.char_end
    tail = original[pos:]
    index = redacted.find(tail, cursor) if tail else -1
    if index >= 0:
        segments.append((pos, index, len(tail)))
    return segments


def to_original(segments, start: int, end: int) -> tuple[int, int] | None:
    """脱敏文本中的区间换回原文区间；落在代号或附加说明里的返回 None。"""
    for o, r, n in segments:
        if r <= start < r + n:
            return o + start - r, o + min(max(end, start + 1), r + n) - r
    return None


def _closure_spans(nodes, result, spans, occupied, *, terms, kept) -> list[_Span]:
    from app.redaction.recheck import SegmentChecker, present_values
    codes = [k for k in result.mapping if '#' not in k and not k.startswith('@')]
    # 全文预筛：脱敏后全文中不可能出现的真实值 / 词条不再逐段比对（长文档逐段 × 全部值，V31-U5F-03 测试机实测）
    texts = [result.redacted.get(n.loc) or '' for n in nodes]
    # 历史代号继续用于还原；明确保留且当前已无替换引用的值不再补替换。
    active = [nodes[s.node].text[s.start:s.end] for s in spans]
    values = _current_real_values(
        [v for k, v in result.mapping.items() if not k.startswith('@')], kept, active)
    check = SegmentChecker(
        real_values=present_values(values, texts),
        terms=present_values(terms, texts), placeholders=codes, kept=kept)
    items: dict[str, list] = {}
    for item in result.items:
        items.setdefault(item.loc, []).append(item)
    known = {P.normalize(nodes[s.node].text[s.start:s.end]): s for s in spans}
    out: list[_Span] = []
    for i, n in enumerate(nodes):
        redacted = result.redacted.get(n.loc) or ''
        reasons = check(redacted) if redacted else []
        if not reasons:
            continue
        segments = align_segments(n.text, redacted, items.get(n.loc, ()))
        for reason in reasons:
            if not reason.exact:
                continue  # 边界不能确认的宽松命中只由出口拦截，不自动改写正文（V35-B-02）
            span = to_original(segments, reason.position, reason.end if reason.end > 0 else reason.position + 1)
            if span is not None:
                _accept([c for c in [_closure_span(i, n.text, *span, reason.category, known)] if c], occupied[i], out)
    return out


def _closure_span(i: int, text: str, start: int, end: int, category: str, known: dict) -> _Span | None:
    """复检命中的区间改用识别器在原文上的完整命中（取得类别、键、币种和数值），找不到时按命中文字补。"""
    surface = text[start:end]
    if category in ('MAP', 'TERM'):
        ref = known.get(P.normalize(surface))
        if ref is not None:
            return _Span(i, start, end, ref.category, ref.key, 'recheck', ref.currency, ref.value)
        return _Span(i, start, end, 'CUSTOM', P.normalize(surface), 'recheck')
    if category == 'AMOUNT':
        hit = next((h for h in detect.find_amounts(text) if h.start < end and start < h.end), None)
        if hit is None:
            try:
                hit = _manual_amount(surface)
            except RedactionInputError:  # 闭环不能让脱敏失败：取不到数值时按原文补替换
                return _Span(i, start, end, 'CUSTOM', P.normalize(surface), 'recheck')
            hit = detect.Hit(start + hit.start, start + hit.end, 'AMOUNT', hit.key, hit.currency, hit.value)
        return _Span(i, hit.start, hit.end, 'AMOUNT', hit.key, 'recheck', hit.currency, hit.value)
    if category == 'ADDR':
        return _Span(i, start, end, 'ADDR', detect.find_country(surface) or COUNTRY_UNKNOWN, 'recheck')
    if category == 'INVISIBLE':
        return None
    hit = next((h for h in detect.find_formatted(text) if h.category == category and h.start < end and start < h.end), None)
    if hit is not None:
        return _Span(i, hit.start, hit.end, hit.category, hit.key, 'recheck')
    return _Span(i, start, end, category, P.normalize(surface), 'recheck')


def _manual_amount(text: str) -> detect.Hit:
    """选区内的相对替换区间；纯数字保持未知币种（V2Q-42、57）。"""
    stripped = text.strip()
    offset = len(text) - len(text.lstrip())
    if re.fullmatch(r'[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?', stripped):
        value = detect._decimal(stripped)
        if value is not None and value.is_finite():
            return detect.Hit(offset, offset + len(stripped), 'AMOUNT',
                              detect._amount_key('AMOUNT', None, value, stripped), None, value)
    else:
        hits = detect.find_amounts(text)
        if len(hits) == 1:
            h = hits[0]
            rest = text[:h.start] + text[h.end:]
            words = sorted([*detect._CURRENCY, '千', '万', '百万', '千万', '亿',
                            '余', '多', '整', '约', '计', '共计', '圆'], key=len, reverse=True)
            if re.fullmatch(r'(?:' + '|'.join(map(re.escape, words)) + r'|[（）()\s])*', rest):
                return h
    raise RedactionInputError(422, 'INVALID_AMOUNT', '金额须为数字，可带币种或单位（如 ¥1,000、1000元）')


def _is_place(text: str) -> bool:
    """整段只是国家、城市或港口名称（countries.yaml）。"""
    pattern, _mapping = _country_index()
    return pattern.fullmatch(text.strip()) is not None or detect.is_admin_city(text)


def _free_segments(occupied: list[tuple[int, int]], start: int, end: int) -> list[tuple[int, int]]:
    """[start, end) 去掉已替换区间后剩下的各段。"""
    segs = [(start, end)]
    for s, e in sorted(occupied):
        nxt = []
        for a, b in segs:
            if e <= a or b <= s:
                nxt.append((a, b))
                continue
            if a < s:
                nxt.append((a, s))
            if e < b:
                nxt.append((e, b))
        segs = nxt
    return segs


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start] in _ADDRESS_EDGE:
        start += 1
    while end > start and text[end - 1] in _ADDRESS_EDGE:
        end -= 1
    return start, end


@by_text
def _broad_names_with_alias(text: str) -> list[tuple[int, int]]:
    """第 2 步：以宽泛后缀结尾、紧跟简称结构的名称（R1-13，Q-139 ③）。名称起点与疑似遗漏相同（边界词、“的并且或”、
    最多 10 个汉字）；不足 2 个汉字、泛称或前面紧挨泛指词（本公司、由我公司）时不登记。"""
    out = []
    for s, e in P.find_broad_suffix_before_alias(text):
        if S._generic_before(text[:s]):
            continue
        span = S._cn_name_span(text, s)
        if span is not None:
            out.append((span[0], e))
    return out


def _cached_entities(entry: object, key: str, length: int) -> list[ner.Entity] | None:
    """持久化内容校验失败视为未命中，不让损坏数据改变替换位置。"""
    if (not isinstance(entry, dict) or not {'key', 'entities'} <= set(entry)
            or not set(entry) <= {'key', 'entities', 'vector_kept', 'auto_kept'}
            or entry['key'] != key):
        return None
    values = entry['entities']
    if not isinstance(values, list):
        return None
    result = []
    for value in values:
        if not isinstance(value, list) or len(value) != 4:
            return None
        start, end, label, score = value
        if (type(start) is not int or type(end) is not int or not 0 <= start < end <= length
                or label not in ner.LABELS or type(score) not in (int, float)
                or not math.isfinite(score) or not 0 <= score <= 1):
            return None
        result.append(ner.Entity(start, end, label, score))
    return result


_ADJACENT_LABEL = re.compile(r'(?i)(?:开户行账号|银行账号|银行帐号|账户号码|银行卡号|卡号|账号|帐号|户名|开户行|身份证号|证件号|联系人|经办人|收件人|电话|手机|传真|邮箱|电子邮箱|地址|注册地址|合同编号|订单编号|编号|SWIFT(?:\s+CODE)?|account(?:\s+(?:no\.?|number|name))?|bank|contact(?:\s+person)?|phone|tel|mobile|fax|e-?mail|address|IBAN|BIC|QQ|微信|wechat)\s*[:：]?\s*\Z')


@lru_cache(maxsize=32768)
def _complete_label(value):
    """整段就是一个信息标签（只看固定正则与标签表，按文字缓存，V31-U5F-03 续）。"""
    if P._LABEL_CANON.get(value.strip().rstrip(':：').rstrip().casefold()) == '银行':
        return True
    if _ADJACENT_LABEL.fullmatch(value.strip()):
        return True
    prefix = value.strip().rstrip(':：').rstrip() + '：'
    if detect._PERSON_LABEL.fullmatch(prefix) or detect._ADDRESS_LABEL.fullmatch(prefix):
        return True
    for pattern in (detect._ACCOUNT, detect._LABELED_IBAN, detect._SWIFT, detect._REFNO,
                    detect._LABELED_ID, detect._BANK_CODE, detect._IM, detect._POSTCODE):
        for probe in ('1234567890123456', 'ABC123456789', 'FICTCNBJ'):
            if (m := pattern.match(prefix + probe)) and m.start(1) == len(prefix):
                return True
    return detect._LICENSE.fullmatch(value.strip().rstrip(':：').rstrip()) is not None


@lru_cache(maxsize=32768)
def _has_label(value):
    return any(_complete_label(m[1]) for m in re.finditer(r'([^\n:：]{1,35})[:：]', value))


def _adjacent_information(nodes, borrowed):
    """用表格标签或紧邻上段的标签识别值，返回本节点的精确位置。"""
    complete, has_label = _complete_label, _has_label
    borrowed = borrowed.copy()
    for i in range(1, len(nodes)):
        previous, current = nodes[i - 1], nodes[i]
        if (not tables.table_cell(previous.loc) and not tables.table_cell(current.loc)
                and previous.loc.split('-', 1)[0] == current.loc.split('-', 1)[0]
                and not has_label(current.text)):
            m = re.search(r'([^\n:：]{1,35})[:：]\s*$', previous.text)
            if m:
                suffix = next((m[1][j:] for j in range(len(m[1])) if complete(m[1][j:])), None)
                if suffix:
                    borrowed[i] = (suffix, None)
            elif complete(previous.text):
                # 字段与值无冒号分行/分块时（如扫描 OCR 或双栏排版），整段即标签也可借用给紧邻下段（P1-01）。
                borrowed[i] = (previous.text.strip(), None)
    all_finders = (detect.find_formatted, detect.find_persons, detect.find_addresses)
    column_finders = {
        'PERSON': (detect.find_persons,),
        'ORG': (),
        'IDNO': (detect.find_formatted,),
        'PHONE': (detect.find_formatted,),
        'ACCOUNT': (detect.find_formatted,),
    }
    out = {}
    for i, (prefix, category) in borrowed.items():
        prefix = prefix.strip().rstrip(':：') + '：'
        # 户名可能是个人；公司仍由原有主体规则优先识别。
        probe = ('联系人：' if prefix == '户名：' else prefix) + nodes[i].text
        offset = len(probe) - len(nodes[i].text)
        finders = column_finders.get(category, all_finders)
        out[i] = [detect.Hit(h.start - offset, h.end - offset, h.category, h.key,
                            h.currency, h.value, h.validated)
                  for finder in finders
                  for h in finder(probe) if offset <= h.start < h.end <= len(probe)
                  and (category is None or h.category == category)]
        if P._LABEL_CANON.get(prefix[:-1].casefold()) == '银行':
            out[i] += [detect.Hit(start - offset, end - offset, 'ORG', P.normalize(probe[start:end]))
                       for role, start, end in P.find_labeled_parties(probe)
                       if role == '银行' and offset <= start < end <= len(probe)]
    return out


def _table_name_slot(slot: tuple[str, str | None] | None, text: str, hit: ner.Entity) -> bool:
    """只给同类别的整格短名称借用冒号槽位证据，实体识别仍读取单元格原有文字。
    左邻显式标签不限查找类别，佐证类别按标签文字确定（“姓名 | 张三”与列头“姓名”同等）。"""
    if slot is None or (slot[1] or tables.information_category(slot[0])) != hit.label:
        return False
    prefix = '名称：'
    return plain.short_name_slot(prefix + text, len(prefix) + hit.start, len(prefix) + hit.end)


def _table_org_short(slot: tuple[str, str | None] | None, text: str) -> tuple[int, int] | None:
    """明确机构名称格中，保守兜底识别尚未登记的整格中文简称。"""
    if slot != ('单位名称', 'ORG'):
        return None
    hit = re.fullmatch(r'\s*([一-鿿]{2,4})[\s。.;；]*', text)
    if hit is None:
        return None
    surface = hit[1]
    start, end = hit.span(1)
    if (surface in tables._EMPTY_VALUES or surface in plain.words() or S.generic_reference(surface)
            or detect.is_admin_city(surface) or S.public_institution_spans(surface)
            or not ner.keep_entity(text, ner.Entity(start, end, 'ORG', 0))):
        return None
    return start, end


def compute(
    nodes: list[NodeIn],
    stance: str,
    *,
    terms: Sequence[Term] = (),
    overrides: dict[str, PartyOverride] | None = None,
    user_terms: Sequence[UserTerm] = (),
    mask_quantity: bool = False,
    main_prefix: str | None = None,
    exclusions: Sequence[str] = (),
    keeps: Sequence[str] = (),
    prior_suspects: Sequence[SuspectOut] = (),
    ner_cache: dict[str, dict] | None = None,
    style: str = "review",
    pinned: dict[str, str] | None = None,
    ratio: bool = True,
    date_shift_days: int = 0,
    docx_grids: list[dict] | None = None,
) -> RedactionResult:
    """对正文节点执行 9.3 第 1–7 步、数量脱敏、疑似遗漏和金额比例。

    overrides 为 None 时按立场预选我方（销售选卖方、采购选买方，唯一时才选）。
    main_prefix 为主文件节点位置编号的前缀（如 "F1-"），确定合同总价时先在主文件中找（9.6）。
    """
    original_nodes = nodes
    nodes = [NodeIn(n.loc, _recognition_view(n.text), n.clause_no, n.kind, n.bbox) for n in nodes]
    terms = [Term(_recognition_view(t.text), t.kind, t.category, t.is_our_party,
                  _recognition_view(t.alias_of) if t.alias_of else None) for t in terms]
    user_terms = [UserTerm(_recognition_view(t.text), t.category, _recognition_view(t.alias_of) if t.alias_of else None)
                  for t in user_terms]
    # 用户之后又明确要遮住的写法（用户词条）不再按先前的撤销处理（V35-F-04：缩小后再选回全称）
    wanted = {P.normalize(u.text) for u in user_terms}
    exclusions = [v for v in (_recognition_view(t) for t in exclusions) if P.normalize(v) not in wanted]
    keeps = [_recognition_view(t) for t in keeps]
    entities: dict[str, _Entity] = {}
    excluded = {P.normalize(value) for value in exclusions}

    def entity(name: str, category: str) -> _Entity:
        key = P.normalize(name)
        if key not in entities:
            entities[key] = _Entity(key=key, name=name, category=category)
        ent = entities[key]
        if name not in ent.surfaces:
            ent.surfaces.append(name)
        return ent

    # 第 1 步的词条也作为对象登记（已记住的公司名、用户补充的公司名同时是 ORG 主体，Q-54）
    for t in terms:
        ent = entity(t.alias_of or t.text, t.category)
        if t.alias_of and P.normalize(t.text) != ent.key:
            ent.aliases.append(t.text)
            ent.alias_src[t.text] = ('term', P.normalize(t.text))
        ent.from_term = True
        ent.term_our = ent.term_our or t.is_our_party
    for u in user_terms:
        if u.alias_of and u.category == 'ORG':
            owner = entity(u.alias_of, 'ORG')
            if P.normalize(u.text) != owner.key and u.text not in owner.aliases:
                owner.aliases.append(u.text)
                owner.alias_src[u.text] = ('user', None)
            continue
        if u.category == 'AMOUNT' and style != 'neutral':
            _manual_amount(u.text)
        ent = entity(u.text, u.category)
        ent.from_user = not ent.from_term

    # B-18：相邻同文件节点拆开的企业名称，只在这两个节点的精确区间替换。
    cross_parts = []
    for first, a, b, second, c, d, name, role in P.find_cross_node_parties(
            [n.text for n in nodes], [n.loc.split('-', 1)[0] for n in nodes]):
        ent = entity(name, 'ORG')
        ent.role_label, ent.block_node = role, first
        cross_parts += [(first, a, b, ent.key), (second, c, d, ent.key)]

    # 第 2 步：签约方信息块
    docx = tables.docx_contexts(nodes, docx_grids or [])
    slots = tables.information_slots(nodes, _complete_label, _has_label, docx=docx, grids=docx_grids)
    adjacent = _adjacent_information(nodes, slots)
    public_parties = set()
    for i, n in enumerate(nodes):
        for h in adjacent.get(i, ()):
            if h.category != 'ORG':
                continue
            name = n.text[h.start:h.end]
            ent = entity(name, 'ORG')
            public_parties.add(P.normalize(name))
            if ent.role_label == OTHER:
                ent.role_label = '银行'
            if ent.block_node is None:
                ent.block_node = i
        for label, s, e in P.find_labeled_parties(n.text):
            public_parties.add(P.normalize(n.text[s:e]))
            if any(index == i and start <= s and e <= end for index, start, end, _ in cross_parts):
                continue
            ent = entity(n.text[s:e], "ORG")
            if ent.role_label == OTHER:
                ent.role_label = label
            if ent.block_node is None:
                ent.block_node = i

    def org_matchers() -> list[tuple[_Entity, re.Pattern]]:
        out = [(ent, P.name_pattern(s)) for ent in entities.values() if ent.category == "ORG" for s in ent.surfaces]
        out += [(ent, _alias_pattern(a)) for ent in entities.values() if ent.category == "ORG" for a in ent.aliases]
        return out

    # 第 2 步（续）：正文中其他带明确企业后缀的名称，以及紧跟简称结构的宽泛后缀名称（先登记，较长）。与已知名称重叠的不再登记；但已知的是词条（已记住名称、用户词条）、
    # 且完全落在新名称内、没有到达名称结尾时，说明词条只是这个名称的一部分（“Aurora Fictive”之于
    # “Aurora Fictive Energy Co., Ltd.”），仍登记完整名称，词条在下面并为它的简称
    for i, n in enumerate(nodes):
        found = _broad_names_with_alias(n.text) + P.find_other_org_names(n.text)
        if not found:
            continue
        known = [(m.start(), m.end(), ent.from_term or ent.from_user)
                 for ent, pat in org_matchers() for m in pat.finditer(n.text)]
        for s, e in found:
            if any(index == i and start <= s and e <= end for index, start, end, _ in cross_parts):
                continue
            if any(ks < e and s < ke and not (frag and s <= ks and ke < e) for ks, ke, frag in known):
                continue
            ent = entity(n.text[s:e], "ORG")
            if ent.block_node is None:
                ent.block_node = i
            known.append((s, e, False))

    # 不留半个名称：已记住名称或用户词条（公司）是另一主体名称的一部分时，并为该主体的简称（同一代号）
    for frag in sorted((e for e in entities.values() if e.category == "ORG" and (e.from_term or e.from_user)),
                       key=lambda e: -len(e.key)):
        pat = _user_pattern(frag.name) if frag.from_user else P.name_pattern(frag.name)
        owner = next((o for o in entities.values() if o is not frag and o.category == "ORG"
                      and any(P.normalize(s) != frag.key and pat.search(s) for s in o.surfaces)), None)
        if owner is None:
            continue
        src = ("term", frag.key) if frag.from_term else ("user", None)
        for s in frag.surfaces:
            if s not in owner.aliases:
                owner.aliases.append(s)
                owner.alias_src[s] = src
        for a in frag.aliases:
            if a not in owner.aliases:
                owner.aliases.append(a)
                owner.alias_src[a] = frag.alias_src.get(a, ("alias", None))
        owner.term_our = owner.term_our or frag.term_our
        del entities[frag.key]

    # V2-B-13：英文写法只作中文主体的派生别名，不作为独立已记住名称。
    links = P.bilingual_links([e.name for e in entities.values() if e.category == 'ORG'])
    for english_key, chinese_key in links.items():
        english, owner = entities[english_key], entities[chinese_key]
        for alias in [*english.surfaces, *english.aliases]:
            if alias not in owner.aliases:
                owner.aliases.append(alias)
                owner.alias_src[alias] = ('term', english.key) if english.from_term else ('derived', None)
        owner.term_our = owner.term_our or english.term_our
        if owner.role_label == OTHER:
            owner.role_label = english.role_label
        del entities[english_key]

    # 第 3 步：简称，归入紧挨在结构前面的名称
    for n in nodes:
        found = P.find_aliases(n.text)
        if not found:
            continue
        occurrences = [(ent, m.end()) for ent, pat in org_matchers() for m in pat.finditer(n.text)]
        for struct_start, s, e in found:
            alias = n.text[s:e]
            owner = next((ent for ent, end in occurrences
                          if 0 <= struct_start - end <= 3 and not n.text[end:struct_start].strip()), None)
            if owner is None or P.normalize(alias) in entities:
                continue
            if all(P.normalize(alias) != P.normalize(a) for a in owner.aliases):
                owner.aliases.append(alias)

    # V2-B-03：派生别名归原主体，只将完整名称记入名称库。
    short_derived: list[str] = []
    # 二字字号 → 派生它的主体；两个主体派生出同一字号时为 None（V31Q-114 R6）
    short_owner: dict[str, str | None] = {}
    derived_auto = {}
    for ent in entities.values():
        if ent.category == "ORG":
            derived_auto[ent.key] = []
            for full_name in [ent.name, *ent.surfaces, *ent.aliases]:
                auto, short = P.derived_names(full_name)
                short_derived.extend(short)
                for alias in short:
                    k = P.normalize(alias)
                    short_owner[k] = ent.key if short_owner.get(k, ent.key) == ent.key else None
                derived_auto[ent.key] += auto
    # 两个以上主体派生出同一英文字号时不归任何一方，只列疑似（V2Q-173）
    owners = {}
    for key, auto in derived_auto.items():
        for alias in auto:
            if re.fullmatch(r'[A-Za-z]+', alias):
                owners.setdefault(alias.casefold(), set()).add(key)
    shared = {alias for alias, keys in owners.items() if len(keys) > 1}
    short_derived += sorted({a for auto in derived_auto.values() for a in auto if a.casefold() in shared})
    for key, auto in derived_auto.items():
        ent = entities[key]
        for alias in auto:
            if alias.casefold() not in shared and alias not in ent.aliases:
                ent.aliases.append(alias)
                ent.alias_src[alias] = ("derived", None)

    # 类型
    for ent in entities.values():
        if ent.category != "ORG":
            continue
        ent.org_type = P.org_type(ent.name)

    # 第 1–3 步的候选放在一起，整体长的优先（不留半个名称）
    pool: list[tuple[_Entity, re.Pattern, str, str | None]] = []
    for ent in entities.values():
        by = "term" if ent.from_term else "user" if ent.from_user else "party"
        pattern = _user_pattern if by == "user" else P.name_pattern
        for surface in ent.surfaces:
            pat = (re.compile(r'(?<![\d.])(?<!\d,)' + re.escape(surface) + r'(?![\d.,])')
                   if by == 'user' and ent.category == 'AMOUNT' else pattern(surface))
            pool.append((ent, pat, by, ent.key if ent.from_term else None))
        for a in ent.aliases:
            a_by, a_term = ent.alias_src.get(a, ("alias", None))
            a_pat = _user_pattern(a) if a_by in ("user", "derived") else _alias_pattern(a) if a_by == "alias" else P.name_pattern(a)
            pool.append((ent, a_pat, a_by, a_term))

    has_bbox = any(n.bbox for n in nodes)
    if docx or docx_grids or has_bbox:
        hints = tables.table_hints(nodes, docx=docx, grids=docx_grids)
        qty_hints = tables.table_hints(nodes, with_qty=True, docx=docx, grids=docx_grids) if mask_quantity else {}
    else:
        cells = tuple((n.loc, n.text) for n in nodes)
        hints = dict(_table_hints(cells, False))
        qty_hints = dict(_table_hints(cells, True)) if mask_quantity else {}
    # 字段与值分离的非表格相邻段：上段为纯金额/单价标签，下段为纯数字或“数字+万”时按金额/单价识别（P1-01）。
    for i in range(1, len(nodes)):
        if i in hints:
            continue
        previous, current = nodes[i - 1], nodes[i]
        if (not tables.table_cell(previous.loc) and not tables.table_cell(current.loc)
                and previous.loc.split('-', 1)[0] == current.loc.split('-', 1)[0]
                and (tables._numeric_cell(current.text)
                     or re.fullmatch(rf"[ \t]*({detect._NUM})万?[ \t]*", current.text))):
            kind = detect.amount_label_kind(previous.text)
            if kind:
                hints[i] = kind
    safe_digit_nodes = tables.non_sensitive_digit_nodes(nodes, with_qty=mask_quantity, docx=docx, grids=docx_grids)
    spans: list[_Span] = []
    occupied: list[list[tuple[int, int]]] = []
    checksum_suspects: list[SuspectOut] = []
    joined = _Joined([n.text for n in nodes])
    pool_hits = [joined.by_node(pat) for _ent, pat, _by, _term in pool]
    for i, n in enumerate(nodes):
        text = n.text
        occ: list[tuple[int, int]] = []
        amount_hits = [*detect.find_amounts(text, hints.get(i)), *detect.find_bare_amounts(text)]
        if n.kind == 'utterance' or _UTTERANCE_LOC.fullmatch(n.loc):
            from app.assistant.spoken_amount import find_amounts, find_spoken_refs, find_unit_prices
            amount_hits += [*find_amounts(text), *find_unit_prices(text)]
            spoken_refs = find_spoken_refs(text)  # 口述编号（V31Q-114 R7）
        else:
            spoken_refs = []
        cands = [_Span(i, s, e, ent.category, ent.key, by, term=term)
                 for (ent, _pat, by, term), found in zip(pool, pool_hits) for s, e in found.get(i, ())
                 if not (by == 'derived' and re.fullmatch(r'[A-Za-z]+', text[s:e])
                         and not detect.english_alias_allowed(text, s, e))]
        cands += [_Span(i, start, end, 'ORG', key, 'party')
                  for index, start, end, key in cross_parts if index == i]
        # 撤销的写法不占位置：同一处较短的写法（如用户缩小后的名称）照常采用（V35-F-04）
        cands = [c for c in cands if c.detected_by == 'user' or P.normalize(text[c.start:c.end]) not in excluded]
        if style == 'neutral':
            # 会话补遮的单价可能匹配金额的小数部分。整笔金额交给金额识别，避免只遮住尾数。
            cands = [c for c in cands if not (
                c.category == 'PRICE' and c.detected_by == 'user'
                and any(h.start <= c.start and c.end <= h.end and (h.start, h.end) != (c.start, c.end)
                        for h in amount_hits)
            )]
        for candidate in cands:
            if candidate.detected_by not in ('user', 'term'):
                continue
            surface = text[candidate.start:candidate.end]
            if candidate.category == 'AMOUNT':
                try:
                    manual = _manual_amount(surface)
                except RedactionInputError:
                    if style != 'neutral' or candidate.detected_by != 'user':
                        raise
                    # 会话对照表可能包含口语金额，沿用原代号并替换整个匹配区间。
                    continue
                candidate.start += manual.start
                candidate.end = candidate.start + manual.end - manual.start
                candidate.value = manual.value
                # 沿用自动识别的类别/币种/数值键；无标签的手动金额不猜币种（V2Q-42）。
                matched = next((h for h in amount_hits if h.start == candidate.start and h.end == candidate.end
                                and h.category == 'AMOUNT'), None)
                candidate.currency = manual.currency if manual.currency is not None else matched.currency if matched else None
                candidate.key = detect._amount_key('AMOUNT', candidate.currency, candidate.value, surface)
            elif candidate.category == 'ADDR':
                candidate.key = detect.find_country(surface) or COUNTRY_UNKNOWN
            elif candidate.category in ('ACCOUNT', 'REFNO'):
                prefix = '账号：' if candidate.category == 'ACCOUNT' else '编号：'
                matched = next((h for h in detect.find_formatted(prefix + surface)
                                if h.category == candidate.category and h.start == len(prefix)
                                and h.end == len(prefix + surface)), None)
                if matched:
                    candidate.key = matched.key
        # 公共机构保留；签约方、用户词条及更长的私有企业名称仍按原优先级替换。
        occ.extend(P.public_preservation_spans(text, explicit_names=public_parties,
            private_spans=[(c.start, c.end) for c in cands if c.category == 'ORG'],
            overrides=[(c.start, c.end) for c in cands if c.detected_by in ('user', 'term')]))
        _accept(cands, occ, spans, longest_first=True)
        cross_formatted = [h for h in adjacent.get(i, ()) if h.category not in ('PERSON', 'ADDR', 'ORG')]
        for hit in [*cross_formatted, *detect.find_formatted(text)]:  # 第 4 步
            surface = text[hit.start:hit.end]
            unlabeled = (hit.category == 'ACCOUNT' and detect._IBAN.fullmatch(surface) is not None
                         or hit.category == 'IDNO' and (detect._ID_CARD.fullmatch(surface) is not None
                                                       or detect._CREDIT_CODE.fullmatch(surface) is not None
                                                       or detect._OCR_CREDIT.fullmatch(surface) is not None))
            # 标签命中在裸号码前；同区间有标签时即使校验失败也继续替换。
            labeled = hit in cross_formatted or any(m.span(1) == (hit.start, hit.end)
                          for pattern in (detect._LABELED_ID, detect._GENERIC_ID, detect._ACCOUNT, detect._ACCOUNT_SIMPLE, detect._LABELED_IBAN)
                          for m in pattern.finditer(P.bilingual_label_text(text)))
            if hit.validated is False and unlabeled and not _overlaps(occ, hit.start, hit.end):
                if not labeled:
                    if not any(s.loc == n.loc and s.char_start == hit.start and s.char_end == hit.end
                               for s in checksum_suspects):
                        checksum_suspects.append(SuspectOut(n.loc, hit.start, hit.end, 'checksum_fail', hit.category))
                    continue
            _accept([_Span(i, hit.start, hit.end, hit.category, hit.key, "regex")], occ, spans)
        _accept([_Span(i, h.start, h.end, 'REFNO', h.key, 'regex') for h in spoken_refs], occ, spans)
        amounts = [_Span(i, h.start, h.end, h.category, h.key, "amount", h.currency, h.value)
                   for h in amount_hits]
        _accept(amounts, occ, spans)
        if mask_quantity:  # 数量：第 5 步之后、第 6 步之前（设计 M4.md 第三节）
            column = "QTY" if qty_hints.get(i) == "QTY" else None
            _accept([_Span(i, h.start, h.end, "QTY", h.key, "amount") for h in detect.find_quantities(text, column)],
                    occ, spans)
        occupied.append(occ)

    # 已有强识别值回扫；电话和邮编不扩散，短数字仍保持原有边界。
    repeats = {(nodes[s.node].text[s.start:s.end], s.category, s.key) for s in spans
               if s.category in ('ACCOUNT', 'SWIFT', 'REFNO', 'IDNO', 'IM', 'EMAIL')}
    for surface, category, key in sorted(repeats, key=lambda t: -len(t[0])):
        compact = re.sub(r'[ \t-]', '', surface)
        body = r'[ \t-]*'.join(map(re.escape, compact)) if compact.isdigit() and len(compact) >= 8 else re.escape(surface)
        pattern = re.compile(r'(?<![A-Za-z0-9])' + body + r'(?![A-Za-z0-9])')
        for i, n in enumerate(nodes):
            _accept([_Span(i, m.start(), m.end(), category, key, 'regex') for m in pattern.finditer(n.text)], occupied[i], spans)

    # 第 6 步：先按标签或落款登记人名，再全文匹配；英文按规范形式一致替换并要求单词边界。
    persons: list[_Entity] = []
    signature_hits = {}
    for index, start, end in detect.find_signature_persons([n.text for n in nodes]):
        signature_hits.setdefault(index, []).append(detect.Hit(start, end, 'PERSON', P.normalize(nodes[index].text[start:end])))
    for i, n in enumerate(nodes):
        for h in [*detect.find_persons(n.text), *signature_hits.get(i, ()),
                  *(h for h in adjacent.get(i, ()) if h.category == 'PERSON')]:
            if P.normalize(n.text[h.start:h.end]) in excluded:
                continue
            if _overlaps(occupied[i], h.start, h.end):
                # V31Q-45：已有替换保留，只在原位补姓名残片；独立键保证还原为残片原文。
                for start, end in _free_segments(occupied[i], h.start, h.end):
                    while start < end and n.text[start].isspace():
                        start += 1
                    while end > start and n.text[end - 1].isspace():
                        end -= 1
                    if start < end and any(ch.isalpha() for ch in n.text[start:end]):
                        _accept([_Span(i, start, end, 'PERSON', f'person-fragment:{i}:{start}:{end}', 'person')],
                                occupied[i], spans)
                continue
            name = n.text[h.start:h.end]
            existing = entities.get(P.normalize(name))
            if existing is not None and existing.category != "PERSON":
                continue
            ent = entity(name, "PERSON")
            if ent not in persons:
                persons.append(ent)
    # 单个英文单词的姓名区分大小写（He、Long、Price 不吞掉普通词，V2Q-173）；多词姓名按规范形式匹配。
    person_pats = [(ent, P.name_pattern(s, case_sensitive=P.single_english_word(s))) for ent in persons for s in ent.surfaces]
    if person_pats:
        for i, n in enumerate(nodes):
            _accept([_Span(i, m.start(), m.end(), "PERSON", ent.key, "person")
                     for ent, pat in person_pats for m in pat.finditer(n.text)], occupied[i], spans)

    # 第 7 步：地址。与已替换的文字重叠时只替换剩下的各段；只是国家、城市、港口名称的段保留（9.2 保留国家和港口）
    addresses: list[tuple[str, str]] = []  # (地址片段, 国家)
    for i, n in enumerate(nodes):
        for h in [*detect.find_addresses(n.text), *(h for h in adjacent.get(i, ()) if h.category == 'ADDR')]:
            for a, b in _free_segments(occupied[i], h.start, h.end):
                a, b = _trim(n.text, a, b)
                piece = n.text[a:b]
                if b <= a or not _WORD_CHAR.search(piece) or _is_place(piece):
                    continue
                before = len(spans)
                _accept([_Span(i, a, b, ADDR, h.key, "address")], occupied[i], spans)
                if len(spans) > before:
                    addresses.append((piece, h.key))
    # 同一地址在别处（无标签）再次出现时一并替换，避免出口复检因对照表中的地址而拦截（open_questions Q-76）
    repeat = [(P.name_pattern(piece), country) for piece, country in dict.fromkeys(addresses)
              if len(piece) >= _ADDRESS_REPEAT_MIN and _LETTER_OR_HAN.search(piece)]
    if repeat:
        for i, n in enumerate(nodes):
            _accept([_Span(i, m.start(), m.end(), ADDR, country, "address")
                     for pat, country in repeat for m in pat.finditer(n.text)], occupied[i], spans)

    if date_shift_days:  # 审核任务与平移的会话（V32-A-02）
        for i, n in enumerate(nodes):
            _accept([_Span(i, h.start, h.end, 'DATE', h.value.isoformat(), 'date')
                     for h in dates.find_dates(n.text)], occupied[i], spans)

    # V2-B-01：项目名称在地址之后识别，共用对象代号。
    for i, n in enumerate(nodes):
        for h in detect.find_projects(n.text):
            # V2Q-45：项目整体优先于其内部的主体等替换，避免仅留下项目尾部；
            # 只移除完全在项目内的项，主体在其他位置的代号与对照表保持原流程。
            if any(s.node == i and s.start < h.end and h.start < s.end
                   and not (h.start <= s.start and s.end <= h.end) for s in spans):
                continue
            enclosed = [s for s in spans if s.node == i and h.start <= s.start and s.end <= h.end]
            if enclosed:
                spans = [s for s in spans if s not in enclosed]
                occupied[i] = [(s.start, s.end) for s in spans if s.node == i]
            _accept([_Span(i, h.start, h.end, h.category, h.key, "regex")], occupied[i], spans)

    # 模型只读取规则未替换的文字；等长空白保持原文偏移。
    auto_kept: list[SuspectOut] = []
    for i, n in enumerate(nodes):
        if slot := plain.independent_org(n.text):
            start, end = slot
            if not _overlaps(occupied[i], start, end):
                ent = entity(n.text[start:end], 'ORG')
                _accept([_Span(i, start, end, 'ORG', ent.key, 'regex')], occupied[i], spans)

    def ordinary(loc: str, text: str, candidate: S.Suspect) -> bool:
        reason = S.ordinary_reason(text, candidate)
        if reason:
            auto_kept.append(SuspectOut(loc, candidate.start, candidate.end, reason,
                                       S.default_category(text[candidate.start:candidate.end], candidate.reason)))
        return bool(reason)

    ner_suspects = []
    ner_names: dict[str, tuple[str, str]] = {}  # 实体键 → (首个高置信文字, 类别)
    locs = {n.loc: i for i, n in enumerate(nodes)}
    # XLSX 按文件与工作表分别取含至少两个非空单元格的最上一行；标题独占行不算表头。
    sheet_rows: dict[tuple[str, int], int] = {}
    for n in nodes:
        if (m := re.fullmatch(r'(F\d+-S\d+)-[A-Z]+(\d+)', n.loc)) and n.text.strip():
            row = (m[1], int(m[2]))
            sheet_rows[row] = sheet_rows.get(row, 0) + 1
    first_rows: dict[str, int] = {}
    for (sheet, row), count in sheet_rows.items():
        if count >= 2:
            first_rows[sheet] = min(first_rows.get(sheet, row), row)
    headers = {n.loc for n in nodes if re.search(r'-R1-C\d+$', n.loc)}
    headers.update(n.loc for n in nodes
                   if (m := re.fullmatch(r'(F\d+-S\d+)-[A-Z]+(\d+)', n.loc))
                   and first_rows.get(m[1]) == int(m[2]))
    context = ner.cache_context()
    node_cache, same_compute = {}, {}
    cache_hits = cache_misses = 0
    for i, n in enumerate(nodes):
        if _NUMBER_ONLY.fullmatch(n.text):
            continue  # 纯数字节点仍执行前面的金额与编号规则，不运行名称识别。
        excluded_spans = [m.span() for value in exclusions for m in P.name_pattern(value).finditer(n.text)]
        residual = P.bilingual_label_text(ner.mask(n.text, occupied[i]))
        key = ner.cache_key(residual, context=context)
        predicted = _cached_entities((ner_cache or {}).get(n.loc), key, len(residual))
        if predicted is None:
            predicted = same_compute.get(key)
        if predicted is None:
            predicted = ner.recognize(residual)
            cache_misses += 1
        else:
            cache_hits += 1
        same_compute[key] = predicted
        node_cache[n.loc] = {'key': key, 'entities': [[e.start, e.end, e.label, e.score] for e in predicted]}
        for hit in predicted:
            if _blocked(occupied[i], excluded_spans, hit.start, hit.end):
                continue
            from app.redaction.dictionaries import is_known_place
            if is_known_place(n.text[hit.start:hit.end]) or detect.is_admin_city(n.text[hit.start:hit.end]):
                continue
            if hit.score >= ner.HIGH or (hit.score >= ner.MEDIUM and hit.label in ('ORG', 'PERSON')
                                         and (plain.short_name_slot(n.text, hit.start, hit.end)
                                              or _table_name_slot(slots.get(i), n.text, hit))):
                surface = n.text[hit.start:hit.end]
                if hit.label == 'ORG' and S.generic_reference(surface):
                    continue  # 部门、泛称（设备部、该公司）高置信也不是机构名称
                if hit.label in ('ORG', 'PERSON'):
                    ent = entity(surface, hit.label)
                    key = ent.key
                    ner_names.setdefault(key, (surface, hit.label))
                else:
                    key = detect.find_country(surface) or COUNTRY_UNKNOWN
                _accept([_Span(i, hit.start, hit.end, hit.label, key, 'ner')], occupied[i], spans)
            elif hit.score >= ner.MEDIUM:
                start, end = S.model_token(n.text, hit.start, hit.end) or (hit.start, hit.end)
                if _blocked(occupied[i], excluded_spans, start, end):
                    continue
                candidate = S.Suspect(start, end, 'ner')
                # 标准号、行业缩写与公共机构先静默排除，不进“已自动保留”清单
                if any(a <= start and end <= b for a, b in
                       [*S.public_institution_spans(n.text), *S.plain_content_spans(n.text)]):
                    continue
                if ordinary(n.loc, n.text, candidate):
                    continue
                if not S.plain_candidate(n.text, candidate, header=n.loc in headers):
                    ner_suspects.append(SuspectOut(n.loc, start, end, 'ner'))
    # V2-B-09：高置信的名称与签约方一样全文替换（含前面的节点），否则对照表中的真实值会被出口复检拦截。
    for i, n in enumerate(nodes):
        excluded_spans = [m.span() for value in exclusions for m in P.name_pattern(value).finditer(n.text)]
        _accept([_Span(i, m.start(), m.end(), label, key, 'ner')
                 for key, (surface, label) in ner_names.items() for m in P.name_pattern(surface).finditer(n.text)
                 if m.span() not in excluded_spans], occupied[i], spans, longest_first=True)
    ner_suspects = [s for s in ner_suspects if not _overlaps(occupied[locs[s.loc]], s.char_start, s.char_end)]

    # 已识别值的等价写法在本任务传播，不把全部形近字放进首次识别。
    from app.redaction.normalize import normalize_value
    from app.redaction.recheck import _normalized, _text_pattern
    eligible = []
    for i, node in enumerate(nodes):
        residual = list(node.text)
        for start, end in occupied[i]:
            residual[start:end] = ' ' * (end - start)
        if re.search(r'[A-Za-z0-9一-鿿]', ''.join(residual)):
            eligible.append(i)
    normalized_nodes = {(i, flag): _normalized(nodes[i].text, flag) for i in eligible for flag in (False, True)}
    money_nodes = {i for i in eligible if re.search(r'[叄貳陸萬億]|(?:[0-9].*[OoIl|SB]|[OoIl|SB].*[0-9])', nodes[i].text)}
    money_order = list(money_nodes)
    joined: dict[tuple[bool, bool], tuple[str, list[int]]] = {}

    def matches(order: list[int], flag: bool, pattern: re.Pattern, surface: str):
        """(段下标, 归一化段, 段内起点, 段内终点)，与逐段 finditer 的命中和顺序相同：各段以 \\x00 连接后整体匹配一次，
        传播用的正则不匹配 \\x00、没有行首行尾断言，命中不会跨段（长文档逐值 × 逐段，V31-U5F-03 续）。"""
        if '\x00' in surface or pattern.fullmatch('') is not None:
            for i in order:
                normalized = normalized_nodes[i, flag]
                for m in pattern.finditer(normalized.text):
                    yield i, normalized, m.start(), m.end()
            return
        key = (order is money_order, flag)
        if key not in joined:
            offsets, pos = [], 0
            for i in order:
                offsets.append(pos)
                pos += len(normalized_nodes[i, flag].text) + 1
            joined[key] = ('\x00'.join(normalized_nodes[i, flag].text for i in order), offsets)
        text, offsets = joined[key]
        for m in pattern.finditer(text):
            k = bisect.bisect_right(offsets, m.start()) - 1
            yield order[k], normalized_nodes[order[k], flag], m.start() - offsets[k], m.end() - offsets[k]

    propagated = set()
    for source in list(spans):
        if source.category not in ('ORG', 'PERSON', 'ADDR', 'NAME', 'TERM', 'ACCOUNT', 'PHONE', 'IDNO', 'REFNO', 'SWIFT', 'POSTCODE', 'AMOUNT', 'PRICE'):
            continue
        surface = nodes[source.node].text[source.start:source.end]
        if source.category in ('AMOUNT', 'PRICE') and not money_nodes:
            continue
        numeric = source.category in ('ACCOUNT', 'PHONE', 'IDNO', 'REFNO', 'SWIFT', 'POSTCODE')
        sensitive = P.single_english_word(surface) or surface.isascii() and surface.isupper() and len(surface) <= 6
        key = (source.category, surface)
        if key in propagated:
            continue
        propagated.add(key)
        needle = normalize_value(surface, preserve_case=sensitive)
        if numeric:
            needle = re.sub(r'[\s.\-]', '', normalize_value(surface, preserve_case=True)).upper()
            if len(needle) < 5:
                continue
            pattern = re.compile(r'(?<![A-Za-z0-9])' + r'[ \t.\-]*'.join(map(re.escape, needle)) + r'(?![A-Za-z0-9])', re.I)
        elif source.category in ('AMOUNT', 'PRICE') and re.fullmatch(r'[\d,. \t]+', surface):
            ocr = {'0': '[0Oo]', '1': '[1lI|]', '5': '[5S]', '8': '[8B]'}
            pattern = re.compile(r'(?<![\d.])(?<!\d,)' + ''.join(ocr.get(c, re.escape(c)) for c in surface) + r'(?![\d.,])')
        else:
            pattern = (re.compile(r'[ \t\u3000]*'.join(map(re.escape, needle)))
                       if source.category == 'PERSON' and re.fullmatch(r'[一-鿿]{2,3}', needle)
                       else _text_pattern(needle))
        order = money_order if source.category in ('AMOUNT', 'PRICE') else eligible
        flag = True if numeric or source.category in ('AMOUNT', 'PRICE') else sensitive
        for i, normalized, m_start, m_end in matches(order, flag, pattern, surface):
            node = nodes[i]
            start, end = normalized.index_map[m_start], normalized.index_map[m_end - 1] + 1
            if source.category in ('AMOUNT', 'PRICE'):
                # 仅在原位置币种、量级和数值相同的金额语境传播，不把条款编号或普通数量当金额。
                candidate = node.text[:start] + surface + node.text[end:]
                hits = [*detect.find_amounts(candidate, hints.get(i)), *detect.find_bare_amounts(candidate)]
                if not any(h.start == start and h.end == start + len(surface)
                           and h.value == source.value and h.currency == source.currency for h in hits):
                    continue
            if any(P.name_pattern(word).search(node.text[start:end]) for word in exclusions):
                continue
            # 已知整串优先于同类自动识别出的半个名称；人工 / 词条决定仍优先。
            contained = [s for s in spans if s.node == i and s.category == source.category
                         and start <= s.start and s.end <= end and (s.start, s.end) != (start, end)
                         and s.detected_by not in ('user', 'term')]
            for partial in contained:
                spans.remove(partial)
                occupied[i].remove((partial.start, partial.end))
            _accept([_Span(i, start, end, source.category, source.key, source.detected_by,
                           source.currency, source.value, source.term)], occupied[i], spans)
    # 主写法从原文片段取回；不把识别副本的半角/OCR 数字写进对照表。
    for entity in entities.values():
        for index, node in enumerate(nodes):
            start = node.text.find(entity.name)
            if start >= 0:
                entity.name = original_nodes[index].text[start:start + len(entity.name)]
                break
    nodes = original_nodes
    # V321-A-03：明确撤销的整段文字适用于全部自动来源；新手动补充仍可重新设为敏感信息。
    # 只比整段，不按包含关系移除其他敏感值；仍被其他替换引用的真实值继续由出口复检拦截。
    def revoked(s: _Span) -> bool:
        return s.detected_by != 'user' and P.normalize(_recognition_view(nodes[s.node].text[s.start:s.end])) in excluded

    spans = [s for s in spans if not revoked(s)]
    spans.sort(key=lambda s: (s.node, s.start))
    _apply_ours(entities, stance, overrides, {s.key for s in spans})
    _assign_countries(entities, nodes, spans)
    if overrides:
        for ent in entities.values():
            o = overrides.get(ent.key)
            if o is not None:
                ent.country = o.country or ent.country
                ent.org_type = o.org_type or ent.org_type
                ent.confirmed = o.confirmed
    if style not in ("review", "neutral"):
        raise ValueError("未知代号样式")
    found: list[SuspectOut] = [s for s in checksum_suspects
                             if not _overlaps(occupied[locs[s.loc]], s.char_start, s.char_end)]

    # 疑似遗漏：全部替换项确定之后，在每个节点未替换的文字上识别（9.5）
    lowercase_words = S.lowercase_evidence('\n'.join(n.text for n in nodes))
    for i, n in enumerate(nodes):
        excluded_spans = [m.span() for value in exclusions for m in P.name_pattern(value).finditer(n.text)]
        if _NUMBER_ONLY.fullmatch(n.text):
            # 纯数字节点跳过名称规则，但仍须执行独立长数字兜底（P1-01）；
            # 已识别的金额/单价/账号在 occupied[i] 中，数量与规格型号列按列义保持可读。
            if i not in safe_digit_nodes:
                for s in S._long_digit_candidates(S._mask(n.text, occupied[i]), context=n.text):
                    if (s.start, s.end) not in excluded_spans and not _overlaps(occupied[i], s.start, s.end):
                        found.append(SuspectOut(n.loc, s.start, s.end, s.reason))
            continue
        checksum_spans = [(s.char_start, s.char_end) for s in found
                          if s.loc == n.loc and s.reason == 'checksum_fail']
        # 无行政区、道路与楼层的楼盘名仅有后缀证据，沿用后缀型不确定名称。
        for start, end in detect.building_candidates(n.text):
            if not _blocked(occupied[i], excluded_spans, start, end):
                found.append(SuspectOut(n.loc, start, end, 'org_suffix'))
        plain_candidates = []
        found += [SuspectOut(n.loc, s.start, s.end, s.reason)
                            for s in S.find_suspects(n.text, occupied[i] + checksum_spans, derived=short_derived,
                                                     lowercase_words=lowercase_words, header=n.loc in headers,
                                                     auto_kept=plain_candidates)
                            if (s.start, s.end) not in excluded_spans
                            and not (i in safe_digit_nodes and s.reason == S.LONG_DIGITS)]
        if (span := _table_org_short(slots.get(i), n.text)) and not _blocked(occupied[i], excluded_spans, *span):
            if not any(s.loc == n.loc and (s.char_start, s.char_end) == span for s in found):
                found.append(SuspectOut(n.loc, *span, 'derived_name'))
        for candidate in plain_candidates:
            ordinary(n.loc, n.text, candidate)
        for h in detect.plain_person_values(n.text):
            if not _blocked(occupied[i], excluded_spans, h.start, h.end):
                auto_kept.append(SuspectOut(n.loc, h.start, h.end, 'ordinary_label_value', 'PERSON'))
        for h in detect.find_narrative_persons(n.text):
            if (not _blocked(occupied[i], excluded_spans, h.start, h.end)
                    and not any(s.loc == n.loc and s.char_start < h.end and h.start < s.char_end for s in found)):
                found.append(SuspectOut(n.loc, h.start, h.end, 'person_name'))
    for suspect in ner_suspects:
        text = nodes[locs[suspect.loc]].text[suspect.char_start:suspect.char_end]
        if S.common_english_fragment(text, lowercase_words):
            continue
        # 同一区间已由规则列疑似时沿用既有原因，模型只补缺口（只增不减）。
        if not any((s.loc, s.char_start, s.char_end) ==
                   (suspect.loc, suspect.char_start, suspect.char_end) for s in found):
            found.append(suspect)
    # 正文未变时，其他位置的人工替换不能通过改变 NER 上下文撤销已有不确定项。
    for s in prior_suspects:
        if (s.loc in locs and 0 <= s.char_start < s.char_end <= len(nodes[locs[s.loc]].text)
                and not _overlaps(occupied[locs[s.loc]], s.char_start, s.char_end)
                and not ordinary(s.loc, nodes[locs[s.loc]].text,
                                 S.Suspect(s.char_start, s.char_end, s.reason))
                and not any((x.loc, x.char_start, x.char_end) == (s.loc, s.char_start, s.char_end) for x in found)):
            found.append(SuspectOut(s.loc, s.char_start, s.char_end, s.reason))
    kept = {P.normalize(t) for t in keeps}
    uncertain = {}
    for suspect in found:
        surface = nodes[locs[suspect.loc]].text[suspect.char_start:suspect.char_end]
        suspect.category = S.default_category(surface, suspect.reason)
        # 主体派生、因太短只列为不确定项的字号，默认替换时沿用该主体的代号，模型能看懂指的是谁（V31Q-114 R6）
        owner = short_owner.get(P.normalize(surface)) if suspect.reason == 'derived_name' else None
        uncertain.setdefault(P.normalize(surface), (surface, suspect.category, owner if owner in entities else None))
    original_joined = _Joined([n.text for n in nodes])
    excluded_by_node = [[m.span() for value in exclusions for m in P.name_pattern(value).finditer(n.text)]
                        for n in nodes]
    for key, (surface, category, owner) in sorted(uncertain.items(), key=lambda pair: -len(pair[1][0])):
        if key in kept:
            continue
        for i, at in original_joined.by_node(P.name_pattern(surface)).items():
            _accept([_Span(i, s, e, 'ORG', owner, 'uncertain') if owner else _Span(i, s, e, category, key, 'uncertain')
                     for s, e in at if (s, e) not in excluded_by_node[i]], occupied[i], spans)
    spans.sort(key=lambda s: (s.node, s.start))
    result = _assemble(nodes, stance, entities, spans, main_prefix, style=style, pinned=pinned,
                       with_ratio=ratio and style == "review", date_shift_days=date_shift_days, docx=docx)
    # 自检闭环（V31-U5F-02）：用出口复检的同一套规则检查本次产出，漏网的按原位置补替换后重排，
    # 保证脱敏产出的正文本身一定通过出口复检；识别与复检两套规则今后再有出入，也不会变成拦截。
    for _ in range(3):
        extra = _closure_spans(nodes, result, spans, occupied, terms=[t.text for t in terms],
                               kept=[*keeps, *exclusions])
        extra = [s for s in extra if not revoked(s)]
        if not extra:
            break
        spans.extend(extra)
        spans.sort(key=lambda s: (s.node, s.start))
        result = _assemble(nodes, stance, entities, spans, main_prefix, style=style, pinned=pinned,
                           with_ratio=ratio and style == "review", date_shift_days=date_shift_days, docx=docx)
    result.suspects = found
    # 自动保留不写对照表、不加入出口豁免。若更高优先级在别处登记同词并回扫替换，以替换为准。
    unique_kept = {(s.loc, s.char_start, s.char_end): s for s in auto_kept
                   if not any(i.loc == s.loc and i.char_start < s.char_end and s.char_start < i.char_end
                              for i in result.items)}
    result.auto_kept = list(unique_kept.values())
    for loc, entry in node_cache.items():
        kept_at = [[s.char_start, s.char_end, s.reason, s.category]
                   for s in result.auto_kept if s.loc == loc]
        if kept_at:
            entry['auto_kept'] = kept_at
    result.ner_cache = node_cache
    result.ner_cache_hits, result.ner_cache_misses = cache_hits, cache_misses
    result.matched_terms = {s.term for s in spans if s.term}
    return result


def _apply_ours(entities: dict[str, _Entity], stance: str, overrides: dict[str, PartyOverride] | None,
                present: set[str]) -> None:
    """我方：有 overrides 时按用户的设置；否则已记住为我方、且在本文件中出现的名称优先，再按立场预选。"""
    orgs = [e for e in entities.values() if e.category == "ORG" and e.key in present]
    if overrides is not None:
        for ent in orgs:
            o = overrides.get(ent.key)
            ent.is_our = bool(o and o.is_our_party)
        return
    remembered = [e for e in orgs if e.term_our]
    if len(remembered) == 1:
        remembered[0].is_our = True
        return
    if len(remembered) > 1:
        labeled = [e for e in remembered if e.role_label != OTHER]
        if len(labeled) == 1:
            labeled[0].is_our = True
        return
    wanted = SELLER if stance == "sales" else BUYER if stance == "purchase" else None
    candidates = [e for e in orgs if wanted and e.role_label == wanted]
    if len(candidates) == 1:
        candidates[0].is_our = True


def _assign_countries(entities: dict[str, _Entity], nodes: list[NodeIn], spans: list[_Span]) -> None:
    """9.4：在主体所在行及其后的信息块中找国家；找不到时中文企业名视为中国，否则“国家未知”。"""
    first_node = {}
    for s in spans:
        first_node.setdefault(s.key, s.node)
    names = [x for e in entities.values() if e.category == "ORG" for x in (*e.surfaces, *e.aliases)]
    for ent in entities.values():
        if ent.category != "ORG":
            continue
        start = ent.block_node if ent.block_node is not None else first_node.get(ent.key)
        lines: list[str] = []
        if start is not None:
            lines.append(nodes[start].text)
            # 之后紧接着的信息行（电话、联系人等）继续往下看，只在地址、国家行中找；遇到其他内容即停止
            for n in nodes[start + 1:start + 1 + _BLOCK_MAX_LINES]:
                m = _INFO_LINE.match(n.text)
                if not m:
                    break
                if _ADDRESS_LABEL.match(m.group(1)):
                    lines.append(n.text)
        ent.country = P.detect_country(lines, names) or P.default_country(ent.name) or COUNTRY_UNKNOWN


def _ratio_inserts(nodes: list[NodeIn], spans: list[_Span], main_prefix: str | None, *,
                   docx: dict[str, tables.DocxCellContext] | None = None) -> dict[int, list[tuple[int, str]]]:
    """金额比例（9.6）：{节点下标: [(在原文中的插入位置, 比例文字)]}。比例只进入 redacted，不进入对照表和替换项。"""
    # 补充说明（NOTE）不参与金额比例（R4 4.1）：既不用来确定合同总价，自身金额也不加比例
    amounts = [ratio.AmountAt(s.node, detect.Hit(s.start, s.end, s.category, s.key, s.currency, s.value))
               for s in spans if s.category == "AMOUNT" and nodes[s.node].loc != "NOTE"
               and not nodes[s.node].text[:s.start].rstrip().endswith(('-', '−', '－', '(', '（'))]
    total = ratio.contract_total(nodes, amounts, main_prefix)
    out: dict[int, list[tuple[int, str]]] = {}
    if total is None:
        return out
    quote_locs = {loc for t in quotes.find_quote_tables(nodes, {}) for loc in t.row_locs}
    if docx:
        quote_locs.update(loc for t in quotes.find_quote_tables(nodes, {}, docx=docx) for loc in t.row_locs)
    for a in amounts:
        if nodes[a.node].loc not in quote_locs and ratio.applies(a.hit, total):
            pos = ratio.insert_position(nodes[a.node].text, a.hit.end)
            out.setdefault(a.node, []).append((pos, ratio.ratio_text(a.hit.value, total[1])))  # type: ignore[arg-type]
    return out


def _render(text: str, items: list[ItemOut], inserts: list[tuple[int, str]]) -> str:
    """按原文位置换上代号并插入比例文字。插入位置落在某个替换项内部时移到该项之后。"""
    edits = [(it.char_start, it.char_end, it.placeholder, 1) for it in items]
    for pos, extra in inserts:
        inside = next((it for it in items if it.char_start < pos < it.char_end), None)
        pos = inside.char_end if inside else pos
        edits.append((pos, pos, extra, 0))
    out: list[str] = []
    cur = 0
    for start, end, new, _order in sorted(edits, key=lambda e: (e[0], e[3])):
        start = max(start, cur)
        out.append(text[cur:start])
        out.append(new)
        cur = max(cur, end)
    out.append(text[cur:])
    return "".join(out)


def redacted_to_original(text, items, inserts):
    """与 _render 相同的编辑顺序；代号字符指向整段原文，比例字符指向空区间。"""
    edits = [(it.char_start, it.char_end, it.placeholder, 1) for it in items]
    for pos, extra in inserts:
        inside = next((it for it in items if it.char_start < pos < it.char_end), None)
        pos = inside.char_end if inside else pos
        edits.append((pos, pos, extra, 0))
    out, cur = [], 0
    for start, end, value, order in sorted(edits, key=lambda e: (e[0], e[3])):
        start = max(start, cur)
        out.extend((i, i + 1) for i in range(cur, start))
        out.extend([(start, end)] * len(value))
        cur = max(cur, end)
    out.extend((i, i + 1) for i in range(cur, len(text)))
    return out


def load_local_values(db, task_id, loc):
    """共用代号只取本节点的唯一规范值，重复写法保留首次原文。"""
    if not loc:
        return {}
    items = list(db.scalars(select(RedactionItem).where(RedactionItem.task_id == task_id,
        RedactionItem.loc == loc, RedactionItem.category.in_([*FIXED, ADDR]))
        .order_by(RedactionItem.char_start, RedactionItem.id)))
    if not items:
        return {}  # 普通问题不需要节点原文；清理后的报告继续只用引用快照。
    encrypted = db.scalar(select(DocNode.text_enc).where(DocNode.task_id == task_id, DocNode.loc == loc))
    if encrypted is None:
        return {}
    text = crypto.decrypt_text(encrypted)
    grouped = {}
    for item in items:
        surface = text[item.char_start:item.char_end]
        canonical = detect._norm_key(surface) if item.category in ('PHONE', 'IDNO', 'POSTCODE') else P.normalize(surface)
        grouped.setdefault(item.placeholder, {}).setdefault(canonical, surface)
    return {code: next(iter(values.values())) for code, values in grouped.items() if len(values) == 1}


def _assemble(nodes: list[NodeIn], stance: str, entities: dict[str, _Entity], spans: list[_Span],
              main_prefix: str | None, *, style: str = "review", pinned: dict[str, str] | None = None,
              with_ratio: bool = True, date_shift_days: int = 0,
              docx: dict[str, tables.DocxCellContext] | None = None) -> RedactionResult:
    ours = [e for e in entities.values() if e.is_our]
    if len(ours) > 1:
        raise ValueError("我方只能有一个")
    alloc = NeutralAllocator() if style == "neutral" else Allocator()
    if style == "neutral" or pinned:
        alloc.seed(pinned or {})
    mapping: dict[str, str] = dict(pinned or {}) if style == "neutral" else {}
    extra: dict[str, list[str]] = {}
    items: list[ItemOut] = []
    party_order: list[str] = []
    codes: dict[str, str] = {}
    counterpart = []
    if len(ours) == 1 and ours[0].role_label in ("甲方", "乙方"):
        opposite = "乙方" if ours[0].role_label == "甲方" else "甲方"
        counterpart = [e.key for e in entities.values() if e.category == "ORG" and e.role_label == opposite]

    def remember(code: str, primary: str | None, surface: str) -> None:
        if primary is not None and code not in mapping:
            mapping[code] = primary
        if surface != mapping.get(code) and surface not in extra.setdefault(code, []):
            extra[code].append(surface)

    for s in spans:
        node = nodes[s.node]
        surface = node.text[s.start:s.end]
        category = s.category
        if category == "ORG":
            ent = entities[s.key]
            if ent.is_our:
                category, code = "OUR", alloc.our(ent.key)
            else:
                role = code_role(ent.role_label, stance, ent.org_type)
                if len(counterpart) == 1 and ent.key in counterpart:
                    role = {"purchase": "供应商", "sales": "客户"}.get(stance, "公司")
                code = alloc.org(ent.key, role)
            if ent.key not in codes:
                codes[ent.key] = code
                party_order.append(ent.key)
            remember(code, ent.name, surface)
        elif category == 'DATE':
            code = dates.render(surface, date.fromisoformat(s.key) + timedelta(days=date_shift_days))
            if style == "neutral":
                # 会话的对照表只增：同一对日期不重复记，新的一对接在已有序号之后，旧消息的日期照常还原
                if not any(k.startswith(code + '#D') and v == surface for k, v in mapping.items()):
                    mapping[f'{code}#D{_date_index(mapping) + 1}'] = surface
            else:
                mapping[f'{code}#D{sum(it.category == "DATE" for it in items) + 1}'] = surface
        elif category in FIXED:
            # V36-R-02：审核任务也按对象编号，同一号码换了空格、短横线写法仍是同一个代号
            identity = detect._norm_key(surface) if category in ('PHONE', 'IDNO', 'POSTCODE') else P.normalize(surface)
            code = (alloc.fixed(category, surface) if style == "neutral"
                    else alloc.fixed(category, identity, surface))
            remember(code, surface, surface)
        elif category == ADDR:
            code = (alloc.address(s.key, surface) if style == "neutral"
                    else alloc.address(s.key, P.normalize(surface), surface))
            remember(code, surface, surface)
            for start, end in detect.address_extension_parts(node.text):
                if s.start <= start and end <= s.end:
                    remember(code, None, node.text[start:end].strip())
        else:
            primary = entities[s.key].name if s.key in entities and category in ("PERSON", "CUSTOM") else surface
            code = (alloc.numbered(category, primary) if style == "neutral"
                    else alloc.numbered(category, s.key, primary))
            remember(code, primary, surface)
        items.append(ItemOut(node.loc, s.start, s.end, category, code, s.detected_by))

    for code, values in extra.items():
        if style == "neutral":
            known = [v for k, v in mapping.items() if k.startswith(code + "#")]
            values = known + [v for v in values if v not in known]
        for n, value in enumerate(values, start=1):
            mapping[f"{code}#{n}"] = value

    if style == "review" and pinned:
        # 首次送审后对照表只增（V36-R-01）：本次不再出现的旧代号连同其他写法保留，只用于旧轮次、追问的还原；
        # 明确保留或撤销的原文按 V31Q-18 不参与拦截。追问代号与特殊键由 _write_map 保留。
        bases = {key.split("#", 1)[0] for key in mapping}
        for key, value in pinned.items():
            base = key.split("#", 1)[0]
            if not key.startswith("@") and chat_number(base) is None and base not in bases:
                mapping[key] = value

    inserts = _ratio_inserts(nodes, spans, main_prefix, docx=docx) if with_ratio else {}
    by_node: dict[str, list[ItemOut]] = {}
    for it in items:
        by_node.setdefault(it.loc, []).append(it)
    redacted = {n.loc: _render(n.text, by_node.get(n.loc, []), inserts.get(i, [])) for i, n in enumerate(nodes)}

    parties = [
        PartyOut(key=k, code=codes[k], role_label=entities[k].role_label, country=entities[k].country,
                 org_type=entities[k].org_type, is_our_party=entities[k].is_our, confirmed=entities[k].confirmed)
        for k in party_order
    ]
    return RedactionResult(parties=parties, items=items, mapping=mapping, redacted=redacted)


def _date_index(mapping: dict[str, str]) -> int:
    return max((int(m[1]) for key in mapping if (m := re.search(r'#D(\d+)$', key))), default=0)


def shift_choices(texts: Sequence[str] = ()) -> list[int]:
    """可选的平移天数（±8～52 周）；去掉会把文中某个日期平移成另一个原日期的值（两日期恰好相隔整周时），
    否则平移后的文字等于原日期，出口复检会拦下且用户无从处理（V34Q-22 附）。"""
    seen = {h.value for t in texts for h in dates.find_dates(t or '')}
    gaps = {abs((a - b).days) for a in seen for b in seen}
    choices = [7 * w for w in (*range(-52, -7), *range(8, 53)) if abs(7 * w) not in gaps]
    return choices or [7 * w for w in (*range(-52, -7), *range(8, 53))]


def new_shift_days(db: Session, texts: Sequence[str] = ()) -> int:
    """按全局开关决定一次平移天数：关闭时为 0（之后固定，不中途开启）。"""
    if not get_setting(db, 'redaction.date_shift'):
        return 0
    return secrets.choice(shift_choices(texts))


def outbound_text(nodes: list[NodeIn], parties: list[outbound.PartyInfo], redacted: dict[str, str],
                  *, docx_grids: list[dict] | None = None) -> str:
    """9.7 外发文本：【主体说明】+ 各正文节点一行，报价明细表整表换成一行汇总。nodes 为原文。"""
    docx = tables.docx_contexts(nodes, docx_grids) if docx_grids else None
    return outbound.build(
        parties,
        [(n.loc, n.clause_no, redacted.get(n.loc, "")) for n in nodes],
        quotes.find_quote_tables(nodes, redacted, docx=docx),
        docx=docx,
    )


# ---------------------------------------------------------------- 数据库


def _scope(task: Task) -> tuple:
    """标书项目只对招标文件整份脱敏；投标文件只对待发送片段脱敏（V34-B-05），不进入整份流程。"""
    return (TaskFile.bidder_id.is_(None),) if task.kind == "bid" else ()


def _docx_grids(db: Session, task: Task) -> list[dict]:
    return [grid for grid in db.scalars(select(TaskFile.docx_grid).where(
        TaskFile.task_id == task.id, *_scope(task))) if grid]


def _body_rows(db: Session, task_id: uuid.UUID) -> list[DocNode]:
    return list(db.scalars(
        select(DocNode)
        .join(TaskFile, TaskFile.id == DocNode.file_id)
        .where(DocNode.task_id == task_id, DocNode.part == "body")
        .order_by(TaskFile.seq, DocNode.ord)
    ))


def _node_texts(rows: list[DocNode]) -> dict[str, str]:
    return {r.loc: crypto.decrypt_text(r.text_enc) if r.text_enc is not None else "" for r in rows}


def _texts_with_note(rows: list[DocNode], task: Task) -> dict[str, str]:
    """NOTE 原文只在内存中解密；追加在正文之后，不创建 doc_nodes 行。"""
    texts = _node_texts(rows)
    if task.user_note_enc is not None:
        texts["NOTE"] = crypto.decrypt_text(task.user_note_enc)
    return texts


def task_texts(db: Session, task: Task) -> dict[str, str]:
    """同 _texts_with_note(_body_rows(…))，只取位置与密文、不建 ORM 对象：长文档一次决定要读好几遍正文，
    ORM 每遍约多 60 ms（V31-U5F-03 续）。"""
    texts = {loc: crypto.decrypt_text(enc) if enc is not None else "" for loc, enc in db.execute(
        select(DocNode.loc, DocNode.text_enc)
        .join(TaskFile, TaskFile.id == DocNode.file_id)
        .where(DocNode.task_id == task.id, DocNode.part == "body", *_scope(task))
        .order_by(TaskFile.seq, DocNode.ord))}
    if task.user_note_enc is not None:
        texts["NOTE"] = crypto.decrypt_text(task.user_note_enc)
    return texts


_NER_ENTRIES: 'OrderedDict[tuple, dict | None]' = OrderedDict()
_NER_ENTRIES_MAX = 100000


def _ner_entries(db: Session, task_id: uuid.UUID) -> tuple[dict[str, uuid.UUID], dict[str, dict]]:
    """各段实体识别缓存：({loc: 行 id}, {loc: 解密后的内容})。解密结果按（行 id, 更新时间）缓存在进程内，
    只含位置、类别、分数与缓存键摘要，不含原文；每次决定只取回、解密变了的行（V31-U5F-03 续）。
    解密失败的行没有内容，由本次重算覆盖。返回的内容只读。"""
    rows = db.execute(select(NerNodeResult.id, NerNodeResult.loc, NerNodeResult.updated_at)
                      .where(NerNodeResult.task_id == task_id)).all()
    missing = [rid for rid, _loc, at in rows if (rid, at) not in _NER_ENTRIES]
    fetched = {}
    for start in range(0, len(missing), 1000):
        for rid, at, blob in db.execute(select(NerNodeResult.id, NerNodeResult.updated_at, NerNodeResult.data_enc)
                                        .where(NerNodeResult.id.in_(missing[start:start + 1000]))):
            try:
                entry = json.loads(crypto.decrypt_text(blob))
            except (crypto.DecryptionError, UnicodeError, ValueError, TypeError):
                entry = None  # 不记录密文、键或节点文字；同一事务中以重算结果覆盖。
            fetched[rid] = entry
            _NER_ENTRIES[rid, at] = entry
            if len(_NER_ENTRIES) > _NER_ENTRIES_MAX:
                _NER_ENTRIES.popitem(last=False)
    ids, entries = {}, {}
    for rid, loc, at in rows:
        ids[loc] = rid
        entry = fetched[rid] if rid in fetched else _NER_ENTRIES.get((rid, at))
        if entry is not None:
            entries[loc] = entry
    return ids, entries


def _load_terms(db: Session, user_id: uuid.UUID | None = None) -> list[Term]:
    """启用中的已记住名称与自定义敏感词，解密到内存（18.12），不写日志。"""
    rows = list(db.scalars(select(RedactionTerm).where(RedactionTerm.enabled.is_(True)).order_by(
        RedactionTerm.created_at, RedactionTerm.id)))
    texts = {r.id: crypto.decrypt_text(r.term_enc) for r in rows}
    primary = {r.term_hash: texts[r.id] for r in rows if r.kind == 'learned' and not r.alias_of}
    for r in rows:
        if r.alias_of:
            # 主行已删或关闭时，同组启用别名仍共用首个有效写法，不恢复关闭行。
            primary.setdefault(r.alias_of, texts[r.id])
    # 旧学习记录只属于原记录人；没有记录人的旧值不提升为公司预置。
    return [Term(texts[r.id], r.kind, r.category,
                 r.is_company_our_party or (user_id is not None and (
                     str(user_id) in r.our_party_user_ids or (r.is_our_party and r.created_by == user_id))),
                 primary.get(r.alias_of) if r.alias_of else None) for r in rows]


def _user_terms(db: Session, task_id: uuid.UUID, texts: dict[str, str]) -> list[UserTerm]:
    """本任务的用户词条：detected_by="user" 的替换项在原文中的文字，按（规范形式, 类别）去重（Q-70 ②）。"""
    out: list[UserTerm] = []
    seen: set[tuple[str, str]] = set()
    rows = db.scalars(select(RedactionItem).where(RedactionItem.task_id == task_id, RedactionItem.detected_by == "user")
                      .order_by(RedactionItem.id))
    # 归在签约方代号下的用户写法是该方的变体：下次重算仍并入该方（同一代号），见 UserTerm.alias_of
    codes = set(db.scalars(select(Party.code).where(Party.task_id == task_id)))
    names = {code: value for code, value in load_redaction_map(db, task_id).items() if code in codes} if codes else {}
    for r in rows:
        text = texts.get(r.loc, "")[r.char_start:r.char_end]
        category = "ORG" if r.category == "OUR" else r.category
        categories = NEUTRAL_CATEGORIES.values() if r.placeholder.startswith('[[') else (*USER_CATEGORIES, 'NAME', 'TERM')
        if not text.strip() or category not in categories:
            continue
        key = (P.normalize(text), category)
        if key not in seen:
            seen.add(key)
            owner = names.get(r.placeholder) if category == 'ORG' else None
            out.append(UserTerm(text, category, owner if owner and P.normalize(owner) != key[0] else None))
    return out


def _main_prefix(db: Session, task_id: uuid.UUID) -> str | None:
    seq = db.scalar(select(TaskFile.seq).where(TaskFile.task_id == task_id, TaskFile.is_main.is_(True)))
    return f"F{seq}-" if seq is not None else None


def _write_map(db: Session, task_id: uuid.UUID, mapping: dict[str, str]) -> None:
    """重算脱敏时整体替换对照表，但保留追问写入的条目（chat_number 不为空的代号，Q-97），使旧对话仍可还原。"""
    kept = {k: v for k, v in _load_full_map(db, task_id).items()
            if (chat_number(k) is not None or k.startswith('@')) and k not in mapping}
    write_full_map(db, task_id, {**mapping, **kept})


def write_full_map(db: Session, task_id: uuid.UUID, mapping: dict[str, str]) -> None:
    blob = crypto.encrypt_text(json.dumps(mapping, ensure_ascii=False, sort_keys=True))
    row = db.get(RedactionMap, task_id)
    if row is None:
        db.add(RedactionMap(task_id=task_id, map_enc=blob))
    else:
        row.map_enc = blob


def _load_full_map(db: Session, task_id: uuid.UUID) -> dict[str, str]:
    row = db.get(RedactionMap, task_id)
    if row is None:
        return {}
    return json.loads(crypto.decrypt_text(row.map_enc))


def uncovered_session_values(db: Session, task: Task, values: Sequence[str]) -> set[str]:
    """只读检查会话文件中尚未替换的同一文字。"""
    if not values:
        return set()
    texts = task_texts(db, task)
    if not texts:
        return set()
    covered: dict[str, list[tuple[int, int]]] = {}
    for loc, start, end in db.execute(select(RedactionItem.loc, RedactionItem.char_start, RedactionItem.char_end)
                                     .where(RedactionItem.task_id == task.id)):
        covered.setdefault(loc, []).append((start, end))
    kept = {P.normalize(value) for value in load_kept_values(db, task.id, texts=texts)}
    locs = [loc for loc in texts if loc != "NOTE"]
    joined = _Joined([_recognition_view(texts[loc]) for loc in locs])
    uncovered = set()
    for value in values:
        if not value.strip() or P.normalize(value) in kept:
            continue
        matches = joined.by_node(_user_pattern(_recognition_view(value)))
        for index, spans in matches.items():
            ranges = covered.get(locs[index], ())
            if any(not any(start <= a and b <= end for start, end in ranges) for a, b in spans):
                uncovered.add(value)
                break
    return uncovered


def cover_session_values(db: Session, task: Task, extra: Sequence[UserTerm] = ()) -> int:
    """调用方已持有助手任务行与对照表的锁。"""
    from app.assistant.prompt import fixed_prompt_text
    from app.security.errors import AppError

    candidates = {value: UserTerm(value, NeutralAllocator.category(code))
                  for code, value in _load_full_map(db, task.id).items()
                  if value.strip() and not code.startswith('@') and not re.search(r'#D\d+$', code)}
    candidates.update((term.text, term) for term in extra)
    uncovered = uncovered_session_values(db, task, [term.text for term in candidates.values()])
    terms = [term for term in candidates.values() if term.text in uncovered]
    kept = {P.normalize(value) for value in load_kept_values(db, task.id)} if extra else set()
    guarded = [term.text for term in (*extra, *terms) if P.normalize(term.text) not in kept]
    if guarded and any(r.category == "MAP" for r in recheck(fixed_prompt_text(), real_values=guarded, terms=[])):
        raise AppError(422, "TERM_IN_PROMPT", "所选文字在助手提示中也会出现，请改选“不替换”")
    if not terms:
        return 0
    existing = _existing_parties(db, task)
    _run(db, task, _current_overrides(existing), existing, terms)
    return len(terms)


def _write_suspects(db: Session, task_id: uuid.UUID, found: list[SuspectOut], texts: dict[str, str]) -> None:
    """与上次相同位置、相同原因的疑似遗漏保留原 id 和决定；不再出现的删除；新出现的为 pending（设计 M4.md 第四节）。"""
    old = {(r.loc, r.char_start, r.char_end, r.reason): r
           for r in db.scalars(select(RedactionSuspect).where(RedactionSuspect.task_id == task_id))}
    ignored = {P.normalize(texts.get(r.loc, '')[r.char_start:r.char_end]): r
               for r in old.values() if r.decision == 'ignore'}
    user_items = list(db.scalars(select(RedactionItem).where(RedactionItem.task_id == task_id,
                                                           RedactionItem.detected_by == 'user')))
    seen: set[tuple[str, int, int, str]] = set()
    for s in found:
        key = (s.loc, s.char_start, s.char_end, s.reason)
        if key in seen:
            continue
        seen.add(key)
        row = old.get(key)
        if row is None:
            kept = ignored.get(P.normalize(texts.get(s.loc, '')[s.char_start:s.char_end]))
            db.add(RedactionSuspect(task_id=task_id, loc=s.loc, char_start=s.char_start, char_end=s.char_end,
                                    reason=s.reason, decision='ignore' if kept else 'pending',
                                    decided_by=kept.decided_by if kept else None,
                                    decided_at=kept.decided_at if kept else None))
        elif row.decision == "replace":
            # 选了“替换”却仍被列出，说明文字没有被替换掉：退回待处理，不能当作已处理而外发
            row.decision, row.category, row.decided_by, row.decided_at = "pending", None, None, None
    for key, row in old.items():
        if key not in seen:
            # V31Q-21：保留仍由用户词条覆盖的 replace 行供按组统计；不再覆盖时正常清除。
            if not (row.decision == 'replace' and any(i.loc == row.loc and i.char_start <= row.char_start
                                                     and i.char_end >= row.char_end for i in user_items)):
                db.delete(row)
    db.flush()


def _codes_frozen(db: Session, task: Task, style: str) -> bool:
    """文件审核任务送审过（已有轮次）后，重算只增不改代号：旧轮次的问题、追问与增量复审都以代号形式保存（V36-R-01）。
    首次送审之前仍按首次出现顺序整份重排。"""
    from app.db.models import ReviewRun
    return (style == 'review' and task.kind != 'assistant'
            and db.scalar(select(ReviewRun.id).where(ReviewRun.task_id == task.id).limit(1)) is not None)


def _run(db: Session, task: Task, overrides: dict[str, PartyOverride] | None,
         existing: dict[str, Party], extra_terms: Sequence[UserTerm] = (), *,
         style: str | None = None, pin: bool | None = None) -> RedactionResult:
    style = style or ("neutral" if task.kind == "assistant" else "review")
    pin = task.kind == "assistant" if pin is None else pin
    rows = db.execute(
        select(DocNode.id, DocNode.loc, DocNode.text_enc, DocNode.clause_no, DocNode.kind, DocNode.redacted_text, DocNode.bbox)
        .join(TaskFile, TaskFile.id == DocNode.file_id)
        .where(DocNode.task_id == task.id, DocNode.part == "body", *_scope(task))
        .order_by(TaskFile.seq, DocNode.ord)).all()
    texts = _texts_with_note(rows, task)
    nodes = [NodeIn(r.loc, texts[r.loc], r.clause_no, r.kind, r.bbox) for r in rows]
    if texts.get("NOTE"):
        nodes.append(NodeIn("NOTE", texts["NOTE"], None))
    user_terms = _user_terms(db, task.id, texts)
    meeting_names = []
    if task.kind == 'assistant':
        from app.assistant.meeting import names
        meeting_names = names(db, task)
        user_terms += [UserTerm(name, 'PERSON') for name in meeting_names]
    seen = {(P.normalize(u.text), u.category) for u in user_terms}
    user_terms += [u for u in extra_terms if (P.normalize(u.text), u.category) not in seen]
    cached_ids, cached = _ner_entries(db, task.id)
    from app.redaction import keep_terms
    full_map = _load_full_map(db, task.id)
    shift_days = 0
    if style == 'review' and task.kind != 'assistant' and get_setting(db, 'redaction.date_shift'):
        # 首次开启后的重算固定坐标，后续追问预览和发送使用同一个偏移。
        shift_days = int(full_map.get('@date_shift_days') or secrets.choice(shift_choices(list(texts.values()))))
    elif task.kind == 'assistant' and task.purpose == 'chat':
        # 会话只在首次脱敏时按开关决定并写入，之后固定；对照表非空且没有该键的旧会话永不平移（V32-A-02）
        if '@date_shift_days' in full_map:
            shift_days = int(full_map['@date_shift_days'] or 0)
        elif not full_map:
            shift_days = new_shift_days(db)
            full_map = {'@date_shift_days': str(shift_days)}
            write_full_map(db, task.id, full_map)
    memory = keep_terms.effective(db, task.owner_id)
    user_keeps = [texts.get(r.loc, '')[r.char_start:r.char_end] for r in db.scalars(
                         select(RedactionSuspect).where(RedactionSuspect.task_id == task.id,
                                                       RedactionSuspect.decision == 'ignore'))]
    options = dict(terms=_load_terms(db, task.owner_id), overrides=overrides, user_terms=user_terms,
                   prior_suspects=[SuspectOut(r.loc, r.char_start, r.char_end, r.reason) for r in db.scalars(
                       select(RedactionSuspect).where(RedactionSuspect.task_id == task.id,
                                                     RedactionSuspect.decision.in_(["pending", "ignore"])))],
                   mask_quantity=bool(get_setting(db, 'redaction.mask_quantity')),
                   exclusions=[crypto.decrypt_text(e.text_enc) for e in db.scalars(
                       select(RedactionExclusion).where(
                           RedactionExclusion.task_id == task.id,
                           RedactionExclusion.scope == "revoke",
                       ))],
                   main_prefix=_main_prefix(db, task.id), style=style, date_shift_days=shift_days,
                   pinned=_load_full_map(db, task.id) if pin or _codes_frozen(db, task, style) else None,
                   ratio=style == 'review')
    keeps = [*user_keeps, *memory.values()]
    result = compute(nodes, task.stance, **options, keeps=keeps, ner_cache=cached,
                     docx_grids=_docx_grids(db, task))
    if shift_days:
        result.mapping['@date_shift_days'] = str(shift_days)
    user_keys = {P.normalize(t) for t in user_keeps}
    result.kept_memory = {term_hash(texts[s.loc][s.char_start:s.char_end]) for s in result.suspects
                          if P.normalize(texts[s.loc][s.char_start:s.char_end]) in memory
                          and P.normalize(texts[s.loc][s.char_start:s.char_end]) not in user_keys
                          and not any(i.loc == s.loc and i.char_start < s.char_end and i.char_end > s.char_start for i in result.items)}

    changed = []
    for loc, entry in result.ner_cache.items():
        if cached.get(loc) != entry:
            blob = crypto.encrypt_text(json.dumps(entry, ensure_ascii=False))
            if loc in cached_ids:
                changed.append({'id': cached_ids[loc], 'data_enc': blob, 'updated_at': utcnow()})
            else:
                db.add(NerNodeResult(task_id=task.id, loc=loc, data_enc=blob, updated_at=utcnow()))
    if changed:
        db.execute(update(NerNodeResult), changed)
    # "B|" 开头的是标书片段的识别结果（bid/model.py），不归整份脱敏管理
    stale = [rid for loc, rid in cached_ids.items() if loc not in result.ner_cache and not loc.startswith('B|')]
    if stale:
        db.execute(delete(NerNodeResult).where(NerNodeResult.id.in_(stale)))
    logger.debug('实体识别缓存：命中=%d，重算=%d', result.ner_cache_hits, result.ner_cache_misses)

    if meeting_names:
        # 姓名可以只存在于发言人标签中，没有正文区间；仍分配同一 PERSON 对照表代号。
        allocator = NeutralAllocator()
        allocator.seed({**full_map, **result.mapping})
        for name in meeting_names:
            code = allocator.numbered('PERSON', name)
            result.mapping[code] = name
    _write_redacted(db, {r.id: result.redacted[r.loc] for r in rows if r.redacted_text != result.redacted[r.loc]})
    task.user_note_redacted = result.redacted.get("NOTE")
    db.execute(delete(RedactionItem).where(RedactionItem.task_id == task.id))
    db.add_all(RedactionItem(task_id=task.id, loc=i.loc, char_start=i.char_start, char_end=i.char_end,
                             category=i.category, placeholder=i.placeholder, detected_by=i.detected_by)
               for i in result.items)
    _write_map(db, task.id, result.mapping)
    _write_suspects(db, task.id, result.suspects, texts)
    # 外发正文可能因此变化：材料版本 +1，已打开的预览据此失效（V32-A-01）
    task.material_version = (task.material_version or 0) + 1

    # 签约方：沿用原来的行（id 不变），先把代号改成临时值，避免交换代号时触发唯一约束
    for row in existing.values():
        row.code = f"~{row.id.hex[:24]}"
    db.flush()
    kept = set()
    for p in result.parties:
        row = existing.get(p.key)
        if row is None:
            row = Party(task_id=task.id)
            db.add(row)
        kept.add(p.key)
        row.code, row.role_label, row.country, row.org_type = p.code, p.role_label, p.country, p.org_type
        row.is_our_party, row.confirmed = p.is_our_party, p.confirmed
    for key, row in existing.items():
        if key not in kept:
            db.delete(row)
    db.flush()
    return result


def _write_redacted(db: Session, changed: dict[int, str]) -> None:
    """只写回脱敏文本变了的段（长文档一次决定通常只变几段，不再整份载入、刷新 ORM 对象，V31-U5F-03 续）；
    本会话已载入的同一行同步新值，之后的 ORM 读取不会拿到旧文本。"""
    if not changed:
        return
    table = DocNode.__table__
    db.execute(table.update().where(table.c.id == bindparam('b_id')).values(redacted_text=bindparam('b_text')),
               [{'b_id': node_id, 'b_text': text} for node_id, text in changed.items()])
    for obj in list(db.identity_map.values()):
        if isinstance(obj, DocNode) and obj.id in changed:
            set_committed_value(obj, 'redacted_text', changed[obj.id])


def _count_hits(db: Session, matched: set[str]) -> None:
    """命中计数（9.10、18.12、Q-73 ④）：每个命中的已记住名称、自定义敏感词 hit_count + 1，记下命中时间。"""
    if not matched:
        return
    rows = db.execute(select(RedactionTerm.id, RedactionTerm.term_enc).where(RedactionTerm.enabled.is_(True))).all()
    ids = [rid for rid, blob in rows if P.normalize(crypto.decrypt_text(blob)) in matched]
    if ids:
        db.execute(update(RedactionTerm).where(RedactionTerm.id.in_(ids))
                   .values(hit_count=RedactionTerm.hit_count + 1, last_hit_at=utcnow()))


def _vector_kept_spans(db: Session, task: Task) -> set[tuple[str, int, int]]:
    """只读兼容旧任务的加密保留标记；B-06 后不再生成，重算按当前规则替换。"""
    spans = set()
    for loc, data in _ner_entries(db, task.id)[1].items():
        try:
            spans.update((loc, start, end) for start, end in data.get('vector_kept', []))
        except (ValueError, TypeError, AttributeError):
            pass
    return spans


def _uncovered_table_org(db: Session, task: Task, items: list[RedactionItem]) -> bool:
    """识别旧草稿中还未生成不确定项的机构简称。"""
    rows = db.execute(
        select(DocNode.loc, DocNode.text_enc).join(TaskFile, TaskFile.id == DocNode.file_id)
        .where(DocNode.task_id == task.id, DocNode.part == 'body', DocNode.text_enc.is_not(None),
               DocNode.kind.in_(('table_cell', 'sheet_cell')), *_scope(task)))
    nodes = [NodeIn(loc, _recognition_view(crypto.decrypt_text(blob))) for loc, blob in rows]
    docx = tables.docx_contexts(nodes, _docx_grids(db, task))
    slots = tables.information_slots(nodes, _complete_label, _has_label, docx=docx)
    occupied: dict[str, list[tuple[int, int]]] = {}
    for item in items:
        occupied.setdefault(item.loc, []).append((item.char_start, item.char_end))
    candidates = []
    for i, slot in slots.items():
        node = nodes[i]
        if (span := _table_org_short(slot, node.text)) and not _overlaps(occupied.get(node.loc, []), *span):
            candidates.append(P.normalize(node.text[span[0]:span[1]]))
    if not candidates:
        return False
    from app.redaction.keep_terms import effective
    kept = {P.normalize(value) for value in load_kept_values(db, task.id)}
    kept.update(P.normalize(value) for value in effective(db, task.owner_id).values())
    return any(value not in kept for value in candidates)


def ensure_default_replacements(db: Session, task: Task) -> None:
    """V31Q-16：升级前留下的 pending 在确认时补算，不能只移除旧发送闸门。
    按记忆或本机判断保留的 pending 本来就不替换（与页面 kept_by 判断相同），不算“未补算”；
    否则带这类保留项的任务每次确认都要整份重算（V31-U5F-03 测试机：10 万字一次 45～67 秒）。"""
    items = list(db.scalars(select(RedactionItem).where(RedactionItem.task_id == task.id)))
    pending = db.scalars(select(RedactionSuspect).where(RedactionSuspect.task_id == task.id,
                                                     RedactionSuspect.decision == 'pending'))
    uncovered = [s for s in pending if not any(i.loc == s.loc and i.char_start <= s.char_start and i.char_end >= s.char_end
                                               for i in items)]
    if uncovered:
        from app.redaction.keep_terms import effective
        texts = task_texts(db, task)
        memory = effective(db, task.owner_id)
        uncovered = [s for s in uncovered if P.normalize(texts.get(s.loc, "")[s.char_start:s.char_end]) not in memory]
    if uncovered:
        vector_spans = _vector_kept_spans(db, task)
        uncovered = [s for s in uncovered if (s.loc, s.char_start, s.char_end) not in vector_spans]
    # 旧版曾将页眉页脚识别为主体或词条。仅在确认旧草稿时按正文重算，不改历史轮次和原件。
    legacy_story = any(outbound.docx_story_loc(item.loc) for item in items)
    if uncovered or legacy_story or _uncovered_table_org(db, task, items):
        existing = _existing_parties(db, task)
        _run(db, task, _current_overrides(existing), existing)


def refresh_if_blocked(db: Session, task: Task, *, already_blocked: bool = False) -> None:
    """确认发送前：已存的脱敏结果过不了出口复检时，按当前规则重算一次（保留用户决定）。
    脱敏规则升级后旧任务的结果不会自动更新，重算后自检闭环保证正文通过复检（V31-U5F-02）。调用方持有任务行锁。"""
    from app.redaction.recheck import recheck, recheck_context
    if not already_blocked:
        ctx = recheck_context(db, task.id)
        if not recheck(build_outbound_text(db, task), real_values=ctx.real_values, terms=ctx.terms,
                       placeholders=ctx.placeholders, kept=ctx.kept, loc="OUT"):
            return
    existing = _existing_parties(db, task)
    _run(db, task, _current_overrides(existing), existing)
    db.flush()


def redact_task(db: Session, task: Task, style: str = "review", pin: bool = False,
                extra_terms: Sequence[UserTerm] = ()) -> None:
    """parse 阶段的脱敏：写 parties、redaction_items、redaction_maps、redaction_suspects 和正文节点的 redacted_text，
    并统计已记住名称、自定义敏感词的命中次数（只在这里统计，第二步重算不计数）。不提交。
    extra_terms：本次附加的词条（只有标书传入受邀单位名单，V34-B-01b），不写入用户词条库。"""
    if pin:
        existing = _existing_parties(db, task)
        result = _run(db, task, _current_overrides(existing) if existing else None, existing, extra_terms,
                      style=style, pin=True)
        _count_hits(db, result.matched_terms)
        from app.redaction.keep_terms import count_hits
        count_hits(db, task.owner_id, result.kept_memory)
        return
    db.execute(delete(Party).where(Party.task_id == task.id))
    db.execute(delete(RedactionSuspect).where(RedactionSuspect.task_id == task.id))
    db.flush()
    result = _run(db, task, None, {}, extra_terms, style=style, pin=pin)
    _count_hits(db, result.matched_terms)
    from app.redaction.keep_terms import count_hits
    count_hits(db, task.owner_id, result.kept_memory)


def _existing_parties(db: Session, task: Task) -> dict[str, Party]:
    mapping = load_redaction_map(db, task.id)
    out = {}
    for row in db.scalars(select(Party).where(Party.task_id == task.id)):
        name = mapping.get(row.code)
        if name is not None:
            out[P.normalize(name)] = row
    return out


def _current_overrides(existing: dict[str, Party]) -> dict[str, PartyOverride]:
    return {key: PartyOverride(row.is_our_party, row.country, row.org_type, row.confirmed)
            for key, row in existing.items()}


def apply_party_changes(db: Session, task: Task, changes: list[PartyChange]) -> None:
    """修改我方、国家、类型后重算代号、对照表和 redacted_text（PUT /parties、重新审核使用）。不提交。

    设置某一方为我方时，其他各方自动取消；有修改时要求结果恰好一方为我方，否则抛出 ValueError。
    changes 为空时只按当前设置重算（立场或来源改变后）。用户词条和疑似遗漏的“忽略”决定在重算中保留。
    """
    existing = _existing_parties(db, task)
    by_id = {row.id: key for key, row in existing.items()}
    overrides = _current_overrides(existing)
    for ch in changes:
        key = by_id.get(ch.party_id)
        if key is None:
            raise ValueError("签约方不存在")
        o = overrides[key]
        if ch.is_our_party is not None:
            if ch.is_our_party:
                for other in overrides.values():
                    other.is_our_party = False
            o.is_our_party = ch.is_our_party
        if ch.country is not None:
            o.country = ch.country
        if ch.org_type is not None:
            o.org_type = ch.org_type
    if changes:
        our_count = sum(o.is_our_party for o in overrides.values())
        if our_count > 1 or (task.kind != "assistant" and our_count != 1):
            raise ValueError("必须恰好一方为我方")
        for o in overrides.values():
            o.confirmed = True
    _run(db, task, overrides, existing)


# ---------------------------------------------------------------- 用户词条、疑似遗漏、已记住的名称（设计 M4.md 第四节）


def _editable_node(db: Session, task: Task, loc: str) -> DocNode | None:
    return db.scalar(select(DocNode).join(TaskFile, TaskFile.id == DocNode.file_id).where(
        DocNode.task_id == task.id, DocNode.loc == loc, DocNode.part == "body"))


def _strip_span(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _add_term(db: Session, task: Task, text: str, loc: str, start: int, end: int, category: str) -> None:
    """把 text[start:end] 作为用户词条加入并整体重算；重算后该位置必须已被替换。

    所选文字若按出口复检规则出现在固定提示文字中（Q-77 ③），设为敏感信息后将无法发送，先拒绝。
    """
    term = text[start:end]
    amount = _manual_amount(term) if category == 'AMOUNT' else None
    from app.review.prompt import fixed_prompt_text  # 避免循环导入
    if any(r.category == "MAP" for r in recheck(fixed_prompt_text(db), real_values=[term], terms=[])):
        raise RedactionInputError(422, "TERM_IN_PROMPT",
                                  "所选文字在审核提示中也会出现，设为敏感信息后将无法发送，请只选择具体的名称或编号")
    m = _user_pattern(term).match(text, start)
    if m is None or m.end() != end:  # 选在单词中间（“ora Fic”）时全文匹配不到这里
        raise RedactionInputError(422, "INVALID_SELECTION", "所选位置不正确，请选择完整的词")
    _drop_exclusions(db, task, term)
    existing = _existing_parties(db, task)
    _run(db, task, _current_overrides(existing), existing, [UserTerm(term, category)])
    covered = [(i.char_start, i.char_end) for i in db.scalars(
        select(RedactionItem).where(RedactionItem.task_id == task.id, RedactionItem.loc == loc))]
    check_start, check_end = (start + amount.start, start + amount.end) if amount else (start, end)
    if any(not text[k].isspace() and not any(s <= k < e for s, e in covered) for k in range(check_start, check_end)):
        # 防御性检查：不应出现；调用方不提交，本次修改随事务回滚
        raise RedactionInputError(422, "INVALID_SELECTION", "所选位置不正确，请选择完整的词")


def revoke_redaction(db: Session, task: Task, *, loc: str, char_start: int, char_end: int,
                     user_id: uuid.UUID) -> str:
    """精确命中可撤销项后重算；调用方持有任务行锁，审计与重算同事务。"""
    item = db.scalar(select(RedactionItem).where(RedactionItem.task_id == task.id, RedactionItem.loc == loc,
                     RedactionItem.char_start == char_start, RedactionItem.char_end == char_end))
    # 金额不开放撤销：出口复检对金额不做保留豁免，撤销后无法发送（V321-A-03 复核）。
    if item is None or item.category == "AMOUNT":
        raise RedactionInputError(422, "NOT_REVOCABLE", "该替换项不能撤销")
    texts = task_texts(db, task)
    surface = texts.get(loc, "")[char_start:char_end]
    if not surface:
        raise RedactionInputError(422, "NOT_REVOCABLE", "该替换项不能撤销")
    category = item.category
    node = db.scalar(select(DocNode).where(DocNode.task_id == task.id, DocNode.loc == loc)) if loc != "NOTE" else None
    from app.redaction.recheck import spot_content_hash
    db.add(RedactionExclusion(
        task_id=task.id, loc=loc, text_enc=crypto.encrypt_text(surface), category=category,
        scope="revoke", file_id=node.file_id if node is not None else None,
        char_start=char_start, char_end=char_end, material_version=task.material_version,
        content_hash=spot_content_hash(
            loc=loc, file_id=str(node.file_id) if node is not None else None,
            original_text=texts.get(loc, ""), char_start=char_start, char_end=char_end, category=category,
        ),
        created_by=user_id,
    ))
    if item.detected_by == "user":
        # 用户词条全文生效，同词同类的全部来源一并移除，防止重算从其他位置重新取回。
        for row in db.scalars(select(RedactionItem).where(RedactionItem.task_id == task.id,
                              RedactionItem.detected_by == "user", RedactionItem.category == category)):
            value = texts.get(row.loc, "")[row.char_start:row.char_end]
            if P.normalize(value) == P.normalize(surface):
                db.delete(row)
    db.flush()
    existing = _existing_parties(db, task)
    _run(db, task, _current_overrides(existing), existing)
    return category


# 替换项类别 → 手动补充的类别（改类别、调范围沿用原类别时使用）
_TO_USER_CATEGORY = {"OUR": "ORG", "NAME": "ORG", "TERM": "CUSTOM", "PHONE": "IM", "EMAIL": "IM", "URL": "IM",
                     "SWIFT": "ACCOUNT", "POSTCODE": "REFNO", "PRICE": "AMOUNT"}


def _user_category(category: str) -> str:
    category = _TO_USER_CATEGORY.get(category, category)
    return category if category in USER_CATEGORIES else "CUSTOM"


def _exclude(db: Session, task: Task, texts: dict[str, str], loc: str, surface: str, category: str,
             user_id: uuid.UUID | None) -> None:
    """撤销一个写法（全文按整段生效），连同同文字的用户词条（同 revoke_redaction）。"""
    node = db.scalar(select(DocNode).where(DocNode.task_id == task.id, DocNode.loc == loc)) if loc != "NOTE" else None
    db.add(RedactionExclusion(
        task_id=task.id, loc=loc, text_enc=crypto.encrypt_text(surface), category=category[:10],
        scope="revoke", file_id=node.file_id if node is not None else None,
        material_version=task.material_version, created_by=user_id,
    ))
    for row in db.scalars(select(RedactionItem).where(RedactionItem.task_id == task.id,
                          RedactionItem.detected_by == "user")):
        if P.normalize(texts.get(row.loc, "")[row.char_start:row.char_end]) == P.normalize(surface):
            db.delete(row)
    db.flush()


def _drop_exclusions(db: Session, task: Task, value: str) -> None:
    """用户又明确要遮住先前撤销过的写法：删掉那条撤销记录（写法也可能是已记住的名称，不能只靠本次的用户词条）。"""
    key = P.normalize(value)
    for row in db.scalars(select(RedactionExclusion).where(RedactionExclusion.task_id == task.id)):
        if P.normalize(crypto.decrypt_text(row.text_enc)) == key:
            db.delete(row)
    db.flush()


def _party_name(db: Session, task: Task, code: str) -> str | None:
    if db.scalar(select(Party.id).where(Party.task_id == task.id, Party.code == code)) is None:
        return None
    return load_redaction_map(db, task.id).get(code)


def _add_alias(db: Session, task: Task, text: str, loc: str, start: int, end: int, owner: str) -> None:
    """把 text[start:end] 登记为签约方 owner 的写法（同一代号）并重算；重算后该位置必须已被替换。"""
    m = _user_pattern(text[start:end]).match(text, start)
    if m is None or m.end() != end:
        raise RedactionInputError(422, "INVALID_SELECTION", "所选位置不正确，请选择完整的词")
    _drop_exclusions(db, task, text[start:end])
    existing = _existing_parties(db, task)
    _run(db, task, _current_overrides(existing), existing, [UserTerm(text[start:end], "ORG", owner)])
    covered = [(i.char_start, i.char_end) for i in db.scalars(
        select(RedactionItem).where(RedactionItem.task_id == task.id, RedactionItem.loc == loc))]
    if any(not text[k].isspace() and not any(a <= k < b for a, b in covered) for k in range(start, end)):
        raise RedactionInputError(422, "INVALID_SELECTION", "所选位置不正确，请选择完整的词")


def adjust_redaction(db: Session, task: Task, *, loc: str, char_start: int, char_end: int, new_start: int,
                     new_end: int, category: str | None, user_id: uuid.UUID | None) -> str:
    """改类别、扩大或缩小范围（V35-F-04，澄明 8.4）。不提交，返回新类别。

    扩大且类别不变：只加入新写法（较长的优先），其他地方的原写法照旧替换；
    缩小、平移或改类别：撤销原写法（全文），再按新位置与类别加入。签约方的写法登记为该方的变体，沿用同一代号。
    新位置与其他替换项重叠时并成一个新项。金额不开放（出口复检对金额不做豁免）。
    """
    item = db.scalar(select(RedactionItem).where(RedactionItem.task_id == task.id, RedactionItem.loc == loc,
                     RedactionItem.char_start == char_start, RedactionItem.char_end == char_end))
    if item is None or item.category == "AMOUNT":
        raise RedactionInputError(422, "NOT_REVOCABLE", "金额不能改类别或范围")
    texts = task_texts(db, task)
    text = texts.get(loc, "")
    if not 0 <= new_start < new_end <= len(text):
        raise RedactionInputError(422, "INVALID_SELECTION", "所选位置不正确")
    new_start, new_end = _strip_span(text, new_start, new_end)
    if not MANUAL_MIN <= new_end - new_start <= MANUAL_MAX:
        raise RedactionInputError(422, "SELECTION_LENGTH", "请选择 2–100 个字符")
    old = _user_category(item.category)
    category = category or old
    if category not in USER_CATEGORIES or category == "AMOUNT":
        raise RedactionInputError(422, "VALIDATION_ERROR", "类别不正确")
    if (new_start, new_end) == (char_start, char_end) and category == old:
        return category
    owner = _party_name(db, task, item.placeholder) if category == "ORG" else None
    expand = new_start <= char_start and new_end >= char_end and category == old
    if not expand:
        _exclude(db, task, texts, loc, text[char_start:char_end], item.category, user_id)
    others = [r for r in db.scalars(select(RedactionItem).where(RedactionItem.task_id == task.id,
              RedactionItem.loc == loc)) if r.id != item.id and r.placeholder != item.placeholder]
    start, end = _merge_span(others, new_start, new_end)
    if owner is not None:
        _add_alias(db, task, text, loc, start, end, owner)
    else:
        _add_term(db, task, text, loc, start, end, category)
    return category


def party_surfaces(db: Session, task: Task) -> dict[str, list[str]]:
    """{代号: 原文中出现的各种写法}，长的在前；签约方卡片显示名称与简称用。"""
    texts = task_texts(db, task)
    out: dict[str, dict[str, str]] = {}
    for r in db.scalars(select(RedactionItem).where(RedactionItem.task_id == task.id)):
        value = texts.get(r.loc, "")[r.char_start:r.char_end].strip()
        if value:
            out.setdefault(r.placeholder, {}).setdefault(P.normalize(value), value)
    return {code: sorted(v.values(), key=len, reverse=True) for code, v in out.items()}


def add_party_alias(db: Session, task: Task, party: Party, value: str) -> None:
    """签约方卡片“加简称 / 改名称”：在原文中找到这个写法，登记为该方的变体（同一代号）。不提交。"""
    value = value.strip()
    if not MANUAL_MIN <= len(value) <= MANUAL_MAX:
        raise RedactionInputError(422, "SELECTION_LENGTH", "请输入 2–100 个字符")
    owner = load_redaction_map(db, task.id).get(party.code)
    if owner is None:
        raise RedactionInputError(404, "PARTY_NOT_FOUND", "签约方不存在")
    pattern = _user_pattern(value)
    for loc, text in task_texts(db, task).items():
        m = pattern.search(text)
        if m:
            _add_alias(db, task, text, loc, m.start(), m.end(), owner)
            return
    raise RedactionInputError(422, "NOT_FOUND_IN_TEXT", "原文中没有找到这个写法，请照原文输入")


def remove_party_surface(db: Session, task: Task, party: Party, value: str | None, user_id: uuid.UUID | None) -> None:
    """删掉签约方的一个写法（value），或 value 为 None 时删掉整个签约方（全部写法都不再替换）。不提交。"""
    texts = task_texts(db, task)
    surfaces = party_surfaces(db, task).get(party.code, [])
    targets = surfaces if value is None else [s for s in surfaces if P.normalize(s) == P.normalize(value)]
    if not targets:
        raise RedactionInputError(404, "PARTY_NOT_FOUND", "签约方或写法不存在")
    for _ in range(4):
        for surface in targets:
            _exclude(db, task, texts, "", surface, "ORG", user_id)
        existing = _existing_parties(db, task)
        _run(db, task, _current_overrides(existing), existing)
        if value is not None:
            return
        # 撤销全称后，原先被全称盖住的较短写法（派生的字号）会冒出来，归在同一方下的一并撤销
        done = {P.normalize(t) for t in targets}
        targets = [t for t in party_surfaces(db, task).get(party.code, []) if P.normalize(t) not in done]
        if not targets or db.get(Party, party.id) is None:
            return


_EDGE_PUNCT = set("，。、；：！？,.;:!?“”‘’\"'")


def _merge_span(rows: Sequence[RedactionItem], start: int, end: int) -> tuple[int, int]:
    """选区与已有替换项重叠时，扩到与它们的并集，作为一个新项（V35-F-04，问题 13、15）。"""
    changed = True
    while changed:
        changed = False
        for r in rows:
            if r.char_start < end and r.char_end > start and (r.char_start < start or r.char_end > end):
                start, end, changed = min(start, r.char_start), max(end, r.char_end), True
    return start, end


def add_user_term(db: Session, task: Task, *, loc: str, char_start: int, char_end: int, category: str,
                  remember: bool = False, user_id: uuid.UUID | None = None) -> None:
    """手动补充（19.4）：校验位置 → 取原文片段（去掉首尾空白后 2–100 个字符）→ 加入用户词条 → 整体重算。不提交。

    同文字全文替换（英文不区分大小写、忽略多余空格）。失败时抛出 RedactionInputError，消息不含原文。
    """
    if category not in USER_CATEGORIES or remember and (category != "CUSTOM" or user_id is None):
        raise RedactionInputError(422, "VALIDATION_ERROR", "类别不正确")
    if loc == "NOTE":
        text = crypto.decrypt_text(task.user_note_enc) if task.user_note_enc is not None else None
    else:
        node = _editable_node(db, task, loc)
        text = crypto.decrypt_text(node.text_enc) if node is not None and node.text_enc is not None else None
    if text is None or not (0 <= char_start < char_end <= len(text)):
        raise RedactionInputError(422, "INVALID_SELECTION", "所选位置不正确")
    start, end = _strip_span(text, char_start, char_end)
    # 划选常带上前后的标点（“：某某公司”），去掉后再判断与已有项的关系
    while start < end and text[start] in _EDGE_PUNCT:
        start += 1
    while end > start and text[end - 1] in _EDGE_PUNCT:
        end -= 1
    if not MANUAL_MIN <= end - start <= MANUAL_MAX:
        raise RedactionInputError(422, "SELECTION_LENGTH", "请选择 2–100 个字符")
    rows = list(db.scalars(select(RedactionItem).where(RedactionItem.task_id == task.id, RedactionItem.loc == loc)))
    if all(text[k].isspace() or any(r.char_start <= k < r.char_end for r in rows) for k in range(start, end)):
        raise RedactionInputError(409, "ALREADY_REDACTED", "所选文字已被遮住，点它可以改类别或范围")
    start, end = _merge_span(rows, start, end)
    if end - start > MANUAL_MAX:
        raise RedactionInputError(422, "SELECTION_LENGTH", "请选择 2–100 个字符")
    _add_term(db, task, text, loc, start, end, category)
    if remember:
        _remember_custom(db, text[start:end], user_id)


def _remember_custom(db: Session, term: str, user_id: uuid.UUID) -> None:
    """与本次替换同事务保存；同名不重复、不重启业务管理员停用的词条。"""
    db.execute(pg_insert(RedactionTerm).values(kind="custom", category="CUSTOM", term_hash=term_hash(term),
               term_enc=crypto.encrypt_text(term), created_by=user_id, enabled=True, created_at=utcnow())
               .on_conflict_do_nothing(index_elements=["kind", "term_hash"]))


def decide_suspect(db: Session, task: Task, suspect_id: int, *, decision: str, category: str | None,
                   user_id: uuid.UUID | None, remember: bool = False, recompute: bool = True) -> None:
    """疑似遗漏的决定（19.4）。不提交。

    replace：把疑似遗漏的文字作为用户词条（类别 ORG / PERSON / CUSTOM），全文替换后整体重算；
    ignore：本条及本任务中文字相同（规范形式）的全部原因 pending 疑似遗漏都置 ignore（V2Q-145）。
    """
    row = db.get(RedactionSuspect, suspect_id)
    if row is None or row.task_id != task.id or row.decision == 'replace' or outbound.docx_story_loc(row.loc):
        raise RedactionInputError(404, "SUSPECT_NOT_FOUND", "疑似遗漏不存在")
    if decision not in ("replace", "ignore", "reset") or (decision == "replace" and category not in (*USER_CATEGORIES, 'NAME', 'TERM')):
        raise RedactionInputError(422, "VALIDATION_ERROR", "处理方式或类别不正确")
    if remember and (decision != "replace" or category != "CUSTOM" or user_id is None):
        raise RedactionInputError(422, "VALIDATION_ERROR", "只有其他类别的替换可以选择以后自动替换")
    texts = task_texts(db, task)
    text = texts.get(row.loc, "")
    now = utcnow()
    if decision in ('ignore', 'reset'):
        key = P.normalize(text[row.char_start:row.char_end])
        same = db.scalars(select(RedactionSuspect).where(
            RedactionSuspect.task_id == task.id,
            RedactionSuspect.decision.in_(['pending', 'ignore']), RedactionSuspect.id != row.id))
        for r in [row, *(r for r in same if P.normalize(texts.get(r.loc, "")[r.char_start:r.char_end]) == key)]:
            r.decision, r.category, r.decided_by, r.decided_at = ('pending' if decision == 'reset' else 'ignore'), None, user_id, now
        db.flush()
        if recompute:
            existing = _existing_parties(db, task)
            _run(db, task, _current_overrides(existing), existing)
        return
    row.decision, row.category, row.decided_by, row.decided_at = "replace", category, user_id, now
    db.flush()
    start, end = _strip_span(text, row.char_start, row.char_end)
    if end <= start:
        raise RedactionInputError(422, "INVALID_SELECTION", "所选位置不正确")
    from app.redaction.keep_terms import forget_personal
    forget_personal(db, user_id, text[start:end])
    _add_term(db, task, text, row.loc, start, end, category)  # type: ignore[arg-type]
    if remember:
        _remember_custom(db, text[start:end], user_id)


def _flat(text: str) -> str:
    return text.replace("\r", " ").replace("\n", " ")


def suspect_views(db: Session, task: Task, *, locs=None) -> list[dict]:
    """疑似遗漏列表：[{id, loc, reason, decision, category, text, before, after}]，pending 在前，其余按文档顺序。

    text 为疑似遗漏的原文，before / after 为同一节点中前后各最多 30 个字符的原文（换行换成空格），只用于第二步显示。
    """
    texts = task_texts(db, task)
    order = {loc: k for k, loc in enumerate(loc for loc in texts if loc != "NOTE" or task.user_note_enc is None)}
    from app.redaction.keep_terms import effective
    memory = effective(db, task.owner_id)
    vector_spans = _vector_kept_spans(db, task)
    items = list(db.scalars(select(RedactionItem).where(RedactionItem.task_id == task.id)))
    suspects = sorted(db.scalars(select(RedactionSuspect).where(RedactionSuspect.task_id == task.id)),
                      key=lambda r: (order.get(r.loc, len(order)), r.char_start, r.id))
    out = []
    groups = {}
    for r in suspects:
        if r.decision == 'replace' or r.loc not in texts or (locs is not None and r.loc not in locs):
            continue  # 已处理替换沿用原有列表行为；其来源行只参与本地数量统计。
        t = texts.get(r.loc, "")
        key = P.normalize(t[r.char_start:r.char_end])
        if key in groups:
            group = groups[key]
            group['occurrences'] += 1
            if S._PRIORITY.get(r.reason, 5) < S._PRIORITY.get(group['reason'], 5):
                group['reason'] = r.reason
            if r.decision == 'pending':
                group['decision'] = 'pending'
            continue
        covered = any(i.loc == r.loc and i.char_start < r.char_end and i.char_end > r.char_start for i in items)
        out.append({
            "id": r.id, "loc": r.loc, "reason": r.reason, "decision": r.decision,
            "category": S.default_category(t[r.char_start:r.char_end], r.reason),
            "placeholder": next((i.placeholder for i in items if i.loc == r.loc and i.char_start <= r.char_start
                                 and i.char_end >= r.char_end), None),
            "kept_by": None if covered else ('user' if r.decision == 'ignore' else (
                'memory' if key in memory else ('vector' if (r.loc, r.char_start, r.char_end) in vector_spans else None))),
            "text": t[r.char_start:r.char_end],
            "occurrences": 1,
            "before": _flat(t[max(0, r.char_start - CONTEXT_CHARS):r.char_start]),
            "after": _flat(t[r.char_end:r.char_end + CONTEXT_CHARS]),
        })
        groups[key] = out[-1]
    return out


def auto_kept_views(db: Session, task: Task) -> list[dict]:
    """解释器位置随 NER 缓存加密保存；只在本人的确认接口还原上下文。"""
    texts = task_texts(db, task)
    items = list(db.scalars(select(RedactionItem).where(RedactionItem.task_id == task.id)))
    out = []
    for loc, data in _ner_entries(db, task.id)[1].items():
        text = texts.get(loc, '')
        for value in data.get('auto_kept', []):
            if not isinstance(value, list) or len(value) != 4:
                continue
            start, end, reason, category = value
            if type(start) is not int or type(end) is not int or not isinstance(reason, str) or not isinstance(category, str):
                continue
            if (0 <= start < end <= len(text) and not any(
                    i.loc == loc and i.char_start < end and start < i.char_end for i in items)):
                out.append(dict(loc=loc, char_start=start, char_end=end, reason=reason, category=category,
                                text=text[start:end], before=_flat(text[max(0, start - CONTEXT_CHARS):start]),
                                after=_flat(text[end:end + CONTEXT_CHARS])))
    return out


def term_hash(text: str) -> str:
    """redaction_terms.term_hash：规范形式（全角转半角、去空白、不区分大小写）的 SHA-256。"""
    return hashlib.sha256(P.normalize(text).encode("utf-8")).hexdigest()


def learn_confirmed_names(db: Session, task: Task, user_id: uuid.UUID | None) -> None:
    """V31-S-03a：只记住独立识别的签约主体；本任务的手工补遮不会提升为公司规则。不提交。"""
    from app.redaction import dictionaries as D
    mapping = load_redaction_map(db, task.id)
    full = _load_full_map(db, task.id)
    texts = task_texts(db, task)
    common = {P.normalize(t) for t in D.zh_words() | D.en_words() | D.common_terms()
              | D.zh_legal_finance() | D.chem_names()}
    common.update(P.normalize(t) for t in (D.RESOURCES_DIR / 'plain_terms.txt').read_text(
        encoding='utf-8').splitlines() if t and not t.startswith('#'))
    names: dict[str, list] = {}

    items = list(db.scalars(select(RedactionItem).where(RedactionItem.task_id == task.id).order_by(RedactionItem.id)))
    manual = {P.normalize(texts.get(item.loc, '')[item.char_start:item.char_end])
              for item in items if item.detected_by == 'user'}

    def add(text: str, category: str, our: bool, alias_of: str | None = None) -> None:
        text = text.strip()
        if (not 2 <= len(text) <= 100 or P.normalize(text) in common or P.normalize(text) in manual
                or re.fullmatch(r'[\d\W_]+', text) and sum(c.isdigit() for c in text) < 8):
            return
        entry = names.setdefault(term_hash(text), [text, category, False, alias_of])
        entry[2] = entry[2] or our

    if task.kind == 'assistant':
        # 发言人名以代号外发，等同确认的替换；只在名单中的名字按正文替换项照常学习（设计 5.2）。
        from app.assistant.meeting import speaker_values
        for name in speaker_values(db, task):
            add(name, 'PERSON', False)

    explicit = {P.normalize(text[s:e]) for text in texts.values() for _, s, e in P.find_aliases(text)}
    for p in db.scalars(select(Party).where(Party.task_id == task.id).order_by(Party.code)):
        name = mapping.get(p.code)
        if name and P.normalize(name) in manual:  # 手动公司名也会生成 Party；连同它派生的别名仅随本任务使用
            continue
        if name is not None:
            add(name, "ORG", p.is_our_party)
            for key, surface in full.items():
                if not key.startswith(p.code + '#') or P.normalize(surface) == P.normalize(name):
                    continue
                if (P.normalize(surface) in explicit or P.bilingual_links([name, surface])
                        or any(it.placeholder == p.code and it.detected_by in ('party', 'alias')
                               and texts.get(it.loc, '')[it.char_start:it.char_end] == surface for it in items)):
                    add(surface, 'ORG', p.is_our_party, term_hash(name))
    existing_hashes = set(db.scalars(select(RedactionTerm.term_hash)))
    for h, (text, category, our, alias_of) in names.items():
        if h in existing_hashes:
            if our:
                _remember_our_party(db, h, user_id)
            continue
        # 并发确认的两个任务写入同一名称时不报错（唯一约束 kind + term_hash）
        db.execute(pg_insert(RedactionTerm).values(
            kind="learned", term_enc=crypto.encrypt_text(text), term_hash=h, category=category,
            is_our_party=False, alias_of=alias_of, created_by=user_id, created_at=utcnow(),
        ).on_conflict_do_nothing(index_elements=["kind", "term_hash"]))
        if our:
            _remember_our_party(db, h, user_id)
    db.flush()


def _remember_our_party(db: Session, digest: str, user_id: uuid.UUID | None) -> None:
    if user_id is None:
        return
    # 原子追加，两个用户同时确认同名主体时各自的选择均保留。
    db.execute(update(RedactionTerm).where(
        RedactionTerm.kind == 'learned', RedactionTerm.term_hash == digest,
        ~RedactionTerm.our_party_user_ids.contains([str(user_id)]),
    ).values(our_party_user_ids=RedactionTerm.our_party_user_ids + [str(user_id)]))


# ---------------------------------------------------------------- 外发文本与查询


@dataclass
class OutboundBuild:
    text: str  # 与 build_outbound_text 相同
    quote_tables: list[quotes.QuoteTable]  # 本次识别出的报价明细表（M5：分段、覆盖说明、汇总行位置映射）
    line_sources: dict[str, tuple[outbound.SourceSpan, ...]] | None = None


def _outbound_parties(db: Session, task: Task, body_rows: Sequence[DocNode] | None, *,
                      stance: str | None = None) -> list[outbound.PartyInfo]:
    # 普通审核从预览到送审都按所选正文筛选主体，补充说明独有的代号不进主体说明。
    body = "\n".join(r.redacted_text or "" for r in body_rows) if body_rows is not None else None
    parties = db.scalars(select(Party).where(Party.task_id == task.id))
    return [outbound.PartyInfo(p.code, p.role_label, p.country, p.org_type, p.is_our_party, stance=stance or task.stance)
            for p in parties if body is None or (p.code and p.code in body)]


def party_spot_source(db: Session, task: Task) -> str:
    """确认页生成的主体说明没有正文节点。只接受可完整对齐的单行，日期说明不在授权内。"""
    if task.kind != "review":
        return ""
    line = outbound.party_description(_outbound_parties(db, task, _body_rows(db, task.id)))
    return line if "\n" not in line and "\r" not in line else ""


def build_outbound(db: Session, task: Task, mode: str | None = None, *, file_ids: Sequence[str] | None = None,
                   stance: str | None = None) -> OutboundBuild:
    """9.7 外发文本：【主体说明】+ 各正文节点一行；报价明细表整表换成一行汇总（需要解密原文识别表格）。

    mode 按本次操作选择（V32-A-02）：'review' 审核（会话发起的审核同样适用），'assist' 助手问答。
    不传时审核任务为 review、会话为 assist。file_ids 只取这些文件（会话审核轮次所选文件），stance 为本轮立场。
    """
    from app.checks.service import load_inputs, table_notes

    mode = mode or ("assist" if task.kind == "assistant" else "review")
    rows = _body_rows(db, task.id)
    if mode == "assist":
        # 会话问答保留逐节点文本：不添加报价汇总及本地校验说明。
        from app.assistant.meeting import render
        files = {f.id:f for f in db.scalars(select(TaskFile).where(TaskFile.task_id == task.id))}
        return OutboundBuild(render(db, task, files, rows), [])
    if file_ids is not None:
        chosen = {uuid.UUID(str(fid)) for fid in file_ids}
        rows = [r for r in rows if r.file_id in chosen]
    # 仅取 _body_rows 的结果。即便旧任务缓存了脱敏后的页眉页脚，也不得拼回模型请求。
    texts = _node_texts(rows)
    nodes = [NodeIn(r.loc, texts[r.loc], r.clause_no) for r in rows]
    redacted = {r.loc: r.redacted_text or "" for r in rows}
    party_rows = rows if task.kind == "review" or file_ids is not None else None
    docx = tables.docx_contexts(nodes, _docx_grids(db, task))
    quote_tables = quotes.find_quote_tables(nodes, redacted, docx=docx)
    seqs = None if file_ids is None else {f.seq for f in db.scalars(select(TaskFile).where(
        TaskFile.task_id == task.id, TaskFile.id.in_(chosen)))}
    check_nodes, check_files = load_inputs(db, task.id, file_ids=None if file_ids is None else chosen)
    line_sources = {}
    text = outbound.build(
        _outbound_parties(db, task, party_rows, stance=stance),
        [(n.loc, n.clause_no, redacted.get(n.loc, "")) for n in nodes],
        quote_tables,
        table_notes=table_notes(check_nodes, check_files),
        line_sources=line_sources,
        date_shifted=load_date_pairs(db, task.id) is not None,
        docx=docx,
    )
    return OutboundBuild(text, quote_tables, line_sources)


def build_outbound_text(db: Session, task: Task) -> str:
    return build_outbound(db, task).text


def redaction_summary(db: Session, task: Task) -> dict[str, int]:
    """{类别代码: 替换次数}。"""
    rows = db.execute(
        select(RedactionItem.category, func.count()).where(RedactionItem.task_id == task.id)
        .group_by(RedactionItem.category)
    ).all()
    return {category: count for category, count in rows}


def load_redaction_map(db: Session, task_id: uuid.UUID) -> dict[str, str]:
    """{代号: 真实值}，只含能唯一还原的代号（用于还原）。"""
    return {k: v for k, v in _load_full_map(db, task_id).items() if "#" not in k and not k.startswith('@')}


def _restorable(mapping: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in mapping.items() if "#" not in k and not k.startswith('@')}


def map_snapshot(db: Session, task_id: uuid.UUID, material: str) -> bytes:
    """只保留确认材料中出现的代号与平移日期，不带其他文件的值或任务偏移密钥。"""
    scoped = {}
    for key, value in _load_full_map(db, task_id).items():
        token = key.partition("#")[0]
        if token and not token.startswith("@") and token in material:
            scoped[key] = value
    return crypto.encrypt_text(json.dumps(scoped, ensure_ascii=False, sort_keys=True))


def snapshot_map(blob: bytes | None, current: dict[str, str]) -> dict[str, str]:
    """按快照还原：快照里的代号以快照为准（改我方之前的 [我方] 仍指原来的一方），快照之后才有的代号（追问）取当前对照表。"""
    if blob is None:
        return current
    return {**current, **_restorable(json.loads(crypto.decrypt_text(blob)))}


def run_redaction_map(db: Session, run) -> dict[str, str]:
    """该轮问题、结论与报告只采用轮次快照；缺失的代号不从当前任务补入。"""
    blob = getattr(run, "map_enc", None)
    return _restorable(json.loads(crypto.decrypt_text(blob))) if blob else {}


def load_date_pairs(db: Session, task_id: uuid.UUID) -> dict[str, str] | None:
    return _date_pairs(_load_full_map(db, task_id))


def run_date_pairs(run):
    if not run.map_enc:
        return {} if (run.receipt or {}).get("date_shifted") else None
    return _date_pairs(json.loads(crypto.decrypt_text(run.map_enc)))


def _date_pairs(mapping):
    pairs: dict[str, set[str]] = {}
    for key, value in mapping.items():
        if re.search(r'#D\d+$', key):
            pairs.setdefault(key.rsplit('#D', 1)[0], set()).add(value)
    # 写法碰撞时不能任取原文；让 check 将它标为未知日期。
    return {key: next(iter(values)) for key, values in pairs.items() if len(values) == 1} if pairs else None


def load_real_values(db: Session, task_id: uuid.UUID) -> list[str]:
    """V31Q-18：复检当前出口；明确保留且不再被当前替换引用的历史值只供还原。"""
    from app.redaction import keep_terms
    from app.redaction.recheck import _value_positions
    full_map = _load_full_map(db, task_id)
    values = list(dict.fromkeys(v for k, v in full_map.items() if not k.startswith('@')))
    task = db.get(Task, task_id)
    if task is None:
        return values
    texts = task_texts(db, task)
    # V31Q-119：追问中按“替换”决定新增的代号（[类别_Qn]）只管本条问题与回复还原；同一文字在文件正文中照常出现
    # （审核时已随正文外发）时不据此拦截正文，否则该任务以后的追问与重新审核都会被拦截。问题里的同一文字仍按对照表替换。
    body = '\n'.join(texts.values())
    question_only = {v for k, v in full_map.items()
                     if v and chat_number(k.split('#', 1)[0]) is not None and _value_positions(body, v)}
    question_only -= {v for k, v in full_map.items() if not k.startswith('@') and chat_number(k.split('#', 1)[0]) is None}
    if question_only:
        values = [v for v in values if v not in question_only]
    memory = keep_terms.effective(db, task.owner_id)  # 每次调用现查本人当前生效的记忆，不缓存豁免。
    kept = load_kept_values(db, task_id, texts=texts)
    for row in db.scalars(select(RedactionSuspect).where(RedactionSuspect.task_id == task_id)):
        word = texts.get(row.loc, '')[row.char_start:row.char_end].strip()
        if word and (row.decision == 'ignore' or row.decision == 'pending' and P.normalize(word) in memory):
            kept.append(word)
    if not kept:
        return values
    active = [texts.get(i.loc, '')[i.char_start:i.char_end] for i in db.scalars(
        select(RedactionItem).where(RedactionItem.task_id == task_id))]
    if task.kind == 'assistant':
        from app.assistant.meeting import names
        active += names(db, task)

    return _current_real_values(values, kept, active)


def _current_real_values(values, kept, active):
    """只排除明确保留且未被当前替换引用的历史值；当前敏感值仍按原规则检查。"""
    from app.redaction.recheck import _AMOUNT_VALUE, _NUMERIC_VALUE, _decimal, _digits, _text_pattern, _value_positions

    def same(value, word):
        # 复用复检的数字与文字比较；fullmatch / 数字整串相等，不把包含关系当作相等。
        value, word = value.strip(), word.strip()
        if _NUMERIC_VALUE.fullmatch(value) and _NUMERIC_VALUE.fullmatch(word):
            if _AMOUNT_VALUE.fullmatch(value) and _AMOUNT_VALUE.fullmatch(word) and _decimal(value) == _decimal(word):
                return True
            if len(_digits(value)) >= 8 and _digits(value) == _digits(word):
                return True
        return _text_pattern(value).fullmatch(word) is not None

    return [value for value in values if not any(same(value, word) for word in kept)
            or any(same(value, surface) or _value_positions(surface, value) for surface in active)]


def load_kept_values(db: Session, task_id: uuid.UUID, *, texts: dict[str, str] | None = None) -> list[str]:
    """V31Q-51 / PRD-B03：本任务用户明确保留的不确定项与确认页主动撤销的替换原文（scope='revoke'）。
    发送前复检单点放行（scope='spot'）与旧的无位置记录（scope='legacy'）绝不作为全局白名单进入这里。"""
    task = db.get(Task, task_id)
    if task is None:
        return []
    if texts is None:
        texts = task_texts(db, task)
    kept = [texts.get(r.loc, '')[r.char_start:r.char_end].strip() for r in db.scalars(
        select(RedactionSuspect).where(RedactionSuspect.task_id == task_id, RedactionSuspect.decision == 'ignore'))]
    kept += [crypto.decrypt_text(e.text_enc) for e in db.scalars(
        select(RedactionExclusion).where(
            RedactionExclusion.task_id == task_id,
            RedactionExclusion.scope == "revoke",
        ))]
    return [value for value in dict.fromkeys(kept) if value]


def load_placeholders(db: Session, task_id: uuid.UUID) -> list[str]:
    """对照表中的全部代号原文（去掉“#序号”），出口复检比对真实值前先遮盖它们（Q-134 ②）。"""
    return list(dict.fromkeys(k.split("#", 1)[0] for k in _load_full_map(db, task_id) if not k.startswith('@')))
