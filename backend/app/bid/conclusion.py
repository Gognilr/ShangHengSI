"""标书初审结论（V35-E-01）：严重、提示两档，页面与报告共用。

严重只用于否决类（★ / 否决条款不响应，本机能确定的法定否决情形：多个报价、违反明示有效期否决条款、签章页标为缺章）；跨家线索只分人工核对先后，不进入严重档。
其余都算提示。“不是问题”记在项目结论的 dismissed 中，可撤销；条目键为 item: / cell: / case: / sign: 加标识。
"""
import re
import hashlib
import json
from collections import defaultdict

from app.bid.certificates import is_certificate_requirement, verified_item
from app.bid.compliance import TERM_LABELS

KEY_CLAUSES = {"veto", "substantive"}  # ★ 与否决条款
VETO_TYPES = {"multi_total", *TERM_LABELS, "performance"}
PRICE_ISSUES = {"multi_total", "sum_total", "low_price", "uppercase", "row_calc", "sum_rows", "tax_calc", "manual_total_diff", "ceiling"}
PRIORITIES = ("priority", "review", "reference")  # 人工核对顺序，不是风险概率或法律认定
DECLARATION = "系统只指出问题并定位原件，不作否决或串通投标的认定。"


def short_names(bidders):
    from app.bid.checks import display_short_names
    return display_short_names(bidders)


def pair_row(row, members):
    """多人共用同一事实时，仅投影给这一对的原件；招标对照不属于第三家。"""
    owners = {*members, "tender"}
    return row | {key: {b: v for b, v in row[key].items() if b in owners}
                  for key in ("places", "files", "file_ids") if key in row}


def _priority(item, row):
    kind, label = item["type"], row["label"]
    places = [p for ps in (row.get("places") or {}).values() for p in ps]
    for side in ("left", "right"):
        places.extend((row.get(side) or {}).get("places", []))
    if len(item["bidder_ids"]) != 2 or row.get("common") or any(p.get("low_ocr") for p in places):
        return "reference"
    if kind == "mixed" and row.get("mixed_page"):
        # 历史行没有来源性质或无法定位，不猜作原生文字。
        return ("priority" if any(p.get("text_origin") == "native" and p.get("file_id") and p.get("page") == 1
                                  and p.get("loc") for p in places) else "review" if places else "reference")
    located = {bid for bid, ps in row.get("places", {}).items() if any(p.get("file_id") for p in ps)}
    located.update(s["bidder_id"] for key in ("left", "right") if (s := row.get(key)) and
                   any(p.get("file_id") for p in s.get("places", [])))
    if not set(item["bidder_ids"]) <= located:
        return "reference"
    if kind == "similar" and label == "同句同错" and all(
            any(p.get("file_id") and p.get("loc") for p in ps) for ps in
            [*(row.get(side, {}).get("places", []) for side in ("left", "right")), row.get("places", {}).get("tender", [])]):
        return "priority"
    if (kind == "props" or (kind == "mixed" and label == "出现位置") or
            (kind == "pricing" and "按行序" in row.get("value", ""))):
        return "reference"
    if kind == "contact" and label in ("银行账号", "证件号", "项目经理证号", "地址"):
        return "reference"
    level = row.get("level", item["level"])
    return "review" if level in ("strong", "medium") else "reference"


def _fact(item, row):
    kind, label = item["type"], row["label"]
    if kind == "props" and label.startswith("生成软件"):
        return label
    if kind in {"props", "contact"}:
        return f"{label}相同"
    if kind == "mixed" and row.get("mixed_page"):
        return "一方文件封面的投标人栏载有另一家全称"
    if kind == "mixed" and label.startswith("外部"):
        return f"投标文件出现相同的{label}"
    if kind == "image":
        return "两份材料有字节完全相同的图片" if len(item["bidder_ids"]) == 2 else "材料中有字节完全相同的图片"
    if kind == "similar" and row.get("chars"):
        return f"相似段落约 {row['chars']} 字，共 {row['sentences']} 句"
    return item["title"]


_ACTIONS = {
    "mixed": "核对封面或表格中的主体角色，排除引用厂家、业绩材料和共用范本。",
    "contact": "查看两份原件中该字段的用途及所属主体，不以联系方式相同推定代理关系。",
    "props": "对照两份文件的来源及招标范本；相同标识或作者不能证明由同一人编制。",
    "similar": "并排核对两侧原文与招标范本，确认差异是否来自投标人自行填写。",
    "image": "核对图片所在页的用途，排除公共标识及厂家资料；不据图像相同鉴定印章真伪。",
    "pricing": "核对品名、计价单位、币种、税率和固定价；仅按行序对齐不能证明分项可比。",
}


