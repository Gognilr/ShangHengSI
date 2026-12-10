"""标书初审结论（V35-E-01）：严重、提示两档，页面与报告共用。

严重只收两类：否决类（★ / 否决条款不响应，本机能确定的法定否决情形：多个报价、违反明示有效期否决条款、签章页标为缺章）与串标强证据；
其余都算提示。“不是问题”记在项目结论的 dismissed 中，可撤销；条目键为 item: / cell: / case: / sign: 加标识。
"""
import re
from collections import defaultdict
from itertools import combinations

from app.bid.certificates import verified_item
from app.bid.compliance import TERM_LABELS

KEY_CLAUSES = {"veto", "substantive"}  # ★ 与否决条款
VETO_TYPES = {"multi_total", *TERM_LABELS, "performance"}
PRICE_ISSUES = {"multi_total", "sum_total", "low_price", "uppercase", "row_calc", "sum_rows", "tax_calc", "manual_total_diff", "ceiling"}
TIER = {"certain": 0, "verify": 1, "reference": 2}  # 单条串标证据的强弱
DECLARATION = "系统只指出问题并定位原件，不作否决或串通投标的认定。"
_ARTICLE = re.compile(r"（([一二三四五六])）")


def short_names(bidders):
    from app.bid.checks import display_short_names
    return display_short_names(bidders)


def clue_strength(item, row):
    """用具体证据行判定，避免把作者或软件随同文档标识一起升为确凿。"""
    kind, label = item["type"], row["label"]
    if kind == "props":
        if label in {"PDF 原始文件标识", "XMP 文档标识", "XMP 原始文档标识"}:
            return "certain", "（一）"
        return ("reference" if label.startswith("生成软件") else "verify"), "（一）"
    if kind == "contact":
        article = row.get("article")
        if label in {"银行账号", "证件号", "项目经理证号"}:
            return "certain", article or ("（六）" if label == "银行账号" else "（二）")
        return "verify", article or {"项目经理": "（三）", "地址": "（一）"}.get(label, "（二）")
    if kind == "mixed":
        return ("certain" if row.get("mixed_page") else "verify"), "（五）"
    level = row.get("level", item["level"])
    return ("verify" if level in {"strong", "medium"} else "reference"), item.get("article")


def _fact(item, row):
    kind, label = item["type"], row["label"]
    if kind == "props" and label.startswith("生成软件"):
        return label
    if kind in {"props", "contact"}:
        return f"{label}相同"
    if kind == "mixed" and row.get("mixed_page"):
        return "投标文件封面标注了另一投标人名称"
    if kind == "similar" and row.get("chars"):
        return f"相似段落约 {row['chars']} 字，共 {row['sentences']} 句"
    return item["title"]


