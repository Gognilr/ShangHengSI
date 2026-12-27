"""追问对话（SPEC 13、19.6，设计 docs/design/M6.md 第七节）。

- 用户问题先在服务端脱敏（对照表 → 已记住名称与自定义敏感词 → 9.3 第 2、4～7 步），预览与发送各算一次，
  发送时不接受前端传来的脱敏结果。对照表里没有的对象换成按任务编号的代号（[公司_Q1]），发送前写入本任务对照表
  （加密），因此用户问题和模型回复都能还原，同一对象在后续追问中沿用同一代号（Q-97）；结果经模型网关（上限 → 出口复检 → 发送 → 记录）发出，不自动重试。
- chat_messages 只存代号形式；返回给前端时按对照表还原。失败时不写对话。
- 日志只写任务 id、llm_call id 和状态，不写问题与回复。
"""
import json
import logging
import re
from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy import exists, select
from sqlalchemy.orm import Session
from app.admin.settings_store import get_setting

from app.db.base import utcnow
from app.db.models import ChatMessage, DocNode, LlmCall, LlmModel, Finding, RedactionMap, RedactionTerm, ReviewRun, Task, TaskFile, User
from app.llm import gateway, usage
from app.models_api import select_model
from app.parsing.model import strip_invisible
from app.redaction import dates, detect, ner, parties, placeholders, recheck, suspects
from app.redaction.engine import (_load_full_map, build_outbound, load_redaction_map,
                                  write_full_map)
from app.redaction.outbound import docx_story_loc, escape_document_tags
from app.redaction.restore import check, restore, _LOCATION
from app.review.service import _View, MarkOut
from app.review.prompt import chat_system_prompt, split_outbound
from app.security import crypto
from app.security.errors import AppError

logger = logging.getLogger("app.chat")

MAX_CHARS = 1000
HISTORY_LIMIT = 10  # 最近 10 条对话（SPEC 13）
TIMEOUT_S = 120  # 同步返回，超时 120 秒（SPEC 13）
_SEVERITY = {"high": "高", "medium": "中", "low": "低"}
_SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


_ERRORS = {
    "BLOCKED": (409, "CHAT_BLOCKED", "问题中仍含未脱敏的信息，已拦截，未发送"),
    "CAP_REACHED": (409, "CHAT_CAP_REACHED", gateway.MESSAGES["CAP_REACHED"]),
    "USER_CAP_REACHED": (409, "USER_CAP_REACHED", gateway.MESSAGES["USER_CAP_REACHED"]),
    "NOT_CONFIGURED": (409, "CHAT_NOT_CONFIGURED", gateway.MESSAGES["NOT_CONFIGURED"]),
}
_FAILED = (502, "CHAT_FAILED", "回复失败，请稍后重试")

REASON_ORIGINAL_DELETED = "原件已按保留期限删除，不能追问"
REASON_LOCAL_ONLY = "该任务的外发策略为不外发，不提供追问"
REASON_NO_RUN = "该任务尚未完成任何审核轮次，暂不能追问"
REASON_BUSY = "任务正在重新审核或等待确认，完成后可以追问"


# ---------------------------------------------------------------- 可用条件（Q-88）


def availability(db: Session, task: Task) -> tuple[ReviewRun | None, str | None]:
    """(用于问题清单摘要的轮次, 不可用原因)。可用时原因为 None。"""
    if db.scalar(select(exists().where(TaskFile.task_id == task.id, TaskFile.original_deleted_at.is_not(None)))):
        return None, REASON_ORIGINAL_DELETED  # 保留期清理后不再提供追问（SPEC 16.4，M7-06）
    if task.policy != "ai":
        return None, REASON_LOCAL_ONLY
    run = db.scalar(select(ReviewRun).where(ReviewRun.task_id == task.id,
                                            ReviewRun.status.in_(("completed", "partial")))
                    .order_by(ReviewRun.run_no.desc()).limit(1))
    if run is None:
        return None, REASON_NO_RUN
    if task.status != "reviewed":
        return None, REASON_BUSY
    return run, None


def _require(db: Session, task: Task) -> ReviewRun:
    run, reason = availability(db, task)
    if run is None:
        raise AppError(409, "CHAT_UNAVAILABLE", reason or REASON_NO_RUN)
    return run


# ---------------------------------------------------------------- 问题脱敏（Q-89）


