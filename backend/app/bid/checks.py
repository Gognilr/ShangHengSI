"""标书本地检查（bid.md 3.1，A 段）：一为混装、联系信息相同、文件属性、相同图片（B-03）；
二为报价、确定性符合项与相似段落（B-04，见 pricing、compliance、similar）。含基线剔除与强 / 中 / 弱分级。

全部在本机计算，不调用模型。基线：招标文件中出现过的 rsid、图片、文件标识、作者与联系方式先剔除——
各家都从招标文件复制格式页，这些会一起带过去，是最主要的误报来源。
结果写入 bid_items / bid_cells（source local，证据加密）；三步各自提交，日志只写数量。
"""
import json
import logging
import math
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import combinations, groupby

from sqlalchemy import delete, select

from app.bid.compliance import LOW_OCR_CONF, TERM_LABELS
from app.bid.similar import SCANNER_APP
from app.db.base import utcnow
from app.db.models import BidBidder, BidCell, BidImage, BidItem, BidProject, BidRequirement, DocNode, TaskFile
from app.redaction import detect
from app.redaction.normalize import normalize_value
from app.redaction.tables import table_cell
from app.security import crypto

logger = logging.getLogger(__name__)
# 三步依次提交，前端轮询时先看到先完成的（bid.md 3.1“先出结果的先做”）
STEPS = {"clues": ("mixed", "contact", "props", "image"),
         "pricing": ("pricing", "multi_total", "sum_total", "ceiling", "low_price", "uppercase", "row_calc", "sum_rows", "tax_calc", "validity",
                     "deposit", "cert_expired", "opening_date_conflict", "ai_instruction", "manual_total_diff", *TERM_LABELS, "performance"),
         "similar": ("similar",)}
RANK = {"strong": 3, "medium": 2, "weak": 1, "normal": 0}

NORMAL = {
    "mixed": "厂家授权书、分包或合作业绩中正当提及另一家；请看原文语境。",
    "contact": "同一代理机构或同一厂家的联系方式；厂家售后电话写在产品资料中。",
    "props": "同一代理机构代为排版；使用同一份公开模板；电脑默认用户名相同。",
    "image": "同一厂家的资料图片；公开的范本或标识图片。",
    "similar": "同一代理机构的模板；同一厂家的产品说明；行业通用写法或标准条文。",
    "pricing": "按同一份市场指导价或同一厂家报价单下浮；分项价格本身由招标文件给定。",
}
# 电脑默认的作者名、公司名人人相同，不作为“作者相同”的线索
_GENERIC = {"", "administrator", "admin", "user", "users", "owner", "微软用户", "用户", "microsoft", "microsoft office user",
            "microsoft corporation", "微软中国", "微软", "china", "pc", "unknown", "python-docx", "lenovo", "dell", "hp"}

# 联系信息：类别 → (显示名, 等级, 第四十条项)
_CONTACT = {"PHONE": ("电话", "strong", "（二）"), "EMAIL": ("邮箱", "strong", "（二）"),
            "ACCOUNT": ("银行账号", "strong", "（六）"), "IDNO": ("证件号", "strong", "（二）"),
            "PM": ("项目经理", "strong", "（三）"), "PERSON": ("联系人 / 授权代表", "medium", "（二）"),
            "ADDRESS": ("地址", "medium", "（一）")}
_PM = re.compile(r"(?:项目经理|项目负责人|技术负责人)(?:[（(][^）)\n]{1,6}[）)])?[ \t]*[:：][ \t]*([一-鿿·]{2,4}?)"
                 r"(?=$|[^一-鿿·]|电话|手机|联系|职务|身份|证书|性别|年龄)")
# 人名之后须是分隔或另一个标签：“签字代表宣布同意如下”中的“宣布”不是人名（V34-B-08c）
_AFTER_NAME = re.compile(r"$|[^一-鿿]|电话|手机|联系|职务|职位|身份|证书|性别|年龄|邮箱|传真|地址|授权|法定|委托|签字|签名|日期")
_SUFFIX = re.compile(r"(?:集团)?(?:股份有限公司|有限责任公司|有限公司|股份公司|公司|厂)$")
_REGION = re.compile(r"^[一-鿿]{2,3}(?:省|市|自治区)")
_PROJECT_FIELD = re.compile(r"^\s*(?:本(?:次)?(?:招标|投标))?\s*(?:项目名称|工程名称|项目全称|project (?:name|title))\s*[:：]", re.I)
_OWNER_FIELD = re.compile(r"^\s*(?:招标人|招标单位|采购人|采购单位|建设单位|业主单位|业主|发包人|发包单位|owner|employer)\s*(?:名称|全称)?\s*[:：]", re.I)
_NAME_KEY = re.compile(r"[\W_]+")
_CCC_TITLE = re.compile(r"强制性产品认证证书|CCC\s*认证证书", re.I)
_CERT_ISSUER = re.compile(r"认证机构\s*[:：]|认证中心|(?:检验|检测|测试){1,3}(?:所|中心)(?:有限公司)?")
_BIDDER_CONTACT = re.compile(r"(?:投标人|供应商|委托人|生产者|生产企业|制造商)(?:的)?(?:联系|电话|邮箱|地址)|认证委托人")


# ---------------------------------------------------------------- 材料

