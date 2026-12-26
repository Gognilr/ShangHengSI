"""脱敏设置：数量脱敏开关、自定义敏感词、已记住的名称（SPEC 9.10、15.4、19.7，设计 M7 第七节）。

- 词条文字加密存储（term_enc）；列表搜索时取出该 kind 的全部行解密后在内存中按规范形式匹配（Q-110）。
  解密出的文字只进响应，不写日志、不进审计。
- 修改开关、新增或删除词条只影响之后的解析与重算，已在第二步的任务不自动重算。
"""
import uuid
from datetime import datetime
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints
from sqlalchemy import select, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession, object_session

from app.admin.settings_store import get_setting, set_setting
from app.audit import service as audit
from app.db.base import utcnow
from app.db.models import KeepTerm, RedactionTerm, User
from app.db.session import get_db
from app.redaction import parties
from app.redaction.engine import term_hash
from app.redaction.recheck import recheck
from app.security import crypto
from app.security.deps import current_user
from app.security import permissions
from app.security.permissions import require
from app.security.errors import AppError, NotFoundError
from app.security.sessions import client_ip

_req = require("content.requirements")
_any = require("redaction.names", "redaction.words", "redaction.parties")
_terms = require("content.terms")
_parties = require("redaction.parties")
_words = require("redaction.words")
_names_or_words = require("redaction.names", "redaction.words")
# /terms 按种类再细分：learned 为已记住的名称，custom 为自定义敏感词
_TERM_PERM = {"learned": "redaction.names", "custom": "redaction.words"}
router = APIRouter(prefix="/admin")

PAGE_SIZE = 20


class ReviewSettings(BaseModel):
    send_ratios: StrictBool


@router.get('/settings/review', response_model=ReviewSettings, dependencies=[Depends(_words)])
def get_review_settings(db: DbSession = Depends(get_db)):
    return ReviewSettings(send_ratios=bool(get_setting(db, 'review.send_ratios')))


@router.put('/settings/review', response_model=ReviewSettings, dependencies=[Depends(_words)])
def put_review_settings(body: ReviewSettings, request: Request,
                        admin: User = Depends(current_user), db: DbSession = Depends(get_db)):
    if bool(get_setting(db, 'review.send_ratios')) != body.send_ratios:
        set_setting(db, 'review.send_ratios', body.send_ratios, admin.id)
        audit.record(db, 'setting_update', user_id=admin.id, target_type='setting', target_id='review',
                     detail={'keys': ['review.send_ratios']}, ip=client_ip(request))
        db.commit()
    return get_review_settings(db)


@router.get('/redaction/stats', dependencies=[Depends(_any)])
def redaction_stats(days: int = Query(30, ge=1, le=365), db: DbSession = Depends(get_db)) -> dict:
    from app.redaction.stats import aggregate
    return aggregate(db, days)


@router.get('/keep-terms', dependencies=[Depends(_terms)])
def list_keep_terms(q: str = Query('', max_length=100), page: int = Query(1, ge=1, le=100000),
                    db: DbSession = Depends(get_db)) -> dict:
    """只列出 2 位及以上不同用户保留的待审批共享候选与已认可共享词；单人个人保留词不进审批列表，避免泄露其他用户原文。"""
    from app.redaction import keep_terms

    groups = {}
    for row in db.scalars(select(KeepTerm).order_by(KeepTerm.created_at.desc(), KeepTerm.id)):
        group = groups.setdefault(row.term_hash, {'term_hash': row.term_hash, 'term_enc': row.term_enc,
                                  'users': set(), 'approved': False, 'hit_count': 0, 'last_hit_at': None})
        if row.user_id is None:
            group['approved'] = True
        else:
            group['users'].add(row.user_id)
        group['hit_count'] += row.hit_count
        if row.last_hit_at and (group['last_hit_at'] is None or row.last_hit_at > group['last_hit_at']):
            group['last_hit_at'] = row.last_hit_at
    items = []
    needle = parties.normalize(q)
    for group in groups.values():
        users = len(group.pop('users'))
        approved = group.pop('approved')
        if not approved and users < keep_terms.SHARED_CANDIDATE_MIN_USERS:
            continue
        term = crypto.decrypt_text(group.pop('term_enc'))
        if needle and needle not in parties.normalize(term):
            continue
        items.append({
            'term_hash': group['term_hash'],
            'term': term,
            'users': users,
            'status': '已认可' if approved else '待审批',
            'scope': keep_terms.SHARED_SCOPE_LABEL,
            'hit_count': group['hit_count'],
            'last_hit_at': group['last_hit_at'],
        })
    return {'items': items[(page - 1) * PAGE_SIZE:page * PAGE_SIZE], 'total': len(items), 'page': page, 'page_size': PAGE_SIZE}


