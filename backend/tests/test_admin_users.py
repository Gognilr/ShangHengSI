"""账号管理接口（SPEC 15.1、19.7，设计 M7 第四节）。全部内容虚构。"""
import threading

import pytest
from sqlalchemy import select

from app.db.models import AuditLog, Role, User, UserRole
from app.db.models import Session as UserSession
from app.main import API_PREFIX
from tests.conftest import DEFAULT_PASSWORD

USERS = f"{API_PREFIX}/admin/users"
ME = f"{API_PREFIX}/auth/me"
NEW_PASSWORD = "Fresh5678word"


def _hdr(csrf):
    return {"X-CSRF-Token": csrf}


# 内置角色在每个测试的空库里按 user、biz_admin、sys_admin 顺序建成 1、2、3（RESTART IDENTITY）
U, ADMIN = [1], [1, 2, 3]


@pytest.fixture
def admin(make_user, login):
    make_user("boss", role="admin")
    return login("boss")


def _create(c, csrf, **over):
    body = {"username": "carol", "display_name": "卡罗尔", "password": NEW_PASSWORD, "role_ids": U}
    body.update(over)
    return c.post(USERS, json=body, headers=_hdr(csrf))


def _row(sm, username):
    with sm() as s:
        return s.scalar(select(User).where(User.username == username))


def _audits(sm, action="user_update"):
    with sm() as s:
        return [r.detail for r in s.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))]


# ---------------------------------------------------------------- 权限


def test_non_admin_forbidden_and_anonymous_unauthorized(make_user, login, api):
    make_user("alice")
    c, csrf = login("alice")
    assert c.get(USERS).status_code == 403
    assert _create(c, csrf).status_code == 403
    assert c.patch(f"{USERS}/{'0' * 8}-0000-0000-0000-{'0' * 12}", json={}, headers=_hdr(csrf)).status_code == 403
    assert api.get(USERS).status_code == 401


# ---------------------------------------------------------------- 列表与新增


def test_list_sorted_by_created_and_has_fields(admin, make_user):
    c, _ = admin
    make_user("zed")
    items = c.get(USERS).json()["items"]
    assert [i["username"] for i in items] == ["boss", "zed"]
    assert set(items[0]) == {
        "id", "username", "display_name", "role_ids", "status", "must_change_password", "last_login_at",
        "last_login_ip", "online", "is_online", "last_active_at", "active_clients", "created_at", "organization",
        "has_recovery_codes", "active_recovery",
    }
    assert "password_hash" not in items[0]
    assert items[0]["organization"] is None


def test_create_user_must_change_password_and_audit(admin, account_organization, db_sessionmaker, login):
    c, csrf = admin
    r = _create(c, csrf, organization=account_organization)
    assert r.status_code == 201
    body = r.json()
    assert body["must_change_password"] is True
    assert body["role_ids"] == U and body["status"] == "active"
    # 新账号可以登录，但须先改密
    c2, csrf2 = login("carol", NEW_PASSWORD)
    assert c2.get(f"{API_PREFIX}/tasks").json()["code"] == "PASSWORD_CHANGE_REQUIRED"
    details = _audits(db_sessionmaker, "user_create")
    assert details == [{"role_ids": U, "organization": account_organization}]
    assert NEW_PASSWORD not in str(_audits(db_sessionmaker, "user_create"))


@pytest.mark.parametrize(
    "over",
    [
        {"username": ""},
        {"username": "a" * 51},
        {"username": "has space"},
        {"username": "中文名"},
        {"username": "a/b"},
        {"display_name": ""},
        {"display_name": "   "},
        {"display_name": "x" * 51},
        {"role_ids": []},
        {"role_ids": [999]},
        {"extra": 1},
    ],
)
def test_create_validation(admin, account_organization, over):
    c, csrf = admin
    r = _create(c, csrf, organization=account_organization, **over)
    assert r.status_code == 422
    assert r.json()["code"] in ("VALIDATION_ERROR", "ROLE_NOT_FOUND")


