"""批注版真实接口：虚构任务、模拟转换，不调用模型或 converter。"""
import io
import json
from datetime import timedelta
from pathlib import Path
from zipfile import ZipFile

import pytest
from docx import Document
from sqlalchemy import delete, select

from app.admin.settings_store import set_setting
from app.backup.retention import run_retention
from app.db.base import utcnow
from app.db.models import AuditLog, DocNode, Finding, LocalFinding, RedactionMap, ReviewRun, Task, TaskFile
from app.export import annotated_docx
from app.parsing.docx import parse_docx
from app.security import crypto
from app.tasks import pipeline, storage
from app.tasks.service import delete_task
from tests.review_support import env  # noqa: F401

pytestmark = pytest.mark.usefixtures("env")


def test_annotation_integrity_notice(case, login, db_sessionmaker):
    user, _, rid, _, _ = case
    with db_sessionmaker() as db:
        row = db.scalar(select(Finding).where(Finding.run_id == rid, Finding.seq == 1))
        row.problem = '客户A和[客户_C]待核对'
        db.commit()
    client, _ = login(user.username)
    response = client.get(f'/api/v1/runs/{rid}/annotated?file_seq=1')
    assert response.status_code == 200, response.text
    comments = '\n'.join(c.text for c in Document(io.BytesIO(response.content)).comments)
    assert '有 2 处文字未能还原' in comments and '客户A' in comments and '[客户_C]' in comments


@pytest.fixture
def case(make_user, db_sessionmaker):
    user = make_user("annotated-owner")
    doc = Document()
    doc.add_paragraph("星河虚构公司应按期交货。")
    doc.add_paragraph("未约定争议解决方式。")
    stream = io.BytesIO()
    doc.save(stream)
    data = stream.getvalue()
    with db_sessionmaker() as db:
        task = Task(owner_id=user.id, title="虚构合同", stance="sales", source="outgoing", policy="ai", status="reviewed")
        db.add(task)
        db.flush()
        key, digest = storage.save_original(data)
        file = TaskFile(task_id=task.id, seq=1, is_main=True, original_name="虚构合同.docx", ext="docx",
                        size_bytes=len(data), sha256=digest, storage_key=key)
        db.add(file)
        db.flush()
        for n in parse_docx(data, 1).nodes:
            db.add(DocNode(task_id=task.id, file_id=file.id, loc=n.loc, ord=n.ord, kind=n.kind, part=n.part,
                           text_enc=crypto.encrypt_text(n.text)))
        db.add(RedactionMap(task_id=task.id, map_enc=crypto.encrypt_text(json.dumps({"[客户_A]": "星河虚构公司"}))))
        run = ReviewRun(task_id=task.id, run_no=1, status="completed", stance="sales", source="outgoing",
                        main_doc_type="contract", created_by=user.id)
        db.add(run)
        db.flush()
        for seq, loc, quote, status in [(1, "F1-P1", "[客户_A]应按期交货", "pending"),
                                         (2, "F1-P2", "不存在的原文", "pending"),
                                         (3, "F1-P1", "[客户_A]", "ignored")]:
            db.add(Finding(task_id=task.id, run_id=run.id, seq=seq, title="[客户_A]的义务", category="legal",
                           severity="high", locs=[loc], cite_status="unverified", quote_model=quote,
                           problem="[客户_A]责任不明确", suggestion="请[客户_A]明确", suggested_text="[客户_A]应及时履行",
                           basis="虚构合同依据", handling_status=status))
        db.add(LocalFinding(task_id=task.id, file_id=file.id, check_code="L-08", severity="medium",
                            locs=["F1-P1"], detail_enc=crypto.encrypt_text("[客户_A]的交期需核对"), ai_summary="虚构校验"))
        db.commit()
    return user, task.id, run.id, file.id, data