_PRICING_IDENTITY_VERSION = "bid-pricing-evidence-v1"


def _evidence_key(item, row, pair, *, result_version=None, row_index=0):
    """证据内容及定位的稳定标识，不以投标人组合或结果行号代替证据。"""
    data = pair_row(row, pair)
    if item["type"] == "pricing":
        # 双家分项规律由实际参与统计的全量业务键、原件文件/物理行和准确价格生成摘要。
        # 展示用的小样本会截断或交换左右，绝不可用它证明跨轮证据未变。
        digest, count = row.get("identity_digest"), row.get("identity_count")
        if (row.get("identity_version") == _PRICING_IDENTITY_VERSION
                and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
                and type(count) is int and count > 0):
            identity = [sorted(pair), item["type"], item["level"], row.get("label"),
                        _PRICING_IDENTITY_VERSION, count, digest]
        else:
            # 无全量来源的旧线索只能在本次已提交检查内保存人工处置。
            # 重新初审即便旧 BidItem ID 被沿用，检查版本变了也须重新待核。
            identity = [sorted(pair), item["type"], item["level"], "pricing-current-result-only",
                        result_version, str(item["id"]), row_index, data]
    else:
        # 两侧对象按所属投标人排序，不依赖录入顺序；其他结构保持原文，不猜测等价。
        if all(isinstance(data.get(k), dict) and data[k].get("bidder_id") for k in ("left", "right")):
            data = dict(data)
            data["left"], data["right"] = sorted((data["left"], data["right"]), key=lambda v: v["bidder_id"])
        identity = [sorted(pair), item["type"], item["level"], data]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _cases(items, order, shorts, dismissed, baseline, review, *, result_version=None):
    """只归并同一对投标人的直接事实。三家总价序列不是三条两两异常。"""
    pairs = defaultdict(list)
    previous = {}
    known = {k for state in ("dismissed", "confirmed", "clarify") for k in review.get(state, [])}
    for key, fingerprints in review.get("case_evidence", {}).items():
        if key in known:
            for fingerprint in fingerprints:
                previous[fingerprint] = key
    for item in items:
        if item["kind"] != "clue" or (item["type"] != "pricing" and f"item:{item['id']}" in dismissed):
            continue
        members = sorted(set(item["bidder_ids"]) & order.keys(), key=order.get)
        if len(members) != 2 or len(set(item["bidder_ids"])) != 2:
            # 多家共用现象不展开成 n(n-1)/2 条指控；也不将缺少成员的历史观察强行缩成两家。
            continue
        pair = tuple(members)
        for index, row in enumerate(item["rows"]):
            priority = _priority(item, pair_row(row, pair))
            fingerprint = _evidence_key(item, row, pair, result_version=result_version, row_index=index)
            pairs[pair, previous.get(fingerprint)].append({"item_id": str(item["id"]), "row": index, "type": item["type"],
                                "fingerprint": fingerprint,
                                "priority": priority, "article": None, "fact": _fact(item, row),
                                "bidder_ids": members, "normal": item.get("normal")})
    cases = []
    for (pair, previous_key), evidence in pairs.items():
        evidence.sort(key=lambda r: (PRIORITIES.index(r["priority"]), r["type"], r["fact"], r["item_id"], r["row"]))
        lead = evidence[0]
        key = previous_key or "case:" + hashlib.sha256(":".join(sorted({r["fingerprint"] for r in evidence})).encode()).hexdigest()
        cases.append({"id": key, "bidder_ids": list(pair),
                      "title": f"{shorts[pair[0]]}与{shorts[pair[1]]}：{lead['fact']}", "article": "",
                      "level": "hint", "priority": lead["priority"], "strong_pairs": [],
                      "next_action": ("核对账户用途及实际付款凭证；投标文件写有同一账号不等于保证金来自同一账户。"
                                      if lead["type"] == "contact" and "银行账号" in lead["fact"] else
                                      _ACTIONS.get(lead["type"], "请对照两侧原件核对。")),
                      "evidence": evidence, "normal": list(dict.fromkeys(r["normal"] for r in evidence if r["normal"])),
                      "baseline": baseline})
    return sorted(cases, key=lambda c: (PRIORITIES.index(c["priority"]), *(order[b] for b in c["bidder_ids"])))


