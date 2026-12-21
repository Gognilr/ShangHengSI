"""V3261213-02：在线心跳、2 分钟窗口边界、Web / Windows 客户端识别与单设备踢出。"""
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db.base import utcnow
from app.db.models import AuditLog, DeviceSession, Role, Session as UserSession, UserRole
from app.main import API_PREFIX
from app.security.sessions import ONLINE_WINDOW, hash_token

USERS = f"{API_PREFIX}/admin/users"
HEARTBEAT = f"{API_PREFIX}/auth/heartbeat"
OPS_STATUS = f"{API_PREFIX}/admin/ops/status"


def _hdr(csrf: str) -> dict[str, str]:
    return {"X-CSRF-Token": csrf}


def _session_by_client(db, client) -> UserSession:
    token = client.cookies.get("aireview_session")
    assert token
    row = db.get(UserSession, hash_token(token))
    assert row is not None
    return row


def test_heartbeat_updates_only_heartbeat_and_never_extends_idle_expiry(login, make_user, db_sessionmaker):
    """核心红线：心跳必须使用 touch=False，不修改 last_seen_at 或 expires_at；缺失 CSRF 仍拒绝。"""
    make_user("hb_user")
    client, csrf = login("hb_user")

    past = utcnow() - timedelta(minutes=30)
    fixed_expires = past + timedelta(hours=8)
    with db_sessionmaker.begin() as db:
        row = _session_by_client(db, client)
        row.last_seen_at = past
        row.expires_at = fixed_expires
        row.last_heartbeat_at = past

    # 未带 CSRF 头必须 403 且不得顺延会话
    assert client.post(HEARTBEAT).status_code == 403
    with db_sessionmaker() as db:
        row = _session_by_client(db, client)
        assert row.last_seen_at == past
        assert row.expires_at == fixed_expires
        assert row.last_heartbeat_at == past

    res = client.post(HEARTBEAT, headers=_hdr(csrf))
    assert res.status_code == 200
    assert res.json() == {"ok": True, "has_unread_feedback_reply": False}

    with db_sessionmaker() as db:
        row = _session_by_client(db, client)
        assert row.last_seen_at == past
        assert row.expires_at == fixed_expires
        assert row.last_heartbeat_at is not None and row.last_heartbeat_at > past


def test_online_window_and_web_vs_windows_summary_and_kick_session(
    make_user, login, db_sessionmaker
):
    """验证 2 分钟在线窗口边界、双端识别与去重汇总、单设备踢出连带撤销 DeviceSession。"""
    boss = make_user("boss", role="admin")
    admin_client, admin_csrf = login(boss.username)
    worker = make_user("dual_user")
    stale_user = make_user("stale_user")
    ops_user = make_user("ops_viewer")

    with db_sessionmaker.begin() as db:
        role = Role(name="online-ops-reader", permissions=["sys.ops"])
        db.add(role)
        db.flush()
        db.add(UserRole(user_id=ops_user.id, role_id=role.id))

    web_c, _ = login(worker.username)
    win_c, _ = login(worker.username)
    stale_c, _ = login(stale_user.username)
    ops_c, _ = login(ops_user.username)

    now = utcnow()
    with db_sessionmaker.begin() as db:
        ds = DeviceSession(
            user_id=worker.id,
            token_hash="d" * 64,
            device_name="DESKTOP-TEST01",
            client_version="3.2612.12",
            created_at=now,
            last_seen_at=now,
            expires_at=now + timedelta(days=30),
        )
        db.add(ds)
        db.flush()
        win_row = _session_by_client(db, win_c)
        win_row.device_session_id = ds.id
        win_row.last_heartbeat_at = now
        win_session_id = str(win_row.id)
        dev_id = ds.id

        web_row = _session_by_client(db, web_c)
        web_row.last_heartbeat_at = now - timedelta(seconds=30)

        # 超过 2 分钟心跳窗口：即使未到 8 小时空闲过期也判定为离线
        stale_row = _session_by_client(db, stale_c)
        stale_row.last_heartbeat_at = now - ONLINE_WINDOW - timedelta(seconds=10)

    items = {u["username"]: u for u in admin_client.get(USERS).json()["items"]}
    dual = items["dual_user"]
    assert dual["is_online"] is True
    assert dual["online"] == 2
    assert {c["kind"] for c in dual["active_clients"]} == {"web", "windows"}
    win_info = next(c for c in dual["active_clients"] if c["kind"] == "windows")
    assert win_info["device_name"] == "DESKTOP-TEST01"
    assert win_info["client_version"] == "3.2612.12"
    assert win_info["session_id"] == win_session_id

    stale = items["stale_user"]
    assert stale["is_online"] is False
    assert stale["online"] == 0
    assert stale["active_clients"] == []
    assert stale["last_active_at"] is not None

    # 运维状态概览：同一人双端在线时 web_users 与 windows_users 各计 1，online_users 去重
    summary = ops_c.get(OPS_STATUS).json()["online_summary"]
    assert summary["web_users"] >= 1
    assert summary["windows_users"] == 1
    assert summary["total_active_users"] >= 4
    # admin + ops_viewer + dual_user（stale_user 离线不计入）
    assert summary["online_users"] == 3
    assert summary["web_users"] == 3

    # 禁止踢出管理员自己当前正在使用的会话
    boss_session_id = admin_client.get(f"{API_PREFIX}/auth/sessions").json()[0]["id"]
    boss_id = items["admin"]["id"] if "admin" in items else admin_client.get(f"{API_PREFIX}/auth/me").json()["user"]["id"]
    assert admin_client.delete(f"{USERS}/{boss_id}/sessions/{boss_session_id}", headers=_hdr(admin_csrf)).status_code == 409

    # 单会话踢出 Windows 端：连带删除关联的 DeviceSession，且不影响其 Web 会话
    assert admin_client.delete(f"{USERS}/{worker.id}/sessions/{win_session_id}", headers=_hdr(admin_csrf)).status_code == 204
    assert win_c.get(f"{API_PREFIX}/auth/me").status_code == 401
    assert web_c.get(f"{API_PREFIX}/auth/me").status_code == 200
    with db_sessionmaker() as db:
        assert db.get(DeviceSession, dev_id) is None
        log = db.scalar(select(AuditLog).where(AuditLog.action == "admin_kick_session"))
        assert log is not None
        assert log.detail == {"session_id": win_session_id, "kind": "windows"}
