"""脱敏确认接口（SPEC 19.4，设计 docs/design/M2.md 第九节、docs/design/M4.md 第五节）。

修改类接口（PUT /parties、疑似遗漏决定、手动补充）与确认发送共用任务行锁，取得锁后重读状态，只在 awaiting_confirm 时允许。
返回的疑似遗漏文字和上下文是本人的原文，只用于第二步显示；日志不写任何文字，不写审计日志（Q-70 ⑥）。
"""
import uuid
from collections import Counter
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StrictBool, StrictInt
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from app.db.models import Party, RedactionItem, RedactionSuspect, Task, User
from app.db.session import get_db
from app.redaction import agent_export, engine, stats
from app.redaction.outbound import docx_story_loc
from app.security import permissions
from app.security.deps import current_user, owned_party_task, owned_readable_task, owned_redaction_task as owned_task
from app.security.errors import AppError, NotFoundError
from app.security.sessions import client_ip
from app.audit import service as audit

router = APIRouter(prefix="/tasks/{id}")


class PartyOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    role_label: str
    country: str | None
    org_type: str | None
    is_our_party: bool
    # 原文中出现的写法（长的在前），卡片显示名称与简称（V35-F-04）；只返回给本人
    surfaces: list[str] = Field(default_factory=list)


class PartyList(BaseModel):
    items: list[PartyOut]


class PartyUpdate(BaseModel):
    id: uuid.UUID
    is_our_party: StrictBool
    country: str = Field(min_length=1, max_length=50)
    org_type: str = Field(min_length=1, max_length=20)


class PartyUpdates(BaseModel):
    items: list[PartyUpdate]


class RedactionItemOut(BaseModel):
    loc: str
    char_start: int
    char_end: int
    category: str
    placeholder: str
    can_revoke: bool
    detected_by: str  # V31-U2：画布区分不确定项的默认替换（uncertain），不含原文


class SuspectView(BaseModel):
    id: int
    loc: str
    reason: str
    decision: str
    category: str | None
    text: str
    before: str
    after: str
    occurrences: int
    placeholder: str | None
    kept_by: str | None


class AutoKeptView(BaseModel):
    loc: str
    char_start: int
    char_end: int
    reason: str
    category: str
    text: str
    before: str
    after: str


class RedactionOut(BaseModel):
    summary: dict[str, int]
    suspects: list[SuspectView]
    items: list[RedactionItemOut]
    auto_kept: list[AutoKeptView] = Field(default_factory=list)


UserCategory = Literal["ORG", "PERSON", "IM", "ACCOUNT", "IDNO", "REFNO", "ADDR", "AMOUNT", "PROJECT", "CUSTOM"]


class SuspectDecision(BaseModel):
    decision: Literal["replace", "ignore", "reset"]
    category: UserCategory | Literal['NAME', 'TERM'] | None = None
    remember: StrictBool = False


class SuspectBatchDecision(BaseModel):
    ids: list[StrictInt] = Field(min_length=1, max_length=200)
    decision: Literal["ignore", "reset"]


class ManualRedaction(BaseModel):
    loc: str = Field(min_length=1, max_length=64)
    char_start: StrictInt
    char_end: StrictInt
    category: UserCategory
    remember: StrictBool = False
    block_recorded_at: str | None = None


class RevokeRedaction(BaseModel):
    loc: str = Field(min_length=1, max_length=64)
    char_start: StrictInt
    char_end: StrictInt


class KeepLeak(RevokeRedaction):
    block_recorded_at: str | None = None


class AdjustRedaction(RevokeRedaction):
    new_start: StrictInt
    new_end: StrictInt
    category: UserCategory | None = None


class PartyAlias(BaseModel):
    text: str = Field(min_length=1, max_length=100)


class OutboundOut(BaseModel):
    text: str
    note: str | None
    material_version: int


class AgentExportRequest(BaseModel):
    format: Literal["md", "txt"] = "md"
    include_locs: StrictBool = False
    include_header: StrictBool = True
    action: Literal["preview", "copy", "download"] = "preview"


class AgentExportOut(BaseModel):
    text: str
    filename: str
    chars: int
    blocked: bool
    leak_count: int
    leaks: list["LeakOut"]


class RestoreExternalRequest(BaseModel):
    text: str = Field(min_length=1, max_length=200_000)


