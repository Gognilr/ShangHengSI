"""V39-L-06：只比对已授权、可回指的文字；不判断法规适用，不读取法规库或写入结论。"""
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Literal, TypedDict

from app.laws.citations import FIELDS, _compact, _number, article_key, needs_review

Span = tuple[int, int]  # 原字符串的 Unicode 码点区间，左闭右开。不是 UTF-16 或字节下标。
Relation = Literal['same', 'different', 'pending']


class Dimension(TypedDict):
    key: str
    relation: Relation
    contract_span: Span | None
    law_span: Span | None


class ConditionCheck(TypedDict):
    evidence_index: int
    status: Relation
    reasons: list[str]
    contract_span: Span | None
    law_span: Span | None
    dimensions: list[Dimension]


_IDENTITY = ('law_id', 'title', 'status_at_check', 'published_on', 'effective_on', 'repealed_on',
             'article_id', 'seq', 'article_no')
_POSITIVE_IDS = ('law_id', 'article_id', 'seq')
_DIGITS = str.maketrans('０１２３４５６７８９', '0123456789')
# 可见依据只给可信完整片段。长原文由已有定位读，不在末尾硬截成另一种意思。
_SNIPPET_LIMIT = 320
_END = '。．.'
_UNSAFE_EXCERPT = re.compile(r'[…]|\.\.|[\[【〈<]|（略）|\(略\)|[\u200b-\u200f\u202a-\u202e\u2060-\u206f]')
_SENTENCES = re.compile(r'[^。！？；;!?\r\n]+(?:[。！？；;!?]|(?=[\r\n])|\Z)')
_EXCEPT = re.compile(r'除外|除非|另有(?:明确)?(?:约定|规定)|除[^。；]{1,24}(?:之外|以外|外)|但|例外|'
                     r'仅适用|只适用|不适用|限于|前提|(?:如果|若|如有|如遇)|经[^，；。]{1,24}(?:同意|批准)|'
                     r'(?:情况下|情形下|方可)')
_CROSS = re.compile(r'(?:(?:本法|本条例|本办法|本规定)?(?:前|上|下)(?:条|款|项)|'
                    r'(?:依照|依据|按照|参照|遵照|适用)(?:《[^》]{1,100}》|[^，。；]{0,20}第[^，。；]{1,15}[条款项]))')

_SUBJECT = ('供货人|供货方|供应商|供应方|供应人|采购人|采购方|卖方|买方|甲方|乙方|丙方|'
            '发包人|承包人|出租人|承租人|出借人|借款人|贷款人|用人单位|劳动者|付款人|收款人|'
            '交付方|接收方|受让人|转让人|申请人|委托人|受托人|当事人|债权人|债务人|经营者|消费者')
_ACTION = ('缴纳|支付|办理|提交|交付|转让|返还|退还|补交|移交|提供|出具|通知|完成|披露|申请|'
           '更新|保留|保存|归还|承担|签署|签订|送达|修改|解除|终止|返付')
_DIRECTIONS = {word: group for group, words in (
    ('must', ('应当', '必须', '应', '须')), ('must_not', ('不得', '禁止')),
    ('may', ('可以', '可')), ('not_required', ('无须', '无需', '不必')),
) for word in words}
# 只覆盖一个明确主体、一个动作及对象的句式；组合条件或两个期限不拆段推断。
_CLAUSE = re.compile(
    rf'(?P<subject>{_SUBJECT})(?P<direction>{"|".join(_DIRECTIONS)})'
    r'(?:[在于]?(?P<start>(?:自|从)(?P<event>[\u3400-\u9fffA-Za-z]{2,36}?)(?P<start_end>之日起|之时起|之日|日起|起)))?'
    r'(?:[在于]?(?P<deadline>(?P<number>[0-9]{1,8}|[零〇一二三四五六七八九两十百千万]{1,8})'
    r'(?P<unit>个?(?:工作日|自然日|日历日|月|小时|分钟|季度)|年|周|天|日)(?P<limit>以内|以上|以下|之前|之后|内|前|后)))?'
    rf'(?P<matter>(?P<action>{_ACTION})(?P<object>[^\W\d_·][^\W\d_]{{0,59}}))[。．.]'
)
_JOINED = re.compile(r'以及|和|或|及|与|并|且|暨|分别|任何|等$|[其该此](?:项|方|人|事项|义务|期限)|'
                     r'[不未无非勿免禁]|[零〇一二三四五六七八九十百千万两]+(?:天|日|月|年|周|小时|分钟)')


