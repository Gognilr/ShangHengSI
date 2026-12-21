"""V3261213-03：快捷 BUG / 功能需求反馈模块测试。

覆盖核心正常流与关键安全红线：
- 用户提交含图反馈（自动剥离路由 query、识别客户端类型、拒绝 SVG 无孤儿文件）；
- 本人查看隔离与非本人看图/标记已读 404；
- sys.ops 审阅回复与内部备注，admin_note 绝不泄漏给提交人；
- 脱敏审计日志 feedback_updated（不含正文/回复/备注）；
- 心跳联动 has_unread_feedback_reply 与 open_feedback_count；
- 180 天图片过期清理保留文字记录。
"""
import io
import uuid
from datetime import timedelta

from PIL import Image
from sqlalchemy import select

from app.backup import retention
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import AuditLog, UserFeedback, UserFeedbackImage
from app.files import image_store
from tests.review_support import env  # noqa: F401
from tests.test_ops import ops_user  # noqa: F401


def _make_png_bytes(width: int = 120, height: int = 80, color=(16, 165, 140)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def test_feedback_submit_isolation_admin_reply_and_no_note_leak(
    env, ops_user, login, make_user, db_sessionmaker, tmp_path, monkeypatch
):
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    monkeypatch.setenv("FILES_DIR", str(files_dir))
    get_settings.cache_clear()

    admin_c, admin_csrf = ops_user
    alice_u = make_user("fb_alice")
    bob_u = make_user("fb_bob")
    alice_c, alice_csrf = login(alice_u.username)
    bob_c, bob_csrf = login(bob_u.username)

    # 提交含图反馈，携带带 query 参数的站内路径（应只保留路径部分）
    res = alice_c.post(
        "/api/v1/feedback",
        data={
            "category": "bug",
            "title": "导出按钮点击无反应",
            "description": "在结果页点击导出后无下载弹窗。",
            "include_context": "true",
            "route": "/review/abc?token=secret123#top",
        },
        files=[("images", ("bug.png", _make_png_bytes(), "image/png"))],
        headers={"X-CSRF-Token": alice_csrf},
    )
    assert res.status_code == 201, res.text
    fb = res.json()
    fb_id = fb["id"]
    assert "admin_note" not in fb
    assert fb["has_unread_reply"] is False
    assert fb["context_json"]["route"] == "/review/abc"
    assert fb["context_json"]["client_kind"] == "web"
    assert len(fb["images"]) == 1
    img_url = fb["images"][0]["url"]

    # 越权校验：Bob 看不到 Alice 的反馈、图片和已读标记一律 404，也进不了管理列表（403）
    assert bob_c.get("/api/v1/feedback/mine").json()["items"] == []
    assert bob_c.get(img_url).status_code == 404
    assert bob_c.post(f"/api/v1/feedback/{fb_id}/read-reply", headers={"X-CSRF-Token": bob_csrf}).status_code == 404
    assert bob_c.get("/api/v1/admin/feedback").status_code == 403

    # 本人及 sys.ops 管理员均可安全下载截图
    for c in (alice_c, admin_c):
        dl = c.get(img_url)
        assert dl.status_code == 200
        assert dl.headers["content-type"] == "image/webp"
        assert dl.headers["x-content-type-options"] == "nosniff"

    # 心跳对管理员返回待处理计数，对普通用户不泄漏该字段
    hb_admin = admin_c.post("/api/v1/auth/heartbeat", headers={"X-CSRF-Token": admin_csrf}).json()
    assert hb_admin["open_feedback_count"] == 1
    hb_alice = alice_c.post("/api/v1/auth/heartbeat", headers={"X-CSRF-Token": alice_csrf}).json()
    assert hb_alice["has_unread_feedback_reply"] is False
    assert "open_feedback_count" not in hb_alice

    # 管理员更新状态、公开回复与内部备注
    admin_list = admin_c.get("/api/v1/admin/feedback", params={"q": "导出按钮"}).json()
    assert admin_list["total"] == 1
    assert admin_list["counts"]["open"] == 1

    patch_res = admin_c.patch(
        f"/api/v1/admin/feedback/{fb_id}",
        json={
            "status": "in_progress",
            "admin_reply": "已定位问题，预计下周修复。",
            "admin_note": "内部敏感排查记录-不得泄漏",
        },
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert patch_res.status_code == 200, patch_res.text
    assert patch_res.json()["admin_note"] == "内部敏感排查记录-不得泄漏"

    # 审计日志仅含变更字段名与状态，绝不含正文/回复/备注
    with db_sessionmaker() as db:
        log = db.scalar(select(AuditLog).where(AuditLog.action == "feedback_updated"))
        assert log is not None
        assert set(log.detail["changed_fields"]) == {"status", "admin_reply", "admin_note"}
        assert log.detail["status"] == "in_progress"
        assert "导出" not in str(log.detail)
        assert "内部敏感" not in str(log.detail)
        assert "下周修复" not in str(log.detail)

    # Alice 心跳看到未读回复红点；列表绝不返回 admin_note；已读后红点消失
    hb_alice2 = alice_c.post("/api/v1/auth/heartbeat", headers={"X-CSRF-Token": alice_csrf}).json()
    assert hb_alice2["has_unread_feedback_reply"] is True

    mine = alice_c.get("/api/v1/feedback/mine").json()["items"]
    assert len(mine) == 1
    assert "admin_note" not in mine[0]
    assert "内部敏感" not in str(mine[0])
    assert mine[0]["admin_reply"] == "已定位问题，预计下周修复。"
    assert mine[0]["has_unread_reply"] is True

    assert alice_c.post(f"/api/v1/feedback/{fb_id}/read-reply", headers={"X-CSRF-Token": alice_csrf}).status_code == 204
    hb_alice3 = alice_c.post("/api/v1/auth/heartbeat", headers={"X-CSRF-Token": alice_csrf}).json()
    assert hb_alice3["has_unread_feedback_reply"] is False


def test_feedback_rejects_svg_and_cleans_expired_images(
    env, login, make_user, db_sessionmaker, tmp_path, monkeypatch
):
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    monkeypatch.setenv("FILES_DIR", str(files_dir))
    get_settings.cache_clear()

    user = make_user("fb_cleanup_user")
    client, csrf = login(user.username)

    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    bad = client.post(
        "/api/v1/feedback",
        data={"category": "feature", "title": "SVG拦截测试", "description": "不应落盘。"},
        files=[("images", ("evil.svg", svg, "image/svg+xml"))],
        headers={"X-CSRF-Token": csrf},
    )
    assert bad.status_code == 400
    assert bad.json()["code"] == "IMAGE_FORMAT_UNSUPPORTED"
    assert not list(files_dir.rglob("*.webp"))

    ok = client.post(
        "/api/v1/feedback",
        data={"category": "feature", "title": "保留期清理测试", "description": "文字记录保留。"},
        files=[("images", ("ok.png", _make_png_bytes(), "image/png"))],
        headers={"X-CSRF-Token": csrf},
    )
    assert ok.status_code == 201, ok.text
    fb_id = uuid.UUID(ok.json()["id"])
    img_id = uuid.UUID(ok.json()["images"][0]["id"])

    with db_sessionmaker() as db:
        img = db.get(UserFeedbackImage, img_id)
        assert img is not None
        disk_path = image_store._resolve_path(img.storage_path)
        assert disk_path.is_file()
        img.expires_at = utcnow() - timedelta(days=1)
        db.commit()

    with db_sessionmaker() as db:
        removed = retention.cleanup_expired_ops_images(db, utcnow())
        assert removed == 1
        assert db.get(UserFeedbackImage, img_id) is None
        assert db.get(UserFeedback, fb_id) is not None
    assert not disk_path.exists()
