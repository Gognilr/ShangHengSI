"""T-50：仅接受价格代号，本地 Decimal 计算；结果结构不保存价格真实值。"""
import json
from decimal import Decimal

import pytest
import uuid
import httpx
from sqlalchemy import select
from app.db.models import AssistantMessage, DocNode, LlmCall, RedactionItem, TaskFile
from app.db.base import utcnow
from app.redaction import engine
from app.security import crypto
from app.llm import gateway
from tests.review_support import configure_model, env  # noqa: F401
from tests.test_assistant_chat import BASE, conversation, run  # noqa: F401
from tests.test_tasks_api import files_dir  # noqa: F401

MAPPING = {"[[ORG_1]]": "虚构甲公司", "[[ORG_2]]": "虚构乙公司", "[[PRICE_1]]": "USD 10.00",
           "[[PRICE_2]]": "USD 12.50", "[[AMT_1]]": "USD 1000.00", "[[AMT_2]]": "USD 1250.00"}


def data(currency="USD", price="[[PRICE_2]]"):
    return {"suppliers": [{"file": 1, "name": "[[ORG_1]]", "currency": "USD", "terms": "FOB"},
                          {"file": 2, "name": "[[ORG_2]]", "currency": currency, "terms": "CIF"}],
            "rows": [{"item": "虚构不锈钢管304", "unit": "米", "quotes": [
                {"file": 1, "qty": "100", "unit_price": "[[PRICE_1]]", "amount": "[[AMT_1]]"},
                {"file": 2, "qty": "100", "unit_price": price, "amount": "[[AMT_2]]"}]}], "notes": "交期不同"}


def evidence_for(mapping):
    """独立纯函数控制：行来源由测试夹具给出，不把模型声明当证据。"""
    result = {}
    for seq in (1, 2):
        price, amount = f"[[PRICE_{seq}]]", f"[[AMT_{seq}]]"
        from app.checks.numbers import parse_number
        currency = "EUR" if seq == 2 and not mapping[price].startswith("USD") and not mapping[amount].startswith("USD") else "USD"
        result[seq] = [{"aliases": {"虚构不锈钢管304"}, "unit": "米", "qty": "100",
                        "source": f"F{seq}-T1-R2-C7", "basis": 1 if currency == "USD" else 2,
                        "currency": currency, "reason": "",
                        "values": {"unit_price": (price, parse_number(mapping[price])), "amount": (amount, parse_number(mapping[amount]))}}]
    return result


def test_t50_7_decimal_min_difference_and_totals():
    from app.assistant.compare import normalize, calculate
    normalized = normalize(json.dumps(data()), MAPPING, [1, 2], evidence=evidence_for(MAPPING))
    result = calculate(normalized, MAPPING)
    row = result["rows"][0]
    assert row["minimum_files"] == [1]
    assert row["quotes"][1]["difference_pct"] == Decimal("25.0")
    assert result["totals"][1]["amount"] == Decimal("1000.00")
    assert result["totals"][2]["amount"] == Decimal("1250.00")
    stored = json.dumps(normalized, ensure_ascii=False)
    assert "10.00" not in stored and "12.50" not in stored and "1250.00" not in stored
    assert "虚构甲公司" not in stored


@pytest.mark.parametrize("price", ["12.5", "[[PRICE_99]]", "[[AMT_2]]", 12.5])
def test_t50_8_literal_or_unknown_prices_unverifiable(price):
    from app.assistant.compare import normalize, calculate
    result = calculate(normalize(data(price=price), MAPPING, [1, 2], evidence=evidence_for(MAPPING)), MAPPING)
    assert result["rows"][0]["quotes"][1]["status"] == "无法核对"
    assert result["totals"][2]["status"] == "不完整"


def test_t50_9_different_currencies():
    from app.assistant.compare import normalize, calculate
    mapping = {**MAPPING, "[[PRICE_2]]": "12.50", "[[AMT_2]]": "1250.00"}
    result = calculate(normalize(data(currency="EUR"), mapping, [1, 2], evidence=evidence_for(mapping)), mapping)
    assert result["rows"][0]["status"] == "币种不同"
    assert all(q["difference_pct"] is None for q in result["rows"][0]["quotes"])