def _short_requirement(req):
    text = " ".join(req["text"].split())
    # 开头是多个位号（“P-201A/B、P-101A/B防爆等级……”）时只留第一个，否则几条要求的简称一模一样
    text = _TAG_LIST.sub(lambda m: m.group(1) + "等", text, count=1)
    return text[:16] + ("…" if len(text) > 16 else "")


_TAG = r"[A-Z]{1,3}-?\d+[A-Z]?(?:/[A-Z])*"
_TAG_LIST = re.compile(rf"^({_TAG})(?:[、，, ]+(?:和|及)?{_TAG})+")


def _low_ocr(item):
    return any(p.get("low_ocr") for row in item["rows"] for places in row.get("places", {}).values() for p in places)


def _issue_level(item):
    """否决类：★ / 否决条款不响应，以及本机能确定的法定否决情形（多个报价、违反明示有效期否决条款）；扫描件识读低置信的降为提示。"""
    if _low_ocr(item):
        return "hint"
    if item["type"] in VETO_TYPES and item["level"] == "veto":
        return "severe"
    if item["type"] == "cert_expired" and verified_item(item):
        return "severe"
    return "hint"


def _item_places(item, rows=None):
    """条目证据的出处：[{bidder_id, file_id, page, loc}]，tender 为招标文件。"""
    out = []
    for row in (item["rows"] if rows is None else rows):
        for bid, places in (row.get("places") or {}).items():
            out += [{"bidder_id": bid, "file_id": p.get("file_id"), "page": p.get("page"), "loc": p.get("loc")} for p in places]
        for side in (row.get("left"), row.get("right")):
            if side:
                out += [{"bidder_id": side["bidder_id"], "file_id": p.get("file_id"), "page": p.get("page"), "loc": p.get("loc")}
                        for p in side.get("places", [])]
    return out


def _unique(places, limit=24):
    seen, out = set(), []
    for p in places:
        key = (p["bidder_id"], p["file_id"], p["page"], p["loc"])
        if p["file_id"] and key not in seen:
            seen.add(key)
            out.append(p)
    return out[:limit]


CLUE_SCOPE = "混装、联系方式、文件属性、图片、相似段落、报价形态"


def _collusion(view, out, total, materials=None):
    """只描述本次提交的材料范围；缺失快照或扫描覆盖不足不是“查无异常”。"""
    compared = view.get("compared")
    finished = {"clues", "pricing", "similar"} <= set(view.get("steps", []))
    pending = [e for e in out["hint"] if e["category"] == "串标线索"]
    pairs = len({tuple(sorted(e["bidder_ids"])) for e in pending if e["case_id"]})
    # 已剔除或未纳入本次结果的材料不能由项目当前文件列表反推。
    status = (view.get("ocr_result") or {}).get("state")
    coverage = "unknown" if materials is None or compared is None or not finished or status == "unknown" else (
        "partial" if compared < 2 or compared < total or status != "final" or any(
            f.get("error") or not f.get("text") or any(f.get(k) for k in
                ("scan_limits", "ocr_pending", "ocr_empty", "ocr_low")) for f in materials)
        else "complete")
    if view.get("state") == "failed":
        state, msg = "unknown", "检查未成功，当前没有可确认的完整比对结果。"
    elif view.get("state") == "running" or (not finished and compared is not None):
        state, msg = "running", "跨家比对尚未结束。"
    elif finished and compared is not None and compared < 2:
        state, msg = "skipped", f"仅 {compared} 家有可读材料，不足两家，未执行跨家比对。"
    elif pending:
        state, msg = "found", f"{pairs} 对有直接线索待核对" + ("；另有独立参考线索" if len(pending) > pairs else "") + "。"
    elif coverage == "complete":
        state, msg = "none", "本次已核查的材料未列出跨家线索。"
    else:
        state, msg = "unknown", "暂无可列出的线索，不能据此排除异常。"
    if coverage != "complete":
        msg += "部分材料未覆盖。" if coverage == "partial" else "实际覆盖未知。"
    return {"state": state, "coverage": coverage, "compared_bidders": compared, "total_bidders": total,
            "pending_pairs": pairs, "text": msg}