def _shared_keep_rows(db: DbSession, digest: str) -> tuple[list[KeepTerm], bool, int]:
    """仅允许访问共享候选（>=2 人）或已认可共享词；单人个人保留词按不存在处理，避免探测他人原文。"""
    from app.redaction import keep_terms

    rows = list(db.scalars(select(KeepTerm).where(KeepTerm.term_hash == digest).order_by(KeepTerm.created_at, KeepTerm.id)))
    approved = any(r.user_id is None for r in rows)
    users = len({r.user_id for r in rows if r.user_id is not None})
    if not rows or (not approved and users < keep_terms.SHARED_CANDIDATE_MIN_USERS):
        raise NotFoundError('KEEP_TERM_NOT_FOUND', '术语不存在')
    return rows, approved, users


@router.post('/keep-terms/{term_hash}/approve', dependencies=[Depends(_terms)])
def approve_keep_term(term_hash: str, request: Request, admin: User = Depends(current_user),
                      db: DbSession = Depends(get_db)) -> dict:
    from sqlalchemy.dialects.postgresql import insert
    from app.redaction import keep_terms

    rows, _approved, _users = _shared_keep_rows(db, term_hash)
    row = rows[0]
    word = crypto.decrypt_text(row.term_enc)
    if keep_terms.is_protected(db, word):
        raise AppError(422, 'KEEP_TERM_PROTECTED', '该词受敏感词或强规则保护，不能设为共享保留')
    db.execute(insert(KeepTerm).values(id=uuid.uuid4(), term_hash=row.term_hash, term_enc=row.term_enc,
               user_id=None, approved_by=admin.id, created_at=utcnow()).on_conflict_do_nothing())
    audit.record(db, 'setting_update', user_id=admin.id, target_type='setting', target_id='keep_terms',
                 detail={'op': 'approve', 'count': 1}, ip=client_ip(request))
    db.commit()
    return {'approved': True, 'status': '已认可', 'scope': keep_terms.SHARED_SCOPE_LABEL}


@router.post('/keep-terms/{term_hash}/revoke', dependencies=[Depends(_terms)])
def revoke_keep_term(term_hash: str, request: Request, admin: User = Depends(current_user),
                     db: DbSession = Depends(get_db)) -> dict:
    """撤销共享审批：仅删除共享行（user_id IS NULL），新任务立即恢复默认遮盖，不影响个人保留。"""
    _rows, approved, _users = _shared_keep_rows(db, term_hash)
    if not approved:
        raise NotFoundError('KEEP_TERM_NOT_FOUND', '共享审批不存在')
    count = db.execute(delete(KeepTerm).where(KeepTerm.term_hash == term_hash, KeepTerm.user_id.is_(None))).rowcount
    audit.record(db, 'setting_update', user_id=admin.id, target_type='setting', target_id='keep_terms',
                 detail={'op': 'revoke', 'count': count}, ip=client_ip(request))
    db.commit()
    return {'approved': False, 'status': '待审批'}


@router.delete('/keep-terms/{term_hash}', status_code=204, dependencies=[Depends(_terms)])
def delete_keep_term(term_hash: str, request: Request, admin: User = Depends(current_user),
                     db: DbSession = Depends(get_db)) -> Response:
    _shared_keep_rows(db, term_hash)
    count = db.execute(delete(KeepTerm).where(KeepTerm.term_hash == term_hash)).rowcount
    audit.record(db, 'setting_update', user_id=admin.id, target_type='setting', target_id='keep_terms',
                 detail={'op': 'delete', 'count': count}, ip=client_ip(request))
    db.commit()
    return Response(status_code=204)


class MaskQuantity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mask_quantity: bool
    date_shift: StrictBool | None = None


class TermRow(BaseModel):
    id: uuid.UUID
    kind: str
    term: str
    category: str
    alias_of: str | None = None
    is_our_party: bool
    enabled: bool
    hit_count: int
    last_hit_at: Optional[datetime]
    created_by_name: Optional[str]
    created_at: datetime


class TermPage(BaseModel):
    items: list[TermRow]
    total: int
    page: int
    page_size: int


class TermIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    term: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]


class TermPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class OurPartyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]


@router.get("/our-parties", dependencies=[Depends(_parties)])
def list_our_parties(db: DbSession = Depends(get_db)) -> dict:
    rows = db.execute(select(RedactionTerm, User.display_name).outerjoin(User, User.id == RedactionTerm.created_by)
                      .where(RedactionTerm.kind == "learned", RedactionTerm.is_company_our_party.is_(True))
                      .order_by(RedactionTerm.created_at.desc(), RedactionTerm.id)).all()
    return {"items": [_row(t, name) for t, name in rows]}


@router.post("/our-parties", response_model=TermRow, status_code=201, dependencies=[Depends(_parties)])
def create_our_party(body: OurPartyIn, request: Request, admin: User = Depends(current_user),
                     db: DbSession = Depends(get_db)) -> TermRow:
    from app.review.prompt import fixed_prompt_text
    if any(r.category == "MAP" for r in recheck(fixed_prompt_text(db), real_values=[body.name], terms=[])):
        raise AppError(422, "TERM_IN_PROMPT", "该名称在审核提示中也会出现，请填写具体的公司名称")
    digest = term_hash(body.name)
    row = db.scalar(select(RedactionTerm).where(RedactionTerm.kind == "learned", RedactionTerm.term_hash == digest).with_for_update())
    if row is None:
        row = RedactionTerm(kind="learned", category="ORG", term_hash=digest, term_enc=crypto.encrypt_text(body.name),
                            is_company_our_party=True, enabled=True, hit_count=0, created_by=admin.id, created_at=utcnow())
        db.add(row)
    else:
        row.category, row.is_company_our_party, row.enabled = "ORG", True, True
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise AppError(409, "TERM_EXISTS", "该名称已存在，请刷新后重试") from None
    _audit(db, admin, request, row, op="our_party")
    db.commit()
    return _row(row, admin.display_name)


@router.delete("/our-parties/{tid}", status_code=204, dependencies=[Depends(_parties)])
def delete_our_party(tid: str, request: Request, admin: User = Depends(current_user),
                     db: DbSession = Depends(get_db)) -> Response:
    row = _load(db, tid)
    if row.kind != "learned" or not row.is_company_our_party:
        raise NotFoundError("TERM_NOT_FOUND", "我方主体不存在")
    _audit(db, admin, request, row, op="delete")
    row.is_company_our_party = False
    db.commit()
    return Response(status_code=204)


def _row(t: RedactionTerm, name: Optional[str]) -> TermRow:
    db = object_session(t)
    primary = db.scalar(select(RedactionTerm.term_enc).where(RedactionTerm.kind == 'learned',
                        RedactionTerm.term_hash == t.alias_of)) if db is not None and t.alias_of else None
    return TermRow(
        id=t.id, kind=t.kind, term=crypto.decrypt_text(t.term_enc), category=t.category,
        is_our_party=t.is_company_our_party, enabled=t.enabled, hit_count=t.hit_count, last_hit_at=t.last_hit_at,
        created_by_name=name, created_at=t.created_at, alias_of=crypto.decrypt_text(primary) if primary else None,
    )


def _load(db: DbSession, tid: str) -> RedactionTerm:
    try:
        key = uuid.UUID(tid)
    except ValueError:
        raise NotFoundError("TERM_NOT_FOUND", "词条不存在") from None
    row = db.get(RedactionTerm, key)
    if row is None:
        raise NotFoundError("TERM_NOT_FOUND", "词条不存在")
    return row


def _audit(db: DbSession, admin: User, request: Request, term: RedactionTerm, **detail) -> None:
    audit.record(db, "setting_update", user_id=admin.id, target_type="term", target_id=str(term.id),
                 detail={"kind": term.kind, **detail}, ip=client_ip(request))


@router.get("/settings/redaction", response_model=MaskQuantity, dependencies=[Depends(_words)])
def get_redaction(db: DbSession = Depends(get_db)) -> MaskQuantity:
    return MaskQuantity(mask_quantity=bool(get_setting(db, "redaction.mask_quantity")),
                        date_shift=bool(get_setting(db, 'redaction.date_shift')))