@pytest.mark.parametrize("payload", ["not-json", "[]", {"suppliers": [], "rows": []}, data()])
def test_t50_10_invalid_json_or_file_reference(payload):
    from app.assistant.compare import normalize
    with pytest.raises(ValueError):
        normalize(payload, MAPPING, [1, 3])


def test_zero_price_does_not_divide_by_zero():
    from app.assistant.compare import normalize, calculate
    mapping = {**MAPPING, "[[PRICE_1]]": "USD 0.00"}
    result = calculate(normalize(data(), mapping, [1, 2], evidence=evidence_for(mapping)), mapping)
    assert result["rows"][0]["minimum_files"] == [1]
    assert all(q["difference_pct"] is None for q in result["rows"][0]["quotes"])


def test_source_currency_precedes_model_currency_and_incomplete_has_no_minimum():
    from app.assistant.compare import normalize, calculate
    result = calculate(normalize(data(currency="EUR"), MAPPING, [1, 2], evidence=evidence_for(MAPPING)), MAPPING)
    assert result["rows"][0]["status"] == "可核对"
    assert result["rows"][0]["quotes"][1]["currency"] == "USD"
    missing = data()
    missing["rows"][0]["quotes"].pop()
    result = calculate(normalize(missing, MAPPING, [1, 2], evidence=evidence_for(MAPPING)), MAPPING)
    assert result["rows"][0]["minimum_files"] == []
    assert result["totals"][2]["status"] == "不完整"


def test_large_scale_difference_preserves_decimal_precision():
    from decimal import localcontext
    from app.assistant.compare import normalize, calculate
    tiny = "0." + "0" * 39 + "1"
    mapping = {**MAPPING, "[[PRICE_1]]": "USD " + tiny, "[[PRICE_2]]": "USD 1.00"}
    result = calculate(normalize(data(), mapping, [1, 2], evidence=evidence_for(mapping)), mapping)
    with localcontext() as ctx:
        ctx.prec = 100
        expected = ((Decimal(1) - Decimal(tiny)) / Decimal(tiny) * Decimal(100)).quantize(Decimal("0.1"))
    assert result["rows"][0]["quotes"][1]["difference_pct"] == expected


def confirmed_cell(db, tid, file, loc, order, raw, red):
    """构造一致的已确认替换位置：原始单元、代号文本与替换区间必须来自同一行。"""
    db.add(DocNode(task_id=uuid.UUID(tid), file_id=file.id, loc=loc, ord=order, kind="table_cell",
                   part="body", text_enc=crypto.encrypt_text(raw), redacted_text=red))
    if red.startswith(("[[PRICE_", "[[AMT_")):
        db.add(RedactionItem(task_id=uuid.UUID(tid), loc=loc, char_start=0, char_end=len(raw),
                             category="PRICE" if red.startswith("[[PRICE_") else "AMOUNT",
                             placeholder=red, detected_by="amount"))


def compare_input(sm, tid):
    with sm() as db:
        first = db.scalar(select(TaskFile).where(TaskFile.task_id == uuid.UUID(tid)))
        node = db.scalar(select(DocNode).where(DocNode.file_id == first.id))
        node.text_enc = crypto.encrypt_text("虚构分项报价")
        node.redacted_text = "虚构分项报价"
        db.query(RedactionItem).filter(RedactionItem.task_id == uuid.UUID(tid)).delete()
        second = TaskFile(task_id=uuid.UUID(tid), seq=2, is_main=False, original_name="虚构第二家.xlsx", ext="xlsx",
                          size_bytes=1, sha256="0" * 64, storage_key=uuid.uuid4().hex, confirmed_at=utcnow())
        db.add(second)
        db.flush()
        for f in (first, second):
            price, amount = f"[[PRICE_{f.seq}]]", f"[[AMT_{f.seq}]]"
            lines = [["编码", "品名", "规格", "单位", "标段", "数量", "含税单价(USD)", "合价"],
                     ["K001", "虚构不锈钢管304", "304", "米", "一标段", "100", price, amount]]
            for r, values in enumerate(lines, 1):
                for col, value in enumerate(values, 1):
                    original = MAPPING.get(value, value)
                    confirmed_cell(db, tid, f, f"F{f.seq}-T1-R{r}-C{col}", r*10+col, original, value)
        engine.write_full_map(db, uuid.UUID(tid), MAPPING)
        db.commit()
        return {"template": "compare", "params": {"file_ids": [str(first.id), str(second.id)]}}


