"""入站协议只接收路径摘要，不接收本机路径、所有者或支付状态。"""
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

MAX_FILES = 8
MAX_BYTES = 32 * 1024 * 1024
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class FileObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    # 监听器为新文件分配 UUID；同目录重命名和重投保留，复制件另分配，不用 OS 文件 ID。
    instance_id: UUID
    observed_at: AwareDatetime | None = None
    file_sha256: Digest
    directory_digest: Digest
    path_digest: Digest
    is_baseline: bool = False


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    device_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")
    files: list[FileObservation] = Field(min_length=1, max_length=MAX_FILES)


class VerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=500)