def _value_spans(text: str, value: str) -> list[tuple[int, int]]:
    """真实值在问题中的位置，判定规则与出口复检（recheck._value_positions）一致，但返回起止位置。"""
    value = value.strip()
    if len(value) < 2:
        return []
    if not recheck._NUMERIC_VALUE.match(value):
        return [m.span() for m in recheck._text_pattern(value).finditer(text)]
    out = []
    n_digits = len(recheck._digits(value))
    for m in re.finditer(re.escape(value), text):
        if recheck._digit_bounded(text, m.start(), m.end()) and (
                n_digits >= recheck._SHORT_DIGITS or recheck._has_currency(text, m.start(), m.end())):
            out.append(m.span())
    if n_digits >= recheck._LONG_DIGITS:
        compact = recheck._digits(value)
        for m in re.finditer(r"(?<!\d)\d[\d \-]*\d(?!\d)", text):
            if compact in recheck._digits(m.group()):
                out.append(m.span())
    if recheck._AMOUNT_VALUE.match(value):
        target = recheck._decimal(value)
        for m in recheck._NUMBER_IN_TEXT.finditer(text):
            if recheck._decimal(m.group(1)) == target and recheck._has_currency(text, m.start(1), m.end(1)):
                out.append(m.span(1))
    return out


@dataclass(frozen=True)
class _Span:
    start: int
    end: int
    code: str


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip()).casefold()


_LOW_ORG_GENERIC = frozenset({"海运", "空运", "陆运", "铁运", "快递", "物流", "货代", "银行", "保险", "海关", "税务", "法院"})


def _low_org_candidate(surface: str) -> bool:
    """助手提问里实体识别低分的公司简称（“宁德时代”0.17、“中石化”0.34），V31Q-114 R4：用户自由输入里没登记过的简称
    只能靠模型，低分的中文短名也列为不确定项、发送前由用户决定。常用词、法律词、地名、行业词与泛称不列。"""
    from app.redaction import dictionaries as D, suspects as S
    if not re.fullmatch(r'[一-鿿]{2,8}', surface) or surface[0] in '我你他她它本贵该此其各':
        return False
    if (surface in D.zh_words() or surface in D.zh_legal_finance() or surface in D.common_terms()
            or surface.casefold() in ner._stopwords() or surface in _LOW_ORG_GENERIC
            or D.is_known_place(surface) or parties.is_place_chain(surface)
            or parties._strip_industry(surface) == ''):
        return False
    head = re.sub(r'(?:公司|集团|厂)$', '', surface)
    return head == surface or head not in S._GENERIC_BEFORE_COMPANY  # “物流公司”“保险公司”是泛称


@lru_cache(maxsize=8192)
def _derived_names(name: str) -> tuple[list[str], list[str]]:
    """已记住名称的字号派生结果按名称缓存（每条消息都要对全部启用名称派生一次）。"""
    return parties.derived_names(name)


@dataclass
class Redacted:
    text: str  # 代号形式的问题
    changed: bool  # 与原文不同
    new_entries: dict[str, str]  # 本次新分配的追问代号 → 真实值（发送前写入对照表）
    suspects: list[dict]  # 原文未替换区间；偏移量相对 message.strip()


def _redact(message: str, full_map: dict[str, str], terms: list[tuple[str, str]],
            decisions: list[dict] | None = None, *, allocator=None) -> Redacted:
    # 审核追问与助手消息共用此处；本地翻译在段落边界让路（V31-U5 5.2）。
    from app.assistant.local_translation import priority
    with priority():
        return _redact_text(message, full_map, terms, decisions, allocator=allocator)


