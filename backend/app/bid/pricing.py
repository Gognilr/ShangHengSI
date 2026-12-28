"""报价表、投标总价与报价规律（bid.md 3.1，第四十条（四））。全部用 Decimal（ROUND_HALF_UP），不记录金额日志。

报价表识别复用审核的 L-01、L-02（app.checks.amounts）；投标总价取“投标总价 / 投标报价”等标签后的小写金额。
分项按有证据的身份与计价口径对齐，两两计算单价比值的变异系数、差额与尾数习惯。
各家总价另做比较（V34Q-27）：最高 / 最低 / 平均、比最低价高、偏离平均、异常低价提示与总价等差 / 等比线索；
只有唯一总价、币种一致的投标人参加比较。投标人仍按录入顺序排列，不提供按价格排序。
"""
import re
import unicodedata
from collections import Counter
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP, localcontext
from itertools import combinations
from typing import NamedTuple

from openpyxl.utils.cell import column_index_from_string

from app.checks.amounts import _CURRENCY_TOKEN, _check_table, _scan_tables
from app.checks.numbers import CENT, money, parse_number, parse_rate, rounded
from app.redaction.detect import _CURRENCY, find_amounts
from app.redaction.tables import table_cell

MIN_ITEMS = 5
CV_STRONG = Decimal("0.005")  # 比值的变异系数 < 0.5%
# 以下三个阈值待 V34-B-08 用真实标书校准
LOW_PRICE = Decimal("0.20")          # 低于其余各家平均 20% 以上：异常低价提示（参照第五十一条（五）低于成本）
TOTAL_DIFF_TOL = Decimal("1")        # 总价等差：相邻差额之差不超过 1 元
TOTAL_RATIO_TOL = Decimal("0.00005")  # 总价等比：相邻比值之差不超过 0.00005
_UPPER = re.compile(r"[零壹贰叁肆伍陆柒捌玖拾佰仟]")
_TOTAL_LABEL = re.compile(r"(?<!不含税)(?<!分项)(?:投标报价总金额|投标总报价|投标总价|投标报价|报价总额|报价合计|总报价|总投标价|总计报价|投标价格|投标金额)")
_QUOTE_HEADING = re.compile(r"投标函|投标书|(?:开标|投标)一览表|报价(?:文件|单|表|章节)")
_SERVICE_LABEL = re.compile(r"报价(?!单位|人|有效|咨询|要求|文件|表|单)|小写|评价费(?:用)?|服务费|合同价|项目费用|费用报价|总价|合计|￥|¥")
_NOT_TOTAL = re.compile(r"最高限价|控制价|保证金|不含税|分项|单价|历史合同|业绩合同")
_BARE_MONEY = re.compile(r"^[\s:：()（）]*(?:小写[\s:：()（）]*)?([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)(万?元|万)?[\s。；;()（）]*$")
_STRIP = re.compile(r"[\W_]+")
_SUB_LIST = re.compile(r"(?:不)?含在(?:投标)?总价内|单独报价|(?:备品备件|备件|专用工具|工具)(?:价格)?清单")
_MOTOR_SCOPE = re.compile(r"([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\s*元\s*[（(](不?含电机)(?:价格|价)?[）)]")
RATE_LABELS = {"rate": "投标费率", "discount": "投标下浮率"}
RATE_LIMIT_LABELS = {"rate": "最高费率", "discount": "最低下浮率"}
_QUOTE_RATE = {"rate": r"(?<![税浮折利汇])费率", "discount": r"下浮率"}
_PERCENT = r"(\d{1,3}(?:\.\d{1,8})?)\s*%(?![\d%]|\s*(?:[-~～—–至]|或)\s*\d)"
_TAX_LABEL = r"(?:投标)?(?:总报价|报价|总金额|金额|总价|合计|价款|价)"
_TAX_FIELD = re.compile(rf"(?<!不)不?含(?:增值)?税(?:的)?{_TAX_LABEL}|{_TAX_LABEL}\s*\(不?含(?:增值)?税\)|(?:增值)?税率")
_TAX_AMOUNT = re.compile(r"\s*[:=为]?\s*(?:人民币|美元|欧元|港币|港元|CNY|USD|EUR|HKD|[¥￥])?\s*([\d,]+(?:\.\d+)?)\s*(万元|元)?\s*")


def rate_text(value):
    return f"{_trim(value)}%"


def rate_value(text):
    """关键参数使用百分数，2 或 2% 均表示 2%。"""
    match = re.fullmatch(r"(\d{1,3}(?:\.\d{1,8})?)\s*%?", unicodedata.normalize("NFKC", text).strip())
    return Decimal(match[1]) if match and Decimal(match[1]) <= 100 else None


def _quote_fields(nodes):
    """物理表格按文件隔离，同行用途由调用方确认。"""
    tables = {}
    for n in nodes:
        if cell := table_cell(n.loc):
            table, col, row = cell
            tables.setdefault((n.file_seq, table), {}).setdefault(row, {})[_column_index(col)] = n
    return tables


def labelled_rates(nodes, mode):
    """只取明确的投标费率 / 下浮率。表头可注明 %，文字须带 %。"""
    label = _QUOTE_RATE[mode]
    explicit = re.compile(rf"(?:投标报价|投标|报价|综合|统一)\s*\(?\s*{label}\s*\)?|{label}\s*报价")
    bare = rf"{label}(?:\s*\(%\))?"
    fields = re.compile(rf"(?:(?:{explicit.pattern})(?:\s*\(%\))?|{bare})")
    found = []

    def add(text, node, percent_required=True):
        if percent_required and not text.strip().endswith("%"):
            return
        if (value := rate_value(text)) is not None:
            found.append((value, None, node))

    for n in nodes:
        text = unicodedata.normalize("NFKC", n.text)
        if re.search(r"最高|最低|不得|不[高低]于|至少|限价|控制价|历史合同|业绩合同", text):
            continue
        pattern = fields.pattern if table_cell(n.loc) or re.match(rf"^\s*{bare}\s*[:=为]", text) else explicit.pattern
        for match in re.finditer(rf"(?:{pattern})\s*[:=为]?\s*{_PERCENT}", text):
            add(match[1] + "%", n)
        # “投标报价：下浮 8%”。
        if mode == "discount" and (match := re.search(rf"(?:投标报价|投标费率)\s*[:=为]?\s*下浮\s*{_PERCENT}", text)):
            add(match[1] + "%", n)
    for rows in _quote_fields(nodes).values():
        for row, cells in rows.items():
            for col, n in cells.items():
                text = unicodedata.normalize("NFKC", n.text).strip(" ：:")
                if not fields.fullmatch(text):
                    continue
                right = next((cells[c] for c in sorted(cells) if c > col), None)
                if right and rate_value(right.text) is not None:
                    add(unicodedata.normalize("NFKC", right.text), right, "(%)" not in text)
                elif below := rows.get(row + 1, {}).get(col):
                    add(unicodedata.normalize("NFKC", below.text), below, "(%)" not in text)
    return found


