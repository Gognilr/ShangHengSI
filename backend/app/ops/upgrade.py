"""半自动发布授权与只读回执。脚本只能由独立启用的宿主执行器运行。"""
import base64
import hashlib
import json
import os
import re
import stat
import uuid
from datetime import timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import aliased

from app.audit import service as audit
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import AuditLog, BackupRecord
from app.ops import agent_client, service, update
from app.ops.release_package import ReleaseInfo
from app.security import crypto
from app.security.errors import AppError

_AAD = b"ShangHengSI/v39/fixed-upgrade/v2"
_REQUEST = "ops_upgrade_request"
_RESUME = "ops_upgrade_resume"
_RESULT = "ops_upgrade_result"
_TARGET = "release_job"
_FIELDS = ("job_id","package_id","sha256","from_version","to_version")
_TERMINAL = frozenset(("failed","succeeded","interrupted"))


def _error(code="OPS_UPGRADE_STALE"):
    return AppError(409,code,"升级条件未满足或已变化；请只读核实并重新确认")


def capability():
    try:
        return {"available":agent_client.call("upgrade_ready") == {"ready":True}}
    except AppError:
        return {"available":False}


def _ready():
    if not capability()["available"]:
        raise AppError(503,"OPS_UPGRADE_UNAVAILABLE","现场未启用或无法验证受控升级服务")


