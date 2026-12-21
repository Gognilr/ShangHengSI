"""管理员使用量统计与导出接口（V3261213-04）。

安全红线：
- 权限复用 require("sys.data", "sys.audit")。
- 所有 SQL 与响应严禁出现 task.title、文档名、原文、脱敏正文或任何用户消息；
  只做计数、Token 汇总、Decimal 费用汇总与时间戳聚合。
- 所有日/周/月分桶与热力图按 Asia/Shanghai 自然日/时段计算。
- CSV 导出仅在内存中流式生成（UTF-8 BOM），防公式注入，写脱敏审计日志 usage_exported。
"""
import csv
import io
import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import case, extract, func, or_, select
from sqlalchemy.orm import Session as DbSession

from app.audit import service as audit
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import (
    AccountCompany,
    AccountDepartment,
    InvoiceSource,
    LlmCall,
    Task,
    User,
)
from app.db.session import get_db
from app.security.deps import current_user
from app.security.errors import AppError, NotFoundError
from app.security.permissions import require
from app.security.sessions import client_ip

_perm = require("sys.data", "sys.audit")
router = APIRouter(prefix="/admin/usage", dependencies=[Depends(_perm)])

Granularity = Literal["day", "week", "month"]
RankBy = Literal["tasks", "tokens", "cost"]
SortBy = Literal["total_tasks", "tokens_total", "cost", "llm_calls", "last_active_at"]
SortOrder = Literal["desc", "asc"]

MODULES = ("review", "bid", "assistant", "meeting", "translate", "invoice")
MAX_RANGE_DAYS = 731
_COST_Q = Decimal("0.0001")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _tz() -> ZoneInfo:
    return ZoneInfo(get_settings().tz or "Asia/Shanghai")


def _fmt_cost(val: Any) -> str:
    if val is None:
        return "0.0000"
    dec = val if isinstance(val, Decimal) else Decimal(str(val))
    return str(dec.quantize(_COST_Q, rounding=ROUND_HALF_UP))


def _to_dec(val: Any) -> Decimal:
    if val is None:
        return Decimal("0")
    return val if isinstance(val, Decimal) else Decimal(str(val))


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _add_months(d: date, delta: int) -> date:
    idx = (d.year * 12 + (d.month - 1)) + delta
    year, month_idx = divmod(idx, 12)
    return date(year, month_idx + 1, 1)


def _resolve_range(
    granularity: Granularity, date_from: Optional[date], date_to: Optional[date]
) -> tuple[date, date, datetime, datetime, datetime, datetime]:
    """解析上海时区的日期区间，返回 (from, to, start_utc, end_utc, prev_start_utc, prev_end_utc)。"""
    tz = _tz()
    today = utcnow().astimezone(tz).date()
    if date_to is None:
        date_to = today
    if date_from is None:
        if granularity == "day":
            date_from = date_to - timedelta(days=13)
        elif granularity == "week":
            this_monday = date_to - timedelta(days=date_to.weekday())
            date_from = this_monday - timedelta(weeks=11)
        else:
            date_from = _add_months(_month_start(date_to), -11)
    if date_from > date_to:
        raise AppError(422, "VALIDATION_ERROR", "开始日期不能晚于结束日期")
    span_days = (date_to - date_from).days + 1
    if span_days > MAX_RANGE_DAYS:
        raise AppError(422, "VALIDATION_ERROR", "查询时间跨度不能超过 2 年")
    start_utc = datetime.combine(date_from, time.min, tz)
    end_utc = datetime.combine(date_to + timedelta(days=1), time.min, tz)
    prev_start_utc = datetime.combine(date_from - timedelta(days=span_days), time.min, tz)
    return date_from, date_to, start_utc, end_utc, prev_start_utc, start_utc


def _bucket_key(d: date, granularity: Granularity) -> str:
    if granularity == "day":
        return d.strftime("%Y-%m-%d")
    if granularity == "week":
        iso_year, iso_week, _ = d.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    return d.strftime("%Y-%m")


