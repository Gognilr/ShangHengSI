"""任务接口的出参（SPEC 19.3，设计 docs/design/M2.md 第三节）。"""
import uuid
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from app.parsing.model import DocxGrid

# 接口时间一律为 ISO 8601 UTC（SPEC 19.1）；数据库连接的时区设置不同也不影响输出
UtcDatetime = Annotated[datetime, AfterValidator(lambda d: d.astimezone(timezone.utc))]


class TaskPatch(BaseModel):
    """重新审核（设计 docs/design/M5.md 第七节）：至少一项；user_note 出现且为空表示清除。"""
    stance: Literal["sales", "purchase", "other"] | None = None
    source: Literal["outgoing", "incoming"] | None = None
    user_note: str | None = Field(None, max_length=500)


class TaskCreated(BaseModel):
    id: uuid.UUID


class ReparseOrigin(BaseModel):
    task_id: uuid.UUID
    material_version: int


class TaskReparsed(TaskCreated):
    material_version: int
    reparse_origin: ReparseOrigin


class TaskListItem(BaseModel):
    id: uuid.UUID
    title: str
    doc_type: str | None
    stance: str
    status: str
    high_count: int
    created_at: UtcDatetime
    original_expires_at: UtcDatetime | None
    task_expires_at: UtcDatetime | None


class TaskPage(BaseModel):
    items: list[TaskListItem]
    total: int
    page: int
    page_size: int


class TaskFileOut(BaseModel):
    id: uuid.UUID
    seq: int
    is_main: bool
    original_name: str
    ext: str
    size_bytes: int
    doc_type: str | None
    doc_type_source: str | None
    page_count: int | None
    paragraph_count: int
    table_count: int
    has_revisions: bool
    warnings: list[str]
    original_deleted_at: datetime | None = None
    storage_mode: str = 'server'
    # Only a local-retention binding needs a digest; omit the field entirely otherwise.
    sha256: str | None = Field(default=None, exclude_if=lambda value: value is None)
    temp_expires_at: datetime | None = None
    temp_last_used_at: datetime | None = None
    temp_deleted_at: datetime | None = None
    temp_available: bool = False
    annotatable: bool = False
    parse_state: str = 'parsing'
    parse_error: str | None = None


class OcrCorrection(BaseModel):
    text: str = Field(min_length=1, max_length=20000)
    expected_material_version: int = Field(ge=0)


class PreviewNode(BaseModel):
    """预览节点（设计 M3 第七节）；text 为解密后的原文，保留期清理后为 None。"""

    loc: str
    kind: str
    part: str
    text: str | None
    t_start_ms: int | None = None
    t_end_ms: int | None = None
    speaker: int | None = None
    low_conf_spans: list[list[int]] | None = None
    clause_no: str | None
    page: int | None
    bbox: list[float] | None
    sheet: str | None
    cell_ref: str | None
    ocr_conf: float | None
    ocr_corrected: bool = False
    ocr_editable: bool = False
    parent_loc: str | None


class PreviewNodes(BaseModel):
    text_available: bool
    items: list[PreviewNode]
    material_version: int
    docx_grid: DocxGrid | None = None
    docx_grid_notices: list[str] = Field(default_factory=list)


class LatestRun(BaseModel):
    id: uuid.UUID
    run_no: int
    status: str


class TaskDetail(BaseModel):
    busy: bool = False
    template_suggestion: dict | None = None
    id: uuid.UUID
    material_version: int
    reparse_origin: ReparseOrigin | None = None
    title: str
    status: str
    error_message: str | None
    stance: str
    source: str
    policy: str
    user_note: str | None
    created_at: UtcDatetime
    files: list[TaskFileOut]
    latest_run: LatestRun | None
    queue_position: int | None
    original_expires_at: UtcDatetime | None
    task_expires_at: UtcDatetime | None
