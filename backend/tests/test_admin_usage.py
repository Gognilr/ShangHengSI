"""V3261213-04：管理员使用量统计与 CSV 导出测试。

覆盖核心正常流与安全红线：
- 权限复用 sys.data / sys.audit，普通用户访问返回 403；
- 上海时区日/周/月分桶与补零（含 UTC 跨零点边界）；
- 六模块归类、公司/部门筛选与 org_options；
- Decimal 费用精确汇总（ROUND_HALF_UP）、环比、Top 10 排行与 7×24 热力图；
- 用户明细表搜索/排序/分页与个人趋势抽屉接口（含 404 校验）；
- CSV 导出含 UTF-8 BOM、防公式注入、写脱敏审计日志 usage_exported；
- 绝对红线：任何接口与导出均不得泄漏 task.title 或 request_text。
"""
import csv
import io
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from app.db.models import (
    AccountCompany,
    AccountDepartment,
    AuditLog,
    InvoiceSource,
    LlmCall,
    Role,
    Task,
    User,
    UserRole,
)

SECRET_TITLE = "绝密测试合同标题-不得泄漏"
SECRET_BODY = "绝密测试正文内容-不得泄漏"


def _grant_role(db_sessionmaker, user_id, name: str, perms: list[str]) -> None:
    with db_sessionmaker.begin() as db:
        role = Role(name=name, permissions=perms)
        db.add(role)
        db.flush()
        db.add(UserRole(user_id=user_id, role_id=role.id))


def _seed_usage_data(db_sessionmaker, make_user):
    alice = make_user("usage_alice")
    bob = make_user("usage_bob")
    charlie = make_user("usage_charlie")

    with db_sessionmaker.begin() as db:
        comp_a = AccountCompany(name="华东测试公司")
        comp_b = AccountCompany(name="华南测试公司")
        db.add_all([comp_a, comp_b])
        db.flush()

        dept_a1 = AccountDepartment(company_id=comp_a.id, name="法务部")
        dept_b1 = AccountDepartment(company_id=comp_b.id, name="财务部")
        db.add_all([dept_a1, dept_b1])
        db.flush()

        u_alice = db.get(User, alice.id)
        u_alice.display_name = "=Alice测试"
        u_alice.department_id = dept_a1.id
        u_bob = db.get(User, bob.id)
        u_bob.display_name = "Bob同事"
        u_bob.department_id = dept_a1.id
        u_charlie = db.get(User, charlie.id)
        u_charlie.display_name = "Charlie外部"
        u_charlie.department_id = dept_b1.id

        # UTC 2026-12-19 16:30 == Asia/Shanghai 2026-12-20 00:30（周日 0 点）
        ts_boundary = datetime(2026, 12, 19, 16, 30, tzinfo=timezone.utc)
        # Asia/Shanghai 2026-12-21 09:15（周一 9 点）
        ts_mon = datetime(2026, 12, 21, 1, 15, tzinfo=timezone.utc)
        # 上一等长周期（2026-12-18 10:00 CST）
        ts_prev = datetime(2026, 12, 18, 2, 0, tzinfo=timezone.utc)

        def _task(owner_id, kind, purpose, created_at, title=SECRET_TITLE):
            return Task(
                owner_id=owner_id,
                title=title,
                kind=kind,
                purpose=purpose,
                stance="purchase",
                source="incoming",
                policy="ai",
                status="active",
                created_at=created_at,
                last_activity_at=created_at,
            )

        db.add_all(
            [
                _task(alice.id, "review", "chat", ts_boundary),
                _task(alice.id, "bid", "chat", ts_mon),
                _task(alice.id, "assistant", "chat", ts_mon),
                _task(bob.id, "assistant", "meeting", ts_mon),
                _task(charlie.id, "assistant", "translate", ts_mon),
                # 上一周期 1 条，用于验证环比
                _task(alice.id, "review", "chat", ts_prev),
            ]
        )

        # 本地发票归档 1 件（Alice，2026-12-21 CST）
        db.add(
            InvoiceSource(
                source_kind="local",
                owner_id=alice.id,
                file_sha256="a" * 64,
                occurrence_key="b" * 64,
                observed_at=ts_mon,
                received_at=ts_mon,
            )
        )

        # LLM 调用（验证 Decimal 精确求和：0.06175 + 0.06170 = 0.12345 -> ROUND_HALF_UP 为 0.1235）
        db.add_all(
            [
                LlmCall(
                    user_id=alice.id,
                    purpose="review",
                    model_name="test-model",
                    task_title=SECRET_TITLE,
                    request_text=SECRET_BODY,
                    status="sent",
                    tokens_in=1000,
                    tokens_out=500,
                    tokens_cached=400,
                    cost=Decimal("0.061750"),
                    created_at=ts_mon,
                ),
                LlmCall(
                    user_id=alice.id,
                    purpose="chat",
                    model_name="test-model",
                    task_title=SECRET_TITLE,
                    request_text=SECRET_BODY,
                    status="sent",
                    tokens_in=1000,
                    tokens_out=300,
                    tokens_cached=600,
                    cost=Decimal("0.061700"),
                    created_at=ts_mon,
                ),
                LlmCall(
                    user_id=bob.id,
                    purpose="assist",
                    model_name="test-model",
                    status="blocked",
                    tokens_in=0,
                    tokens_out=0,
                    tokens_cached=0,
                    cost=None,
                    created_at=ts_mon,
                ),
            ]
        )

    return {
        "alice": alice,
        "bob": bob,
        "charlie": charlie,
        "comp_a": comp_a,
        "dept_a1": dept_a1,
        "comp_b": comp_b,
    }