def test_law_consistency_in_history_word_and_assistant(case, login, make_user, db_sessionmaker, tmp_path):
    """02/07–12：复用同一条意见，走真实读取与两种导出入口，检查 OOXML 和来源快照。"""
    from types import SimpleNamespace
    from app.assistant import sources
    from app.db.models import LawArticle
    from app.laws.citations import snapshot, verify_findings
    from app.security.errors import NotFoundError
    from tests.test_law_citations import add_law, TITLE, TEXT

    user, tid, rid, fid, original = case
    root = f'/api/v1/runs/{rid}'
    with db_sessionmaker() as db:
        law = add_law(db, texts=((None, '无编号的审查时段落。'), ('第十二条', TEXT), ('第十二条之一', '不得增加价款。')))
        add_law(db, title='示例补充规定', texts=(('第二条', '仅限补查阅读的正文。'),))
        articles = db.scalars(select(LawArticle).where(LawArticle.law_id == law.id).order_by(LawArticle.seq)).all()
        f = db.scalar(select(Finding).where(Finding.run_id == rid, Finding.seq == 1))
        f.law_refs = [snapshot(law, a) for a in articles]
        f.basis = (f'《{TITLE}》第十二条：“供货人应在三日内交付清单。”'
                   f'《{TITLE}》第十二条之一：“得增加价款。”《示例补充规定》第二条。')
        verify_findings(db, [f])
        assert sum(i['quote_match'] == 'different' for i in f.law_verification['items']) == 2
        articles[1].text = '不可改写旧报告的新正文。'
        db.commit()
        message = SimpleNamespace(task_id=tid, finding_id=f.id, content_redacted='', extras={})
        task = db.get(Task, tid)
        listed, links = sources.build(db, task, message, f'《{TITLE}》第１２条、第十二条之一', {})
        assert [x['ref'] for x in listed] == ['LAW2', 'LAW3', 'LAW1']
        assert [x['ref'] for x in links] == ['LAW2', 'LAW3']
        assert '第 1 段' in listed[-1]['label'] and not listed[-1]['cited']
        assert sources.detail(db, task, message, 'LAW2')['text'] == TEXT
        assert not sources.build(db, task, message, f'《{TITLE}》（2021年修订）第十二条', {})[1]
        with pytest.raises(NotFoundError):
            sources.detail(db, task, message, 'LAW4')
        with pytest.raises(NotFoundError):
            sources.detail(db, SimpleNamespace(id=None), message, 'LAW2')
    client, _ = login(user.username)
    before = client.get(root).json()['findings'][0]
    assert before['law_refs'][1]['text'] == TEXT and before['law_verification']['local_refs']
    make_user('law-other', role='admin')
    other, _ = login('law-other')
    for path in ('', '/report', '/annotated?file_seq=1'):
        assert other.get(root + path).status_code == 404
    for name, path in (('report', '/report'), ('annotated', '/annotated?file_seq=1')):
        response = client.get(root + path)
        assert response.status_code == 200
        artifact = tmp_path / f'{name}.docx'
        artifact.write_bytes(response.content)
        doc = Document(artifact)
        if name == 'report':
            text = '\n'.join(cell.text for table in doc.tables for row in table.rows for cell in row.cells)
            assert TEXT in text and '无编号的审查时段落。' in text
        else:
            text = '\n'.join(c.text for c in doc.comments)
            annotated_docx.validate(original, response.content)
            assert TEXT not in text  # 短批注只有定位与核验警告
        assert text.count('引文不一致') >= 2 and '适用性须人工判断' in text
        assert '2020-03-01 公布' in text and '第 1 段' in text
        assert not any(token in text for token in ('仅限补查阅读', '不可改写', 'None', 'null'))
    assert client.get(root).json()['findings'][0]['law_verification'] == before['law_verification']
    assert storage.load_original(_file(db_sessionmaker, fid).storage_key) == original
    # 查阅授权被移除后，仍可看到本人的发送快照与结论，但没有补查正文或定位凭据。
    from app.db.models import Role, UserRole
    with db_sessionmaker() as db:
        for role in db.scalars(select(Role).join(UserRole).where(UserRole.user_id == user.id)):
            role.permissions = [p for p in role.permissions if p != 'content.laws']
        db.commit()
    limited = client.get(root).json()['findings'][0]
    assert limited['law_refs'] == before['law_refs']
    assert limited['law_verification']['local_refs'] == [] and '仅限补查阅读' not in json.dumps(limited, ensure_ascii=False)
    local = next(x for x in limited['law_verification']['items'] if x['origin'] == 'local_lookup')
    assert all(field not in local for field in ('law_id', 'article_id', 'local_index', 'fingerprint', 'seq'))


