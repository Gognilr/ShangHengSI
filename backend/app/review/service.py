"""审核轮次业务逻辑：确认发送（含预检）、轮次列表与详情（还原真实名称）、修改问题处理状态
（SPEC 7.1–7.3、19.5，设计 docs/design/M2.md 第八节）。

- 数据库中的模型文字一律是代号形式；返回前端前用对照表做完整性检查与还原。
- 日志与审计只写数量、轮次号、类别等非敏感信息，不写名称、原文、金额。
- 出参模型就定义在本文件（任务文件范围内没有单独的 schemas 文件）。
"""
import json
import re
import uuid
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session as DbSession

from app.admin.settings_store import get_setting
from app.audit import service as audit
from app.db import jobs
from app.db.base import utcnow
from app.db.models import (
    CompanyRequirement,
    DocNode,
    Finding,
    Job,
    Law,
    LlmCall,
    Party,
    RedactionItem,
    RedactionSuspect,
    RequirementResult,
    RequirementVersion,
    ReviewRun,
    Task,
    TaskFile,
    User,
)
from app.laws.citations import present as present_law_check
from app.laws.conditions import ConditionCheck, compare_conditions, may_have_conditions
from app.models_api import select_model
from app.parsing.model import LOW_OCR_CONF, with_clause_no
from app.llm.gateway import describe_reasons
from app.llm import gateway, usage
from app.redaction.engine import (build_outbound, learn_confirmed_names, load_redaction_map, load_date_pairs,
                                  load_local_values, map_snapshot, run_redaction_map, run_date_pairs)
from app.redaction.recheck import recheck, recheck_context
from app.redaction.leaks import ReviewBlocked, has_material_hits, review_fingerprint, review_items, review_submission
from app.redaction.restore import check, _LOCATION
from app.review.clauses import is_first_level
from app.review.chunking import effective_limit
from app.review.coverage import describe
from app.review.validate import normalize_unable_reason
from app.review.prompt import NOTE_REQ_ID, ReviewContext, build_messages, note_requirement
from app.review.requirements import Requirement, builtin_version, load_system_template, select_builtin
from app.security import crypto
from app.security.errors import AppError
from app.tasks.schemas import UtcDatetime

NOTE_MAP_KEY = "@review_note_v1"
_SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}
_LOC_FILE_SEQ = re.compile(r"^F(\d+)-")


# ---------------------------------------------------------------- 出参


class RunCreated(BaseModel):
    id: uuid.UUID
    run_no: int
    status: str
    remembered: list[str] = []  # 本次新写入术语记忆的词的哈希，用于“已记住 n 个词”与撤销（V321-E-07）


class RunListItem(BaseModel):
    id: uuid.UUID
    run_no: int
    status: str
    queued_at: UtcDatetime
    finished_at: UtcDatetime | None
    model_name: str | None
    model_id: int | None = None
    model_label: str | None = None
    scope: str = "full"  # full / delta（V35-D-03）
    base_run_no: int | None = None
    draft_no: int | None = None  # 主文件是第几稿（不在稿次链上为 null）


class RunList(BaseModel):
    items: list[RunListItem]


class Sanctions(BaseModel):
    level: str | None
    reasons: list[str]


class RequirementResultOut(BaseModel):
    coverage_notes: list[str] = []
    req_id: str
    req_source: str
    req_text: str
    dimension: str | None
    verdict: str
    note: str | None
    unable_reason: Literal["redacted", "absent", "other"] | None = None


class MarkOut(BaseModel):
    model_config = {"from_attributes": True}
    start: int
    end: int
    kind: str


class FindingOut(BaseModel):
    id: uuid.UUID
    seq: int
    title: str
    category: str
    severity: str
    req_ids: list[str]
    locs: list[str]
    location: str | None
    missing: bool
    cite_status: str
    quote: str | None
    quote_excerpt: str | None = None
    problem: str
    impact: str | None
    suggestion: str | None
    suggested_text: str | None
    basis: str | None
    law_refs: list[dict] = []
    law_unverified: bool = False
    law_verification: dict | None = None
    # 只在已完成合同审查且有明确已发来源时，按可见快照即时投影；不落库。
    condition_checks: list[ConditionCheck] | None = None
    source: str = 'model'
    handling_status: str
    handling_note: str | None
    discussed_text: str | None = None  # 讨论修改稿（已还原），V32-B-03
    discussed_at: UtcDatetime | None = None
    discussed_message_id: int | None = None  # 讨论稿来自哪条回复，对话里据此标“已保存”（V321-E-02）
    use_discussed: bool = False  # 采纳与修订版取讨论修改稿
    shared: bool = False
    marks: dict[str, list[MarkOut]] = {}
    unresolved: int = 0
    carry: str | None = None  # 增量轮：new / persists / unchanged / resolved（V35-D-03）
    carry_note: str | None = None


class Progress(BaseModel):
    done: int
    total: int
    sent: int = 0  # 已通过出口复检并发出的分段数（V31-U5F-01）
    received: int = 0  # 已流式收到的回复字数，各段合计（V31-U5F-03）


class ReviewFlow(BaseModel):
    # 仅所选审核轮次，不含独立的会话、追问、导出或其他轮次。
    state: Literal["confirmed", "unconfirmed", "blocked", "no_record", "legacy_unknown"]
    confirmed: int
    unconfirmed: int
    blocked: int


class RunDetail(BaseModel):
    flow: ReviewFlow | None = None
    receipt: dict | None = None
    restore_stats: dict[str, int] = {}
    template: dict | None = None
    id: uuid.UUID
    task_id: uuid.UUID
    run_no: int
    status: str
    error_message: str | None
    stance: str
    source: str
    user_note: str | None
    main_doc_type: str
    model_name: str | None
    model_id: int | None = None
    model_label: str | None = None
    prompt_version: str | None
    builtin_req_version: str | None
    company_req_version: int | None
    queued_at: UtcDatetime
    started_at: UtcDatetime | None
    finished_at: UtcDatetime | None
    queue_position: int | None
    chunk_count: int
    progress: Progress | None  # 审核中时的分段进度，其他状态为 null
    coverage: dict | None  # 轮次结束后的 summary 与 notes；处理中和 blocked 为 null
    doc_summary: str | None
    doc_summary_marks: list[MarkOut] = []
    sanctions: Sanctions
    requirement_results: list[RequirementResultOut]
    findings: list[FindingOut]
    file_ids: list[str] | None = None
    scope: str = "full"
    base_run_no: int | None = None
    draft_no: int | None = None


class FindingPatch(BaseModel):
    handling_status: Literal["pending", "adopted", "ignored"] | None = None
    handling_note: str | None = Field(None, max_length=500)  # 出现且为空表示清除备注
    use_discussed: bool | None = None  # 二选一：原审核建议 / 讨论修改稿（V32-B-03）


class DraftIn(BaseModel):
    """PUT /findings/{fid}/draft：用户核对、编辑后的建议条文（真实文字），本地脱敏后存代号文本；text 为空表示删除。"""
    model_config = {"extra": "forbid"}
    text: str | None = Field(None, max_length=4000)
    message_id: int | None = Field(None, gt=0)


def chosen_text(f) -> tuple[str | None, str]:
    """采纳与导出使用的建议条文及其字段名：选了讨论修改稿且有内容时取讨论稿，否则取原审核建议。"""
    if f.use_discussed and f.discussed_text:
        return f.discussed_text, "discussed_text"
    return f.suggested_text, "suggested_text"


# ---------------------------------------------------------------- 审核上下文


