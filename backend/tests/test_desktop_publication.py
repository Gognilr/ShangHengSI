import base64
import hashlib
import json
import uuid

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tests.conftest import DEFAULT_PASSWORD
from tests.review_support import env  # noqa: F401
from tests.test_ops import ops_user  # noqa: F401


def test_windows_publication_checks_password_signature_and_replay(env, ops_user, login, make_user, monkeypatch, tmp_path):
    operator, csrf = ops_user
    regular, ordinary_csrf = login(make_user("synthetic_release_reader").username)
    root = tmp_path / "published"
    root.mkdir()
    key = ec.generate_private_key(ec.SECP256R1())
    public_key = tmp_path / "public.pem"
    public_key.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    monkeypatch.setenv("DESKTOP_RELEASE_PUBLIC_KEY", str(public_key))
    monkeypatch.setenv("DESKTOP_PUBLISHED_DIR", str(root))
    legacy_manifest = tmp_path / "legacy-install.json"
    legacy_manifest.write_text('{"version":"3.9.0"}', encoding="utf-8")
    monkeypatch.setenv("DESKTOP_LEGACY_MANIFEST", str(legacy_manifest))
    assert operator.get("/api/v1/admin/ops/windows-release").json() == {"available": True, "version": "3.9.0"}
    control = "/api/v1/admin/ops/windows-release/authorize"
    native = "/api/v1/client/windows-publication"
    installer = b"MZ synthetic Windows release fixture"
    data = {"version": "9.1.3", "sha256": hashlib.sha256(installer).hexdigest(), "size": len(installer),
            "notes": "虚构更新", "password": DEFAULT_PASSWORD}
    assert regular.post(control, json=data, headers={"X-CSRF-Token": ordinary_csrf}).status_code == 403
    assert operator.post(control, json=data).status_code == 403
    assert operator.post(control, json=data | {"password": "invalid"}, headers={"X-CSRF-Token": csrf}).status_code == 401
    granted = operator.post(control, json=data, headers={"X-CSRF-Token": csrf})
    assert granted.is_success, granted.text
    headers = {"Authorization": f"Bearer {granted.json()['ticket']}"}
    plan = operator.get(native, headers=headers).json()

    def sign(content):
        return base64.b64encode(key.sign(content, ec.ECDSA(hashes.SHA256()))).decode()

    name = "ShanghengSI-9.1.3-x64-setup.exe"
    manifest = json.dumps({k: plan[k] for k in ("version", "min_server_version", "notes")} | {
        "arch": "windows-x86_64", "pub_date": None, "package": {
            "filename": name, "url": "/downloads/desktop/" + name, "size": len(installer),
            "sha256": data["sha256"], "signature": sign(installer),
        },
    }).encode()
    published = headers | {"X-Release-Manifest": base64.b64encode(manifest).decode(),
                           "X-Release-Signature": sign(manifest)}
    assert operator.post(native, headers=published, content=installer[:-1]).status_code == 422
    assert not (root / "current").exists()
    result = operator.post(native, headers=published, content=installer)
    assert result.status_code == 201, result.text
    assert (root / "installers" / name).read_bytes() == installer
    assert (root / "current" / "latest.json").read_bytes() == manifest
    assert operator.get("/api/v1/admin/ops/windows-release").json()["version"] == "9.1.3"
    assert operator.post(native, headers=published, content=installer).status_code == 409


def test_announcement_reaches_each_account_and_records_read_state(env, ops_user, login, make_user):
    sender, csrf = ops_user
    recipient, read_csrf = login(make_user("synthetic_notice_recipient").username)
    sender_url = "/api/v1/admin/ops/announcements"
    receiver_url = "/api/v1/auth/announcements/next"
    draft = {"id": str(uuid.uuid4()), "title": "合成维护通知", "message": "此通知用于隔离环境验证。"}
    assert recipient.post(sender_url, json=draft, headers={"X-CSRF-Token": read_csrf}).status_code == 403
    assert recipient.get(receiver_url).json() is None
    result = sender.post(sender_url, json=draft, headers={"X-CSRF-Token": csrf})
    assert result.status_code == 201, result.text
    notice = result.json()
    assert sender.post(sender_url, json=draft, headers={"X-CSRF-Token": csrf}).json() == notice
    assert recipient.get(receiver_url).json() == notice
    ack = f"/api/v1/auth/announcements/{notice['id']}/ack"
    assert recipient.post(ack, headers={"X-CSRF-Token": read_csrf}).status_code == 204
    assert recipient.post(ack, headers={"X-CSRF-Token": read_csrf}).status_code == 204
    assert recipient.get(receiver_url).json() is None
    assert sender.get(receiver_url).json() == notice
