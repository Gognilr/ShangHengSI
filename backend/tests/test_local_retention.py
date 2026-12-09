"""V39-D-02 持久层与真实路由回归；文档均现场合成，不访问模型或生产文件。"""
import hashlib
import io
import tarfile
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest
from docx import Document
from sqlalchemy import delete, func, select, text, update

from app.backup import retention
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import DocNode, Finding, Job, LlmCall, ReviewRun, Task, TaskFile, UserRole
from app.tasks import pipeline
from tests.review_support import env  # noqa: F401
from tests.test_auth import _bind_desktop
from tests.test_backup import PASSWORD, _decrypt, _run

SESSIONS = "/api/v1/assistant/sessions"
NATIVE = "/api/v1/local-original/device"


def _doc(text):
    doc = Document()
    doc.add_paragraph(text)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def volumes(env, tmp_path, monkeypatch):
    # 与测试主密钥、现有长保留卷、数据库备份卷分别隔离。
    temp, backup = tmp_path / "ephemeral", tmp_path / "backup"
    temp.mkdir(); backup.mkdir()
    pw = tmp_path / "archive-password"
    pw.write_text(PASSWORD)
    monkeypatch.setenv("TEMP_FILES_DIR", str(temp))
    monkeypatch.setenv("BACKUP_DIR", str(backup))
    monkeypatch.setenv("BACKUP_PASSWORD_FILE", str(pw))
    get_settings.cache_clear()
    from app.redaction import ner
    monkeypatch.setattr(ner, "recognize", lambda text: [])
    yield temp, Path(get_settings().files_dir), backup
    get_settings.cache_clear()


def _lease(api, web, csrf):
    _, ds = _bind_desktop(web, csrf, api)
    return {"Authorization": "Bearer " + ds["device_token"]}


def _new_session(web, csrf):
    res = web.post(SESSIONS, headers={"X-CSRF-Token": csrf}, json={"purpose":"chat","review_intent":True})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _upload(api, auth, tid, data, **headers):
    return api.post(NATIVE + "/upload", content=data, headers={
        **auth, "Content-Type":"application/octet-stream", "X-Session-ID":tid,
        "X-File-SHA256":_sha(data), "X-File-Name":"fiction.docx", **headers})


@pytest.fixture
def local_file(api, make_user, login, volumes):
    owner = make_user("local_clerk")
    web, csrf = login(owner.username)
    tid = _new_session(web, csrf)
    auth = _lease(api, web, csrf)
    data = _doc("合成采购资料，交付后七日内验收。")
    assert web.get(NATIVE + "/context").status_code in (401,403)
    context = api.get(NATIVE + "/context", headers=auth)
    assert context.is_success and context.json()["owner_id"] == str(owner.id)
    res = _upload(api, auth, tid, data)
    assert res.is_success, res.text
    f = res.json()
    assert f["storage_mode"] == "local" and f["sha256"] == _sha(data) and f["size_bytes"] == len(data)
    return owner, web, csrf, tid, UUID(f["file_id"]), data, auth


def _expire(sm, fid):
    past = utcnow() - timedelta(hours=2)
    with sm.begin() as db:
        db.execute(update(TaskFile).where(TaskFile.id == fid).values(
            temp_last_used_at=past-timedelta(hours=24), temp_expires_at=past))


def _cleanup(sm):
    with sm() as db:
        db.execute(text("SET LOCAL lock_timeout = '3s'"))
        return retention.cleanup_expired_temp(db)