def _applies(values: list, value: str) -> bool:
    return "all" in values or value in values


def company_rows(db: DbSession, *, doc_type: str | None, stance: str | None, source: str | None = None) -> list[CompanyRequirement]:
    """启用且适用的公司补充要求，按 sort、code 排序；doc_type 为 None 表示不按类型筛选。"""
    return [
        row
        for row in db.scalars(select(CompanyRequirement).where(CompanyRequirement.enabled.is_(True))
                              .order_by(CompanyRequirement.sort, CompanyRequirement.code))
        if (doc_type is None or _applies(list(row.doc_types or []), doc_type))
        and (stance is None or _applies(list(row.stances or []), stance))
        and (source is None or _applies(list(row.sources or []), source))
    ]


def collect_requirements(db: DbSession, *, doc_type: str, stance: str, source: str,
                         user_note: str | None) -> list[Requirement]:
    """发送给模型的全部审核要求：内置 → 公司补充（启用且适用）→ 本次补充说明 NOTE。"""
    reqs = select_builtin(doc_type, stance, source)
    reqs.extend(Requirement(id=row.code, source="company", dimension=None, text=row.text)
                for row in company_rows(db, doc_type=doc_type, stance=stance, source=source))
    note = note_requirement(user_note)
    if note is not None:
        reqs.append(note)
    return reqs


def build_context(db: DbSession, task: Task, *, stance: str, source: str, user_note: str | None,
                  main_doc_type: str, file_ids: list[str] | None = None, delta=None) -> ReviewContext:
    """拼出一次审核的上下文。预检（创建轮次时）和 review 处理函数用同一个函数，保证检查的就是将要发送的内容。

    file_ids 为会话审核轮次所选文件（第一个是主文件，V32-A-02）；None 表示审核任务的全部文件。
    delta 为增量复审计划（V35-D-03）：外发正文换成变化所在条款与上轮问题，分段切分点为变化条款的第一行。
    """
    from app.checks.service import local_summary
    from app.checks.ratios import section

    files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == task.id).order_by(TaskFile.seq)))
    if file_ids is None:
        attachments = [f.doc_type for f in files if not f.is_main]
        seqs = ids = None
    else:
        chosen = {str(fid) for fid in file_ids}
        eligible = {str(f.id) for f in files if not f.original_deleted_at and not f.parse_error and not f.media
                    and (task.kind != "assistant" or f.confirmed_at is not None)}
        if not chosen or len(chosen) != len(file_ids) or not chosen <= eligible:
            raise _conflict("MATERIAL_CHANGED", "本轮所选材料不可用，请重新确认")
        attachments = [f.doc_type for f in files if str(f.id) in chosen and str(f.id) != str(file_ids[0])]
        ids = [f.id for f in files if str(f.id) in chosen]
        seqs = {f.seq for f in files if str(f.id) in chosen}
    built = build_outbound(db, task, "review", file_ids=file_ids, stance=stance)
    if delta is not None:
        built.text = delta.head + "\n" + delta.body()
    return ReviewContext(
        task=task, stance=stance, source=source, user_note=user_note, main_doc_type=main_doc_type,
        attachment_types=[t for t in attachments if t],
        material_manifest=tuple((str(f.id), f.sha256, f.parser_version, f.seq) for f in files
                                if ids is None or f.id in ids),
        file_ids=tuple(ids) if ids is not None else None, file_seqs=frozenset(seqs) if seqs is not None else None,
        requirements=collect_requirements(db, doc_type=main_doc_type, stance=stance, source=source,
                                          user_note=user_note),
        company_profile=str(get_setting(db, "review.company_profile") or ""),
        outbound_text=built.text,
        local_summary=local_summary(db, task, file_ids=ids) if delta is None else "",
        ratios=section(db, task, seqs) if delta is None else "",
        boundary_locs=delta.boundaries if delta is not None else chunk_boundaries(db, task.id, seqs),
        quote_tables=built.quote_tables,
        line_sources=built.line_sources or {},
        delta=delta,
    )


def chunk_boundaries(db: DbSession, task_id: uuid.UUID, seqs: set[int] | None = None) -> set[str]:
    """分段的首选切分点（设计 docs/design/M5.md 第二节）：每个文件的第一个正文节点、标题、一级条款（clause_no 不含“.”）。"""
    rows = db.execute(
        select(DocNode.loc, DocNode.kind, DocNode.clause_no, TaskFile.seq)
        .join(TaskFile, TaskFile.id == DocNode.file_id)
        .where(DocNode.task_id == task_id, DocNode.part == "body").order_by(TaskFile.seq, DocNode.ord))
    out: set[str] = set()
    seen_files: set[int] = set()
    for loc, kind, clause_no, seq in rows:
        if seqs is not None and seq not in seqs:
            continue
        if seq not in seen_files or kind == "heading" or is_first_level(clause_no):
            out.add(loc)
        seen_files.add(seq)
    return out


# ---------------------------------------------------------------- 确认发送


def _conflict(code: str, message: str) -> AppError:
    return AppError(409, code, message)


def review_input_options(db, ctx, model_id, chunk_chars, file_ids, use_template, template, queued_at):
    """记录会在 worker 加入消息的可变来源版本。"""
    laws = None
    if get_setting(db, "laws.refs_enabled"):
        count, updated = db.execute(select(func.count(Law.id), func.max(Law.updated_at))).one()
        laws = [count, updated.isoformat() if updated else None]
    shared = []
    if use_template:
        from app.content_drafts import template_clauses
        selector = SimpleNamespace(use_shared_clauses=True, main_doc_type=ctx.main_doc_type,
                                   stance=ctx.stance, queued_at=queued_at)
        shared = [str(row.id) for row in template_clauses(db, selector)]
    return (model_id, effective_limit(chunk_chars), file_ids, use_template, bool(ctx.delta),
            template.content_hash if template is not None else None, shared, laws)


def rules_proof(ctx, messages, options, versions):
    """不在明文回执中复制企业说明，只比较确认时的内容及规则版本。"""
    empty = SimpleNamespace(real_values=(), terms=(), placeholders=(), kept=())
    reqs = [(r.id, r.source, r.dimension, r.text) for r in ctx.requirements]
    return review_fingerprint(messages, empty, reqs, ctx.stance, ctx.source, versions, options, ctx.material_manifest)


def create_run(db: DbSession, task: Task, user: User, ip: str | None, use_template: bool = True,
               model_id: int | None = None, expected_material_version: int | None = None,
               *, check_only: bool = False) -> ReviewRun | None:
    """POST /tasks/{id}/runs：前置检查 → 预检出口复检 → 建轮次 → 入队 → 任务进入 reviewing。"""
    with review_submission(db, task, check_only=check_only) as locked:
        return _create_run(db, locked, user, ip, use_template, model_id, expected_material_version, check_only)