@pytest.mark.parametrize("username", ["a", "a" * 50, "Bob_1.x@corp-2"])
def test_create_username_boundaries_ok(admin, account_organization, username):
    c, csrf = admin
    assert _create(c, csrf, organization=account_organization, username=username).status_code == 201


def test_create_strips_whitespace(admin, account_organization):
    c, csrf = admin
    r = _create(c, csrf, organization=account_organization, username="  dave  ", display_name="  戴夫 ")
    assert r.status_code == 201
    assert r.json()["username"] == "dave" and r.json()["display_name"] == "戴夫"


@pytest.mark.parametrize("pw", ["short1", "onlyletters", "12345678", "a" * 300])
def test_create_weak_password(admin, account_organization, pw):
    c, csrf = admin
    r = _create(c, csrf, organization=account_organization, password=pw)
    assert r.status_code == 422
    assert r.json()["code"] in {"PASSWORD_TOO_WEAK", "VALIDATION_ERROR"}
    if len(pw) < 200:
        assert r.json()["code"] == "PASSWORD_TOO_WEAK"


def test_create_duplicate_username(admin, account_organization):
    c, csrf = admin
    assert _create(c, csrf, organization=account_organization).status_code == 201
    r = _create(c, csrf, organization=account_organization)
    assert r.status_code == 409
    assert r.json()["code"] == "USERNAME_EXISTS"
    assert _create(c, csrf, organization=account_organization, username="boss").json()["code"] == "USERNAME_EXISTS"


def test_create_requires_csrf(admin, account_organization):
    c, _ = admin
    r = c.post(USERS, json={"username": "x", "display_name": "x", "password": NEW_PASSWORD,
                             "role_ids": U, "organization": account_organization})
    assert r.status_code == 403


# ---------------------------------------------------------------- 修改


def test_patch_display_name_role_status_and_audit(admin, make_user, db_sessionmaker):
    c, csrf = admin
    u = make_user("alice")
    r = c.patch(f"{USERS}/{u.id}", json={"display_name": "艾丽丝", "role_ids": ADMIN}, headers=_hdr(csrf))
    assert r.status_code == 200
    assert r.json()["display_name"] == "艾丽丝" and r.json()["role_ids"] == ADMIN
    r = c.patch(f"{USERS}/{u.id}", json={"status": "disabled"}, headers=_hdr(csrf))
    assert r.json()["status"] == "disabled"
    details = _audits(db_sessionmaker)
    assert details == [
        {"fields": ["display_name", "roles"], "role_ids": ADMIN},
        {"fields": ["status"], "status": "disabled"},
    ]
    assert "艾丽丝" not in str(details)


def test_patch_without_change_writes_no_audit(admin, make_user, db_sessionmaker):
    c, csrf = admin
    u = make_user("alice")
    r = c.patch(f"{USERS}/{u.id}", json={"role_ids": U, "status": "active", "display_name": "alice"}, headers=_hdr(csrf))
    assert r.status_code == 200
    assert _audits(db_sessionmaker) == []


@pytest.mark.parametrize("body", [{"role_ids": "root"}, {"status": "gone"}, {"display_name": ""}, {"username": "x"}])
def test_patch_validation(admin, make_user, body):
    c, csrf = admin
    u = make_user("alice")
    r = c.patch(f"{USERS}/{u.id}", json=body, headers=_hdr(csrf))
    assert r.status_code == 422


@pytest.mark.parametrize("uid", ["not-a-uuid", "00000000-0000-0000-0000-000000000000"])
def test_user_not_found(admin, uid):
    c, csrf = admin
    assert c.patch(f"{USERS}/{uid}", json={"role_ids": U}, headers=_hdr(csrf)).json()["code"] == "USER_NOT_FOUND"
    r = c.post(f"{USERS}/{uid}/reset-password", json={"new_password": NEW_PASSWORD}, headers=_hdr(csrf))
    assert r.status_code == 404 and r.json()["code"] == "USER_NOT_FOUND"


