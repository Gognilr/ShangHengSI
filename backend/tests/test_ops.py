"""V39-O-01：真实 API + 独立数据库/卷，只在可丢弃的合成环境验证。"""
import json
import os
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db.base import utcnow
from app.db.models import AuditLog, DocNode, InvoiceIdentity, Job, Role, Task, TaskFile, UserRole
from app.security.crypto import encrypt_text
from tests.review_support import env  # noqa: F401
from tests.test_local_retention import local_file, volumes, _expire  # noqa: F401

A = "/api/v1/admin/ops"
PRIVATE = "fictional-private-invoice-title-Z31"


@pytest.fixture
def ops_user(make_user, login, db_sessionmaker):
    user = make_user("fixture_operator")
    with db_sessionmaker.begin() as db:
        role = Role(name="synthetic-ops", permissions=["sys.ops"])
        db.add(role); db.flush()
        db.add(UserRole(user_id=user.id, role_id=role.id))
    return login(user.username)


@pytest.fixture
def cache_env(volumes, monkeypatch, tmp_path):
    root = tmp_path / "invoice-mem"
    spool = tmp_path / "spool"
    root.mkdir(); spool.mkdir()
    monkeypatch.setenv("INVOICE_MEM_DIR",str(root))
    monkeypatch.setenv("CONVERT_SPOOL_DIR",str(spool))
    get_settings.cache_clear()
    yield (root, spool, *volumes)
    get_settings.cache_clear()


def _safe_text(body, *markers):
    text = json.dumps(body, ensure_ascii=False)
    assert all(v not in text for v in (PRIVATE, *markers))