def _explicit_sent(item: dict) -> bool:
    return (item['origin'] == 'sent_ref' and item['field'] in FIELDS and not item.get('detached')
            and 'candidate_only' not in item['flags'])


def may_have_conditions(evidence: dict | None) -> bool:
    """给调用方在投影前确定要不要成批读取原句锚点，不在此决定适用性。"""
    current = (evidence or {}).get('items', ())
    return (any(_explicit_sent(i) and i['quote_match'] == 'equal' and not needs_review(i) for i in current)
            and not any(not i.get('detached') and 'source_conflict' in i['flags'] for i in current))


def _row_matches(item: dict, row: dict) -> bool:
    if (not article_key(row.get('article_no'))
            or (item.get('requested_no') and article_key(item['requested_no']) != article_key(row['article_no']))
            or any(type(row.get(key)) is not int or row[key] <= 0 for key in _POSITIVE_IDS)
            or not all(key in row and row[key] == item.get(key) for key in _IDENTITY)
            or not isinstance(row.get('text'), str) or not row['text'].strip()):
        return False
    canonical = {key: row[key] for key in (*_IDENTITY, 'text')}
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    return digest == item.get('fingerprint') == row.get('fingerprint')


def _sources(evidence: dict | None, sent: list[dict]):
    if not evidence or evidence.get('schema') != 1 or not may_have_conditions(evidence):
        return
    # 按稳定快照身份去重，而非 LAW 编号。相同来源另有明显核验失败时，仅保留 L-05 原警告。
    chosen, blocked = {}, set()
    for index, item in enumerate(evidence['items']):
        i = item.get('snapshot_index')
        if not _explicit_sent(item) or type(i) is not int or not 0 <= i < len(sent):
            continue
        row = sent[i]
        if not _row_matches(item, row):
            continue
        identity = (row['law_id'], row['article_id'], row['seq'], row['fingerprint'])
        if needs_review(item):
            blocked.add(identity)
            continue
        quote = item.get('opinion_quote')
        if item['quote_match'] != 'equal' or not isinstance(quote, str):
            continue
        compact = _compact(quote)
        entire = _compact(row['text'])
        if not compact or entire.count(compact) != 1:
            continue
        full = compact == entire
        if identity not in chosen or (full and not chosen[identity][2]):
            chosen[identity] = (index, row['text'], full)
    yield from sorted(v for key, v in chosen.items() if key not in blocked)


@dataclass(frozen=True)
class _Text:
    raw: str
    compact: str
    positions: tuple[int, ...]

    @classmethod
    def from_raw(cls, raw: str):
        positions = tuple(i for i, ch in enumerate(raw) if not ch.isspace())
        return cls(raw, _compact(raw), positions)

    def span(self, start: int, end: int) -> Span | None:
        a, b = self.positions[start], self.positions[end - 1] + 1
        return (a, b) if b - a <= _SNIPPET_LIMIT else None


def _integer(value: str) -> int | None:
    if value.isascii():
        return int(value)
    digits = '零一二三四五六七八九'
    value = value.replace('〇', '零').replace('两', '二')
    if value == '零':
        return 0
    number = _number(value)
    if number is None or number >= 100000:
        return None
    # 反写校验，防止把“二五”“一百一”一类边界不明的写法猜成整数。
    n, spelling, gap = number, '', False
    for scale, unit in ((10000, '万'), (1000, '千'), (100, '百'), (10, '十'), (1, '')):
        digit, n = divmod(n, scale)
        if digit:
            spelling += ('零' if gap else '') + digits[digit] + unit
            gap = False
        elif spelling and n:
            gap = True
    alternatives = (spelling, spelling[1:]) if spelling.startswith('一十') else (spelling,)
    return number if value in alternatives else None