def _tax_quotes(nodes):
    """配套总价来自同一段、同一表：并排字段、同一合计行或三行标签值。"""
    candidates = [n for n in nodes if "税" in n.text]
    if not any("不含税" in n.text or "不含增值税" in n.text for n in candidates):
        return

    def key(m):
        return "rate" if "税率" in m[0] else "net" if "不含" in m[0] else "gross"

    def value(k, raw, label):
        raw = unicodedata.normalize("NFKC", raw).strip(" ：:，,；;。")
        if k == "rate":
            rate = parse_rate(raw + "%" if label.endswith("%") and not raw.endswith("%") else raw)
            return (rate, None) if rate is not None and rate <= 1 else None
        if not (m := _TAX_AMOUNT.fullmatch(raw)) or not re.fullmatch(r"\d+(?:,\d{3})*(?:\.\d+)?", m[1]):
            return None
        token = _CURRENCY_TOKEN.search(raw) or _CURRENCY_TOKEN.search(label)
        currency = _CURRENCY.get(token[0].upper()) if token else None
        return Decimal(m[1].replace(",", "")) * (10000 if "万元" in (m[2] or label) else 1), currency

    def add(fields, k, raw, label, n):
        if parsed := value(k, raw, label):
            fields.setdefault(k, []).append((*parsed, n))

    groups = []
    table_ids = set()
    for n in candidates:
        if cell := table_cell(n.loc):
            table_ids.add((n.file_seq, cell[0]))
            continue  # 表格只在后面按行匹配，避免同一单元格被核对两次
        text = unicodedata.normalize("NFKC", n.text)
        if re.search(r"最高限价|控制价|历史合同|业绩合同", text):
            continue
        fields = {}
        matches = list(_TAX_FIELD.finditer(text))
        for i, m in enumerate(matches):
            raw = text[m.end():matches[i + 1].start() if i + 1 < len(matches) else len(text)]
            add(fields, key(m), raw, m[0], n)
        if fields:
            groups.append((fields, True))
    for (seq, table), rows in (_quote_fields(nodes).items() if table_ids else ()):
        if (seq, table) not in table_ids:
            continue
        vertical = {}
        for row, cells in sorted(rows.items()):
            horizontal, columns = {}, {}
            for col, n in cells.items():
                text = unicodedata.normalize("NFKC", n.text).strip()
                m = _TAX_FIELD.match(text)
                if not m:
                    continue
                k = key(m)
                raw = text[m.end():].strip(" :：")
                unit = re.match(r"\((万元|元|%|人民币|美元|欧元|港币|CNY|USD|EUR|HKD)\)", raw)
                label = m[0] + (unit[1] if unit else "")
                raw = raw[unit.end():].strip(" :：") if unit else raw
                if raw:
                    add(horizontal, k, raw, label, n)
                else:
                    columns[col] = (k, label)
                    if right := next((cells[c] for c in sorted(cells) if c > col), None):
                        add(horizontal, k, right.text, label, right)
            if horizontal:
                groups.append((horizontal, True))
            if horizontal:
                for k, vals in horizontal.items():
                    vertical.setdefault(k, []).extend(vals)
            if len({k for k, _ in columns.values()}) == 3:
                for after in sorted(r for r in rows if r > row):
                    detail = rows[after]
                    is_total = any(re.match(r"^(?:投标)?(?:总[价计额]|合计|价税合计)", n.text.strip()) for n in detail.values())
                    fields = {}
                    for col, (k, label) in columns.items():
                        if n := detail.get(col):
                            add(fields, k, n.text, label, n)
                    if fields:
                        groups.append((fields, is_total or len(rows) == 2))
        if vertical:
            groups.append((vertical, True))

    seen = set()
    for fields, total in groups:
        if any(len(fields.get(k, ())) != 1 for k in ("net", "rate", "gross")):
            continue
        net, rate, gross = (fields[k][0] for k in ("net", "rate", "gross"))
        if net[1] and gross[1] and net[1] != gross[1]:
            continue
        identity = tuple((v, n.file_seq, n.loc) for v, _, n in (net, rate, gross))
        if identity in seen:
            continue
        seen.add(identity)
        with localcontext() as ctx:
            ctx.prec = max(34, len(net[0].as_tuple().digits) + len(rate[0].as_tuple().digits) + 4)
            expected = rounded(net[0] * (1 + rate[0]))
        yield (net, rate, gross, expected), total


def _motor_totals(text):
    """同一合计格明确并列含 / 不含电机价格时，保留两种口径。"""
    found = [(Decimal(m[1].replace(',', '')), m[2]) for m in _MOTOR_SCOPE.finditer(text)]
    return found if {scope for _, scope in found} == {'含电机', '不含电机'} else []


def _column_index(col):
    return int(col) if col.isdecimal() else column_index_from_string(col)


def _grid_row_spans(grids):
    """从 version=1 网格提取 {(table_loc, col_int, row_int): row_span}。"""
    spans = {}
    for grid in grids or ():
        if not isinstance(grid, dict) or grid.get("version") != 1:
            continue
        for tbl in grid.get("tables") or ():
            tloc = tbl.get("loc") if isinstance(tbl, dict) else None
            if not tloc:
                continue
            for r_obj in tbl.get("rows") or ():
                for c_obj in r_obj.get("cells") or ():
                    if not c_obj.get("merge_master_loc"):
                        rs = max(1, int(c_obj.get("row_span", 1)))
                        if rs > 1:
                            spans[(tloc, int(c_obj["column"]), int(c_obj["row"]))] = rs
    return spans


