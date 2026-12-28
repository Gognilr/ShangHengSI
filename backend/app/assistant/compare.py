"""模型只对齐价格代号；持久化结构不含还原价格，查看时用 Decimal 现场计算。"""
import json
import re
from decimal import Decimal, ROUND_HALF_UP, localcontext

from app.checks.amounts import _CURRENCY_TOKEN, parse_number
from app.redaction.detect import _CURRENCY
from app.redaction.restore import restore

NOTICE = "价格由本地从文件中还原计算，未发送给模型"


def _amount_currency(table, labels, row, expected):
    """金额列自身必须提供明确、未缩放且与单价一致的币种；不借单价标签推断。"""
    from app.checks.amounts import column_kind
    amount_columns = [c for c, label in labels.items() if column_kind(label) in
                      ("amount", "amount_excl", "amount_incl")]
    n = table.node(row, table.amount)
    label = labels.get(table.columns.get(table.amount), "")
    if n is None or len(amount_columns) != 1 or not expected:
        return None
    import unicodedata
    raw = label + " " + unicodedata.normalize("NFKC", n.text)
    # 不认带其它单位、口径或额外倍率的数字文本（例如“100分”）。
    naked = _CURRENCY_TOKEN.sub("", unicodedata.normalize("NFKC", n.text)).strip()
    if not re.fullmatch(r"[+-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)", naked):
        return None
    label_without_currency = _CURRENCY_TOKEN.sub("", label)
    label_without_currency = re.sub(r"[()\s]", "", label_without_currency)
    if not re.fullmatch(r"(?:不含税|含税|未税)?(?:金额|合价|总价|小计|总额|amount|total|subtotal)",
                        label_without_currency, re.I):
        return None
    if re.search(r"[百千万亿]|\b(?:thousand|million|billion)\b", raw, re.I):
        return None
    currencies = {_CURRENCY[m[0].upper()] for m in _CURRENCY_TOKEN.finditer(raw) if m[0].upper() in _CURRENCY}
    return expected if currencies == {expected} else None