def test_r2_r4_merged_sources_survive_delta_and_word(case, login, db_sessionmaker):
    """同段去重 → 跨段 LAW1 重号 → 与上轮合并。验证真实保存、读取、报告及批注。"""
    from types import SimpleNamespace
    from app.db.models import LawArticle
    from app.export.report_docx import _basis_label, _law_summary
    from app.laws.citations import snapshot, verify_findings
    from app.review.delta import DeltaPlan, Prior
    from app.review.job import _save_delta
    from app.review.validate import ChunkOutcome, DocNodeView, _merge_duplicates, merge_reviews, validate_output
    from tests.test_law_citations import TITLE, add_law
    from tests.test_law_refs import ctx

    user, tid, rid, fid, original = case
    rule, wrong = '供货人不得转让合同。', '供货人可以转让合同。'
    citation = f'《{TITLE}》第三条：“{rule}”'
    with db_sessionmaker() as db:
        law = add_law(db, texts=(('第一条', '交付时附清单。'), ('第二条', '移交时应登记。'),
                                  ('第三条', rule), ('第四条', '补查正文不进入导出。'), ('第五条', '其他候选。')))
        sent = [snapshot(law, a) for a in db.scalars(select(LawArticle).where(
            LawArticle.law_id == law.id).order_by(LawArticle.seq))]
        candidate = SimpleNamespace(law_refs=[sent[0]], basis='参见 [LAW1]')
        verify_findings(db, [candidate])
        assert _basis_label(candidate) == '意见原文：'
        for include_sent_text in (False, True):
            summary = '\n'.join(_law_summary(candidate, include_sent_text=include_sent_text))
            assert '仅有参考候选' in summary and f'已发参考候选：《{TITLE}》第一条' in summary
            assert '依据：' not in summary and '意见引用' not in summary
            assert ('交付时附清单。' in summary) == include_sent_text

        prior = db.scalar(select(Finding).where(Finding.run_id == rid, Finding.seq == 1))
        prior.law_refs, prior.basis = [sent[0]], citation
        verify_findings(db, [prior])
        frozen = json.dumps(prior.law_verification, ensure_ascii=False, sort_keys=True)
        context = ctx(db.get(Task, tid))

        def chunk(rows, *opinions):
            context.law_refs = [dict(row, ref=f'LAW{i}') for i, row in enumerate(rows, 1)]
            raw = [dict(title=prior.title, category='法律', severity='中', locs=prior.locs, problem='核对约定',
                        law_refs=[r['ref'] for r in context.law_refs], **fields) for fields in opinions]
            review = validate_output(json.dumps(dict(findings=raw, requirement_results=[])), context,
                                     {'F1-P1': DocNodeView('F1-P1', '交货', '交货')}, defer_merge=True)
            verify_findings(db, review.findings)
            review.findings = _merge_duplicates(review.findings)
            assert len(review.findings) == 1
            return ChunkOutcome(None, review)

        a = chunk([sent[2]], dict(basis=citation), dict(basis=citation.replace(rule, wrong), impact=f'《{TITLE}》第四条'))
        b = chunk([sent[1], sent[4]], dict(basis=f'《{TITLE}》第二条'))
        merged = merge_reviews(context, [a, b])
        assert len(merged.findings) == 1
        context.delta = DeltaPlan(available=True, base_run=db.get(ReviewRun, rid), total_clauses=1,
                                  priors=[Prior(prior.id, prior.seq, 'unchanged', prior.locs)])
        run = ReviewRun(task_id=tid, run_no=2, status='running', stance='sales', source='outgoing',
                        main_doc_type='contract', created_by=user.id, scope='delta', base_run_id=rid, file_ids=[str(fid)])
        db.add(run)
        db.flush()
        _save_delta(db, run, context.task, context, merged, 2, [])
        assert run.status == 'completed'
        current = db.scalar(select(Finding).where(Finding.run_id == run.id))
        assert current.carry == 'unchanged' and current.basis == citation and current.law_unverified
        assert [r['seq'] for r in current.law_refs] == [1, 3, 2, 5]
        assert [r['seq'] for r in current.law_verification['local_refs']] == [3, 4]
        assert run.coverage['delta']['priors_unchanged'] == 1
        assert wrong not in json.dumps(current.law_verification, ensure_ascii=False)
        assert frozen == json.dumps(prior.law_verification, ensure_ascii=False, sort_keys=True)
        assert current.law_verification['checked_at'] == prior.law_verification['checked_at']
        for item in current.law_verification['items']:
            row = (current.law_refs[item['snapshot_index']] if item['origin'] == 'sent_ref'
                   else current.law_verification['local_refs'][item['local_index']])
            assert row['fingerprint'] == item['fingerprint']
            if item['seq'] == 5:
                assert item['ordinal'] == 4 and item['detached'] and 'candidate_only' in item['flags']
        root = f'/api/v1/runs/{run.id}'
    client, _ = login(user.username)
    detail = client.get(root).json()['findings'][0]['law_verification']
    separated = [i for i in detail['items'] if i.get('detached')]
    assert any(i['quote_match'] == 'different' for i in separated)
    assert all('opinion_quote' not in i for i in separated)
    for path in ['/report', '/annotated?file_seq=1']:
        response = client.get(root + path)
        assert response.status_code == 200
        doc = Document(io.BytesIO(response.content))
        if path == '/report':
            text = '\n'.join(c.text for t in doc.tables for r in t.rows for c in r.cells)
            assert '交付时附清单。' in text and f'依据：《{TITLE}》第一条' not in text
        else:
            annotated_docx.validate(original, response.content)
            text = '\n'.join(c.text for c in doc.comments)
        retained, marker, detached = text.partition('来自合并前的另一条意见，当前文字无法对应')
        assert marker and '引文字句相符' in retained and '引文不一致' not in retained
        assert '引用来源待核对' in retained and '已发参考候选' in retained and '意见引用' in retained
        assert f'意见引用：{citation}' in retained
        assert '引文不一致' in detached and '第五条' in detached
        assert wrong not in text and '补查正文不进入导出' not in text


