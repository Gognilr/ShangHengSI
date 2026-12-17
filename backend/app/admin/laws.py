"""法规库接口：浏览/阅读全文需 content.laws，导入、确认变更、开关与编辑替代需 sys.lawsync。"""
import uuid
from pathlib import PurePosixPath
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.config import get_settings
from app.db import jobs
from app.db.models import LAW_STATUSES, Law, LawArticle, LawImport, LawImportFile, User
from app.db.session import get_db
from app.laws import imports
from app.laws.citations import snapshot
from app.security import crypto
from app.security.permissions import require
from app.security.errors import AppError, NotFoundError
from app.security.sessions import client_ip

_view = require("content.laws")
_manage = require("sys.lawsync")
router = APIRouter(prefix='/admin')
LawStatus = Literal['not_yet', 'valid', 'amended', 'repealed']


class LawSettings(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    refs_enabled: bool


@router.get('/settings/laws', dependencies=[Depends(_manage)])
def get_law_settings(db: Session = Depends(get_db)):
    from app.admin.settings_store import get_setting
    return {'refs_enabled':get_setting(db,'laws.refs_enabled')}


@router.put('/settings/laws')
def put_law_settings(body: LawSettings, request: Request, admin: User = Depends(_manage),
                     db: Session = Depends(get_db)):
    from app.admin.settings_store import set_setting
    set_setting(db,'laws.refs_enabled',body.refs_enabled,admin.id)
    audit.record(db,'laws_settings',user_id=admin.id,detail={'refs_enabled':body.refs_enabled},ip=client_ip(request))
    db.commit()
    return body


def law_dict(row, has_fulltext):
    return {**{k: getattr(row, k) for k in ('id', 'title', 'category', 'status', 'published_on',
                                          'effective_on', 'replaced_by', 'source')},
            'has_fulltext': has_fulltext}


def import_dict(row, *, detail=False):
    fields = ['id', 'kind', 'status', 'declared_status', 'file_names', 'added', 'changed', 'unchanged',
              'skipped', 'error', 'created_by', 'created_at', 'applied_by', 'applied_at']
    if detail:
        fields.append('diff')
    result = {k: getattr(row, k) for k in fields}
    if detail and row.kind == 'sync' and row.diff:
        result['diff'] = {k: v for k, v in row.diff.items() if k != '_remaining'}
    # 历史预览也可统计。列表只附数量，不下发差异明细或暂存条文。
    if row.kind == 'sync' and row.diff:
        matched = row.diff.get('fulltext')
        failed = row.diff.get('fulltext_failed')
        if isinstance(matched, list) and isinstance(failed, list):
            result['batch'] = dict(matched=len(matched), failed=len(failed),
                                   eligible=row.diff.get('fulltext_eligible'))
    return result


def record_audit(db, request, user, action, target, detail):
    audit.record(db, action, user_id=user.id, target_type='law_import' if action.startswith('law_import') else 'law',
                 target_id=str(target), detail=detail, ip=client_ip(request))


@router.post('/law-imports', status_code=202)
def upload_import(request: Request, kind: Literal['catalog', 'fulltext'] = Form(...), status: LawStatus | None = Form(None),
                  files: list[UploadFile] = File(...), admin: User = Depends(_manage),
                  db: Session = Depends(get_db)):
    if kind == 'catalog' and status is None:
        raise AppError(422, 'LAW_IMPORT_STATUS', '请选择目录的时效性')
    if kind == 'fulltext' and len(files) != 1:
        raise AppError(422, 'LAW_IMPORT_FILES', '请选择一个全文 ZIP 压缩包')
    if not 1 <= len(files) <= 10:
        raise AppError(422, 'LAW_IMPORT_FILES', '请选择 1～10 个目录文件')
    imports.lock(db)
    if db.scalar(select(LawImport.id).where(LawImport.status.in_(['parsing', 'pending'])).limit(1)):
        raise AppError(409, 'LAW_IMPORT_PENDING', '有一项法规库更新尚未处理，请先确认或放弃')
    names, contents = [], []
    for file in files:
        # 浏览器可能发送含路径的名称，只保留末段；从不将用户文件名传给解析器或写入日志。
        name = PurePosixPath((file.filename or '').replace('\\', '/')).name
        allowed = ('.zip',) if kind == 'fulltext' else ('.xls', '.xlsx')
        if not name or len(name) > 255 or PurePosixPath(name).suffix.lower() not in allowed:
            if kind == 'fulltext':
                raise AppError(422, 'LAW_IMPORT_FILES', '全文文件须为 ZIP，文件名最多 255 字')
            raise AppError(422, 'LAW_IMPORT_FILES', '目录文件须为 XLS 或 XLSX，文件名最多 255 字')
        limit = get_settings().max_upload_mb if kind == 'fulltext' else 5
        content = file.file.read(limit*1024*1024+1)
        if len(content) > limit*1024*1024:
            raise AppError(422, 'LAW_IMPORT_FILES', f'每个文件最多 {limit} MB')
        names.append(name)
        contents.append(content)
    row = LawImport(kind=kind, status='parsing', declared_status=status if kind == 'catalog' else None,
                    file_names=names, created_by=admin.id)
    db.add(row)
    db.flush()
    for seq, (name, content) in enumerate(zip(names, contents), 1):
        db.add(LawImportFile(import_id=row.id, seq=seq, name=name, data_enc=crypto.encrypt(content)))
    jobs.enqueue(db, 'law_import', {'import_id': str(row.id)})
    record_audit(db, request, admin, 'law_import_upload', row.id,
                 {'kind': kind, 'files': len(files), 'status': status})
    db.commit()
    return {'id': row.id}


@router.get('/law-imports', dependencies=[Depends(_manage)])
def list_imports(db: Session = Depends(get_db)):
    return {'items': [import_dict(row) for row in db.scalars(
        select(LawImport).order_by(LawImport.created_at.desc(), LawImport.id).limit(20))]}


@router.get('/law-imports/{iid}', dependencies=[Depends(_manage)])
def get_import(iid: uuid.UUID, db: Session = Depends(get_db)):
    return import_dict(imports.load(db, iid), detail=True)


@router.post('/law-imports/{iid}/apply')
def apply_import(iid: uuid.UUID, request: Request, admin: User = Depends(_manage),
                 db: Session = Depends(get_db)):
    row = imports.apply(db, iid, admin.id)
    record_audit(db, request, admin, 'law_import_apply', iid,
                 {'kind': row.kind, 'added': row.added, 'changed': row.changed})
    db.commit()
    return import_dict(row, detail=True)


@router.post('/law-imports/{iid}/discard')
def discard_import(iid: uuid.UUID, request: Request, admin: User = Depends(_manage),
                   db: Session = Depends(get_db)):
    row = imports.discard(db, iid, admin.id)
    record_audit(db, request, admin, 'law_import_discard', iid, {'kind': row.kind})
    db.commit()
    return import_dict(row, detail=True)


@router.get('/laws/coverage', dependencies=[Depends(_manage)])
def coverage(db: Session = Depends(get_db)):
    # 每个版本只计一次，索引覆盖要求该版本的全部条文都已向量化。
    indexed = select(LawArticle.law_id, func.bool_and(
        LawArticle.embedding.is_not(None)).label('ready')).group_by(LawArticle.law_id).subquery()
    rows = db.execute(select(Law.status, Law.category, func.count(), func.count(indexed.c.law_id),
                      func.count().filter(indexed.c.ready)).outerjoin(indexed, indexed.c.law_id == Law.id)
                      .group_by(Law.status, Law.category).order_by(Law.category))
    return {'items': [dict(status=s, category=c, total=n, readable=r, indexed=i) for s,c,n,r,i in rows]}


@router.get('/laws', dependencies=[Depends(_view)])
def list_laws(q: str = Query('', max_length=300), category: str = Query('', max_length=60),
              status: LawStatus | None = None, fulltext: Literal['available', 'missing'] | None = None,
              page: int = Query(1, ge=1),
              page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)):
    stmt = select(Law)
    if q:
        in_text = Law.id.in_(select(LawArticle.law_id).where(
            LawArticle.text.contains(q, autoescape=True) | LawArticle.article_no.contains(q, autoescape=True)))
        stmt = stmt.where(Law.title.contains(q, autoescape=True) | in_text)
    if category:
        stmt = stmt.where(Law.category == category)
    if status:
        stmt = stmt.where(Law.status == status)
    # 与单行可读性使用同一条文存在判定；按法规版本计，不按条文数或向量数计。
    available = select(LawArticle.id).where(LawArticle.law_id == Law.id).exists()
    if fulltext:
        stmt = stmt.where(available if fulltext == 'available' else ~available)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    counts = dict.fromkeys(LAW_STATUSES, 0)
    readable = dict.fromkeys(LAW_STATUSES, 0)
    for state, n, found in db.execute(select(
            Law.status, func.count(), func.count().filter(available)).group_by(Law.status)):
        counts[state] = n
        readable[state] = found
    counts['total'] = sum(counts.values())
    readable['total'] = sum(readable.values())
    page_rows = db.execute(stmt.add_columns(available).order_by(Law.title, Law.published_on.desc(), Law.id)
                           .offset((page-1)*page_size).limit(page_size))
    return {'items': [law_dict(row, has_text) for row, has_text in page_rows],
            'categories': list(db.scalars(select(Law.category).distinct().order_by(Law.category))),
            'page': page, 'page_size': page_size, 'total': total, 'counts': counts, 'readable': readable}


