"""V31-S-03：术语记忆代表用例，样本全为虚构，模型不外发。"""
import uuid

import pytest
from sqlalchemy import select

from app.db.models import KeepTerm, RedactionSuspect, RedactionTerm, Task
from app.main import API_PREFIX
from app.redaction import engine, keep_terms, parties
from app.security import crypto
from tests.review_support import env, ready_task, REAL_OUR_NAME  # noqa: F401
from tests.test_redaction_api import suspect_task

WORD = 'Recarburizer Blend'
ADMIN = API_PREFIX + '/admin/keep-terms'
pytestmark = pytest.mark.usefixtures('env')


@pytest.fixture(autouse=True)
def no_ner(monkeypatch):
    from app.redaction import ner
    monkeypatch.setattr(ner, 'recognize', lambda text: [])


def task_with_word(ready_task, user):
    return suspect_task(ready_task, user, '销售确认书', f'卖方：{REAL_OUR_NAME}', f'工艺采用 {WORD}。')


def retain(ready_task, user, login):
    c, csrf = login(user.username)
    headers = {'X-CSRF-Token': csrf}
    task = task_with_word(ready_task, user)
    base = f'{API_PREFIX}/tasks/{task.id}'
    item = next(s for s in c.get(base + '/redaction').json()['suspects'] if s['text'] == WORD)
    r = c.post(base + f"/redaction/suspects/{item['id']}", headers=headers, json={'decision': 'ignore'})
    assert r.status_code == 200, r.text
    r = c.post(base + '/runs', headers=headers)
    assert r.status_code == 201, r.text
    return c, headers


def test_personal_memory_applies_and_counts_only_parsing(make_user, login, ready_task, db_sessionmaker):
    user = make_user('personal')
    c, headers = retain(ready_task, user, login)
    next_task = task_with_word(ready_task, user)
    base = f'{API_PREFIX}/tasks/{next_task.id}'
    view = c.get(base + '/redaction').json()['suspects'][0]
    assert view['kept_by'] == 'memory' and view['placeholder'] is None
    with db_sessionmaker() as db:
        row = db.scalar(select(KeepTerm))
        assert crypto.decrypt_text(row.term_enc) == WORD and WORD.encode() not in row.term_enc
        assert row.hit_count == 1 and row.last_hit_at is not None
        assert parties.normalize(WORD) not in keep_terms.effective(db, make_user('unrelated').id)
    response = c.post(base + f"/redaction/suspects/{view['id']}", json={'decision': 'reset'}, headers=headers)
    assert response.status_code == 200
    with db_sessionmaker() as db:
        assert db.scalar(select(KeepTerm.hit_count)) == 1


