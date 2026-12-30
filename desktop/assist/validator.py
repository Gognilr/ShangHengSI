"""商衡 SI 远程协助原生组件离线清单、配置与协议校验器（SI-02B）。

只使用 Python 标准库，零外网访问。用于在离线出包前、组件装配后及单元测试中校验：
1. manifest.json 锁定上游版本与必需禁止项；
2. 离线运行时配置严格满足零外联、空 ICE、固定内网 WSS、证书校验与功能裁剪；
3. runtime 目录下二进制是否真实存在且 SHA-256 匹配（未构建时明确返回 component_unavailable，绝不伪造可用）；
4. 桌面壳发往子进程的受管协议指令符合单次授权、敏感信息不进命令行、单屏与只看约束。
"""

from __future__ import annotations

import argparse
import hashlib
import re
import ipaddress
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

PINNED_UPSTREAM_COMMITS = {
    "crossdesk": "545db6a8cc44bacee61cafe74e55b479e78885a1",
    "minirtc": "6b7ea04c2f2de679970b514b7fea739253d271d6",
    "crossdesk_server": "eb23af9d8d4a358a4befd5005108dc42de3e18a6",
}

REQUIRED_DISABLED_FEATURES = {
    "public_default_server",
    "manual_server_input",
    "standalone_login",
    "fixed_password_unattended",
    "auto_reconnect",
    "version_check",
    "auto_update",
    "external_ntp",
    "telemetry",
    "crash_report",
    "unapproved_file_transfer",
    "unapproved_clipboard_sync",
    "remote_shell_or_command",
    "unapproved_audio_capture_or_playback",
    "screen_recording",
    "upnp",
    "stun",
    "turn",
    "relay",
    "hole_punching",
    "legacy_protocol_fallback",
    "disable_local_input",
    "hide_status_bar",
}

REQUIRED_FALSE_NETWORK_FLAGS = (
    "allow_upnp",
    "allow_stun",
    "allow_turn",
    "allow_relay",
    "allow_hole_punching",
    "allow_legacy_fallback",
)

REQUIRED_TRUE_NETWORK_FLAGS = (
    "require_direct_encrypted_udp",
    "fail_closed_on_direct_error",
)

REQUIRED_FALSE_DISABLED_CONFIG_FLAGS = (
    "standalone_login",
    "unattended_access",
    "auto_reconnect",
    "file_transfer",
    "clipboard_sync",
    "remote_command",
    "audio",
    "screen_recording",
    "version_check",
    "auto_update",
    "external_ntp",
    "telemetry",
    "crash_report",
)

