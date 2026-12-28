import hashlib
from app.ops import server_upgrade
from tests.conftest import DEFAULT_PASSWORD
from tests.review_support import env  # noqa: F401
from tests.test_ops import ops_user  # noqa: F401


def test_server_upgrade_staged_list_and_password_trigger(env, ops_user, login, make_user, monkeypatch, tmp_path):
    operator, csrf = ops_user
    regular, _ = login(make_user("synthetic_upgrade_reader").username)

    staging = tmp_path / "server-staging"
    staging.mkdir()
    pkg_old = staging / "aireview-3.2612.5.tar.gz"
    pkg_new = staging / "aireview-3.2612.7-from-3.2612.1.tar.gz"
    pkg_old.write_bytes(b"old-archive-bytes")
    pkg_new.write_bytes(b"new-incremental-archive-bytes")
    new_sha = hashlib.sha256(pkg_new.read_bytes()).hexdigest()

    monkeypatch.setenv("SERVER_STAGING_DIR", str(staging))

    started_calls = []

    def fake_runner(payload, *, timeout=5.0):
        action = payload["action"]
        if action == "status":
            if "job_id" in payload:
                if not started_calls or payload["job_id"] != started_calls[-1]["job_id"]:
                    return {"ok": False, "code": "NOT_FOUND", "message": "未找到"}
                return {
                    "ok": True,
                    "job": {
                        "job_id": payload["job_id"],
                        "filename": pkg_new.name,
                        "from_version": "3.2612.6",
                        "to_version": "3.2612.7",
                        "sha256": new_sha,
                        "state": "succeeded",
                        "stage": "升级完成",
                        "message": "升级完成：V3.2612.6 → V3.2612.7",
                        "started_at": "2026-12-18T00:00:00+00:00",
                        "finished_at": "2026-12-18T00:01:00+00:00",
                    },
                }
            return {"ok": True, "installed_version": "3.2612.6", "active_job": None, "items": []}
        if action == "start":
            started_calls.append(payload)
            return {
                "ok": True,
                "job": {
                    "job_id": payload["job_id"],
                    "filename": payload["filename"],
                    "from_version": "3.2612.6",
                    "to_version": "3.2612.7",
                    "sha256": payload["sha256"],
                    "state": "running",
                    "stage": "正在解包并校验发布包…",
                    "message": "",
                    "started_at": "2026-12-18T00:00:00+00:00",
                    "finished_at": None,
                },
            }
        raise AssertionError(f"unexpected action {action}")

    monkeypatch.setattr(server_upgrade, "_call_runner", fake_runner)

    # 非 sys.ops 用户被拒绝
    assert regular.get("/api/v1/admin/ops/server-release/staged").status_code == 403

    # 扫描目录返回按版本倒序的列表，低版本不可升级、高版本可升级且识别增量包
    resp = operator.get("/api/v1/admin/ops/server-release/staged")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["available"] is True
    assert body["current_version"] == "3.2612.6"
    assert [x["filename"] for x in body["items"]] == [pkg_new.name, pkg_old.name]
    assert body["items"][0]["upgradable"] is True
    assert body["items"][0]["incremental"] is True
    assert body["items"][0]["sha256"] == new_sha
    assert body["items"][1]["upgradable"] is False

    url = "/api/v1/admin/ops/server-release/upgrade"
    headers = {"X-CSRF-Token": csrf}

    # 密码错误拒绝
    bad_pw = operator.post(
        url,
        json={"filename": pkg_new.name, "sha256": new_sha, "password": "wrong-password"},
        headers=headers,
    )
    assert bad_pw.status_code == 401
    assert not started_calls

    # 摘要不符拒绝
    bad_sha = operator.post(
        url,
        json={"filename": pkg_new.name, "sha256": "0" * 64, "password": DEFAULT_PASSWORD},
        headers=headers,
    )
    assert bad_sha.status_code == 409
    assert not started_calls

    # 密码与摘要正确 -> 202 启动并可查询状态
    ok = operator.post(
        url,
        json={"filename": pkg_new.name, "sha256": new_sha, "password": DEFAULT_PASSWORD},
        headers=headers,
    )
    assert ok.status_code == 202, ok.text
    job = ok.json()
    assert job["state"] == "running"
    assert job["to_version"] == "3.2612.7"
    assert len(started_calls) == 1

    st = operator.get(f"/api/v1/admin/ops/server-release/jobs/{job['job_id']}")
    assert st.status_code == 200
    assert st.json()["state"] == "succeeded"