@pytest.mark.parametrize("bad", [False, True])
def test_t50_7_10_non_stream_compare_end_to_end(conversation, db_sessionmaker, monkeypatch, bad):
    from app.admin.settings_store import set_setting
    c, h, tid, _ = conversation
    body = compare_input(db_sessionmaker, tid)
    with db_sessionmaker() as db:
        configure_model(db, "model.extra_params", {"stream": True, "response_format": {"type": "text"}}, None)
        db.commit()
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "not-json" if bad else json.dumps(data())}}],
                                        "usage": {"prompt_tokens": 12, "completion_tokens": 8}})

    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(handle))
    response = c.post(f"{BASE}/{tid}/messages", headers=h, json=body)
    assert response.status_code == 201, response.text
    mid = response.json()["assistant"]["id"]
    run(db_sessionmaker, tid)
    request = json.loads(requests[0].content)
    assert request["stream"] is False and request["response_format"] == {"type": "json_object"}
    with db_sessionmaker() as db:
        reply = db.get(AssistantMessage, mid)
        if bad:
            assert (reply.status, reply.error_code) == ("failed", "BAD_RESPONSE")
            assert (reply.tokens_in, reply.tokens_out) == (12, 8)
        else:
            assert reply.status == "done" and reply.extras["compare"]["rows"]
            stored = json.dumps(reply.extras)
            for price in ("10.00", "12.50", "1000.00", "1250.00"):
                assert price not in stored
                assert all(price not in (call.request_text or "") + (call.response_text or "") for call in db.scalars(select(LlmCall)))
    if not bad:
        items = c.get(f"{BASE}/{tid}/messages").json()["items"]
        comparison = next(m["compare"] for m in items if m["id"] == mid)
        assert comparison["rows"][0]["quotes"][1]["difference_pct"] == "25.0"
        assert comparison["totals"]["1"]["amount"] == "1000.00"
    assert len(requests) == 1


@pytest.mark.parametrize("http_status, expected", [(503, "DELIVERY_UNKNOWN"), (403, "HTTP_ERROR")])
def test_compare_does_not_retry_http_failure(conversation, db_sessionmaker, monkeypatch, http_status, expected):
    c, h, tid, _ = conversation
    body = compare_input(db_sessionmaker, tid)
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(http_status, text="虚构错误")

    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(handle))
    response = c.post(f"{BASE}/{tid}/messages", headers=h, json=body)
    assert response.status_code == 201
    run(db_sessionmaker, tid)
    assert len(requests) == 1
    with db_sessionmaker() as db:
        reply = db.get(AssistantMessage, response.json()["assistant"]["id"])
        assert (reply.status, reply.error_code) == ("failed", expected)
        assert not reply.content_redacted and "compare" not in reply.extras
        calls = list(db.scalars(select(LlmCall).where(LlmCall.task_id == uuid.UUID(tid), LlmCall.purpose == "assist")))
        assert len(calls) == 1
        call = calls[0]
        assert (call.status, call.error_code) == ("error", expected)
        assert call.cost is None and call.tokens_in == call.tokens_out == 0
        assert call.request_text_enc is call.response_text_enc is call.restore_enc is None
    shown = next(m for m in c.get(f"{BASE}/{tid}/messages").json()["items"] if m["id"] == response.json()["assistant"]["id"])
    assert shown.get("compare") is None and not shown["content"]
    assert shown["error"] == gateway.MESSAGES[expected]
    if http_status == 503:
        assert "不明" in shown["error"] and "核对" in shown["error"] and "重试" in shown["error"]


