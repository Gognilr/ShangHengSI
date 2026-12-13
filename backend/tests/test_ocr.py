"""OCR 封装（M3-04）：merge_lines / block_of 的规则，以及真实 RapidOCR 引擎的复用与遥测关闭。"""
from pathlib import Path

import pytest
from PIL import Image

from app.parsing import ocr
from app.parsing.ocr import OcrLine, block_of, merge_lines

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "images"


def line(text, x0, top, x1, bottom, conf=0.9):
    return OcrLine(text, [x0, top, x1, bottom], conf)


def test_merge_adjacent_lines_into_one_block():
    blocks = merge_lines([line("合同总价为", 10, 10, 200, 30), line("六十万元整。", 10, 34, 200, 54)])
    assert len(blocks) == 1
    text, bbox, conf = block_of(blocks[0])
    assert text == "合同总价为六十万元整。"  # 两侧都是汉字，直接相连
    assert bbox == [10, 10, 200, 54]


def test_merge_latin_lines_joined_with_space():
    text, _, _ = block_of(merge_lines([line("Total price", 0, 0, 100, 20), line("USD 610,000", 0, 22, 100, 42)])[0])
    assert text == "Total price USD 610,000"


def test_big_gap_and_clause_number_start_new_block():
    blocks = merge_lines([line("甲", 0, 0, 100, 20), line("乙", 0, 100, 100, 120)])
    assert len(blocks) == 2
    blocks = merge_lines([line("货物明细见下表", 0, 0, 100, 20), line("第2条 价格与付款", 0, 22, 100, 42)])
    assert len(blocks) == 2


def test_same_row_segments_not_merged():
    blocks = merge_lines([line("卖方：甲", 0, 0, 100, 20), line("买方：乙", 300, 2, 400, 22)])
    assert len(blocks) == 2


def test_block_conf_is_min_of_lines():
    _, _, conf = block_of([line("a", 0, 0, 1, 1, 0.9), line("b", 0, 2, 1, 3, 0.5)])
    assert conf == 0.5  # 取最低一行（V34-D-01）


def test_clean_lines_signature_watermark_and_address():
    """V35-E-02 问题 14、17：签字栏后低置信的乱字换成提示；扫描软件水印去掉；地址续行拼进同一块。"""
    lines = ocr.clean_lines([
        line("法定代表人（签字）：", 10, 10, 160, 30), line("氵亻", 170, 8, 210, 32, conf=0.41),
        line("授权代表：郗珩", 10, 40, 160, 60, conf=0.55),
        line("扫描全能王 创建", 400, 780, 520, 800),
        line("地址：江苏省南京市虚构区", 10, 100, 240, 120), line("示例路18号", 10, 133, 120, 153),
    ], 0.8)
    texts = [ln.text for ln in lines]
    assert texts[:3] == ["法定代表人（签字）：", ocr.SIGN_MARK, "授权代表：" + ocr.SIGN_MARK]
    assert not any("扫描全能王" in t for t in texts)
    blocks = [block_of(b)[0] for b in merge_lines(lines)]
    assert "地址：江苏省南京市虚构区示例路18号" in blocks


def test_recognize_real_engine_reused_and_telemetry_disabled(monkeypatch):
    import onnxruntime

    calls = []
    monkeypatch.setattr(onnxruntime, "disable_telemetry_events", lambda: calls.append(1))
    monkeypatch.setattr(ocr, "_engine", None)
    img = Image.open(FIXTURES / "quotation_clear.png")
    lines = ocr.recognize(img)
    engine = ocr._engine
    assert engine is not None and calls == [1]  # 创建引擎前调用过一次
    assert lines and all(ln.text.strip() and ln.bbox[0] < ln.bbox[2] and ln.bbox[1] < ln.bbox[3] for ln in lines)
    assert all(0 <= ln.conf <= 1 for ln in lines)
    ocr.recognize(img)
    assert ocr._engine is engine and calls == [1]  # 复用，不重复创建


def test_v395_b01_ocr_contract_fields():
    """O01：既有虚构扫描页，真值按字段而非识别行数；只输出序号，不输出识别内容。"""
    import unicodedata

    import yaml

    folder = FIXTURES.parent / "ocr_eval"
    sample = yaml.safe_load((folder / "manifest.yaml").read_text(encoding="utf-8"))["samples"]["contract_body"]

    def key(value):
        return "".join(unicodedata.normalize("NFKC", value).split())

    fields = sample["fields"] + [line.split("：", 1)[1] for line in sample["lines"][2:4]]
    assert len(fields) == 12 and all(key(v) in key("".join(sample["lines"])) for v in fields)
    with Image.open(folder / sample["file"]) as page:
        lines = ocr.recognize(page)
    assert lines
    text = key("".join(line.text for line in lines))
    missed = [i for i, value in enumerate(fields, 1) if key(value) not in text]
    print("B01-O01 fields=12 unmatched=", missed)
    # 仅观察原始 OCR 的比例单位类别，不打印字段或推断正确单位；原有 11 项不得回退。
    rate = key(fields[9])
    assert rate.endswith("‰")
    unit = ("per_mille" if rate in text else "percent" if rate[:-1] + "%" in text
            else "number_only_or_other" if rate[:-1] in text else "not_located")
    print("B02-O01 unit_candidate=", unit)
    assert set(missed) <= {10}
