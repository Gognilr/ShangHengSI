"""迁移：模型与迁移一致、任务删除级联，以及会在线上升级时改动已有数据的两个迁移。

需要一个可用的 PostgreSQL 16 实例：设置 TEST_DATABASE_URL（指向该实例上任意可连接的库，账号需有建库权限）。
每个测试会话新建一个独立的测试库，结束后删除，不触碰任何已有数据库。
未设置 TEST_DATABASE_URL 时整个文件跳过。
"""
import os
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from alembic import command
from alembic.config import Config

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="未设置 TEST_DATABASE_URL")


BACKEND_DIR = Path(__file__).resolve().parents[1]


def _url_for(dbname: str) -> str:
    """把 TEST_DATABASE_URL 中的库名换成 dbname。"""
    parts = urlsplit(ADMIN_URL)
    return urlunsplit(parts._replace(path="/" + dbname))


@pytest.fixture(scope="module")
def db_url():
    """新建独立的测试库，模块结束后删除。返回该库的连接串。"""
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    yield url
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _alembic(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def migrated(db_url):
    command.upgrade(_alembic(db_url), "head")
    with psycopg.connect(db_url, autocommit=True) as conn:
        yield conn


# ---------------------------------------------------------------- 结构


# ---------------------------------------------------------------- CHECK 约束与数据行为


def _insert_user(conn, role: str = "user") -> str:
    # 0038 之前 users 有 role 列（V31-U5F-07 改为 user_roles）
    legacy = conn.execute("SELECT 1 FROM information_schema.columns WHERE table_name='users' AND column_name='role'"
                          ).fetchone() is not None
    cols, vals = ("role, ", "%s, ") if legacy else ("", "")
    args = (f"u_{uuid.uuid4().hex[:8]}", role) if legacy else (f"u_{uuid.uuid4().hex[:8]}",)
    return conn.execute(
        f"INSERT INTO users (username, display_name, password_hash, {cols}created_at, updated_at) "
        f"VALUES (%s, 'x', 'h', {vals}now(), now()) RETURNING id", args,
    ).fetchone()[0]


def _insert_task(conn, owner) -> str:
    has_activity = conn.execute("SELECT 1 FROM information_schema.columns WHERE table_schema='public' "
                                "AND table_name='tasks' AND column_name='last_activity_at'").fetchone()
    extra_col, extra_value = (", last_activity_at", ", now()") if has_activity else ("", "")
    return conn.execute(
        f"INSERT INTO tasks (owner_id, title, stance, source, policy, status, created_at, updated_at{extra_col}) "
        f"VALUES (%s, 't', 'sales', 'outgoing', 'ai', 'parsing', now(), now(){extra_value}) RETURNING id",
        (owner,),
    ).fetchone()[0]


def test_deleting_task_cascades_to_all_children(migrated):
    owner = _insert_user(migrated)
    task = _insert_task(migrated, owner)
    c = migrated
    file_id = c.execute(
        "INSERT INTO task_files (task_id, seq, is_main, original_name, ext, size_bytes, sha256, storage_key, created_at) "
        "VALUES (%s, 1, true, 'a.docx', 'docx', 1, %s, 'k', now()) RETURNING id",
        (task, "0" * 64),
    ).fetchone()[0]
    c.execute(
        "INSERT INTO doc_nodes (task_id, file_id, loc, ord, kind, part) VALUES (%s, %s, 'F1-P1', 1, 'paragraph', 'body')",
        (task, file_id),
    )
    c.execute("INSERT INTO parties (task_id, code, role_label) VALUES (%s, 'A', '买方')", (task,))
    c.execute("INSERT INTO redaction_maps (task_id, map_enc, updated_at) VALUES (%s, '\\x00', now())", (task,))
    c.execute(
        "INSERT INTO redaction_items (task_id, loc, char_start, char_end, category, placeholder, detected_by) "
        "VALUES (%s, 'F1-P1', 0, 1, 'ORG', 'x', 'party')",
        (task,),
    )
    c.execute(
        "INSERT INTO redaction_suspects (task_id, loc, char_start, char_end, reason) VALUES (%s, 'F1-P1', 0, 1, 'capitalized')",
        (task,),
    )
    c.execute(
        "INSERT INTO local_findings (task_id, check_code, severity, detail_enc, ai_summary, created_at) "
        "VALUES (%s, 'L-01', 'high', '\\x00', 's', now())",
        (task,),
    )
    run_id = c.execute(
        "INSERT INTO review_runs (task_id, run_no, status, stance, source, main_doc_type, created_by, queued_at) "
        "VALUES (%s, 1, 'queued', 'sales', 'outgoing', 'contract', %s, now()) RETURNING id",
        (task, owner),
    ).fetchone()[0]
    c.execute(
        "INSERT INTO requirement_results (run_id, req_id, req_source, req_text, verdict) VALUES (%s, 'G-01', 'builtin', 't', 'ok')",
        (run_id,),
    )
    c.execute(
        "INSERT INTO findings (run_id, task_id, seq, title, category, severity, cite_status, problem) "
        "VALUES (%s, %s, 1, 't', 'legal', 'high', 'verified', 'p')",
        (run_id, task),
    )
    c.execute(
        "INSERT INTO chat_messages (task_id, role, content_redacted, created_at) VALUES (%s, 'user', 'q', now())",
        (task,),
    )
    # llm_calls 不设外键，任务删除后记录保留
    c.execute(
        "INSERT INTO llm_calls (task_id, purpose, model_name, status, created_at) VALUES (%s, 'review', 'm', 'sent', now())",
        (task,),
    )

    children = [
        "task_files", "doc_nodes", "parties", "redaction_maps", "redaction_items", "redaction_suspects",
        "local_findings", "review_runs", "findings", "chat_messages",
    ]
    for t in children:
        assert c.execute(f"SELECT count(*) FROM {t} WHERE task_id = %s", (task,)).fetchone()[0] == 1, t

    c.execute("DELETE FROM tasks WHERE id = %s", (task,))

    for t in children:
        assert c.execute(f"SELECT count(*) FROM {t} WHERE task_id = %s", (task,)).fetchone()[0] == 0, t
    assert c.execute("SELECT count(*) FROM requirement_results WHERE run_id = %s", (run_id,)).fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM llm_calls WHERE task_id = %s", (task,)).fetchone()[0] == 1


# ---------------------------------------------------------------- 模型与迁移一致、回滚


def test_models_match_migration(migrated, db_url):
    """ORM 模型与迁移结果不得有差异（自动比对不应再产生任何变更）。"""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import create_engine

    from app.db.base import Base
    from app.db.session import normalize_url

    engine = create_engine(normalize_url(db_url))
    try:
        with engine.connect() as conn:
            diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    finally:
        engine.dispose()
    assert diff == []


@pytest.mark.parametrize("legacy,original,tasks", [(False, None, False), (True, None, True),
                                                  (True, 30, True), (True, 45, True), (True, None, False)])
def test_v2c_0014_upgrade_safety_and_downgrade(legacy, original, tasks):
    """2.7 #11/12/14/16/17/18：users 判断旧库、原值保留、回填与降级。"""
    import json
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.backup.retention import run_retention
    from app.db.session import normalize_url

    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    try:
        command.upgrade(cfg, "0013")
        now = datetime.now(timezone.utc)
        ids = []
        with psycopg.connect(url, autocommit=True) as conn:
            owner = _insert_user(conn) if legacy else None
            if original is not None:
                conn.execute("INSERT INTO settings (key,value,updated_at) VALUES ('retention.original_days',%s,now())",
                             (json.dumps(original),))
            if tasks:
                for status, days in (("reviewed", 31), ("reviewed", 400), ("awaiting_confirm", 31)):
                    tid = _insert_task(conn, owner)
                    conn.execute("UPDATE tasks SET status=%s,last_completed_at=%s,updated_at=%s WHERE id=%s",
                                 (status, now-timedelta(days=days) if status == "reviewed" else None,
                                  now-timedelta(days=days), tid))
                    conn.execute("INSERT INTO task_files (task_id,seq,is_main,original_name,ext,size_bytes,sha256,storage_key,created_at) "
                                 "VALUES (%s,1,true,'虚构.docx','docx',1,repeat('0',64),%s,now())", (tid, uuid.uuid4().hex))
                    ids.append(tid)
            if legacy:
                conn.execute("INSERT INTO llm_calls (purpose,model_name,status,request_text,created_at) VALUES "
                             "('review','mock','sent','脱敏正文',%s)", (now-timedelta(days=200),))
                conn.execute("INSERT INTO audit_logs (action,created_at) VALUES ('task_delete',%s)",
                             (now-timedelta(days=400),))
        command.upgrade(cfg, "0014")
        with psycopg.connect(url, autocommit=True) as conn:
            values = dict(conn.execute("SELECT key,value FROM settings WHERE key LIKE 'retention.%'").fetchall())
            if not legacy:
                assert values == {}
            else:
                assert values == {"retention.original_days": original or 0, "retention.result_days": 0,
                                  "retention.outbound_days": 0, "retention.audit_days": 0,
                                  "retention.unfinished_days": 0, "retention.review_pending": True}
            if tasks:
                assert conn.execute("SELECT count(*) FROM tasks WHERE last_activity_at IS DISTINCT FROM "
                                    "coalesce(last_completed_at,updated_at,created_at)").fetchone()[0] == 0
        if legacy:
            # E-04：当前清理代码只在已完成迁移的库上运行；0014 的原断言仍在上方验证。
            command.upgrade(cfg, "head")
            engine = create_engine(normalize_url(url))
            try:
                with Session(engine) as db:
                    run_retention(db, now)
            finally:
                engine.dispose()
            with psycopg.connect(url, autocommit=True) as conn:
                assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == len(ids)
                assert conn.execute("SELECT request_text FROM llm_calls").fetchone()[0] == "脱敏正文"
                assert conn.execute("SELECT count(*) FROM audit_logs WHERE action='task_delete'").fetchone()[0] == 1
                deleted = conn.execute("SELECT count(*) FROM task_files WHERE original_deleted_at IS NOT NULL").fetchone()[0]
                assert deleted == (2 if original == 30 else 1 if original == 45 else 0)
            command.downgrade(cfg, "0014")
        command.downgrade(cfg, "0013")
        with psycopg.connect(url, autocommit=True) as conn:
            assert conn.execute("SELECT column_name FROM information_schema.columns WHERE table_name='tasks' "
                                "AND column_name='last_activity_at'").fetchone() is None
            values = dict(conn.execute("SELECT key,value FROM settings WHERE key LIKE 'retention.%'").fetchall())
            assert values == ({"retention.original_days": original or 0} if legacy else {})
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.mark.parametrize('conflict', [False, True])
def test_t42_11_builtin_laws_migration_preserves_existing_and_edits(conflict):
    from datetime import date
    expected = {
        '合同法': ('1999-03-15', '2021-01-01', '民法典'),
        '担保法': ('1995-06-30', '2021-01-01', '民法典'),
        '物权法': ('2007-03-16', '2021-01-01', '民法典'),
        '民法通则': ('2009-08-27', '2021-01-01', '民法典'),
        '民法总则': ('2017-03-15', '2021-01-01', '民法典'),
        '侵权责任法': ('2009-12-26', '2021-01-01', '民法典'),
        '中外合资经营企业法': ('2016-09-03', '2020-01-01', '外商投资法'),
        '中外合作经营企业法': ('2017-11-04', '2020-01-01', '外商投资法'),
        '外资企业法': ('2016-09-03', '2020-01-01', '外商投资法'),
        '经济合同法': (None, '1999-10-01', '民法典'),
        '涉外经济合同法': (None, '1999-10-01', '民法典'),
        '技术合同法': (None, '1999-10-01', '民法典'),
    }
    prefix = '中华人民共和国'
    name = 'aireview_test_'+uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url, cfg = _url_for(name), _alembic(_url_for(name))
    try:
        command.upgrade(cfg, '0017')
        with psycopg.connect(url, autocommit=True) as conn:
            if conflict:
                conn.execute("INSERT INTO laws(title,category,status,source,published_on,created_at,updated_at) "
                             "VALUES('中华人民共和国合同法','司法解释','valid','import','1999-03-15',now(),now())")
        command.upgrade(cfg, '0018')
        with psycopg.connect(url, autocommit=True) as conn:
            rows = conn.execute('SELECT title,published_on,repealed_on,replaced_by,category,status,source, '
                                'created_at=updated_at FROM laws ORDER BY id').fetchall()
            assert len(rows) == 12
            for title, published, repeal, replacement, category, status, source, equal in rows:
                if conflict and title == prefix+'合同法':
                    assert (category, status, source, repeal, replacement) == ('司法解释', 'valid', 'import', None, None)
                    continue
                p, r, by = expected[title.removeprefix(prefix)]
                assert (published, repeal, replacement) == (date.fromisoformat(p) if p else None,
                                                           date.fromisoformat(r), prefix+by)
                assert (category, status, source, equal) == ('法律', 'repealed', 'builtin', True)
            conn.execute("UPDATE laws SET updated_at=created_at+interval '1 second',replaced_by='示例新规定' "
                         "WHERE title='中华人民共和国担保法'")
            conn.execute("UPDATE laws SET source='import' WHERE title='中华人民共和国物权法'")
        command.downgrade(cfg, '0017')
        with psycopg.connect(url, autocommit=True) as conn:
            titles = {r[0] for r in conn.execute('SELECT title FROM laws')}
            assert titles == {prefix+'担保法', prefix+'物权法'} | ({prefix+'合同法'} if conflict else set())
        command.upgrade(cfg, '0018')
        with psycopg.connect(url, autocommit=True) as conn:
            assert conn.execute('SELECT count(*) FROM laws').fetchone()[0] == 12
            assert conn.execute("SELECT replaced_by FROM laws WHERE title='中华人民共和国担保法'").fetchone()[0] == '示例新规定'
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')




@pytest.mark.parametrize("configured", [True, False])
def test_v3b_models_upgrade(configured):
    import base64
    import json
    from decimal import Decimal
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    blob = b"fictional-already-encrypted-key"
    try:
        command.upgrade(cfg, "0024")
        with psycopg.connect(url, autocommit=True) as conn:
            values = {"model.user_daily_cap": 7, "model.temperature": 0.25}
            if configured:
                values.update({"model.base_url": "https://mock.example.test/v1", "model.name": "x"*50,
                               "model.api_key_enc": base64.b64encode(blob).decode()})
            for key, value in values.items():
                conn.execute("INSERT INTO settings(key,value,updated_at) VALUES(%s,%s,now())", (key,json.dumps(value)))
            conn.execute("INSERT INTO llm_calls(purpose,model_name,status,created_at) VALUES('review','old','sent',now())")
            owner = _insert_user(conn)
            task = _insert_task(conn, owner)
            conn.execute("INSERT INTO review_runs(task_id,run_no,status,stance,source,main_doc_type,created_by,queued_at) "
                         "VALUES(%s,1,'queued','sales','outgoing','contract',%s,now())", (task,owner))
        command.upgrade(cfg, "head")
        with psycopg.connect(url, autocommit=True) as conn:
            rows = conn.execute("SELECT id,display_name,api_key_enc,temperature,enabled,for_review,for_assist,structured_ok FROM llm_models").fetchall()
            defaults = dict(conn.execute("SELECT key,value FROM settings WHERE key LIKE 'model.%'").fetchall())
            mid = rows[0][0] if configured else None
            assert defaults == {"model.user_daily_cap": 7, "model.default_review_id": mid, "model.default_assist_id": mid}
            assert conn.execute("SELECT model_id FROM llm_calls").fetchone()[0] == mid
            assert conn.execute("SELECT model_id FROM review_runs").fetchone()[0] == mid
            if configured:
                assert rows[0][1:] == ("x"*40, blob, Decimal("0.25"), True, True, True, True)
            else:
                assert rows == []
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_u5f07_roles_migration_keeps_permissions():
    """0038：原单一角色迁入内置角色，权限不变；降级还原原角色。"""
    from app.security.permissions import BUILTIN, LEGACY_ROLES
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    try:
        command.upgrade(cfg, "0037")
        with psycopg.connect(url, autocommit=True) as conn:
            ids = {role: str(_insert_user(conn, role)) for role in LEGACY_ROLES}
        command.upgrade(cfg, "0038")
        with psycopg.connect(url, autocommit=True) as conn:
            for role, uid in ids.items():
                rows = conn.execute("SELECT r.builtin, r.permissions FROM user_roles ur JOIN roles r ON r.id = ur.role_id "
                                    "WHERE ur.user_id = %s", (uid,)).fetchall()
                assert sorted(b for b, _ in rows) == sorted(LEGACY_ROLES[role])
                later = {"content.bid_categories", "use.invoice_batch", "use.templates", "use.kb", "sys.audit"}  # 0049/0076 后续加入
                expected = {p for k in LEGACY_ROLES[role] for p in BUILTIN[k][1]} - later
                if 'biz_admin' not in LEGACY_ROLES[role]:  # 0079 之前仅业务管理员默认查阅
                    expected.discard('content.laws')
                assert {p for _, perms in rows for p in perms} == expected
        command.downgrade(cfg, "0037")
        with psycopg.connect(url, autocommit=True) as conn:
            back = dict(conn.execute("SELECT id::text, role FROM users").fetchall())
            assert back == {uid: role for role, uid in ids.items()}
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_0066_keeps_installed_roles_and_grants_unchanged():
    """包含已调整的内置角色、自定义角色和角色成员的旧库：升级只建查重域。"""
    explicit = {"use.invoice_folder", "content.invoice_audit", "sys.invoice_oa", "sys.ops"}
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    try:
        command.upgrade(cfg, "0065")
        with psycopg.connect(url, autocommit=True) as conn:
            uid = _insert_user(conn)
            conn.execute("""UPDATE roles SET permissions = '["use.export"]' WHERE builtin = 'user'""")
            rid = conn.execute("""
                INSERT INTO roles(name,permissions,created_at,updated_at)
                VALUES ('虚构归档员','["use.export"]',now(),now()) RETURNING id
            """).fetchone()[0]
            conn.execute("INSERT INTO user_roles(user_id,role_id) VALUES (%s,%s)", (uid, rid))
            read_roles = "SELECT id,name,builtin,permissions FROM roles ORDER BY id"
            read_grants = "SELECT user_id,role_id FROM user_roles ORDER BY user_id,role_id"
            before = conn.execute(read_roles).fetchall()
            assignments = conn.execute(read_grants).fetchall()
        command.upgrade(cfg, "0066")
        with psycopg.connect(url, autocommit=True) as conn:
            after = conn.execute(read_roles).fetchall()
            assert after == before
            assert all(explicit.isdisjoint(permissions) for _, _, _, permissions in after)
            assert conn.execute(read_grants).fetchall() == assignments
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_0069_existing_originals_remain_permanent_and_keep_deletion_history():
    """已有正常/已清理原件都保留原语义，绝不因升级被当作本地临时副本。"""
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    try:
        command.upgrade(cfg, "0068")
        with psycopg.connect(url, autocommit=True) as conn:
            task = _insert_task(conn, _insert_user(conn))
            for seq, deleted in ((1, False), (2, True)):
                conn.execute("""
                    INSERT INTO task_files(task_id,seq,is_main,original_name,ext,size_bytes,sha256,
                                           storage_key,original_deleted_at,created_at)
                    VALUES (%s,%s,%s,'虚构.docx','docx',1,repeat('0',64),%s,
                            CASE WHEN %s THEN now() ELSE NULL END,now())
                """, (task, seq, seq == 1, uuid.uuid4().hex, deleted))
            legacy = "SELECT id,storage_key,original_deleted_at FROM task_files WHERE task_id=%s ORDER BY seq"
            before = conn.execute(legacy, (task,)).fetchall()
        command.upgrade(cfg, "0069")
        with psycopg.connect(url, autocommit=True) as conn:
            assert conn.execute(legacy, (task,)).fetchall() == before
            modes = conn.execute("""
                SELECT storage_mode,temp_last_used_at,temp_expires_at,temp_deleted_at
                FROM task_files WHERE task_id=%s ORDER BY seq
            """, (task,)).fetchall()
            assert modes == [("server", None, None, None)] * 2
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_0074_keeps_existing_account_and_task_on_upgrade_and_rollback():
    """仅操作自行生成的临时库。旧账号不猜测归属，回退不删除用户或任务。"""
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    try:
        command.upgrade(cfg, "0073")
        with psycopg.connect(url, autocommit=True) as db:
            owner = _insert_user(db)
            task = _insert_task(db, owner)
            role = db.execute("SELECT id FROM roles WHERE builtin='user'").fetchone()[0]
            db.execute("INSERT INTO user_roles(user_id,role_id) VALUES (%s,%s)", (owner, role))
        command.upgrade(cfg, "0074")
        with psycopg.connect(url, autocommit=True) as db:
            assert db.execute("SELECT department_id FROM users WHERE id=%s", (owner,)).fetchone() == (None,)
            company = db.execute("INSERT INTO account_companies(name) VALUES ('虚构公司') RETURNING id").fetchone()[0]
            dept = db.execute("INSERT INTO account_departments(company_id,name) VALUES (%s,'财务部') RETURNING id",
                              (company,)).fetchone()[0]
            db.execute("UPDATE users SET department_id=%s WHERE id=%s", (dept, owner))
        command.downgrade(cfg, "0073")
        with psycopg.connect(url, autocommit=True) as db:
            assert db.execute("SELECT owner_id FROM tasks WHERE id=%s", (task,)).fetchone() == (owner,)
            assert db.execute("SELECT role_id FROM user_roles WHERE user_id=%s", (owner,)).fetchone() == (role,)
            assert db.execute("SELECT to_regclass('account_departments')").fetchone() == (None,)
        command.upgrade(cfg, "head")
        with psycopg.connect(url, autocommit=True) as db:
            assert db.execute("SELECT department_id FROM users WHERE id=%s", (owner,)).fetchone() == (None,)
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_0080_law_evidence_does_not_backfill_or_overwrite_legacy_refs():
    """旧快照以及原文定位、法规警告保持独立；回退只移除新列。"""
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    try:
        command.upgrade(cfg, "0079")
        with psycopg.connect(url, autocommit=True) as db:
            owner = _insert_user(db)
            task = _insert_task(db, owner)
            run = db.execute("""
                INSERT INTO review_runs(task_id,run_no,status,stance,source,main_doc_type,created_by,queued_at)
                VALUES (%s,1,'queued','sales','outgoing','contract',%s,now()) RETURNING id
            """, (task, owner)).fetchone()[0]
            key = db.execute("""
                INSERT INTO findings(run_id,task_id,seq,title,category,severity,cite_status,problem,law_refs,law_unverified)
                VALUES (%s,%s,1,'虚构问题','legal','high','verified','核对期限',
                        '[{"title":"示例条例","article_no":null,"text":"历史段落"}]',true) RETURNING id
            """, (run, task)).fetchone()[0]
            read = 'SELECT law_refs,law_unverified,cite_status FROM findings WHERE id=%s'
            before = db.execute(read, (key,)).fetchone()
        command.upgrade(cfg, "0080")
        with psycopg.connect(url, autocommit=True) as db:
            assert db.execute(read, (key,)).fetchone() == before
            assert db.execute('SELECT law_verification IS NULL FROM findings WHERE id=%s', (key,)).fetchone() == (True,)
            db.execute("""UPDATE findings SET law_verification='{"schema":1,"items":[]}' WHERE id=%s""", (key,))
        command.downgrade(cfg, "0079")
        with psycopg.connect(url, autocommit=True) as db:
            assert db.execute(read, (key,)).fetchone() == before
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_0084_scoped_exclusions_marks_legacy_without_losing_rows():
    """PRD-B03：0083 存量无位置 redaction_exclusions 升级到 0084 后自动标 legacy，原有行不丢失。"""
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    try:
        command.upgrade(cfg, "0083")
        with psycopg.connect(url, autocommit=True) as db:
            owner = _insert_user(db)
            task = _insert_task(db, owner)
            eid = db.execute(
                "INSERT INTO redaction_exclusions(task_id, loc, text_enc, category, created_by, created_at) "
                "VALUES (%s, 'F1-P1', '\\x01', 'PHONE', %s, now()) RETURNING id",
                (task, owner),
            ).fetchone()[0]
        command.upgrade(cfg, "0084")
        with psycopg.connect(url, autocommit=True) as db:
            row = db.execute(
                "SELECT scope, file_id, char_start, char_end, material_version, content_hash, grant_token, run_id, expires_at "
                "FROM redaction_exclusions WHERE id=%s",
                (eid,),
            ).fetchone()
            assert row == ("legacy", None, None, None, None, None, None, None, None)
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_0085_account_recovery_upgrade_preserves_users_and_enforces_status_check():
    """PRD-A02：0084 升级到 0085 保留存量账号，新增恢复码与恢复工单表及状态约束。"""
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    try:
        command.upgrade(cfg, "0084")
        with psycopg.connect(url, autocommit=True) as db:
            owner = _insert_user(db)
        command.upgrade(cfg, "0085")
        with psycopg.connect(url, autocommit=True) as db:
            assert db.execute("SELECT id FROM users WHERE id=%s", (owner,)).fetchone() == (owner,)
            assert db.execute("SELECT to_regclass('user_recovery_codes')").fetchone() == ("user_recovery_codes",)
            assert db.execute("SELECT to_regclass('account_recovery_requests')").fetchone() == ("account_recovery_requests",)
            with pytest.raises(psycopg.errors.CheckViolation):
                db.execute(
                    "INSERT INTO account_recovery_requests(user_id, status, created_at, expires_at, updated_at) "
                    "VALUES (%s, 'invalid_status', now(), now(), now())",
                    (owner,),
                )
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_0086_encrypt_llm_call_bodies_upgrade_backfills_chars():
    """PRD-A03：0085 升级到 0086 为 llm_calls 新增加密列并回填存量请求字数，blocked 恒为 0。"""
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    try:
        command.upgrade(cfg, "0085")
        with psycopg.connect(url, autocommit=True) as db:
            sent_id = db.execute(
                "INSERT INTO llm_calls (purpose, model_name, status, request_text, response_text, created_at) "
                "VALUES ('review', 'm', 'sent', '旧版请求正文', '旧版回复', now()) RETURNING id"
            ).fetchone()[0]
            blk_id = db.execute(
                "INSERT INTO llm_calls (purpose, model_name, status, request_text, block_reason, created_at) "
                "VALUES ('review', 'm', 'blocked', NULL, 'PHONE@1', now()) RETURNING id"
            ).fetchone()[0]
        command.upgrade(cfg, "0086")
        with psycopg.connect(url, autocommit=True) as db:
            sent_row = db.execute(
                "SELECT request_chars, request_text_enc, response_text_enc, error_code, body_cleared_at "
                "FROM llm_calls WHERE id=%s",
                (sent_id,),
            ).fetchone()
            assert sent_row == (6, None, None, None, None)
            blk_row = db.execute("SELECT request_chars FROM llm_calls WHERE id=%s", (blk_id,)).fetchone()
            assert blk_row == (0,)
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_0087_review_evidence_upgrade_does_not_invent_historical_snapshots():
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    try:
        command.upgrade(cfg, "0086")
        with psycopg.connect(url, autocommit=True) as db:
            call_id = db.execute("INSERT INTO llm_calls (purpose, model_name, status, created_at) "
                                 "VALUES ('review', 'mock', 'sent', now()) RETURNING id").fetchone()[0]
        command.upgrade(cfg, "0087")
        with psycopg.connect(url, autocommit=True) as db:
            assert db.execute("SELECT restore_enc FROM llm_calls WHERE id=%s", (call_id,)).fetchone() == (None,)
            cols = db.execute("SELECT table_name, column_name FROM information_schema.columns "
                              "WHERE column_name IN ('restore_call_id','local_checks_enc','restore_enc')").fetchall()
            assert set(cols) == {("chat_messages","restore_call_id"), ("findings","restore_call_id"), ("review_runs","local_checks_enc"), ("llm_calls","restore_enc")}
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_0088_remote_assist_upgrade_and_constraints():
    """SI-02A：0087 升级到 0088 创建 assist_presences 与 assist_sessions 及状态约束，回退干净移除。"""
    name = "aireview_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _url_for(name)
    cfg = _alembic(url)
    try:
        command.upgrade(cfg, "0087")
        with psycopg.connect(url, autocommit=True) as db:
            owner = _insert_user(db)
        command.upgrade(cfg, "0088")
        with psycopg.connect(url, autocommit=True) as db:
            assert db.execute("SELECT to_regclass('assist_presences')").fetchone() == ("assist_presences",)
            assert db.execute("SELECT to_regclass('assist_sessions')").fetchone() == ("assist_sessions",)
            with pytest.raises(psycopg.errors.CheckViolation):
                db.execute(
                    "INSERT INTO assist_sessions("
                    "admin_user_id, admin_device_name, admin_instance_id, "
                    "target_user_id, target_device_name, target_instance_id, "
                    "requested_mode, reason_category, status, created_at, invite_expires_at"
                    ") VALUES (%s, 'a', 'i1', %s, 'b', 'i2', 'view_only', 'print_issue', 'bad_status', now(), now())",
                    (owner, owner),
                )
        command.downgrade(cfg, "0087")
        with psycopg.connect(url, autocommit=True) as db:
            assert db.execute("SELECT to_regclass('assist_presences')").fetchone() == (None,)
            assert db.execute("SELECT to_regclass('assist_sessions')").fetchone() == (None,)
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