def _all_buckets(date_from: date, date_to: date, granularity: Granularity) -> list[str]:
    keys: list[str] = []
    if granularity == "day":
        cur = date_from
        while cur <= date_to:
            keys.append(_bucket_key(cur, granularity))
            cur += timedelta(days=1)
    elif granularity == "week":
        cur = date_from - timedelta(days=date_from.weekday())
        end = date_to - timedelta(days=date_to.weekday())
        while cur <= end:
            keys.append(_bucket_key(cur, granularity))
            cur += timedelta(weeks=1)
    else:
        cur = _month_start(date_from)
        end = _month_start(date_to)
        while cur <= end:
            keys.append(_bucket_key(cur, granularity))
            cur = _add_months(cur, 1)
    return keys


def _empty_modules() -> dict[str, int]:
    return {m: 0 for m in MODULES}


def _module_expr():
    return case(
        (Task.kind == "review", "review"),
        (Task.kind == "bid", "bid"),
        ((Task.kind == "assistant") & (Task.purpose == "chat"), "assistant"),
        ((Task.kind == "assistant") & (Task.purpose == "meeting"), "meeting"),
        ((Task.kind == "assistant") & (Task.purpose == "translate"), "translate"),
        else_="assistant",
    )


def _user_conds(
    company_id: Optional[uuid.UUID],
    department_id: Optional[uuid.UUID],
    user_id: Optional[uuid.UUID],
    q: Optional[str] = None,
) -> list:
    conds = []
    if user_id is not None:
        conds.append(User.id == user_id)
    if department_id is not None:
        conds.append(User.department_id == department_id)
    if company_id is not None:
        conds.append(AccountDepartment.company_id == company_id)
    if q and q.strip():
        kw = f"%{q.strip()}%"
        conds.append(or_(User.display_name.ilike(kw), User.username.ilike(kw)))
    return conds


def _org_options(db: DbSession) -> list[dict]:
    """返回公司/部门筛选项（仅含 id、name，避免无 sys.accounts 权限时下拉为空）。"""
    companies = {
        c.id: {"id": str(c.id), "name": c.name, "departments": []}
        for c in db.scalars(select(AccountCompany).order_by(AccountCompany.name))
    }
    for d in db.scalars(select(AccountDepartment).order_by(AccountDepartment.name)):
        if d.company_id in companies:
            companies[d.company_id]["departments"].append({"id": str(d.id), "name": d.name})
    return list(companies.values())


def _safe_csv_cell(val: Any) -> str:
    s = "" if val is None else str(val)
    if s and s[0] in _FORMULA_PREFIXES:
        return "'" + s
    return s


# ---------------------------------------------------------------- Pydantic 模型


class DeptOption(BaseModel):
    id: str
    name: str


class CompanyOption(BaseModel):
    id: str
    name: str
    departments: list[DeptOption]


class UsageKpi(BaseModel):
    total_tasks: int
    prev_total_tasks: int
    active_users: int
    total_users: int
    llm_calls: int
    tokens_in: int
    tokens_out: int
    tokens_cached: int
    total_cost: str
    error_or_blocked_calls: int


class UsageSeriesPoint(BaseModel):
    bucket: str
    by_module: dict[str, int]
    total_tasks: int
    active_users: int
    tokens_total: int
    cost: str


class ModuleShareItem(BaseModel):
    module: str
    count: int
    ratio: float


class TopUserItem(BaseModel):
    user_id: str
    display_name: str
    username: str
    company_name: Optional[str] = None
    department_name: Optional[str] = None
    total_tasks: int
    tokens_total: int
    cost: str


class UsageSummaryOut(BaseModel):
    granularity: Granularity
    date_from: date
    date_to: date
    kpi: UsageKpi
    series: list[UsageSeriesPoint]
    module_share: list[ModuleShareItem]
    top_users: list[TopUserItem]
    heatmap: list[list[int]]
    org_options: list[CompanyOption]


class UsageUserRow(BaseModel):
    user_id: str
    display_name: str
    username: str
    company_name: Optional[str] = None
    department_name: Optional[str] = None
    total_tasks: int
    by_module: dict[str, int]
    llm_calls: int
    tokens_in: int
    tokens_out: int
    tokens_cached: int
    tokens_total: int
    cost: str
    last_active_at: Optional[datetime] = None


class UsageUsersPage(BaseModel):
    items: list[UsageUserRow]
    total: int
    page: int
    page_size: int


class UsageUserBrief(BaseModel):
    user_id: str
    display_name: str
    username: str
    company_name: Optional[str] = None
    department_name: Optional[str] = None