def _load(db, task_id, *, lock_files=False):
    """返回 (投标人列表, 节点 {bidder_id|None: [(file_id, loc, page, text, kind, ocr_conf)]}, 文件 {file_id: TaskFile})。"""
    bidders = list(db.scalars(select(BidBidder).where(BidBidder.task_id == task_id).order_by(BidBidder.seq)))
    query = select(TaskFile).where(TaskFile.task_id == task_id).order_by(TaskFile.seq)
    if lock_files:
        # OCR 在同一事务更新文件进度并写节点。先锁文件，让两次读取得同一批材料。
        query = query.with_for_update(read=True).execution_options(populate_existing=True)
    files = {f.id: f for f in db.scalars(query)}
    nodes = defaultdict(list)
    seqs = {i: f.seq for i, f in files.items()}
    rows = db.execute(select(DocNode.file_id, DocNode.loc, DocNode.page, DocNode.text_enc, DocNode.kind, DocNode.ocr_conf, DocNode.bbox)
                      .where(DocNode.task_id == task_id, DocNode.part.in_(("body", "textbox"))).order_by(DocNode.file_id, DocNode.ord)).all()
    rows.sort(key=lambda r: seqs.get(r[0], 0))  # 按文件录入顺序，文件内按 ord（稳定排序）
    # 受邀单位名单所在节点不作招标文件基线：否则各家名称与名单上的电话、联系人进入基线，混装与联系信息相同静默失效（V34Q-56）
    skip_tables, skip_locs = _invitee_skip(db, task_id)
    for file_id, loc, page, enc, kind, conf, bbox in rows:
        f = files.get(file_id)
        if f is None or f.parser_version is None or enc is None:
            continue
        if f.bidder_id is None and (loc in skip_locs or ((cell := table_cell(loc)) and cell[0] in skip_tables)):
            continue
        nodes[f.bidder_id].append((file_id, loc, page, crypto.decrypt_text(enc), kind, conf, bbox))
    return bidders, nodes, files


def _invitee_skip(db, task_id):
    from app.bid.invitees import baseline_skip
    from app.bid.requirements import load_state
    project = db.get(BidProject, task_id)
    return baseline_skip(load_state(project)) if project is not None else (set(), set())


def _excerpt(text, start, end, pad=24):
    return ("…" if start > pad else "") + text[max(0, start - pad):end + pad].strip() + ("…" if end + pad < len(text) else "")


def _where(file_id, loc, page, text, start, end, *, conf=None, kind=None):
    place = {"file_id": str(file_id), "loc": loc, "page": page, "excerpt": _excerpt(text, start, end)}
    if kind is not None:
        place["text_origin"] = "ocr" if conf is not None or "ocr" in kind else "native"
        if conf is not None and conf < LOW_OCR_CONF:
            place["low_ocr"] = True
    return place


# ---------------------------------------------------------------- 联系信息

def _key(category, value):
    if category == "PHONE":
        digits = re.sub(r"\D", "", value)
        return re.sub(r"^(?:0086|86)(?=1\d{10}$)", "", digits) if len(digits) >= 7 else None
    if category == "EMAIL":
        return value.strip().lower()
    if category in ("ACCOUNT", "IDNO"):
        v = re.sub(r"[^0-9A-Za-z]", "", value).upper()
        return v if len(v) >= 8 else None
    if category in ("PERSON", "PM"):
        v = re.sub(r"\s", "", value)
        return v if len(v) >= 2 else None
    v = re.sub(r"[\s,，.。、:：;；()（）\-—#号]", "", normalize_value(value))
    return v if len(v) >= 8 else None  # 地址太短（只到市、区）不比


def contacts_in(text):
    """[(类别, 归一化值, 原文值, start, end)]：复用脱敏的规则识别器，另认“项目经理：某某”。"""
    out = []
    for h in detect.find_formatted(text):
        if h.category in ("PHONE", "EMAIL", "ACCOUNT", "IDNO"):
            out.append((h.category, h.start, h.end))
    for h in detect.find_persons(text):
        if _AFTER_NAME.match(text, h.end):
            out.append(("PERSON", h.start, h.end))
    for h in detect.find_addresses(text):
        out.append(("ADDRESS", h.start, h.end))
    for m in _PM.finditer(text):
        out.append(("PM", m.start(1), m.end(1)))
    result = []
    for category, start, end in out:
        key = _key(category, text[start:end])
        if key:
            result.append((category, key, text[start:end].strip(), start, end))
    return result


def _issuer_contact_starts(nodes):
    """CCC 页只排除发证机构落款附近的电话、邮箱，保留申请人和生产企业的联系方式。"""
    for (file_id, page), rows in groupby(nodes, key=lambda n: (n[0], n[2] if n[2] is not None else n[1])):
        certificate = False
        issuer_line = -5
        for i, (_, loc, _, text, *_) in enumerate(rows):
            certificate |= bool(_CCC_TITLE.search(text))
            if not certificate or _BIDDER_CONTACT.search(text):
                issuer_line = -5
                continue
            if issuer := _CERT_ISSUER.search(text):
                issuer_line = i
                yield (file_id, loc), issuer.end()
            elif i - issuer_line <= 3:
                yield (file_id, loc), 0


