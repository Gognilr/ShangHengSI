"""V35-E-01：初审结论只分严重、提示两档；“不是问题”可撤销。样本全部虚构。"""
from app.bid.conclusion import build


def item(id_, kind, type_, level, bidders, rows):
    return {"id": id_, "kind": kind, "type": type_, "level": level, "bidder_ids": list(bidders),
            "rows": [{"label": r} for r in rows], "article": "（四）", "title": id_, "source": "local", "requirement_id": None}


def test_severe_hint_cases_and_dismissed():
    view = {
        "items": [
            item("cover", "clue", "mixed", "strong", "ab", ["封面"]),
            item("id", "clue", "props", "strong", "ab", ["PDF 原始文件标识", "生成软件相同"]),
            item("image", "clue", "image", "medium", "bc", ["图片"]),
            item("author", "clue", "props", "strong", "bc", ["作者 / 最后保存者"]),
            item("software", "clue", "props", "weak", "de", ["生成软件相同"]),
            item("price", "issue", "multi_total", "hint", "d", ["不同范围报价"]),
            item("response", "issue", "model_response", "veto", "e", ["明确反向证据"]) | {"requirement_id": "r2", "source": "model"},
            item("cert", "issue", "cert_expired", "general", "d", ["证书有效期"]),
        ],
        "requirements": [
            {"id": "r2", "method": "model", "group": "veto", "text": "提供承诺书", "seq": 2},
            {"id": "r3", "method": "model", "group": "substantive", "text": "提供检测报告", "seq": 3},
        ],
        "cells": [{"requirement_id": "r2", "bidder_id": "e", "verdict": "no", "cite": "verified", "source": "model"},
                  {"requirement_id": "r3", "bidder_id": "a", "verdict": "missing", "cite": None, "source": "model"}],
        "signing": [{"bidder_id": "c", "file_id": "f", "page": 3, "loc": None, "title": "授权委托书", "file": "丙.pdf", "mark": "missing"}],
    }
    names = dict(zip("abcde", "甲乙丙丁戊"))
    view["items"][0]["rows"][0].update(mixed_page=True, places={"a": [
        {"file_id": "fa", "loc": "F1-PG1-B1", "page": 1, "text_origin": "native"}]})
    out = build(view, names, model_state=None, dismissed={"case:a:b:c"})
    cases = {tuple(c["bidder_ids"]): c for c in out["cases"]}
    assert cases.keys() == {("a", "b"), ("b", "c"), ("d", "e")}
    assert cases["a", "b"]["priority"] == "priority" and cases["b", "c"]["priority"] == "reference"
    assert all(c["level"] == "hint" and not c["article"] and not c["strong_pairs"] for c in cases.values())
    assert {e["id"] for e in out["severe"]} == {"cell:r2:e", "sign:f:3"}
    assert {e["id"] for e in out["hint"]} == {"item:cert", "item:price", "cell:r3:a", *(c["id"] for c in cases.values())}
    assert [b["severe"] for b in out["bidders"]] == [0, 0, 1, 0, 1]
    assert all(e["bidder_ids"] == ["b", "c"] for e in cases["b", "c"]["evidence"])
    # 原组的排除不传给新对子；一对的排除也不影响另一对。
    from app.bid.review_marks import bind_case, clean_record
    key = cases["a", "b"]["id"]
    record = clean_record({"dismissed": [key]})
    bind_case(record, out, key)
    review = build(view, names, dismissed={key}, review=record)
    assert cases["b", "c"]["id"] in {e["id"] for e in review["hint"]}
    assert {e["id"] for e in review["dismissed"]} == {key}
    # 相同两家新增独立线索时，旧证据保持排除，新线索另成待核事项。
    new = item("new", "clue", "mixed", "strong", "ab", ["新证据"])
    expanded = {**view, "items": [*view["items"], new]}
    after_add = build(expanded, names, dismissed={key}, review=record)
    assert {e["id"] for e in after_add["dismissed"]} == {key}
    assert any(c["id"] != key and c["bidder_ids"] == ["a", "b"] and c["evidence"][0]["item_id"] == "new" for c in after_add["cases"])
    legacy = build(view, names, dismissed={"case:a:b"})
    assert not legacy["dismissed"]
    for why in ("low_ocr", "historical"):
        pos = view["items"][0]["rows"][0]["places"]["a"][0]
        pos.pop("text_origin", None)
        if why == "low_ocr":
            pos["low_ocr"] = True
        else:
            pos.pop("low_ocr")
        assert all(c["priority"] != "priority" for c in build(view, names)["cases"])
    assert "可交模型补查" in out["sub"]  # r3 还有 4 家没有模型判断

    after = build(view, names, dismissed={"cell:r2:e", "item:software"})
    assert {e["id"] for e in after["dismissed"]} == {"cell:r2:e", "item:software"}
    assert after["bidders"][4]["severe"] == 0 and "cell:r2:e" not in {e["id"] for e in after["severe"]}


