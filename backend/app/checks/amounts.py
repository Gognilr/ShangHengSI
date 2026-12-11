"""报价表识别与确定性金额校验（M6 3.1、3.2）。纯函数，不记录原文或金额日志。"""
import re
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext

from app.checks.model import CheckFile, CheckNode, CheckResult, SEVERITY, soften_ocr
from app.checks.numbers import CENT, money, parse_number, parse_rate, pct_diff, rounded
from app.parsing.xlsx import WARN_FORMULA
from app.redaction.detect import _CURRENCY
from app.redaction.tables import continued_tables, table_cell

XLSX_EXTS = frozenset({"xlsx", "xls", "et"})  # 解析为 xlsx 的格式（xls、et 经 converter 转换）

_CURRENCY_TOKEN = re.compile(
    "|".join(r"(?<![A-Za-z])" + re.escape(k) + r"(?![A-Za-z])" if k.isascii() and k[0].isalpha()
             else re.escape(k) for k in sorted(_CURRENCY, key=len, reverse=True)), re.IGNORECASE)
_TOTAL = re.compile(r"合计|总计|\btotal\b", re.IGNORECASE)
_SUBTOTAL = re.compile(r"小计|\bsubtotal\b", re.IGNORECASE)
_AMOUNTS = ("amount", "amount_excl", "amount_incl")
_UPPER_DIGITS = "零壹贰叁肆伍陆柒捌玖拾佰仟万亿"
_UPPER_HEAD = (
    rf"大写[）)]?[^\S\r\n]*[:：]?[^\S\r\n]*(?:人民币[^\S\r\n]*)?[_＿\t ]*"
    rf"(?P<prefix>(?=[{_UPPER_DIGITS}]*[佰仟万亿])[{_UPPER_DIGITS}]+)"
)
_UPPER_TAIL = rf"(?=[{_UPPER_DIGITS}]+[^\S\r\n]*[元圆])"
_UPPER_WRAP = re.compile(rf"({_UPPER_HEAD})[ \t_＿]*\r?\n[ \t_＿]*{_UPPER_TAIL}")
_UPPER_LINE_END = re.compile(rf"{_UPPER_HEAD}[ \t_＿]*$")
_UPPER_LINE_START = re.compile(rf"^[ \t_＿]*{_UPPER_TAIL}")
_PDF_BLOCK = re.compile(r"^(F\d+-PG\d+)-B\d+$")

# 脱敏需要高召回；金额比较不能把孤立的位值当成已取得完整的大写数值。
_UPPER_LABEL = re.compile(r"(?:大写[）)]?[ \t]*[:：]?[ \t]*(?:人民币)?|人民币)[ \t：:_＿【（(]*$")
_TEN_END = re.compile(r"[ \t】）)_＿]*[元圆]")
_UNREAD_TEN = re.compile(r"(?<![零壹贰叁肆伍陆柒捌玖拾佰仟万亿])拾[ \t]*整(?=[ \t（(]*[￥¥])")
FRAGMENT_NOTE = "大写金额疑似断行或缺字，无法比较，请核对原件"


@dataclass
class QuoteTableCheck:
    table: str
    file_seq: int
    recognized: bool
    rows_checked: int
    rows_skipped: list[int]
    row_errors: int
    total: Decimal | None
    total_ok: bool | None
    currency: str | None
    rows_unsure: int = 0  # 计算不一致但数字来自 OCR 识读、改为请核对原件的行（V34-D-02）


def column_kind(text: str) -> str | None:
    """按设计固定顺序匹配，避免税率/税额、总价/单价的包含关系。"""
    for pattern, kind in ((r"税率|\b(?:tax|vat)\s*rate\b", "rate"),
                          (r"税额|\b(?:tax|vat)\b", "tax"),
                          (r"单价|\bunit\s*price\b", "price"),
                          (r"金额|总价|合价|小计|\b(?:amount|total|subtotal)\b", "amount"),
                          (r"\bprice\b", "price"), (r"数量|\b(?:qty|quantity)\b", "qty"),
                          (r"合计|总计|总额", "amount")):  # 排在数量之后：“数量合计”仍是数量列
        if re.search(pattern, text, re.IGNORECASE):
            # “Amount incl. VAT”“Price excl. Tax”是金额 / 单价列，VAT、Tax 只是口径说明，不是税额列。
            if kind == "tax" and re.search(r"金额|总价|单价|\b(?:amount|total|price)\b", text, re.IGNORECASE):
                continue
            if kind == "amount":
                low = text.casefold()
                if any(x in low for x in ("不含税", "excl", "net")):
                    return "amount_excl"
                if any(x in low for x in ("含税", "incl", "gross")):
                    return "amount_incl"
            return kind
    return None


