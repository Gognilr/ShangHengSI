"""远程协助接口数据结构（SI-02A）。"""
import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

AssistMode = Literal["view_only", "control"]
AssistReasonCategory = Literal[
    "print_issue",
    "invoice_issue",
    "cad_issue",
    "login_issue",
    "client_config",
    "other",
]
AssistStatus = Literal["pending", "accepted", "active", "ended"]
AssistDeviceStatus = Literal["available", "busy", "locked", "component_unavailable", "offline"]
AssistDecisionType = Literal["reject", "accept"]
Extra = Literal["clipboard", "files", "system_audio", "microphone", "display_settings"]
AssistHeartbeatState = Literal["connecting", "connected"]
AssistEndReasonInput = Literal[
    "admin_cancelled",
    "target_rejected",
    "admin_ended",
    "target_ended",
    "idle_timeout",
    "screen_locked",
    "connect_failed",
    "client_exit",
]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Display(StrictInput):
    screen_id: str = Field(pattern=r"^Display[0-9]{1,3}$")
    width: int = Field(gt=0, le=65535)
    height: int = Field(gt=0, le=65535)
    scale_percent: int = Field(gt=0, le=1000)
    is_primary: StrictBool


class Capabilities(StrictInput):
    protocol: int
    topology_version: str = Field(min_length=1, max_length=64)
    displays: list[Display] = Field(min_length=1, max_length=32)
    modes: list[AssistMode] = Field(max_length=2)
    extras: list[Extra] = Field(max_length=5)

    @model_validator(mode="after")
    def check_displays(self):
        if (sum(d.is_primary for d in self.displays) != 1
                or len({d.screen_id for d in self.displays}) != len(self.displays)):
            raise ValueError("显示器信息不完整")
        return self


class Scope(StrictInput):
    topology_version: str
    displays: list[Display]
    extras: list[Extra]


class Handoff(StrictInput):
    viewer_id: str = Field(pattern=r"^C-[1-9][0-9]{8}$")
    host_id: str = Field(pattern=r"^[1-9][0-9]{8}$")
    invite_id: str = Field(min_length=1, max_length=128, repr=False)
    code: str = Field(pattern=r"^[2-9A-HJ-NP-Z]{8}$", repr=False)


class PresenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instance_id: str = Field(min_length=1, max_length=64)
    client_version: Optional[str] = Field(default=None, max_length=40)
    component_version: Optional[str] = Field(default=None, max_length=40)
    capabilities: Capabilities | None = None
    component_ready: StrictBool = False
    screen_locked: bool = False
    busy: bool = False
    wait_seconds: int = Field(default=0, ge=0, le=25)


class PendingInviteOut(BaseModel):
    session_id: uuid.UUID
    admin_user_id: uuid.UUID
    admin_username: str
    admin_display_name: str
    admin_device_name: str
    admin_ip: Optional[str] = None
    requested_mode: AssistMode
    reason_category: AssistReasonCategory
    reason_note: Optional[str] = None
    created_at: datetime
    invite_expires_at: datetime
    requested_scope: Scope


class ActiveSessionBriefOut(BaseModel):
    session_id: uuid.UUID
    role: Literal["admin", "target"]
    status: Literal["pending", "accepted", "active"]
    peer_user_id: uuid.UUID
    peer_display_name: str
    peer_device_name: str
    peer_ip: Optional[str] = None
    requested_mode: AssistMode
    granted_mode: Optional[AssistMode] = None
    screen_id: Optional[str] = None
    screen_label: Optional[str] = None
    invite_expires_at: datetime
    connect_expires_at: Optional[datetime] = None
    granted_scope: Scope | None = None
    local_ip: str | None = None


class EndedEventOut(BaseModel):
    session_id: uuid.UUID
    role: Literal["admin", "target"]
    end_reason: Optional[str] = None
    ended_at: datetime


class PresenceOut(BaseModel):
    server_time: datetime
    presence_expires_at: datetime
    next_poll_seconds: int
    pending_invite: Optional[PendingInviteOut] = None
    active_sessions: list[ActiveSessionBriefOut] = Field(default_factory=list)
    recent_ended: list[EndedEventOut] = Field(default_factory=list)