@router.put("/settings/redaction", response_model=MaskQuantity, dependencies=[Depends(_words)])
def put_redaction(
    body: MaskQuantity, request: Request, admin: User = Depends(current_user), db: DbSession = Depends(get_db)
) -> MaskQuantity:
    changed = []
    for key, value in (('redaction.mask_quantity', body.mask_quantity),
                       ('redaction.date_shift', body.date_shift)):
        if value is not None and bool(get_setting(db, key)) != value:
            set_setting(db, key, value, admin.id)
            changed.append(key)
    if changed:
        audit.record(db, "setting_update", user_id=admin.id, target_type="setting", target_id="redaction",
                     detail={"keys": changed}, ip=client_ip(request))
        db.commit()
    return get_redaction(db)


@router.get("/terms", response_model=TermPage, dependencies=[Depends(_names_or_words)])
def list_terms(
    kind: Literal["learned", "custom"],
    request: Request,
    q: str = Query("", max_length=100),
    page: int = Query(1, ge=1, le=100000),
    admin: User = Depends(current_user),
    db: DbSession = Depends(get_db),
) -> TermPage:
    permissions.check(request, db, admin, _TERM_PERM[kind])
    rows = db.execute(
        select(RedactionTerm, User.display_name)
        .outerjoin(User, User.id == RedactionTerm.created_by)
        .where(RedactionTerm.kind == kind)
        .order_by(RedactionTerm.created_at.desc(), RedactionTerm.id)
    ).all()
    items = [_row(t, name) for t, name in rows]
    query = q.strip()
    try:
        by_id = uuid.UUID(query[1:]) if query.startswith('#') else None
    except ValueError:
        by_id = None
    if by_id is not None:
        items = [r for r in items if r.id == by_id]
    elif needle := parties.normalize(query):
        items = [r for r in items if needle in parties.normalize(r.term)]
    start = (page - 1) * PAGE_SIZE
    return TermPage(items=items[start:start + PAGE_SIZE], total=len(items), page=page, page_size=PAGE_SIZE)


@router.post("/terms", response_model=TermRow, status_code=status.HTTP_201_CREATED, dependencies=[Depends(_words)])
def create_term(
    body: TermIn, request: Request, admin: User = Depends(current_user), db: DbSession = Depends(get_db)
) -> TermRow:
    digest = term_hash(body.term)
    if db.scalar(select(RedactionTerm.id).where(RedactionTerm.kind == "custom", RedactionTerm.term_hash == digest)):
        raise AppError(409, "TERM_EXISTS", "该敏感词已存在")
    # 若出口复检规则下它出现在固定提示文字中，设为敏感词后每次审核都会被拦截，先拒绝（复用 M5-02 的判断）
    from app.review.prompt import fixed_prompt_text  # 避免循环导入

    if any(r.category == "MAP" for r in recheck(fixed_prompt_text(db), real_values=[body.term], terms=[])):
        raise AppError(422, "TERM_IN_PROMPT",
                       "该文字在审核提示中也会出现，设为敏感词后将无法发送，请只填写具体的名称或编号")
    row = RedactionTerm(
        kind="custom", term_enc=crypto.encrypt_text(body.term), term_hash=digest, category="CUSTOM",
        is_our_party=False, enabled=True, hit_count=0, created_by=admin.id, created_at=utcnow(),
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise AppError(409, "TERM_EXISTS", "该敏感词已存在") from None
    _audit(db, admin, request, row, op="create")
    db.commit()
    return _row(row, admin.display_name)


@router.patch("/terms/{tid}", response_model=TermRow, dependencies=[Depends(_names_or_words)])
def patch_term(
    tid: str, body: TermPatch, request: Request, admin: User = Depends(current_user),
    db: DbSession = Depends(get_db),
) -> TermRow:
    row = _load(db, tid)
    permissions.check(request, db, admin, _TERM_PERM[row.kind])
    if row.kind != "custom":
        raise AppError(409, "TERM_NOT_EDITABLE", "已记住的名称不能停用，只能删除")
    if row.enabled != body.enabled:
        row.enabled = body.enabled
        _audit(db, admin, request, row, op="update", enabled=body.enabled)
        db.commit()
    name = db.scalar(select(User.display_name).where(User.id == row.created_by)) if row.created_by else None
    return _row(row, name)


@router.delete("/terms/{tid}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(_names_or_words)])
def delete_term(
    tid: str, request: Request, admin: User = Depends(current_user), db: DbSession = Depends(get_db)
) -> Response:
    row = _load(db, tid)
    permissions.check(request, db, admin, _TERM_PERM[row.kind])
    _audit(db, admin, request, row, op="delete")
    db.delete(row)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
