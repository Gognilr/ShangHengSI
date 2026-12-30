"""SI-02B 原生组件清单、离线配置与受管协议代表性测试。"""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path

ASSIST_DIR = Path(__file__).resolve().parents[1]
if str(ASSIST_DIR) not in sys.path:
    sys.path.insert(0, str(ASSIST_DIR))

import validator  # noqa: E402


def _load_json(name: str) -> dict:
    return json.loads((ASSIST_DIR / name).read_text(encoding="utf-8"))


def test_manifest_pins_upstream_and_blocks_idle_activity(tmp_path: Path):
    manifest = _load_json("manifest.json")
    assert validator.validate_manifest(manifest) == []
    assert manifest["schema_version"] == 2
    assert manifest["enforced_capabilities"]["control_supported"]
    assert manifest["enforced_capabilities"]["default_mode"] == "view_only"
    raised = copy.deepcopy(manifest)
    raised["enforced_capabilities"]["default_mode"] = "control"
    assert validator.validate_manifest(raised)
    assert "max_session_seconds" not in manifest["timing"]
    legacy = {**manifest, "component_version": "0.1.0-si02b"}
    assert validator.validate_manifest(legacy)
    assert manifest["build_status"] == "pending_offline_build"
    assert not validator.check_runtime_availability(manifest, ASSIST_DIR / "runtime")["available"]

    # 未构建清单必须明确报 component_unavailable，不能伪造可用
    pending_manifest = copy.deepcopy(manifest)
    pending_manifest["build_status"] = "pending_offline_build"
    pending_manifest["artifacts"][0]["sha256"] = None
    pending_manifest["artifacts"][0]["status"] = "pending_offline_build"
    unavail = validator.check_runtime_availability(pending_manifest, tmp_path)
    assert unavail["available"] is False
    assert unavail["code"] == "component_unavailable"
    assert "shangheng-assist-agent.exe" in unavail["pending_sha"]


def test_runtime_config_template_and_fail_closed_checks():
    cfg = _load_json("config.template.json")
    assert validator.validate_runtime_config(cfg) == []

    # 壳按配置文件所在目录解析。再拼资源前缀会让探针成功、实际启动找不到 CA。
    prefixed = copy.deepcopy(cfg)
    prefixed["signaling"]["trusted_ca_pem_path"] = "resources/assist/enterprise-ca.crt"
    assert validator.validate_runtime_config(prefixed)
    assert cfg["signaling"]["trusted_ca_pem_path"] == "enterprise-ca.crt"
    wrong_gateway = copy.deepcopy(cfg)
    wrong_gateway["signaling"]["client_agent_header"] = "unmanaged"
    assert validator.validate_runtime_config(wrong_gateway)
    wrong_gateway["signaling"] = {**cfg["signaling"], "wss_url": "wss://10.8.0.1/other"}
    assert validator.validate_runtime_config(wrong_gateway)

    shortened = copy.deepcopy(cfg)
    shortened["signaling"]["connect_window_seconds"] = 19
    assert validator.validate_runtime_config(shortened)

    # 1. 非空 ICE 服务器必须被拒
    bad_ice = copy.deepcopy(cfg)
    bad_ice["network"]["ice_servers"] = ["stun:stun.l.google.com:19302"]
    assert any("ice_servers" in e for e in validator.validate_runtime_config(bad_ice))

    # 2. 公网 WSS 地址与关闭证书校验必须被拒
    bad_wss = copy.deepcopy(cfg)
    bad_wss["signaling"]["wss_url"] = "wss://api.crossdesk.cn/ws/signal"
    bad_wss["signaling"]["verify_tls_cert"] = False
    errs = validator.validate_runtime_config(bad_wss)
    assert any("公网地址" in e for e in errs)
    assert any("verify_tls_cert" in e for e in errs)

    # 3. 放宽公网网段或开启文件传输/剪贴板/UPnP 必须被拒
    bad_net = copy.deepcopy(cfg)
    bad_net["network"]["allowed_cidrs"] = ["0.0.0.0/0"]
    bad_net["network"]["allow_upnp"] = True
    bad_net["disabled_features"]["file_transfer"] = True
    errs = validator.validate_runtime_config(bad_net)
    assert any("allowed_cidrs" in e for e in errs)
    assert any("allow_upnp" in e for e in errs)
    assert any("file_transfer" in e for e in errs)


