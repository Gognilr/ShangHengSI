"""V39-L-05：只核对法规出处、版本与字句。与文件定位、适用性和风险级别无关。

解析时的意见文字仅在本次调用使用。持久化只存字段序号、判定码和来自本地法规库的
公开证据；不把意见片段、相似度、提示词或模型自报的元数据当成法规快照。
"""
import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import load_only

from app.db.base import utcnow
from app.db.models import Law, LawArticle
from app.laws.index import PREFIX, canonical

FIELDS = ('title', 'problem', 'impact', 'basis', 'suggestion', 'suggested_text')
_DIGITS = str.maketrans('０１２３４５６７８９', '0123456789')
_CHINESE = dict(zip('零〇一二三四五六七八九两', (0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2)))
_UNITS = {'十': 10, '百': 100, '千': 1000, '万': 10000}
_NUM = r'[零〇一二三四五六七八九两十百千万0-9０-９]'
_N = rf'{_NUM}(?:\s*{_NUM}){{0,11}}'
_NO = rf'第\s*({_N})\s*条(?:\s*之\s*({_N}))?'
_ARTICLE = re.compile(_NO)
_LEVEL = re.compile(rf'\s*((?:第\s*[（(]?\s*{_N}\s*[）)]?\s*[款项]\s*){{1,2}})')
_MORE = re.compile(r'\s*(?:、|，|,|以及|及|和|与|或)\s*(?=第)')
_RANGE = re.compile(rf'\s*(?:至|到|[-—~～]|(?:、|，|,|以及|及|和|与|或)\s*(?:第|{_NUM})|之\s*(?:[0-9０-９]|[一二三四五六七八九十]))')
_BOOK = re.compile(r'《([^《》\r\n]{1,300})》')
_CONTEXT = re.compile(r'(?:本法|该法|上述法规|该条例|本条例|前述法律|该办法)\s*(?=第)')
_PROJECT = re.compile(r'(?:合同(?:书)?|协议(?:书)?|订单|承诺书|招标文件|投标文件|项目约定|采购文件|技术要求|任务书|补充协议|报价单|清单|附件|标书|章程)$')
_LEGAL = re.compile(r'(?:法|条例|规定|办法|细则|解释|规则|通则|导则|典|决定|批复|意见|通知|规程|准则|公约|条约|规范|标准|制度|纲要)$')
_VERSION = re.compile(r'[（(]([^()（）]{1,40})[）)]')
_YEAR = re.compile(r'(?P<y>\d{4})(?:年|[-./])?(?:(?P<m>\d{1,2})(?:月|[-./])(?P<d>\d{1,2})日?)?')
_REFERENCE = re.compile(r'(?<![A-Za-z0-9_])LAW[0-9０-９]+(?![A-Za-z0-9_])')
_QUOTED = re.compile(r'“([^“”]*)”|"([^"\n]*)"|「([^「」]*)」|‘([^‘’]*)’')
_LEAD = re.compile(r'\s*(?:[，,]?\s*(?:明确)?(?:规定|载明|指出|原文载明|原文|条文|写明|要求|内容)(?:为|是|如下|中)?)?\s*[：:]?\s*')
_NEXT_QUOTE = re.compile(r'\s*(?:[、，,；;]|以及|及|和|与|并|另|(?=[“"「‘]))\s*')
_DIRECT = re.compile(r'\s*(?:明确)?(?:原文(?:为|如下)?|规定如下|条文如下|原文载明)\s*[：:]\s*')
# 无外层引号时，不能把多句的第一句擅自当成全部引文，也不能把混排的审查意见报成字句错误。
_UNCLEAR_DIRECT = re.compile(
    r'[“”「」"‘’；;]|[。！？!?](?=.)|(?<!\d)[.．](?=.)|[.．](?=\D)|'
    r'建议|请(?:注意|核对|核实|复核|确认|补充|修改)|(?:需|应)(?:人工)?(?:核对|复核|确认)|'
    r'据此|审查意见|经审查|本合同|我方|甲方|乙方|现有约定|与之不符|(?:存在|构成)[^。；]{0,14}风险'
)
# 只查找数值的边界，不改写数值。逗号仅在后跟一组三位数字时属于同一数值。
_MEASURE = re.compile(
    r'[+\-＋－−]?[零〇一二三四五六七八九十百千万亿两0-9]+'
    r'(?:[,，][0-9]{3}(?![0-9]))*(?:[.．][0-9]+)?[十百千万亿]*'
    r'(?:[%％‰‱]|人民币|美元|欧元|港元|日元|元|角|分钟|分|个?(?:工作日|自然日|日历日|月|季度)|'
    r'年|周|天|日|小时|时|秒)?'
)
_LIMIT = 48  # 单字段遇到异常长的列举时，保留已经识别的项目并明确提示未全部核对。