def test_disable_deletes_sessions_and_blocks_access(admin, make_user, login, db_sessionmaker):
    c, csrf = admin
    u = make_user("alice")
    c2, _ = login("alice")
    assert c2.get(ME).status_code == 200
    c.patch(f"{USERS}/{u.id}", json={"status": "disabled"}, headers=_hdr(csrf))
    with db_sessionmaker() as s:
        assert s.scalars(select(UserSession).where(UserSession.user_id == u.id)).all() == []
    assert c2.get(ME).status_code == 401


def test_enable_clears_lock(admin, make_user, db_sessionmaker):
    c, csrf = admin
    u = make_user("alice", status="disabled")
    with db_sessionmaker() as s:
        row = s.get(User, u.id)
        row.failed_login_count = 4
        from app.db.base import utcnow
        from datetime import timedelta
        row.locked_until = utcnow() + timedelta(minutes=10)
        s.commit()
    r = c.patch(f"{USERS}/{u.id}", json={"status": "active"}, headers=_hdr(csrf))
    assert r.status_code == 200
    row = _row(db_sessionmaker, "alice")
    assert row.failed_login_count == 0 and row.locked_until is None


def test_self_change_rejected_but_display_name_allowed(admin, db_sessionmaker):
    c, csrf = admin
    me = _row(db_sessionmaker, "boss")
    for body in ({"role_ids": U}, {"status": "disabled"}):
        r = c.patch(f"{USERS}/{me.id}", json=body, headers=_hdr(csrf))
        assert r.status_code == 409 and r.json()["code"] == "SELF_CHANGE"
    r = c.patch(f"{USERS}/{me.id}", json={"display_name": "老板", "role_ids": ADMIN}, headers=_hdr(csrf))
    assert r.status_code == 200 and r.json()["display_name"] == "老板"


def test_admin_can_demote_another_admin_when_still_one_left(make_user, login):
    make_user("boss", role="admin")
    other = make_user("admin2", role="admin")
    c, csrf = login("boss")
    assert c.patch(f"{USERS}/{other.id}", json={"role_ids": U}, headers=_hdr(csrf)).status_code == 200


def _direct_patch(sm, target_id, body, operator):
    """绕过路由依赖直接调用处理函数：操作者是一个与库中状态不一致的管理员（模拟并发下的过期会话）。"""
    from starlette.requests import Request

    from app.admin.users import UserPatchIn, update_user

    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1)})
    with sm() as s:
        return update_user(str(target_id), UserPatchIn(**body), request, operator, s)


@pytest.mark.parametrize("body", [{"status": "disabled"}, {"role_ids": U}])
def test_last_admin_error_when_no_other_active_admin(make_user, db_sessionmaker, body):
    solo = make_user("solo", role="admin")
    make_user("off", role="admin", status="disabled")  # 停用的管理员不算
    stale_operator = User(id=__import__("uuid").uuid4(), username="x", display_name="x")
    with pytest.raises(Exception) as ei:
        _direct_patch(db_sessionmaker, solo.id, body, stale_operator)
    assert ei.value.code == "LAST_ADMIN" and ei.value.status == 409
    row = _row(db_sessionmaker, "solo")
    assert row.status == "active"
    with db_sessionmaker() as s:
        assert sorted(s.scalars(select(UserRole.role_id).where(UserRole.user_id == row.id))) == ADMIN


def test_concurrent_demotion_only_one_succeeds(make_user, login):
    """两位启用的管理员同时互相降级：只有一次成功，另一次是 LAST_ADMIN（409）或权限已失效（403）。"""
    a = make_user("adm_a", role="admin")
    b = make_user("adm_b", role="admin")
    ca, csrf_a = login("adm_a")
    cb, csrf_b = login("adm_b")
    results = {}
    barrier = threading.Barrier(2)

    def run(name, client, csrf, target):
        barrier.wait()
        results[name] = client.patch(f"{USERS}/{target.id}", json={"role_ids": U}, headers=_hdr(csrf))

    t1 = threading.Thread(target=run, args=("a", ca, csrf_a, b))
    t2 = threading.Thread(target=run, args=("b", cb, csrf_b, a))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    codes = sorted(r.status_code for r in results.values())
    assert codes[0] == 200 and codes[1] in (403, 409), [r.text for r in results.values()]
    other = next(r for r in results.values() if r.status_code != 200)
    if other.status_code == 409:
        assert other.json()["code"] == "LAST_ADMIN"