def labelled_totals(nodes, *, grids=None):
    """[(值, 币种, node)]：总价标签、报价页的服务费，支持表头同列与同页相邻节点。

    宽泛标签仅用于有报价标题的页（无页码的 Word 用最近标题）；优先小写，无小写时取大写。
    不把历史合同中的金额或不含税价当作本次报价，多个报价仍保留供人工核对。
    """
    out, column_hits, summarized = [], set(), set()
    cells = {}
    row_spans = _grid_row_spans(grids)
    quote_pages = set()
    # 扫描件的页眉（“××项目计量泵商务报价单”每页都有）不能让每一页都算报价页（V34-B-08c）
    heads = Counter()
    for n in nodes:
        if getattr(n, 'page', None) is not None and len(n.text) < 160:
            heads[(n.file_seq, _STRIP.sub('', n.text))] += 1
    sub_list = set()  # 备品备件、专用工具等分项清单所在页：表中“合计”是清单小计，不是投标总价
    for n in nodes:
        cell = table_cell(n.loc)
        if cell:
            cells[(n.file_seq, *cell)] = n
        if getattr(n, 'page', None) is not None and _SUB_LIST.search(n.text):
            sub_list.add((n.file_seq, n.page))
        if (len(n.text) < 160 and _QUOTE_HEADING.search(n.text) and not re.search(r"\.{3}|…|目录|分项|备品备件", n.text)
                and heads[(n.file_seq, _STRIP.sub('', n.text))] < 3):
            quote_pages.add((n.file_seq, getattr(n, 'page', None)))

    def amount(text, label, bare=False):
        text = unicodedata.normalize('NFKC', text)
        # 前置“人民币”被 OCR 拆开时恢复；不连接不同数字。
        text = re.sub(r'人\s*民\s*币', '人民币', text)
        text = re.sub(r'(?<=[零壹贰叁肆伍陆柒捌玖拾佰仟万亿])[_\s]+(?=[零壹贰叁肆伍陆柒捌玖拾佰仟万亿元圆整])', '', text)
        inherited_wan = '万元' in label and not re.search(r'\d|[壹贰叁肆伍陆柒捌玖]', label)
        match_currency = _CURRENCY_TOKEN.search(label)
        inherited_currency = _CURRENCY.get(match_currency.group().upper()) if match_currency else None
        hits = find_amounts(text)
        lower = [h for h in hits if h.value is not None and not _UPPER.search(text[h.start:h.end])]
        found = lower or [h for h in hits if h.value is not None]
        if found:
            h = found[0]
            # 单位只写在表头时继承；数值自身有单位时以自身为准。
            scale = 10000 if inherited_wan and h.currency is None and not re.search(r'万?元|万圆', text) else 1
            return h.value * scale, h.currency or inherited_currency
        match = _BARE_MONEY.fullmatch(text) if bare else None
        if match:
            scale = 10000 if '万' in (match[2] or '') or inherited_wan else 1
            unit = match[2]
            return Decimal(match[1].replace(',', '')) * scale, _CURRENCY.get(unit, inherited_currency)
        return None

    section = None
    for i, n in enumerate(nodes):
        text = unicodedata.normalize('NFKC', n.text)
        if i == 0 or nodes[i - 1].file_seq != n.file_seq:
            section = None
        if getattr(n, 'kind', '') == 'heading':
            section = bool(_QUOTE_HEADING.search(text))
        in_quote = (n.file_seq, getattr(n, 'page', None)) in quote_pages if getattr(n, 'page', None) is not None else section
        if re.match(r'^\s*(?:投标)?总价\s*[:：]', text) and (scoped := _motor_totals(text)):
            out.extend((v, 'CNY', n) for v, _scope in scoped)
            if cell := table_cell(n.loc):
                summarized.add((n.file_seq, cell[0]))
            continue
        matches = list(_TOTAL_LABEL.finditer(text))
        if in_quote:
            matches += [m for m in _SERVICE_LABEL.finditer(text)
                        if not any(s.start() <= m.start() < s.end() for s in matches)]
        for m in sorted(matches, key=lambda m: m.start()):
            if _NOT_TOTAL.search(text[max(0, m.start() - 6):m.end()]):
                continue
            if m.group() == '合计' and (text[:m.start()].strip(' :()') or (n.file_seq, getattr(n, 'page', None)) in sub_list):
                continue
            tail = text[m.end():]
            # “报价含…税费”“总价的百分比”等说明不作为总价标签。
            if re.match(r'\s*(?:含配套|有效|的|=)', tail):
                continue
            tail = re.split(r'不含税|保证金|最高限价', tail, maxsplit=1)[0]
            unit_label = re.match(r"\s*\(([^)]{1,20})\)", tail)
            label = text[:m.end()] + (unit_label[1] if unit_label else "")
            value_text = tail[unit_label.end():] if unit_label and (
                _CURRENCY_TOKEN.search(unit_label[1]) or unit_label[1] in ("万元", "小写")
            ) else tail
            found = amount(value_text[:100], label, bare=True)
            target = n
            cell = table_cell(n.loc)
            if found is None and cell and not _CURRENCY_TOKEN.sub("", value_text).strip(' :()万元人民币含增值税小写'):
                table, col, row = cell
                # 单独标签格优先同行右侧；列标题则取下一行同列（含纵跨表头行）。
                current_col = _column_index(col)
                right = sorted(((_column_index(k[2]), v) for k, v in cells.items()
                                if k[0] == n.file_seq and k[1] == table and k[3] == row and _column_index(k[2]) > current_col),
                               key=lambda pair: pair[0])
                candidates = []
                if right:
                    candidates.append(right[0][1])
                    # 紧邻右格若仅为币种/单位/小写修饰格（如“元”“小写”），再看下一右格
                    first_clean = _CURRENCY_TOKEN.sub("", unicodedata.normalize("NFKC", right[0][1].text)).strip(" :()万元人民币含增值税小写")
                    if not first_clean and len(right) > 1:
                        candidates.append(right[1][1])
                rs = row_spans.get((table, current_col, row), 1)
                below = cells.get((n.file_seq, table, col, row + rs)) or (
                    cells.get((n.file_seq, table, col, row + 1)) if rs > 1 else None
                )
                if below:
                    candidates.append(below)
                for candidate in candidates:
                    found = amount(candidate.text, text, bare=True)
                    if found:
                        target = candidate
                        if candidate is below:
                            column_hits.add(id(candidate))
                        break
            if found is None and not cell and i + 1 < len(nodes):
                nxt = nodes[i + 1]
                if (nxt.file_seq == n.file_seq and getattr(nxt, 'page', None) == getattr(n, 'page', None)
                        and not table_cell(nxt.loc) and not _NOT_TOTAL.search(tail)):
                    found = amount((value_text + '\n' + nxt.text)[:140], label, bare=True)
                    target = nxt
            if found:
                out.append((*found, target))
                if cell and id(target) not in column_hits:
                    summarized.add((n.file_seq, cell[0]))
    # 表中已有明确合计行时，列标题下第一项的“总价”属于分项金额。
    return [(v, c, n) for v, c, n in out
            if not (id(n) in column_hits and (n.file_seq, table_cell(n.loc)[0]) in summarized)]


def separate_quote_scopes(nodes, totals):
    """只有明确标题或含电机说明能区分报价口径时，才不按重复总价处理；不猜测合计。"""
    def scope(text, extra=False):
        """extra：只在总价自身的标签里认备件、运输等附加范围；页标题里这类词多是普通小节，不用来分页。"""
        label = re.search(r'表[一二三四五六七八九十](?=[：:、\s）)]|$)', text)
        if label:
            return label[0]
        found = []
        # 分包、标段与单列报价的附加范围（问题 11）：范围不同的总价不是“两个报价”；与原有口径组合成一个标签
        if lot := re.search(r'第?[一二三四五六七八九十\d]{1,2}(?:包|标段|分标)|[A-Z]包|包[件号]?[一二三四五六七八九十\d]{1,2}(?!装)', text):
            found.append(re.sub(r'^第', '', lot[0]))
        if re.search(r'泵头|泵体', text):
            found.append('泵头')
        elif '电机' in text:
            found.append('电机')
        elif part := re.search(r'主机|辅机', text):
            found.append(part[0])
        if extra and (word := re.search(r'备品备件|随机备件|备件|专用工具|安装调试|运输|培训|选配|选购|可选|运维|维保', text)):
            found.append(word[0])
        return '|'.join(found) or None

    pages, at = {}, {}
    current, last_file = None, None
    for n in nodes:
        if n.file_seq != last_file:
            current, last_file = None, n.file_seq
        short = len(n.text) < 160
        heading = short and (_QUOTE_HEADING.search(n.text) or re.match(r'^表[一二三四五六七八九十][：:、\s]', n.text))
        if heading or getattr(n, 'kind', '') == 'heading':
            current = scope(n.text)
            if current and getattr(n, 'page', None) is not None:
                pages.setdefault((n.file_seq, n.page), set()).add(current)
        at[id(n)] = current
    by_value = {}
    for value, _currency, n in totals:
        own = re.search(r'表[一二三四五六七八九十](?=[：:、\s）)]|$)', n.text)
        own = own[0] if own else scope(n.text[:n.text.find('总价')], extra=True) if 0 < n.text.find('总价') <= 20 else None
        labels = pages.get((n.file_seq, getattr(n, 'page', None)), set())
        inline = next((scope for v, scope in _motor_totals(n.text) if rounded(v) == rounded(value)), None)
        found = inline or (own if own else next(iter(labels)) if len(labels) == 1 else at.get(id(n)) if getattr(n, 'page', None) is None else None)
        by_value.setdefault(rounded(value), set())
        if found:
            by_value[rounded(value)].add(found)
    values = list(by_value.values())
    return len(values) > 1 and all(values) and all(not (a & b) for a, b in combinations(values, 2))


