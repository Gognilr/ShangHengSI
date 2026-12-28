"""证书有效性：正向证明才升级，未证明不等于不响应。只读任务日期。"""
import re
from collections import defaultdict
from dataclasses import dataclass

from app.checks.dates import find_dates
from app.parsing.model import LOW_OCR_CONF

# 只匹配可区分的类别，不能用检索用的“认证”“资质”大类证明两个证书等价。
TYPES = {
    "安全生产许可证": r"安全生产许可证",
    "营业执照": r"营业执照",
    "ISO9001": r"ISO\s*9001(?!\d)|质量管理体系认证(?:证书)?",
    "ISO14001": r"ISO\s*14001(?!\d)|环境管理体系认证(?:证书)?",
    "ISO45001": r"ISO\s*45001(?!\d)|职业健康安全管理体系认证(?:证书)?",
    "CCC": r"(?<![A-Za-z])CCC(?![A-Za-z])(?:认证)?(?:证书)?|中国国家强制性产品认证证书|强制性产品认证证书",
}
EXPIRY = re.compile(r"有效(?:期|日期)限?[^。；;\n]{0,25}?(?:至|截止(?:日期)?|到期日?)\s*[:：]?\s*")
NOT_CERT = re.compile(r"投标|报价|响应|合同")
HONOR = re.compile(r"荣誉证书|名牌产品|(?:^|\s)[一-鿿]{2,8}名牌(?:$|[\s。])")
OPEN = r"开标(?:日期|时间|日)"
DEADLINE = r"(?:投标截止(?:日期|时间|日)?|截标(?:日期|时间|日)?)"
EQUIV = re.compile(rf"(?:{OPEN}(?:与|同){DEADLINE}(?:一致|相同|同一时间)|{OPEN}(?:即为?|为|等于){DEADLINE}|"
                   rf"{DEADLINE}(?:与|同){OPEN}(?:一致|相同)|{DEADLINE}(?:即为?|等于){OPEN})")
PREFIX = r"(?:^|[\s：:，,；;。（(])(?:本项目(?:的)?|本次(?:招标(?:项目)?)?(?:的)?|现将(?:本项目(?:的)?)?)?"
CHANGE = r"(?:变更为|调整为|更正为|修改为|延期至|推迟至|提前至|改为)"
DIRECT = re.compile(rf"{PREFIX}(?P<label>{OPEN}|{DEADLINE})\s*(?:[（(]即[^（）()，,。]{{2,9}}[）)])?\s*[:：]?\s*"
                    rf"(?:(?:现已?|已|现)?{CHANGE}|原定于|原为|由|自|为|定于)?\s*[:：]?\s*$")
BAD = re.compile(r"或者|或可|或提供|任选|之一|除外|豁免|可替代|例如|假设|示例|样例|参考|暂定|拟定|预计|另行|以.*为准")
VETO = re.compile(r"(?:否则|不符合(?:上述|本项|该项|上述有效性)?要求(?:的|者)?|不满足(?:上述|本项|该项)?要求(?:的|者)?|过期(?:的|者)?)"
                  r"[,，:：]?(?:将|应|须|即|则|予以|视为|按|作|其)*(?:否决(?:其)?投标|投标(?:将被|被)?否决|投标无效|无效投标|废标)(?:处理)?[。；;.]?$")
BASIS = re.compile(r"开标(?:当日|当天|之日|日期|日|时点|时间|时)")
CUTOFF = re.compile(r"投标截止(?:当日|之日|日期|日|时间|时)|截标(?:当日|之日|日期|日|时间|时)")
NON_ORIGINAL = re.compile(r"清单|目录|汇总|一览|摘录|承诺|招标要求|要求提供|须提供|应提供|样例|模板|示例|历年业绩|合作方|分包商")
REQUIRE = re.compile(r"(?:必须|须|应当|应|需|必须要)")
def located(n):
    return bool(n.file_id and n.loc and not (n.ocr_conf is not None and n.ocr_conf < LOW_OCR_CONF))


def is_certificate_requirement(text):
    return bool(kinds(text) or re.search(r"证书|执照|许可证|资质证|认证|资格证", text or ""))


def kinds(text):
    return {key for key, pat in TYPES.items() if re.search(pat, text, re.I)}


@dataclass(frozen=True)
class Span:
    node: object
    start: int
    end: int

    def place(self, locate):
        return locate(self.node, self.start, self.end)


@dataclass(frozen=True)
class Clause:
    rid: object
    kind: str
    basis: object  # "opening"、"deadline" 或日历日期
    span: Span