def _redact_text(message: str, full_map: dict[str, str], terms: list[tuple[str, str]],
                 decisions: list[dict] | None = None, *, allocator=None) -> Redacted:
    """纯函数：按 full_map（本任务对照表）和 terms（(名称, 类别)）脱敏。已被前一步替换的文字不再参与后续识别。"""
    text = message.strip()
    shift_days = int(full_map.get('@date_shift_days', '0'))
    date_index = max((int(m[1]) for key in full_map if (m := re.search(r'#D(\d+)$', key))), default=0)
    full_map = {k: v for k, v in full_map.items() if not k.startswith('@') and not re.search(r'#D\d+$', k)}
    accepted: list[_Span] = []
    new_entries: dict[str, str] = {}
    next_no = max((n for k in full_map if (n := placeholders.chat_number(k)) is not None), default=0) + 1
    from app.redaction.dictionaries import is_known_place
    mapping = [(key.split('#', 1)[0], value) for key, value in full_map.items() if value]
    org_spans = [(a, b) for _, a, b in parties.find_labeled_parties(text)] + parties.find_other_org_names(text)
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    cross = [(offsets[i] + a, offsets[i] + b, offsets[j] + c, offsets[j] + d, name)
             for i, a, b, j, c, d, name, _ in parties.find_cross_node_parties(lines)]
    cross_spans = [(a, b) for a, b, c, d, _ in cross] + [(c, d) for a, b, c, d, _ in cross]
    known_spans = [(a, b) for _, value in mapping for a, b in _value_spans(text, value)]
    explicit = {parties.normalize(value) for value in full_map.values()}
    explicit.update(parties.normalize(text[a:b]) for _, a, b in parties.find_labeled_parties(text))
    public_spans = parties.public_preservation_spans(text, explicit_names=explicit,
        private_spans=org_spans + cross_spans,
        overrides=known_spans + [m.span() for term, _ in terms for m in parties.name_pattern(term).finditer(text)])
    english_brands = {(code, parties.normalize(alias)) for code, value in mapping
                      for alias in parties.derived_names(value)[0] if re.fullmatch(r'[A-Za-z]+', alias)}

    def take(start: int, end: int, code: str) -> None:
        if start >= end or any(s.start < end and start < s.end for s in accepted) or any(a < end and start < b for a, b in public_spans):
            return
        accepted.append(_Span(start, end, code))

    # 1. 本任务对照表（含以前追问分配的代号）：真实值 → 代号（“代号#序号”的键取 # 前的代号），长的优先
    by_value = {_norm(value): code for code, value in mapping}
    for code, value in sorted(mapping, key=lambda kv: len(kv[1]), reverse=True):
        for start, end in _value_spans(text, value):
            if ((code, parties.normalize(value)) in english_brands
                    and not detect.english_alias_allowed(text, start, end)):
                continue
            take(start, end, code)

    def code_for(surface: str, category: str, country: str | None = None) -> str:
        """对照表中已有的用原代号；没有的分配新的追问代号，同一对象（规范化后相同）只分配一次。"""
        nonlocal next_no
        known = by_value.get(_norm(surface))
        if known:
            return known
        if allocator is None:
            code = placeholders.chat_code(category, next_no, country)
            next_no += 1
        elif category == "ORG":
            code = allocator.org(surface, "公司")
        elif category == "ADDR":
            code = allocator.address(country or "国家未知", surface)
        elif category in placeholders.FIXED:
            code = allocator.fixed(category, surface)
        else:
            code = allocator.numbered(category, surface)
        new_entries[code] = surface
        by_value[_norm(surface)] = code
        return code

    def remember_alias(code: str, surface: str) -> None:
        if any(k.split('#', 1)[0] == code and v == surface for k, v in {**full_map, **new_entries}.items()):
            return
        number = 1
        while f'{code}#{number}' in full_map or f'{code}#{number}' in new_entries:
            number += 1
        new_entries[f'{code}#{number}'] = surface

    # 2. 启用的已记住名称与自定义敏感词
    for term, category in sorted(terms, key=lambda t: len(t[0]), reverse=True):
        spans = _value_spans(text, term)
        if spans:
            code = code_for(text[spans[0][0]:spans[0][1]], category)
            for start, end in spans:
                take(start, end, code)

    # 3. 9.3 第 2 步：带企业后缀的名称（标签后的签约方、正文中的其他企业名称）
    org_names = [text[a:b] for a, b in org_spans] + [name for _, _, _, _, name in cross]
    links = parties.bilingual_links([value for _, value in mapping] + org_names)
    known_parties = {parties.normalize(value): (code, value) for code, value in mapping}
    for english_key, chinese_key in links.items():
        known = known_parties.get(chinese_key)
        if known:
            code = known[0]
        else:
            chinese_surface = next(name for name in org_names if parties.normalize(name) == chinese_key)
            code = code_for(chinese_surface, 'ORG')
        for surface in org_names:
            if parties.normalize(surface) != english_key:
                continue
            by_value[_norm(surface)] = code
            remember_alias(code, surface)
    for a, b, c, d, name in cross:
        code = code_for(name, 'ORG')
        take(a, b, code)
        take(c, d, code)
        remember_alias(code, text[a:b])
        remember_alias(code, text[c:d])
    for start, end in org_spans:
        if not any(s.start < end and start < s.end for s in accepted):
            take(start, end, code_for(text[start:end], "ORG"))

    # V2-B-03：只从已有主体的完整名称派生，沿用原代号。
    short_derived = []
    derived = []
    for key, value in [*mapping, *list(new_entries.items())]:
        auto, short = parties.derived_names(value)
        short_derived.extend(short)
        derived += [(key.split('#', 1)[0], alias) for alias in auto]
    # V31Q-114 R2：已记住的公司名称同样派生字号（“宁德时代”），与审核正文一致；只在字号出现时才分配代号，二字字号列为不确定项。
    known_values = {_norm(value) for _, value in mapping}
    for term, category in terms:
        if category not in ('ORG', 'OUR') or _norm(term) in known_values:
            continue
        auto, short = _derived_names(term)
        short_derived.extend(alias for alias in short if alias in text)
        present = [alias for alias in auto if _value_spans(text, alias)]
        if present:
            code = code_for(term, 'ORG')
            derived += [(code, alias) for alias in present]
    # 两个以上主体派生出同一英文字号时不归任何一方，只列疑似（V2Q-173）
    owners = {}
    for code, alias in derived:
        if re.fullmatch(r'[A-Za-z]+', alias):
            owners.setdefault(alias.casefold(), set()).add(code)
    shared = {alias for alias, codes in owners.items() if len(codes) > 1}
    short_derived += sorted({alias for _, alias in derived if alias.casefold() in shared})
    for code, alias in derived:
        if alias.casefold() in shared:
            continue
        for start, end in _value_spans(text, alias):
            english = re.fullmatch(r'[A-Za-z]+', alias) is not None
            if english and not detect.english_alias_allowed(text, start, end):
                continue
            take(start, end, code)
            if english and any(s.start == start and s.end == end and s.code == code for s in accepted):
                remember_alias(code, text[start:end])

    # 4. 9.3 第 4～7 步：格式化信息、金额、人名、地址
    # V31Q-114 R3：用户打字就是口语，助手消息与追问也用逐字稿的口语金额与口语单价（“380万”“每吨4800”），只增不减。
    from app.assistant import spoken_amount
    for find in (detect.find_formatted, detect.find_amounts, detect.find_bare_amounts, spoken_amount.find_amounts,
                 spoken_amount.find_unit_prices, spoken_amount.find_spoken_refs, detect.find_persons, detect.find_addresses, detect.find_projects):
        for hit in find(text):
            if hit.category == 'PROJECT':
                # V2Q-50：与正文相同，完整包含的任何类别均让位；部分交叉仍先到先得。
                overlaps = [s for s in accepted if s.start < hit.end and hit.start < s.end]
                if any(not (hit.start <= s.start and s.end <= hit.end) for s in overlaps):
                    continue
                accepted = [s for s in accepted if s not in overlaps]
            if any(s.start < hit.end and hit.start < s.end for s in accepted):
                continue
            country = hit.key if hit.category == "ADDR" and hit.key else None
            code = code_for(text[hit.start:hit.end], hit.category, country)
            take(hit.start, hit.end, code)
            if hit.category == 'ADDR' and any(s.start == hit.start and s.end == hit.end and s.code == code for s in accepted):
                for start, end in detect.address_extension_parts(text):
                    if hit.start <= start and end <= hit.end:
                        remember_alias(code, text[start:end].strip())

    # B-17：本问题中新识别的英文姓名也按规范形式全文一致替换。
    for hit in detect.find_persons(text):
        surface = text[hit.start:hit.end]
        if any(c.isascii() and c.isalpha() for c in surface):
            code = code_for(surface, 'PERSON')
            for match in parties.name_pattern(surface, case_sensitive=parties.single_english_word(surface)).finditer(text):
                take(match.start(), match.end(), code)
    model_suspects = []
    for hit in ner.recognize(parties.bilingual_label_text(ner.mask(text, [(s.start, s.end) for s in accepted] + public_spans))):
        if any(s.start < hit.end and hit.start < s.end for s in accepted) or any(a < hit.end and hit.start < b for a, b in public_spans):
            continue
        if is_known_place(text[hit.start:hit.end]):
            continue
        if hit.score >= ner.HIGH:
            surface = text[hit.start:hit.end]
            country = detect.find_country(surface) if hit.label == 'ADDR' else None
            take(hit.start, hit.end, code_for(surface, hit.label, country))
        elif hit.score >= ner.MEDIUM or (hit.label == 'ORG' and hit.score >= ner.LOW_ORG
                                         and _low_org_candidate(text[hit.start:hit.end])):
            model_suspects.append({'start': hit.start, 'end': hit.end,
                                   'text': text[hit.start:hit.end], 'reason': 'ner'})

    found = [{"start": s.start, "end": s.end, "text": text[s.start:s.end], "reason": s.reason}
             for s in suspects.find_suspects(text, [(s.start, s.end) for s in accepted] + public_spans, derived=short_derived,
                                            lowercase_words=suspects.lowercase_evidence(text))]
    for suspect in model_suspects:
        if not any((s['start'], s['end']) == (suspect['start'], suspect['end']) for s in found):
            found.append(suspect)
    if decisions is not None:  # None 只作预览；发送即使没传决定也用空列表重新校验。
        for suspect in found:
            matches = [d for d in decisions if (d["start"], d["end"]) == (suspect["start"], suspect["end"])]
            if not matches:
                raise AppError(409, "CHAT_SUSPECTS_PENDING", "问题中有尚未确认的疑似敏感信息")
            # 未写明重复决定的取舍：同一区间多条决定一律拒绝，避免依赖请求顺序（Q-159）。
            if len(matches) != 1:
                raise AppError(422, "VALIDATION_ERROR", "同一疑似敏感信息只能提交一个决定")
            decision = matches[0]
            if decision["decision"] == "replace":
                category = decision.get("category")
                if category not in ("ORG", "PERSON", "CUSTOM"):
                    raise AppError(422, "VALIDATION_ERROR", "替换疑似敏感信息时必须选择类别")
                take(suspect["start"], suspect["end"], code_for(suspect["text"], category))

    out, pos = [], 0
    for span in sorted(accepted, key=lambda s: s.start):
        out.append(text[pos:span.start])
        out.append(span.code)
        pos = span.end
    out.append(text[pos:])
    redacted = escape_document_tags("".join(out))
    used = {s.code for s in accepted}
    recorded = {k: v for k, v in new_entries.items() if k.split('#', 1)[0] in used}
    redacted, date_entries = dates.shift_text(redacted, shift_days, start_index=date_index)
    return Redacted(redacted, redacted != text, {**recorded, **date_entries}, found)


