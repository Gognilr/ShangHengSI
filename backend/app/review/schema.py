"""模型输出结构（SPEC 11.3，不联网版）。

只校验结构；取值（类别、严重程度、结论、制裁等级）在 validate.py 中映射和兜底。
结构中未定义的字段一律丢弃（11.4 第 9 条）。
"""
from pydantic import BaseModel, ConfigDict, field_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


def _as_list(value):
    """模型偶尔把单个编号写成字符串，这里统一成列表；null 视为空列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return value


class RequirementResultOut(_Model):
    req_id: str
    verdict: str
    note: str | None = None
    unable_reason: object = None  # 非字符串等非法值由 validate 归为 other，不使整轮失败。


class FindingOut(_Model):
    title: str
    category: str = ""
    severity: str = ""
    req_ids: list[str] = []
    locs: list[str] = []
    quote: str | None = None
    missing: bool = False
    problem: str
    impact: str | None = None
    suggestion: str | None = None
    suggested_text: str | None = None
    basis: str | None = None
    law_refs: list[str] = []
    source: str | None = None

    @field_validator("law_refs", mode="before")
    @classmethod
    def _refs(cls, value):
        # 单个错号或模型自报的“快照”只触发来源待核，不得令整段重试或接受附带字段。
        values = _as_list(value)
        if not isinstance(values, list):
            values = [values]
        return [v if isinstance(v, str) else '' for v in values]

    @field_validator("req_ids", "locs", mode="before")
    @classmethod
    def _lists(cls, value):
        return _as_list(value)


class SanctionsOut(_Model):
    level: str = ""
    reasons: list[str] = []

    @field_validator("reasons", mode="before")
    @classmethod
    def _lists(cls, value):
        return _as_list(value)


class PriorOut(_Model):
    id: str
    status: str = ""
    note: str | None = None


class DeltaOutput(_Model):
    """增量复审的输出（V35-D-03，diff.md 4.2）：不逐条给要求结论，对上轮问题逐条判断。"""
    doc_summary: str = ""
    prior: list[PriorOut] = []
    findings: list[FindingOut] = []
    sanctions: SanctionsOut | None = None

    @field_validator("findings", "prior", mode="before")
    @classmethod
    def _none_lists(cls, value):
        return [] if value is None else value


class ModelOutput(_Model):
    doc_summary: str = ""
    requirement_results: list[RequirementResultOut]
    ok: list[str] = []
    na: list[str] = []
    findings: list[FindingOut]
    sanctions: SanctionsOut | None = None

    @field_validator("findings", mode="before")
    @classmethod
    def _none_findings(cls, value):
        return [] if value is None else value
