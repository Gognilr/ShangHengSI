"""Phase 2 runs against a signed synthetic package, PostgreSQL and a receipt-only fake host.
No real socket, container, deployment, snapshot, restore or rollback is requested.
"""
import hashlib
import os
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db.base import utcnow
from app.db.models import AuditLog, BackupRecord, Job, Role, UserRole
from app.ops import agent_client, upgrade
from app.security import crypto
from app.security.errors import AppError
from tests.test_ops import ops_user  # noqa: F401
from tests.test_ops_update import URL, create, package, put, staging  # noqa: F401

UP = URL.rsplit("/",1)[0]
ATTEST = dict(snapshot_confirmed=True,window_confirmed=True,backup_confirmed=True,recovery_confirmed=True)


def post(user, path, payload):
    client, csrf = user
    return client.post(path, headers={"X-CSRF-Token":csrf}, json=payload)


def body(response, expected=200):
    assert response.status_code==expected, response.text
    return response.json()


def confirm(prepared):
    return {"confirm":True,"version":prepared["to_version"],"preview_token":prepared["preview_token"]}


def verified_backup(factory):
    payload=b"fictional encrypted backup fixture"
    digest=hashlib.sha256(payload).hexdigest()
    name=utcnow().strftime("aireview_%Y%m%d_%H%M.bak")
    path=Path(get_settings().backup_dir)/name
    path.write_bytes(payload)
    path.with_suffix(".bak.sha256").write_text(f"{digest}  {name}\n")
    with factory.begin() as db:
        db.add(BackupRecord(trigger="manual",status="success",file_name=name,size_bytes=len(payload),
                            sha256=digest,finished_at=utcnow()))
    return path


@pytest.fixture
def confirmation_key(tmp_path,monkeypatch):
    # 短确认凭据的 AES 密钥与发布签名 Ed25519 密钥不同，测试只创建自己的随机密钥。
    key=tmp_path/"test-confirmation-master-key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o600)
    monkeypatch.setenv("APP_MASTER_KEY_FILE",str(key))
    get_settings.cache_clear()
    crypto.get_master_key.cache_clear()
    try:
        yield
    finally:
        crypto.get_master_key.cache_clear()
        get_settings.cache_clear()
        key.unlink(missing_ok=True)


@pytest.fixture
def release(ops_user,staging,confirmation_key,monkeypatch):
    client,csrf=ops_user
    sign,ctx,_,disk,_=staging
    data=package(); receipt=body(create(client,csrf,sign(data)),201)
    body(put(client,csrf,receipt,0,data))
    env={"ctx":ctx,"jobs":{},"commands":[],"enabled":True,"lost":False,"pid":receipt["id"],
         "package":disk/(receipt["id"]+".pkg")}
    def host(action,**payload):
        if action=="upgrade_ready":
            if not env["enabled"]: raise AppError(503,"OPS_AGENT_UNAVAILABLE","unavailable")
            return {"ready":True}
        if action=="release_context": return ctx
        if action=="upgrade_job":
            assert set(payload)=={"job_id"}
            row=env["jobs"].get(payload["job_id"])
            if not row: raise AppError(404,"OPS_JOB_NOT_FOUND","unknown")
            return dict(row)
        if action=="upgrade_submit":
            assert set(payload)=={"job_id","package_id","sha256","from_version","to_version"}
            assert payload["job_id"] not in env["jobs"], "mutating submit was replayed"
            state,code=("manual_caddy","MANUAL_CADDY") if ctx["pending_caddy"] else ("running","RUNNING")
            row={**payload,"state":state,"code":code}
        else:
            assert action=="upgrade_resume" and set(payload)=={"job_id"}
            old=env["jobs"][payload["job_id"]]
            assert old["state"]=="manual_caddy" and not ctx["pending_caddy"]
            row={**old,"state":"running","code":"RUNNING"}
        env["commands"].append(action)
        env["jobs"][row["job_id"]]=row
        if env["lost"]:
            raise AppError(503,"OPS_AGENT_UNAVAILABLE","fictional lost acknowledgement")
        return dict(row)
    monkeypatch.setattr(agent_client,"call",host)
    return env


