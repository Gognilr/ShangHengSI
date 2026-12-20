"""标书原件预览权限与格式边界测试（隔离环境、虚构样本）。"""
import pytest

from tests.fixtures.bid.samples import document, pdf as sample_pdf
from tests.review_support import env  # noqa: F401
from tests.test_bid_projects import BODY, ROOT, create, drain, grant, owner  # noqa: F401

pytestmark = pytest.mark.usefixtures("env")


def test_bid_original_page_and_tender_permissions(owner, make_user, login, db_sessionmaker):
    c, h, _ = owner
    base = create(c, h)
    base_other = create(c, h)

    # 上传招标 PDF、招标 DOCX、投标 PDF
    r = c.post(base + "/files", headers=h, files=[
        ("files", ("招标文件.pdf", sample_pdf(encrypted=False, pages=2), "application/pdf")),
        ("files", ("招标补充说明.docx", document(),
                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
    ])
    assert r.status_code == 200, r.text
    r = c.post(base + "/files", headers=h, data={"groups": '["虚构甲公司"]'}, files=[
        ("files", ("甲公司投标文件.pdf", sample_pdf(encrypted=False, pages=2), "application/pdf")),
    ])
    assert r.status_code == 200, r.text
    drain(db_sessionmaker, base)

    project = c.get(base).json()
    tender_pdf = next(f for f in project["files"] if not f["bidder_id"] and f["ext"] == "pdf")
    tender_docx = next(f for f in project["files"] if not f["bidder_id"] and f["ext"] == "docx")
    bid_pdf = next(f for f in project["files"] if f["bidder_id"] and f["ext"] == "pdf")

    # 1. 本人可正常预览招标 PDF、投标 PDF（含宽屏放大 width=2000）以及招标结构化原文，且均禁止缓存
    for fid in (tender_pdf["id"], bid_pdf["id"]):
        resp = c.get(f"{base}/files/{fid}/page/1?width=2000")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("image/jpeg")
        assert resp.headers.get("cache-control") == "no-store"

    tender_resp = c.get(f"{base}/tender?view=original")
    assert tender_resp.status_code == 200
    assert tender_resp.headers.get("cache-control") == "no-store"
    assert tender_docx["id"] in tender_resp.json()["files"]

    # 2. DOCX 调用页图接口返回 422（由前端提示暂不支持原样预览或切换结构化阅读）
    docx_resp = c.get(f"{base}/files/{tender_docx['id']}/page/1?width=1100")
    assert docx_resp.status_code == 422
    assert docx_resp.headers.get("cache-control") == "no-store"

    # 3. 跨项目 file_id 返回 404
    cross_resp = c.get(f"{base_other}/files/{bid_pdf['id']}/page/1?width=1100")
    assert cross_resp.status_code == 404
    assert cross_resp.headers.get("cache-control") == "no-store"

    # 4. 非本人（即使为管理员且有 use.bid 权限）一律返回 404 且禁止缓存
    other_admin = make_user("bid_other_admin", role="admin")
    grant(db_sessionmaker, other_admin)
    c_other, _ = login(other_admin.username)
    for url in (
        f"{base}/files/{tender_pdf['id']}/page/1?width=1100",
        f"{base}/files/{bid_pdf['id']}/page/1?width=1100",
        f"{base}/tender?view=original",
    ):
        denied = c_other.get(url)
        assert denied.status_code == 404
        assert denied.headers.get("cache-control") == "no-store"