def _cases(items, order, shorts, dismissed, baseline):
    """串通信号按投标人对归并，并查集连成案件：任一强证据即“疑似串通投标”（严重），两类以上独立中等证据为提示。"""
    pairs = defaultdict(list)
    for item in items:
        if item["kind"] != "clue" or f"item:{item['id']}" in dismissed:
            continue
        members = sorted(set(item["bidder_ids"]) & order.keys(), key=order.get)
        for row_index, row in enumerate(item["rows"]):
            strength, article = clue_strength(item, row)
            for a, b in combinations(members, 2):
                pairs[a, b].append({"item_id": str(item["id"]), "row": row_index, "type": item["type"],
                                    "tier": strength, "article": article, "fact": _fact(item, row),
                                    "bidder_ids": [a, b], "normal": item.get("normal")})

    parent = {bid: bid for bid in order}

    def root(bid):
        while parent[bid] != bid:
            parent[bid] = parent[parent[bid]]
            bid = parent[bid]
        return bid

    qualified = {}
    for pair, rows in pairs.items():
        hard = any(r["tier"] == "certain" for r in rows)
        medium = {r["type"] for r in rows if r["tier"] == "verify"}
        if hard or len(medium) >= 2:
            a, b = pair
            parent[root(b)] = root(a)
            qualified[pair] = hard

    groups = defaultdict(set)
    for a, b in qualified:
        groups[root(a)].update((a, b))
    cases = []
    for members in groups.values():
        ids = sorted(members, key=order.get)
        evidence = [r for pair, rows in pairs.items() if set(pair) <= members for r in rows]
        evidence.sort(key=lambda r: (TIER[r["tier"]], order[r["bidder_ids"][0]], order[r["bidder_ids"][1]], r["type"], r["fact"]))
        # 同一条多方证据只列一次，保留实际涉及的投标人。
        chain = {}
        for row in evidence:
            key = (row["item_id"], row["row"])
            if key in chain:
                linked = chain[key]["bidder_ids"]
                chain[key]["bidder_ids"] = sorted(set(linked + row["bidder_ids"]), key=order.get)
            else:
                chain[key] = dict(row)
        own = {p for p in qualified if set(p) <= members}
        strong = [list(p) for p in sorted(own, key=lambda p: (order[p[0]], order[p[1]])) if qualified[p]]
        known = [r for r in evidence if r["tier"] == "certain"] if strong else [r for r in evidence if r["tier"] != "reference"]
        article = "".join(f"（{a}）" for a in "一二三四五六" if any(a in _ARTICLE.findall(r["article"] or "") for r in known))
        label = "围标：" if len(ids) >= 3 else ""
        title = f"{label}{'、'.join(shorts[i] for i in ids)} 疑似串通投标"
        if article:
            title += f" · 第四十条{article}"
        cases.append({"id": "case:" + ":".join(ids), "bidder_ids": ids, "title": title, "article": article,
                      "level": "severe" if strong else "hint", "strong_pairs": strong,
                      "evidence": list(chain.values()), "normal": list(dict.fromkeys(r["normal"] for r in evidence if r["normal"])),
                      "baseline": baseline})
    return sorted(cases, key=lambda c: (c["level"] != "severe", [order[i] for i in c["bidder_ids"]]))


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


def _collusion(view, out):
    """串标比对一句话（有没有结果都显示）：{state: skipped / running / found / none, text}。"""
    compared = view.get("compared")
    if compared is None:
        return {"state": "running" if view.get("state") == "running" else "unknown",
                "text": "串标比对：正在检查。" if view.get("state") == "running" else "串标比对：历史结果未记录实际比对家数。"}
    if compared < 2 and (view.get("state") == "done" or "clues" in view.get("steps", [])):
        return {"state": "skipped", "text": "串标比对：已解析的投标人不足 2 家，未比对。"}
    if not {"clues", "pricing", "similar"} <= set(view.get("steps", [])):
        return {"state": "running", "text": "串标比对：正在比对，结果随后补上。"}
    severe = sum(e["category"] == "串通" for e in out["severe"])
    hint = sum(e["category"] in ("串通", "串标线索") for e in out["hint"])
    off = sum(e["category"] in ("串通", "串标线索") for e in out["dismissed"])
    tail = f"（另有 {off} 条已标为不是问题）" if off and not (severe or hint) else ""
    if severe or hint:
        found = "、".join(x for x in (f"{severe} 组疑似串通投标" if severe else "", f"{hint} 条提示线索" if hint else "") if x)
        return {"state": "found", "text": f"串标比对：已比对 {compared} 家，发现 {found}。"}
    return {"state": "none", "text": f"串标比对：已比对 {compared} 家（{CLUE_SCOPE}），未发现线索{tail}。"}