def test_expiry_lock_jobs_and_same_bytes_restore_only_temporary_lease(
        local_file, volumes, db_sessionmaker, make_user, login, api):
    owner, web, csrf, tid, fid, data, auth = local_file
    sm = db_sessionmaker
    temp, durable, _ = volumes
    src = f"{SESSIONS}/{tid}/files/{fid}"
    heads = {"X-CSRF-Token":csrf, "Content-Type":"application/octet-stream"}
    _expire(sm, fid)
    assert _cleanup(sm) == 0  # 上传后真实处理任务仍在队列，不能删。
    with sm() as db:
        job = db.scalars(select(Job).where(Job.type == "parse", Job.payload["task_id"].astext == tid)).one()
        pipeline.handle_parse(db, job.payload)
        job.status = "done"
        db.commit()
    with sm.begin() as db:
        t = db.get(Task, UUID(tid))
        run = ReviewRun(task_id=t.id, run_no=1, status="completed", stance=t.stance, source=t.source,
                        main_doc_type="contract", created_by=owner.id)
        db.add(run); db.flush()
        rid = run.id
        db.add(Finding(task_id=t.id,run_id=rid,seq=1,title="合成验收期限",category="commercial",
                       severity="medium",locs=["F1-P1"],missing=False,cite_status="verified",
                       problem="合成问题",suggestion="合成建议",handling_status="pending"))
        t.latest_run_id = rid
        t.status = "active"  # 工作台会话出完审核结果后仍是 active。
        db.get(TaskFile, fid).confirmed_at = utcnow()
        run.file_ids = [str(fid)]
        assert db.scalar(select(func.count()).select_from(DocNode).where(DocNode.file_id == fid)) > 0
    # 对这个已解析的真实文件执行“非下载”轮询：不能以读取会话/节点延长暂存。
    _expire(sm, fid)
    with sm() as db:
        f = db.get(TaskFile, fid)
        stamp = (f.temp_last_used_at, f.temp_expires_at)
    assert web.get(SESSIONS + "/" + tid).is_success
    assert web.get(src + "/nodes").json()["items"]
    with sm.begin() as locked:
        f = locked.scalar(select(TaskFile).where(TaskFile.id == fid).with_for_update())
        assert (f.temp_last_used_at, f.temp_expires_at) == stamp
        assert _cleanup(sm) == 0  # 另一事务持有原件行锁；清理应跳过，不等待也不误删。
    assert _cleanup(sm) == 1 and _cleanup(sm) == 0
    with sm() as db:
        f = db.get(TaskFile, fid)
        assert f.temp_deleted_at and not f.original_deleted_at
        assert f.storage_mode == "local" and f.sha256 == _sha(data)
        assert all(n.text_enc for n in db.scalars(select(DocNode).where(DocNode.file_id == fid)))
        assert db.get(ReviewRun,rid) and db.scalar(select(Finding.title).where(Finding.run_id == rid)) == "合成验收期限"
    assert not any(p.is_file() for p in temp.rglob("*"))
    assert web.get(src + "/nodes").json()["text_available"]
    report = web.get(f"/api/v1/runs/{rid}/report")
    assert report.is_success and Document(io.BytesIO(report.content)).paragraphs
    # 仅需本次原件的导出要停下，不能误报历史审核已删除。
    missing = web.get(f"/api/v1/runs/{rid}/annotated?file_seq=1")
    assert missing.status_code == 410 and missing.json()["code"] == "TEMP_ORIGINAL_REQUIRED", missing.text
    assert web.get(f"/api/v1/runs/{rid}").is_success
    other = make_user("other_review_admin", role="admin")
    foreign, foreign_csrf = login(other.username)
    assert foreign.post(src+"/reassociate",content=data,headers={**heads,"X-CSRF-Token":foreign_csrf}).status_code == 404
    assert _upload(api, _lease(api,foreign,foreign_csrf), tid, data).status_code == 404
    assert web.post(src+"/reassociate",content=data,headers={"Content-Type":"application/octet-stream"}).status_code == 403
    changed = web.post(src+"/reassociate",content=_doc("合成的另一稿"),headers=heads)
    assert changed.status_code == 409 and changed.json()["code"] == "FILE_SHA256_MISMATCH"
    with sm() as db:
        assert db.get(TaskFile, fid).temp_deleted_at is not None
    restored = web.post(src+"/reassociate",content=data,headers={**heads,"X-File-SHA256":_sha(data)})
    assert restored.is_success, restored.text
    with sm() as db:
        f = db.get(TaskFile,fid)
        assert not f.temp_deleted_at and f.temp_expires_at > utcnow()
        assert (f.storage_mode, f.sha256) == ("local",_sha(data))
        assert db.scalar(select(func.count()).select_from(LlmCall)) == 0
    # 报告从结果生成不续期；重新生成批注需要原件，确实会刷新空闲期。
    before = utcnow() - timedelta(hours=1)
    with sm.begin() as db:
        f = db.get(TaskFile, fid)
        f.temp_last_used_at, f.temp_expires_at = before, before + timedelta(hours=24)
    assert web.get(f"/api/v1/runs/{rid}/report").is_success
    with sm() as db:
        assert db.get(TaskFile,fid).temp_last_used_at == before
    assert web.get(f"/api/v1/runs/{rid}/annotated?file_seq=1").is_success
    with sm() as db:
        f = db.get(TaskFile,fid)
        assert f.temp_last_used_at > before and f.temp_expires_at > before + timedelta(hours=24)
    assert not any(p.is_file() for p in durable.rglob("*"))
    # 显式选择新稿才建立下一稿；不同 SHA 不能替换原来的结果或身份。
    updated = _doc("合成新稿：在十四日内验收。")
    draft = web.post(src+"/new-local-draft", content=updated, headers={**heads,"X-File-Name":"new-draft.docx"})
    assert draft.is_success, draft.text
    with sm() as db:
        new = db.get(TaskFile, UUID(draft.json()["file_id"]))
        assert new.id != fid and new.prev_file_id == fid and new.storage_mode == "local"
        assert new.sha256 == _sha(updated) and db.get(TaskFile,fid).sha256 == _sha(data)
        assert db.get(ReviewRun,rid).file_ids == [str(fid)]


