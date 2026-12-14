"""虚构账号：Web 和桌面在同一应用会话体系查询/确认自己的公告。"""
from sqlalchemy import func, select

from app.auth.release_notes import announced, history
from app.config import get_settings
from app.db.models import ReleaseNoteReceipt

URL = "/api/v1/auth/release-notes"
ACK = URL + "/3.9.0/ack"


def test_only_declared_release_prompts():
    for version in ("3.9.0", "3.9.1", "3.9.2", "3.9.3", "3.9.4"):
        assert announced(version)
    for version in ("3.9.5", "3.9.6", "3.9.6-rc1", "3.10.0", "3.9.4-rc1", "3.9.3-rc1", "3.9.0-rc1", "dev", "3.8.0"):
        assert not announced(version)
    assert not history("3.8.0") and not history("dev")
    assert [n.version for n in history("3.9.1")] == ["3.9.1", "3.9.0"]
    assert [n.version for n in history("3.9.2")] == ["3.9.2", "3.9.1", "3.9.0"]
    assert [n.version for n in history("3.9.3")] == ["3.9.3", "3.9.2", "3.9.1", "3.9.0"]
    assert [n.version for n in history("3.9.4")] == ["3.9.4", "3.9.3", "3.9.2", "3.9.1", "3.9.0"]
    assert [n.version for n in history("3.9.6")] == ["3.9.6", "3.9.5", "3.9.4", "3.9.3", "3.9.2", "3.9.1", "3.9.0"]
    assert history("3.9.5")[0].version == "3.9.5"


def test_receipt_is_personal_shared_and_idempotent(api, login, make_user, db_sessionmaker, monkeypatch):
    monkeypatch.setenv("APP_VERSION", "3.9.0")
    get_settings.cache_clear()
    try:
        alice = make_user("fictional-notes-a")
        make_user("fictional-notes-b")
        make_user("fictional-notes-reset", must_change_password=True)
        web, csrf = login("fictional-notes-a")
        second, _ = login("fictional-notes-a")
        other, _ = login("fictional-notes-b")
        forced, token = login("fictional-notes-reset")
        assert api.get(URL).status_code == 401
        assert forced.get(URL).status_code == 403
        assert forced.post(ACK, headers={"X-CSRF-Token":token}).status_code == 403
        assert web.get(URL).json()["user_id"] == str(alice.id)
        assert second.get(URL).json()["pending_version"] == "3.9.0"
        assert web.post(ACK).status_code == 403
        for _ in range(2):
            assert web.post(ACK, headers={"X-CSRF-Token":csrf}).status_code == 204
        assert second.get(URL).json()["pending_version"] is None
        assert second.get(URL).json()["items"][0]["version"] == "3.9.0"
        assert other.get(URL).json()["pending_version"] == "3.9.0"
        with db_sessionmaker() as db:
            assert db.scalar(select(func.count()).select_from(ReleaseNoteReceipt)) == 1
        monkeypatch.setenv("APP_VERSION", "3.9.1")
        get_settings.cache_clear()
        assert other.get(URL).json()["pending_version"] == "3.9.1"
        assert web.post(ACK, headers={"X-CSRF-Token":csrf}).status_code == 404
    finally:
        get_settings.cache_clear()