class UsageUserTrendOut(BaseModel):
    user: UsageUserBrief
    granularity: Granularity
    date_from: date
    date_to: date
    totals: UsageUserRow
    series: list[UsageSeriesPoint]


# ---------------------------------------------------------------- 内部聚合辅助


def _matched_users(
    db: DbSession,
    company_id: Optional[uuid.UUID],
    department_id: Optional[uuid.UUID],
    user_id: Optional[uuid.UUID],
    q: Optional[str] = None,
) -> list[tuple[User, Optional[str], Optional[str]]]:
    conds = _user_conds(company_id, department_id, user_id, q)
    stmt = (
        select(User, AccountCompany.name, AccountDepartment.name)
        .outerjoin(AccountDepartment, AccountDepartment.id == User.department_id)
        .outerjoin(AccountCompany, AccountCompany.id == AccountDepartment.company_id)
        .where(*conds)
        .order_by(User.created_at, User.username)
    )
    return list(db.execute(stmt).all())


def _aggregate_by_user(
    db: DbSession,
    user_ids: list[uuid.UUID],
    start_utc: datetime,
    end_utc: datetime,
) -> dict[uuid.UUID, dict[str, Any]]:
    stats: dict[uuid.UUID, dict[str, Any]] = {
        uid: {
            "by_module": _empty_modules(),
            "llm_calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "tokens_cached": 0,
            "cost": Decimal("0"),
            "last_active_at": None,
        }
        for uid in user_ids
    }
    if not user_ids:
        return stats

    def _bump_last(uid: uuid.UUID, ts: Optional[datetime]) -> None:
        if ts is None:
            return
        cur = stats[uid]["last_active_at"]
        if cur is None or ts > cur:
            stats[uid]["last_active_at"] = ts

    mod_expr = _module_expr()
    task_rows = db.execute(
        select(Task.owner_id, mod_expr, func.count(), func.max(Task.created_at))
        .where(
            Task.owner_id.in_(user_ids),
            Task.created_at >= start_utc,
            Task.created_at < end_utc,
        )
        .group_by(Task.owner_id, mod_expr)
    ).all()
    for uid, mod, cnt, max_ts in task_rows:
        stats[uid]["by_module"][mod] += int(cnt)
        _bump_last(uid, max_ts)

    inv_rows = db.execute(
        select(InvoiceSource.owner_id, func.count(), func.max(InvoiceSource.received_at))
        .where(
            InvoiceSource.source_kind == "local",
            InvoiceSource.owner_id.in_(user_ids),
            InvoiceSource.received_at >= start_utc,
            InvoiceSource.received_at < end_utc,
        )
        .group_by(InvoiceSource.owner_id)
    ).all()
    for uid, cnt, max_ts in inv_rows:
        stats[uid]["by_module"]["invoice"] += int(cnt)
        _bump_last(uid, max_ts)

    llm_rows = db.execute(
        select(
            LlmCall.user_id,
            func.count(),
            func.coalesce(func.sum(LlmCall.tokens_in), 0),
            func.coalesce(func.sum(LlmCall.tokens_out), 0),
            func.coalesce(func.sum(LlmCall.tokens_cached), 0),
            func.coalesce(func.sum(LlmCall.cost), 0),
            func.max(LlmCall.created_at),
        )
        .where(
            LlmCall.user_id.in_(user_ids),
            LlmCall.created_at >= start_utc,
            LlmCall.created_at < end_utc,
        )
        .group_by(LlmCall.user_id)
    ).all()
    for uid, calls, tin, tout, tcache, cost, max_ts in llm_rows:
        st = stats[uid]
        st["llm_calls"] = int(calls)
        st["tokens_in"] = int(tin)
        st["tokens_out"] = int(tout)
        st["tokens_cached"] = int(tcache)
        st["cost"] = _to_dec(cost)
        _bump_last(uid, max_ts)

    return stats


