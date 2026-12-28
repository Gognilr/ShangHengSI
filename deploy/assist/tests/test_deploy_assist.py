"""SI-02B 独立内网信令服务部署清单合规性测试。"""

from __future__ import annotations

from pathlib import Path

import yaml

DEPLOY_ASSIST_DIR = Path(__file__).resolve().parents[1]


def test_compose_isolates_signaling_and_disables_public_components():
    compose = yaml.safe_load((DEPLOY_ASSIST_DIR / "compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    # 只允许 gateway 和 signaling，不允许 coturn / updater / admin / web-client
    assert set(services.keys()) == {"gateway", "signaling"}
    assert "coturn" not in services
    assert "updater" not in services

    sig_env = services["signaling"]["environment"]
    assert sig_env["CROSSDESK_ICE_SERVERS"] == "[]"
    assert sig_env["CROSSDESK_ADMIN_ENABLED"] == "false"
    assert sig_env["CROSSDESK_WEB_CLIENT_ENABLED"] == "false"
    assert sig_env["CROSSDESK_PUBLIC_STATS_ENABLED"] == "false"
    assert sig_env["CROSSDESK_UPDATE_CHECK_ENABLED"] == "false"
    assert sig_env["CROSSDESK_TELEMETRY_ENABLED"] == "false"
    assert sig_env["CROSSDESK_COTURN_ENABLED"] == "false"

    # 信令服务必须在内部断外网网络上运行且不直接暴露宿主机端口
    assert "ports" not in services["signaling"]
    assert compose["networks"]["assist_internal"]["internal"] is True

    # 不得引用商衡主站数据库、密钥或卷
    raw_text = (DEPLOY_ASSIST_DIR / "compose.yml").read_text(encoding="utf-8")
    for forbidden in ("POSTGRES_", "MASTER_KEY", "aireview", "toolbox_spool"):
        assert forbidden not in raw_text


def test_caddyfile_restricts_to_managed_wss_and_blocks_admin_and_stats():
    caddyfile = (DEPLOY_ASSIST_DIR / "Caddyfile").read_text(encoding="utf-8")
    assert "auto_https disable_redirects" in caddyfile
    assert "admin off" in caddyfile
    assert "/admin" in caddyfile
    assert "/web" in caddyfile
    assert "/metrics" in caddyfile
    assert "/stats" in caddyfile
    assert "/update" in caddyfile
    assert "X-ShangHeng-Assist-Client" in caddyfile
    assert "header_up -Cookie" in caddyfile
    assert "header_up -Authorization" in caddyfile


def test_env_example_uses_only_fictional_placeholders():
    env_text = (DEPLOY_ASSIST_DIR / ".env.example").read_text(encoding="utf-8")
    assert "assist.internal.example" in env_text
    assert "172.16.11.252" not in env_text
    assert "BEGIN PRIVATE KEY" not in env_text
