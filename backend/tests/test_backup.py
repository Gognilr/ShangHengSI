"""备份流程、触发与解密命令（SPEC 16.2、16.3、T-16，设计 docs/design/M7.md 3.3–3.5）。

使用真实测试库和 pg_dump；BACKUP_DIR、FILES_DIR、备份密码文件都在临时目录。全部内容虚构。
"""
import hashlib
import io
import json
import logging
import os
import subprocess
import tarfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app import cli
from app.admin.settings_store import set_setting
from app.backup import job as backup_job
from app.backup import service
from app.backup.archive import decrypt_stream
from app.config import get_settings
from app.db import jobs
from app.db.models import AuditLog, BackupRecord, Job, Task, TaskFile
from app.tasks import service as tasks

PASSWORD = "fictive-backup-password-2026"
SH = timezone(timedelta(hours=8))
T0 = datetime(2026, 10, 22, 2, 0, tzinfo=SH)
KEY_A = "a" * 32
KEY_B = "0123456789abcdef" * 2


@pytest.fixture
def env(tmp_path, monkeypatch):
    backup_dir = tmp_path / "backup"
    files_dir = tmp_path / "files"
    backup_dir.mkdir()
    files_dir.mkdir()
    (files_dir / KEY_A).write_bytes(b"encrypted-original-A" * 10)
    (files_dir / KEY_B).write_bytes(os.urandom(3000))
    (files_dir / (KEY_A + ".tmp")).write_bytes(b"half written")
    (files_dir / "README").write_bytes(b"not an original")
    pw = tmp_path / "backup_password"
    pw.write_text(PASSWORD + "\n", encoding="utf-8")
    monkeypatch.setenv("BACKUP_DIR", str(backup_dir))
    monkeypatch.setenv("FILES_DIR", str(files_dir))
    monkeypatch.setenv("BACKUP_PASSWORD_FILE", str(pw))
    monkeypatch.setenv("TZ", "Asia/Shanghai")
    get_settings.cache_clear()
    yield {"backup": backup_dir, "files": files_dir, "pw": pw, "tmp": tmp_path}
    get_settings.cache_clear()


def _run(sm, now=T0, trigger="manual", user_id=None):
    with sm() as db:
        return service.run_backup(db, trigger=trigger, user_id=user_id, now=now)


def _names(d: Path) -> set[str]:
    return {p.name for p in d.iterdir()}


def _decrypt(path: Path) -> bytes:
    out = io.BytesIO()
    with open(path, "rb") as f:
        decrypt_stream(f, out, PASSWORD.encode())
    return out.getvalue()


# ---------------------------------------------------------------- 成功