def _constraint(text: str, pattern: re.Pattern) -> Span | None:
    # 列出含例外/转引的完整句或分句，不能从中取掉否定词或限定条件。
    for sentence in _SENTENCES.finditer(text):
        if pattern.search(_compact(sentence[0])):
            a, b = sentence.span()
            while a < b and text[a].isspace():
                a += 1
            return (a, b) if b - a <= _SNIPPET_LIMIT else None
    return None


def _parse(text: _Text):
    m = _CLAUSE.fullmatch(text.compact)
    if (not m or _JOINED.search(m['object']) or (m['event'] and _JOINED.search(m['event']))
            or (m['number'] and _integer(m['number']) is None)):
        return None
    return m


def _dim(key: str, relation: Relation, c: Span | None, l: Span | None) -> Dimension:
    return dict(key=key, relation=relation, contract_span=c, law_span=l)


def _compare(index: int, law: str, complete: bool, contract: str | None) -> ConditionCheck:
    contract = (contract if contract and contract.rstrip().endswith(tuple(_END))
                and not _UNSAFE_EXCERPT.search(contract) else None)
    c = _Text.from_raw(contract) if contract else None
    l = _Text.from_raw(law)
    reasons: list[str] = []
    dims: list[Dimension] = []
    result: ConditionCheck = dict(evidence_index=index, status='pending', reasons=reasons, dimensions=dims,
                                 contract_span=c.span(0, len(c.positions)) if c else None,
                                 law_span=l.span(0, len(l.positions)))
    for key, regex in (('exception', _EXCEPT), ('cross_reference', _CROSS)):
        if regex.search(l.compact) or (c and regex.search(c.compact)):
            reasons.append(key)
            dims.append(_dim(key, 'pending', _constraint(c.raw, regex) if c else None, _constraint(l.raw, regex)))
    if c is None:
        reasons.append('contract_source')
    if not complete:
        reasons.append('law_excerpt')
    if reasons:
        return result
    cm, lm = _parse(c), _parse(l)
    if cm is None or lm is None:
        reasons.append('structure')
        return result

    def dim(key: str, relation: Relation):
        def span(t, m):
            return t.span(*m.span(key)) if m[key] else None
        dims.append(_dim(key, relation, span(c, cm), span(l, lm)))

    for key in ('subject', 'matter'):
        if cm[key] != lm[key]:
            reasons.append(key)
        dim(key, 'same' if cm[key] == lm[key] else 'different')
    direction_same = _DIRECTIONS[cm['direction']] == _DIRECTIONS[lm['direction']]
    same_topic = not reasons
    if same_topic and not direction_same:
        reasons.append('direction')
    dim('direction', ('same' if direction_same else 'different') if same_topic else 'pending')

    if cm['start'] or lm['start'] or cm['deadline'] or lm['deadline']:
        start_equal = ((cm['event'], cm['start_end']) == (lm['event'], lm['start_end']))
        if not (cm['start'] and lm['start']):
            reasons.append('start_missing')
            dim('start', 'pending')
        else:
            if not start_equal:
                reasons.append('start')
            dim('start', 'same' if start_equal else 'different')
        if not (cm['deadline'] and lm['deadline']):
            reasons.append('deadline_missing')
            dim('deadline', 'pending')
        else:
            if cm['unit'].removeprefix('个') != lm['unit'].removeprefix('个'):
                reasons.append('unit')
            if cm['limit'] != lm['limit']:
                reasons.append('limit')
            if reasons:
                dim('deadline', 'pending')
            else:
                same_number = _integer(cm['number']) == _integer(lm['number'])
                if not same_number:
                    reasons.append('deadline')
                dim('deadline', 'same' if same_number else 'different')

    if not reasons:  # 必有已识别的主体、事项、义务方向，无空白“一致”。
        reasons.append('listed_same')
        result['status'] = 'same'
    elif reasons in (['direction'], ['deadline']):
        result['status'] = 'different'
    return result


def compare_conditions(verification: dict | None, sent: list[dict], contract: str | None) -> list[ConditionCheck]:
    """contract 只能是调用方确认的已授权 quote_excerpt；不接受意见文字或兜底 quote。"""
    return [_compare(index, law, full, contract) for index, law, full in _sources(verification, sent)]