def build(view, bidders, *, local_only=False, model_state=None, dismissed=(), baseline=None, review=None):
    dismissed = set(dismissed)
    order = {bid: i for i, bid in enumerate(bidders)}
    shorts = short_names(bidders)
    reqs = {str(r["id"]): r for r in view["requirements"]}
    items = view["items"]
    price_data = view.get("pricing") or {}
    pricing = price_data.get("bidders", {})
    cases = _cases(items, order, shorts, dismissed, baseline or {}, review or {},
                   result_version=(view.get("ocr_result") or {}).get("version"))
    case_items = {e["item_id"] for case in cases for e in case["evidence"]}
    out = {"severe": [], "hint": [], "dismissed": []}

    by_id = {str(i["id"]): i for i in items}

    def add(key, ids, title, category, level, *, article=None, item_id=None, requirement_id=None, case_id=None, source="local", places=()):
        # places：问题出处（文件 · 页），列表“出处”一行、证据栏与问题清单 Word 共用（V35-F-05）
        if item_id and not places and item_id in by_id:
            places = _item_places(by_id[item_id])
        entry = {"id": key, "bidder_ids": ids, "title": title, "category": category, "level": level, "article": article,
                 "item_id": item_id, "requirement_id": requirement_id, "case_id": case_id, "source": source,
                 "places": _unique(places)}
        out["dismissed" if key in dismissed else level].append(entry)

    linked, covered = {}, set()
    for item in items:
        iid, ids, kind = str(item["id"]), item["bidder_ids"], item["type"]
        if kind == "opening_date_conflict" and not ids:
            add("item:" + iid, [], item["title"], "项目日期", "hint", item_id=iid)
            continue
        if not ids or any(i not in order for i in ids) or item["kind"] == "normal_dup":
            continue
        req_id = str(item["requirement_id"]) if item["requirement_id"] else None
        if kind == "model_response" and req_id:
            linked[req_id, ids[0]] = item
            continue
        if item["kind"] != "issue":
            if iid not in case_items:
                add("item:" + iid, ids, item["title"], "串标线索", "hint", item_id=iid)
            continue
        title = item["title"]
        if kind == "row_calc":
            title = "报价计算待核对 1 处（扫描件识读）" if item["level"] == "hint" else "报价计算错误 1 处"
        elif kind == "low_price" and (low := pricing.get(ids[0], {}).get("low_price")):
            title = f"低于其余各家平均 {low.get('below_pct_display', low['below_pct'])}，请核实是否低于成本"
        elif kind == "multi_total" and item["level"] == "veto":
            count = len(pricing.get(ids[0], {}).get("totals_found", []))
            if count > 1:
                title = f"出现 {count} 个不同的{price_data.get('quote_label', '投标总价')}"
        elif kind == "uppercase":
            title = "大写与小写金额不一致" if item["level"] != "hint" else title
        elif kind == "sum_total":
            title = "报价表合计与投标总价不符"
        level = _issue_level(item)
        category = "否决" if level == "severe" else "报价" if kind in PRICE_ISSUES else "其他"
        add("item:" + iid, ids, title, category, level, article=item["article"], item_id=iid, source=item["source"],
            requirement_id=req_id)
        if req_id and (kind != "cert_expired" or level == "severe"):
            covered.add((req_id, ids[0]))

    for cell in view["cells"]:
        rid, bid = str(cell["requirement_id"]), str(cell["bidder_id"])
        req = reqs.get(rid)
        if req is None or bid not in order or req["group"] == "format" or (rid, bid) in covered or cell["verdict"] in ("yes", "manual"):
            continue
        key_clause = req["group"] in KEY_CLAUSES
        term = _short_requirement(req)
        item = linked.get((rid, bid))
        verdict = cell["verdict"]
        if verdict == "no":
            title = f"未响应“{term}”（条款 {req['seq']}）"
            # 模型判断：引文核实且没有“响应待核实”的证据缺口才算严重
            sure = cell["source"] == "local" or (not is_certificate_requirement(req["text"])
                    and cell["cite"] != "unverified" and item is not None and item["level"] == "veto")
            level = "severe" if key_clause and sure else "hint"
            if not sure:
                title += "，引文待核实"
        elif verdict == "missing":
            title, level = f"本机未找到“{term}”的响应内容（条款 {req['seq']}）", "hint"
        else:
            title, level = f"“{term}”无法判断，请看原件（条款 {req['seq']}）", "hint"
        add(f"cell:{rid}:{bid}", [bid], title, "否决" if level == "severe" else "条款", level,
            article=item["article"] if item else None, item_id=str(item["id"]) if item else None,
            requirement_id=rid, source=cell["source"],
            places=[{"bidder_id": bid, "file_id": l.get("file_id"), "page": l.get("page"), "loc": l.get("loc")} for l in cell.get("locs") or []])

    for page in view.get("signing", []):
        if page.get("mark") == "missing" and page["bidder_id"] in order:
            where = f"第 {page['page']} 页" if page.get("page") else page.get("title") or "格式页"
            add(f"sign:{page['file_id']}:{page.get('page') or page.get('loc')}", [page["bidder_id"]],
                f"{page.get('title') or '签章页'}缺章或缺签字（{page.get('file') or '文件'} · {where}）", "否决", "severe",
                places=[{"bidder_id": page["bidder_id"], "file_id": page["file_id"], "page": page.get("page"), "loc": page.get("loc")}])

    for case in cases:
        add(case["id"], case["bidder_ids"], case["title"], "串标线索", case["level"], article=case["article"], case_id=case["id"],
            places=[p for e in case["evidence"] if e["item_id"] in by_id
                    for p in _item_places(by_id[e["item_id"]], [pair_row(by_id[e["item_id"]]["rows"][e["row"]], case["bidder_ids"])])])

    rank = {"否决": 0, "串通": 1, "条款": 2, "报价": 3, "串标线索": 4, "其他": 5}
    for level in out:
        out[level].sort(key=lambda e: (rank.get(e["category"], 9), order[e["bidder_ids"][0]] if e["bidder_ids"] else -1, e["title"]))
    rows = []
    for bid, name in bidders.items():
        rows.append({"id": bid, "name": name, "short": shorts[bid],
                     "severe": sum(bid in e["bidder_ids"] for e in out["severe"]),
                     "hint": sum(bid in e["bidder_ids"] for e in out["hint"]),
                     "total": pricing.get(bid, {}).get("total"), "manual_total": pricing.get(bid, {}).get("manual_total", False)})
    serious = [r for r in rows if r["severe"]]
    lede = f"{len(rows)} 家投标人中，{len(serious)} 家有严重问题" if serious else "本次结果未列出严重问题"
    # 交模型补查的 ★ / 否决条款中，本机没有结论（尚无模型判断）的家数
    have = {(str(c["requirement_id"]), str(c["bidder_id"])) for c in view["cells"]}
    lookup = sum((rid, bid) not in have for rid, r in reqs.items() if r["group"] in KEY_CLAUSES and r["method"] == "model"
                 for bid in order)
    sub = ("本项目只做本地检查，★ 与否决条款中本机未找到的不交模型补查。" if local_only else
           "模型补查进行中，结果出来后自动更新。" if model_state in ("preparing", "awaiting", "running") else
           f"★ 与否决条款中本机未找到的 {lookup} 处，可交模型补查。" if lookup and model_state != "done" else None)
    return {"lede": lede + "。", "sub": sub, "collusion": _collusion(view, out, len(order)), "lookup": 0 if local_only else lookup, "bidders": rows, "cases": cases, **out}