def _component_table(table):
    """明确分列组成单价且共用数量、总价的表，按组成单价之和复算。

    只建临时计算副本，不改原始节点或普通审核的金额引擎；多种税价等含混列不猜测相加。
    """
    labels = {col: re.sub(r'\s+', '', n.text) for col, n in table.rows[table.header].items()}
    components = {re.sub(r'单价[（(]元[）)]$', '单价', t): c for c, t in labels.items() if '单价' in t}
    match = next((pair for pair in (('泵头单价', '电机单价'), ('泵体单价', '电机单价'), ('主机单价', '辅机单价'))
                  if components.keys() == set(pair)), None)
    if not match or not re.fullmatch(r'总价(?:[（(]元[）)])?', labels.get(table.columns[table.amount], '')):
        return table
    if len([t for t in labels.values() if '单价' in t]) != 2:
        return table
    rows = {r: dict(cells) for r, cells in table.rows.items()}
    for row in table.data_rows:
        parts = [parse_number(rows[row][c].text) if c in rows[row] else None for c in (components[k] for k in match)]
        # 缺少任一部分时留空，让既有引擎按无法核验处理。
        node = rows[row].get(table.columns['price'])
        if node:
            rows[row][table.columns['price']] = replace(node, text=str(sum(parts, Decimal(0))) if all(v is not None for v in parts) else '')
    return replace(table, rows=rows)


class _QuoteItem(NamedTuple):
    key: tuple
    name: str
    price: Decimal | None
    amount: Decimal | None
    node: object
    reason: str


_FIELDS = {
    "code": r"(?:项目|物料|商品|产品)?编码|物料号|项目编号|货号|SKU",
    "name": r"品名|名称|品目|产品|货物|设备|项目|item|description",
    "spec": r"规格|型号|材质|specification|model",
    "unit": r"单位|计量单位|unit",
    "lot": r"标段|包号|分包|lot",
    "tax": r"税费口径|税务口径|含税口径|税口径",
    "tax_rate": r"(?:增值)?税率",
    "type": r"计价类型|报价类型|价格类型",
    "currency": r"币种|货币|currency",
}


def _basis_columns(table):
    labels = {c: unicodedata.normalize("NFKC", n.text).strip()
              for c, n in table.rows[table.header].items()}
    columns = {kind: [c for c, label in labels.items() if re.fullmatch(pattern, label, re.I)
                      or kind == "name" and re.fullmatch(r"(?:项目|产品|设备|材料|商品|货物)名称", label)
                      or kind == "spec" and label in ("规格型号", "型号规格")]
               for kind, pattern in _FIELDS.items()}
    return labels, columns


def _detail_item(table, row, labels, cols):
    cells = table.rows[row]

    def value(kind):
        return tuple(unicodedata.normalize("NFC", cells[c].text.strip()) if c in cells else ""
                     for c in cols[kind])

    label = labels.get(table.columns.get("price"), "")
    price_node = table.node(row, "price")
    source = price_node or table.node(row, table.amount) or next(iter(cells.values()))
    code, names, specs, units, lots = (value(k) for k in ("code", "name", "spec", "unit", "lot"))
    cur_text = " ".join((*value("currency"), label, price_node.text if price_node else ""))
    currencies = {_CURRENCY[m[0].upper()] for m in _CURRENCY_TOKEN.finditer(cur_text) if m[0].upper() in _CURRENCY}
    tax_text = " ".join((*value("tax"), label))
    taxes = set(re.findall(r"不含税|未税|含税", tax_text))
    taxes = {"不含税" if t == "未税" else t for t in taxes}
    name = names[0] if len(names) == 1 else ""
    problems = []
    if not name or any(len(cols[k]) > 1 for k in ("name", "code", "unit", "lot", "currency", "tax")):
        problems.append("名称或表头不明确")
    if (not code and not specs) or any(not x for x in (*code, *specs)):
        problems.append("编码或规格不明")
    if not units or not all(units):
        problems.append("计量单位不明")
    if not lots or not all(lots):
        problems.append("标段不明")
    if len(currencies) != 1:
        problems.append("币种不明")
    if len(taxes) != 1:
        problems.append("税费口径不明")
    price_count = sum(bool(re.search(r"单价|unit\s*price", t, re.I)) for t in labels.values())
    extra = _CURRENCY_TOKEN.sub("", re.sub(r"不含税|含税|未税|单价|unit\s*price", "", label, flags=re.I))
    rate, types = value("tax_rate"), value("type")
    rate_values = tuple(parse_rate(r) for r in rate)
    if rate and (len(rate) != 1 or not rate[0].endswith(("%", "％")) or rate_values[0] is None):
        problems.append("税率字段不明")
    if types and (len(types) != 1 or types[0] not in ("单价", "固定单价", "综合单价")):
        problems.append("计价类型不明")
    if extra.strip(" ()") or price_count != 1 or re.search(r"[百千万亿]", label) or not re.fullmatch(
        r"(?:不含税|含税|未税)?单价(?:\s*[(][^()]*[)])?|unit\s*price(?:\s*[(][^()]*[)])?", label, re.I
    ):
        problems.append("计价类型或倍率不明")
    key = (code, names, specs, units, lots, tuple(sorted(currencies)), tuple(sorted(taxes)), tuple(str(v.normalize()) for v in rate_values if v is not None), types or ("单价",))
    return _QuoteItem(key, name, parse_number(table.text(row, "price")) if price_count == 1 else None,
                      parse_number(table.text(row, table.amount)),
                      source, "；".join(problems))


def quote_tables(nodes, *, grids=None):
    """已识别的报价表：[(表, 检查结果, 分项 [(键, 名称, 单价, 金额, node)])]；以及 L-01、L-02 结果。"""
    out, results = [], []
    with localcontext() as ctx:
        ctx.prec = max(28, sum(len(n.text) for n in nodes) + 8)
        for table in _scan_tables(nodes, grids=grids):
            labels, cols = _basis_columns(table)
            if not table.recognized and not cols["name"]:
                continue
            calculation = _component_table(table) if table.recognized else table
            info, found = _check_table(calculation)
            if calculation is not table:
                for result in found:
                    result.detail = result.detail.replace('× 单价', '× 各组成单价之和')
            results += [r for r in found if (r.unsure or r.code) in ("L-01", "L-02")]  # 含扫描识读降级的（V34-D-02）
            # 有品名却漏填价格的一行也必须占据分母；排除小计及合计后的表尾。
            rows = set(table.data_rows)
            rows.update(r for r, cells in table.rows.items() if r > table.header and
                        (table.total_row is None or r < table.total_row) and not table._is_subtotal_row(r)
                        and any(c in cells and cells[c].text.strip() for c in cols["name"]))
            items = [_detail_item(table, r, labels, cols) for r in sorted(rows)]
            if calculation is not table:
                # 已有明确组成列（主机/辅机等）按原算术规则求和；保留可见值供核对，
                # 组成价与独立单价/规格口径不同，不能加入规律统计。
                items = [it._replace(price=parse_number(calculation.text(r, "price")),
                                     key=(*it.key[:-1], ("组成单价之和",)),
                                     reason=it.reason + "；组成单价之和仅供算术核对")
                         for r, it in zip(sorted(rows), items)]
            out.append((table, info, items))
    return out, results


def _main(tables):
    """分项最多的报价表作为主表（同样多时取有合计行的、靠前的）。"""
    return max((t for t in tables if t[0].recognized), key=lambda t: (len(t[2]), t[1].total is not None), default=None)


def _value(item):
    return item[2]


