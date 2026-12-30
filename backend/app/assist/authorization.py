"""二期申请与实际可用范围。支持清单由服务端维护，不能由终端自行放开。"""
from app.assist.schemas import CreateSessionIn, DeviceConfirmIn
from app.db.models import AssistPresence
from app.security.errors import AppError
from app.security.sessions import hash_token

COMPONENT_VERSION = "0.2.1-ra2"
ENABLED_MODES = frozenset({"view_only", "control"})
ENABLED_EXTRAS: frozenset[str] = frozenset({"clipboard", "files", "system_audio", "microphone", "display_settings"})


def compatible(device: AssistPresence) -> bool:
    caps = device.capabilities
    return bool(device.component_ready and device.component_version == COMPONENT_VERSION
                and caps and caps["protocol"] == 2 and "view_only" in caps["modes"])


def common(admin: AssistPresence, target: AssistPresence) -> dict:
    if not compatible(admin) or not compatible(target):
        raise AppError(409, "ASSIST_SCOPE_CHANGED", "请更新双方远程协助组件")
    a, t = admin.capabilities, target.capabilities
    return {
        **t,
        "modes": sorted(ENABLED_MODES.intersection(a["modes"], t["modes"])),
        "extras": sorted(ENABLED_EXTRAS.intersection(a["extras"], t["extras"])),
    }


def snapshot(body: DeviceConfirmIn | CreateSessionIn, admin: AssistPresence, target: AssistPresence) -> dict:
    # 只存说明摘要。绑定双方实例和目标当前的拓扑，不能凭旧确认改选另一屏。
    return {
        **body.model_dump(mode="json", exclude={"reason_note", "confirm_token", "instance_id"}),
        "note_digest": hash_token(body.reason_note or ""),
        "admin_instance_id": admin.instance_id,
        "target_instance_id": target.instance_id,
        "target_ip": str(target.ip),
        "capabilities": common(admin, target),
    }


def scope_of(payload: dict) -> dict:
    caps = payload["capabilities"]
    ids, mode, extras = payload["screen_ids"], payload["requested_mode"], payload["extras"]
    displays = [d for d in caps["displays"] if d["screen_id"] in ids]
    if (payload["topology_version"] != caps["topology_version"]
            or not ids or len(ids) != len(displays) or len(set(ids)) != len(ids)
            or mode not in caps["modes"]
            or len(set(extras)) != len(extras) or not set(extras) <= set(caps["extras"])
            or (mode == "view_only" and set(extras) - {"system_audio"})):
        raise AppError(409, "ASSIST_SCOPE_CHANGED", "屏幕或权限不可用，请刷新后重新申请")
    return {"displays": displays, "topology_version": caps["topology_version"], "extras": extras}