class RestoreExternalOut(BaseModel):
    text: str
    restored_count: int
    unresolved_codes: list[str]
    date_shifted: bool


class LeakOut(BaseModel):
    loc: str
    char_start: int
    char_end: int
    category: str
    label: str
    replace_category: str | None
    keepable: bool
    before: str
    text: str
    after: str
    section: str | None = None


class LeakList(BaseModel):
    items: list[LeakOut]
    other: int  # 落不到段落的命中数（主体说明、报价汇总等附加内容）


def _party_list(db: DbSession, task: Task) -> PartyList:
    mapping = engine.load_redaction_map(db, task.id)
    surfaces = engine.party_surfaces(db, task)
    return PartyList(items=[
        PartyOut(id=p.id, code=p.code, name=mapping[p.code], role_label=p.role_label,
                 country=p.country, org_type=p.org_type, is_our_party=p.is_our_party,
                 surfaces=surfaces.get(p.code, []))
        for p in db.scalars(select(Party).where(Party.task_id == task.id).order_by(Party.code))
    ])


@router.get("/parties", response_model=PartyList)
def get_parties(task: Task = Depends(owned_party_task), db: DbSession = Depends(get_db)) -> PartyList:
    return _party_list(db, task)


def _lock_awaiting(db: DbSession, task: Task, *, party: bool = False, review_block: bool = False) -> Task:
    """与确认发送共用任务行锁，等待后重读状态，防止已开始审核时继续修改。"""
    locked = db.scalar(select(Task).where(Task.id == task.id).with_for_update()
                       .execution_options(populate_existing=True))
    if locked is None:
        raise NotFoundError("TASK_NOT_FOUND", "任务不存在")
    session_review = locked.kind == "assistant" and locked.purpose == "chat"
    if locked.status != "awaiting_confirm" and not (
        (party or review_block) and session_review and locked.status == "active"
    ):
        raise AppError(409, "TASK_STATE_CONFLICT", "当前任务状态不允许修改")
    if session_review and review_block:
        from app.assistant.service import REVIEW_BUSY, review_active
        if review_active(db, locked):
            raise AppError(409, "SESSION_BUSY", REVIEW_BUSY)
    return locked


def _input_error(exc: engine.RedactionInputError) -> AppError:
    if exc.status == 404:
        return NotFoundError(exc.code, exc.message)
    return AppError(exc.status, exc.code, exc.message)


@router.put("/parties", response_model=PartyList)
def put_parties(
    body: PartyUpdates, task: Task = Depends(owned_party_task), db: DbSession = Depends(get_db),
) -> PartyList:
    locked = _lock_awaiting(db, task, party=True)
    if not body.items and locked.kind != "assistant":
        raise AppError(422, "OUR_PARTY_REQUIRED", "必须恰好一方为我方")
    ids = [p.id for p in body.items]
    existing_ids = set(db.scalars(select(Party.id).where(Party.task_id == task.id)))
    # Q-50：PUT 提交完整列表；重复、遗漏、其他任务的 ID 统一拒绝，不透露归属。
    if len(set(ids)) != len(ids) or set(ids) != existing_ids:
        raise AppError(422, "VALIDATION_ERROR", "签约方列表不正确")
    our_count = sum(p.is_our_party for p in body.items)
    if our_count > 1 or (locked.kind != "assistant" and our_count != 1):
        raise AppError(422, "OUR_PARTY_REQUIRED", "必须恰好一方为我方")
    # Q-50：国家、类型只约束存储长度和非空，不额外增加词典枚举限制。
    if any(not p.country.strip() or not p.org_type.strip() for p in body.items):
        raise AppError(422, "VALIDATION_ERROR", "国家和类型不能为空")
    engine.apply_party_changes(db, locked, [
        engine.PartyChange(party_id=p.id, is_our_party=p.is_our_party,
                           country=p.country.strip(), org_type=p.org_type.strip())
        for p in body.items
    ])
    result = _party_list(db, locked)
    stats.operation(locked)
    db.commit()
    return result