def check_contacts(bidders, nodes):
    baseline = {(c if c != "PM" else "PERSON", k) for _f, _l, _p, t, *_ in nodes.get(None, []) for c, k, *_ in contacts_in(t)}
    seen = defaultdict(lambda: defaultdict(list))  # (类别, 值) → bidder → [位置]
    shown = {}
    for b in bidders:
        own_nodes = nodes.get(b.id, [])
        issuer_starts = dict(_issuer_contact_starts(own_nodes))
        for file_id, loc, page, text, kind, *rest in own_nodes:
            for category, key, raw, start, end in contacts_in(text):
                if category in ("PHONE", "EMAIL") and start >= issuer_starts.get((file_id, loc), len(text)):
                    continue
                # 同一人名既按“项目经理”又按普通标签识别时合并为一项，取更强的类别
                base = "PERSON" if category == "PM" else category
                if (base, key) in baseline:
                    continue
                slot = (base, key)
                if slot not in shown or category == "PM":
                    shown[slot] = (category, raw)
                places = seen[slot][b.id]
                if len(places) < 3:
                    places.append(_where(file_id, loc, page, text, start, end, kind=kind, conf=rest[0] if rest else None))
    groups = defaultdict(list)
    for slot, per in seen.items():
        if len(per) >= 2:
            category, raw = shown[slot]
            groups[tuple(sorted(per, key=lambda i: [b.id for b in bidders].index(i)))].append((category, raw, per))
    items = []
    for ids, rows in groups.items():
        rows.sort(key=lambda r: -RANK[_CONTACT[r[0]][1]])
        level = _CONTACT[rows[0][0]][1]
        articles = sorted({_CONTACT[r[0]][2] for r in rows})
        items.append(_item("clue", ids, "contact", level, "".join(articles),
                           "、".join(dict.fromkeys(_CONTACT[r[0]][0] for r in rows)) + "相同",
                           [{"label": _CONTACT[c][0], "value": raw, "places": {str(k): v for k, v in per.items()}} for c, raw, per in rows]))
    return items


# ---------------------------------------------------------------- 混装

_PAREN = re.compile(r"[（(][^（）()]*[）)]")
_ORG_TAIL = re.compile(r"(?:(?:集团)?(?:股份有限公司|有限责任公司|有限公司|股份公司|公司|厂)|集团|中心|研究院|研究所|设计院|事务所"
                       r"|分公司|分厂)+$")
# 字号之后常见的行业词：industry_words.txt 与脱敏字号判断的补充词之外，再补标书里常见的几个
_BID_TRADE = ("机械制造", "制造", "设备", "仪器", "器械", "医疗", "智能", "自动化", "流体", "环境", "检测", "评价", "安全生产", "安全",
              "生产", "物资", "电力", "水务", "给排水", "暖通", "空调", "制冷", "动力", "电控", "控制")
# 通用行业组合没有辨认主体的能力，只用于排除去地名、去组织后缀后的候选简称。
_TRADE_ONLY = re.compile(r"(?:自动化|仪器|仪表|设备|机械|电子|电气|科技|技术|制造|工业|检测|检验|系统|工程)+")


def _strip_trade(s):
    from app.redaction.parties import _brand_industry
    words = sorted(set(_brand_industry()) | set(_BID_TRADE), key=len, reverse=True)
    while (word := next((w for w in words if s.endswith(w) and len(s) > len(w)), None)):
        s = s[:-len(word)]
    return s


def _strip_place(s):
    from app.redaction.parties import _place_prefix
    while (place := _place_prefix(s)) and len(s) - len(place) >= 2:
        s = s[len(place):]
    return s


def brand_of(name):
    """投标人字号（问题 8、10、11）：去括号中的地名、组织形式、开头的省市区（按行政区划表）与结尾的行业词，取前面 2～4 字。
    前端显示的简称与后端结论、导出都用这一个规则（前端从接口取 short）。"""
    full = re.sub(r"\s", "", name)
    core = _ORG_TAIL.sub("", _PAREN.sub("", full)) or full
    brand = _strip_trade(_strip_place(core))
    return (brand if len(brand) >= 2 else core)[:4] or full


def display_short_names(names):
    """{id: 全称} → {id: 简称}。字号重名时依次放宽到去掉地名后的 6 字、10 字，最后用全称。"""
    def make(name, size):
        if size == 4:
            return brand_of(name)
        core = _strip_place(_ORG_TAIL.sub("", _PAREN.sub("", re.sub(r"\s", "", name))))
        return core[:size] if size else name
    for size in (4, 6, 10, 0):
        out = {k: make(v, size) or v for k, v in names.items()}
        if len(set(out.values())) == len(out):
            return out
    return dict(names)


def short_names(name):
    """混装、外部名称比对用的名称写法（4 字以上），与 brand_of 去括号、去地名的口径一致。"""
    full = re.sub(r"\s", "", name)
    core = _SUFFIX.sub("", full)
    names = {full}
    bare = _SUFFIX.sub("", _PAREN.sub("", full))
    for candidate in (core, _REGION.sub("", core), bare, _strip_place(bare)):
        if len(candidate) >= 4:
            names.add(candidate)
    return names