def _fingerprint(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def _backup_stamp(db):
    """只将加密备份、伴随摘要与数据库行的稳定指纹写入短期确认，不外送文件名。"""
    rec=db.scalar(select(BackupRecord).order_by(BackupRecord.started_at.desc(),BackupRecord.id.desc()).limit(1))
    now=utcnow()
    if not (rec and rec.status=="success" and rec.finished_at and now-timedelta(hours=24)<=rec.finished_at<=now
            and re.fullmatch(r"aireview_[0-9]{8}_[0-9]{4}\.bak",rec.file_name or "")
            and re.fullmatch(r"[0-9a-f]{64}",rec.sha256 or "") and rec.size_bytes and 0<rec.size_bytes<=32*update.GIB):
        raise _error("OPS_UPGRADE_BACKUP")
    try:
        d=os.open(get_settings().backup_dir,os.O_RDONLY|os.O_DIRECTORY|update._SAFE)
        try:
            stamps=[]
            for name in (rec.file_name,rec.file_name+".sha256"):
                s=os.stat(name,dir_fd=d,follow_symlinks=False)
                if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1:
                    raise ValueError()
                stamps.append(update._stamp(s))
        finally:
            os.close(d)
    except (OSError,ValueError):
        raise _error("OPS_UPGRADE_BACKUP") from None
    return _fingerprint([str(rec.id),rec.finished_at.isoformat(),rec.sha256,rec.size_bytes,stamps])


def _proof_backup(db):
    before=_backup_stamp(db)
    if not update._check_backup(db,utcnow()) or _backup_stamp(db)!=before:
        raise _error("OPS_UPGRADE_BACKUP")
    return before


def _ctx():
    ctx=agent_client.call("release_context")
    if (not update._version(ctx.get("installed_version")) or ctx.get("caddy_complete") is not True
            or type(ctx.get("pending_caddy")) is not bool or set(ctx.get("caddy_hashes",{})) != update._CADDY):
        raise _error("OPS_UPGRADE_EVIDENCE")
    return ctx


def _preconditions(db,info,ctx):
    checks=update._checks(db,info,ctx,utcnow(),backup_ok=True)
    if any(c["state"]=="blocked" and c["id"]!="caddy" for c in checks):
        raise _error("OPS_UPGRADE_EVIDENCE")
    review=next(c for c in checks if c["id"]=="caddy")["state"]!="pass"
    # 空间只比较所需下限，不要求两个采样瞬间的空闲字节完全相同。
    snapshot={k:ctx[k] for k in ("installed_version","images","caddy_hashes","caddy_complete","pending_caddy","same_filesystem")}
    return review,_fingerprint(snapshot)


def _issue(user,action,meta,evidence,caddy_review):
    expires=utcnow()+timedelta(minutes=3)
    payload=[str(user.id),action,int(expires.timestamp()),uuid.uuid4().hex,meta,evidence]
    token=base64.urlsafe_b64encode(crypto.encrypt_text(json.dumps(payload,separators=(",",":")),aad=_AAD)).decode()
    return {**meta,"expires_at":expires,"preview_token":token,"caddy_review":caddy_review}


def prepare(db,user,pid):
    _ready(); service._idle(db)
    info,digest,stamp,pin=update.inspect_release(pid,user.id)
    backup=_proof_backup(db); ctx=_ctx()
    review,witness=_preconditions(db,info,ctx)
    meta={"job_id":uuid.uuid4().hex,"package_id":pid,"sha256":digest,"from_version":ctx["installed_version"],"to_version":info.version}
    # 公告由已验签的同一 SHA 绑定，不进入授权令牌或审计。
    manifest = {k:v for k,v in vars(info).items() if k != "announcement"}
    return _issue(user,"submit",meta,[manifest,stamp,pin,backup,witness],review)


def _decode(user,action,id_,token,version):
    try:
        wire=base64.b64decode(token,altchars=b"-_",validate=True)
        uid,op,expiry,nonce,meta,evidence=json.loads(crypto.decrypt_text(wire,aad=_AAD))
        if (uid!=str(user.id) or action!=op or type(expiry) is not int or utcnow().timestamp()>=expiry
                or meta["to_version"]!=version or meta["package_id" if action=="submit" else "job_id"]!=id_
                or not agent_client.valid_job_id(nonce) or set(meta)!=set(_FIELDS)):
            raise ValueError()
        return meta,evidence,nonce,expiry
    except (ValueError,TypeError,KeyError,UnicodeError,crypto.DecryptionError):
        raise _error() from None


def _rows(db,action,jid):
    return select(AuditLog).where(AuditLog.action==action,AuditLog.target_type==_TARGET,AuditLog.target_id==jid)


def _request(db,jid,owner):
    if not agent_client.valid_job_id(jid): return None
    return db.scalar(_rows(db,_REQUEST,jid).where(AuditLog.user_id==owner).order_by(AuditLog.id).limit(1))


def _must(db,jid,owner):
    if (row:=_request(db,jid,owner)) is None:
        raise AppError(404,"OPS_UPGRADE_JOB_NOT_FOUND","未找到此升级任务")
    return row


def _valid_result(state,code):
    return (isinstance(state,str) and isinstance(code,str)
            and code in agent_client._UP_CODES.get(state,()))


def _last_detail(db,row):
    last=db.scalar(_rows(db,_RESULT,row.target_id).order_by(AuditLog.id.desc()).limit(1))
    return last.detail if last and isinstance(last.detail,dict) else {}


def _receipt(row,detail):
    meta={key:row.detail[key] for key in _FIELDS}
    state=detail.get("state")
    code=detail.get("result_code",detail.get("code"))
    # 旧审计过滤了 code。暂停状态本身就表示须人工核对，不能凭缺码推断成功。
    if state=="manual_caddy" and code is None:
        code="MANUAL_CADDY"
    if _valid_result(state,code):
        return {**meta,"state":state,"code":code}
    return {**meta,"state":"unconfirmed","code":"PENDING_CONFIRMATION"}


def _last(db,row):
    return _receipt(row,_last_detail(db,row))


def _lock(db,jid):
    db.execute(text("SELECT pg_advisory_xact_lock(1936289911,hashtext(:jid))"),{"jid":jid})


def _accept(db,row,reply):
    # 调用者在查宿主状态前加同任务锁；即使多窗口轮询也不会把终态覆写为早期回执。
    detail=_last_detail(db,row)
    prev=_receipt(row,detail)
    if any(prev[k]!=reply[k] for k in _FIELDS):
        raise AppError(503,"OPS_AGENT_UNAVAILABLE","宿主回执与本次确认的升级包不符")
    state,code=reply["state"],reply["code"]
    if not _valid_result(state,code):
        raise AppError(503,"OPS_AGENT_UNAVAILABLE","宿主返回的升级状态或结果码无效")
    if prev["state"] in _TERMINAL: return prev
    # 旧终态缺码时只接受宿主补证同一终态。
    prior=detail.get("state")
    if isinstance(prior,str) and prior in _TERMINAL and prior!=state: return prev
    if (prev["state"],prev["code"]) != (state,code):
        audit.record(db,_RESULT,user_id=row.user_id,target_type=_TARGET,target_id=row.target_id,
                     detail={"state":state,"result_code":code})
    db.commit()
    return reply


def status(db,user,jid,*,require_host=False):
    if agent_client.valid_job_id(jid): _lock(db,jid)
    row=_must(db,jid,user.id); prev=_last(db,row)
    if prev["state"] in _TERMINAL: return prev
    try:
        return _accept(db,row,agent_client.call("upgrade_job",job_id=jid))
    except AppError as exc:
        if require_host or exc.code not in ("OPS_JOB_NOT_FOUND","OPS_AGENT_UNAVAILABLE"): raise
        # 未确认不代表失败或未运行，绝不从 GET 补发。
        return {**prev,"state":"unconfirmed","code":"PENDING_CONFIRMATION"}


def recent(db,user):
    rows=db.scalars(select(AuditLog).where(AuditLog.action==_REQUEST,AuditLog.target_type==_TARGET,
                    AuditLog.user_id==user.id).order_by(AuditLog.id.desc()).limit(20)).all()
    return {"items":[_last(db,row) for row in rows]}


def _resume_context(db,user,jid):
    receipt=status(db,user,jid,require_host=True)
    if receipt["state"]!="manual_caddy": raise _error("OPS_UPGRADE_NOT_PAUSED")
    ctx=_ctx()
    if ctx["pending_caddy"] or ctx["installed_version"]!=receipt["from_version"]:
        raise _error("OPS_UPGRADE_CADDY")
    return {k:receipt[k] for k in _FIELDS},_fingerprint(ctx["caddy_hashes"])


def resume_prepare(db,user,jid):
    _ready(); service._idle(db)
    meta,caddy=_resume_context(db,user,jid)
    return _issue(user,"resume",meta,[_proof_backup(db),caddy,_generation(db,jid)],False)


def _serial(db):
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908,3900)")):
        raise _error("OPS_BUSY")