def _create_run(db, task, user, ip, use_template, model_id, expected_material_version, check_only):
    # 不外发的任务永远不会进入 awaiting_confirm，先判断策略才能给出准确的错误码（A-04）
    if task.policy == "local_only":
        raise _conflict("LOCAL_ONLY", "该任务的外发策略为不外发，不能提交 AI 审核")
    if task.status != "awaiting_confirm":
        raise _conflict("TASK_STATE_CONFLICT", "当前状态不能提交审核")
    from app.tasks.service import check_review_preview, task_busy
    check_review_preview(db, task, expected_material_version)
    if task_busy(db, task.id):
        raise _conflict('FILES_PARSING', '还有文件正在解析，请稍候')
    if db.scalar(select(exists().where(TaskFile.task_id == task.id, TaskFile.parse_error.is_not(None)))):
        raise _conflict('FILE_PARSE_FAILED', '请先删除解析失败的文件')
    from app.redaction import engine as redaction_engine
    redaction_engine.ensure_default_replacements(db, task)
    our =db.scalar(select(func.count()).select_from(Party)
                    .where(Party.task_id == task.id, Party.is_our_party.is_(True)))
    if our != 1:
        raise _conflict("OUR_PARTY_REQUIRED", "请先确认哪一方是我方")
    main = db.scalars(select(TaskFile).where(TaskFile.task_id == task.id, TaskFile.is_main.is_(True))).first()
    if main is None or main.doc_type is None:
        raise _conflict("TASK_STATE_CONFLICT", "文件类型尚未识别，不能提交审核")

    run = _launch(db, task, user, ip, stance=task.stance, source=task.source, user_note=task.user_note_redacted,
                  main_doc_type=main.doc_type, model_id=model_id, use_template=use_template, check_only=check_only)
    if check_only:
        return None
    task.status = "reviewing"
    for file in db.scalars(select(TaskFile).where(TaskFile.task_id == task.id, TaskFile.confirmed_at.is_(None))):
        file.confirmed_at = task.last_activity_at
    return run


class SessionRunIn(BaseModel):
    """POST /assistant/sessions/{id}/runs（V32-A-02）。file_ids 不传为全部已确认文件；main_file_id 不传时取会话主文件。"""
    model_config = {"extra": "forbid"}
    stance: Literal["sales", "purchase", "other"]
    source: Literal["incoming", "outgoing"]
    model_id: int | None = Field(None, gt=0)
    user_note: str | None = Field(None, max_length=2000)
    file_ids: list[str] | None = Field(None, min_length=1, max_length=10)
    main_file_id: str | None = None
    expected_material_version: int | None = None
    use_template: bool = True
    confirm_pending: bool = False  # 同一事务里先确认待确认的文件再发起（V321-E-06）
    scope: Literal["full", "delta"] = "full"  # delta：只审变化与上轮未决问题（V35-D-03）


def session_review_active(db: DbSession, task_id: uuid.UUID) -> bool:
    """会话的“审核进行中”：存在排队或进行中的轮次（会话的 task.status 不进入 reviewing）。"""
    return bool(db.scalar(select(exists().where(ReviewRun.task_id == task_id,
                                                ReviewRun.status.in_(("queued", "running"))))))


def create_session_run(db: DbSession, task: Task, user: User, ip: str | None, body: SessionRunIn,
                       *, check_only: bool = False) -> ReviewRun | None:
    """会话发起审核：复用审核任务的预检与入队；会话状态保持 active / awaiting_confirm，不重复确认文件。"""
    with review_submission(db, task, check_only=check_only) as locked:
        return _create_session_run(db, locked, user, ip, body, check_only)


def _create_session_run(db, task, user, ip, body, check_only):
    from app.assistant import service as assistant
    from app.assistant.prompt import selected_files
    from app.db.models import AssistantMessage
    from app.redaction import engine as redaction_engine
    from app.tasks.service import check_review_preview, set_user_note, task_busy
    if task.kind != "assistant" or task.purpose != "chat":
        from app.security.errors import NotFoundError
        raise NotFoundError("TASK_NOT_FOUND", "任务不存在")
    if task.policy == "local_only":
        raise _conflict("LOCAL_ONLY", "该会话的外发策略为不外发，不能提交 AI 审核，可查看本地校验结果")
    assistant._writable(db, task)  # 原件层到期后禁止审核
    check_review_preview(db, task, body.expected_material_version)
    if task.status not in ("active", "awaiting_confirm") or task_busy(db, task.id):
        raise _conflict("FILES_PARSING" if task.status == "parsing" else "SESSION_BUSY",
                        "还有文件正在解析，请稍候" if task.status == "parsing" else "当前会话状态不能发起审核")
    if session_review_active(db, task.id):
        raise _conflict("SESSION_BUSY", "审核进行中，完成后再发起")
    if db.scalar(select(exists().where(AssistantMessage.task_id == task.id, AssistantMessage.role == "assistant",
                                       AssistantMessage.status.in_(("queued", "streaming"))))):
        raise _conflict("SESSION_BUSY", "回复生成中，完成后再发起审核")
    if body.confirm_pending and task.status == "awaiting_confirm":
        # 确认与发起同一事务：任何一步失败都整体回滚，不会留下“已确认、没发起”的半截状态
        task = assistant.confirm_files(db, task, user, ip, for_review=True)
    files = selected_files(db, task, {} if body.file_ids is None else {"file_ids": body.file_ids})
    if body.file_ids is not None and any(f.media for f in files):
        raise AppError(422, "VALIDATION_ERROR", "所选材料含不可审核的录音，请重新选择")
    files = [f for f in files if not f.media]  # 录音逐字稿不参与审核
    default_main = next((f for f in files if f.is_main), files[0] if files else None)
    if body.file_ids is None:  # 默认：每条稿次链只取最新一稿，加上不在链上的附件（V35-D-02）
        from app.review.drafts import latest_of, superseded
        old = superseded(files)
        if default_main is not None:
            default_main = latest_of(files, default_main)
        files = [f for f in files if f.id not in old]
    if not files:
        raise AppError(422, "NO_FILES", "请先加入并确认要审核的文件")
    main = next((f for f in files if str(f.id) == body.main_file_id), None) if body.main_file_id else (
        default_main if default_main in files else files[0])
    if main is None:
        raise AppError(422, "VALIDATION_ERROR", "主文件不在所选文件中")
    if main.doc_type is None:
        raise _conflict("TASK_STATE_CONFLICT", "文件类型尚未识别，不能提交审核")
    note = (body.user_note or "").strip() or None
    current = crypto.decrypt_text(task.user_note_enc) if task.user_note_enc is not None else None
    if note != current:
        # 补充说明随本轮外发：写入后按会话规则重算（代号只增），材料版本随之 +1
        set_user_note(db, task, note)
        existing = redaction_engine._existing_parties(db, task)
        redaction_engine._run(db, task, redaction_engine._current_overrides(existing)
                              if any(p.confirmed for p in existing.values()) else None, existing)
    # 立场只影响主体说明里的角色文字，不改代号；记为会话当前立场
    task.stance, task.source = body.stance, body.source
    redaction_engine.ensure_default_replacements(db, task)
    our = db.scalar(select(func.count()).select_from(Party)
                    .where(Party.task_id == task.id, Party.is_our_party.is_(True)))
    if our != 1:
        raise _conflict("OUR_PARTY_REQUIRED", "请先确认哪一方是我方")
    file_ids = [str(main.id)] + [str(f.id) for f in files if f.id != main.id]  # 第一个是主文件
    plan = None
    if body.scope == "delta":  # 增量轮只审主文件的变化（4.1），附件不重发
        from app.review import delta
        plan = delta.plan(db, task, main, stance=body.stance)
        if not plan.available:
            raise _conflict("DELTA_UNAVAILABLE", plan.reason)
        file_ids = [str(main.id)]
    run = _launch(db, task, user, ip, stance=body.stance, source=body.source, user_note=task.user_note_redacted,
                  main_doc_type=main.doc_type, model_id=body.model_id, use_template=body.use_template,
                  file_ids=file_ids, delta=plan, check_only=check_only)
    return run


