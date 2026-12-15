"""将 CAP4 主表投影为查重所需的最少字段。不遍历子表、定义或审批历史。"""
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

DEFAULT_FIELDS = {
    "order_number": "申报编号",
    "declared_at": "申报日期",
    "payment_status": "支付情况",
    "paid_at": "支付时间",
    "attachment_ref": "电子发票附件",
}
DEFAULT_PAID = ("已支付",)
DEFAULT_UNCONFIRMED = ("未支付", "未确认支付", "待支付")
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_ID = re.compile(r"-?[0-9]{1,64}")  # 含可能的前导零，不能按格式长度截断标识
# 禁止把明显不应收集的原字段改名映射到报销编号等持久字段。
_PRIVATE = re.compile(r"银行|账号|帐号|卡号|账户|审批意见|审核意见|身份证|密码|口令|bank|account|password", re.I)


class MappingError(ValueError):
    """不携带传入字段名和值；可安全将原因码写入诊断回执。"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def validate_mapping(field_map: dict | None) -> dict[str, str]:
    if field_map is None:
        field_map = {}
    if not isinstance(field_map, dict) or not field_map.keys() <= DEFAULT_FIELDS.keys():
        raise MappingError("OA_FIELD_MAP_INVALID")
    result = dict(DEFAULT_FIELDS)
    for key, name in field_map.items():
        if (not isinstance(name, str) or not name or len(name) > 80 or name != name.strip()
                or not name.isprintable() or _PRIVATE.search(name)):
            raise MappingError("OA_FIELD_MAP_INVALID")
        result[key] = name
    if len(set(result.values())) != len(result):
        raise MappingError("OA_FIELD_MAP_AMBIGUOUS")
    return result


def validate_payment_values(paid_values, unconfirmed_values) -> None:
    for group in (paid_values, unconfirmed_values):
        if (not isinstance(group, (tuple, list)) or not 1 <= len(group) <= 12
                or any(not isinstance(v, str) or not v or len(v) > 48 or v != v.strip()
                       or not v.isprintable() for v in group)
                or len(set(group)) != len(group)):
            raise MappingError("OA_PAYMENT_VALUES_INVALID")
    if set(paid_values) & set(unconfirmed_values):
        raise MappingError("OA_PAYMENT_VALUES_INVALID")


@dataclass(frozen=True, repr=False)
class MappedForm:
    order_number: str
    declared_at: datetime | None
    payment_status: Literal["paid", "unconfirmed", "unknown"]
    paid_at: datetime | None
    attachment_ref: str | None
    declared_day_only: bool = False
    paid_day_only: bool = False


@dataclass(frozen=True, repr=False)
class AttachmentRef:
    file_id: str
    filename: str
    extension: str
    size: int | None


def _id(value) -> str:
    # JSON 整数由 Python 精确读取；已有文本不能经 int 或浮点，避免丢符号和前导零。
    if type(value) not in (int, str) or not _ID.fullmatch(str(value)):
        raise MappingError("OA_ID_INVALID")
    return str(value)


def _value(row):
    raw = row.get("value")
    return row.get("displayValue") if raw is None or raw == "" else raw


def _date(value) -> tuple[datetime | None, bool]:
    if value is None or value == "":
        return None, False
    if not isinstance(value, str) or len(value) > 48:
        raise MappingError("OA_DATE_INVALID")
    try:
        raw = value.strip()
        # 时间戳恰好在零点与只给出日期是两种不同的证据。
        try:
            date.fromisoformat(raw)
            day_only = True
        except ValueError:
            day_only = False
        when = datetime.fromisoformat(raw)
        if when.tzinfo is None:
            when = when.replace(tzinfo=_SHANGHAI)
        return when.astimezone(UTC), day_only
    except (OverflowError, ValueError):
        raise MappingError("OA_DATE_INVALID") from None


_UNCONFIRMED_TEXT = re.compile(
    r"(?:未支付|未付|待支付|待付|未确认|暂缓|取消|退回|作废|不付|未转|待转|未打款|未汇|未到账|部分未付)"
)
_PAID_TEXT = re.compile(r"(?:已支付|已付款|已付讫|已电汇|已转账|已打款|已汇款|已结清|已付清|已网银)")
_PAYMENT_ACTION = re.compile(r"(?:支付|付款|电汇|转账|打款|汇款)")


def _payment_candidate(value: str, paid_values, unconfirmed_values, *, has_paid_at: bool) -> str | None:
    if value in paid_values:
        return "paid"
    if value in unconfirmed_values:
        return "unconfirmed"
    # OA 支付情况为手填文本框时，先拦截否定词，绝不将未付/暂缓等文本判为已支付。
    if _UNCONFIRMED_TEXT.search(value):
        return "unconfirmed"
    if _PAID_TEXT.search(value) or (has_paid_at and _PAYMENT_ACTION.search(value)):
        return "paid"
    return None


def _payment(row, paid_values, unconfirmed_values, *, paid_at: datetime | None = None):
    # 同时支持字段原值与显示值；精准配置优先，受控语义兜底，两者相互矛盾则绝不判已支付。
    states = set()
    has_paid_at = paid_at is not None
    for raw in (row.get("value"), row.get("displayValue")):
        if type(raw) not in (int, str):
            continue
        value = str(raw).strip()
        if not value:
            continue
        matched = _payment_candidate(value, paid_values, unconfirmed_values, has_paid_at=has_paid_at)
        if matched is not None:
            states.add(matched)
    return states.pop() if len(states) == 1 else "unknown"


# 管理页查询只投影明确的报销编号；不允许借自定义字段名读取任意表单内容。
SAMPLE_NUMBER_LABELS = frozenset(("申报编号", "申报单号", "报销单号", "报销编号", "报销单编号",
                                  "费用报销单号", "费用报销单编号", "申请单号", "申请编号", "单据编号",
                                  "单据号", "凭证号", "流水号", "单号", "编号"))


def sample_number(detail: dict, field_map: dict | None) -> str:
    label = validate_mapping(field_map)["order_number"]
    form = detail.get("formContent") if isinstance(detail, dict) else None
    values = form.get("values") if isinstance(form, dict) else None
    if label not in SAMPLE_NUMBER_LABELS or not isinstance(values, list):
        raise MappingError("OA_FIELD_MISSING")
    matches = [row for row in values if isinstance(row, dict) and row.get("displayName") == label]
    if len(matches) != 1:
        raise MappingError("OA_FIELD_AMBIGUOUS" if matches else "OA_FIELD_MISSING")
    value = _value(matches[0])
    if type(value) not in (str, int) or not str(value).strip() or len(str(value)) > 128 or not str(value).isprintable():
        raise MappingError("OA_ORDER_NUMBER_INVALID")
    return str(value).strip()


def map_form(detail: dict, field_map: dict | None = None, *, paid_values=DEFAULT_PAID,
             unconfirmed_values=DEFAULT_UNCONFIRMED) -> MappedForm:
    validate_payment_values(paid_values, unconfirmed_values)
    fields = validate_mapping(field_map)
    form = detail.get("formContent") if isinstance(detail, dict) else None
    values = form.get("values") if isinstance(form, dict) else None
    if not isinstance(values, list):
        raise MappingError("OA_FORM_STRUCTURE_INVALID")
    labels = {name: key for key, name in fields.items()}
    picked = {}
    for row in values:
        label = row.get("displayName") if isinstance(row, dict) else None
        if not isinstance(label, str) or label not in labels:
            continue
        key = labels[label]
        if key in picked:
            raise MappingError("OA_FIELD_AMBIGUOUS")
        picked[key] = row
    if not {"order_number", "payment_status", "attachment_ref"} <= picked.keys():
        raise MappingError("OA_FIELD_MISSING")
    number = _value(picked["order_number"])
    if type(number) not in (str, int) or not str(number).strip() or len(str(number)) > 128:
        raise MappingError("OA_ORDER_NUMBER_INVALID")
    ref = picked["attachment_ref"].get("value")  # 绝不以显示文件名、附件公共数组或 displayValue 猜关联 ID
    attachment_ref = None if (ref is None or ref == "") else _id(ref)
    declared, declared_day = _date(_value(picked.get("declared_at", {})))
    paid, paid_day = _date(_value(picked.get("paid_at", {})))
    return MappedForm(
        str(number).strip(), declared,
        _payment(picked["payment_status"], paid_values, unconfirmed_values, paid_at=paid),
        paid, attachment_ref, declared_day, paid_day,
    )


def _sanitize_filename(raw, file_id: str) -> str:
    """净化 OA 原始文件名仅用于提取扩展名与管理员展示；下载只用 file_id，绝不落盘。"""
    if not isinstance(raw, str):
        return f"file_{file_id}"
    cleaned = "".join(" " if ch in "\r\n\t" else ch for ch in raw)
    cleaned = "".join(ch for ch in cleaned if ch.isprintable())
    cleaned = cleaned.replace("/", "_").replace("\\", "_").strip()
    if len(cleaned) > 200:
        stem, dot, tail = cleaned.rpartition(".")
        cleaned = (stem[: 199 - len(tail)] + "." + tail) if dot and 0 < len(tail) <= 16 else cleaned[:200]
    return cleaned or f"file_{file_id}"


def match_attachments(rows: list, flow_id: str, attachment_ref: str | None) -> tuple[AttachmentRef, ...]:
    """空集合表示无匹配附件；只取指定控件，若附带流程归属还须与请求的流程一致。"""
    if not attachment_ref:
        return ()
    flow, ref = _id(flow_id), _id(attachment_ref)
    if not isinstance(rows, list):
        raise MappingError("OA_ATTACHMENTS_INVALID")
    matched: dict[str, AttachmentRef] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise MappingError("OA_ATTACHMENTS_INVALID")
        sub = row.get("subReference")
        if sub is None or sub == "":
            continue
        if _id(sub) != ref:
            continue
        if row.get("reference") not in (None, "") and _id(row["reference"]) != flow:
            raise MappingError("OA_ATTACHMENT_FLOW_MISMATCH")
        file_id = _id(row.get("fileUrl"))  # id 是附件记录 ID，不能作为下载 ID
        name = _sanitize_filename(row.get("filename"), file_id)
        raw_ext = row.get("extension")
        ext_candidate = raw_ext if isinstance(raw_ext, str) and raw_ext.strip() else (
            name.rpartition(".")[2] if "." in name else ""
        )
        ext_clean = ext_candidate.strip().lstrip(".").lower()
        ext = ext_clean if re.fullmatch(r"[a-z0-9]{1,16}", ext_clean) else ""
        size = row.get("size")
        if size is not None:
            if type(size) not in (int, str) or not re.fullmatch(r"[0-9]{1,20}", str(size)):
                raise MappingError("OA_ATTACHMENT_SIZE_INVALID")
            size = int(size)
        item = AttachmentRef(file_id, name, ext, size)
        if file_id in matched and matched[file_id] != item:
            raise MappingError("OA_ATTACHMENT_CONFLICT")
        matched[file_id] = item
    return tuple(matched.values())