def _generation(db,jid):
    last=db.scalar(_rows(db,_RESUME,jid).order_by(AuditLog.id.desc()).limit(1))
    return last.id if last else 0


def _other_active(db,jid):
    # 明确终态只能来自宿主或明确拒收；断线造成的不确定回执绝不当作可安全重发。
    done=aliased(AuditLog)
    terminal=(select(done.id).where(done.action==_RESULT,done.target_type==_TARGET,
                done.target_id==AuditLog.target_id,done.detail["state"].astext.in_(_TERMINAL)).correlate(AuditLog).exists())
    if db.scalar(select(AuditLog.id).where(AuditLog.action==_REQUEST,AuditLog.target_type==_TARGET,
                 AuditLog.target_id!=jid,~terminal).limit(1)) is not None:
        raise _error("OPS_BUSY")


def _already(db,row,action,nonce):
    if row is None: return False
    if action=="submit": return True
    return db.scalar(_rows(db,_RESUME,row.target_id).where(AuditLog.detail["nonce"].astext==nonce).limit(1)) is not None


def execute(db,user,action,id_,token,version,ip):
    meta,proof,nonce,expiry=_decode(user,action,id_,token,version)
    jid=meta["job_id"]
    row=_request(db,jid,user.id)
    if _already(db,row,action,nonce): return _last(db,row)
    _ready(); service._idle(db)
    if action=="submit":
        desc,stamp,pin,backup,witness=proof
        if update.release_stamp(id_,user.id)!=(meta["sha256"],stamp,pin) or _backup_stamp(db)!=backup:
            raise _error()
        _,current=_preconditions(db,ReleaseInfo(**desc),_ctx())
        if current!=witness: raise _error()
    else:
        current,caddy=_resume_context(db,user,jid)
        if current!=meta or proof!=[_backup_stamp(db),caddy,_generation(db,jid)]: raise _error()
    _serial(db); service._idle(db)
    if utcnow().timestamp()>=expiry: raise _error()
    row=_request(db,jid,user.id)
    if _already(db,row,action,nonce): return _last(db,row)
    _other_active(db,jid)
    if action=="resume" and _generation(db,jid)!=proof[-1]: raise _error()
    # 一次性、先提交审计再传给独立进程；app 容器更新后可凭相同回执只读查询。
    audit.record(db,_REQUEST if action=="submit" else _RESUME,user_id=user.id,target_type=_TARGET,target_id=jid,
                 detail={**meta,"nonce":nonce,"snapshot_confirmed":True,"window_confirmed":True,
                         "backup_confirmed":True,"recovery_confirmed":True,"caddy_reviewed":action=="resume"},ip=ip)
    db.commit()
    _lock(db,jid)
    row=_must(db,jid,user.id)
    try:
        if action=="submit":
            reply=agent_client.call("upgrade_submit",**meta)
        else:
            reply=agent_client.call("upgrade_resume",job_id=jid)
    except AppError as exc:
        if action=="submit" and exc.code in ("OPS_BUSY","OPS_NOT_DEPLOYED","OPS_AGENT_FORBIDDEN","OPS_ACTION_DENIED"):
            _accept(db,row,{**meta,"state":"failed","code":"BUSY" if exc.code=="OPS_BUSY" else "FAILED"})
            raise
        return {**meta,"state":"unconfirmed","code":"PENDING_CONFIRMATION"}
    return _accept(db,row,reply)