def test_d05_confirmed_file_and_row_codes_at_assistant_and_export(conversation, db_sessionmaker, monkeypatch):
    """同一组 D04 两份虚构报价，模拟模型在一轮内给出四种对照；不允许只按合法代号或金额判归属。"""
    import io
    from openpyxl import load_workbook
    from tests.test_v38_bid_and_consistency import d04_quote_lines

    c, h, tid, _ = conversation
    body = compare_input(db_sessionmaker, tid)
    quotes, values, tokens, places = {}, {}, {}, {}
    with db_sessionmaker() as db:
        # 仅对模型替身加大本次测试读入预算，以容纳两张完整虚构清单；生产配置不改。
        configure_model(db, "model.chunk_chars", 250000)
        files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == uuid.UUID(tid)).order_by(TaskFile.seq)))
        db.query(RedactionItem).filter(RedactionItem.task_id == uuid.UUID(tid)).delete()
        for f in files:
            db.query(DocNode).filter(DocNode.file_id == f.id).delete()
            order = range(1, 302) if f.seq == 1 else reversed(range(1, 303))
            for r, line in enumerate(d04_quote_lines(f.seq, order), 1):
                model = {}
                for col, raw in enumerate(line, 1):
                    prefix = {7: "PRICE", 8: "AMT"}.get(col) if r > 1 else None
                    red = raw
                    if prefix and raw:
                        key = prefix, raw
                        if key not in tokens:
                            tokens[key] = f"[[{prefix}_{len(tokens)+1}]]"
                            values[tokens[key]] = raw
                        red = tokens[key]
                        model["unit_price" if col == 7 else "amount"] = red
                    loc = f"F{f.seq}-T1-R{r}-C{col}"
                    if col == 7 and r > 1:
                        places[f.seq, line[0]] = loc
                    confirmed_cell(db, tid, f, loc, r*10+col, raw, red)
                if r > 1:
                    quotes.setdefault(line[0], {})[f.seq] = {"file": f.seq, "qty": "2", **model}
        engine.write_full_map(db, uuid.UUID(tid), values)
        db.commit()

    # K003 跨家交换，K004/K005 同文件互换；K001/K002 合法的同价异品共享了同一真实代号。
    def exchange(old, new):
        a, b = quotes[old[0]][old[1]], quotes[new[0]][new[1]]
        a["unit_price"], b["unit_price"] = b["unit_price"], a["unit_price"]
    exchange(("K003", 1), ("K003", 2))
    exchange(("K004", 1), ("K005", 1))
    response = {"suppliers": [{"file": f, "name": f"文件 {f}", "currency": "CNY", "terms": ""} for f in (1, 2)],
                "rows": [{"item": key, "unit": "件", "quotes": list(q.values())} for key, q in sorted(quotes.items())],
                "notes": ""}
    calls = []
    def model(req):
        calls.append(req)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(response, ensure_ascii=False)}}],
                                         "usage": {"prompt_tokens": 32, "completion_tokens": 16}})
    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(model))
    created = c.post(f"{BASE}/{tid}/messages", headers=h, json=body)
    assert created.status_code == 201, created.text
    mid = created.json()["assistant"]["id"]
    run(db_sessionmaker, tid)
    assert len(calls) == 1
    reply = next(m for m in c.get(f"{BASE}/{tid}/messages").json()["items"] if m["id"] == mid)
    assert reply["status"] == "done"
    by = {r["item"]: r for r in reply["compare"]["rows"]}
    assert len(by) == 303  # K009 的乙家计量单位不同，未被模型归属的物理行另列
    gap, = [r for r in by.values() if r["item"].startswith("K009（未核对原件行：")]
    assert gap["minimum_files"] == [] and gap["quotes"][0]["source"] == places[2, "K009"]
    for key in ("K001", "K002"):
        assert sorted(by[key]["minimum_files"]) == [1, 2]
        assert all(Decimal(q["unit_price"]) == 12 and Decimal(q["amount"]) == 24 for q in by[key]["quotes"])
    for key in ("K003", "K004", "K005", "K008", "K009", "K010", "K011", "K302"):
        assert by[key]["minimum_files"] == []
        assert all(q["difference_pct"] is None for q in by[key]["quotes"])
    assert by["K301"]["minimum_files"] == [1]
    export = c.get(f"{BASE}/{tid}/messages/{mid}/export?format=xlsx")
    assert export.status_code == 200
    cells = list(load_workbook(io.BytesIO(export.content)).active.values)
    for key in ("K001", "K002", "K003", "K301"):
        actual = [r for r in cells if r[0] == key]
        assert len(actual) == 2
        for q in by[key]["quotes"]:
            assert q["source"] == places[q["file"], key]
            row, = [r for r in actual if q["source"] in r]
            assert row[3] == (Decimal(q["unit_price"]) if q["unit_price"] is not None else None)
    # 同一文件同一合法代号不能被新映射静默改写。旧回执不足时可降级，不允许借实时值。
    with db_sessionmaker() as db:
        engine.write_full_map(db, uuid.UUID(tid), {**values, tokens["PRICE", "12.00"]: "999.99"})
        db.commit()
    replay = next(m for m in c.get(f"{BASE}/{tid}/messages").json()["items"] if m["id"] == mid)
    first = next(r for r in replay["compare"]["rows"] if r["item"] == "K001")
    assert all(q["unit_price"] is None or Decimal(q["unit_price"]) == 12 for q in first["quotes"])