def _matrix(entries):
    """按完整键而非行序建立唯一来源；有重复身份时不随意取第一格。"""
    grouped = {}
    for bid, items in entries.items():
        for it in items:
            grouped.setdefault(it.key, {}).setdefault(bid, []).append(it)
    rows, matched = [], {b: {} for b in entries}
    fixed = set()
    for key, bidders in sorted(grouped.items()):
        ambiguous = any(len(items) != 1 for items in bidders.values())
        members = sorted(((b, it) for b, items in bidders.items() for it in items),
                         key=lambda pair: (str(pair[0]), pair[1].node.loc))
        separate = ambiguous or any(it.reason for _, it in members)
        groups = [[m] for m in members] if separate else [members]
        for group in groups:
            reasons = []
            if ambiguous:
                reasons.append("同一投标人有重复分项")
            prices, sources = {}, {}
            for bid, it in group:
                if it.reason:
                    reasons.append(it.reason)
                if it.price is None or it.price <= 0:
                    reasons.append("缺少可参与比值分析的正单价")
                elif not separate:
                    matched[bid][key] = it
                prices[str(bid)] = money(it.price) if it.price is not None else None
                sources[str(bid)] = it.node.loc
            valid = sum(key in matched[b] for b, _ in group)
            if len(group) < 2:
                reasons.append("未匹配其他投标人的同口径分项")
            if 0 < valid < len(group):
                reasons.append("只按有有效单价的投标人比较")
            is_fixed = (len(entries) >= 3 and valid == len(entries) and
                        len({it.price for _, it in group}) == 1)
            if is_fixed:
                fixed.add(key)
            basis = " · ".join("/".join(values) for values in key if values)
            rows.append({"name": group[0][1].name or "名称未识别", "basis": basis, "prices": prices,
                         "sources": sources, "reason": "；".join(dict.fromkeys(reasons)),
                         "comparable": valid >= 2, "fixed": is_fixed})
    return rows, matched, fixed


def _pricing_identity(pairs, a, b):
    """供排除决定继承使用：完整命中项及两个真实来源的稳定内容摘要，绝非展示截断。"""
    import hashlib
    import json
    result = {"identity_count": len(pairs)}
    rows = []
    for x, y in pairs:
        sides = {}
        for bid, item in ((a, x), (b, y)):
            node = item.node
            if item.price is None or not getattr(node, "file_id", None) or not getattr(node, "loc", None):
                return result
            sides[str(bid)] = {"file_id": str(node.file_id), "loc": node.loc,
                               "page": getattr(node, "page", None), "value": _trim(item.price)}
        rows.append(json.dumps({"key": x.key, "sides": sides}, ensure_ascii=False,
                               sort_keys=True, separators=(",", ":")))
    encoded = json.dumps(sorted(rows), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {**result, "identity_version": "bid-pricing-evidence-v1",
            "identity_digest": hashlib.sha256(encoded).hexdigest()}


def _tail(value):
    q = rounded(value)
    return int(q) % 10 if q == q.to_integral_value() else None


def _vals(pairs, fixed):
    vals = [(_value(a), _value(b)) for a, b in pairs if a[0] not in fixed]
    return [(x, y) for x, y in vals if x is not None and y is not None and x > 0 and y > 0]


def ratio_stats(pairs, fixed=frozenset()):
    """两家对齐分项的单价比值统计（项数、平均比值、变异系数）；不足 5 项返回 None。报价分析页对每一对都展示。"""
    vals = _vals(pairs, fixed)
    n = len(vals)
    if n < MIN_ITEMS:
        return None
    with localcontext() as ctx:
        ctx.prec = 34
        ratios = [x / y for x, y in vals]
        if sum(ratios, Decimal(0)) < n:
            ratios = [y / x for x, y in vals]
        mean = sum(ratios, Decimal(0)) / n
        var = sum(((r - mean) ** 2 for r in ratios), Decimal(0)) / n
        cv = var.sqrt() / mean if mean else Decimal(0)
    return {"n": n, "mean_ratio": str(mean.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)),
            "cv": f"{(cv * 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}%"}


def pattern(pairs, fixed=frozenset()):
    """比值恒定 / 等差 / 同一尾数习惯；返回 (等级, 说明, 统计) 或 None。"""
    vals = _vals(pairs, fixed)
    n = len(vals)
    if n < MIN_ITEMS:
        return None
    with localcontext() as ctx:
        ctx.prec = 34
        ratios = [x / y for x, y in vals]
        if sum(ratios, Decimal(0)) < n:  # 统一写成“高的一家约为低的一家的 k 倍”
            ratios = [y / x for x, y in vals]
        mean = sum(ratios, Decimal(0)) / n
        var = sum(((r - mean) ** 2 for r in ratios), Decimal(0)) / n
        cv = var.sqrt() / mean if mean else Decimal(0)
    stats = {"n": n, "mean_ratio": str(mean.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)),
             "cv": f"{(cv * 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}%"}
    if cv < CV_STRONG:
        same = all(rounded(x) == rounded(y) for x, y in vals)
        label = "分项单价完全相同" if same else f"分项单价比值恒定（一家约为另一家的 {stats['mean_ratio']} 倍，变异系数 {stats['cv']}）"
        return "strong", label, stats
    diffs = {rounded(x - y) for x, y in vals}
    if len(diffs) == 1:
        return "medium", f"分项单价差额相同（每项相差 {money(next(iter(diffs)))}）", stats
    ta, tb = Counter(_tail(x) for x, _ in vals), Counter(_tail(y) for _, y in vals)
    for digit in set(ta) & set(tb):
        if digit not in (None, 0, 5) and ta[digit] >= 0.8 * n and tb[digit] >= 0.8 * n:
            return "medium", f"两家分项单价的个位数大多同为 {digit}（同一尾数习惯）", stats
    return None


def _fractional_tail_pattern(pairs, fixed, tender_prices):
    """在唯一品名的对齐分项上比较真实单价的小数尾数，排除给定价及常规取整。"""
    counts = Counter(x[0] for x, _ in pairs)
    eligible, matched = 0, []
    for x, y in pairs:
        name, a, b = x[0], x[2], y[2]
        if (counts[name] != 1 or name in fixed or a is None or b is None or min(a, b) <= 0
                or any(it[4].ocr_conf is not None or parse_number(it[4].text) != it[2] for it in (x, y))
                or {a, b} & tender_prices.get(name, set())):
            continue
        eligible += 1
        tail = (a % 1) * 100
        if (a != b and a == rounded(a) and b == rounded(b) and tail == (b % 1) * 100
                and tail % 5 != 0 and tail != 99):
            matched.append((x, y))
    return matched if len(matched) >= MIN_ITEMS and len(matched) * 5 >= eligible * 4 else []


