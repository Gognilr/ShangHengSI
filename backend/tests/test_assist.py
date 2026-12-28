"""局域网远程协助后端代表性测试（SI-02A）。

覆盖：角色与权限交集校验、浏览器与伪造确认防绕过、报到不延长登录、设备筛选、
员工决定与权限不越界、降权为只看、幂等结束与审计、可控时钟下的全部超时及实例/IP/权限失效。
全部使用虚构账号与虚拟设备。
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.assist import service as assist_svc
from app.db.models import AuditLog, DeviceSession, Role, UserRole


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


@pytest.fixture
def clock(monkeypatch):
    clk = FakeClock(datetime.now(timezone.utc))
    monkeypatch.setattr(assist_svc, "_clock", clk)
    return clk


def _bind_desktop(client, csrf: str, *, device_name: str, ip: str) -> tuple[str, str]:
    """模拟桌面端通过 60 秒 bind-code 绑定设备，返回 (device_token, device_session_id)。"""
    r_code = client.post(
        "/api/v1/auth/device/bind-code",
        headers={"X-CSRF-Token": csrf, "X-Forwarded-For": ip},
    )
    assert r_code.status_code == 200, r_code.text
    bind_code = r_code.json()["bind_code"]

    r_bind = client.post(
        "/api/v1/auth/device/bind",
        json={"bind_code": bind_code, "device_name": device_name, "client_version": "3.2612.14"},
        headers={"X-Forwarded-For": ip},
    )
    assert r_bind.status_code == 200, r_bind.text
    data = r_bind.json()
    return data["device_token"], data["device_session_id"]


def _report_presence(
    client,
    device_token: str,
    *,
    instance_id: str,
    ip: str,
    screen_locked: bool = False,
    busy: bool = False,
    component_ready: bool = True,
):
    return client.post(
        "/api/v1/assist/presence",
        json={
            "instance_id": instance_id,
            "client_version": "3.2612.14",
            "component_version": "1.0.0",
            "component_ready": component_ready,
            "screen_locked": screen_locked,
            "busy": busy,
            "wait_seconds": 0,
        },
        headers={"Authorization": f"Bearer {device_token}", "X-Forwarded-For": ip},
    )


def _invite_with_native_confirm(
    admin_client,
    admin_csrf: str,
    admin_device_token: str,
    *,
    admin_instance_id: str,
    admin_ip: str,
    target_device_id: str,
    requested_mode: str = "view_only",
    reason_category: str = "print_issue",
    reason_note: str | None = "排查打印边距",
):
    r_conf = admin_client.post(
        "/api/v1/assist/device/confirm",
        json={
            "instance_id": admin_instance_id,
            "target_device_session_id": target_device_id,
            "requested_mode": requested_mode,
            "reason_category": reason_category,
        },
        headers={"Authorization": f"Bearer {admin_device_token}", "X-Forwarded-For": admin_ip},
    )
    assert r_conf.status_code == 200, r_conf.text
    confirm_token = r_conf.json()["confirm_token"]

    return admin_client.post(
        "/api/v1/assist/sessions",
        json={
            "target_device_session_id": target_device_id,
            "requested_mode": requested_mode,
            "reason_category": reason_category,
            "reason_note": reason_note,
            "confirm_token": confirm_token,
        },
        headers={"X-CSRF-Token": admin_csrf, "X-Forwarded-For": admin_ip},
    )


def test_access_control_intersection_and_web_bypass_rejected(make_user, login, db_sessionmaker, clock):
    """普通用户、仅含 sys.accounts 的自定义角色、纯浏览器或缺失原生确认均不能发起协助。"""
    make_user("u_emp", role="user")
    make_user("u_biz", role="biz_admin")
    u_custom = make_user("u_custom_accounts", role="user")
    make_user("u_sys", role="sys_admin")

    # 自定义角色授予 sys.accounts，但不具备内置 sys_admin 角色：交集校验必须拒绝
    with db_sessionmaker() as db:
        role = Role(name="虚构账号专员", builtin=None, permissions=["sys.accounts"])
        db.add(role)
        db.flush()
        db.add(UserRole(user_id=u_custom.id, role_id=role.id))
        db.commit()

    emp_c, emp_csrf = login("u_emp")
    emp_tok, emp_dev = _bind_desktop(emp_c, emp_csrf, device_name="员工机-A", ip="10.20.0.11")
    assert _report_presence(emp_c, emp_tok, instance_id="emp-inst-1", ip="10.20.0.11").status_code == 200

    for uname in ("u_emp", "u_biz", "u_custom_accounts"):
        c, csrf = login(uname)
        assert c.get("/api/v1/assist/devices").status_code == 403
        r_post = c.post(
            "/api/v1/assist/sessions",
            json={
                "target_device_session_id": emp_dev,
                "requested_mode": "view_only",
                "reason_category": "print_issue",
                "confirm_token": "x" * 32,
            },
            headers={"X-CSRF-Token": csrf},
        )
        assert r_post.status_code == 403
        assert r_post.json()["code"] == "ASSIST_FORBIDDEN"

    # 1. 系统管理员仅通过网页登录（未绑定桌面设备）发起 -> 403 ASSIST_DESKTOP_REQUIRED
    web_admin_c, web_admin_csrf = login("u_sys")
    r_web = web_admin_c.post(
        "/api/v1/assist/sessions",
        json={
            "target_device_session_id": emp_dev,
            "requested_mode": "view_only",
            "reason_category": "print_issue",
            "confirm_token": "x" * 32,
        },
        headers={"X-CSRF-Token": web_admin_csrf},
    )
    assert r_web.status_code == 403
    assert r_web.json()["code"] == "ASSIST_DESKTOP_REQUIRED"

    # 2. 系统管理员绑定了桌面设备但伪造 confirm_token -> 403 ASSIST_NATIVE_CONFIRM_REQUIRED
    desk_admin_c, desk_admin_csrf = login("u_sys")
    admin_tok, _ = _bind_desktop(desk_admin_c, desk_admin_csrf, device_name="管理机-1", ip="10.20.0.10")
    assert _report_presence(desk_admin_c, admin_tok, instance_id="adm-inst-1", ip="10.20.0.10").status_code == 200

    r_fake = desk_admin_c.post(
        "/api/v1/assist/sessions",
        json={
            "target_device_session_id": emp_dev,
            "requested_mode": "view_only",
            "reason_category": "print_issue",
            "confirm_token": "fake-token-not-issued-by-native",
        },
        headers={"X-CSRF-Token": desk_admin_csrf, "X-Forwarded-For": "10.20.0.10"},
    )
    assert r_fake.status_code == 403
    assert r_fake.json()["code"] == "ASSIST_NATIVE_CONFIRM_REQUIRED"


def test_presence_does_not_extend_login_and_device_filtering(make_user, login, db_sessionmaker, clock):
    """后台报到不顺延登录有效期；管理端按用户名与完整 IP 筛选在线设备。"""
    make_user("u_admin", role="sys_admin")
    make_user("u_zhang", role="user")

    adm_c, adm_csrf = login("u_admin")
    adm_tok, adm_dev = _bind_desktop(adm_c, adm_csrf, device_name="管理机", ip="10.20.1.1")
    z_c, z_csrf = login("u_zhang")
    z_tok, z_dev = _bind_desktop(z_c, z_csrf, device_name="财务机-01", ip="10.20.1.22")

    with db_sessionmaker() as db:
        before = db.get(DeviceSession, z_dev)
        assert before is not None
        orig_expires = before.expires_at
        orig_seen = before.last_seen_at

    clock.advance(minutes=10)
    r_pres = _report_presence(z_c, z_tok, instance_id="z-inst-1", ip="10.20.1.22")
    assert r_pres.status_code == 200
    assert _report_presence(adm_c, adm_tok, instance_id="a-inst-1", ip="10.20.1.1").status_code == 200

    with db_sessionmaker() as db:
        after = db.get(DeviceSession, z_dev)
        assert after is not None
        assert after.expires_at == orig_expires
        assert after.last_seen_at == orig_seen

    # 按用户名筛选
    r_by_name = adm_c.get("/api/v1/assist/devices", params={"username": "zhang"})
    assert r_by_name.status_code == 200
    items = r_by_name.json()["items"]
    assert len(items) == 1
    assert items[0]["device_session_id"] == z_dev
    assert items[0]["assist_status"] == "available"
    assert items[0]["can_assist"] is True

    # 按完整 IP 筛选
    r_by_ip = adm_c.get("/api/v1/assist/devices", params={"ip": "10.20.1.22"})
    assert r_by_ip.status_code == 200
    assert [i["device_session_id"] for i in r_by_ip.json()["items"]] == [z_dev]
    assert adm_c.get("/api/v1/assist/devices", params={"ip": "10.20.1.99"}).json()["items"] == []

    # 自己不能协助自己
    r_self = _invite_with_native_confirm(
        adm_c, adm_csrf, adm_tok,
        admin_instance_id="a-inst-1", admin_ip="10.20.1.1",
        target_device_id=adm_dev,
    )
    assert r_self.status_code == 409
    assert r_self.json()["code"] == "ASSIST_SELF_TARGET"


def test_full_lifecycle_downgrade_idempotent_end_and_audit(make_user, login, db_sessionmaker, clock):
    """完整流转：邀请 -> 拒绝 -> 重发 -> 批准不越界 -> 接受 -> 建连 -> 员工降权 -> 幂等结束 -> 审计查询。"""
    make_user("u_admin", role="sys_admin")
    make_user("u_emp", role="user")
    make_user("u_other", role="user")

    adm_c, adm_csrf = login("u_admin")
    adm_tok, _ = _bind_desktop(adm_c, adm_csrf, device_name="管理机", ip="10.20.2.1")
    emp_c, emp_csrf = login("u_emp")
    emp_tok, emp_dev = _bind_desktop(emp_c, emp_csrf, device_name="员工机", ip="10.20.2.2")
    other_c, other_csrf = login("u_other")

    assert _report_presence(adm_c, adm_tok, instance_id="a-1", ip="10.20.2.1").status_code == 200
    assert _report_presence(emp_c, emp_tok, instance_id="e-1", ip="10.20.2.2").status_code == 200

    # 1. 仅查看邀请：员工不能批准超出范围的 control，随后拒绝
    r1 = _invite_with_native_confirm(
        adm_c, adm_csrf, adm_tok,
        admin_instance_id="a-1", admin_ip="10.20.2.1",
        target_device_id=emp_dev, requested_mode="view_only",
    )
    assert r1.status_code == 201, r1.text
    sid1 = r1.json()["id"]

    r_exceed = emp_c.post(
        f"/api/v1/assist/sessions/{sid1}/decision",
        json={"decision": "control", "instance_id": "e-1", "screen_id": "display-1"},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.2.2"},
    )
    assert r_exceed.status_code == 422
    assert r_exceed.json()["code"] == "ASSIST_MODE_EXCEEDS_REQUEST"

    r_rej = emp_c.post(
        f"/api/v1/assist/sessions/{sid1}/decision",
        json={"decision": "reject", "instance_id": "e-1"},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.2.2"},
    )
    assert r_rej.status_code == 200
    assert r_rej.json()["status"] == "ended"
    assert r_rej.json()["end_reason"] == "target_rejected"

    # 2. 重新发起控制申请 -> 员工收件并同意 -> 建连 -> 降权 -> 幂等结束
    r2 = _invite_with_native_confirm(
        adm_c, adm_csrf, adm_tok,
        admin_instance_id="a-1", admin_ip="10.20.2.1",
        target_device_id=emp_dev, requested_mode="control", reason_category="invoice_issue",
    )
    assert r2.status_code == 201, r2.text
    sid2 = r2.json()["id"]

    # 员工报到收到待办邀请
    p_emp = _report_presence(emp_c, emp_tok, instance_id="e-1", ip="10.20.2.2")
    assert p_emp.status_code == 200
    assert p_emp.json()["pending_invite"]["session_id"] == sid2

    # 非参与者查看或结束均返回 404
    assert other_c.get(f"/api/v1/assist/sessions/{sid2}").status_code == 404
    assert other_c.post(
        f"/api/v1/assist/sessions/{sid2}/end",
        json={},
        headers={"X-CSRF-Token": other_csrf},
    ).status_code == 404

    # 员工接受并选屏
    r_acc = emp_c.post(
        f"/api/v1/assist/sessions/{sid2}/decision",
        json={"decision": "control", "instance_id": "e-1", "screen_id": "display-2", "screen_label": "显示器 2 (1920x1080)"},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.2.2"},
    )
    assert r_acc.status_code == 200, r_acc.text
    assert r_acc.json()["status"] == "accepted"
    assert r_acc.json()["granted_mode"] == "control"
    assert r_acc.json()["screen_id"] == "display-2"

    # 5 秒后双端上报建连成功
    clock.advance(seconds=5)
    hb_a = adm_c.post(
        f"/api/v1/assist/sessions/{sid2}/heartbeat",
        json={"instance_id": "a-1", "state": "connected"},
        headers={"Authorization": f"Bearer {adm_tok}", "X-Forwarded-For": "10.20.2.1"},
    )
    assert hb_a.status_code == 200
    assert hb_a.json()["status"] == "active"
    assert hb_a.json()["granted_mode"] == "control"
    assert hb_a.json()["should_stop"] is False

    # 员工主动收回控制权（降为仅查看）
    clock.advance(seconds=5)
    hb_e = emp_c.post(
        f"/api/v1/assist/sessions/{sid2}/heartbeat",
        json={"instance_id": "e-1", "state": "connected", "downgrade_to_view_only": True},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.2.2"},
    )
    assert hb_e.status_code == 200
    assert hb_e.json()["granted_mode"] == "view_only"

    # 管理员续期看到已降权为 view_only
    hb_a2 = adm_c.post(
        f"/api/v1/assist/sessions/{sid2}/heartbeat",
        json={"instance_id": "a-1", "state": "connected"},
        headers={"Authorization": f"Bearer {adm_tok}", "X-Forwarded-For": "10.20.2.1"},
    )
    assert hb_a2.status_code == 200
    assert hb_a2.json()["granted_mode"] == "view_only"

    # 员工结束并重复调用一次：第二次幂等，不重复写审计
    end1 = emp_c.post(
        f"/api/v1/assist/sessions/{sid2}/end",
        json={},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.2.2"},
    )
    assert end1.status_code == 200
    assert end1.json()["status"] == "ended"
    assert end1.json()["end_reason"] == "target_ended"
    assert end1.json()["already_ended"] is False

    end2 = adm_c.post(
        f"/api/v1/assist/sessions/{sid2}/end",
        json={},
        headers={"X-CSRF-Token": adm_csrf, "X-Forwarded-For": "10.20.2.1"},
    )
    assert end2.status_code == 200
    assert end2.json()["already_ended"] is True

    # 校验审计记录：只写入一条 assist_end，且可在 /admin/audit-logs 和 /assist/audit 查询
    with db_sessionmaker() as db:
        logs = list(
            db.scalars(
                select(AuditLog)
                .where(AuditLog.target_type == "assist_session", AuditLog.target_id == sid2)
                .order_by(AuditLog.id)
            ).all()
        )
        actions = [x.action for x in logs]
        assert actions == ["assist_invite", "assist_accept", "assist_connect", "assist_downgrade", "assist_end"]
        for x in logs:
            assert "token" not in str(x.detail).lower()

    r_audit = adm_c.get("/api/v1/assist/audit")
    assert r_audit.status_code == 200
    assert r_audit.json()["total"] == 2
    r_sys_audit = adm_c.get("/api/v1/admin/audit-logs", params={"action": "assist_downgrade"})
    assert r_sys_audit.status_code == 200
    assert r_sys_audit.json()["total"] == 1


def test_controlled_clock_timeouts_and_invalidation(make_user, login, db_sessionmaker, clock):
    """可控时钟覆盖：邀请 60s 过期、建连 20s 超时、续期失联 15s、总时长 30m、IP 变更与权限撤销。"""
    u_adm = make_user("u_admin", role="sys_admin")
    make_user("u_emp", role="user")

    adm_c, adm_csrf = login("u_admin")
    adm_tok, _ = _bind_desktop(adm_c, adm_csrf, device_name="管理机", ip="10.20.3.1")
    emp_c, emp_csrf = login("u_emp")
    emp_tok, emp_dev = _bind_desktop(emp_c, emp_csrf, device_name="员工机", ip="10.20.3.2")

    assert _report_presence(adm_c, adm_tok, instance_id="a-1", ip="10.20.3.1").status_code == 200
    assert _report_presence(emp_c, emp_tok, instance_id="e-1", ip="10.20.3.2").status_code == 200

    # 1. 邀请 60 秒过期，迟到同意不可复活
    r_inv = _invite_with_native_confirm(
        adm_c, adm_csrf, adm_tok,
        admin_instance_id="a-1", admin_ip="10.20.3.1",
        target_device_id=emp_dev,
    )
    assert r_inv.status_code == 201
    sid_exp = r_inv.json()["id"]

    clock.advance(seconds=61)
    r_late = emp_c.post(
        f"/api/v1/assist/sessions/{sid_exp}/decision",
        json={"decision": "view_only", "instance_id": "e-1", "screen_id": "display-1"},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.3.2"},
    )
    assert r_late.status_code == 409
    assert r_late.json()["code"] == "ASSIST_INVITE_CLOSED"
    assert adm_c.get(f"/api/v1/assist/sessions/{sid_exp}").json()["end_reason"] == "invite_expired"

    # 重新报到刷新在线窗口
    assert _report_presence(adm_c, adm_tok, instance_id="a-1", ip="10.20.3.1").status_code == 200
    assert _report_presence(emp_c, emp_tok, instance_id="e-1", ip="10.20.3.2").status_code == 200

    # 2. 同意后 20 秒未建连 -> connect_timeout
    r_inv2 = _invite_with_native_confirm(
        adm_c, adm_csrf, adm_tok,
        admin_instance_id="a-1", admin_ip="10.20.3.1",
        target_device_id=emp_dev,
    )
    sid_conn = r_inv2.json()["id"]
    assert emp_c.post(
        f"/api/v1/assist/sessions/{sid_conn}/decision",
        json={"decision": "view_only", "instance_id": "e-1", "screen_id": "display-1"},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.3.2"},
    ).status_code == 200

    clock.advance(seconds=21)
    hb_timeout = emp_c.post(
        f"/api/v1/assist/sessions/{sid_conn}/heartbeat",
        json={"instance_id": "e-1", "state": "connecting"},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.3.2"},
    )
    assert hb_timeout.status_code == 200
    assert hb_timeout.json()["should_stop"] is True
    assert hb_timeout.json()["end_reason"] == "connect_timeout"

    # 3. 活跃期满 30 分钟 -> max_duration_reached
    assert _report_presence(adm_c, adm_tok, instance_id="a-1", ip="10.20.3.1").status_code == 200
    assert _report_presence(emp_c, emp_tok, instance_id="e-1", ip="10.20.3.2").status_code == 200
    r_inv3 = _invite_with_native_confirm(
        adm_c, adm_csrf, adm_tok,
        admin_instance_id="a-1", admin_ip="10.20.3.1",
        target_device_id=emp_dev,
    )
    sid_max = r_inv3.json()["id"]
    assert emp_c.post(
        f"/api/v1/assist/sessions/{sid_max}/decision",
        json={"decision": "view_only", "instance_id": "e-1", "screen_id": "display-1"},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.3.2"},
    ).status_code == 200
    assert adm_c.post(
        f"/api/v1/assist/sessions/{sid_max}/heartbeat",
        json={"instance_id": "a-1", "state": "connected"},
        headers={"Authorization": f"Bearer {adm_tok}", "X-Forwarded-For": "10.20.3.1"},
    ).status_code == 200

    clock.advance(minutes=30, seconds=1)
    hb_max = emp_c.post(
        f"/api/v1/assist/sessions/{sid_max}/heartbeat",
        json={"instance_id": "e-1", "state": "connected"},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.3.2"},
    )
    assert hb_max.status_code == 200
    assert hb_max.json()["should_stop"] is True
    assert hb_max.json()["end_reason"] == "max_duration_reached"

    # 4. 活跃期 15 秒失联 -> heartbeat_timeout
    assert _report_presence(adm_c, adm_tok, instance_id="a-1", ip="10.20.3.1").status_code == 200
    assert _report_presence(emp_c, emp_tok, instance_id="e-1", ip="10.20.3.2").status_code == 200
    r_inv4 = _invite_with_native_confirm(
        adm_c, adm_csrf, adm_tok,
        admin_instance_id="a-1", admin_ip="10.20.3.1",
        target_device_id=emp_dev,
    )
    sid_hb = r_inv4.json()["id"]
    assert emp_c.post(
        f"/api/v1/assist/sessions/{sid_hb}/decision",
        json={"decision": "view_only", "instance_id": "e-1", "screen_id": "display-1"},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.3.2"},
    ).status_code == 200
    assert adm_c.post(
        f"/api/v1/assist/sessions/{sid_hb}/heartbeat",
        json={"instance_id": "a-1", "state": "connected"},
        headers={"Authorization": f"Bearer {adm_tok}", "X-Forwarded-For": "10.20.3.1"},
    ).status_code == 200

    clock.advance(seconds=16)
    hb_lost = adm_c.post(
        f"/api/v1/assist/sessions/{sid_hb}/heartbeat",
        json={"instance_id": "a-1", "state": "connected"},
        headers={"Authorization": f"Bearer {adm_tok}", "X-Forwarded-For": "10.20.3.1"},
    )
    assert hb_lost.status_code == 200
    assert hb_lost.json()["should_stop"] is True
    assert hb_lost.json()["end_reason"] == "heartbeat_timeout"

    # 5. 换 IP 或管理员角色被收回 -> 旧邀请/会话立即失效
    assert _report_presence(adm_c, adm_tok, instance_id="a-1", ip="10.20.3.1").status_code == 200
    assert _report_presence(emp_c, emp_tok, instance_id="e-1", ip="10.20.3.2").status_code == 200
    r_inv5 = _invite_with_native_confirm(
        adm_c, adm_csrf, adm_tok,
        admin_instance_id="a-1", admin_ip="10.20.3.1",
        target_device_id=emp_dev,
    )
    sid_ip = r_inv5.json()["id"]
    # 员工端切换 IP 报到 -> 旧邀请立即作废
    assert _report_presence(emp_c, emp_tok, instance_id="e-1", ip="10.20.3.99").status_code == 200
    assert adm_c.get(f"/api/v1/assist/sessions/{sid_ip}").json()["end_reason"] == "ip_changed"

    # 管理员发起后被撤销 sys_admin 角色 -> 续期/查询立即触发 permission_revoked
    r_inv6 = _invite_with_native_confirm(
        adm_c, adm_csrf, adm_tok,
        admin_instance_id="a-1", admin_ip="10.20.3.1",
        target_device_id=emp_dev,
    )
    sid_perm = r_inv6.json()["id"]
    with db_sessionmaker() as db:
        sys_role = db.scalar(select(Role).where(Role.builtin == "sys_admin"))
        assert sys_role is not None
        link = db.get(UserRole, (u_adm.id, sys_role.id))
        assert link is not None
        db.delete(link)
        db.commit()
    assert emp_c.get(f"/api/v1/assist/sessions/{sid_perm}").json()["end_reason"] == "permission_revoked"