def check_mixed(bidders, nodes):
    tender = normalize_value("".join(n[3] for n in nodes.get(None, [])))
    names = {b.id: crypto.decrypt_text(b.name_enc) for b in bidders}
    items = []
    for host in bidders:
        own = normalize_value(re.sub(r"\s", "", names[host.id]))
        for other in bidders:
            if other.id == host.id:
                continue
            # 简称在招标文件中出现、或是本家名称的一部分时不认（避免“仪器有限公司”之类误配）
            wanted = [n for n in short_names(names[other.id]) if not _TRADE_ONLY.fullmatch(n)
                      and normalize_value(n) not in tender and normalize_value(n) not in own]
            if not wanted:
                continue
            hits = []
            cover = []
            for file_id, loc, page, text, kind, *rest in nodes.get(host.id, []):
                for n in sorted(wanted, key=len, reverse=True):
                    i = text.find(n)
                    if i >= 0:
                        place = _where(file_id, loc, page, text, i, i + len(n), kind=kind, conf=rest[0] if rest else None) | {"name": n}
                        hits.append(place)
                        if page == 1 and re.fullmatch(
                            r"\s*(?:本(?:次)?)?(?:投标人|投标单位)(?:名称|全称)?\s*[：:]\s*"
                            + re.escape(names[other.id]) + r"\s*(?:[（(](?:盖章|公章)[）)])?\s*", text
                        ):
                            cover.append(place)
                        break
            if hits:
                evidence = [{"label": "出现位置", "count": len(hits), "places": {str(host.id): hits[:5]}}]
                if cover:
                    evidence.insert(0, {"label": "封面", "mixed_page": True, "places": {str(host.id): cover[:5]}})
                items.append(_item("clue", (host.id, other.id), "mixed", "strong", "（五）",
                                   f"{names[host.id]}的文件中出现{names[other.id]}的名称", evidence))
    return items


def check_external_names(bidders, nodes, invitees, title):
    """复用项目、主体识别，只比对文件开头标明角色的名称，避开业绩、厂家资料和合同附件。"""
    from app.redaction.parties import extract_org_name

    def key(value):
        return _NAME_KEY.sub("", normalize_value(value))

    names = [*invitees, *(crypto.decrypt_text(b.name_enc) for b in bidders)]
    known = {key(name) for full in names for name in short_names(full)} | {key(title)}
    tender = "\n".join(key(n[3]) for n in nodes.get(None, ()))
    shared = defaultdict(dict)
    for bidder in bidders:
        seen = defaultdict(int)
        label_cell = None
        for file_id, loc, page, body, kind, conf, *_ in nodes.get(bidder.id, ()):
            previous, label_cell = label_cell, None
            seen[file_id] += 1
            on_cover = page == 1 if page is not None else seen[file_id] <= 12
            if not on_cover or (conf is not None and conf < LOW_OCR_CONF):
                continue
            cell = table_cell(loc) if kind == "table_cell" else None
            prefix = ""
            if cell and cell[1].isdigit():
                table, col, row = cell
                if previous and previous[:3] == (file_id, table, row) and int(col) > previous[3]:
                    prefix = previous[4]
                else:
                    label_text = body.strip(" ：:") + "："
                    if _PROJECT_FIELD.fullmatch(label_text) or _OWNER_FIELD.fullmatch(label_text):
                        label_cell = file_id, table, row, int(col), label_text
                        continue
            text = prefix + body
            if match := _PROJECT_FIELD.match(text):
                spans = [(h.start, h.end) for h in detect.find_projects(text) if h.start >= match.end()]
                label = "外部项目名称"
            elif match := _OWNER_FIELD.match(text):
                span = extract_org_name(text, match.end())
                spans = [span] if span else []
                label = "外部业主名称"
            else:
                continue
            for start, end in spans[:1]:
                start, end = start - len(prefix), end - len(prefix)
                name = key(body[start:end])
                if len(name) >= 4:
                    shared[label, name].setdefault(bidder.id, _where(file_id, loc, page, body, start, end))
    items = []
    for (label, name), places in shared.items():
        if len(places) < 2 or name in tender or any(k and (name in k or k in name) for k in known):
            continue
        rows = [{"label": label, "count": len(places), "places": {str(b): [p] for b, p in places.items()}}]
        item = _item("clue", places, "mixed", "medium", "（五）", f"{len(places)} 家投标文件出现相同的{label}", rows)
        item["evidence"]["normal"] = "沿用公开范本或附有既往项目材料，请核对该名称是否填写在本次投标的项目或业主位置。"
        items.append(item)
    return items


# ---------------------------------------------------------------- 文件属性

def _time(value):
    if not value:
        return None
    v = str(value)
    m = re.match(r"D?:?(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?(\d{2})?(?:([+\-Z])(\d{2})?'?(\d{2})?)?", v)
    if m and not re.match(r"\d{4}-", v):
        y, mo, d, h, mi, s = (int(x or 0) for x in m.groups()[:6])
        tz = timezone.utc
        if m.group(7) in ("+", "-"):
            delta = timedelta(hours=int(m.group(8) or 0), minutes=int(m.group(9) or 0))
            tz = timezone(delta if m.group(7) == "+" else -delta)
        try:
            return datetime(y, mo, d, h, mi, s, tzinfo=tz)
        except ValueError:
            return None
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _props(files):
    """{bidder_id|None: [(TaskFile, props)]}；props 为 None 的文件（旧格式转换件、表格、图片）不比属性。"""
    out = defaultdict(list)
    for f in files.values():
        if f.parser_version is None or f.meta_enc is None:
            continue
        props = json.loads(crypto.decrypt_text(f.meta_enc)).get("props")
        if props:
            out[f.bidder_id].append((f, props))
    return out


def _tool(props):
    return props.get("producer") or props.get("application")


def _authors(props, ext=None):
    # PDF Creator 是生成程序，Author 才是作者；Word creator 对应作者。
    keys = ('author',) if ext == 'pdf' else ('creator', 'last_modified_by', 'author')
    return {normalize_value(str(props[k])).strip() for k in keys if props.get(k)} - _GENERIC


