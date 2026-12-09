"""单张规范发票的纯判定：只使用已关联的来源/已结束 OA 单，不接触文件、数据库或主密钥。"""
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo


_SHANGHAI = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class LocalFact:
    key: str  # 收录记录 ID，不是文件哈希；一份文件可有多票，一张票可有多个来源
    observed_at: datetime
    baseline: bool = False
    received_at: datetime | None = None  # 服务端首见；离线观察时间仅是设备报告


@dataclass(frozen=True)
class OrderFact:
    key: str  # 报销单内部 ID，不是附件 ID、报销单显示号或裸 flow_id
    company: str
    paid: bool
    existed_at: datetime | None = None  # 申报日期，不是抓取时间
    paid_at: datetime | None = None
    declared_day_only: bool = False
    paid_day_only: bool = False


@dataclass(frozen=True)
class Notice:
    kind: Literal["local_duplicate", "oa_paid", "oa_closed", "cross_order"]
    severity: Literal["medium", "high"]
    local_key: str | None
    order_keys: tuple[str, ...] = ()
    cross_company: bool = False
    late: bool = False


@dataclass(frozen=True)
class Decision:
    status: Literal["clear", "risk", "pending"]
    notices: tuple[Notice, ...]
    reason: str  # stable code；clear 仅指在已同步范围内暂未发现重复


def _relative(value: datetime | None, day_only: bool, source: LocalFact) -> str:
    """对比业务证据与收票时间；日期范围不能当实际发生时刻。"""
    if value is None:
        return "unknown"
    observed = source.observed_at
    received = source.received_at or observed
    if day_only:
        day = value.astimezone(_SHANGHAI).date()
        if day < observed.astimezone(_SHANGHAI).date():
            return "before"
        if day > received.astimezone(_SHANGHAI).date():
            return "after"
        return "same_day" if day == observed.astimezone(_SHANGHAI).date() else "window"
    if value < observed:
        return "before"
    if received > observed and value <= received:
        return "window"
    return "after" if value > observed else "simultaneous"


def evaluate(
    *, trigger: Literal["local", "oa"], orders: Iterable[OrderFact] = (),
    locals: Iterable[LocalFact] = (), current_local: LocalFact | None = None,
    local_duplicate: bool = False, parse_ok: bool = True, coverage_ok: bool = True,
    historical_local: bool = False,
) -> Decision:
    """本地触发传 current_local；OA 同步传全部相关 local 来源；同一报销单的多个附件只计一次。

    local_duplicate 由持久层判别独立观察路径（不含同目录重命名/重试）。告警仅含内部引用；
    幂等落库、脱敏展示与用户授权属于调用方。已知风险不能因覆盖不全消失。
    """
    if trigger not in ("local", "oa"):
        raise ValueError("INVALID_TRIGGER")
    if not parse_ok:
        return Decision("pending", (), "PARSE_UNVERIFIED")
    if trigger == "local" and current_local is None:
        raise ValueError("MISSING_LOCAL_SOURCE")

    by_key: dict[str, OrderFact] = {}
    for order in orders:
        if order.key in by_key and by_key[order.key] != order:
            # 同一个已结束单的状态来自同一快照；矛盾快照不能按输入顺序任取其一。
            return Decision("pending", (), "OA_EVIDENCE_CONFLICT")
        by_key[order.key] = order
    keys = tuple(sorted(by_key))
    notices: list[Notice] = []
    if trigger == "local" and local_duplicate:
        notices.append(Notice("local_duplicate", "medium", current_local.key))
    if len(keys) > 1:
        # 不能把税号、公司或附件数当成“第二张报销单”；有支付登记才升级风险。
        companies = {o.company for o in by_key.values() if o.company}
        notices.append(Notice("cross_order", "high" if any(o.paid for o in by_key.values()) else "medium",
                              None, keys, cross_company=len(companies) > 1))

    chronology_unknown = observation_uncertain = False
    sources = (current_local,) if trigger == "local" else sorted(locals, key=lambda s: s.key)
    for source in sources:
        if source.baseline:
            continue  # 历史基线只复核本地复收/跨报销单，不能因匹配到历史付款而刷屏。
        for key in keys:
            order = by_key[key]
            if trigger == "local" and not historical_local:
                paid = order.paid
            else:
                # 对迟到的 OA 或离线上传，按业务日期而非送达顺序归因。
                payment = _relative(order.paid_at, order.paid_day_only, source) if order.paid else None
                declaration = _relative(order.existed_at, order.declared_day_only, source)
                paid = payment == "before"
                if not paid and declaration != "before":
                    if "window" in (payment, declaration):
                        observation_uncertain = True
                    elif declaration != "after" or payment in ("same_day", "simultaneous"):
                        chronology_unknown = True
                    continue
            notices.append(Notice("oa_paid" if paid else "oa_closed", "high" if paid else "medium",
                                  source.key, (key,), late=trigger == "oa"))

    reason = ""
    if not coverage_ok:
        reason = "COVERAGE_INCOMPLETE"
    elif observation_uncertain:
        reason = "OBSERVATION_TIME_UNCERTAIN"
    elif chronology_unknown:
        reason = "OA_CHRONOLOGY_UNKNOWN"
    if notices:
        return Decision("risk", tuple(notices), reason or "RISK_FOUND")
    if reason:
        return Decision("pending", (), reason)
    return Decision("clear", (), "NO_REPEAT_IN_SYNCED_RANGE")