def _compact(value: str) -> str:
    return ''.join(value.translate(_DIGITS).split())


def _number(value: str) -> int | None:
    value = _compact(value)
    if value.isascii() and value.isdecimal():
        return int(value) or None
    if all(c in _CHINESE for c in value):
        return int(''.join(str(_CHINESE[c]) for c in value)) or None
    total, last, digit = 0, 100000, None
    for char in value:
        if char in _CHINESE:
            if digit:
                return None
            digit = _CHINESE[char]
        elif char in _UNITS:
            unit = _UNITS[char]
            if unit >= last or digit == 0 or (digit is None and (unit != 10 or total)):
                return None
            total += (digit or 1) * unit
            last, digit = unit, None
        else:
            return None
    return (total + (digit or 0)) or None


def article_key(no: str | None) -> tuple[int, int] | None:
    m = _ARTICLE.fullmatch((no or '').strip())
    if not m:
        return None
    main, suffix = _number(m[1]), _number(m[2]) if m[2] else 0
    return (main, suffix) if main and suffix is not None else None


@dataclass(frozen=True)
class Citation:
    # token / quotes 仅从意见字段截取，禁止序列化入库。
    title: str
    number: str
    level: str
    edition: str
    token: str
    quotes: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    ref: str = ''

    @property
    def key(self):
        return article_key(self.number)


def _edition(title: str, text: str, end: int) -> tuple[str, str, int]:
    """只认明确的版本标注。书名中的普通括号（如解释（一））属于标题。"""
    inner = _VERSION.search(title)
    pos = re.compile(r'\s*').match(text, end).end()
    outer = _VERSION.match(text, pos)
    if inner and inner.end() == len(title) and re.search(r'年|版|修订|修正|公布|施行|\d{4}', inner[1]):
        title = title[:inner.start()]
    else:
        inner = None
    if outer:
        end = outer.end()
    version = (inner or outer)[1] if inner or outer else ''
    if inner and outer:
        version = '?'
    return canonical(re.sub(r'\s+', '', title)), _compact(version), end


