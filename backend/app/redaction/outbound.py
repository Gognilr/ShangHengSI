"""外发文本构建（SPEC 9.7、17.5）。

调用方只提供已脱敏正文，每个节点一行，以位置编号开头，有 clause_no 时编号放在文字前；
正文前加【主体说明】。文件中的 <document>、</document> 字样换成全角，防止提前闭合提示词中的 document 标签。
报价明细表（9.7 后半）整表（表头行至最后一个数据行）换成一行汇总，放在表头行第一个单元格的位置（M4）。
"""
import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.parsing.docx import is_safe_clause_no
from app.parsing.model import with_clause_no
from app.redaction.placeholders import NEUTRAL, OTHER, OUR_CODE
from app.redaction.quotes import QuoteTable, summary_text
from app.redaction.tables import DocxCellContext, is_docx_table, table_cell

_DOCUMENT_TAG = re.compile(r"<\s*/?\s*document\b[^<>]*>", re.IGNORECASE)
_LINE_BREAKS = re.compile(r"\s*[\r\n]+\s*")


@dataclass
class PartyInfo:
    code: str
    role_label: str
    country: str | None
    org_type: str | None
    is_our_party: bool
    stance: str | None = None  # V2-B-04：只用于甲乙方我方说明；旧调用保持兼容。


@dataclass(frozen=True)
class SourceSpan:
    start: int
    end: int
    section: str
    loc: str | None = None
    text_start: int | None = None  # 该区间首字符在节点脱敏稿中的偏移
    anchor: str | None = None  # 汇总关联到原表，坐标仅表示表头锚点


class ReviewMessages(list):
    """来源只在本机随实际消息传递，JSON 序列化仍是原来的消息数组。"""

    def __init__(self, messages, spans):
        super().__init__(messages)
        self.spans = spans

    def __add__(self, messages):
        # 格式重试追加消息，原有来源区间保持有效。
        return ReviewMessages(super().__add__(messages), self.spans)


_STANCE_ROLE = {"sales": "卖方", "purchase": "买方"}


def docx_story_loc(loc: str) -> bool:
    """按 DOCX 非正文区域（页眉、页脚、文本框、批注）位置号识别，禁止外发或重新外发这些位置。"""
    return re.fullmatch(r"F\d+-(?:H|FT|TB|CM)\d+", loc) is not None


def escape_document_tags(text: str) -> str:
    """把 <document>、</document>（含大小写、空格变体）中的尖括号换成全角。"""
    return _DOCUMENT_TAG.sub(lambda m: m.group().replace("<", "＜").replace(">", "＞"), text)


def _letter_order(code: str) -> tuple[int, str]:
    suffix = code.strip('[]').rsplit("_", 1)[-1]
    return len(suffix), suffix


def party_description(parties: list[PartyInfo]) -> str:
    """【主体说明】[我方]=卖方；[客户_A]：阿联酋，贸易商；[收货人_B]：土耳其，货代"""
    parts = []
    for p in sorted(parties, key=lambda p: (not p.is_our_party, _letter_order(p.code))):
        if p.is_our_party and NEUTRAL.fullmatch(p.code):
            # 会话的我方只是主体说明里的角色，不另设代号（V32-A-02）：[[ORG_1]]：我方，卖方
            fields = ["我方"] + ([p.role_label] if p.role_label != OTHER else [])
            if p.role_label in (OTHER, "甲方", "乙方") and p.stance in _STANCE_ROLE:
                fields.append(_STANCE_ROLE[p.stance])
            parts.append(f"{p.code}：{'，'.join(fields)}")
            continue
        if p.is_our_party:
            desc = OUR_CODE if p.role_label == OTHER else f"{OUR_CODE}={p.role_label}"
            if p.role_label in ("甲方", "乙方") and p.stance in ("purchase", "sales"):
                desc += "（采购方）" if p.stance == "purchase" else "（销售方）"
            parts.append(desc)
            continue
        fields = []
        code_role = p.code.strip('[]').rsplit("_", 1)[0]
        # 客户 / 供应商代号已表达买方 / 卖方角色，不重复写（V2Q-24）
        role = {'客户': '买方', '供应商': '卖方'}.get(code_role, code_role)
        if p.role_label != OTHER and p.role_label != role:
            fields.append(p.role_label)
        if p.country and p.country != '国家未知':
            fields.append(p.country)
        if p.org_type and p.org_type != '类型未知':
            fields.append(p.org_type)
        parts.append(f"{p.code}：{'，'.join(fields)}" if fields else p.code)
    return "【主体说明】" + ("；".join(parts) if parts else "无")