CHECKS = {
    "requirements": "关键条款响应",
    "pricing": "报价核对",
    "credentials": "证书与签章",
    "comparison": "跨投标人比对",
}


def _check_for(entry, item, key_requirements):
    if entry["category"] in ("串通", "串标线索"):
        return "comparison"
    if entry["id"].startswith("sign:") or item.get("type") == "cert_expired":
        return "credentials"
    if item.get("type") in PRICE_ISSUES:
        return "pricing"
    if str(entry["requirement_id"] or item.get("requirement_id")) in key_requirements:
        return "requirements"
    return None


def _clue_facts(item, names, positions, patterns, rows=None, members=None):
    facts = []
    for row in item["rows"] if rows is None else rows:
        if members is not None:
            row = pair_row(row, members)
        sides = {}
        for bidder, places in (row.get("places") or {}).items():
            sides[bidder] = {"places": places}
        for side in (row.get("left"), row.get("right")):
            if side:
                sides[side["bidder_id"]] = {key: side[key] for key in ("text", "places") if key in side}
        for bidder, name in (row.get("files") or {}).items():
            sides[bidder] = {"file": name, "file_id": (row.get("file_ids") or {}).get(bidder) or names.get((bidder, name)), "value": row.get("value")}
        if row.get("items") and len(item["bidder_ids"]) == 2:
            located = patterns.get((*item["bidder_ids"], item["title"]), {}) if row["label"] == "分项单价" else {}
            for bidder, column in zip(item["bidder_ids"], ("left", "right")):
                side = sides.setdefault(bidder, {})
                prices = [{"name": part["name"], "value": part[column]} for part in row["items"]]
                if refs := located.get(bidder):
                    for price, ref in zip(prices, refs):
                        if ref:
                            price["place"] = ref | {"file": positions.get(str(ref.get("file_id")))}
                    side["places"] = [price["place"] for price in prices if "place" in price]
                side["prices"] = prices
        for side in sides.values():
            side["places"] = [p | {"file": positions.get(str(p.get("file_id")))} for p in side.get("places", [])]
        fact = {"title": _fact(item, row), "type": item["type"], "source": item["source"],
                "bidder_ids": list(members) if members is not None else item["bidder_ids"], "sides": sides, "normal": item.get("normal"),
                "article": None, "priority": _priority(item, row)}
        for key in ("value", "items", "sha256", "width", "height"):
            if key in row:
                fact[key] = row[key]
        facts.append(fact)
    return facts