def check_props(bidders, files, history=()):
    per = _props(files)
    base_ids = {p.get(k) for _f, p in per.get(None, []) for k in ("pdf_id", "xmp_document_id", "xmp_original_id") if p.get(k)}
    base_authors = set().union(*(_authors(p, f.ext) for f, p in per.get(None, []))) if per.get(None) else set()
    base_rsids = set().union(*(set(p.get("rsids") or []) for _f, p in per.get(None, []))) if per.get(None) else set()
    for _f, props in _props({f.id: f for f in history}).get(None, []):
        base_rsids.update(props.get("rsids") or [])
    base_company = {normalize_value(p.get("company", "")) for _f, p in per.get(None, [])}
    # 从招标文件（或其模板）另存的文件带着同一个创建时间，不算“同时生成”
    base_times = [(_tool(p), _time(p.get("created"))) for _f, p in per.get(None, [])]

    def from_tender(tool, t):
        return any(tool == bt and tt and abs(t - tt) <= timedelta(minutes=10) for bt, tt in base_times)

    items = []
    for a, b in combinations(bidders, 2):
        rows, level = [], None

        def hit(label, value, lv, fa, fb):
            nonlocal level
            rows.append({"label": label, "value": value, "files": {str(a.id): fa.original_name, str(b.id): fb.original_name},
                         "file_ids": {str(a.id): str(fa.id), str(b.id): str(fb.id)}})
            if level is None or RANK[lv] > RANK[level]:
                level = lv

        for fa, pa in per.get(a.id, []):
            for fb, pb in per.get(b.id, []):
                for key, label in (("pdf_id", "PDF 原始文件标识"), ("xmp_document_id", "XMP 文档标识"), ("xmp_original_id", "XMP 原始文档标识")):
                    if pa.get(key) and pa.get(key) == pb.get(key) and pa[key] not in base_ids:
                        hit(label, pa[key], "strong", fa, fb)
                for name in sorted((_authors(pa, fa.ext) & _authors(pb, fb.ext)) - base_authors):
                    hit("作者 / 最后保存者", name, "strong", fa, fb)
                company = normalize_value(pa.get("company") or "")
                if company and company not in _GENERIC and company == normalize_value(pb.get("company") or "") and company not in base_company:
                    hit("文档属性中的公司", pa["company"], "medium", fa, fb)
                shared = (set(pa.get("rsids") or []) & set(pb.get("rsids") or [])) - base_rsids
                if shared:
                    hit("Word 编辑会话标识（rsid）", f"共有 {len(shared)} 个（已剔除招标文件中的）", "medium", fa, fb)
                tool_a, tool_b = _tool(pa), _tool(pb)
                ta, tb = _time(pa.get("created")), _time(pb.get("created"))
                if (tool_a and tool_a == tool_b and ta and tb and abs(ta - tb) <= timedelta(minutes=10)
                        and not from_tender(tool_a, ta)):
                    hit("生成软件相同且创建时间相差 10 分钟内", tool_a, "weak", fa, fb)
        if rows:
            items.append(_item("clue", (a.id, b.id), "props", level, "（一）", "文件属性相同", rows))
    return items


def _scanner_marks(rows, files, nodes):
    """扫描 App 水印：用扫描全能王等 App 生成的文件，每页都叠同一张 logo / 二维码，各家用同一 App 就字节相同，
    不是串标线索。文件属性或文字带 App 标记时，在该文件至少 3 页且八成页上重复的图片按水印剔除。返回 {(file_id, sha256)}。"""
    marked = {f.id for f, props in (p for group in _props(files).values() for p in group)
              if SCANNER_APP.search(" ".join(str(props.get(k) or "") for k in ("producer", "creator", "application")))}
    for found in (nodes or {}).values():
        marked.update(n[0] for n in found if SCANNER_APP.search(n[3]))
    pages = defaultdict(lambda: defaultdict(set))
    for r in rows:
        if r.file_id in marked and r.page is not None:
            pages[r.file_id][r.sha256].add(r.page)
    out = set()
    for file_id, by_hash in pages.items():
        total = files[file_id].page_count or max(p for s in by_hash.values() for p in s)
        out.update((file_id, h) for h, s in by_hash.items() if len(s) >= max(3, math.ceil(total * 0.8)))
    return out


def check_images(db, bidders, files, history=(), stats=None, nodes=None):
    rows = db.execute(select(BidImage.file_id, BidImage.page, BidImage.sha256, BidImage.width, BidImage.height, BidImage.category)
                      .where(BidImage.file_id.in_(list(files)))).all()
    marks = _scanner_marks(rows, files, nodes)
    rows = [r for r in rows if (r.file_id, r.sha256) not in marks]
    baseline = {r.sha256 for r in rows if files[r.file_id].bidder_id is None}
    if history:
        baseline.update(db.scalars(select(BidImage.sha256).where(BidImage.file_id.in_([f.id for f in history]))))
    order = [b.id for b in bidders]
    if stats is not None:
        stats["images"] = len({r.sha256 for r in rows if files[r.file_id].bidder_id in order and r.sha256 in baseline})
    by_hash = defaultdict(list)
    for r in rows:
        owner = files[r.file_id].bidder_id
        if owner is not None and owner in order and r.sha256 not in baseline:
            by_hash[r.sha256].append(r)
    groups = defaultdict(list)
    for digest, found in by_hash.items():
        ids = tuple(sorted({files[r.file_id].bidder_id for r in found}, key=order.index))
        if len(ids) < 2:
            continue
        cats = {r.category for r in found}
        kind = "maker" if "maker" in cats else "seal" if "seal" in cats else "other"
        groups[(ids, kind)].append((digest, found))
    items = []
    for (ids, kind), images in groups.items():
        data = [{"label": "图片", "sha256": digest, "width": found[0].width, "height": found[0].height,
                 "places": {str(i): [{"file_id": str(r.file_id), "page": r.page} for r in found if files[r.file_id].bidder_id == i][:3]
                            for i in ids}} for digest, found in images]
        if kind == "maker":
            items.append(_item("normal_dup", ids, "image", "normal", "（一）（四）", f"相同图片 {len(images)} 张（厂家资料）", data))
        else:
            label = "印章、签名、授权或业绩页上的" if kind == "seal" else ""
            items.append(_item("clue", ids, "image", "medium" if kind == "seal" else "weak", "（一）（四）",
                               f"{label}相同图片 {len(images)} 张", data))
    return items




