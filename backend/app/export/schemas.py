"""导出与合同修订接口的入参、出参模型。"""
import uuid
from typing import Literal

from pydantic import BaseModel, Field


class RevisionMarkOut(BaseModel):
    start: int
    end: int
    kind: str
    raw: str


class RevisionPreviewRequest(BaseModel):
    model_config = {"extra": "forbid"}
    file_seq: int = Field(..., ge=1)
    finding_ids: list[uuid.UUID] | None = None
    overrides: dict[str, str] = Field(default_factory=dict)


class RevisionPreviewItem(BaseModel):
    finding_id: uuid.UUID
    seq: int
    title: str
    severity: str
    category: str
    handling_status: str
    location: str | None = None
    loc: str | None = None
    applicable: bool
    reason_code: str | None = None
    reason_text: str | None = None
    warnings: list[str] = Field(default_factory=list)
    quote: str | None = None
    context_before: str = ""
    context_after: str = ""
    replacement: str | None = None
    text_source: Literal["discussed", "suggested", "override", "none"] = "none"
    has_marks: bool = False
    marks: list[RevisionMarkOut] = Field(default_factory=list)
    editable_for_marks: bool = False
    conflict_with: list[uuid.UUID] = Field(default_factory=list)
    default_selected: bool = False
    preview_token: str = ""


class RevisionConflict(BaseModel):
    loc: str | None = None
    finding_ids: list[uuid.UUID]
    reason: str


class RevisionPreviewResponse(BaseModel):
    run_id: uuid.UUID
    run_no: int
    file_seq: int
    file_name: str
    file_sha256: str
    output_filename: str
    items: list[RevisionPreviewItem]
    conflicts: list[RevisionConflict] = Field(default_factory=list)
    applicable_count: int
    skipped_count: int


class RevisionGenerateItem(BaseModel):
    model_config = {"extra": "forbid"}
    finding_id: uuid.UUID
    text: str | None = Field(None, max_length=8000)
    preview_token: str | None = Field(None, min_length=64, max_length=64)


class RevisionGenerateRequest(BaseModel):
    model_config = {"extra": "forbid"}
    file_seq: int = Field(..., ge=1)
    file_sha256: str = Field(..., min_length=64, max_length=64)
    skip_blocked_adoptions: bool = False
    draft_mode: Literal["clean", "tracked"] | None = None
    items: list[RevisionGenerateItem] = Field(..., min_length=1, max_length=500)
