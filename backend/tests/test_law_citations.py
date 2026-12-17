"""V39-L-05：全部使用虚构目录、条文和意见；禁止连接真实模型。"""
import json
from datetime import date
from types import SimpleNamespace
from time import perf_counter

from sqlalchemy import event

from app.db.base import utcnow
from app.db.models import Law, LawArticle
from app.laws.retrieve import verify_findings

TITLE = '示例设备交付条例'
TEXT = '供货人应在十日内交付清单。'
DAY = date(2020, 3, 1)


def add_law(db, title=TITLE, published=DAY, status='valid', texts=(('第十二条', TEXT),)):
    law = Law(title=title, category='行政法规', source='import', status=status,
              published_on=published, effective_on=published, fulltext_at=None if texts else utcnow())
    db.add(law)
    db.flush()
    for seq, (no, text) in enumerate(texts, 1):
        db.add(LawArticle(law_id=law.id, seq=seq, article_no=no, text=text))
    db.flush()
    return law


def opinion(basis=None, **extra):
    return SimpleNamespace(basis=basis, law_refs=[], law_unverified=False, **extra)


def items(f):
    return f.law_verification['items']


def test_01_to_04_wording_numbering_and_binding(db_sessionmaker):
    with db_sessionmaker() as db:
        add_law(db, texts=(('第十二条', TEXT), ('第十二条之一', '不得增加价款。'), ('第十条', '附表另列。')))
        opinions = [
            opinion(f'《{TITLE}》第十二条规定：“{TEXT}”'),
            opinion(impact=f'《{TITLE}》 第 １２ 条：“供货人应在三日内交付清单。”'),
            opinion(suggested_text=f'《{TITLE}》第12条之1：“得增加价款。”'),
            opinion(title=f'《{TITLE}》第十条、第十二条及第十三条'),
            opinion(f'《{TITLE}》第十二条第二款第（二）项'),
            opinion(problem='请协商更合理的期限。', quote_model=f'《{TITLE}》第一条'),
            opinion('《采购合同》第五条约定的期限需要确认。'),
            opinion(f'《{TITLE}》第十条至第十二条'),
            opinion(f'《{TITLE}》第十二条：“供货人…交付清单。”'),
            opinion(f'《{TITLE}》第十二条：“{TEXT}”及“供货人应在三日内交付清单。”'),
        ]
        queries = []
        engine = db.get_bind()
        def count(*args):
            queries.append(None)
        event.listen(engine, 'before_cursor_execute', count)
        start = perf_counter()
        try:
            verify_findings(db, opinions)
        finally:
            event.remove(engine, 'before_cursor_execute', count)
        print(f'V39-L-05：{len(opinions)} 条虚构意见，查询 {len(queries)} 次，{(perf_counter()-start)*1000:.1f} ms')
        assert 0 < len(queries) <= 3
        assert [items(f)[0]['quote_match'] for f in opinions[:3]] == ['equal', 'different', 'different']
        assert not opinions[0].law_unverified
        assert all(f.law_unverified for f in opinions[1:5])
        assert items(opinions[2])[0]['seq'] == 2
        assert [i['article_match'] for i in items(opinions[3])] == ['found', 'found', 'missing']
        assert items(opinions[3])[1]['quote_match'] == 'absent'
        assert items(opinions[4])[0]['article_match'] == 'level_uncertain'
        assert items(opinions[5]) == items(opinions[6]) == []
        assert opinions[6].law_verification['sources'] == ['project']
        assert opinions[7].law_unverified and items(opinions[8])[0]['quote_match'] == 'uncertain'
        assert [i['quote_match'] for i in items(opinions[9])] == ['equal', 'different']
        assert '三日' not in json.dumps(opinions[1].law_verification, ensure_ascii=False)
        from app.laws.citations import _quote_match
        assert _quote_match('应付价款比例为120%。', '应付价款比例为12') == 'different'
        assert _quote_match('应付价款比例为12.5%。', '应付价款比例为１２.５%。') == 'equal'