def _redaction(db: DbSession, task: Task) -> RedactionOut:
    rows = db.scalars(select(RedactionItem).where(RedactionItem.task_id == task.id)
                      .order_by(RedactionItem.loc, RedactionItem.char_start, RedactionItem.id))
    # 旧草稿的页眉页脚标记不能再成为可操作的遮罩；已发送轮次的回执、快照仍按当时事实读取。
    visible = [r for r in rows if not docx_story_loc(r.loc)]
    return RedactionOut(
        summary=dict(Counter(r.category for r in visible)),
        suspects=[SuspectView(**v) for v in engine.suspect_views(db, task)],
        auto_kept=[AutoKeptView(**v) for v in engine.auto_kept_views(db, task)],
        items=[RedactionItemOut(loc=r.loc, char_start=r.char_start, char_end=r.char_end,
                                category=r.category, placeholder=r.placeholder, detected_by=r.detected_by,
                                can_revoke=task.status == 'awaiting_confirm' and r.category != 'AMOUNT')
               for r in visible],
    )


@router.get("/redaction", response_model=RedactionOut)
def get_redaction(task: Task = Depends(owned_readable_task), db: DbSession = Depends(get_db)) -> RedactionOut:
    return _redaction(db, task)


_MAX_ID = 2 ** 63 - 1


@router.post("/redaction/suspects/batch", response_model=RedactionOut)
def decide_suspects_batch(
    body: SuspectBatchDecision, task: Task = Depends(owned_task), user: User = Depends(current_user),
    db: DbSession = Depends(get_db),
) -> RedactionOut:
    locked = _lock_awaiting(db, task)
    ids = list(dict.fromkeys(body.ids))
    if any(sid < 1 or sid > _MAX_ID for sid in ids) or set(ids) != set(db.scalars(
        select(RedactionSuspect.id).where(RedactionSuspect.task_id == locked.id, RedactionSuspect.id.in_(ids))
    )):
        raise NotFoundError("SUSPECT_NOT_FOUND", "疑似遗漏不存在")
    try:
        for sid in ids:
            engine.decide_suspect(db, locked, sid, decision=body.decision, category=None, user_id=user.id, recompute=False)
        existing = engine._existing_parties(db, locked)
        engine._run(db, locked, engine._current_overrides(existing), existing)
    except engine.RedactionInputError as exc:
        db.rollback()
        raise _input_error(exc) from None
    # 忽略分支只更新决定；整批结束后统一刷新一次摘要和列表，不逐项重算。
    stats.operation(locked)
    result = _redaction(db, locked)
    db.commit()
    return result


@router.post("/redaction/suspects/{sid}", response_model=RedactionOut)
def decide_suspect(
    sid: str, body: SuspectDecision, request: Request, task: Task = Depends(owned_task), user: User = Depends(current_user),
    db: DbSession = Depends(get_db),
) -> RedactionOut:
    locked = _lock_awaiting(db, task)
    if body.remember:
        permissions.check(request, db, user, "redaction.words")
    suspect_id = int(sid) if sid.isascii() and sid.isdigit() and int(sid) <= _MAX_ID else None
    if suspect_id is None:
        raise NotFoundError("SUSPECT_NOT_FOUND", "疑似遗漏不存在")
    try:
        engine.decide_suspect(db, locked, suspect_id, decision=body.decision, category=body.category, user_id=user.id,
                              **({"remember": True} if body.remember else {}))
    except engine.RedactionInputError as exc:
        db.rollback()  # 不保留本次的任何修改（也释放任务行锁）
        raise _input_error(exc) from None
    stats.operation(locked)
    result = _redaction(db, locked)
    db.commit()
    return result


@router.post("/redaction/manual", response_model=RedactionOut)
def manual_redaction(
    body: ManualRedaction, request: Request, task: Task = Depends(owned_readable_task), db: DbSession = Depends(get_db),
    user: User = Depends(current_user),
) -> RedactionOut:
    from app.redaction import leaks
    if body.block_recorded_at is None:
        owned_task(str(task.id), user, db)
    if body.remember:
        permissions.check(request, db, user, "redaction.words")
    locked = _lock_awaiting(db, task, review_block=body.block_recorded_at is not None)
    try:
        if body.block_recorded_at is not None:
            items = leaks.current_items(db, locked, body.block_recorded_at, body.loc, body.char_start, body.char_end)
            if not any(item["action"] == "locate_and_replace" and item["replace_category"] == body.category
                       for item in items):
                raise engine.RedactionInputError(409, "MATERIAL_CHANGED", "拦截位置已变化，请重新复检")
        engine.add_user_term(db, locked, loc=body.loc, char_start=body.char_start, char_end=body.char_end,
                             category=body.category, **({"remember": True, "user_id": user.id} if body.remember else {}))
    except engine.RedactionInputError as exc:
        db.rollback()  # 不保留本次的任何修改（也释放任务行锁）
        raise _input_error(exc) from None
    stats.operation(locked)
    result = _redaction(db, locked)
    db.commit()
    return result