# ---------------------------------------------------------------- 汇总

def _item(kind, ids, type_, level, article, title, rows, requirement_id=None):
    evidence = {"title": title, "rows": rows}
    if type_ in NORMAL:
        evidence["normal"] = NORMAL[type_]
    return {"kind": kind, "bidder_ids": [str(i) for i in ids], "type": type_, "level": level, "article": article,
            "evidence": evidence, "requirement_id": requirement_id}


def ocr_progress(files):
    """(已识别页数, 合计页数)：投标文件的扫描页延后识别，做完一页补一页（pipeline.ocr_project）。"""
    done = total = 0
    for f in files.values():
        if f.bidder_id and f.meta_enc is not None:
            meta = json.loads(crypto.decrypt_text(f.meta_enc))
            done += meta.get("ocr_pages", 0)
            total += meta.get("ocr_pages", 0) + len(meta.get("ocr_pending") or [])
    return done, total


def coverage(bidders, files, extra=()):
    notes = []
    active = [b for b in bidders if any(f.bidder_id == b.id and f.parser_version for f in files.values())]
    if len(active) < 2:
        notes.append("已解析的投标人不足 2 家，未比对串标线索")
    failed = [f for f in files.values() if f.parse_error]
    if failed:
        notes.append(f"{len(failed)} 份文件未能解析，未参与比对")
    no_props = [f for f in files.values() if f.bidder_id and f.parser_version and f.ext not in ("docx", "pdf")]
    if no_props:
        notes.append(f"{len(no_props)} 份文件为旧格式、表格或图片，未比对文件属性")
    # 工作进度仍按实际消耗的名额计，覆盖说明不能把 DOCX 图片当成扫描页。
    done, total = ocr_progress({key: f for key, f in files.items() if f.ext != "docx"})
    if total > done:
        notes.append(f"扫描页识别中 {done} / {total}，尚未识别的页暂未参与比对，识别后自动补上")
    elif done:
        notes.append(f"已处理扫描页及图片区域 {done} 页，仅识读到的文字参与比对，识别有误时可能漏报")
    for f in files.values():
        notes.extend(f"{f.original_name}：{w}" for w in f.warnings or [] if "正在后台识别" not in w)
    notes += list(extra)
    notes.append("印章、签名只做图片字节比对，不识别印章内容；“模型判断”类要求由模型核对补上")
    return notes


def _replace(db, task_id, types, items):
    """替换指定类别；证据相同的条目保留原标识（“不是问题”按标识记在项目结论中）。"""
    old = defaultdict(list)
    for row in db.scalars(select(BidItem).where(BidItem.task_id == task_id, BidItem.source == "local", BidItem.type.in_(types))):
        key = (row.kind, row.type, tuple(row.bidder_ids), str(row.requirement_id), row.level, row.article)
        old[key].append((row, json.loads(crypto.decrypt_text(row.evidence_enc))))
    for it in items:
        key = (it["kind"], it["type"], tuple(it["bidder_ids"]), str(it["requirement_id"]), it["level"], it["article"])
        rows = old[key]
        at = next((i for i, (_row, evidence) in enumerate(rows) if evidence == it["evidence"]), None)
        if at is not None:
            rows.pop(at)
            continue
        db.add(BidItem(task_id=task_id, kind=it["kind"], bidder_ids=it["bidder_ids"], type=it["type"], level=it["level"],
                       article=it["article"], requirement_id=it["requirement_id"],
                       evidence_enc=crypto.encrypt_text(json.dumps(it["evidence"], ensure_ascii=False)), source="local"))
    for rows in old.values():
        for row, _evidence in rows:
            db.delete(row)


QUOTE_TYPES = ("pricing", "ceiling", "low_price", "manual_total_diff", "uppercase")
# 本地规则条款按文字对应的检查（★ / 否决条款的工期类与类似业绩另由条款参数驱动）
LOCAL_KINDS = ("multi_total", "uppercase")


def _save_pricing(project, analysis):
    """各家总价、报价表与比较结果（问题标题与报告用），加密保存。"""
    project.pricing_enc = crypto.encrypt_text(json.dumps(analysis, ensure_ascii=False))