def test_05_06_versions_and_actual_articles(db_sessionmaker):
    with db_sessionmaker() as db:
        add_law(db, '示例目录法', texts=())
        add_law(db, '示例批复', texts=((None, '一、虚构段落。'),))
        add_law(db, status='amended')
        add_law(db, published=date(2021, 1, 1))
        add_law(db, published=date(2022, 1, 1))
        add_law(db, '虚构法规甲法', status='repealed')
        add_law(db, '虚构法规乙法', status='not_yet', published=date(2090, 1, 1))
        add_law(db, '示例歧义法', texts=(('第十二条', TEXT), ('第12条', '另一条。')))
        opinions = [opinion(f'《{title}》第十二条') for title in
                    ('虚构未收录法', '示例目录法', '示例批复', TITLE, '虚构法规甲法', '虚构法规乙法', '示例歧义法')]
        opinions += [opinion(f'《{TITLE}》（2020年修订）第十二条：“{TEXT}”')]
        verify_findings(db, opinions)
        out = [items(f)[0] for f in opinions]
        assert all(f.law_unverified for f in opinions)
        assert out[0]['version_match'] == 'not_recorded'
        assert out[1]['article_match'] == 'catalog_only'
        assert out[2]['article_match'] == 'unnumbered' and 'seq' not in out[2]
        assert out[3]['version_match'] == 'ambiguous'
        assert [x['status_at_check'] for x in out[4:6]] == ['repealed', 'not_yet']
        assert out[6]['article_match'] == 'ambiguous'
        assert out[7]['quote_match'] == 'equal' and out[7]['status_at_check'] == 'amended'
        assert out[7]['published_on'] == DAY.isoformat()


def test_07_09_11_refs_are_bound_per_chunk_and_frozen(db_sessionmaker):
    from sqlalchemy import select
    from app.laws.citations import merge_evidence, present, snapshot
    from app.review.validate import DocNodeView, validate_output
    from tests.test_law_refs import ctx

    with db_sessionmaker() as db:
        first, second = add_law(db), add_law(db, '虚构手续办法')
        def check(law, name, codes, excerpt):
            article = db.scalar(select(LawArticle).where(LawArticle.law_id == law.id))
            context = ctx()
            context.law_refs = [dict(snapshot(law, article), ref='LAW1')]
            raw = dict(title='交付手续', problem='资料有待复核', severity='低', category='商务',
                       basis=f'《{name}》第十二条：“{TEXT}”', locs=['F1-P1'], quote=excerpt, law_refs=codes,
                       law_verification={'schema': 1, 'items': []}, law_id=-1)
            result = validate_output(json.dumps(dict(requirement_results=[], findings=[raw])), context,
                                     {'F1-P1': DocNodeView('F1-P1', '约定交货', '约定交货')})
            verify_findings(db, result.findings)
            return result.findings[0]

        a = check(first, TITLE, ['LAW1', 'LAW99', {'text': '伪造证据'}], '约定交货')
        b = check(second, second.title, ['LAW1'], '原文没有')
        assert a.cite_status == 'verified' and a.law_unverified
        assert b.cite_status == 'unverified' and not b.law_unverified
        assert len(a.law_refs) == 1 and a.law_refs[0]['law_id'] == first.id
        assert '伪造证据' not in json.dumps(a.law_verification, ensure_ascii=False)
        assert any(i.get('ref') == 'LAW99' and i['origin'] == 'unbound' for i in items(a))
        merge_evidence(a, b)
        assert [r['title'] for r in a.law_refs] == [TITLE, second.title]
        assert items(a)[-1]['snapshot_index'] == 1 and items(a)[-1]['detached']
        assert 'opinion_quote' not in present(a, {'basis': a.basis}, True)['items'][-1]
        conflict = check(first, second.title, ['LAW1'], '约定交货')
        assert 'source_conflict' in items(conflict)[0]['flags']
        assert items(conflict)[0]['origin'] == 'local_lookup' and len(conflict.law_refs) == 1
        limited = present(conflict, {'basis': conflict.basis}, False)
        assert not limited['local_refs']
        assert not {'local_index', 'law_id', 'article_id', 'fingerprint', 'seq'}.intersection(limited['items'][0])
        assert present(conflict, {'basis': conflict.basis}, True)['local_refs'][0]['title'] == second.title
        mixed = check(first, TITLE, ['LAW1'], '约定交货')
        mixed.problem = f'《{second.title}》第十二条'
        verify_findings(db, [mixed])
        assert items(mixed)[0]['origin'] == 'local_lookup' and not mixed.law_unverified
        mixed.problem += '【LAW1】'
        verify_findings(db, [mixed])
        assert 'source_conflict' in items(mixed)[0]['flags'] and mixed.law_unverified
        original = b.law_verification['checked_at']
        article = db.get(LawArticle, b.law_refs[0]['article_id'])
        article.text = '同版替换后的文字。'
        db.flush()
        assert 'library_changed' not in items(b)[0]['flags']
        assert b.law_verification['checked_at'] == original
        # 同一分块的候选已送达后换库，仍应比对当时发送的原文并警示变化。
        verify_findings(db, [b])
        assert items(b)[0]['quote_match'] == 'equal' and 'library_changed' in items(b)[0]['flags']
        assert b.law_refs[0]['text'] == TEXT and b.law_unverified