class ForgetKept(BaseModel):
    hashes: list[str] = Field(max_length=200)


@router.post("/redaction/forget-kept", status_code=204)
def forget_kept(body: ForgetKept, task: Task = Depends(owned_readable_task), user: User = Depends(current_user),
                db: DbSession = Depends(get_db)) -> None:
    """撤销“已记住”的保留词：只删本人的记忆行（V321-E-07）。"""
    from sqlalchemy import delete
    from app.db.models import KeepTerm
    db.execute(delete(KeepTerm).where(KeepTerm.user_id == user.id, KeepTerm.term_hash.in_(body.hashes)))
    db.commit()


@router.get("/redaction/outbound", response_model=OutboundOut)
def get_outbound(task: Task = Depends(owned_task), db: DbSession = Depends(get_db)) -> OutboundOut:
    return OutboundOut(text=engine.build_outbound_text(db, task), note=task.user_note_redacted,
                       material_version=task.material_version)


@router.post("/redaction/export", response_model=AgentExportOut)
def export_redacted_for_agent(
    body: AgentExportRequest, request: Request, task: Task = Depends(owned_readable_task),
    user: User = Depends(current_user), db: DbSession = Depends(get_db),
) -> AgentExportOut:
    """导出脱敏稿（供外部智能体使用）：校验导出权限、强制出口复检、复制/下载时写审计日志。"""
    permissions.check(request, db, user, "use.export")
    result = agent_export.export_for_agent(
        db, task, fmt=body.format, include_locs=body.include_locs, include_header=body.include_header
    )
    if not result.blocked and body.action in ("copy", "download"):
        audit.record(
            db, "redaction_export", user_id=user.id, target_type="task", target_id=str(task.id),
            detail={
                "format": body.format, "action": body.action,
                "include_locs": body.include_locs, "chars": result.chars,
            },
            ip=client_ip(request),
        )
        db.commit()
    return AgentExportOut(
        text=result.text,
        filename=result.filename,
        chars=result.chars,
        blocked=result.blocked,
        leak_count=result.leak_count,
        leaks=[LeakOut(**vars(x)) for x in result.leaks],
    )


@router.post("/redaction/restore", response_model=RestoreExternalOut)
def restore_external_reply(
    body: RestoreExternalRequest, request: Request, task: Task = Depends(owned_readable_task),
    user: User = Depends(current_user), db: DbSession = Depends(get_db),
) -> RestoreExternalOut:
    """用当前任务的代号对照表与日期平移记录，在本机还原外部智能体的回复文本。"""
    permissions.check(request, db, user, "use.export")
    result = agent_export.restore_external_text(db, task, body.text)
    return RestoreExternalOut(
        text=result.text,
        restored_count=result.restored_count,
        unresolved_codes=result.unresolved_codes,
        date_shifted=result.date_shifted,
    )


def _leaks(db: DbSession, task: Task) -> LeakList:
    from app.redaction import leaks
    items, other = leaks.find_leaks(db, task)
    return LeakList(items=[LeakOut(**vars(x)) for x in items], other=other)


@router.get("/redaction/leaks", response_model=LeakList)
def get_leaks(task: Task = Depends(owned_task), db: DbSession = Depends(get_db)) -> LeakList:
    """出口复检会拦下的位置与本机预览（V31-U5F-02），只返回给任务所有者。"""
    return _leaks(db, task)