def test_comments_restore_body_headers_and_audit(case, login, db_sessionmaker):
    user, tid, rid, fid, original = case
    client, _ = login(user.username)
    assert client.get(f"/api/v1/tasks/{tid}").json()["files"][0]["annotatable"] is True
    response = client.get(f"/api/v1/runs/{rid}/annotated?file_seq=1")
    assert response.status_code == 200, response.text
    assert response.headers["X-SI-Total"] == "3"
    assert response.headers["X-SI-Unanchored"] == "1"
    assert "filename*=UTF-8''" in response.headers["content-disposition"]
    doc = Document(io.BytesIO(response.content))
    assert len(doc.comments) == 3
    assert all(c.author == "商衡SI" and c.initials == "SI" for c in doc.comments)
    text = "\n".join(c.text for c in doc.comments)
    assert "星河虚构公司" in text and "[客户_A]" not in text
    assert "问题 3" not in text and "未能精确定位" in text and "本地校验" in text
    comments = list(doc.comments)
    assert "问题 1" in comments[0].text and "问题 2" in comments[1].text
    annotated_docx.validate(original, response.content)
    assert storage.load_original(_file(db_sessionmaker, fid).storage_key) == original
    with db_sessionmaker() as db:
        row = db.scalar(select(AuditLog).where(AuditLog.action == "export_annotated"))
        assert row.target_id == str(rid)
        assert row.detail == dict(run_no=1, file_seq=1, total=3, unanchored=1)