def _build_user_rows(
    users: list[tuple[User, Optional[str], Optional[str]]],
    stats: dict[uuid.UUID, dict[str, Any]],
) -> list[tuple[UsageUserRow, Decimal]]:
    rows: list[tuple[UsageUserRow, Decimal]] = []
    for u, comp_name, dept_name in users:
        st = stats[u.id]
        by_mod = st["by_module"]
        total_tasks = sum(by_mod.values())
        tokens_total = st["tokens_in"] + st["tokens_out"]
        cost_dec: Decimal = st["cost"]
        last_at = st["last_active_at"] or u.last_login_at
        rows.append(
            (
                UsageUserRow(
                    user_id=str(u.id),
                    display_name=u.display_name,
                    username=u.username,
                    company_name=comp_name,
                    department_name=dept_name,
                    total_tasks=total_tasks,
                    by_module=by_mod,
                    llm_calls=st["llm_calls"],
                    tokens_in=st["tokens_in"],
                    tokens_out=st["tokens_out"],
                    tokens_cached=st["tokens_cached"],
                    tokens_total=tokens_total,
                    cost=_fmt_cost(cost_dec),
                    last_active_at=last_at,
                ),
                cost_dec,
            )
        )
    return rows


def _build_series(
    db: DbSession,
    granularity: Granularity,
    date_from: date,
    date_to: date,
    start_utc: datetime,
    end_utc: datetime,
    user_ids: list[uuid.UUID],
) -> tuple[list[UsageSeriesPoint], list[list[int]], set[uuid.UUID]]:
    buckets = _all_buckets(date_from, date_to, granularity)
    series_map: dict[str, dict[str, Any]] = {
        b: {
            "by_module": _empty_modules(),
            "active_set": set(),
            "tokens_total": 0,
            "cost": Decimal("0"),
        }
        for b in buckets
    }
    heatmap = [[0 for _ in range(24)] for _ in range(7)]
    active_users: set[uuid.UUID] = set()

    if not user_ids:
        return (
            [
                UsageSeriesPoint(
                    bucket=b,
                    by_module=_empty_modules(),
                    total_tasks=0,
                    active_users=0,
                    tokens_total=0,
                    cost="0.0000",
                )
                for b in buckets
            ],
            heatmap,
            active_users,
        )

    tz_name = _tz().key

    # 任务按时间桶与模块聚合（不含任何标题或正文）
    task_bucket = func.date_trunc(granularity, func.timezone(tz_name, Task.created_at))
    mod_expr = _module_expr()
    for b_dt, mod, uid, cnt in db.execute(
        select(task_bucket, mod_expr, Task.owner_id, func.count())
        .where(
            Task.owner_id.in_(user_ids),
            Task.created_at >= start_utc,
            Task.created_at < end_utc,
        )
        .group_by(task_bucket, mod_expr, Task.owner_id)
    ).all():
        key = _bucket_key(b_dt.date(), granularity)
        if key in series_map:
            series_map[key]["by_module"][mod] += int(cnt)
            series_map[key]["active_set"].add(uid)
            active_users.add(uid)

    # 发票本地上传按时间桶聚合
    inv_bucket = func.date_trunc(granularity, func.timezone(tz_name, InvoiceSource.received_at))
    for b_dt, uid, cnt in db.execute(
        select(inv_bucket, InvoiceSource.owner_id, func.count())
        .where(
            InvoiceSource.source_kind == "local",
            InvoiceSource.owner_id.in_(user_ids),
            InvoiceSource.received_at >= start_utc,
            InvoiceSource.received_at < end_utc,
        )
        .group_by(inv_bucket, InvoiceSource.owner_id)
    ).all():
        key = _bucket_key(b_dt.date(), granularity)
        if key in series_map:
            series_map[key]["by_module"]["invoice"] += int(cnt)
            series_map[key]["active_set"].add(uid)
            active_users.add(uid)

    # LLM 调用按时间桶聚合 Token 与 Decimal 费用
    llm_bucket = func.date_trunc(granularity, func.timezone(tz_name, LlmCall.created_at))
    for b_dt, tin, tout, cost in db.execute(
        select(
            llm_bucket,
            func.coalesce(func.sum(LlmCall.tokens_in), 0),
            func.coalesce(func.sum(LlmCall.tokens_out), 0),
            func.coalesce(func.sum(LlmCall.cost), 0),
        )
        .where(
            LlmCall.user_id.in_(user_ids),
            LlmCall.created_at >= start_utc,
            LlmCall.created_at < end_utc,
        )
        .group_by(llm_bucket)
    ).all():
        key = _bucket_key(b_dt.date(), granularity)
        if key in series_map:
            series_map[key]["tokens_total"] += int(tin) + int(tout)
            series_map[key]["cost"] += _to_dec(cost)

    # 7×24 热力图（按 Asia/Shanghai：周一=0 .. 周日=6，小时=0..23）
    t_dow = extract("isodow", func.timezone(tz_name, Task.created_at))
    t_hour = extract("hour", func.timezone(tz_name, Task.created_at))
    for dow, hour, cnt in db.execute(
        select(t_dow, t_hour, func.count())
        .where(
            Task.owner_id.in_(user_ids),
            Task.created_at >= start_utc,
            Task.created_at < end_utc,
        )
        .group_by(t_dow, t_hour)
    ).all():
        heatmap[int(dow) - 1][int(hour)] += int(cnt)

    i_dow = extract("isodow", func.timezone(tz_name, InvoiceSource.received_at))
    i_hour = extract("hour", func.timezone(tz_name, InvoiceSource.received_at))
    for dow, hour, cnt in db.execute(
        select(i_dow, i_hour, func.count())
        .where(
            InvoiceSource.source_kind == "local",
            InvoiceSource.owner_id.in_(user_ids),
            InvoiceSource.received_at >= start_utc,
            InvoiceSource.received_at < end_utc,
        )
        .group_by(i_dow, i_hour)
    ).all():
        heatmap[int(dow) - 1][int(hour)] += int(cnt)

    series = [
        UsageSeriesPoint(
            bucket=b,
            by_module=series_map[b]["by_module"],
            total_tasks=sum(series_map[b]["by_module"].values()),
            active_users=len(series_map[b]["active_set"]),
            tokens_total=series_map[b]["tokens_total"],
            cost=_fmt_cost(series_map[b]["cost"]),
        )
        for b in buckets
    ]
    return series, heatmap, active_users