def _terms(db: Session) -> list[tuple[str, str]]:
    return [(crypto.decrypt_text(r.term_enc), r.category)
            for r in db.scalars(select(RedactionTerm).where(RedactionTerm.enabled.is_(True)))]


def redact_question(db: Session, task: Task, message: str) -> tuple[str, bool]:
    """预览用：(代号形式的问题, 是否与原文不同)；不写对照表。"""
    r = _redact(message, _question_map(db, task, _load_full_map(db, task.id)), _terms(db))
    return r.text, r.changed


def _question_map(db, task, mapping):
    # 开关只影响重算；已平移正文的追问继续沿用原坐标，关闭并重算后不再平移。
    if not get_setting(db, 'redaction.date_shift') and not any(re.search(r'#D\d+$', k) for k in mapping):
        return {k: v for k, v in mapping.items() if k != '@date_shift_days'}
    return mapping


def _redact_and_record(db: Session, task: Task, message: str, decisions: list[dict] | None = None) -> str:
    """发送用：锁住本任务对照表后脱敏，新分配的追问代号写入对照表并提交，再返回代号形式的问题。

    在调用模型之前提交：同一任务并发追问时不会把同一代号分给不同对象；发送失败时多出的条目不影响还原。
    """
    db.scalar(select(RedactionMap).where(RedactionMap.task_id == task.id).with_for_update())
    full_map = _load_full_map(db, task.id)
    r = _redact(message, _question_map(db, task, full_map), _terms(db), decisions=decisions or [])
    if r.new_entries:
        write_full_map(db, task.id, {**full_map, **r.new_entries})
    db.commit()
    return r.text