def _quotes(tail: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """只把紧跟法规条号、主语明确的文字绑定到该条。"""
    end = _LEAD.match(tail).end()
    values = []
    while m := _QUOTED.match(tail, end):
        values.append(next(x for x in m.groups() if x is not None))
        link = _NEXT_QUOTE.match(tail, m.end())
        if not link:
            end = m.end()
            break
        end = link.end()
    if not values and (direct := _DIRECT.match(tail)):
        wording = tail[direct.end():].strip()
        if not wording or '\n' in wording or '\r' in wording or _UNCLEAR_DIRECT.search(_compact(wording)):
            return (), ('uncertain_quote',)
        return (wording,), ()
    remaining = re.split(r'[；;。\n]', tail[end:], maxsplit=1)[0]
    if any(c in remaining for c in '“”"「」‘’'):
        return tuple(values), ('uncertain_quote',)
    return tuple(values), ()


def citations(text: str) -> list[Citation]:
    """按字段顺序提取书名和条号。枚举中只让最后一条承载的引语也视为归属不明。"""
    out = []
    books = list(_BOOK.finditer(text))
    for index, book in enumerate(books):
        if len(out) >= _LIMIT:
            out.append(Citation('', '', '', '', '', flags=('incomplete',)))
            break
        title, edition, pos = _edition(book[1], text, book.end())
        if _PROJECT.search(title):
            continue
        stop = books[index+1].start() if index + 1 < len(books) else len(text)
        bound = re.search(r'(?:[\[【［]\s*)?(LAW[0-9０-９]+)\s*[\]】］]?\s*[：:]?\s*$', text[max(0, book.start()-28):book.start()])
        parts = []
        start = book.start()
        while len(out) + len(parts) < _LIMIT:
            pos = re.compile(r'\s*').match(text, pos, stop).end()
            m = _ARTICLE.match(text, pos, stop)
            if not m:
                break
            pos = m.end()
            level = _LEVEL.match(text, pos, stop)
            if level:
                pos = level.end()
            parts.append((_compact(m[0]), _compact(level[1]) if level else '', text[start:pos].strip()))
            link = _MORE.match(text, pos, stop)
            if not link:
                break
            start, pos = pos, link.end()
        if not parts:
            if re.match(r'\s*第', text[pos:stop]) and _LEGAL.search(title):
                out.append(Citation(title, '', '', edition, book[0], flags=('incomplete',)))
            continue
        tail = text[pos:stop]
        after = re.match(r'\s*[\[【［]\s*(LAW[0-9０-９]+)\s*[\]】］]', tail)
        if after:
            tail = tail[after.end():]
        quotes, flags = _quotes(tail)
        if bound and after and bound[1] != after[1]:
            flags += ('source_conflict',)
        if _RANGE.match(tail) or re.match(r'\s*第', tail) or re.match(r'\s*之\s*$', tail):
            flags += ('incomplete',)
        if len(parts) > 1 and quotes:
            quotes, flags = (), (*flags, 'uncertain_quote')
        ref = (bound or after)[1] if bound or after else ''
        for no, level, token in parts:
            out.append(Citation(title, no, level, edition, token, quotes, flags, ref))
        if len(out) >= _LIMIT:
            if index + 1 < len(books) or re.match(r'\s*第', tail):
                out.append(Citation('', '', '', '', '', flags=('incomplete',)))
            break
    if _CONTEXT.search(text):
        out.append(Citation('', '', '', '', '', flags=('source_uncertain',)))
    return out


def _whole_matches(value: str, clean: str):
    """按位置顺扫，不让引文的任一端切进金额、比例或期限（包括紧随其后的单位）。"""
    measures = _MEASURE.finditer(value)
    current = next(measures, None)
    for match in re.finditer(re.escape(clean), value):
        for edge in match.span():
            while current and current.end() <= edge:
                current = next(measures, None)
            if current and current.start() < edge:
                break
        else:
            yield match.start()


def _quote_match(body: str, quote: str) -> str:
    clean = _compact(quote)
    if (len(clean) < 6 or not re.search(r'[\u4e00-\u9fffA-Za-z]', clean)
            or re.search(r'…|\.{2,}|（略）|\(略\)|《|[“”"「」]|\[|【|本合同|甲方|乙方', clean)):
        return 'uncertain'
    # 不作标点、字形、数值或同义改写。片段开头不能越过否定词或截去数字前缀。
    value = _compact(body)
    starts = list(_whole_matches(value, clean))
    if not starts:
        return 'different'
    if any(not i or value[i-1] in '。；，：？！、：）)' for i in starts):
        return 'equal'
    if any(value[i-1] in '不未无非勿禁免零一二三四五六七八九十百千万0123456789.-' for i in starts):
        return 'different'
    return 'uncertain'


def _date(value: date | None):
    return value.isoformat() if value else None


def version_info(law) -> dict:
    return dict(law_id=law.id, title=law.title, status_at_check=law.status,
                published_on=_date(law.published_on), effective_on=_date(law.effective_on),
                repealed_on=_date(law.repealed_on))


def snapshot(law, article) -> dict:
    """检索、核对与阅读使用相同身份；同一序号替换过、正文或版本发生变化都能被发现。"""
    row = dict(**version_info(law), article_id=article.id, seq=article.seq,
               article_no=article.article_no, text=article.text)
    row['fingerprint'] = hashlib.sha256(json.dumps(
        row, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    return row


def snapshot_label(row: dict) -> str:
    """现有依据入口共用定位名；无编号的正文只能标真实段序，不能反推条号。"""
    label = f"《{row['title']}》{row.get('article_no') or ''}"
    if not row.get('article_no'):
        label += f" · 第 {row['seq']} 段" if row.get('seq') else ' · 无条号'
    if row.get('published_on'):
        label += f"（{row['published_on']} 公布）"
    return label


def edition_matches(info: dict, edition: str) -> bool:
    if not edition:
        return True
    m = _YEAR.fullmatch(re.sub(r'(?:修订版?|修正版?|版|公布|施行|实施|发布|生效)$', '', edition.removeprefix('于')))
    if not m:
        return False
    key = 'effective_on' if re.search(r'施行|实施|生效', edition) else 'published_on'
    value = info.get(key)
    if m['m']:
        return value == f"{m['y']}-{int(m['m']):02d}-{int(m['d']):02d}"
    return value is not None and value[:4] == m['y']


def _version_flags(info: dict, today: str) -> list[str]:
    state = info.get('status_at_check')
    published, effective, repealed = (info.get(k) for k in ('published_on', 'effective_on', 'repealed_on'))
    flags = [] if state == 'valid' else ['non_current' if state in ('amended', 'repealed', 'not_yet') else 'status_unknown']
    if not published or not effective or (state == 'repealed' and not repealed):
        flags.append('date_unknown')
    if (published and effective and published > effective or published and published > today
            or effective and ((state == 'valid' and effective > today) or (state == 'not_yet' and effective <= today))
            or repealed and ((state == 'valid' and repealed <= today) or (state == 'repealed' and repealed > today))):
        flags.append('date_conflict')
    return flags


def _source_key(row: dict):
    return canonical(row['title']), article_key(row.get('article_no'))


def _identity(row: dict):
    return {k: v for k, v in row.items() if k != 'text'}


def bind_refs(finding, requested: list[str], allowed: list[dict]) -> None:
    """只从本分块通过复检后的引用表构造快照，LAW 序号仅在本次校验内有效。"""
    refs = dict.fromkeys(requested)
    for name in FIELDS:
        for m in _REFERENCE.finditer(getattr(finding, name, '') or ''):
            refs.setdefault(m[0], None)
    for source in allowed:
        code = source['ref']
        if code not in refs or refs[code] is not None:
            continue
        row = {key: source[key] for key in ('title', 'article_no', 'text')}
        if source.get('fingerprint'):
            row.update({key: source[key] for key in (
                'law_id', 'article_id', 'seq', 'status_at_check', 'published_on',
                'effective_on', 'repealed_on', 'fingerprint')})
        refs[code] = len(finding.law_refs)
        finding.law_refs.append(row)
    finding.ref_bindings = refs
    finding.law_unverified = None in refs.values()


class _Catalog:
    """按涉及的标题或已发版本批取目录，再只为相关版本读条号索引、为命中条文读正文。"""

    def __init__(self, db, titles, keys, sent):
        self.by_name = defaultdict(list)
        self.by_key = defaultdict(list)
        self.has_rows = set()
        self.unnumbered = set()
        self.rows = {}
        names = {n for name in titles if name and '\x00' not in name for n in (name, PREFIX+name)}
        law_ids = {row['law_id'] for row in sent if row.get('law_id')}
        if not (names or law_ids):
            return
        versions = db.execute(select(Law.id, Law.title, Law.status, Law.published_on, Law.effective_on,
                                     Law.repealed_on).where(or_(Law.title.in_(names), Law.id.in_(law_ids)))).all()
        for law in versions:
            self.by_name[canonical(law.title)].append(version_info(law))
        if not versions:
            return
        index = db.execute(select(LawArticle.id, LawArticle.law_id, LawArticle.article_no)
                           .where(LawArticle.law_id.in_([law.id for law in versions])))
        names_by_id = {law.id: canonical(law.title) for law in versions}
        ids = {row['article_id'] for row in sent if row.get('article_id')}
        for row in index:
            self.has_rows.add(row.law_id)
            key = article_key(row.article_no)
            if not key:
                self.unnumbered.add(row.law_id)
            elif (names_by_id[row.law_id], key) in keys:
                self.by_key[row.law_id, key].append(row.id)
                ids.add(row.id)
        if ids:
            # 重新联查版本，不能把并发替换后的正文与旧元数据拼成同一张快照。
            rows = db.execute(select(Law, LawArticle).select_from(Law).join(LawArticle)
                              .where(LawArticle.id.in_(ids))
                              .options(load_only(LawArticle.id, LawArticle.seq, LawArticle.article_no, LawArticle.text))
                              .execution_options(populate_existing=True))
            for law, article in rows:
                self.rows[article.id] = snapshot(law, article)

    def locate(self, cite: Citation, item: dict) -> dict | None:
        versions = self.by_name[cite.title]
        if not versions:
            if _LEGAL.search(cite.title):
                item['version_match'] = 'not_recorded'
            else:
                item['flags'].append('source_uncertain')
            return None
        candidates = [v for v in versions if (edition_matches(v, cite.edition) if cite.edition
                                               else v['status_at_check'] == 'valid')]
        if len(candidates) != 1:
            if cite.edition and not candidates:
                item['flags'].append('version_conflict')
            elif len(candidates) > 1 or len(versions) > 1:
                item['version_match'] = 'ambiguous'
                item['available_statuses'] = sorted({v['status_at_check'] for v in candidates or versions})
            else:
                item.update(versions[0])  # 唯一的非现行记录：只说明该状态，不替调用方选版。
            return None
        info = candidates[0]
        item.update(info, version_match='unique')
        if not cite.key:
            return None
        lid = info['law_id']
        matches = self.by_key[lid, cite.key]
        if len(matches) > 1:
            item['article_match'] = 'ambiguous'
        elif not matches:
            item['article_match'] = ('catalog_only' if lid not in self.has_rows else
                                     'unnumbered' if lid in self.unnumbered else 'missing')
        else:
            row = self.rows.get(matches[0])
            if row and all(row[k] == v for k, v in info.items()) and article_key(row['article_no']) == cite.key:
                return row
            item['flags'].append('library_changed')
        return None


def _new_item(field, ordinal, origin):
    return dict(field=field, ordinal=ordinal, origin=origin, version_match='uncertain',
                article_match='unchecked', quote_match='absent', flags=['applicability_unchecked'])


def needs_review(item: dict) -> bool:
    return (item['article_match'] != 'found' or item['version_match'] != 'unique'
            or item['quote_match'] in ('different', 'uncertain')
            or bool(set(item['flags']) - {'applicability_unchecked'}))


def _add_snapshot(rows: list, row: dict):
    if row not in rows:
        rows.append(row)
    return rows.index(row)


def _article(item: dict, row: dict, cite: Citation | None, catalog: _Catalog):
    item.update(_identity(row))
    if row.get('fingerprint'):
        item['version_match'] = 'unique'
        if item['origin'] == 'sent_ref' and catalog.rows.get(row['article_id']) != row:
            item['flags'].append('library_changed')
    else:
        item['flags'].append('snapshot_incomplete')
    key = article_key(row.get('article_no'))
    if not key:
        item['article_match'] = 'unnumbered'
    elif not row.get('text', '').strip():
        item['article_match'] = 'missing'
    elif len(catalog.by_key[row.get('law_id'), key]) > 1:
        item['article_match'] = 'ambiguous'
    elif re.search(rf'\n\s*{_NO}[　 \t]', row['text']):
        item['article_match'] = 'ambiguous'
        item['flags'].append('split_uncertain')
    elif cite and cite.level:
        item['article_match'] = 'level_uncertain'
    else:
        item['article_match'] = 'found'


def _check(finding, by_field, catalog, now):
    refs = list(getattr(finding, 'law_refs', []))
    bindings = getattr(finding, 'ref_bindings', {})
    items, local, sources, used = [], [], set(), set()
    sent_keys = [_source_key(row) for row in refs]
    # 一条意见可同时引用发送候选甲和本地另查的乙。只要甲已有对应出处，
    # 不能把同条意见中没有显式标号的乙误判成“LAW1 指向甲却写了乙”。
    has_pair = any((c.title, c.key) == key and edition_matches(refs[i], c.edition)
                   and (not c.ref or bindings.get(c.ref) == i)
                   for group in by_field.values() for c in group if c.key for i, key in enumerate(sent_keys))
    today = now.astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
    basis = getattr(finding, 'basis', None) or ''
    if getattr(finding, 'source', '') == 'template' or re.search(r'公司(?:规定|要求|制度|范本|审核要求)', basis):
        sources.add('company')
    if re.search(r'商业惯例|商务建议|交易惯例', basis):
        sources.add('business')
    for field in FIELDS:
        text = getattr(finding, field, None) or ''
        if any(_PROJECT.search(m[1].strip()) for m in _BOOK.finditer(text)):
            sources.add('project')
        for ordinal, cite in enumerate(by_field[field], 1):
            item = _new_item(field, ordinal, 'local_lookup')
            item['flags'].extend(cite.flags)
            if cite.number:
                item['requested_no'] = cite.number
            if cite.level:
                item['level'] = cite.level
            if not cite.key:
                if not cite.flags:
                    item['flags'].append('incomplete')
                items.append(item)
                continue
            potential = [i for i, key in enumerate(sent_keys) if key == (cite.title, cite.key)]
            if cite.ref:
                potential = [i for i in potential if i == bindings.get(cite.ref)]
            matched = [i for i in potential if edition_matches(refs[i], cite.edition)]
            if len(matched) == 1:
                idx = matched[0]
                used.add(idx)
                item.update(origin='sent_ref', snapshot_index=idx)
                row = refs[idx]
            else:
                if cite.ref and bindings.get(cite.ref) is None:
                    item['flags'].append('unknown_ref')
                elif potential and not matched:
                    item['flags'].append('version_conflict')
                elif len(matched) > 1:
                    item['flags'].append('version_ambiguous')
                elif refs and (cite.ref or not has_pair):
                    item['flags'].append('source_conflict')
                row = catalog.locate(cite, item)
                if row:
                    item['local_index'] = _add_snapshot(local, row)
            if row:
                _article(item, row, cite, catalog)
            if 'law_id' in item:
                item['flags'].extend(_version_flags(item, today))
            if cite.quotes:
                for i, quote in enumerate(cite.quotes):
                    status = 'uncertain'
                    if (row and item['version_match'] == 'unique' and item['article_match'] == 'found'
                            and not {'incomplete', 'uncertain_quote', 'version_ambiguous'}.intersection(item['flags'])):
                        status = _quote_match(row['text'], quote)
                    items.append(dict(item, quote_index=i, quote_match=status))
            else:
                if 'uncertain_quote' in item['flags']:
                    item['quote_match'] = 'uncertain'
                items.append(item)
    for idx, ref in enumerate(refs):
        if idx in used:
            continue
        item = _new_item('law_refs', idx+1, 'sent_ref')
        item['snapshot_index'] = idx
        _article(item, ref, None, catalog)
        item['flags'].extend(_version_flags(ref, today))
        item['flags'].append('candidate_only')
        if any('source_conflict' in i['flags'] for i in items):
            item['flags'].append('source_conflict')
        items.append(item)
    for n, (code, index) in enumerate(bindings.items(), 1):
        if index is None:
            item = _new_item('law_refs', n, 'unbound')
            item['flags'].append('unknown_ref')
            if re.fullmatch(r'LAW[0-9]{1,6}', code):
                item['ref'] = code
            items.append(item)
    if items:
        sources.add('law' if any('source_uncertain' not in i['flags'] for i in items) else 'uncertain')
    elif basis and not sources:
        sources.add('uncertain')
    finding.law_verification = dict(schema=1, checked_at=now.isoformat(), items=items,
                                    local_refs=local, sources=sorted(sources))
    finding.law_unverified = any(needs_review(i) for i in items)


def verify_findings(db, findings):
    """流式单条、最终整批使用同一判定器；每次只保留本批结果，异常交给现有事务处理。"""
    parsed = [(f, {name: citations(getattr(f, name, None) or '') for name in FIELDS}) for f in findings]
    keys = {(c.title, c.key) for _, fields in parsed for group in fields.values() for c in group if c.key}
    sent = [r for f, _ in parsed for r in getattr(f, 'law_refs', ())]
    keys.update(_source_key(r) for r in sent)
    try:
        catalog = _Catalog(db, {name for name, _ in keys}, keys, sent)
    except SQLAlchemyError:
        # 不把含绑定参数的异常文本写入日志；让上层按原有失败、回滚路径处理。
        raise RuntimeError('法规引用核对时数据库操作失败') from None
    now = utcnow()
    for finding, fields in parsed:
        _check(finding, fields, catalog, now)


def merge_evidence(target, other) -> None:
    """包内 LAW1 不跨包复用；沿用的证据保留各自的时间。只建新列表，不改历史行的 JSON。"""
    refs = list(target.law_refs or [])
    remap = [_add_snapshot(refs, r) for r in other.law_refs or []]
    target.law_refs = refs
    target.law_unverified = target.law_unverified or other.law_unverified
    first, second = target.law_verification, other.law_verification
    if not first and not second:
        return
    merged = dict(first or second, items=[], local_refs=[], sources=[])
    if not first or not second or first.get('legacy') or second.get('legacy'):
        merged['legacy'] = True
    for origin, evidence in ((target, first), (other, second)):
        if not evidence:
            continue
        merged['sources'] = sorted(set(merged['sources']) | set(evidence['sources']))
        local = [_add_snapshot(merged['local_refs'], r) for r in evidence['local_refs']]
        for previous in evidence['items']:
            item = dict(previous)
            if origin is other and 'snapshot_index' in item:
                item['snapshot_index'] = remap[item['snapshot_index']]
            field = item['field']
            if field == 'law_refs' and 'snapshot_index' in item:
                # 仅候选的序号跟随快照；正文内第几次提及、未知 LAW 编号都不重排。
                item['ordinal'] = item['snapshot_index'] + 1
            if 'local_index' in item:
                item['local_index'] = local[item['local_index']]
            when = item.get('checked_at', evidence['checked_at'])
            if when != merged['checked_at']:
                item['checked_at'] = when
            if origin is other:
                # 只保留归属标记。候选/未知编号没有对应的意见原句，不能随正文一起归到主意见。
                if (field == 'law_refs' and item not in merged['items']) or (
                        field in FIELDS and getattr(target, field, None) != getattr(other, field, None)):
                    item['detached'] = True
            if item not in merged['items']:
                merged['items'].append(item)
    target.law_verification = merged
    if any(i.get('detached') for i in merged['items']):
        target.law_unverified = True


def present(finding, restored: dict, can_read: bool) -> dict | None:
    """只读保存的事实。引语由已有授权字段即时提取；还原或合并使对应关系不可靠时只显示字段。"""
    evidence = finding.law_verification
    if not evidence:
        return None
    output = dict(evidence, items=[], local_refs=evidence['local_refs'] if can_read else [])
    by_field = {}
    for previous in evidence['items']:
        item = dict(previous)
        output['items'].append(item)
        if not can_read and item['origin'] == 'local_lookup':
            item.pop('local_index', None)
            for key in ('law_id', 'seq', 'article_id', 'fingerprint'):
                item.pop(key, None)
        field = item['field']
        if field not in FIELDS or item.get('detached') or not restored.get(field):
            continue
        if field not in by_field:
            # 还原前后分别匹配，不拿模型偏移切割已经还原的意见。
            by_field[field] = citations(getattr(finding, field) or ''), citations(restored[field])
        original, shown = by_field[field]
        i = item['ordinal'] - 1
        if i < 0 or i >= len(original) or len(original) != len(shown) or original[i] != shown[i]:
            continue
        if shown[i].token:
            token = shown[i].token
            # 连写的后续条号只含顿号和条号；即使目录缺失，也需看得出属于哪部法规。
            item['label'] = token if token.startswith('《') else f'《{shown[i].title}》{shown[i].number}{shown[i].level}'
        index = item.get('quote_index')
        if index is not None and 0 <= index < len(shown[i].quotes):
            item['opinion_quote'] = shown[i].quotes[index]
    return output
