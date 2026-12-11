"""报价表各项确定性校验与真实解析样本的精确 manifest。"""
from decimal import Decimal

import pytest

from app.checks.amounts import check_tables, column_kind, find_tables
from app.checks.model import CheckFile, CheckNode, SEVERITY
from app.redaction.recheck import recheck


def nodes(rows, table="F1-T1", start=1):
    return [CheckNode(f"{table}-R{r}-C{c}", str(value), int(table[1:table.index('-')]), None)
            for r, row in enumerate(rows, start) for c, value in enumerate(row, 1) if value is not None]


def run(rows, **kwargs):
    return check_tables(nodes(rows, **kwargs), [CheckFile(1, True, "docx", "quotation", [])])


@pytest.mark.parametrize(("text", "kind"), [
    ("税率", "rate"), ("Tax Rate", "rate"), ("VAT Rate", "rate"), ("税额", "tax"),
    ("VAT", "tax"), ("Tax", "tax"), ("Unit Price", "price"), ("单价", "price"),
    ("Total Price", "amount"), ("Total Amount", "amount"), ("Subtotal", "amount"),
    ("金额", "amount"), ("Price", "price"), ("Qty", "qty"), ("Quantity", "qty"),
    ("不含税金额", "amount_excl"), ("Amount incl VAT", "amount_incl"),
    ("Amount excl. VAT", "amount_excl"), ("Total incl. Tax", "amount_incl"), ("Unit Price excl. VAT", "price"),
    ("Amount excl.", "amount_excl"), ("Net Amount", "amount_excl"),
    ("含税金额", "amount_incl"), ("Gross Amount", "amount_incl"), ("产品", None),
])
def test_header_priority(text, kind):
    assert column_kind(text) == kind


@pytest.mark.parametrize(("text", "kind"), [
    ("合计", "amount"), ("总计", "amount"), ("总额", "amount"), ("合计（元）", "amount"), ("合计金额", "amount"),
    ("合计含税", "amount_incl"), ("合价", "amount"), ("数量合计", "qty"), ("单价合计", "price"), ("税额合计", "tax"),
])
def test_total_style_header_names(text, kind):
    assert column_kind(text) == kind


def test_total_named_column_is_recognized_and_checked():
    tables, results = run([["项目", "数量", "单价", "合计"], ["A", "2", "5000", "10000"], ["B", "1", "5000", "5001"],
                           ["合计", "", "", "15001"]])
    assert tables[0].recognized and tables[0].rows_checked == 2
    assert [(r.code, r.locs) for r in results] == [("L-01", ["F1-T1-R3-C4", "F1-T1-R3-C2", "F1-T1-R3-C3"])]
    tables, results = run([["项目", "数量", "单价", "合计"], ["A", "2", "5000", "10000"], ["合计", "", "", "9000"]])
    assert [(r.code, r.locs) for r in results] == [("L-02", ["F1-T1-R3-C4"])]


@pytest.mark.parametrize("conf", [0.95, 0.60])
def test_ocr_cells_soften_calc_errors(conf):
    """V34-D-02：扫描表格的数字可能识读错（高置信也会错），算不平只提示核对原件，不计为计算错误。"""
    from dataclasses import replace

    from app.checks.amounts import check_uppercase

    rows = [["数量", "单价", "金额"], ["2", "5000", "10000"], ["1", "5000", "5001"], ["合计", "", "15002"]]
    scanned = [replace(n, ocr_conf=conf) for n in nodes(rows)]
    tables, results = check_tables(scanned, [])
    assert tables[0].row_errors == 0 and tables[0].rows_unsure == 1 and tables[0].total_ok is None
    assert [(r.code, r.unsure, r.severity) for r in results] == [("L-INFO", "L-01", "low"), ("L-INFO", "L-02", "low")]
    assert results[0].locs == ["F1-T1-R3-C3", "F1-T1-R3-C1", "F1-T1-R3-C2"] and "请核对原件" in results[0].detail
    assert ("识读置信度低" in results[0].detail) == (conf < 0.80)
    upper = check_uppercase([CheckNode("F1-PG1-B1", "总价人民币壹万元（¥10,001.00）", 1, None, ocr_conf=conf)])
    assert [(r.code, r.unsure) for r in upper] == [("L-INFO", "L-04")]