def _file(sm, fid):
    with sm() as db:
        return db.get(TaskFile, fid)


def test_owner_format_state_and_mismatch(case, make_user, login, db_sessionmaker, monkeypatch):
    user, tid, rid, fid, _ = case
    make_user("other", role="admin")
    other, _ = login("other")
    path = f"/api/v1/runs/{rid}/annotated?file_seq=1"
    assert other.get(path).status_code == 404
    client, _ = login(user.username)
    with db_sessionmaker() as db:
        db.get(TaskFile, fid).ext = "pdf"
        db.commit()
    assert client.get(path).status_code == 409
    with db_sessionmaker() as db:
        db.get(TaskFile, fid).ext = "docx"
        db.get(ReviewRun, rid).status = "running"
        db.commit()
    assert client.get(path).json()["message"] == "本轮尚未完成"
    with db_sessionmaker() as db:
        db.get(ReviewRun, rid).status = "partial"
        node = db.scalar(select(DocNode).where(DocNode.file_id == fid).limit(1))
        previous = node.text_enc
        node.text_enc = crypto.encrypt_text("改动一个字")
        db.commit()
    assert client.get(path).json()["code"] == "ANCHOR_MISMATCH"
    with db_sessionmaker() as db:
        node = db.scalar(select(DocNode).where(DocNode.file_id == fid).limit(1))
        node.text_enc = previous
        db.commit()
    def fail(*args):
        raise annotated_docx.AnnotationValidationError("BODY_TEXT_CHANGED")
    monkeypatch.setattr(annotated_docx, "validate", fail)
    assert client.get(path).json()["message"] == "生成批注版时校验未通过，未输出文件"
    with db_sessionmaker() as db:
        db.execute(delete(Finding).where(Finding.run_id == rid))
        db.execute(delete(LocalFinding).where(LocalFinding.task_id == tid))
        db.commit()
    assert client.get(path).json()["message"] == "本轮没有可批注的问题"


def test_annotation_follows_the_rounds_file_snapshot(case, login, db_sessionmaker):
    user, tid, old_rid, first_id, _ = case
    doc = Document()
    doc.add_paragraph("第二稿正文")
    stream = io.BytesIO()
    doc.save(stream)
    data = stream.getvalue()
    with db_sessionmaker() as db:
        key, digest = storage.save_original(data)
        second = TaskFile(task_id=tid, seq=2, is_main=False, original_name="第二稿.docx", ext="docx",
                          size_bytes=len(data), sha256=digest, storage_key=key)
        db.add(second)
        db.flush()
        for node in parse_docx(data, 2).nodes:
            db.add(DocNode(task_id=tid, file_id=second.id, loc=node.loc, ord=node.ord,
                           kind=node.kind, part=node.part, text_enc=crypto.encrypt_text(node.text)))
        run = ReviewRun(task_id=tid, run_no=2, status="completed", stance="sales", source="outgoing",
                        main_doc_type="contract", created_by=user.id, file_ids=[str(second.id)])
        db.add(run)
        db.flush()
        db.add(Finding(task_id=tid, run_id=run.id, seq=1, title="第二轮无定位意见", category="legal",
                       severity="high", locs=[], cite_status="unverified", problem="虚构问题", handling_status="pending"))
        db.add(LocalFinding(task_id=tid, file_id=None, check_code="L-08", severity="medium",
                            locs=[], detail_enc=crypto.encrypt_text("无归属的本地校验"), ai_summary="虚构校验"))
        db.commit()
        rid, second_id = run.id, second.id
    client, _ = login(user.username)
    assert client.get(f"/api/v1/runs/{rid}").json()["file_ids"] == [str(second_id)]
    assert client.get(f"/api/v1/runs/{old_rid}").json()["file_ids"] is None
    assert client.get(f"/api/v1/runs/{rid}/annotated?file_seq=1").status_code == 409
    new = client.get(f"/api/v1/runs/{rid}/annotated?file_seq=2")
    old = client.get(f"/api/v1/runs/{old_rid}/annotated?file_seq=1")
    assert new.status_code == old.status_code == 200
    annotated_docx.validate(data, new.content)
    assert storage.load_original(_file(db_sessionmaker, first_id).storage_key) == case[-1]
    new_comments = [c.text for c in Document(io.BytesIO(new.content)).comments]
    old_comments = [c.text for c in Document(io.BytesIO(old.content)).comments]
    assert any("第二轮无定位意见" in text for text in new_comments)
    assert not any("第二轮无定位意见" in text for text in old_comments)
    assert all(any("无归属的本地校验" in text for text in comments) for comments in [new_comments, old_comments])