def test_two_step_fresh_proof_not_just_clicks(ops_user,release,db_sessionmaker,monkeypatch):
    path=URL+"/"+release["pid"]; prepare=path+"/prepare"; execute=path+"/execute"
    release["enabled"]=False
    assert body(ops_user[0].get(UP+"/capability"))=={"available":False}
    assert post(ops_user,prepare,ATTEST).status_code==503
    release["enabled"]=True
    assert body(ops_user[0].get(UP+"/capability"))=={"available":True}
    for missing in ATTEST:
        assert post(ops_user,prepare,{**ATTEST,missing:False}).status_code==422
    assert post(ops_user,prepare,{**ATTEST,"command":"unused"}).status_code==422
    assert post(ops_user,prepare,ATTEST).status_code==409  # no actual backup
    backup=verified_backup(db_sessionmaker)
    preview=body(post(ops_user,prepare,ATTEST))
    req=confirm(preview)
    assert not release["commands"]
    assert post(ops_user,execute,{**req,"confirm":False}).status_code==422
    assert post(ops_user,execute,{**req,"version":"3.9.0"}).status_code==409
    with monkeypatch.context() as patch:
        future=utcnow()+timedelta(minutes=6)
        patch.setattr(upgrade,"utcnow",lambda:future)
        assert post(ops_user,execute,req).status_code==409
    release["ctx"]["docker_free_bytes"]=1
    assert post(ops_user,execute,req).status_code==409
    release["ctx"]["docker_free_bytes"]=30*1024**3
    with db_sessionmaker.begin() as db:
        job=Job(type="parse",status="running",payload={})
        db.add(job); db.flush(); job_id=job.id
    assert post(ops_user,execute,req).status_code==409
    with db_sessionmaker.begin() as db: db.delete(db.get(Job,job_id))
    backup.write_bytes(b"changed after confirmed verification")
    assert post(ops_user,execute,req).status_code==409
    assert post(ops_user,prepare,ATTEST).status_code==409
    assert not release["commands"]


def test_caddy_pause_reconnect_and_separate_resume_no_replay(ops_user,release,db_sessionmaker):
    verified_backup(db_sessionmaker)
    ctx=release["ctx"]; ctx["pending_caddy"]=True
    path=URL+"/"+release["pid"]
    preview=body(post(ops_user,path+"/prepare",ATTEST))
    jid=preview["job_id"]; job=UP+"/jobs/"+jid
    assert preview["caddy_review"] is True
    release["lost"]=True
    assert body(post(ops_user,path+"/execute",confirm(preview)),202)["state"]=="unconfirmed"
    assert release["commands"]==["upgrade_submit"]
    assert body(ops_user[0].get(job))["state"]=="manual_caddy"
    assert body(post(ops_user,path+"/execute",confirm(preview)),202)["state"]=="manual_caddy"
    assert body(ops_user[0].get(UP+"/jobs"))["items"][0]["job_id"]==jid
    confirm_site={**ATTEST,"caddy_reviewed":True}
    assert post(ops_user,job+"/resume/prepare",ATTEST).status_code==422
    assert post(ops_user,job+"/resume/prepare",confirm_site).status_code==409  # pending .new
    ctx["pending_caddy"]=False
    resumed=body(post(ops_user,job+"/resume/prepare",confirm_site))
    assert resumed["job_id"]==jid and resumed["preview_token"]!=preview["preview_token"]
    assert post(ops_user,job+"/resume",confirm(preview)).status_code==409
    ctx["pending_caddy"]=True
    assert post(ops_user,job+"/resume",confirm(resumed)).status_code==409
    ctx["pending_caddy"]=False
    assert body(post(ops_user,job+"/resume",confirm(resumed)),202)["state"]=="unconfirmed"
    assert release["commands"]==["upgrade_submit","upgrade_resume"]
    assert body(ops_user[0].get(job))["state"]=="running"
    assert body(post(ops_user,job+"/resume",confirm(resumed)),202)["state"]=="running"
    release["jobs"][jid].update(state="succeeded",code="OK")
    assert body(ops_user[0].get(job))["state"]=="succeeded"
    release["jobs"].clear()  # authenticated history still readable without host
    assert body(ops_user[0].get(job))["code"]=="OK"
    assert release["commands"]==["upgrade_submit","upgrade_resume"]
    with db_sessionmaker() as db:
        logs=db.scalars(select(AuditLog).where(AuditLog.target_id==jid)).all()
        assert [r.action for r in logs].count("ops_upgrade_request")==1
        assert [r.action for r in logs].count("ops_upgrade_resume")==1
        submitted=next(r for r in logs if r.action=="ops_upgrade_request")
        assert all(submitted.detail[k] is True for k in ATTEST)


