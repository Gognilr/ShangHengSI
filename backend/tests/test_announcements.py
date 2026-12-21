"""管理员通知附图、已读统计与 180 天自动清理测试。"""
import io
import uuid
from datetime import timedelta

from PIL import Image
from sqlalchemy import select

from app.admin import settings_store
from app.backup import retention
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import AdminAnnouncement, AdminAnnouncementImage
from app.files import image_store
from tests.review_support import env  # noqa: F401
from tests.test_ops import ops_user  # noqa: F401


def _make_png_bytes(width: int = 120, height: int = 80, color=(16, 165, 140)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def test_announcement_with_images_download_and_stats(env, ops_user, login, make_user, tmp_path, monkeypatch):
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    monkeypatch.setenv("FILES_DIR", str(files_dir))
    get_settings.cache_clear()

    sender, csrf = ops_user
    reader_user = make_user("notice_img_reader")
    reader, reader_csrf = login(reader_user.username)
    anon = login.__self__ if hasattr(login, "__self__") else None
    del anon

    # 无图 JSON 兼容与幂等冲突校验
    plain_id = str(uuid.uuid4())
    plain = {"id": plain_id, "title": "无图兼容通知", "message": "保留原有 JSON 接口。"}
    res_plain = sender.post("/api/v1/admin/ops/announcements", json=plain, headers={"X-CSRF-Token": csrf})
    assert res_plain.status_code == 201, res_plain.text
    assert res_plain.json()["images"] == []
    conflict = sender.post(
        "/api/v1/admin/ops/announcements",
        json={"id": plain_id, "title": "篡改标题", "message": "保留原有 JSON 接口。"},
        headers={"X-CSRF-Token": csrf},
    )
    assert conflict.status_code == 409

    # 带图 multipart 发布（JPEG/PNG 重编码为 WebP，剥离元数据）
    notice_id = str(uuid.uuid4())
    png = _make_png_bytes(200, 100)
    res_img = sender.post(
        "/api/v1/admin/ops/announcements",
        data={"id": notice_id, "title": "带图维护通知", "message": "请查收附图说明。"},
        files=[("images", ("shot.png", png, "image/png"))],
        headers={"X-CSRF-Token": csrf},
    )
    assert res_img.status_code == 201, res_img.text
    payload = res_img.json()
    assert len(payload["images"]) == 1
    img_meta = payload["images"][0]
    assert img_meta["width"] == 200 and img_meta["height"] == 100

    # 普通用户拉取下一条并鉴权下载附图
    nxt = reader.get("/api/v1/auth/announcements/next")
    assert nxt.status_code == 200
    assert nxt.json()["id"] == notice_id
    assert nxt.json()["images"] == payload["images"]

    dl = reader.get(img_meta["url"])
    assert dl.status_code == 200
    assert dl.headers["content-type"] == "image/webp"
    assert dl.headers["x-content-type-options"] == "nosniff"
    assert dl.headers["content-disposition"] == "inline"
    assert "private" in dl.headers["cache-control"]
    # 校验跨通知 ID 越权访问返回 404
    wrong = reader.get(f"/api/v1/auth/announcements/{plain_id}/images/{img_meta['id']}")
    assert wrong.status_code == 404

    # 已读确认与管理端列表统计
    ack = reader.post(f"/api/v1/auth/announcements/{notice_id}/ack", headers={"X-CSRF-Token": reader_csrf})
    assert ack.status_code == 204
    assert reader.get("/api/v1/admin/ops/announcements").status_code == 403
    items = sender.get("/api/v1/admin/ops/announcements")
    assert items.status_code == 200, items.text
    row = next(item for item in items.json() if item["id"] == notice_id)
    assert row["image_count"] == 1
    assert row["read_count"] == 1
    assert row["total_active_users"] >= 2


def test_announcement_rejects_svg_and_too_many_images_without_orphans(env, ops_user, tmp_path, monkeypatch):
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    monkeypatch.setenv("FILES_DIR", str(files_dir))
    get_settings.cache_clear()

    sender, csrf = ops_user
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    bad_id = str(uuid.uuid4())
    res_svg = sender.post(
        "/api/v1/admin/ops/announcements",
        data={"id": bad_id, "title": "非法格式", "message": "测试 SVG 拦截。"},
        files=[("images", ("evil.svg", svg, "image/svg+xml"))],
        headers={"X-CSRF-Token": csrf},
    )
    assert res_svg.status_code == 400
    assert res_svg.json()["code"] == "IMAGE_FORMAT_UNSUPPORTED"
    # 失败后不应残留孤儿文件
    assert not list(files_dir.rglob("*.webp"))

    png = _make_png_bytes()
    res_too_many = sender.post(
        "/api/v1/admin/ops/announcements",
        data={"id": str(uuid.uuid4()), "title": "超数量", "message": "最多五张。"},
        files=[("images", (f"{i}.png", png, "image/png")) for i in range(6)],
        headers={"X-CSRF-Token": csrf},
    )
    assert res_too_many.status_code == 400
    assert res_too_many.json()["code"] == "TOO_MANY_IMAGES"


def test_expired_ops_images_cleanup_independent_of_business_retention(env, ops_user, db_sessionmaker, tmp_path, monkeypatch):
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    monkeypatch.setenv("FILES_DIR", str(files_dir))
    get_settings.cache_clear()

    sender, csrf = ops_user
    notice_id = uuid.uuid4()
    res = sender.post(
        "/api/v1/admin/ops/announcements",
        data={"id": str(notice_id), "title": "180 天清理测试", "message": "文字应保留。"},
        files=[("images", ("a.png", _make_png_bytes(), "image/png"))],
        headers={"X-CSRF-Token": csrf},
    )
    assert res.status_code == 201, res.text
    image_id = uuid.UUID(res.json()["images"][0]["id"])

    # 将 5 个业务保留期层全设为 0（永久）
    with db_sessionmaker() as db:
        for layer in retention.LAYERS:
            settings_store.set_setting(db, f"retention.{layer}_days", 0, None)
        img = db.get(AdminAnnouncementImage, image_id)
        assert img is not None
        disk_path = image_store._resolve_path(img.storage_path)
        assert disk_path.is_file()
        img.expires_at = utcnow() - timedelta(days=1)
        db.commit()

    with db_sessionmaker() as db:
        removed = retention.cleanup_expired_ops_images(db, utcnow())
        assert removed == 1
        assert db.scalar(select(AdminAnnouncementImage).where(AdminAnnouncementImage.id == image_id)) is None
        assert db.get(AdminAnnouncement, notice_id) is not None
    assert not disk_path.exists()