def _pct(x, signed=False):
    q = (x * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{'+' if signed and q > 0 else ''}{q}%"


def _trim(x):
    return f"{x:f}".rstrip("0").rstrip(".") if "." in f"{x:f}" else f"{x:f}"


def compare(totals, *, rate=False):
    """各家总价比较。totals 为 {投标人: Decimal}（只含参加比较的，按录入顺序）。
    返回 (汇总或 None, {投标人: 字段})；字段：mark 最高 / 最低、above_lowest(_pct) 比最低价高、vs_mean 偏离平均、
    low_price 异常低价（低于其余各家平均 LOW_PRICE 以上，其余至少 2 家）。"""
    if len(totals) < 2:
        return None, {}
    with localcontext() as ctx:
        ctx.prec = 34
        vals = totals if rate else {b: rounded(v) for b, v in totals.items()}
        hi, lo = max(vals.values()), min(vals.values())
        mean = sum(vals.values(), Decimal(0)) / len(vals)
        display = rate_text if rate else money
        out = {}
        for b, v in vals.items():
            diff = (v - mean).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) if rate else None
            row = {"mark": None if hi == lo else "highest" if v == hi else "lowest" if v == lo else None,
                   "above_lowest": (f"+{_trim(v - lo)} 个百分点" if rate else money(v - lo)) if v != lo else None,
                   "above_lowest_pct": _pct((v - lo) / lo) if not rate and v != lo and lo > 0 else None,
                   "vs_mean": f"{'+' if diff >= 0 else '−'}{abs(diff):.1f} 个百分点" if diff is not None else
                   _pct((v - mean) / mean, signed=True) if mean > 0 else None, "low_price": None}
            others = [w for o, w in vals.items() if o != b]
            if not rate and len(others) >= 2:
                other_mean = sum(others, Decimal(0)) / len(others)
                if other_mean > 0 and v < other_mean * (1 - LOW_PRICE):
                    row["low_price"] = {"others": len(others), "others_mean": money(other_mean),
                                        "below_pct": _pct((other_mean - v) / other_mean)}
            out[b] = row
        summary = {"n": len(vals), "highest": display(hi), "lowest": display(lo),
                   "mean": display(mean.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP) if rate else mean),
                   "spread_pct": _pct((hi - lo) / lo) if not rate and lo > 0 else None}
    return summary, out


def total_patterns(totals, *, rate=False):
    """三家及以上总价从低到高呈等差或等比（第四十条（四）“投标报价呈规律性差异”）。
    返回 [(投标人按金额升序, "diff" | "ratio", 显示用的差额或比值)]；已报的一组的子集不再重复报。"""
    ordered = sorted(((v if rate else rounded(v), b) for b, v in totals.items()), key=lambda x: x[0])
    found = []
    with localcontext() as ctx:
        ctx.prec = 34
        for size in range(len(ordered), 2, -1):
            for combo in combinations(ordered, size):
                ids = [b for _v, b in combo]
                if any(set(ids) <= set(f[0]) for f in found):
                    continue
                vals = [v for v, _b in combo]
                if (not rate and vals[0] <= 0) or any(x == y for x, y in zip(vals, vals[1:])):
                    continue
                diffs = [y - x for x, y in zip(vals, vals[1:])]
                if max(diffs) - min(diffs) <= (0 if rate else TOTAL_DIFF_TOL):
                    step = sum(diffs, Decimal(0)) / len(diffs)
                    found.append((ids, "diff", f"{_trim(step)} 个百分点" if rate else money(step)))
                elif vals[0] > 0:
                    ratios = [y / x for x, y in zip(vals, vals[1:])]
                    if max(ratios) - min(ratios) <= TOTAL_RATIO_TOL:
                        k = (sum(ratios, Decimal(0)) / len(ratios)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                        found.append((ids, "ratio", _trim(k)))
    return found


_QUOTE_PAGE = re.compile(r"开标一览表|投标函|报价|大写")


def quote_pages(nodes, limit=10):
    """“找报价页”的候选页：含开标一览表、投标函、报价、大写字样的页，按命中次数从多到少，最多 limit 页。"""
    hits = {}
    for n in nodes:
        page = getattr(n, "page", None)
        if page is None:
            continue
        count = len(_QUOTE_PAGE.findall(n.text))
        if count:
            key = (str(getattr(n, "file_id", None)), page)
            hits[key] = hits.get(key, 0) + count
    ranked = sorted(hits.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))[:limit]
    return [{"file_id": f, "page": p, "hits": c} for (f, p), c in ranked]


def _source(nodes, totals, distinct, main, *, rate=False):
    """唯一总价的出处：所在页的报价标题（开标一览表、投标函等）与文件、页码。"""
    node, label = None, None
    if len(distinct) == 1:
        node = next((n for v, _c, n in totals if (v if rate else rounded(v)) == distinct[0]), None)
    elif not distinct and main is not None and main[2]:
        node, label = main[2][0][4], "报价表"
    if node is None:
        return None
    page = getattr(node, "page", None)
    if label is None:
        same = [n.text for n in nodes if getattr(n, "file_id", None) == getattr(node, "file_id", None) and getattr(n, "page", None) == page and len(n.text) < 160] if page is not None else []
        found = next((m.group() for t in [node.text, *same] if (m := _QUOTE_HEADING.search(t))), None)
        label = found or "投标文件"
    file_id = getattr(node, "file_id", None)
    return {"label": label, "file_id": str(file_id) if file_id else None, "page": page}


_NOTE_NET = re.compile(r"不含(?:增值)?税")
_NOTE_GROSS = re.compile(r"(?<!不)含(?:\d{1,2}(?:\.\d+)?%(?:的)?)?(?:增值)?税(?!率)|(?<!不含)税费|价税合计")
_NOTE_RATE = re.compile(r"(?:增值)?税率\s*[:：为]?\s*(\d{1,2}(?:\.\d+)?)\s*%|(\d{1,2}(?:\.\d+)?)\s*%\s*(?:的)?增值税")


def tax_note(nodes, totals, total):
    """总价旁单独写明的含税口径与税率（如“投标总价：113万元（含税，税率13%）”），只看写有该总价的节点及其前一个标签节点。
    返回 (口径, 税率)；各处说法不一致时不报。"""
    index = {id(n): i for i, n in enumerate(nodes)}
    bases, rates = set(), set()
    for value, _currency, node in totals:
        if rounded(value) != total:
            continue
        texts = [node.text]
        i = index.get(id(node))
        if i and nodes[i - 1].file_seq == node.file_seq and getattr(nodes[i - 1], "page", None) == getattr(node, "page", None)                 and len(nodes[i - 1].text) < 60:
            texts.append(nodes[i - 1].text)
        for raw in texts:
            text = unicodedata.normalize("NFKC", raw)
            if _NOTE_NET.search(text):
                bases.add("不含税")
            if _NOTE_GROSS.search(text):
                bases.add("含税")
            for m in _NOTE_RATE.finditer(text):
                rates.add(Decimal(m[1] or m[2]))
    return (next(iter(bases)) if len(bases) == 1 else None,
            rate_text(next(iter(rates))) if len(rates) == 1 else None)


def _tax_totals(totals, pairs, tax_included, table_total):
    """只替换能够唯一对应的两种税价；独立报价仍进入多个总价检查。"""
    replacements = {}
    for net, _rate, gross, _expected in pairs:
        chosen = net if tax_included is False else gross
        paired_currency = net[1] or gross[1]
        chosen = (chosen[0], paired_currency, chosen[2])
        for amount, _currency, node in (net, gross):
            replacements.setdefault((rounded(amount), paired_currency), {})[rounded(chosen[0])] = chosen
    out = []
    for amount, currency, node in totals:
        choices = {v: candidate for (price, c), options in replacements.items()
                   if price == rounded(amount) and (not c or not currency or c == currency)
                   for v, candidate in options.items()}
        out.append(next(iter(choices.values())) if len(choices) == 1 else (amount, currency, node))
    if not totals and len(pairs) == 1:
        net, _rate, gross, _expected = pairs[0]
        if table_total is None or rounded(table_total) in (rounded(net[0]), rounded(gross[0])):
            amount, currency, node = net if tax_included is False else gross
            out.append((amount, currency or net[1] or gross[1], node))
    return out