def test_native_authority_and_actual_archive_splits_server_and_temporary_originals(
        local_file,volumes,api,make_user,login,db_sessionmaker):
    _,web,csrf,tid,fid,data,auth = local_file
    temp,durable,backup = volumes
    archived_session = _new_session(web,csrf)
    other = _doc("合成长保留文件")
    res = web.post(f"{SESSIONS}/{archived_session}/files",files=[("files",("server.docx",other))],headers={"X-CSRF-Token":csrf})
    assert res.is_success, res.text
    server_detail = res.json()["files"][0]
    assert server_detail["storage_mode"] == "server"
    assert {"sha256", "storage_key", "converted_storage_key"}.isdisjoint(server_detail)
    local_detail = web.get(f"{SESSIONS}/{tid}").json()["files"][0]
    assert local_detail["storage_mode"] == "local" and local_detail["sha256"] == _sha(data)
    assert {"storage_key", "converted_storage_key"}.isdisjoint(local_detail)
    no_perm = make_user("native_denied")
    denied_web, denied_csrf = login(no_perm.username)
    denied = _lease(api,denied_web,denied_csrf)
    with db_sessionmaker.begin() as db:
        db.execute(delete(UserRole).where(UserRole.user_id == no_perm.id))
    assert api.get(NATIVE+"/context",headers=denied).status_code == 403
    assert _upload(api,auth,tid,data,**{"X-File-SHA256":"0"*64}).status_code == 409
    with db_sessionmaker() as db:
        f = db.get(TaskFile,fid)
        local_key = f.storage_key
        server = db.scalar(select(TaskFile).where(TaskFile.task_id == UUID(archived_session)))
        assert server.storage_mode == "server"
        server_key = server.storage_key
    encrypted = [p for p in temp.rglob("*") if p.is_file()]
    assert encrypted and all(data not in p.read_bytes() for p in encrypted)
    assert {p.name for p in durable.rglob("*") if p.is_file()} == {server_key}
    rec = _run(db_sessionmaker)
    assert rec.status == "success", rec.error_message
    with tarfile.open(fileobj=io.BytesIO(_decrypt(backup / rec.file_name)),mode="r:") as tar:
        names = tar.getnames()
        assert {n for n in names if n.startswith("files/")} == {"files/"+server_key}
        assert not any(local_key in n for n in names)
        dump = backup / "verify.dump"
        dump.write_bytes(tar.extractfile("db.dump").read())
    from app.backup.references import dump_file_keys
    assert dump_file_keys(dump) == {server_key}


def test_reassociation_holds_the_same_file_lock_as_expiry(local_file, db_sessionmaker):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from sqlalchemy import event

    _,web,csrf,tid,fid,data,_ = local_file
    with db_sessionmaker.begin() as db:
        db.execute(update(Job).where(Job.payload["task_id"].astext == tid).values(status="done"))
        # 处理已结束；让这一行只因正在续传而受到保护。
        db.get(Task, UUID(tid)).status = "reviewed"
        engine = db.get_bind()
    _expire(db_sessionmaker, fid)
    locked, release = Event(), Event()

    def pause_after_lock(conn,cursor,statement,parameters,context,many):
        sql = statement.lower()
        if "task_files" in sql and "for update" in sql and "skip locked" not in sql and not locked.is_set():
            locked.set()
            if not release.wait(8): raise AssertionError("重传持有行锁时清理必须跳过，不得阻塞")

    event.listen(engine, "after_cursor_execute", pause_after_lock)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            upload = pool.submit(web.post, f"{SESSIONS}/{tid}/files/{fid}/reassociate", content=data,
                                 headers={"X-CSRF-Token":csrf,"Content-Type":"application/octet-stream"})
            try:
                assert locked.wait(6), "原件恢复须先锁住匹配的文件行"
                assert _cleanup(db_sessionmaker) == 0
            finally:
                release.set()
            res = upload.result(timeout=8)
            assert res.is_success, res.text
    finally:
        release.set()
        event.remove(engine,"after_cursor_execute",pause_after_lock)
    assert _cleanup(db_sessionmaker) == 0
    with db_sessionmaker() as db:
        f = db.get(TaskFile,fid)
        assert f.temp_expires_at > utcnow() and f.temp_deleted_at is None and f.sha256 == _sha(data)