def test_d05_old_comparison_without_accepted_call_not_rebuilt():
    from app.assistant.compare import normalize, calculate
    old = normalize(data(), MAPPING, [1, 2], evidence=evidence_for(MAPPING))
    old.pop("provenance")
    assert not calculate(old, MAPPING)["rows"][0]["minimum_files"]
    assert all(q["unit_price"] is None for q in calculate(old, MAPPING)["rows"][0]["quotes"])

@pytest.mark.parametrize("has_qty", [True, False])
def test_d05_amount_only_second_table_cannot_disappear_from_comparison(conversation, db_sessionmaker, monkeypatch, has_qty):
    """固定2家：甲泵100另有安装费30；乙泵120。模型漏掉甲的整张只有合价的明细表。"""
    import io
    from openpyxl import load_workbook

    c, h, tid, _ = conversation
    request = compare_input(db_sessionmaker, tid)
    mapping = {**MAPPING, "[[PRICE_1]]": "USD 100.00", "[[AMT_1]]": "USD 100.00",
               "[[PRICE_2]]": "USD 120.00", "[[AMT_2]]": "USD 120.00", "[[AMT_3]]": "USD 30.00"}
    with db_sessionmaker() as db:
        files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == uuid.UUID(tid)).order_by(TaskFile.seq)))
        db.query(RedactionItem).filter(RedactionItem.task_id == uuid.UUID(tid)).delete()
        for f in files:
            db.query(DocNode).filter(DocNode.file_id == f.id).delete()
            tables = [[["编码", "品名", "规格", "单位", "标段", "数量", "含税单价(USD)", "合价"],
                       ["P01", "虚构泵", "X1", "件", "一标段", "1", f"[[PRICE_{f.seq}]]", f"[[AMT_{f.seq}]]"]]]
            if f.seq == 1:
                tables.append([["品名", "数量", "金额(USD)"], ["安装费", "1", "[[AMT_3]]"]] if has_qty
                              else [["品名", "金额(USD)"], ["安装费", "[[AMT_3]]"]])
            for t, lines in enumerate(tables, 1):
                for r, values in enumerate(lines, 1):
                    for col, value in enumerate(values, 1):
                        confirmed_cell(db, tid, f, f"F{f.seq}-T{t}-R{r}-C{col}", t*100+r*10+col,
                                       mapping.get(value, value), value)
        engine.write_full_map(db, uuid.UUID(tid), mapping)
        db.commit()
    answer = data()
    answer["rows"] = [{"item": "虚构泵", "unit": "件", "quotes": [
        {"file": seq, "qty": "1", "unit_price": f"[[PRICE_{seq}]]", "amount": f"[[AMT_{seq}]]"} for seq in (1, 2)
    ]}]
    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(lambda req: httpx.Response(
        200, json={"choices": [{"message": {"content": json.dumps(answer, ensure_ascii=False)}}],
                   "usage": {"prompt_tokens": 12, "completion_tokens": 8}})))
    created = c.post(f"{BASE}/{tid}/messages", headers=h, json=request)
    assert created.status_code == 201, created.text
    mid = created.json()["assistant"]["id"]
    run(db_sessionmaker, tid)
    reply = next(m for m in c.get(f"{BASE}/{tid}/messages").json()["items"] if m["id"] == mid)
    assert reply["status"] == "done"
    comparison = reply["compare"]
    pump, omitted = comparison["rows"]
    assert pump["item"] == "虚构泵" and pump["minimum_files"] == [1]  # 仅泵本身可比较；不等于整份报价较低
    assert omitted["item"] == "安装费" and omitted["minimum_files"] == []
    source = "F1-T2-R2-C3" if has_qty else "F1-T2-R2-C2"
    assert omitted["quotes"][0]["source"] == source and omitted["quotes"][0]["amount"] is None
    assert comparison["totals"]["1"]["status"] == "不完整" and comparison["totals"]["1"]["amount"] is None
    export = c.get(f"{BASE}/{tid}/messages/{mid}/export?format=xlsx")
    assert export.status_code == 200
    rows = list(load_workbook(io.BytesIO(export.content)).active.values)
    fee, = [row for row in rows if row[0] == "安装费"]
    assert fee[3:6] == (None, None, None) and fee[6] == source and fee[8] == source
    total, = [row for row in rows if row[0] == "合计" and row[1] == "文件 1"]
    assert total[4] == "不完整"