def _launch(db: DbSession, task: Task, user: User, ip: str | None, *, stance: str, source: str,
            user_note: str | None, main_doc_type: str, model_id: int | None, use_template: bool,
            file_ids: list[str] | None = None, delta=None, check_only: bool = False) -> ReviewRun | None:
    """审核任务与会话共用：模型与上限 → 预检出口复检 → 记住名称 → 建轮次 → 入队（不提交，不改任务状态）。"""
    from app.redaction import engine as redaction_engine
    model = select_model(db, model_id, "review")
    use_template = use_template and delta is None
    queued_at = utcnow()

    if file_ids is None:
        files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == task.id)
                                .order_by(TaskFile.is_main.desc(), TaskFile.seq)))
        file_ids = [str(f.id) for f in files]

    def prepare(note):
        ctx = build_context(db, task, stance=stance, source=source, user_note=note,
                            main_doc_type=main_doc_type, file_ids=file_ids, delta=delta)
        rc = recheck_context(db, task.id)
        messages = build_messages(ctx)
        template = None
        if use_template:
            from app.standards.service import choose
            template = choose(db, task, main_doc_type, file_seqs=ctx.file_seqs)
        options = review_input_options(db, ctx, model.id, model.chunk_chars, file_ids, use_template, template, queued_at)
        versions = (ctx.prompt_version, builtin_version(), db.scalar(select(func.max(RequirementVersion.version))))
        return ctx, rc, messages, review_fingerprint(messages, rc, *options), template, versions, rules_proof(ctx, messages, options, versions)

    def check(ctx, rc, messages):
        if ctx.delta is not None and ctx.delta.empty:
            return []
        return recheck("\n".join(m["content"] for m in messages), real_values=rc.real_values, terms=rc.terms,
                       placeholders=rc.placeholders, kept=rc.kept, term_refs=rc.term_refs, spans=messages.spans)

    ctx, rc, messages, fingerprint, template, versions, proof = prepare(user_note)
    ready_fingerprint = fingerprint
    existing = task.outbound_block
    if existing and fingerprint in (existing["fingerprint"], existing.get("submitted_fingerprint")):
        raise ReviewBlocked(existing)
    reached = usage.cap_reached(db, user.id, "review", model.id)
    if reached:
        raise _conflict(reached, gateway.MESSAGES[reached])
    reasons = check(ctx, rc, messages)
    if has_material_hits(messages, reasons):
        # 已存结果过不了复检（如规则升级前的旧结果）：按当前规则重算一次再查（V31-U5F-02）。
        # 先查后重算，正常情况下外发全文只扫一遍（V31-U5F-03 测试机：10 万字每遍 2～4 秒）
        redaction_engine.refresh_if_blocked(db, task, already_blocked=True)
        if delta is not None:
            from app.review.delta import plan
            delta = plan(db, task, delta.file, stance=stance, base_run_id=delta.base_run.id)
            if not delta.available:
                raise _conflict("DELTA_UNAVAILABLE", delta.reason)
        user_note = task.user_note_redacted
        ctx, rc, messages, ready_fingerprint, template, versions, proof = prepare(user_note)
        if existing and ready_fingerprint in (existing["fingerprint"], existing.get("submitted_fingerprint")):
            raise ReviewBlocked(existing)
        reasons = check(ctx, rc, messages)
    if reasons:
        raise ReviewBlocked(dict(
            fingerprint=ready_fingerprint, submitted_fingerprint=fingerprint if ready_fingerprint != fingerprint else None,
            stage="submission", status="pending", delivery="not_sent",
            sent_calls=0, sent_requests=[], run_id=None,
            message=f"{gateway.MESSAGES['BLOCKED']}（{describe_reasons(reasons)}）",
            items=review_items(db, task.id, messages, reasons)))
    if check_only:
        return None
    # 9.10：预检通过后写入已记住的名称，与轮次创建同一事务；预检拦截时不写入（Q-73 ①）
    learn_confirmed_names(db, task, user.id)
    from app.redaction.keep_terms import remember
    remember(db, task, user.id)

    run_no = (db.scalar(select(func.max(ReviewRun.run_no)).where(ReviewRun.task_id == task.id)) or 0) + 1
    run = ReviewRun(
        task_id=task.id, run_no=run_no, status="queued", stance=stance, source=source,
        user_note=user_note, main_doc_type=main_doc_type,
        model_id=model.id, model_label=model.display_name, model_name=model.model_name,
        prompt_version=versions[0], builtin_req_version=versions[1], company_req_version=versions[2],
        created_by=user.id, queued_at=queued_at, receipt={**_receipt(db, task, model.display_name, file_ids), "rules_proof_v1": proof},
        file_ids=file_ids, material_version=task.material_version, use_shared_clauses=use_template and delta is None,
        scope="delta" if delta is not None else "full", base_run_id=delta.base_run.id if delta is not None else None,
        map_enc=map_snapshot(db, task.id, ctx.outbound_text + "\n" + (user_note or "")),
        outbound_fingerprint=ready_fingerprint,
    )
    from app.checks.service import local_evidence
    local_proof, rows = local_evidence(db, task, [uuid.UUID(i) for i in file_ids])
    run.local_checks_enc = crypto.encrypt_text(json.dumps(rows, ensure_ascii=False))
    run.receipt = {**run.receipt, "local_proof_v1": local_proof}
    db.add(run)
    if template is not None:
        run.template_id = template.id
        run.template_name_snapshot_enc = template.name_enc
        run.template_hash = template.content_hash
    db.flush()
    jobs.enqueue(db, "review", {"task_id": str(task.id), "run_id": str(run.id)})
    task.last_activity_at = utcnow()
    task.latest_run_id = run.id
    task.outbound_block = None
    task.error_message = None
    audit.record(db, "run_create", user_id=user.id, target_type="run", target_id=str(run.id),
                 detail={"run_no": run_no, "requirements": len(ctx.requirements), "confirm": _confirm_stats(db, task)}, ip=ip)
    return run


def _confirm_stats(db, task):
    from app.redaction.stats import finish
    return finish(db, task)


def _receipt(db, task, model_label, file_ids):
    from app.parsing.docx import WARN_COMMENTS, WARN_HEADER_FOOTER
    from app.parsing.xlsx import WARN_HIDDEN_SHEET
    from app.redaction.engine import suspect_views

    files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == task.id)))
    if file_ids is not None:
        files = [f for f in files if str(f.id) in {str(fid) for fid in file_ids}]
    locs = set(db.scalars(select(DocNode.loc).where(DocNode.task_id == task.id,
        DocNode.file_id.in_([f.id for f in files]), DocNode.part == "body")))
    locs.add("NOTE")
    protected = dict(db.execute(select(RedactionItem.category, func.count()).where(
        RedactionItem.task_id == task.id, RedactionItem.loc.in_(locs)).group_by(RedactionItem.category)).all())
    # V39Q-31 时期的 DOCX（含旧格式 Word 转换后）解析曾过滤掉未审提示。仅给本轮所选文件补计，
    # 只查分区与文件 ID，不读取正文或回写旧文件、旧回执。
    missing_warning = [f.id for f in files if f.ext in ("docx", "doc", "wps", "rtf") and WARN_HEADER_FOOTER not in (f.warnings or [])]
    legacy_sides = db.scalar(select(func.count(func.distinct(DocNode.file_id))).where(
        DocNode.task_id == task.id, DocNode.file_id.in_(missing_warning),
        DocNode.part.in_(("header", "footer")),
    )) if missing_warning else 0
    not_sent = dict(images=0, comments=0, headers_footers=legacy_sides, hidden_sheets=0)
    for file in files:
        # V31Q-57：无精确数量的旧警告按含该类内容的文件计数，不猜对象数量。
        warnings = file.warnings or []
        for key, warning in [('comments', WARN_COMMENTS), ('headers_footers', WARN_HEADER_FOOTER),
                             ('hidden_sheets', WARN_HIDDEN_SHEET)]:
            not_sent[key] += int(warning in warnings)
        for warning in warnings:
            match = re.search(r'文件中有 (\d+) 个图片或嵌入对象', warning)
            if match:
                not_sent['images'] += int(match[1])
    return dict(model=model_label, protected=protected, protected_total=sum(protected.values()),
                kept=sum(v['kept_by'] is not None for v in suspect_views(db, task, locs=locs)),
                date_shifted=load_date_pairs(db, task.id) is not None,
                ratios_sent=False, files=len(files), not_sent=not_sent,
                sent_at=None, calls=0, chars=0, rechecks=0, blocked=0, dispatches=0)