def _col_number(col: str) -> int:
    if col.isdigit():
        return int(col)
    number = 0
    for ch in col:
        number = number * 26 + ord(ch) - ord("A") + 1
    return number


@dataclass
class _Table:
    name: str
    file_seq: int
    rows: dict[int, dict[int, CheckNode]]
    header: int
    columns: dict[str, int]
    total_row: int | None
    origin: dict[int, tuple[str, int]] | None = None  # 跨页续表：逻辑行号 → (原表格标识, 原行号)（V34-D-03）
    spans: dict[tuple[int, int], tuple[int, int]] | None = None  # (逻辑行号, 列号) → (row_span, col_span)

    def where(self, row: int) -> str:
        """给用户看的行位置，续表行写原表格与原行号。"""
        name, real = self.origin.get(row, (self.name, row)) if self.origin else (self.name, row)
        return f"{name} 第 {real} 行"

    def rows_text(self, rows: list[int]) -> str:
        parts: dict[str, list[str]] = {}
        for row in rows:
            name, real = self.origin.get(row, (self.name, row)) if self.origin else (self.name, row)
            parts.setdefault(name, []).append(str(real))
        return "、".join(f"{name} 第 {'、'.join(rs)} 行" for name, rs in parts.items())

    def node(self, row: int, kind: str) -> CheckNode | None:
        return self.rows[row].get(self.columns.get(kind, -1))

    def total_node(self) -> CheckNode | None:
        if self.total_row is None:
            return None
        direct = self.node(self.total_row, self.amount)
        if direct is not None:
            return direct
        target_col = self.columns.get(self.amount, -1)
        row_cells = self.rows.get(self.total_row, {})
        if self.spans and target_col > 0:
            for col, node in sorted(row_cells.items()):
                _rs, cs = self.spans.get((self.total_row, col), (1, 1))
                if col <= target_col < col + cs:
                    return node
        # 无网格时：合计行若金额格横跨至单价/数量列，取目标列左侧紧邻且右侧无其他格的数值格。
        if target_col > 0 and row_cells:
            floor_col = min((self.columns[k] for k in ("qty", "price") if k in self.columns), default=target_col)
            rightmost = max(row_cells)
            if floor_col <= rightmost < target_col and parse_number(row_cells[rightmost].text) is not None:
                return row_cells[rightmost]
        return None

    def text(self, row: int, kind: str) -> str:
        node = self.node(row, kind)
        return node.text if node else ""

    @property
    def amount(self) -> str:
        # Q-91：多种金额列同时存在时，普通金额优先，其次不含税，最后含税；不推断单价税务口径。
        return next((kind for kind in _AMOUNTS if kind in self.columns), "amount")

    @property
    def recognized(self) -> bool:
        return "qty" in self.columns and "price" in self.columns and any(x in self.columns for x in _AMOUNTS)

    @property
    def first_loc(self) -> str:
        row = self.rows[self.header]
        return row[min(row)].loc

    def _is_subtotal_row(self, row: int) -> bool:
        cells = self.rows.get(row, {})
        if not any(_SUBTOTAL.search(n.text) for n in cells.values()):
            return False
        return not (parse_number(self.text(row, "qty")) is not None and parse_number(self.text(row, "price")) is not None)

    @property
    def data_rows(self) -> list[int]:
        # Q-91：保留金额/单价有文字但都无法解析的行，必须报告无法核验，不能静默忽略。
        return [r for r in sorted(self.rows) if r > self.header and (self.total_row is None or r < self.total_row)
                and not self._is_subtotal_row(r)
                and (self.text(r, "price").strip() or self.text(r, self.amount).strip())]


