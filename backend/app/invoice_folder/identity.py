"""企业查重域的已核实身份规则。只消费统一解析器的结果，不解析文件。"""
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

from app.invoice.model import OCR_SOURCES, Invoice, quantize


class IdentityError(ValueError):
    """只传递原因码，不在异常或日志中暴露票面信息。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, repr=False)
class NormalizedIdentity:
    kind: Literal["digital", "traditional", "fiscal", "other"]
    canonical: str  # 仅用于加密与 HMAC，不能直接写库/日志
    number: str
    code: str
    amount: Decimal | None
    tax: Decimal | None
    total: Decimal | None


# 只折叠全角十进制数字、负号与排版空白；不把 O/I、上标、圈号猜成数字。
_WIDTH = str.maketrans("０１２３４５６７８９－−", "0123456789--")
_DIGITAL = re.compile(r"-?[0-9]{20}")
_NUMBER = re.compile(r"-?[0-9]{8}")
_CODE = re.compile(r"-?(?:[0-9]{10}|[0-9]{12})")
_FISCAL_CODE = re.compile(r"[0-9]{8}")
_FISCAL_NUMBER = re.compile(r"[0-9]{10}")
_OTHER_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,23}")
_OTHER_NUMBER = re.compile(r"[A-Za-z0-9/_-]{4,64}")


def _text(value: str) -> str:
    if not isinstance(value, str):
        # 数值转换为文本时前导零可能已丢失，不能再作为精确查重依据。
        raise IdentityError("INVALID_IDENTITY_TEXT")
    return "".join(value.translate(_WIDTH).split())


def _money(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    if not isinstance(value, Decimal) or not value.is_finite():
        raise IdentityError("INVALID_AMOUNT")
    try:
        return quantize(value)
    except InvalidOperation:
        raise IdentityError("INVALID_AMOUNT") from None


def normalize_invoice(inv: Invoice) -> NormalizedIdentity:
    """金额、购买/销售方、文件和公司都不参与身份键；无法精确定位时留待核验。"""
    number, code = _text(inv.number), _text(inv.code)
    if _DIGITAL.fullmatch(number) and not code:
        kind, canonical = "digital", f"digital:{number}"
    elif _NUMBER.fullmatch(number) and _CODE.fullmatch(code):
        kind, canonical = "traditional", f"traditional:{code}:{number}"
    elif _FISCAL_NUMBER.fullmatch(number) and _FISCAL_CODE.fullmatch(code):
        kind, canonical = "fiscal", f"fiscal:{code}:{number}"
    elif _OTHER_CODE.fullmatch(code) and _OTHER_NUMBER.fullmatch(number):
        code_u, num_u = code.upper(), number.upper()
        kind, canonical = "other", f"other:{code_u}:{num_u}"
        number, code = num_u, code_u
    else:
        raise IdentityError("UNVERIFIED_IDENTITY")

    # 税务发票 OCR 必须通过票面二维码交叉核对；财政电子票据与境外收据无税务 01 二维码，要求号码/代码均高置信。
    if kind in ("digital", "traditional"):
        if inv.qr is not None:
            if _text(inv.qr.number) != number or (
                kind == "traditional" and inv.qr.code and _text(inv.qr.code) != code
            ):
                raise IdentityError("CONFLICTING_IDENTITY")
        if inv.source in OCR_SOURCES and (inv.qr is None or (kind == "traditional" and not inv.qr.code)):
            raise IdentityError("UNVERIFIED_OCR_IDENTITY")
    if inv.qr is None and {"number", "code"}.intersection(inv.low):
        raise IdentityError("LOW_CONFIDENCE_IDENTITY")

    return NormalizedIdentity(kind, canonical, number, code, _money(inv.amount), _money(inv.tax), _money(inv.total))


def normalize_manual_entry(kind: Literal["digital", "traditional", "fiscal", "other"],
                           number: str, code: str = "", *, total: Decimal | None = None) -> NormalizedIdentity:
    """管理员对照预览图人工补录的票据身份校验，与自动识别共享同一规范化身份键。"""
    num, cd = _text(number), _text(code)
    if kind == "digital":
        if not _DIGITAL.fullmatch(num):
            raise IdentityError("INVALID_DIGITAL_NUMBER")
        canonical, cd = f"digital:{num}", ""
    elif kind == "traditional":
        if not (_NUMBER.fullmatch(num) and _CODE.fullmatch(cd)):
            raise IdentityError("INVALID_TRADITIONAL_IDENTITY")
        canonical = f"traditional:{cd}:{num}"
    elif kind == "fiscal":
        if not (_FISCAL_NUMBER.fullmatch(num) and _FISCAL_CODE.fullmatch(cd)):
            raise IdentityError("INVALID_FISCAL_IDENTITY")
        canonical = f"fiscal:{cd}:{num}"
    elif kind == "other":
        cd_u = (cd or "INTL").upper()
        num_u = num.upper()
        if not (_OTHER_CODE.fullmatch(cd_u) and _OTHER_NUMBER.fullmatch(num_u)):
            raise IdentityError("INVALID_OTHER_IDENTITY")
        canonical, cd, num = f"other:{cd_u}:{num_u}", cd_u, num_u
    else:
        raise IdentityError("UNVERIFIED_IDENTITY")
    amt = _money(total)
    return NormalizedIdentity(kind, canonical, num, cd, amt, None, amt)