def _payload(path, data=b"fictional bytes"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _items(res):
    assert res.is_success, res.text
    return res.json()

@pytest.mark.parametrize("role", ["user","biz_admin","admin"])
def test_default_roles_cannot_even_preview_operations(make_user, login, role):
    make_user("not_ops", role=role)
    client, csrf=login("not_ops")
    for path in ("/status","/cache/preview"):
        assert client.get(A+path).status_code==403
    res=client.post(A+"/cache/cleanup",headers={"X-CSRF-Token":csrf},json={
        "categories":["invoice_mem"],"confirm":True,"preview_tokens":{"invoice_mem":"0"*64}})
    assert res.status_code==403


def test_status_reports_real_process_and_distinguishes_unobserved_host(
        ops_user, cache_env, db_sessionmaker, tmp_path, monkeypatch):
    client, _=ops_user
    monkeypatch.setenv("LOCAL_MODELS_FILE",str(tmp_path/"absent-model-list"))
    with db_sessionmaker.begin() as db:
        db.add(Job(type="review",status="queued",payload={"fixture":PRIVATE}))
        db.add(Job(type="parse",status="running",payload={"fixture":PRIVATE},last_error=PRIVATE))
        db.add(AuditLog(action="fixture_opaque",target_id=PRIVATE,detail={"secret":PRIVATE}))
    result=_items(client.get(A+"/status"))
    assert result["queue"]["queued"]==1 and result["queue"]["running"]==1
    assert result["host"]["state"]=="unavailable" and result["models_available"] is False
    assert result["diagnostics"]=={"state":"unavailable","reason":"NO_EXECUTOR"}
    assert result["uptime_seconds"]>=0 and result["process"]["cpu_seconds"]>=0
    assert result["process"]["rss_bytes"]>0
    assert not {"pid","cmdline","gpu"} & (result.keys()|result["process"].keys())
    _safe_text(result,str(tmp_path))
    assert any(row["state"] not in ("up","running","healthy") for row in result["services"])


def _rows(body):
    return {row["category"]:row for row in body["categories"]}


def _confirm(client, csrf, preview, selection, **replace):
    rows=_rows(preview)
    payload={"categories":selection,"confirm":True,"preview_tokens":{c:rows[c]["preview_token"] for c in selection}}
    payload.update(replace)
    return client.post(A+"/cache/cleanup",json=payload,headers={"X-CSRF-Token":csrf})


def test_preview_then_clean_synthetic_cache_preserves_business_and_live_jobs(
        local_file, cache_env, ops_user, db_sessionmaker):
    operator,csrf=ops_user
    user,_,_,tid,fid,_,_=local_file
    root,spool,temp,files,backup=cache_env
    now=utcnow(); old=now-timedelta(days=4)
    expired,active=uuid4().hex, uuid4().hex
    stale_invoice=_payload(root/expired/"result.bin")
    active_invoice=_payload(root/active/"f0.bin")
    # 同样的名称/年龄，位置不在白名单的文件一个也不能删。
    expired_residue=_payload(temp/(uuid4().hex+".tmp"))
    protected=[_payload(p/(uuid4().hex+".tmp")) for p in (spool,files,backup)]
    unrelated=_payload(temp/"unregistered.note");protected.append(unrelated)
    for f in [expired_residue, *protected]:
        os.utime(f,(old.timestamp(),old.timestamp()))
    dbs=db_sessionmaker
    with dbs.begin() as db:
        for bid,status in ((expired,"done"),(active,"running")):
            db.add(Job(type="invoice",status=status,created_at=old,finished_at=old if status=="done" else None,
                       payload={"batch_id":bid,"owner_id":str(user.id)}))
        identity=InvoiceIdentity(identity_hmac="7"*64, canonical_enc=encrypt_text(PRIVATE))
        db.add(identity);db.flush();ident=identity.id;cipher=identity.canonical_enc
        node=DocNode(file_id=fid,task_id=db.get(TaskFile,fid).task_id,loc="F1-P1",ord=1,kind="paragraph",part="body",
                     text_enc=encrypt_text(PRIVATE))
        db.add(node);db.flush();node_id=node.id;node_cipher=node.text_enc
        stored=Path(temp)/db.get(TaskFile,fid).storage_key
    _expire(dbs,fid)
    def preview():
        body=_items(operator.get(A+"/cache/preview"))
        _safe_text(body, str(temp), expired, active, PRIVATE)
        return body
    p=preview()
    cats=_rows(p)
    assert cats["invoice_mem"]["count"]==1 and cats["temp_residue"]["count"]==1
    assert cats["temp_originals"]["count"]==0  # 新文件的实际解析 Job 仍在途。
    assert stale_invoice.exists() and active_invoice.exists() and stored.exists() and expired_residue.exists()
    ref=operator.post(A+"/cache/cleanup",json={"categories":["invoice_mem"],"confirm":True,
                      "preview_tokens":{"invoice_mem":cats["invoice_mem"]["preview_token"]}})
    assert ref.status_code==403
    # Same count and size, different eligible object: old consent must not authorize the replacement.
    replacement=temp/(uuid4().hex+".tmp")
    expired_residue.rename(replacement)
    assert _confirm(operator,csrf,p,["invoice_mem","temp_residue"]).status_code==409
    assert stale_invoice.exists() and replacement.exists()
    expired_residue=replacement
    p=preview()
    cats=_rows(p)
    assert _confirm(operator,csrf,p,["invoice_mem"],confirm=False).status_code==422
    assert _confirm(operator,csrf,p,["invoice_mem"],path=str(backup)).status_code==422
    assert _confirm(operator,csrf,p,["invoice_mem","temp_residue"],preview_tokens={
        "invoice_mem":cats["invoice_mem"]["preview_token"],"temp_residue":"0"*64}).status_code in (409,422)
    assert stale_invoice.exists() and expired_residue.exists()
    with dbs.begin() as db:
        job=db.scalars(select(Job).where(Job.type=="parse",Job.payload["task_id"].astext==tid)).one()
        job.status="done"
    with dbs.begin() as db:
        task_id=db.get(TaskFile,fid).task_id
        db.get(Task,task_id).status="active"
    before=preview()
    assert _rows(before)["temp_originals"]["count"]==1
    # 预估后另一事务取得使用锁；确认不得改动本批的任何一类（不能部分删除）。
    with dbs.begin() as busy:
        busy.scalar(select(TaskFile).where(TaskFile.id==fid).with_for_update())
        assert _confirm(operator,csrf,before,["invoice_mem","temp_originals"]).status_code==409
    assert stale_invoice.exists() and stored.exists()
    final=preview()
    affected=_items(_confirm(operator,csrf,final,["invoice_mem","temp_originals","temp_residue"]))
    _safe_text(affected,str(temp),expired,active)
    assert not stale_invoice.exists() and not stored.exists() and not expired_residue.exists()
    assert active_invoice.exists() and all(p.exists() for p in protected)
    with dbs() as db:
        f=db.get(TaskFile,fid)
        assert f.temp_deleted_at and not f.original_deleted_at and f.storage_mode=="local"
        assert db.get(InvoiceIdentity,ident).canonical_enc==cipher and db.get(DocNode,node_id).text_enc==node_cipher
        audit=db.scalars(select(AuditLog).where(AuditLog.action=="ops_cache_cleanup")).all()
        assert audit
        _safe_text([a.detail for a in audit],str(temp),expired,active)


def test_executor_endpoints_require_explicit_role_and_refuse_unsupported_action(
        make_user, login, ops_user, monkeypatch):
    from app.ops import agent_client
    calls=[]
    def unavailable(action, **kwargs):
        from app.security.errors import AppError
        calls.append(action)
        raise AppError(503,"OPS_AGENT_UNAVAILABLE","测试执行器未接入")
    monkeypatch.setattr(agent_client,"call",unavailable)
    make_user("finance_only",role="biz_admin")
    denied,csrf=login("finance_only")
    good={"action":"restart","target_id":"web"}
    for verb,url,body in (("get","/jobs",None),("get","/logs/web",None),
                          ("get","/jobs/"+uuid4().hex,None),("post","/services/preview",good),
                          ("post","/services/execute",{**good,"confirm":True,"preview_token":"not-a-token"})):
        res=denied.request(verb,A+url,json=body,headers={"X-CSRF-Token":csrf})
        assert res.status_code==403
    assert not calls
    client,csrf=ops_user
    for body in ({**good,"target_id":"db"},{**good,"target_id":"unknown"},
                 {"action":"stop","target_id":"web"},{**good,"action":"remove"},{**good,"extra":PRIVATE}):
        rejected=client.post(A+"/services/preview",json=body,headers={"X-CSRF-Token":csrf})
        assert rejected.status_code==422, rejected.text
        _safe_text(rejected.json())
    assert not {"start","stop","restart"} & set(calls)
    absent=client.get(A+"/logs/web")
    assert absent.status_code==503
    _safe_text(absent.json())
    assert client.post(A+"/services/preview",json=good).status_code==403


def test_executor_preview_busy_lost_ack_and_read_only_recovery(
        ops_user,db_sessionmaker,monkeypatch,env,make_user,login):  # noqa: F811
    from app.ops import agent_client
    from app.security.errors import AppError
    mutations=[]
    jobs={}
    short={"target_id":"web","sampled_lines":4,"errors":1,"warnings":1,"other":2,"truncated":False}
    host={"host":{"cpu_percent":25.0,"memory_total_bytes":100000,"memory_used_bytes":50000,
                  "disk_total_bytes":200000,"disk_free_bytes":80000},"services":[
          {"id":"web","state":"running","health":"unknown","actions":["restart"]}]}
    def agent(action,*,target_id=None,job_id=None):
        if action=="status": return host
        if action=="logs": return short
        if action=="job": return jobs[job_id]
        assert action=="restart" and target_id=="web" and job_id
        mutations.append(job_id)
        jobs[job_id]={"job_id":job_id,"action":action,"target_id":target_id,"state":"succeeded","code":"OK"}
        raise AppError(503,"OPS_AGENT_UNAVAILABLE","虚构已送达但客户端未收到回执")
    monkeypatch.setattr(agent_client,"call",agent)
    client, csrf=ops_user;headers={"X-CSRF-Token":csrf}
    assert _items(client.get(A+"/logs/web"))==short
    args={"action":"restart","target_id":"web"}
    p=_items(client.post(A+"/services/preview",json=args,headers=headers))
    jid=p["job_id"];assert p["disconnect_expected"] and len(jid)==32 and not mutations
    execute={**args,"confirm":True,"preview_token":p["preview_token"]}
    assert client.post(A+"/services/execute",json={**execute,"confirm":False},headers=headers).status_code==422
    # 授权信息与当前账号/目标绑定；另一位独立授权运维员不可使用别人的同意凭据。
    u=make_user("second_operator")
    with db_sessionmaker.begin() as db:
        role=db.scalar(select(Role).where(Role.name=="synthetic-ops"))
        db.add(UserRole(user_id=u.id,role_id=role.id))
    other,token=login("second_operator")
    assert other.post(A+"/services/execute",json=execute,headers={"X-CSRF-Token":token}).status_code in (403,409)
    with db_sessionmaker.begin() as db:
        j=Job(type="parse",status="running",payload={"private":PRIVATE});db.add(j);db.flush();active=j.id
    busy=client.post(A+"/services/execute",json=execute,headers=headers)
    assert busy.status_code==409 and busy.json()["code"]=="OPS_BUSY" and not mutations,busy.text
    with db_sessionmaker.begin() as db:db.get(Job,active).status="done"
    p=_items(client.post(A+"/services/preview",json=args,headers=headers))
    execute["preview_token"]=p["preview_token"];jid=p["job_id"]
    sent=client.post(A+"/services/execute",json=execute,headers=headers)
    assert sent.status_code==202 and sent.json()["state"]=="unconfirmed" and mutations==[jid],sent.text
    # 一旦发出，即便没有同步回执也不再发操作。新登录通过应用持久任务标识查宿主结果。
    new,csrf2=login("fixture_operator")
    history=_items(new.get(A+"/jobs"))
    assert any(item["job_id"]==jid for item in history["items"])
    recovered=_items(new.get(A+"/jobs/"+jid))
    assert recovered["state"]=="succeeded" and recovered["code"]=="OK"
    again=new.post(A+"/services/execute",json=execute,headers={"X-CSRF-Token":csrf2})
    assert again.status_code in (200,202,409)
    assert mutations==[jid]
    with db_sessionmaker() as db:
        rows=[a for a in db.scalars(select(AuditLog)) if jid in (a.target_id or "") or jid in json.dumps(a.detail)]
        assert rows                         # 验证有受控审计记录，而非仅浏览器内存的“已提交”。
        _safe_text([a.detail for a in rows],execute["preview_token"])


def test_executor_reuses_receipt_with_and_without_result_code(
        ops_user, db_sessionmaker, monkeypatch, env):
    from app.ops import agent_client
    from app.security.errors import AppError

    args = {"action": "restart", "target_id": "web"}
    mutations = []
    offline = True

    def agent(action, *, target_id=None, job_id=None):
        if action == "status":
            return {"services": [{"id": "web", "state": "running", "health": "healthy", "actions": ["restart"]}]}
        if action == "job":
            if offline:
                raise AppError(503, "OPS_AGENT_UNAVAILABLE", "模拟断线")
            return {**args, "job_id": job_id, "state": "failed", "code": "BUSY"}
        assert action == "restart"
        mutations.append(job_id)
        return {**args, "job_id": job_id, "state": "queued", "code": "QUEUED"}

    monkeypatch.setattr(agent_client, "call", agent)
    client, csrf = ops_user
    headers = {"X-CSRF-Token": csrf}
    preview = _items(client.post(A+"/services/preview", json=args, headers=headers))
    jid = preview["job_id"]
    body = {**args, "confirm": True, "preview_token": preview["preview_token"]}

    def confirm():
        return _items(client.post(A+"/services/execute", json=body, headers=headers))

    assert confirm()["state"] == "queued"
    with db_sessionmaker.begin() as db:
        result = db.scalars(select(AuditLog).where(
            AuditLog.action == "ops_service_result", AuditLog.target_id == jid)).one()
        assert result.detail == {"state": "queued", "result_code": "QUEUED"}
        result.detail = {"state": "queued"}  # 旧审计过滤了通用 code，只留下状态。

    legacy = {**args, "job_id": jid, "state": "queued", "code": None}
    assert confirm() == legacy
    assert _items(client.get(A+"/jobs/"+jid)) == legacy
    assert _items(client.get(A+"/jobs"))["items"] == [legacy]
    offline = False
    failed = {**args, "job_id": jid, "state": "failed", "code": "BUSY"}
    assert _items(client.get(A+"/jobs/"+jid)) == failed
    assert confirm() == failed
    assert mutations == [jid]


def test_log_transport_drops_nonaggregate_data_and_missing_socket_fails_closed(tmp_path, monkeypatch):
    from app.ops import agent_client
    from app.security.errors import AppError
    monkeypatch.setattr(agent_client,"SOCKET_PATH",tmp_path/"no-privileged-agent.sock")
    with pytest.raises(AppError) as absent:agent_client.call("status")
    assert absent.value.status==503
    subtotal={"target_id":"web","sampled_lines":2,"errors":1,"warnings":0,"other":1,"truncated":False}
    def wire(payload,wait):
        assert json.loads(payload)=={"action":"logs","target_id":"web"}
        return (json.dumps({"ok":True,"data":{**subtotal,"lines":[PRIVATE]}})+"\n").encode()
    monkeypatch.setattr(agent_client,"_exchange",wire)
    with pytest.raises(AppError) as invalid:agent_client.call("logs",target_id="web")
    assert invalid.value.status==503 and PRIVATE not in str(invalid.value)
