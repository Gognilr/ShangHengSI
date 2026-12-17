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