def clause(rid, text, span):
    """要求、证书类别、日期基准和否决后果须属于同一个原句，不跨句拼接。"""
    value = re.sub(r"\s+", "", text)
    consequence = VETO.search(value)
    if not consequence or BAD.search(value) or not located(span.node):
        return None
    head = value[:consequence.start()].rstrip("，,；;。")
    # 只支持一个直接的义务。并列义务、其他失败条件、否定语义不授权升级。
    if (not REQUIRE.search(head) or not re.search(r"有效(?:期内)?", head)
            or re.search(r"[。；;，,]|无须|无需|不必|并非|不要求|不应|不得|可(?:以|选|用|不)|或|以及|且|另|其他|其它|[与和]提交|同时|未盖章|未签", head)):
        return None
    found = kinds(head)
    dates = find_dates(head)
    anchors = ([("opening", BASIS.pattern)] if BASIS.search(head) else []) + (
        [("deadline", CUTOFF.pattern)] if CUTOFF.search(head) else []) + [
        (d, re.escape(head[a:b])) for a, b, d in dates]
    if len(found) != 1 or len(anchors) != 1:
        return None
    basis, pattern = anchors[0]
    token = "(?:" + pattern + ")"
    # 只允许明确的单一证书义务；不把其他主体、其他义务、否定或引用解释成否决依据。
    match = re.fullmatch(r"(?:[（(]?[0-9一二三四五六七八九十]+[）).、．])?(?:投标人|供应商|投标单位)?(?:所提供的?|提供的?)?"
                         r"(?:必须|须|应当|应|需)?(?:具备|具有|持有|提供|提交|持|出具)?"
                         rf"(?:(?:在|于|截至)?{token}(?:仍|持续|保持|时|当日|当天|处于|在)*有效(?:期内)?的)?"
                         r"(?P<type>[A-Za-z0-9一-鿿]+?)"
                         rf"(?:(?:必须|须|应当|应|需)?(?:在|于|截至)?{token}(?:仍|持续|保持|时|当日|当天|应|须|必须|应当|为|处于|在)*有效(?:期内)?"
                         rf"|有效期(?:须|应|必须|应当)?(?:覆盖|包含|涵盖|不早于|至少至){token})?", head, re.I)
    if not match:
        return None
    key = next(iter(found))
    # 类别槽不能吞下其他约束、额外主体或无关动作；允许 ISO 编码附同义中文全称。
    if not re.fullmatch(rf"(?:(?:{TYPES[key]})(?:认证)?(?:证书)?)+", match["type"], re.I):
        return None
    return Clause(rid, found.pop(), basis, span)


def tender_clauses(nodes, requirements):
    from app.bid.requirements import MARK
    index = {(str(n.file_id), n.loc): n for n in nodes}
    out = []
    for rid, text, refs in requirements:
        for ref in refs or ():
            n = index.get((str(ref.get("file_id")), ref.get("loc")))
            a, b = ref.get("start"), ref.get("end")
            if not n or not isinstance(a, int) or not isinstance(b, int) or not 0 <= a < b <= len(n.text):
                continue
            original = MARK.sub("", n.text[a:b]).strip()
            if original == text.strip() and (rule := clause(rid, original, Span(n, a, b))):
                out.append(rule)
                break
    return out


class Schedule(list):
    """明确开标日期；另保留独立的截标证据，二者不互相推定。"""
    def __init__(self):
        super().__init__()
        self.deadlines = []
        self.ambiguous = set()