# ---------------------------------------------------------------- 账号受控恢复（PRD-A02 / P1-12）


def test_reset_password_sets_temp_password_and_revokes_sessions(admin, make_user, login, new_client, db_sessionmaker):
    """内部使用模式：允许管理员直接重设临时密码，立即吊销旧会话并要求下次登录修改密码。"""
    c, csrf = admin
    u = make_user("alice")
    alice_client, _ = login("alice")
    # 弱密码被拒绝
    bad = c.post(f"{USERS}/{u.id}/reset-password", json={"new_password": "123"}, headers=_hdr(csrf))
    assert bad.status_code == 422
    r = c.post(f"{USERS}/{u.id}/reset-password", json={"new_password": NEW_PASSWORD}, headers=_hdr(csrf))
    assert r.status_code == 204
    # 旧会话立即失效，原密码失效，新临时密码可登录且须改密
    assert alice_client.get(ME).status_code == 401
    assert new_client().post(
        f"{API_PREFIX}/auth/login", json={"username": "alice", "password": DEFAULT_PASSWORD}
    ).status_code == 401
    ok = new_client().post(
        f"{API_PREFIX}/auth/login", json={"username": "alice", "password": NEW_PASSWORD}
    )
    assert ok.status_code == 200 and ok.json()["user"]["must_change_password"] is True
    assert _audits(db_sessionmaker, "user_update")[-1] == {"fields": ["password"]}