def _grid_header(rows: dict[int, dict[int, CheckNode]], spans: dict[tuple[int, int], tuple[int, int]], start: int) -> tuple[dict[int, str], int]:
    """有 version=1 网格时，按主格实际 col_span / row_span 向下合并相邻多级纯文字表头（最多 3 行）。"""
    def is_text_row(r: int) -> bool:
        cells = rows.get(r)
        if not cells:
            return False
        texts = [n.text.strip() for n in cells.values() if n.text.strip()]
        return bool(texts) and all(parse_number(t) is None for t in texts)

    if not is_text_row(start):
        return {c: n.text.strip() for c, n in rows[start].items()}, start

    end = start
    while end - start < 2 and is_text_row(end + 1):
        # 仅当上行存在跨列或跨行表头，或下行全为无数字的二级表头且含至少一个已知列名时才合并。
        upper = rows.get(end, {})
        has_span = any(spans.get((end, c), (1, 1))[0] > 1 or spans.get((end, c), (1, 1))[1] > 1 for c in upper)
        lower_texts = [n.text.strip() for n in rows[end + 1].values() if n.text.strip()]
        if has_span or any(column_kind(t) for t in lower_texts):
            end += 1
        else:
            break

    labels: dict[int, list[str]] = {}
    for r in range(start, end + 1):
        for col, node in sorted(rows.get(r, {}).items()):
            text = node.text.strip()
            if not text:
                continue
            _rs, cs = spans.get((r, col), (1, 1))
            for cc in range(col, col + max(1, cs)):
                parts = labels.setdefault(cc, [])
                if text not in parts:
                    parts.append(text)
    return {col: " ".join(parts) for col, parts in labels.items()}, end


def _scan_tables(nodes: list[CheckNode], *, grids: list[dict] | None = None) -> list[_Table]:
    grouped: dict[str, tuple[int, dict[int, dict[int, CheckNode]]]] = {}
    for node in nodes:
        cell = table_cell(node.loc)
        if cell:
            name, col, row = cell
            grouped.setdefault(name, (node.file_seq, {}))[1].setdefault(row, {})[_col_number(col)] = node
    raw_spans: dict[str, dict[tuple[int, int], tuple[int, int]]] = {}
    if grids:
        for grid in grids:
            if isinstance(grid, dict) and grid.get("version") == 1:
                for tbl in grid.get("tables") or ():
                    tloc = tbl.get("loc") if isinstance(tbl, dict) else None
                    if not tloc:
                        continue
                    sp: dict[tuple[int, int], tuple[int, int]] = {}
                    for r_obj in tbl.get("rows") or ():
                        for c_obj in r_obj.get("cells") or ():
                            if not c_obj.get("merge_master_loc"):
                                sp[(int(c_obj["row"]), int(c_obj["column"]))] = (
                                    max(1, int(c_obj.get("row_span", 1))),
                                    max(1, int(c_obj.get("col_span", 1))),
                                )
                    raw_spans[tloc] = sp
    origins: dict[str, dict[int, tuple[str, int]]] = {}
    merged_spans: dict[str, dict[tuple[int, int], tuple[int, int]]] = {k: dict(v) for k, v in raw_spans.items()}
    for group in continued_tables(nodes, grids=grids):  # 跨页续表拼成一张逻辑表，loc 不变（V34-D-03）
        head = group[0][0]
        if head not in grouped:
            continue
        rows = grouped[head][1]
        origin = origins[head] = {r: (head, r) for r in rows}
        head_sp = merged_spans.setdefault(head, {})
        for name, skip in group[1:]:
            more = grouped.pop(name, (0, {}))[1]
            more_sp = merged_spans.pop(name, {})
            offset = max(rows)
            for i, r in enumerate(sorted(more)[skip:], 1):
                rows[offset + i] = more[r]
                origin[offset + i] = (name, r)
                for col in more[r]:
                    if (r, col) in more_sp:
                        head_sp[(offset + i, col)] = more_sp[(r, col)]
    out = []
    for name, (seq, rows) in grouped.items():
        sp = merged_spans.get(name) or None
        candidates = []
        for row in sorted(r for r in rows if r <= 10):
            columns = {}
            if sp:
                labels, header_end = _grid_header(rows, sp, row)
            else:
                from app.checks.finance import merged_header
                labels, header_end = merged_header(rows, row)
            for col, label in sorted(labels.items()):
                kind = column_kind(label)
                if kind:
                    columns.setdefault(kind, col)
            amount = any(k in columns for k in _AMOUNTS)
            complete = "qty" in columns and "price" in columns and amount
            if "price" in columns or ("qty" in columns and amount):
                candidates.append((complete, header_end, columns))
        if not candidates:
            continue
        _, header, columns = next((x for x in candidates if x[0]), candidates[0])
        total = None
        for row in sorted(r for r in rows if r > header):
            first = next((n.text for _, n in sorted(rows[row].items()) if n.text.strip()), "")
            if _TOTAL.search(first):
                # 含数量和单价的数据行（如纵跨分组名含“合计/总计”）不是合计行。
                qty_n = rows[row].get(columns.get("qty", -1))
                price_n = rows[row].get(columns.get("price", -1))
                if qty_n is not None and price_n is not None and parse_number(qty_n.text) is not None and parse_number(price_n.text) is not None:
                    continue
                total = row
                break
        out.append(_Table(name, seq, rows, header, columns, total, origins.get(name), sp))
    return out