def opening_dates(nodes):
    """读取明确标签及同一行相邻表格单元格；“或 / 至 / 另行通知”不提供确定日期。"""
    links = defaultdict(list)
    for n in nodes:
        compact = re.sub(r"\s+", "", n.text)
        if EQUIV.fullmatch(compact.strip("。；;")):
            links[n.file_id].append(Span(n, 0, len(n.text)))
    out = Schedule()
    for i, n in enumerate(nodes):
        if re.search(rf"(?:^|[。；;\n])\s*{OPEN}\s*[:：]?\s*(?:待定|未定|另行|以.+为准|暂定)", n.text):
            out.ambiguous.add("opening")
        prefix_node = None
        paired = re.fullmatch(r"(.+-R\d+)-C(\d+)", n.loc or "")
        if paired and i and nodes[i - 1].file_id == n.file_id and nodes[i - 1].loc == f"{paired[1]}-C{int(paired[2])-1}":
            prefix_node = nodes[i - 1]
        for a, b, value in find_dates(n.text):
            before = n.text[:a]
            paired_label = prefix_node and not before.strip()
            prefix = prefix_node.text if paired_label else before
            match = DIRECT.search(prefix)
            if not match:
                # “开标时间由 A 调整为 B”不是保持原日期的证据：两个出处都纳入人工判读。
                previous = find_dates(prefix)
                if previous:
                    old_a, old_b, _ = previous[-1]
                    if re.fullmatch(rf"\s*[,，]?\s*{CHANGE}\s*[:：]?\s*", prefix[old_b:]):
                        match = DIRECT.search(prefix[:old_a])
            if not match:
                continue
            label = match["label"]
            is_open = label.startswith("开标")
            linked = not is_open and (re.search(rf"{DEADLINE}\s*[（(]即(?:为)?{OPEN}[）)]", prefix) or links[n.file_id])
            segment = re.split(r"[。；;\n]", prefix)[-1] + n.text[a:b] + re.split(r"[。；;\n]", n.text[b:])[0]
            if BAD.search(segment) or re.match(r"\s*(?:或|至|到|[~～、])", n.text[b:]):
                out.ambiguous.add("opening" if is_open or linked else "deadline")
                continue
            sources = ([Span(prefix_node, match.start("label"), len(prefix_node.text)), Span(n,a,b)] if paired_label
                       else [Span(n,match.start("label"),b)])
            if not is_open:
                out.deadlines.append((value, sources))
            if is_open or linked:
                out.append((value, sources + ([links[n.file_id][0]] if linked and isinstance(linked,list) else [])))
    return out


def date_conflict(task_date, dates, locate):
    if not task_date or not any(value != task_date for value, _ in dates):
        return None
    dates = [(value, ss) for value, ss in dates if all(s.node.file_id and s.node.loc for s in ss)]
    if not any(value != task_date for value, _ in dates):
        return None
    rows = [{"label": "任务填写的开标日", "value": task_date.isoformat()}]
    for value, sources in dates:
        uncertain = not all(located(s.node) for s in sources)
        rows.append({"label": "招标原文的开标日（低置信识读，待核对）" if uncertain else "招标原文的开标日", "value": value.isoformat(), "places": {"tender": [s.place(locate) for s in sources]}})
    original = "、".join(sorted({v.isoformat() for v, _ in dates}))
    source = "招标原文（含低置信识读）" if any("低置信" in r["label"] for r in rows) else "招标原文"
    return f"开标日待人工核对：任务填写 {task_date}；{source} {original}（不自动修改）", rows


@dataclass(frozen=True)
class Certificate:
    kind: str | None
    expiry: object
    span: Span
    header: object
    exact: bool


def inventory(nodes):
    honor = {(n.file_id, n.page) for n in nodes if n.page is not None and HONOR.search(n.text)}
    summaries = {(n.file_id, n.page) for n in nodes if n.page and NON_ORIGINAL.search(n.text)}
    entries, claimed = [], set()
    for i, n in enumerate(nodes):
        for m in EXPIRY.finditer(n.text):
            if NOT_CERT.search(n.text[max(0, m.start()-6):m.start()+4]):
                continue
            header = n
            found = kinds(n.text[:m.start()])
            if not found and i and not n.text[:m.start()].strip():
                prev = nodes[i-1]
                if prev.file_id == n.file_id and prev.page == n.page and len(prev.text) <= 100 and not EXPIRY.search(prev.text):
                    header, found = prev, kinds(prev.text)
            if not found and (HONOR.search(n.text) or (n.file_id, n.page) in honor):
                continue
            dates = [(a,b,v) for a,b,v in find_dates(n.text) if a >= m.end()]
            if not dates or dates[0][0] > m.end()+15:
                if found:
                    entries.append(Certificate(next(iter(found)) if len(found) == 1 else None, None,
                                               Span(n, m.start(), len(n.text)), header, False))
                continue
            a, b, v = dates[0]
            preceding_summary = i > 0 and nodes[i-1].file_id == n.file_id and nodes[i-1].page == n.page and NON_ORIGINAL.search(nodes[i-1].text)
            exact = (not preceding_summary and len(dates) == 1 and not n.text[m.end():a].strip() and located(n) and located(header)
                     and not NON_ORIGINAL.search(n.text) and not NON_ORIGINAL.search(header.text)
                     and (n.file_id, n.page) not in summaries
                     and not re.search(r"拟|示例|模板|待核|不详|可能|或|延期|注销|作废|暂停", n.text))
            key = next(iter(found)) if len(found) == 1 else None
            entries.append(Certificate(key, v, Span(n, m.start(), b), header, exact))
            if key:
                claimed.update(((id(header), key), (id(n), key)))
    unknown = {key for n in nodes for key in kinds(n.text) if (id(n), key) not in claimed}
    return entries, unknown