def review_flow(db: DbSession, run: ReviewRun) -> ReviewFlow:
    """只投影网关计数，不取正文。送达以成功回复为证据，发送前登记、超时和错误均不证明送达。"""
    rows = dict(db.execute(select(LlmCall.status, func.count()).where(
        LlmCall.run_id == run.id, LlmCall.task_id == run.task_id, LlmCall.user_id == run.created_by,
        LlmCall.purpose == "review").group_by(LlmCall.status)).all())
    receipt = run.receipt or {}
    confirmed = max(rows.get("sent", 0), receipt.get("calls", 0))
    blocked = max(rows.get("blocked", 0), receipt.get("blocked", 0))
    unconfirmed = max(rows.get("error", 0), receipt.get("dispatches", 0) - confirmed)
    state = ("unconfirmed" if unconfirmed else "confirmed" if confirmed else "blocked" if blocked
             else "no_record" if "dispatches" in receipt else "legacy_unknown")
    return ReviewFlow(state=state, confirmed=confirmed, unconfirmed=unconfirmed, blocked=blocked)


def sent_text(db, run, user, ip):
    from app.llm import gateway as llm_gateway
    if run.created_by != user.id:
        raise NotFoundError("RUN_NOT_FOUND", "审核记录不存在")
    rows = list(db.scalars(select(LlmCall).where(LlmCall.run_id == run.id, LlmCall.task_id == run.task_id,
                           LlmCall.user_id == run.created_by, LlmCall.purpose == 'review', LlmCall.status == 'sent')
                           .order_by(LlmCall.created_at, LlmCall.id)))
    audit.record(db, 'view_sent', user_id=user.id, target_type='run', target_id=str(run.id),
                 detail={'calls': len(rows)}, ip=ip)
    db.commit()
    decoded = [llm_gateway.read_call_request_text(row) for row in rows]
    if any(raw is None for raw in decoded):
        return {'available': False}
    items = []
    for seq, raw in enumerate(decoded, 1):
        text = '\n'.join(m['content'] for m in json.loads(raw)['messages'] if m['role'] == 'user')
        items.append(dict(seq=seq, chars=len(text), text=text))
    return items


# ---------------------------------------------------------------- 轮次列表与详情


def _run_meta(db: DbSession, task_id: uuid.UUID, runs: list[ReviewRun]) -> dict:
    """{轮次 id: (基准轮号, 主文件第几稿)}：轮次下拉“第 2 轮 · 第 2 稿 · 只审变化（对照第 1 轮）”。"""
    from app.review.drafts import chain_info
    chains = chain_info(list(db.scalars(select(TaskFile).where(TaskFile.task_id == task_id))))
    by_file = {str(k): v[0] for k, v in chains.items()}
    nos = dict(db.execute(select(ReviewRun.id, ReviewRun.run_no).where(ReviewRun.task_id == task_id)).all())
    return {r.id: (nos.get(r.base_run_id), by_file.get(str(r.file_ids[0])) if r.file_ids else None) for r in runs}


def list_runs(db: DbSession, task: Task) -> RunList:
    rows = list(db.scalars(select(ReviewRun).where(ReviewRun.task_id == task.id).order_by(ReviewRun.run_no.desc())))
    meta = _run_meta(db, task.id, rows)
    return RunList(items=[RunListItem(id=r.id, run_no=r.run_no, status=r.status, queued_at=r.queued_at,
                                      finished_at=r.finished_at, model_name=r.model_name, model_id=r.model_id, model_label=r.model_label,
                                      scope=r.scope, base_run_no=meta[r.id][0], draft_no=meta[r.id][1]) for r in rows])


def has_grouped_note(run: ReviewRun, parts: list[dict]) -> bool:
    # 增量轮的要求可能沿用基准轮，不能用本轮说明解释。
    return bool(run.user_note and run.scope == "full" and run.base_run_id is None and any(
        part.get("kind") == "group" and NOTE_REQ_ID in part.get("states", {}) for part in parts
    ))