def capture(db, task, files, messages):
    """只从服务器组装且实际发出的文件块获取物理行；原始值仅本次任务内存使用。"""
    from sqlalchemy import select
    from app.assistant.meeting import render
    from app.bid.pricing import _basis_columns, _detail_item, _FIELDS
    from app.checks.amounts import _scan_tables, column_kind
    from app.checks.model import CheckNode
    from app.db.models import DocNode
    from app.parsing.model import LOW_OCR_CONF
    from app.redaction.outbound import escape_document_tags
    from app.redaction.tables import table_cell
    from app.security.crypto import decrypt_text

    evidence, material, basis_ids = {}, [], {}
    for file in files:
        records = list(db.scalars(select(DocNode).where(DocNode.task_id == task.id,
                        DocNode.file_id == file.id, DocNode.part == "body").order_by(DocNode.ord)))
        raw = escape_document_tags(render(db, task, {file.id: file}, records))
        blocks = re.findall(r"【文件" + str(file.seq) + r"：[^】\n]*】<document>(.*?)</document>",
                            messages[1]["content"], re.S)
        evidence[file.seq] = []
        if blocks != [raw] or file.original_deleted_at is not None:
            continue
        material.append("<document>" + raw + "</document>")
        red = {n.loc: n.redacted_text or "" for n in records}
        nodes = [CheckNode(n.loc, decrypt_text(n.text_enc), file.seq, None, ocr_conf=n.ocr_conf)
                 for n in records if n.text_enc]
        scanned = _scan_tables(nodes, grids=[file.docx_grid] if file.docx_grid else None)
        processed = {node.loc for table in scanned for row in table.rows.values() for node in row.values()}
        for table in scanned:
            labels, cols = _basis_columns(table)
            # 与标书横表一致：有分项身份的合价清单即使缺整列单价，也属于覆盖分母。
            # 仅识别不到分项身份的非明细表不当作有效报价表。
            if not table.recognized and not cols["name"]:
                continue
            for r, cells in sorted(table.rows.items()):
                if r <= table.header or (table.total_row is not None and r >= table.total_row) or table._is_subtotal_row(r):
                    continue
                item = _detail_item(table, r, labels, cols)
                aliases = {red.get(cells[c].loc, "").strip() for c in cols["name"] + cols["code"] if c in cells}
                aliases.discard("")
                if not aliases and r not in table.data_rows:
                    continue
                # 不使用金额查行；只取当前确定表头位置中的唯一原文代号。
                values = {}
                currency = next(iter(item.key[5]), None)
                amount_currency = _amount_currency(table, labels, r, currency)
                for field, kind, prefix, number in (("unit_price", "price", "PRICE", item.price),
                                                     ("amount", table.amount, "AMT", item.amount)):
                    if field == "amount" and amount_currency is None:
                        continue
                    n = table.node(r, kind)
                    text = red.get(n.loc, "") if n else ""
                    codes = re.findall(r"\[\[" + prefix + r"_\d+\]\]", text)
                    if len(codes) == 1 and number is not None and not _CURRENCY_TOKEN.sub("", text.replace(codes[0], "")).strip():
                        values[field] = (codes[0], number)
                unit = red.get(cells[cols["unit"][0]].loc, "") if len(cols["unit"]) == 1 and cols["unit"][0] in cells else ""
                quantity = table.node(r, "qty")
                evidence[file.seq].append({"aliases": aliases, "unit": unit, "qty": red.get(quantity.loc, "") if quantity else "",
                    "source": item.node.loc, "amount_source": table.node(r, table.amount).loc if table.node(r, table.amount) else None, "basis": basis_ids.setdefault(item.key, len(basis_ids) + 1),
                    "currency": currency, "reason": ("报价表缺列，待核原件" if not table.recognized else item.reason or
                               ("金额列币种或倍率待核" if amount_currency is None else "") or
                               ("分项名称待核" if not aliases else "") or
                               ("扫描识读待核" if any(n.ocr_conf is not None and n.ocr_conf < LOW_OCR_CONF for n in cells.values()) else "")),
                    "values": values})
        # 共用算术扫描器要求单价或数量+金额；只有「品名/金额」的明细不会返回 _Table。
        # 对未进入该扫描器的物理表只确认明确表头和真实行位置，不猜测金额、数量或计价口径。
        physical = {}
        for node in nodes:
            cell = table_cell(node.loc)
            if cell and node.loc not in processed:
                table, col, r = cell
                physical.setdefault(table, {}).setdefault(r, {})[col] = node
        for rows in physical.values():
            for header, cells in sorted(rows.items()):
                if header > 10:
                    break
                names = [c for c, n in cells.items() if re.fullmatch(_FIELDS["name"], n.text.strip(), re.I)
                         or re.fullmatch(r"(?:项目|产品|设备|材料|商品|货物)名称", n.text.strip())]
                amounts = [c for c, n in cells.items() if column_kind(n.text) in ("amount", "amount_incl", "amount_excl")]
                if len(names) != 1 or len(amounts) != 1:
                    continue
                for r, detail in sorted(rows.items()):
                    if r <= header:
                        continue
                    name = detail.get(names[0])
                    amount = detail.get(amounts[0])
                    if name is None or not name.text.strip() or re.fullmatch(r"(?:合计|总计|小计|total)", name.text.strip(), re.I):
                        continue
                    if amount is None or not amount.text.strip():
                        continue
                    aliases = {red.get(name.loc, "").strip()} - {""}
                    evidence[file.seq].append({"aliases": aliases, "unit": "", "qty": "",
                        "source": amount.loc, "amount_source": amount.loc, "basis": None, "currency": None,
                        "reason": "没有单价与数量的金额明细，待核原件", "values": {}})
                break
    return evidence, tuple(material)


def accepted_mapping(db, task, call_id, file_ids):
    from sqlalchemy import select
    from app.db.models import LlmCall, TaskFile
    from app.redaction.engine import snapshot_map
    if type(call_id) is not int or not file_ids:
        return {}
    selected = {str(f.id) for f in db.scalars(select(TaskFile).where(
        TaskFile.task_id == task.id, TaskFile.original_deleted_at.is_(None)))}
    if not set(file_ids) <= selected:
        return {}
    call = db.scalar(select(LlmCall).where(
        LlmCall.id == call_id, LlmCall.task_id == task.id, LlmCall.user_id == task.owner_id,
        LlmCall.purpose == "assist", LlmCall.status == "sent", LlmCall.body_cleared_at.is_(None)))
    if call is None or not call.restore_enc:
        return {}
    from app.security.crypto import DecryptionError
    try:
        return snapshot_map(call.restore_enc, {})
    except (DecryptionError, ValueError, TypeError, AttributeError):
        return {}