@router.get('/laws/{law_id}/fulltext', dependencies=[Depends(_view)])
def law_fulltext(law_id: int, seq: int | None = Query(None, ge=1), db: Session = Depends(get_db)):
    # 版本及正文必须取自同一次读取；不能在两次查询之间混入新确认的版本。
    rows = db.execute(select(Law, LawArticle.id, LawArticle.seq, LawArticle.text, LawArticle.article_no)
                      .outerjoin(LawArticle, LawArticle.law_id == Law.id)
                      .where(Law.id == law_id).order_by(LawArticle.seq)).all()
    if not rows:
        raise NotFoundError()
    law = rows[0][0]
    articles = []
    target = None
    for row in rows:
        if row.id is None:
            continue
        if row.seq == seq:
            target = snapshot(law, row)
            del target['text']
        prefix = f'{row.article_no}　' if row.article_no and not row.text.startswith(row.article_no) else ''
        articles.append(dict(seq=row.seq, text=prefix + row.text))
    if seq is None:
        return {'articles': articles}
    if target is None and articles:
        raise NotFoundError('LAW_SECTION_MISSING', '该版本未找到指定条文')
    return dict(articles=articles, law=law_dict(law, bool(articles)), target=target)


class LawPatch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    replaced_by: str | None = Field(max_length=300)


@router.patch('/laws/{law_id}')
def patch_law(law_id: int, body: LawPatch, request: Request, admin: User = Depends(_manage),
              db: Session = Depends(get_db)):
    imports.lock(db)
    row = db.get(Law, law_id, with_for_update=True)
    if row is None:
        raise NotFoundError('LAW_NOT_FOUND', '法规不存在')
    row.replaced_by = (body.replaced_by or '').strip() or None
    record_audit(db, request, admin, 'law_update', row.id, {})
    db.commit()
    return law_dict(row, db.scalar(select(select(LawArticle.id).where(LawArticle.law_id == row.id).exists())))