def test_actor_binding_and_unconfirmed_job_block_another_submit(
        ops_user,release,db_sessionmaker,make_user,login):
    verified_backup(db_sessionmaker)
    path=URL+"/"+release["pid"]
    make_user("no_release_priv")
    plain=login("no_release_priv")
    assert post(plain,path+"/prepare",ATTEST).status_code==403
    assert plain[0].get(UP+"/capability").status_code==403
    other=make_user("different_release_operator")
    with db_sessionmaker.begin() as db:
        role=db.scalar(select(Role).where(Role.name=="synthetic-ops"))
        db.add(UserRole(user_id=other.id,role_id=role.id))
    second=login("different_release_operator")
    a=body(post(ops_user,path+"/prepare",ATTEST)); b=body(post(ops_user,path+"/prepare",ATTEST))
    assert post(second,path+"/prepare",ATTEST).status_code==404
    assert post(second,path+"/execute",confirm(a)).status_code==409
    assert ops_user[0].post(path+"/execute",json=confirm(a)).status_code==403
    release["lost"]=True
    assert body(post(ops_user,path+"/execute",confirm(a)),202)["state"]=="unconfirmed"
    assert post(ops_user,path+"/execute",confirm(b)).status_code==409
    assert second[0].get(UP+"/jobs/"+a["job_id"]).status_code==404
    assert body(second[0].get(UP+"/jobs"))["items"]==[]
    assert release["commands"]==["upgrade_submit"]


def test_upgrade_legacy_receipt_requires_matching_host_evidence(ops_user,release,db_sessionmaker):
    verified_backup(db_sessionmaker)
    release["ctx"]["pending_caddy"]=True
    path=URL+"/"+release["pid"]
    preview=body(post(ops_user,path+"/prepare",ATTEST))
    jid=preview["job_id"]; job=UP+"/jobs/"+jid
    paused=body(post(ops_user,path+"/execute",confirm(preview)),202)
    assert (paused["state"],paused["code"])==("manual_caddy","MANUAL_CADDY")
    with db_sessionmaker.begin() as db:
        result=db.scalars(select(AuditLog).where(
            AuditLog.action=="ops_upgrade_result",AuditLog.target_id==jid)).one()
        assert result.detail=={"state":"manual_caddy","result_code":"MANUAL_CADDY"}
        result.detail={"state":"manual_caddy"}  # 旧审计只保留了暂停状态。
        rid=result.id
    assert body(post(ops_user,path+"/execute",confirm(preview)),202)==paused
    assert body(ops_user[0].get(UP+"/jobs"))["items"]==[paused]
    host=release["jobs"].pop(jid)
    release["ctx"]["pending_caddy"]=False
    assert post(ops_user,job+"/resume/prepare",{**ATTEST,"caddy_reviewed":True}).status_code==404

    # 缺码的终态不能自行补成成功，也不能因滞后的宿主回执重新开放恢复。
    with db_sessionmaker.begin() as db:
        db.get(AuditLog,rid).detail={"state":"succeeded"}
    pending={**paused,"state":"unconfirmed","code":"PENDING_CONFIRMATION"}
    assert body(post(ops_user,path+"/execute",confirm(preview)),202)==pending
    release["jobs"][jid]=host
    assert body(ops_user[0].get(job))==pending
    release["jobs"][jid].update(state="succeeded",code="OK")
    assert body(ops_user[0].get(job))["code"]=="OK"
    assert release["commands"]==["upgrade_submit"]