def _total_currency(totals, tables):
    """同一明确金额列可以给本列合计裸数继承币种；独立不明金额不从别的文件/行推断。"""
    known_by_loc = {}
    for _, cur, n in totals:
        if cur:
            known_by_loc.setdefault(n.loc, set()).add(cur)
    # 仅在总金额自身所在物理列读取表头币种，不能取表内第一处币种。
    for table, _, _ in tables:
        label = table.rows.get(table.header, {}).get(table.columns.get(table.amount))
        if label is None:
            continue
        currencies = {_CURRENCY[m[0].upper()] for m in _CURRENCY_TOKEN.finditer(label.text) if m[0].upper() in _CURRENCY}
        if len(currencies) != 1:
            continue
        for cell in (table.node(r, table.amount) for r in table.rows):
            if cell is not None:
                own = {_CURRENCY[m[0].upper()] for m in _CURRENCY_TOKEN.finditer(cell.text) if m[0].upper() in _CURRENCY}
                if not own or own == currencies:
                    known_by_loc.setdefault(cell.loc, set()).update(currencies)
    resolved = set()
    for _, cur, n in totals:
        if cur is not None:
            resolved.add(cur)
        else:
            options = known_by_loc.get(n.loc, set())
            resolved.add(next(iter(options)) if len(options) == 1 else None)
    return next(iter(resolved)) if len(resolved) == 1 else None


def _explicit_total_basis(fact, row):
    """只认同一实际总价原文中的明示税口径，或已定位的配套价税事实；不从其他材料猜。"""
    basis = row.get("tax_basis")
    if basis not in ("含税", "不含税") or row.get("manual_total"):
        return None
    total = fact.get("total")
    if total is None:
        return None
    # 已识别的配套税价须恰好对应当次所显示的总价和口径，不借独立金额对证明。
    if row.get("tax_pairs") and any(
        rounded((net if basis == "不含税" else gross)[0]) == rounded(total)
        for net, _, gross, _ in fact.get("tax_totals", ())
    ):
        return basis
    for value, _, node in fact["totals"]:
        if rounded(value) != rounded(total):
            continue
        text = unicodedata.normalize("NFKC", node.text)
        found = set(re.findall(r"不含(?:增值)?税(?!率)|(?<!不)含(?:增值)?税(?!率)", text))
        normalized = {v.replace("增值", "") for v in found}
        if normalized == {basis}:
            return basis
    return None


def _explicit_total_lot(fact):
    """仅将同一总价标签明确写明的数字标段视为范围证据，不猜标题、附件或简称。"""
    if fact.get("total") is None or fact.get("manual_total") is not None:
        return None
    # 汉字一至九、十至九十九与对应阿拉伯数字等价。
    digits = "零一二三四五六七八九"
    found = set()
    for value, _, node in fact["totals"]:
        if rounded(value) != rounded(fact["total"]):
            continue
        text = unicodedata.normalize("NFKC", node.text).strip()
        m = re.match(r"^第?([0-9]{1,2}|[一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九])"
                     r"标段[\s：:、（(）)]*(?:投标总价|投标总报价|投标报价总金额|总投标价)", text)
        if not m:
            continue
        token = m[1]
        if token.isdecimal():
            number = int(token)
        elif "十" in token:
            left, right = token.split("十")
            number = (digits.index(left) if left else 1) * 10 + (digits.index(right) if right else 0)
        else:
            number = digits.index(token)
        if number:
            found.add(number)
    return next(iter(found)) if len(found) == 1 else None