def test_backup_success_layout_contents_and_record(env, db_sessionmaker, make_user, tmp_path):
    admin = make_user("backup_admin", role="admin")
    rec = _run(db_sessionmaker, user_id=admin.id)
    name = "aireview_20261022_0200.bak"
    assert rec.status == "success" and rec.file_name == name and rec.trigger == "manual"
    assert rec.db_bytes > 0 and rec.dir_free_bytes is not None
    assert rec.dir_bytes == sum(p.stat().st_size for p in env["backup"].iterdir() if p.is_file())
    assert _names(env["backup"]) == {name, name + ".sha256"}  # 无 .tmp、无 .work
    bak = env["backup"] / name
    data = bak.read_bytes()
    assert rec.size_bytes == len(data) and rec.sha256 == hashlib.sha256(data).hexdigest()
    assert (env["backup"] / (name + ".sha256")).read_text() == f"{rec.sha256}  {name}\n"
    assert subprocess.run(["sha256sum", "-c", name + ".sha256"], cwd=env["backup"],
                          capture_output=True).returncode == 0
    # Q-120：.bak、.sha256 为 0640，组 aireview 可读以便 SFTP 拉取
    assert oct(bak.stat().st_mode & 0o777) == "0o640"
    assert oct((env["backup"] / (name + ".sha256")).stat().st_mode & 0o777) == "0o640"

    with tarfile.open(fileobj=io.BytesIO(_decrypt(bak)), mode="r:") as tar:
        names = tar.getnames()
        assert names[0] == "manifest.json"
        assert sorted(names) == sorted(["manifest.json", "db.dump", f"files/{KEY_A}", f"files/{KEY_B}"])
        manifest = json.loads(tar.extractfile("manifest.json").read())
        assert manifest["format"] == 1 and manifest["file_count"] == 2 and manifest["task_count"] == 0
        assert manifest["db_dump"] == "db.dump" and manifest["app_version"]
        for key in (KEY_A, KEY_B):
            assert tar.extractfile(f"files/{key}").read() == (env["files"] / key).read_bytes()
        dump = tmp_path / "db.dump"
        dump.write_bytes(tar.extractfile("db.dump").read())
    listed = subprocess.run(["pg_restore", "--list", str(dump)], capture_output=True, text=True)
    assert listed.returncode == 0 and "TABLE public tasks" in listed.stdout

    with db_sessionmaker() as db:
        logs = db.scalars(select(AuditLog).where(AuditLog.action == "backup_run")).all()
        assert [(a.user_id, a.target_type, a.target_id, a.detail) for a in logs] == [
            (admin.id, "backup", str(rec.id), {"trigger": "manual", "status": "success"})]


def test_v39_local_refs_never_become_backup_members(env, db_sessionmaker, make_user):
    owner = make_user("temp_backup_owner")
    # 模拟误放到长期卷中的同名副本；只按扫描目录、不看快照模式会误打进包。
    local, converted = "c" * 32, "d" * 32
    (env["files"] / local).write_bytes(b"fictional-cache-only")
    with db_sessionmaker() as db:
        task = Task(owner_id=owner.id, title="虚构临时保留", stance="sales", source="outgoing",
                    policy="local_only", status="completed_local")
        db.add(task)
        db.flush()
        db.add(TaskFile(task_id=task.id, seq=1, is_main=True, original_name="虚构.doc", ext="doc",
                        size_bytes=7, sha256="0" * 64, storage_key=local, converted_storage_key=converted,
                        storage_mode="local", temp_last_used_at=T0, temp_expires_at=T0 + timedelta(hours=24)))
        db.commit()
    result = _run(db_sessionmaker)
    assert result.status == "success"  # 临时转换件不存在，不是持久化引用缺失。
    with tarfile.open(fileobj=io.BytesIO(_decrypt(env["backup"] / result.file_name))) as archive:
        assert set(archive.getnames()) == {"manifest.json", "db.dump", f"files/{KEY_A}", f"files/{KEY_B}"}


# ---------------------------------------------------------------- 失败


def _assert_failed(env, sm, message: str, *, extra: set[str] = frozenset()):
    with sm() as db:
        rec = db.scalars(select(BackupRecord).order_by(BackupRecord.id.desc())).first()
        assert rec.status == "failed" and rec.error_message == message and rec.finished_at is not None
        assert rec.file_name is None
        assert rec.db_bytes is rec.dir_bytes is rec.dir_free_bytes is None
        audit = db.scalars(select(AuditLog).where(AuditLog.action == "backup_run")).all()[-1]
        assert audit.detail == {"trigger": "manual", "status": "failed"}
    assert _names(env["backup"]) == set(extra)