def safe_clause_no(clause_no: str | None) -> str | None:
    """只允许纯结构编号拼回外发文本；存量未保护的自由文字编号采用安全回退（P1-02）。"""
    if not clause_no:
        return None
    return clause_no if is_safe_clause_no(clause_no) else None


def node_line(loc: str, clause_no: str | None, redacted_text: str) -> str:
    text = _LINE_BREAKS.sub(" ", redacted_text.strip())
    return f"[{loc}] {escape_document_tags(with_clause_no(text, safe_clause_no(clause_no)))}"


def build(parties: list[PartyInfo], nodes: list[tuple[str, str | None, str]],
          quote_tables: Sequence[QuoteTable] = (), *, table_notes: dict[str, str] | None = None,
          date_shifted: bool = False, line_sources: dict[str, tuple[SourceSpan, ...]] | None = None,
          docx: dict[str, DocxCellContext] | None = None) -> str:
    """nodes：[(loc, clause_no, redacted_text)]，已按文档顺序排列。

    quote_tables 中各表 row_locs 的节点不再单独成行，first_loc 处换成汇总行“[{表格位置}] 【报价明细表：…】”。
    """
    summary_at = {t.first_loc: t for t in quote_tables if not any(
        outer is not t and not outer.detailed and t.first_loc in outer.row_locs for outer in quote_tables
    )}
    skipped = {loc for t in quote_tables if not t.detailed for loc in t.row_locs}
    visible = {loc: text for loc, _, text in nodes if loc not in skipped}
    lines = [party_description(parties)]
    if date_shifted:
        lines.append('文中日期已整体平移，间隔、先后与星期不变；判断期限请用日期间的关系，不要以绝对日期判断法律、政策的生效时间。')
    for loc, clause_no, text in nodes:
        if docx_story_loc(loc):
            continue
        if loc in summary_at:
            t = summary_at[loc]
            line = f"[{t.loc}] {escape_document_tags(summary_text(t, (table_notes or {}).get(t.loc)))}"
            lines.append(line)
            if line_sources is not None:
                line_sources[line] = (SourceSpan(0, len(line), "quote_summary", t.loc, anchor=t.first_loc),)
        if loc not in skipped:
            line = node_line(loc, clause_no, text)
            spans = [SourceSpan(0, len(line), "document", loc)]
            _record_text(spans, len(line), loc, text)
            if docx is not None and (pos := table_cell(loc)) and (loc in docx or is_docx_table(pos[0])):
                line += _docx_suffix(len(line), spans, visible, docx.get(loc), pos[2], pos[1])
            lines.append(line)
            if line_sources is not None:
                line_sources[line] = tuple(spans)
    return "\n".join(lines)


def _record_text(spans, end: int, loc: str, text: str) -> None:
    stripped = text.strip()
    if stripped and not _LINE_BREAKS.search(stripped):
        spans.append(SourceSpan(end - len(stripped), end, 'document', loc, len(text) - len(text.lstrip())))


def _docx_suffix(offset, spans, visible, context, row, col) -> str:
    # 行首的定位和正文保持原格式，表头、分组及单位各自映回来源格。
    suffix = f' 【第 {row} 行第 {col} 列'
    if context and context.header:
        return suffix + '；表头】'
    context = context or DocxCellContext()
    for label, refs in (('表头', context.headers), ('分组', context.groups), ('单位', (context.unit,))):
        parts = [(loc, visible[loc]) for loc in dict.fromkeys(refs) if loc in visible and visible[loc].strip()]
        if not parts:
            if label == '表头':
                suffix += '；表头归属待人工核对'
            continue
        suffix += f'；{label}：'
        for i, (loc, text) in enumerate(parts):
            if i:
                suffix += '／'
            start = offset + len(suffix)
            suffix += escape_document_tags(_LINE_BREAKS.sub(' ', text.strip()))
            end = offset + len(suffix)
            spans.append(SourceSpan(start, end, 'document', loc))
            _record_text(spans, end, loc, text)
    return suffix + '】'