def test_two_users_create_pending_candidate_until_approved_and_revoked(make_user, login, ready_task, db_sessionmaker):
    """PRD-B03 / Q08：单人保留仅本人有效且不进管理列表；两人保留仅产生待审批候选，丙仍默认遮盖；
    管理员显式审批后才在约定边界对丙生效，撤销后丙的新任务立即恢复遮盖；强规则同名仍受保护。"""
    first, second, third = [make_user(name) for name in ('first', 'second', 'third')]
    c, _headers = retain(ready_task, first, login)
    assert c.get(ADMIN).status_code == 403
    make_user('biz', role='biz_admin')
    admin, csrf = login('biz')
    ah = {'X-CSRF-Token': csrf}

    # 单人保留词绝不出现在管理审批列表，也不可被管理员探测或审批（防泄露他人原文）
    assert admin.get(ADMIN, params={'q': WORD}).json()['items'] == []
    single_hash = engine.term_hash(WORD)
    assert admin.post(f'{ADMIN}/{single_hash}/approve', headers=ah).status_code == 404
    assert admin.delete(f'{ADMIN}/{single_hash}', headers=ah).status_code == 404

    # 甲乙各保留同一词后，仅产生待审批候选，丙仍默认遮盖
    retain(ready_task, second, login)
    with db_sessionmaker() as db:
        assert parties.normalize(WORD) not in keep_terms.effective(db, third.id)
    third_client, _ = login('third')
    third_before = task_with_word(ready_task, third)
    before_suspect = next(s for s in third_client.get(f'{API_PREFIX}/tasks/{third_before.id}/redaction').json()['suspects']
                          if s['text'] == WORD)
    assert before_suspect['kept_by'] is None and before_suspect['placeholder'] is not None
    assert WORD not in third_client.get(f'{API_PREFIX}/tasks/{third_before.id}/redaction/outbound').json()['text']

    # 管理端仅见汇总候选（不含用户身份或原文片段），状态为“待审批”
    item = admin.get(ADMIN, params={'q': WORD}).json()['items'][0]
    assert item['users'] == 2 and item['status'] == '待审批'
    assert set(item) == {'term_hash', 'term', 'users', 'status', 'scope', 'hit_count', 'last_hit_at'}
    path = ADMIN + '/' + item['term_hash']

    # 批准后对丙生效
    r = admin.post(path + '/approve', headers=ah)
    assert r.status_code == 200 and r.json()['approved'] is True
    assert admin.get(ADMIN).json()['items'][0]['status'] == '已认可'
    with db_sessionmaker() as db:
        assert parties.normalize(WORD) in keep_terms.effective(db, third.id)
    third_approved = task_with_word(ready_task, third)
    approved_suspect = next(s for s in third_client.get(f'{API_PREFIX}/tasks/{third_approved.id}/redaction').json()['suspects']
                            if s['text'] == WORD)
    assert approved_suspect['kept_by'] == 'memory' and approved_suspect['placeholder'] is None

    # 撤销审批后，丙的新任务立即恢复默认遮盖，甲乙本人记忆不受影响
    rev = admin.post(path + '/revoke', headers=ah)
    assert rev.status_code == 200 and rev.json()['approved'] is False
    assert admin.get(ADMIN).json()['items'][0]['status'] == '待审批'
    with db_sessionmaker() as db:
        assert parties.normalize(WORD) not in keep_terms.effective(db, third.id)
        assert parties.normalize(WORD) in keep_terms.effective(db, first.id)
    third_revoked = task_with_word(ready_task, third)
    revoked_suspect = next(s for s in third_client.get(f'{API_PREFIX}/tasks/{third_revoked.id}/redaction').json()['suspects']
                           if s['text'] == WORD)
    assert revoked_suspect['kept_by'] is None and revoked_suspect['placeholder'] is not None
    assert WORD not in third_client.get(f'{API_PREFIX}/tasks/{third_revoked.id}/redaction/outbound').json()['text']

    # 强规则同名（例如电话、企业全称）即使强行写入历史 KeepTerm 行也不生效且不可审批
    with db_sessionmaker() as db:
        phone_hash = engine.term_hash('13912345678')
        db.add_all([
            KeepTerm(id=uuid.uuid4(), term_hash=phone_hash, term_enc=crypto.encrypt_text('13912345678'), user_id=first.id),
            KeepTerm(id=uuid.uuid4(), term_hash=phone_hash, term_enc=crypto.encrypt_text('13912345678'), user_id=second.id),
            KeepTerm(id=uuid.uuid4(), term_hash=phone_hash, term_enc=crypto.encrypt_text('13912345678'), user_id=None),
        ])
        db.commit()
        assert parties.normalize('13912345678') not in keep_terms.effective(db, third.id)
    assert admin.post(f'{ADMIN}/{phone_hash}/approve', headers=ah).status_code == 422

    # 删除后全部清理
    assert admin.delete(path, headers=ah).status_code == 204
    assert admin.delete(f'{ADMIN}/{phone_hash}', headers=ah).status_code == 204
    with db_sessionmaker() as db:
        assert list(db.scalars(select(KeepTerm))) == []


def test_person_and_company_are_not_remembered(make_user, ready_task, db_sessionmaker):
    user = make_user('names')
    text = '示例机构有限公司；陆虚岚'
    task = ready_task(user, user_note=text)
    with db_sessionmaker() as db:
        db.add_all([RedactionSuspect(task_id=task.id, loc='NOTE', char_start=0, char_end=8,
                                   reason='before_company', decision='ignore'),
                    RedactionSuspect(task_id=task.id, loc='NOTE', char_start=9, char_end=12,
                                   reason='person_name', decision='ignore')])
        db.flush()
        keep_terms.remember(db, db.get(Task, task.id), user.id)
        assert list(db.scalars(select(KeepTerm))) == []


def test_sensitive_term_overrides_memory_and_replace_forgets_only_personal(make_user, login, ready_task, db_sessionmaker):
    user = make_user('override')
    c, headers = retain(ready_task, user, login)
    with db_sessionmaker() as db:
        term = RedactionTerm(kind='custom', category='CUSTOM', term_hash=engine.term_hash(WORD),
                             term_enc=crypto.encrypt_text(WORD))
        db.add(term)
        db.commit()
        tid = term.id
    task = task_with_word(ready_task, user)
    assert WORD not in c.get(f'{API_PREFIX}/tasks/{task.id}/redaction/outbound').json()['text']
    with db_sessionmaker() as db:
        assert not keep_terms.effective(db, user.id)
        db.get(RedactionTerm, tid).enabled = False
        db.commit()
    task = task_with_word(ready_task, user)
    base = f'{API_PREFIX}/tasks/{task.id}'
    item = c.get(base + '/redaction').json()['suspects'][0]
    assert item['kept_by'] == 'memory'
    response = c.post(base + f"/redaction/suspects/{item['id']}", headers=headers,
                      json={'decision': 'replace', 'category': 'TERM'})
    assert response.status_code == 200, response.text
    with db_sessionmaker() as db:
        assert list(db.scalars(select(KeepTerm))) == []