# ---------------------------------------------------------------- 消息


def _document(db: Session, task: Task, chunk_chars: int = 60000, *, file_ids=None) -> str:
    """最新外发文本（reviewed 状态下脱敏未变，与最新轮次一致）；超过分段长度时在行边界截断（Q-90）。"""
    parties, body = split_outbound(build_outbound(db, task, "review", file_ids=file_ids).text)
    limit = chunk_chars
    note = ""
    if len(body) > limit:
        cut = body.rfind("\n", 0, limit)
        body = body[:cut if cut > 0 else limit]
        note = f"\n（文件较长，以上只含前 {len(body)} 字）"
    head = parties + "\n" if parties else ""
    return f"{head}【待审核文件】\n<document>\n{body}\n</document>{note}"


def _findings_summary(db: Session, run: ReviewRun) -> str:
    rows = sorted(db.scalars(select(Finding).where(Finding.run_id == run.id)),
                  key=lambda f: (_SEVERITY_ORDER.get(f.severity, 9), f.seq))
    rows = [f for f in rows if not any(docx_story_loc(loc) for loc in f.locs or [])]
    if not rows:
        return "【问题清单摘要】本轮没有可附带的问题"
    lines = []
    for i, f in enumerate(rows, start=1):
        where = "、".join(f.locs or []) or ("缺失项" if f.missing else "无位置")
        lines.append(f"{i}. [{_SEVERITY.get(f.severity, f.severity)}] {escape_document_tags(f.title)}（{where}）")
    return "【问题清单摘要】\n" + "\n".join(lines)