def test_legacy_save_export_and_retention(case, login, db_sessionmaker, monkeypatch):
    user, tid, rid, fid, _ = case
    root = Path(__file__).parent / "fixtures" / "legacy"
    converted = (root / "contract_basic_doc.docx").read_bytes()
    monkeypatch.setattr(pipeline.legacy, "convert", lambda data, ext: converted)
    with db_sessionmaker() as db:
        file = db.get(TaskFile, fid)
        storage.delete_original(file.storage_key)
        file.storage_key, file.sha256 = storage.save_original((root / "contract_basic.doc").read_bytes())
        file.ext, file.original_name = "doc", "旧合同.doc"
        db.execute(delete(DocNode).where(DocNode.file_id == fid))
        pipeline._parse_file(db, db.get(Task, tid), file, 0, [])
        db.commit()
        key = file.converted_storage_key
        assert key and storage.load_original(key) == converted
        assert storage._path(key).read_bytes() != converted
    client, _ = login(user.username)
    path = f"/api/v1/runs/{rid}/annotated?file_seq=1"
    result = client.get(path)
    assert result.status_code == 200, result.text
    annotated_docx.validate(converted, result.content)
    with db_sessionmaker() as db:
        file = db.get(TaskFile, fid)
        file.converted_storage_key = None
        db.commit()
    assert "升级前上传" in client.get(path).json()["message"]
    with db_sessionmaker() as db:
        db.get(TaskFile, fid).converted_storage_key = key
        db.get(Task, tid).last_activity_at = utcnow() - timedelta(days=2)
        set_setting(db, "retention.original_days", 1, None)
        db.commit()
        run_retention(db)
    assert not storage._path(key).exists()
    assert not storage._path(_file(db_sessionmaker, fid).storage_key).exists()
    assert client.get(path).json()["message"] == "原件已按保留期删除，不能生成批注版"
    assert client.get(f"/api/v1/tasks/{tid}").json()["files"][0]["annotatable"] is False
    with db_sessionmaker() as db:
        file = db.get(TaskFile, fid)
        file.converted_storage_key, _ = storage.save_original(converted)
        replacement = file.converted_storage_key
        db.commit()
        delete_task(db, db.get(Task, tid), user, None)
    assert not storage._path(replacement).exists()