def normalize(payload, mapping: dict[str, str], file_seqs: list[int], *, evidence=None) -> dict:
    data = json.loads(payload) if isinstance(payload, str) else payload
    if not isinstance(data, dict) or not isinstance(data.get("suppliers"), list) or not isinstance(data.get("rows"), list):
        raise ValueError("报价结构不正确")
    selected = set(file_seqs)
    suppliers, seen = [], set()

    def file_number(item):
        number = item.get("file") if isinstance(item, dict) else None
        if type(number) is not int or number not in selected:
            raise ValueError("报价文件不正确")
        return number

    def text(value):
        return value if isinstance(value, str) else ""

    def code(value, prefix):
        return value if isinstance(value, str) and re.fullmatch(r"\[\[" + prefix + r"_\d+\]\]", value) and value in mapping else None

    for supplier in data["suppliers"]:
        seq = file_number(supplier)
        if seq in seen:
            raise ValueError("报价文件重复")
        seen.add(seq)
        name = supplier.get("name")
        if not isinstance(name, str) or name not in mapping or not re.fullmatch(r"\[\[(?:OUR|ORG_\d+)\]\]", name):
            name = f"文件 {seq}"
        currency = text(supplier.get("currency")).upper()
        suppliers.append({"file": seq, "name": name, "currency": currency if currency in set(_CURRENCY.values()) else None,
                          "terms": text(supplier.get("terms"))})
    if seen != selected or not data["rows"]:
        raise ValueError("报价文件或项目缺失")
    from collections import Counter, defaultdict
    by_item = defaultdict(list)
    for seq, entries in (evidence or {}).items():
        for entry in entries:
            for alias in entry["aliases"]:
                by_item[seq, alias, entry["unit"]].append(entry)
    rows, used = [], Counter()
    for row in data["rows"]:
        if not isinstance(row, dict) or not isinstance(row.get("quotes"), list):
            raise ValueError("报价行不正确")
        quotes, seen = [], set()
        for quote in row["quotes"]:
            seq = file_number(quote)
            if seq in seen:
                raise ValueError("报价单元格重复")
            seen.add(seq)
            entries = by_item[seq, text(row.get("item")).strip(), text(row.get("unit")).strip()]
            entry = entries[0] if len(entries) == 1 else {}
            loc = entry.get("source")
            values = {}
            for field, prefix in (("unit_price", "PRICE"), ("amount", "AMT")):
                proposed = code(quote.get(field), prefix)
                pair = entry.get("values", {}).get(field)
                if (proposed and pair and pair[0] == proposed and parse_number(mapping[proposed]) == pair[1]
                        and not entry.get("reason")):
                    values[field] = proposed
            if loc:
                used[seq, loc] += 1
            quotes.append({"file": seq, "qty": entry.get("qty", ""), "unit_price": values.get("unit_price"),
                           "amount": values.get("amount"), "source": loc, "amount_source": entry.get("amount_source"), "basis": entry.get("basis"),
                           "currency": entry.get("currency"), "verified": bool(loc and len(values) == 2)})
        rows.append({"item": text(row.get("item")), "unit": text(row.get("unit")), "quotes": quotes})
    for row in rows:
        for quote in row["quotes"]:
            if used[quote["file"], quote["source"]] != 1:
                quote["verified"] = False
    covered = {str(seq): bool(entries) and all(used[seq, e["source"]] == 1 for e in entries)
               for seq, entries in (evidence or {}).items()}
    # 模型漏答的原件行仍逐行列出来源与待核状态。不能用回补的占位行修饰覆盖率。
    labels = {row["item"] for row in rows}
    for seq, entries in sorted((evidence or {}).items()):
        for entry in entries:
            if used[seq, entry["source"]] != 0:
                continue
            aliases = sorted(entry["aliases"])
            label = aliases[0] if aliases else "未识别分项"
            if label in labels:
                label += "（未核对原件行：" + entry["source"] + "）"
            labels.add(label)
            rows.append({"item": label, "unit": entry["unit"],
                         "quotes": [{"file": seq, "qty": entry.get("qty", ""), "unit_price": None,
                                     "amount": None, "source": entry["source"], "amount_source": entry.get("amount_source"), "basis": entry.get("basis"),
                                     "currency": entry.get("currency"), "verified": False}]})
    # 模型的公司名和结论不能替代文件身份；显示文件编号。
    for supplier in suppliers:
        supplier.update(name=f"文件 {supplier['file']}", terms="")
    return {"suppliers": suppliers, "rows": rows, "notes": "", "covered": covered, "provenance": 1}


