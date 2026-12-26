"""V2-C-07：虚构数据的主密钥轮换、续做、抽查和安全输出。"""
from pathlib import Path

import pytest
from sqlalchemy import Column, LargeBinary, MetaData, Table, Integer, select, update

from app import cli
from app.config import get_settings
from app.db.base import Base
from app.db.models import LlmModel, Setting, Task, RedactionTerm, RedactionExclusion, NerNodeResult, LocalFinding, ReviewRun, Finding
from app.security import crypto
from tests.review_support import ready_task  # noqa: F401

@pytest.fixture
def env(tmp_path, monkeypatch, db_sessionmaker):
    import os
    key = tmp_path / "master_key"
    key.write_bytes(os.urandom(32))
    monkeypatch.setenv("APP_MASTER_KEY_FILE", str(key))
    monkeypatch.setenv("FILES_DIR", str(tmp_path / "files"))
    get_settings.cache_clear()
    crypto.get_master_key.cache_clear()
    with db_sessionmaker() as db:
        db.add(LlmModel(display_name="轮换测试", base_url="https://mock.example.test/v1",
                        api_key_enc=crypto.encrypt_text("sk-test-0123456789"), model_name="mock",
                        for_review=True, for_assist=True))
        db.commit()
    yield
    get_settings.cache_clear()
    crypto.get_master_key.cache_clear()


pytestmark = pytest.mark.usefixtures("env")


@pytest.fixture
def rotation(db_engine, db_sessionmaker, make_user, ready_task, tmp_path, monkeypatch):
    from app.redaction import ner
    # 只替换本测试无关的 GLiNER 推理；实际解析、加密落库及下方虚构 NER 密文照常轮换。
    monkeypatch.setattr(ner, "recognize", lambda text: [])
    owner = make_user("rotate_owner")
    task = ready_task(owner, user_note="虚构轮换补充说明")
    with db_sessionmaker() as db:
        db.add(RedactionTerm(kind="custom", category="CUSTOM", term_hash="b"*64,
                             term_enc=crypto.encrypt_text("虚构敏感词")))
        db.add(RedactionExclusion(task_id=task.id,loc="NOTE",category="PERSON",text_enc=crypto.encrypt_text("虚构人名")))
        db.add(NerNodeResult(task_id=task.id,loc="VIRTUAL",data_enc=crypto.encrypt_text('{"virtual":true}')))
        db.add(LocalFinding(task_id=task.id,check_code="L-INFO",severity="low",detail_enc=crypto.encrypt_text("虚构本地发现"),ai_summary="虚构摘要"))
        run = ReviewRun(task_id=task.id,run_no=1,status="completed",stance="sales",source="outgoing",main_doc_type="contract",created_by=owner.id)
        db.add(run)
        db.flush()
        db.add(Finding(task_id=task.id,run_id=run.id,seq=1,title="虚构问题",category="legal",severity="low",
                       cite_status="verified",problem="虚构描述",quote_snapshot_enc=crypto.encrypt_text("虚构引用")))
        db.commit()
    old = crypto.get_master_key()
    new = b"N" * 32
    old_file, new_file = tmp_path / "old", tmp_path / "new"
    old_file.write_bytes(old)
    new_file.write_bytes(new)
    new_file.chmod(0o600)
    files = Path(get_settings().files_dir)
    before = {}
    # 给所有加密列所在的现有行留基线；额外表覆盖所有元数据列及跨批次。
    with db_engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            columns = [c for c in table.c if c.name.endswith("_enc")]
            for row in conn.execute(select(table)).mappings() if columns else []:
                pk = tuple(row[c.name] for c in table.primary_key)
                for col in columns:
                    if row[col.name] is not None:
                        before[(table.name, pk, col.name)] = crypto.decrypt(row[col.name], key=old)
    originals = {p.name: crypto.decrypt_file(p, key=old) for p in files.iterdir()}
    with db_engine.connect() as conn:
        business = {table.name: [dict(row) for row in conn.execute(select(table).order_by(*table.primary_key)).mappings()]
                    for table in Base.metadata.sorted_tables}
    return dict(engine=db_engine, sm=db_sessionmaker, task=task, old=old, new=new,
                old_file=old_file, new_file=new_file, files=files, before=before, originals=originals, business=business)