def test_usage_permissions_and_summary_buckets_cost(login, make_user, db_sessionmaker):
    data = _seed_usage_data(db_sessionmaker, make_user)

    normal_c, _ = login(data["bob"].username)
    assert normal_c.get("/api/v1/admin/usage/summary").status_code == 403
    assert normal_c.get("/api/v1/admin/usage/users").status_code == 403
    assert normal_c.get("/api/v1/admin/usage/export").status_code == 403

    data_admin = make_user("usage_data_admin")
    audit_admin = make_user("usage_audit_admin")
    _grant_role(db_sessionmaker, data_admin.id, "统计数据角色", ["sys.data"])
    _grant_role(db_sessionmaker, audit_admin.id, "统计审计角色", ["sys.audit"])

    c_data, _ = login(data_admin.username)
    c_audit, _ = login(audit_admin.username)

    # sys.audit 同样可访问
    assert c_audit.get("/api/v1/admin/usage/summary").status_code == 200

    # 按日查询 2026-12-19 ~ 2026-12-21（共 3 天，含补零与上海跨零点校验）
    res = c_data.get(
        "/api/v1/admin/usage/summary",
        params={"granularity": "day", "from": "2026-12-19", "to": "2026-12-21"},
    )
    assert res.status_code == 200, res.text
    raw_text = res.text
    assert SECRET_TITLE not in raw_text
    assert SECRET_BODY not in raw_text

    body = res.json()
    kpi = body["kpi"]
    assert kpi["total_tasks"] == 6
    assert kpi["prev_total_tasks"] == 1
    assert kpi["active_users"] == 3
    assert kpi["llm_calls"] == 3
    assert kpi["tokens_in"] == 2000
    assert kpi["tokens_out"] == 800
    assert kpi["tokens_cached"] == 1000
    assert kpi["total_cost"] == "0.1235"
    assert kpi["error_or_blocked_calls"] == 1

    # 3 天连续桶：12-19 应为 0（UTC 16:30 已跨入北京 12-20）
    series = {pt["bucket"]: pt for pt in body["series"]}
    assert list(series.keys()) == ["2026-12-19", "2026-12-20", "2026-12-21"]
    assert series["2026-12-19"]["total_tasks"] == 0
    assert series["2026-12-20"]["by_module"]["review"] == 1
    assert series["2026-12-21"]["total_tasks"] == 5
    assert series["2026-12-21"]["by_module"]["invoice"] == 1

    # 7×24 热力图：周日 0 点（idx 6,0）=1，周一 9 点（idx 0,9）=5
    heatmap = body["heatmap"]
    assert len(heatmap) == 7 and all(len(row) == 24 for row in heatmap)
    assert heatmap[6][0] == 1
    assert heatmap[0][9] == 5

    # 模块占比 6 项齐全
    share = {s["module"]: s["count"] for s in body["module_share"]}
    assert share == {
        "review": 1,
        "bid": 1,
        "assistant": 1,
        "meeting": 1,
        "translate": 1,
        "invoice": 1,
    }

    # 按公司筛选：华东公司不含 Charlie 的翻译任务
    res_co = c_data.get(
        "/api/v1/admin/usage/summary",
        params={
            "granularity": "week",
            "from": "2026-12-14",
            "to": "2026-12-21",
            "company_id": str(data["comp_a"].id),
            "rank_by": "cost",
        },
    )
    assert res_co.status_code == 200
    body_co = res_co.json()
    assert len(body_co["series"]) == 2  # 2026-W51, 2026-W52
    assert body_co["kpi"]["total_tasks"] == 6  # Alice 4 + Bob 1 + prev Alice 1
    assert body_co["top_users"][0]["user_id"] == str(data["alice"].id)
    assert len(body_co["org_options"]) == 2

    # 按月分桶补零
    res_mo = c_data.get(
        "/api/v1/admin/usage/summary",
        params={"granularity": "month", "from": "2026-10-01", "to": "2026-12-21"},
    )
    assert res_mo.status_code == 200
    assert [pt["bucket"] for pt in res_mo.json()["series"]] == ["2026-10", "2026-11", "2026-12"]