def _money(code, mapping, fallback):
    if code not in mapping:
        return None, None
    value = mapping[code]
    parsed = parse_number(value)
    token = _CURRENCY_TOKEN.search(value)
    currency = _CURRENCY.get(token.group().upper()) if token else fallback
    return parsed, currency


def calculate(data: dict, mapping: dict[str, str]) -> dict:
    suppliers = {s["file"]: s for s in data["suppliers"]}
    totals = {seq: {"amount": Decimal(0), "currency": None, "status": "完整"} for seq in suppliers}
    rows = []
    for row in data["rows"]:
        quotes, present, groups = [], set(), {}
        for source in row["quotes"]:
            seq = source["file"]
            present.add(seq)
            proven = data.get("provenance") == 1 and source.get("verified") and source.get("source")
            fallback = source.get("currency")
            price, currency = _money(source["unit_price"], mapping, fallback) if proven else (None, None)
            amount, amount_currency = _money(source["amount"], mapping, fallback) if proven else (None, None)
            valid = price is not None and amount is not None and currency is not None and currency == amount_currency == fallback
            quote = {"file": seq, "source": source.get("source"), "amount_source": source.get("amount_source"), "qty": restore(source["qty"], mapping), "unit_price": price if valid else None, "amount": amount if valid else None,
                     "currency": currency, "difference_pct": None, "status": "可核对" if valid else "无法核对"}
            quotes.append(quote)
            total = totals[seq]
            if valid:
                groups.setdefault(currency, []).append(quote)
                if total["currency"] not in (None, amount_currency):
                    total["status"] = "不完整"
                total["currency"] = amount_currency
                with localcontext() as ctx:
                    ctx.prec = max(28, max(total["amount"].adjusted(), amount.adjusted()) -
                                   min(total["amount"].as_tuple().exponent, amount.as_tuple().exponent) + 4)
                    total["amount"] += amount
            else:
                total["status"] = "不完整"
        for missing in set(suppliers) - present:
            totals[missing]["status"] = "不完整"
        minimum_files = []
        complete = (len(suppliers) >= 2 and len({q.get("basis") for q in row["quotes"]}) == 1
                    and present == set(suppliers) and all(q["status"] == "可核对" for q in quotes))
        for currency, group in groups.items():
            minimum = min(q["unit_price"] for q in group)
            if len(groups) == 1 and complete:
                minimum_files = [q["file"] for q in group if q["unit_price"] == minimum]
            if minimum != 0 and len(group) >= 2 and complete:
                for quote in group:
                    price = quote["unit_price"]
                    with localcontext() as ctx:
                        ctx.prec = max(28, len(price.as_tuple().digits) + len(minimum.as_tuple().digits) +
                                       abs(price.adjusted() - minimum.adjusted()) + 8)
                        quote["difference_pct"] = ((price - minimum) / minimum * Decimal(100)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        rows.append({"item": restore(row["item"], mapping), "unit": restore(row["unit"], mapping), "quotes": quotes,
                     "minimum_files": minimum_files, "status": "币种不同" if len(groups) > 1 else "可核对" if complete else "部分无法核对"})
    for seq, total in totals.items():
        if not data.get("covered", {}).get(str(seq)):
            total["status"] = "不完整"
        if total["status"] == "不完整":
            total["amount"] = None
    return {"notice": NOTICE, "suppliers": [{**s, "name": restore(s["name"], mapping), "terms": restore(s["terms"], mapping)}
                                          for s in suppliers.values()],
            "rows": rows, "totals": totals, "notes": "仅对来源及同口径已核实的项目计算差额；其余待人工核对。"}