def test_backup_fails_when_original_is_deleted_after_snapshot(env, db_sessionmaker, make_user, monkeypatch):
    owner = make_user("backup_owner")
    with db_sessionmaker() as db:
        set_setting(db, "backup.keep", 1, user_id=owner.id)
        task = Task(owner_id=owner.id, title="虚构备份任务", stance="sales", source="outgoing",
                    policy="ai", status="reviewed")
        db.add(task)
        db.flush()
        task_id = task.id
        db.add(TaskFile(task_id=task_id, seq=1, is_main=True, original_name="虚构.docx", ext="docx",
                        size_bytes=1, sha256="0" * 64, storage_key=KEY_A))
        db.commit()

    old = _run(db_sessionmaker)
    assert old.status == "success"
    old_names = {old.file_name, old.file_name + ".sha256"}
    old_contents = {name: (env["backup"] / name).read_bytes() for name in old_names}
    enumerate_originals = service._original_files

    def delete_after_enumeration(directory):
        files = enumerate_originals(directory)
        with db_sessionmaker() as db:
            tasks.delete_task(db, db.get(Task, task_id), owner, None)
        return files

    monkeypatch.setattr(service, "_original_files", delete_after_enumeration)
    _run(db_sessionmaker, now=T0 + timedelta(minutes=1))
    _assert_failed(env, db_sessionmaker, "备份缺少数据库快照引用的原件（1 件），请重新备份", extra=old_names)
    assert {name: (env["backup"] / name).read_bytes() for name in old_names} == old_contents


def test_pg_dump_failure(env, db_sessionmaker, monkeypatch):
    (env["backup"] / "aireview_20261001_0200.bak").write_bytes(b"old")
    with db_sessionmaker() as db:
        set_setting(db, "backup.keep", 1, None)
        db.commit()
    monkeypatch.setattr(service.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1))
    rec = _run(db_sessionmaker)
    assert rec.status == "failed"
    # 失败时不轮换
    _assert_failed(env, db_sessionmaker, "数据库导出失败（返回码 1）", extra={"aireview_20261001_0200.bak"})


# ---------------------------------------------------------------- 触发


def test_check_schedule_once_per_local_day(env, db_sessionmaker):
    # jobs.created_at 取数据库当前时间，所以“今天”用真实的当天
    today = datetime.now(SH).replace(second=0, microsecond=0)
    with db_sessionmaker() as db:
        set_setting(db, "backup.time", "02:00", None)
        db.commit()
        assert backup_job.check_schedule(db, today.replace(hour=1, minute=59)) is False
        assert backup_job.check_schedule(db, today.replace(hour=2, minute=0)) is True
        job = db.scalars(select(Job)).one()
        assert job.type == "backup" and job.payload == {"trigger": "schedule", "user_id": None}
        job.status = "done"
        db.commit()
        # 同一天不再入队；修改时间后当天已做过的不重做
        assert backup_job.check_schedule(db, today.replace(hour=9, minute=0)) is False
        set_setting(db, "backup.time", "08:00", None)
        db.commit()
        assert backup_job.check_schedule(db, today.replace(hour=9, minute=0)) is False
        # 第二天到点再入队
        assert backup_job.check_schedule(db, today.replace(hour=8, minute=1) + timedelta(days=1)) is True
        assert len(db.scalars(select(Job)).all()) == 2


def test_handler_registered_and_runs(env, db_sessionmaker, make_user):
    from app import worker

    assert worker.HANDLERS["backup"] is backup_job.handle_backup
    assert "backup_schedule" in worker._PERIODIC
    admin = make_user("sched_admin", role="admin")
    with db_sessionmaker() as db:
        backup_job.handle_backup(db, {"trigger": "manual", "user_id": str(admin.id)})
        with pytest.raises(ValueError):
            backup_job.handle_backup(db, {"trigger": "other"})
    with db_sessionmaker() as db:
        rec = db.scalars(select(BackupRecord)).one()
        assert rec.status == "success" and rec.trigger == "manual"


# ---------------------------------------------------------------- 解密命令