def _history(db: Session, task: Task) -> list[ChatMessage]:
    rows = list(db.scalars(select(ChatMessage).where(ChatMessage.task_id == task.id)
                           .order_by(ChatMessage.id.desc()).limit(HISTORY_LIMIT)))[::-1]
    # 改我方之前的对话里 [我方] 指另一方，不再作为上下文发给模型（V36-R-03）
    from app.redaction.engine import _restorable, _date_pairs
    from app.redaction.restore import _candidates
    current = _load_full_map(db, task.id)
    known = _restorable(current)
    current_dates = _date_pairs(current) or {}
    evidence = _message_evidence(db, task, rows)
    out = []
    for m in rows:
        if not evidence[m.id]:
            # 普通旧文本不依赖任何映射，仍可经网关复检作为上下文；缺依据的旧代号/日期不进入新请求。
            if m.restore_call_id is None and not _candidates().search(m.content_redacted) and not dates.find_dates(m.content_redacted):
                out.append(m)
            continue
        values = json.loads(crypto.decrypt_text(evidence[m.id]))
        old_mapping, old_dates = _restorable(values), _date_pairs(values)
        if (all(known.get(k) == v for k, v in old_mapping.items())
                and all(current_dates.get(k) == v for k, v in (old_dates or {}).items())
                and check(m.content_redacted, old_mapping, dates=old_dates).text ==
                    check(m.content_redacted, known, dates=_date_pairs(current)).text):
            out.append(m)
    return out


def _message_evidence(db, task, rows):
    # 原件删除后，即使仍有等待保留期清理的记录也不再以其证据复原金额。
    if db.scalar(select(exists().where(TaskFile.task_id == task.id, TaskFile.original_deleted_at.is_not(None)))):
        return {m.id: None for m in rows}
    ids = {m.restore_call_id for m in rows if m.restore_call_id is not None}
    calls = {c.id: c.restore_enc for c in db.scalars(select(LlmCall).where(
        LlmCall.id.in_(ids), LlmCall.task_id == task.id, LlmCall.user_id == task.owner_id,
        LlmCall.purpose == "chat", LlmCall.status == "sent", LlmCall.body_cleared_at.is_(None)))}
    return {m.id: calls.get(m.restore_call_id) for m in rows}


def message_maps(db: Session, task: Task, rows, current: dict[str, str]) -> dict[int, dict[str, str]]:
    from app.redaction.engine import _restorable
    return {mid: _restorable(json.loads(crypto.decrypt_text(blob))) if blob else {}
            for mid, blob in _message_evidence(db, task, rows).items()}