def assert_rotated(data):
    with data["engine"].connect() as conn:
        for (table_name, pk, name), expected in data["before"].items():
            table = Base.metadata.tables[table_name]
            where = [col == value for col, value in zip(table.primary_key, pk)]
            blob = conn.execute(select(table.c[name]).where(*where)).scalar_one()
            assert crypto.decrypt(blob, key=data["new"]) == expected
            with pytest.raises(crypto.DecryptionError):
                crypto.decrypt(blob, key=data["old"])
        value = conn.execute(select(LlmModel.api_key_enc)).scalar_one()
        assert crypto.decrypt_text(value, key=data["new"]) == "sk-test-0123456789"
        with pytest.raises(crypto.DecryptionError):
            crypto.decrypt(value, key=data["old"])
        for table in Base.metadata.sorted_tables:
            after = [dict(row) for row in conn.execute(select(table).order_by(*table.primary_key)).mappings()]
            before = data["business"][table.name]
            assert len(after) == len(before)
            for previous, current in zip(before, after):
                for name in previous:
                    if not name.endswith("_enc") and not (table.name == "settings" and previous["key"] == "model.api_key_enc" and name == "value"):
                        assert current[name] == previous[name], (table.name, name)
    for name, expected in data["originals"].items():
        assert crypto.decrypt_file(data["files"] / name, key=data["new"]) == expected
        with pytest.raises(crypto.DecryptionError):
            crypto.decrypt_file(data["files"] / name, key=data["old"])


def test_v2c07_rotate_all_and_verify(rotation, capsys, caplog):
    from app.security import rotate
    d = rotation
    audio = d['files'] / ('f' * 32)
    crypto.encrypt_stream(audio, [b'fictional-audio'], key=d['old'])
    rotate.rotate_key(d["engine"], d["files"], d["old"], d["new"])
    assert list(crypto.decrypt_stream(audio, key=d['new'])) == [b'fictional-audio']
    assert_rotated(d)
    rotate.verify_key(d["engine"], d["files"], d["new"])
    with pytest.raises(rotate.RotationError):
        rotate.verify_key(d["engine"], d["files"], d["old"])
    # 新密钥可解的密文完全跳过，重复执行不再生成新 nonce。
    saved = {p.name: p.read_bytes() for p in d["files"].iterdir()}
    rotate.rotate_key(d["engine"], d["files"], d["old"], d["new"])
    assert saved == {p.name: p.read_bytes() for p in d["files"].iterdir()}
    captured = capsys.readouterr()
    output = captured.out + captured.err + caplog.text
    assert "虚构轮换补充说明" not in output and "sk-test-0123456789" not in output
    assert repr(d["old"]) not in output and repr(d["new"]) not in output


def test_v2c07_resume_committed_batches(rotation, monkeypatch):
    from app.security import rotate
    d = rotation
    calls = []
    def stop_after_second_batch():
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("虚构中断")
    monkeypatch.setattr(rotate, "_after_batch", stop_after_second_batch)
    with pytest.raises(RuntimeError, match="虚构中断"):
        rotate.rotate_key(d["engine"], d["files"], d["old"], d["new"], batch_size=1)
    monkeypatch.setattr(rotate, "_after_batch", lambda: None)
    rotate.rotate_key(d["engine"], d["files"], d["old"], d["new"], batch_size=1)
    assert_rotated(d)


def test_v2c07_metadata_includes_future_columns(rotation):
    from app.security import rotate
    expected = {"doc_nodes.text_enc", "redaction_maps.map_enc", "redaction_terms.term_enc",
                "local_findings.detail_enc", "findings.quote_snapshot_enc", "tasks.user_note_enc",
                "redaction_exclusions.text_enc", "llm_models.api_key_enc"}
    expected |= {'standard_templates.name_enc','review_runs.template_name_snapshot_enc','law_import_files.data_enc'}
    expected |= {'standard_clauses.'+name+'_enc' for name in ('title','text','stance','acceptable','escalate')}
    assert expected <= {f"{col.table.name}.{col.name}" for col in rotate.encrypted_columns()}
    # 使用真正的数据库扩展表验证发现、批量处理和抽查，而非固定列名单。
    metadata = MetaData()
    future = Table("rotation_future", metadata, Column("id", Integer, primary_key=True),
                   Column("extra_enc", LargeBinary))
    d = rotation
    future.create(d["engine"])
    Base.metadata._add_table(future.name, None, future)
    try:
        with d["engine"].begin() as conn:
            conn.execute(future.insert(), [{"id": i, "extra_enc": crypto.encrypt(b"fictional-future", key=d["old"])} for i in range(1, 503)])
        assert future.c.extra_enc in rotate.encrypted_columns()
        rotate.rotate_key(d["engine"], d["files"], d["old"], d["new"])
        with d["engine"].connect() as conn:
            for blob in conn.execute(select(future.c.extra_enc)).scalars():
                assert crypto.decrypt(blob, key=d["new"]) == b"fictional-future"
        # 每列最多 20 条，序号 21 的损坏不在抽查样本；全量轮换仍须发现。
        with d["engine"].begin() as conn:
            conn.execute(update(future).where(future.c.id == 21).values(extra_enc=b"outside-sample"))
        rotate.verify_key(d["engine"], d["files"], d["new"])
        with pytest.raises(rotate.RotationError, match="rotation_future.*21"):
            rotate.rotate_key(d["engine"], d["files"], d["old"], d["new"])
    finally:
        Base.metadata.remove(future)
        future.drop(d["engine"])