def expired_issues(bidder, nodes, opening, dates, rules, locate, partial=False):
    entries, unknown = inventory(nodes)
    for c in entries:
        matched = [r for r in rules if r.kind == c.kind]
        bases = {r.basis for r in matched}
        rule = matched[0] if len(bases) == 1 else None
        basis = rule.basis if rule else "opening"
        sources = dates if basis == "opening" else getattr(dates, "deadlines", []) if basis == "deadline" else []
        days = {d for d, _ in sources}
        day = opening if basis == "opening" else (next(iter(days)) if len(days) == 1 else None) if basis == "deadline" else basis
        possible_days = days | ({day} if day else set())
        ambiguous = basis in getattr(dates, "ambiguous", set())
        if c.expiry and possible_days and c.expiry >= max(possible_days) and not ambiguous:
            continue
        peers = [p for p in entries if p.kind == c.kind and c.kind]
        if possible_days and not ambiguous and any(p.exact and p.expiry >= max(possible_days) for p in peers):
            continue
        certain_day = day and (basis not in ("opening", "deadline") or (
            not ambiguous and days == {day} and all(located(s.node) for _, ss in sources for s in ss)))
        proven = bool(rule and certain_day and c.exact and not partial and c.kind not in unknown
                      and all(p.exact and p.expiry < day for p in peers)
                      and all(p.kind is not None for p in entries))
        own = [c.span.place(locate)]
        if c.header is not c.span.node:
            own.append(locate(c.header, 0, len(c.header.text)))
        rows = [{"label": "证书类别与有效期", "value": f"{c.kind or '类别待核对'} · {c.expiry or '无法确定'}", "places": {bidder: own}}]
        if rule:
            rows.append({"label": "招标原文 · 有效性与否决条款", "value": rule.span.node.text[rule.span.start:rule.span.end],
                         "places": {"tender": [rule.span.place(locate)]}})
            basis_label = {"opening": "开标日", "deadline": "截标日"}.get(rule.basis, "条款指定日期")
            rows.append({"label": "核查日期基准", "value": f"{basis_label} {day or '待核实'}",
                         "places": {"tender": [s.place(locate) for _, ss in sources for s in ss]} if sources else {}})
        title = (f"证书有效期至 {c.expiry}" if c.expiry else "证书有效期待核实") + f"（{c.kind or '类别待核对'}）"
        if proven:
            title += f"，未满足招标条款的 {day} 有效性要求"
            rows.append({"label": "同类证书核查", "value": f"已核查 {len(peers)} 项，均早于基准日"})
        else:
            title += "，请人工核对适用条款、日期及其他同类证书"
        yield {"type":"cert_expired", "level":"veto" if proven else "hint", "title":title, "rows":rows,
               "article":None, "kind":None, "requirement_id":rule.rid if rule else None}


def verified_item(item):
    """读投影与 Word 使用同一门槛；历史记录及定位不做写回。"""
    if item.get("level") != "veto" or not item.get("requirement_id") or len(item.get("bidder_ids", [])) != 1:
        return False
    rows = {r.get("label"): r for r in item.get("rows", [])}
    def backed(label, owner):
        return any(p.get("file_id") and p.get("loc") and not p.get("low_ocr")
                   for p in rows.get(label, {}).get("places", {}).get(owner, []))
    basis = rows.get("核查日期基准", {}).get("value", "")
    rule_text = rows.get("招标原文 · 有效性与否决条款", {}).get("value", "")
    expiry = rows.get("证书类别与有效期", {}).get("value", "")
    expiry_days, basis_days = find_dates(expiry), find_dates(basis)
    if not (len(expiry_days) == len(basis_days) == 1 and expiry_days[0][2] < basis_days[0][2]):
        return False
    anchored_day = (backed("核查日期基准", "tender") if basis.startswith(("开标日 ", "截标日 ")) else
                    basis.startswith("条款指定日期 ") and [d for _, _, d in find_dates(rule_text)] == [basis_days[0][2]])
    return bool(anchored_day and backed("证书类别与有效期", str(item["bidder_ids"][0]))
                and backed("招标原文 · 有效性与否决条款", "tender") and rows.get("同类证书核查", {}).get("value")
                and not any(p.get("low_ocr") for r in rows.values() for ps in r.get("places", {}).values() for p in ps))
