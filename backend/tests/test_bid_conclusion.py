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