@pytest.mark.parametrize("amount_header, amount_value, valid", [
    ("金额（万元）", "1", False),
    ("金额（元）", "10000", True),
    ("金额（USD）", "10000", False),
    ("金额", "10000", False),
])
def test_d05_amount_column_uses_its_own_currency_and_scale(conversation, db_sessionmaker, monkeypatch,
                                                         amount_header, amount_value, valid):
    c, h, tid, _ = conversation
    request = compare_input(db_sessionmaker, tid)
    values = {"[[PRICE_1]]": "10000", "[[PRICE_2]]": "12000",
              "[[AMT_1]]": amount_value, "[[AMT_2]]": "12000"}
    with db_sessionmaker() as db:
        files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == uuid.UUID(tid)).order_by(TaskFile.seq)))
        db.query(RedactionItem).filter(RedactionItem.task_id == uuid.UUID(tid)).delete()
        for f in files:
            db.query(DocNode).filter(DocNode.file_id == f.id).delete()
            labels = ["编码", "品名", "规格", "单位", "标段", "数量", "含税单价（元）",
                      amount_header if f.seq == 1 else "金额（元）"]
            content = ["P01", "虚构泵", "X1", "件", "一标段", "1", f"[[PRICE_{f.seq}]]", f"[[AMT_{f.seq}]]"]
            for r, line in enumerate([labels, content], 1):
                for col, raw in enumerate(line, 1):
                    confirmed_cell(db, tid, f, f"F{f.seq}-T1-R{r}-C{col}", r*10+col,
                                   values.get(raw, raw), raw)
        engine.write_full_map(db, uuid.UUID(tid), values)
        db.commit()
    answer = data(currency="CNY")
    answer["rows"] = [{"item": "虚构泵", "unit": "件", "quotes": [
        {"file": seq, "qty": "1", "unit_price": f"[[PRICE_{seq}]]", "amount": f"[[AMT_{seq}]]"} for seq in (1, 2)
    ]}]
    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(lambda req: httpx.Response(
        200, json={"choices": [{"message": {"content": json.dumps(answer, ensure_ascii=False)}}],
                   "usage": {"prompt_tokens": 12, "completion_tokens": 8}})))
    created = c.post(f"{BASE}/{tid}/messages", headers=h, json=request)
    assert created.status_code == 201
    mid = created.json()["assistant"]["id"]
    run(db_sessionmaker, tid)
    reply = next(m for m in c.get(f"{BASE}/{tid}/messages").json()["items"] if m["id"] == mid)
    assert reply["status"] == "done"
    comp = reply["compare"]
    first = comp["rows"][0]
    q = first["quotes"][0]
    assert q["source"] == "F1-T1-R2-C7" and q["amount_source"] == "F1-T1-R2-C8"
    if valid:
        assert Decimal(q["amount"]) == 10000 and first["minimum_files"] == [1]
        assert Decimal(comp["totals"]["1"]["amount"]) == 10000
    else:
        assert q["amount"] is None and first["minimum_files"] == []
        assert comp["totals"]["1"]["amount"] is None and comp["totals"]["1"]["status"] == "不完整"

