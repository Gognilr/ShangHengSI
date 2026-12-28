"""初审报价表：按录入顺序的只读转录；Excel 内存生成，不执行公式。"""
import io
import re
from collections import Counter

from openpyxl import Workbook
from openpyxl.cell import Cell
from openpyxl.styles import Alignment, Font

from app.export.bid_docx import _Data


_ARITHMETIC = {"row_calc", "sum_rows", "sum_total", "tax_calc", "uppercase"}
_GAPS = {"pending_scan", "empty_scan", "low_scan_confidence", "unread_file", "scan_limit"}
_RESPONSE = {"yes": "列有响应", "no": "疑似未响应", "missing": "本机未找到", "unclear": "待核原件", "manual": "人工核对"}


def _write(ws, values):
    # 即使外部文件给的投标人/报价以 “=” 开头，也只输出 Excel 字符串。
    cells = []
    for value in values:
        if isinstance(value, str):
            cell = Cell(ws, value=re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", value)[:32767])
            cell.data_type = "s"
            cells.append(cell)
        else:
            cells.append(value)
    # Worksheet.append 维护当前行；不要按每一行重新遍历整张表求 max_row。
    ws.append(cells)


def build_pricing_xlsx(db, task, user):
    data = _Data(db, task, user)
    view, ids = data.view, list(data.names)
    pricing = view["pricing"] or {}
    by_bid = pricing.get("bidders", {})
    mixed = any(price.get("manual_total") for price in by_bid.values())
    conclusion = view["conclusion"]
    items = {str(i["id"]): i["type"] for i in view["items"]}
    critical = {str(r["id"]): r for r in view["requirements"] if r["group"] in ("veto", "substantive")}
    cells = {(str(c["bidder_id"]), str(c["requirement_id"])): c for c in view["cells"]}

    if len(pricing.get("items") or ()) + len(pricing.get("pairs") or ()) + 3 > 1048576 or 2 * len(ids) + 3 > 16384:
        from app.security.errors import AppError
        raise AppError(422, "PRICING_XLSX_TOO_LARGE", "分项数量或投标人数超出 Excel 单表上限，未导出；请分项目核对。")
    book = Workbook()  # 不用 write_only，后者会为 sheet 创建临时写入器。
    ws = book.active
    ws.title = "报价与关键项汇总"
    _write(ws, ("投标人", "文件报价／费率", "含税口径", "税率", "偏离均价", "算术与大小写", "关键条款响应", "覆盖说明"))
    for bid in ids:
        p = by_bid.get(bid, {})
        q = p.get("file_total") if p.get("manual_total") else p.get("total")
        summary = conclusion["bidder_summaries"].get(bid) or {}
        actions = summary.get("manual_actions") or []
        own = [f for f in data.files if str(f.bidder_id) == bid]
        gaps = not own or any(f.parse_error or not f.parser_version or f.warnings for f in own) or any(a["type"] in _GAPS for a in actions)
        unknown = summary.get("state") not in {"complete", "expired"} or not any(c["key"] == "pricing" and c["state"] == "clear" for c in summary.get("checks", []))
        found = sum(items.get(e.get("item_id")) in _ARITHMETIC for e in conclusion["findings"] if bid in e["bidder_ids"])
        check = f"已列 {found} 条核对线索" if found else "待核原件" if gaps or unknown or not q or len(p.get("totals_found", ())) > 1 else "已覆盖范围未列该类异常"
        verdicts = Counter()
        for rid in critical:
            cell = cells.get((bid, rid))
            if not cell or (cell["verdict"] == "yes" and (gaps or cell["cite"] != "verified" or not cell["locs"])):
                verdicts["待核原件"] += 1
            else:
                verdicts[_RESPONSE[cell["verdict"]]] += 1
        rates = list(dict.fromkeys(str(t["rate"]) for t in p.get("tax_pairs", []) if t.get("rate")))
        amounts = p.get("totals_found") or []
        quote = "多处不同报价：" + " / ".join(amounts) if len(amounts) > 1 else q or "未识别"
        _write(ws, (data.name(bid), quote, p.get("tax_basis") or "未记录", p.get("tax_rate") or " / ".join(rates) or "未记录",
                    p.get("not_compared") or ("旧项目比较含人工录入" if mixed else p.get("vs_mean") or "未纳入比较"), check,
                    "；".join(f"{k} {n} 条" for k, n in verdicts.items()) or "无启用的关键条款",
                    "有未读或识读缺口，需对照原件" if gaps else summary.get("coverage_note") or "以本次纳入材料为限"))
    _write(ws, ("仅供初审人员对照原件；不作价格排名、自动否决或中标推荐。",))
    ws.freeze_panes = "B2"
    from openpyxl.utils import get_column_letter
    for i, width in enumerate((30, 24, 18, 16, 25, 28, 38, 42), 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    detail = book.create_sheet("分项报价对齐表")
    coverage = pricing.get("coverage")
    # 旧轮次从未记录完整分母和对齐证据；不能将旧首家前 300 项当作全量。
    if coverage is None:
        _write(detail, ("旧版记录没有逐行口径与覆盖凭据；请重新执行报价检查后导出。",))
    else:
        _write(detail, ("分项", "口径", *(data.name(b) for b in ids), "核对说明",
                        *(f"{data.name(b)}来源" for b in ids)))
        for r in pricing["items"]:
            _write(detail, (r["name"], r["basis"], *(r["prices"].get(b) for b in ids),
                            r["reason"] or ("固定价分项" if r["fixed"] else "同口径可比"),
                            *(r["sources"].get(b) for b in ids)))
        _write(detail, ("已识别分项", coverage["total"], "已列", coverage["available"], "不可比",
                        coverage["incomparable"], "未列", coverage["remaining"]))
        _write(detail, ("报价分项比值", "投标人 A", "投标人 B", "同口径有效单价数", "平均比值", "变异系数", "规律样本数（剔除固定价）"))
        for pair in pricing.get("pairs", []):
            _write(detail, ("分项比值", data.name(pair["a"]), data.name(pair["b"]), pair["aligned"],
                            pair.get("mean_ratio"), pair.get("cv"), pair.get("n")))
    detail.freeze_panes = "C2"
    for i in range(1, detail.max_column + 1):
        detail.column_dimensions[get_column_letter(i)].width = 31 if i == 1 else 24
    for sheet in (ws, detail):
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for row in sheet.iter_rows():
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
    data_out = io.BytesIO()
    book.save(data_out)
    filename = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", task.title) or "项目"
    return f"报价核对表_{filename}_{data.now:%Y%m%d}.xlsx", data_out.getvalue()