def build(view, bidders, *, local_only=False, model_state=None, dismissed=(), baseline=None):
    dismissed = set(dismissed)
    order = {bid: i for i, bid in enumerate(bidders)}
    shorts = short_names(bidders)
    reqs = {str(r["id"]): r for r in view["requirements"]}
    items = view["items"]
    price_data = view.get("pricing") or {}
    pricing = price_data.get("bidders", {})
    cases = _cases(items, order, shorts, dismissed, baseline or {})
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
            requirement_id=req_id if kind == "cert_expired" else None)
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
            sure = cell["source"] == "local" or (cell["cite"] != "unverified" and (item is None or item["level"] == "veto"))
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
        add(case["id"], case["bidder_ids"], case["title"], "串通", case["level"], article=case["article"], case_id=case["id"],
            places=[p for e in case["evidence"] if e["item_id"] in by_id
                    for p in _item_places(by_id[e["item_id"]], by_id[e["item_id"]]["rows"][e["row"]:e["row"] + 1])])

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
    lede = f"{len(rows)} 家投标人中，{len(serious)} 家有严重问题" if serious else f"{len(rows)} 家投标人均未发现严重问题"
    strong_cases = [c for c in cases if c["level"] == "severe" and c["id"] not in dismissed]
    if strong_cases:
        lede += f"；发现 {len(strong_cases)} 组疑似串通投标"
    # 交模型补查的 ★ / 否决条款中，本机没有结论（尚无模型判断）的家数
    have = {(str(c["requirement_id"]), str(c["bidder_id"])) for c in view["cells"]}
    lookup = sum((rid, bid) not in have for rid, r in reqs.items() if r["group"] in KEY_CLAUSES and r["method"] == "model"
                 for bid in order)
    sub = ("本项目只做本地检查，★ 与否决条款中本机未找到的不交模型补查。" if local_only else
           "模型补查进行中，结果出来后自动更新。" if model_state in ("preparing", "awaiting", "running") else
           f"★ 与否决条款中本机未找到的 {lookup} 处，可交模型补查。" if lookup and model_state != "done" else None)
    return {"lede": lede + "。", "sub": sub, "collusion": _collusion(view, out), "lookup": 0 if local_only else lookup, "bidders": rows, "cases": cases, **out}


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


def _clue_facts(item, names, positions, patterns, rows=None):
    facts = []
    for row in item["rows"] if rows is None else rows:
        tier, article = clue_strength(item, row)
        sides = {}
        for bidder, places in (row.get("places") or {}).items():
            sides[bidder] = {"places": places}
        for side in (row.get("left"), row.get("right")):
            if side:
                sides[side["bidder_id"]] = {key: side[key] for key in ("text", "places") if key in side}
        for bidder, name in (row.get("files") or {}).items():
            sides[bidder] = {"file": name, "file_id": names.get((bidder, name)), "value": row.get("value")}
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
                "bidder_ids": item["bidder_ids"], "sides": sides, "normal": item.get("normal"),
                "article": article if tier == "certain" else None}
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
        for key, action, text in (
            ("ocr_pending", "pending_scan", "扫描内容尚未进入本次检查，查看原件"),
            ("ocr_empty", "empty_scan", "扫描页未识读到文字，查看原件"),
            ("ocr_low", "low_scan_confidence", "识读置信度低，核对原件"),
        ):
            for number in f.get(key, []):
                loc = {"image": number} if f["ext"] == "docx" else {"page": number}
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
        "pricing": ({"pricing"}, quote_bidders, "已识别的总价、费率、分项表或人工录入的唱标价"),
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
                basis = "本次未识别到可核对的报价，也没有录入唱标价"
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
                            rows.extend(_clue_facts(evidence, names, positions, patterns, [evidence["rows"][link["row"]]]))
                    else:
                        rows = _clue_facts(item, names, positions, patterns)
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
    if published and "pricing" in steps:
        comparison["total_quote_bidder_count"] = (price_result.get("compare") or {}).get("n", 0)
        comparison["aligned_quote_pairs"] = sum(bool(p["aligned"]) for p in price_result.get("pairs", []))
    comparison["baseline_removed"] = (
        {k: baseline[k] for k in ("images", "sentences") if baseline and k in baseline} if (view["compared"] or 0) >= 2 and published else {})
    if ocr["note"]:
        project["coverage_note"] = ocr["note"]
    if ocr["included"] and published:
        project["scans"] = ocr["included"]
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
