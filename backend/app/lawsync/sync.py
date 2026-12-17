"""同步仅生成预览；正式法规与条文在管理员确认时原子写入。"""
import io
import uuid
from copy import deepcopy

from app.db import jobs
from datetime import date

from sqlalchemy import select, update

from app.admin.settings_store import set_setting
from app.audit import service as audit
from app.db.base import utcnow
from app.db.models import Job, Law, LawArticle, LawImport, LawImportArticle
from app.laws import imports
from app.laws.articles import split
from app.parsing import docx, legacy
from app.tasks import filecheck
from app.lawsync import client

_FULLTEXT_LIMIT = 200
_STATUS={1:'repealed',2:'amended',3:'valid',4:'not_yet'}


def _catalog(db):
    requests = 0
    rows=[]
    page=1
    while True:
        requests+=1
        data=client.list_page(client.CATEGORY_CODES,(1,2,3,4),page,100)
        rows.extend(data['rows'])
        if data['total']>6000:
            raise client.SyncError('BAD_RESPONSE')
        if page*100>=data['total']:
            break
        if not data['rows'] or page>=60:
            raise client.SyncError('BAD_RESPONSE')
        page+=1
    diff=dict(added=[],changed=[],skipped=[],duplicates=0,fulltext=[],fulltext_failed=[])
    existing={(r.title,r.published_on):r for r in db.scalars(select(Law))}
    with_text = set(db.scalars(select(LawArticle.law_id).distinct()))
    eligible = []
    seen=set(); unchanged=0; skipped=0
    for r in rows:
        if r['sxx'] is None or r.get('published_on') is None:
            skipped+=1
            continue
        value=dict(title=r['title'].strip(),published_on=r['published_on'],effective_on=r.get('effective_on'),
                   category=r['category'],office=r.get('office'),status=_STATUS[r['sxx']],flk_id=r['bbbs'])
        key=(value['title'],date.fromisoformat(value['published_on']))
        if key in seen:
            diff['duplicates']+=1
            continue
        seen.add(key)
        old=existing.get(key)
        if (value['status'] == 'valid' and r['flfgCodeId'] in client.CATEGORY_CODES and
                (old is None or old.id not in with_text) and
                not (old and old.source == 'builtin' and old.flk_id and old.flk_id != value['flk_id'])):
            eligible.append(value)
        if old is None:
            diff['added'].append(value)
            continue
        # 内置同键保留内置来源及已有追溯信息，不由同步覆盖官方编号。
        fields=['status','category','office','effective_on'] + ([] if old.source=='builtin' else ['flk_id'])
        changes={}
        for field in fields:
            if field=='effective_on' and value[field] is None:
                continue
            before=getattr(old,field)
            before=before.isoformat() if isinstance(before,date) else before
            if before!=value[field]: changes[field]=[before,value[field]]
        if changes:
            diff['changed'].append(dict(law_id=old.id,title=old.title,published_on=value['published_on'],changes=changes))
        else: unchanged+=1
    record=LawImport(kind='sync',status='parsing',file_names=[],added=len(diff['added']),
                     changed=len(diff['changed']),unchanged=unchanged,skipped=skipped)
    db.add(record); db.flush()
    # 已有目录（手工导入、上次超额或失败）同样可以补正文。游标仅记录公开版本，
    # 每次固定上限并轮转，避免持续失败的同一批文件占满后续同步名额。
    previous=db.scalar(select(LawImport.diff).where(LawImport.kind=='sync', LawImport.id!=record.id)
                       .order_by(LawImport.created_at.desc(), LawImport.id.desc()).limit(1)) or {}
    cursor = previous.get('fulltext_cursor')
    ordered = sorted(eligible, key=lambda row: (row['published_on'], row['flk_id']), reverse=True)
    start = (next((i for i, row in enumerate(ordered)
                   if [row['published_on'], row['flk_id']] < cursor), 0)
             if isinstance(cursor, list) and len(cursor) == 2 and all(isinstance(v, str) for v in cursor) else 0)
    # 只记录本轮官网目录中实际符合条件的版本数，不用全库缺口预估。
    diff['fulltext_eligible'] = len(eligible)
    return record, diff, ordered[start:] + ordered[:start], requests