def test_usage_users_trend_and_csv_export(login, make_user, db_sessionmaker):
    data = _seed_usage_data(db_sessionmaker, make_user)
    admin = make_user("usage_export_admin")
    _grant_role(db_sessionmaker, admin.id, "统计导出角色", ["sys.data", "sys.audit"])
    client, _ = login(admin.username)

    # 明细表：按总任务量倒序，搜索与分页
    res_u = client.get(
        "/api/v1/admin/usage/users",
        params={"from": "2026-12-19", "to": "2026-12-21", "sort_by": "total_tasks", "order": "desc", "page_size": 2},
    )
    assert res_u.status_code == 200
    body_u = res_u.json()
    assert len(body_u["items"]) == 2
    assert body_u["items"][0]["user_id"] == str(data["alice"].id)
    assert body_u["items"][0]["total_tasks"] == 4
    assert body_u["items"][0]["cost"] == "0.1235"

    res_q = client.get(
        "/api/v1/admin/usage/users",
        params={"from": "2026-12-19", "to": "2026-12-21", "q": "Charlie"},
    )
    assert res_q.json()["total"] == 1
    assert res_q.json()["items"][0]["by_module"]["translate"] == 1

    # 个人趋势接口与 404
    assert client.get("/api/v1/admin/usage/users/not-a-uuid/trend").status_code == 404
    assert client.get(f"/api/v1/admin/usage/users/{uuid.uuid4()}/trend").status_code == 404

    trend_res = client.get(
        f"/api/v1/admin/usage/users/{data['alice'].id}/trend",
        params={"granularity": "day", "from": "2026-12-19", "to": "2026-12-21"},
    )
    assert trend_res.status_code == 200
    trend = trend_res.json()
    assert [p["total_tasks"] for p in trend["series"]] == [0, 1, 3]
    assert trend["totals"]["tokens_total"] == 2800

    # CSV 导出：BOM、公式注入转义、无敏感正文、审计日志
    exp = client.get(
        "/api/v1/admin/usage/export",
        params={"from": "2026-12-19", "to": "2026-12-21"},
    )
    assert exp.status_code == 200
    assert "text/csv" in exp.headers["content-type"]
    assert 'filename="usage-20261219-20261221.csv"' in exp.headers["content-disposition"]
    raw_bytes = exp.content
    assert raw_bytes.startswith(b"\xef\xbb\xbf")
    text_csv = raw_bytes.decode("utf-8-sig")
    assert SECRET_TITLE not in text_csv
    assert SECRET_BODY not in text_csv

    rows = list(csv.reader(io.StringIO(text_csv)))
    assert rows[0][0] == "姓名"
    # Alice 的显示名以 "=" 开头，必须被前置 "'" 防公式注入
    assert rows[1][0] == "'=Alice测试"
    assert rows[1][16] == "0.1235"

    with db_sessionmaker() as db:
        log = db.scalar(select(AuditLog).where(AuditLog.action == "usage_exported"))
        assert log is not None
        assert log.detail["from"] == "2026-12-19"
        assert log.detail["to"] == "2026-12-21"
        assert log.detail["rows"] >= 3
        assert SECRET_TITLE not in str(log.detail)
        assert "Alice" not in str(log.detail)
