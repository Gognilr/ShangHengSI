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


CAPS = {
    "protocol": 2, "modes": ["view_only", "control"], "extras": ["files"],
    "topology_version": "topology-1",
    "displays": [{"screen_id": "Display0", "width": 1920, "height": 1080,
                  "scale_percent": 100, "is_primary": True}],
}
SCOPE = {"screen_ids": ["Display0"], "topology_version": "topology-1", "extras": []}
OFFER = {"viewer_id": "C-123456789", "host_id": "234567891",
         "invite_id": "a" * 32, "code": "ABCDEFGH"}


def _report_presence(
    client,
    device_token: str,
    *,
    instance_id: str,
    ip: str,
    screen_locked: bool = False,
    busy: bool = False,
    component_ready: bool = True,
    capabilities=CAPS,
):
    return client.post(
        "/api/v1/assist/presence",
        json={
            "instance_id": instance_id,
            "client_version": "3.2612.14",
            "component_version": "0.2.1-ra2",
            "capabilities": capabilities,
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
    # 发起与创建必须严格同一份快照
    r_conf = admin_client.post(
        "/api/v1/assist/device/confirm",
        json={
            "instance_id": admin_instance_id,
            **SCOPE, "reason_note": reason_note,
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
            **SCOPE, "confirm_token": confirm_token,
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


def _pair(adm, adm_tok, emp, emp_tok, sid, subnet, *, suffix_target=".2", offer=OFFER):
    def beat(admin, **kwargs):
        client, token, inst, suffix = (adm, adm_tok, "a-1", ".1") if admin else (emp, emp_tok, "e-1", suffix_target)
        r = client.post(
            f"/api/v1/assist/sessions/{sid}/heartbeat",
            json={"instance_id": inst, "status_bar_visible": not admin, **kwargs},
            headers={"Authorization": f"Bearer {token}", "X-Forwarded-For": subnet + suffix},
        )
        assert r.status_code == 200
        return r.json()

    assert beat(True, viewer_id=offer["viewer_id"])["status"] == "accepted"
    assert beat(False)["viewer_id"] == offer["viewer_id"]
    assert beat(False, handoff=offer)["handoff"] is None
    assert offer["code"] not in adm.get(f"/api/v1/assist/sessions/{sid}").text
    assert beat(True)["handoff"] == offer
    assert beat(True)["handoff"] is None
    assert beat(False, consumed_id=offer["invite_id"], state="connected")["status"] == "accepted"
    assert beat(True, state="connected")["status"] == "active"
    return beat


def test_multiple_targets_independent_leases(make_user, login, clock):
    """同一管理端两台目标，第一台有双屏，实际入口只授权其主屏。"""
    subnet = "10.20.3"
    make_user("helper", role="sys_admin")
    admin, csrf = login("helper")
    token, _ = _bind_desktop(admin, csrf, device_name="管理机", ip=subnet + ".1")

    def presence():
        return _report_presence(admin, token, instance_id="a-1", ip=subnet + ".1").json()

    presence()
    dual = {**CAPS, "displays": [*CAPS["displays"], {
        "screen_id": "Display1", "width": 2560, "height": 1440,
        "scale_percent": 150, "is_primary": False,
    }]}

    def invite(device):
        return _invite_with_native_confirm(admin, csrf, token, admin_instance_id="a-1",
                                           admin_ip=subnet + ".1", target_device_id=device)

    sessions = []
    for name, suffix, caps in [("alpha", ".2", dual), ("beta", ".3", CAPS)]:
        make_user(name, role="user")
        employee, xsrf = login(name)
        ip = subnet + suffix
        auth, device = _bind_desktop(employee, xsrf, device_name=name, ip=ip)
        assert _report_presence(employee, auth, instance_id="e-1", ip=ip, capabilities=caps).status_code == 200
        created = invite(device)
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        decision = employee.post(
            f"/api/v1/assist/sessions/{sid}/decision",
            json={"decision": "accept", "instance_id": "e-1"},
            headers={"Authorization": f"Bearer {auth}", "X-Forwarded-For": ip},
        )
        assert decision.json()["granted_scope"]["displays"] == CAPS["displays"]
        offer = OFFER if not sessions else dict(OFFER, viewer_id="C-345678912", host_id="456789123", invite_id="b" * 32)
        beat = _pair(admin, token, employee, auth, sid, subnet, suffix_target=suffix, offer=offer)
        sessions.append((sid, device, beat))
    (first, device, _), (second, _, renew) = sessions
    assert invite(device).json()["code"] == "ASSIST_TARGET_BUSY"
    assert {s["session_id"] for s in presence()["active_sessions"]} == {first, second}
    for _ in range(3):
        clock.advance(seconds=5)
        for side in (True, False):
            assert renew(side, state="connected")["status"] == "active"
    state = presence()
    assert [s["session_id"] for s in state["active_sessions"]] == [second]
    assert [(s["session_id"], s["end_reason"]) for s in state["recent_ended"]] == [(first, "heartbeat_timeout")]
    assert renew(True, state="connected")["granted_mode"] == "view_only"


def test_snapshot_cancel_and_topology(make_user, login, clock):
    make_user("a", role="sys_admin")
    make_user("e", role="user")
    a, csrf = login("a")
    e, e_csrf = login("e")
    at, _ = _bind_desktop(a, csrf, device_name="管理机", ip="10.0.0.1")
    et, eid = _bind_desktop(e, e_csrf, device_name="目标", ip="10.0.0.2")
    assert _report_presence(a, at, instance_id="a", ip="10.0.0.1").status_code == 200

    def report(caps):
        return _report_presence(e, et, instance_id="e", ip="10.0.0.2", capabilities=caps)

    assert report(None).status_code == 200
    device = next(x for x in a.get("/api/v1/assist/devices").json()["items"] if x["device_session_id"] == eid)
    assert not device["can_assist"] and "更新" in device["unavailable_reason"]
    assert report(CAPS).status_code == 200
    snapshot = {**SCOPE, "target_device_session_id": eid, "requested_mode": "view_only",
                "reason_category": "other", "reason_note": "虚构说明"}
    def confirm(**changes):
        return a.post("/api/v1/assist/device/confirm", json={"instance_id": "a", **snapshot, **changes},
                      headers={"Authorization": f"Bearer {at}", "X-Forwarded-For": "10.0.0.1"})

    def create(token, **changes):
        return a.post("/api/v1/assist/sessions", json={**snapshot, "confirm_token": token, **changes},
                      headers={"X-CSRF-Token": csrf, "X-Forwarded-For": "10.0.0.1"})

    assert report({**CAPS, "modes": ["view_only"]}).status_code == 200
    assert confirm(requested_mode="control").status_code == 409
    extra_screen = {**CAPS["displays"][0], "screen_id": "Display1", "is_primary": False}
    assert report({**CAPS, "displays": [*CAPS["displays"], extra_screen]}).status_code == 200
    both = dict(requested_mode="control", extras=["files"], screen_ids=["Display0", "Display1"])
    granted = confirm(**both)
    assert granted.status_code == 200
    assert create(granted.json()["confirm_token"], **{**both, "screen_ids": ["Display1"]}).status_code == 403
    assert confirm(**{**both, "screen_ids": ["Display1", "Display1"]}).status_code == 409
    assert confirm(**{**both, "extras": ["microphone"]}).status_code == 409
    assert report(CAPS).status_code == 200
    assert confirm(extras=["files"]).status_code == 409  # 两端自报不能替代服务端准入
    token = confirm().json()["confirm_token"]
    assert create(token, reason_note="更改").status_code == 403
    assert create(token).status_code == 403
    token = confirm().json()["confirm_token"]
    sid = create(token).json()["id"]
    assert create(token).status_code == 403
    assert a.post(f"/api/v1/assist/sessions/{sid}/end", json={}, headers={"X-CSRF-Token": csrf}).status_code == 200
    def accept():
        return e.post(f"/api/v1/assist/sessions/{sid}/decision", json={"instance_id": "e", "decision": "accept"},
                      headers={"Authorization": f"Bearer {et}", "X-Forwarded-For": "10.0.0.2"})
    assert accept().status_code == 409
    sid = create(confirm().json()["confirm_token"]).json()["id"]
    clock.advance(seconds=17)
    p = report(CAPS).json()
    assert (datetime.fromisoformat(p["pending_invite"]["invite_expires_at"]) -
            datetime.fromisoformat(p["server_time"])).total_seconds() == 43
    assert report({**CAPS, "topology_version": "changed"}).status_code == 200
    assert accept().status_code == 409
    assert a.get(f"/api/v1/assist/sessions/{sid}").json()["end_reason"] == "device_changed"


    assert report(CAPS).status_code == 200
    for body, reason in [
        ({"status_bar_visible": False}, "client_exit"),
        ({"status_bar_visible": True, "consumed_id": "wrong-generation"}, "connect_failed"),
    ]:
        sid = create(confirm().json()["confirm_token"]).json()["id"]
        assert accept().status_code == 200
        assert e.post(f"/api/v1/assist/sessions/{sid}/end", json={},
                      headers={"X-CSRF-Token": e_csrf}).status_code == 403
        beat = e.post(f"/api/v1/assist/sessions/{sid}/heartbeat", json={"instance_id": "e", **body},
                      headers={"Authorization": f"Bearer {et}", "X-Forwarded-For": "10.0.0.2"})
        assert beat.json()["end_reason"] == reason
        assert beat.json()["should_stop"] and beat.json()["handoff"] is None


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
    assert emp_c.post(
        f"/api/v1/assist/sessions/{sid1}/decision",
        json={"decision": "accept", "instance_id": "e-1", "screen_id": "Display1"},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.2.2"},
    ).status_code == 422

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

    # 员工仅接受原申请
    r_acc = emp_c.post(
        f"/api/v1/assist/sessions/{sid2}/decision",
        json={"decision": "accept", "instance_id": "e-1"},
        headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.2.2"},
    )
    assert r_acc.status_code == 200, r_acc.text
    assert r_acc.json()["status"] == "accepted"
    assert r_acc.json()["granted_mode"] == "control"
    assert r_acc.json()["screen_id"] == "Display0"
    assert r_acc.json()["granted_scope"] == r2.json()["requested_scope"]
    _pair(adm_c, adm_tok, emp_c, emp_tok, sid2, "10.20.2")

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
        json={"instance_id": "e-1", "state": "connected", "status_bar_visible": True, "downgrade_to_view_only": True},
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
        json={"instance_id": "e-1"},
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
    assert "排查打印边距" not in r_audit.text and OFFER["code"] not in r_audit.text
    r_sys_audit = adm_c.get("/api/v1/admin/audit-logs", params={"action": "assist_downgrade"})
    assert r_sys_audit.status_code == 200
    assert r_sys_audit.json()["total"] == 1


@pytest.mark.parametrize("first,seconds", [("end", 15), ("heartbeat", 15), ("end", 14)])
def test_active_lease_end_order(make_user, login, db_sessionmaker, clock, first, seconds):
    """员工最后一次续期后，结束请求和管理员心跳先后到达。未到期的真实连接失败保持原义。"""
    make_user("a", role="sys_admin")
    make_user("e", role="user")
    adm, csrf = login("a")
    emp, emp_csrf = login("e")
    at, _ = _bind_desktop(adm, csrf, device_name="管理机", ip="10.20.3.1")
    et, eid = _bind_desktop(emp, emp_csrf, device_name="员工机", ip="10.20.3.2")
    assert _report_presence(adm, at, instance_id="a-1", ip="10.20.3.1").status_code == 200
    assert _report_presence(emp, et, instance_id="e-1", ip="10.20.3.2").status_code == 200
    sid = _invite_with_native_confirm(
        adm, csrf, at, admin_instance_id="a-1", admin_ip="10.20.3.1", target_device_id=eid,
    ).json()["id"]
    path = f"/api/v1/assist/sessions/{sid}"
    headers = {"Authorization": f"Bearer {et}", "X-Forwarded-For": "10.20.3.2"}
    assert emp.post(f"{path}/decision", headers=headers,
                    json={"instance_id": "e-1", "decision": "accept"}).status_code == 200
    beat = _pair(adm, at, emp, et, sid, "10.20.3")
    clock.advance(seconds=10)
    assert beat(True, state="connected")["status"] == "active"

    def end(reason):
        return emp.post(f"{path}/end", headers=headers, json={"instance_id": "e-1", "reason": reason})

    # 仍不允许客户端指定超时。原版宿主将本机租约失效上报为 connect_failed。
    assert end("heartbeat_timeout").status_code == 422
    clock.advance(seconds=seconds - 10)
    if first == "end":
        ended = end("connect_failed").json()
    hb = beat(True, state="connected")
    if first == "heartbeat":
        ended = end("connect_failed").json()

    expected = "heartbeat_timeout" if seconds == 15 else "connect_failed"
    assert ended["end_reason"] == expected
    assert ended["already_ended"] is (first == "heartbeat")
    assert (ended["ended_by"] is None) is (seconds == 15)
    assert hb["should_stop"] and hb["end_reason"] == expected
    assert adm.get(path).json()["end_reason"] == expected
    assert beat(False, state="connected")["end_reason"] == expected
    with db_sessionmaker() as db:
        details = db.scalars(select(AuditLog.detail).where(
            AuditLog.target_type == "assist_session", AuditLog.target_id == sid,
            AuditLog.action == "assist_end",
        ))
        assert [d["end_reason"] for d in details] == [expected]


def test_controlled_clock_timeouts_and_invalidation(make_user, login, db_sessionmaker, clock):
    """可控时钟覆盖：邀请 60s 过期、建连 20s 超时、续期失联 15s、持续活动超过 30 分钟及空闲、IP 变更与权限撤销。"""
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
        json={"decision": "accept", "instance_id": "e-1"},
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
        json={"decision": "accept", "instance_id": "e-1"},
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

    # 3. 只推进活动起点，不省略真实的双端续期、活动及失联检查
    def new_pair():
        for c, token, inst, ip in ((adm_c, adm_tok, "a-1", "10.20.3.1"), (emp_c, emp_tok, "e-1", "10.20.3.2")):
            assert _report_presence(c, token, instance_id=inst, ip=ip).status_code == 200
        sid = _invite_with_native_confirm(
            adm_c, adm_csrf, adm_tok, admin_instance_id="a-1", admin_ip="10.20.3.1",
            target_device_id=emp_dev,
        ).json()["id"]
        assert emp_c.post(
            f"/api/v1/assist/sessions/{sid}/decision",
            json={"decision": "accept", "instance_id": "e-1"},
            headers={"Authorization": f"Bearer {emp_tok}", "X-Forwarded-For": "10.20.3.2"},
        ).status_code == 200
        return sid, _pair(adm_c, adm_tok, emp_c, emp_tok, sid, "10.20.3")

    sid, beat = new_pair()
    for seconds in range(5, 1811, 5):
        clock.advance(seconds=5)
        assert beat(True, state="connected", activity_age_seconds=1)["status"] == "active"
        assert not beat(False, state="connected")["should_stop"]
    assert "max_expires_at" not in adm_c.get(f"/api/v1/assist/sessions/{sid}").json()
    for reminder in range(2):
        for _ in range(30):
            clock.advance(seconds=10)
            beat(True, state="connected")
            hb = beat(False, state="connected")
        assert hb["idle_remaining_seconds"] in (29, 30)
        if reminder == 0:
            assert beat(False, state="connected", activity_age_seconds=0)["idle_remaining_seconds"] is None
    for _ in range(2):
        clock.advance(seconds=10)
        beat(True, state="connected")
        beat(False, state="connected")
    clock.advance(seconds=10)
    assert beat(False, state="connected")["end_reason"] == "idle_timeout"

    # 4. 活跃期任何一端失联恰好 15 秒即停止
    sid_hb, beat = new_pair()
    clock.advance(seconds=10)
    assert beat(True, state="connected")["status"] == "active"
    clock.advance(seconds=5)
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
