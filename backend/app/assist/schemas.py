"""远程协助接口数据结构（SI-02A）。"""
import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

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
AssistDecisionType = Literal["reject", "view_only", "control"]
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


class PresenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instance_id: str = Field(min_length=1, max_length=64)
    client_version: Optional[str] = Field(default=None, max_length=40)
    component_version: Optional[str] = Field(default=None, max_length=40)
    component_ready: bool = True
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
    max_duration_seconds: int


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
    max_expires_at: Optional[datetime] = None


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
    active_session: Optional[ActiveSessionBriefOut] = None
    recent_ended: list[EndedEventOut] = Field(default_factory=list)


class DeviceConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instance_id: str = Field(min_length=1, max_length=64)
    target_device_session_id: uuid.UUID
    requested_mode: AssistMode = "view_only"
    reason_category: AssistReasonCategory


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


class AssistDeviceListOut(BaseModel):
    items: list[AssistDeviceOut]


class CreateSessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_device_session_id: uuid.UUID
    requested_mode: AssistMode = "view_only"
    reason_category: AssistReasonCategory
    reason_note: Optional[str] = Field(default=None, max_length=120)
    confirm_token: str = Field(min_length=16, max_length=128)


class SessionDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: AssistDecisionType
    instance_id: str = Field(min_length=1, max_length=64)
    screen_id: Optional[str] = Field(default=None, max_length=64)
    screen_label: Optional[str] = Field(default=None, max_length=120)


class SessionHeartbeatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instance_id: str = Field(min_length=1, max_length=64)
    state: AssistHeartbeatState = "connecting"
    downgrade_to_view_only: bool = False
    screen_locked: bool = False


class SessionHeartbeatOut(BaseModel):
    session_id: uuid.UUID
    status: AssistStatus
    requested_mode: AssistMode
    granted_mode: Optional[AssistMode] = None
    screen_id: Optional[str] = None
    screen_label: Optional[str] = None
    connect_expires_at: Optional[datetime] = None
    max_expires_at: Optional[datetime] = None
    remaining_seconds: int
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
    max_expires_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    already_ended: bool = False


class AssistAuditPageOut(BaseModel):
    items: list[AssistSessionOut]
    total: int
    page: int
    page_size: int