def _result(code: str, table: _Table, locs: list[str], detail: str, summary: str) -> CheckResult:
    return CheckResult(code, SEVERITY[code], locs, table.file_seq, detail, summary)


def _currency(table: _Table) -> str | None:
    rows = [*table.data_rows, *([table.total_row] if table.total_row is not None else [])]
    texts = [node.text for row in rows for col, node in sorted(table.rows[row].items())
             if col in {table.columns[k] for k in (*_AMOUNTS, "price") if k in table.columns}]
    texts += [n.text for _, n in sorted(table.rows[table.header].items())]
    for text in texts:
        match = _CURRENCY_TOKEN.search(text)
        if match:
            return _CURRENCY.get(match.group().upper()) or _CURRENCY.get(match.group())
    return None


def _tax_checks(table: _Table, row: int) -> list[CheckResult]:
    results = []
    base = parse_number(table.text(row, "amount_excl" if "amount_excl" in table.columns else "amount"))
    tax = parse_number(table.text(row, "tax"))
    rate = parse_rate(table.text(row, "rate"))
    gross = parse_number(table.text(row, "amount_incl"))
    if base is not None and tax is not None and rate is not None:
        expected, actual = rounded(base * rate), rounded(tax)
        if abs(actual - expected) > CENT:
            label = "不含税金额" if "amount_excl" in table.columns else "金额"
            detail = (f"报价表 {table.where(row)}：{label} {money(base)} × 税率 {rate * 100}% = "
                      f"{money(expected)}，表中税额 {money(actual)}")
            results.append(_result("L-03", table, [table.node(row, "tax").loc], detail,
                                   f"{table.where(row)}：税额与金额×税率不一致，差异约 {pct_diff(actual, expected)}"))
    if "amount_excl" in table.columns and base is not None and tax is not None and gross is not None:
        expected, actual = rounded(base + tax), rounded(gross)
        if abs(actual - expected) > CENT:
            detail = (f"报价表 {table.where(row)}：不含税金额 {money(base)} + 税额 {money(tax)} = "
                      f"{money(expected)}，表中含税金额 {money(actual)}")
            results.append(_result("L-03", table, [table.node(row, "amount_incl").loc], detail,
                                   f"{table.where(row)}：含税金额与不含税金额＋税额不一致，差异约 {pct_diff(actual, expected)}"))
    return results