def _pricing_step(db, task, bidders, nodes, files, *, quote_only=False, materials=()):
    """报价分析、报价规律线索、确定性符合项问题与“本地规则”单元格。"""
    from app.bid import certificates, compliance, pricing, requirements as R
    project = db.get(BidProject, task.id)
    from app.bid.service import opening_price
    manual = {str(b.id): opening_price(b) for b in bidders if b.opening_price_enc}
    mode = R.load_state(project).get("quote_mode", "fixed")

    def bid_nodes(owner):
        return [compliance.BidNode(loc, text, files[file_id].seq, None, kind=kind, ocr_conf=conf, bbox=bbox, file_id=file_id, page=page)
                for file_id, loc, page, text, kind, conf, bbox in nodes.get(owner, ())]

    def bid_grids(owner):
        return [f.docx_grid for f in files.values() if f.bidder_id == owner and isinstance(f.docx_grid, dict)]

    per = {b.id: bid_nodes(b.id) for b in bidders}
    per_grids = {b.id: bid_grids(b.id) for b in bidders}
    analysis, clues, facts = pricing.analyze([b.id for b in bidders], per, None, None,
                                             lambda n: _where(n.file_id, n.loc, n.page, n.text, 0, len(n.text), kind=n.kind, conf=n.ocr_conf), manual,
                                             mode=mode, tender_nodes=bid_nodes(None), per_bidder_grids=per_grids)
    # 条款 → 检查：多个报价、大小写按文字；★ / 否决条款中的工期类与类似业绩按条款参数（V35-E-01）
    kinds = {}
    requirements = R.key_params(db, task.id)
    for r in db.scalars(select(BidRequirement).where(BidRequirement.task_id == task.id, BidRequirement.enabled.is_(True),
                                                     BidRequirement.method == "local").order_by(BidRequirement.seq)):
        kind = compliance.requirement_kind(crypto.decrypt_text(r.text_enc))
        if kind in LOCAL_KINDS:
            kinds.setdefault(kind, []).append(r)

    def place(n, s, e):
        where = _where(n.file_id, n.loc, n.page, n.text, s, e)
        if n.ocr_conf is not None and n.ocr_conf < compliance.LOW_OCR_CONF:
            where["low_ocr"] = True
        return where

    items = [_item("clue", c["ids"], "pricing", c["level"], "（四）", c["title"], c["rows"]) for c in clues]
    if quote_only:
        for b in bidders:
            issues, _verdicts = compliance.evaluate(b.id, per[b.id], facts[b.id], {}, project.opening_date, place, mode=mode)
            items.extend(_item("issue", (b.id,), it["type"], it["level"], it["article"], it["title"], it["rows"])
                         for it in issues if it["type"] in QUOTE_TYPES)
        _save_pricing(project, analysis)
        return items, []
    # 方法已不是“人工核对”的行（返回修改材料时改过）去掉人工建立的单元格，免得与本地 / 模型判断冲突
    db.execute(delete(BidCell).where(BidCell.task_id == task.id, BidCell.verdict == "manual", BidCell.requirement_id.in_(
        select(BidRequirement.id).where(BidRequirement.task_id == task.id, BidRequirement.method != "manual"))))
    db.execute(delete(BidCell).where(BidCell.task_id == task.id, BidCell.source == "local", BidCell.verdict != "manual"))
    tender = bid_nodes(None)
    tender_scopes = R.source_scopes([R.Node(str(n.file_id), n.loc, n.kind, n.text) for n in tender])
    conflicting_requirements = R.conflicting_parameter_sources(requirements, tender_scopes)
    dates = certificates.opening_dates(tender)
    clauses = certificates.tender_clauses(tender, (
        (r.id, crypto.decrypt_text(r.text_enc), r.locs) for r in db.scalars(select(BidRequirement).where(
            BidRequirement.task_id == task.id, BidRequirement.enabled.is_(True), BidRequirement.group == "veto"))))
    incomplete = {m["bidder_id"] for m in materials if not m.get("text") or m.get("error")
                  or any(m.get(k) for k in ("ocr_pending", "ocr_empty", "ocr_low", "scan_limits"))}
    if conflict := certificates.date_conflict(project.opening_date, dates, place):
        title, rows = conflict
        items.append(_item("issue", (), "opening_date_conflict", "hint", None, title, rows))
    no_table, lump = [], []
    for b in bidders:
        if mode == "fixed" and facts[b.id]["main"] is None:
            # 只有一个总价的按总价报价（服务类常见），不说成“未识别”
            (lump if len(facts[b.id]["distinct"]) == 1 else no_table).append(crypto.decrypt_text(b.name_enc))
        bidder_files = {f.id: f for f in files.values() if f.bidder_id == b.id}
        done, total = ocr_progress(bidder_files)
        partial = done < total or any(f.parser_version is None for f in bidder_files.values())
        issues, verdicts = compliance.evaluate(b.id, per[b.id], facts[b.id], {}, project.opening_date, place,
                                               mode=mode, partial=partial, grids=per_grids[b.id],
                                               cert_context=(dates, clauses, None in incomplete or str(b.id) in incomplete))
        for it in issues:
            linked = kinds.get(it["kind"], [None])[0]
            items.append(_item("issue", (b.id,), it["type"], it["level"], it["article"], it["title"], it["rows"],
                               it.get("requirement_id") or (linked.id if linked else None)))
        def save_cell(r, result):
            verdict, reason, where = result
            db.add(BidCell(task_id=task.id, requirement_id=r.id, bidder_id=b.id, verdict=verdict,
                           locs=[{"file_id": w["file_id"], "loc": w["loc"], "page": w["page"]} for w in where],
                           reason_enc=crypto.encrypt_text(reason), source="local"))

        for kind, rows in kinds.items():
            if kind in verdicts:
                for r in rows:
                    save_cell(r, verdicts[kind])
        # 每条参数独立比较，缺少原件或标段/补遗适用关系不明时不得套用其他条结果。
        for r, kind, param in requirements:
            locs = r.locs or []
            keys = [(str(l.get("file_id")), l.get("loc")) for l in locs]
            unresolved = (not keys or any(k not in tender_scopes for k in keys)
                          or any(l.get("scope") or tender_scopes.get(k) for l, k in zip(locs, keys))
                          or R._SCOPE.search(crypto.decrypt_text(r.text_enc)))
            if r.id in conflicting_requirements:
                save_cell(r, ("unclear", "不同招标文件对同一责任对象规定了不同阈值，适用关系待人工核对", []))
                continue
            if unresolved:
                save_cell(r, ("unclear", "招标原件、标段或补遗的适用关系待人工核对", []))
                continue
            req_issues, req_verdicts = compliance.evaluate_requirement(
                b.id, per[b.id], param, place, partial=partial, grids=per_grids[b.id])
            result = req_verdicts.get(kind)
            if result is None:
                result = ("unclear", "该条要求缺少可比较的参数，请核对原件", [])
            save_cell(r, result)
            for it in req_issues:
                items.append(_item("issue", (b.id,), it["type"], it["level"], it["article"], it["title"], it["rows"], r.id))
    _save_pricing(project, analysis)
    notes = [f"{'、'.join(no_table)}未识别出报价表（需有数量、单价、金额列），未做分项计算与报价规律比对"] if no_table else []
    if lump:
        notes.append(f"{'、'.join(lump)}按总价报价，未见分项报价表，未做分项计算与报价规律比对")
    return items, notes