# V2Q-75（C-09 审核修订）：只处理按存储规则命名的原件，其他条目不读不改；不合格原件在改库前报错。




def test_v39_live_temp_stream_rotation_and_disposable_missing_copy(db_engine, db_sessionmaker, make_user, tmp_path):
    from app.db.models import TaskFile
    from app.security import rotate

    owner = make_user("cache_rotation")
    long_dir, cache = tmp_path / "long", tmp_path / "cache"
    long_dir.mkdir()
    cache.mkdir()
    primary, converted, gone = "1" * 32, "2" * 32, "3" * 32
    old, new = crypto.get_master_key(), b"Z" * 32
    for key in (primary, converted):
        crypto.encrypt_stream(cache / key, [b"fictional-", b"stream"], key=old)
    with db_sessionmaker() as db:
        task = Task(owner_id=owner.id, title="临时卷轮换", stance="sales", source="outgoing",
                    policy="local_only", status="completed_local")
        db.add(task)
        db.flush()
        for seq, key, derivative in ((1, primary, converted), (2, gone, None)):
            db.add(TaskFile(task_id=task.id, seq=seq, is_main=seq == 1, original_name="虚构.doc", ext="doc",
                            size_bytes=16, sha256="0" * 64, storage_key=key, converted_storage_key=derivative,
                            storage_mode="local"))
        db.commit()
    rotate.rotate_key(db_engine, long_dir, old, new, temp_files_dir=cache, batch_size=1)
    rotate.verify_key(db_engine, long_dir, new)
    for key in (primary, converted):
        assert b"".join(crypto.decrypt_stream(cache / key, key=new)) == b"fictional-stream"
    with db_sessionmaker() as db:
        a, b = db.scalars(select(TaskFile).order_by(TaskFile.seq)).all()
        assert a.temp_deleted_at is None and b.temp_deleted_at is not None
        assert a.original_deleted_at is None and b.original_deleted_at is None
    assert not list(long_dir.iterdir())


def test_v39_invoice_lookup_after_rotation_and_index_verification(db_engine, tmp_path):
    from app.security import rotate

    # 独立 RFC 5869/SHA-256 固定向量：域标识/编码变动不能静默改写历史索引格式。
    assert crypto.invoice_identity_hmac("digital:00000000000000000001", key=bytes(range(32))) == (
        "ea7ac79547a025099cb52b9706c7b514a0785d7fb7e2311d6ca636c4b43c4661"
    )
    table = Base.metadata.tables["invoice_identities"]
    old, new = crypto.get_master_key(), b"I" * 32
    canonicals = ["digital:00000000000000000001", "traditional:000000000001:00000002"]
    files = tmp_path / "invoice-rotation"
    files.mkdir()
    with db_engine.begin() as conn:
        for canonical in canonicals:
            conn.execute(table.insert().values(
                canonical_enc=crypto.encrypt_text(canonical, key=old),
                identity_hmac=crypto.invoice_identity_hmac(canonical, key=old),
                summary_enc=crypto.encrypt_text("虚构票面摘要", key=old),
            ))
    rotate.verify_key(db_engine, files, old)
    rotate.rotate_key(db_engine, files, old, new, batch_size=1)
    rotate.verify_key(db_engine, files, new)

    def snapshot():
        with db_engine.connect() as conn:
            return conn.execute(select(table).order_by(table.c.id)).mappings().all()

    for canonical in canonicals:
        with db_engine.connect() as conn:
            def lookup(key):
                return conn.execute(select(table).where(
                    table.c.identity_hmac == crypto.invoice_identity_hmac(canonical, key=key)
                )).mappings().one_or_none()
            assert lookup(old) is None
            hit = lookup(new)
            assert crypto.decrypt_text(hit["canonical_enc"], key=new) == canonical
            assert crypto.decrypt_text(hit["summary_enc"], key=new) == "虚构票面摘要"

    before = snapshot()
    rotate.rotate_key(db_engine, files, old, new, batch_size=1)
    assert snapshot() == before  # 重跑不改 nonce，也不漂移 HMAC。
    with db_engine.begin() as conn:
        conn.execute(update(table).where(table.c.id == before[0]["id"]).values(identity_hmac="0" * 64))
    with pytest.raises(rotate.RotationError, match="发票身份索引校验失败"):
        rotate.verify_key(db_engine, files, new)