def analyze(bidders, per_bidder_nodes, ceiling=None, currency=None, place=None, manual=None, *,
            mode="fixed", rate_limit=None, tax_included=None, tender_nodes=(), per_bidder_grids=None):
    """返回 (报价分析 JSON, 线索, 每家 {总价, 币种, 多个总价, 表, L 结果, 异常低价})。bidders 为按录入顺序的 id；
    place(node) 给出证据位置（总价规律线索用，可省）。"""
    rate = mode in RATE_LABELS
    label = RATE_LABELS.get(mode, "投标总价")
    display = rate_text if rate else money
    facts, analysis = {}, {"bidders": {}, "items": [], "pairs": [], "aligned_by": {}, "compare": None, "total_patterns": [],
                           "quote_mode": mode, "quote_label": label,
                           "rate_limit": rate_text(rate_limit) if rate_limit is not None else None,
                           "rate_limit_label": RATE_LIMIT_LABELS.get(mode)}
    entries = {}
    for b in bidders:
        nodes = per_bidder_nodes.get(b, [])
        grids = (per_bidder_grids or {}).get(b)
        tables, results = ([], []) if rate else quote_tables(nodes, grids=grids)
        entries[b] = [it for _, _, items in tables for it in items]
        main = _main(tables)
        table_total = None
        if main is not None:
            info, items = main[1], main[2]
            table_total = info.total if info.total is not None else (
                sum((rounded(it[3]) for it in items), Decimal(0)) if items and all(it[3] is not None for it in items) else None)
        tax_found = [] if rate else list(_tax_quotes(nodes))
        tax_pairs = [pair for pair, _total in tax_found]
        tax_totals = [pair for pair, is_total in tax_found if is_total]
        totals = labelled_rates(nodes, mode) if rate else _tax_totals(labelled_totals(nodes, grids=grids), tax_totals, tax_included, table_total)
        distinct = sorted({v if rate else rounded(v) for v, _c, _n in totals})
        separate_scopes = not rate and separate_quote_scopes(nodes, totals)
        total = distinct[0] if len(distinct) == 1 else None
        currency_found = _total_currency(totals, tables)
        if not distinct and table_total is not None:
            currency_found = main[1].currency
        facts[b] = {"total": total if total is not None else (table_total if not distinct else None),
                    "currency": currency_found, "totals": totals, "distinct": distinct, "main": main,
                    "table_total": table_total, "results": results, "separate_scopes": separate_scopes,
                    "tax_pairs": tax_pairs, "tax_totals": tax_totals}
        source = _source(nodes, totals, distinct, main, rate=rate)
        entered = (manual or {}).get(str(b)) if not rate else None
        if entered is not None:
            facts[b]["file_total"] = facts[b]["total"]
            facts[b]["file_currency"] = currency_found
            facts[b]["manual_total"] = Decimal(entered["amount"])
            facts[b]["manual_upper"] = entered.get("upper")
            facts[b]["total"] = facts[b]["manual_total"]
            # 唱标价不带币种：按文件总价的币种（V35-E-01 起没有关键参数）
            facts[b]["currency"] = currency_found = currency or currency_found
        row = {"total": display(facts[b]["total"]) if facts[b]["total"] is not None else None,
               "totals_found": [display(v) for v in distinct], "currency": currency_found,
               "table": None, "over_ceiling": None, "manual_total": entered is not None,
               "source": source, "quote_pages": quote_pages(nodes)}
        if entered is not None:
            row["opening"] = {"amount": money(Decimal(entered["amount"])), "upper": entered.get("upper"), "note": entered.get("note")}
            if facts[b]["file_total"] is not None:
                row["file_total"] = money(facts[b]["file_total"])
        if main is not None:
            row["table"] = {"name": main[0].name, "rows": len(main[2]),
                            "total": money(table_total) if table_total is not None else None}
        if tax_pairs:
            row["tax_pairs"] = [{"net": money(net[0]), "rate": rate_text(tax[0] * 100), "gross": money(gross[0]),
                                 "expected": money(expected), "ok": abs(rounded(gross[0]) - expected) <= CENT}
                                for net, tax, gross, expected in tax_pairs]
            if entered is None and total is not None and any(
                total == rounded((net if tax_included is False else gross)[0]) for net, _, gross, _ in tax_totals
            ):
                row["tax_basis"] = "不含税" if tax_included is False else "含税"
        if not rate and entered is None and total is not None and "tax_basis" not in row:
            basis, tax_rate = tax_note(nodes, totals, total)
            if basis:
                row["tax_basis"] = basis
            if tax_rate:
                row["tax_rate"] = tax_rate
        if rate and distinct and rate_limit is not None:
            bound = min(distinct) if mode == "discount" else max(distinct)
            delta = rate_limit - bound if mode == "discount" else bound - rate_limit
            if delta > 0:
                reason = "低于" if mode == "discount" else "超"
                row["ceiling_reason"] = f"{reason}{RATE_LIMIT_LABELS[mode]} {_trim(delta)} 个百分点"
        if ceiling is not None and facts[b]["total"] is not None and (currency_found in (None, currency)):
            row["over_ceiling"] = money(facts[b]["total"] - ceiling)
        elif ceiling is not None and len(distinct) > 1 and not separate_scopes and (currency_found in (None, currency)):
            # 多个不同总价：按最高者与限价比较（V34Q-25 第 4 条），over_ceiling 仍只表示唯一总价
            row["over_ceiling_max"] = money(distinct[-1] - ceiling)
        analysis["bidders"][str(b)] = row
        delta = row.get("over_ceiling_max") or row["over_ceiling"]
        if delta and ceiling and (difference := Decimal(delta.replace(",", ""))) > 0:
            percent = (difference * 100 / ceiling).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            row["ceiling_reason"] = f"超最高限价 +{delta}（+{percent}%）"
    # 金额总价须有唯一币种；费率不使用币种。
    eligible = {}
    for b in bidders:
        f, row = facts[b], analysis["bidders"][str(b)]
        row["not_compared"] = None
        if len(f["distinct"]) > 1 and f.get("manual_total") is None:
            row["not_compared"] = ("不同范围报价，未参加比较" if f['separate_scopes'] else
                                   f"多个{label if rate else '总价'}，未参加比较")
        elif not rate and f["total"] is not None and not f["currency"]:
            row["not_compared"] = "币种不明，未参加比较"
        elif not rate and f["total"] is not None and f["currency"] != (currency or "CNY"):
            row["not_compared"] = f"币种为 {f['currency']}，未参加比较"
        elif f["total"] is not None:
            eligible[b] = f["total"]
    # Q13 未定业务口径时，明确冲突即暂停书面总价的整组均价、排名和规律。
    # 不按猜测挑某个税率/标段子组，也不将无冲突的历史未知口径一概改成不可比。
    if not rate and len(eligible) >= 2:
        bases = {_explicit_total_basis(facts[b], analysis["bidders"][str(b)]) for b in eligible} - {None}
        lots = {_explicit_total_lot(facts[b]) for b in eligible} - {None}
        conflicts = []
        if len(bases) > 1:
            conflicts.append("明确含税口径不同")
        if len(lots) > 1:
            conflicts.append("明确标段不同")
        if conflicts:
            why = "、".join(conflicts) + "，书面总价未参加比较"
            for b in eligible:
                analysis["bidders"][str(b)]["not_compared"] = why
            eligible.clear()
    summary, fields = compare(eligible, rate=rate)
    analysis["compare"] = summary
    for b in bidders:
        analysis["bidders"][str(b)] |= fields.get(b, {"mark": None, "above_lowest": None, "above_lowest_pct": None,
                                                     "vs_mean": None, "low_price": None})
        facts[b]["low_price"] = fields.get(b, {}).get("low_price")
    # 各家都填同一价格的分项（多为招标文件给定的暂列金额、固定单价）不参与规律比对
    rows, by_bid_key, fixed = _matrix(entries)
    analysis["items"] = rows
    analysis["coverage"] = {"total": len(rows), "available": len(rows),
                            "incomparable": sum(not r["comparable"] for r in rows), "remaining": 0}
    clues = []
    tender_prices = None
    for a, b in combinations(bidders, 2):
        if not entries[a] or not entries[b]:
            continue
        keys = sorted(by_bid_key[a].keys() & by_bid_key[b].keys())
        pairs, how = [(by_bid_key[a][k], by_bid_key[b][k]) for k in keys], "basis"
        found = pattern(pairs, fixed)
        stat = {"a": str(a), "b": str(b), "aligned": len(pairs), "aligned_by": how, **(ratio_stats(pairs, fixed) or {})}
        if found:
            level, label, numbers = found
            stat |= numbers | {"level": level, "label": label}
            participating = [(x, y) for x, y in pairs if x.key not in fixed]
            shown = participating[:20]
            if place:
                # 和展示的分项顺序一致。单独存位置，旧线索的排除键继续有效。
                stat["pattern_places"] = {
                    str(bid): [place(pair[side][4]) if pair[side][4] is not None else None for pair in shown]
                    for side, bid in enumerate((a, b))
                }
            rows = [{"label": "分项单价", "value": f"对齐 {numbers['n']} 项（按同口径）",
                     "items": [{"name": x[1] or y[1], "left": money(_value(x)), "right": money(_value(y))}
                               for x, y in shown], **_pricing_identity(participating, a, b)}]
            clues.append({"ids": (a, b), "level": level, "title": label, "rows": rows})
        if facts[a]["currency"] in (None, currency or "CNY") and facts[b]["currency"] in (None, currency or "CNY"):
            named_pairs = pairs
            matched = _fractional_tail_pattern(named_pairs, fixed, tender_prices or {})
            if matched and tender_prices is None:
                tender_prices = {}
                for _, _, tender_entries in quote_tables(tender_nodes)[0]:
                    for key, _, price, _, _, _ in tender_entries:
                        if key and price is not None:
                            tender_prices.setdefault(key, set()).add(price)
                matched = _fractional_tail_pattern(named_pairs, fixed, tender_prices)
            if matched:
                label = "分项单价小数尾数共现"
                rows = [{"label": label, "value": f"{len(matched)} 项不同单价的小数尾数按同口径对齐后相同",
                         "items": [{"name": x[1], "left": money(x[2]), "right": money(y[2])} for x, y in matched[:12]],
                         "places": {str(a): [place(x[4]) for x, _ in matched[:5]],
                                    str(b): [place(y[4]) for _, y in matched[:5]]} if place else {},
                         **_pricing_identity(matched, a, b)}]
                clues.append({"ids": (a, b), "level": "medium", "title": label, "rows": rows})
                if not found:
                    stat |= {"level": "medium", "label": label}
        analysis["pairs"].append(stat)
    # 总价规律（三家及以上）：线索按录入顺序列投标人，证据按金额从低到高
    order = {b: i for i, b in enumerate(bidders)}
    for ids, how, step in total_patterns(eligible, rate=rate):
        title = (f"{len(ids)} 家{label}呈等差（从低到高每家相差 {step}）" if how == "diff"
                 else f"{len(ids)} 家{label}呈等比（从低到高每家约为前一家的 {step} 倍）")
        places = {}
        for b in ids:
            f = facts[b]
            node = None
            if f.get("manual_total") is None:
                node = f["totals"][0][2] if f["totals"] else (f["main"][2][0][4] if f["main"] and f["main"][2] else None)
            places[str(b)] = [place(node)] if place and node is not None else []
        rows = [{"label": f"{label}（从低到高）", "value": "、".join(display(eligible[b]) for b in ids), "places": places}]
        clues.append({"ids": tuple(sorted(ids, key=order.get)), "level": "medium", "title": title, "rows": rows})
        analysis["total_patterns"].append({"ids": [str(b) for b in ids], "kind": how, "step": step, "level": "medium"})
    return analysis, clues, facts