def _similar_step(bidders, nodes, history=(), title=None):
    from app.bid import similar
    found, stats = similar.find([b.id for b in bidders], {b.id: nodes.get(b.id, []) for b in bidders},
                                nodes.get(None, []), history=history, titles=[title] if title else ())
    items = []
    for f in found:
        items.append(_item("clue", f["ids"], "similar", f["level"], "（四）", f["title"], f["rows"]))
        if "map" in f:
            items[-1]["evidence"]["map"] = f["map"]
    return items, stats


def run(db, task):
    """首轮分三步提交进度，已入库的新扫描页由完成后的补算纳入。"""
    return _run_once(db, task)


def _run_once(db, task, *, progressive=True):
    bidders, nodes, files = _load(db, task.id, lock_files=True)
    done, total = ocr_progress(files)
    active = [b for b in bidders if nodes.get(b.id)]
    two = len(active) >= 2
    project = db.get(BidProject, task.id)
    from app.bid.results import coverage_snapshot, signing_pages
    summary = {"steps": [], "elapsed": {}, "notes": {}, "signing": signing_pages(active, nodes), "baseline": {},
               "ocr": {"done": done, "total": total}, "compared": len(active)}
    summary["materials"] = coverage_snapshot(db, nodes, files)
    # 随本轮材料冻结图片名额，页面与报告不从当前文件反推上一次的扫描页数。
    by_id = {str(f.id): f for f in files.values()}
    for material in summary["materials"]:
        if material["bidder_id"] and material["ext"] == "docx":
            f = by_id[material["file_id"]]
            material["image_attempts"] = ocr_progress({f.id: f})[0]
    count = 0
    if progressive and project.check_state == "running":
        # 新一轮检查先清掉上一轮的步骤记录，进度从 0 / 3 开始（V35-F-05）
        project.check_enc = crypto.encrypt_text(json.dumps(summary, ensure_ascii=False))
        db.commit()

    def save(name, started, items, notes=()):
        nonlocal count
        _replace(db, task.id, STEPS[name], items)
        summary["steps"].append(name)
        summary["notes"][name] = list(notes)
        summary["elapsed"][name] = round(time.monotonic() - started, 1)
        extra = [n for step in summary["notes"].values() for n in step]
        if len(summary["steps"]) < len(STEPS):
            extra.append("报价、符合项与相似段落检查正在进行，结果随后补上")
        summary["coverage"] = coverage(bidders, files, extra)
        summary["finished_at"] = utcnow().isoformat()
        project.check_enc = crypto.encrypt_text(json.dumps(summary, ensure_ascii=False))
        if progressive:
            db.commit()
        else:
            db.flush()
        count += len(items)

    started = time.monotonic()
    clues = []
    if two:
        from app.bid.invitees import names as invitee_names
        from app.bid.requirements import load_state
        clues = (check_mixed(active, nodes) + check_external_names(active, nodes, invitee_names(load_state(project)), task.title)
                 + check_contacts(active, nodes) + check_props(active, files)
                 + check_images(db, active, files, stats=summary["baseline"], nodes=nodes))
    save("clues", started, clues)
    started = time.monotonic()
    items, notes = _pricing_step(db, task, [b for b in bidders if nodes.get(b.id) or b.opening_price_enc], nodes, files,
                                 materials=summary["materials"])
    save("pricing", started, items if two else [i for i in items if i["kind"] == "issue"], notes)
    started = time.monotonic()
    items, stats = _similar_step(active, nodes, title=task.title) if two else ([], {})
    summary["baseline"]["sentences"] = stats.get("dropped_tender", 0)
    save("similar", started, items)
    logger.info("标书本地检查完成 task=%s 条目=%s 句子=%s 用时=%s", task.id, count, stats.get("sentences", 0), summary["elapsed"])
    return count
