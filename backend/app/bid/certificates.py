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
DIRECT = re.compile(rf"(?:^|[\s：:，,；;。（(])(?P<label>{OPEN}|{DEADLINE})\s*(?:[（(]即[^（）()，,。]{{2,9}}[）)])?\s*(?:为|定于)?\s*[:：]?\s*$")
BAD = re.compile(r"或者|或可|或提供|任选|之一|除外|豁免|可替代|例如|假设|示例|样例|参考|暂定|拟定|预计|另行|以.*为准")
VETO = re.compile(r"(?:否则|不符合(?:上述|本项|该项|上述有效性)?要求(?:的|者)?|不满足(?:上述|本项|该项)?要求(?:的|者)?|过期(?:的|者)?)"
                  r"[,，:：]?(?:将|应|须|即|则|予以|视为|按|作|其)*(?:否决(?:其)?投标|投标(?:将被|被)?否决|投标无效|无效投标|废标)(?:处理)?[。；;.]?$")
BASIS = re.compile(r"开标(?:当日|当天|之日|日|时点|时)(?!间以外)")
REQUIRE = re.compile(r"(?:必须|须|应当|应|需|必须要)")
def located(n):
    return bool(n.file_id and n.loc and not (n.ocr_conf is not None and n.ocr_conf < LOW_OCR_CONF))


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
    basis: object  # "opening" 或日历日期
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
    basis = "opening" if BASIS.search(head) and not dates else dates[0][2] if len(dates) == 1 and not BASIS.search(head) else None
    if len(found) != 1 or basis is None:
        return None
    # 日期必须修饰证书有效性，而不是其他义务（例如某日前提交一份有效证书）。
    token = r"(?:开标(?:当日|当天|之日|日|时点|时))" if basis == "opening" else re.escape(head[dates[0][0]:dates[0][1]])
    if not re.search(rf"(?:在|于|截至|到)?{token}(?:仍|保持|持续|时|当日|当天|应|须|必须|应当|为|处于|在)*有效|"
                     rf"有效期(?:须|应|必须|应当)?(?:覆盖|包含|涵盖|不早于|至少至){token}", head):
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


def opening_dates(nodes):
    """返回原文明示开标日期的证据；独立截标日期不构成证据。"""
    links = defaultdict(list)
    for n in nodes:
        compact = re.sub(r"\s+", "", n.text)
        if EQUIV.search(compact) and not BAD.search(compact) and not re.search(r"不同|并非|不是|不相同|是否", compact):
            links[n.file_id].append(Span(n, 0, len(n.text)))
    out = []
    for n in nodes:
        for a, b, date in find_dates(n.text):
            prefix = n.text[:a]
            match = DIRECT.search(prefix)
            if not match or BAD.search(re.split(r"[。；;\n]", prefix)[-1]):
                continue
            label = match["label"]
            places = [Span(n, match.start("label"), b)]
            if not label.startswith("开标"):
                inline = re.search(rf"{DEADLINE}\s*[（(]即(?:为)?{OPEN}[）)]", prefix)
                if not inline and not links[n.file_id]:
                    continue
                if not inline:
                    places.append(links[n.file_id][0])
            out.append((date, places))
    return out


def date_conflict(task_date, dates, locate):
    if not task_date or not any(value != task_date for value, _ in dates):
        return None
    rows = [{"label": "任务填写的开标日", "value": task_date.isoformat()}]
    for value, sources in dates:
        rows.append({"label": "招标原文的开标日", "value": value.isoformat(), "places": {"tender": [s.place(locate) for s in sources]}})
    original = "、".join(sorted({v.isoformat() for v, _ in dates}))
    return f"开标日待人工核对：任务填写 {task_date}；招标原文 {original}（不自动修改）", rows


@dataclass(frozen=True)
class Certificate:
    kind: str | None
    expiry: object
    span: Span
    header: object
    exact: bool


def inventory(nodes):
    honor = {(n.file_id, n.page) for n in nodes if n.page is not None and HONOR.search(n.text)}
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
            exact = (len(dates) == 1 and not n.text[m.end():a].strip() and located(n) and located(header)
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
        day = rule.basis if rule and rule.basis != "opening" else opening
        original_days = [d for d,_ in dates] if not rule or rule.basis == "opening" else []
        # 有冲突时不要使用其中一个日期排除人工核查。
        if c.expiry and (not day or c.expiry >= max([day, *original_days])):
            continue
        peers = [p for p in entries if p.kind == c.kind and c.kind]
        if any(p.exact and p.expiry >= max([day, *original_days]) for p in peers):
            continue
        certain_day = bool(dates) and all(v == day and all(located(s.node) for s in ss) for v,ss in dates) if rule and rule.basis == "opening" else True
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
            rows.append({"label": "核查日期基准", "value": f"{'开标日' if rule.basis == 'opening' else '条款指定日期'} {day}",
                         "places": {"tender": [s.place(locate) for _,ss in dates for s in ss]} if rule.basis == "opening" else {}})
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
    return bool(backed("证书类别与有效期", str(item["bidder_ids"][0])) and backed("招标原文 · 有效性与否决条款", "tender")
                and rows.get("核查日期基准", {}).get("value") and rows.get("同类证书核查", {}).get("value")
                and not any(p.get("low_ocr") for r in rows.values() for ps in r.get("places", {}).values() for p in ps))