def test_vat_labelled_amount_columns_are_recognized():
    tables, results = run([["Item", "Qty", "Unit Price", "Amount excl. VAT", "VAT Rate", "VAT", "Amount incl. VAT"],
                           ["A", "10", "100.00", "1000.00", "13%", "130.00", "1130.00"],
                           ["B", "10", "100.00", "1000.00", "13%", "100.00", "1100.00"]])
    assert tables[0].recognized and tables[0].rows_checked == 2
    assert [(r.code, r.locs) for r in results] == [("L-03", ["F1-T1-R3-C6"])]


@pytest.mark.parametrize(("amount", "bad"), [("52,400", True), ("52,000", False), ("52,000.01", False),
                                                  ("52,000.02", True)])
def test_row_amount_and_cent_tolerance(amount, bad):
    tables, results = run([["数量", "单价", "金额"], ["100", "520", amount]])
    assert tables[0].recognized and tables[0].rows_checked == 1
    assert tables[0].row_errors == int(bad)
    assert [r.code for r in results] == (["L-01"] if bad else [])
    if bad:
        assert results[0].locs == ["F1-T1-R2-C3", "F1-T1-R2-C1", "F1-T1-R2-C2"]
        assert "52,000.00" in results[0].detail


def test_product_rounding_and_total_include_rounded_rows():
    tables, results = run([["数量", "单价", "金额"], ["3", "0.335", "1.005"], ["2", "0.335", "0.67"],
                           ["合计", "", "1.68"], ["99", "99", "0"]])
    assert not results and tables[0].total_ok is True and tables[0].rows_checked == 2


@pytest.mark.parametrize(("total", "codes"), [("30", []), ("30.01", []), ("30.02", ["L-02"])])
def test_total_check(total, codes):
    tables, results = run([["项目", "数量", "单价", "金额"], ["甲", "2", "5", "10"],
                           ["乙", "4", "5", "20"], ["", "合计", "", total], ["忽略", "9", "9", "0"]])
    assert [r.code for r in results] == codes
    assert tables[0].total_ok == (not codes)
    if codes:
        assert results[0].locs == ["F1-T1-R4-C4"]


def test_missing_amount_disables_total_and_does_not_hide_bad_row():
    tables, results = run([["数量", "单价", "金额"], ["100", "520", "待定"], ["合计", "", "0"]])
    assert tables[0].rows_skipped == [2] and tables[0].total_ok is None
    assert [r.code for r in results] == ["L-INFO"]
    assert "第 2 行" in results[0].detail


def test_no_total_is_not_a_failed_total_check():
    tables, results = run([["数量", "单价", "金额"], ["2", "5", "10"]])
    assert not results and tables[0].total is None and tables[0].total_ok is None


@pytest.mark.parametrize(("tax", "gross", "count"), [("1300", "11300", 0), ("1200", "11200", 1),
                                                            ("1300", "11400", 1), ("1200", "11300", 2)])
def test_tax_and_gross_checks(tax, gross, count):
    _, results = run([["数量", "单价", "不含税金额", "税率", "税额", "含税金额"],
                      ["10", "1000", "10000", "13%", tax, gross]])
    assert [r.code for r in results] == ["L-03"] * count
    assert all(r.locs in (["F1-T1-R2-C5"], ["F1-T1-R2-C6"]) for r in results)


def test_tax_on_total_and_rate_spellings():
    _, results = run([["项目", "数量", "单价", "金额", "税率", "税额"],
                      ["甲", "2", "5000", "10000", "0.13", "1300"],
                      ["Total", "", "", "10000", "13", "1200"]])
    assert [r.code for r in results] == ["L-03"]
    assert results[0].locs == ["F1-T1-R3-C6"]


def test_incomplete_structure_and_header_scan_bounds():
    tables, results = run([["单价", "金额"], ["520", "52000"]])
    assert not tables[0].recognized and [r.code for r in results] == ["L-INFO"]
    assert results[0].locs == ["F1-T1-R1-C1"]
    assert run([["数量", "单价", "金额"], ["1", "1", "1"]], start=10)[0][0].recognized
    tables, results = run([["数量", "单价", "金额"], ["1", "1", "1"]], start=11)
    assert not tables and [r.code for r in results] == ["L-INFO"] and not results[0].locs


def test_complete_header_preferred_to_earlier_incomplete_and_leftmost_column():
    n = nodes([["单价", "", ""], ["数量", "单价", "金额", "金额"], ["2", "5", "10", "99"]])
    tables, results = check_tables(n, [CheckFile(1, True, "docx", None, [])])
    assert tables[0].recognized and not results


