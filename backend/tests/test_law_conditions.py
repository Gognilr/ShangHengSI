"""V39-L-06：仅用虚构措辞和真实 L-05 投影构造两侧证据，不读取当前库。"""
from datetime import date
from types import SimpleNamespace

import pytest

from app.laws.citations import present, snapshot
from app.laws.conditions import compare_conditions

TITLE = '示例设备交付条例'
RULE = '供货人应自收到验收通知之日起十日内提交清单。'
CONTRACT = RULE.replace('十日', '十五日')
EXCEPTION = '当事人另有约定的除外。'
CROSS_REF = '依照前条执行。'


def fixture(body=RULE, *, quote=None, article=3, ident=1, index=0, **changes):
    law = SimpleNamespace(id=1, title=TITLE, status='valid', published_on=date(2025, 3, 1),
                          effective_on=date(2025, 6, 1), repealed_on=None)
    row = snapshot(law, SimpleNamespace(id=ident, seq=article, article_no=f'第{article}条', text=body))
    item = {k: v for k, v in row.items() if k != 'text'}
    item.update(field='basis', ordinal=1, origin='sent_ref', snapshot_index=index,
                article_match='found', version_match='unique', quote_match='equal',
                flags=['applicability_unchecked'], opinion_quote=body if quote is None else quote)
    item.update(changes)
    return row, item


def compare(contract, body=RULE, *, quote=None):
    row, item = fixture(body, quote=quote)
    return compare_conditions(dict(schema=1, items=[item]), [row], contract)[0]


def fragments(text, span):
    return text[slice(*span)] if span is not None else None


@pytest.mark.parametrize('contract,rule,status,reasons', [
    (CONTRACT, RULE, 'different', ['deadline']),
    (RULE.replace('十日', ' １０ 日'), RULE, 'same', ['listed_same']),
    (CONTRACT.replace('收到验收通知', '完成验收'), RULE, 'pending', ['start']),
    (CONTRACT.replace('收到验收通知', '发出验收通知').replace('十五日', '十五个工作日'),
     RULE, 'pending', ['start', 'unit']),
    (CONTRACT.replace('十五日', '十五个工作日'), RULE, 'pending', ['unit']),
    (CONTRACT.replace('十五日内', '十五日以上'), RULE, 'pending', ['limit']),
    (CONTRACT.replace('自收到验收通知之日起', '在'), RULE, 'pending', ['start_missing']),
    (CONTRACT.replace('供货人', '甲方').replace('提交清单', '交付设备'), RULE, 'pending', ['subject', 'matter']),
    ('供货人不得转让合同。', '供货人可以转让合同。', 'different', ['direction']),
    ('供货人不得不转让合同。', '供货人可以转让合同。', 'pending', ['structure']),
    (CONTRACT.replace('十五日内', '十五至二十日内'), RULE, 'pending', ['structure']),
    (CONTRACT.replace('十五日内', '10,000日内'), RULE, 'pending', ['structure']),
    (CONTRACT.replace('十五日内', '15.5日内'), RULE, 'pending', ['structure']),
    (CONTRACT.removesuffix('。') + '，五日内提交备件。', RULE, 'pending', ['structure']),
    (CONTRACT + EXCEPTION, RULE, 'pending', ['exception']),
    (None, RULE, 'pending', ['contract_source']),
])
def test_01_to_06_only_bounded_clause_comparison(contract, rule, status, reasons):
    result = compare(contract, rule)
    assert result['status'] == status and result['reasons'] == reasons
    assert result['evidence_index'] == 0
    if contract is None:
        assert result['contract_span'] is None and result['dimensions'] == []
    if 'deadline' in reasons:
        period = next(x for x in result['dimensions'] if x['key'] == 'deadline')
        assert fragments(contract, period['contract_span']) == '十五日内'
        assert fragments(rule, period['law_span']) == '十日内'
    if status == 'pending' and any(x['key'] == 'deadline' for x in result['dimensions']):
        assert next(x for x in result['dimensions'] if x['key'] == 'deadline')['relation'] == 'pending'