def test_validation_detects_body_and_other_part_changes(case):
    original = case[-1]
    for part in ("word/document.xml", "word/styles.xml"):
        stream = io.BytesIO()
        with ZipFile(io.BytesIO(original)) as source, ZipFile(stream, "w") as target:
            for name in source.namelist():
                data = source.read(name)
                if name == part:
                    data = data.replace("星河".encode(), "星海".encode()) if part.endswith("document.xml") else data + b" "
                target.writestr(name, data)
        with pytest.raises(annotated_docx.AnnotationValidationError):
            annotated_docx.validate(original, stream.getvalue())

def test_l06_same_review_conditions_in_detail_report_and_annotation(login, make_user, db_sessionmaker):
    """在一份虚构冻结记录上实取三路输出；选设见回执，可把同一记录交给浏览器和本机 Word。"""
    import os
    from app.db.models import LawArticle
    from app.laws.citations import snapshot, verify_findings
    from app.review.delta import DeltaPlan, Prior
    from app.review.job import _save_delta
    from app.review.validate import ValidatedReview
    from tests.test_law_citations import add_law
    from tests.test_law_conditions import CONTRACT, EXCEPTION, RULE, TITLE
    from app.assistant import sources

    user = make_user('condition-export-owner')
    contract = CONTRACT.replace('清单', 'A𠮷清单')
    rule = RULE.replace('清单', 'A𠮷清单')
    doc = Document()
    doc.add_paragraph('虚构设备供货合同')
    doc.add_paragraph(contract)
    encoded = io.BytesIO()
    doc.save(encoded)
    original = encoded.getvalue()

    with db_sessionmaker() as db:
        task = Task(owner_id=user.id, title='虚构设备供货合同', stance='sales', source='outgoing', policy='ai', status='reviewed')
        db.add(task)
        db.flush()
        key, digest = storage.save_original(original)
        file = TaskFile(task_id=task.id, seq=1, is_main=True, original_name='虚构设备供货合同.docx', ext='docx',
                        size_bytes=len(original), sha256=digest, storage_key=key, doc_type='contract')
        db.add(file)
        db.flush()
        parsed = parse_docx(original, 1).nodes
        for node in parsed:
            db.add(DocNode(task_id=task.id, file_id=file.id, loc=node.loc, ord=node.ord, kind=node.kind,
                           part=node.part, text_enc=crypto.encrypt_text(node.text), clause_no=node.clause_no))
        before = ReviewRun(task_id=task.id, run_no=1, status='completed', stance='sales', source='outgoing',
                           main_doc_type='contract', created_by=user.id, file_ids=[str(file.id)])
        db.add(before)
        db.flush()
        law = add_law(db, TITLE, texts=(('第1条', '候选条款原文但并未引用。'), ('第3条', rule),
                                       ('第4条', rule + '\n' + EXCEPTION),
                                       ('第5条', '虚构补查条款不会进入报告。')))
        first, third, fourth, _ = [snapshot(law, a) for a in db.scalars(select(LawArticle).where(
            LawArticle.law_id == law.id).order_by(LawArticle.seq))]
        loc = next(n.loc for n in parsed if n.text == contract)
        rows = []
        for i, refs, no, label in ((1, [first, third], 3, '核对交付时限'), (2, [fourth], 4, '核对例外约定')):
            f = Finding(task_id=task.id, run_id=before.id, seq=i, title=label, category='legal',
                        severity='medium', locs=[loc], problem='对照文字后再人工决定', cite_status='verified',
                        quote_model=contract, quote_snapshot_enc=crypto.encrypt_text(contract),
                        quote_orig_enc=crypto.encrypt_text(contract), law_refs=refs,
                        basis=f'《{TITLE}》第{no}条：“{rule}”；《{TITLE}》第5条。')
            rows.append(f)
        verify_findings(db, rows)
        db.add_all(rows)
        db.commit()
        original_run = before.id

        # 从真实增量保存方法沿用，哪怕正文位置文字相同，也不把上轮锚点当作本轮新证据。
        from tests.test_law_refs import ctx
        context = ctx(task)
        context.delta = DeltaPlan(available=True, base_run=before, total_clauses=1,
                                  priors=[Prior(f.id, f.seq, 'unchanged', f.locs) for f in rows])
        delta = ReviewRun(task_id=task.id, run_no=2, status='running', stance='sales', source='outgoing',
                          main_doc_type='contract', created_by=user.id, scope='delta', base_run_id=before.id,
                          file_ids=[str(file.id)])
        db.add(delta)
        db.flush()
        _save_delta(db, delta, task, context, ValidatedReview(None, [], [], None, []), 1, [])
        delta_run, fid = delta.id, file.id
        # 原来的助手来源不接触派生证据；仍是 L-05 已发列表契约。
        from types import SimpleNamespace
        msg = SimpleNamespace(task_id=task.id, finding_id=rows[0].id, extras={}, content_redacted='')
        listed, links = sources.build(db, task, msg, f'《{TITLE}》第3条', {})
        assert [x['ref'] for x in listed] == ['LAW2', 'LAW1'] and [x['ref'] for x in links] == ['LAW2']
        assert 'condition_checks' not in repr(listed)

    client, _ = login(user.username)
    base = f'/api/v1/runs/{original_run}'
    full = client.get(base)
    assert full.status_code == 200
    first, second = full.json()['findings']
    timed, paused = first['condition_checks'][0], second['condition_checks'][0]
    assert timed['evidence_index'] == 0 and first['law_verification']['items'][0]['snapshot_index'] == 1
    assert timed['reasons'] == ['deadline'] and paused['reasons'] == ['exception', 'law_excerpt']
    assert first['quote_excerpt'] == contract and first['law_refs'][1]['text'] == rule
    carried = client.get(f'/api/v1/runs/{delta_run}').json()['findings']
    assert all(f['carry'] == 'unchanged' and f['condition_checks'][0]['contract_span'] is None
               and 'contract_source' in f['condition_checks'][0]['reasons'] for f in carried)
    assert first['law_verification'] == carried[0]['law_verification']
    assert full.json() == client.get(base).json()
    bodies = {}
    for name, path in [('report', '/report'), ('annotated', '/annotated?file_seq=1')]:
        response = client.get(base + path)
        assert response.status_code == 200, response.text
        bodies[name] = response.content
        output = Document(io.BytesIO(response.content))
        if name == 'report':
            text = '\n'.join(c.text for table in output.tables for r in table.rows for c in r.cells)
            headings = [c.text for c in next(t for t in output.tables if t.cell(0, 0).text == '序号').rows[0].cells]
            assert '引用状态' in headings and '条件核对' not in headings
            assert '合同原句：' + contract in text and '审查时条文：' + rule in text
        else:
            annotated_docx.validate(original, response.content)
            text = '\n'.join(c.text for c in output.comments)
            assert contract not in text  # 批注只列关键维度，不重复整段合同
        for expected in ('期限表述不同', '合同 十五日内', '条文 十日内', '条文或合同含适用前提或例外',
                         '引文未覆盖完整条文，暂不直接比较', EXCEPTION, '适用性须人工判断'):
            assert expected in text, (name, expected)
        assert '引用状态：期限表述不同' not in text and '超期五日' not in text
        assert '虚构补查条款不会进入报告' not in text
    assert storage.load_original(_file(db_sessionmaker, fid).storage_key) == original
    # 仅在验收者显式给定容器内输出目录时保存生成的虚构实物，普通测试无额外交付文件。
    if proof_dir := os.getenv('SI_L06_PROOF_DIR'):
        proof = Path(proof_dir)
        proof.mkdir(parents=True, exist_ok=True)
        (proof / 'L06-original.docx').write_bytes(original)
        for name, content in bodies.items():
            (proof / f'L06-{name}.docx').write_bytes(content)
        (proof / 'L06-same-record.json').write_text(json.dumps(dict(timed=first, excepted=second), ensure_ascii=False),
                                                   encoding='utf-8')