def test_prd_a03_llm_call_bodies_rotate_and_clear_legacy_plaintext(db_engine, db_sessionmaker, tmp_path):
    """验收 2：主密钥轮换重加密 llm_calls 密文并将遗留明文用新密钥加密后清空，绝不回退明文。"""
    from app.db.models import LlmCall
    from app.llm import gateway
    from app.security import rotate

    old, new = crypto.get_master_key(), b"L" * 32
    files = tmp_path / "llm-rotation"
    files.mkdir()
    with db_sessionmaker() as db:
        c1 = LlmCall(
            purpose="review", model_name="m", status="sent",
            request_text_enc=crypto.encrypt_text("ENC_REQ_BODY_A03", key=old),
            response_text_enc=crypto.encrypt_text("ENC_RESP_BODY_A03", key=old),
            request_chars=16,
        )
        c2 = LlmCall(
            purpose="review", model_name="m", status="sent",
            request_text="LEGACY_PLAIN_REQ_A03", response_text="LEGACY_PLAIN_RESP_A03",
        )
        db.add_all([c1, c2])
        db.commit()
        ids = (c1.id, c2.id)

    rotate.rotate_key(db_engine, files, old, new, batch_size=1)
    rotate.verify_key(db_engine, files, new)

    with db_sessionmaker() as db:
        r1, r2 = db.get(LlmCall, ids[0]), db.get(LlmCall, ids[1])
        assert r1.request_text is None and r1.response_text is None
        assert r2.request_text is None and r2.response_text is None
        assert gateway.read_call_request_text(r1, key=new) == "ENC_REQ_BODY_A03"
        assert gateway.read_call_response_text(r1, key=new) == "ENC_RESP_BODY_A03"
        assert gateway.read_call_request_text(r2, key=new) == "LEGACY_PLAIN_REQ_A03"
        assert gateway.read_call_response_text(r2, key=new) == "LEGACY_PLAIN_RESP_A03"
        with pytest.raises(crypto.DecryptionError):
            gateway.read_call_request_text(r1, key=old)


def test_v39_rotation_atomic_when_identity_keys_exchange(db_engine, tmp_path, monkeypatch):
    from app.security import rotate
    from uuid import UUID

    table = Base.metadata.tables["invoice_identities"]
    old, new = crypto.get_master_key(), b"X" * 32
    files = tmp_path / "invoice-exchange"
    files.mkdir()
    rows = ["fictional:00001", "fictional:00002"]
    digest = {s: crypto.invoice_identity_hmac(s, key=old) for s in rows}
    with db_engine.begin() as conn:
        for i, s in enumerate(rows, 1):
            conn.execute(table.insert().values(id=UUID(int=i), canonical_enc=crypto.encrypt_text(s, key=old),
                                               identity_hmac=digest[s] if i == 1 else "0" * 64))

    # 第二行损坏：即使第一行已处理，外部仍只能看到旧索引 + 旧密文。
    with pytest.raises(rotate.RotationError, match="发票身份索引校验失败"):
        rotate.rotate_key(db_engine, files, old, new, batch_size=1)
    with db_engine.begin() as conn:
        first = conn.execute(select(table).where(table.c.id == UUID(int=1))).mappings().one()
        assert first["identity_hmac"] == digest[rows[0]]
        assert crypto.decrypt_text(first["canonical_enc"], key=old) == rows[0]
        conn.execute(update(table).where(table.c.id == UUID(int=2)).values(identity_hmac=digest[rows[1]]))

    # 人为制造新旧索引互换，确定性覆盖立即唯一约束（不用等待随机碰撞）。
    swapped = {rows[0]: digest[rows[1]], rows[1]: digest[rows[0]]}
    real_hmac = crypto.invoice_identity_hmac
    monkeypatch.setattr(crypto, "invoice_identity_hmac",
                        lambda s, *, key: swapped[s] if key == new else real_hmac(s, key=key))
    rotate.rotate_key(db_engine, files, old, new, batch_size=1)
    rotate.verify_key(db_engine, files, new)
    with db_engine.connect() as conn:
        for i, s in enumerate(rows, 1):
            assert conn.scalar(select(table.c.id).where(table.c.identity_hmac == swapped[s])) == UUID(int=i)