def test_runtime_availability_sha256_integrity(tmp_path: Path):
    manifest = copy.deepcopy(_load_json("manifest.json"))
    manifest["build_status"] = "ready"
    for item in manifest["artifacts"]:
        f = tmp_path / item["path"]
        data = f"fixture-{item['path']}".encode("utf-8")
        f.write_bytes(data)
        item["sha256"] = hashlib.sha256(data).hexdigest()
        item["status"] = "ready"

    ok = validator.check_runtime_availability(manifest, tmp_path)
    assert ok["available"] is True
    assert not validator.check_runtime_availability({**manifest, "artifacts": []}, tmp_path)["available"]
    missing = validator.check_runtime_availability(manifest, tmp_path / "empty")
    assert not missing["available"] and missing["missing"] == ["shangheng-assist-agent.exe"]

    # 安装包还登记实际配置和公开根。被移除时同样不能向主站报到可用。
    for name in ("enterprise-ca.crt", "assist-runtime-config.json"):
        fixture = tmp_path / name
        fixture.write_bytes(b"fixture")
        manifest["artifacts"].append({
            "path": name, "status": "ready", "required": True, "sha256": validator.sha256_file(fixture),
        })
    assert validator.check_runtime_availability(manifest, tmp_path)["available"]
    (tmp_path / "enterprise-ca.crt").unlink()
    assert validator.check_runtime_availability(manifest, tmp_path)["missing"] == ["enterprise-ca.crt"]
    (tmp_path / "enterprise-ca.crt").write_bytes(b"fixture")

    # 篡改任一文件字节后必须立即判定不可用
    (tmp_path / "shangheng-assist-agent.exe").write_bytes(b"tampered")
    bad = validator.check_runtime_availability(manifest, tmp_path)
    assert bad["available"] is False
    assert "shangheng-assist-agent.exe" in bad["mismatched"]


def test_protocol_secret_boundary_and_start_session_validation():
    proto = _load_json("protocol.json")
    sec = proto["secret_handling"]
    assert sec["allow_secrets_in_argv"] is False
    assert sec["allow_secrets_in_env"] is False
    assert sec["allow_secrets_in_files"] is False
    assert sec["allow_secrets_in_logs"] is False
    assert sec["allow_secrets_in_webview"] is False
    assert sec["invite_secret_channel"] == "private_stdio_and_device_heartbeat"

    allowed_cidrs = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
    valid_cmd = {
        "type": "start_session",
        "session_id": "11111111-1111-4111-8111-111111111111",
        "role": "target",
        "granted_mode": "view_only",
        "screen_id": "Display0",
        "displays": [{"screen_id": "Display0", "width": 1920, "height": 1080,
                      "scale_percent": 100, "is_primary": True}],
        "protocol": 2,
        "topology_version": "b" * 64,
        "signaling_wss_url": "wss://assist.internal.example/ws/signal",
        "trusted_ca_pem_path": "enterprise-ca.crt",
        "allowed_cidrs": allowed_cidrs,
        "local_expected_ip": "192.168.10.21",
        "peer_expected_ip": "192.168.10.5",
        "connect_deadline_unix": 1800000020,
        "status_bar_visible_confirmed": True,
        "authorization_verified": True,
        "extras": [],
    }
    assert validator.validate_start_session_command(valid_cmd, allowed_cidrs) == []

    control = {**valid_cmd, "granted_mode": "control", "extras": ["files", "clipboard"]}
    assert validator.validate_start_session_command(control, allowed_cidrs) == []
    assert validator.validate_start_session_command({**control, "authorization_verified": False}, allowed_cidrs)
    assert validator.validate_start_session_command({**control, "displays": control["displays"] * 2}, allowed_cidrs)
    assert validator.validate_start_session_command({**valid_cmd, "protocol": 1}, allowed_cidrs)
    assert validator.validate_start_session_command({**valid_cmd, "extras": ["files"]}, allowed_cidrs)

    # 员工端未确认状态条可见或对端为公网 IP 时必须拒绝
    bad_cmd = copy.deepcopy(valid_cmd)
    bad_cmd["status_bar_visible_confirmed"] = False
    bad_cmd["peer_expected_ip"] = "8.8.8.8"
    errs = validator.validate_start_session_command(bad_cmd, allowed_cidrs)
    assert any("状态条" in e for e in errs)
    assert any("peer_expected_ip" in e for e in errs)