class _View:
    """一个任务共用的代号、日期还原与文件位置上下文。"""

    def __init__(self, db: DbSession, task_id: uuid.UUID, run: ReviewRun | None = None):
        self.db = db
        self.task_id = task_id
        # 按轮次还原：用该轮创建时的对照表快照（改我方后旧轮次的 [我方] 仍指原来的一方，V36-R-03）
        self.mapping = run_redaction_map(db, run) if run is not None else load_redaction_map(db, task_id)
        self.dates = run_date_pairs(run) if run is not None else load_date_pairs(db, task_id)
        self.use_live_locals = run is None
        self.run = run
        self.request_maps = {}
        self.locals = {}
        self.shared_findings = None
        self.can_read_laws = None
        self.condition_run = (run if run is not None and run.task_id == task_id
                              and run.status == "completed" and run.main_doc_type == "contract" else None)
        self.condition_anchors: dict[str, tuple[str, str | None]] = {}
        # invented：模型写出的、合乎代号文法但对照表里没有的代号（V36-R-04，单列以便比较各模型改写代号的程度）
        self.restore_stats = dict(restored=0, marked=0, invented=0)
        query = select(TaskFile.id, TaskFile.seq, TaskFile.original_name).where(TaskFile.task_id == task_id)
        if run is not None:
            try:
                ids = [uuid.UUID(str(fid)) for fid in (run.file_ids or [])]
            except (TypeError, ValueError):
                ids = []
            query = query.where(TaskFile.id.in_(ids), TaskFile.original_deleted_at.is_(None))
        files = list(db.execute(query))
        self.file_names = {f.seq: f.original_name for f in files}
        self.location_files = [f.id for f in files]

    def text(self, value: str | None) -> str | None:
        return self.checked(value).text if value else value

    def checked(self, value: str | None, *, clause=False, loc=None, evidence=None):
        locs = {m.group().strip('[]') for m in _LOCATION.finditer(value or '')}
        if self.use_live_locals and loc and loc not in self.locals:
            self.locals[loc] = load_local_values(self.db, self.task_id, loc)
        mapping, dates = evidence if evidence is not None else (self.mapping, self.dates)
        result = check(value, mapping, clause=clause, locations=self.readable(locs), dates=dates,
                       local=self.locals.get(loc))
        self.restore_stats['restored'] += result.restored
        self.restore_stats['marked'] += len(result.marks)
        self.restore_stats['invented'] += sum(mark.kind == 'unknown' for mark in result.marks)
        return result

    @staticmethod
    def _condition_loc(f: Finding) -> str | None:
        # verified 可能来自模糊核对或第二个位置。沿用问题也不证明当前稿的同一锚点。
        if (f.seq > 0 and not f.missing and f.cite_status == "verified" and f.carry in (None, "new")
                and f.prev_finding_id is None and len(f.locs or ()) == 1 and f.quote_orig_enc and f.quote_snapshot_enc):
            return f.locs[0]
        return None

    def _load_condition_anchors(self, findings: list[Finding]) -> None:
        if self.condition_run is None:
            return
        locs = {loc for f in findings if may_have_conditions(f.law_verification)
                and (loc := self._condition_loc(f)) is not None}
        if not locs:
            return
        # 一轮一次。仅查询候选原文位置，不能为了比对唤醒临时原件或读取整份附件。
        rows = (select(DocNode.loc, DocNode.text_enc, DocNode.clause_no, DocNode.ocr_conf, DocNode.low_conf_spans)
                .join(TaskFile, TaskFile.id == DocNode.file_id).join(Task, Task.id == TaskFile.task_id)
                .where(DocNode.task_id == self.task_id, TaskFile.task_id == self.task_id, DocNode.loc.in_(locs),
                       Task.kind.in_(("review", "assistant")), Task.status.not_in(("parsing", "parse_failed")),
                       TaskFile.doc_type == "contract", TaskFile.original_deleted_at.is_(None), TaskFile.parse_error.is_(None),
                       DocNode.part == "body", DocNode.kind.in_(("paragraph", "list_item", "ocr_block")),
                       DocNode.text_enc.is_not(None)))
        if self.condition_run.file_ids is None:
            return
        if self.condition_run.file_ids is not None:
            try:
                scoped = [uuid.UUID(str(i)) for i in self.condition_run.file_ids]
            except (TypeError, ValueError):
                return  # 历史文件范围无法核对；不影响原有审查记录读取。
            rows = rows.where(TaskFile.id.in_(scoped))
        for row in self.db.execute(rows):
            if row.low_conf_spans or (row.ocr_conf is not None and row.ocr_conf < LOW_OCR_CONF):
                continue
            try:
                self.condition_anchors[row.loc] = (crypto.decrypt_text(row.text_enc), row.clause_no)
            except (crypto.DecryptionError, UnicodeDecodeError):
                # 源节点已不可读时保持现有历史视图，不把备份快照冒充当前可定位原句。
                continue

    def _condition_quote(self, f: Finding, quote: str | None, excerpt: str | None) -> str | None:
        loc = self._condition_loc(f)
        if not loc or loc not in self.condition_anchors or not excerpt:
            return None
        text, number = self.condition_anchors[loc]
        # 满足唯一正文位置、当轮整段快照一致、引用覆盖完整单节点。只输出原本可见的 quote_excerpt。
        return excerpt if quote == with_clause_no(text, number) and excerpt.strip() == text.strip() else None

    def locations(self, findings: list[Finding], *, include_pages=False) -> dict[str, str]:
        self._load_condition_anchors(findings)
        return self.readable({f.locs[0] for f in findings if f.locs}, include_pages=include_pages)

    def readable(self, locs, *, include_pages=False) -> dict[str, str]:
        """位置集合 → “原文件名 + 空格 + 可读位置”（设计 docs/design/M3.md 6.3）。

        可读位置：有 clause_no 时为 clause_no；否则 PDF、图片节点为“第 N 页”，XLSX 节点为“工作表!单元格”，
        其他为 loc。节点已被删除时只显示 loc。
        """
        if not locs:
            return {}
        rows = {r.loc: r for r in self.db.execute(
            select(DocNode.loc, DocNode.file_id, DocNode.clause_no, DocNode.page, DocNode.sheet, DocNode.cell_ref, DocNode.part)
            .where(DocNode.task_id == self.task_id, DocNode.file_id.in_(self.location_files)).order_by(DocNode.file_id, DocNode.ord))}
        parents = {}
        page_clauses = {}
        nearest = {}
        for row in rows.values():
            clause = row.clause_no or ''
            if include_pages and row.page and row.part == "body":
                key = (row.file_id, row.page)
                if clause:
                    page_clauses[key] = clause
                elif row.loc in locs and key in page_clauses:
                    parents[row.loc] = page_clauses[key]
            if re.fullmatch(r'第[^条章\n]{1,20}[条章]', clause):
                nearest[row.file_id] = clause
            elif re.fullmatch(r'[（(]?(?:\d+|[A-Za-z]|[一二三四五六七八九十百]+)[）).、]?', clause):
                parents[row.loc] = nearest.get(row.file_id)
        out = {}
        for loc in locs:
            r = rows.get(loc)
            if r is None:
                shown = loc
            elif r.part in ("header", "footer") and not r.page:
                label = "页眉" if r.part == "header" else "页脚"
                shown = f"{label} · {loc}"
            elif r.clause_no:
                shown = f'{parents[loc]} {r.clause_no}' if parents.get(loc) else r.clause_no
                if include_pages and r.page:
                    shown = f"第 {r.page} 页 · {shown}"
            elif r.sheet and r.cell_ref:
                shown = f"{r.sheet}!{r.cell_ref}"
            elif r.page:
                shown = f"第 {r.page} 页"
                if include_pages and parents.get(loc):
                    shown += f" · {parents[loc]}"
            else:
                shown = loc
            m = _LOC_FILE_SEQ.match(loc)
            name = self.file_names.get(int(m.group(1))) if m else None
            out[loc] = f"{name} {shown}" if name else shown
        return out

    def _finding_evidence(self, f):
        from app.redaction.engine import _restorable, _date_pairs
        call_id = f.restore_call_id
        if call_id is None:
            return self.mapping, self.dates
        if call_id not in self.request_maps:
            # 对增量沿用只接受同任务且沿被复制问题的祖先链提供的调用。
            run_ids = {f.run_id}
            previous = f.prev_finding_id
            seen = set()
            while previous and previous not in seen:
                seen.add(previous)
                ancestor = self.db.get(Finding, previous)
                if ancestor is None or ancestor.task_id != self.task_id or ancestor.restore_call_id != call_id:
                    break
                run_ids.add(ancestor.run_id)
                previous = ancestor.prev_finding_id
            call = self.db.scalar(select(LlmCall).where(LlmCall.id == call_id,
                LlmCall.task_id == self.task_id, LlmCall.run_id.in_(run_ids),
                LlmCall.user_id == self.run.created_by, LlmCall.purpose == "review",
                LlmCall.status == "sent", LlmCall.body_cleared_at.is_(None))) if self.run else None
            values = json.loads(crypto.decrypt_text(call.restore_enc)) if call and call.restore_enc else {}
            self.request_maps[call_id] = (_restorable(values), _date_pairs(values) if values else {})
        return self.request_maps[call_id]

    def result_checked(self, value, call_ids):
        """聚合字段只按保存的成功响应来源还原；多响应时仅采用一致值，旧字段无来源仍用已有轮快照。"""
        if call_ids is None:
            return self.checked(value)
        from app.redaction.engine import _restorable, _date_pairs
        run_ids = set()
        cursor = self.run
        while cursor is not None and cursor.task_id == self.task_id and cursor.created_by == self.run.created_by and cursor.id not in run_ids:
            run_ids.add(cursor.id)
            cursor = self.db.get(ReviewRun, cursor.base_run_id) if cursor.base_run_id else None
        maps = []
        for call_id in call_ids:
            row = self.db.scalar(select(LlmCall).where(LlmCall.id == call_id, LlmCall.run_id.in_(run_ids),
                LlmCall.task_id == self.task_id, LlmCall.user_id == self.run.created_by,
                LlmCall.purpose == "review", LlmCall.status == "sent", LlmCall.body_cleared_at.is_(None)))
            maps.append(json.loads(crypto.decrypt_text(row.restore_enc)) if row and row.restore_enc else {})
        common = {k: v for k, v in maps[0].items() if all(m.get(k) == v for m in maps)} if maps else {}
        date_maps = [_date_pairs(m) for m in maps]
        # 日期歧义按实际请求逐个判定，不从键的交集消掉歧义后误还原。
        date_values = [d or {} for d in date_maps]
        dates = ({k: v for k, v in date_values[0].items() if all(d.get(k) == v for d in date_values)}
                 if date_values else {})
        old_mapping, old_dates = self.mapping, self.dates
        self.mapping = _restorable(common)
        self.dates = dates if not maps or any(d is not None for d in date_maps) or not all(maps) else None
        try:
            return self.checked(value)
        finally:
            self.mapping, self.dates = old_mapping, old_dates

    def finding(self, f: Finding, locations: dict[str, str]) -> FindingOut:
        if self.shared_findings is None:
            from app.content_drafts import shared_sources
            self.shared_findings = shared_sources(self.db, "template", select(Finding.id).where(Finding.task_id == self.task_id))
        quote = crypto.decrypt_text(f.quote_snapshot_enc) if f.quote_snapshot_enc is not None else None
        excerpt = crypto.decrypt_text(f.quote_orig_enc) if f.quote_orig_enc is not None else None
        locs = [str(x) for x in (f.locs or [])]
        old_mapping, old_dates = self.mapping, self.dates
        self.mapping, self.dates = self._finding_evidence(f)
        try:
            checked = {key: self.checked(getattr(f, key), clause=key in ('suggested_text', 'discussed_text'),
                                         loc=locs[0] if locs else None)
                       for key in ('title', 'problem', 'impact', 'suggestion', 'suggested_text', 'basis', 'discussed_text')}
        finally:
            self.mapping, self.dates = old_mapping, old_dates
        marks = {key: list(value.marks) for key, value in checked.items() if value.marks}
        values = {key: value.text if getattr(f, key) is not None else None for key, value in checked.items()}
        if (f.law_verification or {}).get('local_refs') and self.can_read_laws is None:
            # 调用入口已限制为任务本人；补查正文仍须独立的实时查阅权限，不能从维护或导出权限推导。
            from app.security.permissions import user_permissions
            owner = self.db.scalar(select(Task.owner_id).where(Task.id == self.task_id))
            self.can_read_laws = bool(owner) and 'content.laws' in user_permissions(self.db, owner)
        law_verification = present_law_check(f, values, bool(self.can_read_laws))
        conditions = None
        if self.condition_run is not None and f.run_id == self.condition_run.id and f.seq > 0:
            conditions = compare_conditions(law_verification, f.law_refs or [], self._condition_quote(f, quote, excerpt)) or None
        return FindingOut(
            id=f.id, seq=f.seq, category=f.category, severity=f.severity,
            req_ids=[str(x) for x in (f.req_ids or [])], locs=locs,
            location=locations.get(locs[0]) if locs else None, missing=f.missing, cite_status=f.cite_status,
            quote=quote, quote_excerpt=excerpt,
            **values, marks=marks, unresolved=sum(len(v) for v in marks.values()),
            handling_status=f.handling_status, handling_note=f.handling_note, shared=f.id in self.shared_findings,
            discussed_at=f.discussed_at, discussed_message_id=f.discussed_message_id if f.discussed_text else None, use_discussed=bool(f.use_discussed and f.discussed_text),
            law_refs=f.law_refs, law_unverified=f.law_unverified,
            law_verification=law_verification, condition_checks=conditions,
            source=f.source, carry=f.carry, carry_note=self.text(f.carry_note),
        )


