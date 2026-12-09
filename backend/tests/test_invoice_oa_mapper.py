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