class Invitation(StrictInput):
    target_device_session_id: uuid.UUID
    requested_mode: AssistMode = "view_only"
    reason_category: AssistReasonCategory
    reason_note: str | None = Field(default=None, max_length=120)
    topology_version: str = Field(default="", max_length=64)
    screen_ids: list[str] = Field(default_factory=list, max_length=32)
    extras: list[Extra] = Field(default_factory=list, max_length=5)


class DeviceConfirmIn(Invitation):
    instance_id: str = Field(min_length=1, max_length=64)


class DeviceConfirmOut(BaseModel):
    confirm_token: str
    expires_at: datetime


class AssistDeviceOut(BaseModel):
    device_session_id: uuid.UUID
    user_id: uuid.UUID
    username: str
    display_name: str
    device_name: str
    client_version: Optional[str] = None
    component_version: Optional[str] = None
    ip: Optional[str] = None
    reported_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    assist_status: AssistDeviceStatus
    unavailable_reason: Optional[str] = None
    can_assist: bool
    is_self_device: bool
    capabilities: Capabilities | None = None


class AssistDeviceListOut(BaseModel):
    items: list[AssistDeviceOut]


class CreateSessionIn(Invitation):
    confirm_token: str = Field(min_length=16, max_length=128)


class SessionDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: AssistDecisionType
    instance_id: str = Field(min_length=1, max_length=64)


class SessionHeartbeatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instance_id: str = Field(min_length=1, max_length=64)
    state: AssistHeartbeatState = "connecting"
    downgrade_to_view_only: StrictBool = False
    revoke_extras: list[Extra] = Field(default_factory=list, max_length=5)
    status_bar_visible: StrictBool = False
    activity_age_seconds: int | None = Field(default=None, ge=0)
    viewer_id: str | None = Field(default=None, pattern=r"^C-[1-9][0-9]{8}$")
    handoff: Handoff | None = Field(default=None, repr=False)
    consumed_id: str | None = Field(default=None, max_length=128)
    screen_locked: bool = False


class SessionHeartbeatOut(BaseModel):
    session_id: uuid.UUID
    status: AssistStatus
    requested_mode: AssistMode
    granted_mode: Optional[AssistMode] = None
    screen_id: Optional[str] = None
    screen_label: Optional[str] = None
    connect_expires_at: Optional[datetime] = None
    server_time: datetime
    elapsed_seconds: int
    idle_remaining_seconds: int | None
    granted_scope: Scope | None
    viewer_id: str | None = None
    handoff: Handoff | None = Field(default=None, repr=False)
    should_stop: bool
    end_reason: Optional[str] = None
    heartbeat_interval_seconds: int
    idle_remind_seconds: int
    idle_confirm_seconds: int


class SessionEndIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Optional[AssistEndReasonInput] = None
    instance_id: Optional[str] = Field(default=None, max_length=64)


class AssistSessionOut(BaseModel):
    server_time: datetime
    requested_scope: Scope | None
    granted_scope: Scope | None
    id: uuid.UUID
    admin_user_id: uuid.UUID
    admin_username: Optional[str] = None
    admin_display_name: Optional[str] = None
    admin_device_session_id: Optional[uuid.UUID] = None
    admin_device_name: str
    admin_ip: Optional[str] = None
    target_user_id: uuid.UUID
    target_username: Optional[str] = None
    target_display_name: Optional[str] = None
    target_device_session_id: Optional[uuid.UUID] = None
    target_device_name: str
    target_ip: Optional[str] = None
    requested_mode: AssistMode
    granted_mode: Optional[AssistMode] = None
    reason_category: AssistReasonCategory
    reason_note: Optional[str] = None
    screen_id: Optional[str] = None
    screen_label: Optional[str] = None
    status: AssistStatus
    end_reason: Optional[str] = None
    ended_by: Optional[uuid.UUID] = None
    created_at: datetime
    invite_expires_at: datetime
    accepted_at: Optional[datetime] = None
    connect_expires_at: Optional[datetime] = None
    connected_at: Optional[datetime] = None
    historical_deadline: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    already_ended: bool = False


class AssistAuditPageOut(BaseModel):
    items: list[AssistSessionOut]
    total: int
    page: int
    page_size: int