def _check_table(table: _Table) -> tuple[QuoteTableCheck, list[CheckResult]]:
    checked, skipped, errors, results = 0, [], 0, []
    total_cell = table.total_node()
    total = parse_number(total_cell.text) if total_cell is not None else None
    info = QuoteTableCheck(table.name, table.file_seq, table.recognized, 0, [], 0, total, None, _currency(table))
    if not table.recognized:
        text = "未识别报价表结构，未做金额核验"
        return info, [_result("L-INFO", table, [table.first_loc], text, text)]
    amounts = []
    tax_results = []
    amount_col = table.columns.get(table.amount, -1)
    merged_amount_rows: set[int] = set()
    if table.spans and amount_col > 0:
        for (r, c), (rs, _cs) in table.spans.items():
            if c == amount_col and rs > 1:
                merged_amount_rows.update(range(r, r + rs))
    for row in table.data_rows:
        qty, price, amount = (parse_number(table.text(row, k)) for k in ("qty", "price", table.amount))
        if row in merged_amount_rows:
            if amount is not None:
                amounts.append(amount)
            continue
        amounts.append(amount)
        if qty is None or price is None or amount is None:
            skipped.append(row)
        else:
            checked += 1
            expected, actual = rounded(qty * price), rounded(amount)
            if abs(actual - expected) > CENT:
                errors += 1
                detail = (f"报价表 {table.where(row)}：数量 {qty} × 单价 {money(price)} = {money(expected)}，"
                          f"表中金额 {money(actual)}，相差 {money(abs(actual - expected))}")
                results.append(_result("L-01", table,
                                       [table.node(row, k).loc for k in (table.amount, "qty", "price")], detail,
                                       f"{table.where(row)}：数量×单价与金额不一致，差异约 {pct_diff(actual, expected)}"))
        tax_results += _tax_checks(table, row)
    has_subtotals = any(table._is_subtotal_row(r) for r in table.rows if r > table.header)
    if total is not None and total_cell is not None and amounts and not has_subtotals and all(x is not None for x in amounts):
        expected, actual = rounded(sum((rounded(x) for x in amounts), Decimal(0))), rounded(total)
        info.total_ok = abs(actual - expected) <= CENT
        if not info.total_ok:
            detail = (f"报价表 {table.name} 合计行（{table.where(table.total_row)}）：各行金额之和 {money(expected)}，"
                      f"合计 {money(actual)}，相差 {money(abs(actual - expected))}")
            results.append(_result("L-02", table, [total_cell.loc], detail,
                                   f"{table.name} 合计行：各行金额之和与合计不一致，差异约 {pct_diff(actual, expected)}"))
    if table.total_row is not None:
        tax_results += _tax_checks(table, table.total_row)
    results += tax_results
    if skipped:
        ending = f"等 {len(skipped)} 行" if len(skipped) > 10 else ""
        text = f"{table.rows_text(skipped[:10])}{ending}数字无法识别，未做金额核验"
        results.append(_result("L-INFO", table, [table.first_loc], text, text))
    # 扫描表格（V34-D-02）：涉及 OCR 数字的不一致只提示核对原件，不计为计算错误
    results = soften_ocr(results, [n for row in table.rows.values() for n in row.values()])
    unsure = [r for r in results if r.unsure == "L-01"]
    errors -= len(unsure)
    if any(r.unsure == "L-02" for r in results):
        info.total_ok = None
    info.rows_checked, info.rows_skipped, info.row_errors, info.rows_unsure = checked, skipped, errors, len(unsure)
    return info, results


def _evaluate_tables(nodes: list[CheckNode], *, grids: list[dict] | None = None) -> tuple[list[QuoteTableCheck], list[CheckResult]]:
    tables, results = [], []
    # 精度随输入长度增加，避免很长但有效的十进制数因默认 28 位精度而被截断。
    with localcontext() as ctx:
        ctx.prec = max(28, sum(len(n.text) for n in nodes) + 8)
        for table in _scan_tables(nodes, grids=grids):
            info, findings = _check_table(table)
            tables.append(info)
            results += findings
    return tables, results


def find_tables(nodes: list[CheckNode], *, grids: list[dict] | None = None) -> list[QuoteTableCheck]:
    return _evaluate_tables(nodes, grids=grids)[0]