def build_messages(db: Session, task: Task, run: ReviewRun, question: str, chunk_chars: int = 60000) -> list[dict]:
    """system（模板第 1–7 条 + 自然语言回答）→ 外发文本与问题清单摘要 → 最近 10 条对话 → 新问题（均为代号形式）。"""
    _version, system = chat_system_prompt()
    from app.checks.service import local_summary
    from app.checks.ratios import section
    if not run.file_ids:
        raise AppError(409, "RUN_SCOPE_UNAVAILABLE", "本轮材料依据缺失，请重新审核")
    import uuid
    file_ids = [uuid.UUID(fid) for fid in run.file_ids]
    selected = list(db.scalars(select(TaskFile).where(TaskFile.task_id == task.id,
                         TaskFile.id.in_(file_ids), TaskFile.original_deleted_at.is_(None))))
    if {f.id for f in selected} != set(file_ids):
        raise AppError(409, "RUN_SCOPE_UNAVAILABLE", "本轮材料已失效，请重新审核")
    summary = local_summary(db, task, file_ids=file_ids)
    local = ('\n【本地校验摘要】\n' + escape_document_tags(summary)) if summary else ''
    ratios = section(db, task, {f.seq for f in selected})
    if ratios:
        local += '\n' + ratios
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": _document(db, task, chunk_chars, file_ids=run.file_ids) + local + "\n" + _findings_summary(db, run)}]
    messages += [{"role": m.role, "content": m.content_redacted} for m in _history(db, task)]
    messages.append({"role": "user", "content": question})
    return messages


# ---------------------------------------------------------------- 对外函数


def message_out(m: ChatMessage, mapping: dict[str, str], *, locations=None, dates=None, calc_context=None) -> dict:
    checked = check(m.content_redacted, mapping, locations=locations, dates=dates) if m.role == 'assistant' or dates is not None else None
    result = {"id": m.id, "role": m.role,
            "content": checked.text if checked else restore(m.content_redacted, mapping),
            "marks": [MarkOut.model_validate(mark).model_dump() for mark in checked.marks] if checked and m.role == 'assistant' else [],
            "created_at": m.created_at}
    from app.calc import add_to_message
    result['calcs'] = []
    if m.role == 'assistant':
        add_to_message(result, m.content_redacted, mapping, **(calc_context or {}), locations=locations, dates=dates,
                       evidence_available=calc_context is not None)
    return result


def _locations(db, task, messages):
    locs = {match.group().strip('[]') for message in messages if message.role == 'assistant'
            for match in _LOCATION.finditer(message.content_redacted or '')}
    return _View(db, task.id).readable(locs) if locs else {}


def list_messages(db: Session, task: Task) -> dict:
    _run, reason = availability(db, task)
    rows = list(db.scalars(select(ChatMessage).where(ChatMessage.task_id == task.id).order_by(ChatMessage.id)))
    from app.redaction.engine import _date_pairs, _restorable
    evidence = _message_evidence(db, task, rows)
    items = []
    for m in rows:
        values = json.loads(crypto.decrypt_text(evidence[m.id])) if evidence[m.id] else {}
        items.append(message_out(m, _restorable(values), locations=values.get("@chat_locations_v1", {}),
                                 dates=_date_pairs(values) if evidence[m.id] else {},
                                 calc_context=values.get("@chat_calc_v1")))
    return {"available": reason is None, "reason": reason, "items": items}


def preview(db: Session, task: Task, message: str) -> dict:
    message = strip_invisible(message)
    _require(db, task)
    r = _redact(message, _question_map(db, task, _load_full_map(db, task.id)), _terms(db))
    return {"redacted": r.text, "changed": r.changed, "suspects": r.suspects}