def test_prd_d03_pricing_identity_uses_complete_digest_and_missing_identity_is_current_round_only():
    """消费全量摘要；展示相同但源文件、规格或末行变化不得继承；换家顺序的同证据可继承。"""
    import hashlib
    import json
    from app.bid.review_marks import bind_case, clean_record

    # 模拟 D04 的内部规范化摘要契约；真正生产者计算由 D04 的专项回归核查。
    def digest(spec="DN50", file_id="fA", last_price="21.001", unit="台", lot="甲"):
        rows = [{"key": [f"泵{i}", spec, unit, "CNY", "含税", lot, "单价"],
                 "sides": {"a": {"file_id": file_id, "loc": f"R{i}", "value": last_price if i == 21 else str(i)},
                           "b": {"file_id": "fB", "loc": f"R{i}", "value": str(i * 2)}}} for i in range(1, 22)]
        return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    base = item("price-rule", "clue", "pricing", "medium", "ab", ["分项单价"])
    visible = {"label": "分项单价", "value": "对齐 21 项（按品名）", "items": [{"name": "泵1", "left": "1.00", "right": "2.00"}]}
    def result(row, *, version="round-1", swapped=False):
        current = {**base, "bidder_ids": ["b", "a"] if swapped else ["a", "b"], "rows": [row]}
        return {"items": [current], "requirements": [], "cells": [], "ocr_result": {"version": version}}
    names = {"a": "甲", "b": "乙"}
    valid = {**visible, "identity_version": "bid-pricing-evidence-v1", "identity_count": 21, "identity_digest": digest()}
    first = build(result(valid), names)
    key = first["cases"][0]["id"]
    record = clean_record({"dismissed": [key]})
    bind_case(record, first, key)

    swapped = {**valid, "items": [{"name": "泵1", "left": "2.00", "right": "1.00"}]}
    same = build(result(swapped, version="round-2", swapped=True), {"b": "乙", "a": "甲"}, dismissed={key}, review=record)
    assert [e["id"] for e in same["dismissed"]] == [key]
    for changed in (digest(spec="DN80"), digest(file_id="new-fA"), digest(last_price="21.002"), digest(unit="套"), digest(lot="乙")):
        new = build(result({**valid, "identity_digest": changed}, version="round-2"), names, dismissed={key}, review=record)
        assert not new["dismissed"] and len(new["hint"]) == 1 and new["hint"][0]["id"] != key

    for incomplete in (visible, {**valid, "identity_digest": None}, {**valid, "identity_count": 0},
                       {**valid, "identity_version": "unknown"}):
        # 老处置键不能藏新线索；旧原始条目键和截断展示摘要都无跨轮证明效力。
        old = build(result(incomplete), names, dismissed={key, "item:price-rule"}, review=record)
        assert not old["dismissed"] and len(old["hint"]) == 1
        current_key = old["cases"][0]["id"]
        current_record = clean_record({"dismissed": [current_key]})
        bind_case(current_record, old, current_key)
        reread = build(result(incomplete), names, dismissed={current_key}, review=current_record)
        assert [e["id"] for e in reread["dismissed"]] == [current_key]
        next_round = build(result(incomplete, version="round-2"), names, dismissed={current_key}, review=current_record)
        assert not next_round["dismissed"] and next_round["hint"][0]["id"] != current_key