def _manual_actions(materials, signing, cells, key_requirements, pricing, *, finished):
    actions = []
    for f in materials:
        ref = {k: f[k] for k in ("file_id", "file", "bidder_id")}
        if f.get("error"):
            actions.append(ref | {"type": "unread_file", "text": "核对或重新解析未读文件", "reason": f["error"]})
        elif not f["text"] and not (f.get("ocr_pending") or f.get("ocr_empty")):
            actions.append(ref | {"type": "unread_file", "text": "查看未读取到文字的文件原件"})
        for warning in f.get("scan_limits", []):
            actions.append(ref | {"type": "scan_limit", "text": warning})
        image = f["ext"] == "docx"
        for key, action, text in (
            ("ocr_pending", "pending_scan", "内嵌图片尚未进入本次检查，查看原件" if image else "扫描内容尚未进入本次检查，查看原件"),
            ("ocr_empty", "empty_scan", "内嵌图片未识读到文字，查看原件" if image else "扫描页未识读到文字，查看原件"),
            ("ocr_low", "low_scan_confidence", "识读置信度低，核对原件"),
        ):
            for number in f.get(key, []):
                loc = {"image": number} if image else {"page": number}
                actions.append(ref | loc | {"type": action, "text": text})
    if not finished:
        return actions
    for page in signing:
        if page.get("mark") in (None, "unclear"):
            actions.append({k: page.get(k) for k in ("bidder_id", "file_id", "file", "page", "loc")} |
                           {"check": "credentials", "type": "signing", "text": f"核对{page['title']}的签字与盖章"})
    have = {(str(c["requirement_id"]), str(c["bidder_id"])): c for c in cells}
    readable = {f["bidder_id"] for f in materials if f["text"] and f["bidder_id"]}
    for rid, req in key_requirements.items():
        for bid in sorted(readable):
            c = have.get((rid, bid))
            if c is None or c["verdict"] not in ("yes", "no") or c["cite"] == "unverified":
                actions.append({"bidder_id": bid, "requirement_id": rid, "check": "requirements",
                                "type": "clause", "text": f"核对第 {req['seq']} 条关键条款的响应原文"})
    for bid in sorted(readable | pricing.keys()):
        if not _has_quote(pricing.get(bid, {})):
            actions.append({"bidder_id": bid, "check": "pricing", "type": "quote", "text": "核对原件中的报价"})
    return actions


def _has_quote(row):
    return row.get("total") is not None or bool(row.get("totals_found") or row.get("table") or row.get("tax_pairs"))