def test_skip_list_limited_and_formula_warning_only_xlsx():
    n = nodes([["数量", "单价", "金额"]] + [["待定", "520", "52000"]] * 12)
    files = [CheckFile(1, True, "xlsx", "quotation", ["含未计算的公式，相关单元格未读取"])]
    from app.parsing.xlsx import WARN_FORMULA
    files[0].warnings[:] = [WARN_FORMULA]
    _, results = check_tables(n, files)
    assert len(results) == 2 and "等 12 行" in results[0].detail
    assert "第 2、3、4、5、6、7、8、9、10、11 行" in results[0].detail
    assert results[1].locs == [] and "含未计算的公式" in results[1].detail
    assert check_tables([], [CheckFile(1, True, "docx", "contract", [WARN_FORMULA])]) == ([], [])


def test_xlsx_columns_sort_numerically_and_currency_falls_back_to_header():
    n = [CheckNode(f"F2-S1-{col}{row}", text, 2, None) for row, entries in [
        (1, [("AA", "数量"), ("AB", "单价 USD"), ("AC", "金额"), ("B", "项目")]),
        (2, [("AA", "2"), ("AB", "5"), ("AC", "11"), ("B", "虚构产品")]),
    ] for col, text in entries]
    tables, results = check_tables(n, [CheckFile(2, False, "xlsx", "quotation", [])])
    assert tables[0].currency == "USD" and tables[0].table == "F2-S1"
    assert results[0].locs[0] == "F2-S1-AC2"
    assert find_tables(n) == tables


def test_unparseable_cells_and_missing_structure_are_explicit():
    _, results = run([["数量", "单价", "金额"], ["1", "无法识别", "待定"]])
    assert [r.code for r in results] == ["L-INFO"]
    assert "第 2 行" in results[0].ai_summary
    assert check_tables(nodes([["备注", "日期"]]), [CheckFile(1, True, "docx", "contract", [])]) == ([], [])


def test_currency_from_values_precedes_header_and_total_requires_whole_word():
    tables, results = run([["项目", "数量", "单价 EUR", "金额 EUR"],
                           ["Totally fictional", "1", "USD 5", "USD 5"],
                           ["Subtotal", "1", "5", "5"], ["Total", "", "", "USD 10"]])
    assert not results and tables[0].currency == "USD" and tables[0].rows_checked == 2
    assert tables[0].total_ok is True


def test_incomplete_qty_amount_table_is_only_a_hint_and_unknown_tax_is_not_guessed():
    tables, results = run([["数量", "金额"], ["2", "10"], ["合计", "9"]])
    assert not tables[0].recognized and [r.code for r in results] == ["L-INFO"]
    _, results = run([["数量", "单价", "金额", "税率", "税额"], ["2", "5", "10", "待定", "20"]])
    assert not results


def test_summary_has_only_fixed_text_positions_and_percentages():
    _, results = run([["项目", "数量", "单价", "金额", "税率", "税额"],
                      ["星河虚构进出口有限公司", "100", "USD 520", "USD 52400", "13%", "6700"],
                      ["合计", "", "", "USD 50000", "13%", "6400"]])
    for r in results:
        assert r.severity == SEVERITY[r.code]
        assert recheck(r.ai_summary, real_values=["星河虚构进出口有限公司", "520", "52400", "6700", "50000"], terms=[]) == []
        assert not any(x in r.ai_summary for x in ("52,400.00", "52400", "52,000.00", "52000", "6,700.00", "6700", "USD 520"))


def test_a01_fixture_manifest_matches_all_results_exactly():
    from collections import Counter
    from pathlib import Path

    import yaml

    from app.parsing.docx import parse_docx
    from app.parsing.pdf import parse_pdf
    from app.parsing.xlsx import parse_xlsx

    root = Path(__file__).parent / "fixtures" / "checks"
    manifest = yaml.safe_load((root / "manifest.yaml").read_text(encoding="utf-8"))
    for entry in manifest["samples"]:
        path = root / entry["file"]
        parser = {".xlsx": parse_xlsx, ".docx": parse_docx, ".pdf": parse_pdf}[path.suffix]
        parsed = parser(path.read_bytes(), 1)
        ns = [CheckNode(n.loc, n.text, 1, n.clause_no) for n in parsed.nodes if n.part == "body"]
        _, results = check_tables(ns, [CheckFile(1, True, path.suffix[1:], entry["doc_type"], parsed.warnings)])
        assert Counter((r.code, tuple(r.locs)) for r in results) == Counter(
            (x["code"], tuple(x["locs"])) for x in entry["expected"] if x["code"] in {"L-01", "L-02", "L-03", "L-INFO"}), path.name
        from app.redaction.engine import NodeIn, compute
        values = list(compute([NodeIn(n.loc, n.text, n.clause_no) for n in ns], "sales").mapping.values())
        for r in results:
            assert recheck(r.ai_summary, real_values=values, terms=[]) == [], (path.name, r.ai_summary)
            # 只在 detail 的金额格式片段中取数，避免把允许出现的行号误当作绝对金额。
            import re
            for value in re.findall(r"[\d,]+\.\d{2}(?!\d)", r.detail):
                assert value not in r.ai_summary and value.replace(",", "") not in r.ai_summary