# 已知公网 CrossDesk / 常见第三方 STUN/TURN 域名黑名单前缀/后缀
FORBIDDEN_PUBLIC_HOST_KEYWORDS = (
    "crossdesk.cn",
    "crossdesk.io",
    "stun.l.google.com",
    "stun1.l.google.com",
    "stun.cloudflare.com",
    "global.stun.twilio.com",
    "github.com",
    "raw.githubusercontent.com",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def is_private_or_intranet_cidr(cidr_str: str) -> bool:
    try:
        net = ipaddress.ip_network(cidr_str, strict=False)
    except ValueError:
        return False
    # 必须是私有网段或 CGNAT/链路本地等非公网范围，且不允许 0.0.0.0/0 或 ::/0
    if net.prefixlen == 0:
        return False
    return net.is_private and not net.is_global


def validate_manifest(manifest: dict[str, Any]) -> list[str]:
    errors: list[str] = []

    if manifest.get("schema_version") != 2 or manifest.get("component_version") != "0.2.1-ra2":
        errors.append("请更新远程协助组件和协议")
    caps = manifest.get("enforced_capabilities")
    if (not isinstance(caps, dict) or caps.get("view_only_supported") is not True
            or caps.get("single_screen_only") is not False or caps.get("control_supported") is not True
            or caps.get("require_employee_grant") is not True or caps.get("default_mode") != "view_only"
            or caps.get("default_extras") != []):
        errors.append("必须默认仅查看、无附加权限，操作或扩展范围需员工同意")
    if manifest.get("timing") != {
        "invite_ttl_seconds": 60, "connect_window_seconds": 20,
        "heartbeat_interval_seconds": 5, "heartbeat_loss_timeout_seconds": 15,
        "idle_remind_seconds": 300, "idle_confirm_seconds": 30,
    }:
        errors.append("协助时限与二期契约不一致")

    if manifest.get("architecture") != "scheme_c_official_intranet_signaling":
        errors.append("manifest.architecture 必须固定为方案 C（scheme_c_official_intranet_signaling）")

    upstream = manifest.get("upstream")
    if not isinstance(upstream, dict):
        errors.append("manifest.upstream 缺失")
    else:
        for repo_key, expected_commit in PINNED_UPSTREAM_COMMITS.items():
            actual = (upstream.get(repo_key) or {}).get("commit")
            if actual != expected_commit:
                errors.append(
                    f"上游仓库 {repo_key} 提交不匹配：期望 {expected_commit}，实际 {actual}"
                )

    process_model = ((manifest.get("bundle_layout") or {}).get("process_model")) or {}
    if process_model.get("privilege_level") != "as_invoker_standard_user":
        errors.append("组件必须以普通用户权限运行（as_invoker_standard_user）")
    if process_model.get("install_windows_service") is not False:
        errors.append("禁止安装 Windows 系统服务")
    if process_model.get("exit_with_shell") is not True:
        errors.append("组件必须随商衡桌面壳退出")

    idle = process_model.get("idle_behavior") or {}
    for flag in ("capture_screen", "listen_network", "connect_signaling", "tray_or_standalone_ui"):
        if idle.get(flag) is not False:
            errors.append(f"待机行为 {flag} 必须为 false")

    disabled = set(manifest.get("disabled_features") or [])
    missing_disabled = sorted(REQUIRED_DISABLED_FEATURES - disabled)
    if missing_disabled:
        errors.append(f"manifest.disabled_features 缺少必需禁用项：{', '.join(missing_disabled)}")

    return errors


def validate_runtime_config(config: dict[str, Any]) -> list[str]:
    errors: list[str] = []

    if config.get("schema_version") != 2:
        errors.append("请更新协助配置")
    signaling = config.get("signaling")
    if not isinstance(signaling, dict):
        errors.append("缺少 signaling 配置段")
    else:
        wss_url = str(signaling.get("wss_url") or "").strip()
        parsed = urlparse(wss_url)
        if (parsed.scheme != "wss" or not parsed.hostname or parsed.username is not None
                or parsed.path != "/ws/signal" or parsed.params or parsed.query or parsed.fragment):
            errors.append("signaling.wss_url 必须使用受管 wss:// 网关的 /ws/signal 路径")
        else:
            host_lower = parsed.hostname.lower()
            if any(k in host_lower for k in FORBIDDEN_PUBLIC_HOST_KEYWORDS):
                errors.append(f"signaling.wss_url 禁止使用公网地址：{parsed.hostname}")
            try:
                ip_obj = ipaddress.ip_address(host_lower)
                if ip_obj.is_global:
                    errors.append(f"signaling.wss_url 禁止使用公网 IP：{parsed.hostname}")
            except ValueError:
                pass

        if signaling.get("verify_tls_cert") is not True:
            errors.append("signaling.verify_tls_cert 必须为 true，禁止关闭证书校验")
        if signaling.get("trusted_ca_pem_path") != "enterprise-ca.crt":
            errors.append("signaling.trusted_ca_pem_path 必须是配置同目录的 enterprise-ca.crt")
        if signaling.get("client_agent_header") != "ShangHeng-Assist-Managed/0.1":
            errors.append("signaling.client_agent_header 与内网网关不匹配")
        if signaling.get("allow_manual_server_override") is not False:
            errors.append("signaling.allow_manual_server_override 必须为 false")

        connect_window = signaling.get("connect_window_seconds")
        if connect_window != 20:
            errors.append("signaling.connect_window_seconds 必须为 20 秒")

    network = config.get("network")
    if not isinstance(network, dict):
        errors.append("缺少 network 配置段")
    else:
        ice_servers = network.get("ice_servers")
        if not isinstance(ice_servers, list) or len(ice_servers) != 0:
            errors.append("network.ice_servers 必须显式为空数组 []")

        cidrs = network.get("allowed_cidrs")
        if not isinstance(cidrs, list) or not cidrs:
            errors.append("network.allowed_cidrs 必须至少配置一个内网网段")
        else:
            for cidr in cidrs:
                if not isinstance(cidr, str) or not is_private_or_intranet_cidr(cidr):
                    errors.append(f"network.allowed_cidrs 包含非内网或非法网段：{cidr}")

        for flag in REQUIRED_FALSE_NETWORK_FLAGS:
            if network.get(flag) is not False:
                errors.append(f"network.{flag} 必须为 false")
        for flag in REQUIRED_TRUE_NETWORK_FLAGS:
            if network.get(flag) is not True:
                errors.append(f"network.{flag} 必须为 true")

    capture = config.get("capture_and_input")
    if not isinstance(capture, dict):
        errors.append("缺少 capture_and_input 配置段")
    else:
        for flag in (
            "require_employee_grant",
            "preserve_host_resolution",
            "downgrade_to_view_only_on_coord_mismatch",
            "stop_on_uac_secure_desktop",
            "stop_on_screen_lock",
            "stop_on_display_change",
            "clear_last_frame_on_stop",
            "never_disable_local_input",
            "never_hide_status_bar",
        ):
            if capture.get(flag) is not True:
                errors.append(f"capture_and_input.{flag} 必须为 true")
        if capture.get("single_screen_only") is not False:
            errors.append("二期按授权屏清单采集")
        if capture.get("max_stream_height") not in (720, 1080):
            errors.append("capture_and_input.max_stream_height 必须为 1080 或 720")

    disabled = config.get("disabled_features")
    if not isinstance(disabled, dict):
        errors.append("缺少 disabled_features 配置段")
    else:
        for flag in REQUIRED_FALSE_DISABLED_CONFIG_FLAGS:
            if disabled.get(flag) is not False:
                errors.append(f"disabled_features.{flag} 必须为 false")

    return errors


def check_runtime_availability(manifest: dict[str, Any], runtime_dir: Path) -> dict[str, Any]:
    """核对本地 runtime 目录的离线编译产物是否齐全且通过 SHA-256 校验。

    若尚未完成离线构建或任一必需文件缺失/校验不通过，严格返回 available=False，
    绝不以占位程序或跳过校验的方式冒充可用。
    """
    build_status = manifest.get("build_status")
    artifacts = manifest.get("artifacts") or []
    missing: list[str] = []
    mismatched: list[str] = []
    pending_sha: list[str] = []

    entry = "shangheng-assist-agent.exe"
    paths = {item.get("path") for item in artifacts}
    # 构建目录只含静态 EXE。随包清单还应覆盖实际配置和信令根证书。
    packaged = {entry, "assist-runtime-config.json", "enterprise-ca.crt"}
    layout = manifest.get("bundle_layout") or {}
    if (layout.get("entrypoint_relative_path") != entry
            or layout.get("config_relative_path") != "assist-runtime-config.json"
            or layout.get("tauri_resource_dir") != "resources/assist"
            or paths not in ({entry}, packaged) or len(paths) != len(artifacts)
            or any(item.get("required") is not True for item in artifacts)
            or (build_status == "ready" and any(item.get("status") != "ready" for item in artifacts))):
        return {"available": False, "code": "component_unavailable",
                "reason": "随包路径或受管程序登记不完整", "pending_sha": [],
                "missing": [entry], "mismatched": []}

    for item in artifacts:
        rel_path = item["path"]
        target = runtime_dir / rel_path
        expected_sha = item.get("sha256")
        if not expected_sha:
            pending_sha.append(rel_path)
            continue
        if not target.is_file():
            missing.append(rel_path)
            continue
        actual_sha = sha256_file(target)
        if actual_sha.lower() != str(expected_sha).lower():
            mismatched.append(rel_path)

    if build_status != "ready" or pending_sha:
        return {
            "available": False,
            "code": "component_unavailable",
            "reason": "原生协助组件尚未完成离线构建与 SHA-256 登记",
            "pending_sha": pending_sha,
            "missing": missing,
            "mismatched": mismatched,
        }

    if missing or mismatched:
        return {
            "available": False,
            "code": "component_unavailable",
            "reason": "原生协助组件文件缺失或完整性校验失败",
            "pending_sha": [],
            "missing": missing,
            "mismatched": mismatched,
        }

    return {
        "available": True,
        "code": "ok",
        "reason": "",
        "pending_sha": [],
        "missing": [],
        "mismatched": [],
    }


def validate_start_session_command(cmd: dict[str, Any], allowed_cidrs: list[str]) -> list[str]:
    """校验桌面壳发往受管原生组件的 start_session 载荷是否满足安全边界。"""
    errors: list[str] = []
    if cmd.get("type") != "start_session":
        errors.append("指令 type 必须为 start_session")

    required_fields = (
        "session_id",
        "role",
        "granted_mode",
        "screen_id",
        "signaling_wss_url",
        "trusted_ca_pem_path",
        "allowed_cidrs",
        "local_expected_ip",
        "peer_expected_ip",
        "connect_deadline_unix",
        "protocol", "topology_version", "status_bar_visible_confirmed", "authorization_verified", "extras", "displays",
    )
    for field in required_fields:
        if field not in cmd or cmd[field] in (None, ""):
            errors.append(f"start_session 缺少必填字段：{field}")

    if cmd.get("role") not in ("admin", "target"):
        errors.append("role 只能为 admin 或 target")
    mode, extras = cmd.get("granted_mode"), cmd.get("extras")
    allowed = ["clipboard", "files", "system_audio", "microphone", "display_settings"]
    if (mode not in ("view_only", "control") or not isinstance(extras, list)
            or any(e not in allowed or (mode == "view_only" and e != "system_audio") for e in extras)
            or len(extras) != len(set(extras))):
        errors.append("协助模式或附加授权不匹配")
    screens = cmd.get("displays")
    if (not isinstance(screens, list) or not 1 <= len(screens) <= 32
            or any(not isinstance(d, dict) or not isinstance(d.get("screen_id"), str)
                   or not re.fullmatch(r"Display(?:[0-9]|[12][0-9]|3[01])", d["screen_id"])
                   or type(d.get("is_primary")) is not bool
                   or any(type(d.get(k)) is not int or not 2 <= d[k] <= 65535
                          for k in ("width", "height", "scale_percent")) for d in screens)
            or screens[0]["screen_id"] != cmd.get("screen_id")
            or len(screens) != len({d["screen_id"] for d in screens})):
        errors.append("必须使用获准且无重复的屏幕快照")

    # 校验对端与本端预期 IP 必须落在已批准内网网段内
    networks = []
    for cidr in allowed_cidrs:
        if is_private_or_intranet_cidr(cidr):
            networks.append(ipaddress.ip_network(cidr, strict=False))

    for ip_field in ("local_expected_ip", "peer_expected_ip"):
        raw_ip = cmd.get(ip_field)
        if not raw_ip:
            continue
        try:
            ip_obj = ipaddress.ip_address(str(raw_ip))
        except ValueError:
            errors.append(f"{ip_field} 不是合法 IP：{raw_ip}")
            continue
        if ip_obj.is_global or not any(ip_obj in net for net in networks):
            errors.append(f"{ip_field} 不在允许的内网网段内：{raw_ip}")

    if cmd.get("role") == "target" and cmd.get("status_bar_visible_confirmed") is not True:
        errors.append("员工端启动采集前必须先确认状态条已显示（status_bar_visible_confirmed=true）")

    if cmd.get("protocol") != 2 or cmd.get("authorization_verified") is not True:
        errors.append("协助协议或授权不匹配")
    if not re.fullmatch(r"Display[0-9]{1,3}", str(cmd.get("screen_id"))):
        errors.append("必须使用探针的显示器标识")
    if not re.fullmatch(r"[0-9a-f]{64}", str(cmd.get("topology_version"))):
        errors.append("缺少有效拓扑版本")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="商衡 SI 远程协助组件清单与离线配置校验工具")
    base_dir = Path(__file__).resolve().parent
    parser.add_argument("--manifest", type=Path, default=base_dir / "manifest.json")
    parser.add_argument("--config", type=Path, default=base_dir / "config.template.json")
    parser.add_argument("--runtime-dir", type=Path, default=base_dir / "runtime")
    parser.add_argument(
        "--require-built",
        action="store_true",
        help="要求 runtime 目录下二进制已构建并通过 SHA-256 校验（正式出包前启用）",
    )
    args = parser.parse_args(argv)

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    config = json.loads(args.config.read_text(encoding="utf-8"))

    manifest_errors = validate_manifest(manifest)
    config_errors = validate_runtime_config(config)
    availability = check_runtime_availability(manifest, args.runtime_dir)

    result = {
        "manifest_ok": len(manifest_errors) == 0,
        "manifest_errors": manifest_errors,
        "config_ok": len(config_errors) == 0,
        "config_errors": config_errors,
        "runtime_availability": availability,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))

    if manifest_errors or config_errors:
        return 1
    if args.require_built and not availability["available"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