def _scope_summary(materials, entries, actions, cells, signing, pricing, key_requirements, steps, state, *, comparison=None):
    bid_files = [f for f in materials if f["bidder_id"]]
    text_bidders = {f["bidder_id"] for f in bid_files if f["text"]}
    quote_bidders = {bid for bid, row in pricing.items() if _has_quote(row)}
    cert_files = {f["file_id"] for f in bid_files if f["certificate"]}
    sign_files = {p["file_id"] for p in signing}
    cell_bidders = {str(c["bidder_id"]) for c in cells if str(c["requirement_id"]) in key_requirements
                    and c["verdict"] in ("yes", "no") and c["cite"] != "unverified"}
    compared = text_bidders if len(text_bidders) >= 2 else set()
    compare_files = {f["file_id"] for f in bid_files if f["bidder_id"] in compared
                     and (f["text"] or f["properties"] or f["images"])}
    tender_baseline = {f["file_id"] for f in materials if not f["bidder_id"]
                       and compared and (f["properties"] or f["images"])}
    included = {f["file_id"] for f in materials if f["text"]} | compare_files | tender_baseline
    scope_unknown = state in ("coverage_unknown", "checking", "not_started", "check_failed")
    if scope_unknown:
        counts = None
    else:
        bid_count = sum(f["file_id"] in included for f in bid_files)
        counts = {"files": len(included), "bid_files": bid_count, "tender_files": len(included) - bid_count,
                  "bidders": len(text_bidders | quote_bidders)}
    scope = {
        "requirements": ({"pricing"}, cell_bidders, "已形成可核对判断的关键条款响应；其余逐条人工核对"),
        "pricing": ({"pricing"}, quote_bidders, "文件载明的总价、费率和分项报价" +
                    ("；另列历史人工补录报价，不作为文件报价" if any(r.get("manual_total") for r in pricing.values()) else "")),
        "credentials": ({"pricing"}, {f["bidder_id"] for f in bid_files if f["file_id"] in cert_files | sign_files},
                        "已识读的有效期和已定位的签章格式页；印章与签字由人工核对"),
        "comparison": ({"clues", "pricing", "similar"}, compared, CLUE_SCOPE),
    }
    checks = []
    for key, title in CHECKS.items():
        if key == "comparison" and comparison is not None:
            checks.append(comparison)
            continue
        required, bidders, basis = scope[key]
        found = [e["id"] for e in entries if e["check"] == key and not e["dismissed"]]
        excluded = [e["id"] for e in entries if e["check"] == key and e["dismissed"]]
        manual = [a for a in actions if a.get("check") == key]
        done = required <= steps
        if state in ("checking", "not_started", "check_failed", "coverage_unknown"):
            status = state
        elif not done:
            status = "coverage_unknown"
        elif found:
            status = "findings"
        elif not bidders:
            status = "insufficient"
            if key == "comparison":
                basis = f"仅 {len(text_bidders)} 家材料解析成功，跨投标人比对未执行"
            elif key == "requirements":
                basis = "本次没有可核对的关键条款响应" if key_requirements else "本次没有启用的关键条款"
            elif key == "pricing":
                basis = "本次材料未提供可核对的报价"
            else:
                basis = "本次未识读到证书有效期或定位到签章格式页"
        elif manual:
            status = "manual"
        else:
            status = "clear"
        check = {"key": key, "title": title, "state": status, "basis": basis,
                 "bidder_count": len(bidders) if done and counts is not None else None,
                 "finding_ids": found, "dismissed_ids": excluded, "manual_count": len(manual)}
        if key == "comparison":
            check["file_count"] = len(compare_files) if done and counts is not None else None
            check["scope"] = "project"
            if done and counts is not None:
                check["property_file_count"] = sum(f["file_id"] in compare_files and f["properties"] for f in bid_files)
                check["image_file_count"] = sum(f["file_id"] in compare_files and f["images"] for f in bid_files)
        else:
            check["scope"] = "selected_materials"
            check["input_file_count"] = sum(f["text"] for f in bid_files) if done and not scope_unknown else None
        if key == "pricing" and done and not scope_unknown:
            check["itemized_bidder_count"] = sum(row.get("table") is not None for row in pricing.values())
            check["opening_price_bidder_count"] = sum(bool(row.get("manual_total")) for row in pricing.values())
        if key == "credentials" and counts is not None:
            check["certificate_file_count"] = len(cert_files)
            check["signing_file_count"] = len(sign_files)
        if key == "requirements" and done and not scope_unknown:
            check["requirement_count"] = len(key_requirements)
            check["checked_response_count"] = sum(str(c["requirement_id"]) in key_requirements
                                                  and c["verdict"] in ("yes", "no") and c["cite"] != "unverified"
                                                  for c in cells)
        if not found and excluded:
            check["excluded_count"] = len(excluded)
        checks.append(check)
    pending = [e for e in entries if not e["dismissed"]]
    dismissed = [e for e in entries if e["dismissed"]]
    out = {"state": state, "counts": counts, "checks": checks, "manual_actions": actions,
           "finding_count": len(pending), "first_finding_id": pending[0]["id"] if pending else None,
           "next_action": ("查看待核实事项的原件证据" if pending else actions[0]["text"] if actions else
                           "查看检查范围和未覆盖项目" if state in ("complete", "coverage_unknown") else None)}
    if not pending and dismissed:
        out["excluded_count"] = len(dismissed)
    return out


