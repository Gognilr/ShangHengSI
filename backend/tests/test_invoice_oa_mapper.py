"""CAP4 的最小投影、模板差异与附件归属；仅使用虚构字段。"""
from dataclasses import asdict
from datetime import UTC, datetime

import pytest

from app.invoice_oa.mapper import (
    MappingError, map_form, match_attachments, validate_mapping, validate_payment_values,
)


def _detail(*fields):
    return {"formContent": {"values": [
        {"displayName": name, "value": value, "displayValue": display} for name, value, display in fields
    ]}, "attachmentList": [{"id": "not-a-control"}], "审批意见": "虚构无关数据"}


def test_template_projection_keeps_only_confirmed_fields_and_payment_meaning():
    cfg = {"order_number": "虚构单据号", "attachment_ref": "虚构票附件"}
    model = _detail(("虚构单据号", "00017", None), ("支付情况", "X", "已登记"),
                    ("虚构票附件", "-000000000000000021", "不是控件值"),
                    ("申报日期", "2026-01-01T00:00:00+08:00", None),
                    ("支付时间", "2026-01-02", None), ("银行账户", "不要收集此值", None))
    data = map_form(model, cfg, paid_values=["已登记"])
    assert asdict(data) == {"order_number": "00017", "payment_status": "paid",
                            "declared_at": datetime(2025, 12, 31, 16, tzinfo=UTC),
                            "declared_day_only": False, "paid_day_only": True,
                            "paid_at": datetime(2026, 1, 1, 16, tzinfo=UTC),
                            "attachment_ref": "-000000000000000021"}
    status = model["formContent"]["values"][1]
    status.update(value="未支付", displayValue="已登记")  # 原值和显示值冲突，不能推断已支付
    assert map_form(model, cfg, paid_values=["已登记"]).payment_status == "unknown"
    status.update(value="已结束", displayValue=None)
    assert map_form(model, cfg).payment_status == "unknown"
    status["value"] = "未支付"
    assert map_form(model, cfg).payment_status == "unconfirmed"
    with pytest.raises(MappingError, match="OA_FIELD_MAP_INVALID"):
        validate_mapping({"order_number": "银行账户"})
    with pytest.raises(MappingError, match="OA_PAYMENT_VALUES_INVALID"):
        validate_payment_values(["Y"], ["Y"])
    model["formContent"]["values"].append(model["formContent"]["values"][2])
    with pytest.raises(MappingError, match="OA_FIELD_AMBIGUOUS"):
        map_form(model, cfg)


def test_payment_free_text_fallback_and_negation_guard():
    # 手填支付备注支持受控已支付语义；否定词与冲突绝不判已支付。
    for text, paid_at, expected in (
        ("已支付（补）", "2026-01-02", "paid"),
        ("已支付(补流程）", "2026-01-02", "paid"),
        ("建行已支付", "2026-01-02", "paid"),
        ("已电汇", None, "paid"),
        ("2026.1.6某行支付2万元，2026.2.14支付500元。", "2026-02-14", "paid"),
        ("2026.1.6某行支付2万元，2026.2.14支付500元。", None, "unknown"),
        ("暂未支付，待财务确认", "2026-01-02", "unconfirmed"),
        ("待支付（补流程）", "2026-01-02", "unconfirmed"),
        ("已结束", "2026-01-02", "unknown"),
    ):
        form = map_form(_detail(("申报编号", "BX-901", None), ("支付情况", text, None),
                                ("电子发票附件", "", None), ("支付时间", paid_at, None)))
        assert form.payment_status == expected, (text, paid_at)

    # 原值与显示值在受控语义上冲突时仍保持 unknown
    conflict = _detail(("申报编号", "BX-902", None), ("支付情况", "暂未支付", "已支付（补流程）"),
                       ("电子发票附件", "", None), ("支付时间", "2026-01-02", None))
    assert map_form(conflict).payment_status == "unknown"


def test_control_and_optional_flow_select_all_real_download_ids_without_guessing():
    flow = "-9007199254740911111"
    ref = "0009007199254740912222"
    row = {"reference": int(flow), "subReference": ref, "id": "unrelated", "category": 7,
           "fileUrl": "-0009007199254740913333", "filename": "虚构一.pdf", "extension": "pdf", "size": "120"}
    more = dict(row, fileUrl=-9007199254740914444, filename="虚构二.ofd", extension="ofd", size=None)
    items = match_attachments([dict(row, subReference="8"), row, more, dict(row)], flow, ref)
    assert [(a.file_id, a.extension, a.size) for a in items] == [
        ("-0009007199254740913333", "pdf", 120), ("-9007199254740914444", "ofd", None),
    ]
    assert not match_attachments([dict(row, subReference=ref.lstrip("0"))], flow, ref)
    with pytest.raises(MappingError, match="OA_ATTACHMENT_FLOW_MISMATCH"):
        match_attachments([dict(row, reference="42")], flow, ref)
    with pytest.raises(MappingError, match="OA_ID_INVALID"):
        match_attachments([dict(row, fileUrl=1.0)], flow, ref)