# ---------------------------------------------------------------- 路由接口


@router.get("/summary", response_model=UsageSummaryOut)
def usage_summary(
    granularity: Granularity = Query("day"),
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    company_id: Optional[uuid.UUID] = Query(None),
    department_id: Optional[uuid.UUID] = Query(None),
    user_id: Optional[uuid.UUID] = Query(None),
    rank_by: RankBy = Query("tasks"),
    db: DbSession = Depends(get_db),
) -> UsageSummaryOut:
    d_from, d_to, start_utc, end_utc, prev_start_utc, prev_end_utc = _resolve_range(
        granularity, date_from, date_to
    )
    users = _matched_users(db, company_id, department_id, user_id)
    user_ids = [u.id for u, _, _ in users]
    total_users = sum(1 for u, _, _ in users if u.status == "active")

    series, heatmap, active_users = _build_series(
        db, granularity, d_from, d_to, start_utc, end_utc, user_ids
    )
    user_stats = _aggregate_by_user(db, user_ids, start_utc, end_utc)
    user_rows = _build_user_rows(users, user_stats)

    mod_totals = _empty_modules()
    total_tasks = 0
    for pt in series:
        total_tasks += pt.total_tasks
        for m in MODULES:
            mod_totals[m] += pt.by_module[m]

    prev_total_tasks = 0
    llm_calls = 0
    tokens_in = 0
    tokens_out = 0
    tokens_cached = 0
    total_cost = Decimal("0")
    error_or_blocked_calls = 0

    if user_ids:
        prev_tasks = db.scalar(
            select(func.count())
            .select_from(Task)
            .where(
                Task.owner_id.in_(user_ids),
                Task.created_at >= prev_start_utc,
                Task.created_at < prev_end_utc,
            )
        ) or 0
        prev_inv = db.scalar(
            select(func.count())
            .select_from(InvoiceSource)
            .where(
                InvoiceSource.source_kind == "local",
                InvoiceSource.owner_id.in_(user_ids),
                InvoiceSource.received_at >= prev_start_utc,
                InvoiceSource.received_at < prev_end_utc,
            )
        ) or 0
        prev_total_tasks = int(prev_tasks) + int(prev_inv)

        c_calls, c_in, c_out, c_cached, c_cost, c_err = db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(LlmCall.tokens_in), 0),
                func.coalesce(func.sum(LlmCall.tokens_out), 0),
                func.coalesce(func.sum(LlmCall.tokens_cached), 0),
                func.coalesce(func.sum(LlmCall.cost), 0),
                func.coalesce(func.sum(case((LlmCall.status.in_(["error", "blocked"]), 1), else_=0)), 0),
            ).where(
                LlmCall.user_id.in_(user_ids),
                LlmCall.created_at >= start_utc,
                LlmCall.created_at < end_utc,
            )
        ).one()
        llm_calls = int(c_calls)
        tokens_in = int(c_in)
        tokens_out = int(c_out)
        tokens_cached = int(c_cached)
        total_cost = _to_dec(c_cost)
        error_or_blocked_calls = int(c_err)

    module_share = [
        ModuleShareItem(
            module=m,
            count=mod_totals[m],
            ratio=round(mod_totals[m] / total_tasks, 4) if total_tasks > 0 else 0.0,
        )
        for m in MODULES
    ]

    if rank_by == "tokens":
        sorted_rows = sorted(user_rows, key=lambda pair: (pair[0].tokens_total, pair[0].total_tasks), reverse=True)
    elif rank_by == "cost":
        sorted_rows = sorted(user_rows, key=lambda pair: (pair[1], pair[0].tokens_total), reverse=True)
    else:
        sorted_rows = sorted(user_rows, key=lambda pair: (pair[0].total_tasks, pair[0].tokens_total), reverse=True)

    top_users = [
        TopUserItem(
            user_id=r.user_id,
            display_name=r.display_name,
            username=r.username,
            company_name=r.company_name,
            department_name=r.department_name,
            total_tasks=r.total_tasks,
            tokens_total=r.tokens_total,
            cost=r.cost,
        )
        for r, _ in sorted_rows[:10]
        if r.total_tasks > 0 or r.tokens_total > 0 or r.llm_calls > 0
    ]

    return UsageSummaryOut(
        granularity=granularity,
        date_from=d_from,
        date_to=d_to,
        kpi=UsageKpi(
            total_tasks=total_tasks,
            prev_total_tasks=prev_total_tasks,
            active_users=len(active_users),
            total_users=total_users,
            llm_calls=llm_calls,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            tokens_cached=tokens_cached,
            total_cost=_fmt_cost(total_cost),
            error_or_blocked_calls=error_or_blocked_calls,
        ),
        series=series,
        module_share=module_share,
        top_users=top_users,
        heatmap=heatmap,
        org_options=[CompanyOption(**c) for c in _org_options(db)],
    )