@pytest.mark.parametrize("qty", [1, 2])
def test_d05_uploaded_quotes_use_actual_sent_codes_and_export(files_dir, conversation, db_sessionmaker, monkeypatch, qty):
    """真实上传、解析、确认、请求与导出；模型替身仅从实际发送的所选文件单元格读取代号。"""
    import io
    import re
    from docx import Document
    from openpyxl import load_workbook
    from tests.test_assistant_sessions import parse

    c, h, _, _ = conversation
    fresh = c.post(BASE, headers=h)
    assert fresh.status_code == 201
    tid = fresh.json()["id"]
    uploads = []
    for index, price in ((1, Decimal("100")), (2, Decimal("120"))):
        prices = (f"{price:.2f}", f"{price * qty:.2f}")
        doc = Document()
        rows = [["编码", "品名", "规格", "单位", "标段", "数量", "含税单价（元）", "金额（元）"],
                ["P01", "虚构泵", "DN80", "件", "一标段", str(qty), *prices]]
        for row, values in zip(doc.add_table(rows=2, cols=8).rows, rows):
            for cell, value in zip(row.cells, values):
                cell.text = value
        raw = io.BytesIO()
        doc.save(raw)
        uploads.append(("files", (f"虚构报价{index}.docx", raw.getvalue(), "application/octet-stream")))
    uploaded = c.post(f"{BASE}/{tid}/files", headers=h, files=uploads)
    assert uploaded.status_code == 200, uploaded.text
    parse(db_sessionmaker, tid)
    confirmed = c.post(f"{BASE}/{tid}/confirm", headers=h)
    assert confirmed.status_code == 200, confirmed.text
    file_ids = [f["id"] for f in confirmed.json()["files"]]
    seen = []

    def model(req):
        sent = json.loads(req.content)["messages"][1]["content"]
        def field(seq, col, prefix):
            cell = re.search(r"⟦F" + str(seq) + r"-T1-R2-C" + str(col) + r"⟧([^\n]*)", sent)
            assert cell, (seq, col)
            code = re.findall(r"\[\[" + prefix + r"_\d+\]\]", cell[1])
            assert len(code) == 1, (seq, col)
            return code[0]
        response = {"suppliers": [{"file": n, "name": f"文件 {n}", "currency": "CNY", "terms": ""} for n in (1, 2)],
                    "rows": [{"item": "虚构泵", "unit": "件", "quotes": [
                        {"file": seq, "qty": str(qty), "unit_price": field(seq, 7, "PRICE"), "amount": field(seq, 8, "AMT")}
                        for seq in (1, 2)]}], "notes": ""}
        seen.append(True)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(response, ensure_ascii=False)}}],
                                         "usage": {"prompt_tokens": 12, "completion_tokens": 8}})

    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(model))
    request = c.post(f"{BASE}/{tid}/messages", headers=h, json={"template": "compare", "params": {"file_ids": file_ids}})
    assert request.status_code == 201, request.text
    mid = request.json()["assistant"]["id"]
    run(db_sessionmaker, tid)
    assert seen == [True]
    reply = next(m for m in c.get(f"{BASE}/{tid}/messages").json()["items"] if m["id"] == mid)
    assert reply["status"] == "done"
    row, = reply["compare"]["rows"]
    assert row["minimum_files"] == [1]
    assert [Decimal(q["unit_price"]) for q in row["quotes"]] == [Decimal("100"), Decimal("120")]
    assert [Decimal(q["amount"]) for q in row["quotes"]] == [Decimal("100") * qty, Decimal("120") * qty]
    assert Decimal(row["quotes"][1]["difference_pct"]) == Decimal(20)
    export = c.get(f"{BASE}/{tid}/messages/{mid}/export?format=xlsx")
    assert export.status_code == 200
    sheet = load_workbook(io.BytesIO(export.content)).active
    assert sheet["D2"].value == 100 and sheet["E2"].value == 100 * qty
    assert sheet["G2"].value == "F1-T1-R2-C7" and sheet["I2"].value == "F1-T1-R2-C8"