def _progress(run: ReviewRun) -> Progress | None:
    """处理中的进度暂存在 coverage.progress（Q-78 ③）。"""
    if run.status != "running" or not isinstance(run.coverage, dict):
        return None
    p = run.coverage.get("progress")
    if not isinstance(p, dict):
        return None
    return Progress(done=int(p.get("done", 0)), total=int(p.get("total", run.chunk_count)), sent=int(p.get("sent", 0)), received=int(p.get("received", 0)))


def _coverage(run: ReviewRun, view: _View) -> dict | None:
    if (run.status in ("queued", "running", "blocked") or not isinstance(run.coverage, dict)
            or "progress" in run.coverage):
        return None
    raw = run.coverage
    requirements = raw.get("requirements")
    if not isinstance(requirements, dict):
        return None
    total = int(requirements.get("total", 0))
    issue = int(requirements.get("issue", 0))
    ok = int(requirements.get("ok", 0))
    na = int(requirements.get("na", 0))
    unable = int(requirements.get("unable", 0))
    reasons = raw.get("unable_by_reason", {"redacted": 0, "absent": 0, "other": unable})
    # 无法判断的原因是模型输出（使用代号），与审核要求列表一样还原为真实名称后显示
    raw = {**raw, "unable": [{**item, "note": view.text(item.get("note"))} for item in raw.get("unable", [])]}
    delta = raw.get("delta") if isinstance(raw.get("delta"), dict) else None
    counts = (f"有问题 {issue} 条，未发现问题 {ok} 条，不适用 {na} 条，无法判断 {unable} 条（信息已脱敏 {reasons['redacted']}、"
              f"文件未写 {reasons['absent']}、其他 {reasons['other']}）")
    if run.status == 'failed':
        summary = f"本次计划审核 {total} 条要求，审核失败，未取得有效 AI 结论"
    elif delta:
        summary = f"增量复审沿用第 {delta['base_run_no']} 轮的逐条结论，只更新涉及变化的要求：{counts}"
    else:
        summary = f"本次按 {total} 条审核要求审核：{counts}"
    return {
        "summary": summary,
        "delta": delta and {k: delta.get(k) for k in ("base_run_no", "no", "prev_no", "changed_clauses", "unchanged_clauses",
                                                      "priors_sent", "priors_unchanged", "priors_ignored", "summary")},
        "unable_by_reason": reasons,
        "ai_instructions": int(raw.get("ai_instructions", 0)),
        "notes": describe(raw, view.file_names),
    }