def _sort_user_rows(
    rows: list[tuple[UsageUserRow, Decimal]], sort_by: SortBy, order: SortOrder
) -> list[UsageUserRow]:
    reverse = order == "desc"
    if sort_by == "last_active_at":
        with_ts = [r for r, _ in rows if r.last_active_at is not None]
        without_ts = [r for r, _ in rows if r.last_active_at is None]
        with_ts.sort(key=lambda r: r.last_active_at, reverse=reverse)
        return with_ts + without_ts
    if sort_by == "cost":
        rows_sorted = sorted(rows, key=lambda pair: (pair[1], pair[0].tokens_total), reverse=reverse)
    elif sort_by == "tokens_total":
        rows_sorted = sorted(rows, key=lambda pair: (pair[0].tokens_total, pair[0].total_tasks), reverse=reverse)
    elif sort_by == "llm_calls":
        rows_sorted = sorted(rows, key=lambda pair: (pair[0].llm_calls, pair[0].total_tasks), reverse=reverse)
    else:
        rows_sorted = sorted(rows, key=lambda pair: (pair[0].total_tasks, pair[0].tokens_total), reverse=reverse)
    return [r for r, _ in rows_sorted]


@router.get("/users", response_model=UsageUsersPage)
def usage_users(
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    company_id: Optional[uuid.UUID] = Query(None),
    department_id: Optional[uuid.UUID] = Query(None),
    user_id: Optional[uuid.UUID] = Query(None),
    q: Optional[str] = Query(None, max_length=60),
    sort_by: SortBy = Query("total_tasks"),
    order: SortOrder = Query("desc"),
    page: int = Query(1, ge=1, le=100000),
    page_size: int = Query(20, ge=1, le=100),
    db: DbSession = Depends(get_db),
) -> UsageUsersPage:
    _, _, start_utc, end_utc, _, _ = _resolve_range("day", date_from, date_to)
    users = _matched_users(db, company_id, department_id, user_id, q)
    user_ids = [u.id for u, _, _ in users]
    stats = _aggregate_by_user(db, user_ids, start_utc, end_utc)
    ordered = _sort_user_rows(_build_user_rows(users, stats), sort_by, order)
    total = len(ordered)
    offset = (page - 1) * page_size
    return UsageUsersPage(
        items=ordered[offset : offset + page_size],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/users/{user_id}/trend", response_model=UsageUserTrendOut)
def usage_user_trend(
    user_id: str,
    granularity: Granularity = Query("day"),
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    db: DbSession = Depends(get_db),
) -> UsageUserTrendOut:
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        raise NotFoundError("USER_NOT_FOUND", "账号不存在") from None
    found = _matched_users(db, None, None, uid)
    if not found:
        raise NotFoundError("USER_NOT_FOUND", "账号不存在")
    d_from, d_to, start_utc, end_utc, _, _ = _resolve_range(granularity, date_from, date_to)
    stats = _aggregate_by_user(db, [uid], start_utc, end_utc)
    totals_row, _ = _build_user_rows(found, stats)[0]
    series, _, _ = _build_series(db, granularity, d_from, d_to, start_utc, end_utc, [uid])
    u, comp_name, dept_name = found[0]
    return UsageUserTrendOut(
        user=UsageUserBrief(
            user_id=str(u.id),
            display_name=u.display_name,
            username=u.username,
            company_name=comp_name,
            department_name=dept_name,
        ),
        granularity=granularity,
        date_from=d_from,
        date_to=d_to,
        totals=totals_row,
        series=series,
    )


@router.get("/export")
def usage_export(
    request: Request,
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    company_id: Optional[uuid.UUID] = Query(None),
    department_id: Optional[uuid.UUID] = Query(None),
    user_id: Optional[uuid.UUID] = Query(None),
    q: Optional[str] = Query(None, max_length=60),
    sort_by: SortBy = Query("total_tasks"),
    order: SortOrder = Query("desc"),
    admin: User = Depends(current_user),
    db: DbSession = Depends(get_db),
) -> StreamingResponse:
    d_from, d_to, start_utc, end_utc, _, _ = _resolve_range("day", date_from, date_to)
    tz = _tz()
    users = _matched_users(db, company_id, department_id, user_id, q)
    user_ids = [u.id for u, _, _ in users]
    stats = _aggregate_by_user(db, user_ids, start_utc, end_utc)
    ordered = _sort_user_rows(_build_user_rows(users, stats), sort_by, order)

    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "姓名",
            "用户名",
            "公司",
            "部门",
            "总任务量",
            "文件审核",
            "标书初审",
            "工作台对话",
            "会议纪要",
            "翻译",
            "发票管家",
            "模型调用数",
            "输入Token",
            "输出Token",
            "缓存命中Token",
            "Token合计",
            "估算费用(元)",
            "最近活跃时间(北京时间)",
        ]
    )
    for r in ordered:
        last_str = r.last_active_at.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S") if r.last_active_at else ""
        writer.writerow(
            [
                _safe_csv_cell(r.display_name),
                _safe_csv_cell(r.username),
                _safe_csv_cell(r.company_name or ""),
                _safe_csv_cell(r.department_name or ""),
                r.total_tasks,
                r.by_module["review"],
                r.by_module["bid"],
                r.by_module["assistant"],
                r.by_module["meeting"],
                r.by_module["translate"],
                r.by_module["invoice"],
                r.llm_calls,
                r.tokens_in,
                r.tokens_out,
                r.tokens_cached,
                r.tokens_total,
                r.cost,
                last_str,
            ]
        )

    audit.record(
        db,
        "usage_exported",
        user_id=admin.id,
        target_type="usage",
        target_id=f"{d_from.isoformat()}:{d_to.isoformat()}",
        detail={
            "from": d_from.isoformat(),
            "to": d_to.isoformat(),
            "company_id": str(company_id) if company_id else None,
            "department_id": str(department_id) if department_id else None,
            "user_id": str(user_id) if user_id else None,
            "has_query": bool(q and q.strip()),
            "rows": len(ordered),
        },
        ip=client_ip(request),
    )
    db.commit()

    filename = f"usage-{d_from.strftime('%Y%m%d')}-{d_to.strftime('%Y%m%d')}.csv"
    payload = buf.getvalue().encode("utf-8")
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