def test_prd_a02_controlled_recovery_lifecycle_and_owner_isolation(admin, make_user, login, new_client, db_sessionmaker):
    """覆盖无核验渠道冻结、重新启用、双人审批禁自批、重复申请、超时、本人恢复成功、旧会话/设备撤销与 owner 隔离。"""
    from datetime import timedelta
    from app.db.base import utcnow
    from app.db.models import AccountRecoveryRequest, DeviceSession, Task

    c_admin1, csrf1 = admin
    approver = make_user("approver_adm", role="admin")
    c_admin2, csrf2 = login(approver.username)
    alice = make_user("alice_a02")
    bob = make_user("bob_a02")

    # 虚构甲创建任务（验证历史原件/任务 owner 隔离）
    with db_sessionmaker() as s:
        task = Task(
            owner_id=alice.id,
            title="虚构甲保密合同",
            stance="sales",
            source="outgoing",
            policy="local_only",
            status="awaiting_confirm",
        )
        s.add(task)
        s.commit()
        task_id = str(task.id)

    c_alice, csrf_alice = login(alice.username)
    c_bob, _ = login(bob.username)
    assert c_alice.get(f"{API_PREFIX}/tasks/{task_id}").status_code == 200
    assert c_bob.get(f"{API_PREFIX}/tasks/{task_id}").status_code == 404
    assert c_admin1.get(f"{API_PREFIX}/tasks/{task_id}").status_code == 404

    # 1. 无核验渠道（未设置本人恢复码）：发起恢复只冻结账号并撤销全部旧会话，绝不签发可用密码
    frozen_resp = c_admin1.post(f"{USERS}/{alice.id}/recovery", json={"reason": "忘记密码"}, headers=_hdr(csrf1))
    assert frozen_resp.status_code == 201
    frozen_data = frozen_resp.json()
    assert frozen_data["status"] == "frozen_no_channel" and frozen_data["account_frozen"] is True
    assert c_alice.get(ME).status_code == 401
    assert _row(db_sessionmaker, alice.username).status == "disabled"
    assert c_admin1.get(f"{API_PREFIX}/tasks/{task_id}").status_code == 404

    # 2. 重新启用：不恢复旧会话，也不向管理员暴露甲的历史任务
    assert c_admin1.patch(f"{USERS}/{alice.id}", json={"status": "active"}, headers=_hdr(csrf1)).status_code == 200
    assert c_alice.get(ME).status_code == 401
    assert c_admin1.get(f"{API_PREFIX}/tasks/{task_id}").status_code == 404

    # 3. 本人登录后签发独立离线恢复码（仅本人可见明文），并绑定一个桌面设备会话
    c_alice, csrf_alice = login(alice.username)
    bind_code = c_alice.post(f"{API_PREFIX}/auth/device/bind-code", headers=_hdr(csrf_alice)).json()["bind_code"]
    dev_bind = new_client().post(
        f"{API_PREFIX}/auth/device/bind",
        json={"bind_code": bind_code, "device_name": "甲的办公机", "client_version": "3.9.0"},
    )
    assert dev_bind.status_code == 200
    device_token = dev_bind.json()["device_token"]

    gen_resp = c_alice.post(
        f"{API_PREFIX}/auth/recovery-codes/regenerate",
        json={"current_password": DEFAULT_PASSWORD},
        headers=_hdr(csrf_alice),
    )
    assert gen_resp.status_code == 200
    codes = gen_resp.json()["codes"]
    assert len(codes) == 6
    assert c_alice.get(f"{API_PREFIX}/auth/recovery-codes/status").json()["remaining"] == 6

    # 4. 管理员 1 发起恢复 → 立即撤销甲的全部旧 Web 会话与桌面设备凭据
    init_resp = c_admin1.post(f"{USERS}/{alice.id}/recovery", json={"reason": "本人遗忘密码"}, headers=_hdr(csrf1))
    assert init_resp.status_code == 201
    rec_id = init_resp.json()["id"]
    assert init_resp.json()["status"] == "pending_approval"
    assert c_alice.get(ME).status_code == 401
    assert new_client().post(
        f"{API_PREFIX}/auth/device/ping", headers={"Authorization": f"Bearer {device_token}"}
    ).status_code == 401
    with db_sessionmaker() as s:
        assert s.scalar(select(DeviceSession).where(DeviceSession.user_id == alice.id)) is None

    # 5. 重复申请被拒绝（409 RECOVERY_ALREADY_ACTIVE）
    dup_resp = c_admin1.post(f"{USERS}/{alice.id}/recovery", json={}, headers=_hdr(csrf1))
    assert dup_resp.status_code == 409 and dup_resp.json()["code"] == "RECOVERY_ALREADY_ACTIVE"

    # 6. 同人自批被拒绝（409 SELF_APPROVAL_FORBIDDEN）
    self_approve = c_admin1.post(f"{USERS}/{alice.id}/recovery/{rec_id}/approve", headers=_hdr(csrf1))
    assert self_approve.status_code == 409 and self_approve.json()["code"] == "SELF_APPROVAL_FORBIDDEN"

    # 7. 独立审批人批准 → 进入 15 分钟 ready 窗口
    approve_resp = c_admin2.post(f"{USERS}/{alice.id}/recovery/{rec_id}/approve", headers=_hdr(csrf2))
    assert approve_resp.status_code == 200 and approve_resp.json()["status"] == "ready"

    # 8. 错误恢复码拒绝（401 RECOVERY_INVALID）
    bad_code_resp = new_client().post(
        f"{API_PREFIX}/auth/login",
        json={"username": alice.username, "recovery_code": "AAAA-BBBB-CCCC", "new_password": NEW_PASSWORD},
    )
    assert bad_code_resp.status_code == 401 and bad_code_resp.json()["code"] == "RECOVERY_INVALID"

    # 9. 模拟超时 → 凭据失效（401 RECOVERY_EXPIRED）
    with db_sessionmaker() as s:
        rec_row = s.get(AccountRecoveryRequest, __import__("uuid").UUID(rec_id))
        rec_row.expires_at = utcnow() - timedelta(seconds=5)
        s.commit()
    expired_resp = new_client().post(
        f"{API_PREFIX}/auth/login",
        json={"username": alice.username, "recovery_code": codes[0], "new_password": NEW_PASSWORD},
    )
    assert expired_resp.status_code == 401 and expired_resp.json()["code"] == "RECOVERY_EXPIRED"

    # 10. 重新发起 + 独立审批 + 本人凭一次性恢复码成功恢复并登录
    init2 = c_admin1.post(f"{USERS}/{alice.id}/recovery", json={}, headers=_hdr(csrf1))
    assert init2.status_code == 201
    rec2_id = init2.json()["id"]
    assert c_admin2.post(f"{USERS}/{alice.id}/recovery/{rec2_id}/approve", headers=_hdr(csrf2)).status_code == 200

    c_recovered = new_client()
    ok_resp = c_recovered.post(
        f"{API_PREFIX}/auth/login",
        json={"username": alice.username, "recovery_code": codes[0], "new_password": NEW_PASSWORD},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["user"]["username"] == alice.username
    assert ok_resp.json()["user"]["must_change_password"] is False
    # 本人恢复后可读取自己的历史任务；乙与两名管理员仍返回 404
    assert c_recovered.get(f"{API_PREFIX}/tasks/{task_id}").status_code == 200
    assert c_bob.get(f"{API_PREFIX}/tasks/{task_id}").status_code == 404
    assert c_admin1.get(f"{API_PREFIX}/tasks/{task_id}").status_code == 404
    assert c_admin2.get(f"{API_PREFIX}/tasks/{task_id}").status_code == 404
    # 旧密码已失效；已用恢复码不可重用
    assert new_client().post(
        f"{API_PREFIX}/auth/login", json={"username": alice.username, "password": DEFAULT_PASSWORD}
    ).status_code == 401
    assert c_recovered.get(f"{API_PREFIX}/auth/recovery-codes/status").json()["remaining"] == 5

    # 11. 离职/停用：停用后活跃恢复工单作废、会话失效，历史任务仍隔离（管理员 404）
    init3 = c_admin1.post(f"{USERS}/{alice.id}/recovery", json={}, headers=_hdr(csrf1))
    assert init3.status_code == 201
    assert c_admin1.patch(f"{USERS}/{alice.id}", json={"status": "disabled"}, headers=_hdr(csrf1)).status_code == 200
    assert c_admin1.get(f"{USERS}/{alice.id}/recovery").json()["active_recovery"] is None
    assert c_recovered.get(ME).status_code == 401
    assert c_admin1.get(f"{API_PREFIX}/tasks/{task_id}").status_code == 404

    # 12. 审计日志完整可追踪且绝不含明文密码或恢复码
    with db_sessionmaker() as s:
        logs = list(s.scalars(select(AuditLog)))
        actions = {row.action for row in logs}
        for expected in (
            "account_recovery_frozen",
            "recovery_codes_generated",
            "account_recovery_initiated",
            "recovery_self_approve_blocked",
            "account_recovery_approved",
            "account_recovery_failed",
            "account_recovery_completed",
        ):
            assert expected in actions
        dump = " ".join(f"{r.action} {r.target_type} {r.target_id} {r.detail}" for r in logs)
        for secret in [DEFAULT_PASSWORD, NEW_PASSWORD, *codes]:
            assert secret not in dump


def test_audit_never_contains_passwords(admin, make_user, db_sessionmaker, account_organization):
    c, csrf = admin
    u = make_user("alice")
    assert _create(c, csrf, organization=account_organization).status_code == 201
    r = c.post(f"{USERS}/{u.id}/reset-password", json={"new_password": NEW_PASSWORD}, headers=_hdr(csrf))
    assert r.status_code == 204
    c.patch(f"{USERS}/{u.id}", json={"display_name": "艾丽丝"}, headers=_hdr(csrf))
    with db_sessionmaker() as s:
        dump = " ".join(f"{r.action} {r.target_type} {r.target_id} {r.detail}" for r in s.scalars(select(AuditLog)))
    for secret in (NEW_PASSWORD, DEFAULT_PASSWORD, "艾丽丝"):
        assert secret not in dump


# ---------------------------------------------------------------- 登录设备（V31-U5F-07）


def test_devices_new_ip_notice_and_force_logout(admin, make_user, login, new_client, db_sessionmaker):
    """登录设备只列本人；新 IP 登录提醒其他页面；退出其他设备与管理员强制下线；改密退出其他设备。"""
    c, csrf = admin
    u = make_user("alice")
    first, first_csrf = login("alice")
    second = new_client()
    r = second.post(f"{API_PREFIX}/auth/login", json={"username": "alice", "password": DEFAULT_PASSWORD},
                    headers={"X-Forwarded-For": "172.16.9.9"})
    second_csrf = r.json()["csrf_token"]
    devices = first.get(f"{API_PREFIX}/auth/sessions").json()
    assert len(devices) == 2 and sum(d["current"] for d in devices) == 1
    assert first.get(f"{API_PREFIX}/auth/notice").json()["ip"] == "172.16.9.9"
    assert second.get(f"{API_PREFIX}/auth/notice").json()["ip"] is None
    # 别人的会话 id 一律 404
    boss_device = c.get(f"{API_PREFIX}/auth/sessions").json()[0]["id"]
    assert first.delete(f"{API_PREFIX}/auth/sessions/{boss_device}", headers=_hdr(first_csrf)).status_code == 404
    # 用户列表显示最近登录 IP 与在线数
    row = next(i for i in c.get(USERS).json()["items"] if i["username"] == "alice")
    assert row["last_login_ip"] == "172.16.9.9" and row["online"] == 2
    assert second.post(f"{API_PREFIX}/auth/sessions/logout-others", headers=_hdr(second_csrf)).status_code == 204
    assert first.get(ME).status_code == 401
    assert c.post(f"{USERS}/{u.id}/logout", headers=_hdr(csrf)).status_code == 204
    assert second.get(ME).status_code == 401
    # 改密后其他设备退出
    a, a_csrf = login("alice")
    b, _ = login("alice")
    assert a.post(f"{API_PREFIX}/auth/password", json={"old_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD},
                  headers=_hdr(a_csrf)).status_code == 204
    assert b.get(ME).status_code == 401 and a.get(ME).status_code == 200


ORG = f"{API_PREFIX}/admin/organization"


def test_directory_and_transfer_keep_roles_sessions_and_audit_private(admin, make_user, login, db_sessionmaker):
    c, csrf = admin
    h = _hdr(csrf)
    staff = make_user("worker")
    worker, token = login(staff.username)
    url = f"{USERS}/{staff.id}"
    before = worker.get(ME).json()
    assert before["organization"] is None
    assert worker.get(ORG).status_code == 403
    assert worker.post(f"{ORG}/companies", json={"name": "越权"}, headers=_hdr(token)).status_code == 403

    def add(name):
        company = c.post(f"{ORG}/companies", json={"name": name}, headers=h).json()["id"]
        path = f"{ORG}/companies/{company}/departments"
        dept = c.post(path, json={"name": "财务部"}, headers=h).json()["id"]
        assert c.post(path, json={"name": " 财务部 "}, headers=h).status_code == 409
        return {"company_id": company, "department_id": dept}

    first, second = add("虚构甲公司"), add("虚构乙公司")
    assert len(c.get(ORG).json()) == 2
    assert _create(c, csrf).status_code == 422
    assert _create(c, csrf, organization={**first, "department_id": second["department_id"]}).status_code == 422
    original = {"organization": {**first, "previous_department_id": None}}
    assert worker.patch(url, json=original, headers=_hdr(token)).status_code == 403
    assert c.patch(url, json=original, headers=h).status_code == 200
    change = {"organization": {**second, "previous_department_id": first["department_id"]}}
    assert c.patch(url, json=change, headers=h).status_code == 200
    assert c.patch(url, json=change, headers=h).json()["code"] == "ORG_CHANGED"
    assert c.patch(url, json={"organization": None}, headers=h).status_code == 422
    after = worker.get(ME).json()
    assert after["user"] == before["user"] and after["csrf_token"] == before["csrf_token"]
    assert after["organization"] == {**second, "company_name": "虚构乙公司", "department_name": "财务部", "enabled": True}
    assert _audits(db_sessionmaker)[-1] == {"fields": ["organization"], "previous_organization": first,
                                          "organization": second}
    with db_sessionmaker() as db:
        changes = list(db.scalars(select(AuditLog).where(AuditLog.action == "user_update")))
        assert len(changes) == 2 and all(r.user_id and r.target_id == str(staff.id) for r in changes)
        details = str(list(db.scalars(select(AuditLog.detail))))
        assert "虚构" not in details and "财务部" not in details


def test_disabled_organization_keeps_existing_members_without_new_assignments(admin, account_organization):
    c, csrf = admin
    h, org = _hdr(csrf), account_organization
    me = c.get(ME).json()["user"]
    target = f"{USERS}/{me['id']}"
    assert c.patch(target, headers=h, json={"organization": {**org, "previous_department_id": None}}).status_code == 200
    company = f"{ORG}/companies/{org['company_id']}"
    dept = f"{ORG}/departments/{org['department_id']}"
    assert c.patch(dept, json={"name": "财务处"}, headers=h).status_code == 200
    for path in (dept, company):
        assert c.patch(path, json={"enabled": False}, headers=h).status_code == 200
        assert _create(c, csrf, organization=org).json()["code"] == "ORG_DISABLED"
        assert c.patch(target, json={"display_name": "虚构管理员"}, headers=h).status_code == 200
        own = c.get(ME).json()["organization"]
        assert own["department_name"] == "财务处" and own["enabled"] is False
        assert c.patch(path, json={"enabled": True}, headers=h).status_code == 200
    assert _create(c, csrf, organization=org).status_code == 201


def test_organization_counts_and_delete_protection(admin, make_user, db_sessionmaker):
    c, csrf = admin
    h = _hdr(csrf)
    co_a = c.post(f"{ORG}/companies", json={"name": "虚构删除公司甲"}, headers=h).json()["id"]
    d_a1 = c.post(f"{ORG}/companies/{co_a}/departments", json={"name": "综合部"}, headers=h).json()["id"]
    d_a2 = c.post(f"{ORG}/companies/{co_a}/departments", json={"name": "法务部"}, headers=h).json()["id"]
    co_b = c.post(f"{ORG}/companies", json={"name": "虚构删除公司乙"}, headers=h).json()["id"]
    d_b1 = c.post(f"{ORG}/companies/{co_b}/departments", json={"name": "业务部"}, headers=h).json()["id"]

    staff = make_user("org_member")
    assert c.patch(f"{USERS}/{staff.id}", headers=h, json={
        "organization": {"company_id": co_a, "department_id": d_a1, "previous_department_id": None},
    }).status_code == 200

    listed = {item["id"]: item for item in c.get(ORG).json()}
    assert listed[co_a]["user_count"] == 1
    assert {d["id"]: d["user_count"] for d in listed[co_a]["departments"]} == {d_a1: 1, d_a2: 0}
    assert listed[co_b]["user_count"] == 0

    # 有账号归属的部门与公司均不允许删除
    r_dept = c.delete(f"{ORG}/departments/{d_a1}", headers=h)
    assert r_dept.status_code == 409 and r_dept.json()["code"] == "ORG_IN_USE"
    r_co = c.delete(f"{ORG}/companies/{co_a}", headers=h)
    assert r_co.status_code == 409 and r_co.json()["code"] == "ORG_IN_USE"

    # 无账号的空部门可删除
    assert c.delete(f"{ORG}/departments/{d_a2}", headers=h).status_code == 204
    assert c.delete(f"{ORG}/departments/{d_a2}", headers=h).status_code == 404

    # 调岗离开后，无账号公司连同其下空部门一并删除
    assert c.patch(f"{USERS}/{staff.id}", headers=h, json={
        "organization": {"company_id": co_b, "department_id": d_b1, "previous_department_id": d_a1},
    }).status_code == 200
    assert c.delete(f"{ORG}/companies/{co_a}", headers=h).status_code == 204
    remaining = {item["id"] for item in c.get(ORG).json()}
    assert co_a not in remaining and co_b in remaining

    # 审计记录只记 ID 与数量，不泄露公司与部门名称
    with db_sessionmaker() as db:
        deletes = list(db.scalars(select(AuditLog).where(AuditLog.action == "org_delete")))
        assert len(deletes) == 2
        dump = " ".join(f"{r.target_type} {r.target_id} {r.detail}" for r in deletes)
        for secret in ("虚构删除公司甲", "综合部", "法务部"):
            assert secret not in dump