@router.post("/redaction/leaks/keep", response_model=LeakList)
def keep_leak(body: KeepLeak, task: Task = Depends(owned_readable_task), user: User = Depends(current_user),
              db: DbSession = Depends(get_db)) -> LeakList:
    from app.redaction import leaks
    if body.block_recorded_at is None:
        owned_task(str(task.id), user, db)
    locked = _lock_awaiting(db, task, review_block=body.block_recorded_at is not None)
    try:
        category = leaks.keep(db, locked, loc=body.loc, char_start=body.char_start, char_end=body.char_end,
                              user_id=user.id, recorded_at=body.block_recorded_at)
    except engine.RedactionInputError as exc:
        db.rollback()
        raise _input_error(exc) from None
    audit.record(db, "redaction_keep", user_id=user.id, target_type="task", target_id=str(task.id),
                 detail={"category": category})
    result = _leaks(db, locked)
    db.commit()
    return result


@router.post("/redaction/revoke", response_model=RedactionOut)
def revoke_redaction(body: RevokeRedaction, task: Task = Depends(owned_task), user: User = Depends(current_user),
                     db: DbSession = Depends(get_db)) -> RedactionOut:
    locked = _lock_awaiting(db, task)
    try:
        category = engine.revoke_redaction(db, locked, loc=body.loc, char_start=body.char_start,
                                           char_end=body.char_end, user_id=user.id)
    except engine.RedactionInputError as exc:
        db.rollback()
        raise _input_error(exc) from None
    audit.record(db, "redaction_revoke", user_id=user.id, target_type="task", target_id=str(task.id),
                 detail={"category": category})
    stats.operation(locked)
    result = _redaction(db, locked)
    db.commit()
    return result


def _change(db: DbSession, task: Task, apply) -> RedactionOut:
    """修改脱敏的公共流程：任务行锁 → 修改并重算 → 返回最新结果；输入错误整体回滚。"""
    locked = _lock_awaiting(db, task)
    try:
        apply(locked)
    except engine.RedactionInputError as exc:
        db.rollback()
        raise _input_error(exc) from None
    stats.operation(locked)
    result = _redaction(db, locked)
    db.commit()
    return result


@router.post("/redaction/adjust", response_model=RedactionOut)
def adjust_redaction(body: AdjustRedaction, task: Task = Depends(owned_task), user: User = Depends(current_user),
                     db: DbSession = Depends(get_db)) -> RedactionOut:
    """胶囊菜单的改类别、扩大或缩小范围（V35-F-04，澄明 8.4）。"""
    return _change(db, task, lambda locked: engine.adjust_redaction(
        db, locked, loc=body.loc, char_start=body.char_start, char_end=body.char_end, new_start=body.new_start,
        new_end=body.new_end, category=body.category, user_id=user.id))


def _party(db: DbSession, task: Task, pid: str) -> Party:
    try:
        party_id = uuid.UUID(pid)
    except ValueError:
        raise NotFoundError("PARTY_NOT_FOUND", "签约方不存在") from None
    party = db.scalar(select(Party).where(Party.id == party_id, Party.task_id == task.id))
    if party is None:
        raise NotFoundError("PARTY_NOT_FOUND", "签约方不存在")
    return party


@router.post("/parties/{pid}/aliases", response_model=RedactionOut)
def add_party_alias(pid: str, body: PartyAlias, task: Task = Depends(owned_task), db: DbSession = Depends(get_db)) -> RedactionOut:
    """签约方卡片里加简称、改名称：照原文的写法登记为该方的变体，沿用同一代号（问题 15）。"""
    party = _party(db, task, pid)
    return _change(db, task, lambda locked: engine.add_party_alias(db, locked, party, body.text))


@router.post("/parties/{pid}/aliases/remove", response_model=RedactionOut)
def remove_party_alias(pid: str, body: PartyAlias, task: Task = Depends(owned_task), user: User = Depends(current_user),
                       db: DbSession = Depends(get_db)) -> RedactionOut:
    party = _party(db, task, pid)
    return _change(db, task, lambda locked: engine.remove_party_surface(db, locked, party, body.text, user.id))


@router.delete("/parties/{pid}", response_model=RedactionOut)
def remove_party(pid: str, task: Task = Depends(owned_task), user: User = Depends(current_user),
                 db: DbSession = Depends(get_db)) -> RedactionOut:
    """删掉签约方：它的全部写法都不再替换（误识别的单位）。"""
    party = _party(db, task, pid)
    result = _change(db, task, lambda locked: engine.remove_party_surface(db, locked, party, None, user.id))
    audit.record(db, "redaction_revoke", user_id=user.id, target_type="task", target_id=str(task.id),
                 detail={"category": "ORG"})
    db.commit()
    return result