def add_scope(view, snapshot, files, *, stage, baseline):
    """页面和 Word 共用同次提交的覆盖范围。人工决定和模型补查从当前结果读取。"""
    conclusion = view["conclusion"]
    published = stage == "checked"
    ocr = view["ocr_result"]
    state = {
        "failed": "ocr_recheck_failed", "scanning": "scanning", "updating": "updating", "expired": "expired",
    }.get(ocr["state"], "complete" if snapshot is not None else "coverage_unknown")
    if not published:
        state = "checking" if view["state"] == "running" else "check_failed" if view["state"] == "failed" else "not_started"
    snapshot = snapshot if published else None
    materials = snapshot or []
    positions = {fid: f.original_name for fid, f in files.items()}
    by_name = defaultdict(list)
    for fid, f in files.items():
        by_name[str(f.bidder_id), f.original_name].append(fid)
    names = {key: ids[0] for key, ids in by_name.items() if len(ids) == 1}
    items = {str(i["id"]): i for i in view["items"]}
    cases = {c["id"]: c for c in conclusion["cases"]}
    requirements = {str(r["id"]): r for r in view["requirements"] if r["group"] in KEY_CLAUSES}
    price_result = (view["pricing"] or {}) if published else {}
    patterns = {(p["a"], p["b"], p["label"]): p["pattern_places"] for p in price_result.get("pairs", [])
                if "pattern_places" in p}
    entries = []
    if published:
        for level in ("severe", "hint", "dismissed"):
            for entry in conclusion[level]:
                item = items.get(entry["item_id"], {})
                check = _check_for(entry, item, requirements)
                kind = "clue" if check == "comparison" else "compliance" if check else "other"
                fact = entry | {"check": check, "kind": kind, "dismissed": level == "dismissed"}
                if entry["id"].startswith("sign:"):
                    fact["source"] = "manual"
                if check == "comparison":
                    if case := cases.get(entry["case_id"]):
                        rows = []
                        for link in case["evidence"]:
                            evidence = items[link["item_id"]]
                            rows.extend(_clue_facts(evidence, names, positions, patterns, [evidence["rows"][link["row"]]], case["bidder_ids"]))
                        fact.update(priority=case["priority"], next_action=case["next_action"])
                    else:
                        rows = _clue_facts(item, names, positions, patterns)
                        fact.update(priority="reference", next_action=_ACTIONS.get(item["type"], "请核对原件。"))
                    fact.update(evidence=rows, article=None, title=rows[0]["title"] if rows else entry["title"])
                entries.append(fact)
    pricing = price_result.get("bidders", {})
    signing = view["signing"] if published else []
    cells = view["cells"] if published else []
    steps = set(view["steps"]) if published else set()
    actions = _manual_actions(materials, signing, cells, requirements, pricing, finished=published)
    project = _scope_summary(materials, entries, actions, cells, signing, pricing, requirements, steps, state)
    if snapshot is None:
        project["counts"] = None
        for check in project["checks"]:
            check["bidder_count"] = None
            if "file_count" in check:
                check["file_count"] = None
    comparison = project["checks"][-1]
    comparison_status = _collusion(view, conclusion, len(conclusion["bidders"]), snapshot)
    conclusion["collusion"] = comparison_status
    if comparison["state"] == "clear" and comparison_status["coverage"] != "complete":
        comparison["state"] = "insufficient" if comparison_status["coverage"] == "partial" else "coverage_unknown"
        comparison["basis"] = comparison_status["text"]
    if published and "pricing" in steps:
        comparison["total_quote_bidder_count"] = (price_result.get("compare") or {}).get("n", 0)
        comparison["aligned_quote_pairs"] = sum(bool(p["aligned"]) for p in price_result.get("pairs", []))
    comparison["baseline_removed"] = (
        {k: baseline[k] for k in ("images", "sentences") if baseline and k in baseline} if (view["compared"] or 0) >= 2 and published else {})
    if ocr["note"]:
        project["coverage_note"] = ocr["note"]
    if ocr["included"] and published:
        docs = [f for f in materials if f["bidder_id"] and f["ext"] == "docx"]
        if not docs:
            project["scans"] = ocr["included"]
        elif all("image_attempts" in f for f in docs):
            # 旧快照无法拆分时不把混合总数称为扫描页。
            attempts = sum(f["image_attempts"] for f in docs)
            pending = sum(len(f.get("ocr_pending", [])) for f in docs)
            total = ocr["included"]["total"] - attempts - pending
            if total:
                project["scans"] = {"done": ocr["included"]["done"] - attempts, "total": total}
    bidders = {}
    for row in conclusion["bidders"]:
        bid = row["id"]
        own = _scope_summary([f for f in materials if f["bidder_id"] == bid],
                             [e for e in entries if bid in e["bidder_ids"]],
                             [a for a in actions if a["bidder_id"] == bid],
                             [c for c in cells if str(c["bidder_id"]) == bid],
                             [p for p in signing if p["bidder_id"] == bid],
                             {bid: pricing[bid]} if bid in pricing else {}, requirements, steps,
                             state if snapshot is not None or not published else "coverage_unknown", comparison=comparison)
        bidders[bid] = own
    conclusion.update(project_summary=project, bidder_summaries=bidders, findings=entries)