def test_decrypt_backup_cli(env, db_sessionmaker, capsys):
    rec = _run(db_sessionmaker)
    bak = env["backup"] / rec.file_name
    out = env["tmp"] / "restore.tar"
    assert cli.main(["decrypt-backup", "--in", str(bak), "--out", str(out), "--password-file", str(env["pw"])]) == 0
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    with tarfile.open(out) as tar:
        assert "db.dump" in tar.getnames()
    # 默认读 BACKUP_PASSWORD_FILE；输出已存在时拒绝
    assert cli.main(["decrypt-backup", "--in", str(bak), "--out", str(out)]) == 1
    assert "已存在" in capsys.readouterr().err
    out2 = env["tmp"] / "restore2.tar"
    assert cli.main(["decrypt-backup", "--in", str(bak), "--out", str(out2)]) == 0

    wrong = env["tmp"] / "wrong_pw"
    wrong.write_text("another-password-0001\n")
    out3 = env["tmp"] / "restore3.tar"
    assert cli.main(["decrypt-backup", "--in", str(bak), "--out", str(out3), "--password-file", str(wrong)]) == 1
    err = capsys.readouterr().err
    assert not out3.exists() and "密码不正确" in err and "another-password" not in err

    truncated = env["tmp"] / "cut.bak"
    truncated.write_bytes(bak.read_bytes()[:-5])
    assert cli.main(["decrypt-backup", "--in", str(truncated), "--out", str(out3)]) == 1
    assert not out3.exists()
    assert cli.main(["decrypt-backup", "--in", str(env["tmp"] / "none.bak"), "--out", str(out3)]) == 1


def test_backup_restores_into_fresh_database(env, db_sessionmaker, make_user, pg_url, tmp_path, monkeypatch):
    """备份中的 db.dump 能用 pg_restore 恢复到一个新库，数据一致（M8 恢复演练的前提）。"""
    import psycopg

    from tests.conftest import TEST_DATABASE_URL  # noqa: I001

    from app.backup import restore
    from app.db.models import DocNode
    from app.security import crypto
    owner = make_user("restore_check_user")
    blob = crypto.encrypt_text("虚构的历史节点", key=b"B" * 32)
    with db_sessionmaker() as db:
        task = Task(owner_id=owner.id, title="虚构恢复测试", stance="sales", source="outgoing",
                    policy="local_only", status="completed_local")
        db.add(task)
        db.flush()
        original = TaskFile(task_id=task.id, seq=1, is_main=True, original_name="虚构.docx", ext="docx",
                            size_bytes=8, sha256="0" * 64, storage_key="f" * 32, storage_mode="local",
                            temp_last_used_at=T0, temp_expires_at=T0 + timedelta(hours=24))
        db.add(original)
        db.flush()
        db.add(DocNode(task_id=task.id, file_id=original.id, loc="F1-P1", ord=1,
                       kind="paragraph", part="body", text_enc=blob))
        db.commit()
    rec = _run(db_sessionmaker)
    with tarfile.open(fileobj=io.BytesIO(_decrypt(env["backup"] / rec.file_name)), mode="r:") as tar:
        dump = tmp_path / "db.dump"
        dump.write_bytes(tar.extractfile("db.dump").read())
    name = "aireview_test_restore_" + uuid.uuid4().hex[:8]
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        url = db_sessionmaker.kw["bind"].url.set(database=name)
        pg_env = {"PATH": os.environ["PATH"], "PGHOST": url.host, "PGPORT": str(url.port or 5432),
                  "PGUSER": url.username, "PGPASSWORD": url.password, "PGDATABASE": name}
        r = subprocess.run(["pg_restore", "--no-owner", "--no-privileges", "-d", name, str(dump)], env=pg_env,
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-500:]
        monkeypatch.setenv("DATABASE_URL", pg_url)
        get_settings.cache_clear()
        restore._after_restore({}, name, files=2)
        with psycopg.connect(url.render_as_string(hide_password=False).replace("+psycopg", "")) as conn:
            assert conn.execute("SELECT username FROM users").fetchall() == [("restore_check_user",)]
            assert conn.execute("SELECT temp_deleted_at IS NOT NULL, original_deleted_at IS NULL FROM task_files").fetchone() == (True, True)
            assert bytes(conn.execute("SELECT text_enc FROM doc_nodes").fetchone()[0]) == blob
    finally:
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