@pytest.mark.parametrize(("text", "count"), [
    ("人民币850000元，大写捌拾万元整", 1), ("人民币800000元，大写捌拾万元整", 0),
    ("人民币80万元，大写捌拾万元整", 0), ("大写捌拾万元整，其他条款", 0),
    ("大写捌拾万元整，人民币800000元；保证金人民币900000元", 0),
    ("人民币800000.01元，大写捌拾万元整", 1),
])
def test_t05_uppercase_amounts(text, count):
    from app.checks.amounts import check_uppercase
    results = check_uppercase([CheckNode("F1-P1", text, 1, None)])
    assert len(results) == count
    for r in results:
        assert r.code == "L-04" and r.locs == ["F1-P1"]
        assert recheck(r.ai_summary, real_values=["800000", "850000", "捌拾万元整"], terms=[]) == []


def test_uppercase_only_uses_immediate_same_row_cells():
    from app.checks.amounts import check_uppercase
    ns = nodes([["850000", "捌拾万元整", "700000"]])
    results = check_uppercase(ns)
    assert len(results) == 1 and "850,000.00" in results[0].detail
    assert not check_uppercase(nodes([["850000"], ["捌拾万元整"]]))


def test_uppercase_pdf_amount_continues_on_next_line():
    from app.checks.amounts import check_uppercase

    head = "响应报价（大写）贰万伍仟叁佰贰"
    tail = "拾元整（￥25320）"
    first = CheckNode("F1-PG1-B1", head, 1, None, ocr_conf=0.96)
    second = CheckNode("F1-PG1-B2", tail, 1, None)
    assert not check_uppercase([CheckNode(first.loc, head + "\n" + tail, 1, None)])
    assert not check_uppercase([first, second])
    padded = CheckNode(first.loc, "响应报价（大写） _贰万伍仟叁佰贰_", 1, None)
    [match] = check_uppercase([padded, CheckNode(second.loc, "_拾元整（￥_25330_）", 1, None)])
    assert match.code == "L-04" and "25,320.00" in match.detail and match.locs == [second.loc, first.loc]

    wrong = CheckNode(second.loc, "拾元整（￥25330）", 1, None)
    [result] = check_uppercase([first, wrong])
    assert result.unsure == "L-04" and "25,320.00" in result.detail
    assert result.locs == [second.loc, first.loc]
    [fragment] = check_uppercase([first, CheckNode("F1-PG2-B1", tail, 1, None)])
    assert fragment.incomplete and fragment.locs == ["F1-PG2-B1"]
    assert "10.00" not in fragment.detail


@pytest.mark.parametrize("text,expected", [
    ("拾元整（￥12080）的报价总价", "fragment"), ("拾整（￥_12080_）的报价总价", "fragment"),
    ("大写：拾元整（￥11）", "difference"), ("人民币壹拾元整（￥10）", "equal"),
])
def test_bid_uppercase_requires_complete_amount(text, expected):
    from app.checks.amounts import check_uppercase
    result = check_uppercase([CheckNode("F1-PG2-B2", text, 1, None)])
    if expected == "equal":
        assert not result
    elif expected == "difference":
        assert len(result) == 1 and result[0].code == "L-04" and not result[0].unsure
    else:
        assert len(result) == 1 and result[0].incomplete and result[0].unsure == "L-04"
        assert "10.00" not in result[0].detail


def test_formula_warning_for_all_xlsx_parsed_formats():
    """公式警告按“解析为 xlsx”判断：xlsx、xls、et 报，docx、doc、wps、rtf、pdf 不报。"""
    from app.parsing.xlsx import WARN_FORMULA
    for ext in ("xlsx", "xls", "et"):
        _, results = check_tables([], [CheckFile(1, True, ext, "contract", [WARN_FORMULA])])
        assert len(results) == 1 and "含未计算的公式" in results[0].detail, ext
    for ext in ("docx", "doc", "wps", "rtf", "pdf"):
        assert check_tables([], [CheckFile(1, True, ext, "contract", [WARN_FORMULA])]) == ([], []), ext
