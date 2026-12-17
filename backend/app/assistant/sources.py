"""回复依据（V321-E-13）：只认本地登记过的 id，模型自写的编号对不上就按原文显示。

sources 是本条回复可点的依据；cites 是回复正文（已还原）里要渲染成锚点的原样文字与对应依据。
引用登记只是本地 id 与标题，不改外发内容。
"""
import re

from sqlalchemy import select

from app.db.models import AssistantMessage, Finding, KbChunk, KbDoc, Task
from app.laws.citations import article_key, citations, edition_matches, snapshot_label
from app.laws.index import canonical
from app.redaction.restore import _LOCATION
from app.security.crypto import decrypt_text
from app.security.errors import NotFoundError

_TAG = re.compile(r'[\[［【]\s*(KB)\s*(\d{1,3})\s*[\]］】]')


def _laws(db, task: Task, message: AssistantMessage) -> list[dict]:
    """只读当前任务、当前意见当时的发送快照。过滤无效行不能重排历史 LAW 序号。"""
    if not message.finding_id or message.task_id != task.id:
        return []
    refs = db.scalar(select(Finding.law_refs)
                     .where(Finding.id == message.finding_id, Finding.task_id == task.id))
    return [{**row, 'ref': f'LAW{i}'} for i, row in enumerate(refs or (), 1)
            if row.get('title') and row.get('text')]


def build(db, task: Task, message: AssistantMessage, content: str, locations: dict[str, str]) -> tuple[list, list]:
    """content 为还原后的正文；locations 为本会话 loc → 可读位置。"""
    sources, cites, seen = [], [], set()

    def cite(token: str, ref: str):
        if token and all(c['token'] != token for c in cites):
            cites.append({'token': token, 'ref': ref})

    for m in _LOCATION.finditer(message.content_redacted or ''):
        loc = m.group().strip('[]')
        if loc in locations and loc not in seen:
            seen.add(loc)
            sources.append({'ref': loc, 'kind': 'para', 'label': locations[loc], 'cited': True})
            cite(locations[loc], loc)
    registered = {r['ref']: r for r in message.extras.get('refs', []) if r.get('kind') == 'kb'}
    used = []
    for m in _TAG.finditer(content):
        ref = f'{m[1]}{int(m[2])}'
        if ref in registered:
            cite(m.group(), ref)
            if ref not in used:
                used.append(ref)
    # 引用过的在前，附带未引用的在后；前几轮带来的编号（carried）只在本条写到时列出（V33-B-02）
    for ref in used + [r for r in registered if r not in used and not registered[r].get('carried')]:
        chunk = db.get(KbChunk, registered[ref]['chunk_id'])
        doc = db.get(KbDoc, chunk.doc_id) if chunk else None
        label = f'公司知识库 · {decrypt_text(doc.name_enc)}' if doc else '公司知识库 · 片段已删除'
        sources.append({'ref': ref, 'kind': 'kb', 'label': label, 'cited': ref in used})
    laws = _laws(db, task, message)
    # 同一个锚点文字可能在几处连写中指向不同条文；有歧义就只列依据，不贴错锚点。
    anchors: dict[str, set[str | None]] = {}
    for item in (citations(content) if laws else ()):
        if not item.key or not item.token:
            continue
        matches = [law for law in laws
                   if (canonical(law['title']), article_key(law.get('article_no'))) == (item.title, item.key)
                   and edition_matches(law, item.edition) and (not item.ref or item.ref == law['ref'])]
        ref = matches[0]['ref'] if len(matches) == 1 and 'incomplete' not in item.flags else None
        anchors.setdefault(item.token, set()).add(ref)
    cited_laws = set()
    for token, candidates in anchors.items():
        if len(candidates) == 1 and None not in candidates:
            ref = next(iter(candidates))
            cite(token, ref)
            cited_laws.add(ref)
    for law in sorted(laws, key=lambda r: r['ref'] not in cited_laws):
        sources.append({'ref': law['ref'], 'kind': 'law', 'label': snapshot_label(law),
                        'cited': law['ref'] in cited_laws})
    return sources, cites


def detail(db, task: Task, message: AssistantMessage, ref: str) -> dict:
    """依据原文：只放行本条回复登记过的 ref。"""
    missing = NotFoundError('SOURCE_NOT_FOUND', '依据不存在或已删除')
    if ref.startswith('LAW'):
        law = next((r for r in _laws(db, task, message) if r['ref'] == ref), None)
        if law is None:
            raise missing
        return {'kind': 'law', 'title': snapshot_label(law), 'text': law.get('text') or ''}
    item = next((r for r in message.extras.get('refs', []) if r['ref'] == ref and r.get('kind') == 'kb'), None)
    chunk = db.get(KbChunk, item['chunk_id']) if item else None
    doc = db.get(KbDoc, chunk.doc_id) if chunk else None
    if doc is None:
        raise missing
    return {'kind': 'kb', 'title': decrypt_text(doc.name_enc), 'text': decrypt_text(chunk.text_enc)}
