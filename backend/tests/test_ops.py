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