def run(db, *, continuous=False, continuation=None, enabled=True):
    requests=0
    try:
        imports.lock(db)
        if continuation:
            record = db.get(LawImport, uuid.UUID(continuation['import_id']), with_for_update=True)
            if not record or record.kind != 'sync' or record.status != 'parsing':
                return
            diff = deepcopy(record.diff)
            # 队列重投不得重复下载已提交的分段。
            if continuation['offset'] != len(diff['fulltext']) + len(diff['fulltext_failed']):
                return
            ordered = diff.pop('_remaining')
            if not enabled:
                ordered = []
        else:
            if not enabled or db.scalar(select(LawImport.id).where(
                    LawImport.status.in_(['parsing','pending'])).limit(1)):
                return
            record, diff, ordered, requests = _catalog(db)
        candidates = ordered[:_FULLTEXT_LIMIT]
        if candidates:
            last = candidates[-1]
            diff['fulltext_cursor'] = [last['published_on'], last['flk_id']]
        for index, row in enumerate(candidates):
            if continuous and index % 5 == 0:
                # 独立提交计数，长事务中的预览与条文仍不可见。
                with db.get_bind().begin() as conn:
                    conn.execute(update(Job).where(Job.type == 'law_sync', Job.status == 'running')
                                 .values(progress=dict(total=diff['fulltext_eligible'],
                                         matched=len(diff['fulltext']), failed=len(diff['fulltext_failed']))))
            try:
                # 一次只取一部的地址，避免官方漏返时将其他法规全文错误绑定。
                requests+=1
                reason = '未能取得下载地址'
                urls=client.download_urls([row['flk_id']])
                if len(urls)!=1: raise client.SyncError('BAD_RESPONSE')
                requests+=1
                reason = '全文下载失败'
                value=client.download_file(urls[0])
                reason = '全文格式无法读取或未识别出条文'
                if value.startswith(filecheck.OLE_MAGIC):
                    filecheck.check_ole(io.BytesIO(value),'doc','法规全文')
                    value=legacy.convert(value,'doc')
                filecheck.check_ooxml(io.BytesIO(value),'docx','法规全文')
                articles=split(docx.parse_docx(value,1).nodes, title=row['title'])
                if not articles: raise client.SyncError('BAD_RESPONSE')
                db.add_all(LawImportArticle(import_id=record.id,title=row['title'],
                           published_on=date.fromisoformat(row['published_on']),article_no=a.article_no,
                           seq=a.seq,text=a.text) for a in articles)
                diff['fulltext'].append(dict(title=row['title'],published_on=row['published_on'],articles=len(articles)))
            except Exception:
                # 单个公开全文失败不影响目录；不保存异常、地址或文件内容。
                diff['fulltext_failed'].append(dict(title=row['title'], published_on=row['published_on'], reason=reason))
        if continuous and len(ordered) > len(candidates):
            diff['_remaining'] = ordered[len(candidates):]
            record.diff = diff
            jobs.enqueue(db, 'law_sync', dict(import_id=str(record.id),
                         offset=len(diff['fulltext']) + len(diff['fulltext_failed'])))
            audit.record(db, 'law_sync_run', detail=dict(requests=requests, result='CONTINUE',
                         fulltext=len(diff['fulltext'])))
            db.commit()
            return
        record.diff=diff
        record.status='pending'
        now=utcnow().isoformat()
        outcome = dict(ok=True, at=now)
        # 空检查不制造待确认项，否则下一次定时更新会一直被阻塞。
        if continuous and not (record.added or record.changed or diff['fulltext']):
            if diff['fulltext_failed']:
                record.status, record.error = 'failed', '本轮未取得可入库的原文，下次同步将重试'
                outcome.update(ok=False, reason='FULLTEXT')
            else:
                db.delete(record)
                outcome['unchanged'] = True
        set_setting(db,'lawsync.last_run_at',now,None)
        set_setting(db,'lawsync.last_status',outcome,None)
        audit.record(db,'law_sync_run',detail=dict(requests=requests,result=outcome.get('reason','OK'),added=record.added,
                     changed=record.changed,fulltext=len(diff['fulltext'])))
        db.commit()
    except Exception as exc:
        db.rollback()
        if continuation:
            # 由队列重试当前分段，耗尽时由中断清理任务收尾。
            raise
        code=str(exc) if isinstance(exc,client.SyncError) and str(exc) in ('BLOCKED','BAD_RESPONSE','NETWORK') else 'INTERNAL'
        now=utcnow().isoformat()
        # 失败也记尝试时间，按周/月退避，不在每小时检查中重复请求被拦站点。
        set_setting(db,'lawsync.last_run_at',now,None)
        set_setting(db,'lawsync.last_status',dict(ok=False,at=now,reason=code),None)
        audit.record(db,'law_sync_run',detail=dict(requests=requests,result=code,added=0,changed=0,fulltext=0))
        db.commit()