@pytest.mark.parametrize('tail,quote,reason', [
    (EXCEPTION, RULE, 'exception'),
    (CROSS_REF, RULE, 'cross_reference'),
    ('', RULE[:-6], 'law_excerpt'),
])
def test_05_06_partial_l05_match_never_authorizes_direct_comparison(tail, quote, reason):
    result = compare(CONTRACT, RULE + tail, quote=quote)
    assert result['status'] == 'pending'
    assert result['reasons'][0] == reason
    assert 'deadline' not in result['reasons']
    if tail:
        row = next(x for x in result['dimensions'] if x['key'] == reason)
        assert fragments(RULE + tail, row['law_span']).strip() == tail


def test_07_to_10_bound_sent_items_only_with_unicode_ranges_and_dedup():
    law_text = RULE.replace('清单', 'A𠀀清单')
    contract = CONTRACT.replace('清单', 'A𠀀清单')
    row, item = fixture(law_text, index=2)
    second, two = fixture('供货人可以提交清单。', article=4, ident=2, index=1)
    candidate, only = fixture('候选原句不参与。', article=1, ident=3, index=0, field='law_refs',
                              flags=['candidate_only', 'applicability_unchecked'])
    sent = [candidate, second, row]
    # 候选排在首位；第二条和第三条各用自己的原文与下标。合并前、补查和重复不产生额外条目。
    local = dict(item, origin='local_lookup', opinion_quote='补查原文不参加。')
    detached = dict(item, detached=True, quote_match='different')
    verification = dict(schema=1, local_refs=[dict(row, text='补查原文不参加。')],
                        items=[only, item, detached, local, two, dict(item, ordinal=2)])
    out = compare_conditions(verification, sent, contract)
    assert [x['evidence_index'] for x in out] == [1, 4]
    dims = {x['key']: x for x in out[0]['dimensions']}
    assert out[0]['reasons'] == ['deadline'] and dims['matter']['relation'] == 'same'
    assert fragments(contract, dims['matter']['contract_span']) == '提交A𠀀清单'
    assert fragments(law_text, dims['matter']['law_span']) == '提交A𠀀清单'
    assert '候选原句' not in repr(out) and '补查原文' not in repr(out)
    assert compare_conditions(verification, [row, second, candidate], contract)[0]['evidence_index'] == 4
    assert compare_conditions(dict(schema=1, items=[item, dict(only, flags=['candidate_only', 'source_conflict'])]),
                              sent, contract) == []
    assert compare_conditions(dict(schema=1, items=[item, dict(item, quote_match='different')]), sent, contract) == []
    assert compare_conditions(dict(schema=1, items=[item]), [candidate, second, dict(row, text=RULE+'附则。')], contract) == []
    assert compare_conditions(None, sent, contract) == []
    assert compare_conditions(dict(schema=1, legacy=True, items=[]), sent, contract) == []
    assert compare_conditions(dict(schema=1, items=[only, local, detached]), sent, contract) == []
    # 同一来源若短摘录与完整引用并存，保留完整者供比对。
    partial = dict(item, opinion_quote=law_text[:-5], ordinal=3)
    assert compare_conditions(dict(schema=1, items=[partial, item]), sent, contract)[0]['evidence_index'] == 1


def test_06_unrestored_or_truncated_contract_excerpt_is_not_a_complete_anchor():
    row, item = fixture()
    evidence = dict(schema=1, items=[item])
    for passage in (CONTRACT[:-1], '[客户_A]应自收到验收通知之日起十五日内提交清单。'):
        result = compare_conditions(evidence, [row], passage)[0]
        assert result['reasons'] == ['contract_source'] and result['contract_span'] is None


def test_l05_fixture_uses_existing_authorized_projection_without_extra_fields():
    row, item = fixture()
    basis = f'《{TITLE}》第3条：“{RULE}”'
    evidence = dict(schema=1, checked_at='2026-12-17T02:00:00Z', local_refs=[], items=[
        dict({k: v for k, v in item.items() if k != 'opinion_quote'}, quote_index=0)], sources=['law'])
    frozen = SimpleNamespace(basis=basis, law_verification=evidence)
    view = present(frozen, {'basis': basis}, can_read=False)
    assert view['items'][0]['opinion_quote'] == RULE
    assert compare_conditions(view, [row], CONTRACT)[0]['reasons'] == ['deadline']
    assert 'condition_checks' not in repr(evidence) and 'opinion_quote' not in repr(evidence)