def run_detail(db: DbSession, run: ReviewRun, *, include_pages=False) -> RunDetail:
    view = _View(db, run.task_id, run)
    findings = sorted(db.scalars(select(Finding).where(Finding.run_id == run.id)),
                      key=lambda f: (_SEVERITY_ORDER.get(f.severity, 3), f.seq))
    locations = view.locations(findings, include_pages=include_pages)
    results = db.scalars(select(RequirementResult).where(RequirementResult.run_id == run.id)
                         .order_by(RequirementResult.id))
    queue_position = None
    job_id = db.scalar(select(Job.id).where(Job.type == "review", Job.payload["run_id"].astext == str(run.id)))
    if job_id is not None:
        queue_position = jobs.queue_position(db, job_id)
    from app.standards.service import snapshot
    sources = (run.receipt or {}).get("result_sources_v1")
    summary = view.result_checked(run.doc_summary, sources.get("summary", []) if sources is not None else None)
    def resolved(value, call_ids):
        return view.result_checked(value, call_ids).text if value else value
    reasons = (sources or {}).get("sanctions", [])
    req_sources = (sources or {}).get("requirements", {})
    note_sources = (sources or {}).get("requirement_notes", req_sources)
    from app.review.coverage import gap_notes
    parts = (run.coverage or {}).get("request_parts", [])

    # 只有这两处是用户确认的说明正文。模型的备注、摘要和问题仍各按自己的调用还原。
    note_evidence = None
    is_grouped_note = has_grouped_note(run, parts)
    if is_grouped_note and run.map_enc:
        saved = json.loads(crypto.decrypt_text(run.map_enc)).get(NOTE_MAP_KEY)
        if saved is not None:
            note_evidence = (saved["codes"], saved["dates"])

    def note_text(value):
        if note_evidence is not None:
            return view.checked(value, evidence=note_evidence).text
        # 旧分组轮仍可用 NOTE 自己的调用，缺失时不查任务当前对照表。
        return resolved(value, req_sources.get(NOTE_REQ_ID, []) if is_grouped_note and sources is not None else None)

    def requirement_text(row):
        if (is_grouped_note and row.req_id == NOTE_REQ_ID and row.req_source == "note"
                and row.req_text == run.user_note.strip()):
            return note_text(row.req_text)
        return resolved(row.req_text, req_sources.get(row.req_id, []) if sources is not None else None)

    receipt = ({k: v for k, v in run.receipt.items()
                if k not in {"rules_proof_v1", "local_proof_v1", "result_sources_v1"}} if run.receipt else None)
    if receipt is not None and "request_parts" in (run.coverage or {}):
        from app.review.coverage import gap_count
        if not run.coverage.get("unknown_partial_origin"):
            receipt["coverage_gap_count"] = gap_count(run.coverage["request_parts"])
        else:
            receipt["coverage_scope_unknown"] = True
    detail = RunDetail(
        receipt=receipt,
        template=snapshot(db,run),
        id=run.id, task_id=run.task_id, run_no=run.run_no, status=run.status, error_message=run.error_message,
        stance=run.stance, source=run.source, user_note=note_text(run.user_note), main_doc_type=run.main_doc_type,
        model_name=run.model_name, model_id=run.model_id, model_label=run.model_label, prompt_version=run.prompt_version, builtin_req_version=run.builtin_req_version,
        company_req_version=run.company_req_version, queued_at=run.queued_at, started_at=run.started_at,
        finished_at=run.finished_at, queue_position=queue_position,
        chunk_count=run.chunk_count, progress=_progress(run), coverage=_coverage(run, view),
        doc_summary=summary.text if run.doc_summary is not None else None, doc_summary_marks=list(summary.marks),
        sanctions=Sanctions(level=run.sanctions_level,
                            reasons=[resolved(str(r), reasons[i] if i < len(reasons) else [] if sources is not None else None) or ""
                                     for i, r in enumerate(run.sanctions_reasons or [])]),
        requirement_results=[RequirementResultOut(coverage_notes=list(gap_notes(parts, r.req_id)), req_id=r.req_id, req_source=r.req_source, req_text=requirement_text(r) or "",
                                                  dimension=r.dimension, verdict=r.verdict, note=resolved(r.note, note_sources.get(r.req_id, []) if sources is not None else None),
                                                  unable_reason=normalize_unable_reason(r.verdict, r.unable_reason))
                             for r in results],
        findings=[view.finding(f, locations) for f in findings],
        file_ids=run.file_ids, scope=run.scope,
    )
    detail.base_run_no, detail.draft_no = _run_meta(db, run.task_id, [run])[run.id]
    # 临时问题只供阅读：返回不可用于写接口或讨论的独立标识，最终合并后重新生成正式问题。
    if run.status in ("queued", "running"):
        for finding, output in zip(findings, detail.findings):
            if finding.seq < 0:
                output.id = uuid.uuid5(uuid.NAMESPACE_URL, "provisional-finding:" + str(finding.id))
    detail.restore_stats = view.restore_stats
    return detail


# ---------------------------------------------------------------- 修改问题处理状态


def update_finding(db: DbSession, finding: Finding, user: User, patch: FindingPatch) -> FindingOut:
    if finding.seq < 0:
        raise AppError(409, "REVIEW_IN_PROGRESS", "审核完成后才能处理问题")
    fields = patch.model_fields_set
    if "handling_status" in fields and patch.handling_status is None:
        raise AppError(422, "VALIDATION_ERROR", "请求参数不正确")
    if not fields & {"handling_status", "handling_note", "use_discussed"}:
        raise AppError(422, "VALIDATION_ERROR", "请求参数不正确")
    if "use_discussed" in fields:
        if patch.use_discussed is None or (patch.use_discussed and not finding.discussed_text):
            raise AppError(422, "VALIDATION_ERROR", "该问题还没有讨论修改稿")
        finding.use_discussed = patch.use_discussed
    if "handling_status" in fields:
        finding.handling_status = patch.handling_status
    if "handling_note" in fields:
        note = (patch.handling_note or "").strip()
        finding.handling_note = note or None
    finding.updated_by = user.id
    finding.updated_at = utcnow()
    db.commit()
    view = _View(db, finding.task_id, db.get(ReviewRun, finding.run_id))
    return view.finding(finding, view.locations([finding]))


def save_draft(db: DbSession, finding: Finding, user: User, body: DraftIn) -> FindingOut:
    """讨论稿存为该问题的修改建议（V32-B-03）。

    用户核对后的文字是真实文字：与提问相同，按本会话对照表与识别规则在本地脱敏，新代号只增写入对照表，
    以代号文本存入 discussed_text；原 suggested_text 不变。导出时与原建议走同一条还原与 clause 校验路径。
    """
    if finding.seq < 0:
        raise AppError(409, "REVIEW_IN_PROGRESS", "审核完成后才能保存讨论稿")
    from app.assistant import service as assistant
    from app.db.models import AssistantMessage, RedactionMap
    from app.redaction import engine
    task = assistant.lock(db, db.get(Task, finding.task_id))
    if task.kind != "assistant" or task.purpose != "chat":
        from app.security.errors import NotFoundError
        raise NotFoundError("FINDING_NOT_FOUND", "问题不存在")
    assistant._writable(db, task)
    text = (body.text or "").strip()
    if not text:
        finding.discussed_text = finding.discussed_message_id = finding.discussed_at = None
        finding.use_discussed = False
    else:
        if body.message_id is not None:
            message = db.get(AssistantMessage, body.message_id)
            if (message is None or message.task_id != task.id or message.role != "assistant"
                    or message.finding_id != finding.id):
                from app.security.errors import NotFoundError
                raise NotFoundError("MESSAGE_NOT_FOUND", "消息不存在")
        db.scalar(select(RedactionMap).where(RedactionMap.task_id == task.id).with_for_update())
        result = assistant._question(db, task, text)
        if result.new_entries:
            engine.write_full_map(db, task.id, {**engine._load_full_map(db, task.id), **result.new_entries})
        finding.discussed_text = result.text
        finding.discussed_message_id = body.message_id
        finding.discussed_at = utcnow()
        finding.use_discussed = True  # 刚保存的讨论稿默认作为采纳来源，可在问题卡改回原审核建议
        if body.message_id is not None:
            view = _View(db, task.id, db.get(ReviewRun, finding.run_id))
            checked = view.checked(result.text, clause=True, loc=finding.locs[0] if finding.locs else None)
            if any(mark.kind != "variant" or checked.text[mark.start:mark.end] == mark.raw for mark in checked.marks):
                raise AppError(422, "CLAUSE_NEEDS_REVIEW", "建议条文仍有待核对的代号，请核对修改后再使用")
    finding.updated_by = user.id
    finding.updated_at = utcnow()
    task.last_activity_at = utcnow()
    db.commit()
    view = _View(db, finding.task_id, db.get(ReviewRun, finding.run_id))
    return view.finding(finding, view.locations([finding]))