def send(db: Session, task: Task, user: User, message: str, decisions: list[dict] | None = None) -> dict:
    message = strip_invisible(message)
    run = _require(db, task)
    model = db.get(LlmModel, run.model_id) if run.model_id is not None else None
    if model is None or not model.enabled or not model.for_review:
        model = select_model(db, None, "review")
    reached = usage.cap_reached(db, user.id, "chat", model.id)
    if reached:
        status, code, text = _ERRORS[reached]
        raise AppError(status, code, text)
    question = (_redact_and_record(db, task, message, decisions) if decisions
                else _redact_and_record(db, task, message))
    messages = build_messages(db, task, run, question, model.chunk_chars)
    from app.laws.retrieve import question_refs
    law_section = question_refs(db,task,message)
    if law_section:
        messages[1]['content'] += '\n'+law_section
    # 在调用前捕获本机计算来源，绑定实际用户消息中的代号及本轮实际发出的正文位置。
    # 不向模型添加这些本机原文标签、币种或快照。
    import uuid
    from app.redaction.engine import map_snapshot, _restorable, _date_pairs
    from app.calc import code_context
    wire = "\n".join(m["content"] for m in messages if m["role"] == "user")
    pre_map = _restorable(json.loads(crypto.decrypt_text(map_snapshot(db, task.id, wire))))
    document = messages[1]['content'].partition("<document>")[2].partition("</document>")[0]
    # 仅消费服务端生成的行首位置，不采用正文、用户问题或模型写出的任意位置编号。
    locs = {m[1] for m in re.finditer(r"^\[(F\d+(?:-[A-Z]{1,2}\d+){1,4})\] ", document, re.M)}
    file_ids = [uuid.UUID(fid) for fid in run.file_ids]
    locs = set(db.scalars(select(DocNode.loc).where(DocNode.task_id == task.id,
                          DocNode.file_id.in_(file_ids), DocNode.part == "body", DocNode.loc.in_(locs))))
    context = code_context(db, task, wire, pre_map, file_ids=file_ids, locs=locs)
    locations = _View(db, task.id, run).readable(locs)
    try:
        result = gateway.call_model(db, model_id=model.id, purpose="chat", messages=messages, user_id=user.id, task_id=task.id,
                                    task_title=task.title, json_mode=False, timeout_s=TIMEOUT_S, retry=False)
    except gateway.GatewayError as exc:
        logger.info("task %s 追问失败 llm_call=%s 错误=%s", task.id, exc.llm_call_id, exc.code)
        status, code, text = _ERRORS.get(exc.code, _FAILED)
        if exc.code == 'BLOCKED' and exc.reasons:
            text = '本次请求被发送前复检拦截：' + gateway.describe_reasons(exc.reasons)
        raise AppError(status, code, text) from None
    # 网关记录已经独立提交。先锁任务再锁调用，与原件清理顺序一致；
    # 仅对同任务、本人且未清理的成功调用写入加密上下文，和聊天消息一同提交。
    # 如期间被清理，不得复活证据。
    locked_task = db.scalar(select(Task).where(Task.id == task.id, Task.owner_id == user.id).with_for_update())
    if locked_task is None:
        raise AppError(404, "TASK_NOT_FOUND", "任务不存在")
    accepted = db.scalar(select(LlmCall).where(LlmCall.id == result.llm_call_id,
                         LlmCall.task_id == task.id, LlmCall.user_id == user.id,
                         LlmCall.purpose == "chat", LlmCall.status == "sent",
                         LlmCall.body_cleared_at.is_(None)).with_for_update())
    expired = db.scalar(select(exists().where(TaskFile.task_id == task.id, TaskFile.original_deleted_at.is_not(None))))
    if expired:
        accepted = None
    values = json.loads(crypto.decrypt_text(accepted.restore_enc)) if accepted and accepted.restore_enc else {}
    mapping = _restorable(values)
    calc_context = None
    if accepted and accepted.restore_enc:
        values["@chat_locations_v1"] = locations
        if "【算式】" in result.content:
            # 只保留与接受请求映射一致的来源，币种集合转为确定的 JSON 列表。
            labels = {k: v for k, v in context.get("labels", {}).items() if k in mapping and mapping[k] == pre_map.get(k)}
            currencies = {k: sorted(v) for k, v in context.get("currencies_by_code", {}).items() if k in labels}
            calc_context = {"labels": labels, "currencies_by_code": currencies, "source_codes": sorted(labels)}
            values["@chat_calc_v1"] = calc_context
        accepted.restore_enc = crypto.encrypt_text(json.dumps(values, ensure_ascii=False, sort_keys=True))
    asked = ChatMessage(task_id=task.id, role="user", content_redacted=question, restore_call_id=result.llm_call_id)
    db.add(asked)
    db.flush()
    answer = ChatMessage(task_id=task.id, role="assistant", content_redacted=result.content,
                         tokens_in=result.tokens_in, tokens_out=result.tokens_out, restore_call_id=result.llm_call_id)
    db.add(answer)
    task.last_activity_at = utcnow()
    db.commit()
    logger.info("task %s 追问已回复 llm_call=%s", task.id, result.llm_call_id)
    dates = _date_pairs(values) if accepted and accepted.restore_enc else {}
    return {"user": message_out(asked, mapping, dates=dates),
            "assistant": message_out(answer, mapping, locations=values.get("@chat_locations_v1", {}), dates=dates,
                                     calc_context=calc_context)}