def test_r1_numeric_boundaries_are_not_punctuation(db_sessionmaker):
    from app.laws.citations import _quote_match

    lead = '供货人应支付违约金'
    with db_sessionmaker() as db:
        add_law(db, texts=(('第一条', lead + '10,000元。'), ('第二条', lead + '１０，０００元。')))
        samples = [opinion(f'《{TITLE}》第{no}条：“{lead}{amount}”')
                   for no, amount in [('一', '10'), ('一', '10,000元'), ('二', '10'), ('二', '10，000元')]]
        verify_findings(db, samples)
        assert [s.law_unverified for s in samples] == [True, False, True, False]
        assert [items(s)[0]['quote_match'] for s in samples] == ['different', 'equal'] * 2
    for value, cut in [('10,000元', '10,'), ('10,000元', '10,000'), ('10，000，000元', '10，000'),
                       ('10,000.50元', '10,000'), ('10.5%', '10.5'), ('10‰', '10'), ('10万元', '10万')]:
        assert _quote_match(lead + value, lead + cut) != 'equal'
    assert _quote_match('供货人应在10个工作日内送达。', '供货人应在10') != 'equal'
    assert _quote_match('数额为10，000元的违约金。', '000元的违约金。') != 'equal'
    assert _quote_match(lead + '10，另付运费。', lead + '10') == 'equal'
    assert _quote_match(lead + '10,000元。', lead + '10000元。') == 'different'


def test_r3_only_compare_unambiguous_direct_quotes(db_sessionmaker):
    from app.laws.citations import present

    rule, wrong = '供货人不得转让合同。', '供货人可以转让合同。'
    next_rule = '受让人应当书面确认。'
    with db_sessionmaker() as db:
        add_law(db, texts=(('第三条', rule), ('第四条', rule + next_rule)))
        cases = [
            ('三', '原文：' + rule, 'equal'), ('三', '规定如下：' + wrong, 'different'),
            ('三', '原文：' + rule + '建议补充违约责任。', 'uncertain'),
            ('三', '规定如下：' + rule + '请核对。', 'uncertain'),
            ('三', '原文：供货人不得转让合同，建议补充违约责任。', 'uncertain'),
            ('三', '规定如下：供货人不得转让合同，存在违约风险。', 'uncertain'),
            ('三', '原文：供货人不得转让合同，现有约定与之不符。', 'uncertain'),
            ('三', '原文：' + rule + '\n请复核。', 'uncertain'),
            ('四', '原文：' + rule + next_rule, 'uncertain'),
            ('四', '规定如下：' + rule + '受让人无须确认。', 'uncertain'),
            ('三', f'原文：“{rule}”建议补充违约责任。', 'equal'),
            ('四', f'规定如下：“{rule}{next_rule}”', 'equal'),
            ('四', f'原文：“{rule}受让人无须确认。”', 'different'),
        ]
        opinions = [opinion(f'《{TITLE}》第{no}条{tail}') for no, tail, _ in cases]
        verify_findings(db, opinions)
        for sample, (_, tail, expected) in zip(opinions, cases):
            assert items(sample)[0]['quote_match'] == expected, tail
            assert sample.law_unverified == (expected != 'equal')
            if expected == 'uncertain':
                assert 'uncertain_quote' in items(sample)[0]['flags']
                assert 'opinion_quote' not in present(sample, {'basis': sample.basis}, True)['items'][0]