def check_tables(nodes: list[CheckNode], files: list[CheckFile], *, grids: list[dict] | None = None) -> tuple[list[QuoteTableCheck], list[CheckResult]]:
    tables, results = _evaluate_tables(nodes, grids=grids)
    for file in files:
        if file.ext in XLSX_EXTS and WARN_FORMULA in file.warnings:
            text = f"F{file.seq} 含未计算的公式，相关金额无法核验"
            results.append(CheckResult("L-INFO", SEVERITY["L-INFO"], [], file.seq, text, text))
        if file.doc_type == "quotation" and not any(t.file_seq == file.seq for t in tables):
            text = f"F{file.seq} 未识别报价表结构，未做金额核验"
            results.append(CheckResult("L-INFO", SEVERITY["L-INFO"], [], file.seq, text, text))
    return tables, results


def check_uppercase(nodes: list[CheckNode]) -> list[CheckResult]:
    """L-04：先接回 PDF 同页的大写金额续行，再比较同节点或同表格行紧邻小写金额。"""
    from app.redaction.detect import find_amounts

    by_cell = {table_cell(n.loc): n for n in nodes if table_cell(n.loc)}

    def amounts(node):
        hits = find_amounts(node.text, "AMOUNT" if table_cell(node.loc) else None)
        return list({(h.start, h.end): h for h in hits if h.value is not None}.values())

    def upper(node, hit):
        return bool(re.search(r"[零壹贰叁肆伍陆柒捌玖拾佰仟]", node.text[hit.start:hit.end]))

    results = []
    for i, node in enumerate(nodes):
        locations = [node.loc]
        if block := _PDF_BLOCK.fullmatch(node.loc):
            text = _UPPER_WRAP.sub(r"\1", node.text)
            if i and (tail := _UPPER_LINE_START.match(text)):
                previous = nodes[i - 1]
                prior_block = _PDF_BLOCK.fullmatch(previous.loc)
                if previous.file_seq == node.file_seq and prior_block and prior_block[1] == block[1]:
                    if head := _UPPER_LINE_END.search(previous.text):
                        text = head["prefix"] + text[tail.end():]
                        locations.append(previous.loc)
            if text != node.text:
                node = replace(node, text=text)
        clean = re.sub(r"(?<=[￥¥])[_＿ \t]+(?=\d)", "", node.text)
        if clean != node.text:
            node = replace(node, text=clean)
        hits = amounts(node)
        arabic = [h for h in hits if not upper(node, h)]
        if _UNREAD_TEN.search(node.text) and not any(upper(node, h) for h in hits):
            # 异常“拾整”通常没有脱敏金额命中；不能因此把资料显示为已核对。
            results.append(CheckResult("L-INFO", "low", locations, node.file_seq, FRAGMENT_NOTE,
                                       FRAGMENT_NOTE, unsure="L-04", incomplete=True))
        for hit in (h for h in hits if upper(node, h)):
            other_node = node
            other = min(arabic, key=lambda h: min(abs(h.start - hit.end), abs(hit.start - h.end))) if arabic else None
            if other is None and (cell := table_cell(node.loc)):
                table, col, row = cell
                number = _col_number(col)
                # Q-93：左右同样紧邻时先左后右；不跨行、表或文件寻找金额。
                for step in (-1, 1):
                    neighbor = next((n for (t, c, r), n in by_cell.items()
                                     if t == table and r == row and _col_number(c) == number + step), None)
                    if neighbor:
                        other = next((h for h in amounts(neighbor) if not upper(neighbor, h)), None)
                        if other is not None:
                            other_node = neighbor
                            break
            if other is None:
                continue
            places = locations if other_node is node else [*locations, other_node.loc]
            if (node.text[hit.start:hit.end] == "拾" and not (
                    _UPPER_LABEL.search(node.text[:hit.start]) and _TEN_END.match(node.text[hit.end:]))):
                results.append(CheckResult("L-INFO", "low", places, node.file_seq, FRAGMENT_NOTE,
                                           FRAGMENT_NOTE, unsure="L-04", incomplete=True))
                continue
            if rounded(hit.value) != rounded(other.value):
                surface = node.text[hit.start:hit.end]
                detail = f"{node.loc}：大写金额“{surface}”= {money(hit.value)}，相邻的小写金额 {money(other.value)}"
                results.append(CheckResult("L-04", SEVERITY["L-04"], places, node.file_seq, detail,
                                           f"{node.loc}：大写金额与相邻的小写金额不一致，差异约 {pct_diff(hit.value, other.value)}"))
    return soften_ocr(results, nodes)
